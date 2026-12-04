import { useState } from "react";
import { AlertCircle, Check, Download, LoaderCircle, Plus } from "lucide-react";
import type { AdminDiscoveredModel, AdminDomesticDefaultResult } from "../api/admin-api";
import { ACCESS_SCOPE_LABELS, formatTokenBudget } from "./model-presets";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../../shared/ui/dialog";

export function DiscoverModelsDialog({
  open,
  providerName,
  models,
  notice,
  onClose,
  onAddModel,
}: {
  open: boolean;
  providerName: string;
  models: AdminDiscoveredModel[];
  notice: string | null;
  onClose: () => void;
  onAddModel: (item: AdminDiscoveredModel) => Promise<void>;
}) {
  const [filter, setFilter] = useState("");
  const [addingId, setAddingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const visible = models.filter((m) => {
    const q = filter.trim().toLowerCase();
    return !q || m.id.toLowerCase().includes(q) || m.label.toLowerCase().includes(q);
  });

  async function handleAdd(item: AdminDiscoveredModel) {
    if (addingId) return;
    setAddingId(item.id);
    setError(null);
    try {
      await onAddModel(item);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "添加模型失败。");
    } finally {
      setAddingId(null);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => { if (!next && !addingId) onClose(); }}>
      <DialogContent className="admin-dialog admin-cc-modal">
        <DialogHeader>
          <DialogTitle><Download size={16} style={{ marginRight: 6 }} />上游可用模型 · {providerName}</DialogTitle>
          <DialogDescription>{notice || `共发现 ${models.length} 个模型，点击即可添加到当前服务商。`}</DialogDescription>
        </DialogHeader>
        <input className="admin-discover-search" placeholder="筛选模型 ID 或名称…" value={filter} onChange={(e) => setFilter(e.target.value)} />
        {error && <p className="admin-dialog-error" role="alert"><AlertCircle size={15} />{error}</p>}
        <div className="admin-discover-list">
          {visible.length === 0 ? <p className="admin-drawer-note">没有匹配的模型。</p> : visible.map((m) => (
            <div key={m.id} className="admin-discover-row">
              <div>
                <strong>{m.label}</strong>
                <small>{m.id}{m.context_tokens ? ` · ${formatTokenBudget(m.context_tokens)}` : ""}</small>
              </div>
              {m.already_added ? (
                <span className="admin-cc-badge"><Check size={12} />已添加</span>
              ) : (
                <button type="button" className="admin-row-action" disabled={Boolean(addingId)} onClick={() => void handleAdd(m)}>
                  {addingId === m.id ? <LoaderCircle className="admin-spin" size={13} /> : <Plus size={13} />}
                  添加
                </button>
              )}
            </div>
          ))}
        </div>
        <DialogFooter>
          <button type="button" className="admin-primary-button" onClick={onClose}>完成</button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function DomesticDefaultDialog({
  preview,
  busy,
  onClose,
  onApply,
}: {
  preview: AdminDomesticDefaultResult | null;
  busy: boolean;
  onClose: () => void;
  onApply: () => Promise<void>;
}) {
  return (
    <Dialog open={Boolean(preview)} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="admin-dialog admin-cc-modal">
        <DialogHeader>
          <DialogTitle>一键国内默认可见性配置</DialogTitle>
          <DialogDescription>
            {preview
              ? `共需调整 ${preview.changes.length} 个模型；生效后默认模型为 ${preview.default_profile_label || "未变更"}，全员开放国产模型 ${preview.domestic_open_count} 个。`
              : "查看国产默认策略调整预览。"}
          </DialogDescription>
        </DialogHeader>
        {preview && (
          <div className="admin-discover-list">
            {preview.changes.length === 0 ? <p className="admin-drawer-note">所有模型均已符合国内默认规则，无需调整。</p> : preview.changes.map((c) => (
              <div key={c.profile_id} className="admin-discover-row">
                <div>
                  <strong>{c.label}</strong>
                  <small>{c.is_domestic ? "国产主流" : "海外/高阶"}</small>
                </div>
                <span className="admin-cc-badge">
                  {ACCESS_SCOPE_LABELS[c.previous_scope] ?? c.previous_scope} → {ACCESS_SCOPE_LABELS[c.target_scope] ?? c.target_scope}
                </span>
              </div>
            ))}
          </div>
        )}
        <DialogFooter>
          <button type="button" className="admin-row-action" disabled={busy} onClick={onClose}>取消</button>
          <button type="button" className="admin-primary-button" disabled={busy || !preview?.changes.length} onClick={() => void onApply()}>
            {busy && <LoaderCircle className="admin-spin" size={14} />}
            确认应用
          </button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
