"""Workspace Run execution, control (pause/cancel/steer/resume/continue), artifacts, and NDJSON stream router."""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import FileResponse, StreamingResponse

from backend.config.settings import BACKEND_ROOT
from backend.contracts.events.streaming import visible_text
from backend.contracts.model_profiles import ModelRunSnapshot
from backend.contracts.modules.loop import RunInput
from backend.contracts.schemas.core import PortError
from backend.contracts.workbench import (
    WorkbenchInputRequestResponse,
    WorkbenchInputRequestView,
    WorkbenchResumeRequest,
    WorkbenchRunCommandResponse,
    WorkbenchRunControlRequest,
    WorkbenchSnapshotResponse,
    WorkbenchSteerRequest,
    WorkbenchSubmitRunRequest,
)
from backend.core.deps import current_account, require_state, require_user
from backend.core.errors import AppError
from backend.domains.agent.scheduler import SchedulerCommandError
from backend.domains.workspace.run_projection import sync_run_to_ledger, workbench_run_view
from backend.domains.workspace.stream import ndjson_event_stream

router = APIRouter(prefix="/workspace", tags=["workspace-runs"])


def _command_error(exc: SchedulerCommandError) -> AppError:
    msg = str(exc)
    if "not found" in msg:
        return AppError("run_not_found", msg, status_code=404)
    if msg in {"session_has_active_run", "input_request_not_pending", "run_not_waiting_user"} or "not pending" in msg or "already" in msg:
        return AppError(msg.replace(" ", "_"), msg, status_code=409)
    return AppError(msg.replace(" ", "_"), msg, status_code=400)


def _require_conv_owner(request: Request, conversation_id: str, principal, *, include_archived: bool = False):
    ws = require_state(request, "workspace_service")
    return ws.get(account_id=principal.id, conversation_id=conversation_id, include_archived=include_archived)


def _resolve_run_facts(request: Request, principal, raw_facts: dict | None, mode: str) -> dict:
    facts = dict(raw_facts) if isinstance(raw_facts, dict) else {}
    facts["task_mode"] = mode
    prefs = getattr(request.app.state, "account_preference_service", None)
    if prefs is not None:
        mem = prefs.active_memory(principal.id)
        if mem:
            facts["user_memory"] = mem
        else:
            facts.pop("user_memory", None)
    skill_svc = getattr(request.app.state, "skill_service", None)
    if skill_svc is not None:
        return skill_svc.resolve_skill_context(principal.id, facts)
    return facts


def _resolve_model_for_run(request: Request, principal, model_profile_id: str | None, thinking_mode: str | None):
    catalog_svc = require_state(request, "model_catalog_service")
    runtime_dir = catalog_svc.runtime_directory
    from backend.adapters.llm.registry import ModelRegistry

    settings = require_state(request, "settings")
    registry = ModelRegistry(settings, directory=runtime_dir)
    if model_profile_id:
        try:
            rev = registry.resolve(model_profile_id)
        except PortError:
            raise AppError("model_profile_invalid", status_code=422) from None
        profile = rev.profile
        if not catalog_svc.can_access_profile(account_id=principal.id, account_role=principal.role, profile_id=profile.profile_id):
            raise AppError("model_not_permitted", status_code=403)
        if not profile.available:
            raise AppError("model_profile_unavailable", status_code=409)
    else:
        revs = catalog_svc._filter_revisions(account_id=principal.id, account_role=principal.role, revisions=runtime_dir.list_current())
        if not revs:
            raise AppError("model_profile_unavailable", status_code=409)
        cat = registry.catalog_view(profiles=[r.profile for r in revs])
        try:
            profile = registry.get(cat.default_profile_id)
        except PortError:
            raise AppError("model_profile_invalid", status_code=422) from None
    selected_thinking = thinking_mode or profile.default_thinking_mode
    if selected_thinking not in profile.thinking_modes:
        raise AppError("thinking_mode_unsupported", status_code=422)
    snapshot = ModelRunSnapshot(
        profile_id=profile.profile_id, provider=profile.provider, provider_revision_id=profile.provider_revision_id,
        profile_revision_id=profile.profile_revision_id, profile_revision=profile.revision, model_id=profile.model_id,
        protocol=profile.protocol, thinking_mode=selected_thinking, context_tokens=profile.context_tokens,
        max_generation_tokens=profile.max_generation_tokens, capabilities=profile.capabilities, checked_on=profile.checked_on,
    )
    return profile.profile_id, selected_thinking, snapshot


