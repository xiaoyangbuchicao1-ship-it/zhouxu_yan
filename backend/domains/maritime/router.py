"""Authenticated maritime routes (/maritime/*)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from time import perf_counter
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.adapters.storage import metrics_proxy as telemetry
from backend.core.deps import require_state, require_user
from backend.core.errors import AppError
from backend.domains.agent.scheduler import SchedulerCommandError
from backend.skills.packages import MAX_UPLOAD_BYTES

router = APIRouter(prefix="/maritime", tags=["maritime"])


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=2, max_length=500)
    kind: Literal["laws", "cases", "information_cards"] = "laws"
    current_only: bool = True
    limit: int = Field(default=8, ge=1, le=10)


async def _authorized_artifact(request: Request, user, run_id: str, artifact_id: str, conversation_id: str):
    settings = require_state(request, "settings")
    coordinator = require_state(request, "run_coordinator")
    try:
        run = await coordinator.scheduler.get_run(session_id=conversation_id, run_id=run_id)
    except SchedulerCommandError:
        raise AppError("run_not_found", status_code=404) from None
    if run.account_id != user.id or run.conversation_id != conversation_id or run.status not in {"succeeded", "cancelled", "failed"}:
        raise AppError("run_not_found", status_code=404)
    raw = run.execution_state.get("artifacts", []) if isinstance(run.execution_state, dict) else []
    selected = next((i for i in raw if isinstance(i, dict) and i.get("artifact_id") == artifact_id), None)
    rel = selected.get("relative_path") if selected else None
    if not isinstance(rel, str) or not rel:
        raise AppError("file_not_found", status_code=404)
    root = Path(settings.execution.workspace_root)
    if not root.is_absolute():
        from backend.config.settings import BACKEND_ROOT
        root = BACKEND_ROOT.parent / root
    ws_root = (root / user.id / conversation_id).resolve()
    target = (ws_root / rel).resolve()
    if ws_root != target and ws_root not in target.parents:
        raise AppError("file_not_found", status_code=404)
    try:
        st = target.stat()
        if not target.is_file() or int(selected.get("size_bytes", -1)) != st.st_size:
            raise AppError("file_not_found", status_code=404)
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != str(selected.get("sha256") or ""):
            raise AppError("file_not_found", status_code=404)
    except (OSError, ValueError):
        raise AppError("file_not_found", status_code=404) from None
    return run, selected, target


def _safe_file_response(target: Path, metadata: dict, *, default_mime: str = "application/octet-stream") -> FileResponse:
    return FileResponse(
        target,
        media_type=metadata.get("media_type", default_mime),
        filename=metadata["name"],
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.get("/runs/{run_id}/deliverables")
async def deliverables(run_id: str, conversation_id: str, request: Request, user=Depends(require_user)):
    coordinator = require_state(request, "run_coordinator")
    try:
        run = await coordinator.scheduler.get_run(session_id=conversation_id, run_id=run_id)
    except SchedulerCommandError:
        raise AppError("run_not_found", status_code=404) from None
    if run.account_id != user.id or run.conversation_id != conversation_id:
        raise AppError("run_not_found", status_code=404)
    raw = run.execution_state.get("artifacts", []) if isinstance(run.execution_state, dict) else []
    files = [
        {
            "id": item["artifact_id"], "name": item["name"], "size": item["size_bytes"],
            "sha256": item["sha256"], "kind": item.get("kind", "file"),
            "preview_artifact_id": item.get("preview_artifact_id"),
        }
        for item in raw
        if isinstance(item, dict) and item.get("artifact_id") and item.get("kind") != "preview"
    ]
    return {"files": files}


@router.get("/runs/{run_id}/files/{artifact_id}")
async def task_file(run_id: str, artifact_id: str, conversation_id: str, request: Request, user=Depends(require_user)):
    _, metadata, target = await _authorized_artifact(request, user, run_id, artifact_id, conversation_id)
    return _safe_file_response(target, metadata)


@router.get("/runs/{run_id}/files/{artifact_id}/preview")
async def task_file_preview(run_id: str, artifact_id: str, conversation_id: str, request: Request, user=Depends(require_user)):
    _, metadata, target = await _authorized_artifact(request, user, run_id, artifact_id, conversation_id)
    preview_id = metadata.get("preview_artifact_id")
    if preview_id:
        _, preview, preview_path = await _authorized_artifact(request, user, run_id, preview_id, conversation_id)
        return _safe_file_response(preview_path, preview, default_mime="application/pdf")
    if metadata.get("kind") == "preview" or Path(metadata["name"]).suffix.lower() != ".pdf":
        raise AppError("preview_type_not_supported", status_code=415)
    return _safe_file_response(target, {**metadata, "media_type": "application/pdf"}, default_mime="application/pdf")


@router.get("/skills")
def list_skills(request: Request, user=Depends(require_user)):
    return require_state(request, "skill_service").list_skills_for_account(user.id)


@router.post("/skills/import")
async def import_skill_package(request: Request, file: UploadFile = File(...), user=Depends(require_user)):
    svc = require_state(request, "skill_service")
    svc.require_upload_allowed(user.id)
    filename = file.filename or "skill.zip"
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise AppError("skill_package_too_large", "技能包不能超过 50 MB", status_code=413)
    return svc.import_skill_package(user.id, filename, data)


@router.get("/skills/{skill_id}/resources")
def skill_resource(
    skill_id: str,
    request: Request,
    path: str = Query(min_length=1, max_length=240),
    version: str | None = None,
    user=Depends(require_user),
):
    return require_state(request, "skill_service").skill_resource(user.id, skill_id, path, version)


@router.delete("/skills/{skill_id}")
def remove_skill(skill_id: str, request: Request, user=Depends(require_user)):
    return require_state(request, "skill_service").remove_skill(user.id, skill_id)


@router.get("/skills/{skill_id}")
def get_skill(skill_id: str, request: Request, version: str | None = None, user=Depends(require_user)):
    selected = require_state(request, "skill_service").get_skill(user.id, skill_id, version)
    return {**selected, "instructions": ""} if selected.get("owner_id") is None else selected


@router.post("/search")
async def search(body: SearchInput, request: Request, user=Depends(require_user)):
    svc = require_state(request, "search_service")
    started = perf_counter()
    outcome = "error"
    try:
        result = await svc.search(
            query=body.query, kind=body.kind, current_only=body.current_only, limit=body.limit
        )
        outcome = "ok" if result.get("items") else "empty"
        return result
    finally:
        telemetry.record_tool(
            tool="用户检索页",
            source={"laws": "laws", "cases": "cases", "information_cards": "papers"}[body.kind],
            outcome=outcome,
            duration_ms=int((perf_counter() - started) * 1000),
            account_id=user.id,
        )
