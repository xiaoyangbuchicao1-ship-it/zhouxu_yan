import hashlib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import datetime, timezone
from time import perf_counter

import httpx
from pydantic import SecretStr, ValidationError

from backend.config.settings import Settings
from backend.contracts.events.runtime import RunEvent
from backend.contracts.modules.loop import (
    ActionRequest,
    DecisionProposal,
    LedgerMessage,
    ReasoningInput,
    ToolSpec,
)
from backend.contracts.ports import EventSink
from backend.contracts.schemas.core import ModuleRequest, PortError
from backend.adapters.llm.budget import BudgetTransport, ModelBudget
from backend.adapters.llm.public_text import PublicText
from backend.adapters.llm.endpoint_policy import (
    EndpointPolicyError,
    local_model_hosts_enabled,
    validate_model_endpoint,
)


_QUOTA_BALANCE_TOKENS = (
    "insufficient_quota",
    "insufficient_balance",
    "insufficient balance",
    "insufficient credit",
    "insufficient credits",
    "insufficient_user_quota",
    "quota_exceeded",
    "quota exceeded",
    "billing_hard_limit",
    "credit balance is too low",
    "out of credit",
    "out of quota",
    "余额不足",
    "额度不足",
    "额度已用完",
    "欠费",
    "请充值",
)


def extract_usage_metrics(protocol: str, usage: dict | None) -> dict | None:
    """Normalize prompt/cache/output token accounting across DeepSeek, OpenAI Responses, and Anthropic."""
    if not isinstance(usage, dict) or not usage:
        return None
    if protocol == "anthropic_messages":
        raw_input = int(usage.get("input_tokens") or 0)
        cache_write = int(usage.get("cache_creation_input_tokens") or 0)
        cached = int(usage.get("cache_read_input_tokens") or 0)
        total_input = raw_input + cache_write + cached
        output = int(usage.get("output_tokens") or 0)
        total = total_input + output
    elif protocol == "openai_responses":
        total_input = int(usage.get("input_tokens") or 0)
        details = usage.get("input_tokens_details") if isinstance(usage.get("input_tokens_details"), dict) else {}
        cached = int(details.get("cached_tokens") or 0)
        cache_write = 0
        output = int(usage.get("output_tokens") or 0)
        total = int(usage.get("total_tokens") or (total_input + output))
    else:
        total_input = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
        cached = int(usage.get("prompt_cache_hit_tokens") or details.get("cached_tokens") or 0)
        cache_write = 0
        output = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        total = int(usage.get("total_tokens") or (total_input + output))
    uncached = max(0, total_input - cached)
    ratio = round(cached / total_input, 4) if total_input > 0 else 0.0
    return {
        "input_tokens": total_input,
        "cached_tokens": cached,
        "cache_creation_tokens": cache_write,
        "uncached_input_tokens": uncached,
        "output_tokens": output,
        "total_tokens": total,
        "cache_hit_ratio": ratio,
    }


def log_model_usage(
    log: logging.Logger,
    *,
    run_id: str,
    call_id: str,
    protocol: str,
    model_name: str,
    usage_metrics: dict | None,
    elapsed_seconds: float,
    first_frame_ms: float | None = None,
) -> None:
    if not usage_metrics:
        return
    uvicorn_log = logging.getLogger("uvicorn.error")
    target_log = uvicorn_log if uvicorn_log.hasHandlers() else log
    target_log.info(
        "model_usage run=%s call=%s protocol=%s model=%s input=%d cached=%d cache_write=%d uncached=%d output=%d hit_ratio=%.4f elapsed=%.2fs first_frame_ms=%s",
        run_id,
        call_id,
        protocol,
        model_name,
        usage_metrics["input_tokens"],
        usage_metrics["cached_tokens"],
        usage_metrics["cache_creation_tokens"],
        usage_metrics["uncached_input_tokens"],
        usage_metrics["output_tokens"],
        usage_metrics["cache_hit_ratio"],
        elapsed_seconds,
        first_frame_ms,
    )


def is_quota_or_balance_error(status_code: int, body_text: str = "") -> bool:
    """Detect upstream provider balance/quota exhaustion without misclassifying rate limits."""

    if status_code == 402:
        return True
    if status_code not in {400, 401, 403, 429} or not body_text:
        return False
    parts = [body_text]
    try:
        parsed = json.loads(body_text)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            for key in ("code", "type", "message"):
                if isinstance(err.get(key), str):
                    parts.append(err[key])
        if isinstance(parsed.get("message"), str):
            parts.append(parsed["message"])
    haystack = " ".join(parts).lower()
    return any(token in haystack for token in _QUOTA_BALANCE_TOKENS)


