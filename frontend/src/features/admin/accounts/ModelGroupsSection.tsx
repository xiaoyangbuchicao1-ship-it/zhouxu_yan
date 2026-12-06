import { useState, type FormEvent } from "react";
import { AlertCircle, Pencil, Plus, Trash2 } from "lucide-react";
import type { AdminModelGroup, AdminModelProfile } from "../api/admin-api";
import { InitialLoading, LoadError } from "../AdminShared";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../../../shared/ui/dialog";

export function ModelGroupsPanel({
  loading,
  error,
  groups,
  modelLabelMap,
  onRetry,
  onCreate,
  onEdit,
  onDelete,
}: {
  loading: boolean;
  error: string | null;
  groups: AdminModelGroup[];
  modelLabelMap: Map<string, AdminModelProfile>;
  onRetry: () => void;
  onCreate: () => void;
  onEdit: (group: AdminModelGroup) => void;
  onDelete: (group: AdminModelGroup) => void;
}) {
  if (loading) return <InitialLoading label="正在读取权限分组…" />;
  if (error) return <LoadError message={error} onRetry={onRetry} />;
  return (
    <section aria-label="权限分组">
      <p className="admin-tabs-hint">
        未分组用户仅可使用「全员默认」的中国主流模型；将用户加入某分组后，将额外解锁该组勾选的模型（如海外或高阶模型）。
      </p>
      {groups.length === 0 ? (
        <div className="admin-empty-state">
          <p>还没有权限分组，创建一个用来管理海外或高阶模型权限。</p>
          <button type="button" className="admin-primary-button" onClick={onCreate}>
            <Plus size={15} />
            新建分组
          </button>
        </div>
      ) : (
        <div className="admin-group-grid">
          {groups.map((group) => (
            <article key={group.id} className="admin-group-card">
              <header className="admin-group-card-head">
                <div>
                  <strong>{group.name}</strong>
                  <span className="admin-group-members">{group.member_count} 位成员</span>
                </div>
                <div className="admin-cc-row-actions">
                  <button
                    type="button"
                    className="admin-cc-icon-btn"
                    title="编辑分组"
                    aria-label={`编辑分组 ${group.name}`}
                    onClick={() => onEdit(group)}
                  >
                    <Pencil size={14} />
                  </button>
                  <button
                    type="button"
                    className="admin-cc-icon-btn is-danger"
                    title="删除分组"
                    aria-label={`删除分组 ${group.name}`}
                    onClick={() => onDelete(group)}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </header>
              {group.description && <p className="admin-group-desc">{group.description}</p>}
              <div className="admin-group-models">
                {group.allowed_models.length === 0 ? (
                  <span className="admin-drawer-note">未勾选额外模型</span>
                ) : (
                  group.allowed_models.map((id) => {
                    const model = modelLabelMap.get(id);
                    const disabled = model ? !model.enabled : false;
                    return (
                      <span
                        key={id}
                        className={disabled ? "admin-cc-badge is-unverified" : "admin-cc-badge"}
                        title={disabled ? "尚未在「模型」页启用，开启后对成员生效" : undefined}
                      >
                        {model?.label ?? id}
                        {disabled && <small>未启用</small>}
                      </span>
                    );
                  })
                )}
              </div>
              {(() => {
                const disabledCount = group.allowed_models.filter((id) => modelLabelMap.get(id)?.enabled === false).length;
                return disabledCount > 0 ? (
                  <p className="admin-drawer-note">组内 {disabledCount} 个模型尚未在「模型」页启用，开启后才会生效。</p>
                ) : null;
              })()}
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

export function ModelGroupDialog({
  mode,
  group,
  models,
  busy,
  onClose,
  onSubmit,
}: {
  mode: "create" | "edit";
  group?: AdminModelGroup;
  models: AdminModelProfile[];
  busy: boolean;
  onClose: () => void;
  onSubmit: (value: { name: string; description: string; allowed_models: string[] }) => Promise<void>;
}) {
  const [name, setName] = useState(group?.name ?? "");
  const [description, setDescription] = useState(group?.description ?? "");
  const [selected, setSelected] = useState<string[]>(group?.allowed_models ?? []);
  const [error, setError] = useState<string | null>(null);

  const groupedCandidates = models.filter((m) => m.access_scope === "allowlist");
  const openModels = models.filter((m) => m.access_scope === "all");

  function toggle(id: string) {
    setSelected((cur) => (cur.includes(id) ? cur.filter((item) => item !== id) : [...cur, id]));
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const cleanName = name.trim();
    if (!cleanName) {
      setError("请填写分组名称。");
      return;
    }
    setError(null);
    try {
      await onSubmit({ name: cleanName, description: description.trim(), allowed_models: selected });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "保存分组失败。");
    }
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
      <DialogContent className="admin-dialog admin-cc-modal">
        <DialogHeader>
          <DialogTitle>{mode === "create" ? "新建权限分组" : `编辑分组「${group?.name}」`}</DialogTitle>
          <DialogDescription>勾选该分组额外开放的模型；全员默认模型对所有人自动可用。</DialogDescription>
        </DialogHeader>
        <form className="admin-cc-modal-form" onSubmit={(e) => void handleSubmit(e)}>
          <div className="admin-cc-grid-2">
            <label className="admin-cc-field">
              <span>分组名称</span>
              <input required maxLength={80} placeholder="例如 课题组 / 海外模型组" value={name} onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="admin-cc-field">
              <span>备注说明<i>选填</i></span>
              <input maxLength={240} placeholder="例如 开放 Claude 与 GPT" value={description} onChange={(e) => setDescription(e.target.value)} />
            </label>
          </div>
          <div className="admin-group-pick-box">
            <h3>需分组授权的模型 ({groupedCandidates.length})</h3>
            {groupedCandidates.length === 0 ? (
              <p className="admin-drawer-note">当前没有设置为「按分组授权」的模型，可在模型页将海外模型设为按分组授权。</p>
            ) : (
              <ul className="admin-check-list">
                {groupedCandidates.map((model) => (
                  <li key={model.profile_id}>
                    <label className="admin-check">
                      <input type="checkbox" checked={selected.includes(model.profile_id)} disabled={busy} onChange={() => toggle(model.profile_id)} />
                      <span>{model.label}</span>
                      {!model.enabled && <small>已停用</small>}
                    </label>
                  </li>
                ))}
              </ul>
            )}
            {openModels.length > 0 && (
              <p className="admin-drawer-note">
                已全员默认开放（组员自动继承）：{openModels.map((m) => m.label).join("、")}
              </p>
            )}
          </div>
          {error && <p className="admin-dialog-error" role="alert"><AlertCircle size={15} />{error}</p>}
          <DialogFooter>
            <button type="button" className="admin-row-action" disabled={busy} onClick={onClose}>取消</button>
            <button type="submit" className="admin-primary-button" disabled={busy}>{busy ? "保存中…" : "保存分组"}</button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
