"""运行遥测跟踪器：聚合单次 Run 的模型调用、工具执行、缓存前缀变更与汇总指标。"""

from __future__ import annotations

from datetime import datetime, timezone
from time import perf_counter

from backend.adapters.storage import metrics_proxy as telemetry
from backend.adapters.storage.telemetry_sanitize import summarize_tool_arguments, summarize_tool_result
from backend.contracts.schemas.core import Error
from backend.domains.agent.helpers import build_delivery_check


class RunTelemetryTracker:
    def __init__(
        self,
        *,
        run_id: str,
        conversation_id: str | None,
        account_id: str | None,
        mode: str,
        model_profile_id: str | None,
        upstream_model_id: str | None,
        protocol: str | None,
        thinking_mode: str | None,
        created_at: str,
        started_at: float,
    ) -> None:
        self.run_id = run_id
        self.conversation_id = conversation_id
        self.account_id = account_id
        self.mode = mode
        self.model_profile_id = model_profile_id
        self.upstream_model_id = upstream_model_id
        self.protocol = protocol
        self.thinking_mode = thinking_mode
        self.created_at = created_at
        self.started_at = started_at
        self.t_in = self.t_cached = self.t_write = self.t_out = 0
        self.has_token_usage = False
        self.model_call_cnt = self.retry_cnt = self.prefix_inv_cnt = 0
        self.tool_calls_cnt = self.tool_ok_cnt = 0
        self.ttft_samples: list[float] = []
        self.round_durations_ms: list[int] = []
        self.summary_recorded = False
        telemetry.mark_run_running(
            run_id=self.run_id,
            mode=self.mode,
            model_profile_id=self.model_profile_id,
            protocol=self.protocol,
            thinking_mode=self.thinking_mode,
        )

    def record_model_success(
        self,
        *,
        round_index: int,
        attempt_index: int,
        usage_snap: dict,
        status: str,
        duration_ms: int,
        prefix_hash: str,
        prefix_invalidated: bool,
        compaction_triggered: bool,
        compacted_from_tokens: int | None,
        compacted_to_tokens: int | None,
        finish_reason: str,
        purpose: str = "main",
        thinking_mode: str | None = None,
    ) -> int | None:
        self.model_call_cnt += 1
        in_t = usage_snap.get("input_tokens")
        ca_t = usage_snap.get("cached_tokens")
        cw_t = usage_snap.get("cache_creation_tokens")
        out_t = usage_snap.get("output_tokens")
        updated_input_tokens: int | None = None
        if isinstance(in_t, int) and in_t > 0:
            updated_input_tokens = in_t
            self.has_token_usage = True
            self.t_in += in_t
            self.t_cached += int(ca_t or 0)
            self.t_write += int(cw_t or 0)
            self.t_out += int(out_t or 0)
        if isinstance(usage_snap.get("ttft_ms"), (int, float)):
            self.ttft_samples.append(float(usage_snap["ttft_ms"]))
        telemetry.record_model_call(
            run_id=self.run_id, conversation_id=self.conversation_id, account_id=self.account_id,
            round_index=round_index, attempt_index=attempt_index, purpose=purpose,
            model_profile_id=self.model_profile_id, upstream_model_id=self.upstream_model_id,
            protocol=self.protocol, thinking_mode=thinking_mode or self.thinking_mode, mode=self.mode,
            status=status, http_status=usage_snap.get("http_status") or 200,
            input_tokens=in_t, cached_tokens=ca_t, cache_creation_tokens=cw_t, output_tokens=out_t,
            ttft_ms=usage_snap.get("ttft_ms"), duration_ms=duration_ms,
            prefix_hash=prefix_hash, prefix_invalidated=prefix_invalidated,
            compaction_triggered=compaction_triggered, compacted_from_tokens=compacted_from_tokens,
            compacted_to_tokens=compacted_to_tokens, finish_reason=finish_reason,
        )
        return updated_input_tokens

    def record_model_failure(
        self,
        *,
        round_index: int,
        attempt_index: int,
        http_status: int | None,
        error_code: str,
        upstream_error_summary: str,
        duration_ms: int,
        prefix_hash: str,
        prefix_invalidated: bool,
        compaction_triggered: bool = False,
        compacted_from_tokens: int | None = None,
        compacted_to_tokens: int | None = None,
        purpose: str = "main",
        thinking_mode: str | None = None,
    ) -> None:
        self.model_call_cnt += 1
        telemetry.record_model_call(
            run_id=self.run_id, conversation_id=self.conversation_id, account_id=self.account_id,
            round_index=round_index, attempt_index=attempt_index, purpose=purpose,
            model_profile_id=self.model_profile_id, upstream_model_id=self.upstream_model_id,
            protocol=self.protocol, thinking_mode=thinking_mode or self.thinking_mode, mode=self.mode,
            status="failed", http_status=http_status, error_code=error_code,
            upstream_error_summary=upstream_error_summary, duration_ms=duration_ms,
            prefix_hash=prefix_hash, prefix_invalidated=prefix_invalidated,
            compaction_triggered=compaction_triggered, compacted_from_tokens=compacted_from_tokens,
            compacted_to_tokens=compacted_to_tokens,
        )

    def record_tool_call(
        self,
        *,
        tool_name: str,
        action_id: str,
        arguments: dict,
        result,
        duration_ms: int,
        round_index: int,
    ) -> None:
        self.tool_calls_cnt += 1
        if result.outcome in {"ok", "partial"}:
            self.tool_ok_cnt += 1
        res_sum, hit_cnt = summarize_tool_result(tool_name, result.outcome, result.result)
        telemetry.record_tool(
            tool=tool_name, outcome=result.outcome, duration_ms=duration_ms, mode=self.mode,
            account_id=self.account_id, conversation_id=self.conversation_id, run_id=self.run_id,
            error_code=result.error.code if result.error else None,
            round_index=round_index, action_id=action_id,
            args_summary=summarize_tool_arguments(arguments),
            result_summary=res_sum, hit_count=hit_cnt,
        )

    def record_summary_once(
        self,
        *,
        status: str,
        stop_reason: str,
        error: Error | None,
        rounds: int,
        compaction_count: int,
        active_skills: dict,
        tool_counts: dict[str, int],
        artifacts: list[dict],
        available_tool_names: set[str],
    ) -> None:
        if self.summary_recorded:
            return
        self.summary_recorded = True
        wall_ms = int((perf_counter() - self.started_at) * 1000)
        avg_round = int(sum(self.round_durations_ms) / len(self.round_durations_ms)) if self.round_durations_ms else None
        avg_ttft = round(sum(self.ttft_samples) / len(self.ttft_samples), 1) if self.ttft_samples else None
        dcheck = build_delivery_check(active_skills, tool_counts, artifacts, available_tool_names)
        telemetry.record_run_summary(
            run_id=self.run_id, conversation_id=self.conversation_id, account_id=self.account_id,
            mode=self.mode, model_profile_id=self.model_profile_id, protocol=self.protocol,
            thinking_mode=self.thinking_mode, status=status, stop_reason=stop_reason,
            error_code=error.code if error else None, rounds=rounds,
            model_call_count=self.model_call_cnt, retry_count=self.retry_cnt,
            compaction_count=compaction_count, prefix_invalidation_count=self.prefix_inv_cnt,
            total_input_tokens=self.t_in if self.has_token_usage else None,
            total_cached_tokens=self.t_cached if self.has_token_usage else None,
            total_cache_creation_tokens=self.t_write if self.has_token_usage else None,
            total_output_tokens=self.t_out if self.has_token_usage else None,
            total_tool_calls=self.tool_calls_cnt, tool_success_count=self.tool_ok_cnt,
            wall_ms=wall_ms, avg_round_ms=avg_round, avg_ttft_ms=avg_ttft,
            delivery_check=dcheck, created_at=self.created_at, completed_at=datetime.now(timezone.utc).isoformat(),
        )
