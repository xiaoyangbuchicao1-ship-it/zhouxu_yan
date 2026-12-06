import { useState, type FormEvent } from "react";
import { AlertCircle, Eye, EyeOff, FlaskConical, LoaderCircle, Save } from "lucide-react";
import {
  createAdminApi,
  type AdminModelProvider,
  type AdminProviderCreate,
  type AdminProviderUpdate,
  type ModelProtocol,
} from "../api/admin-api";
import {
  API_FORMATS,
  PROVIDER_TEMPLATES,
  authStyleForProtocol,
  ecosystemFromProtocol,
  probeErrorText,
  resolveProtocol,
  type ApiEcosystem,
  type OpenAISubMode,
} from "./model-presets";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "../../../shared/ui/sheet";

export function ProviderDrawer({
  open,
  provider,
  token,
  encryptionReady,
  onClose,
  onSaved,
}: {
  open: boolean;
  provider: AdminModelProvider | null;
  token: string;
  encryptionReady: boolean;
  onClose: () => void;
  onSaved: (saved: AdminModelProvider, message: string) => void;
}) {
  const isEdit = Boolean(provider);
  const initialProto: ModelProtocol = provider?.default_protocol ?? "openai_chat_completions";
  const initialEco = ecosystemFromProtocol(initialProto);
  const initialSub: OpenAISubMode = initialProto === "openai_responses" ? "openai_responses" : "openai_chat_completions";

  const [presetKey, setPresetKey] = useState(provider?.preset_type ?? "siliconflow");
  const [name, setName] = useState(provider?.name ?? "硅基流动");
  const [ecosystem, setEcosystem] = useState<ApiEcosystem>(initialEco);
  const [openAiMode, setOpenAiMode] = useState<OpenAISubMode>(initialSub);
  const [baseUrl, setBaseUrl] = useState(provider?.base_url ?? "https://api.siliconflow.cn/v1");
  const [noKey, setNoKey] = useState(provider ? provider.auth_style === "none" : false);
  const [apiKey, setApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [enabled, setEnabled] = useState(provider?.enabled ?? true);
  const [notes, setNotes] = useState(provider?.notes ?? "");
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [probeMsg, setProbeMsg] = useState<string | null>(null);

  const api = createAdminApi(token);
  const activeProtocol = resolveProtocol(ecosystem, openAiMode, provider?.default_protocol);

  function selectTemplate(key: string) {
    const tpl = PROVIDER_TEMPLATES.find((t) => t.key === key);
    if (!tpl) return;
    setPresetKey(tpl.key);
    if (tpl.name) setName(tpl.name);
    setEcosystem(tpl.ecosystem);
    setOpenAiMode(tpl.openAiMode);
    setBaseUrl(tpl.baseUrl);
    setNoKey(Boolean(tpl.noKey));
    setError(null);
  }

  async function handleTestProvider() {
    if (!provider || testing) return;
    setTesting(true);
    setProbeMsg(null);
    setError(null);
    try {
      const res = await api.testProvider(provider.id);
      if (res.ok) setProbeMsg(`连通正常${res.latency_ms != null ? ` (${res.latency_ms} ms)` : ""}`);
      else setError(probeErrorText(res.error_code));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "测活失败。");
    } finally {
      setTesting(false);
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const cleanName = name.trim();
    const cleanUrl = baseUrl.trim();
    if (!cleanName || !cleanUrl) {
      setError("请填写服务商名称与接口地址。");
      return;
    }
    if (!noKey && !apiKey.trim() && (!isEdit || !provider?.credential_configured || provider.auth_style === "none")) {
      setError("请填写 API Key。");
      return;
    }
    setSaving(true);
    setError(null);
    setProbeMsg(null);
    try {
      const auth_style = authStyleForProtocol(activeProtocol, noKey);
      if (isEdit && provider) {
        const patch: AdminProviderUpdate = {
          name: cleanName,
          notes: notes.trim(),
          default_protocol: activeProtocol,
          auth_style,
          base_url: cleanUrl,
          enabled,
        };
        if (!noKey && apiKey.trim()) {
          patch.credential_mode = "encrypted_db";
          patch.api_key = apiKey.trim();
        }
        const saved = await api.updateProvider(provider.id, patch);
        onSaved(saved, `已更新服务商「${saved.name}」`);
      } else {
        const payload: AdminProviderCreate = {
          name: cleanName,
          notes: notes.trim() || undefined,
          preset_type: presetKey,
          default_protocol: activeProtocol,
          auth_style,
          base_url: cleanUrl,
          enabled,
          credential_mode: noKey ? "env_ref" : "encrypted_db",
          api_key: !noKey && apiKey.trim() ? apiKey.trim() : undefined,
        };
        const saved = await api.createProvider(payload);
        onSaved(saved, `已新增服务商「${saved.name}」`);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "保存服务商失败。");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Sheet open={open} onOpenChange={(next) => { if (!next && !saving) onClose(); }}>
      <SheetContent side="right" className="admin-dialog admin-drawer">
        <header className="admin-drawer-head">
          <SheetTitle>{isEdit ? `编辑服务商 · ${provider?.name}` : "新增模型服务商"}</SheetTitle>
          <SheetDescription>{isEdit ? "修改接口地址、协议或密钥（留空密钥保持不变）。" : "选择预设模板或填写兼容接口，密钥仅加密保存在服务端。"}</SheetDescription>
        </header>

        <form className="admin-drawer-body admin-model-form" onSubmit={(e) => void handleSubmit(e)}>
          {!isEdit && (
            <section className="admin-drawer-section">
              <h3>快速模板</h3>
              <div className="admin-chip-grid">
                {PROVIDER_TEMPLATES.map((tpl) => (
                  <button key={tpl.key} type="button" className={`admin-chip-btn ${presetKey === tpl.key ? "is-active" : ""}`} onClick={() => selectTemplate(tpl.key)}>
                    {tpl.label}
                  </button>
                ))}
              </div>
            </section>
          )}

          <label className="admin-cc-field">
            <span>显示名称</span>
            <input required maxLength={60} placeholder="例如 DeepSeek / 硅基流动" value={name} onChange={(e) => setName(e.target.value)} />
          </label>

          <section className="admin-drawer-section">
            <h3>接口格式</h3>
            <div className="admin-chip-grid">
              {API_FORMATS.map((fmt) => {
                const selected = ecosystem === fmt.ecosystem && (!fmt.openAiMode || openAiMode === fmt.openAiMode);
                return (
                  <button
                    key={fmt.key}
                    type="button"
                    className={`admin-chip-btn ${selected ? "is-active" : ""}`}
                    onClick={() => {
                      setEcosystem(fmt.ecosystem);
                      if (fmt.openAiMode) setOpenAiMode(fmt.openAiMode);
                    }}
                  >
                    {fmt.label}
                  </button>
                );
              })}
            </div>
          </section>

          <label className="admin-cc-field">
            <span>Base URL</span>
            <input required type="url" placeholder="https://api.example.com/v1" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} />
          </label>

          <div className="admin-drawer-row">
            <span>无需密钥（本地服务）</span>
            <label className="admin-check">
              <input type="checkbox" checked={noKey} onChange={(e) => setNoKey(e.target.checked)} />
              免鉴权
            </label>
          </div>

          {!noKey && (
            <label className="admin-cc-field">
              <span>
                API Key
                <i>{isEdit && provider?.credential_configured ? `已配置 ${provider.api_key_hint || "密钥"}（留空不改）` : encryptionReady ? "加密入库" : "加密密钥未配置"}</i>
              </span>
              <div className="admin-secret-input">
                <input
                  type={showKey ? "text" : "password"}
                  autoComplete="new-password"
                  placeholder={isEdit && provider?.credential_configured ? "留空保持现有密钥不变…" : "sk-..."}
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                />
                <button type="button" aria-label={showKey ? "隐藏密钥" : "显示密钥"} onClick={() => setShowKey((v) => !v)}>
                  {showKey ? <EyeOff size={15} /> : <Eye size={15} />}
                </button>
              </div>
            </label>
          )}

          <label className="admin-cc-field">
            <span>备注<i>选填</i></span>
            <input maxLength={160} placeholder="用途说明" value={notes} onChange={(e) => setNotes(e.target.value)} />
          </label>

          <div className="admin-drawer-row">
            <span>启用此服务商</span>
            <label className="admin-check">
              <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
              {enabled ? "已启用" : "已停用"}
            </label>
          </div>

          {probeMsg && <p className="admin-success" role="status">{probeMsg}</p>}
          {error && <p className="admin-dialog-error" role="alert"><AlertCircle size={15} />{error}</p>}

          <footer className="admin-drawer-foot">
            {isEdit && (
              <button type="button" className="admin-row-action" disabled={testing || saving} onClick={() => void handleTestProvider()}>
                {testing ? <LoaderCircle className="admin-spin" size={14} /> : <FlaskConical size={14} />}
                测试连接
              </button>
            )}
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
