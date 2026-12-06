"""管理台账户治理、初始管理员保护、能力授权与审计查询服务。"""

from __future__ import annotations

import base64
import json
import os
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import aliased

from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.orm_models import (
    AccountCapabilityGrantModel,
    AccountModel,
    AdminAccountAliasModel,
    BusinessAuditModel,
    ConversationModel,
    ConversationRunModel,
    MaterialModel,
    ModelAccessGroupModel,
    SessionModel,
    SkillModel,
)
from backend.core.db import Database
from backend.core.errors import AppError

_MODEL_POLICIES = {"default", "allowlist", "disabled"}
_SKILL_POLICIES = {"default", "builtin_only", "disabled"}
_ACTIVE_RUN_STATUSES = ("queued", "preparing", "running", "pausing", "resuming", "retrying")
AUDIT_CATEGORY_RESOURCES: dict[str, tuple[str, ...]] = {
    "account": ("account",),
    "capability": ("account_capability",),
    "model": ("model_provider", "model_profile"),
    "conversation": ("conversation", "material", "artifact"),
    "skill": ("skill",),
    "auth": ("auth",),
    "system": ("system",),
}
OPERATION_RESOURCES: tuple[str, ...] = ("account", "account_capability", "model_provider", "model_profile", "skill", "system")
_RESOURCE_TO_CATEGORY: dict[str, str] = {r: c for c, rs in AUDIT_CATEGORY_RESOURCES.items() for r in rs}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class AdminAccountsService:
    def __init__(self, database: Database, *, bootstrap_admin_email: str = ""):
        self.database = database
        self.bootstrap_admin_email = bootstrap_admin_email.strip().lower()

    def _is_bootstrap_admin(self, email: str) -> bool:
        configured = os.environ.get("ZHOUXU_ADMIN_EMAIL", "").strip().lower() or self.bootstrap_admin_email
        return bool(configured) and email.strip().lower() == configured

    @staticmethod
    def _account_view(account: AccountModel, alias_row: AdminAccountAliasModel | None = None) -> dict:
        return {
            "id": account.id,
            "email": account.email,
            "display_name": account.display_name,
            "alias": (alias_row.alias or None) if alias_row is not None else None,
            "alias_note": (alias_row.note or None) if alias_row is not None else None,
            "status": account.status,
            "role": account.role,
            "register_ip": getattr(account, "register_ip", None) or None,
            "created_at": _utc(account.created_at),
            "updated_at": _utc(account.updated_at),
        }

    def list_accounts_page(
        self, *, query: str = "", status: str | None = None, role: str | None = None,
        page: int = 1, page_size: int = 20, actor_id: str | None = None,
    ) -> dict:
        if page < 1 or page_size < 1 or page_size > 100:
            raise AppError("invalid_account_pagination", status_code=422)
        if status is not None and status not in {"active", "disabled"}:
            raise AppError("invalid_account_status", status_code=422)
        if role is not None and role not in {"user", "admin"}:
            raise AppError("invalid_account_role", status_code=422)
        with self.database.session() as session:
            if actor_id:
                stmt = select(AccountModel, AdminAccountAliasModel).outerjoin(
                    AdminAccountAliasModel,
                    and_(AdminAccountAliasModel.admin_account_id == actor_id, AdminAccountAliasModel.target_account_id == AccountModel.id),
                )
                cnt_stmt = select(func.count(AccountModel.id)).outerjoin(
                    AdminAccountAliasModel,
                    and_(AdminAccountAliasModel.admin_account_id == actor_id, AdminAccountAliasModel.target_account_id == AccountModel.id),
                )
            else:
                stmt, cnt_stmt = select(AccountModel), select(func.count(AccountModel.id))
            if query.strip():
                needle = f"%{query.strip().lower()}%"
                preds = [func.lower(AccountModel.email).like(needle), func.lower(AccountModel.display_name).like(needle)]
                if actor_id:
                    preds.extend([
                        func.lower(func.coalesce(AdminAccountAliasModel.alias, "")).like(needle),
                        func.lower(func.coalesce(AdminAccountAliasModel.note, "")).like(needle),
                    ])
                pred = or_(*preds)
                stmt, cnt_stmt = stmt.where(pred), cnt_stmt.where(pred)
            if status is not None:
                stmt, cnt_stmt = stmt.where(AccountModel.status == status), cnt_stmt.where(AccountModel.status == status)
            if role is not None:
                stmt, cnt_stmt = stmt.where(AccountModel.role == role), cnt_stmt.where(AccountModel.role == role)
            total = int(session.scalar(cnt_stmt) or 0)
            total_pages = max(1, (total + page_size - 1) // page_size)
            effective_page = min(page, total_pages)
            ordered = stmt.order_by(AccountModel.created_at.desc(), AccountModel.id).offset((effective_page - 1) * page_size).limit(page_size)
            views = (
                [self._account_view(a, alias) for a, alias in session.execute(ordered).all()]
                if actor_id
                else [self._account_view(a) for a in session.scalars(ordered).all()]
            )
            return {"accounts": views, "query": query, "status": status, "role": role, "page": effective_page, "page_size": page_size, "total": total, "total_pages": total_pages}

    def overview_counts(self) -> dict:
        since = _now() - timedelta(hours=24)
        with self.database.session() as session:
            return {
                "total_accounts": int(session.scalar(select(func.count(AccountModel.id))) or 0),
                "active_accounts": int(session.scalar(select(func.count(AccountModel.id)).where(AccountModel.status == "active")) or 0),
                "disabled_accounts": int(session.scalar(select(func.count(AccountModel.id)).where(AccountModel.status == "disabled")) or 0),
                "admin_accounts": int(session.scalar(select(func.count(AccountModel.id)).where(AccountModel.role == "admin")) or 0),
                "audit_events": int(session.scalar(select(func.count(BusinessAuditModel.id)).where(BusinessAuditModel.created_at >= since)) or 0),
            }

    def account_emails(self, account_ids) -> dict[str, str]:
        ids = list({i for i in account_ids if i})
        if not ids:
            return {}
        with self.database.session() as session:
            return {r[0]: r[1] for r in session.execute(select(AccountModel.id, AccountModel.email).where(AccountModel.id.in_(ids))).all()}

    def update_account(self, *, actor_id: str, account_id: str, status: str | None = None, role: str | None = None) -> dict:
        if status is not None and status not in {"active", "disabled"}:
            raise AppError("invalid_account_status", status_code=422)
        if role is not None and role not in {"user", "admin"}:
            raise AppError("invalid_account_role", status_code=422)
        if status is None and role is None:
            raise AppError("account_change_required", status_code=400)
        with self.database.session() as session:
            if self.database.engine.dialect.name == "sqlite":
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            actor = session.get(AccountModel, actor_id)
            if actor is None or actor.role != "admin" or actor.status != "active":
                raise AppError("admin_required", status_code=403)
            target = session.get(AccountModel, account_id)
            if target is None:
                raise AppError("account_not_found", status_code=404)
            old_status, old_role = target.status, target.role
            next_status = status if status is not None else old_status
            next_role = role if role is not None else old_role
            if self._is_bootstrap_admin(target.email) and (next_status != "active" or next_role != "admin"):
                raise AppError("bootstrap_admin_protected", "系统初始管理员不可停用、降级或删除。", status_code=400)
            if next_status == old_status and next_role == old_role:
                return self._account_view(target, session.get(AdminAccountAliasModel, (actor.id, target.id)))
            if old_role == "admin" and (next_role != "admin" or next_status != "active"):
                live = session.scalar(select(func.count(AccountModel.id)).where(AccountModel.role == "admin", AccountModel.status == "active")) or 0
                if live <= 1:
                    raise AppError("last_admin_required", status_code=400)
            if target.id == actor.id:
                raise AppError("cannot_change_self", status_code=400)
            target.status, target.role, target.updated_at = next_status, next_role, _now()
            if next_status != "active":
                for live in session.scalars(select(SessionModel).where(SessionModel.account_id == target.id, SessionModel.revoked_at.is_(None))):
                    live.revoked_at = target.updated_at
            for field, (before, after) in (("status", (old_status, next_status)), ("role", (old_role, next_role))):
                if before != after:
                    add_audit_event(session, actor_id=actor.id, target_account_id=target.id, action=f"account.{field}_changed", details={"from": before, "to": after})
            session.commit()
            return self._account_view(target, session.get(AdminAccountAliasModel, (actor.id, target.id)))

    def set_account_alias(self, *, actor_id: str, account_id: str, alias: str = "", note: str = "") -> dict:
        ca, cn = (alias or "").strip()[:80], (note or "").strip()[:240]
        with self.database.session() as session:
            actor = session.get(AccountModel, actor_id)
            if actor is None or actor.role != "admin" or actor.status != "active":
                raise AppError("admin_required", status_code=403)
            target = session.get(AccountModel, account_id)
            if target is None:
                raise AppError("account_not_found", status_code=404)
            row = session.get(AdminAccountAliasModel, (actor.id, target.id))
            if not ca and not cn:
                if row is not None:
                    session.delete(row)
                    row = None
                    session.commit()
                return self._account_view(target, None)
            if row is None:
                row = AdminAccountAliasModel(admin_account_id=actor.id, target_account_id=target.id, alias=ca, note=cn, updated_at=_now())
                session.add(row)
            else:
                row.alias, row.note, row.updated_at = ca, cn, _now()
            session.commit()
            return self._account_view(target, row)

    def delete_account(self, *, actor_id: str, account_id: str, force: bool = False) -> dict:
        with self.database.session() as session:
            if self.database.engine.dialect.name == "sqlite":
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            actor = session.get(AccountModel, actor_id)
            if actor is None or actor.role != "admin" or actor.status != "active":
                raise AppError("admin_required", status_code=403)
            target = session.get(AccountModel, account_id)
            if target is None:
                raise AppError("account_not_found", status_code=404)
            if self._is_bootstrap_admin(target.email):
                raise AppError("bootstrap_admin_protected", "系统初始管理员不可停用、降级或删除。", status_code=400)
            if target.id == actor.id:
                raise AppError("cannot_delete_self", status_code=400)
            if target.role == "admin" and target.status == "active":
                live = session.scalar(select(func.count(AccountModel.id)).where(AccountModel.role == "admin", AccountModel.status == "active")) or 0
                if live <= 1:
                    raise AppError("last_admin_required", status_code=400)
            active_runs = session.scalar(
                select(func.count(ConversationRunModel.run_id))
                .join(ConversationModel, ConversationModel.id == ConversationRunModel.conversation_id)
                .where(ConversationModel.account_id == target.id, ConversationRunModel.status.in_(_ACTIVE_RUN_STATUSES))
            ) or 0
            if active_runs > 0 and not force:
                raise AppError("account_has_active_runs", status_code=409)
            conv_ids = list(session.scalars(select(ConversationModel.id).where(ConversationModel.account_id == target.id)).all())
            mat_keys = list(session.scalars(select(MaterialModel.storage_key).where(MaterialModel.account_id == target.id)).all())
            skills_deleted = int(session.scalar(select(func.count(SkillModel.id)).where(SkillModel.owner_id == target.id)) or 0)
            did, demail, dname, drole = target.id, target.email, target.display_name, target.role
            session.execute(delete(AdminAccountAliasModel).where(or_(AdminAccountAliasModel.admin_account_id == did, AdminAccountAliasModel.target_account_id == did)))
            session.execute(delete(BusinessAuditModel).where(BusinessAuditModel.actor_id == did))
            session.execute(update(BusinessAuditModel).where(BusinessAuditModel.target_account_id == did).values(target_account_id=None))
            session.delete(target)
            session.flush()
            add_audit_event(session, actor_id=actor.id, target_account_id=None, action="account.deleted", resource_type="account", resource_id=did, details={"email": demail, "display_name": dname, "role": drole, "conversations_deleted": len(conv_ids), "materials_deleted": len(mat_keys), "skills_deleted": skills_deleted, "forced": bool(force), "active_runs_terminated": int(active_runs)})
            session.commit()
            return {"account_id": did, "email": demail, "conversation_ids": conv_ids, "material_storage_keys": mat_keys, "skills_deleted": skills_deleted, "active_runs_terminated": int(active_runs)}

    def list_capabilities(self) -> list[dict]:
        with self.database.session() as session:
            rows = session.execute(
                select(AccountModel, AccountCapabilityGrantModel, ModelAccessGroupModel)
                .outerjoin(AccountCapabilityGrantModel, AccountCapabilityGrantModel.account_id == AccountModel.id)
                .outerjoin(ModelAccessGroupModel, ModelAccessGroupModel.id == AccountCapabilityGrantModel.group_id)
                .order_by(AccountModel.created_at.desc(), AccountModel.id)
            ).all()
            usage_map = {
                str(aid): int(total or 0)
                for aid, total in session.execute(select(MaterialModel.account_id, func.coalesce(func.sum(MaterialModel.size_bytes), 0)).group_by(MaterialModel.account_id)).all()
            }
            return [
                {
                    "account_id": acc.id, "email": acc.email, "display_name": acc.display_name,
                    "model_policy": g.model_policy if g else "default",
                    "allowed_models": json.loads(g.allowed_models_json or "[]") if g else [],
                    "group_id": grp.id if grp else None, "group_name": grp.name if grp else None,
                    "group_allowed_models": json.loads(grp.allowed_models_json or "[]") if grp else [],
                    "skill_policy": g.skill_policy if g else "default",
                    "can_upload_skill": bool(g.can_upload_skill) if g else True,
                    "material_quota_mb": g.material_quota_mb if g else None,
                    "material_used_bytes": usage_map.get(acc.id, 0),
                    "updated_at": g.updated_at if g else None,
                }
                for acc, g, grp in rows
            ]

    def update_capability(self, *, actor_id: str, account_id: str, data: dict) -> dict:
        mp, am, gid, cg = data.get("model_policy"), data.get("allowed_models"), data.get("group_id"), bool(data.get("clear_group"))
        sp, cus, mq, cmq = data.get("skill_policy"), data.get("can_upload_skill"), data.get("material_quota_mb"), bool(data.get("clear_material_quota"))
        if mp is not None and mp not in _MODEL_POLICIES:
            raise AppError("capability_model_policy_invalid", status_code=422)
        if sp is not None and sp not in _SKILL_POLICIES:
            raise AppError("capability_skill_policy_invalid", status_code=422)
        if am is not None:
            am = list(dict.fromkeys(i.strip() for i in am if isinstance(i, str) and i.strip()))
        if mp == "allowlist" and am is not None and not am:
            raise AppError("capability_model_list_required", status_code=422)
        if all(v is None for v in (mp, am, gid, sp, cus, mq)) and not cmq and not cg:
            raise AppError("capability_change_required", status_code=422)
        now = _now()
        with self.database.session() as session:
            actor = session.get(AccountModel, actor_id)
            if actor is None or actor.role != "admin" or actor.status != "active":
                raise AppError("admin_required", status_code=403)
            account = session.get(AccountModel, account_id)
            if account is None:
                raise AppError("account_not_found", status_code=404)
            target_group = None
            if cg:
                resolved_gid = None
            elif gid is not None:
                trimmed = gid.strip()
                if not trimmed:
                    resolved_gid = None
                else:
                    target_group = session.get(ModelAccessGroupModel, trimmed)
                    if target_group is None:
                        raise AppError("model_group_not_found", status_code=404)
                    resolved_gid = target_group.id
            grant = session.get(AccountCapabilityGrantModel, account_id)
            if grant is None:
                grant = AccountCapabilityGrantModel(account_id=account_id, model_policy="default", allowed_models_json=None, group_id=None, skill_policy="default", can_upload_skill=True, material_quota_mb=None, updated_at=now)
                session.add(grant)
                session.flush()
            before = (grant.model_policy, grant.allowed_models_json, grant.group_id, grant.skill_policy, bool(grant.can_upload_skill), grant.material_quota_mb)
            if mp is not None:
                grant.model_policy = mp
            if am is not None:
                grant.allowed_models_json = json.dumps(am, ensure_ascii=False, separators=(",", ":"))
            if cg or gid is not None:
                grant.group_id = resolved_gid
            elif grant.group_id:
                target_group = session.get(ModelAccessGroupModel, grant.group_id)
            if sp is not None:
                grant.skill_policy = sp
            if cus is not None:
                grant.can_upload_skill = cus
            if cmq:
                grant.material_quota_mb = None
            elif mq is not None:
                grant.material_quota_mb = int(mq)
            after = (grant.model_policy, grant.allowed_models_json, grant.group_id, grant.skill_policy, bool(grant.can_upload_skill), grant.material_quota_mb)
            used_bytes = int(session.scalar(select(func.coalesce(func.sum(MaterialModel.size_bytes), 0)).where(MaterialModel.account_id == account_id)) or 0)
            if after != before:
                grant.updated_at = now
                add_audit_event(session, actor_id=actor_id, target_account_id=account_id, action="account.capability_changed", resource_type="account_capability", resource_id=account_id, details={"model_policy": grant.model_policy, "allowed_models": json.loads(grant.allowed_models_json) if grant.allowed_models_json else [], "group_id": grant.group_id, "skill_policy": grant.skill_policy, "can_upload_skill": bool(grant.can_upload_skill), "material_quota_mb": grant.material_quota_mb})
                session.commit()
            return {
                "account_id": account.id, "email": account.email, "display_name": account.display_name,
                "model_policy": grant.model_policy, "allowed_models": json.loads(grant.allowed_models_json) if grant.allowed_models_json else [],
                "group_id": target_group.id if target_group else None, "group_name": target_group.name if target_group else None,
                "group_allowed_models": json.loads(target_group.allowed_models_json or "[]") if target_group else [],
                "skill_policy": grant.skill_policy, "can_upload_skill": bool(grant.can_upload_skill),
                "material_quota_mb": grant.material_quota_mb, "material_used_bytes": used_bytes, "updated_at": grant.updated_at,
            }

    def audit_summary(self) -> dict:
        since = _now() - timedelta(hours=24)
        with self.database.session() as session:
            def cnt(*conds) -> int:
                return int(session.scalar(select(func.count(BusinessAuditModel.id)).where(BusinessAuditModel.created_at >= since, *conds)) or 0)
            disabled = int(session.scalar(select(func.count(AccountModel.id)).where(AccountModel.status == "disabled")) or 0)
            return {
                "operations_24h": cnt(BusinessAuditModel.resource_type != "auth", BusinessAuditModel.action != "conversation.log_viewed"),
                "logins_24h": cnt(BusinessAuditModel.action == "auth.login"),
                "login_failures_24h": cnt(BusinessAuditModel.action == "auth.login_failed"),
                "conversation_views_24h": cnt(BusinessAuditModel.action == "conversation.log_viewed"),
                "disabled_accounts": disabled,
            }

    def query_audit(self, *, category: str | None = None, outcome: str | None = None, query: str = "", cursor: str | None = None, limit: int = 50, actor_id: str | None = None) -> dict:
        if limit < 1 or limit > 200:
            raise AppError("invalid_audit_limit", status_code=422)
        nc = category.strip().lower() if category and category.strip().lower() != "all" else None
        if nc is not None and nc != "operations" and nc not in AUDIT_CATEGORY_RESOURCES:
            raise AppError("invalid_audit_category", status_code=422)
        no = outcome.strip().lower() if outcome and outcome.strip().lower() != "all" else None
        if no is not None and no not in {"succeeded", "failed"}:
            raise AppError("invalid_audit_outcome", status_code=422)
        cursor_time, cursor_id = self._decode_cursor(cursor)
        term, actor_a, target_a = query.strip()[:200], aliased(AccountModel), aliased(AccountModel)
        with self.database.session() as session:
            base = []
            if no is not None:
                base.append(BusinessAuditModel.outcome == no)
            if term:
                pat = f"%{term}%"
                base.append(or_(actor_a.email.ilike(pat), target_a.email.ilike(pat), BusinessAuditModel.action.ilike(pat), BusinessAuditModel.resource_id.ilike(pat)))
            counts = {"all": 0, "operations": 0, **{c: 0 for c in AUDIT_CATEGORY_RESOURCES}}
            cstmt = select(BusinessAuditModel.resource_type).join(actor_a, actor_a.id == BusinessAuditModel.actor_id).outerjoin(target_a, target_a.id == BusinessAuditModel.target_account_id)
            if base:
                cstmt = cstmt.where(*base)
            for rt in session.scalars(cstmt):
                counts["all"] += 1
                cat = _RESOURCE_TO_CATEGORY.get(rt or "account")
                if cat:
                    counts[cat] += 1
                if rt in OPERATION_RESOURCES:
                    counts["operations"] += 1
            stmt = select(BusinessAuditModel, actor_a, target_a).join(actor_a, actor_a.id == BusinessAuditModel.actor_id).outerjoin(target_a, target_a.id == BusinessAuditModel.target_account_id).order_by(BusinessAuditModel.created_at.desc(), BusinessAuditModel.id.desc()).limit(limit + 1)
            if base:
                stmt = stmt.where(*base)
            if nc is not None:
                stmt = stmt.where(BusinessAuditModel.resource_type.in_(OPERATION_RESOURCES if nc == "operations" else AUDIT_CATEGORY_RESOURCES[nc]))
            if cursor_time is not None:
                stmt = stmt.where(or_(BusinessAuditModel.created_at < cursor_time, and_(BusinessAuditModel.created_at == cursor_time, BusinessAuditModel.id < cursor_id)))
            rows = session.execute(stmt).all()
            has_more, rows = len(rows) > limit, rows[:limit]
            alias_map: dict[str, str] = {}
            if actor_id and rows:
                tids = list({e.target_account_id for e, _, _ in rows if e.target_account_id})
                if tids:
                    alias_map = {r.target_account_id: r.alias for r in session.scalars(select(AdminAccountAliasModel).where(AdminAccountAliasModel.admin_account_id == actor_id, AdminAccountAliasModel.target_account_id.in_(tids))).all() if r.alias}
            events = [
                {
                    "id": e.id, "action": e.action, "actor_id": e.actor_id, "actor_email": aa.email,
                    "target_account_id": e.target_account_id, "target_email": ta.email if ta else None,
                    "target_alias": alias_map.get(e.target_account_id or "") or None,
                    "resource_type": e.resource_type or "account", "resource_id": e.resource_id,
                    "outcome": e.outcome or "succeeded", "details": json.loads(e.details_json) if e.details_json else {},
                    "created_at": _utc(e.created_at),
                }
                for e, aa, ta in rows
            ]
            next_cursor = self._encode_cursor(rows[-1][0].created_at, rows[-1][0].id) if has_more and rows else None
            return {"events": events, "category_counts": counts, "next_cursor": next_cursor}

    @staticmethod
    def _encode_cursor(value: datetime, row_id: str) -> str:
        payload = json.dumps({"time": _utc(value).isoformat(), "id": row_id}, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_cursor(value: str | None) -> tuple[datetime | None, str | None]:
        if value is None:
            return None, None
        try:
            padded = value + "=" * (-len(value) % 4)
            payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
            ts, rid = datetime.fromisoformat(payload["time"]), payload["id"]
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            raise AppError("invalid_audit_cursor", status_code=422) from None
        if not isinstance(rid, str) or not rid:
            raise AppError("invalid_audit_cursor", status_code=422)
        return ts, rid
