import { useEffect, useState } from "react";
import { AlertCircle, ArrowLeft, ChevronRight, LoaderCircle, MessageSquare, Search, Trash2 } from "lucide-react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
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
import {
  createAdminApi,
  type AdminConversationAccount,
  type AdminConversationSummary,
  type ConversationMode,
  type ConversationStatusFilter,
} from "../api/admin-api";
import { useAdminOutlet } from "../AdminLayout";
import { conversationDetailPath } from "../lib/admin-navigation";
import { formatAdminDate, modeLabel, statusLabel, statusToneClass } from "../lib/admin-format";
import { InitialLoading, InlineError, LoadError, PageHeader, RefreshButton } from "../AdminShared";

const STATUS_OPTIONS: Array<{ value: ConversationStatusFilter; label: string }> = [
  { value: "all", label: "全部" },
  { value: "succeeded", label: "已完成" },
  { value: "active", label: "进行中/暂停" },
  { value: "failed", label: "未完成" },
  { value: "no_runs", label: "暂无任务" },
];

function parseModeFilter(raw: string | null): ConversationMode | "all" {
  return raw === "chat" || raw === "work" ? raw : "all";
}

function parseArchivedFilter(raw: string | null): "active" | "archived" | "all" {
  return raw === "archived" || raw === "all" ? raw : "active";
}

function parseStatusFilter(raw: string | null): ConversationStatusFilter {
  if (raw === "succeeded" || raw === "active" || raw === "failed" || raw === "no_runs") return raw;
  return "all";
}

