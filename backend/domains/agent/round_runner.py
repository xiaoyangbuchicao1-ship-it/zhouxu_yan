"""单轮模型调用、流式增量转发、指数退避重试与账本初始化辅助。"""

from __future__ import annotations

import asyncio
import json
import logging
from time import perf_counter
from uuid import uuid4

from backend.contracts.events.streaming import StreamEvent
from backend.contracts.modules.loop import DecisionProposal, LedgerMessage, ToolSpec
from backend.contracts.schemas.core import ModuleRequest, PortError
from backend.domains.agent.helpers import Halt, recover_pending_writes, resolve_module_timeout, restore_loop_guard_from_ledger
from backend.domains.agent.ledger import MessageLedger, format_user_turn_message
from backend.contracts.modules.loop import ReasoningInput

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


async def initialize_run_ledger(
    *,
    saved,
    compaction_count: int,
    history: list | None,
    value,
    staged_inputs: list[dict],
    material_candidates: list,
    retained_results: list[dict],
    execution_tools,
    loop_guard,
    run_id: str,
    account_id: str | None,
    conv_id_or_sess: str | None,
) -> MessageLedger:
    """从检查点或全新输入构建严格的 Append-Only 消息账本，并恢复未完成写工具状态。"""
    ledger = MessageLedger(compacted_count=compaction_count)
    if saved.messages:
        ledger = MessageLedger(messages=[LedgerMessage.model_validate(m) for m in saved.messages], compacted_count=compaction_count)
        if ledger.messages and ledger.messages[-1].role == "assistant" and ledger.messages[-1].tool_calls:
            for tc in ledger.messages[-1].tool_calls:
                ledger.append(
                    LedgerMessage(
                        role="tool",
                        tool_call_id=tc["id"],
                        tool_name=tc["function"]["name"],
                        origin_run_id=run_id,
                        content=json.dumps({"status": "answered", "user_answers": value.facts.get("user_answers") or {}}, ensure_ascii=False),
                    )
                )
        elif value.facts.get("user_answers"):
            ledger.append(
                LedgerMessage(
                    role="user",
                    name="latest_user_response",
                    origin_run_id=run_id,
                    content=json.dumps({"latest_user_response": value.facts["user_answers"]}, ensure_ascii=False),
                )
            )
    else:
        for hm in _history_messages(history):
            ledger.append(hm)
        primary_u, ans_u = format_user_turn_message(
            text=value.text,
            facts=value.facts,
            constraints=value.constraints,
            staged_inputs=staged_inputs,
            material_summaries=_material_summaries_from_candidates(material_candidates),
            run_id=run_id,
        )
        ledger.append(primary_u)
        if ans_u is not None:
            ledger.append(ans_u)

    await recover_pending_writes(
        messages=ledger.messages,
        retained_results=retained_results,
        execution_tools=execution_tools,
        run_id=run_id,
        account_id=account_id,
        conversation_id=conv_id_or_sess,
    )
    restore_loop_guard_from_ledger(loop_guard, ledger.messages, retained_results)
    return ledger


