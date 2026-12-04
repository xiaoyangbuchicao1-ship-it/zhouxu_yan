import { ApiError, resolveApiBase } from "../../../shared/api/client.ts";
import type {
  AdminConversationDetail,
  AdminConversationDetailFilters,
  AdminConversationFilters,
  AdminConversationList,
  AdminConversationSummary,
} from "./admin-types.ts";
import type { AdminModelDirectory } from "./admin-model-types.ts";

export class AdminApiError extends ApiError {
  constructor(code: string, status = 0) {
    super(code, status, adminErrorMessage(code));
    this.name = "AdminApiError";
  }
}

export function adminErrorMessage(code: string): string {
  const messages: Record<string, string> = {
    admin_required: "这个入口只对管理员开放。",
    cannot_change_self: "不能修改自己的管理员权限。",
    cannot_delete_self: "不能删除当前登录的管理员账户。",
    last_admin_required: "至少要保留一位管理员。",
    bootstrap_admin_protected: "引导管理员账号受保护，不能禁用、降权或删除。",
    account_has_active_runs: "这个账户还有正在运行的任务，请先停用或等任务结束再删除。",
    authentication_required: "登录状态已失效，请重新登录。",
    invalid_response: "管理台数据不完整，请重新加载。",
    account_not_found: "这个账户已不存在，请刷新列表。",
    run_not_found: "这条任务记录已不存在，请刷新列表。",
    unavailable: "管理员服务暂时不可用，请稍后重试。",
    timeout: "连接超时，请重试。",
    model_connectivity_unverified: "请先测试模型连通性，通过后再启用或设为默认。",
    model_must_be_enabled_for_default: "需要先启用模型，才能设为默认。",
    default_model_required_first: "请先将其他可用模型设为默认，再取消当前默认模型。",
    credential_encryption_unconfigured: "部署环境尚未设置 ZHOUXU_ADMIN_CREDENTIAL_KEY，暂不能在网页加密保存密钥，请改用环境变量方式。",
    credential_master_key_invalid: "主密钥配置无效，请检查 ZHOUXU_ADMIN_CREDENTIAL_KEY。",
    credential_ref_forbidden: "该环境变量名属于系统内部配置，不能作为模型密钥引用。",
    credential_ref_required: "请填写密钥环境变量名。",
    credential_ref_invalid: "环境变量名只能包含字母、数字、点、冒号或下划线。",
    credential_missing: "未在部署环境中找到对应的模型密钥。",
    api_key_required: "请填写 API Key。",
    api_key_not_allowed_for_env_ref: "使用环境变量模式时不能提交明文密钥。",
    endpoint_https_required: "接口地址必须使用 https://（如需连本机模型，请先在服务端开启允许本机配置）。",
    endpoint_private_address_blocked: "接口地址指向内网或受保护网段，已被安全策略拦截。",
    endpoint_localhost_blocked: "当前未开启本机模型地址支持，暂不允许连接 localhost / 127.0.0.1。",
    endpoint_invalid: "接口地址格式不正确，请包含完整域名。",
    endpoint_required: "请填写接口地址。",
    provider_exists: "服务商编号已存在，请换一个编号。",
    profile_exists: "模型编号已存在，请换一个编号。",
    provider_id_invalid: "服务商编号格式不正确（仅限字母、数字及 . _ : -）。",
    profile_id_invalid: "模型编号格式不正确（仅限字母、数字及 . _ : -）。",
    capability_model_list_required: "选择“指定模型”时，至少要勾选 1 个模型。",
    model_extra_header_forbidden: "自定义请求头不能覆盖 Authorization / Host 等受保护字段。",
    extra_headers_invalid: "自定义请求头格式有误，请按“Header-Name: Value”逐行填写。",
    provider_not_found: "这个服务商已不存在，请刷新页面。",
    profile_not_found: "这个模型已不存在，请刷新页面。",
    conversation_not_found: "这个会话已不存在。",
    source_not_found: "这条资料已不存在。",
    skill_not_found: "这个技能已不存在，请刷新页面。",
    provider_name_required: "请填写服务商名称。",
    provider_probe_requires_model: "这个服务商还没有模型，请先添加一个模型再测试。",
    model_label_required: "请填写模型名称。",
    upstream_model_required: "请填写上游模型 ID。",
    model_protocol_invalid: "接口格式不正确。",
    model_family_invalid: "模型系列不正确。",
    thinking_mode_invalid: "默认思考档位必须在可选档位里。",
    thinking_modes_invalid: "请至少选一个思考档位。",
    context_tokens_invalid: "上下文长度需要是正整数。",
    max_output_tokens_invalid: "最大输出需要是正整数。",
    access_scope_invalid: "可见范围不正确。",
    capabilities_invalid: "模型能力格式不正确。",
    sort_order_invalid: "排序需要是整数。",
    credential_decrypt_failed: "已保存的密钥无法解密，请重新填写 API Key。",
    capability_model_policy_invalid: "模型权限设置不正确。",
    capability_skill_policy_invalid: "技能权限设置不正确。",
    capability_model_list_invalid: "指定的模型不存在或已归档，请重新勾选。",
    capability_change_required: "没有需要保存的修改。",
    account_change_required: "没有需要保存的修改。",
    invalid_audit_cursor: "翻页信息已失效，请重新加载记录。",
    invalid_conversation_cursor: "翻页信息已失效，请重新加载会话。",
    admin_service_unavailable: "管理员服务暂时不可用，请稍后重试。",
    model_directory_unavailable: "模型服务暂时不可用，请稍后重试。",
    email_provider_unconfigured: "请先填写并保存有效的 Resend API Key 与发件邮箱，再开启邮箱验证码。",
    email_invalid: "邮箱地址格式不正确，请核对后重试。",
    material_quota_invalid: "单人附件空间上限需为 0 到 1048576 MB 之间的整数。",
    backup_keep_days_invalid: "备份保留份数需为 1 到 90 之间的整数。",
    backup_not_found: "这份备份文件已不存在，请刷新列表。",
    artifact_not_found: "这份生成交付文件已不存在或校验失败。",
    material_unavailable: "这份用户附件已不存在或暂时无法读取。",
    material_service_unavailable: "资料服务暂时不可用，请稍后重试。",
    storage_space_low: "服务器磁盘剩余空间不足 5 GB，已暂停新附件上传，请先清理空间。",
    model_group_not_found: "这个模型权限分组已不存在，请刷新页面。",
    model_group_name_required: "请填写分组名称。",
    model_group_name_invalid: "分组名称不能超过 80 个字符。",
    model_group_name_exists: "已有同名权限分组，请换一个名称。",
  };
  return messages[code] ?? "这次操作未能完成，请稍后重试。";
}

