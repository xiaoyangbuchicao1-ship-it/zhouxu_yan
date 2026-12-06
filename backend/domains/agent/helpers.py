"""智能体主循环辅助函数：模式升级申请、步骤标题与断点恢复。"""

from __future__ import annotations

from uuid import uuid4

from backend.contracts.harness.execution import ExecutionState
from backend.contracts.modules.loop import ActionRequest, ActionResult, ToolSpec
from backend.contracts.modules.memory import TaskState
from backend.contracts.modules.perception import ContextItem
from backend.contracts.schemas.core import Error, ModuleRequest


EXTERNAL_RESEARCH_TOOLS = frozenset({
    "dynamic_rag_search",
    "search_cases",
    "read_case",
    "information_card_search",
    "information_card_read",
    "capability_card_select",
    "capability_card_read",
    "web_search",
    "web_read",
    "read_material",
    "search_material",
})


class Halt(Exception):
    def __init__(self, status: str, error: Error):
        self.status, self.error = status, error


REQUEST_WORK_MODE_TOOL = ToolSpec(
    name="request_work_mode",
    description=(
        "当前为聊天模式（已直接开放只读法规/案例/论文检索与只读检索类 Skill，无需申请升级）。"
        "仅当任务需要写入或修改文件、执行代码、编译生成 PDF/Word、使用工作模式专属技能包，"
        "或产生其他外部副作用时，才调用此工具请求用户明确授权升级。"
    ),
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
    kind="control",
    read_only=True,
)


def mode_upgrade_request_spec() -> dict:
    return {
        "kind": "mode_upgrade",
        "question": "当前任务需要工作模式才能继续（写入文件、执行脚本、编译文档或使用工作模式技能）。要继续当前任务吗？",
        "options": [
            {"value": "upgrade_work", "label": "升级为工作模式"},
            {"value": "keep_chat", "label": "保持聊天模式"},
        ],
        "allow_free_text": False,
    }


def step_title(name: str, arguments: dict) -> str:
    if not isinstance(arguments, dict):
        return name
    if name == "read_skill":
        skill = arguments.get("skill_id") or arguments.get("name") or ""
        resource = arguments.get("resource")
        return f"{name}: {skill}" + (f"#{resource}" if resource else "")
    if name in {"write", "edit", "read"}:
        tag = " (append)" if name == "write" and arguments.get("append") else ""
        return f"{name}: {arguments.get('path', '')}{tag}"
    if name == "paper_compile":
        return f"{name}: {arguments.get('source_path', '')}"
    query = arguments.get("query")
    if isinstance(query, str) and query.strip():
        return f"{name}: {query.strip()[:80]}"
    return name


def rebuild_active_skills(saved: ExecutionState, retained_results: list[dict], *, mode: str) -> list[dict]:
    from backend.domains.agent.policies.skill_resolver import resolve_active_skills

    raw_skills = [
        item
        for item in saved.active_skills
        if isinstance(item, dict) and isinstance(item.get("skill_id"), str) and isinstance(item.get("version"), str)
    ]
    by_id = {item["skill_id"]: dict(item) for item in raw_skills}
    for raw in retained_results:
        if not isinstance(raw, dict) or raw.get("tool_name") != "read_skill":
            continue
        res = raw.get("result")
        if isinstance(res, dict) and isinstance(res.get("skill_id"), str) and isinstance(res.get("version"), str):
            by_id[res["skill_id"]] = {
                "skill_id": res["skill_id"],
                "version": res["version"],
                "requires_work_mode": bool(res.get("requires_work_mode", True)),
            }
    kept_ids = set(resolve_active_skills(list(by_id.keys()), mode=mode))
    return [item for sid, item in by_id.items() if sid in kept_ids]


async def recover_pending_writes(
    *,
    retained_records: list[dict],
    retained_results: list[dict],
    execution_tools,
    run_id: str,
    account_id: str | None,
    conversation_id: str | None,
    remember,
) -> None:
    known_results = {r["action_id"] for r in retained_results if isinstance(r, dict) and r.get("action_id")}
    for raw in list(retained_records):
        for pending in raw.get("body", {}).get("proposal", {}).get("action_requests", []):
            if pending["action_id"] in known_results:
                continue
            receipt = None
            if pending["tool_name"] == "write" and execution_tools:
                receipt = await execution_tools.recover_write(
                    ModuleRequest(
                        run_id=run_id,
                        call_id=uuid4().hex,
                        input=ActionRequest.model_validate(pending),
                        context={"account_id": account_id, "conversation_id": conversation_id},
                    )
                )
            if receipt is None:
                receipt = ActionResult(
                    tool_name=pending["tool_name"],
                    action_id=pending["action_id"],
                    outcome="error",
                    result={
                        "status": "unavailable",
                        "error": "execution_outcome_unknown",
                        "message": "上次运行未保存此调用结果；未自动重放操作。",
                    },
                )
            retained_results.append(receipt.model_dump(mode="json"))
            await remember("action", {"action": receipt.model_dump()}, retention="run")
            known_results.add(receipt.action_id)