export default function AdminAccountConversationsPage() {
  const { accountId = "" } = useParams();
  const navigate = useNavigate();
  const { token, ownAccountId } = useAdminOutlet();
  const [searchParams, setSearchParams] = useSearchParams();
  const query = searchParams.get("q") ?? "";
  const mode = parseModeFilter(searchParams.get("mode"));
  const archived = parseArchivedFilter(searchParams.get("archived"));
  const status = parseStatusFilter(searchParams.get("status"));
  const [extraPages, setExtraPages] = useState<AdminConversationSummary[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);
  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  function updateFilterParam(key: "q" | "mode" | "archived" | "status", value: string) {
    const next = new URLSearchParams(searchParams);
    const isDefault =
      (key === "q" && !value) ||
      (key === "mode" && value === "all") ||
      (key === "archived" && value === "active") ||
      (key === "status" && value === "all");
    if (isDefault) {
      next.delete(key);
    } else {
      next.set(key, value);
    }
    setSearchParams(next, { replace: true });
  }

  const conversationsQuery = useQuery({
    queryKey: ["admin", "account", accountId, "conversations", query, mode, archived, status],
    queryFn: () => createAdminApi(token).accountConversations(accountId, { query, mode, archived, status, limit: 20 }),
    retry: false,
    placeholderData: previous => previous,
  });

  const data = conversationsQuery.data;
  useEffect(() => {
    setExtraPages([]);
    setNextCursor(data?.next_cursor ?? null);
    setLoadMoreError(null);
  }, [accountId, query, mode, archived, status, data]);

  async function loadMore() {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    setLoadMoreError(null);
    try {
      const page = await createAdminApi(token).accountConversations(accountId, {
        query,
        mode,
        archived,
        status,
        cursor: nextCursor,
        limit: 20,
      });
      setExtraPages(prev => [...prev, ...page.conversations]);
      setNextCursor(page.next_cursor);
    } catch (cause) {
      setLoadMoreError(cause instanceof Error ? cause.message : "加载更多会话失败。");
    } finally {
      setLoadingMore(false);
    }
  }

  const allItems = [...(data?.conversations ?? []), ...extraPages].filter(
    (item, index, arr) => arr.findIndex(other => other.id === item.id) === index,
  );
  const statusCounts = data?.status_counts;
  const accountInfo: AdminConversationAccount | null | undefined = data?.account;
  const pageTitle = accountInfo ? accountInfo.display_name || accountInfo.email : "会话";
  const pageDescription = accountInfo?.display_name ? accountInfo.email : undefined;
  const canDeleteAccount = Boolean(accountId && accountInfo && accountId !== ownAccountId);

  async function confirmDeleteAccount() {
    if (!canDeleteAccount || deleting) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await createAdminApi(token).deleteAccount(accountId, { force: true });
      setConfirmDeleteOpen(false);
      navigate("/admin/accounts", { replace: true });
    } catch (cause) {
      setDeleteError(cause instanceof Error ? cause.message : "删除账户失败，请稍后重试。");
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="admin-route-page">
      <Link className="admin-back-link" to="/admin/accounts">
        <ArrowLeft size={15} />
        返回账户
      </Link>
      <PageHeader
        title={pageTitle}
        description={pageDescription}
        action={
          <div className="admin-cc-header-actions">
            <RefreshButton loading={conversationsQuery.isFetching} onClick={() => void conversationsQuery.refetch()} />
            {canDeleteAccount && (
              <button
                type="button"
                className="admin-row-action is-danger"
                onClick={() => { setDeleteError(null); setConfirmDeleteOpen(true); }}
              >
                <Trash2 size={14} aria-hidden="true" />
                删除账号
              </button>
            )}
          </div>
        }
      />
      {!data && conversationsQuery.isPending ? (
        <InitialLoading label="正在读取会话…" />
      ) : !data ? (
        <LoadError
          message={conversationsQuery.error instanceof Error ? conversationsQuery.error.message : "会话暂时不可用。"}
          onRetry={() => void conversationsQuery.refetch()}
        />
      ) : (
        <>
          {conversationsQuery.isError && (
            <InlineError
              message={conversationsQuery.error instanceof Error ? conversationsQuery.error.message : "刷新没有完成。"}
              onRetry={() => void conversationsQuery.refetch()}
            />
          )}
          <div className="admin-toolbar">
            <label className="admin-search">
              <Search size={15} aria-hidden="true" />
              <input
                type="search"
                aria-label="搜索会话"
                placeholder="搜索会话标题"
                value={query}
                onChange={event => updateFilterParam("q", event.target.value)}
              />
            </label>
            <div className="admin-chips" role="group" aria-label="按运行状态筛选">
              {STATUS_OPTIONS.map(option => {
                const count = statusCounts ? statusCounts[option.value] : undefined;
                const isSelected = status === option.value;
                return (
                  <button
                    key={option.value}
                    type="button"
                    aria-pressed={isSelected}
                    className={isSelected ? "is-active" : ""}
                    onClick={() => updateFilterParam("status", option.value)}
                  >
                    {option.label}
                    {count !== undefined ? <small>{count}</small> : null}
                  </button>
                );
              })}
            </div>
            <div className="admin-toolbar-filters">
              <select aria-label="会话模式" value={mode} onChange={e => updateFilterParam("mode", e.target.value)}>
                <option value="all">全部模式</option>
                <option value="chat">聊天</option>
                <option value="work">工作</option>
              </select>
              <select aria-label="归档状态" value={archived} onChange={e => updateFilterParam("archived", e.target.value)}>
                <option value="active">未归档</option>
                <option value="archived">已归档</option>
                <option value="all">全部会话</option>
              </select>
            </div>
          </div>
          {loadMoreError && <InlineError message={loadMoreError} onRetry={() => void loadMore()} />}
          {allItems.length === 0 ? (
            <p className="admin-empty">还没有匹配的会话。</p>
          ) : (
            <section className="admin-conversation-list" aria-label="会话列表">
              {allItems.map(item => {
                const displayTime = item.latest_run_at ?? item.created_at ?? item.updated_at;
                const tone = statusToneClass(item.latest_status);
                return (
                  <Link className="admin-conversation-card" key={item.id} to={conversationDetailPath(accountId, item.id)}>
                    <span className="admin-conversation-icon">
                      <MessageSquare size={17} />
                    </span>
                    <span className="admin-conversation-copy">
                      <strong>{item.title}</strong>
                      <small className="admin-conv-meta">
                        <span>{modeLabel(item.mode)}</span>
                        {item.archived ? <span>· 已归档</span> : null}
                        <span>· {item.run_count} 次运行</span>
                        <span className={`admin-cc-badge ${tone}`}>{statusLabel(item.latest_status)}</span>
                      </small>
                    </span>
                    <time dateTime={displayTime}>{formatAdminDate(displayTime)}</time>
                    <ChevronRight size={17} />
                  </Link>
                );
              })}
            </section>
          )}
          {nextCursor && (
            <div className="admin-load-more">
              <button type="button" className="admin-page-button" disabled={loadingMore} onClick={() => void loadMore()}>
                {loadingMore ? <LoaderCircle className="admin-spin" size={15} /> : null}
                {loadingMore ? "加载中…" : "加载更多会话"}
              </button>
            </div>
          )}
        </>
      )}

      <AlertDialog open={confirmDeleteOpen} onOpenChange={open => { if (!open && !deleting) setConfirmDeleteOpen(false); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>永久删除这个账户？</AlertDialogTitle>
            <AlertDialogDescription>
              将终止该账户未结束的任务，并永久删除 {accountInfo?.email} 及其全部会话、资料和文件，删除后无法恢复。
            </AlertDialogDescription>
          </AlertDialogHeader>
          {deleteError && <p className="admin-dialog-error" role="alert"><AlertCircle size={16} />{deleteError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" disabled={deleting} onClick={event => { event.preventDefault(); void confirmDeleteAccount(); }}>
              {deleting ? "删除中…" : "永久删除"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
