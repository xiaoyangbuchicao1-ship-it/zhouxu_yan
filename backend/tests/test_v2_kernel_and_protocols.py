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

    async def test_08_tool_budget_effective_tokens_loop_guard_invalidation_and_web_query_trim(self) -> None:
        from backend.adapters.tools.cases import CaseTool
        from backend.adapters.tools.web_search import WebSearchTool
        from backend.contracts.schemas.core import ModuleRequest
        from backend.domains.agent.action import RegisteredAction
        from backend.domains.agent.kernel import Harness
        from backend.domains.agent.policies.loop_guard import LoopGuard

        settings = load_settings().model_copy(deep=True)
        # Bug 4: defaults.toml budgets & max mode timeout cap
        self.assertEqual(settings.research_cards.information_result_budget_chars, 20000)
        self.assertEqual(settings.model.modes["max"].call_timeout_seconds, 720.0)
        from backend.domains.agent.helpers import resolve_module_timeout
        self.assertEqual(resolve_module_timeout(settings, "reasoning", None, mode="work", remaining=3600.0, thinking_mode="max"), 720.0)

        # Bug 1a: Harness passes effective_tokens (last_input_tokens=140_000) rather than pessimistic UTF-8 est (700_000)
        seen_used_tokens: list[int] = []
        seen_alloc_chars: list[int] = []

        class _BigContextModel:
            def __init__(self):
                self.turn = 0

            def context_budget(self):
                return RequestBudget(
                    model_id="claude-sonnet-5-5", purpose="main", raw_tokens=1_048_576,
                    effective_tokens=1_048_576, input_limit=1_048_576, output_reserved=65_536,
                    safety_tokens=52_429, hard=930_611, target=681_574, warning=734_003,
                    low=629_145, counting_method="utf8_upper_bound_estimate",
                )

            def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                return RequestEstimate(tokens=700_000, method="utf8_upper_bound_estimate")

            def supports_images(self) -> bool:
                return False

            def allocate_tool_context(self, used_tokens, call_count, image_count=0):
                seen_used_tokens.append(used_tokens)
                avail = max(0, 734_003 - used_tokens - 2048 * max(1, call_count))
                per_call = avail // max(1, call_count)
                chars = min(48000, per_call // 4)
                seen_alloc_chars.append(chars)
                return {"tokens": per_call, "chars": chars}

            def last_input_tokens(self, run_id: str) -> int:
                return 140_000

            async def decide(self, request):
                self.turn += 1
                if self.turn == 1:
                    return DecisionProposal(
                        kind="action",
                        action_requests=[
                            ActionRequest(tool_name="search_cases", arguments={"query": f"q{i}"}, action_id=f"c_{i}")
                            for i in range(10)
                        ],
                    )
                return DecisionProposal(kind="answer", answer="完成", finish_reason="stop")

        class _MockSearchTool:
            spec = ToolSpec(name="search_cases", description="检索案例", parameters={"type": "object", "properties": {"query": {"type": "string"}}}, read_only=True)

            async def execute_context(self, req):
                return ActionResult(tool_name="search_cases", action_id=req.input.action_id, outcome="ok", result={"status": "ok", "items": []})

        harness = Harness(
            model=_BigContextModel(),
            action=RegisteredAction({"search_cases": _MockSearchTool()}, settings),
            settings=settings,
            tools=[_MockSearchTool.spec],
            events=MemoryEventSink(),
        )
        res = await harness.run(RunInput(text="检索案例", mode="chat", model_profile_id="claude-sonnet-5-5", thinking_mode="max"), run_id="run_b1a")
        self.assertEqual(res.status, "succeeded")
        self.assertEqual(seen_used_tokens[0], 140_000)
        self.assertGreater(seen_alloc_chars[0], 5000)

        # Bug 1b: CaseTool tight budget shrinks single-hit excerpt instead of returning budget_insufficient
        class _FakeCaseSvc:
            async def search(self, query, limit, case_id):
                return {
                    "status": "ok",
                    "items": [
                        {
                            "case_id": "HH0001",
                            "reference_id": "ref_1",
                            "title": "测试海事案",
                            "excerpt": "长裁定正文" * 200,
                        }
                    ],
                }

        ct = CaseTool(_FakeCaseSvc(), settings, read=False)
        cres = await ct.execute_context(
            ModuleRequest(
                run_id="r_ct",
                call_id="c_ct",
                input=ActionRequest(tool_name="search_cases", arguments={"query": "扣押", "limit": 5}, action_id="act_c"),
                context={"tool_result_chars": 900},
            )
        )
        self.assertIn(cres.outcome, {"ok", "partial"})
        self.assertNotEqual(cres.result.get("status"), "budget_insufficient")
        self.assertEqual(len(cres.result.get("items", [])), 1)

        # Bug 2: LoopGuard workspace invalidation after write/edit/bash allows recompiling paper.typ
        guard = LoopGuard(consecutive_limit=2)
        compile_req = ActionRequest(tool_name="paper_compile", arguments={"source_path": "work/paper.typ"}, action_id="pc1")
        compile_err = ActionResult(tool_name="paper_compile", action_id="pc1", outcome="error", result={"status": "failed"})
        guard.note(compile_req, compile_err)
        guard.note(compile_req, compile_err)
        self.assertTrue(guard.is_repeated_request(compile_req, reuse_identical=False, limit=2))
        self.assertTrue(hasattr(guard, "invalidate_workspace_tools"))
        guard.invalidate_workspace_tools({"paper_compile", "read"})
        self.assertFalse(guard.is_repeated_request(compile_req, reuse_identical=False, limit=2))

        # Bug 3: WebSearchTool trims long English title query to <= 128 chars instead of web_invalid_query
        seen_web_queries: list[str] = []

        class _FakeWebClient:
            async def search(self, query: str, count: int = 10, original_question=None):
                seen_web_queries.append(query)
                return SimpleNamespace(results=[], retrieved_at="2026-12-07T00:00:00Z")

        ws = WebSearchTool(_FakeWebClient(), settings)
        long_q = "Youyou Jiang Defining the Boundaries of WTO National Security Exceptions in the Context of Unilateral Trade Sanctions and Maritime Export Controls Comparative Analysis 2025"
        wres = await ws.execute_context(
            ModuleRequest(
                run_id="r_ws",
                call_id="c_ws",
                input=ActionRequest(tool_name="web_search", arguments={"query": long_q, "count": 5}, action_id="act_w"),
                context={},
            )
        )
        self.assertIn(wres.outcome, {"ok", "empty"})
        self.assertTrue(seen_web_queries)
        self.assertLessEqual(len(seen_web_queries[0]), 128)

    async def test_09_length_recovery_reduces_thinking_effort_keeping_tools(self) -> None:
        from backend.adapters.llm.anthropic import AnthropicMessagesModel
        from backend.adapters.llm.deepseek import DeepSeekModel
        from backend.adapters.llm.protocols import OpenAIResponsesModel
        from backend.contracts.model_context import ModelCapabilities
        from backend.contracts.modules.loop import ReasoningInput
        from backend.contracts.schemas.core import ModuleRequest
        from backend.domains.agent.action import RegisteredAction
        from backend.domains.agent.kernel import Harness
        from backend.domains.agent.ledger import LedgerMessage

        settings = load_settings().model_copy(deep=True)
        tools = [
            ToolSpec(
                name="write",
                description="写入工作区文件",
                parameters={"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}},
                read_only=False,
            )
        ]
        req = ModuleRequest(
            run_id="run_len_rec",
            call_id="call_len_rec",
            context={"conversation_id": "conv_len_rec", "mode": "work"},
            input=ReasoningInput(
                run_id="run_len_rec",
                system_prompt="SYS",
                messages=[LedgerMessage(role="user", content="分章节写完论文")],
                tools=tools,
                purpose="main",
                mode="work",
                thinking_override="medium",
            ),
        )

        # Anthropic adaptive + max -> thinking_override="medium" sets effort="medium" while preserving cache & tools & 65536 budget
        s_ant = settings.model_copy(deep=True)
        s_ant.model.protocol = "anthropic_messages"
        s_ant.model.provider = "relay"
        s_ant.model.name = "claude-sonnet-5-5"
        s_ant.model.thinking_mode = "max"
        s_ant.model.endpoint = "https://api.anthropic.com/v1/messages"
        s_ant.model.allowed_hosts = ["api.anthropic.com"]
        s_ant.model_capabilities["claude-sonnet-5-5"] = ModelCapabilities(
            provider="relay", version_or_alias="claude-sonnet-5-5", model_id="claude-sonnet-5-5",
            raw_context_tokens=1_048_576, max_generation_tokens=131_072, generation_includes_thinking=True,
            image_transport="none", source=["test"], notes="",
        )
        m_ant = AnthropicMessagesModel(s_ant, SecretStr("sk-t"), MemoryEventSink())
        p_ant = m_ant._payload(req)
        self.assertTrue(p_ant.get("tools"))
        self.assertEqual(p_ant["max_tokens"], 65_536)
        self.assertEqual(p_ant["thinking"], {"type": "adaptive"})
        self.assertEqual(p_ant["output_config"], {"effort": "medium"})

        # OpenAI Responses max -> thinking_override="medium" sets reasoning.effort="medium" while keeping tools & 65536 budget
        s_gpt = settings.model_copy(deep=True)
        s_gpt.model.protocol = "openai_responses"
        s_gpt.model.provider = "relay"
        s_gpt.model.name = "gpt-6-astra"
        s_gpt.model.thinking_mode = "max"
        s_gpt.model.relay_effort_supported = True
        s_gpt.model.endpoint = "https://api.openai.com/v1/responses"
        s_gpt.model.allowed_hosts = ["api.openai.com"]
        s_gpt.model_capabilities["gpt-6-astra"] = ModelCapabilities(
            provider="relay", version_or_alias="gpt-6-astra", model_id="gpt-6-astra",
            raw_context_tokens=1_050_000, max_generation_tokens=128_000, generation_includes_thinking=True,
            image_transport="responses_input_image", source=["test"], notes="",
        )
        m_gpt = OpenAIResponsesModel(s_gpt, SecretStr("sk-t"), MemoryEventSink())
        p_gpt = m_gpt._payload(req)
        self.assertTrue(p_gpt.get("tools"))
        self.assertEqual(p_gpt["max_output_tokens"], 65_536)
        self.assertEqual(p_gpt["reasoning"], {"effort": "medium"})

        # DeepSeek Chat Completions max -> thinking_override="medium" sets reasoning_effort="medium" while keeping tools & 65536 budget
        s_ds = settings.model_copy(deep=True)
        s_ds.model.protocol = "deepseek_chat_completions"
        s_ds.model.name = "deepseek-v4-pro"
        s_ds.model.thinking_mode = "max"
        m_ds = DeepSeekModel(s_ds, SecretStr("sk-t"), MemoryEventSink())
        p_ds = m_ds._payload(req)
        self.assertTrue(p_ds.get("tools"))
        self.assertEqual(p_ds["max_tokens"], 65_536)
        self.assertEqual(p_ds["thinking"], {"type": "enabled"})
        self.assertEqual(p_ds["reasoning_effort"], "medium")

        # Harness loop: sticky progressive step-down (None -> "medium" -> "medium" -> "low")
        seen_overrides: list[str | None] = []

        class _LengthThenRecoverModel:
            def __init__(self):
                self.turn = 0

            def context_budget(self):
                return RequestBudget(
                    model_id="claude-sonnet-5-5", purpose="main", raw_tokens=1_048_576,
                    effective_tokens=1_048_576, input_limit=1_048_576, output_reserved=65_536,
                    safety_tokens=52_429, hard=930_611, target=681_574, warning=734_003,
                    low=629_145, counting_method="utf8_upper_bound_estimate",
                )

            def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                return RequestEstimate(tokens=4000, method="utf8_upper_bound_estimate")

            def supports_images(self) -> bool:
                return False

            def allocate_tool_context(self, used_tokens, call_count, image_count=0):
                return {"tokens": 8000, "chars": 8000}

            def last_input_tokens(self, run_id: str) -> int:
                return 0

            async def decide(self, request):
                self.turn += 1
                seen_overrides.append(request.input.thinking_override)
                if self.turn in {1, 3}:
                    return DecisionProposal(kind="answer", answer="", incomplete=True, finish_reason="length")
                if self.turn == 2:
                    return DecisionProposal(
                        kind="action",
                        action_requests=[ActionRequest(tool_name="write", arguments={"path": "a.typ", "content": "正文"}, action_id="w_1")],
                    )
                return DecisionProposal(kind="answer", answer="已完成分段写入并交付", finish_reason="stop")

        class _MockWriteTool:
            spec = tools[0]

            async def execute_context(self, r):
                return ActionResult(tool_name="write", action_id=r.input.action_id, outcome="ok", result={"status": "ok", "bytes": 6})

        harness = Harness(
            model=_LengthThenRecoverModel(),
            action=RegisteredAction({"write": _MockWriteTool()}, settings),
            settings=settings,
            tools=tools,
            events=MemoryEventSink(),
        )
        res = await harness.run(
            RunInput(text="分章节撰写正文", mode="work", model_profile_id="claude-sonnet-5-5", thinking_mode="max"),
            run_id="run_len_harness",
        )
        self.assertEqual(res.status, "succeeded")
        self.assertEqual(seen_overrides, [None, "medium", "medium", "low"])

        skill_md = (Path(__file__).resolve().parents[1] / "skills" / "csl-law-paper-generator" / "SKILL.md").read_text("utf-8")
        self.assertIn("禁止思考预演全文", skill_md)

    async def test_10_compaction_handoff_preserves_exhausted_tools_and_research_converged_error(self) -> None:
        from backend.domains.agent.action import RegisteredAction
        from backend.domains.agent.compactor import ContextCompactor
        from backend.domains.agent.ledger import LedgerMessage, MessageLedger
        from backend.domains.agent.policies.loop_guard import LoopGuard
        from backend.domains.agent.policies.progress import ProgressProjector
        from backend.domains.agent.run_telemetry import RunTelemetryTracker
        from backend.domains.agent.tool_runner import execute_action_batch

        settings = load_settings().model_copy(deep=True)
        ledger = MessageLedger()
        ledger.append(LedgerMessage(role="user", name="current_user_request", content="写一篇海事论文"))
        for i in range(4):
            ledger.append(LedgerMessage(role="assistant", tool_calls=[{"id": f"c_{i}", "type": "function", "function": {"name": "search_cases", "arguments": "{}"}}], origin_run_id="r_cmp"))
            ledger.append(LedgerMessage(role="tool", tool_call_id=f"c_{i}", tool_name="search_cases", content="检索摘要 " + ("B" * 2000), origin_run_id="r_cmp"))

        class _FakeCompModel:
            def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                return RequestEstimate(tokens=3000, method="utf8_upper_bound_estimate")

            async def decide(self, request):
                return DecisionProposal(kind="answer", answer="摘要：已完成法规和案例建证。", finish_reason="stop")

        compactor = ContextCompactor(_FakeCompModel(), settings)
        await compactor.compact(
            ledger=ledger,
            run_id="r_cmp",
            system_prompt="sys",
            tools=[],
            active_skills=[{"skill_id": "csl-law-paper-generator", "version": "4.0"}],
            current_tokens=170_000,
            workspace_files=["work/ru/ledger.md", "work/ru/paper.typ"],
            exhausted_tools={"search_cases", "web_search"},
        )
        anchor = str(ledger.messages[0].content)
        self.assertIn("work/ru/paper.typ", anchor)
        self.assertIn("search_cases", anchor)
        self.assertIn("web_search", anchor)

        # execute_action_batch returns "research_converged" (not "tool_repeated") for exhausted_tools
        class _DummySearchTool:
            spec = ToolSpec(name="search_cases", description="检索案例", parameters={"type": "object", "properties": {"query": {"type": "string"}}}, read_only=True)

            async def execute_context(self, r):
                raise AssertionError("should not execute exhausted tool")

        class _DummyCtx:
            def allocate_tool_context(self, used, count, imgs=0):
                return {"tokens": 4000, "chars": 4000}

            def supports_images(self):
                return False

        events = MemoryEventSink()
        test_ledger = MessageLedger()
        retained: list[dict] = []
        await execute_action_batch(
            action_requests=[ActionRequest(tool_name="search_cases", arguments={"query": "制裁"}, action_id="s_exh")],
            available_tools=[_DummySearchTool.spec],
            registered_specs={"search_cases": _DummySearchTool.spec},
            mode_allowed_names={"search_cases"},
            exhausted_tools={"search_cases"},
            active_skills=[],
            retained_results=retained,
            source_refs=[],
            tool_counts={},
            ledger=test_ledger,
            loop_guard=LoopGuard(),
            tracker=RunTelemetryTracker(run_id="r_exh", conversation_id="c_exh", account_id="a_exh", mode="work", model_profile_id="claude", upstream_model_id="claude", protocol="anthropic_messages", thinking_mode="max", created_at="2026-12-07T00:00:00Z", started_at=0.0),
            projector=ProgressProjector(settings, None, "r_exh"),
            action_module=RegisteredAction({"search_cases": _DummySearchTool()}, settings),
            model_context=_DummyCtx(),
            material_catalog=None,
            settings=settings,
            run_id="r_exh",
            mode="work",
            account_id="a_exh",
            conv_id_or_sess="c_exh",
            display_round=1,
            est_tokens=1000,
            deadline=9e9,
            guard=lambda: None,
        )
        self.assertEqual(retained[0]["error"]["code"], "research_converged")

        skill_md = (Path(__file__).resolve().parents[1] / "skills" / "csl-law-paper-generator" / "SKILL.md").read_text("utf-8")
        self.assertIn("至多做 1 轮", skill_md)

    async def test_11_convergence_preserves_three_corpus_and_anthropic_max_drafting_guard(self) -> None:
        from backend.domains.agent.action import RegisteredAction
        from backend.domains.agent.helpers import should_converge_to_writing
        from backend.domains.agent.kernel import Harness

        avail = {"information_card_search", "dynamic_rag_search", "search_cases", "write"}
        # Only 1 of 3 corpus searched at 121K tokens, round 4 (< 14, < 155K) -> must NOT lock out dynamic_rag_search / search_cases prematurely
        self.assertFalse(
            should_converge_to_writing(
                mode="work",
                round_index=4,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"information_card_search": 5, "information_card_read": 5},
                context_tokens=121_210,
                protocol="anthropic_messages",
                available_tools=avail,
            )
        )
        # Once all 3 corpus tools have >= 1 call, 121K tokens triggers convergence
        self.assertTrue(
            should_converge_to_writing(
                mode="work",
                round_index=4,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"information_card_search": 2, "dynamic_rag_search": 1, "search_cases": 1},
                context_tokens=121_210,
                protocol="anthropic_messages",
                available_tools=avail,
            )
        )

        # Harness with anthropic_messages + thinking_mode="max" proactively sets thinking_override="medium" when converging to drafting
        settings = load_settings().model_copy(deep=True)
        settings.model.protocol = "anthropic_messages"
        seen_requests: list = []

        class _SkillReadTool:
            spec = ToolSpec(name="read_skill", description="读取技能", parameters={"type": "object", "properties": {"skill_id": {"type": "string"}}}, read_only=True)

            async def execute_context(self, r):
                return ActionResult(
                    tool_name="read_skill",
                    action_id=r.input.action_id,
                    outcome="ok",
                    result={"status": "ok", "skill_id": "csl-law-paper-generator", "version": "4.0", "requires_work_mode": True, "body": "ok"},
                )

        class _StubTool:
            def __init__(self, name: str, read_only: bool = True):
                self.spec = ToolSpec(name=name, description=name, parameters={"type": "object", "properties": {}}, read_only=read_only)

            async def execute_context(self, r):
                return ActionResult(tool_name=self.spec.name, action_id=r.input.action_id, outcome="ok", result={"status": "ok", "items": []})

        tools_map = {
            "read_skill": _SkillReadTool(),
            "information_card_search": _StubTool("information_card_search"),
            "dynamic_rag_search": _StubTool("dynamic_rag_search"),
            "search_cases": _StubTool("search_cases"),
            "write": _StubTool("write", read_only=False),
            "paper_compile": _StubTool("paper_compile", read_only=False),
        }

        class _AnthropicMaxConvModel:
            def __init__(self):
                self.turn = 0
                self.input_tok = 0

            def context_budget(self):
                return RequestBudget(
                    model_id="claude-sonnet-5-5", purpose="main", raw_tokens=1_048_576,
                    effective_tokens=1_048_576, input_limit=1_048_576, output_reserved=65_536,
                    safety_tokens=52_429, hard=930_611, target=681_574, warning=734_003,
                    low=629_145, counting_method="utf8_upper_bound_estimate",
                )

            def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                return RequestEstimate(tokens=4000, method="utf8_upper_bound_estimate")

            def supports_images(self) -> bool:
                return False

            def allocate_tool_context(self, used_tokens, call_count, image_count=0):
                return {"tokens": 8000, "chars": 8000}

            def last_input_tokens(self, run_id: str) -> int:
                return self.input_tok

            async def decide(self, request):
                self.turn += 1
                seen_requests.append(request)
                if self.turn == 1:
                    self.input_tok = 20_000
                    return DecisionProposal(
                        kind="action",
                        action_requests=[ActionRequest(tool_name="read_skill", arguments={"skill_id": "csl-law-paper-generator"}, action_id="sk_1")],
                    )
                if self.turn == 2:
                    self.input_tok = 125_000
                    return DecisionProposal(
                        kind="action",
                        action_requests=[
                            ActionRequest(tool_name="information_card_search", arguments={"q": "1"}, action_id="c1"),
                            ActionRequest(tool_name="information_card_search", arguments={"q": "2"}, action_id="c1b"),
                            ActionRequest(tool_name="dynamic_rag_search", arguments={}, action_id="c2"),
                            ActionRequest(tool_name="search_cases", arguments={}, action_id="c3"),
                        ],
                    )
                if self.turn == 3:
                    return DecisionProposal(
                        kind="action",
                        action_requests=[
                            ActionRequest(tool_name="write", arguments={}, action_id="w1"),
                            ActionRequest(tool_name="paper_compile", arguments={}, action_id="pc1"),
                        ],
                    )
                return DecisionProposal(kind="answer", answer="已完成分段写入与编译", finish_reason="stop")

        class _FakeExecTools:
            def collect_artifacts(self, *args, **kwargs):
                return [{"name": "paper.pdf", "size_bytes": 1000}, {"name": "paper.docx", "size_bytes": 1000}]

        harness = Harness(
            model=_AnthropicMaxConvModel(),
            action=RegisteredAction(tools_map, settings),
            settings=settings,
            tools=[t.spec for t in tools_map.values()],
            events=MemoryEventSink(),
            execution_tools=_FakeExecTools(),
        )
        res = await harness.run(
            RunInput(text="撰稿", mode="work", model_profile_id="relay:claude-sonnet-5-5", thinking_mode="max"),
            run_id="run_ant_conv",
        )
        self.assertEqual(res.status, "succeeded")
        # Turn 1 & Turn 2 cap anthropic_messages work tier at "high"; Turn 3 after convergence proactively steps to "medium"
        self.assertEqual([r.input.thinking_override for r in seen_requests[:3]], ["high", "high", "medium"])
        conv_msg = str(seen_requests[2].input.messages[-1].content)
        self.assertIn("导语与第一章", conv_msg)
        self.assertNotIn("完整 .typ 源稿", conv_msg)

    async def test_12_agent_domain_purity_and_declarative_skill_protocol_policies(self) -> None:
        from backend.domains.agent.action import RegisteredAction
        from backend.domains.agent.helpers import build_delivery_check, should_converge_to_writing
        from backend.domains.agent.kernel import Harness
        from backend.domains.agent.policies.delivery_gate import missing_paper_artifacts
        from backend.domains.agent.prompt_policy import build_system_prompt
        from backend.skills.registry import SkillDescriptor, SkillRegistry

        # 1. Static purity gate: core agent modules contain zero domain skill/file/protocol literals
        agent_root = Path(__file__).resolve().parents[1] / "domains" / "agent"
        target_files = [
            agent_root / "kernel.py",
            agent_root / "helpers.py",
            agent_root / "compactor.py",
            agent_root / "prompt_policy.py",
            agent_root / "tool_runner.py",
            agent_root / "policies" / "loop_guard.py",
            agent_root / "policies" / "delivery_gate.py",
        ]
        forbidden = (
            "csl-law-paper-generator",
            "THREE_CORPUS_TOOLS",
            "paper.typ",
            "ledger.md",
            "paper_compile",
            "anthropic_messages",
            "openai_responses",
            "deepseek_chat_completions",
        )
        leaks: list[str] = []
        for path in target_files:
            text = path.read_text("utf-8")
            for term in forbidden:
                if term in text:
                    leaks.append(f"{path.name}: {term}")
        self.assertEqual(leaks, [], f"Hardcoded domain/protocol leaks remain: {leaks}")

        # 2. Declarative ProtocolPolicy table loaded from settings / defaults.toml
        settings = load_settings().model_copy(deep=True)
        self.assertTrue(hasattr(settings, "protocol_policies"))
        self.assertEqual(settings.protocol_policies["anthropic_messages"].converged_max_thinking_mode, "medium")
        self.assertEqual(settings.protocol_policies["openai_responses"].converge_round, 24)
        self.assertEqual(settings.protocol_policies["openai_responses"].converge_ext_calls, 14)
        self.assertTrue(settings.protocol_policies["openai_responses"].work_prompt_hint)

        # Custom protocol policy drives prompt, convergence threshold, AND converged_max_thinking_mode without touching kernel code
        from backend.config.settings import ProtocolPolicy

        settings.protocol_policies["custom_proto"] = ProtocolPolicy(
            converge_round=24,
            converge_ext_calls=14,
            converged_max_thinking_mode="low",
            work_prompt_hint="自定义协议提示：请单次完成修改。",
        )
        custom_prompt = build_system_prompt(settings, mode="work", tools=[], protocol="custom_proto")
        self.assertIn("自定义协议提示：请单次完成修改。", custom_prompt)
        self.assertFalse(
            should_converge_to_writing(
                mode="work",
                round_index=14,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"information_card_search": 2, "dynamic_rag_search": 2, "search_cases": 2, "web_search": 2},
                protocol="custom_proto",
                settings=settings,
            )
        )

        # 3. Custom synthetic Skill metadata drives preflight protection & required_artifacts generically
        custom_reg = SkillRegistry(
            {
                "custom-audit": SkillDescriptor(
                    name="custom-audit",
                    description="审计技能",
                    path=Path("SKILL.md"),
                    version="1.0",
                    metadata={
                        "requires_work_mode": True,
                        "preflight_tools": ["audit_law", "audit_case"],
                        "required_tools": ["write", "audit_build"],
                        "required_artifacts": [".xlsx"],
                        "convergence_hint": "审计收口：请写入台账并生成 audit.xlsx。",
                    },
                    mode_scope="work",
                )
            }
        )
        custom_avail = {"audit_law", "audit_case", "write", "audit_build"}
        self.assertFalse(
            should_converge_to_writing(
                mode="work",
                round_index=4,
                max_rounds=80,
                active_skills=[{"skill_id": "custom-audit"}],
                tool_counts={"audit_law": 5},
                context_tokens=120_000,
                available_tools=custom_avail,
                registry=custom_reg,
            )
        )
        self.assertTrue(
            should_converge_to_writing(
                mode="work",
                round_index=4,
                max_rounds=80,
                active_skills=[{"skill_id": "custom-audit"}],
                tool_counts={"audit_law": 3, "audit_case": 2},
                context_tokens=120_000,
                available_tools=custom_avail,
                registry=custom_reg,
            )
        )
        self.assertEqual(
            missing_paper_artifacts([{"skill_id": "custom-audit"}], [{"name": "note.txt", "size_bytes": 100}], registry=custom_reg),
            [".xlsx"],
        )
        self.assertEqual(
            build_delivery_check(
                [{"skill_id": "custom-audit"}],
                {"audit_law": 1, "audit_case": 1},
                [{"name": "audit.xlsx", "size_bytes": 500}],
                custom_avail,
                registry=custom_reg,
            ),
            {"paper_pdf_ok": False, "paper_docx_ok": False, "three_corpus_checked": True},
        )

        # 4. Readonly/chat length recovery adapts prompt without mentioning write(..., append=true)
        ro_prompts: list[str] = []

        class _ChatLengthModel:
            def __init__(self):
                self.turn = 0

            def context_budget(self):
                return RequestBudget(
                    model_id="deepseek-v4-pro", purpose="main", raw_tokens=131_072,
                    effective_tokens=131_072, input_limit=131_072, output_reserved=32_768,
                    safety_tokens=6_554, hard=91_750, target=85_196, warning=91_750,
                    low=78_643, counting_method="utf8_upper_bound_estimate",
                )

            def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                return RequestEstimate(tokens=1000, method="utf8_upper_bound_estimate")

            def supports_images(self) -> bool:
                return False

            def allocate_tool_context(self, used_tokens, call_count, image_count=0):
                return {"tokens": 4000, "chars": 4000}

            def last_input_tokens(self, run_id: str) -> int:
                return 0

            async def decide(self, request):
                self.turn += 1
                ro_prompts.append(str(request.input.messages[-1].content))
                if self.turn == 1:
                    return DecisionProposal(kind="answer", answer="", incomplete=True, finish_reason="length")
                return DecisionProposal(kind="answer", answer="精简结论如下。", finish_reason="stop")

        ro_harness = Harness(
            model=_ChatLengthModel(),
            action=RegisteredAction({}, settings),
            settings=settings,
            tools=[],
            events=MemoryEventSink(),
        )
        ro_res = await ro_harness.run(RunInput(text="简要分析", mode="chat", thinking_mode="max"), run_id="run_ro_len")
        self.assertEqual(ro_res.status, "succeeded")
        self.assertNotIn("write(", ro_prompts[-1])
        self.assertNotIn("paper", ro_prompts[-1].lower())
