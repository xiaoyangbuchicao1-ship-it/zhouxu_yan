"""Model catalog & admin model/provider HTTP router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from backend.contracts.admin_models import (
    AdminConnectivityTestResponse,
    AdminDomesticDefaultRequest,
    AdminDomesticDefaultResponse,
    AdminModelCreateRequest,
    AdminModelDirectoryResponse,
    AdminModelGroupCreateRequest,
    AdminModelGroupListResponse,
    AdminModelGroupUpdateRequest,
    AdminModelGroupView,
    AdminModelInferResponse,
    AdminModelUpdateRequest,
    AdminModelView,
    AdminProviderBalanceResponse,
    AdminProviderCreateRequest,
    AdminProviderDiscoverResponse,
    AdminProviderTestRequest,
    AdminProviderUpdateRequest,
    AdminProviderView,
)
from backend.contracts.model_profiles import ModelCatalogView
from backend.core.deps import require_admin, require_state, require_user

router = APIRouter(tags=["models"])


@router.get("/workspace/models", response_model=ModelCatalogView)
async def workspace_model_catalog(request: Request, principal=Depends(require_user)):
    svc = require_state(request, "model_catalog_service")
    return svc.user_catalog(account_id=principal.id, account_role=principal.role)


@router.get("/admin/model-directory", response_model=AdminModelDirectoryResponse)
async def admin_model_directory(request: Request, principal=Depends(require_admin)):
    return AdminModelDirectoryResponse(**require_state(request, "model_provider_service").list_directory(actor_id=principal.id))


@router.post("/admin/model-providers", response_model=AdminProviderView)
async def admin_create_model_provider(body: AdminProviderCreateRequest, request: Request, principal=Depends(require_admin)):
    return AdminProviderView(**require_state(request, "model_provider_service").create_provider(actor_id=principal.id, data=body.model_dump(mode="json")))


@router.patch("/admin/model-providers/{provider_id}", response_model=AdminProviderView)
async def admin_update_model_provider(provider_id: str, body: AdminProviderUpdateRequest, request: Request, principal=Depends(require_admin)):
    return AdminProviderView(**require_state(request, "model_provider_service").update_provider(actor_id=principal.id, provider_id=provider_id, data=body.model_dump(mode="json", exclude_unset=True)))


@router.delete("/admin/model-providers/{provider_id}")
async def admin_archive_model_provider(provider_id: str, request: Request, principal=Depends(require_admin)):
    return require_state(request, "model_provider_service").archive_provider(actor_id=principal.id, provider_id=provider_id)


@router.post("/admin/models", response_model=AdminModelView)
async def admin_create_model(body: AdminModelCreateRequest, request: Request, principal=Depends(require_admin)):
    return AdminModelView(**require_state(request, "model_catalog_service").create_profile(actor_id=principal.id, data=body.model_dump(mode="json")))


@router.post("/admin/models/apply-domestic-default", response_model=AdminDomesticDefaultResponse)
async def admin_apply_domestic_default(request: Request, body: AdminDomesticDefaultRequest | None = None, principal=Depends(require_admin)):
    return AdminDomesticDefaultResponse(
        **require_state(request, "model_catalog_service").apply_domestic_default_scopes(actor_id=principal.id, dry_run=bool(body.dry_run) if body is not None else False)
    )


@router.patch("/admin/models/{profile_id}", response_model=AdminModelView)
async def admin_update_model(profile_id: str, body: AdminModelUpdateRequest, request: Request, principal=Depends(require_admin)):
    return AdminModelView(**require_state(request, "model_catalog_service").update_profile(actor_id=principal.id, profile_id=profile_id, data=body.model_dump(mode="json", exclude_unset=True)))


@router.delete("/admin/models/{profile_id}")
async def admin_archive_model(profile_id: str, request: Request, principal=Depends(require_admin)):
    return require_state(request, "model_catalog_service").archive_profile(actor_id=principal.id, profile_id=profile_id)


@router.post("/admin/model-providers/{provider_id}/discover", response_model=AdminProviderDiscoverResponse)
async def admin_discover_provider_models(provider_id: str, request: Request, principal=Depends(require_admin)):
    return AdminProviderDiscoverResponse(**await require_state(request, "model_probe_service").discover_models(actor_id=principal.id, provider_id=provider_id))


@router.get("/admin/model-providers/{provider_id}/balance", response_model=AdminProviderBalanceResponse)
async def admin_provider_balance(provider_id: str, request: Request, principal=Depends(require_admin)):
    return AdminProviderBalanceResponse(**await require_state(request, "model_probe_service").query_provider_balance(actor_id=principal.id, provider_id=provider_id))


@router.get("/admin/models/infer", response_model=AdminModelInferResponse)
async def admin_infer_model_defaults(request: Request, model_id: str = Query(..., min_length=1, max_length=200), principal=Depends(require_admin)):
    return AdminModelInferResponse(**require_state(request, "model_probe_service").infer_model(actor_id=principal.id, model_id=model_id))


@router.post("/admin/model-providers/{provider_id}/test", response_model=AdminConnectivityTestResponse)
async def admin_test_model_provider(provider_id: str, request: Request, body: AdminProviderTestRequest | None = None, principal=Depends(require_admin)):
    return AdminConnectivityTestResponse(**await require_state(request, "model_probe_service").test_provider(actor_id=principal.id, provider_id=provider_id, model_id=body.model_id if body is not None else None))


@router.post("/admin/models/{profile_id}/test", response_model=AdminConnectivityTestResponse)
async def admin_test_model(profile_id: str, request: Request, principal=Depends(require_admin)):
    return AdminConnectivityTestResponse(**await require_state(request, "model_probe_service").test_profile(actor_id=principal.id, profile_id=profile_id))


@router.get("/admin/model-groups", response_model=AdminModelGroupListResponse)
async def admin_model_groups(request: Request, _principal=Depends(require_admin)):
    return AdminModelGroupListResponse(groups=[AdminModelGroupView(**item) for item in require_state(request, "model_provider_service").list_model_groups()])


@router.post("/admin/model-groups", response_model=AdminModelGroupView)
async def admin_create_model_group(body: AdminModelGroupCreateRequest, request: Request, principal=Depends(require_admin)):
    return AdminModelGroupView(**require_state(request, "model_provider_service").create_model_group(actor_id=principal.id, name=body.name, description=body.description, allowed_models=body.allowed_models))


@router.patch("/admin/model-groups/{group_id}", response_model=AdminModelGroupView)
async def admin_update_model_group(group_id: str, body: AdminModelGroupUpdateRequest, request: Request, principal=Depends(require_admin)):
    return AdminModelGroupView(**require_state(request, "model_provider_service").update_model_group(actor_id=principal.id, group_id=group_id, name=body.name, description=body.description, allowed_models=body.allowed_models))


@router.delete("/admin/model-groups/{group_id}")
async def admin_delete_model_group(group_id: str, request: Request, principal=Depends(require_admin)):
    return require_state(request, "model_provider_service").delete_model_group(actor_id=principal.id, group_id=group_id)
