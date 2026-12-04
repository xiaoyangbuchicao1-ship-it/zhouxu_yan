"""Admin core router: overview, accounts, capabilities, skills, tools, data, ops, health, metrics."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse

from backend.adapters.sandbox.purge import purge_account_files, purge_material_files
from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.ops_config import load_ops_config
from backend.contracts.admin import (
    AdminAccountAliasUpdateRequest,
    AdminAccountsResponse,
    AdminAccountUpdateRequest,
    AdminAccountView,
    AdminCapabilitiesResponse,
    AdminCapabilityUpdateRequest,
    AdminCapabilityView,
    AdminEmailTestRequest,
    AdminEmailTestResponse,
    AdminOpsSettingsUpdateRequest,
    AdminOpsSettingsView,
    AdminOverviewResponse,
    AdminOverviewView,
    AdminResourceHealthResponse,
    AdminRuntimeHealthResponse,
    AdminSkillsResponse,
    AdminSystemMetricsResponse,
)
from backend.core.deps import require_admin, require_state
from backend.core.errors import AppError
from backend.domains.admin.metrics_service import build_data_catalog, build_tools_catalog, elastic_storage_status
from backend.domains.agent.scheduler import SchedulerCommandError

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/overview", response_model=AdminOverviewResponse)
async def admin_overview(request: Request, _principal=Depends(require_admin)):
    accounts_svc = require_state(request, "admin_accounts_service")
    ops_svc = require_state(request, "admin_ops_service")
    return AdminOverviewResponse(overview=AdminOverviewView(**accounts_svc.overview_counts(), **ops_svc.attention_summary()))


@router.delete("/tasks/{run_id}")
async def admin_delete_task(run_id: str, request: Request, principal=Depends(require_admin)):
    deleted = require_state(request, "admin_ops_service").delete_task(actor_id=principal.id, run_id=run_id)
    coord = getattr(request.app.state, "run_coordinator", None)
    hub = getattr(request.app.state, "event_hub", None)
    if coord is not None:
        await coord.force_remove_run(session_id=deleted["conversation_id"], run_id=run_id)
    if hub is not None:
        hub.discard_runs([run_id])
    return deleted


@router.get("/accounts", response_model=AdminAccountsResponse)
async def admin_accounts(
    request: Request, principal=Depends(require_admin),
    q: str = Query(default="", max_length=320), status: str | None = Query(default=None),
    role: str | None = Query(default=None), page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    res = require_state(request, "admin_accounts_service").list_accounts_page(
        query=q, status=status, role=role, page=page, page_size=page_size, actor_id=principal.id
    )
    return AdminAccountsResponse(**res)


@router.put("/accounts/{account_id}/alias", response_model=AdminAccountView)
async def admin_set_account_alias(account_id: str, body: AdminAccountAliasUpdateRequest, request: Request, principal=Depends(require_admin)):
    return AdminAccountView(**require_state(request, "admin_accounts_service").set_account_alias(actor_id=principal.id, account_id=account_id, alias=body.alias, note=body.note))


@router.patch("/accounts/{account_id}", response_model=AdminAccountView)
async def admin_update_account(account_id: str, body: AdminAccountUpdateRequest, request: Request, principal=Depends(require_admin)):
    return AdminAccountView(**require_state(request, "admin_accounts_service").update_account(actor_id=principal.id, account_id=account_id, status=body.status, role=body.role))


@router.delete("/accounts/{account_id}")
async def admin_delete_account(account_id: str, request: Request, force: bool = Query(default=False), principal=Depends(require_admin)):
    deleted = require_state(request, "admin_accounts_service").delete_account(actor_id=principal.id, account_id=account_id, force=force)
    coord = getattr(request.app.state, "run_coordinator", None)
    hub = getattr(request.app.state, "event_hub", None)
    if coord is not None:
        for cid in deleted["conversation_ids"]:
            try:
                rids = await (coord.force_discard_session(session_id=cid) if force else coord.discard_session(session_id=cid))
            except SchedulerCommandError:
                rids = []
            if hub is not None and rids:
                hub.discard_runs(rids)
    settings = require_state(request, "settings")
    purge_account_files(settings, account_id)
    purge_material_files(settings, deleted["material_storage_keys"])
    skill_svc = getattr(request.app.state, "skill_service", None)
    skills_deleted = skill_svc.admin_remove_account_skills(account_id) if skill_svc else 0
    return {
        "deleted": True, "account_id": deleted["account_id"], "email": deleted["email"],
        "conversations_deleted": len(deleted["conversation_ids"]), "materials_deleted": len(deleted["material_storage_keys"]),
        "skills_deleted": skills_deleted, "active_runs_terminated": deleted["active_runs_terminated"],
    }


@router.get("/capabilities", response_model=AdminCapabilitiesResponse)
async def admin_capabilities(request: Request, _principal=Depends(require_admin)):
    items = require_state(request, "admin_accounts_service").list_capabilities()
    return AdminCapabilitiesResponse(accounts=[AdminCapabilityView(**item) for item in items])


@router.patch("/capabilities/{account_id}", response_model=AdminCapabilityView)
async def admin_update_capability(account_id: str, body: AdminCapabilityUpdateRequest, request: Request, principal=Depends(require_admin)):
    updated = require_state(request, "admin_accounts_service").update_capability(actor_id=principal.id, account_id=account_id, data=body.model_dump())
    return AdminCapabilityView(**updated)


@router.get("/skills", response_model=AdminSkillsResponse)
async def admin_skills(request: Request, _principal=Depends(require_admin)):
    ops = require_state(request, "admin_ops_service")
    skill_svc = require_state(request, "skill_service")
    accounts = require_state(request, "admin_accounts_service")
    return AdminSkillsResponse(**ops.list_skills_overview(skill_service=skill_svc, account_emails_fn=accounts.account_emails))


@router.delete("/skills/{skill_id}")
async def admin_remove_skill(skill_id: str, request: Request, principal=Depends(require_admin)):
    removed = require_state(request, "skill_service").admin_remove_skill(skill_id)
    require_state(request, "admin_ops_service").record_skill_removed(
        actor_id=principal.id, owner_id=removed["owner_id"], skill_id=skill_id, name=removed["name"]
    )
    return {"status": "removed"}


@router.get("/resources/health", response_model=AdminResourceHealthResponse)
async def admin_resource_health(request: Request, _principal=Depends(require_admin)):
    ops = require_state(request, "admin_ops_service")
    search_svc = getattr(request.app.state, "search_service", None)
    return AdminResourceHealthResponse(**await ops.resource_health(search_svc))


@router.get("/runtime/health", response_model=AdminRuntimeHealthResponse)
async def admin_runtime_health(request: Request, _principal=Depends(require_admin)):
    ops = require_state(request, "admin_ops_service")
    res = ops.runtime_health(
        runtime_ready=getattr(request.app.state, "runtime_ready", None),
        event_hub_present=getattr(request.app.state, "event_hub", None) is not None,
        model_directory_present=getattr(request.app.state, "model_catalog_service", None) is not None,
    )
    return AdminRuntimeHealthResponse(**res)


@router.get("/system/metrics", response_model=AdminSystemMetricsResponse)
def admin_system_metrics(request: Request, _principal=Depends(require_admin)):
    coord = getattr(request.app.state, "run_coordinator", None)
    sched_stats = coord.scheduler.runtime_stats() if coord and hasattr(coord.scheduler, "runtime_stats") else None
    tracker = getattr(request.app.state, "http_latency_tracker", None)
    maint = getattr(request.app.state, "maintenance_service", None)
    host_stor = maint.host_storage() if maint else None
    db = getattr(request.app.state, "database", None)
    elastic = elastic_storage_status(load_ops_config(db).material_quota_mb, host_stor) if db and host_stor else None
    payload = require_state(request, "system_metrics_service").collect(
        scheduler_stats=sched_stats,
        active_sse_streams=getattr(request.app.state, "active_sse_streams", 0),
        http_metrics=tracker.snapshot() if tracker else None,
        host_storage=host_stor,
        elastic_storage=elastic,
    )
    return AdminSystemMetricsResponse(**payload)


@router.get("/tools")
async def admin_tools(request: Request, _principal=Depends(require_admin)):
    harness = getattr(request.app.state, "harness", None)
    if harness is None:
        raise AppError("admin_service_unavailable", status_code=503)
    ops = require_state(request, "admin_ops_service")
    settings = require_state(request, "settings")
    health = dict((await ops.resource_health(getattr(request.app.state, "search_service", None)))["sources"])
    health["sandbox"] = (
        {"status": "ready", "reason": f"{settings.execution.provider} 沙箱"}
        if getattr(harness, "execution_tools", None) is not None
        else {"status": "unavailable", "reason": "没有接入沙箱"}
    )
    return build_tools_catalog(harness, getattr(request.app.state, "run_store", None), health)


@router.get("/tools/{tool_name}/calls")
def admin_tool_calls(tool_name: str, request: Request, _principal=Depends(require_admin)):
    store = getattr(request.app.state, "run_store", None)
    calls = store.recent_calls(tool_name, limit=20) if store else []
    emails = require_state(request, "admin_accounts_service").account_emails(c["account_id"] for c in calls)
    return {"calls": [{**c, "account_email": emails.get(c["account_id"])} for c in calls]}


@router.get("/data")
async def admin_data(request: Request, _principal=Depends(require_admin)):
    ops = require_state(request, "admin_ops_service")
    maint = require_state(request, "maintenance_service")
    res_health = await ops.resource_health(getattr(request.app.state, "search_service", None))
    payload = build_data_catalog(res_health, getattr(request.app.state, "run_store", None), maint.database_path, maint.run_store_path)
    hs = maint.host_storage()
    payload["host_storage"] = hs
    payload["elastic_storage"] = elastic_storage_status(load_ops_config(require_state(request, "database")).material_quota_mb, hs)
    payload["cleanup_preview"] = maint.cleanup_preview()
    payload["backups"] = maint.list_backups()
    return payload


@router.post("/data/cleanup")
def admin_data_cleanup(request: Request, principal=Depends(require_admin)):
    return require_state(request, "maintenance_service").run_cleanup(actor_id=principal.id, reason="manual")


@router.post("/data/backups")
def admin_data_create_backup(request: Request, principal=Depends(require_admin)):
    cfg = load_ops_config(require_state(request, "database"))
    return require_state(request, "maintenance_service").create_backup(actor_id=principal.id, reason="manual", keep_count=cfg.backup_keep_days)


@router.get("/data/backups/{filename}/download")
def admin_data_download_backup(filename: str, request: Request, principal=Depends(require_admin)):
    target = require_state(request, "maintenance_service").resolve_backup_path(filename)
    if target is None:
        raise AppError("backup_not_found", status_code=404)
    with require_state(request, "database").session() as session:
        add_audit_event(session, actor_id=principal.id, target_account_id=None, action="system.backup_downloaded", resource_type="system", resource_id=filename, details={"size_bytes": target.stat().st_size})
        session.commit()
    return FileResponse(target, media_type="application/zip", filename=target.name)


@router.get("/ops/settings", response_model=AdminOpsSettingsView)
def admin_get_ops_settings(request: Request, _principal=Depends(require_admin)):
    return AdminOpsSettingsView(**require_state(request, "admin_ops_service").ops_settings_view())


@router.patch("/ops/settings", response_model=AdminOpsSettingsView)
def admin_update_ops_settings(body: AdminOpsSettingsUpdateRequest, request: Request, principal=Depends(require_admin)):
    return AdminOpsSettingsView(**require_state(request, "admin_ops_service").update_ops_settings(actor_id=principal.id, data=body.model_dump(mode="json", exclude_unset=True)))


@router.post("/ops/email-test", response_model=AdminEmailTestResponse)
async def admin_test_ops_email(body: AdminEmailTestRequest, request: Request, principal=Depends(require_admin)):
    res = await require_state(request, "admin_ops_service").send_test_email(actor_id=principal.id, to_email=body.to_email)
    return AdminEmailTestResponse(ok=res.ok, message_id=res.message_id, error_code=res.error_code, detail=res.detail)
