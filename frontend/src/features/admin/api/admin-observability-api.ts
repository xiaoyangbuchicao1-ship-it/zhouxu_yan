import { adminRequest } from "./admin-http.ts";
import type {
  AdminMacroObservabilityResponse,
  AdminObservabilityRunsResponse,
  AdminRunTraceResponse,
  ObservabilityFilters,
} from "./admin-observability-types.ts";

function buildQuery(filters: ObservabilityFilters): string {
  const params = new URLSearchParams();
  if (filters.days) params.set("days", String(filters.days));
  if (filters.model_profile_id) params.set("model_profile_id", filters.model_profile_id);
  if (filters.protocol) params.set("protocol", filters.protocol);
  if (filters.account_id) params.set("account_id", filters.account_id);
  if (filters.mode) params.set("mode", filters.mode);
  if (filters.status) params.set("status", filters.status);
  if (filters.limit) params.set("limit", String(filters.limit));
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

export function createAdminObservabilityMethods(token: string) {
  return {
    observabilityMacro: (filters: ObservabilityFilters = {}, signal?: AbortSignal) =>
      adminRequest<AdminMacroObservabilityResponse>(
        `/admin/observability/macro${buildQuery(filters)}`,
        token,
        {},
        signal,
      ),
    observabilityRuns: (filters: ObservabilityFilters = {}, signal?: AbortSignal) =>
      adminRequest<AdminObservabilityRunsResponse>(
        `/admin/observability/runs${buildQuery(filters)}`,
        token,
        {},
        signal,
      ),
    observabilityRunTrace: (runId: string, signal?: AbortSignal) =>
      adminRequest<AdminRunTraceResponse>(
        `/admin/observability/runs/${encodeURIComponent(runId)}/trace`,
        token,
        {},
        signal,
      ),
  };
}
