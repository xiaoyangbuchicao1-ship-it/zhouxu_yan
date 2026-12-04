import { adminRequest, MODEL_TEST_TIMEOUT_MS, validateModelDirectory } from "./admin-http.ts";
import type {
  AdminConnectivityTestResult,
  AdminDomesticDefaultResult,
  AdminModelCreate,
  AdminModelGroup,
  AdminModelGroupInput,
  AdminModelInferResult,
  AdminModelProfile,
  AdminModelProvider,
  AdminModelUpdate,
  AdminProviderBalance,
  AdminProviderCreate,
  AdminProviderDiscoverResult,
  AdminProviderUpdate,
} from "./admin-model-types.ts";

export function createAdminModelsMethods(token: string) {
  return {
    modelDirectory: async (signal?: AbortSignal) =>
      validateModelDirectory(await adminRequest<unknown>("/admin/model-directory", token, {}, signal)),
    createProvider: (value: AdminProviderCreate) =>
      adminRequest<AdminModelProvider>("/admin/model-providers", token, { method: "POST", body: JSON.stringify(value) }),
    updateProvider: (id: string, value: AdminProviderUpdate) =>
      adminRequest<AdminModelProvider>(`/admin/model-providers/${encodeURIComponent(id)}`, token, { method: "PATCH", body: JSON.stringify(value) }),
    deleteProvider: (id: string) =>
      adminRequest<{ archived: boolean; provider_id: string }>(`/admin/model-providers/${encodeURIComponent(id)}`, token, { method: "DELETE" }),
    discoverProviderModels: (id: string) =>
      adminRequest<AdminProviderDiscoverResult>(`/admin/model-providers/${encodeURIComponent(id)}/discover`, token, { method: "POST" }),
    providerBalance: (id: string) =>
      adminRequest<AdminProviderBalance>(`/admin/model-providers/${encodeURIComponent(id)}/balance`, token),
    inferModel: (modelId: string, signal?: AbortSignal) =>
      adminRequest<AdminModelInferResult>(`/admin/models/infer?model_id=${encodeURIComponent(modelId)}`, token, {}, signal),
    testProvider: (id: string, modelId?: string) =>
      adminRequest<AdminConnectivityTestResult>(`/admin/model-providers/${encodeURIComponent(id)}/test`, token, {
        method: "POST",
        body: JSON.stringify(modelId ? { model_id: modelId } : {}),
      }),
    createModel: (value: AdminModelCreate) =>
      adminRequest<AdminModelProfile>("/admin/models", token, { method: "POST", body: JSON.stringify(value) }),
    updateModel: (id: string, value: AdminModelUpdate) =>
      adminRequest<AdminModelProfile>(`/admin/models/${encodeURIComponent(id)}`, token, { method: "PATCH", body: JSON.stringify(value) }),
    deleteModel: (id: string) =>
      adminRequest<{ archived: boolean; profile_id: string }>(`/admin/models/${encodeURIComponent(id)}`, token, { method: "DELETE" }),
    testModel: (id: string) =>
      adminRequest<AdminConnectivityTestResult>(`/admin/models/${encodeURIComponent(id)}/test`, token, { method: "POST" }, undefined, MODEL_TEST_TIMEOUT_MS),
    applyDomesticDefault: (dryRun = false) =>
      adminRequest<AdminDomesticDefaultResult>("/admin/models/apply-domestic-default", token, { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
    modelGroups: (signal?: AbortSignal) =>
      adminRequest<{ groups: AdminModelGroup[] }>("/admin/model-groups", token, {}, signal),
    createModelGroup: (value: AdminModelGroupInput) =>
      adminRequest<AdminModelGroup>("/admin/model-groups", token, { method: "POST", body: JSON.stringify(value) }),
    updateModelGroup: (id: string, value: Partial<AdminModelGroupInput>) =>
      adminRequest<AdminModelGroup>(`/admin/model-groups/${encodeURIComponent(id)}`, token, { method: "PATCH", body: JSON.stringify(value) }),
    deleteModelGroup: (id: string) =>
      adminRequest<{ deleted: boolean; group_id: string }>(`/admin/model-groups/${encodeURIComponent(id)}`, token, { method: "DELETE" }),
  };
}
