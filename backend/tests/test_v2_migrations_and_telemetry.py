"""Phase 1 TDD tests for v2 dual-DB migrations and telemetry storage."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from backend.adapters.storage.run_store import SQLiteRunStore
from backend.core.db import Database


class V2MigrationsAndTelemetryTests(unittest.TestCase):
    def test_01_steady_and_hot_migrations_delete_legacy_paused_preserve_valid_runs_and_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zx-v2-mig-") as tmp:
            tmp_path = Path(tmp)
            steady_path = tmp_path / "zhouxu.sqlite3"
            hot_path = tmp_path / "runs.sqlite3"

            # 1) Create v1 steady database (0001_clean_baseline already applied) with paused/pausing/succeeded runs
            db = Database(f"sqlite:///{steady_path.as_posix()}")
            with db.engine.begin() as conn:
                conn.exec_driver_sql(
                    "CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
                conn.exec_driver_sql(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES ('0001_clean_baseline', datetime('now'))"
                )
            from backend.adapters.storage.orm_models import Base

            Base.metadata.create_all(db.engine)
            now_iso = datetime.now(timezone.utc).isoformat()
            with db.engine.begin() as conn:
                conn.exec_driver_sql(
                    "INSERT INTO accounts(id, email, display_name, password_hash, status, role, created_at, updated_at) "
                    "VALUES ('acc1', 'u@example.com', 'User', 'h', 'active', 'user', :t, :t)",
                    {"t": now_iso},
                )
                conn.exec_driver_sql(
                    "INSERT INTO conversations(id, account_id, title, mode, pinned, created_at, updated_at) "
                    "VALUES ('conv1', 'acc1', 'Test Conv', 'work', 0, :t, :t)",
                    {"t": now_iso},
                )
                for rid, st in (("r_ok", "succeeded"), ("r_paused", "paused"), ("r_pausing", "pausing"), ("r_fail", "failed")):
                    conn.exec_driver_sql(
                        "INSERT INTO conversation_runs(run_id, conversation_id, question, status, revision, last_sequence, created_at) "
                        "VALUES (:rid, 'conv1', 'Q', :st, 1, 0, :t)",
                        {"rid": rid, "st": st, "t": now_iso},
                    )
            db.dispose()

            # 2) Create v1 hot database with paused/pausing/succeeded checkpoints and legacy tool_calls row
            with closing(sqlite3.connect(hot_path)) as hconn:
                with hconn:
                    hconn.execute(
                        "CREATE TABLE run_checkpoints (run_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL, input_requests_json TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL)"
                    )
                    hconn.execute(
                        "CREATE TABLE run_events (run_id TEXT NOT NULL, sequence INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(run_id, sequence))"
                    )
                    hconn.execute(
                        "CREATE TABLE run_visible (run_id TEXT PRIMARY KEY, text TEXT NOT NULL, sequence INTEGER NOT NULL)"
                    )
                    hconn.execute(
                        "CREATE TABLE tool_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, tool TEXT NOT NULL, source TEXT NOT NULL, outcome TEXT NOT NULL, duration_ms INTEGER NOT NULL, mode TEXT, account_id TEXT, conversation_id TEXT, run_id TEXT, error_code TEXT)"
                    )
                    for rid, st in (("r_ok", "succeeded"), ("r_paused", "paused"), ("r_pausing", "pausing"), ("r_fail", "failed")):
                        hconn.execute(
                            "INSERT INTO run_checkpoints VALUES (?, 'conv1', ?, '{\"run_id\": \"' || ? || '\"}', '[]', ?)",
                            (rid, st, rid, now_iso),
                        )
                        hconn.execute("INSERT INTO run_events VALUES (?, 1, '{}')", (rid,))
                        hconn.execute("INSERT INTO run_visible VALUES (?, 'txt', 1)", (rid,))
                    hconn.execute(
                        "INSERT INTO tool_calls (ts, tool, source, outcome, duration_ms, mode, account_id, conversation_id, run_id, error_code) "
                        "VALUES (1000.0, 'dynamic_rag_search', 'laws', 'ok', 120, 'work', 'acc1', 'conv1', 'r_ok', NULL)"
                    )

            # 3) Run migrations via Database.initialize() and SQLiteRunStore()
            db2 = Database(f"sqlite:///{steady_path.as_posix()}")
            try:
                applied = db2.initialize()
                self.assertIn("0002_v2_status_cleanup", applied)
                with db2.engine.connect() as conn:
                    statuses = conn.exec_driver_sql("SELECT run_id, status FROM conversation_runs ORDER BY run_id").fetchall()
                    self.assertEqual([(r[0], r[1]) for r in statuses], [("r_fail", "failed"), ("r_ok", "succeeded")])
                    acct_cnt = conn.exec_driver_sql("SELECT COUNT(*) FROM accounts").scalar_one()
                    self.assertEqual(acct_cnt, 1)
                # Idempotent second run
                self.assertEqual(db2.initialize(), [])
            finally:
                db2.dispose()

            store = SQLiteRunStore(hot_path)
            try:
                with closing(sqlite3.connect(hot_path)) as hconn:
                    hconn.row_factory = sqlite3.Row
                    mig_versions = [r[0] for r in hconn.execute("SELECT version FROM run_schema_migrations").fetchall()]
                    self.assertIn("0001_v2_observability_tables", mig_versions)
                    cp_rows = [(r["run_id"], r["status"]) for r in hconn.execute("SELECT run_id, status FROM run_checkpoints ORDER BY run_id").fetchall()]
                    self.assertEqual(cp_rows, [("r_fail", "failed"), ("r_ok", "succeeded")])
                    ev_runs = {r[0] for r in hconn.execute("SELECT DISTINCT run_id FROM run_events").fetchall()}
                    self.assertEqual(ev_runs, {"r_ok", "r_fail"})
                    vis_runs = {r[0] for r in hconn.execute("SELECT run_id FROM run_visible").fetchall()}
                    self.assertEqual(vis_runs, {"r_ok", "r_fail"})
                    # Check new tables and legacy tool_calls columns preserve NULL (never fake 0)
                    tc_cols = {r["name"] for r in hconn.execute("PRAGMA table_info(tool_calls)").fetchall()}
                    self.assertTrue({"round_index", "action_id", "args_summary", "result_summary", "hit_count"} <= tc_cols)
                    old_tc = hconn.execute("SELECT round_index, hit_count, args_summary FROM tool_calls WHERE run_id='r_ok'").fetchone()
                    self.assertIsNone(old_tc["round_index"])
                    self.assertIsNone(old_tc["hit_count"])
                    self.assertIsNone(old_tc["args_summary"])
                    tables = {r[0] for r in hconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                    self.assertTrue({"model_calls", "run_telemetry_summary"} <= tables)
            finally:
                store.close()

    def test_02_telemetry_recording_sanitizes_secrets_and_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zx-v2-tel-") as tmp:
            hot_path = Path(tmp) / "runs.sqlite3"
            store = SQLiteRunStore(hot_path)
            try:
                store.record_model_call(
                    run_id="run_1",
                    conversation_id="conv_1",
                    account_id="acc_1",
                    round_index=1,
                    attempt_index=1,
                    model_profile_id="relay:gpt-6-astra",
                    upstream_model_id="gpt-6-astra",
                    protocol="openai_responses",
                    thinking_mode="high",
                    mode="work",
                    status="failed",
                    http_status=502,
                    error_code="model_unavailable",
                    upstream_error_summary="Bearer sk-secret1234567890abcdef failed reading /app/data/files/work/run_1/paper.typ",
                    input_tokens=10000,
                    cached_tokens=8000,
                    cache_creation_tokens=0,
                    output_tokens=200,
                    ttft_ms=1250.5,
                    duration_ms=4200,
                    prefix_hash="abc123",
                    prefix_invalidated=False,
                    compaction_triggered=False,
                    finish_reason="error",
                )
                store.record_tool(
                    tool="read",
                    outcome="ok",
                    duration_ms=15,
                    mode="work",
                    account_id="acc_1",
                    conversation_id="conv_1",
                    run_id="run_1",
                    round_index=1,
                    action_id="act_1",
                    args_summary='{"path": "C:\\\\Users\\\\secret\\\\inputs\\\\01.md", "api_key": "sk-abcd1234567890"}',
                    result_summary="loaded /var/lib/zhouxu/db/zhouxu.sqlite3 with Bearer topsecret999",
                    hit_count=3,
                )
                store.record_run_summary(
                    run_id="run_1",
                    conversation_id="conv_1",
                    account_id="acc_1",
                    mode="work",
                    model_profile_id="relay:gpt-6-astra",
                    protocol="openai_responses",
                    thinking_mode="high",
                    status="succeeded",
                    stop_reason="succeeded",
                    rounds=2,
                    model_call_count=2,
                    retry_count=0,
                    compaction_count=0,
                    prefix_invalidation_count=0,
                    total_input_tokens=15000,
                    total_cached_tokens=12000,
                    total_cache_creation_tokens=0,
                    total_output_tokens=500,
                    total_tool_calls=1,
                    tool_success_count=1,
                    wall_ms=9500,
                    avg_round_ms=4750,
                    avg_ttft_ms=1100.0,
                    delivery_check={"paper_pdf_ok": True, "paper_docx_ok": True},
                    created_at="2026-12-06T12:00:00+00:00",
                    completed_at="2026-12-06T12:00:09+00:00",
                )
                with closing(sqlite3.connect(hot_path)) as hconn:
                    hconn.row_factory = sqlite3.Row
                    mc = hconn.execute("SELECT * FROM model_calls WHERE run_id='run_1'").fetchone()
                    self.assertAlmostEqual(mc["hit_ratio"], 0.8)
                    self.assertNotIn("sk-secret", mc["upstream_error_summary"])
                    self.assertNotIn("/app/data/files", mc["upstream_error_summary"])
                    tc = hconn.execute("SELECT * FROM tool_calls WHERE run_id='run_1'").fetchone()
                    self.assertEqual(tc["round_index"], 1)
                    self.assertEqual(tc["hit_count"], 3)
                    self.assertNotIn("sk-abcd", tc["args_summary"])
                    self.assertNotIn("topsecret999", tc["result_summary"])
                    self.assertNotIn("Users\\secret", tc["args_summary"])
                    rs = hconn.execute("SELECT * FROM run_telemetry_summary WHERE run_id='run_1'").fetchone()
                    self.assertAlmostEqual(rs["avg_cache_hit_ratio"], 0.8)
            finally:
                store.close()
