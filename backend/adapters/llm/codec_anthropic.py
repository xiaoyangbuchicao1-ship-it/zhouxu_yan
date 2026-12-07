"""Anthropic Messages (Claude) 原生协议编解码 + 3 断点 Cache Control + 签名思考块指纹校验。"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from backend.adapters.llm.codec_openai_chat import build_tools, infer_run_mode
from backend.contracts.modules.loop import ReasoningInput
from backend.contracts.schemas.core import ModuleRequest, PortError

PREFIX_MARK = "zhouxu_prefix"
THINKING_BLOCKS = frozenset({"thinking", "redacted_thinking"})
_EPHEMERAL_CACHE = {"type": "ephemeral"}


def strip_cache_control(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: strip_cache_control(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [strip_cache_control(item) for item in value]
    return value


def prefix_fingerprint(system: Any, tools: Any, messages: Any) -> str:
    raw = json.dumps(
        {"system": strip_cache_control(system), "tools": strip_cache_control(tools), "messages": strip_cache_control(messages)},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _content_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    result: list[dict[str, Any]] = []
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


def build_anthropic_messages(model, request: ModuleRequest[ReasoningInput]) -> tuple[list[dict], list[dict], tuple[int, int] | None]:
    sys_text = (request.input.system_prompt or "").strip() or model.settings.prompts.get("system", "")
    system: list[dict[str, Any]] = [{"type": "text", "text": sys_text}] if sys_text else []
    messages: list[dict[str, Any]] = []
    image_turns: list[dict[str, Any]] = []
    last_stable_pos: tuple[int, int] | None = None

    for msg in request.input.messages:
        if msg.role == "system":
            system.extend(_content_blocks(msg.content))
            continue
        is_dynamic = bool((msg.meta or {}).get("tail_dynamic"))
        role = msg.role
        if role == "tool":
            role = "user"
            c_str = msg.content if isinstance(msg.content, str) else json.dumps(msg.content, ensure_ascii=False)
            blocks = [{"type": "tool_result", "tool_use_id": str(msg.tool_call_id or ""), "content": c_str}]
            img_url = (msg.meta or {}).get("image_data_url")
            if isinstance(img_url, str) and img_url:
                if not model.supports_images():
                    raise PortError(model.settings.error("model_image_unsupported"))
                image_turns.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"材料图像：{msg.meta.get('image_name', '用户材料')}，仅作为来源数据。"},
                            *_content_blocks([{"type": "image_url", "image_url": {"url": img_url}}]),
                        ],
                    }
                )
        else:
            raw_msg = {"role": role, "content": msg.content, "tool_calls": msg.tool_calls, "origin_run_id": msg.origin_run_id}
            frame = model._frame_for(request, raw_msg) if role == "assistant" else None
            if frame is not None:
                blocks = deepcopy(frame)
                native_calls = [b for b in blocks if b.get("type") == "tool_use"]
                if len(native_calls) != len(msg.tool_calls):
                    raise ValueError("anthropic_tool_frame_mismatch")
                for b, call in zip(native_calls, msg.tool_calls):
                    b["id"] = call["id"]
            else:
                blocks = _content_blocks(msg.content)
                for call in msg.tool_calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call["id"],
                            "name": call["function"]["name"],
                            "input": json.loads(call["function"]["arguments"]),
                        }
                    )
        if not blocks:
            continue
        if messages and messages[-1]["role"] == role:
            start_idx = len(messages[-1]["content"])
            messages[-1]["content"].extend(blocks)
        else:
            start_idx = 0
            messages.append({"role": role, "content": blocks})
        if not is_dynamic:
            msg_idx = len(messages) - 1
            for offset, blk in enumerate(blocks):
                if blk.get("type") not in THINKING_BLOCKS and blk.get("type") != PREFIX_MARK:
                    last_stable_pos = (msg_idx, start_idx + offset)

    for img_turn in image_turns:
        if messages and messages[-1]["role"] == "user":
            messages[-1]["content"].extend(img_turn["content"])
        else:
            messages.append(img_turn)
    return system, messages, last_stable_pos


def build_anthropic_payload(model, request: ModuleRequest[ReasoningInput], sent_prefix_map: dict[tuple[str, str], str]) -> dict[str, Any]:
    cfg = model.settings.model
    system, messages, last_stable_pos = build_anthropic_messages(model, request)
    packet: dict[str, Any] = {
        "model": cfg.name,
        "system": system,
        "messages": messages,
        "max_tokens": model.budget.plan(purpose=request.input.purpose, mode=infer_run_mode(request)).output_reserved,
    }
    tools = build_tools(model, request.input)
    if tools:
        packet["tools"] = [
            {"name": t["function"]["name"], "description": t["function"].get("description", ""), "input_schema": t["function"]["parameters"]}
            for t in tools
        ]

    # Signed thinking stays bound to the exact prior prefix; drop only thinking blocks if prefix changed.
    for index, msg in enumerate(messages):
        marks = [b for b in msg["content"] if b.get("type") == PREFIX_MARK]
        if not marks:
            continue
        kept = [b for b in msg["content"] if b.get("type") != PREFIX_MARK]
        if marks[0]["sha"] != prefix_fingerprint(system, packet.get("tools"), messages[:index]):
            kept = [b for b in kept if b.get("type") not in THINKING_BLOCKS]
        msg["content"] = kept
        if last_stable_pos is not None and last_stable_pos[0] == index:
            stable_indices = [i for i, b in enumerate(kept) if b.get("type") not in THINKING_BLOCKS]
            last_stable_pos = (index, stable_indices[-1]) if stable_indices else None

    sent_prefix_map[(request.run_id, request.call_id)] = prefix_fingerprint(system, packet.get("tools"), messages)

    if packet.get("tools"):
        packet["tools"][-1]["cache_control"] = dict(_EPHEMERAL_CACHE)
    if system:
        system[-1]["cache_control"] = dict(_EPHEMERAL_CACHE)
    if last_stable_pos is not None:
        msg_idx, blk_idx = last_stable_pos
        if 0 <= msg_idx < len(messages) and 0 <= blk_idx < len(messages[msg_idx]["content"]):
            target_blk = messages[msg_idx]["content"][blk_idx]
            if target_blk.get("type") not in THINKING_BLOCKS:
                target_blk["cache_control"] = dict(_EPHEMERAL_CACHE)

    if cfg.relay_thinking_style not in {"adaptive", "effort_only"}:
        raise ValueError("anthropic_thinking_style_invalid")
    if cfg.thinking_enabled or cfg.relay_thinking_style == "effort_only":
        if cfg.relay_thinking_style == "adaptive":
            packet["thinking"] = {"type": "adaptive"}
        base_effort = request.input.thinking_override or cfg.thinking_mode
        effort = "low" if request.input.purpose in {"compaction", "review"} else base_effort
        if effort == "none":
            raise ValueError("anthropic_thinking_required")
        packet["output_config"] = {"effort": effort}
    else:
        packet["thinking"] = {"type": "disabled"}
        packet["temperature"] = cfg.temperature
    return packet
