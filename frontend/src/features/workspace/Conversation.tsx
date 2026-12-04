import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { BookOpen, FileText, Paperclip, Scale, Search } from "lucide-react";
import type { UserPromptCommand } from "../../shared/api/account-settings-api";
import { skillDisplayName } from "../../shared/lib/skill-catalog";
import { LoadError, Loading } from "../../shared/workspace/Primitives";
import type { MaritimeSkill } from "../maritime/api/maritime-api";
import { mergeRunMessages, type Message } from "./api/workbench-api";
import type { PendingTurn, useWorkspace } from "./hooks/use-workspace";
import { effectiveModelSwitches } from "./lib/model-selection";
import { MaterialCards } from "./MaterialCards";
import { ContextCompactionDivider, ConversationAnswer, ModelSwitchDivider } from "./ConversationAnswer";
import { ConversationComposer } from "./ConversationComposer";

type Workspace = ReturnType<typeof useWorkspace>;

function cardMessage(card: PendingTurn, role: Message["role"], persisted?: Message): Message {
  return {
    ...persisted,
    id: `${card.runId}:${role}`,
    role,
    run_id: card.runId,
    created_at: card.createdAt ?? persisted?.created_at ?? "",
    content: role === "user" ? card.question : card.answer,
    model_snapshot: card.modelSnapshot,
    context_compaction_count: card.contextCompactionCount,
    materials: card.materials,
    updates: card.updates,
    status: card.status,
    recovery: card.recovery,
    activity: card.activities,
    stages: card.stages,
    active_elapsed_ms: card.activeElapsedMs,
    wall_elapsed_ms: card.wallElapsedMs,
    sources: card.sources,
    artifacts: card.artifacts,
  };
}

const WELCOME_SCENARIOS = [
  {
    key: "maritime-legal-research",
    skillId: "maritime-legal-research",
    title: "海事条文检索",
    desc: "核对现行与历史海商法条及出处",
    mode: "chat" as const,
    icon: Scale,
    prompt: "请检索并核对与以下海商法律问题相关的现行或历史条文、适用条件与规范出处：\n\n",
  },
  {
    key: "maritime-case-research",
    skillId: "maritime-case-research",
    title: "海事案例检索",
    desc: "检索相似海事判决与法院认定",
    mode: "chat" as const,
    icon: BookOpen,
    prompt: "请检索与以下海事案情相近的参考判决并读取原文，区分当事人主张与法院认定：\n\n",
  },
  {
    key: "maritime-paper-research",
    skillId: "maritime-paper-research",
    title: "海事论文检索",
    desc: "检索已核验文献观点与期刊页码",
    mode: "chat" as const,
    icon: Search,
    prompt: "请检索以下选题相关的已核验海事法学论文，提炼学者核心观点并列出规范出处：\n\n",
  },
  {
    key: "csl-law-paper-generator",
    skillId: "csl-law-paper-generator",
    title: "海事论文写作",
    desc: "检索依据撰稿并编出 PDF 与 Word",
    mode: "work" as const,
    icon: FileText,
    prompt: "请围绕以下海事法学选题检索法规与文献依据，撰稿并编译生成 PDF 与 Word 文档：\n\n",
  },
];

