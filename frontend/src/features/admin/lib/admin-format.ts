import type { AdminConversationSource } from "../api/admin-api";

export type StatusTone = "ok" | "warn" | "bad" | "muted";
export type StatusBucket = "succeeded" | "active" | "failed" | "no_runs";

export function formatBytes(bytes: number): string {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${bytes} B`;
}

/** 后端给的是秒级时间戳。 */
export function epochToIso(seconds: number | null | undefined): string | null {
  return typeof seconds === "number" ? new Date(seconds * 1000).toISOString() : null;
}

export function percent(part: number, whole: number): string {
  return whole > 0 ? `${Math.round((part / whole) * 100)}%` : "—";
}

export function formatMs(ms: number | null | undefined): string {
  if (ms == null) return "—";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} 秒` : `${ms} 毫秒`;
}

export function parseAdminDate(value: string): Date {
  const trimmed = value.trim();
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(trimmed);
  const normalized = hasZone ? trimmed : `${trimmed.replace(" ", "T")}Z`;
  return new Date(normalized);
}

export function formatAdminDate(value: string | null | undefined): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(parseAdminDate(value));
}

export function formatAdminDuration(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${(value / 1000).toFixed(1)} 秒`;
}

export function statusBucket(value: string | null | undefined): StatusBucket {
  if (!value) return "no_runs";
  if (value === "succeeded") return "succeeded";
  if (value === "failed" || value === "cancelled") return "failed";
  return "active";
}

export function statusToneClass(value: string | null | undefined): string {
  const bucket = statusBucket(value);
  if (bucket === "succeeded") return "is-verified";
  if (bucket === "failed") return "is-failed";
  if (bucket === "active") return "is-unverified";
  return "";
}

export function taskTone(value: string | null | undefined): StatusTone {
  const bucket = statusBucket(value);
  if (bucket === "succeeded") return "ok";
  if (bucket === "failed") return "bad";
  if (bucket === "active") return "warn";
  return "muted";
}

export function healthTone(value: string | null | undefined): StatusTone {
  if (value === "ready") return "ok";
  if (value === "degraded") return "warn";
  if (value === "not_configured") return "muted";
  return "bad";
}

export function healthLabel(value: string | null | undefined): string {
  if (value === "ready") return "正常";
  if (value === "degraded") return "部分可用";
  if (value === "not_configured") return "未启用";
  return "不可用";
}

export function statusLabel(value: string | null | undefined): string {
  const labels: Record<string, string> = {
    queued: "等待中", running: "处理中", pausing: "暂停中", paused: "已暂停",
    waiting_user: "等你确认", succeeded: "已完成", failed: "未完成", cancelled: "已取消",
  };
  return value ? labels[value] ?? value : "暂无任务";
}

export function modeLabel(value: string): string {
  return value === "work" ? "工作" : "聊天";
}

export function sourceKindLabel(kind: AdminConversationSource["kind"]): string {
  if (kind === "web") return "网络";
  if (kind === "law") return "法规";
  if (kind === "case") return "案例";
  if (kind === "paper") return "论文";
  return "资料";
}
