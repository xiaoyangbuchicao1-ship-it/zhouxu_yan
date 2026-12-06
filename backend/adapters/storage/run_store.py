"""热流与统计账 SQLiteRunStore（run_checkpoints + run_events + run_visible + tool_calls）。"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from backend.core.errors import AppError
from backend.contracts.events.streaming import StreamEvent
from backend.contracts.harness.lifecycle import InputRequest, PersistedSession, RunEnvelope, SessionSnapshot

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


@contextmanager
def run_store_owner(path: Path):
    """单进程持有热流库写锁。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.with_suffix(path.suffix + ".lock").open("a+b")
    try:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        handle.close()


class SQLiteRunStore:
    """将运行检查点（1 行/Run）、递增流式事件与工具指标统一存放在 runs.sqlite3。"""

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._event_db: sqlite3.Connection | None = None
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS run_checkpoints ("
                "run_id TEXT PRIMARY KEY, "
                "conversation_id TEXT NOT NULL, "
                "status TEXT NOT NULL, "
                "body TEXT NOT NULL, "
                "input_requests_json TEXT NOT NULL DEFAULT '[]', "
                "updated_at TEXT NOT NULL)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS ix_run_checkpoints_conv "
                "ON run_checkpoints(conversation_id)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS run_events ("
                "run_id TEXT NOT NULL, "
                "sequence INTEGER NOT NULL, "
                "body TEXT NOT NULL, "
                "PRIMARY KEY(run_id, sequence))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS run_visible ("
                "run_id TEXT PRIMARY KEY, "
                "text TEXT NOT NULL, "
                "sequence INTEGER NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS tool_calls ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "ts REAL NOT NULL, "
                "tool TEXT NOT NULL, "
                "source TEXT NOT NULL, "
                "outcome TEXT NOT NULL, "
                "duration_ms INTEGER NOT NULL, "
                "mode TEXT, "
                "account_id TEXT, "
                "conversation_id TEXT, "
                "run_id TEXT, "
                "error_code TEXT)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS ix_tool_calls_ts ON tool_calls(ts)")
            db.execute("CREATE INDEX IF NOT EXISTS ix_tool_calls_tool ON tool_calls(tool, ts)")

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def owner(self):
        with run_store_owner(self.path):
            try:
                yield
            finally:
                self.close()

    def close(self) -> None:
        with self._lock:
            if self._event_db is not None:
                self._event_db.close()
                self._event_db = None

    def health_check(self) -> bool:
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            return db.execute("SELECT 1").fetchone()[0] == 1

    async def list_sessions(self) -> list[str]:
        with self._connection() as db:
            rows = db.execute("SELECT DISTINCT conversation_id FROM run_checkpoints").fetchall()
        return [str(r[0]) for r in rows]

    async def load(self, *, session_id: str) -> PersistedSession | None:
        with self._connection() as db:
            rows = db.execute(
                "SELECT body, input_requests_json FROM run_checkpoints WHERE conversation_id=?",
                (session_id,),
            ).fetchall()
        if not rows:
            return None
        runs: list[RunEnvelope] = []
        all_requests: list[InputRequest] = []
        active_id: str | None = None
        queued_ids: list[str] = []
        waiting_ids: list[str] = []
        for row in rows:
            run_data = json.loads(row["body"])
            run = RunEnvelope.model_validate(run_data)
            run.execution_state = run_data.get("execution_state", {})
            text, sequence = self.visible(run.run_id)
            run.last_sequence = max(run.last_sequence, sequence)
            if text and run.status != "succeeded":
                run.partial_output = text
            runs.append(run)
            if run.status in {"running", "preparing", "pausing", "resuming"}:
                active_id = run.run_id
            elif run.status in {"queued", "retrying"}:
                queued_ids.append(run.run_id)
            elif run.status == "waiting_user":
                waiting_ids.append(run.run_id)
            for req in json.loads(row["input_requests_json"] or "[]"):
                all_requests.append(InputRequest.model_validate(req))
        runs.sort(key=lambda r: r.created_at)
        snapshot = SessionSnapshot(
            session_id=session_id,
            active_run_id=active_id,
            queued_run_ids=queued_ids,
            waiting_run_ids=waiting_ids,
            runs=runs,
        )
        return PersistedSession(snapshot=snapshot, input_requests=all_requests)

    async def save(self, state: PersistedSession) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        reqs_by_run: dict[str, list[dict]] = {}
        for req in state.input_requests:
            reqs_by_run.setdefault(req.run_id, []).append(req.model_dump(mode="json"))
        with self._lock, self._connection() as db:
            for run in state.snapshot.runs:
                serialized = run.model_dump(mode="json")
                serialized["execution_state"] = run.execution_state
                db.execute(
                    "INSERT INTO run_checkpoints(run_id, conversation_id, status, body, input_requests_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(run_id) DO UPDATE SET "
                    "conversation_id=excluded.conversation_id, "
                    "status=excluded.status, "
                    "body=excluded.body, "
                    "input_requests_json=excluded.input_requests_json, "
                    "updated_at=excluded.updated_at",
                    (
                        run.run_id,
                        state.snapshot.session_id,
                        run.status,
                        json.dumps(serialized, ensure_ascii=False, separators=(",", ":")),
                        json.dumps(reqs_by_run.get(run.run_id, []), ensure_ascii=False, separators=(",", ":")),
                        now_iso,
                    ),
                )

    def delete_session(self, session_id: str) -> list[str]:
        with self._lock, self._connection() as db:
            rows = db.execute(
                "SELECT run_id FROM run_checkpoints WHERE conversation_id=?",
                (session_id,),
            ).fetchall()
            run_ids = [str(r["run_id"]) for r in rows]
            db.executemany("DELETE FROM run_events WHERE run_id=?", [(rid,) for rid in run_ids])
            db.executemany("DELETE FROM run_visible WHERE run_id=?", [(rid,) for rid in run_ids])
            db.execute("DELETE FROM run_checkpoints WHERE conversation_id=?", (session_id,))
        return run_ids

    def delete_run(self, session_id: str, run_id: str) -> None:
        with self._lock, self._connection() as db:
            db.execute("DELETE FROM run_events WHERE run_id=?", (run_id,))
            db.execute("DELETE FROM run_visible WHERE run_id=?", (run_id,))
            db.execute(
                "DELETE FROM run_checkpoints WHERE run_id=? AND conversation_id=?",
                (run_id, session_id),
            )

    def append_event(self, event: StreamEvent) -> None:
        with self._lock:
            if self._event_db is None:
                self._event_db = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
                self._event_db.execute("PRAGMA journal_mode=WAL")
            body = json.dumps(event.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
            with self._event_db:
                self._event_db.execute(
                    "INSERT OR REPLACE INTO run_events(run_id, sequence, body) VALUES (?, ?, ?)",
                    (event.run_id, event.sequence, body),
                )
                row = self._event_db.execute(
                    "SELECT text, sequence FROM run_visible WHERE run_id=?",
                    (event.run_id,),
                ).fetchone()
                current = row[0] if row else ""
                current_sequence = int(row[1]) if row else 0
                if event.type == "delta":
                    next_text = current + (event.text or "")
                elif event.type == "answer":
                    next_text = event.text or ""
                elif event.type == "done" and event.text is not None:
                    next_text = event.text
                else:
                    next_text = current
                self._event_db.execute(
                    "INSERT INTO run_visible(run_id, text, sequence) VALUES (?, ?, ?) "
                    "ON CONFLICT(run_id) DO UPDATE SET text=excluded.text, sequence=excluded.sequence",
                    (event.run_id, next_text, max(current_sequence, event.sequence)),
                )
                checkpoint = self._event_db.execute(
                    "SELECT body FROM run_checkpoints WHERE run_id=?", (event.run_id,)
                ).fetchone()
                if checkpoint is not None:
                    body = json.loads(checkpoint[0])
                    body["last_sequence"] = max(int(body.get("last_sequence", 0)), event.sequence)
                    self._event_db.execute(
                        "UPDATE run_checkpoints SET body=?, updated_at=? WHERE run_id=?",
                        (
                            json.dumps(body, ensure_ascii=False, separators=(",", ":")),
                            datetime.now(timezone.utc).isoformat(),
                            event.run_id,
                        ),
                    )

    def visible(self, run_id: str) -> tuple[str, int]:
        with self._lock, self._connection() as db:
            row = db.execute("SELECT text, sequence FROM run_visible WHERE run_id=?", (run_id,)).fetchone()
        return (str(row["text"]), int(row["sequence"])) if row else ("", 0)

    def events_since(self, run_id: str, after_sequence: int = 0) -> list[StreamEvent]:
        with self._lock, self._connection() as db:
            rows = db.execute(
                "SELECT body FROM run_events WHERE run_id=? AND sequence>? ORDER BY sequence ASC",
                (run_id, int(after_sequence)),
            ).fetchall()
        return [StreamEvent.model_validate_json(row["body"]) for row in rows]

    def count_checkpoints(self) -> int:
        with self._connection() as db:
            return int(db.execute("SELECT COUNT(*) FROM run_checkpoints").fetchone()[0])

    # ---- 工具调用统计（合入热账，不再单建 telemetry.sqlite3） ----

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
    ) -> None:
        try:
            with self._lock, self._connection() as db:
                db.execute(
                    "INSERT INTO tool_calls(ts, tool, source, outcome, duration_ms, mode, account_id, conversation_id, run_id, error_code) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    ),
                )
        except sqlite3.Error as exc:
            logger.warning("Failed to record tool metric tool=%s: %s", tool, exc)

    def tool_summary(self, *, days: int = 7) -> dict[str, dict]:
        since = time.time() - days * 86400
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT tool, COUNT(*) AS calls, "
                "SUM(outcome='error') AS errors, SUM(outcome='empty') AS empty, "
                "CAST(AVG(duration_ms) AS INTEGER) AS avg_ms, MAX(ts) AS last_ts "
                "FROM tool_calls WHERE ts>=? GROUP BY tool",
                (since,),
            ).fetchall()
            summary = {row["tool"]: dict(row) for row in rows}
            for tool, item in summary.items():
                last_error = db.execute(
                    "SELECT error_code, ts FROM tool_calls WHERE tool=? AND outcome='error' ORDER BY ts DESC LIMIT 1",
                    (tool,),
                ).fetchone()
                item["last_error_code"] = last_error["error_code"] if last_error else None
                item["last_error_ts"] = last_error["ts"] if last_error else None
        return summary

    def source_summary(self, *, hours: int = 24) -> dict[str, dict]:
        since = time.time() - hours * 3600
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT source, COUNT(*) AS calls, SUM(outcome='empty') AS empty, "
                "SUM(outcome='error') AS errors, CAST(AVG(duration_ms) AS INTEGER) AS avg_ms "
                "FROM tool_calls WHERE ts>=? GROUP BY source",
                (since,),
            ).fetchall()
        return {row["source"]: dict(row) for row in rows}

    def conversation_tool_usage(self, conversation_id: str) -> list[dict]:
        """按 Run/工具/结果/错误码聚合某会话的工具调用（只读）。"""
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT run_id, tool, source, outcome, error_code, COUNT(*) AS calls, "
                "SUM(duration_ms) AS total_ms, MAX(duration_ms) AS max_ms "
                "FROM tool_calls WHERE conversation_id=? AND run_id IS NOT NULL "
                "GROUP BY run_id, tool, source, outcome, error_code",
                (conversation_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def conversation_execution_states(self, conversation_id: str) -> dict[str, dict]:
        """读取某会话各 Run 检查点内的 execution_state；检查点损坏时显式报错。"""
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            rows = db.execute(
                "SELECT run_id, body FROM run_checkpoints WHERE conversation_id=?", (conversation_id,)
            ).fetchall()
        out: dict[str, dict] = {}
        for run_id, body in rows:
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError as exc:
                raise AppError("run_checkpoint_corrupt", status_code=500) from exc
            state = parsed.get("execution_state") if isinstance(parsed, dict) else None
            out[str(run_id)] = state if isinstance(state, dict) else {}
        return out

    def recent_calls(self, tool: str, *, limit: int = 20) -> list[dict]:
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT ts, outcome, duration_ms, mode, account_id, conversation_id, run_id, error_code "
                "FROM tool_calls WHERE tool=? ORDER BY ts DESC LIMIT ?",
                (tool, limit),
            ).fetchall()
        return [dict(row) for row in rows]
