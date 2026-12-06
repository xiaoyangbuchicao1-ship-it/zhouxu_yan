import { useEffect, useRef, useState } from "react";
import { Check, Copy, FolderPlus } from "lucide-react";
import { motion, useReducedMotion } from "framer-motion";
import { useStreamingText } from "../../shared/hooks/use-streaming-text";
import { Modal } from "../../shared/workspace/Primitives";
import type { Message, Project } from "./api/workbench-api";
import { visibleAnswerActions } from "./lib/answer-actions";
import { modelLabel, modelSwitchText, type ModelSwitchEvent } from "./lib/model-selection";
import type { PendingTurn } from "./hooks/use-workspace";
import { RunProgress } from "./RunProgress";
import { DeliveryFiles } from "./DeliveryFiles";
import { shouldShowDeliveryFiles } from "./lib/delivery-visibility";
import { SourceSummary } from "./ResearchPanel";
import { Markdown } from "../../shared/workspace/PublicMarkdown";
import { ConversationInputRequest } from "./ConversationInputRequest";

export function ModelSwitchDivider({ event, pending = false }: { event: ModelSwitchEvent; pending?: boolean }) {
  const reduced = useReducedMotion();
  return (
    <motion.div
      className="ws-model-switch-event"
      role="status"
      aria-live="polite"
      data-model-switch-id={event.id}
      title={pending ? "下一条新消息使用此模型" : undefined}
      initial={{ opacity: 0, y: reduced ? 0 : 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: reduced ? 0 : 0.2 }}
    >
      <span aria-hidden="true" />
      <span>{modelSwitchText(event)}</span>
      <span aria-hidden="true" />
    </motion.div>
  );
}

export function ContextCompactionDivider() {
  const reduced = useReducedMotion();
  return (
    <motion.div
      className="ws-model-switch-event"
      role="status"
      aria-live="polite"
      initial={{ opacity: 0, y: reduced ? 0 : 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: reduced ? 0 : 0.2 }}
    >
      <span aria-hidden="true" />
      <span>已整理较早的对话，继续处理</span>
      <span aria-hidden="true" />
    </motion.div>
  );
}

const INTERNAL_ARTIFACT_MARKDOWN = /!?(\[[^\]]*\])\((?:\/api)?\/workspace\/runs\/[^\s)]+\/artifacts\/[^\s)]+\)/gi;
const INTERNAL_ARTIFACT_URL = /(?:\/api)?\/workspace\/runs\/[^\s<>]+\/artifacts\/[^\s<>]+/gi;
const INTERNAL_ARTIFACT_PATH_LINE =
  /^\s*(?:[-*+]\s+)?(?:PDF|Word|DOCX|Excel|文件)?\s*[:：]\s*(?:papers|work)\/[^\s]+\.(?:pdf|docx|docm|xlsx|xlsm|pptx|pptm|csv|txt|md|json)\s*$/i;

