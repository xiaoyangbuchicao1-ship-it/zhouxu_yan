import { useState, type MutableRefObject, type RefObject } from "react";
import { ArrowDown, ArrowUp, ArrowUpRight, FileText, Folder, Library, Paperclip, Sparkles, Square, X } from "lucide-react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import type { UserPromptCommand } from "../../shared/api/account-settings-api";
import { skillDisplayName } from "../../shared/lib/skill-catalog";
import { ActivityIndicator } from "../../shared/workspace/ActivityIndicator";
import { IconButton, Menu, MenuItem } from "../../shared/workspace/Primitives";
import type { MaritimeSkill } from "../maritime/api/maritime-api";
import type { Project } from "./api/workbench-api";
import type { PendingTurn, Upload, useWorkspace } from "./hooks/use-workspace";
import { KeyCaps } from "./KeyCaps";
import { MaterialDescription } from "./MaterialCards";
import { ModelSelect } from "./ModelSelect";
import { ThinkingModeSelect } from "./ThinkingModeSelect";
import { matchPromptCommands } from "./lib/workspace-commands";

type Workspace = ReturnType<typeof useWorkspace>;

export function ConversationComposer({
  ws,
  id,
  empty,
  showLatest,
  scrollLatest,
  atEnd,
  input,
  fileInput,
  turn,
  receiving,
  continuationMode,
  commands,
  activeSkill,
  activeProject,
  onClearSkill,
  onClearProjectFilter,
  openMaterials,
}: {
  ws: Workspace;
  id?: string;
  empty: boolean;
  showLatest: boolean;
  scrollLatest: (smooth?: boolean) => void;
  atEnd: MutableRefObject<boolean>;
  input: RefObject<HTMLTextAreaElement>;
  fileInput: RefObject<HTMLInputElement>;
  turn: PendingTurn | null;
  receiving: boolean;
  continuationMode: boolean;
  commands: UserPromptCommand[];
  activeSkill: MaritimeSkill | null;
  activeProject: Project | null;
  onClearSkill?: () => void;
  onClearProjectFilter?: () => void;
  openMaterials: () => void;
}) {
  const reduced = useReducedMotion();
  const [slashIndex, setSlashIndex] = useState(0);
  const [slashDismissedDraft, setSlashDismissedDraft] = useState<string | null>(null);
  const detail = ws.detail.data;
  const materials = ws.draftMaterials;
  const uploads: Upload[] = ws.uploads.filter((u) => u.conversationId === id);
  const uploading = ws.uploadBusy;
  const selectedModel = ws.modelCatalog?.groups.flatMap((g) => g.models).find((m) => m.profile_id === ws.modelProfileId && m.available);
  const slashMatches = receiving ? [] : matchPromptCommands(ws.draft, commands);
  const showSlashMenu = slashMatches.length > 0 && slashDismissedDraft !== ws.draft;
  const activeSlashIndex = slashMatches.length ? Math.min(slashIndex, slashMatches.length - 1) : 0;

  function applySlashCommand(cmd: UserPromptCommand) {
    ws.setDraft(cmd.content);
    setSlashDismissedDraft(null);
    if (!id && cmd.mode_hint && ws.conversationMode !== cmd.mode_hint) ws.setConversationMode(cmd.mode_hint);
    requestAnimationFrame(() => input.current?.focus());
  }

  return (
    <div className="ws-composer-zone">
      <AnimatePresence>
        {!empty && showLatest && (
          <motion.button
            className="ws-latest"
            onClick={() => scrollLatest(true)}
            initial={{ opacity: 0, transform: "translateY(6px)" }}
            animate={{ opacity: 1, transform: "translateY(0)" }}
            exit={{ opacity: 0 }}
          >
            <ArrowDown size={15} />
            回到最新
          </motion.button>
        )}
      </AnimatePresence>
      <motion.div layout="position" transition={{ type: "spring", stiffness: 400, damping: 40 }} className="ws-composer-wrap">
        <AnimatePresence initial={false} mode="popLayout">
          {ws.queuedRuns.map((card) => (
            <motion.div
              key={card.runId}
              layout
              className="ws-queued-message"
              initial={reduced ? { opacity: 0 } : { opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={reduced ? { opacity: 0 } : { opacity: 0, y: -4 }}
              transition={{ duration: 0.18, ease: [0.23, 1, 0.32, 1] }}
            >
              <span className="ws-queued-mark" aria-hidden="true" />
              <div className="ws-queued-copy">
                <span className="ws-queued-label">排队中</span>
                <span className="ws-queued-text" title={card.question}>{card.question}</span>
                {card.materials.length > 0 && <span className="ws-queued-meta">已附 {card.materials.length} 份资料</span>}
              </div>
              {turn?.status === "running" && (
                <button
                  type="button"
                  className="ws-queued-guide"
                  onClick={() => void ws.steerQueued(card.runId)}
                  aria-label={`引导当前任务处理：${card.question}`}
                >
                  引导 <ArrowUpRight size={14} aria-hidden="true" />
                </button>
              )}
            </motion.div>
          ))}
        </AnimatePresence>
        {showSlashMenu && (
          <div className="ws-slash-menu" role="listbox" aria-label="快捷指令列表" data-testid="slash-command-menu">
            {slashMatches.map((cmd, idx) => (
              <button
                key={cmd.id}
                type="button"
                role="option"
                aria-selected={idx === activeSlashIndex}
                className={`ws-slash-item ${idx === activeSlashIndex ? "is-active" : ""}`}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => applySlashCommand(cmd)}
              >
                <span className="ws-slash-trigger">/{cmd.trigger}</span>
                <span className="ws-slash-title">{cmd.title}</span>
                {cmd.mode_hint && <span className="ws-slash-mode">{cmd.mode_hint === "work" ? "工作" : "聊天"}</span>}
              </button>
            ))}
          </div>
        )}
        <form
          className="ws-composer"
          onSubmit={(e) => {
            e.preventDefault();
            atEnd.current = true;
            void ws.send();
          }}
        >
          {(activeSkill || (activeProject && !id)) && (
            <div className="ws-composer-context-bar" data-testid="composer-context-bar">
              {activeSkill && (
                <div className="ws-context-pill is-skill" data-testid="mounted-skill-pill">
                  <Sparkles size={13} className="ws-context-icon" aria-hidden="true" />
                  <span>当前技能：{skillDisplayName(activeSkill)}</span>
                  {activeSkill.starter_prompt && !ws.draft.trim() && (
                    <>
                      <span className="ws-context-divider" aria-hidden="true" />
                      <button
                        type="button"
                        className="ws-context-fill"
                        onClick={() => {
                          ws.setDraft(activeSkill.starter_prompt || "");
                          requestAnimationFrame(() => input.current?.focus());
                        }}
                      >
                        插入示例提问
                      </button>
                    </>
                  )}
                  {onClearSkill && (
                    <button type="button" className="ws-context-remove" aria-label="取消使用当前技能" onClick={onClearSkill}>
                      <X size={13} />
                    </button>
                  )}
                </div>
              )}
              {activeProject && !id && (
                <div className="ws-context-pill is-project" data-testid="mounted-project-pill">
                  <Folder size={13} aria-hidden="true" />
                  <span>归入项目：{activeProject.name}</span>
                  {onClearProjectFilter && (
                    <button type="button" className="ws-context-remove" aria-label="退出项目分组" onClick={onClearProjectFilter}>
                      <X size={13} />
                    </button>
                  )}
                </div>
              )}
            </div>
          )}
          <AnimatePresence initial={false}>
            {(materials.length > 0 || uploads.length > 0) && (
              <motion.div
                className="ws-attachment-list"
                initial={{ height: 0, opacity: 0 }}
                animate={{ height: "auto", opacity: 1 }}
                exit={{ height: 0, opacity: 0 }}
                transition={{ duration: 0.18 }}
              >
                {materials.map((m) => (
                  <motion.div layout key={m.id} className={`ws-attachment ${m.issue ? "has-issue" : ""}`}>
                    <FileText size={17} />
                    <div>
                      <strong title={m.filename}>{m.filename}</strong>
                      <span title={m.issue || undefined}><MaterialDescription material={m} />{m.issue ? ` · ${m.issue}` : ""}</span>
                    </div>
                    <IconButton label={`移除 ${m.filename}`} disabled={false} onClick={() => void ws.removeDraftMaterial(m)}>
                      <X size={14} />
                    </IconButton>
                  </motion.div>
                ))}
                {uploads.map((u) => (
                  <motion.div layout key={u.key} className={`ws-attachment ${u.error ? "has-issue" : ""}`}>
                    {u.error ? <FileText size={17} /> : <ActivityIndicator size={17} />}
                    <div>
                      <strong>{u.file.name}</strong>
                      <span>{u.error || "正在上传…"}</span>
                    </div>
                    {u.error && (
                      <>
                        <button type="button" className="ws-text-button" onClick={() => void ws.uploadOne(u)}>重试</button>
                        <IconButton label={`移除 ${u.file.name}`} onClick={() => ws.dismissUpload(u.key)}><X size={14} /></IconButton>
                      </>
                    )}
                  </motion.div>
                ))}
              </motion.div>
            )}
          </AnimatePresence>
          <label className="ws-sr-only" htmlFor="workspace-question">你的问题</label>
          <textarea
            id="workspace-question"
            ref={input}
            value={ws.draft}
            onChange={(e) => {
              setSlashIndex(0);
              if (slashDismissedDraft !== null) setSlashDismissedDraft(null);
              ws.setDraft(e.target.value);
            }}
            placeholder={
              continuationMode
                ? "补充继续要求（将接着当前任务处理）"
                : activeSkill
                  ? `结合「${skillDisplayName(activeSkill)}」描述问题或粘贴材料…`
                  : ws.conversationMode === "work"
                    ? "描述要完成的工作和希望得到的文件，输入 / 调用指令。"
                    : "描述问题或粘贴材料，输入 / 调用指令。"
            }
            rows={2}
            maxLength={50000}
            onKeyDown={(e) => {
              if (showSlashMenu) {
                if (e.key === "ArrowDown") { e.preventDefault(); setSlashIndex((i) => (i + 1) % slashMatches.length); return; }
                if (e.key === "ArrowUp") { e.preventDefault(); setSlashIndex((i) => (i - 1 + slashMatches.length) % slashMatches.length); return; }
                if (e.key === "Escape") { e.preventDefault(); setSlashDismissedDraft(ws.draft); return; }
                if ((e.key === "Enter" || e.key === "Tab") && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  const picked = slashMatches[activeSlashIndex];
                  if (picked) applySlashCommand(picked);
                  return;
                }
              }
              if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                atEnd.current = true;
                void ws.send();
              }
            }}
          />
          <div className="ws-composer-toolbar">
            <div className="ws-composer-actions">
              <Menu align="start" trigger={<IconButton label="添加材料"><Paperclip size={19} /></IconButton>}>
                <MenuItem onSelect={() => fileInput.current?.click()}><Paperclip size={16} /> 上传本轮附件</MenuItem>
                <MenuItem onSelect={openMaterials}><Library size={16} /> 从资料库选择</MenuItem>
              </Menu>
              <ModelSelect catalog={ws.modelCatalog} value={ws.modelProfileId} onChange={ws.setModelProfile} />
              {selectedModel && <ThinkingModeSelect value={ws.thinkingMode} modes={selectedModel.thinking_modes} onChange={ws.setThinkingMode} />}
            </div>
            {receiving && (
              <button type="button" className="ws-stop" aria-label="暂停回答" onClick={ws.pause} title="暂停当前运行并保存检查点">
                <Square size={13} /> 暂停
              </button>
            )}
            <button className="ws-send" type="submit" aria-label="发送问题" disabled={!ws.draft.trim() || uploading || ws.turn?.state === "pausing"}>
              <ArrowUp size={20} />
            </button>
          </div>
          <input
            ref={fileInput}
            type="file"
            multiple
            className="ws-sr-only"
            tabIndex={-1}
            aria-label="上传本轮附件"
            onChange={(e) => {
              void ws.uploadFiles(Array.from(e.target.files || []));
              e.target.value = "";
            }}
          />
        </form>
        <p className="ws-disclaimer"><span>输入 <KeyCaps keys={["/"]} /> 调用指令 · <KeyCaps keys={["mod", "K"]} /> 搜索会话</span></p>
      </motion.div>
    </div>
  );
}
