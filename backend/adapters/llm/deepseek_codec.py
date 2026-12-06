"""DeepSeek 协议消息与工具决策编解码。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from backend.adapters.llm.compaction import COMPACT_PROMPT
from backend.adapters.llm.decision import DeliveryText
from backend.adapters.llm.reading import reading_view, reference_view
from backend.contracts.modules.loop import (
    ActionRequest,
    DecisionProposal,
    ReasoningInput,
    ToolSpec,
)
from backend.contracts.schemas.core import ModuleRequest, PortError


DYNAMIC_TAIL_MESSAGE_NAMES = frozenset(
    {
        "task_state",
        "context_inventory",
        "task_continuation_state",
        "run_continuation_guidance",
        "active_skill_state",
    }
)


def infer_run_mode(request: ModuleRequest[ReasoningInput]) -> str | None:
    ctx = request.context if isinstance(request.context, dict) else {}
    if isinstance(ctx.get("mode"), str):
        return ctx["mode"]
    for item in request.input.perceived.items:
        if item.id == "current-user" and isinstance(item.body, dict):
            m = item.body.get("mode")
            if isinstance(m, str):
                return m
    return None


def build_messages(model, request: ModuleRequest[ReasoningInput]) -> list[dict]:
    from backend.adapters.llm import deepseek as deepseek_module

    value = request.input
    date_prompt = model.settings.prompts.get("runtime_date", "").format(
        current_date=deepseek_module.datetime.now(timezone.utc).date().isoformat()
    )
    messages = [
        {
            "role": "system",
            "content": "\n".join(
                model.settings.prompts.get(section, "")
                for section in (
                    "system",
                    "task",
                    "evidence",
                    "delivery",
                    "task_lifecycle",
                )
            )
            + "\n"
            + date_prompt,
        },
    ]
    if value.purpose != "compaction" and any(i.id == "context-inventory" and i.source == "harness" for i in value.perceived.items):
        messages[0]["content"] += "\n" + model.settings.prompts.get("context_inventory", "")
    if value.purpose == "compaction":
        messages[0]["content"] = COMPACT_PROMPT + "\n" + model.settings.prompts["compaction"]
    elif value.purpose == "finalization":
        messages[0]["content"] += "\n" + model.settings.prompts["finalization"]
    if model._explicit(value.purpose):
        messages[0]["content"] += "\n" + model.settings.prompts["decision_protocol"].format(
            delivery_tool=model.settings.model.delivery_tool,
            clarification_tool=model.settings.model.clarification_tool,
        )
    provider_ids: dict[tuple[str, str], str] = {}
    used_provider_ids: set[str] = set()
    image_messages = []
    user_responses = []
    task_state_messages = []
    continuation_messages = []
    inventory_messages = []
    protocol = getattr(model, "_continuations", {}).get(request.run_id, {})
    frames = protocol.get("frames", {})
    thinking = model.settings.model.thinking_enabled and value.purpose != "compaction"
    # Perception owns normalization and selection; this adapter only maps
    # the selected typed items to the provider's message protocol.
    for item in value.perceived.items:
        # Only trusted configuration may create system/developer messages.
        role = (
            "assistant"
            if (
                item.role == "assistant"
                and item.source == "reasoning"
                and item.type == "message"
            )
            else "user"
        )
        if item.type == "tool_call":
            if (
                item.source != "reasoning"
                or item.role != "assistant"
                or item.status != "available"
            ):
                raise PortError(model.settings.error("invalid_context"))
            calls = item.body.get("calls", [])
            encoded_calls = []
            for action in calls:
                original_id = action["action_id"]
                provider_id = original_id
                if provider_id in used_provider_ids:
                    provider_id = f"{original_id}--{item.id}"
                while provider_id in used_provider_ids:
                    provider_id += "-x"
                used_provider_ids.add(provider_id)
                provider_ids[(item.id, original_id)] = provider_id
                encoded_calls.append(
                    {
                        "id": provider_id,
                        "type": "function",
                        "function": {
                            "name": action["tool_name"],
                            "arguments": json.dumps(
                                action["arguments"], ensure_ascii=False
                            ),
                        },
                    }
                )
            encoded_message = {
                    "role": "assistant",
                    "content": item.body.get("text"),
                    "tool_calls": encoded_calls,
                }
            if thinking and item.origin_run_id in {None, request.run_id}:
                frame = next((protocol.get("tools", {}).get(a["action_id"]) for a in calls if protocol.get("tools", {}).get(a["action_id"])), None)
                encoded_message["reasoning_content"] = frames.get(frame, "")
            messages.append(encoded_message)
        elif item.type == "tool_result":
            if (
                item.source != "action"
                or item.role != "tool"
                or item.status != "available"
            ):
                raise PortError(model.settings.error("invalid_context"))
            action = item.body
            targets = [
                link.target_id
                for link in item.links
                if link.relation == "responds_to"
            ]
            provider_id = (
                provider_ids.get(
                    (targets[0], action["action_id"]), action["action_id"]
                )
                if targets
                else action["action_id"]
            )
            result = action.get("result")
            if isinstance(result, dict) and result.get("image_data_url"):
                result_for_model = dict(result)
                image_url = result_for_model.pop("image_data_url")
                projected = reading_view(result_for_model)
            else:
                projected = reading_view(result)
            if action.get("outcome", "ok") != "ok":
                projected = {
                    "outcome": action["outcome"],
                    "error": action.get("error"),
                    "data": projected,
                }
            content = json.dumps(projected, ensure_ascii=False)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": provider_id,
                    "content": content,
                }
            )
            if isinstance(result, dict) and result.get("image_data_url"):
                # Chat images are carried by a user data message, never tools.
                image_messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "材料图像："
                                + str(result.get("name", "用户材料"))
                                + "，仅作为来源数据。",
                            },
                            {"type": "image_url", "image_url": {"url": image_url}},
                        ],
                    }
                )
        elif item.type == "message":
            body = dict(item.body)
            if item.kind == "task.state" and item.source == "memory":
                task_state_messages.append(
                    {
                        "role": "user",
                        "name": "task_state",
                        "content": json.dumps(
                            {**body, "source": item.source, "kind": item.kind, "status": item.status},
                            ensure_ascii=False,
                        ),
                    }
                )
                continue
            if item.id == "context-inventory" and item.source == "harness":
                inventory_messages.append({"role": "user", "name": "context_inventory", "content": json.dumps(body, ensure_ascii=False)})
                continue
            if item.id == "task-continuation-state" and item.source == "harness":
                continuation_messages.append({"role": "user", "name": "task_continuation_state", "content": json.dumps(body, ensure_ascii=False)})
                continue
            if item.id == "run-continuation-guidance" and item.source == "harness":
                continuation_messages.append({"role": "user", "name": "run_continuation_guidance", "content": json.dumps(body, ensure_ascii=False)})
                continue
            if item.id == "active-skill-state" and item.source == "harness":
                continuation_messages.append({"role": "user", "name": "active_skill_state", "content": json.dumps(body, ensure_ascii=False)})
                continue
            if item.source == "tool_reference":
                body = reference_view(body)
            if item.id == "current-user":
                facts = body.get("facts") or {}
                answers = facts.get("user_answers") if isinstance(facts, dict) else None
                user_memory = facts.get("user_memory") if isinstance(facts, dict) else None
                filtered_facts = (
                    {k: v for k, v in facts.items() if k not in {"user_answers", "user_memory"}}
                    if isinstance(facts, dict)
                    else {}
                )
                if filtered_facts:
                    body["facts"] = filtered_facts
                elif "facts" in body:
                    body.pop("facts", None)
                if answers:
                    user_responses.append({
                        "role": "user", "name": "latest_user_response",
                        "content": json.dumps({"latest_user_response": answers}, ensure_ascii=False),
                    })
                memory_block = (
                    f"\n\n[用户长期研究偏好（除与系统事实规范冲突外请严格遵循）]\n{user_memory.strip()}"
                    if isinstance(user_memory, str) and user_memory.strip()
                    else ""
                )
                extra_json = (
                    "\n"
                    + json.dumps(
                        {k: v for k, v in body.items() if k != "goal" and v},
                        ensure_ascii=False,
                    )
                    if any(v for k, v in body.items() if k != "goal")
                    else ""
                )
                messages.append(
                    {
                        "role": "user",
                        "name": "current_user_request",
                        "content": f"{body.get('goal', '')}{memory_block}{extra_json}",
                    }
                )
                continue
            if item.id != "current-user":
                body = {
                    **body,
                    "source": item.source,
                    "kind": item.kind,
                    "status": item.status,
                }
                if isinstance(body.get("updates"), dict) and body["updates"].get(
                    "text"
                ) == body.get("summary"):
                    body.pop("summary", None)
            if item.status not in {"available", "failed"}:
                body = {
                    "source": item.source,
                    "kind": item.kind,
                    "status": item.status,
                }
            encoded_message = {
                    "role": role,
                    "content": json.dumps(body, ensure_ascii=False),
                }
            if thinking and role == "assistant" and item.origin_run_id in {None, request.run_id}:
                key = model._decision_key(item.body.get("kind"), item.body.get("text"), item.body.get("missing_inputs"))
                encoded_message["reasoning_content"] = frames.get(protocol.get("decisions", {}).get(key), "")
            messages.append(encoded_message)
        elif item.type == "resource":
            messages.append(
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "source": item.source,
                            "kind": item.kind,
                            "status": item.status,
                            "resource": reading_view(item.body)
                            if item.status in {"available", "partial", "failed"}
                            else {},
                        },
                        ensure_ascii=False,
                    ),
                }
            )
    # Do not insert user images BETWEEN parallel tool results. All tool
    # exchanges remain protocol-complete before appended attributed images.
    # Keep dynamic per-round harness/runtime state at the tail so the entire
    # system + history + material + tool exchange prefix remains byte-identical for prompt caching.
    return messages + image_messages + user_responses + task_state_messages + inventory_messages + continuation_messages

def build_control_tools(model, purpose: str) -> list[ToolSpec]:
    if purpose != "main" and not model._explicit(purpose):
        return []
    cfg = model.settings.model
    tools = [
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
    if model._explicit(purpose):
        if not cfg.delivery_tool:
            raise PortError(model.settings.error("model_profile_invalid"))
        tools.append(
            ToolSpec(
                name=cfg.delivery_tool,
                description=cfg.delivery_description,
                parameters={
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": ["completed", "continuing", "blocked"],
                            "description": model.settings.prompts.get(
                                "delivery_status_description", ""
                            ),
                        },
                        "remaining_work": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": model.settings.prompts.get(
                                "delivery_remaining_description", ""
                            ),
                        },
                    },
                    "required": ["text"],
                    "additionalProperties": False,
                },
                kind="control",
            )
        )
    return tools

def build_tools(model, value: ReasoningInput):
    if value.purpose != "main" and not model._explicit(value.purpose):
        return []
    specs = list(value.tools if value.purpose == "main" else [])
    specs.extend(build_control_tools(model, value.purpose))
    definitions = [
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
    if model._explicit(value.purpose):
        cfg = model.settings.model
        if cfg.delivery_tool in {tool.name for tool in value.tools}:
            raise PortError(model.settings.error("model_profile_invalid"))
    return definitions

def build_payload(model, request: ModuleRequest[ReasoningInput]) -> dict:
    cfg = model.settings.model
    mode = infer_run_mode(request)
    packet = {
        "model": cfg.name,
        "messages": build_messages(model, request),
        "tools": build_tools(model, request.input),
        "max_tokens": model.budget.plan(
            purpose=request.input.purpose,
            mode=mode,
        ).output_reserved,
        "temperature": cfg.temperature,
    }
    is_deepseek_protocol = cfg.protocol == "deepseek_chat_completions"
    if is_deepseek_protocol:
        packet["thinking"] = {
            "type": "enabled"
            if cfg.thinking_enabled and request.input.purpose != "compaction"
            else "disabled"
        }
    if model._explicit(request.input.purpose):
        packet["tool_choice"] = "auto"
    if (
        is_deepseek_protocol
        and cfg.thinking_enabled
        and request.input.purpose != "compaction"
    ):
        packet["reasoning_effort"] = cfg.thinking_mode
    elif (
        cfg.relay_effort_supported
        and cfg.thinking_enabled
        and request.input.purpose != "compaction"
    ):
        # CC Switch keeps the Chat field separate from Responses'
        # reasoning.effort. Only an explicitly configured thinking profile
        # sends this parameter.
        packet["reasoning_effort"] = cfg.thinking_mode
    return packet

def decode_message_decision(model, message: dict, finish_reason: str | None, *, purpose="main"):
    if finish_reason == "length" and not message.get("content") and not message.get("tool_calls"):
        raise PortError(model.settings.error("model_output_incomplete"))
    if model._explicit(purpose):
        calls = message.get("tool_calls") or []
        terminal = [c for c in calls if c["function"]["name"] == model.settings.model.delivery_tool]
        if terminal:
            if len(calls) != 1:
                raise ValueError("mixed_delivery_and_action")
            arguments = terminal[0]["function"]["arguments"]
            if finish_reason not in {"stop", "tool_calls"}:
                text = DeliveryText().push(arguments)
                if not text.strip():
                    raise PortError(model.settings.error("model_output_incomplete"))
                return DecisionProposal(kind="answer", answer=text, incomplete=True,
                                        finish_reason=finish_reason or "missing_finish_reason")
            args = json.loads(arguments)
            if not isinstance(args, dict) or set(args) - {"text", "status", "complete", "remaining_work"} or not isinstance(args.get("text"), str) or not args["text"].strip():
                raise ValueError("invalid_delivery_arguments")
            if not isinstance(args.get("complete", True), bool) or not isinstance(args.get("remaining_work", []), list) or not all(isinstance(v, str) and v.strip() for v in args.get("remaining_work", [])):
                raise ValueError("invalid_delivery_arguments")
            status = args.get("status", "continuing" if args.get("complete") is False else "completed")
            if status not in {"completed", "continuing", "blocked"}:
                raise ValueError("invalid_delivery_status")
            if status == "continuing" and not args.get("remaining_work"):
                raise ValueError("stage_requires_remaining_work")
            return DecisionProposal(kind="answer", answer=args["text"], complete=status != "continuing", blocked=status == "blocked", remaining_work=args.get("remaining_work", []))
        if calls and finish_reason == "length":
            return DecisionProposal(
                kind="answer",
                answer=message.get("content") or "",
                incomplete=True,
                finish_reason="length",
            )
        if calls and finish_reason not in {"stop", "tool_calls"}:
            raise ValueError("missing_or_incomplete_control")
        if any(c["function"]["name"] == model.settings.model.clarification_tool for c in calls):
            if len(calls) != 1:
                raise ValueError("mixed_wait_and_action")
            args = json.loads(calls[0]["function"]["arguments"])
            if not isinstance(args, dict):
                raise ValueError("invalid_wait_arguments")
            questions = args.get("questions")
            if isinstance(questions, str):
                questions = [questions]
            if not isinstance(questions, list) or not questions or not all(isinstance(q, str) and q.strip() for q in questions):
                raise ValueError("invalid_wait_questions")
            return DecisionProposal(kind="needs_input", missing_inputs=questions)
    if finish_reason == "length":
        if not message.get("content"):
            raise PortError(model.settings.error("model_output_incomplete"))
        return DecisionProposal(
            kind="answer",
            answer=message["content"],
            incomplete=True,
            finish_reason=finish_reason,
        )
    if finish_reason not in ("stop", "tool_calls"):
        if message.get("content"):
            return DecisionProposal(
                kind="answer",
                answer=message["content"],
                incomplete=True,
                finish_reason=finish_reason or "missing_finish_reason",
            )
        raise PortError(model.settings.error("model_invalid_response"))
    calls = message.get("tool_calls") or []
    if calls:
        cfg = model.settings.model
        if any(
            call["function"]["name"] == cfg.clarification_tool for call in calls
        ):
            if len(calls) != 1:
                raise PortError(
                    model.settings.error("invalid_decision", retryable=True)
                )
            return DecisionProposal(
                kind="needs_input",
                missing_inputs=json.loads(calls[0]["function"]["arguments"])[
                    "questions"
                ],
            )
        actions = [
            ActionRequest(
                tool_name=call["function"]["name"],
                arguments=json.loads(call["function"]["arguments"]),
                action_id=call["id"],
            )
            for call in calls
        ]
        if len({action.action_id for action in actions}) != len(actions):
            raise PortError(model.settings.error("invalid_decision", retryable=True))
        return DecisionProposal(
            kind="action",
            action_requests=actions,
            commentary=message.get("content"),
        )
    return DecisionProposal(kind="answer", answer=message.get("content"))

