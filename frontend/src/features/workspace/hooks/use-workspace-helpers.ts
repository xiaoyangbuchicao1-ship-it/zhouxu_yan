import { useEffect, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import type { QueryClient } from "@tanstack/react-query";
import { playCompletionSound } from "../../../shared/lib/completion-sound.ts";
import {
  ACTIVE_RUN_STATUSES,
  reconcileConversationTransitions,
  type PrevConversationRunState,
} from "../lib/conversation-activity.ts";
import type {
  Activity,
  Artifact,
  ClarificationQuestion,
  Conversation,
  ConversationDetail,
  ConversationMode,
  Material,
  ModelRunSnapshot,
  RunEnvelope,
  RunRecovery,
  RunStage,
  RunStatus,
  SourceReference,
  workbenchApi,
} from "../api/workbench-api.ts";
import type { ThinkingMode } from "../lib/thinking-modes.ts";

export interface PendingInputRequest {
  requestId: string;
  kind?: string;
  question: string;
  options: { value: string; label: string }[];
  questions?: ClarificationQuestion[];
  allowFreeText: boolean;
}

export interface PendingTurn {
  conversationId: string;
  runId?: string;
  mode: ConversationMode;
  question: string;
  answer: string;
  modelSnapshot?: ModelRunSnapshot | null;
  contextCompactionCount?: number;
  materials: Material[];
  updates: string[];
  activities: Activity[];
  stages?: RunStage[];
  observedAt?: number;
  activeElapsedMs?: number | null;
  wallElapsedMs?: number | null;
  sources: SourceReference[];
  artifacts: Artifact[];
  recovery: RunRecovery;
  state: "receiving" | "pausing" | "waiting" | "succeeded" | "failed" | "cancelled" | "paused";
  status: RunStatus;
  revision: number;
  createdAt?: string;
  error?: string;
  inputRequest?: PendingInputRequest;
}

export interface Upload {
  key: string;
  conversationId: string;
  file: File;
  error?: string;
}

export interface WorkspaceTaskContext {
  skillId?: string;
  caseId?: string;
  initialMode?: ConversationMode;
  defaultMode?: ConversationMode;
  defaultThinkingMode?: ThinkingMode;
  completionSoundEnabled?: boolean;
}

export const TERMINAL_RUN_STATUSES = new Set<RunStatus>(["succeeded", "failed", "cancelled", "paused"]);

export function stateForRunStatus(status: RunStatus): PendingTurn["state"] {
  if (status === "waiting_user") return "waiting";
  if (status === "pausing") return "pausing";
  if (status === "failed") return "failed";
  if (status === "cancelled") return "cancelled";
  if (status === "paused") return "paused";
  if (status === "succeeded") return "succeeded";
  return "receiving";
}

export function buildCardFromRun(
  conversationId: string,
  run: RunEnvelope,
  previous: PendingTurn | undefined,
  materials: Material[] | undefined,
  lastSeenSequence: number,
): PendingTurn {
  const recovery: RunRecovery = run.recovery || { mode: "none", can_continue: false, can_retry: false, message: null };
  const internalConfirmations = new Set([
    "已确认升级当前会话为工作模式，请继续执行并交付所需文件。",
    "保持聊天模式，直接输出完整文本正文。",
  ]);
  const answerUpdates = Object.values({
    ...((run.payload.facts.user_answers || {}) as Record<string, unknown>),
    ...run.answers,
  }).filter((v): v is string => typeof v === "string" && !internalConfirmations.has(v));

  return {
    conversationId,
    runId: run.run_id,
    mode: run.payload.mode || "chat",
    question: run.payload.text,
    revision: run.revision,
    answer:
      (run.last_sequence || 0) >= lastSeenSequence
        ? (run.output ?? run.partial_output ?? previous?.answer ?? "")
        : (previous?.answer || ""),
    modelSnapshot: run.payload.model_snapshot ?? previous?.modelSnapshot,
    contextCompactionCount: run.context_compaction_count,
    materials: [...new Map([...(previous?.materials || []), ...(materials || [])].map((m) => [m.id, m])).values()],
    updates: Array.from(new Set([...(run.continuation_guidance || []), ...answerUpdates])),
    activities: previous?.activities || [],
    stages: run.stages,
    observedAt: Date.now(),
    activeElapsedMs: run.active_elapsed_ms ?? previous?.activeElapsedMs,
    wallElapsedMs: run.wall_elapsed_ms ?? previous?.wallElapsedMs,
    sources: run.sources ?? previous?.sources ?? [],
    artifacts: run.artifacts ?? previous?.artifacts ?? [],
    recovery,
    status: run.status,
    state: stateForRunStatus(run.status),
    error: recovery.message || undefined,
    createdAt: run.created_at || previous?.createdAt,
    inputRequest: run.status === "waiting_user" ? previous?.inputRequest : undefined,
  };
}

export function useConversationUnreadSync(deps: {
  id: string | undefined;
  unreadKey: string;
  unreadChats: Record<string, "done" | "error" | "attention">;
  setUnreadChats: Dispatch<SetStateAction<Record<string, "done" | "error" | "attention">>>;
  historyConversations: Conversation[] | undefined;
  cards: Record<string, PendingTurn>;
  setCards: Dispatch<SetStateAction<Record<string, PendingTurn>>>;
  activeIdRef: MutableRefObject<string | undefined>;
  prevConvRunRef: MutableRefObject<Record<string, PrevConversationRunState>>;
  controllers: MutableRefObject<Record<string, AbortController>>;
  completionSoundEnabledRef: MutableRefObject<boolean>;
  client: QueryClient;
  scope: readonly unknown[];
}) {
  const {
    id, unreadKey, unreadChats, setUnreadChats, historyConversations, cards,
    setCards, activeIdRef, prevConvRunRef, controllers, completionSoundEnabledRef,
    client, scope,
  } = deps;

  useEffect(() => {
    try { sessionStorage.setItem(unreadKey, JSON.stringify(unreadChats)); } catch { /* ignore */ }
  }, [unreadKey, unreadChats]);

  useEffect(() => {
    const clearActiveUnread = () => {
      const currentId = activeIdRef.current;
      if (!currentId || (typeof document !== "undefined" && document.visibilityState !== "visible")) return;
      setUnreadChats((prev) => { if (!(currentId in prev)) return prev; const next = { ...prev }; delete next[currentId]; return next; });
    };
    clearActiveUnread();
    document.addEventListener("visibilitychange", clearActiveUnread);
    return () => document.removeEventListener("visibilitychange", clearActiveUnread);
  }, [id, activeIdRef, setUnreadChats]);

  useEffect(() => {
    if (!historyConversations) return;
    const isDocumentVisible = typeof document === "undefined" || document.visibilityState === "visible";
    const { nextPrevMap, newlyCompleted, invalidatedChatIds, staleCardRunIds } = reconcileConversationTransitions(
      historyConversations, cards, prevConvRunRef.current, activeIdRef.current, new Set(Object.keys(controllers.current)), isDocumentVisible,
    );
    prevConvRunRef.current = nextPrevMap;
    for (const convId of invalidatedChatIds) void client.invalidateQueries({ queryKey: [...scope, "chat", convId] });
    if (staleCardRunIds.length > 0) {
      setCards((current) => {
        let changed = false;
        const next = { ...current };
        for (const runId of staleCardRunIds) if (runId in next) { delete next[runId]; changed = true; }
        return changed ? next : current;
      });
    }
    if (newlyCompleted.length > 0) {
      setUnreadChats((prev) => { const next = { ...prev }; for (const item of newlyCompleted) next[item.convId] = item.kind; return next; });
      if (completionSoundEnabledRef.current) playCompletionSound();
    }
  }, [historyConversations, cards, client, scope, activeIdRef, prevConvRunRef, controllers, completionSoundEnabledRef, setCards, setUnreadChats]);
}

export function useConversationRuntimeSync(deps: {
  id: string | undefined;
  api: ReturnType<typeof workbenchApi>;
  turn: PendingTurn | null;
  detailData: ConversationDetail | undefined;
  cards: Record<string, PendingTurn>;
  setCards: Dispatch<SetStateAction<Record<string, PendingTurn>>>;
  setNotice: Dispatch<SetStateAction<string>>;
  sequences: MutableRefObject<Record<string, number>>;
  controllers: MutableRefObject<Record<string, AbortController>>;
  applyRun: (conversationId: string, run: RunEnvelope, materials?: Material[]) => Promise<void>;
  observe: (conversationId: string, runId: string) => void;
  report: (error: unknown) => void;
}) {
  const { id, api, turn, detailData, cards, setCards, setNotice, sequences, controllers, applyRun, observe, report } = deps;

  useEffect(() => {
    if (!id || !turn?.runId || !["running", "pausing"].includes(turn.status)) return;
    const controller = new AbortController();
    const runId = turn.runId;
    let pending = false;
    const timer = window.setInterval(async () => {
      if (pending) return;
      pending = true;
      try {
        const { run } = await api.run(runId, id, controller.signal);
        if (!controller.signal.aborted) await applyRun(id, run);
      } catch (error) {
        if (!controller.signal.aborted) report(error);
      } finally { pending = false; }
    }, 2000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [id, turn?.runId, turn?.status, api, applyRun, report]);

  useEffect(() => {
    setNotice("");
    if (!id) return;
    const controller = new AbortController();
    void api.snapshot(id, controller.signal).then(async ({ snapshot }) => {
      const activeStatuses = new Set<RunStatus>(["queued", "preparing", "running", "waiting_user", "pausing", "resuming", "retrying"]);
      const activeRuns = snapshot.runs.filter((r) => activeStatuses.has(r.status));
      const all = detailData?.linked_resources || [];
      for (const run of activeRuns) {
        if (controller.signal.aborted) return;
        sequences.current[run.run_id] = run.last_sequence || 0;
        await applyRun(id, run, all.filter((m) => run.payload.attached_material_ids?.includes(m.id)));
        if (run.status !== "waiting_user") observe(id, run.run_id);
      }
      if (activeRuns.length === 0 && !controller.signal.aborted) {
        setCards((current) => {
          const staleIds = Object.entries(current).filter(([, c]) => c.conversationId === id && ACTIVE_RUN_STATUSES.has(c.status)).map(([rid]) => rid);
          if (!staleIds.length) return current;
          const next = { ...current };
          for (const rid of staleIds) delete next[rid];
          return next;
        });
      }
      if (activeRuns.length === 0 && snapshot.runs.length > 0 && !controller.signal.aborted) {
        const latest = snapshot.runs[snapshot.runs.length - 1];
        if (latest.status === "paused" || (latest.status === "failed" && latest.recovery?.can_continue)) {
          sequences.current[latest.run_id] = latest.last_sequence || 0;
          await applyRun(id, latest, all.filter((m) => latest.payload.attached_material_ids?.includes(m.id)));
        }
      }
    }).catch((error) => { if (!controller.signal.aborted) report(error); });
    return () => { controller.abort(); Object.values(controllers.current).forEach((c) => c.abort()); controllers.current = {}; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, applyRun, id, observe, report]);

  useEffect(() => {
    setCards((current) => {
      const completed = (detailData?.messages ?? []).filter(
        (m) => m.role === "assistant" && m.status === "succeeded" && current[m.run_id!]?.status === "succeeded" && current[m.run_id!].answer === m.content,
      );
      if (!completed.length) return current;
      const next = { ...current };
      for (const m of completed) delete next[m.run_id!];
      return next;
    });
  }, [detailData, cards, setCards]);
}
