import { apiFetchJson } from "./client.ts";
import type { AuthAccount } from "../auth/auth-session.ts";

export type ThinkingModeValue = "none" | "low" | "medium" | "high" | "xhigh" | "max";

export interface UserPreferences {
  default_mode: "chat" | "work";
  default_thinking_mode: ThinkingModeValue;
  concise_process: boolean;
  compact_density: boolean;
  reduced_motion: boolean;
  completion_sound_enabled: boolean;
  memory_enabled: boolean;
  memory_text: string;
  updated_at?: string | null;
}

export interface UserPromptCommand {
  id: string;
  trigger: string;
  title: string;
  content: string;
  mode_hint?: "chat" | "work" | null;
  is_builtin: boolean;
  created_at: string;
  updated_at: string;
}

export interface AccountSummary {
  account: AuthAccount;
  capabilities: {
    model_policy: "default" | "allowlist" | "disabled";
    allowed_model_labels: string[];
    skill_policy: "default" | "builtin_only" | "disabled";
    can_upload_skill: boolean;
  };
  usage: {
    project_count: number;
    conversation_count: number;
    material_count: number;
    custom_skill_count: number;
  };
}

const DEFAULT_PREFERENCES: UserPreferences = {
  default_mode: "chat",
  default_thinking_mode: "none",
  concise_process: false,
  compact_density: false,
  reduced_motion: false,
  completion_sound_enabled: true,
  memory_enabled: false,
  memory_text: "",
  updated_at: null,
};

export function defaultUserPreferences(): UserPreferences {
  return { ...DEFAULT_PREFERENCES };
}

export function createAccountSettingsApi(token: string) {
  return {
    getPreferences: (signal?: AbortSignal) =>
      apiFetchJson<UserPreferences>("/account/preferences", { token, signal }),
    updatePreferences: (patch: Partial<UserPreferences>) =>
      apiFetchJson<UserPreferences>("/account/preferences", {
        token,
        method: "PATCH",
        body: JSON.stringify(patch),
      }),
    updateProfile: (displayName: string) =>
      apiFetchJson<AuthAccount>("/account/profile", {
        token,
        method: "PATCH",
        body: JSON.stringify({ display_name: displayName }),
      }),
    changePassword: (currentPassword: string, newPassword: string) =>
      apiFetchJson<{ status: string }>("/account/change-password", {
        token,
        method: "POST",
        body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
      }),
    listCommands: (signal?: AbortSignal) =>
      apiFetchJson<{ commands: UserPromptCommand[] }>("/account/commands", { token, signal }),
    createCommand: (input: {
      trigger: string;
      title: string;
      content: string;
      mode_hint?: "chat" | "work" | null;
    }) =>
      apiFetchJson<UserPromptCommand>("/account/commands", {
        token,
        method: "POST",
        body: JSON.stringify(input),
      }),
    updateCommand: (
      id: string,
      patch: Partial<{ trigger: string; title: string; content: string; mode_hint: "chat" | "work" | null }>,
    ) =>
      apiFetchJson<UserPromptCommand>(`/account/commands/${encodeURIComponent(id)}`, {
        token,
        method: "PATCH",
        body: JSON.stringify(patch),
      }),
    deleteCommand: (id: string) =>
      apiFetchJson<void>(`/account/commands/${encodeURIComponent(id)}`, {
        token,
        method: "DELETE",
      }),
    summary: (signal?: AbortSignal) =>
      apiFetchJson<AccountSummary>("/account/summary", { token, signal }),
  };
}
