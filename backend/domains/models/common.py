"""模型目录校验、加密凭据解析、国内模型判定与视图序列化公共工具。"""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime, timezone

from sqlalchemy import select

from backend.adapters.llm.credentials import (
    credential_encryption_ready,
    decrypt_api_key,
    encrypt_api_key,
    is_allowed_env_ref,
)
from backend.adapters.llm.endpoint_policy import (
    EndpointPolicyError,
    local_model_hosts_enabled,
    validate_model_endpoint,
)
from backend.adapters.llm.relay_config import load_relay_config
from backend.adapters.storage.orm_models import (
    AccountModel,
    ModelProfileModel,
    ModelProviderModel,
    ProviderRevisionModel,
)
from backend.config.settings import load_key, load_settings
from backend.contracts.model_profiles import ModelCapabilityFlags
from backend.core.errors import AppError

ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
PROTOCOLS = frozenset({
    "deepseek_chat_completions",
    "openai_chat_completions",
    "openai_responses",
    "anthropic_messages",
    "google_generative_language",
})
AUTH_STYLES = frozenset({"bearer", "x-api-key", "x-goog-api-key", "none"})
FAMILIES = frozenset({"deepseek", "gpt", "claude", "gemini", "glm", "qwen", "kimi", "other"})
THINKING_MODES = frozenset({"none", "low", "medium", "high", "xhigh", "max"})
ACCESS_SCOPES = frozenset({"all", "admin_only", "allowlist"})
BLOCKED_HEADERS = frozenset({
    "authorization",
    "x-api-key",
    "x-goog-api-key",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "cookie",
    "proxy-authorization",
})
_OVERSEAS_TOKENS = (
    "claude", "gpt-", "gpt4", "gpt5", "chatgpt", "o1-", "o3-", "o4-",
    "gemini", "grok", "llama", "mistral", "mixtral", "sonar",
    "perplexity", "command-r", "anthropic", "openai/",
)
_DOMESTIC_TOKENS = (
    "deepseek", "qwen", "qwq", "tongyi", "glm", "chatglm", "zhipu",
    "moonshot", "kimi", "doubao", "ernie", "wenxin", "hunyuan",
    "minimax", "abab", "baichuan", "yi-", "step-", "spark",
    "xinghuo", "internlm", "sensechat",
)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def is_domestic_mainstream_model(provider: ModelProviderModel, upstream_model_id: str, label: str, family: str) -> bool:
    haystack = f"{upstream_model_id} {label}".lower()
    tail = upstream_model_id.lower().rsplit("/", 1)[-1]
    if family in {"claude", "gpt", "gemini"}:
        return False
    if tail in {"o1", "o3", "o4"} or any(token in haystack for token in _OVERSEAS_TOKENS):
        return False
    if family in {"deepseek", "qwen", "glm", "kimi"}:
        return True
    if any(token in haystack for token in _DOMESTIC_TOKENS):
        return True
    return provider.preset_type in {"deepseek", "volcengine"}


