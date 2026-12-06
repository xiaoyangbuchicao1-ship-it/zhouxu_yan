import type { AuthSession } from "../../../shared/auth/auth-session.ts";
import type { AdminAccount, AdminAccountUpdate, AdminAuditEvent, AdminDashboardData } from "../api/admin-api.ts";

export interface AccountFilters {
  query: string;
  status: "all" | AdminAccount["status"];
  role: "all" | AdminAccount["role"];
}

const statusLabels: Record<string, string> = { active: "正常", disabled: "已停用" };
const roleLabels: Record<string, string> = { user: "普通用户", admin: "管理员" };

export function canEnterAdmin(session: AuthSession | null): boolean {
  return session?.account.role === "admin";
}

export function accountStatusLabel(status: "active" | "disabled"): string {
  return statusLabels[status];
}

export function accountRoleLabel(role: "user" | "admin"): string {
  return roleLabels[role];
}

export function auditActionLabel(action: string): string {
  const labels: Record<string, string> = {
    "account.status_changed": "调整账户状态",
    "account.role_changed": "调整账户角色",
    "account.deleted": "永久删除账户",
    "account.capability_changed": "调整权限",
    "conversation.log_viewed": "查看会话",
    "skill.removed": "永久删除技能",
    "auth.login": "登录",
    "auth.registered": "注册账户",
    "auth.password_changed": "修改密码",
    "model.provider_created": "添加服务商",
    "model.provider_updated": "修改服务商",
    "model.provider_archived": "归档服务商",
    "model.provider_tested": "测试服务商连接",
    "model.profile_created": "添加模型",
    "model.profile_updated": "修改模型",
    "model.profile_archived": "归档模型",
    "model.profile_tested": "测试模型",
    "model_group.created": "创建模型分组",
    "model_group.updated": "修改模型分组",
    "model_group.deleted": "删除模型分组",
    "model.domestic_defaults_applied": "批量应用默认配置",
    "task.deleted": "删除对话任务",
    "auth.login_failed": "登录失败",
    "material.viewed": "查看用户附件",
    "material.downloaded": "下载用户附件",
    "artifact.downloaded": "下载生成交付",
    "system.cleanup": "执行安全清理",
    "system.backup_created": "创建热备份",
    "system.backup_downloaded": "下载备份包",
    "system.ops_settings_updated": "更新系统设置",
    "system.email_tested": "测试发信配置",
    "auth.password_reset": "邮箱重置密码",
  };
  return labels[action] ?? "管理操作";
}

export function selectAccountPage(accounts: readonly AdminAccount[], filters: AccountFilters, requestedPage: number) {
  const query = filters.query.trim().toLocaleLowerCase();
  const matched = accounts.filter(account =>
    (filters.status === "all" || account.status === filters.status)
    && (filters.role === "all" || account.role === filters.role)
    && (!query || `${account.email} ${account.display_name}`.toLocaleLowerCase().includes(query)),
  );
  const pageSize = 20;
  const totalPages = Math.max(1, Math.ceil(matched.length / pageSize));
  const page = Math.min(Math.max(1, requestedPage), totalPages);
  const offset = (page - 1) * pageSize;
  return { items: matched.slice(offset, offset + pageSize), total: matched.length, totalPages, page, start: matched.length ? offset + 1 : 0, end: Math.min(offset + pageSize, matched.length) };
}

export function auditChangeText(event: Pick<AdminAuditEvent, "action" | "details">): string {
  if (event.action !== "account.status_changed" && event.action !== "account.role_changed") return "";
  const labels = event.action === "account.status_changed" ? statusLabels : roleLabels;
  return `${labels[String(event.details.from)]} → ${labels[String(event.details.to)]}`;
}

export function accountChangeText(update: AdminAccountUpdate): string {
  return [update.status ? (update.status === "active" ? "启用账户" : "停用账户") : "", update.role ? `角色改为${accountRoleLabel(update.role)}` : ""].filter(Boolean).join("，");
}

export function applyUpdatedAccount(data: AdminDashboardData, updated: AdminAccount): AdminDashboardData {
  const previous = data.accounts.find(account => account.id === updated.id)!;
  return {
    ...data,
    accounts: data.accounts.map(account => account.id === updated.id ? updated : account),
    overview: {
      ...data.overview,
      active_accounts: data.overview.active_accounts + Number(updated.status === "active") - Number(previous.status === "active"),
      disabled_accounts: data.overview.disabled_accounts + Number(updated.status === "disabled") - Number(previous.status === "disabled"),
      admin_accounts: data.overview.admin_accounts + Number(updated.role === "admin") - Number(previous.role === "admin"),
    },
  };
}
