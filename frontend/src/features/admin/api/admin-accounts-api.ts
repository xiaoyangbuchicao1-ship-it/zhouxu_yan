import { validateToolUsage } from "./admin-tool-usage-types.ts";
import { toolUsagePath } from "../lib/tool-usage-format.ts";
import {
  AdminApiError,
  adminRequest,
  buildConversationQuery,
  downloadBinary,
  rejectPrivateFields,
  validateConversationDetail,
  validateConversationList,
} from "./admin-http.ts";
import type {
  AccountRole,
  AdminAccount,
  AdminAccountPage,
  AdminAccountUpdate,
  AdminAuditFilters,
  AdminAuditPage,
  AdminAuditSummary,
  AdminConversationDetailFilters,
  AdminConversationFilters,
  AdminOverview,
  AdminSourceDocument,
} from "./admin-types.ts";
import type { AdminCapability } from "./admin-model-types.ts";

export function createAdminAccountsMethods(token: string) {
  return {
    overview: (signal?: AbortSignal) => adminRequest<{ overview: AdminOverview }>("/admin/overview", token, {}, signal),
    deleteTask: (runId: string) =>
      adminRequest<{
        deleted: boolean; run_id: string; conversation_id: string;
        account_id: string; account_email: string; previous_status: string;
      }>(`/admin/tasks/${encodeURIComponent(runId)}`, token, { method: "DELETE" }),
    accounts: (
      filters: { query?: string; status?: "active" | "disabled" | "all"; role?: AccountRole | "all"; page?: number; pageSize?: number } = {},
      signal?: AbortSignal,
    ) => {
      const query = new URLSearchParams();
      if (filters.query?.trim()) query.set("q", filters.query.trim());
      if (filters.status && filters.status !== "all") query.set("status", filters.status);
      if (filters.role && filters.role !== "all") query.set("role", filters.role);
      if (filters.page) query.set("page", String(filters.page));
      if (filters.pageSize) query.set("page_size", String(filters.pageSize));
      const suffix = query.toString() ? `?${query.toString()}` : "";
      return adminRequest<AdminAccountPage>(`/admin/accounts${suffix}`, token, {}, signal);
    },
    audit: async (filtersOrSignal?: AdminAuditFilters | AbortSignal, signalArg?: AbortSignal): Promise<AdminAuditPage> => {
      const isSignal = (v: unknown): v is AbortSignal => Boolean(v && typeof AbortSignal !== "undefined" && v instanceof AbortSignal);
      const filters: AdminAuditFilters = isSignal(filtersOrSignal) ? {} : (filtersOrSignal ?? {});
      const signal = isSignal(filtersOrSignal) ? filtersOrSignal : signalArg;
      const query = new URLSearchParams();
      if (filters.category && filters.category !== "all") query.set("category", filters.category);
      if (filters.outcome && filters.outcome !== "all") query.set("outcome", filters.outcome);
      if (filters.query?.trim()) query.set("q", filters.query.trim());
      if (filters.cursor) query.set("cursor", filters.cursor);
      query.set("limit", String(filters.limit ?? 80));
      const result = await adminRequest<AdminAuditPage>(`/admin/audit?${query.toString()}`, token, {}, signal);
      for (const event of result.events) {
        const values = event.action === "account.status_changed"
          ? ["active", "disabled"]
          : event.action === "account.role_changed"
            ? ["user", "admin"]
            : null;
        if (values && (!values.includes(String(event.details.from)) || !values.includes(String(event.details.to)))) {
          throw new AdminApiError("invalid_response");
        }
      }
      return result;
    },
    updateAccount: (id: string, update: AdminAccountUpdate) =>
      adminRequest<AdminAccount>(`/admin/accounts/${encodeURIComponent(id)}`, token, { method: "PATCH", body: JSON.stringify(update) }),
    setAccountAlias: (id: string, input: { alias: string; note?: string }) =>
      adminRequest<AdminAccount>(`/admin/accounts/${encodeURIComponent(id)}/alias`, token, {
        method: "PUT",
        body: JSON.stringify({ alias: input.alias, note: input.note ?? "" }),
      }),
    deleteAccount: (id: string, options?: { force?: boolean }) => {
      const suffix = options?.force ? "?force=true" : "";
      return adminRequest<{
        deleted: boolean; account_id: string; email: string;
        conversations_deleted: number; materials_deleted: number; skills_deleted: number;
        active_runs_terminated?: number;
      }>(`/admin/accounts/${encodeURIComponent(id)}${suffix}`, token, { method: "DELETE" });
    },
    accountConversations: async (accountId: string, filters: AdminConversationFilters = {}) =>
      validateConversationList(
        await adminRequest<unknown>(`/admin/accounts/${encodeURIComponent(accountId)}/conversations${buildConversationQuery(filters)}`, token),
      ),
    conversationDetail: async (accountId: string, conversationId: string, filters: AdminConversationDetailFilters = {}) =>
      validateConversationDetail(
        await adminRequest<unknown>(
          `/admin/accounts/${encodeURIComponent(accountId)}/conversations/${encodeURIComponent(conversationId)}${buildConversationQuery(filters)}`,
          token,
        ),
      ),
    conversationToolUsage: async (accountId: string, conversationId: string, signal?: AbortSignal) =>
      validateToolUsage(await adminRequest<unknown>(toolUsagePath(accountId, conversationId), token, {}, signal)),
    sourceDocument: async (sourceId: string, signal?: AbortSignal) => {
      const value = await adminRequest<AdminSourceDocument>(`/admin/sources/${encodeURIComponent(sourceId)}`, token, {}, signal);
      rejectPrivateFields(value);
      return value;
    },
    downloadRunArtifact: (accountId: string, conversationId: string, runId: string, artifactId: string, filename: string) =>
      downloadBinary(
        `/admin/accounts/${encodeURIComponent(accountId)}/conversations/${encodeURIComponent(conversationId)}/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifactId)}`,
        token,
        filename,
      ),
    capabilities: (signal?: AbortSignal) => adminRequest<{ accounts: AdminCapability[] }>("/admin/capabilities", token, {}, signal),
    updateCapability: (
      accountId: string,
      update: Partial<Pick<AdminCapability, "model_policy" | "allowed_models" | "group_id" | "skill_policy" | "can_upload_skill" | "material_quota_mb">> & {
        clear_material_quota?: boolean;
        clear_group?: boolean;
      },
    ) => adminRequest<AdminCapability>(`/admin/capabilities/${encodeURIComponent(accountId)}`, token, { method: "PATCH", body: JSON.stringify(update) }),
    auditSummary: (signal?: AbortSignal) => adminRequest<AdminAuditSummary>("/admin/audit/summary", token, {}, signal),
  };
}
