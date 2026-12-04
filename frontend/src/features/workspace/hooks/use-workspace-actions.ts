import { useCallback, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import type { QueryClient } from "@tanstack/react-query";
import { createClientRequestId } from "../../../shared/lib/client-request-id.ts";
import type { ModelSwitchEvent } from "../lib/model-selection.ts";
import type { ThinkingMode } from "../lib/thinking-modes.ts";
import {
  WorkbenchError,
  type Material,
  type ModelCatalog,
  type RunEnvelope,
  type TaskContextFacts,
  type workbenchApi,
} from "../api/workbench-api.ts";
import { TERMINAL_RUN_STATUSES, type PendingTurn, type Upload } from "./use-workspace-helpers.ts";

interface ActionDeps {
  id: string | undefined;
  api: ReturnType<typeof workbenchApi>;
  client: QueryClient;
  scope: readonly unknown[];
  lifetime: AbortController;
  draft: string;
  draftMaterials: Material[];
  thinkingMode: ThinkingMode;
  modelProfileId: string;
  modelCatalogData: ModelCatalog | undefined;
  modelSwitchEvents: Record<string, ModelSwitchEvent>;
  setModelSwitchEvents: Dispatch<SetStateAction<Record<string, ModelSwitchEvent>>>;
  turn: PendingTurn | null;
  currentCards: PendingTurn[];
  cards: Record<string, PendingTurn>;
  setCards: Dispatch<SetStateAction<Record<string, PendingTurn>>>;
  uploads: Upload[];
  setUploads: Dispatch<SetStateAction<Upload[]>>;
  preparing: boolean;
  setPreparing: Dispatch<SetStateAction<boolean>>;
  setDrafts: Dispatch<SetStateAction<Record<string, string>>>;
  setAttachments: Dispatch<SetStateAction<Record<string, Material[]>>>;
  setNotice: Dispatch<SetStateAction<string>>;
  setSuppressedRunIds: Dispatch<SetStateAction<string[]>>;
  suppressedRunsKey: string;
  taskFacts: TaskContextFacts;
  detailFirstQuestion: string | undefined;
  controllers: MutableRefObject<Record<string, AbortController>>;
  sequences: MutableRefObject<Record<string, number>>;
  submitLock: MutableRefObject<boolean>;
  ensureConversation: (title?: string) => Promise<string>;
  applyRun: (conversationId: string, run: RunEnvelope, materials?: Material[]) => Promise<void>;
  observe: (conversationId: string, runId: string) => void;
  nameConversation: (conversationId: string, question: string) => Promise<void>;
  refresh: () => Promise<void>;
  act: (op: () => Promise<unknown>) => Promise<boolean>;
  report: (err: unknown) => void;
}

export function useWorkspaceActions(deps: ActionDeps) {
  const {
    id, api, client, scope, lifetime, draft, draftMaterials, thinkingMode, modelProfileId,
    modelCatalogData, modelSwitchEvents, setModelSwitchEvents, turn, currentCards, cards,
    setCards, uploads, setUploads, preparing, setPreparing, setDrafts, setAttachments,
    setNotice, setSuppressedRunIds, suppressedRunsKey, taskFacts, detailFirstQuestion,
    controllers, sequences, submitLock, ensureConversation, applyRun, observe,
    nameConversation, refresh, act, report,
  } = deps;

  const conversationTitleText = (text: string) => {
    const clean = text.replace(/\s+/g, " ").trim();
    return clean.length > 48 ? `${clean.slice(0, 48)}…` : clean;
  };

  function consumeDraft(conversationId: string, text: string, sent: Material[]) {
    setDrafts((current) => {
      const next = { ...current };
      for (const key of [conversationId, "new"]) if ((next[key] || "").trim() === text) next[key] = "";
      return next;
    });
    const ids = new Set(sent.map((m) => m.id));
    setAttachments((current) => ({ ...current, [conversationId]: (current[conversationId] || []).filter((m) => !ids.has(m.id)) }));
  }

  function stageMaterial(conversationId: string, material: Material, remove = false) {
    setAttachments((current) => ({
      ...current,
      [conversationId]: remove
        ? (current[conversationId] || []).filter((m) => m.id !== material.id)
        : [...(current[conversationId] || []).filter((m) => m.id !== material.id), material],
    }));
  }

  async function send(mode: "queue" | "steer" = "queue") {
    const question = draft.trim();
    const selectedMode = thinkingMode;
    const selectedProfileId = modelProfileId.trim() || modelCatalogData?.default_profile_id || undefined;
    const selectionEventId = modelSwitchEvents[id || "new"]?.id;
    if (!question || submitLock.current || preparing || turn?.state === "pausing" || uploads.some((u) => !u.error) || question.length > 50000) return;
    if (turn?.state === "waiting" && turn.inputRequest?.kind === "mode_upgrade") {
      setNotice("补充要求已保留，请点击上方选项确认是否升级工作模式。");
      return;
    }
    submitLock.current = true;
    setNotice("");
    try {
      const conversationId = await ensureConversation(conversationTitleText(question));
      const sent = [...draftMaterials];
      let run: RunEnvelope;
      const canContinueWithGuidance =
        mode === "queue" && turn?.runId && (turn.status === "paused" || (turn.status === "failed" && turn.recovery.can_continue));
      if (canContinueWithGuidance) {
        controllers.current[turn.runId!]?.abort();
        delete controllers.current[turn.runId!];
        run = (await api.continueRun(turn.runId!, conversationId, question, sent.map((m) => m.id))).run;
      } else if (mode === "steer" && turn?.runId && turn.status === "running") {
        run = (await api.steer(turn.runId, conversationId, question, [], sent.map((m) => m.id), taskFacts)).run;
        controllers.current[run.run_id]?.abort();
        delete controllers.current[run.run_id];
      } else if (turn?.state === "waiting" && turn.runId && turn.inputRequest) {
        run = (await api.resume(turn.runId, conversationId, turn.inputRequest.requestId, question, sent.map((m) => m.id))).run;
      } else {
        const key = createClientRequestId();
        const submit = () =>
          api.submit(conversationId, question, [], lifetime.signal, key, undefined, sent.map((m) => m.id), selectedMode, taskFacts, selectedProfileId);
        try {
          run = (await submit()).run;
        } catch (e) {
          if (e instanceof WorkbenchError && e.status === 0 && !lifetime.signal.aborted) run = (await submit()).run;
          else throw e;
        }
        setModelSwitchEvents((current) => {
          if (current[conversationId]?.id !== selectionEventId) return current;
          const next = { ...current };
          delete next[conversationId];
          return next;
        });
      }
      consumeDraft(conversationId, question, sent);
      await applyRun(conversationId, run, sent);
      observe(conversationId, run.run_id);
      if (id) void nameConversation(conversationId, detailFirstQuestion || turn?.question || question).catch(report);
      void client.invalidateQueries({ queryKey: [...scope, "chat", conversationId] });
      void client.invalidateQueries({ queryKey: [...scope, "history"] });
    } catch (e) {
      report(e);
    } finally {
      submitLock.current = false;
    }
  }

  async function steerQueued(runId?: string) {
    if (!id || !runId || submitLock.current) return;
    const queued = currentCards.find((card) => card.runId === runId && card.status === "queued");
    const active = currentCards.find((card) => card.status === "running" && card.runId);
    if (!queued || !active?.runId) return;
    submitLock.current = true;
    try {
      const cancelled = (await api.cancel(queued.runId, id)).run;
      controllers.current[queued.runId]?.abort();
      delete controllers.current[queued.runId];
      await applyRun(id, cancelled, queued.materials);
      let steered: RunEnvelope;
      try {
        steered = (await api.steer(active.runId, id, queued.question, [], queued.materials.map((m) => m.id), taskFacts)).run;
      } catch (error) {
        setDrafts((current) => ({ ...current, [id]: [queued.question, current[id]].filter(Boolean).join("\n\n") }));
        setAttachments((current) => ({
          ...current,
          [id]: [...new Map([...(current[id] || []), ...queued.materials].map((m) => [m.id, m])).values()],
        }));
        throw error;
      }
      controllers.current[active.runId]?.abort();
      delete controllers.current[active.runId];
      await applyRun(id, steered, queued.materials);
      observe(id, steered.run_id);
      setSuppressedRunIds((current) => {
        const next = current.includes(queued.runId!) ? current : [...current, queued.runId!];
        try { sessionStorage.setItem(suppressedRunsKey, JSON.stringify(next)); } catch { /* memory state remains usable. */ }
        return next;
      });
      setCards((current) => {
        const next = { ...current };
        delete next[queued.runId!];
        return next;
      });
      await refresh();
    } catch (e) {
      report(e);
    } finally {
      submitLock.current = false;
    }
  }

  async function uploadOne(entry: Upload) {
    try {
      const material = await api.uploadMaterial(entry.conversationId, entry.file);
      stageMaterial(entry.conversationId, { ...material, size_bytes: entry.file.size });
      setUploads((current) => current.filter((u) => u.key !== entry.key));
      await client.invalidateQueries({ queryKey: [...scope, "chat", entry.conversationId] });
      await client.invalidateQueries({ queryKey: [...scope, "resources"] });
    } catch (e) {
      setUploads((current) => current.map((u) => (u.key === entry.key ? { ...u, error: e instanceof Error ? e.message : "上传未完成。" } : u)));
      report(e);
    }
  }

  async function uploadFiles(files: File[]) {
    if (!files.length || preparing) return;
    const valid = files.filter((f) => f.size > 0 && f.size <= 30 * 1024 * 1024);
    if (!valid.length) { setNotice("请选择非空且不超过 30 MB 的文件。"); return; }
    setPreparing(true);
    try {
      const conversationId = await ensureConversation();
      const entries = valid.map((file) => ({ key: createClientRequestId(), conversationId, file }));
      setUploads((current) => [...current, ...entries]);
      for (const entry of entries) await uploadOne(entry);
    } catch (e) {
      report(e);
    } finally {
      setPreparing(false);
    }
  }

  async function removeDraftMaterial(material: Material) {
    if (!id) return;
    if (await act(() => api.removeMaterial(id, material.id))) stageMaterial(id, material, true);
  }

  async function reloadTurn(runId = turn?.runId) {
    await refresh();
    if (runId && id) {
      controllers.current[runId]?.abort();
      delete controllers.current[runId];
      const { run } = await api.run(runId, id);
      await applyRun(id, run);
      sequences.current[run.run_id] = run.last_sequence || 0;
      if (!TERMINAL_RUN_STATUSES.has(run.status)) observe(id, run.run_id);
    }
  }

  async function continueRun(runId = turn?.runId, guidance?: string) {
    if (!id || !runId || submitLock.current) return;
    if (preparing || uploads.some((u) => u.conversationId === id && !u.error)) {
      setNotice("附件仍在上传，请等待上传完成后继续。");
      return;
    }
    submitLock.current = true;
    setNotice("");
    try {
      const typedGuidance = guidance !== undefined ? guidance.trim() : draft.trim();
      const sent = [...draftMaterials];
      const attached = typedGuidance || sent.length > 0 ? sent.map((m) => m.id) : [];
      controllers.current[runId]?.abort();
      delete controllers.current[runId];
      const { run } = await api.continueRun(runId, id, typedGuidance || undefined, attached);
      if (typedGuidance || sent.length > 0) consumeDraft(id, draft.trim(), sent);
      await applyRun(id, run, sent.length > 0 ? sent : undefined);
      sequences.current[runId] = run.last_sequence || 0;
      observe(id, runId);
      void client.invalidateQueries({ queryKey: [...scope, "chat", id] });
      void client.invalidateQueries({ queryKey: [...scope, "history"] });
    } catch (e) {
      report(e);
    } finally {
      submitLock.current = false;
    }
  }

  async function answerInputRequest(answerValue: unknown, runId = turn?.runId) {
    const card = runId ? cards[runId] : turn;
    if (!id || !runId || !card?.inputRequest || submitLock.current) return;
    if (preparing || uploads.some((u) => u.conversationId === id && !u.error)) {
      setNotice("附件仍在上传，请等待上传完成后确认。");
      return;
    }
    submitLock.current = true;
    setNotice("");
    try {
      const sent = [...draftMaterials];
      const typedExtra = draft.trim();
      controllers.current[runId]?.abort();
      delete controllers.current[runId];
      const { run } = await api.resume(
        runId, id, card.inputRequest.requestId, answerValue, sent.map((m) => m.id),
        card.inputRequest.kind === "mode_upgrade" ? typedExtra : undefined,
      );
      if (card.inputRequest.kind === "mode_upgrade") setNotice(run.payload.mode === "work" ? "已切换为工作模式" : "已保持聊天模式");
      if (typedExtra || sent.length > 0) consumeDraft(id, typedExtra, sent);
      await applyRun(id, run, sent.length > 0 ? sent : undefined);
      sequences.current[runId] = run.last_sequence || 0;
      observe(id, run.run_id);
      await client.invalidateQueries({ queryKey: [...scope, "chat", id] });
      await client.invalidateQueries({ queryKey: [...scope, "history"] });
    } catch (e) {
      report(e);
    } finally {
      submitLock.current = false;
    }
  }

  async function retryTurn(runId = turn?.runId) {
    if (!id || !runId || submitLock.current) return;
    submitLock.current = true;
    try {
      const source = (await api.run(runId, id)).run;
      if (source.status === "waiting_user") {
        const cancelled = await api.cancel(runId, id);
        await applyRun(id, cancelled.run);
      }
      const retryFacts: TaskContextFacts = {
        skill_id: typeof source.payload.facts.skill_id === "string" ? source.payload.facts.skill_id : taskFacts.skill_id,
        case_id: typeof source.payload.facts.case_id === "string" ? source.payload.facts.case_id : taskFacts.case_id,
      };
      const { run } = await api.submit(
        id, source.payload.text, source.payload.material_ids, lifetime.signal, createClientRequestId(),
        runId, source.payload.attached_material_ids, source.payload.thinking_mode, retryFacts, source.payload.model_profile_id,
      );
      setCards((current) => { const next = { ...current }; delete next[runId]; return next; });
      await applyRun(id, run);
      observe(id, run.run_id);
      await refresh();
    } catch (e) {
      report(e);
    } finally {
      submitLock.current = false;
    }
  }

  async function control(cancelRequested = false) {
    if (!turn?.runId || !id) return;
    try {
      const { run } = await (cancelRequested ? api.cancel : api.pause)(turn.runId, id);
      controllers.current[run.run_id]?.abort();
      delete controllers.current[run.run_id];
      await applyRun(id, run);
      if (!cancelRequested && run.status === "pausing") observe(id, run.run_id);
      await refresh();
    } catch (e) {
      report(e);
    }
  }

  async function deleteConversation(conversationId: string) {
    const { snapshot } = await api.snapshot(conversationId);
    const activeRuns = snapshot.runs.filter((run) =>
      ["queued", "preparing", "running", "waiting_user", "pausing", "resuming", "retrying"].includes(run.status),
    );
    activeRuns.sort((left, right) => (left.status === "queued" ? 0 : 1) - (right.status === "queued" ? 0 : 1));
    for (const run of activeRuns) {
      await api.cancel(run.run_id, conversationId);
      controllers.current[run.run_id]?.abort();
      delete controllers.current[run.run_id];
      delete sequences.current[run.run_id];
    }
    await api.deleteChat(conversationId);
    setCards((current) => Object.fromEntries(Object.entries(current).filter(([, card]) => card.conversationId !== conversationId)));
    setDrafts((current) => { const next = { ...current }; delete next[conversationId]; return next; });
    setAttachments((current) => { const next = { ...current }; delete next[conversationId]; return next; });
    setModelSwitchEvents((current) => { const next = { ...current }; delete next[conversationId]; return next; });
  }

  const downloadArtifact = useCallback(async (runId: string, artifactId: string, name: string) => {
    if (!id) return;
    const blob = await api.downloadArtifact(runId, id, artifactId);
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = name;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }, [api, id]);

  return {
    send, steerQueued, uploadOne, uploadFiles, stageMaterial, removeDraftMaterial,
    reloadTurn, continueRun, answerInputRequest, retryTurn, control, deleteConversation, downloadArtifact,
  };
}
