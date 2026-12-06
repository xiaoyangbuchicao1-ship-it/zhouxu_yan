"""Full platform prompts must survive every wire format; no upstream calls."""

import json
import unittest
from unittest.mock import patch

import httpx
from pydantic import SecretStr

from backend.adapters.llm.anthropic import AnthropicMessagesModel
from backend.adapters.llm.compaction import COMPACT_PROMPT
from backend.adapters.llm.deepseek import DeepSeekModel
from backend.adapters.llm.gemini import GeminiNativeModel
from backend.adapters.llm.protocols import OpenAIResponsesModel
from backend.adapters.storage.memory_events import MemoryEventSink
from backend.config.settings import load_settings
from backend.contracts.model_context import ModelCapabilities
from backend.contracts.modules.loop import LedgerMessage, ReasoningInput, ToolSpec
from backend.contracts.schemas.core import ModuleRequest
from backend.domains.agent.prompt_policy import build_system_prompt

ANSWER = "请求格式检查完成。"
BUSINESS_TOOL = "lookup_prompt_evidence"
ADAPTERS = {
    "openai_chat_completions": DeepSeekModel,
    "openai_responses": OpenAIResponsesModel,
    "anthropic_messages": AnthropicMessagesModel,
    "google_generative_language": GeminiNativeModel,
}
PATHS = {
    "openai_chat_completions": "/v1/chat/completions",
    "openai_responses": "/v1/responses",
    "anthropic_messages": "/v1/messages",
    "google_generative_language": "/v1beta/models/prompt-test:generateContent",
}


def settings_for(protocol):
    settings = load_settings().model_copy(deep=True)
    settings.model.provider = "relay"
    settings.model.protocol = protocol
    settings.model.name = "prompt-test"
    settings.model.endpoint = "https://prompt-protocol.invalid" + PATHS[protocol]
    settings.model.allowed_hosts = ["prompt-protocol.invalid"]
    settings.model.thinking_mode = "none"
    settings.model_capabilities[settings.model.name] = ModelCapabilities(
        provider="relay",
        model_id=settings.model.name,
        version_or_alias="test-fixture",
        raw_context_tokens=262144,
        max_generation_tokens=65536,
        generation_includes_thinking=True,
        image_transport="none",
        source=["no-network-test-fixture"],
        checked_on="2026-11-22",
        notes="Capacity fixture for full, nonempty platform prompt requests.",
    )
    return settings


def request_for(purpose, system_prompt):
    return ModuleRequest(
        run_id="prompt-wire-run",
        call_id="prompt-wire-call",
        input=ReasoningInput(
            run_id="prompt-wire-run",
            purpose=purpose,
            system_prompt=system_prompt,
            messages=[
                LedgerMessage(role="user", name="current_user_request", content="核对材料中的交单义务，引用已取得的原文。")
            ],
            tools=(
                [ToolSpec(name=BUSINESS_TOOL, description="查询已取得的证据", parameters={"type": "object", "properties": {}}, read_only=True)]
                if purpose == "main"
                else []
            ),
        ),
    )


def response_for(protocol):
    if protocol == "openai_chat_completions":
        return {"choices": [{"message": {"role": "assistant", "content": ANSWER}, "finish_reason": "stop"}]}
    if protocol == "openai_responses":
        return {"status": "completed", "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": ANSWER}]}]}
    if protocol == "anthropic_messages":
        return {"content": [{"type": "text", "text": ANSWER}], "stop_reason": "end_turn"}
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": ANSWER}]}, "finishReason": "STOP"}]}


def system_text(protocol, packet):
    if protocol == "openai_chat_completions":
        return "\n".join(item["content"] for item in packet["messages"] if item["role"] == "system")
    if protocol == "openai_responses":
        return packet["instructions"]
    if protocol == "anthropic_messages":
        return "\n".join(block["text"] for block in packet["system"])
    return "\n".join(part["text"] for part in packet["systemInstruction"]["parts"])


