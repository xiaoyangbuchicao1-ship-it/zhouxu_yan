import { adminErrorMessage, type AdminProviderBalance, type ModelProtocol, type ThinkingMode } from "../api/admin-api.ts";

export type ApiEcosystem = "openai" | "anthropic" | "gemini";
export type OpenAISubMode = "openai_chat_completions" | "openai_responses";

export interface ProviderTemplate {
  key: string;
  label: string;
  name: string;
  ecosystem: ApiEcosystem;
  openAiMode: OpenAISubMode;
  baseUrl: string;
  noKey?: boolean;
}

export const PROVIDER_TEMPLATES: ProviderTemplate[] = [
  { key: "siliconflow", label: "硅基流动", name: "硅基流动", ecosystem: "openai", openAiMode: "openai_chat_completions", baseUrl: "https://api.siliconflow.cn/v1" },
  { key: "openai", label: "OpenAI", name: "OpenAI", ecosystem: "openai", openAiMode: "openai_responses", baseUrl: "https://api.openai.com/v1" },
  { key: "anthropic", label: "Anthropic", name: "Anthropic", ecosystem: "anthropic", openAiMode: "openai_chat_completions", baseUrl: "https://api.anthropic.com/v1" },
  { key: "gemini", label: "Gemini", name: "Google Gemini", ecosystem: "gemini", openAiMode: "openai_chat_completions", baseUrl: "https://generativelanguage.googleapis.com/v1beta" },
  { key: "deepseek", label: "DeepSeek", name: "DeepSeek", ecosystem: "openai", openAiMode: "openai_chat_completions", baseUrl: "https://api.deepseek.com" },
  { key: "volcengine", label: "火山方舟", name: "火山方舟", ecosystem: "openai", openAiMode: "openai_chat_completions", baseUrl: "https://ark.cn-beijing.volces.com/api/v3" },
  { key: "ollama", label: "本地 Ollama", name: "本地 Ollama", ecosystem: "openai", openAiMode: "openai_chat_completions", baseUrl: "http://127.0.0.1:11434/v1", noKey: true },
  { key: "custom", label: "自定义中转", name: "", ecosystem: "openai", openAiMode: "openai_chat_completions", baseUrl: "" },
];

export const API_FORMATS: Array<{ key: string; label: string; ecosystem: ApiEcosystem; openAiMode?: OpenAISubMode }> = [
  { key: "openai-chat", label: "OpenAI 兼容", ecosystem: "openai", openAiMode: "openai_chat_completions" },
  { key: "openai-responses", label: "OpenAI Responses", ecosystem: "openai", openAiMode: "openai_responses" },
  { key: "anthropic", label: "Anthropic", ecosystem: "anthropic" },
  { key: "gemini", label: "Gemini", ecosystem: "gemini" },
];

export const CONTEXT_PRESETS = [
  { label: "32K", value: 32768 },
  { label: "64K", value: 65536 },
  { label: "128K", value: 131072 },
  { label: "200K", value: 200000 },
  { label: "1M", value: 1000000 },
];

export const OUTPUT_PRESETS = [
  { label: "4K", value: 4096 },
  { label: "8K", value: 8192 },
  { label: "16K", value: 16384 },
  { label: "32K", value: 32768 },
  { label: "64K", value: 65536 },
];

export const THINKING_MODES: ThinkingMode[] = ["none", "low", "medium", "high", "xhigh", "max"];
export const THINKING_LABELS: Record<ThinkingMode, string> = {
  none: "关闭",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
  max: "最高",
};

export const ACCESS_SCOPE_LABELS: Record<string, string> = {
  all: "全员默认",
  allowlist: "按分组授权",
  admin_only: "仅管理员",
};

export function ecosystemFromProtocol(protocol: ModelProtocol): ApiEcosystem {
  if (protocol === "anthropic_messages") return "anthropic";
  if (protocol === "google_generative_language") return "gemini";
  return "openai";
}

export function resolveProtocol(ecosystem: ApiEcosystem, openAiMode: OpenAISubMode, legacyProtocol?: ModelProtocol): ModelProtocol {
  if (ecosystem === "anthropic") return "anthropic_messages";
  if (ecosystem === "gemini") return "google_generative_language";
  if (legacyProtocol === "deepseek_chat_completions" && openAiMode === "openai_chat_completions") {
    return "deepseek_chat_completions";
  }
  return openAiMode;
}

