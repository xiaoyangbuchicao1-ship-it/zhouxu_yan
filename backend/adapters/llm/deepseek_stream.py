"""DeepSeek SSE 流式协议解析辅助。"""

from __future__ import annotations

import json
import logging
from time import perf_counter
from typing import Awaitable, Callable

import httpx
from pydantic import ValidationError

from backend.adapters.llm.endpoint_policy import EndpointPolicyError
from backend.adapters.llm.public_text import PublicText
from backend.contracts.events.runtime import RunEvent
from backend.contracts.modules.loop import DecisionProposal, ReasoningInput
from backend.contracts.schemas.core import ModuleRequest, PortError

logger = logging.getLogger(__name__)


async def stream_decide(
    model,
    request: ModuleRequest[ReasoningInput],
    on_delta: Callable[[str], Awaitable[None]],
) -> DecisionProposal:
    """Read provider SSE and forward only visible answer text."""

    began = perf_counter()
    tokens = None
    raw_usage = None
    first_frame_ms = None
    status = "failed"
    http_status = None
    calls: dict[int, dict] = {}
    content: list[str] = []
    reasoning: list[str] = []
    finish_reason: str | None = None
    plain_response: dict | None = None
    public = PublicText(request.input.messages)

    def partial_answer():
        return "".join(content)
    try:
        from backend.adapters.llm.codec_openai_chat import infer_run_mode

        payload = model._payload(request)
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        async with model.client.stream(
            "POST",
            model.settings.model.endpoint,
            json=payload,
            headers={
                "x-zhouxu-purpose": request.input.purpose,
                "x-zhouxu-mode": infer_run_mode(request) or "",
            },
        ) as response:
            http_status = response.status_code
            if not response.is_success:
                from backend.adapters.llm.deepseek import upstream_status_error

                raise upstream_status_error(model.settings, response.status_code, await model._async_error_body(response))
            async for line in response.aiter_lines():
                if not line:
                    continue
                raw = line[5:].strip() if line.startswith("data:") else line.strip()
                if not line.startswith("data:"):
                    if raw.startswith("{"):
                        try:
                            plain_response = json.loads(raw)
                        except json.JSONDecodeError as exc:
                            logger.debug("stream plain line JSON ignored: %s", exc)
                    continue
                if raw == "[DONE]":
                    break
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError as exc:
                    logger.debug("stream delta JSON ignored: %s", exc)
                    continue
                if isinstance(data.get("error"), dict):
                    from backend.adapters.llm.deepseek import stream_error_port_error

                    raise stream_error_port_error(model.settings, data, provider_tag="chat")
                if first_frame_ms is None:
                    first_frame_ms = round((perf_counter() - began) * 1000, 1)
                usage = data.get("usage")
                if isinstance(usage, dict) and usage:
                    raw_usage = usage
                    if isinstance(usage.get("total_tokens"), int):
                        tokens = usage["total_tokens"]
                choice = (data.get("choices") or [{}])[0]
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta") or {}
                if isinstance(delta.get("reasoning_content"), str):
                    reasoning.append(delta["reasoning_content"])
                text = delta.get("content")
                if isinstance(text, str) and text:
                    content.append(text)
                    visible = public.push(text)
                    if visible:
                        await on_delta(visible)
                for part in delta.get("tool_calls") or []:
                    index = int(part.get("index", 0))
                    current = calls.setdefault(
                        index,
                        {
                            "id": part.get("id") or f"stream-call-{index}",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        },
                    )
                    if part.get("id"):
                        current["id"] = part["id"]
                    function = part.get("function") or {}
                    current["function"]["name"] += function.get("name") or ""
                    current["function"]["arguments"] += (
                        function.get("arguments") or ""
                    )
        if plain_response is not None:
            if isinstance(plain_response.get("error"), dict):
                from backend.adapters.llm.deepseek import stream_error_port_error

                raise stream_error_port_error(model.settings, plain_response, provider_tag="chat")
            data = plain_response
            usage = data.get("usage")
            if isinstance(usage, dict) and usage:
                raw_usage = usage
                if isinstance(usage.get("total_tokens"), int):
                    tokens = usage["total_tokens"]
            choice = (data.get("choices") or [{}])[0]
            decision = model._decode_message(request, choice["message"], choice.get("finish_reason"))
            if decision.answer:
                decision.answer = public.render(decision.answer)
            status = "ok"
            return decision
        message = {"content": "".join(content) or None, "reasoning_content": "".join(reasoning)}
        if calls:
            message["tool_calls"] = [calls[index] for index in sorted(calls)]
        decision = model._decode_message(request, message, finish_reason)
        tail = public.push("", final=True)
        if tail:
            await on_delta(tail)
        if decision.answer:
            decision.answer = public.render(decision.answer)
        status = "ok"
        return decision
    except EndpointPolicyError:
        raise PortError(model.settings.error("invalid_endpoint")) from None
    except httpx.RequestError:
        if partial_answer():
            tail = public.push("", final=True)
            if tail:
                await on_delta(tail)
            return DecisionProposal(
                kind="answer",
                answer=public.render(partial_answer()),
                incomplete=True,
                finish_reason="transport_error",
            )
        raise PortError(
            model.settings.error("model_unavailable", retryable=True)
        ) from None
    except (ValueError, KeyError, IndexError, TypeError, ValidationError):
        if partial_answer():
            tail = public.push("", final=True)
            if tail:
                await on_delta(tail)
            return DecisionProposal(
                kind="answer",
                answer=public.render(partial_answer()),
                incomplete=True,
                finish_reason="invalid_response",
            )
        raise PortError(
            model.settings.error("model_invalid_response", retryable=True)
        ) from None
    finally:
        from backend.adapters.llm.deepseek import extract_usage_metrics, log_model_usage

        elapsed = perf_counter() - began
        usage_metrics = extract_usage_metrics(model.settings.model.protocol, raw_usage)
        if usage_metrics and tokens is None:
            tokens = usage_metrics["total_tokens"]
        if hasattr(model, "note_usage"):
            model.note_usage(
                request.run_id,
                usage_metrics,
                ttft_ms=first_frame_ms,
                duration_ms=int(elapsed * 1000),
                http_status=http_status,
                finish_reason=finish_reason,
            )
        log_model_usage(
            logger,
            run_id=request.run_id,
            call_id=request.call_id,
            protocol=model.settings.model.protocol,
            model_name=model.settings.model.name,
            usage_metrics=usage_metrics,
            elapsed_seconds=elapsed,
            first_frame_ms=first_frame_ms,
        )
        try:
            model.events.emit(
                RunEvent(
                    run_id=request.run_id,
                    call_id=request.call_id,
                    module="model",
                    phase="model",
                    status=status,
                    elapsed_seconds=elapsed,
                    total_tokens=tokens,
                    diagnostics={
                        "protocol": model.settings.model.protocol,
                        "model": model.settings.model.name,
                        "first_frame_ms": first_frame_ms,
                        **({"usage": usage_metrics} if usage_metrics else {}),
                    },
                )
            )
        except Exception as exc:  # cleanup: non-fatal telemetry emit in finally
            logger.warning("model event emit failed: %s", exc)
