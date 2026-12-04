"""Real connectivity probe: the runtime adapter must stream a tool call and accept its result."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from uuid import uuid4

from backend.config.settings import Settings
from backend.contracts.modules.loop import PerceivedContext, ReasoningInput, ToolSpec
from backend.contracts.modules.perception import ContextAssembly, ContextItem, ContextLink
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


def _round_state(round_no: int) -> ContextItem:
    # Real Runs re-assemble per-round state ahead of earlier turns; the probe does the
    # same so a protocol that binds reasoning to the prefix is exercised, not bypassed.
    return ContextItem(id="task-state:probe", type="message", source="memory", kind="task.state", role="user",
                       body={"round": round_no, "observations": round_no - 1})


def probe_request(settings: Settings, items: list[ContextItem], *, run_id: str = "probe-run", round_no: int | None = None) -> ModuleRequest[ReasoningInput]:
    user = ContextItem(id="current-user", type="message", source="user", role="user", body={"goal": PROBE_GOAL})
    state = [_round_state(round_no)] if round_no is not None else []
    items = [*state, user, *items]
    return ModuleRequest(run_id=run_id, call_id=f"probe-{uuid4().hex[:8]}", input=ReasoningInput(
        perceived=PerceivedContext(run_id=run_id, assembly=ContextAssembly(), items=items),
        tools=[PROBE_TOOL],
    ))


async def _ignore(_text: str) -> None:
    return None


async def probe_model_session(model, settings: Settings, *, timeout_seconds: float = PROBE_TIMEOUT_SECONDS) -> SessionProbeResult:
    """Two streamed rounds through the same adapter, headers and thinking params as a Run.

    The whole probe is bounded; a hung upstream is reported as ``probe_timeout``."""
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
            first = await bounded(probe_request(settings, [], run_id=run_id, round_no=1))
        except asyncio.TimeoutError:
            return failed("stream", "probe_timeout")
        except PortError as exc:
            return failed("stream", exc.error.code, exc)
        if first.incomplete:
            return failed("stream", first.finish_reason or "probe_incomplete")
        calls = [a for a in first.action_requests if a.tool_name == PROBE_TOOL.name]
        if first.kind != "action" or not calls:
            return failed("tool_call", "probe_tool_not_called")
        dumped = [a.model_dump() for a in calls]
        items = [ContextItem(id="probe-calls", type="tool_call", source="reasoning", role="assistant", origin_run_id=run_id, body={"calls": dumped})]
        items += [
            ContextItem(id=f"probe-result-{i}", type="tool_result", source="action", role="tool", origin_run_id=run_id,
                        body={**call, "result": PROBE_RESULT}, links=[ContextLink(relation="responds_to", target_id="probe-calls")])
            for i, call in enumerate(dumped)
        ]
        try:
            second = await bounded(probe_request(settings, items, run_id=run_id, round_no=2))
        except asyncio.TimeoutError:
            return failed("tool_result", "probe_timeout")
        except PortError as exc:
            return failed("tool_result", exc.error.code, exc)
        if second.incomplete:
            return failed("tool_result", second.finish_reason or "probe_incomplete")
        return SessionProbeResult(ok=True, latency_ms=int((time.monotonic() - started) * 1000))
    finally:
        model.close_run(run_id)
