"""v2 深度按需压缩器：165K 软顶触发，一次压透至 ~45K 以内（平时绝不修改前缀）。"""

from __future__ import annotations

import json
import logging
from typing import Any

from backend.config.settings import Settings
from backend.contracts.modules.loop import ReasoningInput, ToolSpec
from backend.contracts.schemas.core import ModuleRequest
from backend.domains.agent.ledger import LedgerMessage, MessageLedger

logger = logging.getLogger(__name__)

SOFT_COMPACT_TRIGGER_TOKENS = 165_000
COMPACT_TARGET_TOKENS = 45_000
RECENT_KEEP_ROUNDS = 2


def _split_for_compaction(messages: list[LedgerMessage]) -> tuple[list[LedgerMessage], list[LedgerMessage]]:
    """切分为 (待摘要的旧历史, 原样保留的最近 2 轮精确尾巴)。"""
    if len(messages) <= 4:
        return [], list(messages)
    assistant_indices = [i for i, m in enumerate(messages) if m.role == "assistant"]
    if len(assistant_indices) <= RECENT_KEEP_ROUNDS:
        keep_from = max(1, len(messages) - 2)
    else:
        keep_from = assistant_indices[-RECENT_KEEP_ROUNDS]
        # 避免把用户首问切进尾巴导致毫无可压空间；若尾巴自身很少则保留完整近 2 轮
        if keep_from <= 1:
            keep_from = max(1, len(messages) - 2)
    return list(messages[:keep_from]), list(messages[keep_from:])


def _deterministic_handoff(
    head: list[LedgerMessage],
    *,
    active_skills: list[dict],
    workspace_files: list[str] | None = None,
    exhausted_tools: set[str] | None = None,
    reason: str = "context_soft_cap",
) -> str:
    goal = next((str(m.content or "")[:400] for m in head if m.role == "user" and m.name == "current_user_request"), "")
    tools_used: list[str] = []
    notes: list[str] = []
    for m in head:
        if m.role == "tool":
            tname = m.tool_name or "tool"
            if tname not in tools_used:
                tools_used.append(tname)
            txt = str(m.content or "")[:180]
            if txt:
                notes.append(f"- [{tname}] {txt}")
        elif m.role == "assistant" and isinstance(m.content, str) and m.content.strip():
            notes.append(f"- [阶段进展] {m.content.strip()[:180]}")
    skills_txt = ", ".join(f"{s.get('skill_id')}@{s.get('version', '')}" for s in active_skills if s.get("skill_id")) or "无"
    files_txt = ", ".join(workspace_files or []) or "按需 read 工作区 inputs/ 与 work/ 文件"
    closed_txt = ", ".join(sorted(exhausted_tools or ()))
    lines = [
        f"[上下文深度压缩交接（{reason}）]",
        f"原始目标摘要：{goal}",
        f"已激活技能：{skills_txt}",
        f"工作区关键文件指针：{files_txt}",
        *([f"已收口关闭工具（严禁再调）：{closed_txt}"] if closed_txt else []),
        f"此前已执行工具：{', '.join(tools_used) or '无'}",
        "关键过程轨迹摘录：",
        *notes[-10:],
        "继续要求：工作区文件（如 inputs/*.md、ledger.md、paper.typ）均在磁盘持久化留存，必要时直接 read 核对原文并推进最终交付。",
    ]
    return "\n".join(lines)


class ContextCompactor:
    """负责在实测输入 >= 165K 或预算告警时一次性将历史压透到 ~45K 以下。"""

    def __init__(self, model: Any, settings: Settings):
        self.model = model
        self.settings = settings

    async def compact(
        self,
        *,
        ledger: MessageLedger,
        run_id: str,
        system_prompt: str,
        tools: list[ToolSpec],
        active_skills: list[dict],
        current_tokens: int,
        workspace_files: list[str] | None = None,
        exhausted_tools: set[str] | None = None,
    ) -> tuple[int, int]:
        head, tail = _split_for_compaction(ledger.messages)
        if not head:
            return current_tokens, current_tokens

        from backend.domains.agent.prompt_policy import build_system_prompt

        compact_sys = build_system_prompt(self.settings, mode=None, tools=[], purpose="compaction")
        transcript_text = json.dumps([m.wire_signature() for m in head], ensure_ascii=False)
        skills_note = ", ".join(str(s.get("skill_id")) for s in active_skills if s.get("skill_id")) or "none"
        files_note = ", ".join(workspace_files or []) or "inputs/*.md / work/*"
        closed_note = f" | 已收口关闭工具（严禁再调）：{', '.join(sorted(exhausted_tools))}" if exhausted_tools else ""
        compact_user = LedgerMessage(
            role="user",
            origin_run_id=run_id,
            content=(
                f"当前已触发上下文深度压缩（压缩前 {current_tokens} tokens，目标压至 {COMPACT_TARGET_TOKENS} 以内）。\n"
                f"已激活技能：{skills_note}；工作区文件指针：{files_note}{closed_note}。\n"
                f"请严格保留用户目标、硬性约束、已核实法条案号/引用出处、工作区文件路径、已收口工具禁用约束与待办事项，对以下历史记录生成高保真交接摘要：\n{transcript_text}"
            ),
        )
        req = ModuleRequest(
            run_id=run_id,
            call_id=f"compact-{run_id[:8]}-{ledger.compacted_count + 1}",
            input=ReasoningInput(run_id=run_id, system_prompt=compact_sys, messages=[compact_user], tools=[], purpose="compaction"),
        )
        summary_text = ""
        try:
            proposal = await self.model.decide(req)
            candidate = (proposal.answer or "").strip()
            if candidate and not proposal.incomplete:
                summary_text = candidate
        except Exception as exc:
            logger.warning("model_compaction_fallback run=%s err=%s", run_id, exc)

        if not summary_text:
            summary_text = _deterministic_handoff(head, active_skills=active_skills, workspace_files=workspace_files, exhausted_tools=exhausted_tools)

        handoff_body = (
            f"{summary_text}\n\n"
            f"[交接锚点] 已激活技能：{skills_note} | 工作区指针：{files_note}{closed_note}"
        )
        summary_msg = LedgerMessage(
            role="user",
            name="compaction_summary",
            origin_run_id=run_id,
            content=handoff_body,
        )
        # 检查是否满足 <= COMPACT_TARGET_TOKENS；若 tail 本身过大再缩减 tail 至最后 1 轮
        candidate_msgs = [summary_msg, *tail]
        est_tokens = self._estimate_tokens(system_prompt, candidate_msgs, tools, run_id=run_id)
        if est_tokens > COMPACT_TARGET_TOKENS and len(tail) > 2:
            tail = tail[-2:]
            candidate_msgs = [summary_msg, *tail]
            est_tokens = self._estimate_tokens(system_prompt, candidate_msgs, tools, run_id=run_id)

        ledger.replace_after_compaction(candidate_msgs)
        return current_tokens, est_tokens

    def _estimate_tokens(self, system_prompt: str, messages: list[LedgerMessage], tools: list[ToolSpec], *, run_id: str) -> int:
        estimator = getattr(self.model, "estimate_context", None)
        if callable(estimator):
            try:
                return int(estimator(system_prompt, messages, tools, run_id=run_id).tokens)
            except Exception as exc:
                logger.warning("compactor_estimate_failed run=%s err=%s", run_id, exc)
        chars = len(system_prompt) + sum(len(str(m.content or "")) + len(json.dumps(m.tool_calls, ensure_ascii=False)) for m in messages)
        return max(100, chars // 3)
