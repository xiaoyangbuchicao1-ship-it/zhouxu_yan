"""管理台用户会话只读检索与运行迹线投影服务。"""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select

from backend.adapters.search.sources import annotate_used_sources
from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.orm_models import (
    AccountModel,
    AdminAccountAliasModel,
    ConversationModel,
    ConversationRunModel,
    MaterialModel,
)
from backend.core.db import Database
from backend.core.errors import AppError

logger = logging.getLogger(__name__)
STATUS_BUCKET_VALUES: dict[str, tuple[str, ...]] = {
    "succeeded": ("succeeded",),
    "active": ("queued", "running", "pausing", "paused", "waiting_user"),
    "failed": ("failed", "cancelled"),
}
RAW_STATUS_TO_BUCKET: dict[str, str] = {raw: b for b, raws in STATUS_BUCKET_VALUES.items() for raw in raws}


def _json_dict(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError as exc:
        logger.warning("malformed conversation log JSON: %s", exc)
        return {}


def _json_list(raw: str | None) -> list:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError as exc:
        logger.warning("malformed material_ids JSON: %s", exc)
        return []


def resolve_status_filter(status: str | None, *, allow_no_runs: bool, error_code: str) -> tuple[str | None, tuple[str, ...] | None]:
    if status is None:
        return None, None
    norm = status.strip().lower()
    if not norm or norm == "all":
        return None, None
    if allow_no_runs and norm == "no_runs":
        return "no_runs", ()
    vals = STATUS_BUCKET_VALUES.get(norm)
    if vals is None:
        raise AppError(error_code, status_code=422)
    return norm, vals


class AdminConversationService:
    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _utc(value: datetime) -> datetime:
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)

    @staticmethod
    def _latest_run_field(col):
        return (
            select(col).where(ConversationRunModel.conversation_id == ConversationModel.id)
            .order_by(ConversationRunModel.created_at.desc(), ConversationRunModel.run_id.desc())
            .limit(1).scalar_subquery()
        )

    @staticmethod
    def _account_summary(session, account: AccountModel, actor_id: str | None) -> dict:
        alias = session.get(AdminAccountAliasModel, (actor_id, account.id)) if actor_id else None
        return {
            "id": account.id, "email": account.email, "display_name": account.display_name,
            "alias": (alias.alias or None) if alias else None, "alias_note": (alias.note or None) if alias else None,
        }

    def list_conversations(
        self, *, account_id: str, actor_id: str | None = None, query: str = "",
        mode: str | None = None, archived: bool | None = None, status: str | None = None,
        cursor: str | None = None, limit: int = 20,
    ) -> dict:
        if mode not in {None, "chat", "work"}:
            raise AppError("invalid_conversation_mode", status_code=422)
        bucket, status_values = resolve_status_filter(status, allow_no_runs=True, error_code="invalid_conversation_status")
        if limit < 1 or limit > 100:
            raise AppError("invalid_conversation_limit", status_code=422)
        cursor_time, cursor_id = self._decode_cursor(cursor)
        term = query.strip()[:200]
        with self.database.session() as session:
            account = session.get(AccountModel, account_id)
            if account is None:
                raise AppError("account_not_found", status_code=404)
            acc_summary = self._account_summary(session, account, actor_id)
            rc_sub = select(ConversationRunModel.conversation_id.label("cid"), func.count(ConversationRunModel.run_id).label("rc")).group_by(ConversationRunModel.conversation_id).subquery()
            latest_status, latest_at = self._latest_run_field(ConversationRunModel.status), self._latest_run_field(ConversationRunModel.created_at)
            activity = func.coalesce(latest_at, ConversationModel.created_at)
            conds = [ConversationModel.account_id == account_id]
            if term:
                conds.append(ConversationModel.title.ilike(f"%{term}%"))
            if mode:
                conds.append(ConversationModel.mode == mode)
            if archived is not None:
                conds.append(ConversationModel.archived_at.is_not(None) if archived else ConversationModel.archived_at.is_(None))
            counts = {"all": 0, "succeeded": 0, "active": 0, "failed": 0, "no_runs": 0}
            for rs in session.scalars(select(latest_status).where(*conds)):
                counts["all"] += 1
                if rs is None:
                    counts["no_runs"] += 1
                elif (b := RAW_STATUS_TO_BUCKET.get(rs)):
                    counts[b] += 1
            stmt = select(ConversationModel, func.coalesce(rc_sub.c.rc, 0), latest_status, latest_at).outerjoin(rc_sub, rc_sub.c.cid == ConversationModel.id).where(*conds).order_by(activity.desc(), ConversationModel.id.desc()).limit(limit + 1)
            if bucket == "no_runs":
                stmt = stmt.where(latest_status.is_(None))
            elif status_values:
                stmt = stmt.where(latest_status.in_(status_values))
            if cursor_time is not None:
                stmt = stmt.where(or_(activity < cursor_time, and_(activity == cursor_time, ConversationModel.id < cursor_id)))
            rows = session.execute(stmt).all()
            has_more, rows = len(rows) > limit, rows[:limit]
            convs = [self._summary(c, int(cnt), ls, lra) for c, cnt, ls, lra in rows]
            nc = self._encode_cursor(rows[-1][3] or rows[-1][0].created_at, rows[-1][0].id) if has_more and rows else None
            return {"account": acc_summary, "conversations": convs, "status_counts": counts, "next_cursor": nc}

    def conversation_detail(self, *, actor_id: str, account_id: str, conversation_id: str, cursor: str | None = None, limit: int = 50, request_id: str | None = None) -> dict:
        if limit < 1 or limit > 100:
            raise AppError("invalid_conversation_limit", status_code=422)
        cursor_time, cursor_id = self._decode_cursor(cursor)
        with self.database.session() as session:
            conv = session.scalar(select(ConversationModel).where(ConversationModel.id == conversation_id, ConversationModel.account_id == account_id))
            if conv is None:
                raise AppError("conversation_not_found", status_code=404)
            count = int(session.scalar(select(func.count(ConversationRunModel.run_id)).where(ConversationRunModel.conversation_id == conversation_id)) or 0)
            latest_status = session.scalar(select(ConversationRunModel.status).where(ConversationRunModel.conversation_id == conversation_id).order_by(ConversationRunModel.created_at.desc(), ConversationRunModel.run_id.desc()).limit(1))
            stmt = select(ConversationRunModel).where(ConversationRunModel.conversation_id == conversation_id).order_by(ConversationRunModel.created_at.asc(), ConversationRunModel.run_id.asc()).limit(limit + 1)
            if cursor_time is not None:
                stmt = stmt.where(or_(ConversationRunModel.created_at > cursor_time, and_(ConversationRunModel.created_at == cursor_time, ConversationRunModel.run_id > cursor_id)))
            rows = list(session.scalars(stmt).all())
            has_more, rows = len(rows) > limit, rows[:limit]
            acc = session.get(AccountModel, account_id)
            acc_summary = self._account_summary(session, acc, actor_id) if acc else None
            mids = {m for row in rows for m in _json_list(row.material_ids_json) if isinstance(m, str) and m.strip()}
            mmap = {}
            if mids:
                for mat in session.scalars(select(MaterialModel).where(MaterialModel.account_id == account_id, MaterialModel.id.in_(list(mids)))).all():
                    mmap[mat.id] = {"material_id": mat.id, "filename": mat.filename, "media_type": mat.media_type, "size_bytes": mat.size_bytes, "status": mat.status}
            runs = [self._run_log(r, material_map=mmap) for r in rows]
            nc = self._encode_cursor(rows[-1].created_at, rows[-1].run_id) if has_more and rows else None
            add_audit_event(session, actor_id=actor_id, target_account_id=account_id, action="conversation.log_viewed", resource_type="conversation", resource_id=conversation_id, details={"cursor": cursor, "limit": limit, "result_count": len(runs), "request_id": request_id})
            session.commit()
            return {"account": acc_summary, "conversation": self._summary(conv, count, latest_status), "runs": runs, "next_cursor": nc}

    def resolve_run_artifact(self, *, account_id: str, conversation_id: str, run_id: str, artifact_id: str) -> dict:
        with self.database.session() as session:
            if session.scalar(select(ConversationModel.id).where(ConversationModel.id == conversation_id, ConversationModel.account_id == account_id)) is None:
                raise AppError("conversation_not_found", status_code=404)
            run = session.scalar(select(ConversationRunModel).where(ConversationRunModel.run_id == run_id, ConversationRunModel.conversation_id == conversation_id))
            if run is None:
                raise AppError("artifact_not_found", status_code=404)
            progress = _json_dict(run.progress_json)
            selected = next((i for i in (progress.get("artifacts") or []) if isinstance(i, dict) and i.get("artifact_id") == artifact_id), None)
            if selected is None or not isinstance(selected.get("relative_path"), str) or not selected["relative_path"]:
                raise AppError("artifact_not_found", status_code=404)
            return dict(selected)

    @staticmethod
    def _summary(conv, count: int, latest_status: str | None, latest_run_at: datetime | None = None) -> dict:
        return {"id": conv.id, "account_id": conv.account_id, "title": conv.title, "mode": conv.mode or "chat", "archived": conv.archived_at is not None, "run_count": count, "latest_status": latest_status, "latest_run_at": latest_run_at, "created_at": conv.created_at, "updated_at": conv.updated_at}

    @classmethod
    def _run_log(cls, run: ConversationRunModel, *, material_map: dict[str, dict] | None = None) -> dict:
        snap = _json_dict(run.model_snapshot_json) or (_json_dict(run.payload_json).get("model_snapshot") or {})
        if not isinstance(snap, dict):
            snap = {}
        progress = _json_dict(run.progress_json)
        answer_text = run.answer if run.answer is not None else run.partial_output
        sources = annotate_used_sources(cls._public_sources(progress), answer_text)
        source_summary: dict[str, int] = {"total": len(sources)}
        for src in sources:
            k = src.get("kind") or "other"
            source_summary[k] = source_summary.get(k, 0) + 1
        finished = run.completed_at or run.last_event_at
        elapsed_ms = max(0, int((cls._utc(finished) - cls._utc(run.created_at)).total_seconds() * 1000)) if finished else None
        first_delta_ms = max(0, int((cls._utc(run.first_delta_at) - cls._utc(run.created_at)).total_seconds() * 1000)) if run.first_delta_at else None
        raw_guidance = progress.get("continuation_guidance")
        guidance = [str(i).strip() for i in raw_guidance if isinstance(i, str) and i.strip()] if isinstance(raw_guidance, list) else []
        comp = progress.get("context_compaction_count")
        cu = progress.get("current_unit")
        return {
            "run_id": run.run_id, "user_question": run.question, "public_answer": answer_text,
            "status": run.status, "model": snap.get("model_id"), "provider": snap.get("provider"),
            "protocol": snap.get("protocol"), "thinking_mode": snap.get("thinking_mode"),
            "created_at": run.created_at, "first_event_at": run.first_event_at, "first_delta_at": run.first_delta_at,
            "completed_at": run.completed_at, "first_delta_ms": first_delta_ms, "elapsed_ms": elapsed_ms,
            "error_code": run.error_code, "error_message": run.error.strip() if isinstance(run.error, str) and run.error.strip() else None,
            "current_unit": cu if isinstance(cu, str) and cu.strip() else None,
            "context_compaction_count": int(comp) if isinstance(comp, int) and comp >= 0 else 0,
            "continuation_guidance": guidance, "source_summary": source_summary,
            "materials": [material_map[mid] for mid in _json_list(run.material_ids_json) if material_map and mid in material_map],
            "tool_traces": cls._public_tool_traces(progress), "sources": sources,
            "artifacts": cls._public_artifacts(progress),
        }

    @staticmethod
    def _public_tool_traces(progress: dict) -> list[dict]:
        out = []
        for item in progress.get("tool_traces") or [] if isinstance(progress.get("tool_traces"), list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("tool_name"), str) or not isinstance(item.get("tool_label"), str):
                continue
            clean = {"tool_name": item["tool_name"], "tool_label": item["tool_label"], "status": "failed" if item.get("status") == "failed" else "succeeded"}
            if isinstance(item.get("query"), str) and item["query"].strip():
                clean["query"] = item["query"].strip()[:160]
            if isinstance(item.get("result_count"), int) and not isinstance(item.get("result_count"), bool) and item["result_count"] >= 0:
                clean["result_count"] = item["result_count"]
            if isinstance(item.get("summary"), str) and item["summary"].strip():
                clean["summary"] = item["summary"].strip()[:160]
            out.append(clean)
        return out

    @staticmethod
    def _public_sources(progress: dict) -> list[dict]:
        allowed = {"source_id", "kind", "title", "locator", "section", "version_date", "version_label", "authors", "collection", "url", "domain", "snippet", "verified_read", "used_in_answer"}
        out = []
        for v in progress.get("source_refs") or [] if isinstance(progress.get("source_refs"), list) else []:
            if not isinstance(v, dict) or not isinstance(v.get("source_id"), str) or not isinstance(v.get("title"), str) or not v["title"].strip():
                continue
            item = {k: v[k] for k in allowed if k in v and v[k] is not None}
            if item.get("kind") not in {"law", "case", "paper", "web"}:
                item.pop("kind", None)
            if isinstance(item.get("authors"), (list, tuple)):
                item["authors"] = "、".join(str(a).strip() for a in item["authors"] if str(a).strip())
            elif item.get("authors") is not None and not isinstance(item.get("authors"), str):
                item.pop("authors", None)
            out.append(item)
        return out

    @staticmethod
    def _public_artifacts(progress: dict) -> list[dict]:
        allowed = {"artifact_id", "name", "media_type", "size_bytes", "sha256", "version", "kind", "preview_artifact_id"}
        out = []
        for v in progress.get("artifacts") or [] if isinstance(progress.get("artifacts"), list) else []:
            if not isinstance(v, dict) or not all(isinstance(v.get(k), str) and v[k] for k in ("artifact_id", "name", "media_type", "sha256")):
                continue
            if not isinstance(v.get("size_bytes"), int) or v["size_bytes"] < 0:
                continue
            item = {k: v[k] for k in allowed if k in v and v[k] is not None}
            if item.get("kind") not in {"document", "preview", "file"}:
                item.pop("kind", None)
            out.append(item)
        return out

    @staticmethod
    def _encode_cursor(value: datetime, row_id: str) -> str:
        payload = json.dumps({"time": AdminConversationService._utc(value).isoformat(), "id": row_id}, separators=(",", ":")).encode("utf-8")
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
            raise AppError("invalid_conversation_cursor", status_code=422) from None
        if not isinstance(rid, str) or not rid:
            raise AppError("invalid_conversation_cursor", status_code=422)
        return ts, rid
