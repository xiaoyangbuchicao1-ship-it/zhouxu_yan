import { useState, type ReactNode } from "react";
import {
  Activity,
  AlertCircle,
  BookOpen,
  CheckCircle2,
  CircleCheck,
  CircleX,
  Clock3,
  Cpu,
  Download,
  Eye,
  FileText,
  LoaderCircle,
  MessageSquare,
  Paperclip,
  Search,
  Trash2,
  Wrench,
} from "lucide-react";
import type { AdminConversationRun, AdminConversationSource } from "../api/admin-api";
import { formatAdminDate, formatAdminDuration, sourceKindLabel, statusLabel } from "../lib/admin-format";
import { Markdown } from "../../../shared/workspace/PublicMarkdown";
import { isNavigableHref } from "../../../shared/lib/safe-href";

const LONG_ANSWER_LIMIT = 1200;

function unitLabel(unit: string | null | undefined): string | null {
  if (!unit) return null;
  const labels: Record<string, string> = {
    memory: "整理上下文",
    planning: "理解与规划",
    action: "检索与工具执行",
    model_processing: "理解问题并规划步骤",
    synthesizing: "综合分析与推进",
    skill_reading: "加载专业技能",
    law_searching: "检索法规",
    case_searching: "检索案例",
    case_reading: "核对案例原文",
    paper_searching: "检索论文",
    paper_reading: "精读论文",
    web_searching: "联网检索",
    material_parsing: "解析上传材料",
    material_reading: "读取上传材料",
    material_searching: "检索上传材料",
    source_reading: "核对资料原文",
    file_reading: "读取文稿",
    file_writing: "撰写与保存文稿",
    file_compiling: "编译输出文档",
    execution: "执行校验",
    writing: "组织最终回答",
    finalizing: "整理交付",
    retrieval: "资料检索",
  };
  return labels[unit] ?? unit;
}

function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

function AdminAnswerText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(true);
  const isLong = text.length > LONG_ANSWER_LIMIT;
  return (
    <div className={`admin-run-answer-copy ${isLong && !expanded ? "is-collapsed" : ""}`} aria-label="公开回答正文">
      <div className="admin-run-answer-text admin-run-answer-prose">
        <Markdown content={text} />
      </div>
      {isLong && (
        <button type="button" className="admin-run-expand" aria-expanded={expanded} onClick={() => setExpanded((v) => !v)}>
          {expanded ? "收起回答" : "展开完整回答"}
        </button>
      )}
    </div>
  );
}

