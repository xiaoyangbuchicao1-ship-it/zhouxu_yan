"""Admin macro & micro observability API response contracts."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from backend.contracts.schemas.core import Contract


class ObservabilityStopReasonItem(Contract):
    reason: str
    count: int = Field(ge=0)


class ObservabilityRunStats(Contract):
    total: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    failed: int = Field(ge=0)
    cancelled: int = Field(ge=0)
    waiting_user: int = Field(ge=0)
    running: int = Field(ge=0)
    success_rate: float | None = None
    stop_reasons: list[ObservabilityStopReasonItem] = Field(default_factory=list)


class ObservabilityCacheStats(Contract):
    recorded: bool = False
    hit_ratio: float | None = None
    model_call_count: int = Field(default=0, ge=0)
    retry_count: int = Field(default=0, ge=0)
    compaction_count: int = Field(default=0, ge=0)
    prefix_invalidation_count: int = Field(default=0, ge=0)


class ObservabilityTokenStats(Contract):
    recorded: bool = False
    input_tokens: int | None = None
    cached_tokens: int | None = None
    cache_creation_tokens: int | None = None
    output_tokens: int | None = None


class ObservabilityLatencyStats(Contract):
    recorded: bool = False
    wall_p50_ms: float | None = None
    wall_p95_ms: float | None = None
    round_p50_ms: float | None = None
    round_p95_ms: float | None = None
    ttft_p50_ms: float | None = None
    ttft_p95_ms: float | None = None


class ObservabilityModelBreakdown(Contract):
    model_profile_id: str
    protocol: str | None = None
    runs: int = Field(ge=0)
    success_rate: float | None = None
    cache_hit_ratio: float | None = None
    input_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int | None = None
    avg_wall_ms: float | None = None
    p95_wall_ms: float | None = None
    avg_ttft_ms: float | None = None


class ObservabilityTrendPoint(Contract):
    date: str
    runs: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    cache_hit_ratio: float | None = None
    input_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int | None = None


class ObservabilityToolRanking(Contract):
    tool: str
    source: str
    calls: int = Field(ge=0)
    success_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    success_rate: float | None = None
    avg_ms: float | None = None
    p95_ms: float | None = None


class ObservabilityFilterAccount(Contract):
    account_id: str
    label: str


class ObservabilityFilterOptions(Contract):
    models: list[str] = Field(default_factory=list)
    protocols: list[str] = Field(default_factory=list)
    accounts: list[ObservabilityFilterAccount] = Field(default_factory=list)


class AdminMacroObservabilityResponse(Contract):
    recorded: bool = False
    window_days: int
    runs: ObservabilityRunStats
    cache: ObservabilityCacheStats
    tokens: ObservabilityTokenStats
    latency: ObservabilityLatencyStats
    models: list[ObservabilityModelBreakdown] = Field(default_factory=list)
    trends: list[ObservabilityTrendPoint] = Field(default_factory=list)
    tools: list[ObservabilityToolRanking] = Field(default_factory=list)
    filters_available: ObservabilityFilterOptions = Field(default_factory=ObservabilityFilterOptions)


class AdminObservabilityRunItem(Contract):
    run_id: str
    conversation_id: str | None = None
    conversation_title: str | None = None
    account_id: str | None = None
    account_label: str | None = None
    question_preview: str | None = None
    mode: str | None = None
    model_profile_id: str | None = None
    protocol: str | None = None
    thinking_mode: str | None = None
    status: str
    stop_reason: str | None = None
    error_code: str | None = None
    rounds: int = 0
    model_call_count: int = 0
    retry_count: int = 0
    compaction_count: int = 0
    prefix_invalidation_count: int = 0
    avg_cache_hit_ratio: float | None = None
    total_input_tokens: int | None = None
    total_cached_tokens: int | None = None
    total_cache_creation_tokens: int | None = None
    total_output_tokens: int | None = None
    total_tool_calls: int = 0
    tool_success_count: int = 0
    wall_ms: int | None = None
    avg_round_ms: int | None = None
    avg_ttft_ms: float | None = None
    created_at: str
    completed_at: str | None = None


class AdminObservabilityRunsResponse(Contract):
    items: list[AdminObservabilityRunItem] = Field(default_factory=list)


class MicroTraceModelCall(Contract):
    id: int
    attempt_index: int
    purpose: str = "main"
    model_profile_id: str | None = None
    upstream_model_id: str | None = None
    protocol: str | None = None
    thinking_mode: str | None = None
    mode: str | None = None
    status: str
    http_status: int | None = None
    error_code: str | None = None
    upstream_error_summary: str | None = None
    input_tokens: int | None = None
    cached_tokens: int | None = None
    cache_creation_tokens: int | None = None
    output_tokens: int | None = None
    cache_hit_ratio: float | None = None
    ttft_ms: float | None = None
    duration_ms: int
    prefix_hash: str | None = None
    prefix_invalidated: bool = False
    compaction_triggered: bool = False
    compacted_from_tokens: int | None = None
    compacted_to_tokens: int | None = None
    finish_reason: str | None = None
    created_at: str


class MicroTraceToolCall(Contract):
    id: int
    action_id: str | None = None
    tool: str
    source: str
    outcome: str
    duration_ms: int
    error_code: str | None = None
    args_summary: str | None = None
    result_summary: str | None = None
    hit_count: int | None = None
    ts: float


class MicroTraceRound(Contract):
    round_index: int
    model_calls: list[MicroTraceModelCall] = Field(default_factory=list)
    tool_calls: list[MicroTraceToolCall] = Field(default_factory=list)


class MicroTraceSummary(Contract):
    recorded: bool = False
    run_id: str
    conversation_id: str | None = None
    conversation_title: str | None = None
    account_id: str | None = None
    account_label: str | None = None
    question_preview: str | None = None
    mode: str | None = None
    model_profile_id: str | None = None
    protocol: str | None = None
    thinking_mode: str | None = None
    status: str
    stop_reason: str | None = None
    error_code: str | None = None
    rounds: int = 0
    model_call_count: int = 0
    retry_count: int = 0
    compaction_count: int = 0
    prefix_invalidation_count: int = 0
    avg_cache_hit_ratio: float | None = None
    total_input_tokens: int | None = None
    total_cached_tokens: int | None = None
    total_cache_creation_tokens: int | None = None
    total_output_tokens: int | None = None
    total_tool_calls: int = 0
    tool_success_count: int = 0
    tool_success_rate: float | None = None
    wall_ms: int | None = None
    avg_round_ms: int | None = None
    avg_ttft_ms: float | None = None
    delivery_check: dict[str, Any] | None = None
    created_at: str | None = None
    completed_at: str | None = None


class AdminRunTraceResponse(Contract):
    summary: MicroTraceSummary
    rounds: list[MicroTraceRound] = Field(default_factory=list)
    unattributed_tool_calls: list[MicroTraceToolCall] = Field(default_factory=list)
