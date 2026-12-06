"""Run 生命周期协调器：同步 hot ledger (SQLiteRunStore) 与 steady ledger (conversation_runs)。"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from backend.adapters.storage.run_store import SQLiteRunStore
from backend.contracts.events.streaming import StreamEvent
from backend.contracts.harness.lifecycle import DispatchResult, RunEnvelope, SessionSnapshot
from backend.contracts.modules.loop import RunInput, RunResult
from backend.domains.agent.scheduler import InMemoryRunScheduler, SchedulerCommandError
from backend.domains.workspace.conversations import WorkspaceService
from backend.domains.workspace.run_projection import sync_run_to_ledger


class UnavailableRunExecutor:
    """Safe startup fallback when model credentials are missing."""

    def __init__(self, error):
        self.error = error

    async def execute(self, run, control):
        return RunResult(run_id=run.run_id, status="failed", error=self.error, elapsed_seconds=0)


class RunCoordinator:
    """保证每一步生命周期提交/续接/暂停/终止/恢复双账 1:1 严格一致。"""

    def __init__(
        self,
        executor,
        *,
        run_store: SQLiteRunStore | None,
        workspace_service: WorkspaceService | None = None,
        max_concurrent_runs: int | None = None,
        event_hub=None,
    ):
        self.run_store = run_store
        self.workspace_service = workspace_service
        self.event_hub = event_hub
        self.scheduler = InMemoryRunScheduler(
            executor,
            run_store,
            on_change=self._on_run_change,
            on_wait=self._on_run_wait,
            max_concurrent_runs=max_concurrent_runs,
        )

    def _on_run_wait(self, run: RunEnvelope) -> None:
        if self.event_hub is None:
            return
        self.event_hub.bind_run_conversation(run.run_id, run.conversation_id or run.session_id)
        self.event_hub.emit_stream(
            StreamEvent(
                run_id=run.run_id,
                type="progress",
                event_type="node",
                stage="server_busy",
                label="服务器繁忙，请稍后再试",
            )
        )

    def _on_run_change(self, run: RunEnvelope) -> None:
        if self.workspace_service is None or not run.account_id:
            return
        sync_run_to_ledger(self.workspace_service, account_id=run.account_id, run=run)

    async def recover(self) -> None:
        await self.scheduler.recover()

    async def shutdown(self) -> None:
        await self.scheduler.shutdown()

    async def submit(
        self,
        *,
        session_id: str,
        payload: RunInput,
        task_id: str | None = None,
        account_id: str | None = None,
        client_request_id: str | None = None,
        retry_of_run_id: str | None = None,
        conversation_id: str | None = None,
    ) -> tuple[DispatchResult, RunEnvelope]:
        dispatch = await self.scheduler.submit(
            session_id=session_id, payload=payload, task_id=task_id, account_id=account_id,
            client_request_id=client_request_id, retry_of_run_id=retry_of_run_id,
            conversation_id=conversation_id,
        )
        run = await self.scheduler.get_run(session_id=session_id, run_id=dispatch.run_id)
        if account_id and self.workspace_service is not None:
            sync_run_to_ledger(self.workspace_service, account_id=account_id, run=run)
        return dispatch, run

    async def set_partial(self, *, session_id: str, run_id: str, partial_output: str | None) -> RunEnvelope:
        run = await self.scheduler.set_partial(session_id=session_id, run_id=run_id, partial_output=partial_output)
        if run.account_id and self.workspace_service is not None:
            sync_run_to_ledger(self.workspace_service, account_id=run.account_id, run=run)
        return run

    async def continue_run(self, *, session_id: str, run_id: str, guidance: str | None = None, payload: RunInput | None = None) -> tuple[DispatchResult, RunEnvelope]:
        dispatch = await self.scheduler.continue_run(session_id=session_id, run_id=run_id, guidance=guidance, payload=payload)
        run = await self.scheduler.get_run(session_id=session_id, run_id=run_id)
        if run.account_id and self.workspace_service is not None:
            sync_run_to_ledger(self.workspace_service, account_id=run.account_id, run=run)
        return dispatch, run

    async def resume(self, *, session_id: str, run_id: str, request_id: str, answer: Any, payload: RunInput | None = None) -> tuple[DispatchResult, RunEnvelope]:
        dispatch = await self.scheduler.resume(session_id=session_id, run_id=run_id, request_id=request_id, answer=answer, payload=payload)
        run = await self.scheduler.get_run(session_id=session_id, run_id=run_id)
        if run.account_id and self.workspace_service is not None:
            sync_run_to_ledger(self.workspace_service, account_id=run.account_id, run=run)
        return dispatch, run

    async def steer(self, *, session_id: str, run_id: str, payload: RunInput) -> tuple[DispatchResult, RunEnvelope]:
        existing = await self.scheduler.get_run(session_id=session_id, run_id=run_id)
        original = RunInput.model_validate(existing.payload)
        facts = dict(original.facts)
        facts.update(payload.facts)
        updates = dict(facts.get("user_answers", {}))
        updates["steer:" + uuid4().hex] = payload.text
        facts["user_answers"] = updates
        merged = original.model_copy(
            update={
                "facts": facts,
                "material_ids": payload.material_ids or original.material_ids,
                "constraints": list(dict.fromkeys(original.constraints + payload.constraints)),
                "attached_material_ids": list(dict.fromkeys(original.attached_material_ids + payload.attached_material_ids)),
            }
        )
        dispatch = await self.scheduler.steer(session_id=session_id, run_id=run_id, payload=merged)
        run = await self.scheduler.get_run(session_id=session_id, run_id=run_id)
        if run.account_id and self.workspace_service is not None:
            sync_run_to_ledger(self.workspace_service, account_id=run.account_id, run=run)
        return dispatch, run

    async def pause(self, *, session_id: str, run_id: str) -> tuple[DispatchResult, RunEnvelope]:
        dispatch = await self.scheduler.pause(session_id=session_id, run_id=run_id)
        run = await self.scheduler.get_run(session_id=session_id, run_id=run_id)
        if run.account_id and self.workspace_service is not None:
            sync_run_to_ledger(self.workspace_service, account_id=run.account_id, run=run)
        return dispatch, run

    async def cancel(self, *, session_id: str, run_id: str) -> tuple[DispatchResult, RunEnvelope]:
        dispatch = await self.scheduler.cancel(session_id=session_id, run_id=run_id)
        run = await self.scheduler.get_run(session_id=session_id, run_id=run_id)
        if run.account_id and self.workspace_service is not None:
            sync_run_to_ledger(self.workspace_service, account_id=run.account_id, run=run)
        return dispatch, run

    async def run(self, *, session_id: str, run_id: str) -> RunEnvelope:
        return await self.scheduler.get_run(session_id=session_id, run_id=run_id)

    async def request(self, *, session_id: str, request_id: str):
        return await self.scheduler.get_input_request(session_id=session_id, request_id=request_id)

    async def session(self, *, session_id: str) -> SessionSnapshot:
        return await self.scheduler.snapshot(session_id=session_id)

    async def discard_session(self, *, session_id: str) -> list[str]:
        return await self.scheduler.discard_session(session_id)

    async def force_discard_session(self, *, session_id: str) -> list[str]:
        return await self.scheduler.force_discard_session(session_id)

    async def force_remove_run(self, *, session_id: str, run_id: str) -> bool:
        return await self.scheduler.force_remove_run(session_id, run_id)
