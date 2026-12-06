"""Routing regressions: the chosen Run model must be the adapter actually used."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import SecretStr

from backend.bootstrap import build_harness
from backend.config.settings import load_settings
from backend.contracts.model_context import RequestBudget, RequestEstimate
from backend.contracts.modules.loop import DecisionProposal, RunInput
from backend.contracts.schemas.core import Error, PortError
from backend.adapters.llm.router import RoutedModel
from backend.adapters.storage.memory_events import MemoryEventSink
from backend.domains.agent.control import StopRequested


class _Adapter:
    def __init__(self, settings, *_):
        self.name = settings.model.name
        self.calls = []
        self.closed = []
        self.pause_once = False

    def context_budget(self):
        return RequestBudget(
            model_id=self.name, purpose="main", raw_tokens=64000,
            effective_tokens=64000, input_limit=48000, output_reserved=8192,
            safety_tokens=2048, hard=40000, target=28000, warning=32000,
            low=24000, counting_method="utf8_upper_bound_estimate",
        )

    def estimate_context(self, system_prompt, messages, tools, **kwargs):
        return RequestEstimate(tokens=1200, method="utf8_upper_bound_estimate")

    def supports_images(self):
        return self.name == "relay-test"

    def allocate_tool_context(self, *args):
        return {"tokens": 4000 if self.name == "relay-test" else 2000, "chars": 12000}

    async def decide(self, request):
        self.calls.append(request.run_id)
        if self.pause_once:
            self.pause_once = False
            raise StopRequested
        return DecisionProposal(kind="answer", answer="你好，已完成本次问候。")

    async def decide_stream(self, request, on_delta):
        decision = await self.decide(request)
        await on_delta(decision.answer)
        return decision

    def export_run_state(self, run_id):
        return {"model": self.name}

    def restore_run_state(self, run_id, value):
        if not value:
            return
        if value.get("model") != self.name:
            raise PortError(Error(code="context_configuration", message="模型不匹配"))

    def close_run(self, run_id):
        self.closed.append(run_id)


class ModelRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = load_settings().model_copy(deep=True)
        self.settings.model.name = "deepseek-flash"
        self.settings.model.thinking_mode = "none"
        self.settings.web.enabled = False
        self.settings.materials.cache_root = str(Path(self.tmp.name) / "materials")
        self.events = MemoryEventSink()
        with patch("backend.adapters.llm.router.DeepSeekModel", _Adapter), patch(
            "backend.adapters.llm.router.load_key", return_value=SecretStr("test")
        ), patch("backend.adapters.llm.router.ModelRegistry"):
            self.router = RoutedModel(self.settings, self.events)
        self.deepseek = _Adapter(self.settings)
        self.router._adapters["deepseek-flash"] = self.deepseek
        relay_settings = self.settings.model_copy(deep=True)
        relay_settings.model.name = "relay-test"
        self.relay = _Adapter(relay_settings)
        self.router._adapters["relay:relay-test"] = self.relay
        self.router.registry = SimpleNamespace(get=lambda profile: SimpleNamespace(
            provider="relay" if profile.startswith("relay:") else "deepseek",
            configured=True, available=True,
        ))
        self.harness = build_harness(model=self.router, settings=self.settings, events=self.events)

    async def test_parallel_runs_keep_their_own_budget_and_capabilities(self):
        ready = asyncio.Barrier(2)
        observations = {}

        async def inspect(run_id, profile):
            self.router.bind_run(run_id, profile)
            await ready.wait()
            await asyncio.sleep(0)
            observations[run_id] = (
                self.router.context_budget().model_id,
                self.router.supports_images(),
                self.router.allocate_tool_context(0, 1)["tokens"],
            )
            self.router.close_run(run_id)

        await asyncio.gather(inspect("a", "relay:relay-test"), inspect("b", "deepseek-flash"))
        self.assertEqual(observations["a"], ("relay-test", True, 4000))
        self.assertEqual(observations["b"], ("deepseek-flash", False, 2000))
        self.assertEqual(self.router._run_profiles, {})

    async def test_ordinary_harness_uses_and_cleans_the_same_route_contract(self):
        result = await self.harness.run(
            RunInput(text="你好", model_profile_id="relay:relay-test"), run_id="ordinary-run"
        )
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(self.relay.calls, ["ordinary-run"])
        self.assertEqual(self.relay.closed, ["ordinary-run"])
        self.assertEqual(self.router._run_profiles, {})
        with self.assertRaises(PortError) as caught:
            self.router.context_budget()
        self.assertEqual(caught.exception.error.code, "model_run_unbound")

    async def test_unbound_and_conflicting_checkpoint_cannot_change_selected_model(self):
        with self.assertRaises(PortError) as caught:
            self.router._adapter_for("missing")
        self.assertEqual(caught.exception.error.code, "model_run_unbound")
        self.router.bind_run("run", "deepseek-flash")
        with self.assertRaises(PortError):
            self.router.bind_run("run", "relay:relay-test")
        with self.assertRaises(PortError):
            self.router.restore_run_state("run", {"provider": "relay", "model": "relay-test"})
        self.assertEqual(self.router.context_budget().model_id, "deepseek-flash")
        self.router.close_run("run")

    async def test_chat_available_relay_executes_work_without_verification_gate(self):
        result = await self.harness.run(
            RunInput(text="你好", mode="work", model_profile_id="relay:relay-test"),
            run_id="work-run",
        )
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(self.relay.calls, ["work-run"])


if __name__ == "__main__":
    unittest.main()
