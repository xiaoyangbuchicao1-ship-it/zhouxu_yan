export function formatObsPercent(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "未记录";
  return `${(value * 100).toFixed(1)}%`;
}

export function formatObsTokens(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "未记录";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(2)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return value.toLocaleString("zh-CN");
}

export function formatObsMs(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "未记录";
  if (value >= 60_000) {
    const mins = Math.floor(value / 60_000);
    const secs = ((value % 60_000) / 1000).toFixed(1);
    return `${mins} 分 ${secs} 秒`;
  }
  if (value >= 1_000) return `${(value / 1_000).toFixed(2)}s`;
  return `${Math.round(value)}ms`;
}

export function protocolLabel(protocol: string | null | undefined): string {
  if (!protocol) return "未记录";
  const labels: Record<string, string> = {
    deepseek_chat_completions: "DeepSeek Chat",
    openai_chat_completions: "OpenAI Chat",
    openai_responses: "OpenAI Responses",
    anthropic_messages: "Anthropic Messages",
    google_generative_language: "Gemini Native",
  };
  return labels[protocol] ?? protocol;
}

export function stopReasonLabel(reason: string | null | undefined): string {
  if (!reason) return "未记录";
  const labels: Record<string, string> = {
    succeeded: "正常完成",
    waiting_user: "等待用户补充",
    cancelled: "手动取消",
    round_limit: "触达轮次上限",
    timeout: "超时中止",
    model_unavailable: "模型服务不可用",
    model_rejected: "模型参数拒绝",
    model_output_incomplete: "输出不完整",
    deliverable_missing: "交付物校验未通过",
    tool_repeated: "重复调用拦截",
  };
  return labels[reason] ?? reason;
}

export function deliveryCheckLabel(
  check:
    | {
        paper_pdf_ok?: boolean;
        paper_docx_ok?: boolean;
        three_corpus_checked?: boolean;
      }
    | null
    | undefined,
  fallbackReason?: string | null,
): string {
  if (!check) return stopReasonLabel(fallbackReason);
  const missing: string[] = [];
  if (check.paper_pdf_ok === false) missing.push("PDF");
  if (check.paper_docx_ok === false) missing.push("Word");
  if (check.three_corpus_checked === false) missing.push("三库建证");
  if (missing.length > 0) return `缺 ${missing.join(" / ")}`;
  if (check.paper_pdf_ok && check.paper_docx_ok && check.three_corpus_checked) {
    return "交付通过（PDF·Word·三库）";
  }
  return stopReasonLabel(fallbackReason);
}