async def decide_round_with_retries(
    *,
    model,
    model_context,
    settings,
    streams,
    control,
    tracker,
    guard,
    run_id: str,
    session_id: str,
    conversation_id: str | None,
    mode: str | None,
    system_prompt: str,
    messages: list[LedgerMessage],
    tools: list[ToolSpec],
    purpose: str,
    thinking_mode: str | None,
    thinking_override: str | None,
    display_round: int,
    deadline: float,
    curr_hash: str,
    curr_len: int,
    prefix_invalidated: bool,
    compacted_this_round: bool,
    comp_from: int | None,
    comp_to: int | None,
    last_answer: str | None,
    last_input_tokens: int,
    last_prefix_hash: str | None,
    last_prefix_len: int,
) -> tuple[DecisionProposal, int, str | None, str | None, int]:
    """执行单轮模型决策并在可恢复断流/限流时退避重试，全量记录 model_calls。"""
    proposal: DecisionProposal | None = None
    active_thinking = thinking_override or thinking_mode
    for attempt_idx in range(1, settings.runtime.model_retries + 2):
        guard()
        if streams is not None:
            streams.emit_stream(StreamEvent(type="answer", run_id=run_id, text=""))

        async def _on_delta(text: str) -> None:
            if streams is not None and text:
                streams.emit_stream(StreamEvent(type="delta", run_id=run_id, text=text))

        req = ModuleRequest(
            run_id=run_id,
            call_id=uuid4().hex,
            context={"mode": mode, "conversation_id": conversation_id or session_id},
            input=ReasoningInput(
                run_id=run_id,
                system_prompt=system_prompt,
                messages=list(messages),
                tools=tools,
                purpose=purpose,
                mode=mode,
                thinking_override=thinking_override,
            ),
        )
        call_began = perf_counter()
        try:
            decide_fn = getattr(model, "decide_stream", None)
            op = decide_fn(req, _on_delta) if callable(decide_fn) else model.decide(req)
            t_timeout = resolve_module_timeout(
                settings,
                "reasoning",
                req.input,
                mode=mode,
                remaining=deadline - perf_counter(),
                thinking_mode=active_thinking,
            )
            proposal = await asyncio.wait_for(control.read(op), timeout=t_timeout)
            usage_snap = getattr(model_context, "last_usage", lambda _r: None)(run_id) or {}
            new_in = tracker.record_model_success(
                round_index=display_round,
                attempt_index=attempt_idx,
                usage_snap=usage_snap,
                status="incomplete" if proposal.incomplete else "ok",
                duration_ms=int((perf_counter() - call_began) * 1000),
                prefix_hash=curr_hash,
                prefix_invalidated=prefix_invalidated,
                compaction_triggered=compacted_this_round,
                compacted_from_tokens=comp_from,
                compacted_to_tokens=comp_to,
                finish_reason=proposal.finish_reason or ("tool_calls" if proposal.kind == "action" else "stop"),
                thinking_mode=active_thinking,
            )
            if new_in is not None:
                last_input_tokens = new_in
            if (
                proposal.incomplete
                and proposal.finish_reason in {"model_invalid_response", "model_unavailable"}
                and attempt_idx <= settings.runtime.model_retries
            ):
                if proposal.answer:
                    last_answer = proposal.answer
                tracker.retry_cnt += 1
                logger.warning(
                    "model_incomplete_retry run=%s reason=%s attempt=%s/%s",
                    run_id,
                    proposal.finish_reason,
                    attempt_idx,
                    settings.runtime.model_retries + 1,
                )
                await asyncio.sleep(settings.runtime.model_retry_backoff_seconds * attempt_idx)
                continue
            last_prefix_hash, last_prefix_len = curr_hash, curr_len
            break
        except PortError as exc:
            tracker.record_model_failure(
                round_index=display_round,
                attempt_index=attempt_idx,
                http_status=exc.detail.get("http_status"),
                error_code=exc.error.code,
                upstream_error_summary=exc.detail.get("upstream_message") or exc.error.message,
                duration_ms=int((perf_counter() - call_began) * 1000),
                prefix_hash=curr_hash,
                prefix_invalidated=prefix_invalidated,
                compaction_triggered=compacted_this_round,
                compacted_from_tokens=comp_from,
                compacted_to_tokens=comp_to,
                thinking_mode=active_thinking,
            )
            if not exc.error.retryable or attempt_idx > settings.runtime.model_retries:
                raise Halt("failed", exc.error) from None
            tracker.retry_cnt += 1
            logger.warning("model_retry run=%s code=%s attempt=%s/%s", run_id, exc.error.code, attempt_idx, settings.runtime.model_retries)
            await asyncio.sleep(settings.runtime.model_retry_backoff_seconds * attempt_idx)
        except TimeoutError:
            tracker.record_model_failure(
                round_index=display_round,
                attempt_index=attempt_idx,
                http_status=None,
                error_code="timeout",
                upstream_error_summary="model call timed out",
                duration_ms=int((perf_counter() - call_began) * 1000),
                prefix_hash=curr_hash,
                prefix_invalidated=prefix_invalidated,
                thinking_mode=active_thinking,
            )
            if attempt_idx > settings.runtime.model_retries:
                raise Halt("failed", settings.error("timeout")) from None
            tracker.retry_cnt += 1
            await asyncio.sleep(settings.runtime.model_retry_backoff_seconds * attempt_idx)

    assert proposal is not None
    return proposal, last_input_tokens, last_answer, last_prefix_hash, last_prefix_len
