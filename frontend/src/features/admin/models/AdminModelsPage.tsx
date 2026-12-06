import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  Check,
  Download,
  FlaskConical,
  Info,
  LoaderCircle,
  Pencil,
  Plus,
  Search,
  Server,
  ShieldCheck,
  Star,
  Trash2,
  Wallet,
} from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import {
  createAdminApi,
  type AdminDiscoveredModel,
  type AdminDomesticDefaultResult,
  type AdminModelProfile,
  type AdminModelProvider,
  type AdminProviderBalance,
} from "../api/admin-api";
import { useAdminOutlet } from "../AdminLayout";
import type { StatusTone } from "../lib/admin-format";
import { InitialLoading, LoadError, PageHeader, RefreshButton, StatusPill } from "../AdminShared";
import { DiscoverModelsDialog, DomesticDefaultDialog } from "./ModelBatchDialogs";
import { ModelDrawer } from "./ModelDrawer";
import { ProviderDrawer } from "./ProviderDrawer";
import { ACCESS_SCOPE_LABELS, balanceTooltip, formatThinkingSummary, formatTokenBudget, probeErrorText, probeFailureText, protocolDisplayName, testAllSummary, verifiedDisabledModels } from "./model-presets";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "../../../shared/ui/alert-dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../../shared/ui/select";

function connectivityView(model: AdminModelProfile): { tone: StatusTone; label: string; title?: string } {
  if (model.connectivity_status === "verified") {
    return { tone: "ok", label: model.connectivity_latency_ms != null ? `已测通 ${model.connectivity_latency_ms}ms` : "已测通" };
  }
  if (model.connectivity_status === "failed") {
    return { tone: "bad", label: "测活失败", title: probeFailureText(model.connectivity_error, model.connectivity_stage, model.connectivity_message) };
  }
  return { tone: "muted", label: "未测试" };
}