def restore_loop_guard(loop_guard, records: list[dict]) -> None:
    """从已落盘的 ExecutionState.records 中恢复工具重复调用指纹计数。"""
    for record in records:
        body = record.get("body") or record.get("updates") or {}
        saved_reqs = {
            a["action_id"]: ActionRequest.model_validate(a)
            for a in body.get("proposal", {}).get("action_requests", [])
        }
        receipt = body.get("action")
        if receipt and receipt["action_id"] in saved_reqs:
            parsed_res = ActionResult.model_validate(receipt)
            if parsed_res.error is None or parsed_res.error.code != "tool_repeated":
                loop_guard.note(saved_reqs[parsed_res.action_id], parsed_res)


def resolve_module_timeout(settings, name: str, payload, *, mode: str | None, durable: bool, remaining: float) -> float:
    """计算单个认知模块或工具调用的超时预算（秒）。"""
    timeout = settings.runtime.call_timeout_seconds
    if name == "reasoning":
        mode_timeout = settings.model.generation_mode.call_timeout_seconds
        cap = settings.runtime.model_call_timeout_seconds or timeout
        timeout = min(cap, max(mode_timeout, 300.0 if mode == "work" else mode_timeout))
    elif name == "action":
        tool_name = getattr(payload, "tool_name", None)
        if tool_name == "paper_compile":
            timeout = settings.runtime.compile_timeout_seconds
        elif tool_name == "bash":
            args = getattr(payload, "arguments", None)
            req_t = args.get("timeout_seconds") if isinstance(args, dict) else None
            bash_t = (
                min(float(req_t), 120.0)
                if isinstance(req_t, (int, float)) and not isinstance(req_t, bool) and req_t > 0
                else min(float(settings.execution.command_timeout_seconds), 120.0)
            )
            timeout = bash_t + 10.0
        else:
            timeout = settings.runtime.action_timeout_seconds or timeout
    return min(timeout, settings.runtime.call_timeout_seconds if durable else remaining)


def merge_active_skill_receipt(active_skills: list[dict], res: ActionResult, *, mode: str) -> list[dict]:
    """根据 read_skill 成功回执更新生效技能清单并应用 supersedes 抑制。"""
    from backend.domains.agent.policies.skill_resolver import resolve_active_skills

    if res.tool_name != "read_skill" or res.outcome != "ok" or not isinstance(res.result, dict):
        return active_skills
    sid, ver = res.result.get("skill_id"), res.result.get("version")
    if not (isinstance(sid, str) and isinstance(ver, str)):
        return active_skills
    updated = [s for s in active_skills if s.get("skill_id") != sid]
    updated.append(
        {"skill_id": sid, "version": ver, "requires_work_mode": bool(res.result.get("requires_work_mode", True))}
    )
    kept_ids = set(resolve_active_skills([s["skill_id"] for s in updated], mode=mode))
    return [s for s in updated if s["skill_id"] in kept_ids]


def apply_memory_view(memory, compacted_ids: set[str], work: TaskState):
    """按已提交压缩覆盖集与当前任务状态即时裁剪工作记忆视图。

    常规未压缩轮次中，全部工具调用与结果已原样保留在 append-only 对话前缀中，
    不再每轮注入并删除易变 task_state 以保持跨协议 Prompt Cache 严格前缀单调性。
    """
    memory.records = [r for r in memory.records if r.record_id not in compacted_ids]
    memory.items = memory.records
    memory.required_item_ids = [i for i in memory.required_item_ids if i not in compacted_ids]
    has_work_state = bool(work.steps or work.blockers or work.goal)
    memory.task_state = work if (has_work_state and (compacted_ids or work.blockers)) else None
    return memory


def build_loop_candidates(
    material_candidates: list,
    required_material_ids: list[str],
    staged_inputs: list[dict],
    continuation_guidance: list[str],
    active_skills: list[dict],
) -> tuple[list[ContextItem], list[str]]:
    """构造单轮感知的宿主注入候选与必选 ID 清单。"""
    staged_ids = {item.get("material_id") for item in staged_inputs if isinstance(item, dict) and item.get("material_id")}
    loop_candidates = []
    for candidate in material_candidates:
        if staged_ids and getattr(candidate, "type", None) == "resource" and isinstance(getattr(candidate, "body", None), dict) and candidate.body.get("material_id") in staged_ids:
            trimmed = candidate.model_copy(deep=True)
            trimmed.body = {k: v for k, v in trimmed.body.items() if k not in {"units", "coverage"}}
            trimmed.body["read_hint"] = "全文已挂载至工作区 inputs/*.md，请直接用 read 读取，勿重复调用 read_material。"
            loop_candidates.append(trimmed)
        else:
            loop_candidates.append(candidate)
    loop_required = list(required_material_ids)
    if staged_inputs:
        loop_candidates.append(
            ContextItem(
                id="staged-workspace-inputs",
                type="message",
                source="harness",
                role="user",
                kind="workspace.inputs",
                body={
                    "inputs": staged_inputs,
                    "instruction": "绑定材料原件与全文 Markdown 已只读挂载到工作区 inputs/。请先用 read 读取 inputs/*.md 全文提取原稿信息，禁止对 inputs/ 写改、禁止重复调用 read_material 重读同名材料，也禁止反复向用户追问原稿已有字段。",
                },
            )
        )
        loop_required.append("staged-workspace-inputs")
    if continuation_guidance:
        loop_candidates.append(
            ContextItem(
                id="run-continuation-guidance",
                type="message",
                source="harness",
                role="user",
                kind="continuation_guidance",
                body={"guidance": continuation_guidance},
            )
        )
        loop_required.append("run-continuation-guidance")
    return loop_candidates, loop_required


