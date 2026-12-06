import { useQuery } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "../../../shared/ui/dialog";
import { createAdminApi } from "../api/admin-api";
import { useAdminOutlet } from "../AdminLayout";
import { statusLabel } from "../lib/admin-format";
import { InlineError } from "../AdminShared";
import { TraceRoundCard } from "./TraceRoundCard";
import { deliveryCheckLabel, formatObsMs, formatObsPercent, formatObsTokens, protocolLabel } from "./observabilityFormat";

export function RunTraceDrawer({
  runId,
  onClose,
}: {
  runId: string | null;
  onClose: () => void;
}) {
  const { token } = useAdminOutlet();
  const api = createAdminApi(token);
  const query = useQuery({
    queryKey: ["admin", "observability", "run-trace", runId],
    queryFn: ({ signal }) => api.observabilityRunTrace(runId!, signal),
    enabled: Boolean(runId),
    retry: false,
  });

  const tr = query.data;
  const s = tr?.summary;

  return (
    <Dialog open={Boolean(runId)} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="admin-dialog admin-drawer admin-trace-drawer">
        <DialogHeader className="admin-drawer-head">
          <DialogTitle>微观全链路 Trace 体检</DialogTitle>
          <DialogDescription>
            {s
              ? `${s.conversation_title || "未命名会话"} · ${s.model_profile_id || "未指定模型"} · ${statusLabel(s.status)}`
              : runId ? `运行 ID：${runId}` : ""}
          </DialogDescription>
        </DialogHeader>

        <div className="admin-drawer-body admin-trace-body">
          {query.isPending ? (
            <div className="admin-loading"><LoaderCircle className="admin-spin" size={18} />正在加载微观 Trace…</div>
          ) : query.isError ? (
            <InlineError
              message={query.error instanceof Error ? query.error.message : "加载微观 Trace 失败。"}
              onRetry={() => void query.refetch()}
            />
          ) : !tr || !s ? (
            <p className="admin-empty">暂无 Trace 数据（未记录）</p>
          ) : (
            <>
              {s.question_preview && (
                <div className="admin-trace-prompt">
                  <strong>任务输入摘要：</strong>
                  <span>{s.question_preview}</span>
                </div>
              )}

              <section className="admin-trace-health" aria-label="整条链路健康摘要">
                <div className="admin-trace-metric">
                  <span>平均缓存命中率</span>
                  <strong>{formatObsPercent(s.avg_cache_hit_ratio)}</strong>
                </div>
                <div className="admin-trace-metric">
                  <span>工具成功率</span>
                  <strong>
                    {s.total_tool_calls > 0
                      ? `${formatObsPercent(s.tool_success_rate)} (${s.tool_success_count}/${s.total_tool_calls})`
                      : "未记录"}
                  </strong>
                </div>
                <div className="admin-trace-metric">
                  <span>总耗时 / 平均 TTFT</span>
                  <strong>{formatObsMs(s.wall_ms)} / {formatObsMs(s.avg_ttft_ms)}</strong>
                </div>
                <div className="admin-trace-metric">
                  <span>输入 / 缓存 / 输出</span>
                  <strong>
                    {formatObsTokens(s.total_input_tokens)} / {formatObsTokens(s.total_cached_tokens)} / {formatObsTokens(s.total_output_tokens)}
                  </strong>
                </div>
                <div className="admin-trace-metric">
                  <span>重试 / 压缩 / 失效</span>
                  <strong>{s.retry_count} / {s.compaction_count} / {s.prefix_invalidation_count}</strong>
                </div>
                <div className="admin-trace-metric">
                  <span>协议与交付校验</span>
                  <strong>
                    {protocolLabel(s.protocol)} · {deliveryCheckLabel(s.delivery_check, s.stop_reason)}
                  </strong>
                </div>
              </section>

              {tr.rounds.length === 0 ? (
                <p className="admin-empty">本次运行尚无逐轮模型遥测记录（可能为历史数据）。</p>
              ) : (
                <div className="admin-trace-timeline">
                  {tr.rounds.map((r) => <TraceRoundCard key={r.round_index} round={r} />)}
                </div>
              )}

              {tr.unattributed_tool_calls.length > 0 && (
                <TraceRoundCard
                  round={{ round_index: 0, model_calls: [], tool_calls: tr.unattributed_tool_calls }}
                />
              )}
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
