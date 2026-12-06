"""Real connectivity probe: the runtime adapter must stream a tool call and accept its result."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from uuid import uuid4

from backend.config.settings import Settings
from backend.contracts.modules.loop import LedgerMessage, ReasoningInput, ToolSpec
from backend.contracts.schemas.core import ModuleRequest, PortError

PROBE_TOOL = ToolSpec(
    name="zhouxu_probe_lookup",
    description="连通性自检工具：按关键词查询一条记录。",
    parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
)
PROBE_GOAL = "连通性自检：请先调用 zhouxu_probe_lookup 工具查询“舟序”，拿到结果后用一句话回复。"
PROBE_RESULT = {"text": "舟序：海事法律研究助手。"}
PROBE_TIMEOUT_SECONDS = 90.0


@dataclass(frozen=True)
class SessionProbeResult:
    ok: bool
    latency_ms: int
    stage: str | None = None  # "stream" | "tool_call" | "tool_result"
    http_status: int | None = None
    error_code: str | None = None
    upstream_message: str | None = None


def probe_request(settings: Settings, extra_messages: list[LedgerMessage], *, run_id: str = "probe-run") -> ModuleRequest[ReasoningInput]:
    messages = [LedgerMessage(role="user", name="current_user_request", origin_run_id=run_id, content=PROBE_GOAL), *extra_messages]
    return ModuleRequest(
        run_id=run_id,
        call_id=f"probe-{uuid4().hex[:8]}",
        context={"mode": "chat"},
        input=ReasoningInput(
            run_id=run_id,
            system_prompt="你是连通性自检助手。严格按用户指令先调用工具再回答。",
            messages=messages,
            tools=[PROBE_TOOL],
            mode="chat",
        ),
    )


async def _ignore(_text: str) -> None:
    return None


async def probe_model_session(model, settings: Settings, *, timeout_seconds: float = PROBE_TIMEOUT_SECONDS) -> SessionProbeResult:
    """Two streamed rounds through the same adapter, headers and thinking params as a Run."""
    run_id, started = f"probe-{uuid4().hex}", time.monotonic()
    deadline = started + timeout_seconds

    async def bounded(request):
        return await asyncio.wait_for(model.decide_stream(request, _ignore), timeout=max(0.001, deadline - time.monotonic()))

    def failed(stage: str, code: str, exc: PortError | None = None) -> SessionProbeResult:
        detail = exc.detail if exc is not None else {}
        return SessionProbeResult(
            ok=False, latency_ms=int((time.monotonic() - started) * 1000), stage=stage,
            http_status=detail.get("http_status"), error_code=code,
            upstream_message=detail.get("upstream_message"),
        )

    try:
        try:
            first = await bounded(probe_request(settings, [], run_id=run_id))
        except asyncio.TimeoutError:
            return failed("stream", "probe_timeout")
        except PortError as exc:
            return failed("stream", exc.error.code, exc)
        if first.incomplete:
            return failed("stream", first.finish_reason or "probe_incomplete")
        calls = [a for a in first.action_requests if a.tool_name == PROBE_TOOL.name]
        if first.kind != "action" or not calls:
            return failed("tool_call", "probe_tool_not_called")
        extra = [
            LedgerMessage(
                role="assistant",
                origin_run_id=run_id,
                tool_calls=[
                    {
                        "id": a.action_id,
                        "type": "function",
                        "function": {"name": a.tool_name, "arguments": json.dumps(a.arguments, ensure_ascii=False)},
                    }
                    for a in calls
                ],
            ),
            *[
                LedgerMessage(
                    role="tool",
                    origin_run_id=run_id,
                    tool_call_id=a.action_id,
                    tool_name=a.tool_name,
                    content=json.dumps(PROBE_RESULT, ensure_ascii=False),
                )
                for a in calls
            ],
        ]
        try:
            second = await bounded(probe_request(settings, extra, run_id=run_id))
        except asyncio.TimeoutError:
            return failed("tool_result", "probe_timeout")
        except PortError as exc:
            return failed("tool_result", exc.error.code, exc)
        if second.incomplete:
            return failed("tool_result", second.finish_reason or "probe_incomplete")
        return SessionProbeResult(ok=True, latency_ms=int((time.monotonic() - started) * 1000))
    finally:
        model.close_run(run_id)
