import type {
  ObservabilityModelBreakdown,
  ObservabilityStopReasonItem,
  ObservabilityToolRanking,
  ObservabilityTrendPoint,
} from "../api/admin-observability-types";
import { formatObsMs, formatObsPercent, formatObsTokens, protocolLabel, stopReasonLabel } from "./observabilityFormat";

export function MacroCharts({
  trends,
  stopReasons,
  models,
  tools,
}: {
  trends: ObservabilityTrendPoint[];
  stopReasons: ObservabilityStopReasonItem[];
  models: ObservabilityModelBreakdown[];
  tools: ObservabilityToolRanking[];
}) {
  const maxTrendIn = Math.max(1, ...trends.map((t) => t.input_tokens ?? 0));
  const totalStops = Math.max(1, stopReasons.reduce((sum, s) => sum + s.count, 0));

  return (
    <div className="admin-obs-charts">
      <div className="admin-obs-two-col">
        <section className="admin-panel" aria-label="每日输入与缓存命中趋势">
          <div className="admin-panel-head">
            <h2>输入与缓存命中趋势</h2>
            <span className="admin-muted">深色为未命中 / 金色为缓存命中</span>
          </div>
          {trends.length === 0 ? (
            <p className="admin-empty">暂无趋势数据（未记录）</p>
          ) : (
            <ul className="admin-obs-trend-list">
              {trends.map((pt) => {
                const inp = pt.input_tokens ?? 0;
                const cached = pt.cached_tokens ?? 0;
                const totalPct = pt.input_tokens ? Math.max(4, Math.round((inp / maxTrendIn) * 100)) : 0;
                const hitPct = inp > 0 ? Math.min(100, Math.round((cached / inp) * 100)) : 0;
                return (
                  <li key={pt.date} className="admin-obs-trend-row">
                    <span className="admin-obs-trend-date">{pt.date.slice(5)}</span>
                    <div className="admin-obs-trend-track" title={`输入 ${formatObsTokens(pt.input_tokens)} · 缓存 ${formatObsTokens(pt.cached_tokens)}`}>
                      <div className="admin-obs-trend-total" style={{ width: `${totalPct}%` }}>
                        <div className="admin-obs-trend-cached" style={{ width: `${hitPct}%` }} />
                      </div>
                    </div>
                    <span className="admin-obs-trend-val">
                      {formatObsPercent(pt.cache_hit_ratio)} · {pt.runs} 次
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section className="admin-panel" aria-label="结束原因与边界归因分布">
          <div className="admin-panel-head">
            <h2>结束与边界停止归因</h2>
            <span className="admin-muted">共 {stopReasons.reduce((s, x) => s + x.count, 0)} 次运行</span>
          </div>
          {stopReasons.length === 0 ? (
            <p className="admin-empty">暂无结束归因记录</p>
          ) : (
            <ul className="admin-obs-stop-list">
              {stopReasons.map((item) => {
                const pct = Math.round((item.count / totalStops) * 100);
                return (
                  <li key={item.reason} className="admin-obs-stop-row">
                    <div className="admin-obs-stop-meta">
                      <span>{stopReasonLabel(item.reason)}</span>
                      <span>{item.count} 次 ({pct}%)</span>
                    </div>
                    <div className="admin-obs-bar-bg">
                      <div className="admin-obs-bar-fill" style={{ width: `${Math.max(4, pct)}%` }} />
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      </div>

      <section className="admin-panel" aria-label="分模型运行与缓存表现">
        <div className="admin-panel-head">
          <h2>分模型与协议表现对比</h2>
        </div>
        {models.length === 0 ? (
          <p className="admin-empty">暂无模型遥测记录</p>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>模型</th>
                  <th>协议</th>
                  <th>运行数</th>
                  <th>成功率</th>
                  <th>缓存命中率</th>
                  <th>输入 / 缓存 / 输出</th>
                  <th>平均 / P95 耗时</th>
                  <th>平均 TTFT</th>
                </tr>
              </thead>
              <tbody>
                {models.map((m) => (
                  <tr key={m.model_profile_id}>
                    <td><strong>{m.model_profile_id}</strong></td>
                    <td>{protocolLabel(m.protocol)}</td>
                    <td>{m.runs}</td>
                    <td>{formatObsPercent(m.success_rate)}</td>
                    <td>{formatObsPercent(m.cache_hit_ratio)}</td>
                    <td>
                      {formatObsTokens(m.input_tokens)} / {formatObsTokens(m.cached_tokens)} / {formatObsTokens(m.output_tokens)}
                    </td>
                    <td>{formatObsMs(m.avg_wall_ms)} / {formatObsMs(m.p95_wall_ms)}</td>
                    <td>{formatObsMs(m.avg_ttft_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="admin-panel" aria-label="工具调用与耗时排行">
        <div className="admin-panel-head">
          <h2>工具调用次数、成功率与耗时排行</h2>
        </div>
        {tools.length === 0 ? (
          <p className="admin-empty">暂无工具调用记录</p>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>工具名称</th>
                  <th>所属域</th>
                  <th>总次数</th>
                  <th>成功率</th>
                  <th>失败数</th>
                  <th>平均耗时</th>
                  <th>P95 耗时</th>
                </tr>
              </thead>
              <tbody>
                {tools.map((t) => (
                  <tr key={t.tool}>
                    <td><code>{t.tool}</code></td>
                    <td>{t.source}</td>
                    <td>{t.calls}</td>
                    <td>{formatObsPercent(t.success_rate)}</td>
                    <td>{t.error_count}</td>
                    <td>{formatObsMs(t.avg_ms)}</td>
                    <td>{formatObsMs(t.p95_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
