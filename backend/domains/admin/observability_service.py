"""管理台宏观运营聚合与微观全链路 Trace 查询服务（严格脱敏、无记录不伪造 0）。"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend.adapters.storage.orm_models import AccountModel, ConversationModel, ConversationRunModel
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.adapters.storage.telemetry_sanitize import sanitize_telemetry_text
from backend.contracts.admin_observability import (
    AdminMacroObservabilityResponse,
    AdminObservabilityRunItem,
    AdminObservabilityRunsResponse,
    AdminRunTraceResponse,
    MicroTraceModelCall,
    MicroTraceRound,
    MicroTraceSummary,
    MicroTraceToolCall,
    ObservabilityFilterAccount,
    ObservabilityFilterOptions,
)
from backend.core.db import Database
from backend.core.errors import AppError
from backend.domains.admin.observability_aggregations import (
    build_core_macro_stats,
    build_model_breakdown,
    build_tool_ranking,
    build_trends,
    filter_where,
    ratio,
)


class AdminObservabilityService:
    def __init__(self, database: Database, run_store: SQLiteRunStore):
        self._db = database
        self._run_store = run_store

    def _steady_metadata(
        self, run_ids: list[str], account_ids: set[str], conversation_ids: set[str]
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        acc_labels: dict[str, str] = {}
        conv_titles: dict[str, str] = {}
        questions: dict[str, str] = {}
        with self._db.session() as session:
            if account_ids:
                rows = session.execute(
                    select(AccountModel.id, AccountModel.display_name, AccountModel.email).where(AccountModel.id.in_(account_ids))
                ).all()
                for aid, dname, email in rows:
                    acc_labels[aid] = dname or email
            if conversation_ids:
                crows = session.execute(
                    select(ConversationModel.id, ConversationModel.title).where(ConversationModel.id.in_(conversation_ids))
                ).all()
                for cid, title in crows:
                    conv_titles[cid] = title
            if run_ids:
                rrows = session.execute(
                    select(ConversationRunModel.run_id, ConversationRunModel.question).where(ConversationRunModel.run_id.in_(run_ids))
                ).all()
                for rid, q in rrows:
                    if q:
                        questions[rid] = sanitize_telemetry_text(q, max_chars=160) or ""
        return acc_labels, conv_titles, questions

    def _filter_options(self) -> ObservabilityFilterOptions:
        try:
            with closing(self._run_store.telemetry._ro()) as db:
                models = [
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT model_profile_id FROM run_telemetry_summary WHERE model_profile_id IS NOT NULL ORDER BY model_profile_id"
                    ).fetchall()
                ]
                protocols = [
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT protocol FROM run_telemetry_summary WHERE protocol IS NOT NULL ORDER BY protocol"
                    ).fetchall()
                ]
                acc_ids = {
                    r[0]
                    for r in db.execute("SELECT DISTINCT account_id FROM run_telemetry_summary WHERE account_id IS NOT NULL").fetchall()
                }
        except sqlite3.Error as exc:
            raise AppError("storage_unavailable", "读取可观测筛选项失败", status_code=503, recoverable=True) from exc

        acc_labels, _, _ = self._steady_metadata([], acc_ids, set())
        accounts = [ObservabilityFilterAccount(account_id=aid, label=acc_labels.get(aid, aid)) for aid in sorted(acc_ids)]
        return ObservabilityFilterOptions(models=models, protocols=protocols, accounts=accounts)

    def macro_summary(
        self,
        *,
        days: int = 7,
        model_profile_id: str | None = None,
        protocol: str | None = None,
        account_id: str | None = None,
        mode: str | None = None,
    ) -> AdminMacroObservabilityResponse:
        cutoff_dt = datetime.now(timezone.utc) - timedelta(days=days)
        cutoff_iso, cutoff_ts = cutoff_dt.isoformat(), cutoff_dt.timestamp()
        r_where, r_params = filter_where(
            cutoff_iso=cutoff_iso, model_profile_id=model_profile_id, protocol=protocol, account_id=account_id, mode=mode,
        )
        m_where, m_params = filter_where(
            cutoff_iso=cutoff_iso, model_profile_id=model_profile_id, protocol=protocol, account_id=account_id, mode=mode,
        )
        try:
            with closing(self._run_store.telemetry._ro()) as db:
                runs = [dict(r) for r in db.execute(f"SELECT * FROM run_telemetry_summary WHERE {r_where}", r_params).fetchall()]
                calls = [dict(r) for r in db.execute(f"SELECT * FROM model_calls WHERE {m_where}", m_params).fetchall()]
                if model_profile_id or protocol:
                    run_ids = [r["run_id"] for r in runs]
                    if run_ids:
                        marks = ",".join("?" for _ in run_ids)
                        t_rows = db.execute(
                            f"SELECT * FROM tool_calls WHERE ts >= ? AND run_id IN ({marks})",
                            [cutoff_ts, *run_ids],
                        ).fetchall()
                    else:
                        t_rows = []
                else:
                    t_clauses, t_params = ["ts >= ?"], [cutoff_ts]
                    if account_id:
                        t_clauses.append("account_id = ?")
                        t_params.append(account_id)
                    if mode:
                        t_clauses.append("mode = ?")
                        t_params.append(mode)
                    t_rows = db.execute(f"SELECT * FROM tool_calls WHERE {' AND '.join(t_clauses)}", t_params).fetchall()
                tools_raw = [dict(r) for r in t_rows]
        except sqlite3.Error as exc:
            raise AppError("storage_unavailable", "读取宏观遥测失败", status_code=503, recoverable=True) from exc

        run_stats, cache_stats, token_stats, latency_stats = build_core_macro_stats(runs, calls)
        return AdminMacroObservabilityResponse(
            recorded=bool(runs or calls or tools_raw),
            window_days=days,
            runs=run_stats,
            cache=cache_stats,
            tokens=token_stats,
            latency=latency_stats,
            models=build_model_breakdown(runs, calls),
            trends=build_trends(runs, calls),
            tools=build_tool_ranking(tools_raw),
            filters_available=self._filter_options(),
        )

    def list_runs(
        self,
        *,
        days: int = 7,
        model_profile_id: str | None = None,
        protocol: str | None = None,
        account_id: str | None = None,
        mode: str | None = None,
        status: str | None = None,
        limit: int = 30,
    ) -> AdminObservabilityRunsResponse:
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        where_sql, params = filter_where(
            cutoff_iso=cutoff_iso, model_profile_id=model_profile_id,
            protocol=protocol, account_id=account_id, mode=mode, status=status,
        )
        try:
            with closing(self._run_store.telemetry._ro()) as db:
                rows = [
                    dict(r)
                    for r in db.execute(
                        f"SELECT * FROM run_telemetry_summary WHERE {where_sql} ORDER BY created_at DESC LIMIT ?",
                        [*params, limit],
                    ).fetchall()
                ]
        except sqlite3.Error as exc:
            raise AppError("storage_unavailable", "读取运行列表失败", status_code=503, recoverable=True) from exc

        acc_ids = {r["account_id"] for r in rows if r.get("account_id")}
        conv_ids = {r["conversation_id"] for r in rows if r.get("conversation_id")}
        acc_labels, conv_titles, questions = self._steady_metadata([r["run_id"] for r in rows], acc_ids, conv_ids)
        items = [
            AdminObservabilityRunItem(
                run_id=r["run_id"], conversation_id=r.get("conversation_id"),
                conversation_title=conv_titles.get(r.get("conversation_id") or ""),
                account_id=r.get("account_id"), account_label=acc_labels.get(r.get("account_id") or ""),
                question_preview=questions.get(r["run_id"]), mode=r.get("mode"),
                model_profile_id=r.get("model_profile_id"), protocol=r.get("protocol"),
                thinking_mode=r.get("thinking_mode"), status=r["status"],
                stop_reason=r.get("stop_reason"), error_code=r.get("error_code"),
                rounds=r["rounds"], model_call_count=r["model_call_count"], retry_count=r["retry_count"],
                compaction_count=r["compaction_count"], prefix_invalidation_count=r["prefix_invalidation_count"],
                avg_cache_hit_ratio=r.get("avg_cache_hit_ratio"), total_input_tokens=r.get("total_input_tokens"),
                total_cached_tokens=r.get("total_cached_tokens"), total_cache_creation_tokens=r.get("total_cache_creation_tokens"),
                total_output_tokens=r.get("total_output_tokens"), total_tool_calls=r["total_tool_calls"],
                tool_success_count=r["tool_success_count"], wall_ms=r.get("wall_ms"),
                avg_round_ms=r.get("avg_round_ms"), avg_ttft_ms=r.get("avg_ttft_ms"),
                created_at=r["created_at"], completed_at=r.get("completed_at"),
            )
            for r in rows
        ]
        return AdminObservabilityRunsResponse(items=items)

    def run_trace(self, run_id: str) -> AdminRunTraceResponse:
        try:
            raw = self._run_store.telemetry.fetch_run_trace(run_id)
        except sqlite3.Error as exc:
            raise AppError("storage_unavailable", "读取微观 Trace 失败", status_code=503, recoverable=True) from exc

        srow, m_rows, t_rows = raw["summary"], raw["model_calls"], raw["tool_calls"]
        with self._db.session() as session:
            steady_run = session.execute(select(ConversationRunModel).where(ConversationRunModel.run_id == run_id)).scalar_one_or_none()
        if srow is None and not m_rows and not t_rows and steady_run is None:
            raise AppError("run_not_found", "未找到对应的运行任务", status_code=404)

        aid = (srow or {}).get("account_id") or (steady_run.account_id if steady_run else None)
        cid = (srow or {}).get("conversation_id") or (steady_run.conversation_id if steady_run else None)
        acc_labels, conv_titles, questions = self._steady_metadata([run_id], {aid} if aid else set(), {cid} if cid else set())
        dcheck = None
        if srow and srow.get("delivery_check_json"):
            try:
                dcheck = json.loads(srow["delivery_check_json"])
            except ValueError:
                dcheck = None

        tool_total = (srow or {}).get("total_tool_calls", len(t_rows))
        tool_ok = (srow or {}).get("tool_success_count", sum(1 for tr in t_rows if tr["outcome"] in {"ok", "partial"}))
        summary = MicroTraceSummary(
            recorded=srow is not None or bool(m_rows) or bool(t_rows),
            run_id=run_id, conversation_id=cid, conversation_title=conv_titles.get(cid or ""),
            account_id=aid, account_label=acc_labels.get(aid or ""), question_preview=questions.get(run_id),
            mode=(srow or {}).get("mode"),
            model_profile_id=(srow or {}).get("model_profile_id") or (steady_run.model_profile_id if steady_run else None),
            protocol=(srow or {}).get("protocol"), thinking_mode=(srow or {}).get("thinking_mode"),
            status=(srow or {}).get("status") or (steady_run.status if steady_run else "unknown"),
            stop_reason=(srow or {}).get("stop_reason"),
            error_code=(srow or {}).get("error_code") or (steady_run.error_code if steady_run else None),
            rounds=(srow or {}).get("rounds", 0), model_call_count=(srow or {}).get("model_call_count", len(m_rows)),
            retry_count=(srow or {}).get("retry_count", 0), compaction_count=(srow or {}).get("compaction_count", 0),
            prefix_invalidation_count=(srow or {}).get("prefix_invalidation_count", 0),
            avg_cache_hit_ratio=(srow or {}).get("avg_cache_hit_ratio"),
            total_input_tokens=(srow or {}).get("total_input_tokens"), total_cached_tokens=(srow or {}).get("total_cached_tokens"),
            total_cache_creation_tokens=(srow or {}).get("total_cache_creation_tokens"), total_output_tokens=(srow or {}).get("total_output_tokens"),
            total_tool_calls=tool_total, tool_success_count=tool_ok, tool_success_rate=ratio(tool_ok, tool_total),
            wall_ms=(srow or {}).get("wall_ms"), avg_round_ms=(srow or {}).get("avg_round_ms"),
            avg_ttft_ms=(srow or {}).get("avg_ttft_ms"), delivery_check=dcheck,
            created_at=(srow or {}).get("created_at") or (steady_run.created_at.isoformat() if steady_run and steady_run.created_at else None),
            completed_at=(srow or {}).get("completed_at") or (steady_run.completed_at.isoformat() if steady_run and steady_run.completed_at else None),
        )

        round_models: dict[int, list[MicroTraceModelCall]] = defaultdict(list)
        round_tools: dict[int, list[MicroTraceToolCall]] = defaultdict(list)
        unattributed: list[MicroTraceToolCall] = []

        for mc in m_rows:
            round_models[int(mc["round_index"])].append(
                MicroTraceModelCall(
                    id=mc["id"], attempt_index=mc["attempt_index"], purpose=mc.get("purpose") or "main",
                    model_profile_id=mc.get("model_profile_id"), upstream_model_id=mc.get("upstream_model_id"),
                    protocol=mc.get("protocol"), thinking_mode=mc.get("thinking_mode"), mode=mc.get("mode"),
                    status=mc["status"], http_status=mc.get("http_status"), error_code=mc.get("error_code"),
                    upstream_error_summary=sanitize_telemetry_text(mc.get("upstream_error_summary"), max_chars=300),
                    input_tokens=mc.get("input_tokens"), cached_tokens=mc.get("cached_tokens"),
                    cache_creation_tokens=mc.get("cache_creation_tokens"), output_tokens=mc.get("output_tokens"),
                    cache_hit_ratio=mc.get("hit_ratio"), ttft_ms=mc.get("ttft_ms"), duration_ms=mc["duration_ms"],
                    prefix_hash=mc.get("prefix_hash"), prefix_invalidated=bool(mc.get("prefix_invalidated")),
                    compaction_triggered=bool(mc.get("compaction_triggered")),
                    compacted_from_tokens=mc.get("compacted_from_tokens"), compacted_to_tokens=mc.get("compacted_to_tokens"),
                    finish_reason=mc.get("finish_reason"), created_at=mc["created_at"],
                )
            )
        for tc in t_rows:
            item = MicroTraceToolCall(
                id=tc["id"], action_id=tc.get("action_id"), tool=tc["tool"], source=tc["source"],
                outcome=tc["outcome"], duration_ms=tc["duration_ms"], error_code=tc.get("error_code"),
                args_summary=sanitize_telemetry_text(tc.get("args_summary"), max_chars=240),
                result_summary=sanitize_telemetry_text(tc.get("result_summary"), max_chars=240),
                hit_count=tc.get("hit_count"), ts=tc["ts"],
            )
            if tc.get("round_index") is None:
                unattributed.append(item)
            else:
                round_tools[int(tc["round_index"])].append(item)

        rounds = [
            MicroTraceRound(round_index=idx, model_calls=round_models[idx], tool_calls=round_tools[idx])
            for idx in sorted(set(round_models) | set(round_tools))
        ]
        return AdminRunTraceResponse(summary=summary, rounds=rounds, unattributed_tool_calls=unattributed)
