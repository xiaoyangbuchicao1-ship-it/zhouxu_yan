"""管理台总览告警、任务清理、技能总览、系统运维设置与健康检查服务。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from backend.adapters.email.resend import EmailSendResult, send_resend_email
from backend.adapters.llm.credentials import credential_encryption_ready, encrypt_api_key
from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.ops_config import OPS_DEFAULTS, OPS_SETTING_KEY, load_ops_config
from backend.adapters.storage.orm_models import AccountModel, ConversationModel, ConversationRunModel, SystemSettingModel
from backend.config.settings import BACKEND_ROOT, Settings
from backend.core.db import Database
from backend.core.errors import AppError
from backend.domains.maritime.catalog import READY_BUILTIN_METADATA
from backend.skills.registry import default_skill_registry


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


class AdminOpsService:
    def __init__(self, database: Database, settings: Settings):
        self.database = database
        self.settings = settings

    def attention_summary(self) -> dict:
        now = datetime.now(timezone.utc)
        day_ago, week_ago, stuck_before = now - timedelta(hours=24), now - timedelta(days=7), now - timedelta(minutes=60)
        live = ("queued", "running", "pausing")
        with self.database.session() as session:
            def cnt(*conds) -> int:
                return int(session.scalar(select(func.count(ConversationRunModel.run_id)).where(*conds)) or 0)
            base = select(ConversationRunModel, ConversationModel, AccountModel).join(ConversationModel, ConversationModel.id == ConversationRunModel.conversation_id).join(AccountModel, AccountModel.id == ConversationModel.account_id)
            failed_rows = session.execute(base.where(ConversationRunModel.status == "failed", ConversationRunModel.created_at >= week_ago).order_by(ConversationRunModel.created_at.desc(), ConversationRunModel.run_id.desc()).limit(8)).all()
            stuck_rows = session.execute(base.where(ConversationRunModel.status.in_(live), ConversationRunModel.created_at < stuck_before).order_by(ConversationRunModel.created_at.asc()).limit(8)).all()
            return {
                "tasks_24h": cnt(ConversationRunModel.created_at >= day_ago),
                "failed_24h": cnt(ConversationRunModel.status == "failed", ConversationRunModel.created_at >= day_ago),
                "active_tasks": cnt(ConversationRunModel.status.in_(live)),
                "recent_failed": [self._task_view(*row) for row in failed_rows],
                "stuck_tasks": [self._task_view(*row) for row in stuck_rows],
            }

    @staticmethod
    def _task_view(run, conv, acc) -> dict:
        finished, created = _utc(run.completed_at or run.last_event_at), _utc(run.created_at)
        elapsed_ms = max(0, int((finished - created).total_seconds() * 1000)) if finished and created else None
        snapshot = {}
        if getattr(run, "model_snapshot_json", None):
            try:
                parsed = json.loads(run.model_snapshot_json)
                if isinstance(parsed, dict):
                    snapshot = parsed
            except json.JSONDecodeError:
                snapshot = {}
        text = run.answer if run.answer is not None else run.partial_output or ""
        return {
            "run_id": run.run_id, "account_id": acc.id, "account_email": acc.email, "conversation_id": conv.id,
            "question": run.question, "status": run.status, "model": snapshot.get("model_id"),
            "provider": snapshot.get("provider"), "created_at": run.created_at, "completed_at": run.completed_at,
            "elapsed_ms": elapsed_ms, "answer_chars": len(text), "error_code": run.error_code,
        }

    def delete_task(self, *, actor_id: str, run_id: str) -> dict:
        with self.database.session() as session:
            actor = session.get(AccountModel, actor_id)
            if actor is None or actor.role != "admin" or actor.status != "active":
                raise AppError("admin_required", status_code=403)
            row = session.execute(
                select(ConversationRunModel, ConversationModel, AccountModel)
                .join(ConversationModel, ConversationModel.id == ConversationRunModel.conversation_id)
                .join(AccountModel, AccountModel.id == ConversationModel.account_id)
                .where(ConversationRunModel.run_id == run_id)
            ).first()
            if row is None:
                raise AppError("run_not_found", status_code=404)
            run, conv, acc = row
            prev, cid, aid, email, q = run.status, conv.id, acc.id, acc.email, (run.question or "")[:120]
            session.delete(run)
            session.flush()
            add_audit_event(session, actor_id=actor.id, target_account_id=aid, action="task.deleted", resource_type="conversation", resource_id=run_id, details={"conversation_id": cid, "account_email": email, "previous_status": prev, "question": q})
            session.commit()
            return {"deleted": True, "run_id": run_id, "conversation_id": cid, "account_id": aid, "account_email": email, "previous_status": prev}

    def list_skills_overview(self, *, skill_service, account_emails_fn) -> dict:
        skills = []
        for desc in default_skill_registry().descriptors():
            meta = READY_BUILTIN_METADATA.get(desc.skill_id)
            skills.append({
                "id": desc.skill_id,
                "name": meta["display_name"] if meta else desc.name,
                "summary": (meta.get("summary") if meta else None) or desc.description,
                "version": desc.version,
                "visibility": "builtin",
                "mode_scope": meta.get("mode_scope") if meta else desc.mode_scope,
                "status": "ready" if desc.path.is_file() else "unavailable",
                "owner_email": None,
                "updated_at": datetime.fromtimestamp(desc.path.stat().st_mtime, tz=timezone.utc) if desc.path.is_file() else None,
            })
        uploaded_raw = skill_service.uploaded_skills()
        emails = account_emails_fn(item["owner_id"] for item in uploaded_raw)
        uploaded = [{**item, "owner_email": emails.get(item["owner_id"])} for item in uploaded_raw]
        status = "ready" if skills and all(s["status"] == "ready" for s in skills) else "degraded"
        return {"status": status, "total": len(skills), "skills": skills, "uploaded": uploaded}

    def record_skill_removed(self, *, actor_id: str, owner_id: str, skill_id: str, name: str) -> None:
        with self.database.session() as session:
            actor = session.get(AccountModel, actor_id)
            if actor is None or actor.role != "admin" or actor.status != "active":
                raise AppError("admin_required", status_code=403)
            add_audit_event(session, actor_id=actor_id, target_account_id=owner_id, action="skill.removed", resource_type="skill", resource_id=skill_id, details={"name": name})
            session.commit()

    async def resource_health(self, search_service=None) -> dict:
        remote = await search_service.opensearch_status() if search_service is not None else {"counts": {}, "errors": {"cluster": "uninitialized"}}
        rcounts, rerrors = remote.get("counts", {}), remote.get("errors", {})
        sources: dict[str, dict] = {}
        for kind, label in (("laws", "法规"), ("cases", "案例")):
            rc = rcounts.get(kind)
            if isinstance(rc, int) and rc > 0:
                sources[kind] = {"status": "ready", "count": rc, "reason": f"OpenSearch 在线{label}索引已就绪"}
            else:
                sources[kind] = {"status": "unavailable", "reason": f"OpenSearch {label}索引暂未就绪"}
        if self.settings.research_cards.enabled:
            rp = rcounts.get("papers")
            if isinstance(rp, int) and rp > 0:
                sources["papers"] = {"status": "ready", "count": rp, "reason": "OpenSearch 在线论文信息卡索引已就绪"}
            elif "papers" in rerrors or "cluster" in rerrors:
                sources["papers"] = {"status": "unavailable", "reason": "OpenSearch 在线论文信息卡索引未就绪"}
            else:
                skill_raw = (self.settings.research_cards.skill_dir or "").strip()
                configured_skill = Path(skill_raw)
                if skill_raw and not configured_skill.is_absolute():
                    configured_skill = (BACKEND_ROOT.parent / configured_skill).resolve()
                skill_ok = bool(skill_raw) and configured_skill.is_dir()
                sources["papers"] = {"status": "ready" if skill_ok else "degraded", "reason": "论文信息卡与写作规范已启用" if skill_ok else "论文索引由运行服务提供"}
        else:
            sources["papers"] = {"status": "not_configured", "reason": "论文资料服务未启用"}
        states = {i["status"] for i in sources.values()}
        return {"status": "ready" if states == {"ready"} else ("degraded" if "ready" in states else "unavailable"), "sources": sources}

    def runtime_health(self, *, runtime_ready: bool | None, event_hub_present: bool, model_directory_present: bool) -> dict:
        comps: dict[str, dict] = {}
        try:
            with self.database.engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1").scalar_one()
            comps["database"] = {"status": "ready"}
        except (SQLAlchemyError, OSError) as exc:
            comps["database"] = {"status": "unavailable", "reason": type(exc).__name__}
        comps["runtime"] = {"status": "ready" if runtime_ready is True else ("degraded" if runtime_ready is None else "unavailable"), "reason": "运行链路已启动" if runtime_ready is True else ("运行链路尚未就绪" if runtime_ready is None else "模型运行链路不可用")}
        comps["events"] = {"status": "ready" if event_hub_present else "unavailable", "reason": "事件流已接通" if event_hub_present else "事件流未接通"}
        comps["model_directory"] = {"status": "ready" if model_directory_present else "unavailable", "reason": "模型目录已接通" if model_directory_present else "模型目录未接通"}
        states = {i["status"] for i in comps.values()}
        return {"status": "ready" if states == {"ready"} else ("degraded" if "ready" in states else "unavailable"), "components": comps}

    def ops_settings_view(self) -> dict:
        cfg = load_ops_config(self.database)
        return {
            "credential_encryption_ready": credential_encryption_ready(),
            "email_verification_enabled": cfg.email_verification_enabled,
            "allow_password_reset": cfg.allow_password_reset,
            "email_ready": cfg.email_ready,
            "resend_from_email": cfg.resend_from_email,
            "resend_from_name": cfg.resend_from_name,
            "resend_api_key_hint": cfg.resend_api_key_hint,
            "resend_key_configured": bool(cfg.resend_api_key),
            "resend_key_source": cfg.resend_key_source,
            "material_quota_mb": cfg.material_quota_mb,
            "auto_maintenance_enabled": cfg.auto_maintenance_enabled,
            "backup_keep_days": cfg.backup_keep_days,
            "updated_at": cfg.updated_at,
        }

    def update_ops_settings(self, *, actor_id: str, data: dict) -> dict:
        now = datetime.now(timezone.utc)
        with self.database.session() as session:
            actor = session.get(AccountModel, actor_id)
            if actor is None or actor.role != "admin" or actor.status != "active":
                raise AppError("admin_required", status_code=403)
            row = session.get(SystemSettingModel, OPS_SETTING_KEY)
            stored = dict(OPS_DEFAULTS)
            if row is not None and row.value_json:
                try:
                    parsed = json.loads(row.value_json)
                    if isinstance(parsed, dict):
                        stored.update(parsed)
                except json.JSONDecodeError:
                    stored = dict(OPS_DEFAULTS)
            before = dict(stored)
            if "resend_from_email" in data and data["resend_from_email"] is not None:
                fe = str(data["resend_from_email"]).strip()
                if fe and ("@" not in fe or len(fe) > 320):
                    raise AppError("email_invalid", status_code=422)
                stored["resend_from_email"] = fe
            if "resend_from_name" in data and data["resend_from_name"] is not None:
                stored["resend_from_name"] = str(data["resend_from_name"]).strip()[:80] or "舟序 Zhouxu"
            if isinstance(data.get("resend_api_key"), str) and data["resend_api_key"].strip():
                try:
                    stored["resend_api_key_encrypted"], stored["resend_api_key_hint"] = encrypt_api_key(data["resend_api_key"].strip())
                except ValueError as exc:
                    raise AppError(str(exc), status_code=400) from None
            if data.get("clear_resend_api_key"):
                stored["resend_api_key_encrypted"], stored["resend_api_key_hint"] = None, None
            for bk in ("allow_password_reset", "auto_maintenance_enabled"):
                if bk in data and data[bk] is not None:
                    stored[bk] = bool(data[bk])
            if "material_quota_mb" in data and data["material_quota_mb"] is not None:
                q = data["material_quota_mb"]
                if isinstance(q, bool) or not isinstance(q, int) or not 0 <= q <= 1048576:
                    raise AppError("material_quota_invalid", status_code=422)
                stored["material_quota_mb"] = q
            if "backup_keep_days" in data and data["backup_keep_days"] is not None:
                kd = data["backup_keep_days"]
                if isinstance(kd, bool) or not isinstance(kd, int) or not 1 <= kd <= 90:
                    raise AppError("backup_keep_days_invalid", status_code=422)
                stored["backup_keep_days"] = kd
            if "email_verification_enabled" in data and data["email_verification_enabled"] is not None:
                wv = bool(data["email_verification_enabled"])
                if wv:
                    hk = bool(stored.get("resend_api_key_encrypted") or os.environ.get("ZHOUXU_RESEND_API_KEY", "").strip())
                    hf = bool(str(stored.get("resend_from_email") or os.environ.get("ZHOUXU_RESEND_FROM_EMAIL", "")).strip())
                    if not hk or not hf:
                        raise AppError("email_provider_unconfigured", status_code=400)
                stored["email_verification_enabled"] = wv
            if stored != before:
                encoded = json.dumps(stored, ensure_ascii=False, separators=(",", ":"))
                if row is None:
                    session.add(SystemSettingModel(key=OPS_SETTING_KEY, value_json=encoded, updated_at=now))
                else:
                    row.value_json, row.updated_at = encoded, now
                add_audit_event(session, actor_id=actor_id, target_account_id=None, action="system.ops_settings_updated", resource_type="system", resource_id=OPS_SETTING_KEY, details={k: stored[k] for k in ("email_verification_enabled", "allow_password_reset", "material_quota_mb", "auto_maintenance_enabled", "backup_keep_days")})
                session.commit()
        return self.ops_settings_view()

    async def send_test_email(self, *, actor_id: str, to_email: str) -> EmailSendResult:
        target = (to_email or "").strip().lower()
        if not target or "@" not in target or len(target) > 320:
            raise AppError("email_invalid", status_code=422)
        cfg = load_ops_config(self.database)
        res = await send_resend_email(
            api_key=cfg.resend_api_key, from_email=cfg.resend_from_email, from_name=cfg.resend_from_name, to_email=target,
            subject="舟序 Zhouxu · 发信测试邮件",
            html_body="<div style='font-family:sans-serif;padding:24px;'><h3>舟序邮件配置测试成功</h3><p>Resend 发信配置已可用。</p></div>",
            text_body="舟序邮件配置测试成功。",
        )
        with self.database.session() as session:
            add_audit_event(session, actor_id=actor_id, target_account_id=None, action="system.email_tested", resource_type="system", resource_id=OPS_SETTING_KEY, outcome="succeeded" if res.ok else "failed", details={"to": target, "error_code": res.error_code})
            session.commit()
        return res