export default function AdminModelsPage() {
  const { token } = useAdminOutlet();
  const api = useMemo(() => createAdminApi(token), [token]);
  const [searchParams, setSearchParams] = useSearchParams();

  const [query, setQuery] = useState("");
  const [scopeFilter, setScopeFilter] = useState<"all" | "open" | "allowlist" | "admin_only">("all");
  const [providerDrawer, setProviderDrawer] = useState<{ open: boolean; target: AdminModelProvider | null }>({ open: false, target: null });
  const [modelDrawer, setModelDrawer] = useState<{ open: boolean; target: AdminModelProfile | null }>({ open: false, target: null });
  const [deletingProvider, setDeletingProvider] = useState<AdminModelProvider | null>(null);
  const [deletingModel, setDeletingModel] = useState<AdminModelProfile | null>(null);
  const [discoverState, setDiscoverState] = useState<{ providerName: string; models: AdminDiscoveredModel[]; notice: string | null } | null>(null);
  const [domesticPreview, setDomesticPreview] = useState<AdminDomesticDefaultResult | null>(null);
  const [balances, setBalances] = useState<Record<string, AdminProviderBalance>>({});
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [testAllProgress, setTestAllProgress] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ tone: "ok" | "info"; text: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const directoryQuery = useQuery({
    queryKey: ["admin", "model-directory"],
    queryFn: ({ signal }) => api.modelDirectory(signal),
    retry: false,
  });

  const providers = useMemo(() => directoryQuery.data?.providers ?? [], [directoryQuery.data]);
  const models = useMemo(() => directoryQuery.data?.models ?? [], [directoryQuery.data]);
  const activeProviderId = useMemo(() => {
    const requested = searchParams.get("provider");
    if (requested && providers.some((p) => p.id === requested)) return requested;
    return providers[0]?.id ?? "";
  }, [providers, searchParams]);

  const activeProvider = providers.find((p) => p.id === activeProviderId) ?? null;

  useEffect(() => {
    if (activeProvider && searchParams.get("provider") !== activeProvider.id) {
      setSearchParams({ provider: activeProvider.id }, { replace: true });
    }
  }, [activeProvider, searchParams, setSearchParams]);

  const providerModels = useMemo(() => {
    return models
      .filter((m) => m.provider_id === activeProviderId)
      .filter((m) => {
        if (scopeFilter === "open" && m.access_scope !== "all") return false;
        if (scopeFilter === "allowlist" && m.access_scope !== "allowlist") return false;
        if (scopeFilter === "admin_only" && m.access_scope !== "admin_only") return false;
        const q = query.trim().toLowerCase();
        return !q || m.label.toLowerCase().includes(q) || m.upstream_model_id.toLowerCase().includes(q);
      });
  }, [models, activeProviderId, scopeFilter, query]);

  const verifiedDisabled = useMemo(() => verifiedDisabledModels(providerModels), [providerModels]);

  async function runAction(key: string, fn: () => Promise<void>) {
    if (busyAction) return;
    setBusyAction(key);
    setError(null);
    setFeedback(null);
    try { await fn(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "操作未完成，请稍后重试。"); }
    finally { setBusyAction(null); }
  }

  async function handleBalance(provider: AdminModelProvider) {
    await runAction(`balance:${provider.id}`, async () => {
      const res = await api.providerBalance(provider.id);
      setBalances((prev) => ({ ...prev, [provider.id]: res }));
      if (res.status !== "ok") setFeedback({ tone: "info", text: res.notice || "该服务商暂不支持在线余额查询。" });
    });
  }

  async function handleTestProvider(provider: AdminModelProvider) {
    await runAction(`test-provider:${provider.id}`, async () => {
      const res = await api.testProvider(provider.id);
      if (res.ok) setFeedback({ tone: "ok", text: `服务商「${provider.name}」连接正常${res.latency_ms != null ? ` (${res.latency_ms}ms)` : ""}` });
      else setError(probeErrorText(res.error_code));
    });
  }

  async function handleDiscover(provider: AdminModelProvider) {
    await runAction(`discover:${provider.id}`, async () => {
      const res = await api.discoverProviderModels(provider.id);
      if (!res.supported) { setError(res.notice || "该服务商不支持拉取模型列表。"); return; }
      setDiscoverState({ providerName: provider.name, models: res.models, notice: res.notice });
    });
  }

  async function handleTestModel(model: AdminModelProfile) {
    await runAction(`test-model:${model.profile_id}`, async () => {
      try {
        const res = await api.testModel(model.profile_id);
        if (res.ok) setFeedback({ tone: "ok", text: `模型「${model.label}」测活通过 (${res.latency_ms ?? 0}ms)` });
        else setError(`模型「${model.label}」测活失败：${probeFailureText(res.error_code, res.stage, res.upstream_message)}`);
      } finally {
        await directoryQuery.refetch();
      }
    });
  }

  async function handleTestAll(targets: AdminModelProfile[]) {
    await runAction("test-all", async () => {
      const results: { label: string; ok: boolean }[] = [];
      try {
        // Sequential on purpose: relays cap concurrency, parallel probes would fail spuriously.
        for (const [index, model] of targets.entries()) {
          setTestAllProgress(`正在测试 ${index + 1}/${targets.length}：${model.label}`);
          try {
            results.push({ label: model.label, ok: (await api.testModel(model.profile_id)).ok });
          } catch {
            results.push({ label: model.label, ok: false });
          }
        }
        const summary = testAllSummary(results);
        if (results.every((r) => r.ok)) setFeedback({ tone: "ok", text: summary });
        else setError(summary);
      } finally {
        setTestAllProgress(null);
        await directoryQuery.refetch();
      }
    });
  }

  async function handleToggleEnabled(model: AdminModelProfile) {
    await runAction(`toggle:${model.profile_id}`, async () => {
      await api.updateModel(model.profile_id, { enabled: !model.enabled });
      setFeedback({ tone: "ok", text: `${!model.enabled ? "已启用" : "已停用"}「${model.label}」` });
      await directoryQuery.refetch();
    });
  }

  async function handleEnableVerified() {
    await runAction("enable-verified", async () => {
      let enabledCount = 0;
      for (const model of verifiedDisabled) {
        await api.updateModel(model.profile_id, { enabled: true });
        enabledCount += 1;
      }
      setFeedback({ tone: "ok", text: `已启用 ${enabledCount} 个已测通模型` });
      await directoryQuery.refetch();
    });
  }

  const activeBalance = activeProvider ? balances[activeProvider.id] : undefined;

  return (
    <div className="admin-route-page">
      <PageHeader
        title="模型"
        description="按服务商管理连接凭证、配额权限与模型连通状态"
        action={
          <div className="admin-cc-header-actions">
            <RefreshButton loading={directoryQuery.isFetching} onClick={() => void directoryQuery.refetch()} />
            <button type="button" className="admin-row-action" disabled={Boolean(busyAction)} onClick={() => void runAction("domestic-preview", async () => setDomesticPreview(await api.applyDomesticDefault(true)))}>
              <ShieldCheck size={15} />国内默认
            </button>
            <button type="button" className="admin-primary-button" onClick={() => setProviderDrawer({ open: true, target: null })}>
              <Plus size={15} />新增服务商
            </button>
          </div>
        }
      />

      {feedback && (
        <p className={feedback.tone === "info" ? "admin-success is-info" : "admin-success"} role="status">
          {feedback.tone === "info" ? <Info size={16} /> : <Check size={16} />}
          <span>{feedback.text}</span>
        </p>
      )}
      {error && <div className="admin-alert" role="alert"><AlertCircle size={16} /><span>{error}</span></div>}

      {directoryQuery.isPending ? <InitialLoading label="正在读取模型目录…" />
        : directoryQuery.isError || !directoryQuery.data ? <LoadError message={directoryQuery.error instanceof Error ? directoryQuery.error.message : "模型目录没有加载出来。"} onRetry={() => void directoryQuery.refetch()} />
          : providers.length === 0 ? (
            <div className="admin-empty-state">
              <p>还没有配置模型服务商，添加一个服务商后即可开始接入模型。</p>
              <button type="button" className="admin-primary-button" onClick={() => setProviderDrawer({ open: true, target: null })}><Plus size={15} />新增服务商</button>
            </div>
          ) : (
            <>
              <nav className="admin-provider-tabs" role="tablist" aria-label="模型服务商">
                {providers.map((p) => {
                  const count = models.filter((m) => m.provider_id === p.id).length;
                  const active = p.id === activeProviderId;
                  return (
                    <button key={p.id} type="button" role="tab" aria-selected={active} className={`admin-provider-tab ${active ? "is-active" : ""} ${!p.enabled ? "is-disabled" : ""}`} onClick={() => setSearchParams({ provider: p.id })}>
                      <Server size={14} />
                      <span>{p.name}</span>
                      <small>{count}</small>
                    </button>
                  );
                })}
              </nav>

              {activeProvider && (
                <section className="admin-provider-bar" aria-label="当前服务商操作">
                  <div className="admin-provider-meta">
                    <div className="admin-provider-title">
                      <strong>{activeProvider.name}</strong>
                      <StatusPill tone={activeProvider.enabled ? "ok" : "muted"}>{activeProvider.enabled ? "已启用" : "已停用"}</StatusPill>
                      <span className="admin-cc-badge">{protocolDisplayName(activeProvider.default_protocol)}</span>
                      <span className="admin-cc-badge">{activeProvider.auth_style === "none" ? "免鉴权" : activeProvider.credential_configured ? `密钥 ${activeProvider.api_key_hint || "已配置"}` : "未配密钥"}</span>
                      {activeBalance?.status === "ok" && activeBalance.display && (
                        <span className="admin-cc-badge" title={balanceTooltip(activeBalance)}><Wallet size={12} />余额 {activeBalance.display}</span>
                      )}
                    </div>
                    <p className="admin-provider-url">{activeProvider.base_url}</p>
                  </div>
                  <div className="admin-provider-actions">
                    <button type="button" className="admin-row-action" disabled={Boolean(busyAction)} onClick={() => void handleBalance(activeProvider)}>
                      {busyAction === `balance:${activeProvider.id}` ? <LoaderCircle className="admin-spin" size={14} /> : <Wallet size={14} />}余额
                    </button>
                    <button type="button" className="admin-row-action" disabled={Boolean(busyAction)} onClick={() => void handleTestProvider(activeProvider)}>
                      {busyAction === `test-provider:${activeProvider.id}` ? <LoaderCircle className="admin-spin" size={14} /> : <FlaskConical size={14} />}测活
                    </button>
                    <button type="button" className="admin-row-action" disabled={Boolean(busyAction) || providerModels.length === 0} onClick={() => void handleTestAll(providerModels)}>
                      {busyAction === "test-all" ? <LoaderCircle className="admin-spin" size={14} /> : <FlaskConical size={14} />}{testAllProgress ?? "全部测试"}
                    </button>
                    {verifiedDisabled.length > 0 && (
                      <button type="button" className="admin-row-action" disabled={Boolean(busyAction)} onClick={() => void handleEnableVerified()}>
                        <Check size={14} />启用已测通 ({verifiedDisabled.length})
                      </button>
                    )}
                    <button type="button" className="admin-row-action" disabled={Boolean(busyAction)} onClick={() => void handleDiscover(activeProvider)}>
                      {busyAction === `discover:${activeProvider.id}` ? <LoaderCircle className="admin-spin" size={14} /> : <Download size={14} />}拉取模型
                    </button>
                    <button type="button" className="admin-row-action" onClick={() => setProviderDrawer({ open: true, target: activeProvider })}><Pencil size={14} />配置</button>
                    <button type="button" className="admin-row-action is-danger" onClick={() => setDeletingProvider(activeProvider)}><Trash2 size={14} />删除</button>
                    <button type="button" className="admin-primary-button" onClick={() => setModelDrawer({ open: true, target: null })}><Plus size={14} />添加模型</button>
                  </div>
                </section>
              )}

              <div className="admin-toolbar">
                <label className="admin-search">
                  <Search size={16} aria-hidden="true" />
                  <input aria-label="筛选模型名称或 ID" placeholder="搜索模型名称或上游 ID…" value={query} onChange={(e) => setQuery(e.target.value)} />
                </label>
                <div className="admin-toolbar-filters">
                  <Select value={scopeFilter} onValueChange={(v) => setScopeFilter(v as typeof scopeFilter)}>
                    <SelectTrigger className="admin-filter-trigger" aria-label="按权限筛选"><SelectValue /></SelectTrigger>
                    <SelectContent className="admin-select-menu">
                      <SelectItem value="all">全部权限</SelectItem>
                      <SelectItem value="open">全员默认</SelectItem>
                      <SelectItem value="allowlist">按分组授权</SelectItem>
                      <SelectItem value="admin_only">仅管理员</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>

              {providerModels.length === 0 ? (
                <div className="admin-empty">当前服务商下暂无匹配模型，可点击「拉取模型」或「添加模型」。</div>
              ) : (
                <div className="admin-table-wrap">
                  <table className="admin-table admin-models-table">
                    <thead>
                      <tr>
                        <th>模型</th><th>规格与思考</th><th>权限</th><th>连通性</th><th>状态</th>
                        <th className="is-num">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {providerModels.map((model) => {
                        const conn = connectivityView(model);
                        return (
                          <tr key={model.profile_id}>
                            <td>
                              <div className="admin-cell-primary">
                                {model.label}
                                {model.is_default && <span className="admin-default-tag"><Star size={11} />默认</span>}
                                {model.capabilities?.vision === "confirmed" && <span className="admin-cc-badge">识图</span>}
                              </div>
                              <div className="admin-cell-muted">{model.upstream_model_id}</div>
                            </td>
                            <td className="admin-cell-muted admin-cell-nowrap">
                              {formatTokenBudget(model.context_tokens)} · {formatThinkingSummary(model.thinking_modes, model.default_thinking)}
                            </td>
                            <td><span className="admin-cc-badge">{ACCESS_SCOPE_LABELS[model.access_scope] ?? model.access_scope}</span></td>
                            <td title={conn.title}>
                              <StatusPill tone={conn.tone}>{conn.label}</StatusPill>
                              {conn.title && <div className="admin-cell-muted admin-conn-reason">{conn.title}</div>}
                            </td>
                            <td><StatusPill tone={model.enabled ? "ok" : "muted"}>{model.enabled ? "启用" : "停用"}</StatusPill></td>
                            <td className="is-num">
                              <div className="admin-row-actions">
                                <button type="button" className="admin-row-action" disabled={Boolean(busyAction)} onClick={() => void handleTestModel(model)}>
                                  {busyAction === `test-model:${model.profile_id}` ? "测试中…" : "测活"}
                                </button>
                                {!model.is_default && (
                                  <button type="button" className="admin-row-action" disabled={Boolean(busyAction) || (!model.enabled && model.connectivity_status !== "verified")} title={!model.enabled && model.connectivity_status !== "verified" ? "请先测活通过后再启用" : undefined} onClick={() => void handleToggleEnabled(model)}>
                                    {model.enabled ? "停用" : "启用"}
                                  </button>
                                )}
                                {!model.is_default && model.enabled && (
                                  <button type="button" className="admin-row-action" disabled={Boolean(busyAction)} onClick={() => void runAction(`def:${model.profile_id}`, async () => { await api.updateModel(model.profile_id, { is_default: true }); await directoryQuery.refetch(); setFeedback({ tone: "ok", text: `已设「${model.label}」为默认模型` }); })}>设默认</button>
                                )}
                                <button type="button" className="admin-row-action" onClick={() => setModelDrawer({ open: true, target: model })}>编辑</button>
                                <button type="button" className="admin-row-action is-danger" onClick={() => setDeletingModel(model)}>删除</button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}

      <ProviderDrawer
        key={providerDrawer.target?.id ?? (providerDrawer.open ? "new" : "closed")}
        open={providerDrawer.open}
        provider={providerDrawer.target}
        token={token}
        encryptionReady={Boolean(directoryQuery.data?.credential_encryption_ready)}
        onClose={() => setProviderDrawer({ open: false, target: null })}
        onSaved={(saved, msg) => {
          setProviderDrawer({ open: false, target: null });
          setFeedback({ tone: "ok", text: msg });
          setSearchParams({ provider: saved.id }, { replace: true });
          void directoryQuery.refetch();
        }}
      />

      {activeProvider && (
        <ModelDrawer
          key={modelDrawer.target?.profile_id ?? (modelDrawer.open ? `new-${activeProvider.id}` : "closed")}
          open={modelDrawer.open}
          providerId={activeProvider.id}
          providerName={activeProvider.name}
          model={modelDrawer.target}
          token={token}
          onClose={() => setModelDrawer({ open: false, target: null })}
          onSaved={(_saved, msg) => {
            setModelDrawer({ open: false, target: null });
            setFeedback({ tone: "ok", text: msg });
            void directoryQuery.refetch();
          }}
        />
      )}

      {discoverState && activeProvider && (
        <DiscoverModelsDialog
          open
          providerName={discoverState.providerName}
          models={discoverState.models}
          notice={discoverState.notice}
          onClose={() => setDiscoverState(null)}
          onAddModel={async (item) => {
            await api.createModel({
              provider_id: activeProvider.id,
              upstream_model_id: item.id,
              label: item.label || item.id,
              family: item.family,
              context_tokens: item.context_tokens,
              max_output_tokens: item.max_output_tokens,
              thinking_modes: item.thinking_modes,
              default_thinking: item.default_thinking,
              enabled: false,
              access_scope: "all",
            });
            setDiscoverState((prev) => prev ? { ...prev, models: prev.models.map((m) => (m.id === item.id ? { ...m, already_added: true } : m)) } : prev);
            setFeedback({ tone: "ok", text: `已添加模型「${item.label || item.id}」` });
            void directoryQuery.refetch();
          }}
        />
      )}

      <DomesticDefaultDialog
        preview={domesticPreview}
        busy={busyAction === "domestic-apply"}
        onClose={() => setDomesticPreview(null)}
        onApply={async () => {
          await runAction("domestic-apply", async () => {
            const res = await api.applyDomesticDefault(false);
            setDomesticPreview(null);
            setFeedback({ tone: "ok", text: `已更新国内默认策略（调整 ${res.changes.length} 项）` });
            await directoryQuery.refetch();
          });
        }}
      />

      <AlertDialog open={Boolean(deletingProvider)} onOpenChange={(open) => { if (!open && !busyAction) setDeletingProvider(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>删除服务商「{deletingProvider?.name}」？</AlertDialogTitle>
            <AlertDialogDescription>将停用并移除该服务商配置，请确认下属模型已迁移或不再使用。</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={Boolean(busyAction)}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" disabled={Boolean(busyAction)} onClick={(e) => {
              e.preventDefault();
              if (!deletingProvider) return;
              void runAction("delete-provider", async () => {
                await api.deleteProvider(deletingProvider.id);
                setFeedback({ tone: "ok", text: `已移除服务商「${deletingProvider.name}」` });
                setDeletingProvider(null);
                await directoryQuery.refetch();
              });
            }}>确认删除</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={Boolean(deletingModel)} onOpenChange={(open) => { if (!open && !busyAction) setDeletingModel(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>删除模型「{deletingModel?.label}」？</AlertDialogTitle>
            <AlertDialogDescription>移除后用户工作台将不再显示该模型，历史对话记录不受影响。</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={Boolean(busyAction)}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" disabled={Boolean(busyAction)} onClick={(e) => {
              e.preventDefault();
              if (!deletingModel) return;
              void runAction("delete-model", async () => {
                await api.deleteModel(deletingModel.profile_id);
                setFeedback({ tone: "ok", text: `已删除模型「${deletingModel.label}」` });
                setDeletingModel(null);
                await directoryQuery.refetch();
              });
            }}>确认删除</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
