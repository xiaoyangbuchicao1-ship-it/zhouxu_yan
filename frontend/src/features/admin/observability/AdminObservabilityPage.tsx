import { useQuery } from "@tanstack/react-query";
import { Activity } from "lucide-react";
import { useState } from "react";
import { createAdminApi } from "../api/admin-api";
import { useAdminOutlet } from "../AdminLayout";
import { InitialLoading, InlineError, LoadError, PageHeader, RefreshButton } from "../AdminShared";
import { formatAdminDate, modeLabel, statusLabel } from "../lib/admin-format";
import { MacroCharts } from "./MacroCharts";
import { RunTraceDrawer } from "./RunTraceDrawer";
import { formatObsMs, formatObsPercent, formatObsTokens, protocolLabel, stopReasonLabel } from "./observabilityFormat";

export default function AdminObservabilityPage() {
  const { token } = useAdminOutlet();
  const api = createAdminApi(token);
  const [days, setDays] = useState(7);
  const [modelProfileId, setModelProfileId] = useState("");
  const [protocol, setProtocol] = useState("");
  const [accountId, setAccountId] = useState("");
  const [mode, setMode] = useState("");
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  const filters = {
    days,
    model_profile_id: modelProfileId || undefined,
    protocol: protocol || undefined,
    account_id: accountId || undefined,
    mode: mode || undefined,
  };

  const macroQuery = useQuery({
    queryKey: ["admin", "observability", "macro", filters],
    queryFn: ({ signal }) => api.observabilityMacro(filters, signal),
    retry: false,
  });
  const runsQuery = useQuery({
    queryKey: ["admin", "observability", "runs", filters],
    queryFn: ({ signal }) => api.observabilityRuns({ ...filters, limit: 30 }, signal),
    retry: false,
  });

  const macro = macroQuery.data;
  const runs = runsQuery.data?.items ?? [];

  return (
    <div className="admin-route-page">
      <PageHeader
        title="全链路可观测"
        description="宏观监控 Prompt Cache 命中、时延分位与工具健康；点击任意运行即可穿透到逐轮微观 Trace。"
        action={
          <RefreshButton
            loading={macroQuery.isFetching || runsQuery.isFetching}
            onClick={() => { void macroQuery.refetch(); void runsQuery.refetch(); }}
          />
        }
      />

      <section className="admin-obs-filters" aria-label="可观测筛选条件">
        <label className="admin-obs-filter">
          <span>时间窗口</span>
          <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={1}>近 24 小时</option>
            <option value={7}>近 7 天</option>
            <option value={30}>近 30 天</option>
            <option value={90}>近 90 天</option>
          </select>
        </label>
        <label className="admin-obs-filter">
          <span>模型</span>
          <select value={modelProfileId} onChange={(e) => setModelProfileId(e.target.value)}>
            <option value="">全部模型</option>
            {(macro?.filters_available.models ?? []).map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        <label className="admin-obs-filter">
          <span>协议</span>
          <select value={protocol} onChange={(e) => setProtocol(e.target.value)}>
            <option value="">全部协议</option>
            {(macro?.filters_available.protocols ?? []).map((p) => <option key={p} value={p}>{protocolLabel(p)}</option>)}
          </select>
        </label>
        <label className="admin-obs-filter">
          <span>账号</span>
          <select value={accountId} onChange={(e) => setAccountId(e.target.value)}>
            <option value="">全部账号</option>
            {(macro?.filters_available.accounts ?? []).map((a) => (
              <option key={a.account_id} value={a.account_id}>{a.label}</option>
            ))}
          </select>
        </label>
        <label className="admin-obs-filter">
          <span>模式</span>
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="">全部模式</option>
            <option value="chat">聊天 (chat)</option>
            <option value="work">工作 (work)</option>
          </select>
        </label>
      </section>

      {!macro && macroQuery.isPending ? (
        <InitialLoading label="正在聚合全站模型与工具遥测…" />
      ) : !macro ? (
        <LoadError
          message={macroQuery.error instanceof Error ? macroQuery.error.message : "无法读取可观测数据。"}
          onRetry={() => void macroQuery.refetch()}
        />
      ) : (
        <>
          {macroQuery.isError && (
            <InlineError
              message={macroQuery.error instanceof Error ? macroQuery.error.message : "刷新失败。"}
              onRetry={() => void macroQuery.refetch()}
            />
          )}

          <section className="admin-kpi-grid admin-obs-kpis" aria-label="宏观关键指标">
            <div className="admin-kpi">
              <span className="admin-kpi-label">总运行与成功率</span>
              <strong className={macro.runs.total === 0 ? "is-muted" : ""}>
                {macro.runs.total === 0 ? "未记录" : `${macro.runs.total} 次 · ${formatObsPercent(macro.runs.success_rate)}`}
              </strong>
              <p>成功 {macro.runs.succeeded} / 失败 {macro.runs.failed} / 取消 {macro.runs.cancelled}</p>
            </div>

            <div className="admin-kpi">
              <span className="admin-kpi-label">加权 Prompt Cache 命中率</span>
              <strong className={macro.cache.hit_ratio == null ? "is-muted" : ""}>
                {formatObsPercent(macro.cache.hit_ratio)}
              </strong>
              <p>调用 {macro.cache.model_call_count} 次 · 压缩 {macro.cache.compaction_count} · 失效 {macro.cache.prefix_invalidation_count}</p>
            </div>

            <div className="admin-kpi">
              <span className="admin-kpi-label">Token 总量（输入 / 缓存 / 输出）</span>
              <strong className={!macro.tokens.recorded ? "is-muted" : ""}>
                {!macro.tokens.recorded
                  ? "未记录"
                  : `${formatObsTokens(macro.tokens.input_tokens)} / ${formatObsTokens(macro.tokens.cached_tokens)}`}
              </strong>
              <p>
                缓存写入 {formatObsTokens(macro.tokens.cache_creation_tokens)} · 输出 {formatObsTokens(macro.tokens.output_tokens)}
              </p>
            </div>

            <div className="admin-kpi">
              <span className="admin-kpi-label">端到端耗时 (P50 / P95)</span>
              <strong className={macro.latency.wall_p50_ms == null ? "is-muted" : ""}>
                {macro.latency.wall_p50_ms == null
                  ? "未记录"
                  : `${formatObsMs(macro.latency.wall_p50_ms)} / ${formatObsMs(macro.latency.wall_p95_ms)}`}
              </strong>
              <p>单轮：{formatObsMs(macro.latency.round_p50_ms)} / {formatObsMs(macro.latency.round_p95_ms)}</p>
            </div>

            <div className="admin-kpi">
              <span className="admin-kpi-label">首字延迟 TTFT (P50 / P95)</span>
              <strong className={macro.latency.ttft_p50_ms == null ? "is-muted" : ""}>
                {macro.latency.ttft_p50_ms == null
                  ? "未记录"
                  : `${formatObsMs(macro.latency.ttft_p50_ms)} / ${formatObsMs(macro.latency.ttft_p95_ms)}`}
              </strong>
              <p>重试次数 {macro.cache.retry_count}</p>
            </div>

            <div className="admin-kpi">
              <span className="admin-kpi-label">工具调用健康</span>
              <strong className={macro.tools.length === 0 ? "is-muted" : ""}>
                {macro.tools.length === 0 ? "未记录" : `${macro.tools.reduce((s, t) => s + t.calls, 0)} 次`}
              </strong>
              <p>覆盖 {macro.tools.length} 个工具</p>
            </div>
          </section>

          <MacroCharts
            trends={macro.trends}
            stopReasons={macro.runs.stop_reasons}
            models={macro.models}
            tools={macro.tools}
          />

          <section className="admin-panel admin-obs-runs" aria-label="最近运行与微观入口">
            <div className="admin-panel-head">
              <h2>最近运行（点击查看逐轮微观 Trace）</h2>
              <span className="admin-muted">{runs.length} 条记录</span>
            </div>
            {runs.length === 0 ? (
              <p className="admin-empty">当前筛选下暂无运行遥测记录。</p>
            ) : (
              <div className="admin-table-wrap">
                <table className="admin-table">
                  <thead>
                    <tr>
                      <th>时间</th>
                      <th>会话 / 问题</th>
                      <th>模型 / 模式</th>
                      <th>状态 / 归因</th>
                      <th>轮次 / 缓存</th>
                      <th>总耗时 / TTFT</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((r) => (
                      <tr key={r.run_id}>
                        <td><time dateTime={r.created_at}>{formatAdminDate(r.created_at)}</time></td>
                        <td>
                          <strong>{r.conversation_title || r.question_preview || r.run_id.slice(0, 12)}</strong>
                          {r.account_label && <div className="admin-muted">{r.account_label}</div>}
                        </td>
                        <td>
                          <div>{r.model_profile_id || "未记录"}</div>
                          <div className="admin-muted">{r.mode ? modeLabel(r.mode) : "未记录"} · {protocolLabel(r.protocol)}</div>
                        </td>
                        <td>
                          <div>{statusLabel(r.status)}</div>
                          <div className="admin-muted">{stopReasonLabel(r.error_code || r.stop_reason)}</div>
                        </td>
                        <td>
                          <div>{r.rounds} 轮 · {formatObsPercent(r.avg_cache_hit_ratio)}</div>
                          <div className="admin-muted">重试 {r.retry_count} · 压缩 {r.compaction_count} · 失效 {r.prefix_invalidation_count}</div>
                        </td>
                        <td>
                          <div>{formatObsMs(r.wall_ms)}</div>
                          <div className="admin-muted">TTFT {formatObsMs(r.avg_ttft_ms)}</div>
                        </td>
                        <td>
                          <button type="button" className="admin-row-action" onClick={() => setSelectedRunId(r.run_id)}>
                            <Activity size={13} aria-hidden="true" />
                            微观 Trace
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}

      <RunTraceDrawer runId={selectedRunId} onClose={() => setSelectedRunId(null)} />
    </div>
  );
}
