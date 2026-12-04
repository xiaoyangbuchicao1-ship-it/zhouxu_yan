"""黄金测试 3：带初稿长篇海事论文 -> 真实编译交付 PDF & Word。

【测什么场景】：
- 运行前合同（C1~C7）：work 输出预算解锁（>=16384）、绑定 .docx 材料自动只读挂载至沙箱 inputs/、
  skills superseding（csl-law-paper-generator 抑制只读版）、防死循环指纹、产物路径脱敏；
- 真机端到端（设置 ZHOUXU_LIVE_BASE_URL 时）：登录用户账号、上传《俄乌冲突…（修改稿）.docx》、
  运行论文工作任务并真实下载生成的可读 PDF 与 Word 文件。

【防什么大坑】：
- 防止 8192 token 截断、模型手敲漏字、粗暴删光原稿引注、编译死循环或未产文件却误报成功。
"""

from __future__ import annotations

import concurrent.futures
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path


class PaperWorkE2EGoldenTest(unittest.TestCase):
    def test_01_work_mode_contracts_budget_inputs_staging_and_skill_supersedes(self) -> None:
        from backend.adapters.sandbox.workspace import WorkspaceExecutionProvider
        from backend.config.settings import load_settings
        from backend.domains.agent.policies.budget import resolve_effective_output_tokens
        from backend.domains.agent.policies.loop_guard import tool_fingerprint
        from backend.domains.agent.policies.skill_resolver import resolve_active_skills
        from backend.domains.workspace.stream import sanitize_public_text

        settings = load_settings()

        # C8: work 模式独享更高轮次预算 (>= 80)
        self.assertGreaterEqual(getattr(settings.runtime, "work_max_rounds", 0), 80)

        # C1: work 模式下即使 thinking=none，也必须放开输出上限 (>= 16384，不锁在 8192)
        work_tokens = resolve_effective_output_tokens(
            settings=settings,
            mode="work",
            thinking_mode="none",
            model_max_output=32768,
        )
        self.assertGreaterEqual(work_tokens, 16384)
        chat_tokens = resolve_effective_output_tokens(
            settings=settings,
            mode="chat",
            thinking_mode="none",
            model_max_output=32768,
        )
        self.assertEqual(chat_tokens, 8192)

        # C4: work 模式激活 csl-law-paper-generator 时自动抑制冲突只读技能 maritime-paper-research
        active = resolve_active_skills(["maritime-paper-research", "csl-law-paper-generator"], mode="work")
        self.assertEqual(active, ["csl-law-paper-generator"])

        # C6: 工具指纹必须剥离 duration_ms 等易变字段
        fp1 = tool_fingerprint("paper_compile", {"source_path": "paper.typ", "duration_ms": 1020})
        fp2 = tool_fingerprint("paper_compile", {"source_path": "paper.typ", "duration_ms": 4850})
        self.assertEqual(fp1, fp2)

        # C7: 公开文本必须脱敏内部工作区路径
        cleaned = sanitize_public_text("已完成编译，文件保存在 work/run_1/paper.pdf 与 inputs/draft.docx。")
        self.assertNotIn("work/run_1/", cleaned)
        self.assertNotIn("inputs/draft.docx", cleaned)

        # C2: 绑定材料必须自动挂载到工作区只读 inputs/ 且产物收集器不得把 inputs/ 误认作交付物
        with tempfile.TemporaryDirectory(prefix="zx-golden-3-") as tmp:
            s = settings.model_copy(deep=True)
            s.execution.workspace_root = tmp
            provider = WorkspaceExecutionProvider(s)
            run_root = provider.stage_inputs(
                run_id="run_test_1",
                account_id="acc_1",
                conversation_id="conv_1",
                inputs=[
                    {
                        "material_id": "mat_1",
                        "filename": "论文一 俄乌冲突（修改稿）.docx",
                        "raw_bytes": b"PK\x03\x04dummy-docx",
                        "markdown_text": "# 第一章 引言\n正文内容……",
                    }
                ],
            )
            inputs_dir = run_root / "inputs"
            self.assertTrue(inputs_dir.is_dir())
            staged_files = list(inputs_dir.iterdir())
            self.assertTrue(any(p.suffix == ".docx" for p in staged_files))
            self.assertTrue(any(p.suffix == ".md" for p in staged_files))
            collected = provider.collect_deliverable_candidates(run_root)
            self.assertEqual(collected, [])

    def _execute_live_paper_work(
        self,
        *,
        base_url: str,
        token: str,
        sample_docx: Path,
        model_profile_id: str,
        thinking_mode: str,
        title: str,
        client_request_id: str,
        start_barrier: threading.Barrier | None = None,
    ) -> dict:
        import httpx

        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(base_url=base_url, timeout=60.0) as client:
            conv = client.post("/api/workspace/conversations", headers=headers, json={"title": title, "mode": "work"})
            self.assertEqual(conv.status_code, 200, conv.text)
            conv_id = conv.json()["conversation"]["conversation_id"]
            material_id = ""
            try:
                with sample_docx.open("rb") as f:
                    up = client.post(
                        "/api/workspace/materials",
                        headers=headers,
                        data={"conversation_id": conv_id},
                        files={
                            "file": (
                                "论文一_俄乌冲突对全球航运贸易的冲击与对策启示（修改稿）.docx",
                                f,
                                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            )
                        },
                    )
                self.assertEqual(up.status_code, 200, up.text)
                material_id = up.json()["material"]["material_id"]

                if start_barrier is not None:
                    start_barrier.wait(timeout=30)

                submit_ts = time.monotonic()
                run_resp = client.post(
                    f"/api/workspace/conversations/{conv_id}/runs",
                    headers=headers,
                    json={
                        "conversation_id": conv_id,
                        "text": "请直接围绕已附论文《俄乌冲突对全球航运贸易的冲击与对策启示（修改稿）.docx》检索法规、案例与文献依据，完成撰写并编译生成 PDF 和 Word 文档，注意引用文献准确性",
                        "model_profile_id": model_profile_id,
                        "thinking_mode": thinking_mode,
                        "material_ids": [material_id],
                        "client_request_id": client_request_id,
                    },
                )
                self.assertEqual(run_resp.status_code, 200, run_resp.text)
                run_id = run_resp.json()["run"]["run_id"]

                deadline = time.monotonic() + 900
                run_data: dict = {}
                first_running_ts: float | None = None
                while time.monotonic() < deadline:
                    snap = client.get(
                        f"/api/workspace/runs/{run_id}",
                        headers=headers,
                        params={"conversation_id": conv_id},
                    )
                    self.assertEqual(snap.status_code, 200, snap.text)
                    run_data = snap.json()["run"]
                    if run_data.get("status") == "running" and first_running_ts is None:
                        first_running_ts = time.monotonic()
                    if run_data.get("status") in {"succeeded", "failed", "cancelled", "waiting_user", "paused"}:
                        break
                    time.sleep(2)
                ended_ts = time.monotonic()

                self.assertEqual(run_data.get("status"), "succeeded", f"[{model_profile_id}] 论文任务未正常完成: {run_data}")
                payload = run_data.get("payload") or {}
                snapshot = payload.get("model_snapshot") or run_data.get("model_snapshot") or {}
                self.assertEqual(snapshot.get("profile_id"), model_profile_id)
                artifacts = run_data.get("artifacts", [])
                exts = {Path(a["name"]).suffix.lower(): a for a in artifacts}
                self.assertIn(".pdf", exts, f"[{model_profile_id}] 缺少 PDF 产物: {artifacts}")
                self.assertIn(".docx", exts, f"[{model_profile_id}] 缺少 DOCX 产物: {artifacts}")

                pdf_resp = client.get(
                    f"/api/workspace/runs/{run_id}/artifacts/{exts['.pdf']['artifact_id']}",
                    headers=headers,
                    params={"conversation_id": conv_id},
                )
                docx_resp = client.get(
                    f"/api/workspace/runs/{run_id}/artifacts/{exts['.docx']['artifact_id']}",
                    headers=headers,
                    params={"conversation_id": conv_id},
                )
                self.assertEqual(pdf_resp.status_code, 200, pdf_resp.text)
                self.assertEqual(docx_resp.status_code, 200, docx_resp.text)
                self.assertTrue(pdf_resp.content.startswith(b"%PDF-"), f"[{model_profile_id}] PDF 文件头不合法")
                self.assertTrue(docx_resp.content.startswith(b"PK\x03\x04"), f"[{model_profile_id}] DOCX 文件头不合法")
                self.assertGreater(len(pdf_resp.content), 5000, f"[{model_profile_id}] PDF 内容过小")
                self.assertGreater(len(docx_resp.content), 5000, f"[{model_profile_id}] DOCX 内容过小")
                return {
                    "run_id": run_id,
                    "conversation_id": conv_id,
                    "model_snapshot": snapshot,
                    "pdf_bytes": len(pdf_resp.content),
                    "docx_bytes": len(docx_resp.content),
                    "started_ts": first_running_ts or submit_ts,
                    "ended_ts": ended_ts,
                }
            finally:
                client.delete(f"/api/workspace/conversations/{conv_id}", headers=headers)
                if material_id:
                    client.delete(f"/api/workspace/materials/{material_id}", headers=headers)

    def test_02_live_http_paper_upload_compile_and_download(self) -> None:
        base_url = os.environ.get("ZHOUXU_LIVE_BASE_URL", "").strip()
        if not base_url:
            self.skipTest("未设置 ZHOUXU_LIVE_BASE_URL，跳过真机大模型论文全链路验收")

        import httpx

        email = os.environ.get("ZHOUXU_TEST_EMAIL", "").strip()
        password = os.environ.get("ZHOUXU_TEST_PASSWORD", "").strip()
        if not email or not password:
            self.fail("缺少 ZHOUXU_TEST_EMAIL / ZHOUXU_TEST_PASSWORD 环境变量（测试账号凭据不写入仓库）")
        sample_docx = Path(
            os.environ.get(
                "ZHOUXU_SAMPLE_DOCX",
                r"C:\Users\联想\.gemini\antigravity\brain\c0d9dcc2-d77a-41aa-8490-21b7e844767f\.user_uploaded\media_1796365470344_a76313d4.docx",
            )
        )
        self.assertTrue(sample_docx.is_file(), f"缺少测试样稿: {sample_docx}")

        with httpx.Client(base_url=base_url, timeout=60.0) as client:
            login = client.post("/api/auth/login", json={"email": email, "password": password})
            self.assertEqual(login.status_code, 200, login.text)
            token = login.json()["session"]["token"]
            catalog = client.get("/api/workspace/models", headers={"Authorization": f"Bearer {token}"}).json()
            all_models = [m for g in catalog.get("groups", []) for m in g.get("models", []) if m.get("available")]
            override_model = os.environ.get("ZHOUXU_TEST_MODEL", "").strip()
            selected_model = (
                override_model
                or next((m["profile_id"] for m in all_models if m["profile_id"] == "deepseek-flash"), "")
                or catalog.get("default_profile_id")
                or all_models[0]["profile_id"]
            )

        self._execute_live_paper_work(
            base_url=base_url,
            token=token,
            sample_docx=sample_docx,
            model_profile_id=selected_model,
            thinking_mode="none",
            title="黄金测试3-俄乌冲突论文",
            client_request_id=f"golden-paper-{os.getpid()}",
        )

    def test_03_live_concurrent_relay_and_official_paper_compile(self) -> None:
        base_url = os.environ.get("ZHOUXU_LIVE_BASE_URL", "").strip()
        if not base_url:
            self.skipTest("未设置 ZHOUXU_LIVE_BASE_URL，跳过并发官方与中转模型端到端验收")

        import httpx

        email = os.environ.get("ZHOUXU_TEST_EMAIL", "").strip()
        password = os.environ.get("ZHOUXU_TEST_PASSWORD", "").strip()
        if not email or not password:
            self.fail("缺少 ZHOUXU_TEST_EMAIL / ZHOUXU_TEST_PASSWORD 环境变量（测试账号凭据不写入仓库）")
        sample_docx = Path(
            os.environ.get(
                "ZHOUXU_SAMPLE_DOCX",
                r"C:\Users\联想\.gemini\antigravity\brain\c0d9dcc2-d77a-41aa-8490-21b7e844767f\.user_uploaded\media_1796365470344_a76313d4.docx",
            )
        )
        self.assertTrue(sample_docx.is_file(), f"缺少测试样稿: {sample_docx}")

        with httpx.Client(base_url=base_url, timeout=60.0) as client:
            login = client.post("/api/auth/login", json={"email": email, "password": password})
            self.assertEqual(login.status_code, 200, login.text)
            token = login.json()["session"]["token"]
            catalog = client.get("/api/workspace/models", headers={"Authorization": f"Bearer {token}"}).json()
            by_id = {
                m["profile_id"]: m
                for g in catalog.get("groups", [])
                for m in g.get("models", [])
                if m.get("available")
            }

        official_model = os.environ.get("ZHOUXU_TEST_OFFICIAL_MODEL", "deepseek-flash").strip()
        relay_model = os.environ.get("ZHOUXU_TEST_RELAY_MODEL", "relay:gpt-5.6-luna").strip()
        self.assertIn(official_model, by_id, f"官方模型不可用: {official_model}")
        self.assertIn(relay_model, by_id, f"中转模型不可用: {relay_model}")
        self.assertEqual(by_id[official_model]["provider"], "deepseek")
        self.assertEqual(by_id[relay_model]["provider"], "relay")

        barrier = threading.Barrier(2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_official = pool.submit(
                self._execute_live_paper_work,
                base_url=base_url,
                token=token,
                sample_docx=sample_docx,
                model_profile_id=official_model,
                thinking_mode="none",
                title="黄金并发测试-官方模型",
                client_request_id=f"golden-conc-off-{os.getpid()}",
                start_barrier=barrier,
            )
            f_relay = pool.submit(
                self._execute_live_paper_work,
                base_url=base_url,
                token=token,
                sample_docx=sample_docx,
                model_profile_id=relay_model,
                thinking_mode="none",
                title="黄金并发测试-中转模型",
                client_request_id=f"golden-conc-rel-{os.getpid()}",
                start_barrier=barrier,
            )
            res_official = f_official.result()
            res_relay = f_relay.result()

        self.assertNotEqual(res_official["run_id"], res_relay["run_id"])
        self.assertEqual(res_official["model_snapshot"].get("provider"), "deepseek")
        self.assertEqual(res_relay["model_snapshot"].get("provider"), "relay")
        self.assertLess(
            max(res_official["started_ts"], res_relay["started_ts"]),
            min(res_official["ended_ts"], res_relay["ended_ts"]),
            f"两次运行时间窗口未重叠: official={res_official}, relay={res_relay}",
        )
        print(
            f"[CONCURRENT E2E OK] official={official_model} run={res_official['run_id']} "
            f"(pdf={res_official['pdf_bytes']}B, docx={res_official['docx_bytes']}B) | "
            f"relay={relay_model} run={res_relay['run_id']} "
            f"(pdf={res_relay['pdf_bytes']}B, docx={res_relay['docx_bytes']}B)"
        )


if __name__ == "__main__":
    unittest.main()
