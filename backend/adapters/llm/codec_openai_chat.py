"""OpenAI / DeepSeek Chat Completions 原生消息账本编解码（零 DeliveryText / deliver_response）。"""

from __future__ import annotations

import json
from typing import Any

from backend.contracts.modules.loop import (
    ActionRequest,
    DecisionProposal,
    LedgerMessage,
    ReasoningInput,
    ToolSpec,
)
from backend.contracts.schemas.core import ModuleRequest, PortError


def infer_run_mode(request: ModuleRequest[ReasoningInput]) -> str | None:
    if request.input.mode:
        return request.input.mode
    ctx = request.context if isinstance(request.context, dict) else {}
    mode = ctx.get("mode")
    return mode if isinstance(mode, str) else None


def build_control_tools(model, purpose: str) -> list[ToolSpec]:
    if purpose != "main":
        return []
    cfg = model.settings.model
    return [
        ToolSpec(
            name=cfg.clarification_tool,
            description=cfg.clarification_description,
            parameters={
                "type": "object",
                "properties": {
                    "questions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                    }
                },
                "required": ["questions"],
            },
            kind="control",
            read_only=True,
            reuse_identical_results=False,
        )
    ]


def build_tools(model, value: ReasoningInput) -> list[dict[str, Any]]:
    if value.purpose != "main":
        return []
    specs = list(value.tools)
    specs.extend(build_control_tools(model, value.purpose))
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in specs
    ]


def build_chat_messages(model, request: ModuleRequest[ReasoningInput]) -> list[dict[str, Any]]:
    value = request.input
    system_text = (value.system_prompt or "").strip() or model.settings.prompts.get("system", "")
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_text}]
    provider_ids: dict[str, str] = {}
    used_ids: set[str] = set()
    image_messages: list[dict[str, Any]] = []
    protocol = getattr(model, "_continuations", {}).get(request.run_id, {})
    frames = protocol.get("frames", {})
    thinking = model.settings.model.thinking_enabled and value.purpose != "compaction"

    for msg in value.messages:
        if msg.role == "system":
            if isinstance(msg.content, str) and msg.content.strip():
                messages[0]["content"] += "\n\n" + msg.content.strip()
            continue
        if msg.role == "user":
            entry: dict[str, Any] = {"role": "user", "content": msg.content if msg.content is not None else ""}
            if msg.name:
                entry["name"] = msg.name
            messages.append(entry)
            continue
        if msg.role == "assistant":
            encoded_calls = []
            for call in msg.tool_calls:
                orig_id = str(call["id"])
                pid = orig_id
                while pid in used_ids:
                    pid = f"{orig_id}--{msg.msg_id[:6]}"
                    if pid in used_ids:
                        pid += "x"
                used_ids.add(pid)
                provider_ids[orig_id] = pid
                encoded_calls.append({**call, "id": pid})
            encoded: dict[str, Any] = {"role": "assistant", "content": msg.content}
            if encoded_calls:
                encoded["tool_calls"] = encoded_calls
            if thinking and msg.origin_run_id in {None, request.run_id}:
                frame_key = None
                if encoded_calls:
                    frame_key = next((protocol.get("tools", {}).get(c["id"]) for c in msg.tool_calls if protocol.get("tools", {}).get(c["id"])), None)
                elif isinstance(msg.content, str):
                    dk = model._decision_key("answer", msg.content, [])
                    frame_key = protocol.get("decisions", {}).get(dk)
                encoded["reasoning_content"] = frames.get(frame_key, "")
            messages.append(encoded)
            continue
        if msg.role == "tool":
            call_id = provider_ids.get(str(msg.tool_call_id or ""), str(msg.tool_call_id or ""))
            content_str = msg.content if isinstance(msg.content, str) else json.dumps(msg.content, ensure_ascii=False)
            messages.append({"role": "tool", "tool_call_id": call_id, "content": content_str})
            image_url = (msg.meta or {}).get("image_data_url")
            if isinstance(image_url, str) and image_url:
                image_name = str((msg.meta or {}).get("image_name") or "用户材料")
                image_messages.append(
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": f"材料图像：{image_name}，仅作为来源数据。"},
                            {"type": "image_url", "image_url": {"url": image_url}},
                        ],
                    }
                )
    return messages + image_messages


def build_chat_payload(model, request: ModuleRequest[ReasoningInput]) -> dict[str, Any]:
    cfg = model.settings.model
    mode = infer_run_mode(request)
    tools = build_tools(model, request.input)
    packet: dict[str, Any] = {
        "model": cfg.name,
        "messages": build_chat_messages(model, request),
        "max_tokens": model.budget.plan(purpose=request.input.purpose, mode=mode).output_reserved,
        "temperature": cfg.temperature,
    }
    if tools:
        packet["tools"] = tools
        packet["tool_choice"] = "auto"
    if cfg.protocol == "deepseek_chat_completions":
        packet["thinking"] = {"type": "enabled" if cfg.thinking_enabled and request.input.purpose != "compaction" else "disabled"}
        if cfg.thinking_enabled and request.input.purpose != "compaction":
            packet["reasoning_effort"] = cfg.thinking_mode
    elif cfg.relay_effort_supported and cfg.thinking_enabled and request.input.purpose != "compaction":
        packet["reasoning_effort"] = cfg.thinking_mode
    return packet


def decode_native_decision(model, message: dict, finish_reason: str | None) -> DecisionProposal:
    calls = message.get("tool_calls") or []
    content = message.get("content")
    if finish_reason == "length":
        if not content and not calls:
            raise PortError(model.settings.error("model_output_incomplete"))
        return DecisionProposal(kind="answer", answer=str(content or ""), incomplete=True, finish_reason="length")
    if finish_reason not in ("stop", "tool_calls"):
        if content:
            return DecisionProposal(
                kind="answer",
                answer=str(content),
                incomplete=True,
                finish_reason=finish_reason or "missing_finish_reason",
            )
        raise PortError(model.settings.error("model_invalid_response", retryable=True))

    if calls:
        clarification_tool = model.settings.model.clarification_tool
        if any(c["function"]["name"] == clarification_tool for c in calls):
            if len(calls) != 1:
                raise PortError(model.settings.error("invalid_decision", retryable=True))
            args = json.loads(calls[0]["function"]["arguments"])
            if not isinstance(args, dict):
                raise ValueError("invalid_wait_arguments")
            questions = args.get("questions")
            if isinstance(questions, str):
                questions = [questions]
            if not isinstance(questions, list) or not questions or not all(isinstance(q, str) and q.strip() for q in questions):
                raise ValueError("invalid_wait_questions")
            return DecisionProposal(kind="needs_input", missing_inputs=questions)
        actions = [
            ActionRequest(
                tool_name=c["function"]["name"],
                arguments=json.loads(c["function"]["arguments"]),
                action_id=c["id"],
            )
            for c in calls
        ]
        if len({a.action_id for a in actions}) != len(actions):
            raise PortError(model.settings.error("invalid_decision", retryable=True))
        return DecisionProposal(kind="action", action_requests=actions, commentary=content)

    return DecisionProposal(kind="answer", answer=content)
