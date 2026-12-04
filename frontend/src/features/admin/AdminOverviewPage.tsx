import { useQueries } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Trash2 } from "lucide-react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../shared/ui/alert-dialog";
import { createAdminApi, type AdminHealthItem, type AdminTask } from "./api/admin-api";
import { conversationDetailPath } from "./lib/admin-navigation";
import { formatAdminDate, healthLabel, healthTone, statusLabel, taskTone } from "./lib/admin-format";
import { InitialLoading, InlineError, LoadError, PageHeader, RefreshButton, StatusPill } from "./AdminShared";
import { useAdminOutlet } from "./AdminLayout";

const SOURCE_LABELS: Record<string, string> = { laws: "法规", cases: "案例", papers: "论文" };
const COMPONENT_LABELS: Record<string, string> = {
  database: "稳账与热流双库",
  runtime: "任务调度引擎",
  events: "事件投影流",
  model_directory: "模型目录",
};

function Kpi({ label, to, children }: { label: string; to?: string; children: ReactNode }) {
  const body = (
    <>
      <span className="admin-kpi-label">
        {label}
        {to && <ArrowRight size={14} aria-hidden="true" />}
      </span>
      {children}
    </>
  );
  return to ? <Link className="admin-kpi" to={to}>{body}</Link> : <div className="admin-kpi">{body}</div>;
}

function HealthRows({ items, labels }: { items: Record<string, AdminHealthItem>; labels: Record<string, string> }) {
  return (
    <ul className="admin-list">
      {Object.entries(items).map(([key, item]) => (
        <li key={key} className="admin-list-row">
          <div>
            <strong>{labels[key] ?? key}</strong>
            {item.count != null && <span>{item.count.toLocaleString("zh-CN")} 条</span>}
            {item.status !== "ready" && item.reason && <span>{item.reason}</span>}
          </div>
          <StatusPill tone={healthTone(item.status)}>{healthLabel(item.status)}</StatusPill>
        </li>
      ))}
    </ul>
  );
}

