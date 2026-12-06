import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AlertCircle, Check, ChevronLeft, ChevronRight, Layers, Plus, Search, Users } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { createAdminApi, type AdminAccount, type AdminAccountUpdate, type AdminCapability, type AdminModelGroup, type AdminModelProfile } from "../api/admin-api";
import { accountPermissionBadge, useCapabilities, useModelGroups } from "../lib/admin-capabilities";
import { accountConversationPath } from "../lib/admin-navigation";
import { accountRoleLabel, accountStatusLabel } from "../lib/admin-ui";
import { useAdminOutlet } from "../AdminLayout";
import { formatAdminDate } from "../lib/admin-format";
import { InitialLoading, LoadError, PageHeader, RefreshButton, StatusPill } from "../AdminShared";
import { AccountDetailDrawer } from "./AccountDetailDrawer";
import { ModelGroupDialog, ModelGroupsPanel } from "./ModelGroupsSection";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../../shared/ui/select";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../../shared/ui/alert-dialog";
import { Sheet, SheetContent } from "../../../shared/ui/sheet";

interface PendingChange {
  account: AdminAccount;
  update: AdminAccountUpdate;
}

function confirmTitle(update: AdminAccountUpdate): string {
  if (update.status === "disabled") return "停用这个账户？";
  if (update.status === "active") return "启用这个账户？";
  return update.role === "admin" ? "设为管理员？" : "改为普通用户？";
}

