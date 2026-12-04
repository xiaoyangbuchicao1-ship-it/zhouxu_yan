"""调度器会话状态与终态结果投影辅助。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from backend.contracts.harness.lifecycle import InputRequest, PersistedSession, RunEnvelope
from backend.contracts.modules.loop import RunResult
from backend.contracts.schemas.core import Error
from backend.domains.agent.control import RunControl
from backend.domains.agent.policies.clarifier import build_input_request


@dataclass
class SessionRuntime:
    session_id: str
    runs: dict[str, RunEnvelope] = field(default_factory=dict)
    requests: dict[str, InputRequest] = field(default_factory=dict)
    queue: deque[str] = field(default_factory=deque)
    active_run_id: str | None = None
    controls: dict[str, RunControl] = field(default_factory=dict)
    tasks: dict[str, object] = field(default_factory=dict)


def restore_session_state(
    session: SessionRuntime,
    stored: PersistedSession,
    *,
    max_restart_requeues: int = 1,
) -> None:
    snapshot = stored.snapshot
    session.runs = {run.run_id: run.model_copy(deep=True) for run in snapshot.runs}
    session.requests = {req.request_id: req.model_copy(deep=True) for req in stored.input_requests}
    session.queue = deque(
        run_id
        for run_id in snapshot.queued_run_ids
        if run_id in session.runs and session.runs[run_id].status == "queued"
    )
    session.active_run_id = None
    for run in session.runs.values():
        if not run.continuation_guidance:
            saved_guidance = run.execution_state.get("continuation_guidance", [])
            if isinstance(saved_guidance, list) and all(isinstance(i, str) for i in saved_guidance):
                run.continuation_guidance = saved_guidance[-8:]
        if run.status == "pausing":
            run.status = "paused"
            run.paused_at = datetime.now(timezone.utc)
            run.revision += 1
        elif run.status == "running":
            if run.partial_output:
                run.execution_state.setdefault("schema_version", 2)
                run.execution_state["resume_visible_output"] = run.partial_output
            if run.restart_requeue_count >= max_restart_requeues:
                run.status = "failed"
                run.error = Error(
                    code="restart_interrupted",
                    message="服务重启中断了这次任务，已停止自动重排；进度已保留，如需继续请手动点击继续。",
                    retryable=True,
                )
                run.completed_at = datetime.now(timezone.utc)
                run.revision += 1
                continue
            run.restart_requeue_count += 1
            run.status = "queued"
            run.error = None
            run.revision += 1
            if run.run_id not in session.queue:
                session.queue.appendleft(run.run_id)


def apply_run_outcome(session: SessionRuntime, run: RunEnvelope, outcome: RunResult) -> None:
    if outcome.status == "succeeded":
        run.output = outcome.answer
        run.partial_output = None
    elif outcome.answer:
        run.partial_output = outcome.answer
        run.output = None
    run.error = outcome.error
    run.completed_units = outcome.completed_units
    run.total_units = outcome.total_units
    run.current_unit = outcome.current_unit
    run.execution_state = outcome.execution_state
    run.context_compaction_count = outcome.execution_state.get("context_compaction_count", 0)
    run.revision += 1
    if outcome.status in {"succeeded", "failed", "cancelled"}:
        run.completed_at = datetime.now(timezone.utc)
    if outcome.status in {"succeeded", "failed", "cancelled"}:
        run.status = outcome.status  # type: ignore[assignment]
        return
    if outcome.status == "waiting_user":
        run.status = "waiting_user"
        if outcome.input_requests:
            for spec in outcome.input_requests:
                req = InputRequest(session_id=run.session_id, run_id=run.run_id, **spec)
                session.requests[req.request_id] = req
                run.pending_request_ids.append(req.request_id)
            return
        questions = outcome.missing_inputs or [
            outcome.error.message if outcome.error is not None else "请补充继续执行所需的必要信息。"
        ]
        # C3: 一次追问所有问题统一打包进单张 ClarificationBatch InputRequest
        req = build_input_request(session_id=run.session_id, run_id=run.run_id, raw_questions=questions)
        session.requests[req.request_id] = req
        run.pending_request_ids.append(req.request_id)
        return
    if outcome.status == "yielded":
        run.status = "queued"
        session.queue.appendleft(run.run_id)
        return
    run.status = "failed"
    run.error = Error(code="invalid_executor_status", message="invalid run status")
