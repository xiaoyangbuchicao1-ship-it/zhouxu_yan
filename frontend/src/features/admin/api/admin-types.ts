import type { AccountRole } from "../../../shared/auth/auth-session.ts";

export type { AccountRole };

export interface AdminAccount {
  id: string;
  email: string;
  display_name: string;
  alias?: string | null;
  alias_note?: string | null;
  status: "active" | "disabled";
  role: AccountRole;
  register_ip?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminTask {
  run_id: string;
  account_id: string;
  account_email: string;
  conversation_id: string;
  question: string;
  status: string;
  model: string | null;
  provider: string | null;
  created_at: string;
  completed_at: string | null;
  elapsed_ms: number | null;
  answer_chars: number;
  error_code: string | null;
}

export interface AdminOverview {
  total_accounts: number;
  active_accounts: number;
  disabled_accounts: number;
  admin_accounts: number;
  audit_events: number;
  tasks_24h: number;
  failed_24h: number;
  active_tasks: number;
  recent_failed: AdminTask[];
  stuck_tasks: AdminTask[];
}

export type AdminAccountUpdate = Partial<Pick<AdminAccount, "status" | "role">>;

export interface AdminAccountPage {
  accounts: AdminAccount[];
  query: string;
  status: "active" | "disabled" | null;
  role: AccountRole | null;
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

export type AdminAuditCategory = "all" | "operations" | "account" | "capability" | "model" | "conversation" | "skill" | "auth";
export type AdminAuditOutcome = "all" | "succeeded" | "failed";

export interface AdminAuditFilters {
  category?: AdminAuditCategory;
  outcome?: AdminAuditOutcome;
  query?: string;
  cursor?: string | null;
  limit?: number;
}

export interface AdminAuditEvent {
  id: string;
  action: string;
  actor_id: string;
  actor_email: string;
  target_account_id: string | null;
  target_email: string | null;
  target_alias?: string | null;
  resource_type?: string;
  resource_id?: string | null;
  outcome?: "succeeded" | "failed";
  details: Record<string, unknown>;
  created_at: string;
}

export interface AdminAuditPage {
  events: AdminAuditEvent[];
  category_counts?: Record<string, number> | null;
  next_cursor?: string | null;
}

export interface AdminDashboardData {
  overview: AdminOverview;
  accounts: AdminAccount[];
  audit: AdminAuditEvent[];
}

export type ConversationMode = "chat" | "work";
export type ConversationStatusFilter = "all" | "succeeded" | "active" | "failed" | "no_runs";

export interface AdminConversationStatusCounts {
  all: number;
  succeeded: number;
  active: number;
  failed: number;
  no_runs: number;
}

export interface AdminConversationSummary {
  id: string;
  account_id: string;
  title: string;
  mode: ConversationMode;
  archived: boolean;
  run_count: number;
  latest_status: string | null;
  latest_run_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminConversationSource {
  source_id: string;
  kind: "law" | "case" | "paper" | "web" | null;
  title: string;
  locator?: string | null;
  section?: string | null;
  version_date?: string | null;
  version_label?: string | null;
  authors?: string | null;
  collection?: string | null;
  url?: string | null;
  domain?: string | null;
  snippet?: string | null;
  verified_read?: boolean | null;
  used_in_answer?: boolean | null;
}

export interface AdminConversationArtifact {
  artifact_id: string;
  name: string;
  media_type: string;
  size_bytes: number;
  sha256: string;
  version: number;
  kind: "document" | "preview" | "file";
  preview_artifact_id?: string | null;
}

export interface AdminRunMaterial {
  material_id: string;
  filename: string;
  media_type: string;
  size_bytes: number;
  status: string;
}

export interface AdminRunToolTrace {
  tool_name: string;
  tool_label: string;
  query?: string | null;
  result_count?: number | null;
  status: "succeeded" | "failed";
  summary?: string | null;
}

export interface AdminSourceDocument {
  source_id: string;
  kind?: "law" | "case" | "paper" | null;
  title: string;
  locator?: string | null;
  section?: string | null;
  version_date?: string | null;
  version_label?: string | null;
  authors?: string | null;
  collection?: string | null;
  text: string;
  source_url?: string | null;
}

export interface AdminConversationRun {
  run_id: string;
  user_question: string;
  public_answer: string | null;
  status: string;
  model: string | null;
  provider: string | null;
  protocol: string | null;
  thinking_mode: string | null;
  error_code: string | null;
  error_message?: string | null;
  created_at: string;
  first_event_at?: string | null;
  first_delta_at?: string | null;
  completed_at?: string | null;
  first_delta_ms?: number | null;
  elapsed_ms: number | null;
  current_unit?: string | null;
  context_compaction_count?: number;
  continuation_guidance?: string[];
  source_summary?: Record<string, number>;
  materials?: AdminRunMaterial[];
  tool_traces?: AdminRunToolTrace[];
  sources: AdminConversationSource[];
  artifacts: AdminConversationArtifact[];
}

export interface AdminConversationAccount {
  id: string;
  email: string;
  display_name: string;
  alias?: string | null;
  alias_note?: string | null;
}

export interface AdminConversationDetail {
  account?: AdminConversationAccount | null;
  conversation: Omit<AdminConversationSummary, "run_count" | "last_status">;
  runs: AdminConversationRun[];
  next_cursor: string | null;
}

export interface AdminConversationList {
  account?: AdminConversationAccount | null;
  conversations: AdminConversationSummary[];
  status_counts?: AdminConversationStatusCounts;
  next_cursor: string | null;
}

export interface AdminConversationFilters {
  query?: string;
  mode?: ConversationMode | "all";
  archived?: "active" | "archived" | "all";
  status?: ConversationStatusFilter;
  cursor?: string | null;
  limit?: number;
}

export interface AdminConversationDetailFilters {
  cursor?: string | null;
  limit?: number;
}

export interface AdminAuditSummary {
  operations_24h: number;
  logins_24h: number;
  login_failures_24h: number;
  conversation_views_24h: number;
  disabled_accounts: number;
}

export interface AdminHealthItem {
  status: "ready" | "degraded" | "unavailable" | "not_configured";
  count?: number;
  reason?: string;
}
