"""智能体主循环辅助函数（v2：工作模式收敛、被替代技能拦截、断点恢复与交付校验）。"""

from __future__ import annotations

from functools import lru_cache
import json
from uuid import uuid4

from backend.config.settings import Settings, load_settings
from backend.contracts.harness.execution import ExecutionState
from backend.contracts.modules.loop import ActionRequest, ActionResult, LedgerMessage, ToolSpec
from backend.contracts.schemas.core import Error, ModuleRequest
from backend.skills.registry import SkillNotFound, SkillRegistry, default_skill_registry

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
    if "source_path" in arguments:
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
    messages: list[LedgerMessage],
    retained_results: list[dict],
    execution_tools,
    run_id: str,
    account_id: str | None,
    conversation_id: str | None,
) -> None:
    known_results = {r["action_id"] for r in retained_results if isinstance(r, dict) and r.get("action_id")}
    known_tool_msgs = {m.tool_call_id for m in messages if m.role == "tool" and m.tool_call_id}
    for msg in list(messages):
        if msg.role != "assistant" or not msg.tool_calls:
            continue
        for call in msg.tool_calls:
            aid = call.get("id")
            fn = call.get("function") or {}
            tname = fn.get("name", "")
            if not aid or (aid in known_results and aid in known_tool_msgs):
                continue
            receipt = None
            if tname == "write" and execution_tools:
                args = json.loads(fn.get("arguments") or "{}")
                receipt = await execution_tools.recover_write(
                    ModuleRequest(
                        run_id=run_id,
                        call_id=uuid4().hex,
                        input=ActionRequest(action_id=aid, tool_name=tname, arguments=args),
                        context={"account_id": account_id, "conversation_id": conversation_id},
                    )
                )
            if receipt is None:
                receipt = ActionResult(
                    tool_name=tname,
                    action_id=aid,
                    outcome="error",
                    result={
                        "status": "unavailable",
                        "error": "execution_outcome_unknown",
                        "message": "上次运行未保存此调用结果；未自动重放操作。",
                    },
                )
            retained_results.append(receipt.model_dump(mode="json"))
            if aid not in known_tool_msgs:
                from backend.domains.agent.ledger import encode_tool_result_for_ledger

                content, meta = encode_tool_result_for_ledger(receipt)
                messages.append(
                    LedgerMessage(
                        role="tool",
                        tool_call_id=aid,
                        tool_name=tname,
                        origin_run_id=run_id,
                        content=content,
                        meta=meta,
                    )
                )
                known_tool_msgs.add(aid)


def restore_loop_guard_from_ledger(loop_guard, messages: list[LedgerMessage], retained_results: list[dict]) -> None:
    by_id = {r["action_id"]: ActionResult.model_validate(r) for r in retained_results if isinstance(r, dict) and r.get("action_id")}
    for msg in messages:
        if msg.role != "assistant":
            continue
        for call in msg.tool_calls:
            aid = call.get("id")
            if aid and aid in by_id:
                res = by_id[aid]
                if res.error is None or res.error.code != "tool_repeated":
                    fn = call.get("function") or {}
                    req = ActionRequest(action_id=aid, tool_name=fn.get("name", ""), arguments=json.loads(fn.get("arguments") or "{}"))
                    loop_guard.note(req, res)


_THINKING_TIER_ORDER = ("none", "low", "medium", "high", "xhigh", "max")


def clamp_thinking_mode(current: str | None, *, max_mode: str | None) -> str | None:
    """若 current 高于 max_mode，返回收口后的目标档位；否则返回 None。"""
    if not current or not max_mode:
        return None
    cur_l = current.strip().lower()
    cap_l = max_mode.strip().lower()
    if cur_l in _THINKING_TIER_ORDER and cap_l in _THINKING_TIER_ORDER:
        if _THINKING_TIER_ORDER.index(cur_l) > _THINKING_TIER_ORDER.index(cap_l):
            return cap_l
    return None


def step_down_thinking_mode(current: str | None) -> str:
    tier = (current or "").strip().lower()
    if tier in {"max", "xhigh", "high"}:
        return "medium"
    return "low"


def resolve_module_timeout(settings, name: str, payload, *, mode: str | None, remaining: float, thinking_mode: str | None = None) -> float:
    timeout = settings.runtime.call_timeout_seconds
    if name == "reasoning":
        mode_cfg = settings.model.modes.get(thinking_mode) if thinking_mode else None
        mode_timeout = mode_cfg.call_timeout_seconds if mode_cfg is not None else settings.model.generation_mode.call_timeout_seconds
        cap = settings.runtime.model_call_timeout_seconds or timeout
        timeout = min(cap, max(mode_timeout, 300.0 if mode == "work" else mode_timeout))
    elif name == "action":
        tool_name = str(getattr(payload, "tool_name", "") or "")
        if tool_name in settings.runtime.tool_timeouts:
            timeout = settings.runtime.tool_timeouts[tool_name]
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
    return min(timeout, remaining)


