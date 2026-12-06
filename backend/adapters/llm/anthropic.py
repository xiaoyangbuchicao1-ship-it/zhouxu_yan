"""Anthropic Messages wire protocol, including opaque thinking continuation."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

from backend.adapters.llm.decision import DeliveryText
from backend.adapters.llm.deepseek import _upstream_message, is_quota_or_balance_error
from backend.adapters.llm.deepseek_codec import DYNAMIC_TAIL_MESSAGE_NAMES, infer_run_mode
from backend.adapters.llm.protocols import NativeProtocolModel
from backend.contracts.schemas.core import PortError


_PREFIX_MARK = "zhouxu_prefix"
_THINKING_BLOCKS = {"thinking", "redacted_thinking"}


_EPHEMERAL_CACHE = {"type": "ephemeral"}


def _strip_cache_control(value):
    if isinstance(value, dict):
        return {k: _strip_cache_control(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [_strip_cache_control(item) for item in value]
    return value


def _prefix_fingerprint(system, tools, messages) -> str:
    raw = json.dumps(
        {"system": _strip_cache_control(system), "tools": _strip_cache_control(tools), "messages": _strip_cache_control(messages)},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AnthropicMessagesModel(NativeProtocolModel):
    def __init__(self, settings, key, events, *, transport=None):
        super().__init__(settings, key, events, transport=transport)
        # Fingerprint of the exact prefix each request sent; signed thinking is bound to it.
        self._sent_prefix: dict[tuple[str, str], str] = {}
        del self.client.headers["Authorization"]
        self.client.headers["x-api-key"] = key.get_secret_value()
        self.client.headers["anthropic-version"] = "2023-06-01"

    @staticmethod
    def _content_blocks(content):
        if isinstance(content, str):
            return [{"type": "text", "text": content}] if content else []
        result = []
        for part in content or []:
            if part["type"] == "text":
                result.append({"type": "text", "text": part["text"]})
            elif part["type"] == "image_url":
                url = part["image_url"]["url"]
                if url.startswith("data:"):
                    header, data = url.split(",", 1)
                    media_type, encoding = header[5:].split(";", 1)
                    if encoding != "base64":
                        raise ValueError("image_encoding_invalid")
                    source = {"type": "base64", "media_type": media_type, "data": data}
                else:
                    source = {"type": "url", "url": url}
                result.append({"type": "image", "source": source})
            else:
                raise ValueError("anthropic_content_unsupported")
        return result

    def _anthropic_messages(self, request):
        system = []
        messages = []
        last_stable_pos: tuple[int, int] | None = None
        for message in self._messages(request):
            role = message["role"]
            is_dynamic_tail = message.get("name") in DYNAMIC_TAIL_MESSAGE_NAMES
            control_results = []
            if role == "system":
                system.extend(self._content_blocks(message["content"]))
                continue
            if role == "tool":
                role = "user"
                blocks = [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": message["content"]}]
            else:
                frame = self._frame_for(request, message) if role == "assistant" else None
                if frame is not None:
                    blocks = deepcopy(frame)
                    native_calls = [block for block in blocks if block["type"] == "tool_use"]
                    calls = message.get("tool_calls", [])
                    if native_calls and not calls:
                        controls = {self.settings.model.delivery_tool, self.settings.model.clarification_tool}
                        if any(block["name"] not in controls for block in native_calls):
                            raise ValueError("anthropic_tool_frame_mismatch")
                        control_results = [{"type": "tool_result", "tool_use_id": block["id"], "content": "Application accepted this control result."} for block in native_calls]
                    elif len(native_calls) != len(calls):
                        raise ValueError("anthropic_tool_frame_mismatch")
                    for block, call in zip(native_calls, calls):
                        block["id"] = call["id"]
                else:
                    blocks = self._content_blocks(message.get("content"))
                    blocks.extend({"type": "tool_use", "id": call["id"], "name": call["function"]["name"], "input": json.loads(call["function"]["arguments"])} for call in message.get("tool_calls", []))
            if not blocks:
                continue
            # Native Messages expects tool results together in the next user turn.
            if messages and messages[-1]["role"] == role:
                start_idx = len(messages[-1]["content"])
                messages[-1]["content"].extend(blocks)
            else:
                start_idx = 0
                messages.append({"role": role, "content": blocks})
            if not is_dynamic_tail:
                msg_idx = len(messages) - 1
                for offset, block in enumerate(blocks):
                    if block.get("type") not in _THINKING_BLOCKS and block.get("type") != _PREFIX_MARK:
                        last_stable_pos = (msg_idx, start_idx + offset)
            if control_results:
                messages.append({"role": "user", "content": control_results})
                if not is_dynamic_tail:
                    last_stable_pos = (len(messages) - 1, len(control_results) - 1)
        return system, messages, last_stable_pos

    def _payload(self, request):
        cfg = self.settings.model
        system, messages, last_stable_pos = self._anthropic_messages(request)
        packet = {
            "model": cfg.name,
            "system": system,
            "messages": messages,
            "max_tokens": self.budget.plan(
                purpose=request.input.purpose, mode=infer_run_mode(request)
            ).output_reserved,
        }
        tools = self._tools(request.input)
        if tools:
            packet["tools"] = [{"name": tool["function"]["name"], "description": tool["function"].get("description", ""), "input_schema": tool["function"]["parameters"]} for tool in tools]
        # Signed thinking is valid only after the exact prefix it was produced from;
        # once our re-assembled context differs, drop just the thinking blocks.
        for index, message in enumerate(messages):
            marks = [b for b in message["content"] if b.get("type") == _PREFIX_MARK]
            if not marks:
                continue
            kept = [b for b in message["content"] if b.get("type") != _PREFIX_MARK]
            if marks[0]["sha"] != _prefix_fingerprint(system, packet.get("tools"), messages[:index]):
                kept = [b for b in kept if b.get("type") not in _THINKING_BLOCKS]
            message["content"] = kept
            if last_stable_pos is not None and last_stable_pos[0] == index:
                stable_indices = [i for i, b in enumerate(kept) if b.get("type") not in _THINKING_BLOCKS]
                last_stable_pos = (index, stable_indices[-1]) if stable_indices else None
        self._sent_prefix[(request.run_id, request.call_id)] = _prefix_fingerprint(system, packet.get("tools"), messages)
        # Explicit prompt-caching breakpoints in strict tools -> system -> messages order,
        # placed strictly BEFORE the per-round dynamic tail so cache hits stay high.
        if packet.get("tools"):
            packet["tools"][-1]["cache_control"] = dict(_EPHEMERAL_CACHE)
        if system:
            system[-1]["cache_control"] = dict(_EPHEMERAL_CACHE)
        if last_stable_pos is not None:
            msg_idx, blk_idx = last_stable_pos
            if 0 <= msg_idx < len(messages) and 0 <= blk_idx < len(messages[msg_idx]["content"]):
                target_block = messages[msg_idx]["content"][blk_idx]
                if target_block.get("type") not in _THINKING_BLOCKS:
                    target_block["cache_control"] = dict(_EPHEMERAL_CACHE)
        if cfg.relay_thinking_style not in {"adaptive", "effort_only"}:
            raise ValueError("anthropic_thinking_style_invalid")
        if cfg.thinking_enabled or cfg.relay_thinking_style == "effort_only":
            if cfg.relay_thinking_style == "adaptive":
                packet["thinking"] = {"type": "adaptive"}
            effort = "low" if request.input.purpose in {"compaction", "review"} else cfg.thinking_mode
            if effort == "none":
                raise ValueError("anthropic_thinking_required")
            packet["output_config"] = {"effort": effort}
        else:
            packet["thinking"] = {"type": "disabled"}
            packet["temperature"] = cfg.temperature
        return packet

    def _response_frame(self, data):
        return deepcopy(data["content"])

    def _remember(self, request, message, decision, frame):
        sha = self._sent_prefix.pop((request.run_id, request.call_id), None)
        if frame and sha:
            frame = [{"type": _PREFIX_MARK, "sha": sha}, *frame]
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
        return {"blocks": {}, "arguments": {}, "usage": {}, "stop_reason": None, "stopped": False, "readers": {}, "explicit": self._explicit(request.input.purpose)}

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
                # Some gateways put the complete object on the start event
                # and then emit an empty input_json_delta. Keep that object;
                # an empty delta is not malformed JSON.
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
                # A few Anthropic-compatible gateways emit an empty delta
                # immediately after starting a control tool.  It carries no
                # JSON and must not be fed to DeliveryText (which correctly
                # rejects an empty/incomplete document).  The final block
                # still gets validated at content_block_stop.
                if not partial_json:
                    return []
                arguments = state["arguments"].get(index, "") + partial_json
                state["arguments"][index] = arguments
                if state["explicit"] and block["name"] == self.settings.model.delivery_tool:
                    visible = state["readers"].setdefault(index, DeliveryText()).push(arguments)
                    return [visible] if visible else []
        elif kind == "content_block_stop":
            index = event["index"]
            if index in state["arguments"]:
                raw = state["arguments"][index].strip()
                if raw:
                    try:
                        state["blocks"][index]["input"] = json.loads(raw)
                    except json.JSONDecodeError:
                        # Defer until message_delta confirms stop_reason; max_tokens
                        # can legitimately cut off a long tool_use JSON mid-stream.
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
