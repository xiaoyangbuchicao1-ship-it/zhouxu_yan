"""Native model transport with one decision contract and private continuations."""

from __future__ import annotations

import hashlib
import json
import logging
from copy import deepcopy
from time import perf_counter

import httpx
from pydantic import ValidationError

from backend.contracts.events.runtime import RunEvent
from backend.contracts.modules.loop import DecisionProposal, LedgerMessage, ReasoningInput, ToolSpec
from backend.contracts.schemas.core import ModuleRequest, PortError
from backend.adapters.llm.codec_openai_chat import infer_run_mode
from backend.adapters.llm.codec_openai_responses import build_responses_payload, normalize_responses_output
from backend.adapters.llm.deepseek import (
    DeepSeekModel,
    _async_error_body,
    _sync_error_body,
    _upstream_message,
    extract_usage_metrics,
    is_quota_or_balance_error,
    log_model_usage,
    upstream_status_error,
)
from backend.adapters.llm.endpoint_policy import EndpointPolicyError
from backend.adapters.llm.public_text import PublicText


logger = logging.getLogger(__name__)


def transport_reason(exc: BaseException) -> str:
    """Keep which network/parse failure happened (e.g. ReadTimeout vs ConnectError)."""
    detail = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {detail}"[:300] if detail else type(exc).__name__