def merge_active_skill_receipt(active_skills: list[dict], res: ActionResult, *, mode: str) -> list[dict]:
    from backend.domains.agent.policies.skill_resolver import resolve_active_skills

    if res.tool_name != "read_skill" or res.outcome != "ok" or not isinstance(res.result, dict):
        return active_skills
    sid, ver = res.result.get("skill_id"), res.result.get("version")
    if not (isinstance(sid, str) and isinstance(ver, str)):
        return active_skills
    updated = [s for s in active_skills if s.get("skill_id") != sid]
    updated.append({"skill_id": sid, "version": ver, "requires_work_mode": bool(res.result.get("requires_work_mode", True))})
    kept_ids = set(resolve_active_skills([s["skill_id"] for s in updated], mode=mode))
    return [s for s in updated if s["skill_id"] in kept_ids]


def resolve_convergence_context_tokens(last_input_tokens: int, estimated_utf8_tokens: int) -> int:
    if int(last_input_tokens or 0) > 0:
        return int(last_input_tokens)
    return max(0, int(estimated_utf8_tokens or 0) // 3)


@lru_cache(maxsize=1)
def _default_settings() -> Settings:
    return load_settings()


def _skill_policies(active_skills: list[dict], *, registry: SkillRegistry | None = None) -> tuple[set[str], set[str], list[str], str]:
    reg = registry or default_skill_registry()
    preflight: set[str] = set()
    required: set[str] = set()
    artifacts: list[str] = []
    hints: list[str] = []
    for item in active_skills:
        sid = item.get("skill_id") if isinstance(item, dict) else None
        if not isinstance(sid, str) or not sid.strip():
            continue
        try:
            meta = reg.descriptor(sid.strip()).metadata
        except SkillNotFound:  # cleanup: custom or uninstalled skill keeps safe defaults
            meta = {}
        preflight.update(t for t in (meta.get("preflight_tools") or []) if isinstance(t, str))
        required.update(t for t in (meta.get("required_tools") or []) if isinstance(t, str))
        for ext in meta.get("required_artifacts") or []:
            if isinstance(ext, str) and ext.lower() not in artifacts:
                artifacts.append(ext.lower())
        hint = str(meta.get("convergence_hint") or "").strip()
        if hint and hint not in hints:
            hints.append(hint)
    return preflight, required, artifacts, " ".join(hints)


def should_converge_to_writing(
    *,
    mode: str | None,
    round_index: int,
    max_rounds: int,
    active_skills: list[dict],
    tool_counts: dict[str, int],
    context_tokens: int = 0,
    protocol: str | None = None,
    available_tools: set[str] | None = None,
    settings: Settings | None = None,
    registry: SkillRegistry | None = None,
) -> bool:
    if mode != "work":
        return False
    cfg = settings or _default_settings()
    preflight, required, _artifacts, _hint = _skill_policies(active_skills, registry=registry)
    terminal_tools = (required - {"write"}) | set(cfg.runtime.tool_timeouts.keys())
    if any(tool_counts.get(t, 0) > 0 for t in terminal_tools):
        return False
    if (preflight or required) and tool_counts.get("write", 0) == 0:
        missing_preflight = (preflight & available_tools) - {t for t, c in tool_counts.items() if c > 0} if available_tools else set()
        if missing_preflight and round_index < 14 and context_tokens < 155_000:
            return False
        ext_calls = sum(tool_counts.get(t, 0) for t in (EXTERNAL_RESEARCH_TOOLS | preflight))
        pol = cfg.protocol_policies.get(protocol or "")
        c_round = pol.converge_round if pol else 14
        c_ext = pol.converge_ext_calls if pol else 20
        if ext_calls >= 20 or (round_index >= 14 and ext_calls >= c_ext) or round_index >= c_round or (context_tokens >= 110_000 and ext_calls >= 4):
            return True
    return round_index >= max(1, max_rounds - 15)


def convergence_directive(
    settings: Settings,
    *,
    active_skills: list[dict],
    available_tools: set[str],
    tool_counts: dict[str, int],
    protocol: str | None,
    current_thinking: str | None,
    registry: SkillRegistry | None = None,
) -> tuple[set[str], str | None, str]:
    preflight, _req, _arts, skill_hint = _skill_policies(active_skills, registry=registry)
    uncalled_preflight = {t for t in preflight if tool_counts.get(t, 0) == 0}
    to_close = (EXTERNAL_RESEARCH_TOOLS & available_tools) - uncalled_preflight
    pol = settings.protocol_policies.get(protocol or "")
    next_thinking = clamp_thinking_mode(current_thinking, max_mode=pol.converged_max_thinking_mode if pol else None)
    msg = skill_hint or "检索阶段已达轮次或上下文预算并收口；请立即基于已核验依据与工作区输入，调用写入及后续构建工具完成最终交付。"
    return to_close, next_thinking, msg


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


def build_delivery_check(
    active_skills: list[dict],
    tool_counts: dict[str, int],
    artifacts: list[dict],
    available_tools: set[str],
    *,
    registry: SkillRegistry | None = None,
) -> dict | None:
    preflight, _req, req_arts, _hint = _skill_policies(active_skills, registry=registry)
    if not req_arts:
        return None
    exts = {str(a.get("name") or "").lower().rsplit(".", 1)[-1] for a in artifacts if isinstance(a, dict) and int(a.get("size_bytes") or 0) > 0 and "." in str(a.get("name") or "")}
    needed_preflight = preflight & available_tools
    preflight_done = all(tool_counts.get(t, 0) > 0 for t in needed_preflight) if needed_preflight else True
    return {
        "paper_pdf_ok": "pdf" in exts,
        "paper_docx_ok": "docx" in exts or "docm" in exts,
        "three_corpus_checked": preflight_done,
    }
