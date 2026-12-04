import { Wrench } from "lucide-react";
import type { AdminRunToolUsage, AdminToolTotals } from "../api/admin-api";
import { formatErrorCodes, formatToolMs } from "../lib/tool-usage-format";

function Totals({ totals }: { totals: AdminToolTotals }) {
  return (
    <div className="admin-tool-usage-totals">
      <span className="admin-pill">调用 {totals.calls}</span>
      <span className="admin-pill is-ok">成功 {totals.ok}</span>
      {totals.partial > 0 && <span className="admin-pill is-warn">部分 {totals.partial}</span>}
      {totals.empty > 0 && <span className="admin-pill is-warn">无结果 {totals.empty}</span>}
      {totals.error > 0 && <span className="admin-pill is-bad">失败 {totals.error}</span>}
      <span className="admin-pill">平均 {formatToolMs(totals.avg_ms)}</span>
      <span className="admin-pill">最慢 {formatToolMs(totals.max_ms)}</span>
    </div>
  );
}

export function ToolUsagePanel({ usage, loading, error }: { usage: AdminRunToolUsage | null; loading: boolean; error: string | null }) {
  return (
    <div className="admin-run-message admin-tool-usage">
      <span className="admin-run-label"><Wrench size={14} />工具与技能调用</span>
      <div className="admin-tool-usage-body">
        {loading && <p className="admin-cell-muted">加载中…</p>}
        {!loading && error && <p className="admin-cell-muted">{error}</p>}
        {!loading && !error && (!usage || !usage.recorded) && <p className="admin-cell-muted">未记录</p>}
        {!loading && !error && usage?.recorded && (
          <>
            <Totals totals={usage.totals} />
            {usage.tools.length > 0 && (
              <div className="admin-table-wrap">
                <table className="admin-table admin-tool-usage-table">
                  <thead><tr><th>工具</th><th>次数</th><th>成功</th><th>部分</th><th>无结果</th><th>失败</th><th>平均</th><th>最慢</th><th>错误码</th></tr></thead>
                  <tbody>
                    {usage.tools.map((t) => (
                      <tr key={t.tool}>
                        <td>{t.tool}</td><td>{t.calls}</td><td>{t.ok}</td><td>{t.partial}</td><td>{t.empty}</td><td>{t.error}</td>
                        <td>{formatToolMs(t.avg_ms)}</td><td>{formatToolMs(t.max_ms)}</td>
                        <td className="admin-cell-muted">{formatErrorCodes(t.error_codes)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {usage.skills.length > 0 && (
              <div className="admin-tool-usage-skills">
                {usage.skills.map((s) => (
                  <span key={s.skill_id} className={`admin-pill ${s.activated ? "is-ok" : ""}`}>
                    {s.skill_id} · 读取 {s.reads}{s.activated ? " · 已生效" : ""}
                  </span>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
