"""Admin Macro & Micro Observability HTTP router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from backend.contracts.admin_observability import (
    AdminMacroObservabilityResponse,
    AdminObservabilityRunsResponse,
    AdminRunTraceResponse,
)
from backend.core.deps import require_admin, require_state

router = APIRouter(prefix="/admin/observability", tags=["admin-observability"])


@router.get("/macro", response_model=AdminMacroObservabilityResponse)
async def observability_macro(
    request: Request,
    _principal=Depends(require_admin),
    days: int = Query(default=7, ge=1, le=90),
    model_profile_id: str | None = Query(default=None),
    protocol: str | None = Query(default=None),
    account_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
):
    return require_state(request, "admin_observability_service").macro_summary(
        days=days,
        model_profile_id=model_profile_id or None,
        protocol=protocol or None,
        account_id=account_id or None,
        mode=mode or None,
    )


@router.get("/runs", response_model=AdminObservabilityRunsResponse)
async def observability_runs(
    request: Request,
    _principal=Depends(require_admin),
    days: int = Query(default=7, ge=1, le=90),
    model_profile_id: str | None = Query(default=None),
    protocol: str | None = Query(default=None),
    account_id: str | None = Query(default=None),
    mode: str | None = Query(default=None),
    status: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
):
    return require_state(request, "admin_observability_service").list_runs(
        days=days,
        model_profile_id=model_profile_id or None,
        protocol=protocol or None,
        account_id=account_id or None,
        mode=mode or None,
        status=status or None,
        limit=limit,
    )


@router.get("/runs/{run_id}/trace", response_model=AdminRunTraceResponse)
async def observability_run_trace(
    run_id: str,
    request: Request,
    _principal=Depends(require_admin),
):
    return require_state(request, "admin_observability_service").run_trace(run_id)
