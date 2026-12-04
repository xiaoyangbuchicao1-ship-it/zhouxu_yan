export function toolUsagePath(accountId: string, conversationId: string): string {
  return `/admin/accounts/${encodeURIComponent(accountId)}/conversations/${encodeURIComponent(conversationId)}/tool-usage`;
}

export function formatToolMs(ms: number | null): string {
  if (ms === null || ms === undefined) return "未记录";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`;
}

export function formatErrorCodes(codes: Record<string, number>): string {
  const entries = Object.entries(codes);
  return entries.length ? entries.map(([code, n]) => `${code} ×${n}`).join("、") : "-";
}