def resolve_convergence_context_tokens(last_input_tokens: int, estimated_utf8_tokens: int) -> int:
    """优先使用上游实测 input_tokens；缺失时按 UTF-8 字节约 3:1 折算，避免中文 3 字节高估误触发收敛。"""
    if int(last_input_tokens or 0) > 0:
        return int(last_input_tokens)
    return max(0, int(estimated_utf8_tokens or 0) // 3)


def should_converge_to_writing(
    *,
    mode: str | None,
    round_index: int,
    max_rounds: int,
    active_skills: list[dict],
    tool_counts: dict[str, int],
    context_tokens: int = 0,
) -> bool:
    """判断工作模式是否应关闭外部检索并收敛至撰稿与编译交付阶段。"""
    if mode != "work" or tool_counts.get("paper_compile", 0) > 0:
        return False
    has_paper_skill = any(s.get("skill_id") == "csl-law-paper-generator" for s in active_skills)
    if has_paper_skill and tool_counts.get("write", 0) == 0:
        ext_calls = sum(tool_counts.get(t, 0) for t in EXTERNAL_RESEARCH_TOOLS)
        if round_index >= 14 or ext_calls >= 20 or (context_tokens >= 110_000 and ext_calls >= 4):
            return True
    return round_index >= max(1, max_rounds - 15)


def make_not_executed_result(settings, req: ActionRequest, error_code: str) -> ActionResult:
    err = settings.error(error_code)
    return ActionResult(
        tool_name=req.tool_name,
        action_id=req.action_id,
        outcome="error",
        error=err,
        result={"status": "not_executed", "message": err.message},
    )


def maybe_superseded_skill_result(req: ActionRequest, active_skills: list[dict], *, mode: str) -> ActionResult | None:
    if req.tool_name != "read_skill" or not isinstance(req.arguments, dict):
        return None
    from backend.domains.agent.policies.skill_resolver import superseded_by_active

    target_sid = str(req.arguments.get("skill_id") or req.arguments.get("name") or "").strip()
    superseded_by = superseded_by_active(target_sid, active_skills, mode=mode)
    if not superseded_by:
        return None
    return ActionResult(
        tool_name=req.tool_name,
        action_id=req.action_id,
        outcome="ok",
        result={
            "status": "superseded",
            "skill_id": target_sid,
            "superseded_by": superseded_by,
            "message": f"当前已激活更完整的写作技能 {superseded_by}，无需再读取被替代的只读技能 {target_sid}；请直接按 {superseded_by} 推进检索与写作交付。",
        },
    )


def build_execution_state(
    *,
    saved: ExecutionState,
    retained_records: list[dict],
    retained_results: list[dict],
    work: TaskState,
    tool_counts: dict[str, int],
    compacted_ids: set[str],
    completed_units: int,
    material_catalog,
    run_id: str,
    stop_reason: str | None,
    delivered_stages: list[str],
    remaining_work: list[str],
    recovery_mode: str | None,
    compaction_requested: bool,
    context_compaction_count: int,
    source_refs: list[dict],
    active_skills: list[dict],
    continuation_guidance: list[str],
    continuation,
    artifacts: list[dict] | None = None,
) -> dict:
    return ExecutionState(
        records=retained_records,
        tool_results=retained_results,
        task_state=work,
        tool_counts=tool_counts,
        compacted_record_ids=sorted(compacted_ids),
        rounds_completed=completed_units,
        material_coverage=material_catalog.coverage_for(run_id) if material_catalog else [],
        stop_reason=stop_reason,
        context_resources=material_catalog.context_resources_for(run_id) if material_catalog else [],
        delivered_stages=delivered_stages,
        remaining_work=remaining_work,
        material_statuses=(
            {k: parsed.manifest.status for k, parsed in material_catalog.runs.get(run_id, {}).items()}
            if material_catalog
            else {}
        ),
        recovery_mode=recovery_mode,
        recovery_attempts=saved.recovery_attempts,
        compaction_requested=compaction_requested,
        context_compaction_count=context_compaction_count,
        source_refs=source_refs,
        active_skills=active_skills,
        continuation_guidance=continuation_guidance,
        workspace_baseline=saved.workspace_baseline,
        workspace_baseline_origin=saved.workspace_baseline_origin,
        artifacts=artifacts if artifacts is not None else list(saved.artifacts),
        model_continuation=continuation.export_run_state(run_id) if continuation else {},
    ).model_dump(mode="json")
