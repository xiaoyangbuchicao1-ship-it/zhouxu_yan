"""精简智能体执行内核：Perceive -> Reason -> Act -> Reflect -> Checkpoint。"""

from __future__ import annotations

import asyncio
import logging
from time import perf_counter
from uuid import uuid4

from backend.adapters.search.sources import merge_source_refs, source_refs_from_action
from backend.adapters.storage import metrics_proxy as telemetry
from backend.config.settings import Settings
from backend.contracts.events.runtime import RunEvent
from backend.contracts.events.streaming import StreamEvent
from backend.contracts.harness.execution import ExecutionState
from backend.contracts.modules.loop import (
    ActionResult, PerceptionInput, ReasoningInput, ReflectionInput, RunInput, RunResult, ToolSpec,
    mode_tool_specs, resolve_tool_spec_for_mode,
)
from backend.contracts.modules.memory import MemoryInput, MemoryRecord, TaskState, TaskStep
from backend.contracts.ports import EventSink, ModelContinuationPort, Module, StreamSink
from backend.contracts.schemas.core import Error, ModuleRequest, ModuleResponse, PortError
from backend.domains.agent.context_recovery import compaction_succeeded
from backend.domains.agent.control import RunControl, StopRequested
from backend.domains.agent.helpers import (
    EXTERNAL_RESEARCH_TOOLS, Halt, REQUEST_WORK_MODE_TOOL, apply_memory_view, build_execution_state,
    build_loop_candidates, make_not_executed_result, maybe_superseded_skill_result, merge_active_skill_receipt,
    mode_upgrade_request_spec, rebuild_active_skills, recover_pending_writes, resolve_convergence_context_tokens,
    resolve_module_timeout, restore_loop_guard, should_converge_to_writing, step_title,
)
from backend.domains.agent.policies.delivery_gate import delivery_tool_gaps, missing_paper_artifacts
from backend.domains.agent.policies.loop_guard import LoopGuard
from backend.domains.agent.policies.material_stager import stage_materials_to_workspace
from backend.domains.agent.policies.progress import ProgressProjector, action_done_detail, action_label, action_stage
from backend.domains.workspace.stream import sanitize_public_text

logger = logging.getLogger(__name__)