def _sync_error_body(response: httpx.Response) -> str:
    raw = getattr(response, "text", None)
    if isinstance(raw, str):
        return raw[:2000]
    content = getattr(response, "content", b"")
    if isinstance(content, (bytes, bytearray)):
        return bytes(content[:2000]).decode("utf-8", errors="ignore")
    return ""


async def _async_error_body(response: httpx.Response) -> str:
    aread = getattr(response, "aread", None)
    if callable(aread):
        raw = await aread()
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw[:2000]).decode("utf-8", errors="ignore")
    return _sync_error_body(response)


# Relays sometimes echo the submitted key in auth errors; never log or persist it.
_SECRET_LIKE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{12,}|\b(?:sk|ak|key|api)[-_][A-Za-z0-9_\-]{8,}")


def _upstream_message(body_text: str) -> str:
    """Best-effort human text from an upstream error body, truncated for logs."""
    text = body_text or ""
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            text = err["message"]
        elif isinstance(err, str):
            text = err
        elif isinstance(parsed.get("message"), str):
            text = parsed["message"]
    text = _SECRET_LIKE.sub("[redacted]", " ".join(text.split()))
    return text[:300]


_TRANSIENT_STREAM_ERRORS = (
    "server_error",
    "rate_limit_exceeded",
    "rate_limit_error",
    "api_error",
    "overloaded_error",
    "timeout",
    "timeout_error",
    "upstream_error",
)
_REJECT_STREAM_ERRORS = (
    "authentication_error",
    "permission_error",
    "invalid_request_error",
    "invalid_api_key",
)


def stream_error_port_error(settings: Settings, payload: dict, *, provider_tag: str) -> PortError:
    """Classify HTTP 200 SSE/JSON error frames identically across all protocol adapters."""
    err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    if not err and isinstance(payload.get("response"), dict):
        nested = payload["response"].get("error")
        err = nested if isinstance(nested, dict) else {}
    raw = json.dumps({"error": err} if err else payload, ensure_ascii=False)
    err_code = str(err.get("code") or err.get("type") or "").lower()
    detail = _upstream_message(raw) or raw[:240]
    info = {"upstream_message": f"{provider_tag}_stream_error({err_code or 'unknown'}): {detail}"[:300]}
    if is_quota_or_balance_error(429, raw):
        return PortError(settings.error("model_quota_exhausted"), info)
    detail_l = detail.lower()
    if (
        err_code in _TRANSIENT_STREAM_ERRORS
        or any(tok in err_code for tok in ("overload", "rate_limit", "timeout", "server_error", "upstream"))
        or any(tok in detail_l for tok in ("overload", "stream", "upstream", "rate limit", "too many requests", "timeout", "temporarily unavailable"))
    ):
        return PortError(settings.error("model_unavailable", retryable=True), info)
    if err_code in _REJECT_STREAM_ERRORS or err_code.startswith(("invalid_", "permission_", "auth")):
        return PortError(settings.error("model_rejected"), info)
    return PortError(settings.error("model_invalid_response", retryable=True), info)


def upstream_status_error(settings: Settings, status_code: int, body_text: str) -> PortError:
    """Map a non-2xx upstream reply to the shared error and keep the original text."""
    detail = {"http_status": status_code, "upstream_message": _upstream_message(body_text)}
    logging.getLogger(__name__).warning(
        "model_upstream_error model=%s protocol=%s status=%s message=%s",
        settings.model.name, settings.model.protocol, status_code, detail["upstream_message"],
    )
    if is_quota_or_balance_error(status_code, body_text):
        return PortError(settings.error("model_quota_exhausted"), detail)
    if status_code == 429 or status_code >= 500:
        return PortError(settings.error("model_unavailable", retryable=True), detail)
    return PortError(settings.error("model_rejected"), detail)


