import { useState, type FormEvent } from "react";
import { AlertCircle, LoaderCircle, Save, Sparkles } from "lucide-react";
import {
  createAdminApi,
  type AdminModelCreate,
  type AdminModelProfile,
  type AdminModelUpdate,
  type ModelProtocol,
  type ThinkingMode,
} from "../api/admin-api";
import { inferModelSpecLocal } from "./model-inference";
import { ACCESS_SCOPE_LABELS, CONTEXT_PRESETS, OUTPUT_PRESETS, THINKING_LABELS, THINKING_MODES } from "./model-presets";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../../shared/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "../../../shared/ui/sheet";

export function ModelDrawer({
  open,
  providerId,
  providerName,
  model,
  token,
  onClose,
  onSaved,
}: {
  open: boolean;
  providerId: string;
  providerName: string;
  model: AdminModelProfile | null;
  token: string;
  onClose: () => void;
  onSaved: (saved: AdminModelProfile, message: string) => void;
}) {
  const isEdit = Boolean(model);
  const [upstreamId, setUpstreamId] = useState(model?.upstream_model_id ?? "");
  const [label, setLabel] = useState(model?.label ?? "");
  const [contextTokens, setContextTokens] = useState(model?.context_tokens ?? 131_072);
  const [maxOutputTokens, setMaxOutputTokens] = useState(model?.max_output_tokens ?? 16_384);
  const [thinkingModes, setThinkingModes] = useState<ThinkingMode[]>(model?.thinking_modes ?? ["none"]);
  const [defaultThinking, setDefaultThinking] = useState<ThinkingMode>(model?.default_thinking ?? "none");
  const [supportsVision, setSupportsVision] = useState(model?.capabilities?.vision === "confirmed");
  const [protocolOverride, setProtocolOverride] = useState<string>(model?.protocol_override ?? "__inherit__");
  const [accessScope, setAccessScope] = useState<string>(model?.access_scope ?? "all");
  const [isDefault, setIsDefault] = useState(model?.is_default ?? false);
  const [enabled, setEnabled] = useState(model?.enabled ?? false);
  const [inferHint, setInferHint] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const api = createAdminApi(token);

  async function applyInfer(id: string) {
    const clean = id.trim();
    if (!clean) return;
    const local = inferModelSpecLocal(clean);
    setContextTokens(local.context_tokens);
    setMaxOutputTokens(local.max_output_tokens);
    setThinkingModes(local.thinking_modes);
    setDefaultThinking(local.default_thinking);
    setSupportsVision(Boolean(local.supports_vision));
    if (!label.trim()) setLabel(clean.includes("/") ? clean.slice(clean.lastIndexOf("/") + 1) : clean);
    setInferHint(`本地识别：${local.source_hint}`);
    try {
      const remote = await api.inferModel(clean);
      setContextTokens(remote.context_tokens);
      setMaxOutputTokens(remote.max_output_tokens);
      setThinkingModes(remote.thinking_modes);
      setDefaultThinking(remote.default_thinking);
      if (remote.supports_vision !== undefined) setSupportsVision(remote.supports_vision);
      setInferHint(remote.matched ? `参数匹配：${remote.source_hint}` : local.source_hint);
    } catch { /* keep local inference */ }
  }

  function toggleThinking(mode: ThinkingMode) {
    const exists = thinkingModes.includes(mode);
    const next = exists ? thinkingModes.filter((m) => m !== mode) : [...thinkingModes, mode];
    const normalized = next.length ? next : (["none"] as ThinkingMode[]);
    setThinkingModes(normalized);
    if (!normalized.includes(defaultThinking)) setDefaultThinking(normalized[0]);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const cleanId = upstreamId.trim();
    const cleanLabel = label.trim() || cleanId;
    if (!cleanId) {
      setError("请填写上游模型 ID。");
      return;
    }
    setSaving(true);
    setError(null);
    const capabilities: Record<string, string> = { ...(model?.capabilities ?? {}) };
    capabilities.vision = supportsVision ? "confirmed" : "unsupported";

    const protoValue = protocolOverride === "__inherit__" ? null : (protocolOverride as ModelProtocol);

    try {
      if (isEdit && model) {
        const patch: AdminModelUpdate = {
          upstream_model_id: cleanId,
          label: cleanLabel,
          protocol_override: protoValue,
          context_tokens: contextTokens,
          max_output_tokens: maxOutputTokens,
          thinking_modes: thinkingModes,
          default_thinking: defaultThinking,
          capabilities,
          access_scope: accessScope,
          is_default: isDefault,
          enabled,
        };
        const saved = await api.updateModel(model.profile_id, patch);
        onSaved(saved, `已更新模型「${saved.label}」`);
      } else {
        const payload: AdminModelCreate = {
          provider_id: providerId,
          upstream_model_id: cleanId,
          label: cleanLabel,
          protocol_override: protoValue,
          context_tokens: contextTokens,
          max_output_tokens: maxOutputTokens,
          thinking_modes: thinkingModes,
          default_thinking: defaultThinking,
          capabilities,
          access_scope: accessScope,
          is_default: isDefault,
          enabled,
        };
        const saved = await api.createModel(payload);
        onSaved(saved, `已添加模型「${saved.label}」`);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "保存模型失败。");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Sheet open={open} onOpenChange={(next) => { if (!next && !saving) onClose(); }}>
      <SheetContent side="right" className="admin-dialog admin-drawer">
        <header className="admin-drawer-head">
          <SheetTitle>{isEdit ? `编辑模型 · ${model?.label}` : `添加模型 · ${providerName}`}</SheetTitle>
          <SheetDescription>配置上下文窗口、推理深度、图片理解与全员/分组权限。</SheetDescription>
        </header>

        <form className="admin-drawer-body admin-model-form" onSubmit={(e) => void handleSubmit(e)}>
          <label className="admin-cc-field">
            <span>上游模型 ID</span>
            <div className="admin-inline-input">
              <input required placeholder="如 deepseek-chat / gpt-5.4" value={upstreamId} onChange={(e) => setUpstreamId(e.target.value)} />
              <button type="button" className="admin-row-action" onClick={() => void applyInfer(upstreamId)}>
                <Sparkles size={13} />自动填充
              </button>
            </div>
            {inferHint && <small className="admin-drawer-note">{inferHint}</small>}
          </label>

          <label className="admin-cc-field">
            <span>展示名称</span>
            <input required maxLength={80} placeholder="工作台下拉显示名" value={label} onChange={(e) => setLabel(e.target.value)} />
          </label>

          <div className="admin-cc-grid-2">
            <label className="admin-cc-field">
              <span>上下文上限</span>
              <input type="number" min={1024} step={1024} value={contextTokens} onChange={(e) => setContextTokens(Number(e.target.value) || 32768)} />
              <div className="admin-mini-presets">
                {CONTEXT_PRESETS.map((p) => (
                  <button key={p.label} type="button" className={contextTokens === p.value ? "is-active" : ""} onClick={() => setContextTokens(p.value)}>{p.label}</button>
                ))}
              </div>
            </label>
            <label className="admin-cc-field">
              <span>最大输出</span>
              <input type="number" min={512} step={512} value={maxOutputTokens} onChange={(e) => setMaxOutputTokens(Number(e.target.value) || 8192)} />
              <div className="admin-mini-presets">
                {OUTPUT_PRESETS.map((p) => (
                  <button key={p.label} type="button" className={maxOutputTokens === p.value ? "is-active" : ""} onClick={() => setMaxOutputTokens(p.value)}>{p.label}</button>
                ))}
              </div>
            </label>
          </div>

          <section className="admin-drawer-section">
            <h3>思考档位与默认值</h3>
            <div className="admin-chip-grid">
              {THINKING_MODES.map((m) => (
                <button key={m} type="button" className={`admin-chip-btn ${thinkingModes.includes(m) ? "is-active" : ""}`} onClick={() => toggleThinking(m)}>
                  {THINKING_LABELS[m]}
                </button>
              ))}
            </div>
            <div className="admin-drawer-row">
              <span>默认思考档位</span>
              <Select value={defaultThinking} onValueChange={(v) => setDefaultThinking(v as ThinkingMode)}>
                <SelectTrigger className="admin-drawer-select" aria-label="默认思考档位"><SelectValue /></SelectTrigger>
                <SelectContent className="admin-select-menu">
                  {thinkingModes.map((m) => <SelectItem key={m} value={m}>{THINKING_LABELS[m]}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
          </section>

          <section className="admin-drawer-section">
            <h3>权限、能力与协议</h3>
            <div className="admin-drawer-row">
              <span>可用范围</span>
              <Select value={accessScope} onValueChange={setAccessScope}>
                <SelectTrigger className="admin-drawer-select" aria-label="可用范围"><SelectValue /></SelectTrigger>
                <SelectContent className="admin-select-menu">
                  {Object.entries(ACCESS_SCOPE_LABELS).map(([val, text]) => <SelectItem key={val} value={val}>{text}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="admin-drawer-row">
              <span>协议覆盖</span>
              <Select value={protocolOverride} onValueChange={setProtocolOverride}>
                <SelectTrigger className="admin-drawer-select" aria-label="协议覆盖"><SelectValue /></SelectTrigger>
                <SelectContent className="admin-select-menu">
                  <SelectItem value="__inherit__">继承服务商协议</SelectItem>
                  <SelectItem value="deepseek_chat_completions">DeepSeek Chat Completions</SelectItem>
                  <SelectItem value="openai_chat_completions">OpenAI Chat Completions</SelectItem>
                  <SelectItem value="openai_responses">OpenAI Responses</SelectItem>
                  <SelectItem value="anthropic_messages">Anthropic Messages</SelectItem>
                  <SelectItem value="google_generative_language">Google Gemini</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="admin-drawer-row"><span>支持图片输入 (Vision)</span><label className="admin-check"><input type="checkbox" checked={supportsVision} onChange={(e) => setSupportsVision(e.target.checked)} />开启</label></div>
            <div className="admin-drawer-row"><span>设为工作台默认模型</span><label className="admin-check"><input type="checkbox" checked={isDefault} onChange={(e) => setIsDefault(e.target.checked)} />默认</label></div>
            <div className="admin-drawer-row"><span>启用此模型</span><label className="admin-check"><input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />{enabled ? "已启用" : "已停用"}</label></div>
          </section>

          {error && <p className="admin-dialog-error" role="alert"><AlertCircle size={15} />{error}</p>}

          <footer className="admin-drawer-foot">
            <button type="button" className="admin-row-action" disabled={saving} onClick={onClose}>取消</button>
            <button type="submit" className="admin-primary-button" disabled={saving}>
              {saving ? <LoaderCircle className="admin-spin" size={14} /> : <Save size={14} />}
              {saving ? "保存中…" : "保存"}
            </button>
          </footer>
        </form>
      </SheetContent>
    </Sheet>
  );
}
