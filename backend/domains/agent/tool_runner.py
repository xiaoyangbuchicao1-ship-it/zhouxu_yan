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
    """执行单轮模型的工具调用请求并只追加 Tool 结果到账本。"""
    repeated_ids: list[str] = []
    for req in action_requests:
        guard()
        name = req.tool_name
        spec = next((t for t in available_tools if t.name == name), None)
        reuse = bool(spec and spec.reuse_identical_results)
        exhausted = name in exhausted_tools
        repeated = not exhausted and loop_guard.is_repeated_request(
            req, reuse_identical=reuse, limit=settings.context_policy.repeated_tool_limit
        )
        blocked = exhausted or repeated
        stage = action_stage(name)
        projector.emit(stage, action_label(name, req.arguments), round_no=display_round)
        superseded_res = maybe_superseded_skill_result(req, active_skills, mode=mode or "chat")
        t0 = perf_counter()
        if name in registered_specs and name not in mode_allowed_names:
            res = make_not_executed_result(settings, req, "tool_not_available_in_mode")
        elif superseded_res is not None:
            res = superseded_res
        elif exhausted:
            res = make_not_executed_result(settings, req, "research_converged")
        elif repeated:
            res = make_not_executed_result(settings, req, "tool_repeated")
        else:
            tool_counts[name] = tool_counts.get(name, 0) + 1
            alloc = model_context.allocate_tool_context(est_tokens, len(action_requests), 0)
            t_timeout = resolve_module_timeout(settings, "action", req, mode=mode, remaining=deadline - perf_counter())
            try:
                m_resp = await asyncio.wait_for(
                    action_module.handle(
                        ModuleRequest(
                            run_id=run_id,
                            call_id=uuid4().hex,
                            input=req,
                            context={
                                "tool_call_index": tool_counts[name],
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
                res = (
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
                res = ActionResult(
                    tool_name=name,
                    action_id=req.action_id,
                    outcome="error",
                    error=err,
                    result={"status": "failed", "error": err.code, "message": err.message},
                )
            projector.emit(stage, action_label(name, req.arguments), round_no=display_round, detail=action_done_detail(name, res))

        dur_ms = int((perf_counter() - t0) * 1000)
        tracker.record_tool_call(
            tool_name=name, action_id=req.action_id, arguments=req.arguments,
            result=res, duration_ms=dur_ms, round_index=display_round,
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
            if name in {"write", "edit", "bash"} and res.outcome != "error" and hasattr(loop_guard, "invalidate_workspace_tools"):
                loop_guard.invalidate_workspace_tools()
            cnt, consec = loop_guard.note(req, res)
            if consec >= settings.context_policy.repeated_tool_limit or (reuse and cnt >= settings.context_policy.repeated_tool_limit):
                repeated_ids.append(req.action_id)
        else:
            repeated_ids.append(req.action_id)
    return active_skills, source_refs, repeated_ids
