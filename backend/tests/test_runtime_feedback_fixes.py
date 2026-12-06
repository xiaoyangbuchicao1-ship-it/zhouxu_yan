"""Regressions from the 2026-12-04 live feedback: timer, real probe, auth, upstream text, clarification."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from pydantic import SecretStr

from backend.adapters.llm.anthropic import AnthropicMessagesModel
from backend.adapters.llm.directory import effective_auth_style
from backend.adapters.llm.session_probe import probe_model_session, probe_request
from backend.adapters.storage.memory_events import MemoryEventSink
from backend.bootstrap import build_harness
from backend.config.settings import load_settings
from backend.contracts.harness.lifecycle import RunEnvelope
from backend.contracts.model_context import ModelCapabilities, RequestBudget, RequestEstimate
from backend.contracts.modules.loop import DecisionProposal, RunInput
from backend.contracts.schemas.core import PortError
from backend.domains.workspace.run_projection import workbench_run_view
from backend.domains.workspace.stream import EventHub


def anthropic_settings():
    settings = load_settings().model_copy(deep=True)
    settings.model.provider = "relay"
    settings.model.protocol = "anthropic_messages"
    settings.model.name = "probe-test"
    settings.model.endpoint = "https://native.example/v1/messages"
    settings.model.allowed_hosts = ["native.example"]
    settings.model.thinking_mode = "low"
    settings.model.decision_protocol = "explicit"
    settings.model_capabilities["probe-test"] = ModelCapabilities(
        provider="relay", model_id="probe-test", version_or_alias="test",
        raw_context_tokens=200000, max_generation_tokens=32000,
        generation_includes_thinking=True, image_transport="none",
        source=["test"], checked_on="2026-12-04", notes="probe test",
    )
    return settings


def tool_use_response(name="zhouxu_probe_lookup"):
    return {
        "id": "msg-1", "type": "message", "role": "assistant", "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "call-1", "name": name, "input": {"query": "舟序"}}],
        "usage": {"input_tokens": 5, "output_tokens": 5},
    }


def answer_response(settings):
    return {
        "id": "msg-2", "type": "message", "role": "assistant", "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "call-2", "name": settings.model.delivery_tool, "input": {"text": "已收到：舟序"}}],
        "usage": {"input_tokens": 5, "output_tokens": 5},
    }


class RunningTimerTests(unittest.TestCase):
    def test_running_view_includes_current_segment(self):
        run = RunEnvelope(session_id="s", payload={"text": "x"}, status="running", active_elapsed_ms=1000)
        run.segment_started_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        view = workbench_run_view(run)
        self.assertGreaterEqual(view.active_elapsed_ms, 6000)
        self.assertLess(view.active_elapsed_ms, 8000)

    def test_finished_view_keeps_settled_total(self):
        run = RunEnvelope(session_id="s", payload={"text": "x"}, status="succeeded", active_elapsed_ms=4200)
        self.assertEqual(workbench_run_view(run).active_elapsed_ms, 4200)


class AuthFollowsProtocolTests(unittest.TestCase):
    def test_native_protocols_use_native_headers(self):
        self.assertEqual(effective_auth_style("bearer", "google_generative_language"), "x-goog-api-key")
        self.assertEqual(effective_auth_style("bearer", "anthropic_messages"), "x-api-key")
        self.assertEqual(effective_auth_style("bearer", "openai_responses"), "bearer")
        self.assertEqual(effective_auth_style("none", "google_generative_language"), "none")
        self.assertEqual(effective_auth_style("x-api-key", "anthropic_messages"), "x-api-key")


class UpstreamMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejection_carries_upstream_text(self):
        body = {"type": "error", "error": {"type": "invalid_request_error", "message": "thinking block missing"}}
        transport = httpx.MockTransport(lambda _: httpx.Response(400, json=body))
        settings = anthropic_settings()
        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink(), transport=transport) as model:
            result = await probe_model_session(model, settings)
            with self.assertRaises(PortError) as ctx:
                await model.decide_stream(probe_request(settings, []), _ignore)
        self.assertEqual(ctx.exception.error.code, "model_rejected")
        self.assertEqual(ctx.exception.detail["http_status"], 400)
        self.assertIn("thinking block missing", ctx.exception.detail["upstream_message"])
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "stream")
        self.assertIn("thinking block missing", result.upstream_message)


async def _ignore(_text):
    return None


class SessionProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_requires_tool_round_trip(self):
        settings = anthropic_settings()
        replies = [httpx.Response(200, json=tool_use_response()), httpx.Response(200, json=answer_response(settings))]
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return replies.pop(0)

        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink(), transport=httpx.MockTransport(handler)) as model:
            result = await probe_model_session(model, settings)
        self.assertTrue(result.ok, result)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(body.get("stream") for body in seen))
        self.assertTrue(any(b.get("type") == "tool_result" for m in seen[1]["messages"] for b in m["content"]))

    async def test_probe_fails_when_tool_result_rejected(self):
        settings = anthropic_settings()
        replies = [
            httpx.Response(200, json=tool_use_response()),
            httpx.Response(400, json={"error": {"message": "tool_result rejected"}}),
        ]
        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink(), transport=httpx.MockTransport(lambda _: replies.pop(0))) as model:
            result = await probe_model_session(model, settings)
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "tool_result")
        self.assertEqual(result.http_status, 400)
        self.assertIn("tool_result rejected", result.upstream_message)

    async def test_probe_fails_when_model_skips_tool(self):
        settings = anthropic_settings()
        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink(), transport=httpx.MockTransport(lambda _: httpx.Response(200, json=answer_response(settings)))) as model:
            result = await probe_model_session(model, settings)
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "tool_call")
        self.assertEqual(result.error_code, "probe_tool_not_called")


class _AskingModel:
    def __init__(self, asks: int):
        self.asks, self.calls = asks, 0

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
        if self.calls <= self.asks:
            return DecisionProposal(kind="needs_input", missing_inputs=["请提供索引截图"])
        return DecisionProposal(kind="answer", answer="按最可能的案例作答。", complete=True)


class ClarificationRepeatTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, model, facts):
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings()
            settings.web.enabled = False
            settings.rag_tool.enabled = False
            settings.cases.enabled = False
            settings.research_cards.enabled = False
            settings.execution.provider = "native"
            settings.execution.workspace_root = str(Path(tmp) / "ws")
            settings.materials.storage_root = str(Path(tmp) / "m")
            settings.materials.cache_root = str(Path(tmp) / "mc")
            events = EventHub()
            harness = build_harness(model=model, settings=settings, events=events, streams=events)
            return await harness.run(RunInput(text="案例第一份", mode="chat", facts=facts), session_id="s-ask", run_id="r-ask")

    async def test_first_question_still_waits(self):
        model = _AskingModel(asks=1)
        result = await self._run(model, {})
        self.assertEqual(result.status, "waiting_user")
        self.assertEqual(model.calls, 1)

    async def test_repeat_after_answer_is_redirected_once(self):
        model = _AskingModel(asks=1)
        result = await self._run(model, {"user_answers": {"req-1": {"answers": {"q1": "就是索引第一个"}}}})
        self.assertEqual(result.status, "succeeded", result.error)
        self.assertEqual(model.calls, 2)

    async def test_insisting_twice_waits(self):
        model = _AskingModel(asks=5)
        result = await self._run(model, {"user_answers": {"req-1": {"answers": {"q1": "跟船舶货运有关"}}}})
        self.assertEqual(result.status, "waiting_user")
        self.assertEqual(model.calls, 2)


if __name__ == "__main__":
    unittest.main()


class ClaudeThinkingBindingTests(unittest.IsolatedAsyncioTestCase):
    async def _first_round(self, model, settings):
        from backend.adapters.llm.session_probe import probe_request
        return await model.decide_stream(probe_request(settings, []), _ignore)

    def _round_two(self, settings, decision, *, extra_prefix: bool):
        from backend.adapters.llm.session_probe import probe_request
        from backend.contracts.modules.perception import ContextItem, ContextLink
        calls = [a.model_dump() for a in decision.action_requests]
        items = []
        if extra_prefix:
            items.append(ContextItem(id="summary:compacted", type="message", source="memory", kind="memory.summary", role="user", body={"text": "compacted prefix changed"}))
        items += [
            ContextItem(id="calls", type="tool_call", source="reasoning", role="assistant", origin_run_id="probe-run", body={"calls": calls}),
            ContextItem(id="r0", type="tool_result", source="action", role="tool", origin_run_id="probe-run", body={**calls[0], "result": {"text": "ok"}}, links=[ContextLink(relation="responds_to", target_id="calls")]),
        ]
        return probe_request(settings, items)

    async def _payload_after_round_one(self, extra_prefix: bool):
        settings = anthropic_settings()
        reply = {
            "id": "m", "type": "message", "role": "assistant", "stop_reason": "tool_use",
            "content": [
                {"type": "thinking", "thinking": "private", "signature": "sig-1"},
                {"type": "tool_use", "id": "call-1", "name": "zhouxu_probe_lookup", "input": {"query": "舟序"}},
            ],
            "usage": {},
        }
        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink(), transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply))) as model:
            decision = await self._first_round(model, settings)
            return model._payload(self._round_two(settings, decision, extra_prefix=extra_prefix))

    @staticmethod
    def _assistant_block_types(payload):
        return [[b["type"] for b in m["content"]] for m in payload["messages"] if m["role"] == "assistant"]

    async def test_unchanged_prefix_keeps_signed_thinking(self):
        payload = await self._payload_after_round_one(extra_prefix=False)
        self.assertEqual(self._assistant_block_types(payload), [["thinking", "tool_use"]])

    async def test_changed_prefix_drops_thinking_keeps_tool_use(self):
        payload = await self._payload_after_round_one(extra_prefix=True)
        self.assertEqual(self._assistant_block_types(payload), [["tool_use"]])
        self.assertNotIn("zhouxu_prefix", json.dumps(payload))


class ProbeHeadersAndTransportTests(unittest.IsolatedAsyncioTestCase):
    def test_provider_probe_headers_follow_protocol(self):
        from backend.adapters.llm.probe import _build_probe_headers
        gemini = _build_probe_headers("bearer", "k", "google_generative_language")
        self.assertEqual(gemini.get("x-goog-api-key"), "k")
        self.assertNotIn("Authorization", gemini)
        claude = _build_probe_headers("bearer", "k", "anthropic_messages")
        self.assertEqual(claude.get("x-api-key"), "k")
        self.assertEqual(_build_probe_headers("bearer", "k", "openai_responses").get("Authorization"), "Bearer k")

    async def test_transport_failure_keeps_reason(self):
        def boom(request):
            raise httpx.ReadTimeout("timed out", request=request)
        settings = anthropic_settings()
        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink(), transport=httpx.MockTransport(boom)) as model:
            with self.assertRaises(PortError) as ctx:
                await model.decide_stream(probe_request(settings, []), _ignore)
        self.assertEqual(ctx.exception.error.code, "model_unavailable")
        self.assertIn("ReadTimeout", ctx.exception.detail.get("upstream_message", ""))


class ProbeTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_is_bounded(self):
        import asyncio

        class _Hanging:
            closed = []

            async def decide_stream(self, request, on_delta):
                await asyncio.sleep(5)

            def close_run(self, run_id):
                self.closed.append(run_id)

        model = _Hanging()
        result = await probe_model_session(model, anthropic_settings(), timeout_seconds=0.05)
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "probe_timeout")
        self.assertEqual(result.stage, "stream")
        self.assertEqual(len(model.closed), 1)


class ClarificationGuardScopeTests(ClarificationRepeatTests):
    async def test_mode_upgrade_or_steer_answers_do_not_arm_guard(self):
        model = _AskingModel(asks=1)
        facts = {"user_answers": {"req-up": "已确认升级当前会话为工作模式，请继续执行并交付所需文件。", "steer:abc": "补充一句"}}
        result = await self._run(model, facts)
        self.assertEqual(result.status, "waiting_user")
        self.assertEqual(model.calls, 1)

    async def test_last_round_question_still_waits(self):
        model = _AskingModel(asks=5)
        facts = {"user_answers": {"req-1": {"answers": {"q1": "就是索引第一个"}}}}
        result = await self._run_rounds(model, facts, max_rounds=1)
        self.assertEqual(result.status, "waiting_user")

    async def _run_rounds(self, model, facts, *, max_rounds):
        with tempfile.TemporaryDirectory() as tmp:
            settings = load_settings()
            settings.runtime.max_rounds = max_rounds
            settings.web.enabled = False
            settings.rag_tool.enabled = False
            settings.cases.enabled = False
            settings.research_cards.enabled = False
            settings.execution.provider = "native"
            settings.execution.workspace_root = str(Path(tmp) / "ws")
            settings.materials.storage_root = str(Path(tmp) / "m")
            settings.materials.cache_root = str(Path(tmp) / "mc")
            events = EventHub()
            harness = build_harness(model=model, settings=settings, events=events, streams=events)
            return await harness.run(RunInput(text="案例第一份", mode="chat", facts=facts), session_id="s-last", run_id="r-last")


class ProbeRealismTests(unittest.IsolatedAsyncioTestCase):
    async def test_probe_round_two_changes_prefix_like_real_runs(self):
        settings = anthropic_settings()
        first = tool_use_response()
        first["content"].insert(0, {"type": "thinking", "thinking": "p", "signature": "sig"})
        replies, seen = [httpx.Response(200, json=first), httpx.Response(200, json=answer_response(settings))], []

        def handler(request):
            seen.append(json.loads(request.content))
            return replies.pop(0)

        async with AnthropicMessagesModel(settings, SecretStr("k"), MemoryEventSink(), transport=httpx.MockTransport(handler)) as model:
            result = await probe_model_session(model, settings)
        self.assertTrue(result.ok, result)
        assistant = [[b["type"] for b in m["content"]] for m in seen[1]["messages"] if m["role"] == "assistant"]
        self.assertEqual(assistant, [["tool_use"]])

    async def test_incomplete_round_is_a_failure(self):
        class _Truncating:
            def __init__(self):
                self.calls = 0

            async def decide_stream(self, request, on_delta):
                from backend.contracts.modules.loop import ActionRequest
                self.calls += 1
                if self.calls == 1:
                    return DecisionProposal(kind="action", action_requests=[ActionRequest(tool_name="zhouxu_probe_lookup", arguments={"query": "舟序"})])
                return DecisionProposal(kind="answer", answer="已收", incomplete=True, finish_reason="model_invalid_response")

            def close_run(self, run_id):
                pass

        result = await probe_model_session(_Truncating(), anthropic_settings())
        self.assertFalse(result.ok)
        self.assertEqual(result.stage, "tool_result")
        self.assertEqual(result.error_code, "model_invalid_response")

    def test_upstream_text_redacts_keys(self):
        from backend.adapters.llm.deepseek import _upstream_message
        text = _upstream_message('{"error":{"message":"invalid api key sk-abcdef1234567890XYZ, Bearer abcdefghijklmnop12345"}}')
        self.assertNotIn("sk-abcdef1234567890XYZ", text)
        self.assertNotIn("abcdefghijklmnop12345", text)
        self.assertIn("invalid api key", text)


class UncheckedModelTests(unittest.TestCase):
    def test_empty_checked_on_is_valid_everywhere(self):
        from backend.contracts.model_profiles import ModelProfile, ModelRunSnapshot
        profile = ModelProfile(
            profile_id="relay:x", provider="relay", family="claude", label="X", model_id="x",
            protocol="anthropic_messages", source="admin", checked_on=None,
        )
        self.assertIsNone(profile.checked_on)
        snapshot = ModelRunSnapshot(
            profile_id="relay:x", provider="relay", model_id="x", protocol="anthropic_messages",
            thinking_mode="none", capabilities=profile.capabilities, checked_on=None,
        )
        self.assertIsNone(snapshot.checked_on)
        ModelCapabilities(
            provider="relay", model_id="x", version_or_alias="x", generation_includes_thinking=True,
            image_transport="none", source=["admin"], checked_on=None, notes="unchecked",
        )
