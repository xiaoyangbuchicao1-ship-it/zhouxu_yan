import { useEffect, useState } from "react";
import { ChevronDown } from "lucide-react";
import type { Activity, RunStage } from "./api/workbench-api";
import { ActivityIndicator } from "../../shared/workspace/ActivityIndicator";
import { formatDuration } from "@/shared/lib/format-duration";
import {
  isDetailCompleted,
  progressTotalMs,
  projectTimelineStages,
  readableHeaderLabel,
  readableStageDetail,
} from "./lib/run-progress";
import "./RunProgress.css";

export function RunProgress({
  activities = [],
  stages = [],
  live = false,
  status,
  elapsedMs,
  wallElapsedMs,
  observedAt,
  concise = false,
}: {
  activities?: Activity[];
  stages?: RunStage[];
  live?: boolean;
  status?: string;
  elapsedMs?: number | null;
  wallElapsedMs?: number | null;
  observedAt?: number;
  concise?: boolean;
}) {
  const [now, setNow] = useState(Date.now);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!live) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 100);
    return () => window.clearInterval(timer);
  }, [live]);
  if (!live && !stages.length && elapsedMs == null) return null;

  const renderedStages = projectTimelineStages(stages, activities, live).filter((stage) => {
    if (live || stage.id !== "delivery") return true;
    const concrete = stage.details.map(readableStageDetail).filter((d) => d && d.replace(/^正在/, "") !== stage.label);
    return concrete.length > 0 || (stage.elapsed_ms ?? 0) >= 100;
  });
  const current = renderedStages.find((stage) => stage.active) ?? renderedStages.at(-1);
  const since = live && observedAt ? Math.max(0, now - observedAt) : 0;
  const total = progressTotalMs({ live, elapsedMs, wallElapsedMs, observedAt, now });
  const liveSteps = activities.filter((a) => a.stage !== "connection" && a.id !== "connection" && a.label.trim());
  const latestActivity = liveSteps.at(-1);
  const connection = activities.at(-1)?.stage === "connection";
  const liveActionLabel = latestActivity?.label || current?.details.at(-1) || current?.label;
  const label = connection && live
    ? "正在恢复连接"
    : live
      ? readableHeaderLabel(liveActionLabel ?? "正在处理")
      : status === "paused"
        ? "已暂停"
        : status === "pausing"
          ? "正在暂停"
          : status === "waiting_user"
            ? "等待你确认"
            : status === "failed"
              ? "处理未完成"
              : status === "cancelled"
                ? "已取消"
                : "已完成";

  const totalDetailCount = renderedStages.reduce((sum, stage) => sum + stage.details.length, 0);
  const stepCount = Math.max(renderedStages.length, totalDetailCount);
  const canExpand = renderedStages.length > 1 || totalDetailCount > 0;

  const summary = (
    <>
      <span className={`ws-progress-status ${live ? "is-live" : status === "succeeded" ? "is-done" : ""}`} aria-hidden="true">
        {live ? <ActivityIndicator /> : <span className="ws-progress-status-dot" />}
      </span>
      <span className="ws-progress-label">{label}</span>
      {total != null && status !== "pausing" && <time>{formatDuration(total)}</time>}
      {canExpand && <span className="ws-progress-toggle" aria-label={open ? "收起步骤" : "查看步骤"}>{stepCount} 个步骤<ChevronDown size={13} aria-hidden="true" /></span>}
    </>
  );

  const details = canExpand && (
    <div className="ws-progress-details">
      <ol className="ws-pipeline-list" aria-label="模型处理步骤">
        {renderedStages.map((stage) => {
          const stageRunning = live && stage.active;
          const stageDetails = stage.details
            .map((d) => readableStageDetail(d))
            .filter((d) => d && d.replace(/^正在/, "") !== stage.label);
          const timeText = stage.elapsed_ms === null
            ? (stageRunning ? "进行中" : "—")
            : live && !stage.active && stage.elapsed_ms === 0
              ? "—"
              : formatDuration(stage.elapsed_ms + (stageRunning ? since : 0));
          return (
            <li key={stage.id} className="ws-pipeline-stage" data-active={stageRunning}>
              <span className="ws-pipeline-marker" aria-hidden="true" />
              <div className="ws-pipeline-head">
                <span className="ws-pipeline-title">{stage.label}</span>
                <time className="ws-pipeline-time">{timeText}</time>
              </div>
              {stageDetails.length > 0 && (
                <ul className="ws-pipeline-substeps">
                  {stageDetails.map((detail, idx) => {
                    const isLastRunning = stageRunning && idx === stageDetails.length - 1 && !isDetailCompleted(detail);
                    return (
                      <li key={`${stage.id}:${idx}`} className="ws-pipeline-substep" data-running={isLastRunning}>
                        <span className="ws-pipeline-subdot" aria-hidden="true" />
                        <span>{detail}</span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </li>
          );
        })}
      </ol>
      {elapsedMs != null && wallElapsedMs != null && wallElapsedMs > elapsedMs + 1000 && (
        <p className="ws-progress-note">实际处理 {formatDuration(elapsedMs)}，等待 {formatDuration(wallElapsedMs - elapsedMs)}</p>
      )}
    </div>
  );

  return (
    <section className={`ws-progress ${concise ? "ws-progress-concise" : ""}`} data-testid="run-progress" aria-label="模型处理状态">
      {canExpand ? (
        <details className="ws-stage-details" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
          <summary>{summary}</summary>
          {details}
        </details>
      ) : (
        <div className="ws-stage-details ws-stage-details-static">{summary}</div>
      )}
    </section>
  );
}
