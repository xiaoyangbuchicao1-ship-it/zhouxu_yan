"""稳账共享审计写入辅助函数。"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone

from backend.adapters.storage.orm_models import BusinessAuditModel


def add_audit_event(
    session,
    *,
    actor_id: str,
    target_account_id: str | None,
    action: str,
    details: dict | None = None,
    resource_type: str = "account",
    resource_id: str | None = None,
    outcome: str = "succeeded",
) -> None:
    session.add(
        BusinessAuditModel(
            id=secrets.token_hex(16),
            actor_id=actor_id,
            target_account_id=target_account_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            details_json=json.dumps(details or {}, ensure_ascii=False, separators=(",", ":")),
            created_at=datetime.now(timezone.utc),
        )
    )
