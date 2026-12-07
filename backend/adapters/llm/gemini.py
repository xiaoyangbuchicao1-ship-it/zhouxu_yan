"""Gemini GenerateContent protocol with signed parts and SSE streaming."""

from __future__ import annotations

import json
from copy import deepcopy

from backend.adapters.llm.codec_openai_chat import infer_run_mode
from backend.adapters.llm.deepseek import stream_error_port_error
from backend.adapters.llm.protocols import NativeProtocolModel


class GeminiNativeModel(NativeProtocolModel):
    def __init__(self, settings, key, events, *, transport=None):
        super().__init__(settings, key, events, transport=transport)
        del self.client.headers["Authorization"]
        self.client.headers["x-goog-api-key"] = key.get_secret_value()

    def _request_endpoint(self, stream=False):
        endpoint = self.settings.model.endpoint
        if not stream:
            return endpoint
        if not endpoint.endswith(":generateContent"):
            raise ValueError("gemini_endpoint_invalid")
        return endpoint.removesuffix(":generateContent") + ":streamGenerateContent?alt=sse"

    def _stream_payload(self, request):
        return self._payload(request)

    @staticmethod
    def _content_parts(content):
        if isinstance(content, str):
            return [{"text": content}] if content else []
        result = []
        for part in content or []:
            if part["type"] == "text":
                result.append({"text": part["text"]})
            elif part["type"] == "image_url":
                header, data = part["image_url"]["url"].split(",", 1)
                if not header.startswith("data:") or not header.endswith(";base64"):
                    raise ValueError("gemini_image_encoding_invalid")
                result.append({"inlineData": {"mimeType": header[5:-7], "data": data}})
            else:
                raise ValueError("gemini_content_unsupported")
        return result

    def _gemini_contents(self, request):
        sys_text = (request.input.system_prompt or "").strip() or self.settings.prompts.get("system", "")
        system = self._content_parts(sys_text) if sys_text else []
        contents, call_targets = [], {}
        for message in self._messages(request):
            role = message["role"]
            if role == "system":
                continue
            if role == "tool":
                target = call_targets[message["tool_call_id"]]
                response = {"name": target["name"], "response": {"result": message["content"]}}
                if "id" in target:
                    response["id"] = target["id"]
                parts = [{"functionResponse": response}]
                role = "user"
            else:
                frame = self._frame_for(request, message) if role == "assistant" else None
                calls = message.get("tool_calls", [])
                if frame is not None:
                    parts = deepcopy(frame)
                    native_calls = [part["functionCall"] for part in parts if "functionCall" in part]
                    if len(native_calls) != len(calls):
                        raise ValueError("gemini_tool_frame_mismatch")
                    for call, native_call in zip(calls, native_calls):
                        call_targets[call["id"]] = native_call
                else:
                    parts = self._content_parts(message.get("content"))
                    for call in calls:
                        fn = call["function"]
                        native_call = {"name": fn["name"], "args": json.loads(fn["arguments"])}
                        parts.append({"functionCall": native_call})
                        call_targets[call["id"]] = native_call
                role = "model" if role == "assistant" else "user"
            if not parts:
                continue
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": role, "parts": parts})
        return ({"parts": system} if system else None), contents

    def _payload(self, request):
        cfg = self.settings.model
        system, contents = self._gemini_contents(request)
        packet = {
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": self.budget.plan(
                    purpose=request.input.purpose, mode=infer_run_mode(request)
                ).output_reserved
            },
        }
        if system:
            packet["systemInstruction"] = system
        if cfg.thinking_enabled:
            packet["generationConfig"]["thinkingConfig"] = {"thinkingLevel": cfg.thinking_mode}
        else:
            packet["generationConfig"]["temperature"] = cfg.temperature
        tools = self._tools(request.input)
        if tools:
            packet["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": tool["function"]["name"],
                            "description": tool["function"].get("description", ""),
                            "parametersJsonSchema": tool["function"]["parameters"],
                        }
                        for tool in tools
                    ]
                }
            ]
        return packet

    def _response_frame(self, data):
        return deepcopy(data["candidates"][0]["content"]["parts"])

    def _normalize_response(self, request, data):
        if "error" in data:
            raise stream_error_port_error(self.settings, data, provider_tag="gemini")
        if data.get("promptFeedback", {}).get("blockReason"):
            raise ValueError("gemini_response_rejected")
        candidate = data["candidates"][0]
        text, calls = [], []
        for index, part in enumerate(candidate.get("content", {}).get("parts", [])):
            if isinstance(part.get("text"), str) and not part.get("thought"):
                text.append(part["text"])
            if "functionCall" in part:
                call = part["functionCall"]
                calls.append({"id": call.get("id") or f"{request.call_id}:{index}", "type": "function", "function": {"name": call["name"], "arguments": json.dumps(call["args"], ensure_ascii=False)}})
        reason = candidate.get("finishReason")
        if calls and reason != "STOP":
            raise ValueError("gemini_incomplete_tool_call")
        finish = {"STOP": "tool_calls" if calls else "stop", "MAX_TOKENS": "length"}.get(reason, reason)
        message = {"content": "".join(text) or None}
        if calls:
            message["tool_calls"] = calls
        return message, finish, data.get("usageMetadata", {}).get("totalTokenCount")

    def _stream_state(self, request):
        return {"parts": [], "finishReason": None, "usageMetadata": {}}

    def _consume_event(self, state, event):
        if "error" in event:
            raise stream_error_port_error(self.settings, event, provider_tag="gemini")
        if event.get("promptFeedback", {}).get("blockReason"):
            raise ValueError("gemini_stream_error")
        if "usageMetadata" in event:
            state["usageMetadata"] = event["usageMetadata"]
        candidates = event.get("candidates", [])
        if len(candidates) > 1:
            raise ValueError("gemini_multiple_candidates")
        if not candidates:
            return []
        candidate = candidates[0]
        if candidate.get("finishReason"):
            state["finishReason"] = candidate["finishReason"]
        visible = []
        for part in candidate.get("content", {}).get("parts", []):
            state["parts"].append(deepcopy(part))
            if isinstance(part.get("text"), str) and not part.get("thought"):
                visible.append(part["text"])
        return visible

    def _stream_response(self, state):
        if state["finishReason"] is None:
            raise ValueError("gemini_stream_incomplete")
        return {"candidates": [{"content": {"role": "model", "parts": state["parts"]}, "finishReason": state["finishReason"]}], "usageMetadata": state["usageMetadata"]}