export function AdminRunCard({
  run,
  downloadingKey,
  usage,
  onInspectSource,
  onPreviewMaterial,
  onDownloadMaterial,
  onDownloadArtifact,
  onDeleteRun,
  onOpenTrace,
}: {
  run: AdminConversationRun;
  downloadingKey: string | null;
  usage?: ReactNode;
  onInspectSource: (source: AdminConversationSource) => void;
  onPreviewMaterial: (materialId: string, filename: string, mediaType?: string) => void;
  onDownloadMaterial: (materialId: string, filename: string) => void;
  onDownloadArtifact: (runId: string, artifactId: string, filename: string) => void;
  onDeleteRun: (run: AdminConversationRun) => void;
  onOpenTrace?: (run: AdminConversationRun) => void;
}) {
  const [sourceFilter, setSourceFilter] = useState<"all" | "web" | "law" | "case" | "paper">("all");
  const [showAllSources, setShowAllSources] = useState(false);

  const statusClass = run.status === "succeeded" ? "is-success" : run.status === "failed" ? "is-error" : "";
  const materials = run.materials ?? [];
  const toolTraces = run.tool_traces ?? [];
  const guidance = run.continuation_guidance ?? [];
  const sources = run.sources ?? [];
  const deliverables = run.artifacts.filter((item) => item.kind !== "preview");

  const counts = {
    total: sources.length,
    web: sources.filter((s) => s.kind === "web").length,
    law: sources.filter((s) => s.kind === "law").length,
    case: sources.filter((s) => s.kind === "case").length,
    paper: sources.filter((s) => s.kind === "paper").length,
  };
  const filteredSources = sourceFilter === "all" ? sources : sources.filter((s) => s.kind === sourceFilter);
  const visibleSources = showAllSources ? filteredSources : filteredSources.slice(0, 8);
  const stageText = unitLabel(run.current_unit);

  return (
    <article className={`admin-run-card ${statusClass}`}>
      <header className="admin-run-card-header">
        <div>
          <span className="admin-run-status">
            {run.status === "succeeded" ? <CircleCheck size={15} /> : run.status === "failed" ? <CircleX size={15} /> : <Clock3 size={15} />}
            {statusLabel(run.status)}
          </span>
          <time dateTime={run.created_at}>{formatAdminDate(run.created_at)}</time>
          {stageText && <span className="admin-cc-badge">{stageText}</span>}
          {(run.context_compaction_count ?? 0) > 0 && <span className="admin-cc-badge">上下文压缩 {run.context_compaction_count} 次</span>}
        </div>
        <div className="admin-run-timing">
          {run.first_delta_ms != null && <span>首字 {formatAdminDuration(run.first_delta_ms)}</span>}
          <span>总耗时 {formatAdminDuration(run.elapsed_ms)}</span>
          {onOpenTrace && (
            <button type="button" className="admin-row-action" onClick={() => onOpenTrace(run)}>
              <Activity size={13} aria-hidden="true" />
              微观 Trace
            </button>
          )}
          <button type="button" className="admin-row-action is-danger" onClick={() => onDeleteRun(run)}>
            <Trash2 size={13} aria-hidden="true" />
            删除
          </button>
        </div>
      </header>

      <div className="admin-run-message">
        <span className="admin-run-label"><MessageSquare size={14} />用户提问</span>
        <div className="admin-run-question-wrap">
          <p>{run.user_question}</p>
          {materials.length > 0 && (
            <div className="admin-run-materials" aria-label="附带材料">
              {materials.map((mat) => (
                <span key={mat.material_id} className="admin-cc-material-pill">
                  <Paperclip size={12} />
                  <span>{mat.filename}</span>
                  <small>{formatBytes(mat.size_bytes)}</small>
                  <button type="button" className="admin-pill-btn" onClick={() => onPreviewMaterial(mat.material_id, mat.filename, mat.media_type)}>
                    <Eye size={12} />查看
                  </button>
                  <button type="button" className="admin-pill-btn" disabled={downloadingKey !== null} onClick={() => onDownloadMaterial(mat.material_id, mat.filename)}>
                    {downloadingKey === `mat:${mat.material_id}` ? <LoaderCircle className="admin-spin" size={12} /> : <Download size={12} />}
                    下载
                  </button>
                </span>
              ))}
            </div>
          )}
          {guidance.length > 0 && (
            <div className="admin-run-guidance">
              <strong>后续补充要求：</strong>
              {guidance.join("；")}
            </div>
          )}
        </div>
      </div>

      {(run.error_message || run.error_code) && (
        <div className="admin-run-message">
          <span className="admin-run-label"><AlertCircle size={14} />状态说明</span>
          <div className="admin-run-error-box">
            {run.error_message || run.error_code}
            {run.error_message && run.error_code && <code> ({run.error_code})</code>}
          </div>
        </div>
      )}

      {toolTraces.length > 0 && (
        <div className="admin-run-message">
          <span className="admin-run-label"><Wrench size={14} />检索过程</span>
          <div className="admin-trace-grid">
            {toolTraces.map((trace, idx) => (
              <div key={`${trace.tool_name}-${idx}`} className={`admin-trace-item is-${trace.status}`}>
                <div className="admin-trace-top">
                  <span><Search size={12} />{trace.tool_label}</span>
                  <b>
                    {trace.status === "succeeded" ? <CheckCircle2 size={12} /> : <CircleX size={12} />}
                    {trace.summary || (trace.status === "succeeded" ? "完成" : "失败")}
                  </b>
                </div>
                {trace.query && <p className="admin-trace-query">检索条件：{trace.query}</p>}
              </div>
            ))}
          </div>
        </div>
      )}

      {sources.length > 0 && (
        <div className="admin-run-message">
          <span className="admin-run-label"><BookOpen size={14} />查得依据 ({counts.total})</span>
          <div className="admin-source-panel">
            <div className="admin-source-filter-bar">
              <button type="button" className={sourceFilter === "all" ? "is-active" : ""} onClick={() => setSourceFilter("all")}>全部 ({counts.total})</button>
              {counts.web > 0 && <button type="button" className={sourceFilter === "web" ? "is-active" : ""} onClick={() => setSourceFilter("web")}>网络 ({counts.web})</button>}
              {counts.law > 0 && <button type="button" className={sourceFilter === "law" ? "is-active" : ""} onClick={() => setSourceFilter("law")}>法规 ({counts.law})</button>}
              {counts.case > 0 && <button type="button" className={sourceFilter === "case" ? "is-active" : ""} onClick={() => setSourceFilter("case")}>案例 ({counts.case})</button>}
              {counts.paper > 0 && <button type="button" className={sourceFilter === "paper" ? "is-active" : ""} onClick={() => setSourceFilter("paper")}>论文 ({counts.paper})</button>}
            </div>

            <ul className="admin-source-cards">
              {visibleSources.map((source) => {
                const kind = source.kind ?? null;
                return (
                  <li key={source.source_id} className="admin-source-card">
                    <div className="admin-source-card-main">
                      <div className="admin-source-card-title">
                        <span className={`admin-source-kind is-${kind || "other"}`}>{sourceKindLabel(kind)}</span>
                        {source.used_in_answer === true && <span className="admin-source-kind is-cited">已引用</span>}
                        <strong>{source.title}</strong>
                      </div>
                      <p className="admin-source-card-meta">
                        {[source.domain, source.locator, source.section, source.authors, source.collection, source.version_date, source.version_label].filter(Boolean).join(" · ") || source.source_id}
                      </p>
                    </div>
                    {source.kind === "web" && isNavigableHref(source.url) ? (
                      <a className="admin-cc-btn" href={source.url} target="_blank" rel="noopener noreferrer">打开链接</a>
                    ) : (
                      <button type="button" className="admin-cc-btn" onClick={() => onInspectSource(source)}>查看正文</button>
                    )}
                  </li>
                );
              })}
            </ul>

            {filteredSources.length > 8 && (
              <button type="button" className="admin-run-expand" onClick={() => setShowAllSources((v) => !v)}>
                {showAllSources ? "收起部分来源" : `展开其余 ${filteredSources.length - 8} 条查得来源`}
              </button>
            )}
          </div>
        </div>
      )}

      {run.public_answer && (
        <div className="admin-run-message admin-run-answer">
          <span className="admin-run-label"><CircleCheck size={14} />公开回答</span>
          <AdminAnswerText text={run.public_answer} />
        </div>
      )}

      {deliverables.length > 0 && (
        <div className="admin-run-message">
          <span className="admin-run-label"><FileText size={14} />生成交付</span>
          <ul className="admin-run-artifact-list">
            {deliverables.map((artifact) => (
              <li key={artifact.artifact_id} className="admin-run-artifact-row">
                <div>
                  <strong>{artifact.name}</strong>
                  <small>{artifact.media_type} · {formatBytes(artifact.size_bytes)}</small>
                </div>
                <button type="button" className="admin-row-action" disabled={downloadingKey !== null} onClick={() => onDownloadArtifact(run.run_id, artifact.artifact_id, artifact.name)}>
                  {downloadingKey === `art:${artifact.artifact_id}` ? <LoaderCircle className="admin-spin" size={13} /> : <Download size={13} />}
                  {downloadingKey === `art:${artifact.artifact_id}` ? "下载中…" : "下载"}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {usage}

      <dl className="admin-run-facts">
        {run.provider && <div><dt>服务商</dt><dd>{run.provider}</dd></div>}
        {run.model && <div><dt><Cpu size={13} />模型</dt><dd>{run.model}</dd></div>}
        {run.protocol && <div><dt>协议</dt><dd>{run.protocol}</dd></div>}
        {run.thinking_mode && <div><dt>思考</dt><dd>{run.thinking_mode}</dd></div>}
      </dl>
    </article>
  );
}