function TaskRows({
  tasks,
  ownAccountId,
  onDeleteTask,
  onDeleteAccount,
}: {
  tasks: AdminTask[];
  ownAccountId: string;
  onDeleteTask: (task: AdminTask) => void;
  onDeleteAccount: (task: AdminTask) => void;
}) {
  return (
    <ul className="admin-list">
      {tasks.map((task) => (
        <li key={task.run_id} className="admin-task-row">
          <Link className="admin-task-link" to={conversationDetailPath(task.account_id, task.conversation_id)}>
            <strong>{task.question || "（没有标题）"}</strong>
            <span>
              {task.account_email}
              {task.model ? ` · ${task.model}` : ""}
              {task.error_code ? ` · ${task.error_code}` : ""}
              {` · ${formatAdminDate(task.created_at)}`}
            </span>
          </Link>
          <StatusPill tone={taskTone(task.status)}>{statusLabel(task.status)}</StatusPill>
          <div className="admin-row-actions">
            <button type="button" className="admin-row-action" onClick={() => onDeleteTask(task)}>
              <Trash2 size={14} /> 清除
            </button>
            {task.account_id !== ownAccountId && (
              <button type="button" className="admin-row-action is-danger" onClick={() => onDeleteAccount(task)}>
                删账号
              </button>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

export default function AdminOverviewPage() {
  const { token, ownAccountId } = useAdminOutlet();
  const api = createAdminApi(token);
  const [taskToDelete, setTaskToDelete] = useState<AdminTask | null>(null);
  const [accountToForceDelete, setAccountToForceDelete] = useState<AdminTask | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [overviewQuery, runtimeQuery, resourcesQuery] = useQueries({
    queries: [
      { queryKey: ["admin", "overview"], queryFn: ({ signal }) => api.overview(signal), retry: false },
      { queryKey: ["admin", "runtime", "health"], queryFn: ({ signal }) => api.runtimeHealth(signal), retry: false },
      { queryKey: ["admin", "resources", "health"], queryFn: ({ signal }) => api.resourcesHealth(signal), retry: false },
    ],
  });

  const ov = overviewQuery.data?.overview;
  const fetching = overviewQuery.isFetching || runtimeQuery.isFetching || resourcesQuery.isFetching;

  function refetchAll() {
    void overviewQuery.refetch();
    void runtimeQuery.refetch();
    void resourcesQuery.refetch();
  }

  async function confirmDeleteTask() {
    if (!taskToDelete || busy) return;
    setBusy(true);
    setActionError(null);
    try {
      await api.deleteTask(taskToDelete.run_id);
      setActionNotice(`已清理任务 ${taskToDelete.run_id}`);
      setTaskToDelete(null);
      await overviewQuery.refetch();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "清理任务失败。");
    } finally {
      setBusy(false);
    }
  }

  async function confirmForceDeleteAccount() {
    if (!accountToForceDelete || busy) return;
    setBusy(true);
    setActionError(null);
    try {
      await api.deleteAccount(accountToForceDelete.account_id, { force: true });
      setActionNotice(`已强制清理账户 ${accountToForceDelete.account_email}`);
      setAccountToForceDelete(null);
      await overviewQuery.refetch();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "强制删除账户失败。");
    } finally {
      setBusy(false);
    }
  }

  if (overviewQuery.isPending) return <InitialLoading label="正在加载运行总览…" />;
  if (overviewQuery.isError && !ov) {
    return (
      <div className="admin-route-page">
        <PageHeader title="运行总览" action={<RefreshButton loading={fetching} onClick={refetchAll} />} />
        <LoadError
          message={overviewQuery.error instanceof Error ? overviewQuery.error.message : "总览指标载入失败。"}
          onRetry={refetchAll}
        />
      </div>
    );
  }

  return (
    <div className="admin-route-page">
      <PageHeader title="运行总览" action={<RefreshButton loading={fetching} onClick={refetchAll} />} />

      {actionError && <p className="admin-form-error" role="alert">{actionError}</p>}
      {actionNotice && <p className="admin-success" role="status">{actionNotice}</p>}
      {overviewQuery.isError && (
        <InlineError message={overviewQuery.error instanceof Error ? overviewQuery.error.message : "刷新失败，当前展示为缓存数据。"} onRetry={() => void overviewQuery.refetch()} />
      )}

      <div className="admin-kpi-grid">
        <Kpi label="24h 任务总量">
          <strong>{ov ? ov.tasks_24h : "—"}</strong>
          <small>当前运行 {ov ? ov.active_tasks : "—"}</small>
        </Kpi>
        <Kpi label="24h 失败与异常">
          <strong>{ov ? ov.failed_24h : "—"}</strong>
          <small>卡住任务 {ov ? ov.stuck_tasks.length : "—"}</small>
        </Kpi>
        <Kpi label="活跃账号" to="/admin/accounts">
          <strong>{ov ? `${ov.active_accounts} / ${ov.total_accounts}` : "—"}</strong>
          <small>管理员 {ov ? ov.admin_accounts : "—"} 位</small>
        </Kpi>
        <Kpi label="近 24h 审计事件" to="/admin/audit">
          <strong>{ov ? ov.audit_events : "—"}</strong>
          <small>查看操作记录</small>
        </Kpi>
      </div>

      <div className="admin-overview-grid">
        <section className="admin-panel">
          <header className="admin-panel-head">
            <h2>卡住 / 长时阻塞任务</h2>
            <Link to="/admin/accounts">按用户排查</Link>
          </header>
          {!ov?.stuck_tasks.length ? (
            <p className="admin-empty">当前没有卡住的任务。</p>
          ) : (
            <TaskRows
              tasks={ov.stuck_tasks}
              ownAccountId={ownAccountId}
              onDeleteTask={setTaskToDelete}
              onDeleteAccount={setAccountToForceDelete}
            />
          )}
        </section>

        <section className="admin-panel">
          <header className="admin-panel-head">
            <h2>最近失败任务</h2>
            <Link to="/admin/tools">工具故障统计</Link>
          </header>
          {!ov?.recent_failed.length ? (
            <p className="admin-empty">最近没有失败任务。</p>
          ) : (
            <TaskRows
              tasks={ov.recent_failed}
              ownAccountId={ownAccountId}
              onDeleteTask={setTaskToDelete}
              onDeleteAccount={setAccountToForceDelete}
            />
          )}
        </section>

        <section className="admin-panel">
          <header className="admin-panel-head">
            <h2>核心服务健康</h2>
            <Link to="/admin/data">存储与热备份</Link>
          </header>
          {runtimeQuery.isError ? (
            <InlineError message={runtimeQuery.error instanceof Error ? runtimeQuery.error.message : "服务健康度读取失败。"} onRetry={() => void runtimeQuery.refetch()} />
          ) : runtimeQuery.data ? (
            <HealthRows items={runtimeQuery.data.components} labels={COMPONENT_LABELS} />
          ) : (
            <p className="admin-empty">读取中…</p>
          )}
        </section>

        <section className="admin-panel">
          <header className="admin-panel-head">
            <h2>海事检索索引（OpenSearch）</h2>
            <Link to="/admin/data">索引明细</Link>
          </header>
          {resourcesQuery.isError ? (
            <InlineError message={resourcesQuery.error instanceof Error ? resourcesQuery.error.message : "索引状态读取失败。"} onRetry={() => void resourcesQuery.refetch()} />
          ) : resourcesQuery.data ? (
            <HealthRows items={resourcesQuery.data.sources} labels={SOURCE_LABELS} />
          ) : (
            <p className="admin-empty">读取中…</p>
          )}
        </section>
      </div>

      <AlertDialog open={Boolean(taskToDelete)} onOpenChange={(open) => { if (!open && !busy) setTaskToDelete(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>清除任务 {taskToDelete?.run_id}？</AlertDialogTitle>
            <AlertDialogDescription>将从运行稳账与热流中移除该条记录，不可恢复。</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel className="admin-dialog-cancel" disabled={busy}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-dialog-confirm" disabled={busy} onClick={(e) => { e.preventDefault(); void confirmDeleteTask(); }}>
              {busy ? "清理中…" : "确认清除"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={Boolean(accountToForceDelete)} onOpenChange={(open) => { if (!open && !busy) setAccountToForceDelete(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>强制删除账户 {accountToForceDelete?.account_email}？</AlertDialogTitle>
            <AlertDialogDescription>将强制终止运行中任务，并永久删除该账号及其对话与材料。</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel className="admin-dialog-cancel" disabled={busy}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-dialog-confirm" disabled={busy} onClick={(e) => { e.preventDefault(); void confirmForceDeleteAccount(); }}>
              {busy ? "删除中…" : "强制删除"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
