"""Workspace conversations, projects, sources, and materials HTTP router."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse

from backend.adapters.parsing.read_view import read_view
from backend.adapters.parsing.registry import MaterialParserRegistry
from backend.adapters.sandbox.purge import purge_conversation_files
from backend.adapters.search.sources import annotate_used_sources
from backend.adapters.storage.ops_config import load_ops_config
from backend.adapters.storage.orm_models import AccountCapabilityGrantModel
from backend.contracts.harness.artifacts import ArtifactReference
from backend.contracts.model_profiles import ModelRunSnapshot
from backend.contracts.modules.materials import MaterialReadInput
from backend.contracts.modules.sources import SourceReference
from backend.contracts.schemas.core import PortError
from backend.contracts.workbench import (
    CreateConversationRequest,
    CreateProjectRequest,
    MaterialUploadResponse,
    MoveConversationRequest,
    UpdateConversationRequest,
    UpdateProjectRequest,
    WorkspaceConversationDetailResponse,
    WorkspaceConversationListResponse,
    WorkspaceConversationResponse,
    WorkspaceMaterialListResponse,
    WorkspaceMessageView,
    WorkspacePassageListResponse,
    WorkspacePassageView,
    WorkspaceProjectListResponse,
    WorkspaceProjectView,
    WorkspaceSourceResponse,
)
from backend.core.deps import require_state, require_user
from backend.core.errors import AppError
from backend.domains.agent.recovery import recovery_for_state
from backend.domains.agent.scheduler import SchedulerCommandError
from backend.domains.workspace.run_projection import conversation_view, material_view, project_view

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/workspace", tags=["workspace"])
_INTERNAL_CONFIRMATIONS = {
    "已确认升级当前会话为工作模式，请继续执行并交付所需文件。",
    "保持聊天模式，直接输出完整文本正文。",
}


def _json_dict(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError as exc:
        logger.warning("malformed run JSON: %s", exc)
        return {}


def _prepare_upload_quota(request: Request, principal) -> int | None:
    db = require_state(request, "database")
    cfg = load_ops_config(db)
    quota_mb = cfg.material_quota_mb
    with db.session() as session:
        grant = session.get(AccountCapabilityGrantModel, principal.id)
        if grant is not None and grant.material_quota_mb is not None:
            quota_mb = int(grant.material_quota_mb)
    if quota_mb <= 0:
        return None
    return quota_mb * 1024 * 1024


@router.get("/conversations", response_model=WorkspaceConversationListResponse)
async def list_conversations(request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    return WorkspaceConversationListResponse(
        conversations=[conversation_view(conv, stats) for conv, stats in ws.list_with_activity(account_id=principal.id)]
    )


@router.post("/conversations", response_model=WorkspaceConversationResponse)
async def create_conversation(body: CreateConversationRequest, request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    conv = ws.create(account_id=principal.id, title=body.title, project_id=body.project_id, mode=body.mode)
    return WorkspaceConversationResponse(conversation=conversation_view(conv))


@router.get("/projects", response_model=WorkspaceProjectListResponse)
async def list_projects(request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    return WorkspaceProjectListResponse(projects=[project_view(p) for p in ws.list_projects(account_id=principal.id)])


@router.post("/projects", response_model=WorkspaceProjectView)
async def create_project(body: CreateProjectRequest, request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    return project_view(ws.create_project(account_id=principal.id, name=body.name))


@router.patch("/projects/{project_id}", response_model=WorkspaceProjectView)
async def update_project(project_id: str, body: UpdateProjectRequest, request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    return project_view(ws.update_project(account_id=principal.id, project_id=project_id, name=body.name))


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: str, request: Request, principal=Depends(require_user)):
    require_state(request, "workspace_service").delete_project(account_id=principal.id, project_id=project_id)
    return None


@router.put("/conversations/{conversation_id}/project", response_model=WorkspaceConversationResponse)
async def move_conversation_project(conversation_id: str, body: MoveConversationRequest, request: Request, principal=Depends(require_user)):
    conv = require_state(request, "workspace_service").move_project(account_id=principal.id, conversation_id=conversation_id, project_id=body.project_id)
    return WorkspaceConversationResponse(conversation=conversation_view(conv))


@router.patch("/conversations/{conversation_id}", response_model=WorkspaceConversationResponse)
async def update_conversation(conversation_id: str, body: UpdateConversationRequest, request: Request, principal=Depends(require_user)):
    conv = require_state(request, "workspace_service").update(account_id=principal.id, conversation_id=conversation_id, title=body.title, pinned=body.pinned, mode=body.mode)
    return WorkspaceConversationResponse(conversation=conversation_view(conv))


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: str, request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    settings = require_state(request, "settings")
    ws.delete(account_id=principal.id, conversation_id=conversation_id)
    coordinator = getattr(request.app.state, "run_coordinator", None)
    if coordinator is not None:
        try:
            run_ids = await coordinator.discard_session(session_id=conversation_id)
        except SchedulerCommandError:
            run_ids = []
        hub = getattr(request.app.state, "event_hub", None)
        if hub is not None and run_ids:
            hub.discard_runs(run_ids)
    purge_conversation_files(settings, principal.id, conversation_id)
    return None


@router.post("/conversations/{conversation_id}/archive", status_code=204)
async def archive_conversation(conversation_id: str, request: Request, principal=Depends(require_user)):
    require_state(request, "workspace_service").archive(account_id=principal.id, conversation_id=conversation_id)
    return None


@router.post("/conversations/{conversation_id}/restore", response_model=WorkspaceConversationResponse)
async def restore_conversation(conversation_id: str, request: Request, principal=Depends(require_user)):
    conv = require_state(request, "workspace_service").restore(account_id=principal.id, conversation_id=conversation_id)
    return WorkspaceConversationResponse(conversation=conversation_view(conv))


@router.get("/conversations/{conversation_id}", response_model=WorkspaceConversationDetailResponse)
async def conversation_detail(conversation_id: str, request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    conv = ws.get(account_id=principal.id, conversation_id=conversation_id, include_archived=True)
    runs = ws.list_runs(account_id=principal.id, conversation_id=conversation_id, include_archived=True)
    materials = ws.list_conversation_materials(account_id=principal.id, conversation_id=conversation_id, include_archived=True)
    owned = {item.id: item for item in ws.list_materials(account_id=principal.id)}
    messages: list[WorkspaceMessageView] = []
    for run in runs:
        payload = _json_dict(run.payload_json)
        progress = _json_dict(run.progress_json)
        comp = progress.get("context_compaction_count", 0)
        comp = comp if isinstance(comp, int) and comp >= 0 else 0
        visible = run.answer or run.partial_output
        annotated = annotate_used_sources(progress.get("source_refs") or [], visible) if isinstance(progress.get("source_refs"), list) else []
        run_sources: list[SourceReference] = []
        for item in annotated:
            try:
                run_sources.append(SourceReference.model_validate(item))
            except (TypeError, ValueError) as exc:
                logging.getLogger(__name__).warning("invalid_stored_source_ref run_id=%s err=%s", run.run_id, exc)
                continue
        run_artifacts: list[ArtifactReference] = []
        for item in progress.get("artifacts") or [] if isinstance(progress.get("artifacts"), list) else []:
            try:
                run_artifacts.append(ArtifactReference.model_validate(item))
            except (TypeError, ValueError) as exc:
                logging.getLogger(__name__).warning("invalid_stored_artifact_ref run_id=%s err=%s", run.run_id, exc)
                continue
        snap = ModelRunSnapshot.model_validate(payload["model_snapshot"]) if payload.get("model_snapshot") is not None else None
        guidance = progress.get("continuation_guidance") or []
        updates = [t for t in (payload.get("facts") or {}).get("user_answers", {}).values() if isinstance(t, str) and t not in _INTERNAL_CONFIRMATIONS]
        updates.extend(t for t in guidance if isinstance(t, str))
        attached_ids = payload.get("attached_material_ids") or []
        messages.append(
            WorkspaceMessageView(
                message_id=f"{run.run_id}:user", role="user", content=run.question, updates=list(dict.fromkeys(updates)),
                materials=[material_view(owned[k]) for k in attached_ids if k in owned],
                created_at=run.created_at, run_id=run.run_id, status=run.status, model_snapshot=snap, artifacts=run_artifacts,
            )
        )
        rec = recovery_for_state(status=run.status, error_code=run.error_code, partial_output=run.partial_output, execution_state=progress, retryable=False)
        if visible or run.status in {"failed", "cancelled", "paused"}:
            messages.append(
                WorkspaceMessageView(
                    message_id=f"{run.run_id}:assistant", role="assistant", content=visible or "",
                    created_at=run.completed_at or run.created_at, run_id=run.run_id, status=run.status,
                    model_snapshot=snap, error_code=None, recovery=rec, sources=run_sources,
                    artifacts=run_artifacts, context_compaction_count=comp,
                )
            )
    return WorkspaceConversationDetailResponse(conversation=conversation_view(conv, len(runs)), messages=messages, materials=[material_view(m) for m in materials])


@router.get("/sources/{source_id}", response_model=WorkspaceSourceResponse)
async def source_document(source_id: str, request: Request, _principal=Depends(require_user)):
    repo = require_state(request, "source_repository")
    try:
        doc = await asyncio.to_thread(repo.get, source_id)
    except ValueError as exc:
        raise AppError(str(exc), status_code=409) from None
    except OSError:
        raise AppError("paper_original_unavailable", status_code=503) from None
    if doc is None:
        raise AppError("source_not_found", status_code=404)
    return WorkspaceSourceResponse.model_validate(doc.model_dump(mode="json"))


@router.get("/sources/{source_id}/original")
async def paper_original(source_id: str, request: Request, sha256: str = Query(pattern=r"^[a-f0-9]{64}$"), _principal=Depends(require_user)):
    repo = require_state(request, "source_repository")
    try:
        orig = await asyncio.to_thread(repo.paper_file, source_id, sha256)
    except ValueError as exc:
        raise AppError(str(exc), status_code=409) from None
    except OSError:
        raise AppError("paper_original_unavailable", status_code=503) from None
    if orig is None:
        raise AppError("source_not_found", status_code=404)
    return FileResponse(orig.path, media_type="application/pdf", filename=orig.filename, content_disposition_type="inline", headers={"Cache-Control": "private, no-store", "ETag": f'"{orig.sha256}"'})


@router.get("/materials", response_model=WorkspaceMaterialListResponse)
async def list_workspace_materials(request: Request, principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    counts = ws.material_conversation_counts(account_id=principal.id)
    return WorkspaceMaterialListResponse(materials=[material_view(m, counts.get(m.id, 0)) for m in ws.list_materials(account_id=principal.id)])


@router.get("/materials/{material_id}/passages", response_model=WorkspacePassageListResponse)
async def preview_workspace_material(material_id: str, request: Request, cursor: str | None = Query(default=None, max_length=1024), principal=Depends(require_user)):
    materials = require_state(request, "material_service")
    settings = require_state(request, "settings")
    parser_reg = getattr(request.app.state, "material_parser_registry", None) or MaterialParserRegistry(settings.materials)
    materials.set_status(account_id=principal.id, material_id=material_id, status="parsing")
    inputs = materials.resolve(account_id=principal.id, session_id=principal.id, material_ids=[material_id])
    try:
        parsed = await asyncio.to_thread(parser_reg.parse, inputs[0])
    except PortError as exc:
        try:
            materials.set_status(account_id=principal.id, material_id=material_id, status="unsupported" if exc.error.code == "material_type_unsupported" else "failed")
        except AppError as status_exc:
            logger.warning("material status update failed: %s", status_exc.code)
        raise AppError(exc.error.code, exc.error.message, status_code=422) from None
    final_status = "failed" if parsed.manifest.status == "failed" else ("ready" if parsed.manifest.status in {"available", "partial"} else "unsupported")
    materials.set_status(account_id=principal.id, material_id=material_id, status=final_status)
    view = read_view(parsed, MaterialReadInput(material_id=material_id, cursor=cursor), limit=settings.materials.read_chars, overview_limit=settings.materials.overview_units)
    if view.status == "invalid_cursor":
        raise AppError("material_cursor_expired_or_invalid", status_code=409)
    return WorkspacePassageListResponse(
        chunks=[WorkspacePassageView(id=u.unit_id, ordinal=u.order + 1, locator=u.locator.label or u.locator.value, heading_path=u.metadata.get("heading_path"), text=u.text) for u in view.units],
        next_cursor=view.next_cursor, truncated=view.truncated, parse_status=parsed.manifest.status, complete=parsed.manifest.complete, notices=view.notices,
    )


@router.post("/materials", response_model=MaterialUploadResponse)
async def upload_library_material(request: Request, file: UploadFile = File(...), conversation_id: str | None = Form(default=None), principal=Depends(require_user)):
    materials = require_state(request, "material_service")
    settings = require_state(request, "settings")
    ws = require_state(request, "workspace_service")
    quota = _prepare_upload_quota(request, principal)
    content = await file.read(settings.materials.max_file_bytes + 1)
    try:
        mat = materials.upload(account_id=principal.id, session_id=principal.id, filename=file.filename or "", media_type=file.content_type, content=content, quota_bytes=quota)
        if conversation_id:
            ws.bind_material(account_id=principal.id, conversation_id=conversation_id, material_id=mat.material_id)
    finally:
        await file.close()
    return MaterialUploadResponse(material=mat)


@router.get("/materials/{material_id}/download")
async def download_workspace_material(material_id: str, request: Request, inline: bool = Query(default=False), principal=Depends(require_user)):
    rec, mat_input = require_state(request, "material_service").resolve_for_account(account_id=principal.id, material_id=material_id)
    media_type = (rec.media_type or "application/octet-stream").split(";", 1)[0].strip().lower()
    safe_inline_types = {"application/pdf", "image/png", "image/jpeg", "image/webp", "image/gif"}
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox",
    }
    if inline and media_type in safe_inline_types:
        return FileResponse(
            Path(mat_input.uri),
            media_type=media_type,
            content_disposition_type="inline",
            headers=headers,
        )
    return FileResponse(
        Path(mat_input.uri),
        media_type=media_type,
        filename=rec.filename,
        headers=headers,
    )


@router.delete("/materials/{material_id}", status_code=204)
async def delete_library_material(material_id: str, request: Request, principal=Depends(require_user)):
    require_state(request, "material_service").delete_account_material(account_id=principal.id, material_id=material_id)
    return None


@router.post("/conversations/{conversation_id}/materials", response_model=MaterialUploadResponse)
async def upload_workspace_material(conversation_id: str, request: Request, file: UploadFile = File(...), principal=Depends(require_user)):
    ws = require_state(request, "workspace_service")
    ws.get(account_id=principal.id, conversation_id=conversation_id)
    materials = require_state(request, "material_service")
    settings = require_state(request, "settings")
    quota = _prepare_upload_quota(request, principal)
    content = await file.read(settings.materials.max_file_bytes + 1)
    try:
        mat = materials.upload(account_id=principal.id, session_id=principal.id, filename=file.filename or "", media_type=file.content_type, content=content, quota_bytes=quota)
        ws.bind_material(account_id=principal.id, conversation_id=conversation_id, material_id=mat.material_id)
    finally:
        await file.close()
    return MaterialUploadResponse(material=mat)


@router.delete("/conversations/{conversation_id}/materials/{material_id}", status_code=204)
async def unbind_workspace_material(conversation_id: str, material_id: str, request: Request, principal=Depends(require_user)):
    require_state(request, "workspace_service").unbind_material(account_id=principal.id, conversation_id=conversation_id, material_id=material_id)
    return None


@router.put("/conversations/{conversation_id}/materials/{material_id}", status_code=204)
async def bind_workspace_material(conversation_id: str, material_id: str, request: Request, principal=Depends(require_user)):
    require_state(request, "workspace_service").bind_material(account_id=principal.id, conversation_id=conversation_id, material_id=material_id)
    return None


@router.get("/conversations/{conversation_id}/materials", response_model=WorkspaceMaterialListResponse)
async def list_conversation_materials(conversation_id: str, request: Request, principal=Depends(require_user)):
    mats = require_state(request, "workspace_service").list_conversation_materials(account_id=principal.id, conversation_id=conversation_id)
    return WorkspaceMaterialListResponse(materials=[material_view(m) for m in mats])