const FORBIDDEN_ADMIN_FIELDS = new Set([
  "attachments", "attachment_content", "disk_path", "storage_key", "payload_json",
  "system_prompt", "hidden_reasoning", "raw_frames", "tool_receipts", "stack",
  "secret", "api_key", "api_key_encrypted", "credential_value", "skill_source",
]);

export function rejectPrivateFields(value: unknown): void {
  if (Array.isArray(value)) {
    value.forEach(rejectPrivateFields);
    return;
  }
  if (!value || typeof value !== "object") return;
  for (const [key, child] of Object.entries(value)) {
    if (FORBIDDEN_ADMIN_FIELDS.has(key)) throw new AdminApiError("invalid_response");
    rejectPrivateFields(child);
  }
}

export function validateConversationList(value: unknown): AdminConversationList {
  rejectPrivateFields(value);
  if (!value || typeof value !== "object" || !Array.isArray((value as AdminConversationList).conversations)) {
    throw new AdminApiError("invalid_response");
  }
  for (const item of (value as AdminConversationList).conversations) {
    const fields = item as AdminConversationSummary & Record<string, unknown>;
    if (!fields.id || !fields.account_id || !fields.title || !fields.mode || typeof fields.run_count !== "number") {
      throw new AdminApiError("invalid_response");
    }
    if (["question", "user_question", "answer", "public_answer", "partial_answer", "runs"].some((k) => k in fields)) {
      throw new AdminApiError("invalid_response");
    }
  }
  return value as AdminConversationList;
}

