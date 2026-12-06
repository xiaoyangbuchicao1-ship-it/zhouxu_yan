"""管理台会话工具与技能调用仪表：热账 tool_calls + Run 检查点投影。"""

from __future__ import annotations

import json

from sqlalchemy import select

from backend.adapters.storage.orm_models import ConversationModel, ConversationRunModel
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.core.db import Database
from backend.core.errors import AppError

OUTCOMES = ("ok", "partial", "empty", "error")


def _totals(rows: list[dict]) -> dict:
    calls = sum(r["calls"] for r in rows)
    out = {o: sum(r["calls"] for r in rows if r["outcome"] == o) for o in OUTCOMES}
    total_ms = sum(r["total_ms"] or 0 for r in rows)
    return {
        "calls": calls, **out,
        "avg_ms": int(total_ms / calls) if calls else None,
        "max_ms": max((r["max_ms"] or 0 for r in rows), default=None),
    }


def _skill_id(arguments: object) -> str | None:
    if not isinstance(arguments, dict):
        return None
    sid = arguments.get("skill_id") or arguments.get("name")
    return sid.strip() if isinstance(sid, str) and sid.strip() else None


def skills_from_state(state: dict) -> list[dict]:
    """读取次数来自新 Ledger 消息、旧 records 检查点或回执（按 action_id 去重）。"""
    reads: dict[str, set[str]] = {}
    seen_actions: set[str] = set()
    for msg in state.get("messages") or []:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            fn = call.get("function") or {}
            if fn.get("name") != "read_skill":
                continue
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            sid = _skill_id(args)
            if sid:
                aid = str(call.get("id") or "")
                reads.setdefault(sid, set()).add(aid)
                seen_actions.add(aid)
    for record in state.get("records") or []:
        if not isinstance(record, dict):
            continue
        body = record.get("body") or record.get("updates") or {}
        proposal = body.get("proposal") if isinstance(body, dict) else None
        for req in (proposal.get("action_requests") if isinstance(proposal, dict) else None) or []:
            if isinstance(req, dict) and req.get("tool_name") == "read_skill":
                sid = _skill_id(req.get("arguments"))
                if sid:
                    reads.setdefault(sid, set()).add(str(req.get("action_id")))
                    seen_actions.add(str(req.get("action_id")))
    for res in state.get("tool_results") or []:
        if not isinstance(res, dict) or res.get("tool_name") != "read_skill" or str(res.get("action_id")) in seen_actions:
            continue
        body = res.get("result")
        sid = body.get("skill_id") if isinstance(body, dict) else None
        if isinstance(sid, str) and sid:
            reads.setdefault(sid, set()).add(str(res.get("action_id")))
    active = {s.get("skill_id") for s in state.get("active_skills") or [] if isinstance(s, dict)}
    ids = sorted(set(reads) | {a for a in active if isinstance(a, str)})
    return [{"skill_id": i, "reads": len(reads.get(i, ())), "activated": i in active} for i in ids]


class AdminToolUsageService:
    def __init__(self, database: Database, run_store: SQLiteRunStore):
        self.database = database
        self.run_store = run_store

    def tool_usage(self, *, account_id: str, conversation_id: str) -> dict:
        with self.database.session() as session:
            conv = session.scalar(select(ConversationModel).where(
                ConversationModel.id == conversation_id, ConversationModel.account_id == account_id))
            if conv is None:
                raise AppError("conversation_not_found", status_code=404)
            runs = session.execute(
                select(ConversationRunModel.run_id, ConversationRunModel.status, ConversationRunModel.payload_json)
                .where(ConversationRunModel.conversation_id == conversation_id)
                .order_by(ConversationRunModel.created_at.asc(), ConversationRunModel.run_id.asc())
            ).all()
            conv_mode = conv.mode or "chat"
        rows_by_run: dict[str, list[dict]] = {}
        for row in self.run_store.conversation_tool_usage(conversation_id):
            rows_by_run.setdefault(row["run_id"], []).append(row)
        states = self.run_store.conversation_execution_states(conversation_id)
        out_runs, all_rows = [], []
        for run_id, status, payload_json in runs:
            rows = rows_by_run.get(run_id, [])
            all_rows.extend(rows)
            by_tool: dict[str, list[dict]] = {}
            for r in rows:
                by_tool.setdefault(r["tool"], []).append(r)
            tools = []
            for tool, items in sorted(by_tool.items()):
                codes: dict[str, int] = {}
                for r in items:
                    if r["error_code"]:
                        codes[r["error_code"]] = codes.get(r["error_code"], 0) + r["calls"]
                tools.append({"tool": tool, "source": items[0]["source"], **_totals(items), "error_codes": codes})
            skills = skills_from_state(states.get(run_id, {}))
            out_runs.append({
                "run_id": run_id, "status": status, "mode": self._mode(payload_json, conv_mode),
                "recorded": bool(rows) or bool(skills),
                "totals": _totals(rows), "tools": tools, "skills": skills,
            })
        return {"conversation_id": conversation_id, "totals": _totals(all_rows), "runs": out_runs}

    @staticmethod
    def _mode(payload_json: str | None, fallback: str) -> str:
        if not payload_json:
            return fallback
        try:
            payload = json.loads(payload_json)
        except json.JSONDecodeError as exc:
            raise AppError("run_payload_corrupt", status_code=500) from exc
        mode = payload.get("mode") if isinstance(payload, dict) else None
        return mode if mode in {"chat", "work"} else fallback
