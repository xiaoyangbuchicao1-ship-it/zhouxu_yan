export type ModelProtocol =
  | "deepseek_chat_completions"
  | "openai_chat_completions"
  | "openai_responses"
  | "anthropic_messages"
  | "google_generative_language";

export type ModelFamily = "deepseek" | "gpt" | "claude" | "gemini" | "glm" | "qwen" | "kimi" | "other";
export type ThinkingMode = "none" | "low" | "medium" | "high" | "xhigh" | "max";
export type ConnectivityStatus = "unverified" | "verified" | "failed";

export interface AdminModelProvider {
  id: string;
  name: string;
  notes?: string;
  preset_type: string;
  default_protocol: ModelProtocol;
  auth_style: "bearer" | "x-api-key" | "x-goog-api-key" | "none";
  base_url: string;
  extra_headers?: Record<string, string>;
  credential_mode: "env_ref" | "encrypted_db" | "file_ref";
  credential_ref: string | null;
  api_key_hint?: string | null;
  credential_configured: boolean;
  enabled: boolean;
  revision: number;
  updated_at: string;
}

export interface AdminModelProfile {
  profile_id: string;
  provider_id: string;
  upstream_model_id: string;
  label: string;
  family: ModelFamily;
  protocol_override: ModelProtocol | null;
  protocol: ModelProtocol;
  context_tokens: number;
  max_output_tokens: number;
  thinking_modes: ThinkingMode[];
  default_thinking: ThinkingMode;
  capabilities: Record<string, string>;
  enabled: boolean;
  access_scope: string;
  is_default: boolean;
  is_domestic?: boolean;
  sort_order: number;
  source: string;
  checked_on: string | null;
  connectivity_status: ConnectivityStatus;
  connectivity_checked_at: string | null;
  connectivity_latency_ms: number | null;
  connectivity_error: string | null;
  connectivity_stage?: string | null;
  connectivity_message?: string | null;
  revision: number;
  updated_at: string;
}

export interface AdminModelDirectory {
  credential_encryption_ready?: boolean;
  local_hosts_allowed?: boolean;
  providers: AdminModelProvider[];
  models: AdminModelProfile[];
}

export interface AdminDiscoveredModel {
  id: string;
  family: ModelFamily;
  label: string;
  already_added: boolean;
  context_tokens?: number;
  max_output_tokens?: number;
  thinking_modes?: ThinkingMode[];
  default_thinking?: ThinkingMode;
  inferred_matched?: boolean;
  inferred_source?: string;
}

export interface AdminProviderDiscoverResult {
  supported: boolean;
  models: AdminDiscoveredModel[];
  notice: string | null;
}

export interface AdminProviderBalance {
  status: "ok" | "unknown" | "unsupported" | "auth_failed" | "unreachable";
  supported: boolean;
  display: string | null;
  currency: string | null;
  total_balance: string | null;
  granted_balance: string | null;
  topped_up_balance: string | null;
  used_amount: string | null;
  source: string | null;
  notice: string | null;
}

export interface AdminModelInferResult {
  model_id: string;
  family: ModelFamily;
  context_tokens: number;
  max_output_tokens: number;
  thinking_modes: ThinkingMode[];
  default_thinking: ThinkingMode;
  matched: boolean;
  source_hint: string;
  supports_vision?: boolean;
}

export interface AdminConnectivityTestResult {
  ok: boolean;
  connectivity_status: "verified" | "failed";
  latency_ms: number | null;
  http_status?: number | null;
  error_code: string | null;
  stage?: string | null;
  upstream_message?: string | null;
}

export type AdminProviderCreate = {
  id?: string;
  name: string;
  notes?: string;
  preset_type?: string;
  default_protocol: ModelProtocol;
  auth_style?: "bearer" | "x-api-key" | "x-goog-api-key" | "none";
  base_url: string;
  extra_headers?: Record<string, string>;
  credential_mode?: "env_ref" | "encrypted_db";
  credential_ref?: string | null;
  api_key?: string;
  enabled?: boolean;
};

export type AdminProviderUpdate = Partial<Omit<AdminProviderCreate, "id" | "preset_type">>;

export type AdminModelCreate = {
  profile_id?: string;
  provider_id: string;
  upstream_model_id: string;
  label: string;
  family?: ModelFamily;
  protocol_override?: ModelProtocol | null;
  context_tokens?: number;
  max_output_tokens?: number;
  thinking_modes?: ThinkingMode[];
  default_thinking?: ThinkingMode;
  enabled?: boolean;
  access_scope?: string;
  is_default?: boolean;
  sort_order?: number;
  capabilities?: Record<string, string>;
  source?: string;
  checked_on?: string;
};

export type AdminModelUpdate = Partial<
  Pick<
    AdminModelProfile,
    | "upstream_model_id"
    | "label"
    | "family"
    | "protocol_override"
    | "context_tokens"
    | "max_output_tokens"
    | "thinking_modes"
    | "default_thinking"
    | "enabled"
    | "access_scope"
    | "is_default"
    | "sort_order"
    | "capabilities"
  >
>;

export interface AdminCapability {
  account_id: string;
  email: string;
  display_name: string;
  model_policy: "default" | "allowlist" | "disabled";
  allowed_models: string[];
  group_id?: string | null;
  group_name?: string | null;
  group_allowed_models?: string[];
  skill_policy: "default" | "builtin_only" | "disabled";
  can_upload_skill: boolean;
  material_quota_mb?: number | null;
  material_used_bytes?: number;
  updated_at: string | null;
}

export interface AdminModelGroup {
  id: string;
  name: string;
  description: string;
  allowed_models: string[];
  member_count: number;
  created_at: string;
  updated_at: string;
}

export interface AdminModelGroupInput {
  name: string;
  description?: string;
  allowed_models: string[];
}

export interface AdminDomesticDefaultChange {
  profile_id: string;
  label: string;
  is_domestic: boolean;
  previous_scope: string;
  target_scope: string;
}

export interface AdminDomesticDefaultResult {
  dry_run: boolean;
  changes: AdminDomesticDefaultChange[];
  default_profile_id: string | null;
  default_profile_label: string | null;
  domestic_open_count: number;
}
