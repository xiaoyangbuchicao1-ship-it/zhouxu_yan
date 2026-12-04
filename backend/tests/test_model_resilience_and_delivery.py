"""Model timeout/retry budget, paper-search topic fallback, dead-link cleanup (spec 03 C7/C11/C12)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import httpx

from backend.adapters.search.research_cards import InformationCardRetriever
from backend.bootstrap import build_harness
from backend.config.settings import load_settings
from backend.contracts.model_context import RequestBudget, RequestEstimate
from backend.contracts.modules.loop import ActionRequest, ActionResult, DecisionProposal, RunInput, ToolSpec
from backend.contracts.schemas.core import ModuleRequest, PortError
from backend.domains.agent.recovery import recovery_for_state
from backend.domains.workspace.stream import EventHub, sanitize_public_text


class SettingsDefaultsTests(unittest.TestCase):
    def test_timeout_and_retry_defaults(self):
        settings = load_settings()
        self.assertEqual(settings.model.timeout_seconds, 120.0)
        self.assertEqual(settings.runtime.model_retries, 2)
        self.assertGreaterEqual(settings.runtime.model_retry_backoff_seconds, 0)


class _ScriptedModel:
    """Fails with the scripted errors first, one decision per call, in order."""

    def __init__(self, settings, script):
        self.settings, self.script, self.calls = settings, list(script), 0

    def context_budget(self):
        return RequestBudget(
            model_id="test-model", purpose="main", raw_tokens=64000, effective_tokens=64000,
            input_limit=48000, output_reserved=8192, safety_tokens=2048, hard=40000,
            target=28000, warning=32000, low=24000, counting_method="utf8_upper_bound_estimate",
        )

    def estimate_context(self, items, tools, *, run_id=""):
        return RequestEstimate(tokens=500, method="utf8_upper_bound_estimate")

    def allocate_tool_context(self, used_tokens, call_count, image_count=0):
        return {"tokens": 4000, "chars": 12000}

    def supports_images(self):
        return False

    async def decide(self, request):
        self.calls += 1
        step = self.script.pop(0)
        if isinstance(step, PortError):
            raise step
        return step


class _EchoTool:
    def __init__(self):
        self.spec = ToolSpec(
            name="bash", description="run bash", kind="execution", read_only=False,
            reuse_identical_results=False,
            parameters={"type": "object", "properties": {"command": {"type": "string"}}},
        )

    async def execute_context(self, request: ModuleRequest[ActionRequest]) -> ActionResult:
        return ActionResult(tool_name="bash", action_id=request.input.action_id, outcome="ok",
                            result={"status": "ok", "stdout": "x"})


class ModelRetryBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, make_script):
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings()
            settings.runtime.model_retry_backoff_seconds = 0.0
            settings.web.enabled = False
            settings.rag_tool.enabled = False
            settings.cases.enabled = False
            settings.research_cards.enabled = False
            settings.execution.provider = "native"
            settings.execution.workspace_root = str(Path(tmp) / "ws")
            settings.materials.storage_root = str(Path(tmp) / "m")
            settings.materials.cache_root = str(Path(tmp) / "mc")
            model = _ScriptedModel(settings, make_script(settings))
            events = EventHub()
            harness = build_harness(model=model, settings=settings, events=events, streams=events)
            harness.modules["action"].tools["bash"] = _EchoTool()
            result = await harness.run(RunInput(text="检查", mode="work"), session_id="s-retry", run_id="r-retry")
            return model, result

    @staticmethod
    def _unavailable(settings):
        return PortError(settings.error("model_unavailable", retryable=True))

    @staticmethod
    def _tool_call():
        return DecisionProposal(kind="action", action_requests=[ActionRequest(tool_name="bash", arguments={"command": "ls"})])

    @staticmethod
    def _answer():
        return DecisionProposal(kind="answer", answer="完成。", complete=True)

    async def test_two_retries_then_success(self):
        model, result = await self._run(lambda s: [self._unavailable(s), self._unavailable(s), self._answer()])
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(model.calls, 3)

    async def test_third_failure_stops_with_model_unavailable(self):
        model, result = await self._run(lambda s: [self._unavailable(s)] * 3)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error.code, "model_unavailable")
        self.assertEqual(model.calls, 3)

    async def test_budget_resets_every_round(self):
        # Round 1 burns both retries, round 2 gets a fresh budget of two.
        script = lambda s: [
            self._unavailable(s), self._unavailable(s), self._tool_call(),
            self._unavailable(s), self._unavailable(s), self._answer(),
        ]
        model, result = await self._run(script)
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(model.calls, 6)

    async def test_rejection_is_not_retried(self):
        model, result = await self._run(lambda s: [PortError(s.error("model_rejected")), self._answer()])
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error.code, "model_rejected")
        self.assertEqual(model.calls, 1)


class FailureMessageTests(unittest.TestCase):
    def test_model_failure_message_names_cause_and_retry(self):
        recovery = recovery_for_state(status="failed", error_code="model_unavailable", retryable=True, execution_state={"has_checkpoint": True})
        self.assertIn("自动重试", recovery.message)
        self.assertIn("继续", recovery.message)
        self.assertTrue(recovery.can_continue)

    def test_other_checkpoint_message_unchanged(self):
        recovery = recovery_for_state(status="failed", error_code="timeout", execution_state={"has_checkpoint": True})
        self.assertEqual(recovery.message, "已保留当前进度，可以继续处理。")


class _FakeEncoder:
    async def encode(self, query):
        return [0.0] * 4


def _hit(card_id):
    return {"_id": card_id, "_score": 1.0, "_source": {"card_id": card_id, "source_title": "论文", "retrieval_text": "x"}}


class TopicFallbackTests(unittest.IsolatedAsyncioTestCase):
    def _retriever(self, bodies):
        retriever = InformationCardRetriever(httpx.AsyncClient(), load_settings(), encoder=_FakeEncoder())
        retriever._validated = True

        async def fake_hits(body):
            bodies.append(body)
            if '"topics"' in json.dumps(body, ensure_ascii=False):
                return [], 0
            return [_hit("c1"), _hit("c2")], 2

        retriever._hits = fake_hits
        return retriever

    async def test_unknown_topics_fall_back_to_unfiltered_search(self):
        bodies = []
        result = await self._retriever(bodies).search("影子船队", limit=8, topics=["影子船队", "港口准入"])
        self.assertEqual([i["card_id"] for i in result["items"]], ["c1", "c2"])
        self.assertEqual(result["filters_relaxed"], ["topics"])
        self.assertIn("topics", result["notice"])
        self.assertEqual(result["total"], 2)

    async def test_matching_topics_keep_filter(self):
        retriever = InformationCardRetriever(httpx.AsyncClient(), load_settings(), encoder=_FakeEncoder())
        retriever._validated = True

        async def fake_hits(body):
            return [_hit("c9")], 1

        retriever._hits = fake_hits
        result = await retriever.search("制裁", limit=8, topics=["经济制裁"])
        self.assertNotIn("filters_relaxed", result)

    async def test_truly_empty_stays_empty(self):
        retriever = InformationCardRetriever(httpx.AsyncClient(), load_settings(), encoder=_FakeEncoder())
        retriever._validated = True

        async def fake_hits(body):
            return [], 0

        retriever._hits = fake_hits
        result = await retriever.search("不存在的主题", limit=8, topics=["x"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["filters_relaxed"], ["topics"])

    def test_tool_description_marks_topics_optional(self):
        self.assertIn("topics", load_settings().research_cards.search_description)


class DeadLinkTests(unittest.TestCase):
    def test_sandbox_links_become_plain_text(self):
        text = "- [下载 PDF 论文](sandbox:/work/paper.pdf)\n- [下载 Word 论文](sandbox:/papers/x/paper.docx)"
        cleaned = sanitize_public_text(text)
        self.assertNotIn("sandbox:", cleaned)
        self.assertNotIn("](", cleaned)
        self.assertIn("下载 PDF 论文", cleaned)
        self.assertIn("下载 Word 论文", cleaned)

    def test_file_scheme_and_normal_links_handled(self):
        cleaned = sanitize_public_text("[本地](file:///tmp/a.pdf) 与 [官网](https://example.com/a)")
        self.assertNotIn("file:", cleaned)
        self.assertIn("本地", cleaned)
        self.assertIn("[官网](https://example.com/a)", cleaned)

    def test_internal_paths_still_scrubbed(self):
        self.assertNotIn("work/paper.pdf", sanitize_public_text("见 work/paper.pdf"))


if __name__ == "__main__":
    unittest.main()
