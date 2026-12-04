"""运维配置只读加载器（供 Auth 与 Admin 域共享，避免跨域依赖）。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime

from backend.adapters.llm.credentials import decrypt_api_key, mask_api_key
from backend.adapters.storage.orm_models import SystemSettingModel
from backend.core.db import Database

OPS_SETTING_KEY = "ops_config"
OPS_DEFAULTS = {
    "email_verification_enabled": False,
    "allow_password_reset": True,
    "resend_from_email": "",
    "resend_from_name": "舟序 Zhouxu",
    "resend_api_key_encrypted": None,
    "resend_api_key_hint": None,
    "material_quota_mb": 1024,
    "auto_maintenance_enabled": True,
    "backup_keep_days": 7,
    "captcha_enabled": True,
}


@dataclass(frozen=True)
class OpsConfig:
    email_verification_enabled: bool
    allow_password_reset: bool
    resend_from_email: str
    resend_from_name: str
    resend_api_key: str
    resend_api_key_hint: str | None
    resend_key_source: str
    material_quota_mb: int
    auto_maintenance_enabled: bool
    backup_keep_days: int
    captcha_enabled: bool
    updated_at: datetime | None = None

    @property
    def email_ready(self) -> bool:
        return bool(self.resend_api_key and self.resend_from_email)

    @property
    def material_quota_bytes(self) -> int:
        return max(0, int(self.material_quota_mb)) * 1024 * 1024


def env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name, "").strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return default


def _env_int(name: str, default: int, minimum: int) -> int:
    val = os.environ.get(name, "").strip()
    if val:
        try:
            parsed = int(val)
            if parsed >= minimum:
                return parsed
        except ValueError:
            return default
    return default


def load_ops_config(database: Database) -> OpsConfig:
    raw: dict = {}
    updated_at = None
    with database.session() as session:
        row = session.get(SystemSettingModel, OPS_SETTING_KEY)
        if row is not None:
            updated_at = row.updated_at
            try:
                parsed = json.loads(row.value_json or "{}")
                if isinstance(parsed, dict):
                    raw = parsed
            except json.JSONDecodeError:
                raw = {}

    env_key = os.environ.get("ZHOUXU_RESEND_API_KEY", "").strip()
    env_from = os.environ.get("ZHOUXU_RESEND_FROM_EMAIL", "").strip()
    env_name = os.environ.get("ZHOUXU_RESEND_FROM_NAME", "").strip()

    db_encrypted = raw.get("resend_api_key_encrypted")
    db_hint = raw.get("resend_api_key_hint")
    resolved_key = ""
    key_source = "none"
    hint: str | None = db_hint if isinstance(db_hint, str) and db_hint else None

    if isinstance(db_encrypted, str) and db_encrypted:
        try:
            resolved_key = decrypt_api_key(db_encrypted).get_secret_value()
            key_source = "encrypted_db"
        except ValueError:
            resolved_key = ""
    if not resolved_key and env_key:
        resolved_key = env_key
        key_source = "env"
        try:
            hint = mask_api_key(env_key)
        except ValueError:
            hint = None

    quota_mb = raw.get("material_quota_mb", OPS_DEFAULTS["material_quota_mb"])
    if isinstance(quota_mb, bool) or not isinstance(quota_mb, int) or quota_mb < 0:
        quota_mb = int(OPS_DEFAULTS["material_quota_mb"])
    quota_mb = _env_int("ZHOUXU_MATERIAL_QUOTA_MB", quota_mb, 0)

    keep_days = raw.get("backup_keep_days", OPS_DEFAULTS["backup_keep_days"])
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or keep_days < 1:
        keep_days = int(OPS_DEFAULTS["backup_keep_days"])
    keep_days = _env_int("ZHOUXU_BACKUP_KEEP_DAYS", keep_days, 1)

    return OpsConfig(
        email_verification_enabled=env_bool(
            "ZHOUXU_EMAIL_VERIFICATION_ENABLED", bool(raw.get("email_verification_enabled", False))
        ),
        allow_password_reset=env_bool(
            "ZHOUXU_ALLOW_PASSWORD_RESET", bool(raw.get("allow_password_reset", True))
        ),
        resend_from_email=str(raw.get("resend_from_email") or env_from or "").strip(),
        resend_from_name=(str(raw.get("resend_from_name") or env_name or OPS_DEFAULTS["resend_from_name"]).strip() or "舟序 Zhouxu"),
        resend_api_key=resolved_key,
        resend_api_key_hint=hint,
        resend_key_source=key_source,
        material_quota_mb=quota_mb,
        auto_maintenance_enabled=env_bool(
            "ZHOUXU_AUTO_MAINTENANCE_ENABLED", bool(raw.get("auto_maintenance_enabled", True))
        ),
        backup_keep_days=keep_days,
        captcha_enabled=env_bool("ZHOUXU_CAPTCHA_ENABLED", bool(raw.get("captcha_enabled", True))),
        updated_at=updated_at,
    )


def public_auth_config(database: Database) -> dict[str, bool]:
    cfg = load_ops_config(database)
    return {
        "email_verification_enabled": cfg.email_verification_enabled and cfg.email_ready,
        "allow_password_reset": cfg.allow_password_reset and cfg.email_ready,
        "captcha_enabled": cfg.captcha_enabled,
    }