def json_dict(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError as exc:
        import logging

        logging.getLogger(__name__).warning("ignoring malformed JSON dict: %s", exc)
        return {}


def unverified_payload(existing_raw: str | None, *, provider_revision_id: str, profile_revision: int) -> dict:
    payload = json_dict(existing_raw)
    payload["connectivity"] = {
        "status": "unverified",
        "checked_at": None,
        "latency_ms": None,
        "http_status": None,
        "error_code": None,
        "provider_revision_id": provider_revision_id,
        "profile_revision": profile_revision,
    }
    return payload


def default_auth_style(protocol: str) -> str:
    if protocol == "anthropic_messages":
        return "x-api-key"
    if protocol == "google_generative_language":
        return "x-goog-api-key"
    return "bearer"


def slug_part(raw: str, fallback: str) -> str:
    cleaned = re.sub(r"[^a-z0-9._:-]+", "-", raw.strip().lower()).strip("-.:_")
    if cleaned and cleaned[0].isalnum():
        return cleaned[:48]
    return f"{fallback}-{secrets.token_hex(3)}"


def require_admin_row(session, actor_id: str) -> None:
    actor = session.get(AccountModel, actor_id)
    if actor is None or actor.role != "admin" or actor.status != "active":
        raise AppError("admin_required", status_code=403)


def latest_provider_revision(session, provider_id: str) -> ProviderRevisionModel:
    value = session.scalar(
        select(ProviderRevisionModel)
        .where(ProviderRevisionModel.provider_id == provider_id)
        .order_by(ProviderRevisionModel.revision.desc())
        .limit(1)
    )
    if value is None:
        raise AppError("provider_revision_missing", status_code=404)
    return value


def resolve_provider_secret(provider: ModelProviderModel, revision: ProviderRevisionModel) -> str:
    if provider.auth_style == "none":
        return ""
    if provider.credential_mode == "env_ref":
        value = os.environ.get(provider.credential_ref or "", "").strip()
        if not value:
            raise AppError("credential_missing", status_code=400)
        return value
    if provider.credential_mode == "encrypted_db":
        try:
            return decrypt_api_key(provider.api_key_encrypted or "").get_secret_value()
        except ValueError as exc:
            raise AppError(str(exc), status_code=400) from None
    try:
        if provider.id == "deepseek":
            return load_key(load_settings()).get_secret_value()
        path = revision.credential_ref or os.environ.get("ZHOUXU_RELAY_CREDENTIAL_FILE")
        return load_relay_config(path).key.get_secret_value()
    except Exception as exc:
        raise AppError("credential_missing", status_code=400) from exc


def require_id(value, code: str) -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise AppError(code, status_code=422)
    return value


def require_text(value, code: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise AppError(code, status_code=422)
    return value.strip()


def require_int_min(value, code: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise AppError(code, status_code=422)
    return value


def validate_capabilities(value) -> dict:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise AppError("capabilities_invalid", status_code=422)
    try:
        return ModelCapabilityFlags.model_validate(value).model_dump(exclude_unset=True)
    except (TypeError, ValueError):
        raise AppError("capabilities_invalid", status_code=422) from None


def validate_sort_order(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not -1_000_000 <= value <= 1_000_000:
        raise AppError("sort_order_invalid", status_code=422)
    return value


def validate_modes(value) -> list[str]:
    if not isinstance(value, list) or not value or any(item not in THINKING_MODES for item in value):
        raise AppError("thinking_modes_invalid", status_code=422)
    return list(dict.fromkeys(value))


def validate_headers(value) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise AppError("extra_headers_invalid", status_code=422)
    cleaned: dict[str, str] = {}
    for raw_key, raw_val in value.items():
        if not isinstance(raw_key, str) or not isinstance(raw_val, str):
            raise AppError("extra_headers_invalid", status_code=422)
        key, val = raw_key.strip(), raw_val.strip()
        if not key or not val or "\n" in key or "\r" in key or "\n" in val or "\r" in val:
            raise AppError("extra_headers_invalid", status_code=422)
        if key.lower() in BLOCKED_HEADERS:
            raise AppError("model_extra_header_forbidden", status_code=422)
        cleaned[key] = val
    return cleaned


def validate_env_ref(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AppError("credential_ref_required", status_code=422)
    clean = value.strip()
    if not ID_PATTERN.fullmatch(clean):
        raise AppError("credential_ref_invalid", status_code=422)
    if not is_allowed_env_ref(clean):
        raise AppError("credential_ref_forbidden", status_code=400)
    return clean


def encrypt_key_or_error(value) -> tuple[str, str]:
    if not isinstance(value, str) or not value.strip():
        raise AppError("api_key_required", status_code=422)
    try:
        return encrypt_api_key(value.strip())
    except ValueError as exc:
        raise AppError(str(exc), status_code=400) from None


def validate_endpoint(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AppError("endpoint_required", status_code=422)
    try:
        validate_model_endpoint(value.strip(), allow_local=local_model_hosts_enabled())
    except EndpointPolicyError as exc:
        raise AppError(str(exc), status_code=400) from None
    return value.strip().rstrip("/")


def profile_facts(profile: ModelProfileModel) -> dict:
    return {
        "context_confirmed": False,
        "profile_id": profile.profile_id,
        "provider_id": profile.provider_id,
        "model_id": profile.upstream_model_id,
        "label": profile.label,
        "family": profile.family,
        "protocol_override": profile.protocol_override,
        "context_tokens": profile.context_tokens,
        "max_output_tokens": profile.max_output_tokens,
        "thinking_modes": json.loads(profile.thinking_modes_json),
        "default_thinking": profile.default_thinking,
        "capabilities": validate_capabilities(json.loads(profile.capabilities_json or "{}")),
        "access_scope": profile.access_scope,
        "source": profile.source,
        "checked_on": profile.checked_on,
    }


def provider_view(provider: ModelProviderModel, *, revision: int) -> dict:
    configured = False
    if provider.auth_style == "none":
        configured = True
    elif provider.credential_mode == "env_ref":
        configured = bool(os.environ.get(provider.credential_ref or "", "").strip())
    elif provider.credential_mode == "encrypted_db":
        configured = bool(provider.api_key_encrypted and credential_encryption_ready())
    elif provider.credential_mode == "file_ref":
        configured = bool(provider.credential_ref) or provider.id == "deepseek"
    return {
        "id": provider.id,
        "name": provider.name,
        "notes": getattr(provider, "notes", "") or "",
        "preset_type": provider.preset_type,
        "default_protocol": provider.default_protocol,
        "auth_style": provider.auth_style,
        "base_url": provider.base_url,
        "extra_headers": json_dict(provider.extra_headers_json),
        "credential_mode": provider.credential_mode,
        "credential_ref": provider.credential_ref,
        "api_key_hint": provider.api_key_hint,
        "credential_configured": configured,
        "enabled": provider.enabled,
        "revision": revision,
        "updated_at": provider.updated_at,
    }


def profile_view(profile: ModelProfileModel, provider: ModelProviderModel) -> dict:
    conn = json_dict(profile.verification_json).get("connectivity")
    conn = conn if isinstance(conn, dict) else {}
    status = conn.get("status")
    if status not in {"unverified", "verified", "failed"}:
        status = "unverified"
    checked_at = None
    raw_checked = conn.get("checked_at")
    if isinstance(raw_checked, str) and raw_checked:
        try:
            checked_at = datetime.fromisoformat(raw_checked)
        except ValueError:
            checked_at = None
    return {
        "profile_id": profile.profile_id,
        "provider_id": provider.id,
        "upstream_model_id": profile.upstream_model_id,
        "label": profile.label,
        "family": profile.family,
        "protocol_override": profile.protocol_override,
        "protocol": profile.protocol_override or provider.default_protocol,
        "context_tokens": profile.context_tokens,
        "max_output_tokens": profile.max_output_tokens,
        "thinking_modes": json.loads(profile.thinking_modes_json),
        "default_thinking": profile.default_thinking,
        "capabilities": validate_capabilities(json.loads(profile.capabilities_json or "{}")),
        "enabled": profile.enabled,
        "access_scope": profile.access_scope,
        "is_default": profile.is_default,
        "is_domestic": is_domestic_mainstream_model(provider, profile.upstream_model_id, profile.label, profile.family),
        "sort_order": profile.sort_order,
        "source": profile.source,
        "checked_on": profile.checked_on,
        "connectivity_status": status,
        "connectivity_checked_at": checked_at,
        "connectivity_latency_ms": conn.get("latency_ms"),
        "connectivity_error": conn.get("error_code"),
        "connectivity_stage": conn.get("stage"),
        "connectivity_message": conn.get("upstream_message"),
        "revision": profile.current_revision,
        "updated_at": profile.updated_at,
    }
