import { AlertTriangle, CheckCircle2, Cpu, RefreshCw, Scissors, Wrench, XCircle } from "lucide-react";
import type { MicroTraceRound } from "../api/admin-observability-types";
import { formatObsMs, formatObsPercent, formatObsTokens, protocolLabel } from "./observabilityFormat";

export function TraceRoundCard({ round }: { round: MicroTraceRound }) {
  return (
    <section className="admin-trace-round" aria-label={`第 ${round.round_index} 轮`}>
      <header className="admin-trace-round-head">
        <strong>第 {round.round_index} 轮</strong>
        <span>
          {round.model_calls.length} 次模型调用 · {round.tool_calls.length} 次工具调用
        </span>
      </header>

      <div className="admin-trace-cards">
        {round.model_calls.map((mc) => (
          <div
            key={mc.id}
            className={`admin-trace-card ${mc.status === "failed" ? "is-fail" : mc.prefix_invalidated ? "is-warn" : ""}`}
          >
            <div className="admin-trace-card-top">
              <span className="admin-trace-card-title">
                <Cpu size={14} aria-hidden="true" />
                {mc.model_profile_id || mc.upstream_model_id || "未知模型"}
                {mc.attempt_index > 1 && <span className="admin-trace-badge is-warn"><RefreshCw size={11} />第 {mc.attempt_index} 次重试</span>}
                {mc.prefix_invalidated && <span className="admin-trace-badge is-fail"><AlertTriangle size={11} />前缀缓存失效</span>}
                {mc.compaction_triggered && (
                  <span className="admin-trace-badge is-info">
                    <Scissors size={11} />压缩 {formatObsTokens(mc.compacted_from_tokens)} → {formatObsTokens(mc.compacted_to_tokens)}
                  </span>
                )}
              </span>
              <span className="admin-trace-card-status">
                {mc.status === "ok" ? <CheckCircle2 size={13} /> : <XCircle size={13} />}
                {mc.status} {mc.http_status ? `(${mc.http_status})` : ""}
              </span>
            </div>

            <div className="admin-trace-kv-grid">
              <span>协议：{protocolLabel(mc.protocol)}</span>
              <span>思考档位：{mc.thinking_mode || "未记录"}</span>
              <span>耗时：{formatObsMs(mc.duration_ms)}</span>
              <span>TTFT：{formatObsMs(mc.ttft_ms)}</span>
              <span>缓存命中率：<strong>{formatObsPercent(mc.cache_hit_ratio)}</strong></span>
              <span>完成标记：{mc.finish_reason || "未记录"}</span>
            </div>

            <div className="admin-trace-token-row">
              <span>输入 {formatObsTokens(mc.input_tokens)}</span>
              <span>缓存命中 {formatObsTokens(mc.cached_tokens)}</span>
              <span>缓存写入 {formatObsTokens(mc.cache_creation_tokens)}</span>
              <span>输出 {formatObsTokens(mc.output_tokens)}</span>
              {mc.prefix_hash && <code>prefix:{mc.prefix_hash}</code>}
            </div>

            {(mc.error_code || mc.upstream_error_summary) && (
              <p className="admin-trace-error" role="status">
                {mc.error_code ? `[${mc.error_code}] ` : ""}
                {mc.upstream_error_summary || "模型调用失败"}
              </p>
            )}
          </div>
        ))}

        {round.tool_calls.map((tc) => (
          <div key={tc.id} className={`admin-trace-card is-tool ${tc.outcome === "error" ? "is-fail" : ""}`}>
            <div className="admin-trace-card-top">
              <span className="admin-trace-card-title">
                <Wrench size={14} aria-hidden="true" />
                <code>{tc.tool}</code>
                <span className="admin-trace-badge">{tc.source}</span>
                {tc.hit_count != null && <span className="admin-trace-badge">命中 {tc.hit_count} 条</span>}
              </span>
              <span className="admin-trace-card-status">
                {tc.outcome} · {formatObsMs(tc.duration_ms)}
              </span>
            </div>
            {tc.args_summary && <p className="admin-trace-detail"><strong>入参：</strong>{tc.args_summary}</p>}
            {tc.result_summary && <p className="admin-trace-detail"><strong>回执：</strong>{tc.result_summary}</p>}
            {tc.error_code && <p className="admin-trace-error">错误码：{tc.error_code}</p>}
          </div>
        ))}
      </div>
    </section>
  );
}