class Harness:
    def __init__(
        self,
        *,
        perception: Module,
        memory: Module,
        reasoning: Module,
        action: Module,
        reflection: Module,
        settings: Settings,
        tools: list[ToolSpec],
        events: EventSink,
        streams: StreamSink | None = None,
        material_catalog=None,
        material_tool=None,
        material_search_tool=None,
        model_context=None,
        context_recovery=None,
        execution_tools=None,
    ):
        self.modules = {"perception": perception, "memory": memory, "reasoning": reasoning, "action": action, "reflection": reflection}
        self.settings, self.tools, self.events = settings, list(tools), events
        self.streams, self.material_catalog, self.material_tool = streams, material_catalog, material_tool
        self.material_search_tool, self.model_context, self.context_recovery, self.execution_tools = material_search_tool, model_context, context_recovery, execution_tools

    def _emit(self, event: RunEvent) -> None:
        try:
            self.events.emit(event)
        except Exception as exc:
            logger.error("event sink failed type=%s run=%s", type(exc).__name__, event.run_id)

    async def run(
        self,
        value: RunInput,
        control: RunControl | None = None,
        *,
        session_id: str | None = None,
        account_id: str | None = None,
        conversation_id: str | None = None,
        task_id: str | None = None,
        run_id: str | None = None,
        recovery: dict | None = None,
        history: list[MemoryRecord] | None = None,
        checkpoint=None,
    ) -> RunResult:
        run_id = run_id or uuid4().hex
        explicit_session = session_id is not None
        session_id = session_id or f"ephemeral:{run_id}"
        task_id = task_id or run_id
        bind_run = getattr(self.model_context, "bind_run", None)
        if callable(bind_run):
            bind_run(run_id, value.model_profile_id, value.model_snapshot)

        control = control or RunControl()
        started = perf_counter()
        run_timeout = (
            self.settings.runtime.work_run_timeout_seconds
            if value.mode == "work"
            else self.settings.runtime.run_timeout_seconds
        )
        deadline = started + run_timeout
        retries = 0
        model_retries = 0
        saved = ExecutionState.model_validate(recovery or {})
        context_compaction_count = saved.context_compaction_count
        tool_counts: dict[str, int] = dict(saved.tool_counts)
        prior_rounds = max(0, int(saved.rounds_completed or 0))
        completed_units = prior_rounds
        last_answer: str | None = None
        stagnant_rounds = 0
        # Only structured clarification replies count; mode-upgrade and steer entries share user_answers.
        clarification_redirected = not any(isinstance(a, dict) and "answers" in a for a in (value.facts.get("user_answers") or {}).values())
        retained_results: list[dict] = list(saved.tool_results)
        retained_records: list[dict] = list(saved.records)
        work = saved.task_state or TaskState(task_id=task_id, session_id=session_id)
        compacted_ids = set(saved.compacted_record_ids)
        delivered_stages = list(saved.delivered_stages)
        remaining_work = list(saved.remaining_work)
        continuation_guidance = list(saved.continuation_guidance)
        source_refs: list[dict] = list(saved.source_refs)
        recovery_mode = saved.recovery_mode
        compaction_requested = saved.compaction_requested
        active_skills = rebuild_active_skills(saved, retained_results, mode=value.mode or "chat")
        continuation = self.model_context if isinstance(self.model_context, ModelContinuationPort) else None
        projector = ProgressProjector(self.settings, self.streams, run_id)
        loop_guard = LoopGuard(consecutive_limit=self.settings.context_policy.repeated_tool_limit)
        restore_loop_guard(loop_guard, saved.records)

        def delivered_prefix() -> str:
            return "\n\n".join(delivered_stages) + ("\n\n" if delivered_stages else "")

        def current_artifacts(completed: bool) -> list[dict]:
            if self.execution_tools is None:
                return list(saved.artifacts)
            return self.execution_tools.collect_artifacts(
                run_id,
                completed=completed,
                account_id=account_id,
                conversation_id=conversation_id or session_id,
                baseline=saved.workspace_baseline,
            )

        def snapshot_state(stop_reason: str | None = None, *, completed: bool = False, artifacts: list[dict] | None = None) -> dict:
            return build_execution_state(
                saved=saved, retained_records=retained_records, retained_results=retained_results,
                work=work, tool_counts=tool_counts, compacted_ids=compacted_ids, completed_units=completed_units,
                material_catalog=self.material_catalog, run_id=run_id, stop_reason=stop_reason,
                delivered_stages=delivered_stages, remaining_work=remaining_work, recovery_mode=recovery_mode,
                compaction_requested=compaction_requested, context_compaction_count=context_compaction_count,
                source_refs=source_refs, active_skills=active_skills, continuation_guidance=continuation_guidance,
                continuation=continuation, artifacts=artifacts if artifacts is not None else current_artifacts(completed),
            )

        async def save_checkpoint(stop_reason: str | None = None, *, completed: bool = False) -> None:
            if checkpoint is not None:
                await checkpoint(snapshot_state(stop_reason, completed=completed))

        def guard() -> None:
            if control.cancelled:
                raise Halt("cancelled", self.settings.error("cancelled"))
            if perf_counter() >= deadline:
                raise Halt("failed", self.settings.error("timeout"))

        async def invoke(name: str, payload, *, context=None, durable: bool = False, read_only: bool = False, emit_progress: bool = True):
            nonlocal model_retries
            while True:
                if not durable:
                    guard()
                if emit_progress and name not in {"memory", "perception", "reflection"}:
                    projector.emit(action_stage(getattr(payload, "tool_name", "")) if name == "action" else name)
                call_id = uuid4().hex
                began = perf_counter()
                self._emit(RunEvent(run_id=run_id, call_id=call_id, module=name, phase="started"))
                try:
                    op = self.modules[name].handle(ModuleRequest(run_id=run_id, call_id=call_id, input=payload, context=context))
                    tool_name = getattr(payload, "tool_name", None) if name == "action" else None
                    interruptible = name == "reasoning" or (name == "action" and (read_only or tool_name in {"bash", "paper_compile"}))
                    resp = await asyncio.wait_for(
                        control.read(op) if interruptible else op,
                        timeout=resolve_module_timeout(
                            self.settings, name, payload, mode=value.mode, durable=durable, remaining=deadline - perf_counter()
                        ),
                    )
                    if not isinstance(resp, ModuleResponse) or (resp.status == "ok" and resp.output is None):
                        resp = ModuleResponse(status="failed", error=self.settings.error("missing_output"))
                except TimeoutError:
                    err = self.settings.error("timeout")
                    if name == "action" and read_only and err.code in self.settings.runtime.read_only_recoverable_errors:
                        resp = ModuleResponse(
                            status="ok",
                            output=ActionResult(
                                tool_name=payload.tool_name,
                                action_id=payload.action_id,
                                outcome="error",
                                error=err,
                                result={"status": "failed", "error": err.code, "message": err.message},
                                session_summary={"status": "failed", "error": err.code},
                            ),
                        )
                    else:
                        resp = ModuleResponse(status="failed", error=err)
                except StopRequested:
                    raise Halt("cancelled", self.settings.error("cancelled"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.error("module failed run=%s module=%s err=%s", run_id, name, exc, exc_info=True)
                    resp = ModuleResponse(status="failed", error=self.settings.error("module_failed"))
                self._emit(RunEvent(run_id=run_id, call_id=call_id, module=name, phase="finished", status=resp.status, elapsed_seconds=perf_counter() - began))
                if name != "action" and not durable:
                    guard()
                if resp.status == "ok":
                    if name == "reasoning":
                        model_retries = 0
                    return resp.output
                err = resp.error or self.settings.error("missing_output")
                if name == "reasoning" and resp.status == "failed" and err.retryable:
                    if model_retries >= self.settings.runtime.model_retries:
                        raise Halt("failed", err)
                    model_retries += 1
                    logger.warning("model_retry run=%s code=%s attempt=%s/%s", run_id, err.code, model_retries, self.settings.runtime.model_retries)
                    await asyncio.sleep(self.settings.runtime.model_retry_backoff_seconds * model_retries)
                    continue
                raise Halt("waiting_user" if resp.status == "needs_input" else resp.status, err)

        async def remember(source: str, updates: dict, summary: str = "", *, retention: str | None = None):
            record = MemoryRecord(
                session_id=session_id,
                run_id=run_id,
                task_id=task_id,
                source=source,
                kind={"user": "interaction", "reasoning": "decision", "action": "tool_reference", "reflection": "progress_update"}.get(source, "interaction"),
                summary=summary,
                body=updates,
                retention=retention or ("session" if explicit_session else "run"),
            )
            res = await invoke("memory", MemoryInput(operation="record", items=[record], session_id=session_id, task_id=task_id), durable=True)
            retained_records.append(record.model_dump(mode="json"))
            return res

        def finish(status: str, *, answer: str | None = None, error: Error | None = None, missing_inputs: list[str] | None = None, input_requests: list[dict] | None = None) -> RunResult:
            raw_answer = answer or last_answer
            if not raw_answer and status != "succeeded" and callable(getattr(self.streams, "visible", None)):
                partial_text, _ = self.streams.visible(run_id)
                raw_answer = partial_text or None
            cleaned_answer = sanitize_public_text(raw_answer) if raw_answer else None
            if status == "failed":
                logger.warning("run_failed run=%s code=%s round=%s stage=%s", run_id, error.code if error else None, completed_units, projector.current_stage)
            if status == "succeeded":
                projector.emit("finalizing")
                if self.streams is not None:
                    self.streams.emit_stream(StreamEvent(type="done", run_id=run_id, text=cleaned_answer or ""))
            elif status == "waiting_user":
                projector.emit("waiting_user")
            elif status == "yielded":
                projector.emit("stage_delivered")
            elif self.streams is not None and not (status == "cancelled" and control.reason in {"pause", "steer"}):
                self.streams.emit_stream(StreamEvent(type="error", run_id=run_id, error=error))
            arts = current_artifacts(status == "succeeded")
            return RunResult(
                run_id=run_id,
                status=status,
                answer=cleaned_answer,
                error=error,
                missing_inputs=missing_inputs or [],
                input_requests=input_requests or [],
                elapsed_seconds=perf_counter() - started,
                current_unit=projector.current_stage,
                execution_state=snapshot_state(error.code if error else status, completed=(status == "succeeded"), artifacts=arts),
            )

        try:
            if continuation:
                continuation.restore_run_state(run_id, saved.model_continuation)
            material_candidates, required_material_ids = ([], [])
            staged_inputs: list[dict] = []
            if self.material_catalog and value.materials:
                projector.emit("material_parsing")
                material_candidates, required_material_ids = await asyncio.wait_for(
                    self.material_catalog.ingest(value.materials, run_id=run_id),
                    timeout=max(0.001, deadline - perf_counter()),
                )
            if self.material_catalog and value.mode == "work":
                _, staged_inputs = stage_materials_to_workspace(
                    execution_tools=self.execution_tools,
                    run_id=run_id,
                    account_id=account_id,
                    conversation_id=conversation_id or session_id,
                    parsed_materials=self.material_catalog.runs.get(run_id, {}),
                    material_refs=value.materials,
                )
            if self.material_catalog:
                material_candidates = self.material_catalog.candidates(run_id, task_text=value.text)

            action_module = self.modules.get("action")
            available_tools = mode_tool_specs(self.tools, value.mode, action_module=action_module)
            mode_allowed_names = {t.name for t in available_tools}
            registered_specs = {t.name: resolve_tool_spec_for_mode(t, value.mode, action_module=action_module) for t in self.tools}
            if self.material_tool:
                registered_specs[self.material_tool.spec.name] = self.material_tool.spec
                mode_allowed_names.add(self.material_tool.spec.name)
                if self.material_catalog and not any(x.name == self.material_tool.spec.name for x in available_tools):
                    available_tools.append(self.material_tool.spec)
            if self.material_search_tool:
                registered_specs[self.material_search_tool.spec.name] = self.material_search_tool.spec
                mode_allowed_names.add(self.material_search_tool.spec.name)
                if self.material_catalog and not any(x.name == self.material_search_tool.spec.name for x in available_tools):
                    available_tools.append(self.material_search_tool.spec)

            if self.material_catalog:
                for raw in retained_results:
                    self.material_catalog.bind_result(ActionResult.model_validate(raw), run_id=run_id)
                for res in saved.context_resources:
                    self.material_catalog.bind_text(res["material_id"], res["name"], res["text"], run_id=run_id)
            if retained_records:
                await invoke("memory", MemoryInput(operation="record", session_id=session_id, task_id=task_id, items=[MemoryRecord.model_validate(r) for r in retained_records]))
            if history:
                existing = await invoke("memory", MemoryInput(operation="recall", session_id=session_id, task_id=task_id))
                known_runs = {r.run_id for r in existing.records}
                restored = [r for r in history if r.run_id not in known_runs]
                if restored:
                    await invoke("memory", MemoryInput(operation="restore", session_id=session_id, task_id=task_id, items=restored))
            user_dump = value.model_dump()
            if not any(r.get("source") == "user" and (r.get("body") or r.get("updates")) == user_dump for r in retained_records):
                await remember("user", user_dump, value.text.strip())

            can_offer_mode_upgrade = value.mode == "chat" and any(not t.read_only for t in self.tools) and not bool((value.facts or {}).get("mode_upgrade_declined"))
            if can_offer_mode_upgrade:
                available_tools.append(REQUEST_WORK_MODE_TOOL)
            selected_skill_id = (value.facts or {}).get("skill_id")
            await recover_pending_writes(
                retained_records=retained_records,
                retained_results=retained_results,
                execution_tools=self.execution_tools,
                run_id=run_id,
                account_id=account_id,
                conversation_id=conversation_id or session_id if explicit_session else None,
                remember=remember,
            )

            finalizing, length_recoveries, last_context_tokens = False, 0, 0
            exhausted_tools: set[str] = set()
            active_max_rounds = self.settings.runtime.work_max_rounds if value.mode == "work" else self.settings.runtime.max_rounds
            convergence_triggered = False
            for round_index in range(active_max_rounds):
                display_round = prior_rounds + round_index + 1
                actual_in = getattr(self.model_context, "last_input_tokens", None)
                if not convergence_triggered and should_converge_to_writing(
                    mode=value.mode,
                    round_index=round_index,
                    max_rounds=active_max_rounds,
                    active_skills=active_skills,
                    tool_counts=tool_counts,
                    context_tokens=resolve_convergence_context_tokens(actual_in(run_id) if callable(actual_in) else 0, last_context_tokens),
                ):
                    closing = EXTERNAL_RESEARCH_TOOLS & {t.name for t in available_tools}
                    exhausted_tools.update(closing)
                    convergence_triggered = True
                    await remember(
                        "reflection",
                        {"phase": "write_and_compile", "closed_tools": sorted(closing)},
                        "检索阶段已达轮次预算并收口；工作区 inputs/ 原稿与已核验依据均已就绪。请立即调用 write / write(..., append=true) 完成研究台账与完整 .typ 源稿（保留原稿有效内容与既有引注），随后调用 paper_compile 编译生成 PDF 与 Word 后交付。",
                        retention="run",
                    )
                memory = await invoke("memory", MemoryInput(operation="recall", session_id=session_id, task_id=task_id))
                apply_memory_view(memory, compacted_ids, work)
                loop_candidates, loop_required = build_loop_candidates(
                    material_candidates, required_material_ids, staged_inputs, continuation_guidance, active_skills
                )

                perceived = None
                for attempt in range(self.settings.context_policy.max_compactions + 2):
                    perceived = await invoke("perception", PerceptionInput(current=value, memory=memory, candidates=loop_candidates, required_candidate_ids=loop_required, tools=available_tools))
                    if not perceived.needs_compaction and not (compaction_requested and attempt == 0):
                        break
                    if self.context_recovery is None:
                        raise Halt("failed", self.settings.error("context_recovery_exhausted"))
                    try:
                        summary, covered = await asyncio.wait_for(
                            control.read(self.context_recovery.summarize(perceived, run_id=run_id)),
                            timeout=min(self.settings.context_policy.compaction_seconds, deadline - perf_counter()),
                        )
                    except TimeoutError:
                        guard()
                        summary, covered = self.context_recovery.fallback_reference(perceived, run_id=run_id, reason="compaction_timeout")
                    compacted_ids.update(covered)
                    memory = await remember("memory", {"text": summary, "covered_record_ids": covered}, retention="run")
                    apply_memory_view(memory, compacted_ids, work)
                    if compaction_succeeded(summary):
                        context_compaction_count += 1
                    compaction_requested = False

                if perceived is not None:
                    last_context_tokens = int(getattr(getattr(perceived, "assembly", None), "used_tokens", 0) or 0)
                is_final_round = finalizing or (round_index > 0 and round_index == active_max_rounds - 1)
                projector.emit("model_processing" if display_round == 1 else "synthesizing", "理解问题并规划步骤" if display_round == 1 else "分析已查依据并推进交付", round_no=display_round)
                try:
                    proposal = await invoke(
                        "reasoning",
                        ReasoningInput(perceived=perceived, tools=available_tools, delivered_prefix=delivered_prefix(), purpose="finalization" if is_final_round else "main"),
                        context={"mode": value.mode, "conversation_id": conversation_id or session_id},
                        emit_progress=False,
                    )
                except Halt as exc:
                    if exc.error.code == "model_output_incomplete" and length_recoveries < 2 and not finalizing:
                        length_recoveries += 1
                        await remember("reflection", {"incomplete_reason": "length"}, "单次输出或写入工具参数超长被截断，请分章节小块调用 write(..., append=true) 逐节写入后再编译。", retention="run")
                        continue
                    raise
                if proposal.answer:
                    last_answer = delivered_prefix() + proposal.answer
                if proposal.incomplete:
                    if proposal.finish_reason == "length" and length_recoveries < 2 and not finalizing:
                        length_recoveries += 1
                        await remember("reflection", {"incomplete_reason": "length"}, "单次输出超长被截断，请分章节调用 write(..., append=true) 续写后再编译。", retention="run")
                        continue
                    return finish("failed", answer=proposal.answer, error=self.settings.error("model_output_incomplete"))

                if can_offer_mode_upgrade and proposal.kind == "action" and any(r.tool_name == REQUEST_WORK_MODE_TOOL.name or (r.tool_name in registered_specs and r.tool_name not in mode_allowed_names) for r in proposal.action_requests):
                    await save_checkpoint()
                    return finish("waiting_user", input_requests=[mode_upgrade_request_spec()], error=self.settings.error("missing_input"))

                await remember("reasoning", {"proposal": proposal.model_dump()})
                await save_checkpoint()

                if proposal.kind == "answer" and proposal.blocked:
                    return finish("failed", answer=delivered_prefix() + proposal.answer, error=self.settings.error("task_blocked"))
                if proposal.kind == "answer" and not proposal.complete:
                    if proposal.answer in delivered_stages:
                        raise Halt("failed", self.settings.error("tool_no_progress"))
                    delivered_stages.append(proposal.answer)
                    remaining_work = list(proposal.remaining_work)
                    await remember("reflection", {"delivered_stage": proposal.answer, "remaining_work": remaining_work}, self.settings.prompts["continue_stage"], retention="run")
                    projector.emit("stage_delivered", round_no=display_round)
                    continue

                actions: list[ActionResult] = []
                if proposal.kind == "action":
                    repeated_ids: list[str] = []
                    for req in proposal.action_requests:
                        name = req.tool_name
                        spec = next((t for t in available_tools if t.name == name), None)
                        reuse = bool(spec and spec.reuse_identical_results)
                        blocked = name in exhausted_tools or loop_guard.is_repeated_request(req, reuse_identical=reuse, limit=self.settings.context_policy.repeated_tool_limit)
                        stage = action_stage(name)
                        projector.emit(stage, action_label(name, req.arguments), round_no=display_round)
                        superseded_res = maybe_superseded_skill_result(req, active_skills, mode=value.mode or "chat")
                        if name in registered_specs and name not in mode_allowed_names:
                            res = make_not_executed_result(self.settings, req, "tool_not_available_in_mode")
                        elif superseded_res is not None:
                            res = superseded_res
                        elif blocked:
                            res = make_not_executed_result(self.settings, req, "tool_repeated")
                        else:
                            tool_counts[name] = tool_counts.get(name, 0) + 1
                            t0 = perf_counter()
                            alloc = self.model_context.allocate_tool_context(perceived.assembly.used_tokens, len(proposal.action_requests), 0)
                            conv_scope = (conversation_id or session_id) if explicit_session else None
                            res = await invoke(
                                "action", req, read_only=bool(spec and spec.read_only), emit_progress=False,
                                context={"tool_call_index": tool_counts[name], "mode": value.mode, "account_id": account_id, "conversation_id": conv_scope, "material_read_chars": alloc["chars"], "tool_result_chars": alloc["chars"], "image_allowed": bool(self.model_context and self.model_context.supports_images())},
                            )
                            telemetry.record_tool(tool=name, outcome=res.outcome, duration_ms=int((perf_counter() - t0) * 1000), mode=value.mode, account_id=account_id, conversation_id=conv_scope, run_id=run_id, error_code=res.error.code if res.error else None)
                            projector.emit(stage, action_label(name, req.arguments), round_no=display_round, detail=action_done_detail(name, res))
                        actions.append(res)
                        if self.material_catalog and res.outcome != "error":
                            self.material_catalog.bind_result(res, run_id=run_id)
                        active_skills = merge_active_skill_receipt(active_skills, res, mode=value.mode or "chat")
                        retained_results.append(res.model_dump(mode="json"))
                        source_refs = merge_source_refs(source_refs, source_refs_from_action(res))
                        await remember("action", {"action": res.model_dump()}, retention="run" if res.session_summary else None)
                        work.steps.append(TaskStep(step_id=res.action_id, title=step_title(name, req.arguments), status="blocked" if res.outcome == "error" else "completed", evidence_refs=[res.action_id]))
                        if not blocked:
                            cnt, consec = loop_guard.note(req, res)
                            if consec >= self.settings.context_policy.repeated_tool_limit or (reuse and cnt >= self.settings.context_policy.repeated_tool_limit):
                                repeated_ids.append(req.action_id)
                        else:
                            repeated_ids.append(req.action_id)
                    if repeated_ids:
                        stagnant_rounds += 1 if len(repeated_ids) == len(proposal.action_requests) else 0
                        await remember("reflection", {"repeated_actions": repeated_ids}, self.settings.prompts.get("tool_repetition", ""), retention="run")
                    else:
                        stagnant_rounds = 0
                    if stagnant_rounds >= self.settings.runtime.no_progress_rounds:
                        stalled_ro = {r.tool_name for r in proposal.action_requests if r.action_id in repeated_ids and registered_specs.get(r.tool_name) and registered_specs[r.tool_name].read_only}
                        if value.mode == "work" and stalled_ro and any(not t.read_only for t in available_tools):
                            exhausted_tools.update(stalled_ro)
                            stagnant_rounds = 0
                            await remember("reflection", {"exhausted_tools": sorted(stalled_ro)}, "只读检索工具已收口。请立即基于已核实的法规、案例、文献与 inputs/ 原稿，调用 write 撰写或追加 .typ 源稿并调用 paper_compile 编译生成 PDF 与 Word。", retention="run")
                        else:
                            finalizing = True
                            work.blockers = [self.settings.messages["tool_no_progress"]]
                    await save_checkpoint()

                review = await invoke("reflection", ReflectionInput(proposed=proposal, actions=actions))
                completed_units = display_round
                if review.decision != "continue" or review.issues:
                    await remember("reflection", {"review": review.model_dump()}, review.feedback)
                await save_checkpoint()
                if review.decision == "complete":
                    if proposal.kind != "answer" or not (proposal.answer or "").strip():
                        raise Halt("failed", self.settings.error("invalid_completion"))
                    gaps = delivery_tool_gaps(selected_skill_id, active_skills, retained_results, available_tools={t.name for t in available_tools if t.name not in exhausted_tools}) if value.mode == "work" else []
                    missing_files = missing_paper_artifacts(active_skills, current_artifacts(True)) if value.mode == "work" and not gaps else []
                    if gaps or missing_files:
                        gate_retries = max(self.settings.runtime.max_retries, 2)
                        if retries >= gate_retries:
                            raise Halt("failed", self.settings.error("deliverable_missing", retryable=True))
                        retries += 1
                        await remember("reflection", {"gaps": gaps + missing_files}, f"交付前尚缺：{', '.join(gaps + missing_files)}。严禁停下要求用户回复“继续”或二次确认默认设置；请立即调用所需检索、write 写入或 paper_compile 编译生成文件。")
                        continue
                    remaining_work = []
                    return finish("succeeded", answer=delivered_prefix() + proposal.answer)
                if review.decision == "needs_input" and not clarification_redirected and round_index < active_max_rounds - 1:
                    clarification_redirected = True
                    await remember("reflection", {"repeated_clarification": proposal.missing_inputs}, self.settings.prompts.get("clarification_repeat", ""), retention="run")
                    continue
                if review.decision == "needs_input":
                    return finish("waiting_user", missing_inputs=proposal.missing_inputs or review.issues, error=self.settings.error("missing_input"))
                if review.decision == "fail":
                    raise Halt("failed", self.settings.error("reflection_failed"))
            return finish("failed", error=self.settings.error("round_limit"))
        except Halt as exc:
            return finish(exc.status, error=exc.error)
        except StopRequested:
            return finish("cancelled", error=self.settings.error("cancelled"))
        except PortError as exc:
            return finish("failed", error=exc.error)
        except TimeoutError:
            return finish("failed", error=self.settings.error("timeout"))
        except asyncio.CancelledError as exc:
            exc.run_result = finish("cancelled", error=self.settings.error("cancelled"))
            raise
        except Exception as exc:
            logger.error("harness failed run=%s err=%s", run_id, exc, exc_info=True)
            return finish("failed", error=self.settings.error("module_failed"))
        finally:
            try:
                await asyncio.wait_for(self.modules["memory"].handle(ModuleRequest(run_id=run_id, call_id=uuid4().hex, input=MemoryInput(operation="close_run", session_id=session_id, task_id=task_id, purge_session=not explicit_session))), timeout=self.settings.runtime.call_timeout_seconds)
            except Exception as exc:
                logger.error("memory cleanup failed run=%s err=%s", run_id, exc)
            if self.material_catalog:
                self.material_catalog.close_run(run_id)
            if continuation:
                continuation.close_run(run_id)
