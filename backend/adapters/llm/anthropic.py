"""Anthropic Messages wire protocol, including opaque thinking continuation."""

from __future__ import annotations

import json
from copy import deepcopy

from backend.adapters.llm.codec_anthropic import (
    PREFIX_MARK,
    build_anthropic_payload,
    prefix_fingerprint as _prefix_fingerprint,
    strip_cache_control as _strip_cache_control,
)
from backend.adapters.llm.deepseek import _upstream_message, is_quota_or_balance_error
from backend.adapters.llm.protocols import NativeProtocolModel
from backend.contracts.schemas.core import PortError


class AnthropicMessagesModel(NativeProtocolModel):
    def __init__(self, settings, key, events, *, transport=None):
        super().__init__(settings, key, events, transport=transport)
        self._sent_prefix: dict[tuple[str, str], str] = {}
        del self.client.headers["Authorization"]
        self.client.headers["x-api-key"] = key.get_secret_value()
        self.client.headers["anthropic-version"] = "2023-06-01"

    def _payload(self, request):
        return build_anthropic_payload(self, request, self._sent_prefix)

    def _response_frame(self, data):
        return deepcopy(data["content"])

    def _remember(self, request, message, decision, frame):
        sha = self._sent_prefix.pop((request.run_id, request.call_id), None)
        if frame and sha:
            frame = [{"type": PREFIX_MARK, "sha": sha}, *frame]
        super()._remember(request, message, decision, frame)

    def close_run(self, run_id):
        super().close_run(run_id)
        for key in [k for k in self._sent_prefix if k[0] == run_id]:
            self._sent_prefix.pop(key, None)

    def _stream_error(self, payload: dict) -> PortError:
        raw = json.dumps(payload, ensure_ascii=False)
        err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        err_type = str(err.get("type") or "").lower()
        detail = _upstream_message(raw) or json.dumps(payload.get("error"), ensure_ascii=False)[:240]
        info = {"upstream_message": f"anthropic_stream_error({err_type or 'unknown'}): {detail}"[:300]}
        if is_quota_or_balance_error(429, raw):
            return PortError(self.settings.error("model_quota_exhausted"), info)
        if err_type in {"api_error", "overloaded_error", "rate_limit_error"}:
            return PortError(self.settings.error("model_unavailable", retryable=True), info)
        return PortError(self.settings.error("model_invalid_response", retryable=True), info)

    def _normalize_response(self, request, data):
        if data.get("type") == "error":
            raise self._stream_error(data)
        text, calls, has_truncated_tool = [], [], False
        for block in data["content"]:
            if block["type"] == "text":
                text.append(block["text"])
            elif block["type"] == "tool_use":
                if block.get("_truncated_json"):
                    has_truncated_tool = True
                    continue
                calls.append({"id": block["id"], "type": "function", "function": {"name": block["name"], "arguments": json.dumps(block["input"], ensure_ascii=False)}})
        reason = data.get("stop_reason")
        finish = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length"}.get(reason, reason)
        if reason == "max_tokens" and (has_truncated_tool or calls):
            calls = []
        elif has_truncated_tool or (calls and reason != "tool_use"):
            raise ValueError("anthropic_incomplete_tool_call")
        message = {"content": "".join(text) or None}
        if calls:
            message["tool_calls"] = calls
        usage = data.get("usage", {})
        tokens = sum(usage.get(key, 0) for key in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        return message, finish, tokens

    def _stream_state(self, request):
        return {"blocks": {}, "arguments": {}, "usage": {}, "stop_reason": None, "stopped": False}

    def _consume_event(self, state, event):
        kind = event["type"]
        if kind == "error":
            raise self._stream_error(event)
        if kind == "message_start":
            state["usage"].update(event["message"].get("usage", {}))
        elif kind == "content_block_start":
            state["blocks"][event["index"]] = deepcopy(event["content_block"])
            block = event["content_block"]
            if block["type"] == "tool_use" and isinstance(block.get("input"), dict):
                state["arguments"][event["index"]] = ""
            if block["type"] == "text" and block.get("text"):
                return [block["text"]]
        elif kind == "content_block_delta":
            index, delta = event["index"], event["delta"]
            block = state["blocks"][index]
            if delta["type"] == "text_delta":
                block["text"] += delta["text"]
                return [delta["text"]]
            if delta["type"] == "thinking_delta":
                block["thinking"] += delta["thinking"]
            elif delta["type"] == "signature_delta":
                block["signature"] = block.get("signature", "") + delta["signature"]
            elif delta["type"] == "input_json_delta":
                partial_json = delta["partial_json"]
                if not partial_json:
                    return []
                state["arguments"][index] = state["arguments"].get(index, "") + partial_json
        elif kind == "content_block_stop":
            index = event["index"]
            if index in state["arguments"]:
                raw = state["arguments"][index].strip()
                if raw:
                    try:
                        state["blocks"][index]["input"] = json.loads(raw)
                    except json.JSONDecodeError:
                        state["blocks"][index]["_truncated_json"] = True
                elif not isinstance(state["blocks"][index].get("input"), dict):
                    raise ValueError("anthropic_tool_input_missing")
        elif kind == "message_delta":
            state["stop_reason"] = event["delta"].get("stop_reason")
            for k, v in (event.get("usage") or {}).items():
                if v or k not in state["usage"]:
                    state["usage"][k] = v
        elif kind == "message_stop":
            state["stopped"] = True
        elif kind != "ping":
            raise ValueError("anthropic_event_unsupported")
        return []

    def _stream_response(self, state):
        if not state["stopped"] or state["stop_reason"] is None:
            raise ValueError("anthropic_stream_incomplete")
        return {"type": "message", "content": [state["blocks"][index] for index in sorted(state["blocks"])], "stop_reason": state["stop_reason"], "usage": state["usage"]}
