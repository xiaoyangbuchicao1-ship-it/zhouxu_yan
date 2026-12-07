"""Phase 2 TDD tests for Zhouxu v2: Append-Only MessageLedger, native protocols, 165K->45K compaction, single-truth prompt, telemetry loop, and dead-state cleanup."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from pydantic import SecretStr

from backend.adapters.storage.memory_events import MemoryEventSink
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.config.settings import load_settings
from backend.contracts.model_context import RequestBudget, RequestEstimate
from backend.contracts.modules.loop import ActionRequest, ActionResult, DecisionProposal, RunInput, ToolSpec
from backend.contracts.schemas.core import PortError


class V2KernelAndProtocolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_01_append_only_ledger_prefix_stability_and_telemetry_loop(self) -> None:
        from backend.adapters.storage import metrics_proxy as telemetry
        from backend.domains.agent.action import RegisteredAction
        from backend.domains.agent.kernel import Harness
        from backend.domains.agent.ledger import LedgerMessage, MessageLedger
        from backend.domains.agent.prompt_policy import build_system_prompt

        ledger = MessageLedger()
        ledger.append(LedgerMessage(role="user", content="海商法第22条"))
        self.assertEqual(len(ledger.messages), 1)

        with tempfile.TemporaryDirectory(prefix="zx-v2-k-") as tmp:
            store = SQLiteRunStore(Path(tmp) / "runs.sqlite3")
            telemetry.configure(store)
            try:
                settings = load_settings().model_copy(deep=True)
                prompt = build_system_prompt(settings, mode="chat", tools=[])
                self.assertIn("无需为此申请升级工作模式", prompt)
                self.assertNotIn("deliver_response", prompt)

                class _TwoTurnModel:
                    def __init__(self):
                        self.turn = 0
                        self.seen_prefixes: list[str] = []

                    def context_budget(self):
                        return RequestBudget(
                            model_id="m1", purpose="main", raw_tokens=200000,
                            effective_tokens=200000, input_limit=180000, output_reserved=16384,
                            safety_tokens=4096, hard=170000, target=120000, warning=140000,
                            low=90000, counting_method="utf8_upper_bound_estimate",
                        )

                    def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                        return RequestEstimate(tokens=len(messages) * 400, method="utf8_upper_bound_estimate")

                    def supports_images(self) -> bool:
                        return False

                    def allocate_tool_context(self, used_tokens, call_count, image_count=0):
                        return {"tokens": 4000, "chars": 12000}

                    def last_input_tokens(self, run_id: str) -> int:
                        return 1200 if self.turn == 1 else 2600

                    def last_usage(self, run_id: str) -> dict | None:
                        if self.turn == 1:
                            return {"input_tokens": 1200, "cached_tokens": 0, "cache_creation_tokens": 0, "output_tokens": 40, "ttft_ms": 120.0}
                        return {"input_tokens": 2600, "cached_tokens": 1200, "cache_creation_tokens": 0, "output_tokens": 80, "ttft_ms": 95.0}

                    async def decide_stream(self, request, on_delta):
                        self.turn += 1
                        self.seen_prefixes.append(json.dumps([m.model_dump(exclude={"meta"}, mode="json") for m in request.input.messages], ensure_ascii=False))
                        if self.turn == 1:
                            return DecisionProposal(
                                kind="action",
                                action_requests=[ActionRequest(tool_name="dynamic_rag_search", arguments={"query": "海商法22条"}, action_id="act_1")],
                            )
                        ans = "《海商法》第22条规定了船舶优先权范围。"
                        await on_delta(ans)
                        return DecisionProposal(kind="answer", answer=ans, finish_reason="stop")

                    async def decide(self, request):
                        return await self.decide_stream(request, lambda _: None)

                class _SearchTool:
                    spec = ToolSpec(name="dynamic_rag_search", description="法规检索", parameters={"type": "object", "properties": {"query": {"type": "string"}}}, read_only=True)

                    async def execute_context(self, req):
                        return ActionResult(
                            tool_name="dynamic_rag_search",
                            action_id=req.input.action_id,
                            outcome="ok",
                            result={"status": "ok", "items": [{"document_name": "海商法", "article_no": "第22条", "text": "船舶优先权"}]},
                        )

                model = _TwoTurnModel()
                harness = Harness(
                    model=model,
                    action=RegisteredAction({"dynamic_rag_search": _SearchTool()}, settings),
                    settings=settings,
                    tools=[_SearchTool.spec],
                    events=MemoryEventSink(),
                )
                res = await harness.run(
                    RunInput(text="海商法第22条", mode="chat", model_profile_id="deepseek-v4-pro", thinking_mode="none"),
                    run_id="run_v2_1",
                    account_id="acc_1",
                    conversation_id="conv_1",
                )
                self.assertEqual(res.status, "succeeded")
                # Append-only prefix check: turn 1 messages JSON array prefix matches start of turn 2 messages
                msgs1 = json.loads(model.seen_prefixes[0])
                msgs2 = json.loads(model.seen_prefixes[1])
                self.assertEqual(msgs2[: len(msgs1)], msgs1)

                trace = store.telemetry.fetch_run_trace("run_v2_1")
                self.assertEqual(len(trace["model_calls"]), 2)
                self.assertEqual(trace["model_calls"][0]["prefix_invalidated"], 0)
                self.assertEqual(trace["model_calls"][1]["prefix_invalidated"], 0)
                self.assertAlmostEqual(trace["model_calls"][1]["hit_ratio"], round(1200 / 2600, 4))
                self.assertEqual(len(trace["tool_calls"]), 1)
                self.assertEqual(trace["tool_calls"][0]["round_index"], 1)
                self.assertEqual(trace["tool_calls"][0]["hit_count"], 1)
                self.assertIsNotNone(trace["summary"])
                self.assertEqual(trace["summary"]["rounds"], 2)
                self.assertEqual(trace["summary"]["prefix_invalidation_count"], 0)
            finally:
                telemetry.configure(None)
                store.close()

    async def test_02_compactor_triggers_at_165k_and_compacts_deeply_to_under_45k(self) -> None:
        from backend.domains.agent.compactor import ContextCompactor, SOFT_COMPACT_TRIGGER_TOKENS
        from backend.domains.agent.ledger import LedgerMessage, MessageLedger

        self.assertEqual(SOFT_COMPACT_TRIGGER_TOKENS, 165_000)
        ledger = MessageLedger()
        ledger.append(LedgerMessage(role="user", content="请修改俄乌冲突论文并编译 PDF 和 Word"))
        for i in range(8):
            ledger.append(LedgerMessage(role="assistant", tool_calls=[{"id": f"c_{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}}], origin_run_id="r1"))
            ledger.append(LedgerMessage(role="tool", tool_call_id=f"c_{i}", tool_name="read", content="材料片段 " + ("A" * 4000), origin_run_id="r1"))

        class _SummaryModel:
            def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                chars = sum(len(str(m.content or "")) for m in messages) + len(system_prompt)
                return RequestEstimate(tokens=max(100, chars // 3), method="utf8_upper_bound_estimate")

            async def decide(self, request):
                return DecisionProposal(kind="answer", answer="摘要：已完成部分法规检索，原稿位于 inputs/01.md，台账位于 work/ledger.md。", finish_reason="stop")

        settings = load_settings().model_copy(deep=True)
        compactor = ContextCompactor(_SummaryModel(), settings)
        from_tok, to_tok = await compactor.compact(
            ledger=ledger,
            run_id="r1",
            system_prompt="sys",
            tools=[],
            active_skills=[{"skill_id": "csl-law-paper-generator", "version": "4.0"}],
            current_tokens=172_000,
        )
        self.assertEqual(from_tok, 172_000)
        self.assertLessEqual(to_tok, 45_000)
        # Summary + last 2 rounds preserved (2*2 = 4 tail messages) -> 5 messages total, not 17
        self.assertLessEqual(len(ledger.messages), 6)
        self.assertIn("csl-law-paper-generator", str(ledger.messages[0].content))

    def test_03_three_native_codecs_have_no_deliver_response_and_preserve_cache_primitives(self) -> None:
        from backend.adapters.llm.anthropic import AnthropicMessagesModel
        from backend.adapters.llm.deepseek import DeepSeekModel
        from backend.adapters.llm.protocols import OpenAIResponsesModel
        from backend.contracts.modules.loop import ReasoningInput
        from backend.contracts.schemas.core import ModuleRequest
        from backend.domains.agent.ledger import LedgerMessage

        settings = load_settings().model_copy(deep=True)
        self.assertFalse(hasattr(settings.model, "delivery_tool"))
        self.assertFalse(hasattr(settings.model, "decision_protocol"))

        tools = [ToolSpec(name="search_cases", description="检索案例", parameters={"type": "object", "properties": {"query": {"type": "string"}}}, read_only=True)]
        messages = [
            LedgerMessage(role="user", content="检索海事案例"),
            LedgerMessage(role="assistant", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "search_cases", "arguments": '{"query":"船舶扣押"}'}}], origin_run_id="run_x"),
            LedgerMessage(role="tool", tool_call_id="c1", tool_name="search_cases", content='{"items":[{"title":"案例1"}]}', origin_run_id="run_x"),
        ]
        req = ModuleRequest(
            run_id="run_x",
            call_id="call_x",
            context={"conversation_id": "conv_99", "mode": "chat"},
            input=ReasoningInput(run_id="run_x", system_prompt="SYSTEM_PROMPT", messages=messages, tools=tools, mode="chat"),
        )

        # GPT OpenAI Responses
        from backend.contracts.model_context import ModelCapabilities

        s_gpt = settings.model_copy(deep=True)
        s_gpt.model.protocol = "openai_responses"
        s_gpt.model.provider = "relay"
        s_gpt.model.name = "gpt-6-astra"
        s_gpt.model.endpoint = "https://api.openai.com/v1/responses"
        s_gpt.model.allowed_hosts = ["api.openai.com"]
        s_gpt.model_capabilities["gpt-6-astra"] = ModelCapabilities(
            provider="relay", version_or_alias="gpt-6-astra", model_id="gpt-6-astra",
            raw_context_tokens=1_050_000, max_generation_tokens=128_000, generation_includes_thinking=True,
            image_transport="responses_input_image", source=["test"], notes="",
        )
        m_gpt = OpenAIResponsesModel(s_gpt, SecretStr("sk-t"), MemoryEventSink())
        p_gpt = m_gpt._payload(req)
        self.assertTrue(p_gpt.get("prompt_cache_key", "").startswith("zx:"))
        self.assertIs(p_gpt.get("parallel_tool_calls"), True)
        tool_names_gpt = [t["name"] for t in p_gpt.get("tools", [])]
        self.assertNotIn("deliver_response", tool_names_gpt)

        # Claude Anthropic Messages
        s_ant = settings.model_copy(deep=True)
        s_ant.model.protocol = "anthropic_messages"
        s_ant.model.provider = "relay"
        s_ant.model.name = "claude-sonnet-5-5"
        s_ant.model.thinking_mode = "high"
        s_ant.model.endpoint = "https://api.anthropic.com/v1/messages"
        s_ant.model.allowed_hosts = ["api.anthropic.com"]
        s_ant.model_capabilities["claude-sonnet-5-5"] = ModelCapabilities(
            provider="relay", version_or_alias="claude-sonnet-5-5", model_id="claude-sonnet-5-5",
            raw_context_tokens=1_048_576, max_generation_tokens=131_072, generation_includes_thinking=True,
            image_transport="none", source=["test"], notes="",
        )
        m_ant = AnthropicMessagesModel(s_ant, SecretStr("sk-t"), MemoryEventSink())
        p_ant = m_ant._payload(req)
        self.assertEqual(p_ant["tools"][-1].get("cache_control"), {"type": "ephemeral"})
        self.assertEqual(p_ant["system"][-1].get("cache_control"), {"type": "ephemeral"})
        self.assertNotIn("deliver_response", [t["name"] for t in p_ant["tools"]])

        # DeepSeek Chat Completions
        s_ds = settings.model_copy(deep=True)
        s_ds.model.protocol = "deepseek_chat_completions"
        s_ds.model.name = "deepseek-v4-pro"
        s_ds.model.thinking_mode = "high"
        m_ds = DeepSeekModel(s_ds, SecretStr("sk-t"), MemoryEventSink())
        p_ds = m_ds._payload(req)
        self.assertEqual([t["function"]["name"] for t in p_ds["tools"]], ["search_cases", "request_user_input"])

    def test_04_legacy_scheduler_routes_and_modules_removed(self) -> None:
        from pathlib import Path
        from backend.domains.workspace import runs_router

        root = Path(__file__).resolve().parents[2]
        for removed in (
            "backend/domains/agent/memory",
            "backend/domains/agent/perception",
            "backend/domains/agent/reasoning.py",
            "backend/domains/agent/reflection.py",
            "backend/domains/agent/context_recovery.py",
            "backend/adapters/storage/in_memory_memory.py",
            "backend/adapters/llm/decision.py",
            "backend/adapters/llm/deepseek_codec.py",
        ):
            self.assertFalse((root / removed).exists(), f"Legacy module must be deleted: {removed}")

        route_paths = {getattr(r, "path", "") for r in runs_router.router.routes}
        self.assertNotIn("/workspace/runs/{run_id}/pause", route_paths)
        self.assertNotIn("/workspace/runs/{run_id}/continue", route_paths)
        self.assertNotIn("/workspace/runs/{run_id}/steer", route_paths)
        self.assertIn("/workspace/runs/{run_id}/cancel", route_paths)
        self.assertIn("/workspace/runs/{run_id}/resume", route_paths)

    async def test_05_midstream_incomplete_error_retries_within_budget(self) -> None:
        from backend.adapters.storage import metrics_proxy as telemetry
        from backend.domains.agent.action import RegisteredAction
        from backend.domains.agent.kernel import Harness

        with tempfile.TemporaryDirectory(prefix="zx-v2-retry-") as tmp:
            store = SQLiteRunStore(Path(tmp) / "runs.sqlite3")
            telemetry.configure(store)
            try:
                settings = load_settings().model_copy(deep=True)
                settings.runtime.model_retry_backoff_seconds = 0.0

                class _FlakyStreamModel:
                    def __init__(self):
                        self.attempts = 0

                    def context_budget(self):
                        return RequestBudget(
                            model_id="m1", purpose="main", raw_tokens=200000,
                            effective_tokens=200000, input_limit=180000, output_reserved=16384,
                            safety_tokens=4096, hard=170000, target=120000, warning=140000,
                            low=90000, counting_method="utf8_upper_bound_estimate",
                        )

                    def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                        return RequestEstimate(tokens=len(messages) * 400, method="utf8_upper_bound_estimate")

                    def supports_images(self) -> bool:
                        return False

                    def allocate_tool_context(self, used_tokens, call_count, image_count=0):
                        return {"tokens": 4000, "chars": 12000}

                    def last_input_tokens(self, run_id: str) -> int:
                        return 1500

                    def last_usage(self, run_id: str) -> dict | None:
                        if self.attempts == 1:
                            return {"input_tokens": 1500, "cached_tokens": 1000, "cache_creation_tokens": 0, "output_tokens": 12, "ttft_ms": 200.0}
                        return {"input_tokens": 1500, "cached_tokens": 1000, "cache_creation_tokens": 0, "output_tokens": 60, "ttft_ms": 150.0}

                    async def decide_stream(self, request, on_delta):
                        self.attempts += 1
                        if self.attempts == 1:
                            await on_delta("部分开场")
                            return DecisionProposal(
                                kind="answer",
                                answer="部分开场",
                                incomplete=True,
                                finish_reason="model_invalid_response",
                            )
                        ans = "完整最终答复"
                        await on_delta(ans)
                        return DecisionProposal(kind="answer", answer=ans, finish_reason="stop")

                    async def decide(self, request):
                        return await self.decide_stream(request, lambda _: None)

                model = _FlakyStreamModel()
                harness = Harness(
                    model=model,
                    action=RegisteredAction({}, settings),
                    settings=settings,
                    tools=[],
                    events=MemoryEventSink(),
                )
                res = await harness.run(
                    RunInput(text="检索海事案例", mode="chat", model_profile_id="claude-sonnet-5-5", thinking_mode="high"),
                    run_id="run_v2_retry_1",
                    account_id="acc_1",
                    conversation_id="conv_retry_1",
                )
                self.assertEqual(res.status, "succeeded")
                self.assertEqual(res.answer, "完整最终答复")
                self.assertEqual(model.attempts, 2)

                trace = store.telemetry.fetch_run_trace("run_v2_retry_1")
                self.assertEqual(len(trace["model_calls"]), 2)
                self.assertEqual(trace["model_calls"][0]["attempt_index"], 1)
                self.assertEqual(trace["model_calls"][0]["status"], "incomplete")
                self.assertEqual(trace["model_calls"][1]["attempt_index"], 2)
                self.assertEqual(trace["model_calls"][1]["status"], "ok")
                self.assertEqual(trace["summary"]["retry_count"], 1)
            finally:
                telemetry.configure(None)
                store.close()

    def test_06_gpt_work_prompt_guidance_and_resume_mode_sync(self) -> None:
        from backend.domains.agent.prompt_policy import build_system_prompt

        settings = load_settings().model_copy(deep=True)
        gpt_prompt = build_system_prompt(settings, mode="work", tools=[], protocol="openai_responses")
        claude_prompt = build_system_prompt(settings, mode="work", tools=[], protocol="anthropic_messages")
        ds_prompt = build_system_prompt(settings, mode="work", tools=[], protocol="deepseek_chat_completions")
        self.assertIn("bash/python", gpt_prompt)
        self.assertNotIn("bash/python", claude_prompt)
        self.assertNotIn("bash/python", ds_prompt)

        with tempfile.TemporaryDirectory(prefix="zx-v2-sync-") as tmp:
            store = SQLiteRunStore(Path(tmp) / "runs.sqlite3")
            try:
                store.record_run_summary(
                    run_id="run_upgrade_1",
                    conversation_id="conv_u1",
                    account_id="acc_1",
                    mode="chat",
                    model_profile_id="relay:gpt-6-astra",
                    protocol="openai_responses",
                    thinking_mode="high",
                    status="waiting_user",
                    stop_reason="missing_input",
                    error_code="missing_input",
                    rounds=1,
                )
                store.mark_run_running(
                    run_id="run_upgrade_1",
                    mode="work",
                    model_profile_id="relay:gpt-6-astra",
                    protocol="openai_responses",
                    thinking_mode="high",
                )
                mid = store.telemetry.fetch_run_trace("run_upgrade_1")["summary"]
                self.assertEqual(mid["status"], "running")
                self.assertEqual(mid["mode"], "work")
                self.assertIsNone(mid["stop_reason"])

                store.record_run_summary(
                    run_id="run_upgrade_1",
                    conversation_id="conv_u1",
                    account_id="acc_1",
                    mode="work",
                    model_profile_id="relay:gpt-6-astra",
                    protocol="openai_responses",
                    thinking_mode="high",
                    status="succeeded",
                    stop_reason="succeeded",
                    rounds=12,
                )
                end = store.telemetry.fetch_run_trace("run_upgrade_1")["summary"]
                self.assertEqual(end["status"], "succeeded")
                self.assertEqual(end["mode"], "work")
            finally:
                store.close()

    def test_07_staged_inputs_fields_and_explicit_pdf_word_delivery_gate(self) -> None:
        from backend.domains.agent.ledger import format_user_turn_message
        from backend.domains.agent.policies.delivery_gate import missing_paper_artifacts

        msg, _ = format_user_turn_message(
            text="请撰写并编译生成 PDF 与 Word 文档",
            staged_inputs=[
                {
                    "material_id": "m1",
                    "filename": "俄乌冲突.docx",
                    "inputs_files": ["inputs/01_workspace.docx", "inputs/01_workspace.md"],
                    "chars": 47646,
                }
            ],
            run_id="r_stage",
        )
        text = str(msg.content)
        self.assertIn("inputs/01_workspace.md", text)
        self.assertIn("inputs/01_workspace.docx", text)
        self.assertIn("俄乌冲突.docx", text)
        self.assertNotIn('"markdown_path": null', text)

        self.assertEqual(
            missing_paper_artifacts([], [], request_text="请检索法规与文献依据，撰稿并编译生成 PDF 与 Word 文档"),
            [".pdf", ".docx"],
        )
        self.assertEqual(
            missing_paper_artifacts([], [], request_text="请帮我总结这份 PDF 材料的核心要点"),
            [],
        )
        skill_md = (Path(__file__).resolve().parents[1] / "skills" / "csl-law-paper-generator" / "SKILL.md").read_text("utf-8")
        self.assertIn("append=true", skill_md)
        self.assertIn("强制分段写入", skill_md)
