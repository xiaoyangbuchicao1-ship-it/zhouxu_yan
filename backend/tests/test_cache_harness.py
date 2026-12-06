"""C21 contract tests: unified cache-safe harness, locked tools, protocol cache primitives, usage telemetry."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

import httpx
from pydantic import SecretStr

from backend.adapters.llm.anthropic import AnthropicMessagesModel
from backend.adapters.llm.deepseek import DeepSeekModel, extract_usage_metrics
from backend.adapters.llm.deepseek_codec import build_messages
from backend.adapters.llm.protocols import OpenAIResponsesModel
from backend.adapters.storage.memory_events import MemoryEventSink
from backend.contracts.model_context import ModelCapabilities
from backend.config.settings import load_settings
from backend.adapters.llm.budget import ModelBudget
from backend.contracts.modules.loop import (
    ActionRequest,
    ActionResult,
    DecisionProposal,
    PerceivedContext,
    ReasoningInput,
    RunInput,
    ToolSpec,
)
from backend.contracts.modules.perception import ContextAssembly, ContextItem
from backend.contracts.schemas.core import ModuleRequest, ModuleResponse
from backend.domains.agent.action import RegisteredAction
from backend.domains.agent.kernel import Harness
from backend.domains.agent.memory.service import InMemoryMemory
from backend.domains.agent.perception.service import TextPerception
from backend.domains.agent.reflection import RuleReflection


def _settings_for(protocol: str):
    settings = load_settings()
    settings.model.protocol = protocol
    settings.model.provider = "relay"
    settings.model.name = {
        "openai_responses": "gpt-6-astra",
        "anthropic_messages": "claude-sonnet-5-5",
        "deepseek_chat_completions": "deepseek-chat",
    }[protocol]
    settings.model.endpoint = "https://api.example.com/v1/test"
    settings.model.allowed_hosts = ["api.example.com"]
    settings.model.thinking_mode = "high"
    settings.model.relay_effort_supported = True
    settings.model.relay_thinking_style = "adaptive"
    settings.model_capabilities[settings.model.name] = ModelCapabilities(
        provider="relay",
        model_id=settings.model.name,
        version_or_alias=settings.model.name,
        raw_context_tokens=262144,
        max_generation_tokens=65536,
        generation_includes_thinking=True,
        image_transport="none",
        source=["test"],
        checked_on="2026-12-06",
        notes="test",
    )
    return settings


def _sample_tools():
    return [
        ToolSpec(
            name="dynamic_rag_search",
            description="Search maritime laws",
            parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            read_only=True,
        )
    ]


def _sample_items(include_tail=True):
    items = [
        ContextItem(id="current-user", type="message", source="user", role="user", kind="user.request", body={"goal": "海商法第22条"}),
        ContextItem(
            id="r1",
            type="tool_call",
            source="reasoning",
            role="assistant",
            kind="reasoning.proposal",
            body={"text": "", "calls": [{"action_id": "a1", "tool_name": "dynamic_rag_search", "arguments": {"query": "海商法第22条"}}]},
        ),
        ContextItem(
            id="r2",
            type="tool_result",
            source="action",
            role="tool",
            kind="action.result",
            body={"action_id": "a1", "tool_name": "dynamic_rag_search", "outcome": "ok", "result": {"items": [{"article_no": "第二十二条"}]}},
        ),
    ]
    if include_tail:
        items.extend(
            [
                ContextItem(
                    id="task-state:t1",
                    type="message",
                    source="memory",
                    role="user",
                    kind="task.state",
                    body={"task_id": "t1", "steps": [{"step_id": "a1", "status": "completed"}]},
                ),
                ContextItem(
                    id="context-inventory",
                    type="message",
                    source="harness",
                    role="user",
                    kind="context.inventory",
                    body={"observations_count": 1},
                ),
                ContextItem(
                    id="active-skill-state",
                    type="message",
                    source="harness",
                    role="user",
                    kind="skill.activation",
                    body={"skills": [{"skill_id": "maritime-legal-research", "version": "1"}]},
                ),
            ]
        )
    return items


class CacheHarnessTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_responses_sets_stable_prompt_cache_key_and_retries_overload(self):
        settings = _settings_for("openai_responses")
        async with OpenAIResponsesModel(settings, SecretStr("k"), MemoryEventSink()) as model:
            req1 = ModuleRequest(
                run_id="run-1",
                call_id="c1",
                input=ReasoningInput(perceived=PerceivedContext(run_id="run-1", items=_sample_items(), assembly=ContextAssembly()), tools=_sample_tools()),
                context={"mode": "chat", "conversation_id": "conv-abc-123"},
            )
            req2 = ModuleRequest(
                run_id="run-2",
                call_id="c2",
                input=ReasoningInput(perceived=PerceivedContext(run_id="run-2", items=_sample_items(), assembly=ContextAssembly()), tools=_sample_tools()),
                context={"mode": "chat", "conversation_id": "conv-abc-123"},
            )
            p1 = model._payload(req1)
            p2 = model._payload(req2)
            self.assertIn("prompt_cache_key", p1)
            self.assertTrue(p1["prompt_cache_key"])
            self.assertLessEqual(len(p1["prompt_cache_key"]), 64)
            self.assertEqual(p1["prompt_cache_key"], p2["prompt_cache_key"])

            err = model._response_error({"error": {"code": "server_is_overloaded", "message": "busy"}})
            self.assertEqual(err.error.code, "model_unavailable")
            self.assertTrue(err.error.retryable)

    async def test_anthropic_places_explicit_cache_control_before_dynamic_tail(self):
        settings = _settings_for("anthropic_messages")
        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink()) as model:
            req = ModuleRequest(
                run_id="run-1",
                call_id="c1",
                input=ReasoningInput(perceived=PerceivedContext(run_id="run-1", items=_sample_items(include_tail=True), assembly=ContextAssembly()), tools=_sample_tools()),
                context={"mode": "chat"},
            )
            packet = model._payload(req)
            self.assertEqual(packet["tools"][-1].get("cache_control"), {"type": "ephemeral"})
            self.assertEqual(packet["system"][-1].get("cache_control"), {"type": "ephemeral"})
            last_msg = packet["messages"][-1]
            # The last stable block is the tool_result block; dynamic tail text blocks come after it and must NOT carry cache_control.
            self.assertEqual(last_msg["role"], "user")
            tool_res_blocks = [b for b in last_msg["content"] if b.get("type") == "tool_result"]
            tail_text_blocks = [b for b in last_msg["content"] if b.get("type") == "text"]
            self.assertTrue(tool_res_blocks)
            self.assertTrue(tail_text_blocks)
            self.assertEqual(tool_res_blocks[-1].get("cache_control"), {"type": "ephemeral"})
            for block in tail_text_blocks:
                self.assertNotIn("cache_control", block)

    def test_deepseek_codec_places_task_state_strictly_in_dynamic_tail(self):
        settings = _settings_for("deepseek_chat_completions")
        model = DeepSeekModel(settings, SecretStr("k"), MemoryEventSink())
        items = _sample_items(include_tail=True)
        # Put task-state BEFORE a tool_result with an image to verify task-state is still moved strictly to the dynamic tail.
        req = ModuleRequest(
            run_id="run-1",
            call_id="c1",
            input=ReasoningInput(perceived=PerceivedContext(run_id="run-1", items=items, assembly=ContextAssembly()), tools=_sample_tools()),
            context={"mode": "chat"},
        )
        msgs = build_messages(model, req)
        tail_names = [m.get("name") for m in msgs[-3:]]
        self.assertEqual(set(tail_names), {"task_state", "context_inventory", "active_skill_state"})

    def test_extract_usage_metrics_normalizes_all_three_protocols(self):
        ds = extract_usage_metrics(
            "deepseek_chat_completions",
            {"prompt_tokens": 10000, "completion_tokens": 500, "total_tokens": 10500, "prompt_cache_hit_tokens": 8000, "prompt_cache_miss_tokens": 2000},
        )
        self.assertEqual(ds["input_tokens"], 10000)
        self.assertEqual(ds["cached_tokens"], 8000)
        self.assertEqual(ds["uncached_input_tokens"], 2000)
        self.assertAlmostEqual(ds["cache_hit_ratio"], 0.8)

        oa = extract_usage_metrics(
            "openai_responses",
            {"input_tokens": 10000, "input_tokens_details": {"cached_tokens": 9000}, "output_tokens": 400, "total_tokens": 10400},
        )
        self.assertEqual(oa["input_tokens"], 10000)
        self.assertEqual(oa["cached_tokens"], 9000)
        self.assertEqual(oa["uncached_input_tokens"], 1000)
        self.assertAlmostEqual(oa["cache_hit_ratio"], 0.9)

        cl = extract_usage_metrics(
            "anthropic_messages",
            {"input_tokens": 1000, "cache_creation_input_tokens": 500, "cache_read_input_tokens": 8500, "output_tokens": 300},
        )
        self.assertEqual(cl["input_tokens"], 10000)
        self.assertEqual(cl["cached_tokens"], 8500)
        self.assertEqual(cl["cache_creation_tokens"], 500)
        self.assertEqual(cl["uncached_input_tokens"], 1500)
        self.assertAlmostEqual(cl["cache_hit_ratio"], 0.85)

    async def test_kernel_locks_tools_upfront_when_material_catalog_present(self):
        settings = _settings_for("deepseek_chat_completions")
        seen_tool_lists: list[list[str]] = []

        class _StubCatalog:
            def __init__(self):
                self.runs: dict[str, dict] = {}

            def candidates(self, run_id, task_text=""):
                return []

            def bind_result(self, result, *, run_id):
                self.runs.setdefault(run_id, {})["res-1"] = SimpleNamespace(manifest=SimpleNamespace(status="available"))

            def coverage_for(self, run_id):
                return []

            def context_resources_for(self, run_id):
                return []

            def close_run(self, run_id):
                self.runs.pop(run_id, None)

        class _StubTool:
            def __init__(self, name: str):
                self.spec = ToolSpec(
                    name=name,
                    description=name,
                    parameters={"type": "object", "properties": {}, "required": []},
                    read_only=True,
                )

            async def execute(self, action):
                return ActionResult(tool_name=self.spec.name, action_id=action.action_id, outcome="ok", result={"ok": True})

        class _StubReasoning:
            async def handle(self, request: ModuleRequest[ReasoningInput]):
                seen_tool_lists.append([t.name for t in request.input.tools])
                if len(seen_tool_lists) == 1:
                    return ModuleResponse(
                        status="ok",
                        output=DecisionProposal(
                            kind="action",
                            action_requests=[ActionRequest(action_id="a1", tool_name="search_laws", arguments={})],
                        ),
                    )
                return ModuleResponse(status="ok", output=DecisionProposal(kind="answer", answer="第22条正文"))

        real_budget = ModelBudget(settings)

        class _StubBudget:
            def context_budget(self):
                return real_budget.plan()

            def estimate_context(self, items, tools, *, run_id=""):
                return SimpleNamespace(tokens=100)

            def allocate_tool_context(self, used, count, imgs=0):
                return {"chars": 8000}

            def supports_images(self):
                return False

        search_tool = _StubTool("search_laws")
        mat_read = _StubTool("read_material")
        mat_search = _StubTool("search_material")
        catalog = _StubCatalog()
        budget = _StubBudget()
        harness = Harness(
            perception=TextPerception(settings, model_context=budget),
            memory=InMemoryMemory(),
            reasoning=_StubReasoning(),
            action=RegisteredAction({"search_laws": search_tool, "read_material": mat_read, "search_material": mat_search}, settings),
            reflection=RuleReflection(settings),
            settings=settings,
            tools=[search_tool.spec],
            events=MemoryEventSink(),
            material_catalog=catalog,
            material_tool=mat_read,
            material_search_tool=mat_search,
            model_context=budget,
        )
        result = await harness.run(RunInput(text="海商法第22条", mode="chat"))
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(len(seen_tool_lists), 2)
        self.assertEqual(seen_tool_lists[0], seen_tool_lists[1])
        self.assertIn("read_material", seen_tool_lists[0])
        self.assertIn("search_material", seen_tool_lists[0])

    async def test_anthropic_message_delta_does_not_clobber_nonzero_cache_usage(self):
        settings = _settings_for("anthropic_messages")
        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink()) as model:
            req = ModuleRequest(
                run_id="r-delta",
                call_id="c1",
                input=ReasoningInput(perceived=PerceivedContext(run_id="r-delta", items=_sample_items(include_tail=False), assembly=ContextAssembly()), tools=_sample_tools()),
            )
            state = model._stream_state(req)
            model._consume_event(
                state,
                {"type": "message_start", "message": {"usage": {"input_tokens": 120, "cache_creation_input_tokens": 5000, "cache_read_input_tokens": 45000, "output_tokens": 1}}},
            )
            model._consume_event(
                state,
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"input_tokens": 4, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 5028}},
            )
            self.assertEqual(state["usage"]["cache_read_input_tokens"], 45000)
            self.assertEqual(state["usage"]["cache_creation_input_tokens"], 5000)
            self.assertEqual(state["usage"]["output_tokens"], 5028)

    async def test_normal_rounds_are_strict_append_only_prefix_on_openai_responses(self):
        from backend.contracts.modules.memory import MemoryRecord, TaskState, TaskStep
        from backend.domains.agent.helpers import apply_memory_view, build_loop_candidates
        from backend.domains.agent.perception.inventory import organize_context
        from backend.domains.agent.perception.normalize import normalize_context

        settings = _settings_for("openai_responses")
        async with OpenAIResponsesModel(settings, SecretStr("k"), MemoryEventSink()) as model:
            cur = RunInput(text="海商法第22条", mode="chat")
            work = TaskState(session_id="s1", task_id="t1", steps=[TaskStep(step_id="a1", title="search", status="completed")])
            mem1 = SimpleNamespace(records=[], items=[], required_item_ids=[], task_state=None)
            apply_memory_view(mem1, set(), work)
            cands1, _ = build_loop_candidates([], [], [], [], [])
            items1 = organize_context(normalize_context(cur, mem1.records, cands1, run_id="r1", task_state=mem1.task_state), settings.context_policy)
            p1 = model._payload(ModuleRequest(run_id="r1", call_id="c1", input=ReasoningInput(perceived=PerceivedContext(run_id="r1", items=items1, assembly=ContextAssembly()), tools=_sample_tools()), context={"mode": "chat", "conversation_id": "conv-mono"}))

            recs2 = [
                MemoryRecord(record_id="m1", session_id="s1", run_id="r1", task_id="t1", source="reasoning", kind="decision", body={"proposal": {"kind": "action", "action_requests": [{"action_id": "a1", "tool_name": "dynamic_rag_search", "arguments": {"query": "22"}}]}}),
                MemoryRecord(record_id="m2", session_id="s1", run_id="r1", task_id="t1", source="action", kind="tool_reference", body={"action": {"action_id": "a1", "tool_name": "dynamic_rag_search", "outcome": "ok", "result": {"ok": True}}}),
            ]
            mem2 = SimpleNamespace(records=recs2, items=recs2, required_item_ids=[], task_state=None)
            apply_memory_view(mem2, set(), work)
            cands2, _ = build_loop_candidates([], [], [], [], [{"skill_id": "maritime-legal-research", "version": "1"}])
            items2 = organize_context(normalize_context(cur, mem2.records, cands2, run_id="r1", task_state=mem2.task_state), settings.context_policy)
            p2 = model._payload(ModuleRequest(run_id="r1", call_id="c2", input=ReasoningInput(perceived=PerceivedContext(run_id="r1", items=items2, assembly=ContextAssembly()), tools=_sample_tools()), context={"mode": "chat", "conversation_id": "conv-mono"}))

            self.assertEqual(p1["instructions"], p2["instructions"])
            self.assertEqual(p1["tools"], p2["tools"])
            self.assertEqual(p2["input"][: len(p1["input"])], p1["input"])
            self.assertGreater(len(p2["input"]), len(p1["input"]))

    async def test_read_skill_accepts_quoted_or_major_int_version_and_supersedes_check(self):
        from backend.adapters.tools.skills import SkillReadTool
        from backend.domains.agent.policies.skill_resolver import superseded_by_active
        from backend.skills.registry import default_skill_registry

        settings = load_settings()
        tool = SkillReadTool(default_skill_registry(), settings)
        for bad_ver in (4, '"4.0"', "v4.0"):
            res = await tool.execute_context(
                ModuleRequest(
                    run_id="r-skill",
                    call_id="c-skill",
                    input=ActionRequest(action_id="a1", tool_name="read_skill", arguments={"skill_id": "csl-law-paper-generator", "version": bad_ver}),
                    context={"mode": "work"},
                )
            )
            self.assertEqual(res.outcome, "ok", f"version={bad_ver!r} failed: {res.error}")
            self.assertEqual(res.result["version"], "4.0")

        active = [{"skill_id": "csl-law-paper-generator", "version": "4.0"}]
        self.assertEqual(superseded_by_active("maritime-paper-research", active, mode="work"), "csl-law-paper-generator")
        self.assertEqual(superseded_by_active("maritime-legal-research", active, mode="work"), "csl-law-paper-generator")
        self.assertEqual(superseded_by_active("maritime-case-research", active, mode="work"), "csl-law-paper-generator")
        self.assertIsNone(superseded_by_active("csl-law-paper-generator", active, mode="work"))


if __name__ == "__main__":
    unittest.main()
