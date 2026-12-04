"""模型供应商与模型权限分组管理服务。"""

from __future__ import annotations

import json
import secrets
from uuid import uuid4

from sqlalchemy import func, select, update

from backend.adapters.llm.credentials import credential_encryption_ready
from backend.adapters.llm.endpoint_policy import local_model_hosts_enabled
from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.orm_models import (
    AccountCapabilityGrantModel,
    ModelAccessGroupModel,
    ModelProfileModel,
    ModelProfileRevisionModel,
    ModelProviderModel,
    ProviderRevisionModel,
)
from backend.core.db import Database
from backend.core.errors import AppError
from backend.domains.models.common import (
    AUTH_STYLES,
    PROTOCOLS,
    default_auth_style,
    encrypt_key_or_error,
    json_dict,
    latest_provider_revision,
    profile_facts,
    profile_view,
    provider_view,
    require_admin_row,
    require_id,
    require_text,
    slug_part,
    unverified_payload,
    utc_now,
    validate_endpoint,
    validate_env_ref,
    validate_headers,
)


class ModelProviderService:
    def __init__(self, database: Database):
        self.database = database

    def list_directory(self, *, actor_id: str) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            providers = session.scalars(
                select(ModelProviderModel)
                .where(ModelProviderModel.archived_at.is_(None))
                .order_by(ModelProviderModel.created_at, ModelProviderModel.id)
            ).all()
            pmap = {p.id: p for p in providers}
            models = (
                session.scalars(
                    select(ModelProfileModel)
                    .where(ModelProfileModel.archived_at.is_(None), ModelProfileModel.provider_id.in_(list(pmap)))
                    .order_by(ModelProfileModel.sort_order, ModelProfileModel.profile_id)
                ).all()
                if pmap
                else []
            )
            revs = {p.id: latest_provider_revision(session, p.id) for p in providers}
            return {
                "credential_encryption_ready": credential_encryption_ready(),
                "local_hosts_allowed": local_model_hosts_enabled(),
                "providers": [provider_view(p, revision=revs[p.id].revision) for p in providers],
                "models": [profile_view(m, pmap[m.provider_id]) for m in models],
            }

    def create_provider(self, *, actor_id: str, data: dict) -> dict:
        name = require_text(data.get("name"), "provider_name_required", 120)
        notes = str(data.get("notes") or "").strip()[:240]
        raw_id = data.get("id")
        if raw_id is not None and str(raw_id).strip():
            provider_id = require_id(str(raw_id).strip(), "provider_id_invalid")
        else:
            preset_seed = str(data.get("preset_type") or "").strip().lower()
            provider_id = f"{slug_part(preset_seed if preset_seed and preset_seed != 'custom' else name, 'provider')}-{secrets.token_hex(3)}"
        protocol = data.get("default_protocol")
        if protocol not in PROTOCOLS:
            raise AppError("model_protocol_invalid", status_code=422)
        base_url = validate_endpoint(data.get("base_url"))
        raw_auth = data.get("auth_style")
        auth_style = default_auth_style(protocol) if raw_auth is None else raw_auth
        if auth_style not in AUTH_STYLES:
            raise AppError("model_auth_style_invalid", status_code=422)
        extra_headers = validate_headers(data.get("extra_headers", {}))
        raw_mode = data.get("credential_mode")
        credential_mode = ("env_ref" if data.get("credential_ref") else "encrypted_db") if raw_mode is None else raw_mode
        if credential_mode not in {"env_ref", "encrypted_db"}:
            raise AppError("credential_mode_invalid", status_code=422)

        credential_ref, api_key_encrypted, api_key_hint = None, None, None
        if credential_mode == "env_ref":
            if data.get("api_key"):
                raise AppError("api_key_not_allowed_for_env_ref", status_code=422)
            if auth_style != "none":
                credential_ref = validate_env_ref(data.get("credential_ref"))
        elif auth_style != "none":
            api_key_encrypted, api_key_hint = encrypt_key_or_error(data.get("api_key"))

        now = utc_now()
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            if session.get(ModelProviderModel, provider_id) is not None:
                raise AppError("provider_exists", status_code=409)
            provider = ModelProviderModel(
                id=provider_id,
                name=name,
                notes=notes,
                preset_type=require_text(data.get("preset_type", "custom"), "preset_type_invalid", 32),
                default_protocol=protocol,
                auth_style=auth_style,
                base_url=base_url,
                extra_headers_json=json.dumps(extra_headers, ensure_ascii=False, separators=(",", ":")),
                credential_mode=credential_mode,
                credential_ref=credential_ref,
                api_key_encrypted=api_key_encrypted,
                api_key_hint=api_key_hint,
                enabled=bool(data.get("enabled", True)),
                created_at=now,
                updated_at=now,
            )
            session.add(provider)
            cfg_payload: dict = {"extra_headers": extra_headers}
            if api_key_encrypted is not None:
                cfg_payload["api_key_encrypted"] = api_key_encrypted
            session.add(
                ProviderRevisionModel(
                    id=f"{provider_id}:r1",
                    provider_id=provider_id,
                    revision=1,
                    default_protocol=protocol,
                    auth_style=auth_style,
                    base_url=base_url,
                    credential_mode=credential_mode,
                    credential_ref=credential_ref,
                    config_json=json.dumps(cfg_payload, ensure_ascii=False, separators=(",", ":")),
                    created_at=now,
                )
            )
            add_audit_event(
                session,
                actor_id=actor_id,
                target_account_id=None,
                action="model.provider_created",
                resource_type="model_provider",
                resource_id=provider_id,
                details={"provider_id": provider_id, "protocol": protocol, "credential_mode": credential_mode},
            )
            session.commit()
            return provider_view(provider, revision=1)

    def update_provider(self, *, actor_id: str, provider_id: str, data: dict) -> dict:
        allowed = {"name", "notes", "default_protocol", "auth_style", "base_url", "extra_headers", "credential_mode", "credential_ref", "api_key", "enabled"}
        if set(data) - allowed:
            raise AppError("provider_update_field_invalid", status_code=422)
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            provider = session.get(ModelProviderModel, provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            conn_changed = False
            if "name" in data:
                provider.name = require_text(data["name"], "provider_name_required", 120)
            if "notes" in data:
                provider.notes = str(data["notes"] or "").strip()[:240]
            if "default_protocol" in data:
                if data["default_protocol"] not in PROTOCOLS:
                    raise AppError("model_protocol_invalid", status_code=422)
                conn_changed |= data["default_protocol"] != provider.default_protocol
                provider.default_protocol = data["default_protocol"]
            if "auth_style" in data and data["auth_style"] is not None:
                if data["auth_style"] not in AUTH_STYLES:
                    raise AppError("model_auth_style_invalid", status_code=422)
                conn_changed |= data["auth_style"] != provider.auth_style
                provider.auth_style = data["auth_style"]
            elif "default_protocol" in data and provider.auth_style != "none":
                derived = default_auth_style(provider.default_protocol)
                if derived != provider.auth_style:
                    provider.auth_style = derived
                    conn_changed = True
            if "base_url" in data:
                next_url = validate_endpoint(data["base_url"])
                conn_changed |= next_url != provider.base_url
                provider.base_url = next_url
            if "extra_headers" in data:
                nh = validate_headers(data["extra_headers"])
                conn_changed |= nh != json_dict(provider.extra_headers_json)
                provider.extra_headers_json = json.dumps(nh, ensure_ascii=False, separators=(",", ":"))

            supplied_key = data.get("api_key")
            has_new_key = isinstance(supplied_key, str) and bool(supplied_key.strip())
            next_mode = data["credential_mode"] if data.get("credential_mode") is not None else ("encrypted_db" if has_new_key else provider.credential_mode)
            conn_changed |= next_mode != provider.credential_mode
            if data.get("credential_mode") is not None and next_mode not in {"env_ref", "encrypted_db"}:
                raise AppError("credential_mode_invalid", status_code=422)
            if next_mode not in {"env_ref", "encrypted_db", "file_ref"}:
                raise AppError("credential_mode_invalid", status_code=422)
            if next_mode == "env_ref":
                if supplied_key:
                    raise AppError("api_key_not_allowed_for_env_ref", status_code=422)
                next_ref = validate_env_ref(data.get("credential_ref", provider.credential_ref)) if provider.auth_style != "none" else data.get("credential_ref")
                conn_changed |= next_ref != provider.credential_ref
                provider.credential_mode, provider.credential_ref, provider.api_key_encrypted, provider.api_key_hint = "env_ref", next_ref, None, None
            elif next_mode == "encrypted_db":
                if provider.auth_style != "none":
                    if has_new_key:
                        provider.api_key_encrypted, provider.api_key_hint = encrypt_key_or_error(supplied_key)
                        conn_changed = True
                    elif not provider.api_key_encrypted:
                        raise AppError("api_key_required", status_code=422)
                provider.credential_mode, provider.credential_ref = "encrypted_db", None
            else:
                if supplied_key:
                    raise AppError("api_key_not_allowed_for_env_ref", status_code=422)
                if "credential_ref" in data and data["credential_ref"] != provider.credential_ref:
                    raise AppError("credential_mode_invalid", status_code=422)
            if "enabled" in data:
                provider.enabled = bool(data["enabled"])

            next_rev = latest_provider_revision(session, provider_id).revision + 1
            now = utc_now()
            provider.updated_at = now
            cfg = {"extra_headers": json_dict(provider.extra_headers_json)}
            if provider.credential_mode == "encrypted_db" and provider.api_key_encrypted:
                cfg["api_key_encrypted"] = provider.api_key_encrypted
            prov_rev = ProviderRevisionModel(
                id=f"{provider_id}:r{next_rev}", provider_id=provider_id, revision=next_rev,
                default_protocol=provider.default_protocol, auth_style=provider.auth_style, base_url=provider.base_url,
                credential_mode=provider.credential_mode, credential_ref=provider.credential_ref,
                config_json=json.dumps(cfg, ensure_ascii=False, separators=(",", ":")), created_at=now,
            )
            session.add(prov_rev)
            profiles = session.scalars(select(ModelProfileModel).where(ModelProfileModel.provider_id == provider_id, ModelProfileModel.archived_at.is_(None))).all()
            for profile in profiles:
                profile.current_revision += 1
                profile.updated_at = now
                if conn_changed:
                    profile.enabled, profile.is_default = False, False
                    profile.verification_json = json.dumps(unverified_payload(profile.verification_json, provider_revision_id=prov_rev.id, profile_revision=profile.current_revision), ensure_ascii=False, separators=(",", ":"))
                else:
                    ver = json_dict(profile.verification_json)
                    conn = ver.get("connectivity")
                    if isinstance(conn, dict) and conn.get("status") == "verified":
                        conn["provider_revision_id"], conn["profile_revision"] = prov_rev.id, profile.current_revision
                        profile.verification_json = json.dumps(ver, ensure_ascii=False, separators=(",", ":"))
                session.add(ModelProfileRevisionModel(id=f"{profile.profile_id}:r{profile.current_revision}", profile_id=profile.profile_id, provider_revision_id=prov_rev.id, revision=profile.current_revision, facts_json=json.dumps(profile_facts(profile), ensure_ascii=False, separators=(",", ":")), created_at=now))
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.provider_updated", resource_type="model_provider", resource_id=provider_id, details={"revision": next_rev, "profiles_advanced": len(profiles), "connectivity_reset": conn_changed})
            session.commit()
            return provider_view(provider, revision=next_rev)

    def archive_provider(self, *, actor_id: str, provider_id: str) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            provider = session.get(ModelProviderModel, provider_id)
            if provider is None or provider.archived_at is not None:
                raise AppError("provider_not_found", status_code=404)
            profiles = session.scalars(select(ModelProfileModel).where(ModelProfileModel.provider_id == provider_id, ModelProfileModel.archived_at.is_(None))).all()
            if any(p.is_default for p in profiles):
                raise AppError("default_model_required_first", "请先指定新的默认模型，再归档当前包含默认模型的供应商。", status_code=400)
            now = utc_now()
            provider.archived_at, provider.enabled, provider.updated_at = now, False, now
            for p in profiles:
                p.archived_at, p.enabled, p.is_default, p.updated_at = now, False, False, now
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model.provider_archived", resource_type="model_provider", resource_id=provider_id, details={"archived_models": len(profiles)})
            session.commit()
            return {"archived": True, "provider_id": provider_id}

    # ─── Model access groups ─────────────────────────────────────────────

    @staticmethod
    def _clean_group_models(items: list[str] | None) -> list[str]:
        if items is None:
            return []
        if any(not isinstance(item, str) or not item.strip() for item in items):
            raise AppError("capability_model_list_invalid", status_code=422)
        return list(dict.fromkeys(item.strip() for item in items))

    def list_model_groups(self) -> list[dict]:
        with self.database.session() as session:
            groups = session.scalars(select(ModelAccessGroupModel).order_by(ModelAccessGroupModel.created_at, ModelAccessGroupModel.id)).all()
            counts = session.execute(select(AccountCapabilityGrantModel.group_id, func.count(AccountCapabilityGrantModel.account_id)).where(AccountCapabilityGrantModel.group_id.is_not(None)).group_by(AccountCapabilityGrantModel.group_id)).all()
            cmap = {str(gid): int(total or 0) for gid, total in counts}
            return [
                {"id": g.id, "name": g.name, "description": g.description or "", "allowed_models": json.loads(g.allowed_models_json or "[]"), "member_count": cmap.get(g.id, 0), "created_at": g.created_at, "updated_at": g.updated_at}
                for g in groups
            ]

    def create_model_group(self, *, actor_id: str, name: str, description: str = "", allowed_models: list[str] | None = None) -> dict:
        clean_name = require_text(name, "model_group_name_required", 80)
        clean_models = self._clean_group_models(allowed_models)
        now = utc_now()
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            if session.scalar(select(ModelAccessGroupModel).where(ModelAccessGroupModel.name == clean_name)) is not None:
                raise AppError("model_group_name_exists", status_code=409)
            group = ModelAccessGroupModel(id=uuid4().hex[:16], name=clean_name, description=(description or "").strip()[:240], allowed_models_json=json.dumps(clean_models, ensure_ascii=False, separators=(",", ":")), created_at=now, updated_at=now)
            session.add(group)
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model_group.created", resource_type="model_group", resource_id=group.id, details={"name": group.name, "allowed_models": clean_models})
            session.commit()
            return {"id": group.id, "name": group.name, "description": group.description, "allowed_models": clean_models, "member_count": 0, "created_at": group.created_at, "updated_at": group.updated_at}

    def update_model_group(self, *, actor_id: str, group_id: str, name: str | None = None, description: str | None = None, allowed_models: list[str] | None = None) -> dict:
        if name is None and description is None and allowed_models is None:
            raise AppError("capability_change_required", status_code=422)
        now = utc_now()
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            group = session.get(ModelAccessGroupModel, group_id)
            if group is None:
                raise AppError("model_group_not_found", status_code=404)
            if name is not None:
                clean_name = require_text(name, "model_group_name_required", 80)
                if session.scalar(select(ModelAccessGroupModel).where(ModelAccessGroupModel.name == clean_name, ModelAccessGroupModel.id != group_id)) is not None:
                    raise AppError("model_group_name_exists", status_code=409)
                group.name = clean_name
            if description is not None:
                group.description = description.strip()[:240]
            if allowed_models is not None:
                clean_models = self._clean_group_models(allowed_models)
                group.allowed_models_json = json.dumps(clean_models, ensure_ascii=False, separators=(",", ":"))
            else:
                clean_models = json.loads(group.allowed_models_json or "[]")
            group.updated_at = now
            member_count = int(session.scalar(select(func.count(AccountCapabilityGrantModel.account_id)).where(AccountCapabilityGrantModel.group_id == group_id)) or 0)
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model_group.updated", resource_type="model_group", resource_id=group.id, details={"name": group.name, "allowed_models": clean_models})
            session.commit()
            return {"id": group.id, "name": group.name, "description": group.description, "allowed_models": clean_models, "member_count": member_count, "created_at": group.created_at, "updated_at": group.updated_at}

    def delete_model_group(self, *, actor_id: str, group_id: str) -> dict:
        with self.database.session() as session:
            require_admin_row(session, actor_id)
            group = session.get(ModelAccessGroupModel, group_id)
            if group is None:
                raise AppError("model_group_not_found", status_code=404)
            session.execute(update(AccountCapabilityGrantModel).where(AccountCapabilityGrantModel.group_id == group_id).values(group_id=None))
            name = group.name
            session.delete(group)
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="model_group.deleted", resource_type="model_group", resource_id=group_id, details={"name": name})
            session.commit()
            return {"deleted": True, "group_id": group_id}