def _resolve_material_ids(request: Request, principal, conversation_id: str, ids: list[str]) -> None:
    if ids:
        require_state(request, "material_service").resolve(
            account_id=principal.id, session_id=conversation_id, conversation_id=conversation_id, material_ids=ids
        )


def _sync(request: Request, principal, run) -> None:
    ws = require_state(request, "workspace_service")
    sync_run_to_ledger(ws, account_id=principal.id, run=run)


@router.post("/conversations/{conversation_id}/runs", response_model=WorkbenchRunCommandResponse)
async def submit_run(conversation_id: str, body: WorkbenchSubmitRunRequest, request: Request, principal=Depends(require_user)):
    conv = _require_conv_owner(request, conversation_id, principal)
    if body.conversation_id != conversation_id:
        raise AppError("conversation_id_mismatch", status_code=400)
    if body.dispatch_mode == "resume":
        if not body.target_run_id or not body.request_id:
            raise AppError("request_id_required", status_code=400)
        return await resume_run(
            body.target_run_id,
            WorkbenchResumeRequest(conversation_id=conversation_id, request_id=body.request_id, answer=body.answer, attached_material_ids=body.attached_material_ids),
            request, principal,
        )
    if body.dispatch_mode in {"queue", "steer"} and not body.text.strip():
        raise AppError("text_required", status_code=422)
    if body.dispatch_mode == "queue" and not body.client_request_id:
        raise AppError("client_request_id_required", status_code=422)

    ws = require_state(request, "workspace_service")
    coordinator = require_state(request, "run_coordinator")
    run_facts = _resolve_run_facts(request, principal, body.facts, conv.mode)
    pid, thinking, snap = _resolve_model_for_run(request, principal, body.model_profile_id, body.thinking_mode)

    if body.dispatch_mode == "steer":
        if not body.target_run_id:
            raise AppError("target_run_id_required", status_code=400)
        _resolve_material_ids(request, principal, conversation_id, list(body.attached_material_ids))
        mat_ids = list(body.material_ids) or ws.list_conversation_material_ids(account_id=principal.id, conversation_id=conversation_id)
        _resolve_material_ids(request, principal, conversation_id, mat_ids)
        try:
            _, run = await coordinator.steer(
                session_id=conversation_id, run_id=body.target_run_id,
                payload=RunInput(text=body.text, mode=conv.mode, facts=run_facts, constraints=body.constraints, material_ids=mat_ids, attached_material_ids=body.attached_material_ids),
            )
        except SchedulerCommandError as exc:
            raise _command_error(exc) from exc
        _sync(request, principal, run)
        return WorkbenchRunCommandResponse(run=workbench_run_view(run))

    _resolve_material_ids(request, principal, conversation_id, list(body.attached_material_ids))
    mat_ids = list(body.material_ids) or ws.list_conversation_material_ids(account_id=principal.id, conversation_id=conversation_id)
    _resolve_material_ids(request, principal, conversation_id, mat_ids)
    try:
        _, run = await coordinator.submit(
            session_id=conversation_id, conversation_id=conversation_id, account_id=principal.id,
            client_request_id=body.client_request_id, retry_of_run_id=body.retry_of_run_id,
            payload=RunInput(
                text=body.text, mode=conv.mode, thinking_mode=thinking, model_profile_id=pid,
                model_snapshot=snap, facts=run_facts, constraints=body.constraints,
                material_ids=mat_ids, attached_material_ids=body.attached_material_ids,
            ),
        )
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    _sync(request, principal, run)
    return WorkbenchRunCommandResponse(run=workbench_run_view(run))