def tool_names(protocol, packet):
    if protocol == "google_generative_language":
        return [tool["name"] for group in packet.get("tools", []) for tool in group["functionDeclarations"]]
    if protocol == "openai_chat_completions":
        return [tool["function"]["name"] for tool in packet.get("tools", [])]
    return [tool["name"] for tool in packet.get("tools", [])]


class FullPromptProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def capture(self, protocol, settings, purpose, sys_prompt):
        captured = []

        def handle(wire):
            self.assertEqual(wire.method, "POST")
            self.assertEqual(wire.url.host, "prompt-protocol.invalid")
            self.assertNotIn("x-zhouxu-purpose", wire.headers)
            captured.append(json.loads(wire.content))
            return httpx.Response(200, json=response_for(protocol))

        async with ADAPTERS[protocol](
            settings, SecretStr("unused-test-key"), MemoryEventSink(), transport=httpx.MockTransport(handle)
        ) as model:
            result = await model.decide(request_for(purpose, sys_prompt))
        self.assertEqual(result.kind, "answer")
        self.assertEqual(result.answer, ANSWER)
        self.assertEqual(len(captured), 1)
        return captured[0]

    async def check_all_protocols(self, purpose="main"):
        texts = []
        for protocol in ADAPTERS:
            with self.subTest(protocol=protocol, purpose=purpose):
                settings = settings_for(protocol)
                tools = (
                    [ToolSpec(name=BUSINESS_TOOL, description="查询已取得的证据", parameters={"type": "object", "properties": {}}, read_only=True)]
                    if purpose == "main"
                    else []
                )
                sys_prompt = build_system_prompt(settings, mode=None if purpose == "compaction" else "chat", tools=tools, purpose=purpose)
                packet = await self.capture(protocol, settings, purpose, sys_prompt)
                actual = system_text(protocol, packet).replace("\r\n", "\n")
                if purpose == "compaction":
                    expected = (COMPACT_PROMPT + "\n" + settings.prompts["compaction"]).strip()
                    self.assertEqual(actual.count(settings.prompts["compaction"].strip()), 1)
                    self.assertEqual(tool_names(protocol, packet), [])
                else:
                    expected = sys_prompt
                    names = tool_names(protocol, packet)
                    if purpose == "main":
                        self.assertEqual(names, [BUSINESS_TOOL, settings.model.clarification_tool])
                    else:
                        self.assertEqual(names, [])
                self.assertEqual(actual, expected.replace("\r\n", "\n"))
                if protocol == "openai_chat_completions":
                    self.assertEqual(sum(message["role"] == "system" for message in packet["messages"]), 1)
                texts.append(actual)
        self.assertEqual(len(texts), len(ADAPTERS))
        self.assertTrue(all(text == texts[0] for text in texts[1:]))

    async def test_main_preserves_complete_prompt_once_in_all_wire_formats(self):
        await self.check_all_protocols("main")

    async def test_compaction_uses_only_its_dedicated_prompt_without_tools(self):
        await self.check_all_protocols("compaction")

    async def test_finalization_keeps_system_prompt_without_tools(self):
        await self.check_all_protocols("finalization")

    async def test_deepseek_decide_stream_emits_visible_deltas(self):
        settings = settings_for("openai_chat_completions")
        sse_body = (
            b'data: {"choices":[{"delta":{"content":"Hello "}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"World"},"finish_reason":"stop"}],"usage":{"total_tokens":12}}\n\n'
            b"data: [DONE]\n\n"
        )
        seen = []

        async def on_delta(chunk: str) -> None:
            seen.append(chunk)

        async with DeepSeekModel(
            settings,
            SecretStr("unused-test-key"),
            MemoryEventSink(),
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})),
        ) as model:
            result = await model.decide_stream(request_for("main", "SYS"), on_delta)
        self.assertEqual(result.kind, "answer")
        self.assertEqual(result.answer, "Hello World")
        self.assertEqual("".join(seen), "Hello World")


if __name__ == "__main__":
    unittest.main()