export function validateConversationDetail(value: unknown): AdminConversationDetail {
  rejectPrivateFields(value);
  if (!value || typeof value !== "object") throw new AdminApiError("invalid_response");
  const result = value as AdminConversationDetail;
  if (!result.conversation?.id || !result.conversation.account_id || !Array.isArray(result.runs)) {
    throw new AdminApiError("invalid_response");
  }
  for (const run of result.runs) {
    if (!run.run_id || typeof run.user_question !== "string" || !run.status
      || !Array.isArray(run.sources) || !Array.isArray(run.artifacts)) {
      throw new AdminApiError("invalid_response");
    }
  }
  return result;
}

export function validateModelDirectory(value: unknown): AdminModelDirectory {
  rejectPrivateFields(value);
  if (!value || typeof value !== "object") throw new AdminApiError("invalid_response");
  const result = value as AdminModelDirectory;
  if (!Array.isArray(result.providers) || !Array.isArray(result.models)) throw new AdminApiError("invalid_response");
  for (const p of result.providers) {
    if (!p.id || !p.name || !p.default_protocol || typeof p.base_url !== "string" || typeof p.revision !== "number") {
      throw new AdminApiError("invalid_response");
    }
  }
  for (const m of result.models) {
    if (!m.profile_id || !m.provider_id || !m.upstream_model_id || !Array.isArray(m.thinking_modes)) {
      throw new AdminApiError("invalid_response");
    }
  }
  return result;
}

export function buildConversationQuery(filters: AdminConversationFilters | AdminConversationDetailFilters): string {
  const query = new URLSearchParams();
  if ("query" in filters && filters.query?.trim()) query.set("query", filters.query.trim());
  if ("mode" in filters && filters.mode && filters.mode !== "all") query.set("mode", filters.mode);
  if ("archived" in filters && filters.archived && filters.archived !== "all") {
    query.set("archived", filters.archived === "archived" ? "true" : "false");
  }
  if ("status" in filters && filters.status && filters.status !== "all") query.set("status", filters.status);
  if (filters.cursor) query.set("cursor", filters.cursor);
  if (filters.limit) query.set("limit", String(filters.limit));
  const value = query.toString();
  return value ? `?${value}` : "";
}

/** A model test streams two real rounds upstream; the server bounds it at 90s. */
export const MODEL_TEST_TIMEOUT_MS = 120_000;

export async function adminRequest<T>(path: string, token: string, options: RequestInit = {}, signal?: AbortSignal, timeoutMs = 15000): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  let timedOut = false;
  const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  try {
    const response = await fetch(`${resolveApiBase()}${path}`, {
      ...options,
      signal: controller.signal,
      cache: "no-store",
      credentials: "omit",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}`, ...options.headers },
    });
    if (response.status === 204) return undefined as T;
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      const code = typeof data?.detail === "string"
        ? data.detail
        : (typeof data?.error?.code === "string" ? data.error.code : (response.status >= 500 ? "unavailable" : "request_failed"));
      throw new AdminApiError(code, response.status);
    }
    if (data === null) throw new AdminApiError("invalid_response");
    return data as T;
  } catch (error) {
    if (signal?.aborted) throw error;
    if (error instanceof AdminApiError) throw error;
    throw new AdminApiError(timedOut ? "timeout" : "unavailable");
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

export async function fetchBinaryResponse(path: string, token: string, signal?: AbortSignal): Promise<{ blob: Blob; disposition: string }> {
  const controller = new AbortController();
  let timedOut = false;
  const abort = () => controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 60000);
  try {
    const response = await fetch(`${resolveApiBase()}${path}`, {
      method: "GET",
      signal: controller.signal,
      cache: "no-store",
      credentials: "omit",
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      const code = typeof data?.detail === "string" ? data.detail : response.status >= 500 ? "unavailable" : "request_failed";
      throw new AdminApiError(code, response.status);
    }
    return { blob: await response.blob(), disposition: response.headers.get("Content-Disposition") || "" };
  } catch (error) {
    if (signal?.aborted) throw error;
    if (error instanceof AdminApiError) throw error;
    throw new AdminApiError(timedOut ? "timeout" : "unavailable");
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

export async function downloadBinary(path: string, token: string, fallbackName: string): Promise<void> {
  const { blob, disposition } = await fetchBinaryResponse(path, token);
  const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const plainMatch = /filename="([^"]+)"/i.exec(disposition);
  const filename = utf8Match ? decodeURIComponent(utf8Match[1]) : plainMatch ? plainMatch[1] : fallbackName;
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