@router.get("/conversations/{conversation_id}/snapshot", response_model=WorkbenchSnapshotResponse)
async def get_snapshot(conversation_id: str, request: Request, principal=Depends(require_user)):
    _require_conv_owner(request, conversation_id, principal, include_archived=True)
    coordinator = require_state(request, "run_coordinator")
    hub = getattr(request.app.state, "event_hub", None)
    try:
        snapshot = await coordinator.session(session_id=conversation_id)
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    views = []
    for run in snapshot.runs:
        _sync(request, principal, run)
        events = [e.model_dump(mode="json") for e in hub.stream_events_since(run_id=run.run_id)] if hub else None
        views.append(workbench_run_view(run, stream_events=events))
    return WorkbenchSnapshotResponse(
        conversation_id=conversation_id, status=snapshot.status, active_run_id=snapshot.active_run_id,
        queued_run_ids=snapshot.queued_run_ids, waiting_run_ids=snapshot.waiting_run_ids, runs=views,
    )


@router.get("/runs/{run_id}", response_model=WorkbenchRunCommandResponse)
async def get_run(run_id: str, request: Request, conversation_id: str = Query(min_length=1), principal=Depends(require_user)):
    _require_conv_owner(request, conversation_id, principal, include_archived=True)
    try:
        run = await require_state(request, "run_coordinator").run(session_id=conversation_id, run_id=run_id)
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    if run.account_id != principal.id:
        raise AppError("run_not_found", status_code=404)
    _sync(request, principal, run)
    hub = getattr(request.app.state, "event_hub", None)
    events = [e.model_dump(mode="json") for e in hub.stream_events_since(run_id=run.run_id)] if hub else None
    return WorkbenchRunCommandResponse(run=workbench_run_view(run, stream_events=events))


