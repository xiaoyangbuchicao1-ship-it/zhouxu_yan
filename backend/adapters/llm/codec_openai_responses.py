"""OpenAI Responses (GPT) 原生协议编解码 + 稳定 prompt_cache_key。"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from backend.adapters.llm.codec_openai_chat import build_tools, infer_run_mode
from backend.contracts.modules.loop import ReasoningInput
from backend.contracts.schemas.core import ModuleRequest, PortError


def build_responses_input(model, request: ModuleRequest[ReasoningInput]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    image_turns: list[dict[str, Any]] = []

    for msg in request.input.messages:
        role = msg.role
        if role == "system":
            continue
        raw_msg = {"role": role, "content": msg.content, "tool_calls": msg.tool_calls, "origin_run_id": msg.origin_run_id}
        frame = model._frame_for(request, raw_msg) if role == "assistant" else None
        if frame:
            result.extend(frame)
            continue
        if role == "tool":
            content_str = msg.content if isinstance(msg.content, str) else json.dumps(msg.content, ensure_ascii=False)
            result.append({"type": "function_call_output", "call_id": str(msg.tool_call_id or ""), "output": content_str})
            image_url = (msg.meta or {}).get("image_data_url")
            if isinstance(image_url, str) and image_url:
                if not model.supports_images():
                    raise PortError(model.settings.error("model_image_unsupported"))
                image_turns.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "input_text", "text": f"材料图像：{msg.meta.get('image_name', '用户材料')}，仅作为来源数据。"},
                            {"type": "input_image", "image_url": image_url},
                        ],
                    }
                )
            continue

        content = msg.content
        if content:
            if isinstance(content, list):
                parts = []
                for part in content:
                    ptype = part.get("type") if isinstance(part, dict) else None
                    if ptype == "text":
                        parts.append({"type": "output_text" if role == "assistant" else "input_text", "text": part["text"]})
                    elif ptype == "image_url":
                        info = part.get("image_url")
                        url = info.get("url") if isinstance(info, dict) else info
                        if not isinstance(url, str) or not url:
                            raise PortError(model.settings.error("model_image_unsupported"))
                        parts.append({"type": "input_image", "image_url": url})
                    else:
                        raise PortError(model.settings.error("model_image_unsupported"))
                if parts:
                    result.append({"role": role, "content": parts})
            else:
                result.append(
                    {
                        "role": role,
                        "content": [{"type": "output_text" if role == "assistant" else "input_text", "text": str(content)}],
                    }
                )
        for call in msg.tool_calls:
            result.append(
                {
                    "type": "function_call",
                    "call_id": call["id"],
                    "name": call["function"]["name"],
                    "arguments": call["function"]["arguments"],
                }
            )
    return result + image_turns


def build_responses_payload(model, request: ModuleRequest[ReasoningInput]) -> dict[str, Any]:
    cfg = model.settings.model
    instructions = (request.input.system_prompt or "").strip() or model.settings.prompts.get("system", "")
    packet: dict[str, Any] = {
        "model": cfg.name,
        "store": False,
        "instructions": instructions,
        "input": build_responses_input(model, request),
        "max_output_tokens": model.budget.plan(
            purpose=request.input.purpose,
            mode=infer_run_mode(request),
        ).output_reserved,
        "include": ["reasoning.encrypted_content"],
    }
    tools = build_tools(model, request.input)
    if tools:
        packet["tools"] = [{"type": "function", **item["function"]} for item in tools]
        packet["parallel_tool_calls"] = True
    ctx = request.context if isinstance(request.context, dict) else {}
    cache_scope = ctx.get("conversation_id") or request.run_id
    if cache_scope:
        packet["prompt_cache_key"] = f"zx:{hashlib.sha256(str(cache_scope).encode('utf-8')).hexdigest()[:32]}"
    if cfg.relay_effort_supported:
        base_effort = request.input.thinking_override or cfg.thinking_mode
        effort = (
            "low"
            if request.input.purpose in {"compaction", "review"} and base_effort not in {"none", "low"}
            else base_effort
        )
        packet["reasoning"] = {"effort": effort}
    return packet


def normalize_responses_output(data: dict[str, Any], error_fn) -> tuple[dict[str, Any], str, int | None]:
    if isinstance(data.get("error"), dict):
        raise error_fn(data)
    text: list[str] = []
    calls: list[dict[str, Any]] = []
    for item in data["output"]:
        if item["type"] == "message":
            for part in item.get("content") or []:
                if part["type"] == "output_text":
                    text.append(part["text"])
        elif item["type"] == "function_call":
            calls.append(
                {
                    "id": item["call_id"],
                    "type": "function",
                    "function": {"name": item["name"], "arguments": item["arguments"]},
                }
            )
    completion = data["status"]
    if completion == "completed":
        finish = "tool_calls" if calls else "stop"
    elif completion == "incomplete":
        finish = "length" if (data.get("incomplete_details") or {}).get("reason") == "max_output_tokens" else "incomplete"
    elif completion in {"failed", "cancelled"}:
        raise error_fn(data)
    else:
        raise ValueError("missing_response_completion")
    return {"content": "".join(text) or None, "tool_calls": calls}, finish, (data.get("usage") or {}).get("total_tokens")
