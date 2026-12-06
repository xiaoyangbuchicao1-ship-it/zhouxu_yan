import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { saveSession, type AuthSession } from "../../../shared/auth/auth-session.ts";
import { createClientRequestId } from "../../../shared/lib/client-request-id.ts";
import { readThinkingMode, type ThinkingMode } from "../lib/thinking-modes.ts";
import { conversationTitle, isUntitledConversation } from "../lib/conversation-title.ts";
import { modelLabel, type ModelSwitchEvent } from "../lib/model-selection.ts";
import { mergeProgressActivity } from "../lib/run-progress.ts";
import {
  ACTIVE_RUN_STATUSES,
  computeConversationActivity,
  isCardStaleAgainstServer,
  type ConversationActivityState,
  type PrevConversationRunState,
} from "../lib/conversation-activity.ts";
import {
  acceptStreamSequence,
  workbenchApi,
  WorkbenchError,
  type Conversation,
  type ConversationDetail,
  type ConversationMode,
  type Material,
  type ModelCatalog,
  type ModelProfile,
  type RunEnvelope,
  type TaskContextFacts,
} from "../api/workbench-api.ts";
import {
  buildCardFromRun,
  TERMINAL_RUN_STATUSES,
  useConversationRuntimeSync,
  useConversationUnreadSync,
  type PendingTurn,
  type Upload,
  type WorkspaceTaskContext,
} from "./use-workspace-helpers.ts";
import { useWorkspaceActions } from "./use-workspace-actions.ts";

export type { ConversationActivityState, PendingTurn, Upload, WorkspaceTaskContext };

