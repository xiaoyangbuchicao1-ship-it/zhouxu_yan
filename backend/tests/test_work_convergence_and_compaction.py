"""Regression tests for v2 explicit ContextCompactor and work convergence gate."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from backend.adapters.storage.memory_events import MemoryEventSink
from backend.config.settings import load_settings
from backend.contracts.model_context import RequestBudget
from backend.contracts.modules.loop import (
    ActionRequest,
    ActionResult,
    DecisionProposal,
    LedgerMessage,
    RunInput,
    ToolSpec,
)
from backend.contracts.schemas.core import ModuleResponse
from backend.domains.agent import helpers as agent_helpers
from backend.domains.agent.compactor import ContextCompactor, SOFT_COMPACT_TRIGGER_TOKENS
from backend.domains.agent.kernel import Harness
from backend.domains.agent.ledger import MessageLedger


class WorkConvergenceAndCompactionTests(unittest.IsolatedAsyncioTestCase):
    async def test_soft_cap_compaction_reduces_ledger_and_tracks_compaction_count(self) -> None:
        settings = load_settings().model_copy(deep=True)
        seen_msg_counts: list[int] = []

        class _FakeModel:
            def __init__(self):
                self.est_calls = 0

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

            def estimate_context(self, system_prompt, messages, tools, **kwargs):
                self.est_calls += 1
                # Round 1 returns 600K UTF-8 bytes (~200K tokens after //3 fallback) -> triggers 165K soft cap
                return SimpleNamespace(tokens=600_000 if len(messages) > 2 else 20_000)

            def allocate_tool_context(self, used_tokens: int, count: int, index: int = 0) -> dict:
                return {"chars": 24000}

            def supports_images(self) -> bool:
                return False

            async def decide(self, req):
                if req.input.purpose == "compaction":
                    return DecisionProposal(kind="answer", answer="高保真交接摘要：已完成关键材料与检索。", complete=True)
                seen_msg_counts.append(len(req.input.messages))
                return DecisionProposal(kind="answer", answer="已完成交付。", complete=True)

        class _NoopAction:
            async def handle(self, req):
                return ModuleResponse(
                    status="ok",
                    output=ActionResult(tool_name=req.input.tool_name, action_id=req.input.action_id, outcome="ok", result={"status": "ok"}),
                )

        prior_history = [
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"历史轮次 {i}：" + ("法律条文证据 " * 80)}
            for i in range(10)
        ]
        harness = Harness(
            model=_FakeModel(),
            action=_NoopAction(),
            settings=settings,
            tools=[ToolSpec(name="search", description="search", parameters={"type": "object", "properties": {}}, read_only=True)],
            events=MemoryEventSink(),
        )
        result = await harness.run(RunInput(text="继续完成任务", mode="chat"), history=prior_history, run_id="r-compact")
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(result.execution_state["context_compaction_count"], 1)
        # Compactor shrunk history + kept tail to 1 summary + 4 tail messages (plus the final assistant message)
        self.assertLessEqual(seen_msg_counts[0], 6)

    async def test_compactor_preserves_summary_plus_recent_tail_verbatim(self) -> None:
        settings = load_settings().model_copy(deep=True)
        captured_prompts = []

        class _SummaryModel:
            async def decide(self, req):
                captured_prompts.append(req.input.messages[0].content)
                return DecisionProposal(kind="answer", answer="已总结第1-6条消息的精确法条与数据。", complete=True)

        ledger = MessageLedger(
            messages=[
                LedgerMessage(role="user" if i % 2 == 0 else "assistant", content=f"消息{i}: " + ("证据" * 20))
                for i in range(8)
            ]
        )
        compactor = ContextCompactor(_SummaryModel(), settings)
        before_tokens, after_tokens = await compactor.compact(
            ledger=ledger,
            run_id="r-c",
            system_prompt="SYS",
            tools=[],
            active_skills=[],
            current_tokens=SOFT_COMPACT_TRIGGER_TOKENS,
        )
        self.assertEqual(before_tokens, SOFT_COMPACT_TRIGGER_TOKENS)
        self.assertLess(after_tokens, before_tokens)
        self.assertEqual(ledger.compacted_count, 1)
        self.assertEqual(ledger.messages[0].name, "compaction_summary")
        self.assertIn("已总结第1-6条消息", ledger.messages[0].content)
        self.assertEqual([m.content[:4] for m in ledger.messages[1:]], ["消息5:", "消息6:", "消息7:"])
        self.assertTrue(captured_prompts)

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

        self.assertFalse(
            should_converge(
                mode="chat",
                round_index=30,
                max_rounds=50,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={},
            )
        )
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
        resolve_ctx = getattr(agent_helpers, "resolve_convergence_context_tokens", None)
        self.assertIsNotNone(resolve_ctx)
        self.assertEqual(resolve_ctx(27_215, 148_000), 27_215)
        self.assertEqual(resolve_ctx(0, 150_000), 50_000)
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
        # openai_responses serial-tool protocol allows deeper research before convergence, leaving other protocols untouched
        self.assertFalse(
            should_converge(
                mode="work",
                round_index=14,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"dynamic_rag_search": 7},
                protocol="openai_responses",
            )
        )
        self.assertTrue(
            should_converge(
                mode="work",
                round_index=18,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={"dynamic_rag_search": 10, "search_cases": 4},
                protocol="openai_responses",
            )
        )
        self.assertTrue(
            should_converge(
                mode="work",
                round_index=24,
                max_rounds=80,
                active_skills=[{"skill_id": "csl-law-paper-generator"}],
                tool_counts={},
                protocol="openai_responses",
            )
        )
        for other_proto in (None, "anthropic_messages", "deepseek_chat_completions"):
            self.assertTrue(
                should_converge(
                    mode="work",
                    round_index=14,
                    max_rounds=80,
                    active_skills=[{"skill_id": "csl-law-paper-generator"}],
                    tool_counts={},
                    protocol=other_proto,
                )
            )


if __name__ == "__main__":
    unittest.main()
