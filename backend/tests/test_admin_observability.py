"""TDD contract tests for Zhouxu v2 Macro & Micro Observability HTTP API."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.adapters.storage.orm_models import AccountModel, ConversationModel, ConversationRunModel, SessionModel
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.main import create_app


class AdminObservabilityApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="zx-obs-test-")
        self.tmp_path = Path(self.tmp.name)
        self.db_file = self.tmp_path / "zhouxu.sqlite3"
        self.runs_file = self.tmp_path / "runs.sqlite3"
        self.env = patch.dict(
            os.environ,
            {
                "ZHOUXU_DATABASE_URL": f"sqlite:///{self.db_file.as_posix()}",
                "ZHOUXU_RUN_STORE_PATH": str(self.runs_file),
                "ZHOUXU_CAPTCHA_ENABLED": "false",
                "ZHOUXU_EMAIL_VERIFICATION_ENABLED": "false",
            },
            clear=False,
        )
        self.env.start()
        self.app = create_app(enable_startup_rag=False)
        self.client_ctx = TestClient(self.app)
        self.client = self.client_ctx.__enter__()
        now = datetime.now(timezone.utc)
        with self.app.state.database.session() as s:
            s.add_all([
                AccountModel(
                    id="admin-1", email="admin@example.com", password_hash="x",
                    display_name="管理员", role="admin", status="active", created_at=now, updated_at=now,
                ),
                AccountModel(
                    id="user-1", email="user@example.com", password_hash="x",
                    display_name="研究员", role="user", status="active", created_at=now, updated_at=now,
                ),
                SessionModel(
                    id="sess-admin", account_id="admin-1", token_hash=self.app.state.account_service._hash_token("tok-admin"),
                    created_at=now, last_seen_at=now, expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
                ),
                SessionModel(
                    id="sess-user", account_id="user-1", token_hash=self.app.state.account_service._hash_token("tok-user"),
                    created_at=now, last_seen_at=now, expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc),
                ),
            ])
            s.commit()
        self.admin_headers = {"Authorization": "Bearer tok-admin"}
        self.user_headers = {"Authorization": "Bearer tok-user"}

    def tearDown(self):
        self.client_ctx.__exit__(None, None, None)
        self.app.state.run_store.close()
        self.app.state.database.dispose()
        self.env.stop()
        self.tmp.cleanup()

    def test_01_auth_guards_and_honest_empty_state(self):
        self.assertEqual(self.client.get("/admin/observability/macro").status_code, 401)
        self.assertEqual(self.client.get("/admin/observability/macro", headers=self.user_headers).status_code, 403)
        self.assertEqual(self.client.get("/admin/observability/runs", headers=self.user_headers).status_code, 403)
        self.assertEqual(self.client.get("/admin/observability/runs/missing/trace", headers=self.user_headers).status_code, 403)

        resp = self.client.get("/admin/observability/macro", headers=self.admin_headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertFalse(body["recorded"])
        self.assertEqual(body["runs"]["total"], 0)
        self.assertIsNone(body["runs"]["success_rate"])
        self.assertFalse(body["cache"]["recorded"])
        self.assertIsNone(body["cache"]["hit_ratio"])
        self.assertFalse(body["latency"]["recorded"])
        self.assertIsNone(body["latency"]["wall_p50_ms"])
        self.assertIsNone(body["latency"]["ttft_p50_ms"])
        self.assertFalse(body["tokens"]["recorded"])
        self.assertIsNone(body["tokens"]["input_tokens"])
        self.assertEqual(body["tools"], [])
        self.assertEqual(body["models"], [])

        missing = self.client.get("/admin/observability/runs/nonexistent/trace", headers=self.admin_headers)
        self.assertEqual(missing.status_code, 404)

    def test_02_macro_aggregation_and_micro_trace_redaction(self):
        now = datetime.now(timezone.utc)
        with self.app.state.database.session() as s:
            s.add_all([
                ConversationModel(id="conv-1", account_id="user-1", title="海商法第22条测试", mode="chat", created_at=now, updated_at=now),
                ConversationModel(id="conv-2", account_id="user-1", title="俄乌冲突论文", mode="work", created_at=now, updated_at=now),
                ConversationRunModel(
                    run_id="run-ds", conversation_id="conv-1",
                    question="海商法第22条与密钥 sk-secret1234567890abcd", status="succeeded",
                    model_profile_id="deepseek-v4-pro", created_at=now, completed_at=now,
                ),
                ConversationRunModel(
                    run_id="run-claude", conversation_id="conv-2",
                    question="编写俄乌冲突航运论文", status="failed", error_code="round_limit",
                    model_profile_id="relay:claude-sonnet-5-5", created_at=now, completed_at=now,
                ),
            ])
            s.commit()

        store: SQLiteRunStore = self.app.state.run_store
        t = store.telemetry
        t.record_model_call(
            run_id="run-ds", conversation_id="conv-1", account_id="user-1",
            round_index=1, attempt_index=1, model_profile_id="deepseek-v4-pro",
            upstream_model_id="deepseek-chat", protocol="deepseek_chat_completions",
            thinking_mode="high", mode="chat", status="ok", http_status=200,
            input_tokens=1000, cached_tokens=200, cache_creation_tokens=0, output_tokens=120,
            ttft_ms=320.0, duration_ms=1100, prefix_hash="aaaa1111", prefix_invalidated=False,
        )
        t.record_model_call(
            run_id="run-ds", conversation_id="conv-1", account_id="user-1",
            round_index=2, attempt_index=1, model_profile_id="deepseek-v4-pro",
            upstream_model_id="deepseek-chat", protocol="deepseek_chat_completions",
            thinking_mode="high", mode="chat", status="ok", http_status=200,
            input_tokens=2000, cached_tokens=1800, cache_creation_tokens=0, output_tokens=200,
            ttft_ms=280.0, duration_ms=900, prefix_hash="bbbb2222", prefix_invalidated=False,
        )
        t.record_tool(
            tool="dynamic_rag_search", outcome="ok", duration_ms=145, mode="chat",
            account_id="user-1", conversation_id="conv-1", run_id="run-ds",
            round_index=1, action_id="act-1",
            args_summary='{"query":"海商法第22条","api_key":"sk-leak1234567890xyz","path":"D:\\\\secret\\\\a.txt"}',
            result_summary="命中 3 条法规 /var/lib/zhouxu/db/zhouxu.sqlite3", hit_count=3,
        )
        t.record_run_summary(
            run_id="run-ds", conversation_id="conv-1", account_id="user-1", mode="chat",
            model_profile_id="deepseek-v4-pro", protocol="deepseek_chat_completions",
            thinking_mode="high", status="succeeded", stop_reason="succeeded",
            rounds=2, model_call_count=2, retry_count=0, compaction_count=0, prefix_invalidation_count=0,
            total_input_tokens=3000, total_cached_tokens=2000, total_cache_creation_tokens=0, total_output_tokens=320,
            total_tool_calls=1, tool_success_count=1, wall_ms=2200, avg_round_ms=1000, avg_ttft_ms=300.0,
            delivery_check={"passed": True, "missing": []},
        )

        # Second run: Claude retry + compaction + failure
        t.record_model_call(
            run_id="run-claude", conversation_id="conv-2", account_id="user-1",
            round_index=1, attempt_index=1, model_profile_id="relay:claude-sonnet-5-5",
            upstream_model_id="claude-sonnet-5-5", protocol="anthropic_messages",
            thinking_mode="high", mode="work", status="failed", http_status=503,
            error_code="model_unavailable",
            upstream_error_summary="upstream overloaded Bearer abcdef1234567890xyz at /var/lib/zhouxu/data/x",
            duration_ms=400, prefix_hash="cccc3333",
        )
        t.record_model_call(
            run_id="run-claude", conversation_id="conv-2", account_id="user-1",
            round_index=1, attempt_index=2, model_profile_id="relay:claude-sonnet-5-5",
            upstream_model_id="claude-sonnet-5-5", protocol="anthropic_messages",
            thinking_mode="high", mode="work", status="ok", http_status=200,
            input_tokens=5000, cached_tokens=4000, cache_creation_tokens=500, output_tokens=400,
            ttft_ms=850.0, duration_ms=3200, prefix_hash="cccc3333",
            compaction_triggered=True, compacted_from_tokens=170000, compacted_to_tokens=42000,
        )
        t.record_tool(
            tool="paper_compile", outcome="error", duration_ms=820, mode="work",
            account_id="user-1", conversation_id="conv-2", run_id="run-claude",
            round_index=1, action_id="act-2", error_code="compile_failed",
            args_summary='{"source":"paper.typ"}', result_summary="Typst error", hit_count=0,
        )
        t.record_run_summary(
            run_id="run-claude", conversation_id="conv-2", account_id="user-1", mode="work",
            model_profile_id="relay:claude-sonnet-5-5", protocol="anthropic_messages",
            thinking_mode="high", status="failed", stop_reason="round_limit", error_code="round_limit",
            rounds=1, model_call_count=2, retry_count=1, compaction_count=1, prefix_invalidation_count=0,
            total_input_tokens=5000, total_cached_tokens=4000, total_cache_creation_tokens=500, total_output_tokens=400,
            total_tool_calls=1, tool_success_count=0, wall_ms=4500, avg_round_ms=3600, avg_ttft_ms=850.0,
            delivery_check={"passed": False, "missing": ["paper_pdf"]},
        )

        # Macro aggregate
        macro = self.client.get("/admin/observability/macro?days=7", headers=self.admin_headers)
        self.assertEqual(macro.status_code, 200, macro.text)
        m = macro.json()
        self.assertTrue(m["recorded"])
        self.assertEqual(m["runs"]["total"], 2)
        self.assertEqual(m["runs"]["succeeded"], 1)
        self.assertEqual(m["runs"]["failed"], 1)
        self.assertAlmostEqual(m["runs"]["success_rate"], 0.5)
        self.assertTrue(m["cache"]["recorded"])
        # Weighted across both runs: (2000 + 4000) / (3000 + 5000) = 6000 / 8000 = 0.75
        self.assertAlmostEqual(m["cache"]["hit_ratio"], 0.75)
        self.assertEqual(m["cache"]["retry_count"], 1)
        self.assertEqual(m["cache"]["compaction_count"], 1)
        self.assertEqual(m["tokens"]["input_tokens"], 8000)
        self.assertEqual(m["tokens"]["cached_tokens"], 6000)
        self.assertEqual(m["tokens"]["cache_creation_tokens"], 500)
        self.assertEqual(m["tokens"]["output_tokens"], 720)
        self.assertEqual(len(m["models"]), 2)
        self.assertEqual(len(m["tools"]), 2)

        # Filter by model_profile_id
        ds_macro = self.client.get("/admin/observability/macro?model_profile_id=deepseek-v4-pro", headers=self.admin_headers).json()
        self.assertEqual(ds_macro["runs"]["total"], 1)
        self.assertAlmostEqual(ds_macro["cache"]["hit_ratio"], 2000 / 3000, places=3)

        # Micro trace + redaction assertions
        trace = self.client.get("/admin/observability/runs/run-ds/trace", headers=self.admin_headers)
        self.assertEqual(trace.status_code, 200, trace.text)
        tr = trace.json()
        self.assertTrue(tr["summary"]["recorded"])
        self.assertAlmostEqual(tr["summary"]["avg_cache_hit_ratio"], 0.6667, places=3)
        self.assertEqual(len(tr["rounds"]), 2)
        self.assertEqual(tr["rounds"][0]["model_calls"][0]["cache_hit_ratio"], 0.2)
        self.assertEqual(tr["rounds"][1]["model_calls"][0]["cache_hit_ratio"], 0.9)
        self.assertEqual(tr["rounds"][0]["tool_calls"][0]["hit_count"], 3)

        raw_ds = trace.text
        self.assertNotIn("sk-secret1234567890abcd", raw_ds)
        self.assertNotIn("sk-leak1234567890xyz", raw_ds)
        self.assertNotIn("/var/lib/zhouxu/db/zhouxu.sqlite3", raw_ds)
        self.assertNotIn("D:\\\\secret", raw_ds)

        tr_claude = self.client.get("/admin/observability/runs/run-claude/trace", headers=self.admin_headers)
        self.assertEqual(tr_claude.status_code, 200)
        c_text = tr_claude.text
        self.assertNotIn("abcdef1234567890xyz", c_text)
        self.assertNotIn("/var/lib/zhouxu/data/x", c_text)
        c_json = tr_claude.json()
        self.assertEqual(len(c_json["rounds"][0]["model_calls"]), 2)
        self.assertTrue(c_json["rounds"][0]["model_calls"][1]["compaction_triggered"])
        self.assertEqual(c_json["summary"]["delivery_check"]["missing"], ["paper_pdf"])


if __name__ == "__main__":
    unittest.main()