export function useWorkspace(session: AuthSession, id?: string, taskContext: WorkspaceTaskContext = {}) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const [lifetime, setLifetime] = useState(() => new AbortController());
  const api = useMemo(() => workbenchApi(session.session.token, lifetime.signal), [session.session.token, lifetime]);
  const scope = useMemo(() => ["workbench", session.account.id], [session.account.id]);
  const attachmentKey = `zhouxu.attachments.v1.${session.account.id}`;
  const thinkingKey = `zhouxu.thinking.v1.${session.account.id}`;
  const modelKey = `zhouxu.model.v1.${session.account.id}`;
  const suppressedRunsKey = `zhouxu.suppressed-runs.v1.${session.account.id}`;
  const unreadKey = `zhouxu.unread-chats.v1.${session.account.id}`;

  const [thinkingMode, updateThinkingMode] = useState<ThinkingMode>(() => readThinkingMode(thinkingKey));
  const [unreadChats, setUnreadChats] = useState<Record<string, "done" | "error" | "attention">>(() => {
    try {
      const raw = JSON.parse(sessionStorage.getItem(unreadKey) || "{}");
      return raw && typeof raw === "object" ? raw : {};
    } catch { return {}; }
  });
  const completionSoundEnabledRef = useRef(taskContext.completionSoundEnabled !== false);
  completionSoundEnabledRef.current = taskContext.completionSoundEnabled !== false;
  const activeIdRef = useRef(id);
  activeIdRef.current = id;
  const prevConvRunRef = useRef<Record<string, PrevConversationRunState>>({});
  const [modelProfileId, setModelProfileId] = useState(() => sessionStorage.getItem(modelKey) || "");
  const [modelSwitchEvents, setModelSwitchEvents] = useState<Record<string, ModelSwitchEvent>>({});
  const [draftConversationMode, setDraftConversationMode] = useState<ConversationMode>(taskContext.initialMode || taskContext.defaultMode || "chat");
  const setThinkingMode = useCallback((mode: ThinkingMode) => {
    updateThinkingMode(mode);
    try { sessionStorage.setItem(thinkingKey, mode); } catch { /* Keep the in-memory choice. */ }
  }, [thinkingKey]);

  const [notice, setNotice] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [attachments, setAttachments] = useState<Record<string, Material[]>>(() => {
    try { return JSON.parse(sessionStorage.getItem(attachmentKey) || "{}"); } catch { return {}; }
  });
  const [cards, setCards] = useState<Record<string, PendingTurn>>({});
  const cardsRef = useRef(cards);
  cardsRef.current = cards;
  const [suppressedRunIds, setSuppressedRunIds] = useState<string[]>(() => {
    try {
      const value = JSON.parse(sessionStorage.getItem(suppressedRunsKey) || "[]");
      return Array.isArray(value) ? value.filter((runId): runId is string => typeof runId === "string") : [];
    } catch { return []; }
  });
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [preparing, setPreparing] = useState(false);
  const [projectFilter, setProjectFilter] = useState<string | null>(null);
  const taskFacts = useMemo<TaskContextFacts>(() => ({
    ...(taskContext.skillId ? { skill_id: taskContext.skillId } : {}),
    ...(taskContext.caseId ? { case_id: taskContext.caseId } : {}),
  }), [taskContext.caseId, taskContext.skillId]);
  const controllers = useRef<Record<string, AbortController>>({});
  const streamConversations = useRef<Record<string, string>>({});
  const sequences = useRef<Record<string, number>>({});
  const submitLock = useRef(false);
  const creation = useRef<Promise<string>>();
  const naming = useRef(new Set<string>());

  const projects = useQuery({ queryKey: [...scope, "projects"], queryFn: () => api.projects(), retry: false });
  const history = useQuery({
    queryKey: [...scope, "history"],
    queryFn: ({ signal }) => api.conversations(signal),
    retry: false,
    refetchInterval: (query) => {
      const list: Conversation[] = query.state.data?.conversations ?? [];
      const byChat = new Map<string, Conversation>(list.map((c) => [c.id, c]));
      const activeStreams = new Set(Object.keys(controllers.current));
      const nowMs = Date.now();
      const hasServerActive = list.some((c) => (c.active_run_count ?? 0) > 0 || (c.latest_run_status ? ACTIVE_RUN_STATUSES.has(c.latest_run_status) : false));
      const hasLocalActive = Object.values(cardsRef.current).some(
        (c) => ACTIVE_RUN_STATUSES.has(c.status) && !isCardStaleAgainstServer(c, byChat.get(c.conversationId), activeIdRef.current, activeStreams, nowMs),
      );
      return hasServerActive || hasLocalActive ? 3000 : false;
    },
  });
  const resources = useQuery({ queryKey: [...scope, "resources"], queryFn: ({ signal }) => api.resources(signal), retry: false });
  const modelCatalog = useQuery<ModelCatalog>({ queryKey: [...scope, "models"], queryFn: ({ signal }) => api.models(signal), retry: false });
  const detail = useQuery({ queryKey: [...scope, "chat", id], queryFn: ({ signal }) => api.detail(id!, signal), enabled: Boolean(id), retry: false });
  const conversationMode: ConversationMode = detail.data?.conversation.mode || (id ? "chat" : draftConversationMode);

  const setModelProfile = useCallback((profile: ModelProfile, announce = true) => {
    const previousId = modelProfileId;
    setModelProfileId(profile.profile_id);
    try { sessionStorage.setItem(modelKey, profile.profile_id); } catch { /* Keep memory choice. */ }
    if (previousId !== profile.profile_id || !profile.thinking_modes.includes(thinkingMode)) {
      setThinkingMode(profile.default_thinking_mode);
    }
    if (announce && previousId !== profile.profile_id) {
      const conversationId = id || "new";
      const latestRun = [...(detail.data?.messages.filter((m) => m.role === "user") ?? []).map((m) => ({
        runId: m.run_id, createdAt: m.created_at, modelSnapshot: m.model_snapshot,
      }))].sort((a, b) => (a.createdAt || "").localeCompare(b.createdAt || "")).at(-1);
      setModelSwitchEvents((current) => {
        const previousEvent = current[conversationId];
        const fromProfileId = previousEvent?.fromProfileId ?? latestRun?.modelSnapshot?.profile_id ?? previousId;
        const next = { ...current };
        if (fromProfileId === profile.profile_id) {
          delete next[conversationId];
        } else {
          next[conversationId] = {
            id: createClientRequestId(), conversationId, createdAt: new Date().toISOString(),
            afterRunId: latestRun?.runId ?? null, fromProfileId, toProfileId: profile.profile_id,
            fromLabel: modelLabel(fromProfileId), toLabel: profile.label,
          };
        }
        return next;
      });
    }
  }, [detail.data, id, modelKey, modelProfileId, setThinkingMode, thinkingMode]);

  useEffect(() => {
    const profiles = modelCatalog.data?.groups.flatMap((group) => group.models) || [];
    const preferredDefaultId = modelCatalog.data?.default_profile_id;
    const current = modelProfileId ? profiles.find((profile) => profile.profile_id === modelProfileId) : undefined;
    if (current?.available) {
      if (!current.thinking_modes.includes(thinkingMode)) setThinkingMode(current.default_thinking_mode);
      else if (!sessionStorage.getItem(thinkingKey) && taskContext.defaultThinkingMode && current.thinking_modes.includes(taskContext.defaultThinkingMode) && thinkingMode !== taskContext.defaultThinkingMode) {
        updateThinkingMode(taskContext.defaultThinkingMode);
      }
      return;
    }
    const preferred =
      (preferredDefaultId ? profiles.find((profile) => profile.profile_id === preferredDefaultId && profile.available) : undefined)
      || profiles.find((profile) => profile.available);
    if (preferred) {
      setModelProfileId(preferred.profile_id);
      if (!preferred.thinking_modes.includes(thinkingMode)) setThinkingMode(preferred.default_thinking_mode);
      else if (!sessionStorage.getItem(thinkingKey) && taskContext.defaultThinkingMode && preferred.thinking_modes.includes(taskContext.defaultThinkingMode) && thinkingMode !== taskContext.defaultThinkingMode) {
        updateThinkingMode(taskContext.defaultThinkingMode);
      }
    }
  }, [modelCatalog.data, modelProfileId, thinkingKey, thinkingMode, taskContext.defaultThinkingMode, setThinkingMode]);

  const currentCards = Object.values(cards).filter((c) => c.conversationId === id);
  const turn =
    currentCards.find((c) => ["running", "pausing", "resuming", "retrying"].includes(c.status))
    || currentCards.find((c) => c.status === "queued")
    || currentCards.find((c) => c.status === "waiting_user")
    || currentCards.at(-1)
    || null;
  const draft = drafts[id || "new"] || "";
  const draftMaterials = attachments[id || "new"] || [];
  const setDraft = (value: string) => setDrafts((current) => ({ ...current, [id || "new"]: value }));

  useEffect(() => {
    if (detail.data?.conversation.mode) setDraftConversationMode(detail.data.conversation.mode);
    if (!id) setDraftConversationMode(taskContext.initialMode || taskContext.defaultMode || "chat");
  }, [detail.data?.conversation.mode, id, taskContext.initialMode, taskContext.defaultMode]);

  useEffect(() => { try { sessionStorage.setItem(attachmentKey, JSON.stringify(attachments)); } catch { /* memory */ } }, [attachmentKey, attachments]);
  useEffect(() => {
    if (lifetime.signal.aborted) setLifetime(new AbortController());
    const activeControllers = controllers.current;
    return () => {
      lifetime.abort();
      Object.values(activeControllers).forEach((c) => c.abort());
      client.removeQueries({ queryKey: scope });
    };
  }, [client, lifetime, scope]);

  const report = useCallback((error: unknown) => {
    if (lifetime.signal.aborted) return;
    if (error instanceof WorkbenchError && error.status === 401) {
      saveSession(null, "登录状态已失效，请重新登录。");
      navigate("/login", { replace: true });
      return;
    }
    setNotice(error instanceof Error ? error.message : "操作未完成，请稍后重试。");
  }, [lifetime, navigate]);

  const refresh = useCallback(async () => { await client.invalidateQueries({ queryKey: scope }); }, [client, scope]);
  async function act(operation: () => Promise<unknown>) { try { await operation(); await refresh(); return true; } catch (e) { report(e); return false; } }

  const nameConversation = useCallback(async (conversationId: string, question: string) => {
    const cached = client.getQueryData<ConversationDetail>([...scope, "chat", conversationId]);
    const listed = client.getQueryData<{ conversations: Conversation[] }>([...scope, "history"]);
    const currentTitle = cached?.conversation.title ?? listed?.conversations.find((chat) => chat.id === conversationId)?.title;
    if (!isUntitledConversation(currentTitle) || naming.current.has(conversationId) || !question.trim()) return;
    naming.current.add(conversationId);
    try {
      const chat = await api.update(conversationId, { title: conversationTitle(question) });
      client.setQueryData<{ conversations: Conversation[] }>([...scope, "history"], (cur) =>
        cur ? { ...cur, conversations: cur.conversations.map((i) => (i.id === chat.id ? { ...i, ...chat } : i)) } : cur,
      );
      client.setQueryData<ConversationDetail>([...scope, "chat", conversationId], (cur) =>
        cur ? { ...cur, conversation: { ...cur.conversation, ...chat } } : cur,
      );
    } finally {
      naming.current.delete(conversationId);
    }
  }, [api, client, scope]);

  const detailFirstQuestion = detail.data?.messages.find((m) => m.role === "user" && m.content.trim())?.content;
  useEffect(() => {
    if (id && detailFirstQuestion && isUntitledConversation(detail.data?.conversation.title)) {
      void nameConversation(id, detailFirstQuestion).catch(report);
    }
  }, [detail.data?.conversation.title, detailFirstQuestion, id, nameConversation, report]);

  async function ensureConversation(title = "", modeOverride?: ConversationMode, projectOverride?: string | null) {
    if (id) return id;
    const targetMode = modeOverride || draftConversationMode;
    const targetProject = projectOverride !== undefined ? projectOverride : projectFilter;
    if (!creation.current) {
      creation.current = api.create(title, targetMode === "chat" ? undefined : targetMode, targetProject).then((chat) => {
        if (lifetime.signal.aborted) throw new DOMException("Aborted", "AbortError");
        setDrafts((current) => { const next = { ...current, [chat.id]: current.new || current[chat.id] || "" }; delete next.new; return next; });
        setModelSwitchEvents((current) => {
          if (!current.new) return current;
          const next = { ...current, [chat.id]: { ...current.new, conversationId: chat.id } };
          delete next.new;
          return next;
        });
        const query = new URLSearchParams();
        if (taskContext.skillId) query.set("skill", taskContext.skillId);
        if (taskContext.caseId) query.set("case", taskContext.caseId);
        navigate(`/workspace/chat/${chat.id}${query.toString() ? `?${query}` : ""}`, { replace: true });
        void client.invalidateQueries({ queryKey: [...scope, "history"] });
        void client.invalidateQueries({ queryKey: [...scope, "projects"] });
        return chat.id;
      }).finally(() => { creation.current = undefined; });
    }
    return creation.current;
  }

  const setConversationMode = useCallback((mode: ConversationMode) => {
    if (!id) {
      setDraftConversationMode(mode);
      setNotice(mode === "work" ? "已选择工作模式。发送第一条消息后，这个会话将固定为工作会话。" : "已选择聊天模式。发送第一条消息后，这个会话将固定为聊天会话。");
      return;
    }
    setNotice("会话模式创建后固定；如需另一种模式，请新建会话。");
  }, [id]);

  const update = useCallback((runId: string, fn: (card: PendingTurn) => PendingTurn) =>
    setCards((current) => (current[runId] ? { ...current, [runId]: fn(current[runId]) } : current)), []);

  const applyRun = useCallback(async (conversationId: string, run: RunEnvelope, materials?: Material[]) => {
    setCards((current) => {
      const previous = current[run.run_id];
      if (previous && previous.revision > run.revision) return current;
      return {
        ...current,
        [run.run_id]: buildCardFromRun(conversationId, run, previous, materials, sequences.current[run.run_id] || 0),
      };
    });
    if (run.status === "waiting_user" && run.pending_request_ids[0]) {
      const value = await api.inputRequest(run.run_id, conversationId, run.pending_request_ids[0]);
      update(run.run_id, (card) =>
        card.status === "waiting_user" && card.revision === run.revision
          ? {
              ...card,
              inputRequest: {
                requestId: value.request.request_id,
                kind: value.request.kind,
                question: value.request.question,
                options: value.request.options || [],
                questions: value.request.questions,
                allowFreeText: value.request.allow_free_text !== false,
              },
            }
          : card,
      );
    }
  }, [api, update]);

  const follow = useCallback(async (conversationId: string, runId: string, controller: AbortController) => {
    let failures = 0;
    try {
      while (!controller.signal.aborted) {
        try {
          await api.stream(conversationId, runId, (event) => {
            if (!acceptStreamSequence(sequences.current[runId] || 0, event)) return;
            if (event.type !== "lifecycle") sequences.current[runId] = event.sequence;
            if (event.type === "delta") update(runId, (c) => ({ ...c, answer: c.answer + event.text }));
            if (event.type === "answer" || event.type === "done") update(runId, (c) => ({ ...c, answer: event.text }));
            if (event.type === "progress") update(runId, (c) => ({ ...c, activities: mergeProgressActivity(c.activities, event.activity, event.sequence) }));
            if (event.type === "error") update(runId, (c) => ({ ...c, error: event.message }));
            if (event.type === "lifecycle") void applyRun(conversationId, event.run).catch(report);
          }, controller.signal, sequences.current[runId] || 0);
          const { snapshot } = await api.snapshot(conversationId, controller.signal);
          const run = snapshot.runs.find((r) => r.run_id === runId);
          if (!run) return;
          await applyRun(conversationId, run);
          if (TERMINAL_RUN_STATUSES.has(run.status) || run.status === "waiting_user") {
            await client.invalidateQueries({ queryKey: [...scope, "chat", conversationId] });
            await client.invalidateQueries({ queryKey: [...scope, "history"] });
            return;
          }
          failures = 0;
        } catch (error) {
          if (controller.signal.aborted) return;
          if (error instanceof WorkbenchError && error.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)) throw error;
          failures += 1;
          if (failures >= 5) throw error;
          update(runId, (c) => ({
            ...c,
            activities: [...c.activities.filter((a) => a.stage !== "connection"), { id: `${runId}:connection`, stage: "connection", status: "running", label: "正在恢复连接" }],
          }));
          await new Promise((resolve) => window.setTimeout(resolve, Math.min(3000, failures * 350)));
        }
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        try {
          const { snapshot } = await api.snapshot(conversationId, controller.signal);
          const current = snapshot.runs.find((run) => run.run_id === runId);
          if (current) {
            await applyRun(conversationId, current);
            if (TERMINAL_RUN_STATUSES.has(current.status) || current.status === "waiting_user") return;
          }
        } catch { /* fallback recovery UI below */ }
        report(error);
        update(runId, (c) => ({
          ...c, state: "paused", status: "paused",
          recovery: { mode: "none", can_continue: false, can_retry: false, message: "连接暂时中断，请重新打开对话确认进度。" },
          error: "连接暂时中断，请重新打开对话确认进度。",
        }));
      }
    } finally {
      if (controllers.current[runId] === controller) {
        delete controllers.current[runId];
        delete streamConversations.current[runId];
      }
    }
  }, [api, applyRun, client, scope, update, report]);

  const observe = useCallback((conversationId: string, runId: string) => {
    for (const [existingRunId, existingController] of Object.entries(controllers.current)) {
      if (existingRunId !== runId && streamConversations.current[existingRunId] !== conversationId) {
        existingController.abort();
        delete controllers.current[existingRunId];
        delete streamConversations.current[existingRunId];
      }
    }
    if (controllers.current[runId]) return;
    const controller = new AbortController();
    controllers.current[runId] = controller;
    streamConversations.current[runId] = conversationId;
    void follow(conversationId, runId, controller);
  }, [follow]);

  useEffect(() => {
    for (const [existingRunId, existingController] of Object.entries(controllers.current)) {
      if (streamConversations.current[existingRunId] !== id) {
        existingController.abort();
        delete controllers.current[existingRunId];
        delete streamConversations.current[existingRunId];
      }
    }
  }, [id]);

  useConversationRuntimeSync({
    id, api, turn, detailData: detail.data, cards, setCards, setNotice,
    sequences, applyRun, observe, report,
  });

  useConversationUnreadSync({
    id,
    unreadKey,
    unreadChats,
    setUnreadChats,
    historyConversations: history.data?.conversations,
    cards,
    setCards,
    activeIdRef,
    prevConvRunRef,
    controllers,
    completionSoundEnabledRef,
    client,
    scope,
  });

  const conversationActivity = useMemo<Record<string, ConversationActivityState>>(
    () => computeConversationActivity(history.data?.conversations ?? [], cards, unreadChats, id, new Set(Object.keys(controllers.current))),
    [history.data, cards, unreadChats, id],
  );
  const runningConversationCount = useMemo(() => Object.values(conversationActivity).filter((s) => s === "running").length, [conversationActivity]);
  const dismissContinuation = useCallback(() => {
    if (!turn?.runId || (turn.status !== "paused" && turn.status !== "failed")) return;
    setCards((current) => { const next = { ...current }; delete next[turn.runId!]; return next; });
  }, [turn]);

  const actions = useWorkspaceActions({
    id, api, client, scope, lifetime, draft, draftMaterials, thinkingMode, modelProfileId,
    modelCatalogData: modelCatalog.data, modelSwitchEvents, setModelSwitchEvents, turn,
    cards, setCards, uploads, setUploads, preparing, setPreparing,
    setDrafts, setAttachments, setNotice,
    taskFacts, detailFirstQuestion, controllers, sequences, submitLock, ensureConversation,
    applyRun, observe, nameConversation, refresh, act, report,
  });

  return {
    uploadBusy: preparing || uploads.some((u) => u.conversationId === id && !u.error),
    thinkingMode, setThinkingMode, modelProfileId, modelCatalog: modelCatalog.data, setModelProfile,
    pendingModelSwitch: modelSwitchEvents[id || "new"]?.toProfileId === modelProfileId ? modelSwitchEvents[id || "new"] : undefined,
    conversationMode, setConversationMode, modeChanging: false, visibleRuns: currentCards,
    conversationActivity, runningConversationCount, suppressedRunIds, api, scope, notice, setNotice,
    busy: turn?.state === "receiving" || turn?.state === "pausing", projects, history, resources, detail, uploads,
    act, refresh, report, projectFilter, setProjectFilter, draft, setDraft, draftMaterials, turn,
    dismissContinuation, ensureConversation, pause: () => actions.control(false), cancel: () => actions.control(true),
    dismissUpload: (key: string) => setUploads((current) => current.filter((u) => u.key !== key)),
    ...actions,
  };
}