function visibleAnswerContent(content: string) {
  return content
    .split(/\r?\n/)
    .filter((line) => !INTERNAL_ARTIFACT_PATH_LINE.test(line))
    .map((line) => line.replace(INTERNAL_ARTIFACT_MARKDOWN, "$1").replace(INTERNAL_ARTIFACT_URL, "").trimEnd())
    .filter((line, index, lines) => line.trim() || (index > 0 && lines[index - 1].trim()))
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function StreamingAnswer({ text, live, onSource }: { text: string; live: boolean; onSource: (id: string) => void }) {
  const visible = useStreamingText(text, live);
  return (
    <div data-testid="stream-answer">
      <Markdown content={visibleAnswerContent(visible)} onSource={onSource} />
    </div>
  );
}

function MoveToProjectAction({
  conversationId,
  currentProjectId,
  projects,
  onAssign,
  onCreateAndAssign,
  onNotice,
}: {
  conversationId?: string;
  currentProjectId?: string | null;
  projects: Project[];
  onAssign: (projectId: string | null) => Promise<void>;
  onCreateAndAssign: (name: string) => Promise<void>;
  onNotice: (text: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [selectedId, setSelectedId] = useState(currentProjectId || "");
  const [newName, setNewName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (!conversationId) return null;

  function show() {
    setSelectedId(currentProjectId || projects[0]?.id || "");
    setNewName("");
    setError("");
    setOpen(true);
  }

  async function submit() {
    setBusy(true);
    setError("");
    try {
      const trimmedNew = newName.trim();
      if (trimmedNew) {
        await onCreateAndAssign(trimmedNew);
        onNotice(`已新建并归入项目「${trimmedNew}」。`);
      } else if (selectedId) {
        await onAssign(selectedId);
        const name = projects.find((p) => p.id === selectedId)?.name;
        onNotice(name ? `已归入项目「${name}」。` : "已归入所选项目。");
      } else {
        await onAssign(null);
        onNotice("已取消项目归属。");
      }
      setOpen(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : "归入项目未完成，请重试。");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button type="button" className="ws-text-button" onClick={show}>
        <FolderPlus size={15} /> 归入项目
      </button>
      <Modal
        open={open}
        onOpenChange={(value) => { if (!busy) setOpen(value); }}
        title="归入项目"
        description="将当前对话整理到对应的项目分组中。"
      >
        {error && <p role="alert" className="md-form-error">{error}</p>}
        <form className="md-form" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
          {projects.length > 0 && (
            <label>
              选择已有项目
              <select aria-label="选择项目" value={selectedId} onChange={(e) => setSelectedId(e.target.value)} disabled={Boolean(newName.trim())}>
                <option value="">不归入任何项目</option>
                {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
          )}
          <label>
            {projects.length > 0 ? "或新建项目分组" : "项目名称"}
            <input maxLength={80} value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="输入新项目名称（可选）" />
          </label>
          <button type="submit" className="ws-primary-button" disabled={busy || (!newName.trim() && !selectedId && !currentProjectId)}>
            {busy ? "保存中…" : "确认归入"}
          </button>
        </form>
      </Modal>
    </>
  );
}

export function ConversationAnswer({
  message,
  card,
  isLatest = false,
  onAnswerInputRequest,
  onNotice,
  uploading = false,
  onQuickContinue,
  onRetry,
  onOpenSources,
  conciseProcess = false,
  conversationId,
  currentProjectId,
  projects = [],
  onAssignProject,
  onCreateAndAssignProject,
}: {
  message: Message;
  card?: PendingTurn;
  isLatest?: boolean;
  onAnswerInputRequest: (choice: unknown) => Promise<void>;
  onNotice: (message: string) => void;
  uploading?: boolean;
  onQuickContinue?: () => void;
  onRetry?: () => void;
  onOpenSources: (sourceId?: string) => void;
  conciseProcess?: boolean;
  conversationId?: string;
  currentProjectId?: string | null;
  projects?: Project[];
  onAssignProject?: (projectId: string | null) => Promise<void>;
  onCreateAndAssignProject?: (name: string) => Promise<void>;
}) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const visibleContent = visibleAnswerContent(message.content);
  const actions = visibleAnswerActions({ ...message, content: visibleContent }, card?.status);
  const showBoundaryBanner = Boolean(isLatest && (message.status === "failed" || message.status === "paused"));
  const bannerCopy = (
    message.recovery?.message ||
    (message.status === "paused"
      ? "当前内容与工作区文件已保留。点击“继续”即可继续完成。"
      : "当前模型暂时未能完成本次生成，请换一种模型尝试。")
  ).replace(/可以继续处理。?$/, "点击“继续”即可继续完成。");
  const suggestSwitchModel = bannerCopy.includes("换一种模型") || bannerCopy.includes("切换其他模型");
  const showQuickContinueBtn = Boolean(
    showBoundaryBanner && !suggestSwitchModel && message.recovery?.can_continue && onQuickContinue,
  );
  useEffect(() => () => clearTimeout(timer.current), []);

  async function copy() {
    try {
      await navigator.clipboard.writeText(visibleContent);
      setCopied(true);
      clearTimeout(timer.current);
      timer.current = setTimeout(() => setCopied(false), 1800);
    } catch {
      onNotice("未能复制，请选择需要的文字后手动复制。");
    }
  }

  return (
    <article className="ws-answer" aria-busy={card?.state === "receiving"}>
      <div className="ws-answer-byline">
        <span className="ws-answer-mark" aria-hidden="true">Z.</span>
        <span>舟序</span>
        {message.model_snapshot && <span className="ws-answer-model" title="本次任务使用的模型">{modelLabel(message.model_snapshot.profile_id)}</span>}
      </div>
      <RunProgress
        activities={message.activity}
        stages={message.stages}
        status={message.status}
        elapsedMs={message.active_elapsed_ms}
        wallElapsedMs={message.wall_elapsed_ms}
        live={card?.state === "receiving"}
        observedAt={card?.observedAt}
        concise={conciseProcess}
      />
      {message.status === "paused" && message.content && <span className="ws-incomplete-label">未完成 · 已保留正文</span>}
      <StreamingAnswer text={message.content} live={card?.state === "receiving"} onSource={onOpenSources} />
      <SourceSummary sources={message.sources} onOpen={onOpenSources} />
      {shouldShowDeliveryFiles(card?.status ?? message.status) && (
        <DeliveryFiles runId={message.run_id || undefined} />
      )}
      {card?.state === "waiting" && (
        <ConversationInputRequest
          inputRequest={card.inputRequest}
          uploading={uploading}
          onAnswer={onAnswerInputRequest}
          onRetry={onRetry}
        />
      )}
      {message.status === "pausing" && <div className="ws-run-status" role="status">正在保存当前进度，请稍候…</div>}
      {showBoundaryBanner && (
        <div className="ws-continue-banner" role="status">
          <span className="ws-continue-dot" aria-hidden="true" />
          <p className="ws-continue-copy">{bannerCopy}</p>
          {showQuickContinueBtn && (
            <button type="button" className="ws-continue-btn" disabled={uploading} onClick={onQuickContinue}>
              继续
            </button>
          )}
        </div>
      )}
      {actions.answer && (
        <div className="ws-answer-tools">
          <div className="ws-answer-action-group ws-answer-action-group-secondary" aria-label="回答操作">
              <button className="ws-text-button" onClick={() => void copy()}>
                {copied ? <Check size={15} /> : <Copy size={15} />}
                {copied ? "已复制" : "复制回答"}
              </button>
              {onAssignProject && onCreateAndAssignProject && (
                <MoveToProjectAction
                  conversationId={conversationId}
                  currentProjectId={currentProjectId}
                  projects={projects}
                  onAssign={onAssignProject}
                  onCreateAndAssign={onCreateAndAssignProject}
                  onNotice={onNotice}
                />
              )}
            </div>
        </div>
      )}
    </article>
  );
}
