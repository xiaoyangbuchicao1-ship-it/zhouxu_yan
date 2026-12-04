export interface AdminSkillStatus {
  id: string;
  name: string;
  summary: string;
  version: string;
  visibility: string;
  mode_scope?: "chat" | "work" | null;
  status: "ready" | "unavailable" | "not_configured";
  owner_email: string | null;
  updated_at: string | null;
}

export interface AdminUploadedSkill {
  id: string;
  name: string;
  summary: string;
  version: number;
  owner_id: string;
  owner_email: string | null;
  active: boolean;
  file_count: number;
  size_bytes: number;
  updated_at: string;
}

export interface AdminTool {
  name: string;
  summary: string;
  kind: string;
  read_only: boolean;
  chat: boolean;
  work: boolean;
  source: string;
  source_label: string;
  status: "ready" | "degraded" | "unavailable" | "not_configured";
  status_reason: string | null;
  parameters: Array<{ name: string; required: boolean }>;
  calls: number;
  errors: number;
  empty: number;
  avg_ms: number | null;
  last_call_at: number | null;
  last_error_code: string | null;
}

export interface AdminToolsResponse {
  window_days: number;
  recording: boolean;
  summary: { total: number; chat: number; work: number; calls: number; errors: number };
  tools: AdminTool[];
}

export interface AdminToolCall {
  ts: number;
  outcome: "ok" | "partial" | "empty" | "error";
  duration_ms: number;
  mode: string | null;
  account_id: string | null;
  account_email: string | null;
  conversation_id: string | null;
  run_id: string | null;
  error_code: string | null;
}

export interface AdminHostStorage {
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  status: "ok" | "warn" | "critical";
}

export interface AdminCleanupBucket {
  key: string;
  label: string;
  bytes: number;
  items: number;
}

export interface AdminCleanupPreview {
  reclaimable_bytes: number;
  reclaimable_items: number;
  last_cleanup_at: number | null;
  last_cleanup_bytes: number;
  breakdown: AdminCleanupBucket[];
}

export interface AdminCleanupResult {
  cleaned_bytes: number;
  cleaned_dirs: number;
  cleaned_rows: number;
}

export interface AdminBackupItem {
  name: string;
  size_bytes: number;
  modified_at: number;
}

export interface AdminElasticStorage {
  policy: "normal" | "tightened_warn" | "paused_critical";
  base_quota_mb: number;
  effective_default_quota_mb: number;
  uploads_paused: boolean;
}

export interface AdminSystemMetrics {
  collected_at: string;
  compute: {
    cpu_cores: number;
    cpu_percent: number | null;
    load_1m: number | null;
    memory_used_bytes: number | null;
    memory_limit_bytes: number | null;
    memory_percent: number | null;
    process_rss_bytes: number | null;
    host_memory_total_bytes: number | null;
    host_memory_available_bytes: number | null;
    in_container: boolean;
  };
  opensearch: {
    status: "ready" | "degraded" | "unavailable" | "unconfigured";
    latency_ms?: number | null;
    heap_used_bytes?: number | null;
    heap_max_bytes?: number | null;
    heap_used_percent?: number | null;
    cpu_percent?: number | null;
    reason?: string;
  };
  concurrency: {
    active_runs: number;
    waiting_for_slot: number;
    session_queued: number;
    queued_runs: number;
    active_sessions: number;
    max_concurrent_runs: number;
    active_sse_streams: number;
  };
  http: {
    window_seconds: number;
    inflight_requests: number;
    request_count: number;
    rpm: number;
    p50_ms: number | null;
    p95_ms: number | null;
    error_count: number;
    error_rate: number;
  };
  model_calls: {
    window_minutes: number;
    recent_calls: number;
    recent_errors: number;
    recent_p50_ms: number | null;
    recent_p95_ms: number | null;
    calls_24h: number;
    errors_24h: number;
    p50_24h_ms: number | null;
    p95_24h_ms: number | null;
  };
  storage: AdminHostStorage & Partial<AdminElasticStorage>;
  capacity: {
    load_level: "normal" | "busy" | "overloaded";
    recommended_concurrent_runs: number;
    recommended_online_users: number;
    reasons: string[];
  };
}

export interface AdminDataResponse {
  recording: boolean;
  corpus: Array<{
    key: string;
    label: string;
    status: "ready" | "degraded" | "unavailable" | "not_configured";
    count: number | null;
    reason: string | null;
    searches_24h: number;
    empty_24h: number;
    errors_24h: number;
    avg_ms_24h: number | null;
  }>;
  stores: Array<{
    file: string;
    label: string;
    purpose: string;
    size_bytes: number;
    modified_at: number;
    tables: Array<{ name: string; rows: number }>;
  }>;
  backups: AdminBackupItem[];
  disk: Array<{ label: string; size_bytes: number | null; files: number | null }>;
  host_storage?: AdminHostStorage;
  elastic_storage?: AdminElasticStorage;
  cleanup_preview?: AdminCleanupPreview;
}

export interface AdminOpsSettings {
  credential_encryption_ready: boolean;
  email_verification_enabled: boolean;
  allow_password_reset: boolean;
  email_ready: boolean;
  resend_from_email: string;
  resend_from_name: string;
  resend_api_key_hint: string | null;
  resend_key_configured: boolean;
  resend_key_source: "encrypted_db" | "env" | "none";
  material_quota_mb: number;
  auto_maintenance_enabled: boolean;
  backup_keep_days: number;
  updated_at: string | null;
}

export interface AdminOpsSettingsUpdate {
  email_verification_enabled?: boolean;
  allow_password_reset?: boolean;
  resend_from_email?: string;
  resend_from_name?: string;
  resend_api_key?: string;
  clear_resend_api_key?: boolean;
  material_quota_mb?: number;
  auto_maintenance_enabled?: boolean;
  backup_keep_days?: number;
}

export interface AdminEmailTestResult {
  ok: boolean;
  message_id: string | null;
  error_code: string | null;
  detail: string | null;
}

export interface AdminMaterialPassage {
  id: string;
  ordinal: number;
  locator: string;
  heading_path: string[] | null;
  text: string;
}

export interface AdminPassageListResponse {
  chunks: AdminMaterialPassage[];
  next_cursor: string | null;
  truncated: boolean;
  parse_status: string;
  complete: boolean;
  notices: string[];
}