export default function Conversation({
  ws,
  id,
  openMaterials,
  openSources,
  commands = [],
  conciseProcess = false,
  activeSkill = null,
  onClearSkill,
  onSelectWelcomeSkill,
  onClearProjectFilter,
}: {
  ws: Workspace;
  id?: string;
  openMaterials: () => void;
  openSources: (runId?: string, sourceId?: string) => void;
  commands?: UserPromptCommand[];
  conciseProcess?: boolean;
  activeSkill?: MaritimeSkill | null;
  onClearSkill?: () => void;
  onSelectWelcomeSkill?: (skillId: string, prompt: string, mode: "chat" | "work") => void;
  onClearProjectFilter?: () => void;
}) {
  const reduced = useReducedMotion();
  const reader = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const atEnd = useRef(true);
  const previousId = useRef(id);
  const [showLatest, setShowLatest] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const dragDepth = useRef(0);

  const detail = ws.detail.data;
  const cardsByRun = new Map(ws.visibleRuns.map((card) => [card.runId, card]));
  const messages = mergeRunMessages(detail?.messages ?? [], ws.suppressedRunIds).flatMap((message) => {
    const card = cardsByRun.get(message.run_id);
    if (!card) return [message];
    if (card.status === "queued" || message.role === "assistant") return [];
    return [cardMessage(card, "user", message), cardMessage(card, "assistant")];
  });
  const persistedRuns = new Set(detail?.messages.map((m) => m.run_id));
  for (const card of ws.visibleRuns) {
    if (card.status !== "queued" && !persistedRuns.has(card.runId)) {
      messages.push(cardMessage(card, "user"), cardMessage(card, "assistant"));
    }
  }
  const modelSwitches = effectiveModelSwitches(messages, id || "new");

  const turn = ws.turn?.conversationId === id ? ws.turn : null;
  const receiving = turn?.status === "running";
  const continuationMode = Boolean(turn && (turn.status === "paused" || (turn.status === "failed" && turn.recovery.can_continue)));
  const empty = !detail?.messages.length && !turn;
  const uploading = ws.uploadBusy;
  const projectList = ws.projects.data?.projects || [];
  const activeProjectId = detail?.conversation.project_id ?? (!id ? ws.projectFilter : null);
  const activeProject = projectList.find((p) => p.id === activeProjectId) || null;

  async function assignProject(projectId: string | null) {
    if (!id) return;
    await ws.act(async () => {
      if (projectId) await ws.api.move(id, projectId);
      else if (detail?.conversation.project_id) await ws.api.move(id, detail.conversation.project_id, true);
    });
  }

  async function createAndAssignProject(name: string) {
    if (!id) return;
    await ws.act(async () => {
      const created = await ws.api.createProject(name);
      await ws.api.move(id, created.id);
    });
  }

  const scrollLatest = useCallback(
    (smooth = false) => {
      const el = reader.current;
      if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth && !reduced ? "smooth" : "instant" });
      atEnd.current = true;
      setShowLatest(false);
    },
    [reduced],
  );

  useEffect(() => {
    if (previousId.current !== id) {
      atEnd.current = true;
      previousId.current = id;
    }
    if (atEnd.current) {
      const frame = requestAnimationFrame(() => { if (atEnd.current) scrollLatest(); });
      return () => cancelAnimationFrame(frame);
    }
  }, [id, detail?.messages.length, turn?.answer, turn?.activities.length, scrollLatest]);

  useEffect(() => {
    const el = input.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 168)}px`;
    }
  }, [ws.draft, id]);

  useEffect(() => {
    if (!reader.current || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => { if (atEnd.current) scrollLatest(); });
    const content = reader.current.firstElementChild;
    if (content) observer.observe(content);
    return () => observer.disconnect();
  }, [empty, id, ws.detail.isPending, scrollLatest]);

  if (id && ws.detail.isPending && !turn) return <div className="ws-center-state"><Loading label="正在打开对话…" /></div>;
  if (id && ws.detail.isError) return <div className="ws-center-state"><LoadError label={ws.detail.error.message} retry={() => void ws.detail.refetch()} /></div>;

  return (
    <div
      className={`ws-conversation ${empty ? "is-empty" : ""} ${ws.conversationMode === "work" ? "is-work" : ""} ${dragOver ? "is-dragging" : ""}`}
      onDragEnter={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); dragDepth.current++; setDragOver(true); } }}
      onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) e.preventDefault(); }}
      onDragLeave={(e) => { e.preventDefault(); dragDepth.current--; if (dragDepth.current <= 0) setDragOver(false); }}
      onDrop={(e) => { e.preventDefault(); dragDepth.current = 0; setDragOver(false); void ws.uploadFiles(Array.from(e.dataTransfer.files)); }}
    >
      <AnimatePresence>
        {dragOver && (
          <motion.div className="ws-drop-target" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}>
            <Paperclip size={28} /><span>松开，添加到当前对话</span>
          </motion.div>
        )}
      </AnimatePresence>
      <div
        className="ws-reader"
        ref={reader}
        tabIndex={0}
        aria-label="对话内容"
        onWheel={(event) => { if (event.deltaY < 0) atEnd.current = false; }}
        onTouchMove={() => { atEnd.current = false; }}
        onScroll={() => {
          const el = reader.current;
          if (el) {
            atEnd.current = el.scrollHeight - el.scrollTop - el.clientHeight < 90;
            setShowLatest(!atEnd.current);
          }
        }}
      >
        <div className="ws-message-column">
          <AnimatePresence mode="popLayout">
            {empty ? (
              <motion.div
                key="welcome"
                className="ws-welcome"
                initial={{ opacity: 0, transform: reduced ? "none" : "translateY(8px)" }}
                animate={{ opacity: 1, transform: "none" }}
                exit={{ opacity: 0, filter: reduced ? "none" : "blur(3px)", transition: { duration: 0.12 } }}
                transition={{ duration: 0.28 }}
              >
                <h1>
                  {activeProject && !id
                    ? activeProject.name
                    : ws.conversationMode === "work"
                      ? "今天要完成哪件工作？"
                      : "今天，先理清哪件事？"}
                </h1>
                <p>
                  {activeSkill
                    ? `已挂载「${skillDisplayName(activeSkill)}」，直接输入问题即可在${(activeSkill.mode_scope || ws.conversationMode) === "work" ? "工作" : "聊天"}模式下运行。`
                    : activeProject && !id
                      ? "在这个项目中直接开始提问，或从左侧文件夹选择已有对话。"
                      : ws.conversationMode === "work"
                        ? <><span>描述要交付的结果，或添加</span><wbr /><span>合同、提单与往来材料。</span></>
                        : <><span>描述问题，或添加</span><wbr /><span>合同、提单与往来材料。</span></>}
                </p>
                <div className="ws-welcome-cards" role="list" aria-label="常用海事任务模板">
                  {WELCOME_SCENARIOS.map((item) => {
                    const Icon = item.icon;
                    return (
                      <button
                        key={item.key}
                        type="button"
                        className="ws-welcome-card"
                        onClick={() => {
                          if (onSelectWelcomeSkill) onSelectWelcomeSkill(item.skillId, item.prompt, item.mode);
                          else {
                            ws.setDraft(item.prompt);
                            if (!id && ws.conversationMode !== item.mode) ws.setConversationMode(item.mode);
                          }
                          requestAnimationFrame(() => input.current?.focus());
                        }}
                      >
                        <span className="ws-welcome-card-icon" aria-hidden="true"><Icon size={16} /></span>
                        <span className="ws-welcome-card-body"><strong>{item.title}</strong><small>{item.desc}</small></span>
                      </button>
                    );
                  })}
                </div>
              </motion.div>
            ) : (
              <motion.div key="thread" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.18 }}>
                {messages.map((message) => (
                  <Fragment key={message.run_id ? `${message.run_id}:${message.role}` : message.id}>
                    {modelSwitches.has(message.id) && <ModelSwitchDivider event={modelSwitches.get(message.id)!} />}
                    {message.role === "assistant" && (message.context_compaction_count ?? 0) > 0 && <ContextCompactionDivider />}
                    {message.role === "user" ? (
                      <article className="ws-question" key={message.run_id ? `${message.run_id}:user` : message.id}>
                        <div>{message.content}</div>
                        <MaterialCards materials={message.materials} />
                        {message.updates?.map((text, index) => (
                          <div className="ws-user-update" key={index}><small>补充要求</small><p>{text}</p></div>
                        ))}
                      </article>
                    ) : (
                      <ConversationAnswer
                        key={message.run_id ? `${message.run_id}:assistant` : message.id}
                        message={message}
                        card={cardsByRun.get(message.run_id)}
                        onAnswerInputRequest={(choice) => ws.answerInputRequest(choice, message.run_id || undefined)}
                        onNotice={ws.setNotice}
                        onContinue={() => void ws.continueRun(message.run_id || undefined)}
                        uploading={uploading}
                        onRetry={() => void ws.retryTurn(message.run_id || undefined)}
                        onOpenSources={(sourceId) => openSources(message.run_id ?? undefined, sourceId)}
                        conciseProcess={conciseProcess}
                        conversationId={id}
                        currentProjectId={activeProjectId}
                        projects={projectList}
                        onAssignProject={assignProject}
                        onCreateAndAssignProject={createAndAssignProject}
                      />
                    )}
                  </Fragment>
                ))}
              </motion.div>
            )}
          </AnimatePresence>
          {ws.pendingModelSwitch && <ModelSwitchDivider event={ws.pendingModelSwitch} pending />}
          <div className="ws-reader-end" />
        </div>
      </div>
      <ConversationComposer
        ws={ws}
        id={id}
        empty={empty}
        showLatest={showLatest}
        scrollLatest={scrollLatest}
        atEnd={atEnd}
        input={input}
        fileInput={fileInput}
        turn={turn}
        receiving={receiving}
        continuationMode={continuationMode}
        commands={commands}
        activeSkill={activeSkill}
        activeProject={activeProject}
        onClearSkill={onClearSkill}
        onClearProjectFilter={onClearProjectFilter}
        openMaterials={openMaterials}
      />
    </div>
  );
}
