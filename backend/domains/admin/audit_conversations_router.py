"""Admin audit logs, account conversations inspection, source viewer, and artifact download router."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse

from backend.adapters.storage.audit import add_audit_event
from backend.config.settings import BACKEND_ROOT
from backend.contracts.admin import (
    AdminAuditResponse,
    AdminAuditView,
    AdminConversationDetailResponse,
    AdminConversationListResponse,
)
from backend.contracts.admin_tool_usage import AdminToolUsageResponse
from backend.contracts.workbench import WorkspacePassageListResponse, WorkspacePassageView, WorkspaceSourceResponse
from backend.core.deps import require_admin, require_state
from backend.core.errors import AppError

router = APIRouter(prefix="/admin", tags=["admin-audit-conversations"])


@router.get("/audit/summary")
async def admin_audit_summary(request: Request, _principal=Depends(require_admin)):
    return require_state(request, "admin_accounts_service").audit_summary()


@router.get("/audit", response_model=AdminAuditResponse)
async def admin_audit(
    request: Request,
    principal=Depends(require_admin),
    category: str | None = Query(default=None),
    outcome: str | None = Query(default=None),
    q: str = Query(default="", max_length=200),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
):
    page = require_state(request, "admin_accounts_service").query_audit(
        category=category, outcome=outcome, query=q, cursor=cursor, limit=limit, actor_id=principal.id
    )
    return AdminAuditResponse(
        events=[AdminAuditView(**item) for item in page["events"]],
        category_counts=page["category_counts"],
        next_cursor=page["next_cursor"],
    )


@router.get("/accounts/{account_id}/conversations", response_model=AdminConversationListResponse)
async def admin_account_conversations(
    account_id: str,
    request: Request,
    principal=Depends(require_admin),
    q: str = Query(default="", max_length=200),
    mode: str | None = Query(default=None),
    archived: bool | None = Query(default=None),
    status: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
):
    res = require_state(request, "admin_conversation_service").list_conversations(
        account_id=account_id, actor_id=principal.id, query=q, mode=mode,
        archived=archived, status=status, cursor=cursor, limit=limit,
    )
    return AdminConversationListResponse(**res)


@router.get("/accounts/{account_id}/conversations/{conversation_id}", response_model=AdminConversationDetailResponse)
async def admin_account_conversation_detail(
    account_id: str,
    conversation_id: str,
    request: Request,
    principal=Depends(require_admin),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
):
    res = require_state(request, "admin_conversation_service").conversation_detail(
        actor_id=principal.id, account_id=account_id, conversation_id=conversation_id,
        cursor=cursor, limit=limit, request_id=request.headers.get("x-request-id"),
    )
    return AdminConversationDetailResponse(**res)


@router.get("/accounts/{account_id}/conversations/{conversation_id}/tool-usage", response_model=AdminToolUsageResponse)
async def admin_conversation_tool_usage(account_id: str, conversation_id: str, request: Request, _principal=Depends(require_admin)):
    res = await asyncio.to_thread(
        require_state(request, "admin_tool_usage_service").tool_usage, account_id=account_id, conversation_id=conversation_id
    )
    return AdminToolUsageResponse(**res)


@router.get("/sources/{source_id}", response_model=WorkspaceSourceResponse)
async def admin_source_document(source_id: str, request: Request, _principal=Depends(require_admin)):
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


@router.get("/materials/{material_id}/passages", response_model=WorkspacePassageListResponse)
async def admin_material_passages(
    material_id: str, request: Request,
    cursor: str | None = Query(default=None, max_length=1024),
    _principal=Depends(require_admin),
):
    from backend.adapters.parsing.read_view import read_view
    from backend.adapters.parsing.registry import MaterialParserRegistry
    from backend.contracts.modules.materials import MaterialReadInput
    from backend.contracts.schemas.core import PortError

    settings = require_state(request, "settings")
    _, mat_input = require_state(request, "material_service").resolve_for_admin(material_id=material_id)
    parser_reg = getattr(request.app.state, "material_parser_registry", None) or MaterialParserRegistry(settings.materials)
    try:
        parsed = await asyncio.to_thread(parser_reg.parse, mat_input)
    except PortError as exc:
        raise AppError(exc.error.code, exc.error.message, status_code=422) from None
    view = read_view(parsed, MaterialReadInput(material_id=material_id, cursor=cursor), limit=settings.materials.read_chars, overview_limit=settings.materials.overview_units)
    if view.status == "invalid_cursor":
        raise AppError("material_cursor_expired_or_invalid", status_code=409)
    return WorkspacePassageListResponse(
        chunks=[WorkspacePassageView(id=u.unit_id, ordinal=u.order + 1, locator=u.locator.label or u.locator.value, heading_path=u.metadata.get("heading_path"), text=u.text) for u in view.units],
        next_cursor=view.next_cursor, truncated=view.truncated, parse_status=parsed.manifest.status, complete=parsed.manifest.complete, notices=view.notices,
    )


@router.get("/materials/{material_id}/download")
async def admin_material_download(material_id: str, request: Request, inline: bool = Query(default=False), principal=Depends(require_admin)):
    rec, mat_input = require_state(request, "material_service").resolve_for_admin(material_id=material_id)
    with require_state(request, "database").session() as session:
        add_audit_event(session, actor_id=principal.id, target_account_id=rec.account_id, action="material.downloaded", resource_type="material", resource_id=material_id, details={"filename": rec.filename, "inline": inline})
        session.commit()
    if inline:
        return FileResponse(Path(mat_input.uri), media_type=rec.media_type or "application/octet-stream")
    return FileResponse(Path(mat_input.uri), media_type=rec.media_type or "application/octet-stream", filename=rec.filename)


@router.get("/accounts/{account_id}/conversations/{conversation_id}/runs/{run_id}/artifacts/{artifact_id}")
async def admin_artifact_download(account_id: str, conversation_id: str, run_id: str, artifact_id: str, request: Request, principal=Depends(require_admin)):
    selected = require_state(request, "admin_conversation_service").resolve_run_artifact(account_id=account_id, conversation_id=conversation_id, run_id=run_id, artifact_id=artifact_id)
    settings = require_state(request, "settings")
    root = Path(settings.execution.workspace_root)
    ws_root = ((BACKEND_ROOT.parent / root) if not root.is_absolute() else root).resolve() / account_id / conversation_id
    target = (ws_root / str(selected["relative_path"])).resolve()
    if ws_root != target and ws_root not in target.parents or not target.is_file():
        raise AppError("artifact_not_found", status_code=404)
    exp_size = int(selected.get("size_bytes", -1))
    if exp_size >= 0 and target.stat().st_size != exp_size:
        raise AppError("artifact_not_found", status_code=404)
    exp_sha = str(selected.get("sha256") or "")
    if exp_sha:
        digest = hashlib.sha256()
        with target.open("rb") as s:
            for block in iter(lambda: s.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != exp_sha:
            raise AppError("artifact_not_found", status_code=404)
    with require_state(request, "database").session() as session:
        add_audit_event(session, actor_id=principal.id, target_account_id=account_id, action="artifact.downloaded", resource_type="artifact", resource_id=artifact_id, details={"name": selected.get("name"), "run_id": run_id})
        session.commit()
    return FileResponse(target, media_type=selected.get("media_type") or "application/octet-stream", filename=selected.get("name") or target.name)
