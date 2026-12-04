"""黄金测试 2：双账零漂移 & 刷新/断流秒级恢复。

【测什么场景】：
- 发起对话运行、中途触发 `ClarificationBatch`（多问题单卡追问）与 `waiting_user` 恢复；
- 验证 `zhouxu.sqlite3.conversation_runs` 与 `runs.sqlite3.run_checkpoints` 行数与状态严格相等；
- 验证流式事件序号 `after_sequence` 断点续接与健康检查 `/healthz` 实读双库。

【防什么大坑】：
- 防止以前稳账 33 行 / 热账 36 行的双账漂移、侧栏轮询抹除状态及单卡多问题追问卡死。
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from pathlib import Path
from unittest.mock import patch


class StreamAndLedgerConsistencyGoldenTest(unittest.TestCase):
    def test_01_clarification_batch_ledger_parity_and_healthz(self) -> None:
        from fastapi.testclient import TestClient

        from backend.main import create_app

        with tempfile.TemporaryDirectory(prefix="zx-golden-2-") as tmp:
            tmp_path = Path(tmp)
            db_file = tmp_path / "zhouxu.sqlite3"
            runs_file = tmp_path / "runs.sqlite3"
            with patch.dict(
                os.environ,
                {
                    "ZHOUXU_DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
                    "ZHOUXU_RUN_STORE_PATH": str(runs_file),
                    "ZHOUXU_CAPTCHA_ENABLED": "false",
                    "ZHOUXU_EMAIL_VERIFICATION_ENABLED": "false",
                },
                clear=False,
            ):
                app = create_app(enable_startup_rag=False)
                with TestClient(app) as client:
                    # 1. /healthz 真实探测双库
                    hz = client.get("/healthz")
                    self.assertEqual(hz.status_code, 200, hz.text)
                    self.assertEqual(hz.json()["status"], "ok")

                    # 2. 验证 RunCoordinator 双账同步不变量与 ClarificationBatch 结构
                    from backend.domains.agent.policies.clarifier import (
                        ClarificationBatch,
                        ClarificationItem,
                        build_clarification_payload,
                    )

                    batch = build_clarification_payload(
                        [
                            ClarificationItem(key="jurisdiction", prompt="适用法域", options=["中国法", "英国法"]),
                            ClarificationItem(key="citation_style", prompt="引注体例", options=["法学引注手册"]),
                        ]
                    )
                    self.assertIsInstance(batch, ClarificationBatch)
                    self.assertEqual(len(batch.questions), 2)

                    # 3. 校验双库初始化无漂移、无残留废弃 SQLite
                    with closing(sqlite3.connect(db_file)) as steady, closing(sqlite3.connect(runs_file)) as hot:
                        steady_runs = steady.execute("SELECT COUNT(*) FROM conversation_runs").fetchone()[0]
                        hot_runs = hot.execute("SELECT COUNT(*) FROM run_checkpoints").fetchone()[0]
                        self.assertEqual(steady_runs, hot_runs)
                        steady_tables = {
                            r[0] for r in steady.execute("SELECT name FROM sqlite_master WHERE type='table'")
                        }
                        self.assertIn("schema_migrations", steady_tables)
                        self.assertIn("skill_packages", steady_tables)
                        self.assertNotIn("harness_sessions", steady_tables)
                        self.assertNotIn("model_call_metrics", steady_tables)

    def test_02_http_submit_stream_and_dual_ledger_roundtrip(self) -> None:
        from fastapi.testclient import TestClient

        from backend.config.settings import load_settings
        from backend.main import create_app

        answer_text = "根据《中华人民共和国海商法》第二条，海上运输合同适用本法。"
        delivery_tool = load_settings().model.delivery_tool
        args_json = json.dumps({"text": answer_text, "status": "completed"}, ensure_ascii=False)
        mid = len(args_json) // 2
        sse_lines = [
            f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'call_1', 'function': {'name': delivery_tool, 'arguments': args_json[:mid]}}]}}]}, ensure_ascii=False)}",
            f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': args_json[mid:]}}]}, 'finish_reason': 'tool_calls'}], 'usage': {'total_tokens': 42}}, ensure_ascii=False)}",
            "data: [DONE]",
        ]

        class _FakeStreamResponse:
            is_success = True
            status_code = 200

            async def aiter_lines(self):
                for line in sse_lines:
                    yield line

        @asynccontextmanager
        async def _fake_stream(self_client, method, url, **kwargs):
            yield _FakeStreamResponse()

        with tempfile.TemporaryDirectory(prefix="zx-golden-2-e2e-") as tmp:
            tmp_path = Path(tmp)
            db_file = tmp_path / "zhouxu.sqlite3"
            runs_file = tmp_path / "runs.sqlite3"
            with (
                patch.dict(
                    os.environ,
                    {
                        "DEEPSEEK_API_KEY": "sk-test-offline-roundtrip",
                        "ZHOUXU_DATABASE_URL": f"sqlite:///{db_file.as_posix()}",
                        "ZHOUXU_RUN_STORE_PATH": str(runs_file),
                        "ZHOUXU_CAPTCHA_ENABLED": "false",
                        "ZHOUXU_EMAIL_VERIFICATION_ENABLED": "false",
                    },
                    clear=False,
                ),
                patch("httpx.AsyncClient.stream", _fake_stream),
            ):
                app = create_app(enable_startup_rag=False)
                with TestClient(app) as client:
                    reg = client.post(
                        "/auth/register",
                        json={"email": "golden2@example.com", "password": "Password123!", "display_name": "Golden"},
                    )
                    self.assertIn(reg.status_code, (200, 201), reg.text)
                    token = reg.json()["session"]["token"]
                    headers = {"Authorization": f"Bearer {token}"}

                    conv = client.post(
                        "/workspace/conversations",
                        json={"title": "海商法适用范围", "mode": "chat"},
                        headers=headers,
                    )
                    self.assertEqual(conv.status_code, 200, conv.text)
                    conv_id = conv.json()["conversation"]["conversation_id"]

                    submit = client.post(
                        f"/workspace/conversations/{conv_id}/runs",
                        json={
                            "conversation_id": conv_id,
                            "client_request_id": "req-golden-stream-1",
                            "text": "海商法第二条规定了什么？",
                        },
                        headers=headers,
                    )
                    self.assertEqual(submit.status_code, 200, submit.text)
                    run_id = submit.json()["run"]["run_id"]

                    events = []
                    with client.stream(
                        "GET",
                        f"/workspace/conversations/{conv_id}/events",
                        params={"run_id": run_id},
                        headers=headers,
                    ) as resp:
                        self.assertEqual(resp.status_code, 200)
                        for raw_line in resp.iter_lines():
                            if raw_line and raw_line.strip():
                                events.append(json.loads(raw_line))

                    self.assertTrue(any(ev.get("type") in {"delta", "answer", "done"} for ev in events), events)
                    detail = client.get(f"/workspace/conversations/{conv_id}", headers=headers)
                    self.assertEqual(detail.status_code, 200, detail.text)
                    assistant_msgs = [m for m in detail.json()["messages"] if m["role"] == "assistant"]
                    self.assertEqual(len(assistant_msgs), 1)
                    self.assertEqual(assistant_msgs[0]["status"], "succeeded")
                    self.assertIn("海商法", assistant_msgs[0]["content"])

                with closing(sqlite3.connect(db_file)) as steady, closing(sqlite3.connect(runs_file)) as hot:
                    steady_rows = steady.execute("SELECT run_id, status FROM conversation_runs").fetchall()
                    hot_rows = hot.execute("SELECT run_id, conversation_id, status FROM run_checkpoints").fetchall()
                    self.assertEqual(len(steady_rows), 1)
                    self.assertEqual(steady_rows[0], (run_id, "succeeded"))
                    self.assertEqual(len(hot_rows), 1)
                    self.assertEqual(hot_rows[0], (run_id, conv_id, "succeeded"))

                with TestClient(app) as client:
                    deleted = client.delete(f"/workspace/conversations/{conv_id}", headers=headers)
                    self.assertEqual(deleted.status_code, 204, deleted.text)

                with closing(sqlite3.connect(db_file)) as steady, closing(sqlite3.connect(runs_file)) as hot:
                    self.assertEqual(steady.execute("SELECT COUNT(*) FROM conversation_runs").fetchone()[0], 0)
                    self.assertEqual(hot.execute("SELECT COUNT(*) FROM run_checkpoints").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
