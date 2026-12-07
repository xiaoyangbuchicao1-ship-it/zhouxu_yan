"""热账 runs.sqlite3 模型与工具遥测持久化（model_calls + tool_calls 扩展 + run_telemetry_summary）。"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.adapters.storage.telemetry_sanitize import sanitize_telemetry_text

logger = logging.getLogger(__name__)

_SOURCE_BY_TOOL = {
    "dynamic_rag_search": "laws",
    "search_laws": "laws",
    "search_cases": "cases",
    "read_case": "cases",
    "information_card_search": "papers",
    "information_card_read": "papers",
    "capability_card_select": "papers",
    "capability_card_read": "papers",
    "web_search": "web",
    "web_read": "web",
    "read_material": "materials",
    "search_material": "materials",
    "read_skill": "skills",
    "read": "sandbox",
    "write": "sandbox",
    "edit": "sandbox",
    "bash": "sandbox",
    "paper_compile": "sandbox",
}


def source_of(tool: str) -> str:
    return _SOURCE_BY_TOOL.get(tool, "other")


class TelemetryStore:
    def __init__(self, path: Path, lock: threading.RLock):
        self.path = path
        self._lock = lock

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _ro(self) -> sqlite3.Connection:
        db = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def record_tool(
        self,
        *,
        tool: str,
        outcome: str,
        duration_ms: int,
        source: str | None = None,
        mode: str | None = None,
        account_id: str | None = None,
        conversation_id: str | None = None,
        run_id: str | None = None,
        error_code: str | None = None,
        round_index: int | None = None,
        action_id: str | None = None,
        args_summary: str | None = None,
        result_summary: str | None = None,
        hit_count: int | None = None,
    ) -> None:
        try:
            with self._lock, self._connection() as db:
                db.execute(
                    "INSERT INTO tool_calls("
                    "ts, tool, source, outcome, duration_ms, mode, account_id, conversation_id, "
                    "run_id, error_code, round_index, action_id, args_summary, result_summary, hit_count"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        time.time(),
                        tool,
                        source or source_of(tool),
                        outcome,
                        max(0, int(duration_ms)),
                        mode,
                        account_id,
                        conversation_id,
                        run_id,
                        error_code,
                        round_index,
                        action_id,
                        sanitize_telemetry_text(args_summary, max_chars=240),
                        sanitize_telemetry_text(result_summary, max_chars=240),
                        hit_count,
                    ),
                )
        except sqlite3.Error as exc:
            logger.warning("Failed to record tool metric tool=%s: %s", tool, exc)

    def record_model_call(
        self,
        *,
        run_id: str,
        conversation_id: str | None = None,
        account_id: str | None = None,
        round_index: int,
        attempt_index: int = 1,
        purpose: str = "main",
        model_profile_id: str | None = None,
        upstream_model_id: str | None = None,
        protocol: str | None = None,
        thinking_mode: str | None = None,
        mode: str | None = None,
        status: str,
        http_status: int | None = None,
        error_code: str | None = None,
        upstream_error_summary: str | None = None,
        input_tokens: int | None = None,
        cached_tokens: int | None = None,
        cache_creation_tokens: int | None = None,
        output_tokens: int | None = None,
        ttft_ms: float | None = None,
        duration_ms: int = 0,
        prefix_hash: str | None = None,
        prefix_invalidated: bool = False,
        compaction_triggered: bool = False,
        compacted_from_tokens: int | None = None,
        compacted_to_tokens: int | None = None,
        finish_reason: str | None = None,
        created_at: str | None = None,
    ) -> None:
        hit_ratio: float | None = None
        if input_tokens and input_tokens > 0 and cached_tokens is not None:
            hit_ratio = round(min(1.0, max(0.0, cached_tokens / input_tokens)), 4)
        now_iso = created_at or datetime.now(timezone.utc).isoformat()
        try:
            with self._lock, self._connection() as db:
                db.execute(
                    "INSERT INTO model_calls("
                    "ts, run_id, conversation_id, account_id, round_index, attempt_index, purpose, "
                    "model_profile_id, upstream_model_id, protocol, thinking_mode, mode, status, "
                    "http_status, error_code, upstream_error_summary, input_tokens, cached_tokens, "
                    "cache_creation_tokens, output_tokens, hit_ratio, ttft_ms, duration_ms, "
                    "prefix_hash, prefix_invalidated, compaction_triggered, compacted_from_tokens, "
                    "compacted_to_tokens, finish_reason, created_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        time.time(),
                        run_id,
                        conversation_id,
                        account_id,
                        round_index,
                        attempt_index,
                        purpose or "main",
                        model_profile_id,
                        upstream_model_id,
                        protocol,
                        thinking_mode,
                        mode,
                        status,
                        http_status,
                        error_code,
                        sanitize_telemetry_text(upstream_error_summary, max_chars=300),
                        input_tokens,
                        cached_tokens,
                        cache_creation_tokens,
                        output_tokens,
                        hit_ratio,
                        round(ttft_ms, 1) if ttft_ms is not None else None,
                        max(0, int(duration_ms)),
                        prefix_hash,
                        1 if prefix_invalidated else 0,
                        1 if compaction_triggered else 0,
                        compacted_from_tokens,
                        compacted_to_tokens,
                        finish_reason,
                        now_iso,
                    ),
                )
        except sqlite3.Error as exc:
            logger.warning("Failed to record model_call run=%s: %s", run_id, exc)

    def record_run_summary(
        self,
        *,
        run_id: str,
        conversation_id: str | None = None,
        account_id: str | None = None,
        mode: str | None = None,
        model_profile_id: str | None = None,
        protocol: str | None = None,
        thinking_mode: str | None = None,
        status: str,
        stop_reason: str | None = None,
        error_code: str | None = None,
        rounds: int = 0,
        model_call_count: int = 0,
        retry_count: int = 0,
        compaction_count: int = 0,
        prefix_invalidation_count: int = 0,
        total_input_tokens: int | None = None,
        total_cached_tokens: int | None = None,
        total_cache_creation_tokens: int | None = None,
        total_output_tokens: int | None = None,
        total_tool_calls: int = 0,
        tool_success_count: int = 0,
        wall_ms: int | None = None,
        avg_round_ms: int | None = None,
        avg_ttft_ms: float | None = None,
        delivery_check: dict[str, Any] | None = None,
        created_at: str | None = None,
        completed_at: str | None = None,
    ) -> None:
        avg_hit: float | None = None
        if total_input_tokens and total_input_tokens > 0 and total_cached_tokens is not None:
            avg_hit = round(min(1.0, max(0.0, total_cached_tokens / total_input_tokens)), 4)
        now_iso = datetime.now(timezone.utc).isoformat()
        delivery_json = json.dumps(delivery_check, ensure_ascii=False, separators=(",", ":")) if delivery_check else None
        try:
            with self._lock, self._connection() as db:
                db.execute(
                    "INSERT INTO run_telemetry_summary("
                    "run_id, conversation_id, account_id, mode, model_profile_id, protocol, thinking_mode, "
                    "status, stop_reason, error_code, rounds, model_call_count, retry_count, compaction_count, "
                    "prefix_invalidation_count, total_input_tokens, total_cached_tokens, total_cache_creation_tokens, "
                    "total_output_tokens, avg_cache_hit_ratio, total_tool_calls, tool_success_count, "
                    "wall_ms, avg_round_ms, avg_ttft_ms, delivery_check_json, created_at, completed_at"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(run_id) DO UPDATE SET "
                    "mode=excluded.mode, model_profile_id=excluded.model_profile_id, "
                    "protocol=excluded.protocol, thinking_mode=excluded.thinking_mode, "
                    "status=excluded.status, stop_reason=excluded.stop_reason, error_code=excluded.error_code, "
                    "rounds=excluded.rounds, model_call_count=excluded.model_call_count, "
                    "retry_count=excluded.retry_count, compaction_count=excluded.compaction_count, "
                    "prefix_invalidation_count=excluded.prefix_invalidation_count, "
                    "total_input_tokens=excluded.total_input_tokens, total_cached_tokens=excluded.total_cached_tokens, "
                    "total_cache_creation_tokens=excluded.total_cache_creation_tokens, "
                    "total_output_tokens=excluded.total_output_tokens, avg_cache_hit_ratio=excluded.avg_cache_hit_ratio, "
                    "total_tool_calls=excluded.total_tool_calls, tool_success_count=excluded.tool_success_count, "
                    "wall_ms=excluded.wall_ms, avg_round_ms=excluded.avg_round_ms, avg_ttft_ms=excluded.avg_ttft_ms, "
                    "delivery_check_json=excluded.delivery_check_json, completed_at=excluded.completed_at",
                    (
                        run_id,
                        conversation_id,
                        account_id,
                        mode,
                        model_profile_id,
                        protocol,
                        thinking_mode,
                        status,
                        stop_reason,
                        error_code,
                        rounds,
                        model_call_count,
                        retry_count,
                        compaction_count,
                        prefix_invalidation_count,
                        total_input_tokens,
                        total_cached_tokens,
                        total_cache_creation_tokens,
                        total_output_tokens,
                        avg_hit,
                        total_tool_calls,
                        tool_success_count,
                        wall_ms,
                        avg_round_ms,
                        round(avg_ttft_ms, 1) if avg_ttft_ms is not None else None,
                        delivery_json,
                        created_at or now_iso,
                        completed_at or now_iso,
                    ),
                )
        except sqlite3.Error as exc:
            logger.warning("Failed to record run_telemetry_summary run=%s: %s", run_id, exc)

    def mark_run_running(
        self,
        *,
        run_id: str,
        mode: str | None = None,
        model_profile_id: str | None = None,
        protocol: str | None = None,
        thinking_mode: str | None = None,
    ) -> None:
        try:
            with self._lock, self._connection() as db:
                db.execute(
                    "UPDATE run_telemetry_summary SET "
                    "mode=COALESCE(?, mode), model_profile_id=COALESCE(?, model_profile_id), "
                    "protocol=COALESCE(?, protocol), thinking_mode=COALESCE(?, thinking_mode), "
                    "status='running', stop_reason=NULL, error_code=NULL, completed_at=NULL "
                    "WHERE run_id=?",
                    (mode, model_profile_id, protocol, thinking_mode, run_id),
                )
        except sqlite3.Error as exc:
            logger.warning("Failed to mark run_telemetry_summary running run=%s: %s", run_id, exc)

    def fetch_run_trace(self, run_id: str) -> dict[str, Any]:
        with closing(self._ro()) as db:
            summary_row = db.execute(
                "SELECT * FROM run_telemetry_summary WHERE run_id=?", (run_id,)
            ).fetchone()
            model_rows = db.execute(
                "SELECT * FROM model_calls WHERE run_id=? ORDER BY round_index ASC, attempt_index ASC, id ASC",
                (run_id,),
            ).fetchall()
            tool_rows = db.execute(
                "SELECT * FROM tool_calls WHERE run_id=? ORDER BY COALESCE(round_index, 0) ASC, id ASC",
                (run_id,),
            ).fetchall()
        return {
            "summary": dict(summary_row) if summary_row else None,
            "model_calls": [dict(r) for r in model_rows],
            "tool_calls": [dict(r) for r in tool_rows],
        }
