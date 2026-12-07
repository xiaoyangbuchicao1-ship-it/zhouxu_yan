"""每轮原生工具批执行器：进度投影、重复拦截、遥测记录与账本追加。"""

from __future__ import annotations

import asyncio
from time import perf_counter
from uuid import uuid4

from backend.adapters.search.sources import merge_source_refs, source_refs_from_action
from backend.contracts.modules.loop import ActionRequest, ActionResult, LedgerMessage, ToolSpec
from backend.contracts.schemas.core import ModuleRequest, ModuleResponse
from backend.domains.agent.helpers import (
    make_not_executed_result,
    maybe_superseded_skill_result,
    merge_active_skill_receipt,
    resolve_module_timeout,
)
from backend.domains.agent.ledger import MessageLedger, encode_tool_result_for_ledger
from backend.domains.agent.policies.progress import action_done_detail, action_label, action_stage


_MAX_PARALLEL_READONLY = 6


def _apply_committed_result(
    *,
    req: ActionRequest,
    res: ActionResult,
    blocked: bool,
    reuse: bool,
    dur_ms: int,
    spec: ToolSpec | None,
    available_tools: list[ToolSpec],
    active_skills: dict,
    retained_results: list[dict],
    source_refs: list[dict],
    ledger: MessageLedger,
    loop_guard,
    tracker,
    material_catalog,
    settings,
    run_id: str,
    mode: str | None,
    display_round: int,
    repeated_ids: list[str],
) -> tuple[dict, list[dict]]:
    name = req.tool_name
    tracker.record_tool_call(
        tool_name=name,
        action_id=req.action_id,
        arguments=req.arguments,
        result=res,
        duration_ms=dur_ms,
        round_index=display_round,
    )
    if material_catalog and res.outcome != "error":
        material_catalog.bind_result(res, run_id=run_id)
    active_skills = merge_active_skill_receipt(active_skills, res, mode=mode or "chat")
    retained_results.append(res.model_dump(mode="json"))
    source_refs = merge_source_refs(source_refs, source_refs_from_action(res))
    encoded_content, msg_meta = encode_tool_result_for_ledger(res)
    ledger.append(
        LedgerMessage(
            role="tool",
            tool_call_id=req.action_id,
            tool_name=name,
            origin_run_id=run_id,
            content=encoded_content,
            meta=msg_meta,
        )
    )
    if not blocked:
        if spec and not spec.read_only and res.outcome != "error" and hasattr(loop_guard, "invalidate_workspace_tools"):
            dependent = {"read"} | ({t.name for t in available_tools if not t.read_only} - {name})
            loop_guard.invalidate_workspace_tools(dependent)
        cnt, consec = loop_guard.note(req, res)
        if consec >= settings.context_policy.repeated_tool_limit or (reuse and cnt >= settings.context_policy.repeated_tool_limit):
            repeated_ids.append(req.action_id)
    else:
        repeated_ids.append(req.action_id)
    return active_skills, source_refs


async def _run_action_request(
    *,
    req: ActionRequest,
    call_index: int,
    batch_size: int,
    batch_pos: int,
    action_module,
    model_context,
    settings,
    run_id: str,
    mode: str | None,
    account_id: str | None,
    conv_id_or_sess: str | None,
    est_tokens: int,
    deadline: float,
    sem: asyncio.Semaphore | None = None,
) -> tuple[ActionResult, int]:
    name = req.tool_name
    alloc = model_context.allocate_tool_context(est_tokens, batch_size, batch_pos)
    t_timeout = resolve_module_timeout(settings, "action", req, mode=mode, remaining=deadline - perf_counter())
    t0 = perf_counter()

    async def _invoke() -> ActionResult:
        try:
            m_resp = await asyncio.wait_for(
                action_module.handle(
                    ModuleRequest(
                        run_id=run_id,
                        call_id=uuid4().hex,
                        input=req,
                        context={
                            "tool_call_index": call_index,
                            "mode": mode,
                            "account_id": account_id,
                            "conversation_id": conv_id_or_sess,
                            "material_read_chars": alloc["chars"],
                            "tool_result_chars": alloc["chars"],
                            "image_allowed": bool(model_context.supports_images()),
                        },
                    )
                ),
                timeout=t_timeout,
            )
            return (
                m_resp.output
                if isinstance(m_resp, ModuleResponse) and m_resp.output is not None
                else ActionResult(
                    tool_name=name,
                    action_id=req.action_id,
                    outcome="error",
                    error=settings.error("module_failed"),
                    result={"status": "failed", "message": "工具执行失败"},
                )
            )
        except TimeoutError:
            err = settings.error("timeout")
            return ActionResult(
                tool_name=name,
                action_id=req.action_id,
                outcome="error",
                error=err,
                result={"status": "failed", "error": err.code, "message": err.message},
            )

    if sem is not None:
        async with sem:
            res = await _invoke()
    else:
        res = await _invoke()
    return res, int((perf_counter() - t0) * 1000)


