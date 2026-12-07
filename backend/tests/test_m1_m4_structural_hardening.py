"""TDD gate for specs/06 Requirements M1–M4 structural hardening."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import httpx
from pydantic import SecretStr

from backend.adapters.storage import metrics_proxy as telemetry
from backend.adapters.storage.memory_events import MemoryEventSink
from backend.adapters.storage.run_store import SQLiteRunStore
from backend.config.settings import load_settings
from backend.contracts.model_context import ModelCapabilities, RequestBudget, RequestEstimate
from backend.contracts.modules.loop import (
    ActionRequest,
    ActionResult,
    DecisionProposal,
    LedgerMessage,
    RunInput,
    ToolSpec,
)
from backend.contracts.schemas.core import PortError
from backend.domains.agent.action import RegisteredAction
from backend.domains.agent.compactor import COMPACT_TARGET_TOKENS, ContextCompactor
from backend.domains.agent.kernel import Harness
from backend.domains.agent.ledger import MessageLedger
from backend.domains.agent.policies.loop_guard import LoopGuard
from backend.domains.agent.policies.progress import ProgressProjector
from backend.domains.agent.prompt_policy import build_system_prompt
from backend.domains.agent.run_telemetry import RunTelemetryTracker
from backend.domains.agent.tool_runner import execute_action_batch


class _StaticBudgetModelContext:
    def allocate_tool_context(self, used_tokens: int, count: int, image_count: int = 0) -> dict:
        return {"tokens": 4000, "chars": 4000}

    def supports_images(self) -> bool:
        return False


def _assert_no_orphan_tools(testcase: unittest.TestCase, messages: list[LedgerMessage]) -> None:
    open_calls: set[str] | None = None
    for idx, msg in enumerate(messages):
        if msg.role == "assistant":
            open_calls = {
                str(call.get("id"))
                for call in (msg.tool_calls or [])
                if isinstance(call, dict) and call.get("id")
            }
        elif msg.role == "tool":
            testcase.assertIsNotNone(open_calls, f"Orphan tool message at index {idx}: no prior assistant turn")
            testcase.assertIn(
                str(msg.tool_call_id),
                open_calls,
                f"Orphan tool_call_id={msg.tool_call_id!r} at index {idx} not in preceding assistant turn {open_calls}",
            )
        else:
            open_calls = None


class M1ToM4StructuralHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_m1_readonly_parallel_execution_preserves_order_and_prompt_parity(self) -> None:
        from backend.adapters.llm.protocols import OpenAIResponsesModel
        from backend.contracts.modules.loop import ReasoningInput
        from backend.contracts.schemas.core import ModuleRequest

        settings = load_settings().model_copy(deep=True)
        gpt_hint = settings.protocol_policies["openai_responses"].work_prompt_hint
        self.assertNotIn("单轮仅执行 1 次工具调用", gpt_hint)
        sys_prompt = build_system_prompt(settings, mode="work", tools=[], protocol="openai_responses")
        self.assertNotIn("单轮仅执行 1 次工具调用", sys_prompt)

        s_gpt = settings.model_copy(deep=True)
        s_gpt.model.protocol = "openai_responses"
        s_gpt.model.name = "gpt-6-astra"
        s_gpt.model.endpoint = "https://api.openai.com/v1/responses"
        s_gpt.model.allowed_hosts = ["api.openai.com"]
        s_gpt.model_capabilities["gpt-6-astra"] = ModelCapabilities(
            provider="relay",
            version_or_alias="gpt-6-astra",
            model_id="gpt-6-astra",
            raw_context_tokens=1_050_000,
            max_generation_tokens=128_000,
            generation_includes_thinking=True,
            image_transport="responses_input_image",
            source=["test"],
            notes="",
        )
        tool_spec = ToolSpec(
            name="search_read",
            description="只读检索",
            parameters={"type": "object", "properties": {"q": {"type": "string"}}},
            read_only=True,
        )
        m_gpt = OpenAIResponsesModel(s_gpt, SecretStr("sk-test"), MemoryEventSink())
        payload = m_gpt._payload(
            ModuleRequest(
                run_id="r_m1_p",
                call_id="c_m1_p",
                input=ReasoningInput(
                    run_id="r_m1_p",
                    system_prompt=sys_prompt,
                    messages=[LedgerMessage(role="user", content="检索")],
                    tools=[tool_spec],
                    mode="work",
                ),
            )
        )
        self.assertIs(payload["parallel_tool_calls"], True)

        state = {"active_ro": 0, "peak_ro": 0, "w_saw_active_ro": False, "exec_ids": []}

        class _TimedReadOnlyTool:
            def __init__(self, name: str):
                self.spec = ToolSpec(
                    name=name,
                    description=name,
                    parameters={"type": "object", "properties": {"q": {"type": "string"}}},
                    read_only=True,
                )

            async def execute_context(self, req):
                state["active_ro"] += 1
                state["peak_ro"] = max(state["peak_ro"], state["active_ro"])
                state["exec_ids"].append(req.input.action_id)
                try:
                    await asyncio.sleep(0.12)
                    return ActionResult(
                        tool_name=self.spec.name,
                        action_id=req.input.action_id,
                        outcome="ok",
                        result={"status": "ok", "id": req.input.action_id},
                    )
                finally:
                    state["active_ro"] -= 1

        class _TimedWriteTool:
            spec = ToolSpec(
                name="write_doc",
                description="写文件",
                parameters={"type": "object", "properties": {}},
                read_only=False,
            )

            async def execute_context(self, req):
                if state["active_ro"] > 0:
                    state["w_saw_active_ro"] = True
                state["exec_ids"].append(req.input.action_id)
                await asyncio.sleep(0.05)
                return ActionResult(
                    tool_name="write_doc",
                    action_id=req.input.action_id,
                    outcome="ok",
                    result={"status": "ok", "written": True},
                )

        tools_map = {
            "ro_a": _TimedReadOnlyTool("ro_a"),
            "ro_b": _TimedReadOnlyTool("ro_b"),
            "ro_c": _TimedReadOnlyTool("ro_c"),
            "ro_after": _TimedReadOnlyTool("ro_after"),
            "write_doc": _TimedWriteTool(),
        }
        reqs = [
            ActionRequest(tool_name="ro_a", arguments={"q": "1"}, action_id="a1"),
            ActionRequest(tool_name="ro_b", arguments={"q": "2"}, action_id="a2"),
            ActionRequest(tool_name="ro_c", arguments={"q": "3"}, action_id="a3"),
            ActionRequest(tool_name="write_doc", arguments={}, action_id="aw1"),
            ActionRequest(tool_name="ro_after", arguments={"q": "4"}, action_id="a4"),
        ]
        ledger = MessageLedger()
        retained: list[dict] = []
        t0 = perf_counter()
        await execute_action_batch(
            action_requests=reqs,
            available_tools=[t.spec for t in tools_map.values()],
            registered_specs={k: t.spec for k, t in tools_map.items()},
            mode_allowed_names=set(tools_map),
            exhausted_tools=set(),
            active_skills=[],
            retained_results=retained,
            source_refs=[],
            tool_counts={},
            ledger=ledger,
            loop_guard=LoopGuard(),
            tracker=RunTelemetryTracker(
                run_id="r_m1",
                conversation_id="c_m1",
                account_id="acc_m1",
                mode="work",
                model_profile_id="gpt-6-astra",
                upstream_model_id="gpt-6-astra",
                protocol="openai_responses",
                thinking_mode="high",
                created_at="2026-12-07T00:00:00Z",
                started_at=0.0,
            ),
            projector=ProgressProjector(settings, None, "r_m1"),
            action_module=RegisteredAction(tools_map, settings),
            model_context=_StaticBudgetModelContext(),
            material_catalog=None,
            settings=settings,
            run_id="r_m1",
            mode="work",
            account_id="acc_m1",
            conv_id_or_sess="c_m1",
            display_round=1,
            est_tokens=1000,
            deadline=perf_counter() + 30.0,
            guard=lambda: None,
        )
        elapsed = perf_counter() - t0
        self.assertGreaterEqual(state["peak_ro"], 3, f"Expected concurrent readonly batch >=3, saw {state}")
        self.assertFalse(state["w_saw_active_ro"], "Write tool must not overlap readonly tools")
        self.assertLess(elapsed, 0.42, f"Expected parallel speedup <0.42s, took {elapsed:.3f}s")
        self.assertEqual([r["action_id"] for r in retained], ["a1", "a2", "a3", "aw1", "a4"])
        self.assertEqual([m.tool_call_id for m in ledger.messages if m.role == "tool"], ["a1", "a2", "a3", "aw1", "a4"])

    async def test_m2_anthropic_work_cap_high_and_thinking_override_checkpoint_persistence(self) -> None:
        settings = load_settings().model_copy(deep=True)
        settings.model.protocol = "anthropic_messages"
        settings.model.name = "claude-sonnet-5-5"
        settings.model_capabilities["claude-sonnet-5-5"] = ModelCapabilities(
            provider="relay",
            version_or_alias="claude-sonnet-5-5",
            model_id="claude-sonnet-5-5",
            raw_context_tokens=1_048_576,
            max_generation_tokens=131_072,
            generation_includes_thinking=True,
            image_transport="none",
            source=["test"],
            notes="",
        )
        policy = settings.protocol_policies["anthropic_messages"]
        self.assertEqual(policy.max_work_thinking_mode, "high")
        self.assertEqual(policy.converged_max_thinking_mode, "medium")

        ask_tool = ToolSpec(
            name="request_user_input",
            description="等待用户确认",
            parameters={"type": "object", "properties": {"question": {"type": "string"}}},
            read_only=True,
        )

        class _AskUserTool:
            spec = ask_tool

            async def execute_context(self, req):
                return ActionResult(
                    tool_name="request_user_input",
                    action_id=req.input.action_id,
                    outcome="ok",
                    result={"status": "waiting_user"},
                )

        seen_overrides: list[str | None] = []
        checkpoints: list[dict] = []

        class _StepAndSuspendModel:
            def __init__(self):
                self.turn = 0

            def context_budget(self):
                return RequestBudget(
                    model_id="claude-sonnet-5-5",
                    purpose="main",
                    raw_tokens=1_048_576,
                    effective_tokens=1_048_576,
                    input_limit=1_048_576,
                    output_reserved=65_536,
                    safety_tokens=52_429,
                    hard=930_611,
                    target=681_574,
                    warning=734_003,
                    low=629_145,
                    counting_method="utf8_upper_bound_estimate",
                )

            def estimate_context(self, system_prompt, messages, tools, *, run_id, mode=None, purpose="main"):
                return RequestEstimate(tokens=3000, method="utf8_upper_bound_estimate")

            def supports_images(self) -> bool:
                return False

            def allocate_tool_context(self, used_tokens: int, count: int, image_count: int = 0) -> dict:
                return {"tokens": 4000, "chars": 4000}

            def last_input_tokens(self, run_id: str) -> int:
                return 0

            async def decide(self, request):
                self.turn += 1
                seen_overrides.append(request.input.thinking_override)
                if self.turn == 1:
                    return DecisionProposal(kind="answer", answer="", incomplete=True, finish_reason="length")
                if self.turn == 2:
                    return DecisionProposal(
                        kind="needs_input",
                        missing_inputs=["请确认交付目标"],
                        finish_reason="stop",
                    )
                return DecisionProposal(kind="answer", answer="已按 medium 继续并完成交付。", finish_reason="stop")

        model = _StepAndSuspendModel()

        async def _on_ckpt(state: dict) -> None:
            checkpoints.append(state)

        harness = Harness(
            model=model,
            action=RegisteredAction({"request_user_input": _AskUserTool()}, settings),
            settings=settings,
            tools=[ask_tool],
            events=MemoryEventSink(),
        )
        res1 = await harness.run(
            RunInput(text="撰写文稿", mode="work", model_profile_id="relay:claude-sonnet-5-5", thinking_mode="max"),
            run_id="r_m2_persist",
            checkpoint=_on_ckpt,
        )
        self.assertEqual(res1.status, "waiting_user")
        self.assertEqual(seen_overrides[:2], ["high", "medium"])
        self.assertEqual(res1.execution_state.get("thinking_override"), "medium")
        self.assertTrue(checkpoints and checkpoints[-1].get("thinking_override") == "medium")

        res2 = await harness.run(
            RunInput(
                text="撰写文稿",
                mode="work",
                model_profile_id="relay:claude-sonnet-5-5",
                thinking_mode="max",
                facts={"user_answers": {"q1": "确认继续"}},
            ),
            run_id="r_m2_persist",
            recovery=res1.execution_state,
        )
        self.assertEqual(res2.status, "succeeded")
        self.assertEqual(seen_overrides[2], "medium")

    async def test_m3_compactor_turn_boundary_timeout_fallback_and_telemetry(self) -> None:
        settings = load_settings().model_copy(deep=True)
        settings.context_policy.compaction_seconds = 0.08

        # 1) Tail exceeds COMPACT_TARGET_TOKENS on multi-tool assistant turn: never slice orphan tool_result
        ledger = MessageLedger(
            messages=[
                LedgerMessage(role="user", name="current_user_request", origin_run_id="r_m3_b", content="初始需求"),
                LedgerMessage(
                    role="assistant",
                    origin_run_id="r_m3_b",
                    tool_calls=[
                        {"id": "c1", "type": "function", "function": {"name": "search", "arguments": "{}"}},
                        {"id": "c2", "type": "function", "function": {"name": "search", "arguments": "{}"}},
                        {"id": "c3", "type": "function", "function": {"name": "search", "arguments": "{}"}},
                    ],
                ),
                LedgerMessage(role="tool", tool_call_id="c1", tool_name="search", origin_run_id="r_m3_b", content="A" * 60_000),
                LedgerMessage(role="tool", tool_call_id="c2", tool_name="search", origin_run_id="r_m3_b", content="B" * 60_000),
                LedgerMessage(role="tool", tool_call_id="c3", tool_name="search", origin_run_id="r_m3_b", content="C" * 60_000),
            ]
        )

        class _OkCompactModel:
            async def decide(self, req):
                return DecisionProposal(kind="answer", answer="紧凑交接摘要", finish_reason="stop")

            def last_usage(self, run_id: str):
                return {"input_tokens": 1200, "cached_tokens": 0, "cache_creation_tokens": 0, "output_tokens": 120, "http_status": 200}

        with tempfile.TemporaryDirectory(prefix="zx-m3-telem-") as tmp:
            hot_path = Path(tmp) / "runs.sqlite3"
            # Verify migration upgrades pre-purpose runs.sqlite3 without error
            with closing(sqlite3.connect(hot_path)) as hconn:
                with hconn:
                    hconn.execute(
                        "CREATE TABLE run_schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                    )
                    hconn.execute(
                        "INSERT INTO run_schema_migrations VALUES ('0001_v2_observability_tables', datetime('now'))"
                    )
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
                        "CREATE TABLE tool_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, tool TEXT NOT NULL, source TEXT NOT NULL, outcome TEXT NOT NULL, duration_ms INTEGER NOT NULL, mode TEXT, account_id TEXT, conversation_id TEXT, run_id TEXT, error_code TEXT, round_index INTEGER, action_id TEXT, args_summary TEXT, result_summary TEXT, hit_count INTEGER)"
                    )
                    hconn.execute(
                        "CREATE TABLE model_calls ("
                        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, run_id TEXT NOT NULL, "
                        "conversation_id TEXT, account_id TEXT, round_index INTEGER NOT NULL, attempt_index INTEGER NOT NULL DEFAULT 1, "
                        "model_profile_id TEXT, upstream_model_id TEXT, protocol TEXT, thinking_mode TEXT, mode TEXT, "
                        "status TEXT NOT NULL, http_status INTEGER, error_code TEXT, upstream_error_summary TEXT, "
                        "input_tokens INTEGER, cached_tokens INTEGER, cache_creation_tokens INTEGER, output_tokens INTEGER, "
                        "hit_ratio REAL, ttft_ms REAL, duration_ms INTEGER NOT NULL, prefix_hash TEXT, "
                        "prefix_invalidated INTEGER NOT NULL DEFAULT 0, compaction_triggered INTEGER NOT NULL DEFAULT 0, "
                        "compacted_from_tokens INTEGER, compacted_to_tokens INTEGER, finish_reason TEXT, created_at TEXT NOT NULL)"
                    )
                    hconn.execute(
                        "CREATE TABLE run_telemetry_summary (run_id TEXT PRIMARY KEY, conversation_id TEXT, account_id TEXT, mode TEXT, model_profile_id TEXT, protocol TEXT, thinking_mode TEXT, status TEXT NOT NULL, stop_reason TEXT, error_code TEXT, rounds INTEGER NOT NULL DEFAULT 0, model_call_count INTEGER NOT NULL DEFAULT 0, retry_count INTEGER NOT NULL DEFAULT 0, compaction_count INTEGER NOT NULL DEFAULT 0, prefix_invalidation_count INTEGER NOT NULL DEFAULT 0, total_input_tokens INTEGER, total_cached_tokens INTEGER, total_cache_creation_tokens INTEGER, total_output_tokens INTEGER, avg_cache_hit_ratio REAL, total_tool_calls INTEGER NOT NULL DEFAULT 0, tool_success_count INTEGER NOT NULL DEFAULT 0, wall_ms INTEGER, avg_round_ms INTEGER, avg_ttft_ms REAL, delivery_check_json TEXT, created_at TEXT NOT NULL, completed_at TEXT)"
                    )

            store = SQLiteRunStore(hot_path)
            telemetry.configure(store)
            try:
                with closing(sqlite3.connect(hot_path)) as check_conn:
                    cols = {r[1] for r in check_conn.execute("PRAGMA table_info(model_calls)").fetchall()}
                    self.assertIn("purpose", cols)

                tracker_ok = RunTelemetryTracker(
                    run_id="r_m3_b",
                    conversation_id="c_m3",
                    account_id="a_m3",
                    mode="work",
                    model_profile_id="deepseek-v4-pro",
                    upstream_model_id="deepseek-reasoner",
                    protocol="deepseek_chat_completions",
                    thinking_mode="high",
                    created_at="2026-12-07T00:00:00Z",
                    started_at=0.0,
                )
                comp_ok = ContextCompactor(_OkCompactModel(), settings)
                _before, after = await comp_ok.compact(
                    ledger=ledger,
                    run_id="r_m3_b",
                    system_prompt="SYS",
                    tools=[],
                    active_skills=[],
                    current_tokens=180_000,
                    remaining=20.0,
                    tracker=tracker_ok,
                    round_index=4,
                )
                self.assertLessEqual(after, COMPACT_TARGET_TOKENS)
                _assert_no_orphan_tools(self, ledger.messages)

                trace_ok = store.telemetry.fetch_run_trace("r_m3_b")
                comp_rows_ok = [c for c in trace_ok["model_calls"] if c.get("purpose") == "compaction"]
                self.assertEqual(len(comp_rows_ok), 1)
                self.assertEqual(comp_rows_ok[0]["status"], "ok")
                self.assertTrue(comp_rows_ok[0]["compaction_triggered"])

                # 2) Hanging compaction call hits timeout, falls back deterministically, and writes purpose="compaction" row
                class _HangingCompactModel:
                    async def decide(self, req):
                        await asyncio.sleep(2.0)
                        return DecisionProposal(kind="answer", answer="late", finish_reason="stop")

                hang_ledger = MessageLedger(
                    messages=[
                        LedgerMessage(role="user", name="current_user_request", origin_run_id="r_m3_to", content="需求"),
                        *[
                            LedgerMessage(role="user" if i % 2 == 0 else "assistant", origin_run_id="r_m3_to", content=f"H{i}")
                            for i in range(6)
                        ],
                    ]
                )
                tracker_to = RunTelemetryTracker(
                    run_id="r_m3_to",
                    conversation_id="c_m3",
                    account_id="a_m3",
                    mode="work",
                    model_profile_id="deepseek-v4-pro",
                    upstream_model_id="deepseek-reasoner",
                    protocol="deepseek_chat_completions",
                    thinking_mode="high",
                    created_at="2026-12-07T00:00:00Z",
                    started_at=0.0,
                )
                comp_to = ContextCompactor(_HangingCompactModel(), settings)
                t0 = perf_counter()
                await comp_to.compact(
                    ledger=hang_ledger,
                    run_id="r_m3_to",
                    system_prompt="SYS",
                    tools=[],
                    active_skills=[],
                    current_tokens=170_000,
                    remaining=0.05,
                    tracker=tracker_to,
                    round_index=2,
                )
                self.assertLess(perf_counter() - t0, 0.5)
                self.assertEqual(hang_ledger.messages[0].name, "compaction_summary")
                _assert_no_orphan_tools(self, hang_ledger.messages)
                trace_to = store.telemetry.fetch_run_trace("r_m3_to")
                comp_rows_to = [c for c in trace_to["model_calls"] if c.get("purpose") == "compaction"]
                self.assertEqual(len(comp_rows_to), 1)
                self.assertEqual(comp_rows_to[0]["status"], "failed")
                self.assertEqual(comp_rows_to[0]["error_code"], "timeout")

                # 3) Upstream failure writes sanitized error + http_status to model_calls
                class _FailingCompactModel:
                    async def decide(self, req):
                        raise PortError(
                            settings.error("model_unavailable", retryable=True),
                            {"http_status": 503, "upstream_message": "overloaded"},
                        )

                fail_ledger = MessageLedger(
                    messages=[
                        LedgerMessage(role="user", name="current_user_request", origin_run_id="r_m3_err", content="需求"),
                        *[
                            LedgerMessage(role="user" if i % 2 == 0 else "assistant", origin_run_id="r_m3_err", content=f"E{i}")
                            for i in range(6)
                        ],
                    ]
                )
                tracker_err = RunTelemetryTracker(
                    run_id="r_m3_err",
                    conversation_id="c_m3",
                    account_id="a_m3",
                    mode="work",
                    model_profile_id="deepseek-v4-pro",
                    upstream_model_id="deepseek-reasoner",
                    protocol="deepseek_chat_completions",
                    thinking_mode="high",
                    created_at="2026-12-07T00:00:00Z",
                    started_at=0.0,
                )
                comp_err = ContextCompactor(_FailingCompactModel(), settings)
                await comp_err.compact(
                    ledger=fail_ledger,
                    run_id="r_m3_err",
                    system_prompt="SYS",
                    tools=[],
                    active_skills=[],
                    current_tokens=170_000,
                    remaining=10.0,
                    tracker=tracker_err,
                    round_index=3,
                )
                self.assertEqual(fail_ledger.messages[0].name, "compaction_summary")
                trace_err = store.telemetry.fetch_run_trace("r_m3_err")
                comp_rows_err = [c for c in trace_err["model_calls"] if c.get("purpose") == "compaction"]
                self.assertEqual(len(comp_rows_err), 1)
                self.assertEqual(comp_rows_err[0]["status"], "failed")
                self.assertEqual(comp_rows_err[0]["http_status"], 503)
                self.assertEqual(comp_rows_err[0]["error_code"], "model_unavailable")
                self.assertIn("overloaded", comp_rows_err[0]["upstream_error_summary"] or "")
            finally:
                telemetry.configure(None)
                store.close()

    async def test_m4_kernel_slim_line_limit_and_relay_sse_error_classification(self) -> None:
        from backend.adapters.llm.anthropic import AnthropicMessagesModel
        from backend.adapters.llm.deepseek import DeepSeekModel
        from backend.adapters.llm.protocols import OpenAIResponsesModel
        from backend.contracts.modules.loop import ReasoningInput
        from backend.contracts.schemas.core import ModuleRequest

        kernel_path = Path(__file__).resolve().parents[1] / "domains" / "agent" / "kernel.py"
        line_count = len(kernel_path.read_text("utf-8").splitlines())
        self.assertLessEqual(line_count, 450, f"kernel.py must be <= 450 lines, found {line_count}")

        agent_dir = kernel_path.parent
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
        leaks = []
        for py in agent_dir.rglob("*.py"):
            txt = py.read_text("utf-8")
            for term in forbidden:
                if term in txt:
                    leaks.append(f"{py.relative_to(agent_dir)}: {term}")
        self.assertEqual(leaks, [], f"Domain purity leaks: {leaks}")

        settings = load_settings().model_copy(deep=True)
        # Verify HTTP 200 SSE stream error payloads across all 3 core protocols classify into retryable vs quota
        cases = [
            (
                DeepSeekModel,
                "deepseek_chat_completions",
                "https://api.deepseek.com/chat/completions",
                "api.deepseek.com",
                'data: {"error":{"message":"Upstream server overloaded","type":"server_error","code":"rate_limit_exceeded"}}\n\n',
                "model_unavailable",
                True,
            ),
            (
                DeepSeekModel,
                "deepseek_chat_completions",
                "https://api.deepseek.com/chat/completions",
                "api.deepseek.com",
                'data: {"error":{"message":"余额不足，请充值","code":"insufficient_quota"}}\n\n',
                "model_quota_exhausted",
                False,
            ),
            (
                OpenAIResponsesModel,
                "openai_responses",
                "https://api.openai.com/v1/responses",
                "api.openai.com",
                'data: {"type":"error","error":{"type":"server_error","code":"server_is_overloaded","message":"Relay upstream overloaded"}}\n\n',
                "model_unavailable",
                True,
            ),
            (
                AnthropicMessagesModel,
                "anthropic_messages",
                "https://api.anthropic.com/v1/messages",
                "api.anthropic.com",
                'data: {"type":"error","error":{"type":"overloaded_error","message":"Upstream overloaded"}}\n\n',
                "model_unavailable",
                True,
            ),
            (
                AnthropicMessagesModel,
                "anthropic_messages",
                "https://api.anthropic.com/v1/messages",
                "api.anthropic.com",
                'data: {"type":"error","error":{"type":"invalid_request_error","message":"余额不足 credit balance is too low"}}\n\n',
                "model_quota_exhausted",
                False,
            ),
            (
                AnthropicMessagesModel,
                "anthropic_messages",
                "https://api.anthropic.com/v1/messages",
                "api.anthropic.com",
                'data: {"type":"error","error":{"type":"invalid_request_error","message":"tools[0].input_schema invalid"}}\n\n',
                "model_rejected",
                False,
            ),
            (
                OpenAIResponsesModel,
                "openai_responses",
                "https://api.openai.com/v1/responses",
                "api.openai.com",
                '{"error":{"message":"invalid schema parameter","type":"invalid_request_error"}}',
                "model_rejected",
                False,
            ),
        ]
        for cls, proto, ep, host, body, exp_code, exp_retryable in cases:
            cfg = settings.model_copy(deep=True)
            cfg.model.protocol = proto
            cfg.model.endpoint = ep
            cfg.model.allowed_hosts = [host]
            if proto == "anthropic_messages":
                cfg.model.name = "claude-sonnet-5-5"
                cfg.model.thinking_mode = "high"
                cfg.model_capabilities["claude-sonnet-5-5"] = ModelCapabilities(
                    provider="relay",
                    version_or_alias="claude-sonnet-5-5",
                    model_id="claude-sonnet-5-5",
                    raw_context_tokens=1_048_576,
                    max_generation_tokens=131_072,
                    generation_includes_thinking=True,
                    image_transport="none",
                    source=["test"],
                    notes="",
                )

            def _make_handler(sse_text: str):
                async def _handler(_req: httpx.Request) -> httpx.Response:
                    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_text.encode("utf-8"))

                return _handler

            async with cls(cfg, SecretStr("sk-test"), MemoryEventSink(), transport=httpx.MockTransport(_make_handler(body))) as model:
                req = ModuleRequest(
                    run_id="r_sse",
                    call_id="c_sse",
                    input=ReasoningInput(run_id="r_sse", system_prompt="SYS", messages=[LedgerMessage(role="user", content="hi")], tools=[]),
                )
                with self.assertRaises(PortError) as ctx:
                    await model.decide_stream(req, lambda _d: asyncio.sleep(0))
                self.assertEqual(ctx.exception.error.code, exp_code, f"{proto} body={body}")
                self.assertEqual(ctx.exception.error.retryable, exp_retryable, f"{proto} body={body}")


if __name__ == "__main__":
    unittest.main()
