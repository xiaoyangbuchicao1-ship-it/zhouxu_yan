import { adminRequest, downloadBinary, fetchBinaryResponse } from "./admin-http.ts";
import type { AdminHealthItem } from "./admin-types.ts";
import type {
  AdminBackupItem,
  AdminCleanupResult,
  AdminDataResponse,
  AdminEmailTestResult,
  AdminOpsSettings,
  AdminOpsSettingsUpdate,
  AdminPassageListResponse,
  AdminSkillStatus,
  AdminSystemMetrics,
  AdminToolCall,
  AdminToolsResponse,
  AdminUploadedSkill,
} from "./admin-ops-types.ts";

export function createAdminOpsMethods(token: string) {
  return {
    systemMetrics: (signal?: AbortSignal) => adminRequest<AdminSystemMetrics>("/admin/system/metrics", token, {}, signal),
    skills: (signal?: AbortSignal) =>
      adminRequest<{ status: "ready" | "degraded" | "unavailable"; total: number; skills: AdminSkillStatus[]; uploaded: AdminUploadedSkill[] }>(
        "/admin/skills",
        token,
        {},
        signal,
      ),
    deleteUploadedSkill: (skillId: string) =>
      adminRequest<{ status: "removed" }>(`/admin/skills/${encodeURIComponent(skillId)}`, token, { method: "DELETE" }),
    tools: (signal?: AbortSignal) => adminRequest<AdminToolsResponse>("/admin/tools", token, {}, signal),
    toolCalls: (name: string, signal?: AbortSignal) =>
      adminRequest<{ calls: AdminToolCall[] }>(`/admin/tools/${encodeURIComponent(name)}/calls`, token, {}, signal),
    data: (signal?: AbortSignal) => adminRequest<AdminDataResponse>("/admin/data", token, {}, signal),
    runDataCleanup: () => adminRequest<AdminCleanupResult>("/admin/data/cleanup", token, { method: "POST" }),
    createDataBackup: () => adminRequest<AdminBackupItem>("/admin/data/backups", token, { method: "POST" }),
    downloadDataBackup: (filename: string) =>
      downloadBinary(`/admin/data/backups/${encodeURIComponent(filename)}/download`, token, filename),
    opsSettings: (signal?: AbortSignal) => adminRequest<AdminOpsSettings>("/admin/ops/settings", token, {}, signal),
    updateOpsSettings: (update: AdminOpsSettingsUpdate) =>
      adminRequest<AdminOpsSettings>("/admin/ops/settings", token, { method: "PATCH", body: JSON.stringify(update) }),
    testOpsEmail: (toEmail: string) =>
      adminRequest<AdminEmailTestResult>("/admin/ops/email-test", token, { method: "POST", body: JSON.stringify({ to_email: toEmail }) }),
    materialPassages: (materialId: string, cursor?: string | null, signal?: AbortSignal) => {
      const suffix = cursor ? `?cursor=${encodeURIComponent(cursor)}` : "";
      return adminRequest<AdminPassageListResponse>(`/admin/materials/${encodeURIComponent(materialId)}/passages${suffix}`, token, {}, signal);
    },
    materialBlob: async (materialId: string, signal?: AbortSignal) => {
      const { blob } = await fetchBinaryResponse(`/admin/materials/${encodeURIComponent(materialId)}/download?inline=1`, token, signal);
      return blob;
    },
    downloadMaterial: (materialId: string, filename: string) =>
      downloadBinary(`/admin/materials/${encodeURIComponent(materialId)}/download`, token, filename),
    resourcesHealth: (signal?: AbortSignal) =>
      adminRequest<{ status: "ready" | "degraded" | "unavailable"; sources: Record<string, AdminHealthItem> }>("/admin/resources/health", token, {}, signal),
    runtimeHealth: (signal?: AbortSignal) =>
      adminRequest<{ status: "ready" | "degraded" | "unavailable"; components: Record<string, AdminHealthItem> }>("/admin/runtime/health", token, {}, signal),
  };
}