export function protocolDisplayName(protocol: ModelProtocol): string {
  if (protocol === "anthropic_messages") return "Anthropic";
  if (protocol === "google_generative_language") return "Gemini";
  if (protocol === "openai_responses") return "OpenAI (Responses)";
  if (protocol === "deepseek_chat_completions") return "OpenAI (DeepSeek)";
  return "OpenAI 兼容";
}

export function authStyleForProtocol(protocol: ModelProtocol, noKey: boolean): "bearer" | "x-api-key" | "x-goog-api-key" | "none" {
  if (noKey) return "none";
  if (protocol === "anthropic_messages") return "x-api-key";
  if (protocol === "google_generative_language") return "x-goog-api-key";
  return "bearer";
}

export function formatTokenBudget(tokens: number): string {
  if (tokens >= 1000000 && tokens % 1000000 === 0) return `${tokens / 1000000}M`;
  if (tokens >= 1024 && tokens % 1024 === 0) return `${tokens / 1024}K`;
  if (tokens >= 1000 && tokens % 1000 === 0) return `${tokens / 1000}K`;
  return tokens.toLocaleString("zh-CN");
}

export function slugProviderId(name: string, presetKey?: string): string {
  const seed = (presetKey && presetKey !== "custom" ? presetKey : name)
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return seed || `provider-${Date.now().toString(36).slice(-4)}`;
}

export function probeErrorText(code: string | null | undefined): string {
  if (!code) return "连接失败，请核对地址、协议与 API Key";
  const map: Record<string, string> = {
    provider_auth_failed: "API Key 无效或无访问权限（401/403）",
    provider_rate_limited: "上游请求限流（429），请稍后重试",
    provider_timeout: "连接超时，请检查地址与端口是否可达",
    provider_unreachable: "无法连接目标服务器，请核对 Base URL 与端口",
    model_not_found: "上游接口返回模型不存在，请核对上游模型 ID",
    invalid_response: "上游返回格式与所选接口格式不匹配",
    model_rejected: "上游拒绝了请求",
    model_unavailable: "上游暂时不可用或已限流",
    model_invalid_response: "上游返回内容无法解析",
    probe_tool_not_called: "模型没有按要求调用工具",
  };
  return map[code] ?? adminErrorMessage(code);
}

const PROBE_STAGE_LABELS: Record<string, string> = {
  stream: "首轮请求失败",
  tool_call: "模型没有调用工具",
  tool_result: "回填工具结果被拒",
};

export function probeFailureText(code: string | null | undefined, stage: string | null | undefined, upstream: string | null | undefined): string {
  const reason = upstream?.trim() || probeErrorText(code);
  const label = stage ? PROBE_STAGE_LABELS[stage] : undefined;
  return label ? `${label}：${reason}` : reason;
}

export function formatThinkingSummary(modes: ThinkingMode[], defaultThinking: ThinkingMode): string {
  if (modes.length === 1 && modes[0] === "none") return "无思考";
  const defLabel = THINKING_LABELS[defaultThinking] ?? defaultThinking;
  return defaultThinking === "none" ? "思考可选" : `思考(${defLabel})`;
}

export function balanceTooltip(balance: AdminProviderBalance): string | undefined {
  if (balance.status !== "ok") return balance.notice || undefined;
  const parts: string[] = [];
  if (balance.granted_balance) parts.push(`赠送余额 ${balance.granted_balance}`);
  if (balance.topped_up_balance) parts.push(`充值余额 ${balance.topped_up_balance}`);
  if (balance.used_amount) parts.push(`累计已用 ${balance.used_amount}`);
  if (balance.source) parts.push(`来源 ${balance.source}`);
  return parts.length ? parts.join(" · ") : undefined;
}

export function testAllSummary(results: { label: string; ok: boolean }[]): string {
  const failed = results.filter((r) => !r.ok).map((r) => r.label);
  const head = `全部测试完成：通过 ${results.length - failed.length} 个，失败 ${failed.length} 个`;
  return failed.length ? `${head}（${failed.join("、")}）` : head;
}
