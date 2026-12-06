export interface ObservabilityStopReasonItem {
  reason: string;
  count: number;
}

export interface ObservabilityRunStats {
  total: number;
  succeeded: number;
  failed: number;
  cancelled: number;
  waiting_user: number;
  running: number;
  success_rate: number | null;
  stop_reasons: ObservabilityStopReasonItem[];
}

export interface ObservabilityCacheStats {
  recorded: boolean;
  hit_ratio: number | null;
  model_call_count: number;
  retry_count: number;
  compaction_count: number;
  prefix_invalidation_count: number;
}

export interface ObservabilityTokenStats {
  recorded: boolean;
  input_tokens: number | null;
  cached_tokens: number | null;
  cache_creation_tokens: number | null;
  output_tokens: number | null;
}

export interface ObservabilityLatencyStats {
  recorded: boolean;
  wall_p50_ms: number | null;
  wall_p95_ms: number | null;
  round_p50_ms: number | null;
  round_p95_ms: number | null;
  ttft_p50_ms: number | null;
  ttft_p95_ms: number | null;
}

export interface ObservabilityModelBreakdown {
  model_profile_id: string;
  protocol: string | null;
  runs: number;
  success_rate: number | null;
  cache_hit_ratio: number | null;
  input_tokens: number | null;
  cached_tokens: number | null;
  output_tokens: number | null;
  avg_wall_ms: number | null;
  p95_wall_ms: number | null;
  avg_ttft_ms: number | null;
}

export interface ObservabilityTrendPoint {
  date: string;
  runs: number;
  succeeded: number;
  cache_hit_ratio: number | null;
  input_tokens: number | null;
  cached_tokens: number | null;
  output_tokens: number | null;
}

export interface ObservabilityToolRanking {
  tool: string;
  source: string;
  calls: number;
  success_count: number;
  error_count: number;
  success_rate: number | null;
  avg_ms: number | null;
  p95_ms: number | null;
}

export interface ObservabilityFilterOptions {
  models: string[];
  protocols: string[];
  accounts: Array<{ account_id: string; label: string }>;
}

export interface AdminMacroObservabilityResponse {
  recorded: boolean;
  window_days: number;
  runs: ObservabilityRunStats;
  cache: ObservabilityCacheStats;
  tokens: ObservabilityTokenStats;
  latency: ObservabilityLatencyStats;
  models: ObservabilityModelBreakdown[];
  trends: ObservabilityTrendPoint[];
  tools: ObservabilityToolRanking[];
  filters_available: ObservabilityFilterOptions;
}

export interface AdminObservabilityRunItem {
  run_id: string;
  conversation_id: string | null;
  conversation_title: string | null;
  account_id: string | null;
  account_label: string | null;
  question_preview: string | null;
  mode: string | null;
  model_profile_id: string | null;
  protocol: string | null;
  thinking_mode: string | null;
  status: string;
  stop_reason: string | null;
  error_code: string | null;
  rounds: number;
  model_call_count: number;
  retry_count: number;
  compaction_count: number;
  prefix_invalidation_count: number;
  avg_cache_hit_ratio: number | null;
  total_input_tokens: number | null;
  total_cached_tokens: number | null;
  total_cache_creation_tokens: number | null;
  total_output_tokens: number | null;
  total_tool_calls: number;
  tool_success_count: number;
  wall_ms: number | null;
  avg_round_ms: number | null;
  avg_ttft_ms: number | null;
  created_at: string;
  completed_at: string | null;
}

export interface AdminObservabilityRunsResponse {
  items: AdminObservabilityRunItem[];
}

export interface MicroTraceModelCall {
  id: number;
  attempt_index: number;
  model_profile_id: string | null;
  upstream_model_id: string | null;
  protocol: string | null;
  thinking_mode: string | null;
  mode: string | null;
  status: string;
  http_status: number | null;
  error_code: string | null;
  upstream_error_summary: string | null;
  input_tokens: number | null;
  cached_tokens: number | null;
  cache_creation_tokens: number | null;
  output_tokens: number | null;
  cache_hit_ratio: number | null;
  ttft_ms: number | null;
  duration_ms: number;
  prefix_hash: string | null;
  prefix_invalidated: boolean;
  compaction_triggered: boolean;
  compacted_from_tokens: number | null;
  compacted_to_tokens: number | null;
  finish_reason: string | null;
  created_at: string;
}

export interface MicroTraceToolCall {
  id: number;
  action_id: string | null;
  tool: string;
  source: string;
  outcome: string;
  duration_ms: number;
  error_code: string | null;
  args_summary: string | null;
  result_summary: string | null;
  hit_count: number | null;
  ts: number;
}

export interface MicroTraceRound {
  round_index: number;
  model_calls: MicroTraceModelCall[];
  tool_calls: MicroTraceToolCall[];
}

export interface MicroTraceSummary {
  recorded: boolean;
  run_id: string;
  conversation_id: string | null;
  conversation_title: string | null;
  account_id: string | null;
  account_label: string | null;
  question_preview: string | null;
  mode: string | null;
  model_profile_id: string | null;
  protocol: string | null;
  thinking_mode: string | null;
  status: string;
  stop_reason: string | null;
  error_code: string | null;
  rounds: number;
  model_call_count: number;
  retry_count: number;
  compaction_count: number;
  prefix_invalidation_count: number;
  avg_cache_hit_ratio: number | null;
  total_input_tokens: number | null;
  total_cached_tokens: number | null;
  total_cache_creation_tokens: number | null;
  total_output_tokens: number | null;
  total_tool_calls: number;
  tool_success_count: number;
  tool_success_rate: number | null;
  wall_ms: number | null;
  avg_round_ms: number | null;
  avg_ttft_ms: number | null;
  delivery_check: DeliveryCheck | null;
  created_at: string | null;
  completed_at: string | null;
}

export interface DeliveryCheck {
  paper_pdf_ok?: boolean;
  paper_docx_ok?: boolean;
  three_corpus_checked?: boolean;
}

export interface AdminRunTraceResponse {
  summary: MicroTraceSummary;
  rounds: MicroTraceRound[];
  unattributed_tool_calls: MicroTraceToolCall[];
}

export interface ObservabilityFilters {
  days?: number;
  model_profile_id?: string;
  protocol?: string;
  account_id?: string;
  mode?: string;
  status?: string;
  limit?: number;
}
