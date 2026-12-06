import { createAdminAccountsMethods } from "./admin-accounts-api.ts";
import { AdminApiError, adminErrorMessage } from "./admin-http.ts";
import { createAdminModelsMethods } from "./admin-models-api.ts";
import { createAdminObservabilityMethods } from "./admin-observability-api.ts";
import { createAdminOpsMethods } from "./admin-ops-api.ts";
import type { AdminDashboardData } from "./admin-types.ts";

export { AdminApiError, adminErrorMessage };
export * from "./admin-types.ts";
export * from "./admin-model-types.ts";
export * from "./admin-ops-types.ts";
export * from "./admin-tool-usage-types.ts";
export * from "./admin-observability-types.ts";

export function createAdminApi(token: string) {
  return {
    ...createAdminAccountsMethods(token),
    ...createAdminModelsMethods(token),
    ...createAdminOpsMethods(token),
    ...createAdminObservabilityMethods(token),
  };
}

export async function loadAdminDashboard(token: string, signal?: AbortSignal): Promise<AdminDashboardData> {
  const api = createAdminApi(token);
  const [overview, accounts, audit] = await Promise.all([api.overview(signal), api.accounts({}, signal), api.audit(signal)]);
  return { overview: overview.overview, accounts: accounts.accounts, audit: audit.events };
}
