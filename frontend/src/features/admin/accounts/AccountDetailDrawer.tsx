import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { MessagesSquare, Trash2 } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { createAdminApi, type AdminAccount, type AdminAccountUpdate, type AdminCapability } from "../api/admin-api";
import { MODEL_POLICY_LABELS, SKILL_POLICY_LABELS, summarizeAccountModelPreview, useCapabilities, useModelGroups } from "../lib/admin-capabilities";
import { accountConversationPath } from "../lib/admin-navigation";
import { accountRoleLabel, accountStatusLabel } from "../lib/admin-ui";
import { InitialLoading, InlineError, StatusPill } from "../AdminShared";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "../../../shared/ui/alert-dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "../../../shared/ui/select";
import { SheetDescription, SheetTitle } from "../../../shared/ui/sheet";

const MODEL_POLICIES = Object.keys(MODEL_POLICY_LABELS) as AdminCapability["model_policy"][];
const SKILL_POLICIES = Object.keys(SKILL_POLICY_LABELS) as AdminCapability["skill_policy"][];

function formatUsedBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 ** 3)).toFixed(2)} GB`;
}

function StorageQuotaSection({
  capability,
  saving,
  onUpdate,
}: {
  capability: AdminCapability;
  saving: boolean;
  onUpdate: (change: { material_quota_mb?: number; clear_material_quota?: boolean }) => Promise<boolean>;
}) {
  const initialMode = capability.material_quota_mb === null || capability.material_quota_mb === undefined
    ? "default"
    : capability.material_quota_mb === 0
      ? "unlimited"
      : "custom";
  const [mode, setMode] = useState<"default" | "custom" | "unlimited">(initialMode);
  const [mbText, setMbText] = useState(
    capability.material_quota_mb && capability.material_quota_mb > 0 ? String(capability.material_quota_mb) : "512",
  );

  function selectMode(next: "default" | "custom" | "unlimited") {
    setMode(next);
    if (next === "default" && initialMode !== "default") void onUpdate({ clear_material_quota: true });
    else if (next === "unlimited" && initialMode !== "unlimited") void onUpdate({ material_quota_mb: 0 });
  }

  function saveCustom() {
    const parsed = Number.parseInt(mbText.trim(), 10);
    if (!Number.isFinite(parsed) || parsed < 1 || parsed > 1_048_576) return;
    void onUpdate({ material_quota_mb: parsed });
  }

  return (
    <section className="admin-drawer-section">
      <h3>存储空间</h3>
      <div className="admin-drawer-row">
        <span>已上传</span>
        <strong>{formatUsedBytes(capability.material_used_bytes ?? 0)}</strong>
        <small className="admin-drawer-note">
          {capability.material_quota_mb == null
            ? "跟随系统默认"
            : capability.material_quota_mb === 0
              ? "不限制"
              : `上限 ${capability.material_quota_mb} MB`}
        </small>
      </div>
      <div className="admin-segment" role="radiogroup" aria-label="存储配额模式">
        <button type="button" role="radio" aria-checked={mode === "default"} className={mode === "default" ? "is-active" : ""} disabled={saving} onClick={() => selectMode("default")}>
          跟随默认
        </button>
        <button type="button" role="radio" aria-checked={mode === "custom"} className={mode === "custom" ? "is-active" : ""} disabled={saving} onClick={() => selectMode("custom")}>
          单独限制
        </button>
        <button type="button" role="radio" aria-checked={mode === "unlimited"} className={mode === "unlimited" ? "is-active" : ""} disabled={saving} onClick={() => selectMode("unlimited")}>
          不限制
        </button>
      </div>
      {mode === "custom" && (
        <div className="admin-quota-form">
          <input
            type="number"
            min={1}
            max={1048576}
            step={64}
            aria-label="单人附件上限 (MB)"
            value={mbText}
            disabled={saving}
            onChange={(e) => setMbText(e.target.value)}
          />
          <span>MB</span>
          <button
            type="button"
            className="admin-primary-button"
            disabled={saving || !Number.isFinite(Number.parseInt(mbText, 10)) || Number.parseInt(mbText, 10) < 1}
            onClick={saveCustom}
          >
            {saving ? "保存中…" : "保存"}
          </button>
        </div>
      )}
    </section>
  );
}

export function AccountDetailDrawer({
  account,
  isSelf,
  token,
  busy,
  onAliasUpdated,
  onRequest,
  onRequestDelete,
}: {
  account: AdminAccount;
  isSelf: boolean;
  token: string;
  busy: boolean;
  onAliasUpdated: (updated: AdminAccount) => void;
  onRequest: (update: AdminAccountUpdate) => void;
  onRequestDelete: () => void;
}) {
  const api = useMemo(() => createAdminApi(token), [token]);
  const capabilities = useCapabilities(token);
  const modelGroups = useModelGroups(token);
  const directory = useQuery({ queryKey: ["admin", "model-directory"], queryFn: ({ signal }) => api.modelDirectory(signal), retry: false });
  const [draft, setDraft] = useState<string[] | null>(null);
  const [aliasInput, setAliasInput] = useState(account.alias ?? "");
  const [aliasNoteInput, setAliasNoteInput] = useState(account.alias_note ?? "");
  const [savingAlias, setSavingAlias] = useState(false);
  const [aliasError, setAliasError] = useState<string | null>(null);
  const [confirmDisableModels, setConfirmDisableModels] = useState(false);
  const capability = capabilities.query.data?.accounts.find((item) => item.account_id === account.id);
  const models = useMemo(() => directory.data?.models ?? [], [directory.data]);
  const groups = modelGroups.groups;

  const activePolicy = draft !== null ? "allowlist" : capability?.model_policy;
  const checked = draft ?? (capability?.model_policy === "allowlist" ? capability.allowed_models : null);
  const draftChanged = draft !== null && capability !== undefined
    && (capability.model_policy !== "allowlist" || draft.length !== capability.allowed_models.length || draft.some((id) => !capability.allowed_models.includes(id)));

  const modelPreview = useMemo(
    () => summarizeAccountModelPreview(account.role, capability, models, checked),
    [account.role, capability, checked, models],
  );
  const effectivePreview = modelPreview.active;

  function choosePolicy(policy: AdminCapability["model_policy"]) {
    if (!capability) return;
    if (policy === "allowlist") {
      setDraft([...capability.allowed_models]);
      return;
    }
    setDraft(null);
    if (policy === capability.model_policy) return;
    if (policy === "disabled") {
      setConfirmDisableModels(true);
      return;
    }
    void capabilities.update(account.id, { model_policy: policy });
  }

  function toggleModel(id: string) {
    const base = checked ?? [];
    setDraft(base.includes(id) ? base.filter((item) => item !== id) : [...base, id]);
  }

  async function saveAllowlist() {
    if (!draft?.length) return;
    if (await capabilities.update(account.id, { model_policy: "allowlist", allowed_models: draft })) setDraft(null);
  }

  async function submitAlias(nextAlias: string, nextNote: string) {
    if (savingAlias) return;
    setSavingAlias(true);
    setAliasError(null);
    try {
      const updated = await api.setAccountAlias(account.id, { alias: nextAlias, note: nextNote });
      setAliasInput(updated.alias ?? "");
      setAliasNoteInput(updated.alias_note ?? "");
      onAliasUpdated(updated);
    } catch (cause) {
      setAliasError(cause instanceof Error ? cause.message : "保存备注失败。");
    } finally {
      setSavingAlias(false);
    }
  }

  return (
    <>
      <header className="admin-drawer-head">
        <SheetTitle>{account.alias || account.display_name || account.email}</SheetTitle>
        <SheetDescription>
          {[account.alias && account.display_name ? `原称呼：${account.display_name}` : null, account.email].filter(Boolean).join(" · ")}
        </SheetDescription>
      </header>

      <div className="admin-drawer-body">
        <section className="admin-drawer-section">
          <h3>我的备注别名</h3>
          <form className="admin-alias-card" onSubmit={(event) => { event.preventDefault(); void submitAlias(aliasInput, aliasNoteInput); }}>
            <input type="text" maxLength={80} aria-label="备注别名" placeholder="设置个人备注别名（如：张三 · 课题组）" value={aliasInput} disabled={savingAlias} onChange={(e) => setAliasInput(e.target.value)} />
            <input type="text" maxLength={240} aria-label="简短说明" placeholder="简短说明（选填）" value={aliasNoteInput} disabled={savingAlias} onChange={(e) => setAliasNoteInput(e.target.value)} />
            {aliasError && <p className="admin-form-error" role="alert">{aliasError}</p>}
            <div className="admin-alias-actions">
              {(account.alias || account.alias_note || aliasInput || aliasNoteInput) && (
                <button type="button" className="admin-row-action" disabled={savingAlias} onClick={() => void submitAlias("", "")}>清除</button>
              )}
              <button type="submit" className="admin-primary-button" disabled={savingAlias}>{savingAlias ? "保存中…" : "保存备注"}</button>
            </div>
          </form>
          <p className="admin-drawer-note">仅对你当前管理员账号可见，不影响其他管理员或用户自己的称呼。</p>
        </section>

        <section className="admin-drawer-section">
          <h3>账户</h3>
          <div className="admin-drawer-row">
            <span>状态</span>
            <StatusPill tone={account.status === "active" ? "ok" : "muted"}>{accountStatusLabel(account.status)}</StatusPill>
            {!isSelf && (
              <button type="button" className="admin-row-action" disabled={busy} onClick={() => onRequest({ status: account.status === "active" ? "disabled" : "active" })}>
                {account.status === "active" ? "停用" : "启用"}
              </button>
            )}
          </div>
          <div className="admin-drawer-row">
            <span>角色</span>
            <strong>{accountRoleLabel(account.role)}</strong>
            {!isSelf && (
              <button type="button" className="admin-row-action" disabled={busy} onClick={() => onRequest({ role: account.role === "admin" ? "user" : "admin" })}>
                {account.role === "admin" ? "改为普通用户" : "设为管理员"}
              </button>
            )}
          </div>
          <div className="admin-drawer-row">
            <span>注册 IP</span>
            <code style={{ fontSize: "12px", color: "var(--text-muted)" }}>{account.register_ip || "未知"}</code>
          </div>
          {isSelf && <p className="admin-drawer-note">这是你自己的账户，状态和角色不能自己改。</p>}
        </section>

        {capabilities.query.isPending ? <InitialLoading label="正在读取权限…" />
          : !capability ? <InlineError message={capabilities.query.error instanceof Error ? capabilities.query.error.message : "权限没有加载出来。"} onRetry={() => void capabilities.query.refetch()} />
            : <>
              {capabilities.error && <p className="admin-form-error" role="alert">{capabilities.error}</p>}
              <section className="admin-drawer-section">
                <h3>可用模型</h3>
                <div className="admin-drawer-row">
                  <span>所属分组</span>
                  <Select value={capability.group_id ?? "__none__"} disabled={capabilities.saving} onValueChange={(value) => void capabilities.update(account.id, value === "__none__" ? { clear_group: true } : { group_id: value })}>
                    <SelectTrigger className="admin-drawer-select" aria-label="所属分组"><SelectValue /></SelectTrigger>
                    <SelectContent className="admin-select-menu">
                      <SelectItem value="__none__">未分组（仅默认开放模型）</SelectItem>
                      {groups.map((group) => <SelectItem key={group.id} value={group.id}>{group.name}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
                <div className="admin-segment" role="radiogroup" aria-label="可用模型">
                  {MODEL_POLICIES.map((policy) => (
                    <button key={policy} type="button" role="radio" aria-checked={activePolicy === policy} className={activePolicy === policy ? (policy === "disabled" ? "is-active is-danger" : "is-active") : ""} disabled={capabilities.saving} onClick={() => choosePolicy(policy)}>
                      {MODEL_POLICY_LABELS[policy]}
                    </button>
                  ))}
                </div>
                <div className="admin-effective-models">
                  <span className="admin-drawer-note">当前生效可用模型（{effectivePreview.length} 个）：</span>
                  {effectivePreview.length === 0 ? <p className="admin-drawer-note">{activePolicy === "disabled" ? "已禁用全部模型，工作台将提示暂无可用模型。" : "暂无可用模型"}</p> : (
                    <div className="admin-effective-pills">
                      {effectivePreview.map((item) => <span key={item.profile_id} className="admin-cc-badge">{item.label}<small>{item.source}</small></span>)}
                    </div>
                  )}
                  {modelPreview.inactiveMatching.length > 0 && (
                    <p className="admin-drawer-note">
                      另有 {modelPreview.inactiveMatching.length} 个关联模型尚未在「模型」页启用，开启后即可使用。
                      <Link className="admin-inline-link" to="/admin/models">前往模型页启用</Link>
                    </p>
                  )}
                </div>
                {checked && (
                  <>
                    {directory.isPending ? <InitialLoading label="正在读取模型…" />
                      : directory.isError ? <InlineError message={directory.error instanceof Error ? directory.error.message : "模型没有加载出来。"} onRetry={() => void directory.refetch()} />
                        : models.length === 0 ? <p className="admin-drawer-note">还没有模型，先到「模型」页添加。</p> : (
                          <ul className="admin-check-list">
                            {models.map((model) => (
                              <li key={model.profile_id}>
                                <label className="admin-check">
                                  <input type="checkbox" checked={checked.includes(model.profile_id)} disabled={capabilities.saving} onChange={() => toggleModel(model.profile_id)} />
                                  <span>{model.label}</span>
                                  {!model.enabled && <small>已停用</small>}
                                  {model.access_scope === "admin_only" && <small>仅管理员</small>}
                                </label>
                              </li>
                            ))}
                          </ul>
                        )}
                    {draftChanged && (
                      <div className="admin-drawer-actions">
                        {draft?.length === 0 && <span className="admin-drawer-note">至少选一个模型。</span>}
                        <button type="button" className="admin-row-action" disabled={capabilities.saving} onClick={() => setDraft(null)}>取消</button>
                        <button type="button" className="admin-primary-button" disabled={capabilities.saving || !draft?.length} onClick={() => void saveAllowlist()}>{capabilities.saving ? "保存中…" : "保存"}</button>
                      </div>
                    )}
                  </>
                )}
              </section>

              <section className="admin-drawer-section">
                <h3>技能</h3>
                <div className="admin-drawer-row">
                  <span>可用技能</span>
                  <Select value={capability.skill_policy} disabled={capabilities.saving} onValueChange={(value) => void capabilities.update(account.id, { skill_policy: value as AdminCapability["skill_policy"] })}>
                    <SelectTrigger className="admin-drawer-select" aria-label="可用技能"><SelectValue /></SelectTrigger>
                    <SelectContent className="admin-select-menu">
                      {SKILL_POLICIES.map((policy) => <SelectItem key={policy} value={policy}>{SKILL_POLICY_LABELS[policy]}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
                <div className="admin-drawer-row">
                  <span>上传技能</span>
                  <label className="admin-check">
                    <input type="checkbox" checked={capability.can_upload_skill} disabled={capabilities.saving} onChange={(event) => void capabilities.update(account.id, { can_upload_skill: event.target.checked })} />
                    允许
                  </label>
                </div>
              </section>

              <StorageQuotaSection
                key={`${account.id}-${capability.material_quota_mb ?? "default"}`}
                capability={capability}
                saving={capabilities.saving}
                onUpdate={(change) => capabilities.update(account.id, change)}
              />
            </>}
      </div>

      <footer className="admin-drawer-foot">
        <Link className="admin-row-action" to={accountConversationPath(account.id)}><MessagesSquare size={15} />查看会话</Link>
        {!isSelf && (
          <button type="button" className="admin-row-action is-danger" disabled={busy} onClick={onRequestDelete}>
            <Trash2 size={15} />删除账户
          </button>
        )}
      </footer>

      <AlertDialog open={confirmDisableModels} onOpenChange={(next) => { if (!next) setConfirmDisableModels(false); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>禁用「{account.alias || account.display_name || account.email}」的全部模型？</AlertDialogTitle>
            <AlertDialogDescription>
              {account.role === "admin"
                ? "该账户目前是管理员。禁用后对方在工作台将无法选择任何模型、也不能发起对话，确定继续吗？"
                : "禁用后该账户在工作台将无法选择任何模型，也不能发起对话。"}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" onClick={() => {
              setConfirmDisableModels(false);
              void capabilities.update(account.id, { model_policy: "disabled" });
            }}>确认禁用</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