@router.get("/runs/{run_id}/artifacts/{artifact_id}")
async def download_artifact(run_id: str, artifact_id: str, request: Request, conversation_id: str = Query(min_length=1), principal=Depends(require_user)):
    _require_conv_owner(request, conversation_id, principal, include_archived=True)
    settings = require_state(request, "settings")
    try:
        run = await require_state(request, "run_coordinator").run(session_id=conversation_id, run_id=run_id)
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    if run.account_id != principal.id or run.conversation_id != conversation_id or run.status not in {"succeeded", "paused", "failed"}:
        raise AppError("artifact_not_found", status_code=404)
    raw = run.execution_state.get("artifacts", []) if isinstance(run.execution_state, dict) else []
    selected = next((i for i in raw if isinstance(i, dict) and i.get("artifact_id") == artifact_id), None)
    rel = selected.get("relative_path") if selected else None
    if not isinstance(rel, str) or not rel:
        raise AppError("artifact_not_found", status_code=404)
    root = Path(settings.execution.workspace_root)
    ws_root = ((BACKEND_ROOT.parent / root) if not root.is_absolute() else root).resolve() / principal.id / conversation_id
    target = (ws_root / rel).resolve()
    if ws_root != target and ws_root not in target.parents or not target.is_file():
        raise AppError("artifact_not_found", status_code=404)
    expected_size = int(selected.get("size_bytes", -1))
    if expected_size >= 0 and target.stat().st_size != expected_size:
        raise AppError("artifact_not_found", status_code=404)
    expected_sha = str(selected.get("sha256") or "")
    if expected_sha:
        digest = hashlib.sha256()
        with target.open("rb") as s:
            for block in iter(lambda: s.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected_sha:
            raise AppError("artifact_not_found", status_code=404)
    return FileResponse(target, media_type=selected.get("media_type") or "application/octet-stream", filename=selected.get("name") or target.name)


@router.get("/runs/{run_id}/input-requests/{request_id}", response_model=WorkbenchInputRequestResponse)
async def get_input_request(run_id: str, request_id: str, request: Request, conversation_id: str = Query(min_length=1), principal=Depends(require_user)):
    _require_conv_owner(request, conversation_id, principal)
    try:
        item = await require_state(request, "run_coordinator").request(session_id=conversation_id, request_id=request_id)
        if item.run_id != run_id:
            raise SchedulerCommandError("input request not found")
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    return WorkbenchInputRequestResponse(
        request=WorkbenchInputRequestView(
            request_id=item.request_id, run_id=item.run_id, kind=item.kind, question=item.question,
            options=[o.model_dump(mode="json") for o in item.options],
            questions=[q.model_dump(mode="json") for q in getattr(item, "questions", [])],
            allow_free_text=item.allow_free_text, required=item.required, status=item.status, answer=item.answer,
        )
    )


@router.post("/runs/{run_id}/resume", response_model=WorkbenchRunCommandResponse)
async def resume_run(run_id: str, body: WorkbenchResumeRequest, request: Request, principal=Depends(require_user)):
    _require_conv_owner(request, body.conversation_id, principal)
    coordinator = require_state(request, "run_coordinator")
    try:
        cur = await coordinator.run(session_id=body.conversation_id, run_id=run_id)
        pending = await coordinator.request(session_id=body.conversation_id, request_id=body.request_id)
        if pending.run_id != run_id:
            raise SchedulerCommandError("input request not found")
        if cur.status != "waiting_user" or pending.status != "pending":
            raise SchedulerCommandError("input request is not pending")
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    original = RunInput.model_validate(cur.payload)
    payload: RunInput | None = None
    if body.attached_material_ids:
        ids = list(dict.fromkeys(original.material_ids + body.attached_material_ids))
        _resolve_material_ids(request, principal, body.conversation_id, ids)
        original = original.model_copy(update={"material_ids": ids, "attached_material_ids": list(dict.fromkeys(original.attached_material_ids + body.attached_material_ids))})
        payload = original
    answer = body.answer
    if pending.kind == "mode_upgrade":
        if answer not in ("keep_chat", "upgrade_work"):
            raise AppError("explicit_mode_choice_required", status_code=422)
        if answer == "keep_chat":
            facts = {**original.facts, "mode_upgrade_declined": True}
            constraints = list(dict.fromkeys([*original.constraints, "用户确认保持只读聊天模式：不使用文件写入或编译工具，请在核实证据后直接在对话正文中交付完整内容。"]))
            payload = original.model_copy(update={"facts": facts, "constraints": constraints})
            answer = "保持聊天模式，直接输出完整文本正文。"
        else:
            facts = {**original.facts, "task_mode": "work"}
            facts.pop("mode_upgrade_declined", None)
            payload = original.model_copy(update={"mode": "work", "facts": facts})
            answer = "已确认升级当前会话为工作模式，请继续执行并交付所需文件。"
        if body.guidance and body.guidance.strip():
            answer += f"\n用户补充要求：{body.guidance.strip()}"
    try:
        _, run = await coordinator.resume(session_id=body.conversation_id, run_id=run_id, request_id=body.request_id, answer=answer, payload=payload)
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    _sync(request, principal, run)
    return WorkbenchRunCommandResponse(run=workbench_run_view(run))


@router.post("/runs/{run_id}/continue", response_model=WorkbenchRunCommandResponse)
async def continue_run(run_id: str, body: WorkbenchRunControlRequest, request: Request, principal=Depends(require_user)):
    _require_conv_owner(request, body.conversation_id, principal)
    coordinator = require_state(request, "run_coordinator")
    payload = None
    if body.attached_material_ids:
        cur = await coordinator.run(session_id=body.conversation_id, run_id=run_id)
        orig = RunInput.model_validate(cur.payload)
        ids = list(dict.fromkeys(orig.material_ids + body.attached_material_ids))
        _resolve_material_ids(request, principal, body.conversation_id, ids)
        payload = orig.model_copy(update={"material_ids": ids, "attached_material_ids": list(dict.fromkeys(orig.attached_material_ids + body.attached_material_ids))})
    try:
        _, run = await coordinator.continue_run(session_id=body.conversation_id, run_id=run_id, guidance=body.guidance, payload=payload)
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    _sync(request, principal, run)
    return WorkbenchRunCommandResponse(run=workbench_run_view(run))


@router.post("/runs/{run_id}/steer", response_model=WorkbenchRunCommandResponse)
async def steer_run(run_id: str, body: WorkbenchSteerRequest, request: Request, principal=Depends(require_user)):
    conv = _require_conv_owner(request, body.conversation_id, principal)
    ws = require_state(request, "workspace_service")
    ids = list(dict.fromkeys((list(body.material_ids) or ws.list_conversation_material_ids(account_id=principal.id, conversation_id=body.conversation_id)) + body.attached_material_ids))
    _resolve_material_ids(request, principal, body.conversation_id, ids)
    facts = _resolve_run_facts(request, principal, body.facts, conv.mode)
    try:
        _, run = await require_state(request, "run_coordinator").steer(
            session_id=body.conversation_id, run_id=run_id,
            payload=RunInput(text=body.text, mode=conv.mode, facts=facts, constraints=body.constraints, material_ids=ids, attached_material_ids=body.attached_material_ids),
        )
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    _sync(request, principal, run)
    return WorkbenchRunCommandResponse(run=workbench_run_view(run))


async def _pause_or_cancel(run_id: str, body: WorkbenchRunControlRequest, request: Request, principal, *, cancel: bool):
    _require_conv_owner(request, body.conversation_id, principal)
    coordinator = require_state(request, "run_coordinator")
    hub = getattr(request.app.state, "event_hub", None)
    try:
        action = coordinator.cancel if cancel else coordinator.pause
        _, run = await action(session_id=body.conversation_id, run_id=run_id)
        if hub is not None and not run.partial_output:
            partial = visible_text(hub.stream_events_since(run_id=run_id))
            if partial:
                run = await coordinator.set_partial(session_id=body.conversation_id, run_id=run_id, partial_output=partial)
    except SchedulerCommandError as exc:
        raise _command_error(exc) from exc
    _sync(request, principal, run)
    return WorkbenchRunCommandResponse(run=workbench_run_view(run))


@router.post("/runs/{run_id}/pause", response_model=WorkbenchRunCommandResponse)
async def pause_run(run_id: str, body: WorkbenchRunControlRequest, request: Request, principal=Depends(require_user)):
    return await _pause_or_cancel(run_id, body, request, principal, cancel=False)


@router.post("/runs/{run_id}/cancel", response_model=WorkbenchRunCommandResponse)
async def cancel_run(run_id: str, body: WorkbenchRunControlRequest, request: Request, principal=Depends(require_user)):
    return await _pause_or_cancel(run_id, body, request, principal, cancel=True)


@router.get("/conversations/{conversation_id}/events")
async def stream_events(
    conversation_id: str, request: Request,
    run_id: str = Query(min_length=1), after_sequence: int = Query(default=0, ge=0),
    timeout_seconds: float = Query(default=120.0, gt=0, le=600),
    authorization: str | None = Header(default=None), principal=Depends(require_user),
):
    _require_conv_owner(request, conversation_id, principal, include_archived=True)
    coordinator = require_state(request, "run_coordinator")
    hub = require_state(request, "event_hub")
    try:
        heartbeat = float(os.environ.get("ZHOUXU_STREAM_HEARTBEAT_SECONDS", "25"))
    except ValueError:
        heartbeat = 25.0

    def is_authorized() -> bool:
        try:
            return current_account(request, authorization) is not None
        except AppError:
            return False

    async def get_run():
        try:
            r = await coordinator.run(session_id=conversation_id, run_id=run_id)
            return r if r.account_id == principal.id else None
        except SchedulerCommandError as exc:
            logging.getLogger(__name__).debug("stream_run_lookup_unavailable run_id=%s detail=%s", run_id, exc)
            return None

    return StreamingResponse(
        ndjson_event_stream(
            request=request, run_id=run_id, after_sequence=after_sequence, timeout_seconds=timeout_seconds,
            heartbeat_seconds=heartbeat, conversation_id=conversation_id, hub=hub, get_run=get_run, sync_run=lambda r: _sync(request, principal, r),
            to_run_view=lambda r: workbench_run_view(r).model_dump(mode="json"), is_authorized=is_authorized,
        ),
        media_type="application/x-ndjson",
    )
