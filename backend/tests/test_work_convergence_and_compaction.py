"""Regression tests for same-round compaction consistency, inline threshold, and work convergence."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from backend.adapters.storage.memory_events import MemoryEventSink
from backend.config.settings import load_settings
from backend.contracts.model_context import RequestBudget
from backend.contracts.modules.loop import (
    ActionRequest,
    ActionResult,
    DecisionProposal,
    PerceivedContext,
    RunInput,
    ToolSpec,
)
from backend.contracts.modules.memory import MemoryInput, MemoryRecord
from backend.contracts.modules.perception import ContextAssembly, ContextItem
from backend.contracts.schemas.core import ModuleRequest, ModuleResponse
from backend.domains.agent import helpers as agent_helpers
from backend.domains.agent.context_recovery import ContextRecovery
from backend.domains.agent.kernel import Harness
from backend.domains.agent.memory.service import InMemoryMemory
from backend.domains.agent.perception.selection import select_context
from backend.domains.agent.reflection import RuleReflection


class _FakeModelContext:
    def allocate_tool_context(self, used_tokens: int, count: int, index: int) -> dict:
        return {"chars": 24000}

    def supports_images(self) -> bool:
        return False


class _RecordingPerception:
    def __init__(self, first_overflow_ids: list[str]):
        self._first_overflow_ids = first_overflow_ids
        self.calls: list[list[str]] = []
        self.required_snapshots: list[list[str]] = []
        self.task_states: list[object] = []

    async def handle(self, request):
        memory = request.input.memory
        record_ids = [r.record_id for r in memory.records]
        self.calls.append(record_ids)
        self.required_snapshots.append(list(memory.required_item_ids))
        self.task_states.append(memory.task_state)
        items = [
            ContextItem(
                id="current-user",
                type="message",
                source="user",
                role="user",
                body={"goal": request.input.current.text},
            )
        ] + [
            ContextItem(
                id=r.record_id,
                type="message",
                source=r.source,
                role="user",
                body=r.body,
            )
            for r in memory.records
        ]
        needs_compaction = any(rid in record_ids for rid in self._first_overflow_ids)
        return ModuleResponse(
            status="ok",
            output=PerceivedContext(
                run_id=request.run_id,
                items=items,
                needs_compaction=needs_compaction,
                assembly=ContextAssembly(required_item_ids=["current-user"]),
            ),
        )


class _SpyRecovery:
    def __init__(self, covered_ids: list[str]):
        self.covered_ids = covered_ids
        self.calls = 0

    async def summarize(self, perceived, *, run_id: str):
        self.calls += 1
        return "compressed summary", list(self.covered_ids)


class _RecordingReasoning:
    def __init__(self):
        self.seen_tool_names: list[list[str]] = []
        self.round = 0

    async def handle(self, request):
        self.round += 1
        self.seen_tool_names.append([t.name for t in request.input.tools])
        return ModuleResponse(
            status="ok",
            output=DecisionProposal(kind="answer", answer="已完成交付。", complete=True),
        )


class _NoopAction:
    async def handle(self, request):
        return ModuleResponse(
            status="ok",
            output=ActionResult(
                tool_name=request.input.tool_name,
                action_id=request.input.action_id,
                outcome="ok",
                result={"status": "ok"},
            ),
        )


class WorkConvergenceAndCompactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_compaction_filters_covered_records_immediately_in_same_round(self) -> None:
        settings = load_settings().model_copy(deep=True)
        memory = InMemoryMemory()
        mem_req = await memory.handle(
            ModuleRequest(
                run_id="r_prev",
                call_id="c_seed",
                input=MemoryInput(
                    operation="record",
                    session_id="sess-1",
                    task_id="task-1",
                    items=[
                        MemoryRecord(
                            record_id="rec_old_1",
                            session_id="sess-1",
                            run_id="r_prev",
                            task_id="task-1",
                            source="user",
                            kind="interaction",
                            summary="old turn",
                            body={"text": "old"},
                            retention="session",
                        )
                    ],
                ),
            )
        )
        self.assertEqual(mem_req.status, "ok")

        perception = _RecordingPerception(["rec_old_1"])
        recovery = _SpyRecovery(["rec_old_1"])
        reasoning = _RecordingReasoning()
        harness = Harness(
            perception=perception,
            memory=memory,
            reasoning=reasoning,
            action=_NoopAction(),
            reflection=RuleReflection(settings),
            settings=settings,
            tools=[],
            events=MemoryEventSink(),
            model_context=_FakeModelContext(),
            context_recovery=recovery,
        )

        result = await harness.run(
            RunInput(text="继续完成任务", mode="chat"),
            session_id="sess-1",
            task_id="task-1",
            run_id="r_now",
            recovery={
                "schema_version": 2,
                "records": [],
                "task_state": {
                    "task_id": "task-1",
                    "session_id": "sess-1",
                    "goal": "交付论文",
                    "steps": [],
                },
            },
        )
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(recovery.calls, 1)
        self.assertEqual(len(perception.calls), 2)
        self.assertIn("rec_old_1", perception.calls[0])
        self.assertNotIn("rec_old_1", perception.calls[1])
        self.assertNotIn("rec_old_1", perception.required_snapshots[1])
        self.assertIsNotNone(perception.task_states[1])

    async def test_context_recovery_ignores_harness_and_inventory_items(self) -> None:
        settings = load_settings().model_copy(deep=True)
        captured = {}

        class _FakeCatalog:
            def bind_text(self, *args, **kwargs):
                pass

        class _FakeModel:
            async def decide(self, req):
                captured["payload"] = req.input.perceived.items[0].body["records_to_summarize"]
                return DecisionProposal(kind="answer", answer="短摘要", complete=True)

        class _FakeContext:
            def context_budget(self):
                return RequestBudget(
                    model_id="deepseek-flash",
                    purpose="main",
                    raw_tokens=1_000_000,
                    effective_tokens=1_000_000,
                    input_limit=1_000_000,
                    output_reserved=32_768,
                    safety_tokens=50_000,
                    hard=900_000,
                    target=250_000,
                    warning=700_000,
                    low=600_000,
                    counting_method="utf8_upper_bound_estimate",
                )

            def estimate_context(self, items, tools, *, run_id: str):
                return SimpleNamespace(tokens=len(json.dumps([i.model_dump(mode="json") for i in items])))

        rec = ContextRecovery(_FakeModel(), _FakeContext(), settings, _FakeCatalog())
        perceived = PerceivedContext(
            run_id="run-1",
            items=[
                ContextItem(id="current-user", type="message", source="user", role="user", body={"goal": "hi"}),
                ContextItem(id="context-inventory", type="message", source="perception", role="user", body={"meta": 1}),
                ContextItem(id="active-skill-state", type="message", source="harness", role="user", body={"skills": []}),
                ContextItem(id="hist-1", type="message", source="user", role="user", body={"text": "可摘要正文"}),
            ],
            assembly=ContextAssembly(required_item_ids=["current-user"]),
        )
        summary, covered = await rec.summarize(perceived, run_id="run-1")
        self.assertEqual(summary, "短摘要")
        self.assertEqual(covered, ["hist-1"])
        self.assertEqual([i["id"] for i in captured["payload"]], ["hist-1"])

    def test_select_context_keeps_workspace_read_within_target_inline(self) -> None:
        settings = load_settings().model_copy(deep=True)
        budget = RequestBudget(
            model_id="deepseek-flash",
            purpose="main",
            raw_tokens=1_000_000,
            effective_tokens=1_000_000,
            input_limit=1_000_000,
            output_reserved=32_768,
            safety_tokens=50_000,
            hard=900_000,
            target=250_000,
            warning=700_000,
            low=600_000,
            counting_method="utf8_upper_bound_estimate",
        )
        ws_read = ContextItem(
            id="rec_ws_read",
            type="tool_result",
            source="action",
            role="tool",
            body={
                "tool_name": "read",
                "action_id": "a1",
                "outcome": "ok",
                "resource_id": "result:a1",
                "result": {"content": "X" * 50_000},
            },
        )
        huge_other = ContextItem(
            id="rec_other",
            type="tool_result",
            source="action",
            role="tool",
            body={
                "tool_name": "read_case",
                "action_id": "a2",
                "outcome": "ok",
                "resource_id": "result:a2",
                "result": {"content": "Y" * 680_000},
            },
        )

        def measure(chosen):
            total = sum(len(json.dumps(i.model_dump(mode="json"))) for i in chosen)
            return SimpleNamespace(tokens=total)

        result = select_context([ws_read, huge_other], budget, measure, {"rec_ws_read"}, settings.context_policy)
        ws_after = next(i for i in result.items if i.id == "rec_ws_read")
        self.assertNotIn("body_in_resource", ws_after.body["result"])

    def test_work_mode_max_rounds_and_convergence_gate(self) -> None:
        settings = load_settings()
        self.assertEqual(settings.runtime.work_max_rounds, 80)

        should_converge = getattr(agent_helpers, "should_converge_to_writing", None)
        self.assertIsNotNone(should_converge)
        external_tools = getattr(agent_helpers, "EXTERNAL_RESEARCH_TOOLS", set())
        self.assertIn("web_search", external_tools)
        self.assertNotIn("write", external_tools)
        self.assertNotIn("paper_compile", external_tools)
        self.assertNotIn("read", external_tools)

        # chat mode never converges into work delivery gate
        self.assertFalse(
            should_converge(
                mode="chat",
                round_index=30,
                max_rounds=50,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={},
            )
        )
        # work + csl-law-paper-generator converges at round >= 14, ext_calls >= 20, or context_tokens >= 110_000 with zero write
        self.assertFalse(
            should_converge(
                mode="work",
                round_index=13,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"dynamic_rag_search": 5},
                context_tokens=80_000,
            )
        )
        self.assertTrue(
            should_converge(
                mode="work",
                round_index=14,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={},
            )
        )
        self.assertTrue(
            should_converge(
                mode="work",
                round_index=6,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"dynamic_rag_search": 10, "search_cases": 6, "web_search": 4},
            )
        )
        # Only 2 early capability-card calls must NOT trigger context-token convergence before real retrieval runs
        self.assertFalse(
            should_converge(
                mode="work",
                round_index=5,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"capability_card_select": 1, "capability_card_read": 1},
                context_tokens=115_000,
            )
        )
        self.assertTrue(
            should_converge(
                mode="work",
                round_index=5,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"dynamic_rag_search": 2, "search_cases": 1, "web_search": 1},
                context_tokens=112_000,
            )
        )
        # Real API input_tokens must take precedence over pessimistic UTF-8 byte estimate
        resolve_ctx = getattr(agent_helpers, "resolve_convergence_context_tokens", None)
        self.assertIsNotNone(resolve_ctx)
        self.assertEqual(resolve_ctx(27_215, 148_000), 27_215)
        self.assertEqual(resolve_ctx(0, 150_000), 50_000)
        # If write already happened, stay open until final 15 rounds unless paper_compile done
        self.assertFalse(
            should_converge(
                mode="work",
                round_index=14,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"write": 1, "dynamic_rag_search": 25},
                context_tokens=150_000,
            )
        )
        self.assertTrue(
            should_converge(
                mode="work",
                round_index=65,
                max_rounds=80,
                active_skills=[],
                tool_counts={"write": 2},
            )
        )
        self.assertFalse(
            should_converge(
                mode="work",
                round_index=65,
                max_rounds=80,
                active_skills=[],
                tool_counts={"write": 2, "paper_compile": 1},
            )
        )