export default function AdminAccountsPage() {
  const { token, ownAccountId } = useAdminOutlet();
  const api = useMemo(() => createAdminApi(token), [token]);
  const [view, setView] = useState<"accounts" | "groups">("accounts");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<"all" | "active" | "disabled">("all");
  const [role, setRole] = useState<"all" | "user" | "admin">("all");
  const [page, setPage] = useState(1);
  const [managed, setManaged] = useState<AdminAccount | null>(null);
  const [pending, setPending] = useState<PendingChange | null>(null);
  const [deleting, setDeleting] = useState<AdminAccount | null>(null);
  const [groupModal, setGroupModal] = useState<{ mode: "create" | "edit"; group?: AdminModelGroup } | null>(null);
  const [deletingGroup, setDeletingGroup] = useState<AdminModelGroup | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [mutating, setMutating] = useState(false);

  const accountsQuery = useQuery({
    queryKey: ["admin", "accounts", query, status, role, page],
    queryFn: ({ signal }) => api.accounts({ query: query.trim() || undefined, status, role, page, pageSize: 20 }, signal),
    retry: false,
  });
  const capabilities = useCapabilities(token);
  const modelGroups = useModelGroups(token);
  const modelDirQuery = useQuery({
    queryKey: ["admin", "model-directory"],
    queryFn: ({ signal }) => api.modelDirectory(signal),
    retry: false,
  });

  const data = accountsQuery.data;
  const allModels = useMemo(() => modelDirQuery.data?.models ?? [], [modelDirQuery.data]);
  const capabilityMap = useMemo(() => {
    const map = new Map<string, AdminCapability>();
    for (const item of capabilities.query.data?.accounts ?? []) {
      map.set(item.account_id, item);
    }
    return map;
  }, [capabilities.query.data]);

  const modelLabelMap = useMemo(() => {
    const map = new Map<string, AdminModelProfile>();
    for (const item of allModels) map.set(item.profile_id, item);
    return map;
  }, [allModels]);

  async function confirmUpdate() {
    if (!pending || mutating) return;
    setMutating(true);
    setMutationError(null);
    setSuccess(null);
    try {
      const updated = await createAdminApi(token).updateAccount(pending.account.id, pending.update);
      setPending(null);
      setManaged(updated);
      setSuccess(`已更新 ${updated.email}`);
      void accountsQuery.refetch();
    } catch (cause) {
      setMutationError(cause instanceof Error ? cause.message : "没有保存成功，请稍后重试。");
    } finally {
      setMutating(false);
    }
  }

  async function confirmDelete() {
    if (!deleting || mutating) return;
    setMutating(true);
    setMutationError(null);
    setSuccess(null);
    try {
      const removed = await createAdminApi(token).deleteAccount(deleting.id, { force: true });
      setDeleting(null);
      setManaged((current) => (current?.id === removed.account_id ? null : current));
      setSuccess(`已永久删除 ${removed.email}`);
      void accountsQuery.refetch();
    } catch (cause) {
      setMutationError(cause instanceof Error ? cause.message : "删除账户失败，请稍后重试。");
    } finally {
      setMutating(false);
    }
  }

  async function confirmDeleteGroup() {
    if (!deletingGroup || mutating) return;
    setMutating(true);
    setMutationError(null);
    setSuccess(null);
    try {
      await modelGroups.remove(deletingGroup.id);
      setSuccess(`已删除分组「${deletingGroup.name}」`);
      setDeletingGroup(null);
    } catch (cause) {
      setMutationError(cause instanceof Error ? cause.message : "删除分组失败。");
    } finally {
      setMutating(false);
    }
  }

  return (
    <div className="admin-route-page">
      <PageHeader
        title="账户"
        action={
          <div className="admin-cc-header-actions">
            <RefreshButton
              loading={view === "accounts" ? accountsQuery.isFetching : modelGroups.query.isFetching}
              onClick={() => void (view === "accounts" ? accountsQuery.refetch() : modelGroups.query.refetch())}
            />
            {view === "groups" && (
              <button type="button" className="admin-primary-button" onClick={() => { setSuccess(null); setMutationError(null); setGroupModal({ mode: "create" }); }}>
                <Plus size={15} />
                新建分组
              </button>
            )}
          </div>
        }
      />

      <div className="admin-view-tabs" role="tablist" aria-label="账户与分组视图">
        <button type="button" role="tab" aria-selected={view === "accounts"} className={view === "accounts" ? "is-active" : ""} onClick={() => setView("accounts")}>
          <Users size={14} aria-hidden="true" />
          账户列表
        </button>
        <button type="button" role="tab" aria-selected={view === "groups"} className={view === "groups" ? "is-active" : ""} onClick={() => setView("groups")}>
          <Layers size={14} aria-hidden="true" />
          权限分组
          <small>{modelGroups.groups.length}</small>
        </button>
      </div>

      {success && <p className="admin-success" role="status"><Check size={16} /><span>{success}</span></p>}

      {view === "groups" ? (
        <ModelGroupsPanel
          loading={modelGroups.query.isPending}
          error={modelGroups.query.isError ? (modelGroups.query.error instanceof Error ? modelGroups.query.error.message : "分组列表没有加载出来。") : null}
          groups={modelGroups.groups}
          modelLabelMap={modelLabelMap}
          onRetry={() => void modelGroups.query.refetch()}
          onCreate={() => setGroupModal({ mode: "create" })}
          onEdit={(group) => setGroupModal({ mode: "edit", group })}
          onDelete={(group) => { setMutationError(null); setDeletingGroup(group); }}
        />
      ) : null}

      {view === "accounts" && (
        <div className="admin-toolbar">
          <label className="admin-search">
            <Search size={16} aria-hidden="true" />
            <input aria-label="搜索邮箱、昵称或备注" placeholder="搜索邮箱、昵称或备注…" value={query} onChange={(e) => { setQuery(e.target.value); setPage(1); }} />
          </label>
          <div className="admin-toolbar-filters">
            <Select value={status} onValueChange={(v) => { setStatus(v as typeof status); setPage(1); }}>
              <SelectTrigger className="admin-filter-trigger" aria-label="按状态筛选"><SelectValue /></SelectTrigger>
              <SelectContent className="admin-select-menu">
                <SelectItem value="all">全部状态</SelectItem>
                <SelectItem value="active">正常</SelectItem>
                <SelectItem value="disabled">已停用</SelectItem>
              </SelectContent>
            </Select>
            <Select value={role} onValueChange={(v) => { setRole(v as typeof role); setPage(1); }}>
              <SelectTrigger className="admin-filter-trigger" aria-label="按角色筛选"><SelectValue /></SelectTrigger>
              <SelectContent className="admin-select-menu">
                <SelectItem value="all">全部角色</SelectItem>
                <SelectItem value="user">普通用户</SelectItem>
                <SelectItem value="admin">管理员</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
      )}

      {view === "accounts" && (accountsQuery.isPending ? <InitialLoading label="正在读取账户…" />
        : accountsQuery.isError || !data ? <LoadError message={accountsQuery.error instanceof Error ? accountsQuery.error.message : "账户列表没有加载出来。"} onRetry={() => void accountsQuery.refetch()} />
          : <>
            {data.accounts.length === 0 ? <div className="admin-empty">没有符合条件的账户。</div> : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>用户 / 备注</th><th>角色</th><th>权限组</th><th>状态</th><th>注册 IP</th><th>创建于</th>
                      <th className="is-num">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.accounts.map((account) => {
                      const cap = capabilityMap.get(account.id);
                      const primaryName = account.alias || account.display_name || account.email;
                      const secondaryParts: string[] = [];
                      if (account.alias && account.display_name) secondaryParts.push(`原称呼：${account.display_name}`);
                      if (primaryName !== account.email) secondaryParts.push(account.email);
                      if (account.alias_note) secondaryParts.push(account.alias_note);
                      return (
                        <tr key={account.id}>
                          <td>
                            <div className="admin-cell-primary">
                              {primaryName}
                              {account.alias && <span className="admin-alias-tag">备注</span>}
                            </div>
                            <div className="admin-cell-muted">{secondaryParts.join(" · ") || account.email}</div>
                          </td>
                          <td><StatusPill tone={account.role === "admin" ? "warn" : "muted"}>{accountRoleLabel(account.role)}</StatusPill></td>
                          <td>
                            {(() => {
                              const badge = accountPermissionBadge(cap);
                              return <span className={`admin-group-badge ${badge.toneClass}`.trim()}>{badge.label}</span>;
                            })()}
                          </td>
                          <td><StatusPill tone={account.status === "active" ? "ok" : "muted"}>{accountStatusLabel(account.status)}</StatusPill></td>
                          <td className="admin-cell-muted admin-cell-nowrap">{account.register_ip || "—"}</td>
                          <td className="admin-cell-muted admin-cell-nowrap"><time dateTime={account.created_at}>{formatAdminDate(account.created_at)}</time></td>
                          <td className="is-num">
                            <div className="admin-row-actions">
                              <Link className="admin-row-action" to={accountConversationPath(account.id)}>会话</Link>
                              <button type="button" className="admin-row-action" onClick={() => setManaged(account)}>管理</button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
            <nav className="admin-pagination" aria-label="账户分页">
              <span>第 {data.page} / {data.total_pages} 页 · 共 {data.total} 个</span>
              <div>
                <button className="admin-page-button" type="button" disabled={data.page <= 1} onClick={() => setPage((c) => c - 1)}><ChevronLeft size={16} />上一页</button>
                <button className="admin-page-button" type="button" disabled={data.page >= data.total_pages} onClick={() => setPage((c) => c + 1)}>下一页<ChevronRight size={16} /></button>
              </div>
            </nav>
          </>)}

      <Sheet open={Boolean(managed)} onOpenChange={(open) => { if (!open && !pending && !deleting) setManaged(null); }}>
        <SheetContent side="right" className="admin-dialog admin-drawer">
          {managed && (
            <AccountDetailDrawer
              key={managed.id}
              account={managed}
              isSelf={managed.id === ownAccountId}
              token={token}
              busy={mutating}
              onAliasUpdated={(updated) => {
                setManaged(updated);
                setSuccess(updated.alias ? `已更新备注「${updated.alias}」` : `已清除 ${updated.email} 的备注`);
                void accountsQuery.refetch();
              }}
              onRequest={(update) => { setMutationError(null); setPending({ account: managed, update }); }}
              onRequestDelete={() => { setMutationError(null); setDeleting(managed); }}
            />
          )}
        </SheetContent>
      </Sheet>

      <AlertDialog open={Boolean(pending)} onOpenChange={(open) => { if (!open && !mutating) setPending(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>{pending ? confirmTitle(pending.update) : "确认调整？"}</AlertDialogTitle>
            <AlertDialogDescription>{pending?.account.email}</AlertDialogDescription>
          </AlertDialogHeader>
          {mutationError && <p className="admin-dialog-error" role="alert"><AlertCircle size={16} />{mutationError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mutating}>取消</AlertDialogCancel>
            <AlertDialogAction disabled={mutating} onClick={(e) => { e.preventDefault(); void confirmUpdate(); }}>{mutating ? "处理中…" : "确认"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={Boolean(deleting)} onOpenChange={(open) => { if (!open && !mutating) setDeleting(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>永久删除这个账户？</AlertDialogTitle>
            <AlertDialogDescription>将终止该账户未结束的任务，并永久删除 {deleting?.email} 及其全部会话、任务记录、上传资料、生成文件和上传技能，删除后无法恢复。</AlertDialogDescription>
          </AlertDialogHeader>
          {mutationError && <p className="admin-dialog-error" role="alert"><AlertCircle size={16} />{mutationError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mutating}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" disabled={mutating} onClick={(e) => { e.preventDefault(); void confirmDelete(); }}>{mutating ? "删除中…" : "永久删除"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={Boolean(deletingGroup)} onOpenChange={(open) => { if (!open && !mutating) setDeletingGroup(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>删除权限分组「{deletingGroup?.name}」？</AlertDialogTitle>
            <AlertDialogDescription>将把组内 {deletingGroup?.member_count ?? 0} 位成员移出该分组，恢复为仅使用全员默认开放模型。</AlertDialogDescription>
          </AlertDialogHeader>
          {mutationError && <p className="admin-dialog-error" role="alert"><AlertCircle size={16} />{mutationError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mutating}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" disabled={mutating} onClick={(e) => { e.preventDefault(); void confirmDeleteGroup(); }}>{mutating ? "删除中…" : "确认删除"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {groupModal && (
        <ModelGroupDialog
          mode={groupModal.mode}
          group={groupModal.group}
          models={allModels}
          busy={modelGroups.busy}
          onClose={() => setGroupModal(null)}
          onSubmit={async (value) => {
            if (groupModal.mode === "create") {
              const created = await modelGroups.create(value);
              setSuccess(`已创建分组「${created.name}」`);
            } else if (groupModal.group) {
              const updated = await modelGroups.update(groupModal.group.id, value);
              setSuccess(`已更新分组「${updated.name}」`);
            }
            setGroupModal(null);
          }}
        />
      )}
    </div>
  );
}