class NativeProtocolModel(DeepSeekModel):
    """Translate typed context; keep signed native frames out of public text."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._native_continuations: dict[str, dict] = {}

    def export_run_state(self, run_id):
        state = super().export_run_state(run_id)
        native = self._native_continuations.get(run_id)
        if native:
            state.update({
                "provider": self.settings.model.provider,
                "model": self.settings.model.name,
                "state": state.get("state", {"frames": {}, "tools": {}, "decisions": {}}),
                "protocol": self.settings.model.protocol,
                "native": deepcopy(native),
            })
        return state

    def restore_run_state(self, run_id, value):
        super().restore_run_state(run_id, value)
        if not value or "native" not in value:
            return
        native = value["native"]
        if value.get("protocol") != self.settings.model.protocol or not isinstance(native, dict):
            raise PortError(self.settings.error("invalid_context"))
        if set(native) != {"tools", "decisions"} or any(
            not isinstance(native[k], dict)
            or not all(isinstance(name, str) and isinstance(frame, list)
                       and all(isinstance(block, dict) for block in frame)
                       for name, frame in native[k].items())
            for k in ("tools", "decisions")
        ):
            raise PortError(self.settings.error("invalid_context"))
        self._native_continuations[run_id] = deepcopy(native)

    def close_run(self, run_id):
        super().close_run(run_id)
        self._native_continuations.pop(run_id, None)

    async def __aexit__(self, *args):
        self._native_continuations.clear()
        await super().__aexit__(*args)

    def _remember(self, request, message, decision, frame):
        if not frame or request.input.purpose in {"compaction", "review"}:
            return
        state = self._native_continuations.setdefault(request.run_id, {"tools": {}, "decisions": {}})
        for call in message.get("tool_calls", []):
            state["tools"][call["id"]] = deepcopy(frame)
        key = self._decision_key(decision.kind, decision.answer, decision.missing_inputs)
        state["decisions"][key] = deepcopy(frame)

    def _frame_for(self, request, message):
        state = self._native_continuations.get(request.run_id)
        if not state or message.get("role") != "assistant":
            return None
        calls = message.get("tool_calls", [])
        # Cross-Run history is ordinary context, never a provider continuation.
        current_actions = {
            call["id"]
            for m in request.input.messages
            if m.role == "assistant" and m.origin_run_id in {None, request.run_id}
            for call in m.tool_calls
        }
        for call in calls:
            if call["id"] in current_actions and call["id"] in state["tools"]:
                return deepcopy(state["tools"][call["id"]])
        if not calls and isinstance(message.get("content"), str):
            for m in request.input.messages:
                if m.role != "assistant" or m.origin_run_id not in {None, request.run_id} or m.tool_calls:
                    continue
                if isinstance(m.content, str) and m.content == message["content"]:
                    key = self._decision_key("answer", m.content, [])
                    if key in state["decisions"]:
                        return deepcopy(state["decisions"][key])
        return None

    def _request_endpoint(self, stream=False):
        return self.settings.model.endpoint

    def _request_headers(self):
        return {}

    def _stream_payload(self, request):
        return {**self._payload(request), "stream": True}

    def _stream_state(self, request):
        return {"request": request}

    def _response_frame(self, data):
        return []

    def _normalize_response(self, request, data):
        raise NotImplementedError

    def _consume_event(self, state, event):
        raise NotImplementedError

    def _stream_response(self, state):
        raise NotImplementedError

    def estimate_context(self, system_prompt: str, messages: list[LedgerMessage], tools: list[ToolSpec], *, run_id: str, mode: str | None = None, purpose: str = "main"):
        request = ModuleRequest(
            run_id=run_id,
            call_id="context-estimate",
            context={"mode": mode} if mode else None,
            input=ReasoningInput(
                run_id=run_id,
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
                mode=mode,
                purpose=purpose,
            ),
        )
        return self.budget.estimate(self._stream_payload(request))

    def _decode_native(self, request, data):
        message, finish, tokens = self._normalize_response(request, data)
        # An empty/failed response is not a completed answer.
        decision = self._decode_message(request, message, finish)
        if decision.kind == "answer" and not (decision.answer or "").strip() and not (decision.incomplete and decision.finish_reason == "length"):
            raise PortError(self.settings.error("model_invalid_response", retryable=True))
        self._remember(request, message, decision, self._response_frame(data))
        return decision, tokens, finish

    def _check_status(self, response, body_text: str = ""):
        if not response.is_success:
            raise upstream_status_error(self.settings, response.status_code, body_text)

    def _event(self, request, status, began, tokens, http_status, error_code=None, first_frame_ms=None, upstream_message=None, usage=None, finish_reason=None):
        elapsed = perf_counter() - began
        self.note_usage(
            request.run_id,
            usage,
            ttft_ms=first_frame_ms,
            duration_ms=int(elapsed * 1000),
            http_status=http_status,
            finish_reason=finish_reason,
        )
        log_model_usage(
            logger,
            run_id=request.run_id,
            call_id=request.call_id,
            protocol=self.settings.model.protocol,
            model_name=self.settings.model.name,
            usage_metrics=usage,
            elapsed_seconds=elapsed,
            first_frame_ms=first_frame_ms,
        )
        self.events.emit(RunEvent(
            run_id=request.run_id, call_id=request.call_id, module="model",
            phase="model", event_type="model", status=status,
            elapsed_seconds=elapsed, total_tokens=tokens,
            error_code=error_code,
            diagnostics={"protocol": self.settings.model.protocol,
                         "model": self.settings.model.name, "actual_model": self.settings.model.name,
                         "http_status": http_status, "first_frame_ms": first_frame_ms,
                         "upstream_message": upstream_message,
                         **({"usage": usage} if usage else {})},
        ))

    async def decide(self, request):
        began, status, tokens, http_status, error_code, upstream, usage_metrics, finish_reason = perf_counter(), "failed", None, None, None, None, None, None
        try:
            response = await self.client.post(
                self._request_endpoint(), json=self._payload(request),
                headers={
                    **self._request_headers(),
                    "x-zhouxu-purpose": request.input.purpose,
                    "x-zhouxu-mode": infer_run_mode(request) or "",
                },
            )
            http_status = response.status_code
            body_text = "" if response.is_success else _sync_error_body(response)
            self._check_status(response, body_text)
            raw_data = response.json()
            usage_metrics = extract_usage_metrics(self.settings.model.protocol, raw_data.get("usage"))
            decision, tokens, finish_reason = self._decode_native(request, raw_data)
            status = "incomplete" if decision.incomplete else "ok"
            return decision
        except EndpointPolicyError:
            error_code = "invalid_endpoint"
            raise PortError(self.settings.error(error_code)) from None
        except PortError as exc:
            error_code, upstream = exc.error.code, exc.detail.get("upstream_message")
            if upstream:
                logger.warning(
                    "model_stream_error model=%s protocol=%s code=%s shown=%s detail=%s",
                    self.settings.model.name,
                    self.settings.model.protocol,
                    error_code,
                    False,
                    upstream,
                )
            raise
        except httpx.RequestError as exc:
            error_code, upstream = "model_unavailable", transport_reason(exc)
            raise PortError(self.settings.error(error_code, retryable=True), {"upstream_message": upstream}) from exc
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
            error_code = "model_invalid_response"
            raise PortError(self.settings.error(error_code, retryable=True)) from exc
        finally:
            self._event(request, status, began, tokens, http_status, error_code, upstream_message=upstream, usage=usage_metrics, finish_reason=finish_reason)

    @staticmethod
    async def _sse(response):
        lines = []
        async for line in response.aiter_lines():
            if line == "":
                if lines:
                    raw = "\n".join(lines)
                    lines = []
                    if raw == "[DONE]":
                        return
                    yield json.loads(raw)
            elif line.startswith("data:"):
                lines.append(line[5:].lstrip())
            elif line.startswith(":") or line.startswith(("event:", "id:", "retry:")):
                continue
            else:
                raise ValueError("invalid_sse_line")
        if lines:
            raw = "\n".join(lines)
            if raw != "[DONE]":
                yield json.loads(raw)

    async def decide_stream(self, request, on_delta):
        began, status, tokens, http_status, error_code, upstream, usage_metrics, finish_reason = perf_counter(), "failed", None, None, None, None, None, None
        public = PublicText(request.input.messages)
        shown = []
        state = self._stream_state(request)
        first_frame_ms = None
        try:
            async with self.client.stream(
                "POST", self._request_endpoint(stream=True), json=self._stream_payload(request),
                headers={
                    **self._request_headers(),
                    "x-zhouxu-purpose": request.input.purpose,
                    "x-zhouxu-mode": infer_run_mode(request) or "",
                },
            ) as response:
                http_status = response.status_code
                body_text = "" if response.is_success else await _async_error_body(response)
                self._check_status(response, body_text)
                if "application/json" in response.headers.get("content-type", ""):
                    data = json.loads(await response.aread())
                else:
                    async for event in self._sse(response):
                        if first_frame_ms is None:
                            first_frame_ms = round((perf_counter() - began) * 1000, 1)
                        for fragment in self._consume_event(state, event):
                            shown.append(fragment)
                            visible = public.push(fragment)
                            if visible:
                                await on_delta(visible)
                    data = self._stream_response(state)
            usage_metrics = extract_usage_metrics(self.settings.model.protocol, data.get("usage"))
            decision, tokens, finish_reason = self._decode_native(request, data)
            tail = public.push("", final=True)
            if tail:
                await on_delta(tail)
            status = "incomplete" if decision.incomplete else "ok"
            return decision
        except EndpointPolicyError:
            error_code = "invalid_endpoint"
            raise PortError(self.settings.error(error_code)) from None
        except PortError as exc:
            error_code, upstream = exc.error.code, exc.detail.get("upstream_message")
            if upstream:
                logger.warning(
                    "model_stream_error model=%s protocol=%s code=%s shown=%s detail=%s",
                    self.settings.model.name,
                    self.settings.model.protocol,
                    error_code,
                    bool(shown),
                    upstream,
                )
            raise
        except (httpx.RequestError, ValueError, KeyError, IndexError, TypeError, ValidationError) as exc:
            error_code = "model_unavailable" if isinstance(exc, httpx.RequestError) else "model_invalid_response"
            upstream = transport_reason(exc)
            logger.warning(
                "model_stream_error model=%s protocol=%s code=%s shown=%s detail=%s",
                self.settings.model.name,
                self.settings.model.protocol,
                error_code,
                bool(shown),
                upstream,
            )
            if shown:
                tail = public.push("", final=True)
                if tail:
                    await on_delta(tail)
                return DecisionProposal(kind="answer", answer=public.render("".join(shown)),
                                        incomplete=True, finish_reason=error_code)
            raise PortError(self.settings.error(error_code, retryable=True), {"upstream_message": upstream}) from exc
        finally:
            self._event(request, status, began, tokens, http_status, error_code, first_frame_ms, upstream, usage=usage_metrics, finish_reason=finish_reason)


class OpenAIResponsesModel(NativeProtocolModel):
    def _payload(self, request):
        return build_responses_payload(self, request)

    def _response_frame(self, data):
        return [deepcopy(item) for item in data["output"] if item.get("type") in {"reasoning", "function_call", "message"}]

    def _response_error(self, payload: dict) -> PortError:
        err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        if not err and isinstance(payload.get("response"), dict):
            nested = payload["response"].get("error")
            err = nested if isinstance(nested, dict) else {}
        raw = json.dumps({"error": err} if err else payload, ensure_ascii=False)
        err_code = str(err.get("code") or err.get("type") or "").lower()
        detail = _upstream_message(raw) or raw[:240]
        info = {"upstream_message": f"responses_stream_error({err_code or 'unknown'}): {detail}"[:300]}
        if is_quota_or_balance_error(429, raw):
            return PortError(self.settings.error("model_quota_exhausted"), info)
        if err_code in {"server_error", "rate_limit_exceeded", "api_error", "timeout", "upstream_error"} or "overload" in err_code or "stream" in detail.lower() or "upstream" in detail.lower():
            return PortError(self.settings.error("model_unavailable", retryable=True), info)
        return PortError(self.settings.error("model_invalid_response", retryable=True), info)

    def _normalize_response(self, request, data):
        return normalize_responses_output(data, self._response_error)

    def _stream_state(self, request):
        return {**super()._stream_state(request), "items": {}, "response": None}

    def _consume_event(self, state, event):
        kind = event["type"]
        if kind in {"error", "response.failed"}:
            raise self._response_error(event)
        if kind == "response.output_item.added":
            state["items"][event["output_index"]] = deepcopy(event["item"])
        elif kind == "response.output_text.delta":
            return [event["delta"]]
        elif kind == "response.function_call_arguments.delta":
            item = state["items"][event["output_index"]]
            item["arguments"] = item.get("arguments", "") + event["delta"]
        elif kind == "response.output_item.done":
            state["items"][event["output_index"]] = deepcopy(event["item"])
        elif kind in {"response.completed", "response.incomplete", "response.done"}:
            state["response"] = event["response"]
        return []

    def _stream_response(self, state):
        if state["response"] is None:
            raise ValueError("missing_response_terminal_event")
        return state["response"]


def adapter_for(settings, key, events):
    protocol = settings.model.protocol
    if protocol == "openai_responses":
        return OpenAIResponsesModel(settings, key, events)
    if protocol == "anthropic_messages":
        from backend.adapters.llm.anthropic import AnthropicMessagesModel
        return AnthropicMessagesModel(settings, key, events)
    if protocol == "google_generative_language":
        from backend.adapters.llm.gemini import GeminiNativeModel
        return GeminiNativeModel(settings, key, events)
    if protocol in {"deepseek_chat_completions", "openai_chat_completions"}:
        return DeepSeekModel(settings, key, events)
    raise PortError(settings.error("model_profile_invalid"))
