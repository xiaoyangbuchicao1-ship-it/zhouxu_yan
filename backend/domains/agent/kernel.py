"""舟序 v2 极简智能体执行内核：Append-Only 消息账本 + 原生模型协议 + 双防线上下文治理 + 宏微观遥测。"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from backend.config.settings import Settings
from backend.contracts.events.runtime import RunEvent
from backend.contracts.events.streaming import StreamEvent
from backend.contracts.harness.execution import ExecutionState
from backend.contracts.modules.loop import (
    DecisionProposal,
    LedgerMessage,
    ReasoningInput,
    RunInput,
    RunResult,
    ToolSpec,
    mode_tool_specs,
    resolve_tool_spec_for_mode,
)
from backend.contracts.ports import EventSink, ModelContinuationPort, StreamSink
from backend.contracts.schemas.core import Error, ModuleRequest, PortError
from backend.domains.agent.compactor import ContextCompactor, SOFT_COMPACT_TRIGGER_TOKENS
from backend.domains.agent.control import RunControl, StopRequested
from backend.domains.agent.helpers import (
    EXTERNAL_RESEARCH_TOOLS, THREE_CORPUS_TOOLS, Halt, REQUEST_WORK_MODE_TOOL,
    mode_upgrade_request_spec, rebuild_active_skills, recover_pending_writes,
    resolve_convergence_context_tokens, resolve_module_timeout,
    restore_loop_guard_from_ledger, should_converge_to_writing, step_down_thinking_mode,
)
from backend.domains.agent.ledger import (
    MessageLedger,
    format_user_turn_message,
    prefix_digest,
)
from backend.domains.agent.policies.delivery_gate import delivery_tool_gaps, missing_paper_artifacts
from backend.domains.agent.policies.loop_guard import LoopGuard
from backend.domains.agent.policies.material_stager import stage_materials_to_workspace
from backend.domains.agent.policies.progress import ProgressProjector
from backend.domains.agent.prompt_policy import build_system_prompt
from backend.domains.agent.run_telemetry import RunTelemetryTracker
from backend.domains.agent.tool_runner import execute_action_batch
from backend.domains.workspace.stream import sanitize_public_text

logger = logging.getLogger(__name__)


def _material_summaries_from_candidates(candidates: list) -> list[dict]:
    summaries: list[dict] = []
    for item in candidates or []:
        body = getattr(item, "body", None) if not isinstance(item, dict) else item.get("body", item)
        if isinstance(body, dict):
            summaries.append({k: v for k, v in body.items() if k in {"material_id", "name", "status", "read_hint", "units", "coverage"}})
    return summaries


def _history_messages(history: list | None) -> list[LedgerMessage]:
    out: list[LedgerMessage] = []
    for h in history or []:
        if isinstance(h, dict) and h.get("role") in {"user", "assistant"}:
            out.append(LedgerMessage(role=h["role"], content=str(h.get("content") or ""), origin_run_id=h.get("run_id")))
    return out


class Harness:
    def __init__(
        self,
        *,
        model,
        action,
        settings: Settings,
        tools: list[ToolSpec],
        events: EventSink,
        streams: StreamSink | None = None,
        material_catalog=None,
        material_tool=None,
        material_search_tool=None,
        model_context=None,
        execution_tools=None,
    ):
        self.model = model
        self.action = action
        self.settings = settings
        self.tools = list(tools)
        self.events = events
        self.streams = streams
        self.material_catalog = material_catalog
        self.material_tool = material_tool
        self.material_search_tool = material_search_tool
        self.model_context = model_context or model
        self.execution_tools = execution_tools

    def _emit(self, event: RunEvent) -> None:
        self.events.emit(event)

    async def run(
        self,
        value: RunInput,
        control: RunControl | None = None,
        *,
        session_id: str = "default",
        account_id: str | None = None,
        conversation_id: str | None = None,
        task_id: str | None = None,
        run_id: str | None = None,
        recovery: dict | None = None,
        history: list | None = None,
        checkpoint=None,
    ) -> RunResult:
        if not value.text.strip():
            raise PortError(self.settings.error("missing_input"))
        run_id = run_id or uuid4().hex
        started = perf_counter()
        control = control or RunControl()
        explicit_session = conversation_id is not None or session_id != "default"
        conv_id_or_sess = (conversation_id or session_id) if explicit_session else None

        bind_run = getattr(self.model_context, "bind_run", None)
        if callable(bind_run):
            bind_run(run_id, value.model_profile_id, snapshot=value.model_snapshot)

        run_timeout = self.settings.runtime.work_run_timeout_seconds if value.mode == "work" else self.settings.runtime.run_timeout_seconds
        deadline = started + run_timeout
        saved = ExecutionState.model_validate(recovery or {})
        tool_counts = dict(saved.tool_counts)
        prior_rounds = max(0, int(saved.rounds_completed or 0))
        completed_units = prior_rounds
        retained_results = list(saved.tool_results)
        source_refs = list(saved.source_refs)
        active_skills = rebuild_active_skills(saved, retained_results, mode=value.mode or "chat")
        compaction_count = saved.context_compaction_count
        last_prefix_hash, last_prefix_len, last_input_tokens = saved.last_prefix_hash, saved.last_prefix_len, saved.last_input_tokens
        continuation = self.model_context if isinstance(self.model_context, ModelContinuationPort) else None
        projector = ProgressProjector(self.settings, self.streams, run_id)
        loop_guard = LoopGuard(consecutive_limit=self.settings.context_policy.repeated_tool_limit)

        snap = value.model_snapshot
        tracker = RunTelemetryTracker(
            run_id=run_id, conversation_id=conv_id_or_sess, account_id=account_id, mode=value.mode or "chat",
            model_profile_id=value.model_profile_id or (snap.profile_id if snap else self.settings.model.name),
            upstream_model_id=snap.model_id if snap else self.settings.model.name,
            protocol=snap.protocol if snap else self.settings.model.protocol,
            thinking_mode=value.thinking_mode or self.settings.model.thinking_mode,
            created_at=datetime.now(timezone.utc).isoformat(), started_at=started,
        )
        last_answer: str | None = None
        available_tools: list[ToolSpec] = []
        ledger = MessageLedger(compacted_count=compaction_count)

        def current_artifacts(completed: bool) -> list[dict]:
            if self.execution_tools is None:
                return list(saved.artifacts)
            return self.execution_tools.collect_artifacts(
                run_id, completed=completed, account_id=account_id,
                conversation_id=conversation_id or session_id, baseline=saved.workspace_baseline,
            )

        def snapshot_state(stop_reason: str | None = None, *, completed: bool = False) -> dict:
            return ExecutionState(
                messages=[m.model_dump(mode="json") for m in ledger.messages],
                tool_results=retained_results,
                tool_counts=tool_counts,
                rounds_completed=completed_units,
                stop_reason=stop_reason,
                material_statuses=(
                    {k: parsed.manifest.status for k, parsed in self.material_catalog.runs.get(run_id, {}).items()}
                    if self.material_catalog else {}
                ),
                context_compaction_count=compaction_count,
                last_prefix_hash=last_prefix_hash,
                last_prefix_len=last_prefix_len,
                last_input_tokens=last_input_tokens,
                source_refs=source_refs,
                active_skills=active_skills,
                workspace_baseline=saved.workspace_baseline,
                workspace_baseline_origin=saved.workspace_baseline_origin,
                artifacts=current_artifacts(completed),
                model_continuation=continuation.export_run_state(run_id) if continuation else {},
            ).model_dump(mode="json")

        async def save_cp(stop_reason: str | None = None, *, completed: bool = False) -> None:
            if checkpoint is not None:
                await checkpoint(snapshot_state(stop_reason, completed=completed))

        def guard() -> None:
            if control.cancelled:
                raise Halt("cancelled", self.settings.error("cancelled"))
            if perf_counter() >= deadline:
                raise Halt("failed", self.settings.error("timeout"))

        def finish(status: str, *, answer: str | None = None, error: Error | None = None, missing_inputs: list[str] | None = None, input_requests: list[dict] | None = None) -> RunResult:
            raw_answer = answer or last_answer
            if not raw_answer and status != "succeeded" and callable(getattr(self.streams, "visible", None)):
                partial_text, _ = self.streams.visible(run_id)
                raw_answer = partial_text or None
            cleaned = sanitize_public_text(raw_answer) if raw_answer else None
            if status == "succeeded":
                projector.emit("finalizing")
                if self.streams is not None:
                    self.streams.emit_stream(StreamEvent(type="answer", run_id=run_id, text=cleaned or ""))
                    self.streams.emit_stream(StreamEvent(type="done", run_id=run_id, text=cleaned or ""))
            elif status == "waiting_user":
                projector.emit("waiting_user")
            elif self.streams is not None and status != "cancelled":
                self.streams.emit_stream(StreamEvent(type="error", run_id=run_id, error=error))
            arts = current_artifacts(status == "succeeded")
            stop_code = error.code if error else status
            tracker.record_summary_once(
                status=status, stop_reason=stop_code, error=error, rounds=completed_units,
                compaction_count=compaction_count, active_skills=active_skills,
                tool_counts=tool_counts, artifacts=arts,
                available_tool_names={t.name for t in available_tools},
            )
            return RunResult(
                run_id=run_id, status=status, answer=cleaned, error=error,
                missing_inputs=missing_inputs or [], input_requests=input_requests or [],
                elapsed_seconds=perf_counter() - started, current_unit=projector.current_stage,
                execution_state=snapshot_state(stop_code, completed=(status == "succeeded")),
            )

        try:
            if continuation and saved.model_continuation:
                continuation.restore_run_state(run_id, saved.model_continuation)

            staged_inputs: list[dict] = []
            material_candidates: list = []
            if self.material_catalog and value.materials:
                projector.emit("material_parsing")
                material_candidates, _ = await asyncio.wait_for(
                    self.material_catalog.ingest(value.materials, run_id=run_id),
                    timeout=max(0.001, deadline - perf_counter()),
                )
            if self.material_catalog and value.mode == "work":
                _, staged_inputs = stage_materials_to_workspace(
                    execution_tools=self.execution_tools, run_id=run_id, account_id=account_id,
                    conversation_id=conversation_id or session_id,
                    parsed_materials=self.material_catalog.runs.get(run_id, {}), material_refs=value.materials,
                )
            if self.material_catalog:
                material_candidates = self.material_catalog.candidates(run_id, task_text=value.text)

            available_tools = mode_tool_specs(self.tools, value.mode, action_module=self.action)
            mode_allowed_names = {t.name for t in available_tools}
            registered_specs = {t.name: resolve_tool_spec_for_mode(t, value.mode, action_module=self.action) for t in self.tools}
            for mtool in (self.material_tool, self.material_search_tool):
                if mtool is not None:
                    registered_specs[mtool.spec.name] = mtool.spec
                    mode_allowed_names.add(mtool.spec.name)
                    if self.material_catalog and not any(t.name == mtool.spec.name for t in available_tools):
                        available_tools.append(mtool.spec)
            can_offer_mode_upgrade = value.mode == "chat" and any(not t.read_only for t in self.tools) and not bool((value.facts or {}).get("mode_upgrade_declined"))
            if can_offer_mode_upgrade:
                available_tools.append(REQUEST_WORK_MODE_TOOL)

            # 单一真相源锁定系统提示词（同 Run 跨轮不变，确保 Prompt Cache 100% 稳定）
            system_prompt = build_system_prompt(
                self.settings, mode=value.mode, tools=available_tools,
                active_skills=active_skills, has_staged_inputs=bool(staged_inputs), protocol=tracker.protocol,
            )

            # 初始化 Append-Only 消息账本
            if saved.messages:
                ledger = MessageLedger(messages=[LedgerMessage.model_validate(m) for m in saved.messages], compacted_count=compaction_count)
                if ledger.messages and ledger.messages[-1].role == "assistant" and ledger.messages[-1].tool_calls:
                    for tc in ledger.messages[-1].tool_calls:
                        ledger.append(
                            LedgerMessage(
                                role="tool", tool_call_id=tc["id"], tool_name=tc["function"]["name"],
                                origin_run_id=run_id, content=json.dumps({"status": "answered", "user_answers": value.facts.get("user_answers") or {}}, ensure_ascii=False),
                            )
                        )
                elif value.facts.get("user_answers"):
                    ledger.append(
                        LedgerMessage(
                            role="user", name="latest_user_response", origin_run_id=run_id,
                            content=json.dumps({"latest_user_response": value.facts["user_answers"]}, ensure_ascii=False),
                        )
                    )
            else:
                for hm in _history_messages(history):
                    ledger.append(hm)
                primary_u, ans_u = format_user_turn_message(
                    text=value.text, facts=value.facts, constraints=value.constraints,
                    staged_inputs=staged_inputs, material_summaries=_material_summaries_from_candidates(material_candidates),
                    run_id=run_id,
                )
                ledger.append(primary_u)
                if ans_u is not None:
                    ledger.append(ans_u)

            await recover_pending_writes(
                messages=ledger.messages, retained_results=retained_results,
                execution_tools=self.execution_tools, run_id=run_id,
                account_id=account_id, conversation_id=conv_id_or_sess,
            )
            restore_loop_guard_from_ledger(loop_guard, ledger.messages, retained_results)

            compactor = ContextCompactor(self.model, self.settings)
            budget = self.model_context.context_budget()
            exhausted_tools: set[str] = set()
            active_max_rounds = self.settings.runtime.work_max_rounds if value.mode == "work" else self.settings.runtime.max_rounds
            convergence_triggered = finalizing = False
            thinking_override: str | None = None
            gate_retries = length_recoveries = stagnant_rounds = 0
            clarification_redirected = not any(isinstance(a, dict) and "answers" in a for a in (value.facts.get("user_answers") or {}).values())
            selected_skill_id = (value.facts or {}).get("skill_id")

            for round_index in range(active_max_rounds):
                guard()
                round_started = perf_counter()
                display_round = prior_rounds + round_index + 1

                est_fn = getattr(self.model_context, "estimate_context", None)
                est_tokens = int(est_fn(system_prompt, ledger.messages, available_tools, run_id=run_id, mode=value.mode, purpose="main").tokens) if callable(est_fn) else 0
                actual_fn = getattr(self.model_context, "last_input_tokens", None)
                if callable(actual_fn) and int(actual_fn(run_id) or 0) > 0:
                    last_input_tokens = int(actual_fn(run_id))
                effective_tokens = resolve_convergence_context_tokens(last_input_tokens, est_tokens)

                # 第一道防线：work 模式论文检索主动收口（三库全检保护 + Anthropic max 防 8 分钟写稿思考黑洞）
                avail_names = {t.name for t in available_tools}
                if not convergence_triggered and should_converge_to_writing(
                    mode=value.mode, round_index=round_index, max_rounds=active_max_rounds,
                    active_skills=active_skills, tool_counts=tool_counts, context_tokens=effective_tokens, protocol=tracker.protocol, available_tools=avail_names,
                ):
                    exhausted_tools.update((EXTERNAL_RESEARCH_TOOLS & avail_names) - {t for t in THREE_CORPUS_TOOLS if tool_counts.get(t, 0) == 0})
                    convergence_triggered = True
                    if tracker.protocol == "anthropic_messages" and (thinking_override or value.thinking_mode) == "max":
                        thinking_override = "medium"
                    ledger.append(LedgerMessage(role="user", origin_run_id=run_id, content="检索阶段已收口；工作区 inputs/ 原稿与已核验依据均已就绪。严禁在内部思考中预演全文或单次写入整篇论文；请本轮仅先调用 write 写入轻量 ledger.md 与 paper.typ 的导语与第一章（约 3500~5000 字），后续按节 write(..., append=true) 续写后再调用 paper_compile 编译生成 PDF 与 Word。"))

                # 第二道防线：165K 软顶或超 warning 触发一次压透至 ~45K 的深度压缩
                compacted_this_round = False
                comp_from = comp_to = None
                if effective_tokens >= SOFT_COMPACT_TRIGGER_TOKENS or est_tokens > budget.warning:
                    projector.emit("synthesizing", "整理并压缩历史上下文", round_no=display_round)
                    comp_from, comp_to = await compactor.compact(
                        ledger=ledger, run_id=run_id, system_prompt=system_prompt, tools=available_tools, active_skills=active_skills,
                        current_tokens=effective_tokens or est_tokens, exhausted_tools=exhausted_tools,
                        workspace_files=[str(a.get("relative_path") or a.get("name")) for a in current_artifacts(True) if isinstance(a, dict) and (a.get("relative_path") or a.get("name"))],
                    )
                    compacted_this_round = True
                    compaction_count = ledger.compacted_count
                    last_prefix_hash = None
                    last_prefix_len = 0
                    last_input_tokens = effective_tokens = comp_to

                # 前缀单调性与非预期失效监测
                curr_len = len(ledger.messages)
                curr_hash = prefix_digest(system_prompt, available_tools, ledger.messages)
                prefix_invalidated = False
                if not compacted_this_round and last_prefix_hash is not None:
                    if curr_len < last_prefix_len or prefix_digest(system_prompt, available_tools, ledger.messages, count=last_prefix_len) != last_prefix_hash:
                        prefix_invalidated = True
                        tracker.prefix_inv_cnt += 1

                is_final_round = finalizing or (round_index > 0 and round_index == active_max_rounds - 1)
                purpose = "finalization" if is_final_round else "main"
                projector.emit("model_processing" if display_round == 1 else "synthesizing", "理解问题并规划步骤" if display_round == 1 else "分析已查依据并推进交付", round_no=display_round)

                # 单轮最多 5 次可重试，每次尝试全量写入 model_calls
                proposal: DecisionProposal | None = None
                for attempt_idx in range(1, self.settings.runtime.model_retries + 2):
                    guard()
                    if self.streams is not None:
                        self.streams.emit_stream(StreamEvent(type="answer", run_id=run_id, text=""))

                    async def _on_delta(text: str) -> None:
                        if self.streams is not None and text:
                            self.streams.emit_stream(StreamEvent(type="delta", run_id=run_id, text=text))

                    req = ModuleRequest(
                        run_id=run_id, call_id=uuid4().hex,
                        context={"mode": value.mode, "conversation_id": conversation_id or session_id},
                        input=ReasoningInput(
                            run_id=run_id, system_prompt=system_prompt, messages=list(ledger.messages),
                            tools=available_tools if not is_final_round else [], purpose=purpose, mode=value.mode, thinking_override=thinking_override,
                        ),
                    )
                    call_began = perf_counter()
                    try:
                        decide_fn = getattr(self.model, "decide_stream", None)
                        op = decide_fn(req, _on_delta) if callable(decide_fn) else self.model.decide(req)
                        t_timeout = resolve_module_timeout(self.settings, "reasoning", req.input, mode=value.mode, remaining=deadline - perf_counter(), thinking_mode=thinking_override or value.thinking_mode)
                        proposal = await asyncio.wait_for(control.read(op), timeout=t_timeout)
                        usage_snap = getattr(self.model_context, "last_usage", lambda _r: None)(run_id) or {}
                        new_in = tracker.record_model_success(
                            round_index=display_round, attempt_index=attempt_idx, usage_snap=usage_snap,
                            status="incomplete" if proposal.incomplete else "ok",
                            duration_ms=int((perf_counter() - call_began) * 1000),
                            prefix_hash=curr_hash, prefix_invalidated=prefix_invalidated,
                            compaction_triggered=compacted_this_round, compacted_from_tokens=comp_from,
                            compacted_to_tokens=comp_to,
                            finish_reason=proposal.finish_reason or ("tool_calls" if proposal.kind == "action" else "stop"),
                        )
                        if new_in is not None:
                            last_input_tokens = new_in
                        if proposal.incomplete and proposal.finish_reason in {"model_invalid_response", "model_unavailable"} and attempt_idx <= self.settings.runtime.model_retries:
                            if proposal.answer:
                                last_answer = proposal.answer
                            tracker.retry_cnt += 1
                            logger.warning("model_incomplete_retry run=%s reason=%s attempt=%s/%s", run_id, proposal.finish_reason, attempt_idx, self.settings.runtime.model_retries + 1)
                            await asyncio.sleep(self.settings.runtime.model_retry_backoff_seconds * attempt_idx)
                            continue
                        last_prefix_hash, last_prefix_len = curr_hash, curr_len
                        break
                    except PortError as exc:
                        tracker.record_model_failure(
                            round_index=display_round, attempt_index=attempt_idx,
                            http_status=exc.detail.get("http_status"), error_code=exc.error.code,
                            upstream_error_summary=exc.detail.get("upstream_message") or exc.error.message,
                            duration_ms=int((perf_counter() - call_began) * 1000),
                            prefix_hash=curr_hash, prefix_invalidated=prefix_invalidated,
                            compaction_triggered=compacted_this_round, compacted_from_tokens=comp_from, compacted_to_tokens=comp_to,
                        )
                        if not exc.error.retryable or attempt_idx > self.settings.runtime.model_retries:
                            raise Halt("failed", exc.error) from None
                        tracker.retry_cnt += 1
                        logger.warning("model_retry run=%s code=%s attempt=%s/%s", run_id, exc.error.code, attempt_idx, self.settings.runtime.model_retries)
                        await asyncio.sleep(self.settings.runtime.model_retry_backoff_seconds * attempt_idx)
                    except TimeoutError:
                        tracker.record_model_failure(
                            round_index=display_round, attempt_index=attempt_idx, http_status=None,
                            error_code="timeout", upstream_error_summary="model call timed out",
                            duration_ms=int((perf_counter() - call_began) * 1000),
                            prefix_hash=curr_hash, prefix_invalidated=prefix_invalidated,
                        )
                        if attempt_idx > self.settings.runtime.model_retries:
                            raise Halt("failed", self.settings.error("timeout")) from None
                        tracker.retry_cnt += 1
                        await asyncio.sleep(self.settings.runtime.model_retry_backoff_seconds * attempt_idx)

                assert proposal is not None
                tracker.round_durations_ms.append(int((perf_counter() - round_started) * 1000))
                completed_units = display_round

                if proposal.answer:
                    last_answer = proposal.answer
                if proposal.incomplete:
                    if proposal.finish_reason == "length" and length_recoveries < 2 and not finalizing:
                        length_recoveries += 1
                        thinking_override = step_down_thinking_mode(thinking_override or value.thinking_mode)
                        if proposal.answer:
                            ledger.append(LedgerMessage(role="assistant", content=proposal.answer, origin_run_id=run_id))
                        ledger.append(LedgerMessage(role="user", origin_run_id=run_id, content="单次输出或内部思考过长导致截断。严禁在内部思考中预演全文；请立即调用 write(..., append=true) 仅续写当前 1 节正文（约 3500~5000 字），分段完成后再编译。"))
                        continue
                    return finish("failed", answer=proposal.answer, error=self.settings.error("model_output_incomplete"))

                if can_offer_mode_upgrade and proposal.kind == "action" and any(
                    r.tool_name == REQUEST_WORK_MODE_TOOL.name or (r.tool_name in registered_specs and r.tool_name not in mode_allowed_names)
                    for r in proposal.action_requests
                ):
                    await save_cp("waiting_user")
                    return finish("waiting_user", input_requests=[mode_upgrade_request_spec()], error=self.settings.error("missing_input"))

                if proposal.kind == "needs_input":
                    if not clarification_redirected and round_index < active_max_rounds - 1:
                        clarification_redirected = True
                        ledger.append(LedgerMessage(role="user", origin_run_id=run_id, content=self.settings.prompts.get("clarification_repeat", "请结合已有线索直接推进。")))
                        continue
                    await save_cp("waiting_user")
                    return finish("waiting_user", missing_inputs=proposal.missing_inputs, error=self.settings.error("missing_input"))

                if proposal.kind == "answer":
                    if not (proposal.answer or "").strip():
                        raise Halt("failed", self.settings.error("invalid_completion"))
                    gaps = delivery_tool_gaps(selected_skill_id, active_skills, retained_results, available_tools={t.name for t in available_tools if t.name not in exhausted_tools}) if value.mode == "work" else []
                    missing_files = missing_paper_artifacts(active_skills, current_artifacts(True), request_text=value.text) if value.mode == "work" and not gaps else []
                    if gaps or missing_files:
                        if gate_retries >= max(self.settings.runtime.max_retries, 2):
                            raise Halt("failed", self.settings.error("deliverable_missing", retryable=True))
                        gate_retries += 1
                        ledger.append(LedgerMessage(role="assistant", content=proposal.answer, origin_run_id=run_id))
                        ledger.append(LedgerMessage(role="user", origin_run_id=run_id, content=f"交付前尚缺：{', '.join(gaps + missing_files)}。严禁停下等待用户确认默认设置；请立即调用所需检索、write 写入或 paper_compile 编译生成文件。"))
                        await save_cp()
                        continue
                    ledger.append(LedgerMessage(role="assistant", content=proposal.answer, origin_run_id=run_id))
                    await save_cp("succeeded", completed=True)
                    return finish("succeeded", answer=proposal.answer)

                # proposal.kind == "action"
                if self.streams is not None:
                    self.streams.emit_stream(StreamEvent(type="answer", run_id=run_id, text=""))
                ledger.append(
                    LedgerMessage(
                        role="assistant", content=proposal.commentary, origin_run_id=run_id,
                        tool_calls=[
                            {"id": r.action_id, "type": "function", "function": {"name": r.tool_name, "arguments": json.dumps(r.arguments, ensure_ascii=False)}}
                            for r in proposal.action_requests
                        ],
                    )
                )
                active_skills, source_refs, repeated_ids = await execute_action_batch(
                    action_requests=proposal.action_requests, available_tools=available_tools,
                    registered_specs=registered_specs, mode_allowed_names=mode_allowed_names,
                    exhausted_tools=exhausted_tools, active_skills=active_skills,
                    retained_results=retained_results, source_refs=source_refs, tool_counts=tool_counts,
                    ledger=ledger, loop_guard=loop_guard, tracker=tracker, projector=projector,
                    action_module=self.action, model_context=self.model_context,
                    material_catalog=self.material_catalog, settings=self.settings, run_id=run_id,
                    mode=value.mode, account_id=account_id, conv_id_or_sess=conv_id_or_sess,
                    display_round=display_round, est_tokens=effective_tokens, deadline=deadline, guard=guard,
                )

                stagnant_rounds = (stagnant_rounds + 1 if len(repeated_ids) == len(proposal.action_requests) else 0) if repeated_ids else 0
                if stagnant_rounds >= self.settings.runtime.no_progress_rounds:
                    stalled_ro = {r.tool_name for r in proposal.action_requests if r.action_id in repeated_ids and registered_specs.get(r.tool_name) and registered_specs[r.tool_name].read_only}
                    if value.mode == "work" and stalled_ro and any(not t.read_only for t in available_tools):
                        exhausted_tools.update(stalled_ro)
                        stagnant_rounds = 0
                        ledger.append(LedgerMessage(role="user", origin_run_id=run_id, content="只读检索工具已收口。请立即基于已核实依据与 inputs/ 原稿，调用 write 撰写或追加 .typ 源稿并调用 paper_compile 编译生成 PDF 与 Word。"))
                    else:
                        finalizing = True
                elif repeated_ids:
                    ledger.append(LedgerMessage(role="user", origin_run_id=run_id, content=self.settings.prompts.get("tool_repetition", "")))
                await save_cp()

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
            if self.material_catalog:
                self.material_catalog.close_run(run_id)
            if continuation:
                continuation.close_run(run_id)
