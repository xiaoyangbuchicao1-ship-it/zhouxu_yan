import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import {
  createAdminApi,
  type AdminCapability,
  type AdminModelGroup,
  type AdminModelGroupInput,
  type AdminModelProfile,
} from "../api/admin-api.ts";

export type CapabilityChange = Partial<Pick<AdminCapability, "model_policy" | "allowed_models" | "group_id" | "skill_policy" | "can_upload_skill" | "material_quota_mb">> & {
  clear_material_quota?: boolean;
  clear_group?: boolean;
};

const CAPABILITIES_KEY = ["admin", "capabilities"] as const;
const MODEL_GROUPS_KEY = ["admin", "model-groups"] as const;

export const MODEL_POLICY_LABELS: Record<AdminCapability["model_policy"], string> = {
  default: "按角色与分组",
  allowlist: "仅限指定模型",
  disabled: "禁用全部模型",
};

export interface AccountPermissionBadge {
  label: string;
  toneClass: "" | "is-grouped" | "is-custom" | "is-off";
}

export function accountPermissionBadge(
  capability?: Pick<AdminCapability, "model_policy" | "group_name" | "allowed_models"> | null,
): AccountPermissionBadge {
  if (capability?.model_policy === "disabled") {
    return { label: "模型已禁用", toneClass: "is-off" };
  }
  if (capability?.model_policy === "allowlist") {
    return { label: `指定 ${capability.allowed_models?.length ?? 0} 个`, toneClass: "is-custom" };
  }
  if (capability?.group_name) {
    return { label: capability.group_name, toneClass: "is-grouped" };
  }
  return { label: "默认开放", toneClass: "" };
}

export interface EffectiveModelPreview {
  profile_id: string;
  label: string;
  source: string;
}

export interface AccountModelPreviewSummary {
  active: EffectiveModelPreview[];
  inactiveMatching: { profile_id: string; label: string }[];
}

function matchesPolicyScope(
  accountRole: string,
  capability: Pick<AdminCapability, "model_policy" | "allowed_models" | "group_allowed_models">,
  model: Pick<AdminModelProfile, "profile_id" | "access_scope">,
  activeSet: Set<string>,
  groupSet: Set<string>,
): boolean {
  if (model.access_scope === "admin_only") return accountRole === "admin";
  if (capability.model_policy === "allowlist") return activeSet.has(model.profile_id);
  if (model.access_scope === "allowlist") {
    return accountRole === "admin" || groupSet.has(model.profile_id) || activeSet.has(model.profile_id);
  }
  return true;
}

export function summarizeAccountModelPreview(
  accountRole: string,
  capability: Pick<AdminCapability, "model_policy" | "allowed_models" | "group_allowed_models"> | undefined,
  models: Array<Pick<AdminModelProfile, "profile_id" | "label" | "enabled" | "access_scope">>,
  overrideChecked?: string[] | null,
): AccountModelPreviewSummary {
  if (!capability || capability.model_policy === "disabled") {
    return { active: [], inactiveMatching: [] };
  }
  const activeSet = new Set(overrideChecked ?? capability.allowed_models);
  const groupSet = new Set(capability.group_allowed_models ?? []);
  const active: EffectiveModelPreview[] = [];
  const inactiveMatching: { profile_id: string; label: string }[] = [];

  for (const model of models) {
    if (!matchesPolicyScope(accountRole, capability, model, activeSet, groupSet)) continue;
    if (!model.enabled) {
      inactiveMatching.push({ profile_id: model.profile_id, label: model.label });
      continue;
    }
    const source = model.access_scope === "all"
      ? "默认开放"
      : capability.model_policy === "allowlist"
        ? "指定"
        : groupSet.has(model.profile_id)
          ? "分组授权"
          : accountRole === "admin"
            ? "管理员"
            : "特例";
    active.push({ profile_id: model.profile_id, label: model.label, source });
  }
  return { active, inactiveMatching };
}

export const SKILL_POLICY_LABELS: Record<AdminCapability["skill_policy"], string> = {
  default: "全部技能",
  builtin_only: "仅内置技能",
  disabled: "关闭",
};

export function useCapabilities(token: string) {
  const api = useMemo(() => createAdminApi(token), [token]);
  const client = useQueryClient();
  const [error, setError] = useState("");
  const query = useQuery({
    queryKey: CAPABILITIES_KEY,
    queryFn: ({ signal }) => api.capabilities(signal),
    retry: false,
  });
  const mutation = useMutation({
    mutationFn: ({ accountId, change }: { accountId: string; change: CapabilityChange }) => api.updateCapability(accountId, change),
    onMutate: () => setError(""),
    onSuccess: async updated => {
      client.setQueryData<{ accounts: AdminCapability[] }>(
        CAPABILITIES_KEY,
        current => current
          ? { accounts: current.accounts.map(item => item.account_id === updated.account_id ? updated : item) }
          : current,
      );
      await client.invalidateQueries({ queryKey: MODEL_GROUPS_KEY });
    },
    onError: cause => setError(cause instanceof Error ? cause.message : "权限没有改成功。"),
  });
  return {
    query,
    error,
    saving: mutation.isPending,
    update: (accountId: string, change: CapabilityChange) => mutation.mutateAsync({ accountId, change }).then(() => true, () => false),
  };
}

export function useModelGroups(token: string) {
  const api = useMemo(() => createAdminApi(token), [token]);
  const client = useQueryClient();
  const query = useQuery({
    queryKey: MODEL_GROUPS_KEY,
    queryFn: ({ signal }) => api.modelGroups(signal),
    retry: false,
  });

  async function syncAll() {
    await client.invalidateQueries({ queryKey: MODEL_GROUPS_KEY });
    await client.invalidateQueries({ queryKey: CAPABILITIES_KEY });
  }

  const createMutation = useMutation({
    mutationFn: (value: AdminModelGroupInput) => api.createModelGroup(value),
    onSuccess: syncAll,
  });
  const updateMutation = useMutation({
    mutationFn: ({ id, value }: { id: string; value: Partial<AdminModelGroupInput> }) => api.updateModelGroup(id, value),
    onSuccess: syncAll,
  });
  const deleteMutation = useMutation({
    mutationFn: (id: string) => api.deleteModelGroup(id),
    onSuccess: syncAll,
  });

  return {
    query,
    groups: (query.data?.groups ?? []) as AdminModelGroup[],
    busy: createMutation.isPending || updateMutation.isPending || deleteMutation.isPending,
    create: createMutation.mutateAsync,
    update: (id: string, value: Partial<AdminModelGroupInput>) => updateMutation.mutateAsync({ id, value }),
    remove: deleteMutation.mutateAsync,
  };
}
