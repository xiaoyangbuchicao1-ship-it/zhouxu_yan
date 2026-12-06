"""进程内单会话串行调度器（直连 Harness Kernel + 双账原子通知钩子）。"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Protocol

from backend.contracts.harness.lifecycle import (
    DispatchResult,
    InputRequest,
    PersistedSession,
    RunEnvelope,
    RunStatus,
    SessionSnapshot,
)
from backend.contracts.modules.loop import RunInput, RunResult
from backend.contracts.ports import RunStore
from backend.contracts.schemas.core import Error
from backend.domains.agent.control import RunControl
from backend.domains.agent.recovery import prepare_checkpoint_for_continue, recovery_for_run
from backend.domains.agent.session_state import SessionRuntime, apply_run_outcome, restore_session_state

logger = logging.getLogger(__name__)


class RunExecutor(Protocol):
    async def execute(self, run: RunEnvelope, control: RunControl) -> RunResult: ...


class SchedulerCommandError(ValueError):
    """请求控制命令与当前 Run 状态不兼容。"""


class InMemoryRunScheduler:
    def __init__(
        self,
        executor: RunExecutor,
        store: RunStore | None = None,
        on_change=None,
        *,
        on_wait=None,
        max_restart_requeues: int = 1,
        max_concurrent_runs: int | None = None,
    ):
        self._executor = executor
        self._store = store
        self._sessions: dict[str, SessionRuntime] = {}
        self._lock = asyncio.Lock()
        self.on_change = on_change
        self.on_wait = on_wait
        self._max_restart_requeues = max(0, int(max_restart_requeues))
        raw_cap = os.environ.get("ZHOUXU_MAX_CONCURRENT_RUNS", "24").strip()
        cap = max_concurrent_runs if max_concurrent_runs is not None else (int(raw_cap) if raw_cap.isdigit() else 24)
        self._max_concurrent_runs = max(0, int(cap))
        self._global_semaphore = asyncio.Semaphore(self._max_concurrent_runs) if self._max_concurrent_runs > 0 else None
        self._running_executions = 0
        self._waiting_for_slot = 0

    async def recover(self) -> None:
        discover = getattr(self._store, "list_sessions", None)
        if discover:
            for session_id in await discover():
                await self._ensure_session(session_id)

    async def shutdown(self) -> None:
        async with self._lock:
            tasks = [task for s in self._sessions.values() for task in s.tasks.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def runtime_stats(self) -> dict[str, int]:
        queued = sum(len(s.queue) for s in self._sessions.values())
        active_sessions = sum(1 for s in self._sessions.values() if s.active_run_id is not None)
        return {
            "active_runs": self._running_executions,
            "waiting_for_slot": self._waiting_for_slot,
            "session_queued": queued,
            "queued_runs": self._waiting_for_slot + queued,
            "active_sessions": active_sessions,
            "max_concurrent_runs": self._max_concurrent_runs,
        }

    async def submit(
        self,
        *,
        session_id: str,
        payload: Any,
        task_id: str | None = None,
        account_id: str | None = None,
        client_request_id: str | None = None,
        retry_of_run_id: str | None = None,
        conversation_id: str | None = None,
    ) -> DispatchResult:
        await self._ensure_session(session_id)
        async with self._lock:
            session = self._session(session_id)
            if client_request_id:
                for existing in session.runs.values():
                    if existing.client_request_id == client_request_id and existing.account_id == account_id:
                        return self._result_locked(session, existing)
            if retry_of_run_id is not None:
                prev = self._require_run(session, retry_of_run_id)
                if prev.account_id != account_id:
                    raise SchedulerCommandError("retry source is not accessible")
            run = RunEnvelope(
                session_id=session_id,
                conversation_id=conversation_id or session_id,
                account_id=account_id,
                task_id=task_id,
                payload=payload,
                client_request_id=client_request_id,
                retry_of_run_id=retry_of_run_id,
            )
            session.runs[run.run_id] = run
            session.queue.append(run.run_id)
            await self._persist_locked(session)
        await self._dispatch(session_id)
        return self._result(session_id, run.run_id)

    async def continue_run(
        self, *, session_id: str, run_id: str, guidance: str | None = None, payload: Any | None = None
    ) -> DispatchResult:
        await self._ensure_session(session_id)
        async with self._lock:
            session = self._require_session(session_id)
            run = self._require_run(session, run_id)
            if run.status in {"running", "queued"}:
                return self._result_locked(session, run)
            if run.status not in {"paused", "failed"} or not recovery_for_run(run).can_continue:
                raise SchedulerCommandError("run cannot be continued")
            still_stopping = run_id in session.tasks
            prepared = prepare_checkpoint_for_continue(run.execution_state, error_code=run.error.code if run.error else None)
            prepared["delivered_stages"] = []
            existing_guidance = list(prepared.get("continuation_guidance", []))
            run.status, run.error, run.completed_at = "queued", None, None
            run.restart_requeue_count = 0
            run.execution_state = prepared
            run.continuation_guidance = existing_guidance[-8:]
            if payload is not None:
                run.payload = payload
            payload_obj = run.payload
            if isinstance(payload_obj, dict):
                facts = payload_obj.get("facts")
                if isinstance(facts, dict) and isinstance(facts.get("user_answers"), dict):
                    facts["user_answers"] = {k: v for k, v in facts["user_answers"].items() if not str(k).startswith("steer:")}
            elif hasattr(payload_obj, "facts") and isinstance(payload_obj.facts, dict):
                answers = payload_obj.facts.get("user_answers")
                if isinstance(answers, dict):
                    cleaned_answers = {k: v for k, v in answers.items() if not str(k).startswith("steer:")}
                    if cleaned_answers != answers:
                        new_facts = {**payload_obj.facts, "user_answers": cleaned_answers}
                        run.payload = payload_obj.model_copy(update={"facts": new_facts})
            g = (guidance or "").strip() or (
                "用户点击了继续处理：请忽略早先的暂停、汇报或确认请求，不要重复上一次已展示的说明，直接从断点执行未完成步骤并交付最终成果。"
            )
            if not run.continuation_guidance or run.continuation_guidance[-1] != g:
                run.continuation_guidance.append(g)
                run.continuation_guidance = run.continuation_guidance[-8:]
                run.execution_state["continuation_guidance"] = run.continuation_guidance
            if run.partial_output:
                run.execution_state["resume_visible_output"] = run.partial_output
            run.revision += 1
            for key in list(run.pending_request_ids):
                session.requests[key].status = "cancelled"
            run.pending_request_ids = []
            if not still_stopping:
                session.queue.appendleft(run_id)
            await self._persist_locked(session)
        await self._dispatch(session_id)
        return self._result(session_id, run_id)

    async def resume(
        self, *, session_id: str, run_id: str, request_id: str, answer: Any, payload: Any | None = None
    ) -> DispatchResult:
        await self._ensure_session(session_id)
        async with self._lock:
            session = self._require_session(session_id)
            run = self._require_run(session, run_id)
            req = session.requests.get(request_id)
            if run.status != "waiting_user" or req is None or req.run_id != run_id or req.status != "pending":
                raise SchedulerCommandError("run is not waiting for this request")
            if req.kind == "mode_upgrade" and payload is None:
                raise SchedulerCommandError("mode choice requires the workbench resume command")
            req.status = "answered"
            req.answer = answer
            run.answers[request_id] = answer
            if payload is not None:
                run.payload = payload
            run.pending_request_ids.remove(request_id)
            run.revision += 1
            if run.pending_request_ids:
                await self._persist_locked(session)
                return self._result_locked(session, run)
            run.status = "queued"
            session.queue.appendleft(run_id)
            await self._persist_locked(session)
        await self._dispatch(session_id)
        return self._result(session_id, run_id)

    async def steer(self, *, session_id: str, run_id: str, payload: Any) -> DispatchResult:
        await self._ensure_session(session_id)
        async with self._lock:
            session = self._require_session(session_id)
            run = self._require_run(session, run_id)
            if run.status != "running" or session.active_run_id != run_id:
                raise SchedulerCommandError("only the active Run can be steered")
            if isinstance(payload, RunInput):
                orig = RunInput.model_validate(run.payload)
                payload = payload.model_copy(update={
                    "thinking_mode": orig.thinking_mode,
                    "mode": orig.mode,
                    "model_profile_id": orig.model_profile_id,
                    "model_snapshot": orig.model_snapshot,
                })
            run.payload = payload
            run.revision += 1
            session.controls[run_id].cancel("steer")
            await self._persist_locked(session)
            return self._result_locked(session, run)

    async def pause(self, *, session_id: str, run_id: str) -> DispatchResult:
        return await self._cancel(session_id=session_id, run_id=run_id, terminal="paused")

    async def cancel(self, *, session_id: str, run_id: str) -> DispatchResult:
        return await self._cancel(session_id=session_id, run_id=run_id, terminal="cancelled")

    async def set_partial(self, *, session_id: str, run_id: str, partial_output: str | None) -> RunEnvelope:
        await self._ensure_session(session_id)
        async with self._lock:
            session = self._require_session(session_id)
            run = self._require_run(session, run_id)
            if partial_output:
                run.partial_output = partial_output
                if run.status != "succeeded":
                    run.output = None
                await self._persist_locked(session)
            return run.model_copy(deep=True)

    async def get_run(self, *, session_id: str, run_id: str) -> RunEnvelope:
        await self._ensure_session(session_id)
        async with self._lock:
            run = self._require_run(self._require_session(session_id), run_id)
            self._refresh_last_sequence(run)
            return run.model_copy(deep=True)

    async def get_input_request(self, *, session_id: str, request_id: str) -> InputRequest:
        await self._ensure_session(session_id)
        async with self._lock:
            req = self._require_session(session_id).requests.get(request_id)
            if req is None:
                raise SchedulerCommandError("input request not found")
            return req.model_copy(deep=True)

    async def snapshot(self, *, session_id: str) -> SessionSnapshot:
        await self._ensure_session(session_id)
        async with self._lock:
            s = self._require_session(session_id)
            for run in s.runs.values():
                self._refresh_last_sequence(run)
            return SessionSnapshot(
                session_id=session_id,
                active_run_id=s.active_run_id,
                queued_run_ids=list(s.queue),
                waiting_run_ids=[rid for rid, r in s.runs.items() if r.status == "waiting_user"],
                runs=[r.model_copy(deep=True) for r in s.runs.values()],
            )

    def _refresh_last_sequence(self, run: RunEnvelope) -> None:
        visible = getattr(self._store, "visible", None)
        if visible is None:
            return
        _, sequence = visible(run.run_id)
        run.last_sequence = max(run.last_sequence, sequence)

    async def _cancel(self, *, session_id: str, run_id: str, terminal: RunStatus) -> DispatchResult:
        await self._ensure_session(session_id)
        async with self._lock:
            session = self._require_session(session_id)
            run = self._require_run(session, run_id)
            if terminal == "paused" and run.status in {"succeeded", "failed", "cancelled", "paused", "pausing"}:
                return self._result_locked(session, run)
            if terminal == "cancelled" and run.status in {"succeeded", "failed", "cancelled"}:
                return self._result_locked(session, run)
            run.status = terminal if terminal == "cancelled" else "pausing"
            if terminal == "cancelled":
                run.completed_at = datetime.now(timezone.utc)
                for key in list(run.pending_request_ids):
                    if key in session.requests:
                        session.requests[key].status = "cancelled"
                run.pending_request_ids = []
            run.revision += 1
            if run_id in session.queue:
                session.queue.remove(run_id)
            ctrl = session.controls.get(run_id)
            if ctrl is not None:
                ctrl.cancel("cancel" if terminal == "cancelled" else "pause")
            elif terminal == "paused":
                run.status = "paused"
                run.paused_at = datetime.now(timezone.utc)
            should_dispatch = session.active_run_id != run_id
            await self._persist_locked(session)
        if should_dispatch:
            await self._dispatch(session_id)
        return self._result(session_id, run_id)

    async def _execute(self, session_id: str, run_id: str, control: RunControl) -> None:
        async with self._lock:
            session = self._sessions.get(session_id)
            if session is None or run_id not in session.runs:
                return
            run = session.runs[run_id]
            elapsed_before = run.active_elapsed_ms
            exec_input = run.model_copy(deep=True)

        async def checkpoint(state: dict) -> None:
            async with self._lock:
                cur = self._require_run(session, run_id)
                if session.controls.get(run_id) is not control:
                    return
                cur.execution_state = state
                cur.context_compaction_count = state.get("context_compaction_count", 0)
                await self._persist_locked(session)

        control.checkpoint = checkpoint
        outcome: RunResult | None = None
        acquired = False
        if self._global_semaphore is not None:
            self._waiting_for_slot += 1
            if self._global_semaphore.locked() and self.on_wait is not None:
                self.on_wait(run)
            try:
                await self._global_semaphore.acquire()
                acquired = True
            finally:
                self._waiting_for_slot = max(0, self._waiting_for_slot - 1)

        self._running_executions += 1
        try:
            outcome = await self._executor.execute(exec_input, control)
        except asyncio.CancelledError as exc:
            outcome = getattr(exc, "run_result", None) or RunResult(run_id=run_id, status="cancelled", error=Error(code="cancelled", message="run cancelled"), elapsed_seconds=0)
        except Exception as exc:
            logger.error("executor failed run=%s err=%s", run_id, exc, exc_info=True)
            outcome = RunResult(run_id=run_id, status="failed", error=Error(code="executor_failed", message=str(exc)[:200]), execution_state=dict(run.execution_state), elapsed_seconds=0)
        finally:
            self._running_executions = max(0, self._running_executions - 1)
            if acquired and self._global_semaphore is not None:
                self._global_semaphore.release()

        async with self._lock:
            session = self._sessions.get(session_id)
            if session is None or run_id not in session.runs:
                return
            run = session.runs[run_id]
            if run.status in {"cancelled", "pausing"}:
                if outcome.answer:
                    run.partial_output, run.output = outcome.answer, None
                    run.revision += 1
                run.execution_state = outcome.execution_state
                if run.status == "pausing":
                    run.status, run.paused_at = "paused", datetime.now(timezone.utc)
            elif control.reason == "steer":
                run.execution_state = outcome.execution_state or run.execution_state
                run.status = "queued"
                session.queue.appendleft(run_id)
            else:
                apply_run_outcome(session, run, outcome)
            run.active_elapsed_ms = max(run.active_elapsed_ms, elapsed_before + int(outcome.elapsed_seconds * 1000))
            run.segment_started_at = None
            run.wall_elapsed_ms = int((datetime.now(timezone.utc) - run.created_at).total_seconds() * 1000)
            session.active_run_id = None
            session.controls.pop(run_id, None)
            session.tasks.pop(run_id, None)
            await self._persist_locked(session)
            await self._dispatch_locked(session)

    async def _dispatch(self, session_id: str) -> None:
        async with self._lock:
            await self._dispatch_locked(self._require_session(session_id))

    async def _dispatch_locked(self, session: SessionRuntime) -> None:
        if session.active_run_id is not None:
            return
        while session.queue:
            run_id = session.queue.popleft()
            run = session.runs[run_id]
            if run.status != "queued":
                continue
            run.status = "running"
            run.started_at = run.started_at or datetime.now(timezone.utc)
            run.segment_started_at = datetime.now(timezone.utc)
            ctrl = RunControl()
            session.active_run_id = run_id
            session.controls[run_id] = ctrl
            session.tasks[run_id] = asyncio.create_task(self._execute(session.session_id, run_id, ctrl))
            await self._persist_locked(session)
            return

    async def discard_session(self, session_id: str) -> list[str]:
        return await self.force_discard_session(session_id)

    async def force_discard_session(self, session_id: str) -> list[str]:
        tasks: list[asyncio.Task] = []
        run_ids: list[str] = []
        async with self._lock:
            session = self._sessions.pop(session_id, None)
            if session is not None:
                run_ids = list(session.runs)
                for ctrl in session.controls.values():
                    ctrl.cancel("cancel")
                tasks = list(session.tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if hasattr(self._store, "delete_session"):
            run_ids = list(dict.fromkeys(run_ids + self._store.delete_session(session_id)))
        return run_ids

    async def force_remove_run(self, session_id: str, run_id: str) -> bool:
        task = None
        async with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                ctrl = session.controls.pop(run_id, None)
                if ctrl:
                    ctrl.cancel("cancel")
                task = session.tasks.pop(run_id, None)
                while run_id in session.queue:
                    session.queue.remove(run_id)
                session.runs.pop(run_id, None)
                for req_id in [k for k, v in session.requests.items() if v.run_id == run_id]:
                    session.requests.pop(req_id, None)
                if session.active_run_id == run_id:
                    session.active_run_id = None
                if session.runs:
                    await self._persist_locked(session)
                else:
                    self._sessions.pop(session_id, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if hasattr(self._store, "delete_run"):
            self._store.delete_run(session_id, run_id)
        return True

    async def _ensure_session(self, session_id: str) -> None:
        if self._store is None:
            async with self._lock:
                self._session(session_id)
            return
        restored = False
        async with self._lock:
            if session_id in self._sessions:
                return
            stored = await self._store.load(session_id=session_id)
            s = self._session(session_id)
            if stored is not None:
                restore_session_state(s, stored, max_restart_requeues=self._max_restart_requeues)
                restored = True
        if restored:
            async with self._lock:
                s = self._require_session(session_id)
                await self._persist_locked(s)
                await self._dispatch_locked(s)

    async def _persist_locked(self, session: SessionRuntime) -> None:
        if self._store is not None:
            for run in session.runs.values():
                self._refresh_last_sequence(run)
            await self._store.save(
                PersistedSession(
                    snapshot=SessionSnapshot(
                        session_id=session.session_id,
                        active_run_id=session.active_run_id,
                        queued_run_ids=list(session.queue),
                        waiting_run_ids=[rid for rid, r in session.runs.items() if r.status == "waiting_user"],
                        runs=[r.model_copy(deep=True) for r in session.runs.values()],
                    ),
                    input_requests=[req.model_copy(deep=True) for req in session.requests.values()],
                )
            )
        if self.on_change:
            for run in session.runs.values():
                self.on_change(run)

    def _session(self, session_id: str) -> SessionRuntime:
        return self._sessions.setdefault(session_id, SessionRuntime(session_id))

    def _require_session(self, session_id: str) -> SessionRuntime:
        s = self._sessions.get(session_id)
        if s is None:
            raise SchedulerCommandError("session not found")
        return s

    @staticmethod
    def _require_run(session: SessionRuntime, run_id: str) -> RunEnvelope:
        r = session.runs.get(run_id)
        if r is None:
            raise SchedulerCommandError("run not found")
        return r

    def _result(self, session_id: str, run_id: str) -> DispatchResult:
        s = self._require_session(session_id)
        return self._result_locked(s, self._require_run(s, run_id))

    @staticmethod
    def _result_locked(session: SessionRuntime, run: RunEnvelope) -> DispatchResult:
        return DispatchResult(session_id=session.session_id, run_id=run.run_id, status=run.status, input_request_ids=list(run.pending_request_ids))
