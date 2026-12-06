"""模型配置生命周期与账户授权模型目录服务。"""

from __future__ import annotations

import json

from sqlalchemy import select, update

from backend.adapters.llm.inference import infer_model_defaults
from backend.adapters.llm.registry import ModelRegistry, model_family
from backend.adapters.llm.sqlite_directory import SqliteModelDirectory
from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.orm_models import (
    AccountCapabilityGrantModel,
    ModelAccessGroupModel,
    ModelProfileModel,
    ModelProfileRevisionModel,
    ModelProviderModel,
)
from backend.config.settings import Settings
from backend.core.db import Database
from backend.core.errors import AppError
from backend.domains.models.common import (
    ACCESS_SCOPES,
    FAMILIES,
    PROTOCOLS,
    is_domestic_mainstream_model,
    json_dict,
    latest_provider_revision,
    profile_facts,
    profile_view,
    require_admin_row,
    require_id,
    require_int_min,
    require_text,
    slug_part,
    unverified_payload,
    utc_now,
    validate_capabilities,
    validate_modes,
    validate_sort_order,
)


class ModelCatalogService:
    def __init__(self, database: Database, settings: Settings, runtime_directory: SqliteModelDirectory):
        self.database = database
        self.settings = settings
        self.runtime_directory = runtime_directory

    def user_catalog(self, *, account_id: str, account_role: str):
        revisions = self._filter_revisions(account_id=account_id, account_role=account_role, revisions=self.runtime_directory.list_current())
        return ModelRegistry(self.settings, directory=self.runtime_directory).catalog_view(profiles=[rev.profile for rev in revisions])

    def allowed_model_labels(self, account_id: str, account_role: str) -> list[str]:
        revisions = self._filter_revisions(account_id=account_id, account_role=account_role, revisions=self.runtime_directory.list_current())
        return [rev.profile.label for rev in revisions if rev.profile.available]

    def can_access_profile(self, *, account_id: str, account_role: str, profile_id: str) -> bool:
        revisions = self._filter_revisions(account_id=account_id, account_role=account_role, revisions=self.runtime_directory.list_current())
        return any(rev.profile.profile_id == profile_id for rev in revisions)

    def _filter_revisions(self, *, account_id: str, account_role: str, revisions: list) -> list:
        with self.database.session() as session:
            grant = session.get(AccountCapabilityGrantModel, account_id)
            if grant is None:
                model_policy, allowed_models, group_models = "default", set(), set()
            else:
                model_policy = grant.model_policy
                allowed_models = set(json.loads(grant.allowed_models_json or "[]"))
                group = session.get(ModelAccessGroupModel, grant.group_id) if grant.group_id else None
                group_models = set(json.loads(group.allowed_models_json or "[]")) if group is not None else set()
        if model_policy == "disabled":
            return []
        filtered = []
        for rev in revisions:
            scope = getattr(rev, "access_scope", "all")
            pid = rev.profile.profile_id
            if scope == "admin_only" and account_role != "admin":
                continue
            if model_policy == "allowlist" and pid not in allowed_models:
                continue
            if scope == "allowlist" and not (account_role == "admin" or pid in group_models or pid in allowed_models):
                continue
            filtered.append(rev)
        return filtered

    def create_profile(self, *, actor_id: str, data: dict) -> dict:
        provider_id = require_id(data.get("provider_id"), "provider_id_invalid")
        upstream_model_id = require_text(data.get("upstream_model_id"), "upstream_model_required", 200)
        raw_pid = data.get("profile_id")
        if raw_pid is not None and str(raw_pid).strip():
            profile_id = require_id(str(raw_pid).strip(), "profile_id_invalid")
        else:
            profile_id = f"{provider_id}:{slug_part(upstream_model_id, 'model')}"[:160]
        protocol = data.get("protocol_override")
        if protocol is not None and protocol not in PROTOCOLS:
            raise AppError("model_protocol_invalid", status_code=422)
        raw_family = data.get("family")
        if raw_family is not None and raw_family not in FAMILIES:
            raise AppError("model_family_invalid", status_code=422)
        inferred_defaults = infer_model_defaults(upstream_model_id)
        modes = validate_modes(list(inferred_defaults.thinking_modes) if data.get("thinking_modes") is None else data["thinking_modes"])
        default_t = data.get("default_thinking")
        if default_t is None:
            default_t = inferred_defaults.default_thinking if inferred_defaults.default_thinking in modes else modes[0]
        if default_t not in modes:
            raise AppError("thinking_mode_invalid", status_code=422)
        context_tokens = inferred_defaults.context_tokens if data.get("context_tokens") is None else require_int_min(data["context_tokens"], "context_tokens_invalid", 1024)
        max_output_tokens = inferred_defaults.max_output_tokens if data.get("max_output_tokens") is None else require_int_min(data["max_output_tokens"], "max_output_tokens_invalid", 256)
        raw_scope = data.get("access_scope")
        if raw_scope is not None and str(raw_scope) not in ACCESS_SCOPES:
            raise AppError("access_scope_invalid", status_code=422)
        if bool(data.get("enabled", False)) or bool(data.get("is_default", False)):
            raise AppError("model_connectivity_unverified", status_code=400)

        now = utc_now()
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            provider = session.get(ModelProviderModel, provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            if raw_pid is None or not str(raw_pid).strip():
                candidate, suffix = profile_id, 2
                while session.get(ModelProfileModel, candidate) is not None:
                    tail = f"-{suffix}"
                    candidate = f"{profile_id[:160 - len(tail)]}{tail}"
                    suffix += 1
                profile_id = candidate
            elif session.get(ModelProfileModel, profile_id) is not None:
                raise AppError("profile_exists", status_code=409)
            family = raw_family
            if family is None:
                inferred_f = model_family(upstream_model_id)
                if inferred_f == "other":
                    inferred_f = {"anthropic_messages": "claude", "google_generative_language": "gemini", "deepseek_chat_completions": "deepseek"}.get(protocol or provider.default_protocol, "other")
                family = inferred_f if inferred_f in FAMILIES else "other"
            label_text = require_text(data.get("label"), "model_label_required", 160)
            resolved_scope = str(raw_scope) if raw_scope is not None else ("all" if is_domestic_mainstream_model(provider, upstream_model_id, label_text, family) else "allowlist")
            prov_rev = latest_provider_revision(session, provider_id)
            raw_caps = dict(data.get("capabilities") or {})
            raw_caps.setdefault("vision", "confirmed" if inferred_defaults.supports_vision else "unsupported")
            profile = ModelProfileModel(
                profile_id=profile_id, provider_id=provider_id, upstream_model_id=upstream_model_id, label=label_text,
                family=family, protocol_override=protocol, context_tokens=context_tokens, max_output_tokens=max_output_tokens,
                thinking_modes_json=json.dumps(modes, separators=(",", ":")), default_thinking=default_t,
                capabilities_json=json.dumps(validate_capabilities(raw_caps), separators=(",", ":")),
                enabled=False, access_scope=resolved_scope, is_default=False, sort_order=validate_sort_order(data.get("sort_order", 100)),
                verification_json=json.dumps(unverified_payload(None, provider_revision_id=prov_rev.id, profile_revision=1), ensure_ascii=False, separators=(",", ":")),
                current_revision=1, source=data.get("source", "admin"), checked_on=data.get("checked_on", "2026-11-22"), created_at=now, updated_at=now,
            )
            session.add(profile)
            session.add(ModelProfileRevisionModel(id=f"{profile_id}:r1", profile_id=profile_id, provider_revision_id=prov_rev.id, revision=1, facts_json=json.dumps(profile_facts(profile), ensure_ascii=False, separators=(",", ":")), created_at=now))
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.profile_created", resource_type="model_profile", resource_id=profile_id, details={"profile_id": profile_id, "provider_id": provider_id})
            session.commit()
            return profile_view(profile, provider)

    def update_profile(self, *, actor_id: str, profile_id: str, data: dict) -> dict:
        allowed = {"upstream_model_id", "label", "family", "protocol_override", "context_tokens", "max_output_tokens", "thinking_modes", "default_thinking", "enabled", "sort_order", "access_scope", "capabilities", "is_default"}
        if set(data) - allowed:
            raise AppError("model_update_field_invalid", status_code=422)
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            profile = session.get(ModelProfileModel, profile_id)
            if profile is None or profile.archived_at is not None:
                raise AppError("profile_not_found", status_code=404)
            provider = session.get(ModelProviderModel, profile.provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            prov_rev = latest_provider_revision(session, profile.provider_id)

            routing_changed = False
            if "upstream_model_id" in data:
                nu = require_text(data["upstream_model_id"], "upstream_model_required", 200)
                routing_changed |= nu != profile.upstream_model_id
                profile.upstream_model_id = nu
            if "label" in data:
                profile.label = require_text(data["label"], "model_label_required", 160)
            if "family" in data:
                if data["family"] not in FAMILIES:
                    raise AppError("model_family_invalid", status_code=422)
                profile.family = data["family"]
            if "protocol_override" in data:
                if data["protocol_override"] is not None and data["protocol_override"] not in PROTOCOLS:
                    raise AppError("model_protocol_invalid", status_code=422)
                routing_changed |= data["protocol_override"] != profile.protocol_override
                profile.protocol_override = data["protocol_override"]
            if "context_tokens" in data:
                profile.context_tokens = require_int_min(data["context_tokens"], "context_tokens_invalid", 1024)
            if "max_output_tokens" in data:
                profile.max_output_tokens = require_int_min(data["max_output_tokens"], "max_output_tokens_invalid", 256)
            modes = validate_modes(data["thinking_modes"]) if "thinking_modes" in data else json.loads(profile.thinking_modes_json)
            if "default_thinking" in data:
                if data["default_thinking"] not in modes:
                    raise AppError("thinking_mode_invalid", status_code=422)
                profile.default_thinking = data["default_thinking"]
            elif profile.default_thinking not in modes:
                profile.default_thinking = modes[0]
            profile.thinking_modes_json = json.dumps(modes, separators=(",", ":"))
            if "sort_order" in data:
                profile.sort_order = validate_sort_order(data["sort_order"])
            if "access_scope" in data:
                if str(data["access_scope"]) not in ACCESS_SCOPES:
                    raise AppError("access_scope_invalid", status_code=422)
                profile.access_scope = str(data["access_scope"])
            if "capabilities" in data:
                profile.capabilities_json = json.dumps(validate_capabilities(data["capabilities"]), separators=(",", ":"))

            next_rev = profile.current_revision + 1
            verification = json_dict(profile.verification_json)
            conn = verification.get("connectivity")
            verified_now = not routing_changed and isinstance(conn, dict) and conn.get("status") == "verified" and conn.get("provider_revision_id") in (None, prov_rev.id)
            want_enabled = False if routing_changed else bool(data.get("enabled", profile.enabled))
            if want_enabled and not verified_now:
                raise AppError("model_connectivity_unverified", status_code=400)
            if not routing_changed and profile.is_default and (not want_enabled or data.get("is_default") is False):
                raise AppError("default_model_required_first", "请先指定其他模型为默认模型，再停用或取消当前默认模型。", status_code=400)

            if routing_changed:
                profile.enabled, profile.is_default = False, False
                verification = unverified_payload(profile.verification_json, provider_revision_id=prov_rev.id, profile_revision=next_rev)
            else:
                profile.enabled = want_enabled
                if isinstance(conn, dict) and verified_now:
                    conn["profile_revision"] = next_rev
            if not routing_changed and data.get("is_default") is True:
                if not profile.enabled:
                    raise AppError("model_connectivity_unverified" if not verified_now else "model_must_be_enabled_for_default", status_code=400)
                session.execute(update(ModelProfileModel).where(ModelProfileModel.profile_id != profile_id).values(is_default=False))
                profile.is_default = True

            now = utc_now()
            profile.verification_json = json.dumps(verification, ensure_ascii=False, separators=(",", ":"))
            profile.current_revision, profile.updated_at = next_rev, now
            session.add(ModelProfileRevisionModel(id=f"{profile_id}:r{next_rev}", profile_id=profile_id, provider_revision_id=prov_rev.id, revision=next_rev, facts_json=json.dumps(profile_facts(profile), ensure_ascii=False, separators=(",", ":")), created_at=now))
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.profile_updated", resource_type="model_profile", resource_id=profile_id, details={"revision": next_rev, "enabled": profile.enabled, "is_default": profile.is_default})
            session.commit()
            return profile_view(profile, provider)

    def archive_profile(self, *, actor_id: str, profile_id: str) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            profile = session.get(ModelProfileModel, profile_id)
            if profile is None or profile.archived_at is not None:
                raise AppError("profile_not_found", status_code=404)
            if profile.is_default:
                raise AppError("default_model_required_first", "请先指定新的默认模型，再归档当前默认模型。", status_code=400)
            now = utc_now()
            profile.archived_at, profile.enabled, profile.is_default, profile.updated_at = now, False, False, now
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.profile_archived", resource_type="model_profile", resource_id=profile_id, details={})
            session.commit()
            return {"archived": True, "profile_id": profile_id}

    def apply_domestic_default_scopes(self, *, actor_id: str, dry_run: bool = False) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            rows = session.execute(
                select(ModelProfileModel, ModelProviderModel)
                .join(ModelProviderModel, ModelProviderModel.id == ModelProfileModel.provider_id)
                .where(ModelProfileModel.archived_at.is_(None), ModelProviderModel.archived_at.is_(None))
                .order_by(ModelProfileModel.sort_order, ModelProfileModel.created_at)
            ).all()
            changes, projected_scopes, domestic_ids = [], {}, set()
            for profile, provider in rows:
                is_dom = is_domestic_mainstream_model(provider, profile.upstream_model_id, profile.label, profile.family)
                if is_dom:
                    domestic_ids.add(profile.profile_id)
                if profile.access_scope == "admin_only":
                    projected_scopes[profile.profile_id] = "admin_only"
                    continue
                target_scope = "all" if is_dom else "allowlist"
                projected_scopes[profile.profile_id] = target_scope
                if profile.access_scope != target_scope:
                    changes.append({"profile_id": profile.profile_id, "label": profile.label, "is_domestic": is_dom, "previous_scope": profile.access_scope, "target_scope": target_scope})
            enabled_dom = [p for p, pr in rows if p.enabled and pr.enabled and projected_scopes.get(p.profile_id) == "all" and p.profile_id in domestic_ids]
            cur_def = next((p for p, _ in rows if p.is_default), None)
            next_def = cur_def if (cur_def and cur_def.enabled and projected_scopes.get(cur_def.profile_id) == "all") else (enabled_dom[0] if enabled_dom else next((p for p, pr in rows if p.enabled and pr.enabled and projected_scopes.get(p.profile_id) == "all"), None))
            next_def_id = next_def.profile_id if next_def else None
            dom_count = sum(1 for pid in domestic_ids if projected_scopes.get(pid) == "all")
            if dry_run:
                return {"dry_run": True, "changes": changes, "default_profile_id": next_def_id, "default_profile_label": next_def.label if next_def else None, "domestic_open_count": dom_count}
            now, changed_ids = utc_now(), {item["profile_id"] for item in changes}
            for profile, _ in rows:
                sc, dc = profile.profile_id in changed_ids, (next_def_id is not None and profile.profile_id == next_def_id and not profile.is_default) or (profile.is_default and profile.profile_id != next_def_id)
                if not sc and not dc:
                    continue
                if sc:
                    profile.access_scope = projected_scopes[profile.profile_id]
                if next_def_id is not None:
                    profile.is_default = profile.profile_id == next_def_id
                elif profile.profile_id in changed_ids and projected_scopes[profile.profile_id] != "all":
                    profile.is_default = False
                profile.current_revision += 1
                profile.updated_at = now
                pr_rev = latest_provider_revision(session, profile.provider_id)
                session.add(ModelProfileRevisionModel(id=f"{profile.profile_id}:r{profile.current_revision}", profile_id=profile.profile_id, provider_revision_id=pr_rev.id, revision=profile.current_revision, facts_json=json.dumps(profile_facts(profile), ensure_ascii=False, separators=(",", ":")), created_at=now))
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.domestic_defaults_applied", resource_type="model_directory", resource_id=next_def_id, details={"changed_count": len(changes), "default_profile_id": next_def_id, "domestic_open_count": dom_count})
            session.commit()
            return {"dry_run": False, "changes": changes, "default_profile_id": next_def_id, "default_profile_label": next_def.label if next_def else None, "domestic_open_count": dom_count}
