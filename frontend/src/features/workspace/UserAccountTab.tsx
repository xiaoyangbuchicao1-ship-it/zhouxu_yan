import { useEffect, useState, type FormEvent } from "react";
import { KeyRound, LogOut, ShieldCheck } from "lucide-react";
import type { AccountSummary } from "../../shared/api/account-settings-api";
import type { AuthSession } from "../../shared/auth/auth-session";

export function UserAccountTab({
  account,
  summary,
  summaryLoading,
  onUpdateDisplayName,
  onChangePassword,
  onSignOut,
  flashStatus,
  flashError,
}: {
  account: AuthSession["account"];
  summary?: AccountSummary | null;
  summaryLoading?: boolean;
  onUpdateDisplayName: (displayName: string) => Promise<AuthSession["account"]>;
  onChangePassword: (currentPassword: string, newPassword: string) => Promise<void>;
  onSignOut?: () => void;
  flashStatus: (msg: string) => void;
  flashError: (err: unknown) => void;
}) {
  const [displayName, setDisplayName] = useState(account.display_name || "");
  const [savingProfile, setSavingProfile] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [savingPassword, setSavingPassword] = useState(false);

  useEffect(() => {
    setDisplayName(account.display_name || "");
  }, [account.display_name]);

  async function submitDisplayName(event: FormEvent) {
    event.preventDefault();
    const cleaned = displayName.trim();
    if (!cleaned) {
      flashError(new Error("请输入显示称呼。"));
      return;
    }
    setSavingProfile(true);
    try {
      await onUpdateDisplayName(cleaned);
      flashStatus("称呼已更新。");
    } catch (error) {
      flashError(error);
    } finally {
      setSavingProfile(false);
    }
  }

  async function submitPasswordChange(event: FormEvent) {
    event.preventDefault();
    if (!currentPassword) { flashError(new Error("请输入当前密码。")); return; }
    if ([...newPassword].length < 12) { flashError(new Error("新密码至少需要 12 位字符。")); return; }
    if (newPassword !== confirmPassword) { flashError(new Error("两次输入的新密码不一致。")); return; }
    setSavingPassword(true);
    try {
      await onChangePassword(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      flashStatus("密码已更新。");
    } catch (error) {
      flashError(error);
    } finally {
      setSavingPassword(false);
    }
  }

  const caps = summary?.capabilities;

  return (
    <div className="ws-uc-rows">
      <div className="ws-uc-row">
        <div className="ws-uc-row-label">
          <h3>显示称呼</h3>
          <p>显示在侧栏的名字。</p>
        </div>
        <form onSubmit={submitDisplayName} className="ws-uc-row-ctrl">
          <input
            id="uc-display-name"
            aria-label="显示称呼"
            className="ws-uc-input"
            value={displayName}
            maxLength={80}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder="输入称呼"
          />
          <button type="submit" className="ws-uc-secondary-btn" disabled={savingProfile}>
            {savingProfile ? "保存中…" : "保存"}
          </button>
        </form>
      </div>
      <hr className="ws-uc-divider" />

      <form className="ws-uc-section" onSubmit={submitPasswordChange}>
        <div className="ws-uc-section-head">
          <h3><KeyRound size={14} aria-hidden="true" className="text-[#89aacc]" />修改密码</h3>
          <p>新密码至少 12 位。</p>
        </div>
        <div className="ws-uc-pwd-grid">
          <input type="password" aria-label="当前密码" className="ws-uc-input" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value)} placeholder="当前密码" autoComplete="current-password" />
          <input type="password" aria-label="新密码" className="ws-uc-input" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} placeholder="新密码" autoComplete="new-password" />
          <input type="password" aria-label="确认新密码" className="ws-uc-input" value={confirmPassword} onChange={(e) => setConfirmPassword(e.target.value)} placeholder="确认新密码" autoComplete="new-password" />
        </div>
        <div className="mt-3 flex justify-end">
          <button type="submit" className="ws-uc-secondary-btn" disabled={savingPassword}>
            {savingPassword ? "提交中…" : "更新密码"}
          </button>
        </div>
      </form>
      <hr className="ws-uc-divider" />

      <div className="ws-uc-section">
        <div className="ws-uc-section-head">
          <h3><ShieldCheck size={14} aria-hidden="true" className="text-[#89aacc]" />我的权限</h3>
        </div>
        {summaryLoading && !caps ? (
          <p className="text-xs text-[#8f9eb0]">读取中…</p>
        ) : (
          <dl className="ws-uc-kv">
            <div>
              <dt>可用模型</dt>
              <dd>
                {caps?.model_policy === "disabled"
                  ? "已停用"
                  : caps?.model_policy === "allowlist"
                    ? caps.allowed_model_labels.join("、") || "暂未分配"
                    : "全部已启用模型"}
              </dd>
            </div>
            <div>
              <dt>技能权限</dt>
              <dd>
                {caps?.skill_policy === "disabled"
                  ? "已停用"
                  : caps?.can_upload_skill
                    ? "内置技能，可上传自己的技能"
                    : "内置技能"}
              </dd>
            </div>
          </dl>
        )}
      </div>

      {onSignOut && (
        <>
          <hr className="ws-uc-divider" />
          <div className="ws-uc-signout-row">
            <button type="button" className="ws-uc-danger-btn" onClick={onSignOut}>
              <LogOut size={14} aria-hidden="true" />
              退出登录
            </button>
          </div>
        </>
      )}
    </div>
  );
}
