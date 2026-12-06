"""模型自动发现、规格推断、余额查询与真实连通性探针服务。"""

from __future__ import annotations

import json

from pydantic import SecretStr
from sqlalchemy import select

from backend.adapters.llm.endpoint_policy import EndpointPolicyError
from backend.adapters.llm.health import discover_provider_models, probe_model_endpoint, probe_provider_balance
from backend.adapters.llm.inference import infer_model_defaults
from backend.adapters.llm.registry import ModelRegistry, model_family
from backend.adapters.llm.router import build_profile_adapter
from backend.adapters.llm.session_probe import SessionProbeResult, probe_model_session
from backend.adapters.storage.memory_events import MemoryEventSink
from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.orm_models import ModelProfileModel, ModelProfileRevisionModel, ModelProviderModel
from backend.contracts.schemas.core import PortError
from backend.core.db import Database
from backend.core.errors import AppError
from backend.domains.models.common import (
    json_dict,
    latest_provider_revision,
    require_admin_row,
    require_text,
    resolve_provider_secret,
    utc_now,
)


class ModelProbeService:
    def __init__(self, database: Database, registry: ModelRegistry | None = None):
        self.database = database
        self.registry = registry

    async def _session_probe(self, profile_id: str, revision_id: str, api_key) -> SessionProbeResult:
        """Probe through the Run adapter path with the profile's default thinking level."""
        if self.registry is None:
            raise AppError("model_probe_unconfigured", status_code=503)
        revision = self.registry.resolve(profile_id, profile_revision_id=revision_id)
        settings = self.registry.settings.model_copy(deep=True)
        settings.model.thinking_mode = revision.profile.default_thinking_mode
        registry = ModelRegistry(settings, directory=self.registry.directory)
        adapter = build_profile_adapter(registry, profile_id, MemoryEventSink(), profile_revision_id=revision_id, key=SecretStr(api_key or ""))
        async with adapter:
            return await probe_model_session(adapter, registry.runtime_settings(profile_id, profile_revision_id=revision_id))

    async def discover_models(self, *, actor_id: str, provider_id: str) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            provider = session.get(ModelProviderModel, provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            rev = latest_provider_revision(session, provider_id)
            base_url, protocol, auth_style = provider.base_url, provider.default_protocol, provider.auth_style
            extra_headers = json_dict(provider.extra_headers_json)
            api_key = resolve_provider_secret(provider, rev)
            existing = {
                row.upstream_model_id
                for row in session.scalars(select(ModelProfileModel).where(ModelProfileModel.provider_id == provider_id, ModelProfileModel.archived_at.is_(None))).all()
            }
        try:
            res = await discover_provider_models(base_url, protocol, auth_style, api_key, extra_headers=extra_headers)
        except (EndpointPolicyError, ValueError) as exc:
            raise AppError(str(exc), status_code=400) from None
        return {
            "supported": res.supported,
            "models": [
                {
                    "id": item.id, "family": item.family, "label": item.label, "already_added": item.id in existing,
                    "context_tokens": item.context_tokens, "max_output_tokens": item.max_output_tokens,
                    "thinking_modes": list(item.thinking_modes), "default_thinking": item.default_thinking,
                    "inferred_matched": item.inferred_matched, "inferred_source": item.inferred_source,
                }
                for item in res.models
            ],
            "notice": res.notice,
        }

    def infer_model(self, *, actor_id: str, model_id: str) -> dict:
        clean_id = require_text(model_id, "upstream_model_required", 200)
        with self.database.session() as session:
            require_admin_row(session, actor_id)
        return {"model_id": clean_id, "family": model_family(clean_id), **infer_model_defaults(clean_id).to_dict()}

    async def query_provider_balance(self, *, actor_id: str, provider_id: str) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            provider = session.get(ModelProviderModel, provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            rev = latest_provider_revision(session, provider_id)
            base_url, preset_type, auth_style = provider.base_url, provider.preset_type, provider.auth_style
            extra_headers = json_dict(provider.extra_headers_json)
            try:
                api_key = resolve_provider_secret(provider, rev)
            except AppError:
                return {"status": "auth_failed", "supported": False, "display": None, "currency": None, "total_balance": None, "granted_balance": None, "topped_up_balance": None, "used_amount": None, "source": None, "notice": "尚未配置可用的 API Key。"}
        try:
            res = await probe_provider_balance(base_url, preset_type, auth_style, api_key, extra_headers=extra_headers)
        except (EndpointPolicyError, ValueError) as exc:
            raise AppError(str(exc), status_code=400) from None
        return {"status": res.status, "supported": res.supported, "display": res.display, "currency": res.currency, "total_balance": res.total_balance, "granted_balance": res.granted_balance, "topped_up_balance": res.topped_up_balance, "used_amount": res.used_amount, "source": res.source, "notice": res.notice}

    async def test_provider(self, *, actor_id: str, provider_id: str, model_id: str | None = None) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            provider = session.get(ModelProviderModel, provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            rev = latest_provider_revision(session, provider_id)
            base_url, protocol, auth_style = provider.base_url, provider.default_protocol, provider.auth_style
            extra_headers = json_dict(provider.extra_headers_json)
            api_key = resolve_provider_secret(provider, rev)
            target_model = model_id.strip() if isinstance(model_id, str) and model_id.strip() else None
            if target_model is None:
                first = session.scalar(select(ModelProfileModel).where(ModelProfileModel.provider_id == provider_id, ModelProfileModel.archived_at.is_(None)).order_by(ModelProfileModel.sort_order, ModelProfileModel.profile_id).limit(1))
                if first is not None:
                    target_model = first.upstream_model_id
                    if first.protocol_override:
                        protocol = first.protocol_override
        try:
            if target_model is not None:
                probe = await probe_model_endpoint(base_url, protocol, target_model, auth_style, api_key, extra_headers=extra_headers)
                result = {"ok": probe.ok, "connectivity_status": "verified" if probe.ok else "failed", "latency_ms": probe.latency_ms, "http_status": probe.http_status, "error_code": probe.error_code}
            else:
                disc = await discover_provider_models(base_url, protocol, auth_style, api_key, extra_headers=extra_headers)
                result = {"ok": disc.supported, "connectivity_status": "verified" if disc.supported else "failed", "latency_ms": None, "http_status": 200 if disc.supported else None, "error_code": None if disc.supported else "provider_probe_requires_model"}
        except EndpointPolicyError as exc:
            result = {"ok": False, "connectivity_status": "failed", "latency_ms": None, "http_status": None, "error_code": str(exc)}
        except ValueError as exc:
            raise AppError(str(exc), status_code=400) from None

        with self.database.session() as session:
            require_admin_row(session, actor_id)
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.provider_tested", resource_type="model_provider", resource_id=provider_id, outcome="succeeded" if result["ok"] else "failed", details={"ok": result["ok"], "http_status": result["http_status"], "error_code": result["error_code"], "model_id": target_model})
            session.commit()
        return result

    async def test_profile(self, *, actor_id: str, profile_id: str) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            profile = session.get(ModelProfileModel, profile_id)
            if profile is None or profile.archived_at is not None:
                raise AppError("profile_not_found", status_code=404)
            provider = session.get(ModelProviderModel, profile.provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            rev = latest_provider_revision(session, provider.id)
            api_key = resolve_provider_secret(provider, rev)
            prov_rev_id, checked_rev = rev.id, profile.current_revision
            profile_rev_id = session.scalar(select(ModelProfileRevisionModel.id).where(
                ModelProfileRevisionModel.profile_id == profile_id,
                ModelProfileRevisionModel.revision == profile.current_revision,
            ))
        if profile_rev_id is None:
            raise AppError("model_profile_revision_missing", status_code=409)
        try:
            probe = await self._session_probe(profile_id, profile_rev_id, api_key)
        except PortError as exc:
            probe = SessionProbeResult(ok=False, latency_ms=0, stage="stream", error_code=exc.error.code, http_status=exc.detail.get("http_status"), upstream_message=exc.detail.get("upstream_message"))
        except (EndpointPolicyError, ValueError) as exc:
            probe = SessionProbeResult(ok=False, latency_ms=0, stage="stream", error_code=str(exc))

        checked_at, conn_status = utc_now().isoformat(), "verified" if probe.ok else "failed"
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            profile = session.get(ModelProfileModel, profile_id)
            if profile is None or profile.archived_at is not None:
                raise AppError("profile_not_found", status_code=404)
            if latest_provider_revision(session, profile.provider_id).id == prov_rev_id and profile.current_revision == checked_rev:
                ver = json_dict(profile.verification_json)
                ver["connectivity"] = {"status": conn_status, "checked_at": checked_at, "latency_ms": probe.latency_ms, "http_status": probe.http_status, "error_code": probe.error_code, "stage": probe.stage, "upstream_message": probe.upstream_message, "provider_revision_id": prov_rev_id, "profile_revision": max(checked_rev, profile.current_revision)}
                profile.verification_json = json.dumps(ver, ensure_ascii=False, separators=(",", ":"))
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.profile_tested", resource_type="model_profile", resource_id=profile_id, outcome="succeeded" if probe.ok else "failed", details={"ok": probe.ok, "latency_ms": probe.latency_ms, "http_status": probe.http_status, "error_code": probe.error_code, "stage": probe.stage})
            session.commit()
        return {"ok": probe.ok, "connectivity_status": conn_status, "latency_ms": probe.latency_ms, "http_status": probe.http_status, "error_code": probe.error_code, "stage": probe.stage, "upstream_message": probe.upstream_message}