async def execute_action_batch(
    *,
    action_requests: list[ActionRequest],
    available_tools: list[ToolSpec],
    registered_specs: dict[str, ToolSpec],
    mode_allowed_names: set[str],
    exhausted_tools: set[str],
    active_skills: dict,
    retained_results: list[dict],
    source_refs: list[dict],
    tool_counts: dict[str, int],
    ledger: MessageLedger,
    loop_guard,
    tracker,
    projector,
    action_module,
    model_context,
    material_catalog,
    settings,
    run_id: str,
    mode: str | None,
    account_id: str | None,
    conv_id_or_sess: str | None,
    display_round: int,
    est_tokens: int,
    deadline: float,
    guard,
) -> tuple[dict, list[dict], list[str]]:
    """执行单轮模型的工具调用请求：连续只读工具受控并发，写/状态工具严格串行，并按原序追加账本与遥测。"""
    repeated_ids: list[str] = []
    sem = asyncio.Semaphore(_MAX_PARALLEL_READONLY)
    total = len(action_requests)
    idx = 0

    def _precheck(req: ActionRequest) -> tuple[ToolSpec | None, bool, bool, ActionResult | None]:
        name = req.tool_name
        spec = next((t for t in available_tools if t.name == name), None)
        reuse = bool(spec and spec.reuse_identical_results)
        exhausted = name in exhausted_tools
        repeated = not exhausted and loop_guard.is_repeated_request(
            req, reuse_identical=reuse, limit=settings.context_policy.repeated_tool_limit
        )
        superseded_res = maybe_superseded_skill_result(req, active_skills, mode=mode or "chat")
        if name in registered_specs and name not in mode_allowed_names:
            return spec, reuse, True, make_not_executed_result(settings, req, "tool_not_available_in_mode")
        if superseded_res is not None:
            return spec, reuse, True, superseded_res
        if exhausted:
            return spec, reuse, True, make_not_executed_result(settings, req, "research_converged")
        if repeated:
            return spec, reuse, True, make_not_executed_result(settings, req, "tool_repeated")
        return spec, reuse, False, None

    while idx < total:
        guard()
        req = action_requests[idx]
        spec, reuse, blocked, preset_res = _precheck(req)
        is_parallel_ro = (not blocked) and bool(spec and spec.read_only)

        if not blocked and not is_parallel_ro:
            stage = action_stage(req.tool_name, settings)
            projector.emit(stage, action_label(req.tool_name, req.arguments, settings), round_no=display_round)
            tool_counts[req.tool_name] = tool_counts.get(req.tool_name, 0) + 1
            res, dur_ms = await _run_action_request(
                req=req, call_index=tool_counts[req.tool_name], batch_size=total, batch_pos=idx,
                action_module=action_module, model_context=model_context, settings=settings,
                run_id=run_id, mode=mode, account_id=account_id, conv_id_or_sess=conv_id_or_sess,
                est_tokens=est_tokens, deadline=deadline,
            )
            projector.emit(stage, action_label(req.tool_name, req.arguments, settings), round_no=display_round, detail=action_done_detail(req.tool_name, res))
            active_skills, source_refs = _apply_committed_result(
                req=req, res=res, blocked=False, reuse=reuse, dur_ms=dur_ms, spec=spec,
                available_tools=available_tools, active_skills=active_skills,
                retained_results=retained_results, source_refs=source_refs, ledger=ledger,
                loop_guard=loop_guard, tracker=tracker, material_catalog=material_catalog,
                settings=settings, run_id=run_id, mode=mode, display_round=display_round,
                repeated_ids=repeated_ids,
            )
            idx += 1
            continue

        # 收集连续的只读（或已前置拦截的零副作用）片段并发执行，遇到非只读动作立刻收束落账
        segment: list[tuple[int, ActionRequest, ToolSpec | None, bool, bool, ActionResult | None, int]] = []
        runnable_coros = []
        runnable_positions: list[int] = []
        while idx < total:
            cur_req = action_requests[idx]
            cur_spec, cur_reuse, cur_blocked, cur_preset = _precheck(cur_req)
            if not cur_blocked and not (cur_spec and cur_spec.read_only):
                break
            stage = action_stage(cur_req.tool_name, settings)
            projector.emit(stage, action_label(cur_req.tool_name, cur_req.arguments, settings), round_no=display_round)
            call_idx = 0
            if not cur_blocked:
                tool_counts[cur_req.tool_name] = tool_counts.get(cur_req.tool_name, 0) + 1
                call_idx = tool_counts[cur_req.tool_name]
                runnable_positions.append(len(segment))
                runnable_coros.append(
                    _run_action_request(
                        req=cur_req, call_index=call_idx, batch_size=total, batch_pos=idx,
                        action_module=action_module, model_context=model_context, settings=settings,
                        run_id=run_id, mode=mode, account_id=account_id, conv_id_or_sess=conv_id_or_sess,
                        est_tokens=est_tokens, deadline=deadline, sem=sem,
                    )
                )
            segment.append((idx, cur_req, cur_spec, cur_reuse, cur_blocked, cur_preset, call_idx))
            idx += 1

        outputs = await asyncio.gather(*runnable_coros) if runnable_coros else []
        out_by_pos = {pos: val for pos, val in zip(runnable_positions, outputs)}
        for pos, (_orig_i, cur_req, cur_spec, cur_reuse, cur_blocked, cur_preset, _ci) in enumerate(segment):
            if cur_blocked:
                res = cur_preset
                dur_ms = 0
            else:
                res, dur_ms = out_by_pos[pos]
                projector.emit(
                    action_stage(cur_req.tool_name, settings),
                    action_label(cur_req.tool_name, cur_req.arguments, settings),
                    round_no=display_round,
                    detail=action_done_detail(cur_req.tool_name, res),
                )
            assert res is not None
            active_skills, source_refs = _apply_committed_result(
                req=cur_req, res=res, blocked=cur_blocked, reuse=cur_reuse, dur_ms=dur_ms, spec=cur_spec,
                available_tools=available_tools, active_skills=active_skills,
                retained_results=retained_results, source_refs=source_refs, ledger=ledger,
                loop_guard=loop_guard, tracker=tracker, material_catalog=material_catalog,
                settings=settings, run_id=run_id, mode=mode, display_round=display_round,
                repeated_ids=repeated_ids,
            )
    return active_skills, source_refs, repeated_ids
