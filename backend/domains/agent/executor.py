"""Adapter from the RunCoordinator/scheduler to the single-Run Agent Kernel (Harness)."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from backend.contracts.events.streaming import visible_text
from backend.contracts.harness.lifecycle import RunEnvelope
from backend.contracts.modules.loop import RunInput, RunResult
from backend.contracts.modules.memory import MemoryRecord
from backend.core.errors import AppError
from backend.domains.agent.control import RunControl
from backend.domains.agent.kernel import Harness


class HarnessRunExecutor:
    """Execute one Harness run while preserving scheduler correlation & artifacts."""

    def __init__(
        self,
        harness: Harness,
        *,
        answer_fact_key: str = "user_answers",
        material_service=None,
        history_service=None,
        harnesses: dict[str, Harness] | None = None,
        execution_tools=None,
    ):
        self._harness = harness
        self._harnesses = harnesses or {}
        self._answer_fact_key = answer_fact_key
        self._material_service = material_service
        self._history_service = history_service
        self._execution_tools = execution_tools or getattr(harness, "execution_tools", None)

    async def execute(self, run: RunEnvelope, control: RunControl) -> RunResult:
        value = RunInput.model_validate(run.payload)
        mode = value.thinking_mode or self._harness.settings.model.thinking_mode
        harness = self._harnesses.get(mode, self._harness)
        if self._harnesses and mode not in self._harnesses:
            raise ValueError("unsupported_thinking_mode")
        recovery = dict(run.execution_state)
        if recovery and recovery.get("schema_version") != 2:
            raise RuntimeError("execution_checkpoint_migration_required")
        baseline = recovery.get("workspace_baseline")
        if baseline is None and self._execution_tools is not None and hasattr(self._execution_tools, "snapshot_baseline"):
            baseline = await asyncio.to_thread(
                self._execution_tools.snapshot_baseline,
                run.run_id,
                account_id=run.account_id,
                conversation_id=run.conversation_id or run.session_id,
            )
            recovery["workspace_baseline"] = baseline
        if run.continuation_guidance:
            recovery["continuation_guidance"] = list(run.continuation_guidance)
        visible = recovery.pop("resume_visible_output", None)
        if visible:
            stages = list(recovery.get("delivered_stages", []))
            prefix = "\n\n".join(stages)
            draft = visible[len(prefix):].lstrip("\n") if prefix and visible.startswith(prefix) else visible
            if draft:
                stages.append(draft)
                recovery["delivered_stages"] = stages
                records = list(recovery.get("records", []))
                records.append(
                    MemoryRecord(
                        session_id=run.session_id, run_id=run.run_id,
                        task_id=run.task_id or run.run_id, source="reflection",
                        kind="progress_update", retention="run",
                        summary=self._harness.settings.prompts["continue_visible"],
                        body={"already_visible_output": visible, "notice": "停止或进程结束前已显示的正文草稿，不代表整个任务完成。"},
                    ).model_dump(mode="json")
                )
                recovery["records"] = records

        history = []
        if self._history_service and run.account_id and run.conversation_id:
            history = self._history_service.context_records(
                account_id=run.account_id, conversation_id=run.conversation_id, exclude_run_id=run.run_id
            )
        if value.material_ids:
            if self._material_service is None:
                raise RuntimeError("material_service_unavailable")
            if run.account_id is None:
                raise RuntimeError("material_account_identity_required")
            resolved_materials = []
            missing_materials = []
            for material_id in value.material_ids:
                rk: dict[str, Any] = {
                    "account_id": run.account_id,
                    "session_id": run.session_id,
                    "material_ids": [material_id],
                }
                if run.conversation_id is not None:
                    rk["conversation_id"] = run.conversation_id
                try:
                    resolved_materials.extend(self._material_service.resolve(**rk))
                except AppError as exc:
                    if exc.code != "material_unavailable":
                        raise
                    missing_materials.append(material_id)
            if missing_materials:
                guidance = list(recovery.get("continuation_guidance", []))
                notice = "历史任务引用的附件已删除或解绑，已跳过不可用附件；如需继续，请重新上传并绑定。"
                if notice not in guidance:
                    guidance.append(notice)
                recovery["continuation_guidance"] = guidance[-8:]
            value = value.model_copy(update={"materials": resolved_materials, "material_ids": []})
        if run.answers:
            facts = dict(value.facts)
            facts[self._answer_fact_key] = dict(run.answers)
            value = value.model_copy(update={"facts": facts})

        material_states: dict[str, str] = {}

        async def checkpoint(state):
            if getattr(self._material_service, "set_status", None) and run.account_id:
                for key, status in state.get("material_statuses", {}).items():
                    if key not in {m.material_id for m in value.materials} or material_states.get(key) == status:
                        continue
                    self._material_service.set_status(account_id=run.account_id, material_id=key, status="parsing")
                    self._material_service.set_status(account_id=run.account_id, material_id=key, status="ready" if status in {"available", "partial"} else "failed")
                    material_states[key] = status
            if control.checkpoint:
                await control.checkpoint(state)

        try:
            run_kwargs = {
                "session_id": run.session_id, "account_id": run.account_id, "conversation_id": run.conversation_id,
                "task_id": run.task_id, "run_id": run.run_id, "recovery": recovery,
                "history": history, "checkpoint": checkpoint,
            }
            params = inspect.signature(harness.run).parameters
            if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                run_kwargs = {k: v for k, v in run_kwargs.items() if k in params}
            result = await harness.run(value, control, **run_kwargs)
            if not result.answer and result.status != "succeeded":
                visible_fn = getattr(harness.streams, "visible", None)
                if callable(visible_fn):
                    partial, _ = visible_fn(run.run_id)
                else:
                    partial = visible_text(e for e in getattr(harness.streams, "stream_events", []) if e.run_id == run.run_id)
                if partial:
                    result = result.model_copy(update={"answer": partial})
            if self._execution_tools is not None:
                state = dict(result.execution_state or {})
                if baseline is not None and state.get("workspace_baseline") is None:
                    state["workspace_baseline"] = baseline
                cparams = inspect.signature(self._execution_tools.collect_artifacts).parameters
                ckwargs: dict[str, Any] = {"completed": result.status == "succeeded"}
                if "account_id" in cparams:
                    ckwargs["account_id"] = run.account_id
                if "conversation_id" in cparams:
                    ckwargs["conversation_id"] = run.conversation_id or run.session_id
                if "baseline" in cparams:
                    ckwargs["baseline"] = state.get("workspace_baseline")
                if "owned_paths" in cparams:
                    ckwargs["owned_paths"] = [item["relative_path"] for item in state.get("artifacts", [])]
                state["artifacts"] = await asyncio.to_thread(self._execution_tools.collect_artifacts, run.run_id, **ckwargs)
                result = result.model_copy(update={"execution_state": state})
            return result
        finally:
            if self._execution_tools is not None:
                await self._execution_tools.close_run(run.run_id)