class DeepSeekModel:
    def __init__(
        self,
        settings: Settings,
        key: SecretStr,
        events: EventSink,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings, self.events = settings, events
        self._continuations: dict[str, dict] = {}
        self._last_input_tokens: dict[str, int] = {}
        self._last_usage: dict[str, dict] = {}
        self.budget = ModelBudget(settings)
        try:
            validate_model_endpoint(
                settings.model.endpoint,
                allowed_hosts=set(settings.model.allowed_hosts),
                allow_local=local_model_hosts_enabled(),
            )
        except EndpointPolicyError:
            raise PortError(settings.error("invalid_endpoint")) from None
        self.client = httpx.AsyncClient(
            headers={"Authorization": "Bearer " + key.get_secret_value()},
            timeout=settings.model.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=BudgetTransport(self.budget, transport),
        )

    def context_budget(self):
        return self.budget.plan()

    def supports_images(self):
        return self.budget.capability.image_transport != "none"

    def note_usage(
        self,
        run_id: str,
        usage_metrics: dict[str, int | float] | None,
        *,
        ttft_ms: float | None = None,
        duration_ms: int | None = None,
        http_status: int | None = None,
        finish_reason: str | None = None,
    ) -> None:
        if isinstance(usage_metrics, dict) and int(usage_metrics.get("input_tokens") or 0) > 0:
            self._last_input_tokens[run_id] = int(usage_metrics["input_tokens"])
        snapshot = dict(usage_metrics) if isinstance(usage_metrics, dict) else {}
        if ttft_ms is not None:
            snapshot["ttft_ms"] = ttft_ms
        if duration_ms is not None:
            snapshot["duration_ms"] = duration_ms
        if http_status is not None:
            snapshot["http_status"] = http_status
        if finish_reason is not None:
            snapshot["finish_reason"] = finish_reason
        if snapshot:
            if not hasattr(self, "_last_usage"):
                self._last_usage = {}
            self._last_usage[run_id] = snapshot

    def last_input_tokens(self, run_id: str) -> int:
        return int(getattr(self, "_last_input_tokens", {}).get(run_id, 0) or 0)

    def last_usage(self, run_id: str) -> dict | None:
        val = getattr(self, "_last_usage", {}).get(run_id)
        return dict(val) if isinstance(val, dict) else None

    def allocate_tool_context(self, used_tokens, call_count, image_count=0):
        return self.budget.allocate_tool_context(used_tokens, call_count, image_count)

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
        packet = self._payload(request)
        packet["stream"] = True  # include the largest active Chat wrapper
        packet["stream_options"] = {"include_usage": True}
        return self.budget.estimate(packet)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self._continuations.clear()
        getattr(self, "_last_input_tokens", {}).clear()
        getattr(self, "_last_usage", {}).clear()
        await self.client.aclose()

    def export_run_state(self, run_id):
        """Opaque protocol state for private checkpoints, never ordinary memory."""
        state = getattr(self, "_continuations", {}).get(run_id)
        return {"provider": self.settings.model.provider, "model": self.settings.model.name, "state": deepcopy(state)} if state else {}

    def restore_run_state(self, run_id, value):
        if not value:
            return
        if value.get("provider") != self.settings.model.provider or value.get("model") != self.settings.model.name:
            raise PortError(self.settings.error("context_configuration"))
        state = value.get("state") or {}
        if not all(isinstance(state.get(k), dict) and all(isinstance(a, str) and isinstance(b, str) for a,b in state[k].items()) for k in ("frames", "tools", "decisions")):
            raise PortError(self.settings.error("invalid_context"))
        if not hasattr(self, "_continuations"):
            self._continuations = {}
        self._continuations[run_id] = deepcopy(state)

    def close_run(self, run_id):
        getattr(self, "_continuations", {}).pop(run_id, None)
        getattr(self, "_last_input_tokens", {}).pop(run_id, None)
        getattr(self, "_last_usage", {}).pop(run_id, None)

    @staticmethod
    def _decision_key(kind, text, missing_inputs):
        return hashlib.sha256(json.dumps([kind, text or "", missing_inputs or []], ensure_ascii=False).encode()).hexdigest()

    def _decode_message(self, request, message, finish_reason):
        state = None
        reasoning = message.get("reasoning_content")
        if self.settings.model.thinking_enabled and request.input.purpose not in {"compaction", "review"} and reasoning:
            state = self._continuations.setdefault(request.run_id, {"frames": {}, "tools": {}, "decisions": {}})
            # A provider may reuse an ID; keep earlier protocol frames intact.
            for call in message.get("tool_calls") or []:
                if call["id"] in state["tools"]:
                    call["id"] += "--" + request.call_id
        decision = self._decision_from_message(message, finish_reason)
        if decision.answer:
            decision.answer = PublicText(request.input.messages).render(decision.answer)
        if state is not None:
            frame = hashlib.sha256(reasoning.encode()).hexdigest()
            state["frames"][frame] = reasoning
            if decision.kind == "action":
                state["tools"].update({call.action_id: frame for call in decision.action_requests})
            else:
                state["decisions"][self._decision_key(decision.kind, decision.answer, decision.missing_inputs)] = frame
        return decision

    def trace_messages(self, request):
        """Public decision evidence with opaque provider continuation removed."""
        return [{k:v for k,v in message.items() if k != "reasoning_content"} for message in self._messages(request)]

    def _tools(self, value: ReasoningInput):
        from backend.adapters.llm.codec_openai_chat import build_tools
        return build_tools(self, value)

    def _control_tools(self, purpose: str) -> list[ToolSpec]:
        from backend.adapters.llm.codec_openai_chat import build_control_tools
        return build_control_tools(self, purpose)

    def _messages(self, request: ModuleRequest[ReasoningInput]) -> list[dict]:
        from backend.adapters.llm.codec_openai_chat import build_chat_messages
        return build_chat_messages(self, request)

    def _payload(self, request: ModuleRequest[ReasoningInput]) -> dict:
        from backend.adapters.llm.codec_openai_chat import build_chat_payload
        return build_chat_payload(self, request)

    def _decision_from_message(self, message: dict, finish_reason: str | None, *, purpose="main"):
        from backend.adapters.llm.codec_openai_chat import decode_native_decision
        return decode_native_decision(self, message, finish_reason)

    async def decide(self, request: ModuleRequest[ReasoningInput]) -> DecisionProposal:
        began = perf_counter()
        tokens = None
        usage_metrics = None
        http_status = None
        finish_reason = None
        status = "failed"
        try:
            from backend.adapters.llm.codec_openai_chat import infer_run_mode

            response = await self.client.post(
                self.settings.model.endpoint,
                json=self._payload(request),
                headers={
                    "x-zhouxu-purpose": request.input.purpose,
                    "x-zhouxu-mode": infer_run_mode(request) or "",
                },
            )
            http_status = response.status_code
            if not response.is_success:
                raise upstream_status_error(self.settings, response.status_code, _sync_error_body(response))
            data = response.json()
            usage = data.get("usage")
            usage_metrics = extract_usage_metrics(self.settings.model.protocol, usage)
            if usage_metrics:
                tokens = usage_metrics["total_tokens"]
            elif isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
                tokens = usage["total_tokens"]
            choice = data["choices"][0]
            finish_reason = choice.get("finish_reason")
            decision = self._decode_message(request, choice["message"], finish_reason)
            status = "ok"
            if decision.answer:
                decision.answer = PublicText(request.input.messages).render(
                    decision.answer
                )
            return decision
        except EndpointPolicyError:
            raise PortError(self.settings.error("invalid_endpoint")) from None
        except httpx.RequestError:
            raise PortError(
                self.settings.error("model_unavailable", retryable=True)
            ) from None
        except (ValueError, KeyError, IndexError, TypeError, ValidationError):
            raise PortError(
                self.settings.error("model_invalid_response", retryable=True)
            ) from None
        finally:
            elapsed = perf_counter() - began
            self.note_usage(
                request.run_id,
                usage_metrics,
                duration_ms=int(elapsed * 1000),
                http_status=http_status,
                finish_reason=finish_reason,
            )
            log_model_usage(
                logging.getLogger(__name__),
                run_id=request.run_id,
                call_id=request.call_id,
                protocol=self.settings.model.protocol,
                model_name=self.settings.model.name,
                usage_metrics=usage_metrics,
                elapsed_seconds=elapsed,
            )
            try:
                self.events.emit(
                    RunEvent(
                        run_id=request.run_id,
                        call_id=request.call_id,
                        module="model",
                        phase="model",
                        status=status,
                        elapsed_seconds=elapsed,
                        total_tokens=tokens,
                        diagnostics={
                            "protocol": self.settings.model.protocol,
                            "model": self.settings.model.name,
                            **({"usage": usage_metrics} if usage_metrics else {}),
                        },
                    )
                )
            except Exception as exc:
                logging.getLogger(__name__).warning('events.emit failed: %s', exc)

    @staticmethod
    async def _async_error_body(response: httpx.Response) -> str:
        return await _async_error_body(response)

    async def decide_stream(self, request: ModuleRequest[ReasoningInput], on_delta: Callable[[str], Awaitable[None]]) -> DecisionProposal:
        from backend.adapters.llm.deepseek_stream import stream_decide
        return await stream_decide(self, request, on_delta)
