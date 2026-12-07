"""v2 深度按需压缩器：165K 软顶触发，一次压透至 ~45K 以内（平时绝不修改前缀）。"""

from __future__ import annotations

import asyncio
import json
import logging
from time import perf_counter
from typing import Any

from backend.config.settings import Settings
from backend.contracts.modules.loop import ReasoningInput, ToolSpec
from backend.contracts.schemas.core import ModuleRequest, PortError
from backend.domains.agent.ledger import LedgerMessage, MessageLedger

logger = logging.getLogger(__name__)

SOFT_COMPACT_TRIGGER_TOKENS = 165_000
COMPACT_TARGET_TOKENS = 45_000
RECENT_KEEP_ROUNDS = 2


def _group_turns(messages: list[LedgerMessage]) -> list[list[LedgerMessage]]:
    """按完整回合边界聚合消息（assistant 与全部配对 tool 同块），杜绝孤立 tool_result。"""
    turns: list[list[LedgerMessage]] = []
    for msg in messages:
        if msg.role == "tool" and turns and turns[-1][0].role == "assistant":
            turns[-1].append(msg)
        else:
            turns.append([msg])
    return turns


def _split_for_compaction(messages: list[LedgerMessage]) -> tuple[list[LedgerMessage], list[LedgerMessage]]:
    """按完整回合边界切分为 (待摘要旧历史, 原样保留尾巴)。"""
    turns = _group_turns(messages)
    if len(turns) <= 1:
        return [], list(messages)
    assistant_turn_indices = [idx for idx, blk in enumerate(turns) if blk[0].role == "assistant"]
    if len(assistant_turn_indices) > RECENT_KEEP_ROUNDS:
        keep_turn_idx = assistant_turn_indices[-RECENT_KEEP_ROUNDS]
        if keep_turn_idx <= 0:
            keep_turn_idx = 1
    elif len(turns) == 2:
        keep_turn_idx = 1
    else:
        keep_turn_idx = max(1, len(turns) - RECENT_KEEP_ROUNDS)
    return [m for blk in turns[:keep_turn_idx] for m in blk], [m for blk in turns[keep_turn_idx:] for m in blk]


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
        "继续要求：工作区文件（如 inputs/ 原稿与已写入文件）均在磁盘持久化留存，必要时直接 read 核对原文并推进最终交付。",
    ]
    return "\n".join(lines)


class ContextCompactor:
    """负责在实测输入 >= 165K 或预算告警时一次性将历史压透到 ~45K 以下。"""

    def __init__(self, model: Any, settings: Settings):
        self.model = model
        self.settings = settings

    @staticmethod
    def _record_failure(
        tracker: Any,
        *,
        round_index: int,
        began: float,
        current_tokens: int,
        error_code: str,
        upstream_error_summary: str,
        http_status: int | None = None,
    ) -> None:
        if tracker is not None:
            tracker.record_model_failure(
                round_index=round_index,
                attempt_index=1,
                http_status=http_status,
                error_code=error_code,
                upstream_error_summary=upstream_error_summary,
                duration_ms=int((perf_counter() - began) * 1000),
                prefix_hash="",
                prefix_invalidated=False,
                compaction_triggered=True,
                compacted_from_tokens=current_tokens,
                purpose="compaction",
            )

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
        remaining: float | None = None,
        tracker: Any = None,
        round_index: int = 0,
    ) -> tuple[int, int]:
        head, tail = _split_for_compaction(ledger.messages)
        if not head:
            return current_tokens, current_tokens

        # 先按完整回合边界裁剪超标尾巴并并入待摘要区，保证绝不残留孤立 tool_result 且不丢关键证据
        tail_turns = _group_turns(tail)
        placeholder = LedgerMessage(role="user", name="compaction_summary", origin_run_id=run_id, content="S" * 600)
        while tail_turns and self._estimate_tokens(
            system_prompt, [placeholder, *[m for blk in tail_turns for m in blk]], tools, run_id=run_id
        ) > COMPACT_TARGET_TOKENS:
            head.extend(tail_turns.pop(0))
        tail = [m for blk in tail_turns for m in blk]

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
        timeout = float(self.settings.context_policy.compaction_seconds)
        if remaining is not None:
            timeout = min(timeout, max(0.01, float(remaining)))
        began = perf_counter()
        try:
            proposal = await asyncio.wait_for(self.model.decide(req), timeout=timeout)
            dur_ms = int((perf_counter() - began) * 1000)
            usage_snap = getattr(self.model, "last_usage", lambda _r: None)(run_id) or {}
            candidate = (proposal.answer or "").strip()
            ok = bool(candidate and not proposal.incomplete)
            if ok:
                summary_text = candidate
            if tracker is not None:
                tracker.record_model_success(
                    round_index=round_index,
                    attempt_index=1,
                    usage_snap=usage_snap,
                    status="ok" if ok else "incomplete",
                    duration_ms=dur_ms,
                    prefix_hash="",
                    prefix_invalidated=False,
                    compaction_triggered=True,
                    compacted_from_tokens=current_tokens,
                    compacted_to_tokens=None,
                    finish_reason=proposal.finish_reason or "stop",
                    purpose="compaction",
                )
        except TimeoutError:
            logger.warning("model_compaction_timeout run=%s timeout=%.2fs", run_id, timeout)
            self._record_failure(
                tracker, round_index=round_index, began=began, current_tokens=current_tokens,
                error_code="timeout", upstream_error_summary=f"compaction timed out after {timeout:.2f}s",
            )
        except PortError as exc:
            logger.warning("model_compaction_fallback run=%s code=%s err=%s", run_id, exc.error.code, exc)
            self._record_failure(
                tracker, round_index=round_index, began=began, current_tokens=current_tokens,
                http_status=exc.detail.get("http_status"), error_code=exc.error.code,
                upstream_error_summary=exc.detail.get("upstream_message") or exc.error.message,
            )
        except Exception as exc:
            logger.warning("model_compaction_fallback run=%s err=%s", run_id, exc)
            self._record_failure(
                tracker, round_index=round_index, began=began, current_tokens=current_tokens,
                error_code="compaction_failed", upstream_error_summary=str(exc),
            )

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
        tail_turns = _group_turns(tail)
        candidate_msgs = [summary_msg, *[m for blk in tail_turns for m in blk]]
        est_tokens = self._estimate_tokens(system_prompt, candidate_msgs, tools, run_id=run_id)
        while est_tokens > COMPACT_TARGET_TOKENS and tail_turns:
            tail_turns.pop(0)
            candidate_msgs = [summary_msg, *[m for blk in tail_turns for m in blk]]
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
