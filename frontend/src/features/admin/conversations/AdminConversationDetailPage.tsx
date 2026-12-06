import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { AlertCircle, ArrowLeft, Check, Download, ExternalLink, LoaderCircle, Maximize2, Minimize2, Trash2 } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import {
  createAdminApi,
  type AdminConversationRun,
  type AdminConversationSource,
  type AdminPassageListResponse,
  type AdminSourceDocument,
} from "../api/admin-api";
import { accountConversationPath } from "../lib/admin-navigation";
import { useAdminOutlet } from "../AdminLayout";
import { modeLabel, sourceKindLabel } from "../lib/admin-format";
import { InitialLoading, InlineError, LoadError, PageHeader, RefreshButton } from "../AdminShared";
import { AdminRunCard } from "./AdminRunCard";
import { RunTraceDrawer } from "../observability/RunTraceDrawer";
import { ToolUsagePanel } from "./ToolUsagePanel";
import { isImageAttachment } from "../../../shared/lib/image-attachment";
import { isNavigableHref } from "../../../shared/lib/safe-href";
import { Markdown } from "../../../shared/workspace/PublicMarkdown";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "../../../shared/ui/alert-dialog";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "../../../shared/ui/dialog";

export default function AdminConversationDetailPage() {
  const { accountId = "", conversationId = "" } = useParams();
  const navigate = useNavigate();
  const { token, ownAccountId } = useAdminOutlet();
  const api = createAdminApi(token);

  const [extraRuns, setExtraRuns] = useState<AdminConversationRun[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);

  const [sourcePreview, setSourcePreview] = useState<{
    source: AdminConversationSource;
    loading: boolean;
    doc: AdminSourceDocument | null;
    error: string | null;
  } | null>(null);

  const [materialPreview, setMaterialPreview] = useState<{
    materialId: string;
    filename: string;
    isImage: boolean;
    tab: "image" | "text";
    zoomed: boolean;
    imageLoading: boolean;
    imageUrl: string | null;
    imageError: string | null;
    loading: boolean;
    loadingMore: boolean;
    data: AdminPassageListResponse | null;
    error: string | null;
  } | null>(null);
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [deletingRun, setDeletingRun] = useState<AdminConversationRun | null>(null);
  const [traceRunId, setTraceRunId] = useState<string | null>(null);
  const [deletingAccountOpen, setDeletingAccountOpen] = useState(false);
  const [mutating, setMutating] = useState(false);
  const [mutationError, setMutationError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  useEffect(() => {
    const url = materialPreview?.imageUrl;
    return () => { if (url) URL.revokeObjectURL(url); };
  }, [materialPreview?.imageUrl]);

  const detailQuery = useQuery({
    queryKey: ["admin", "account", accountId, "conversation", conversationId],
    queryFn: () => api.conversationDetail(accountId, conversationId, { limit: 50 }),
    retry: false,
    placeholderData: (previous) => previous,
  });
  const detail = detailQuery.data;
  const usageQuery = useQuery({
    queryKey: ["admin", "account", accountId, "conversation", conversationId, "tool-usage"],
    queryFn: ({ signal }) => api.conversationToolUsage(accountId, conversationId, signal),
    retry: false,
  });

  useEffect(() => {
    setExtraRuns([]);
    setNextCursor(detail?.next_cursor ?? null);
  }, [accountId, conversationId, detail]);

  async function loadMoreRuns() {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    try {
      const next = await api.conversationDetail(accountId, conversationId, { cursor: nextCursor, limit: 50 });
      setExtraRuns((prev) => [...prev, ...next.runs]);
      setNextCursor(next.next_cursor);
    } finally {
      setLoadingMore(false);
    }
  }

  async function openSourcePreview(source: AdminConversationSource) {
    setSourcePreview({ source, loading: true, doc: null, error: null });
    try {
      const doc = await api.sourceDocument(source.source_id);
      setSourcePreview({ source, loading: false, doc, error: null });
    } catch (cause) {
      const message = cause && typeof cause === "object" && "status" in cause && cause.status === 404
        ? "资料库里没有这条来源的原文。"
        : cause instanceof Error ? cause.message : "原文没有加载出来。";
      setSourcePreview({ source, loading: false, doc: null, error: message });
    }
  }

  async function openMaterialPreview(materialId: string, filename: string, mediaType?: string) {
    setDownloadError(null);
    const isImage = isImageAttachment(filename, mediaType);
    setMaterialPreview({
      materialId, filename, isImage, tab: isImage ? "image" : "text", zoomed: false,
      imageLoading: isImage, imageUrl: null, imageError: null, loading: true, loadingMore: false, data: null, error: null,
    });
    if (isImage) {
      void api.materialBlob(materialId).then((blob) => {
        const objectUrl = URL.createObjectURL(blob);
        setMaterialPreview((prev) => {
          if (!prev || prev.materialId !== materialId) { URL.revokeObjectURL(objectUrl); return prev; }
          return { ...prev, imageLoading: false, imageUrl: objectUrl, imageError: null };
        });
      }).catch((cause) => {
        setMaterialPreview((prev) => (prev && prev.materialId === materialId ? { ...prev, imageLoading: false, imageError: cause instanceof Error ? cause.message : "原图暂时无法加载。" } : prev));
      });
    }
    try {
      const data = await api.materialPassages(materialId);
      setMaterialPreview((prev) => (prev && prev.materialId === materialId ? { ...prev, loading: false, loadingMore: false, data, error: null } : prev));
    } catch (cause) {
      setMaterialPreview((prev) => (prev && prev.materialId === materialId ? { ...prev, loading: false, loadingMore: false, data: null, error: cause instanceof Error ? cause.message : "附件内容暂时无法读取。" } : prev));
    }
  }

  async function loadMoreMaterialPassages() {
    if (!materialPreview?.data?.next_cursor || materialPreview.loadingMore) return;
    const { materialId, data } = materialPreview;
    setMaterialPreview((prev) => (prev ? { ...prev, loadingMore: true } : prev));
    try {
      const next = await api.materialPassages(materialId, data.next_cursor);
      setMaterialPreview((prev) => (prev && prev.data ? { ...prev, loadingMore: false, data: { ...next, chunks: [...prev.data.chunks, ...next.chunks] } } : prev));
    } catch (cause) {
      setMaterialPreview((prev) => (prev ? { ...prev, loadingMore: false, error: cause instanceof Error ? cause.message : "加载更多片段失败。" } : prev));
    }
  }

  async function handleDownloadMaterial(materialId: string, filename: string) {
    if (downloadingKey) return;
    setDownloadingKey(`mat:${materialId}`);
    setDownloadError(null);
    try { await api.downloadMaterial(materialId, filename); }
    catch (cause) { setDownloadError(cause instanceof Error ? cause.message : "下载附件失败，请稍后重试。"); }
    finally { setDownloadingKey(null); }
  }

  async function handleDownloadArtifact(runId: string, artifactId: string, filename: string) {
    if (downloadingKey) return;
    setDownloadingKey(`art:${artifactId}`);
    setDownloadError(null);
    try { await api.downloadRunArtifact(accountId, conversationId, runId, artifactId, filename); }
    catch (cause) { setDownloadError(cause instanceof Error ? cause.message : "下载交付文件失败，请稍后重试。"); }
    finally { setDownloadingKey(null); }
  }

  const allRuns = [...(detail?.runs ?? []), ...extraRuns].filter((item, idx, arr) => arr.findIndex((other) => other.run_id === item.run_id) === idx);
  const owner = detail?.account;
  const ownerLabel = owner ? (owner.alias ? `${owner.alias}（${owner.display_name || owner.email}）` : owner.display_name || owner.email) : null;
  const headerDesc = [detail ? modeLabel(detail.conversation.mode) : null, ownerLabel, `${allRuns.length} 次运行`].filter(Boolean).join(" · ");
  const canDeleteAccount = Boolean(accountId && owner && accountId !== ownAccountId);

  async function confirmDeleteRun() {
    if (!deletingRun || mutating) return;
    setMutating(true);
    setMutationError(null);
    setSuccess(null);
    try {
      await api.deleteTask(deletingRun.run_id);
      setDeletingRun(null);
      setSuccess("已删除这条任务记录");
      void detailQuery.refetch();
    } catch (cause) {
      setMutationError(cause instanceof Error ? cause.message : "删除任务失败，请稍后重试。");
    } finally {
      setMutating(false);
    }
  }

  async function confirmDeleteAccount() {
    if (!canDeleteAccount || mutating) return;
    setMutating(true);
    setMutationError(null);
    setSuccess(null);
    try {
      await api.deleteAccount(accountId, { force: true });
      setDeletingAccountOpen(false);
      navigate("/admin/accounts", { replace: true });
    } catch (cause) {
      setMutationError(cause instanceof Error ? cause.message : "删除账户失败，请稍后重试。");
    } finally {
      setMutating(false);
    }
  }

  return (
    <div className="admin-route-page">
      <Link className="admin-back-link" to={accountConversationPath(accountId)}><ArrowLeft size={15} />返回会话列表</Link>
      {!detail && detailQuery.isPending ? <InitialLoading label="正在读取会话详情与检索依据…" />
        : !detail ? <LoadError message={detailQuery.error instanceof Error ? detailQuery.error.message : "会话暂时不可用。"} onRetry={() => void detailQuery.refetch()} />
          : <>
            <PageHeader
              title={detail.conversation.title}
              description={headerDesc}
              action={
                <div className="admin-cc-header-actions">
                  <RefreshButton loading={detailQuery.isFetching} onClick={() => void detailQuery.refetch()} />
                  {canDeleteAccount && (
                    <button type="button" className="admin-row-action is-danger" onClick={() => { setMutationError(null); setDeletingAccountOpen(true); }}>
                      <Trash2 size={14} aria-hidden="true" />删除账号
                    </button>
                  )}
                </div>
              }
            />
            {success && <p className="admin-success" role="status"><Check size={16} />{success}</p>}
            {detailQuery.isError && <InlineError message={detailQuery.error instanceof Error ? detailQuery.error.message : "刷新没有完成。"} onRetry={() => void detailQuery.refetch()} />}
            {downloadError && <InlineError message={downloadError} />}
            <section className="admin-run-list" aria-label="会话运行记录">
              {allRuns.length === 0 ? <p className="admin-empty">还没有运行记录。</p> : allRuns.map((run) => (
                <AdminRunCard
                  key={run.run_id} run={run} downloadingKey={downloadingKey}
                  usage={<ToolUsagePanel loading={usageQuery.isPending} error={usageQuery.isError ? (usageQuery.error instanceof Error ? usageQuery.error.message : "没有加载出来。") : null} usage={usageQuery.data?.runs.find((u) => u.run_id === run.run_id) ?? null} />}
                  onInspectSource={(src) => void openSourcePreview(src)}
                  onPreviewMaterial={(id, name, mediaType) => void openMaterialPreview(id, name, mediaType)}
                  onDownloadMaterial={(id, name) => void handleDownloadMaterial(id, name)}
                  onDownloadArtifact={(runId, artId, name) => void handleDownloadArtifact(runId, artId, name)}
                  onDeleteRun={(target) => { setMutationError(null); setDeletingRun(target); }}
                  onOpenTrace={(target) => setTraceRunId(target.run_id)}
                />
              ))}
            </section>
            {nextCursor && (
              <div className="admin-load-more">
                <button type="button" className="admin-page-button" disabled={loadingMore} onClick={() => void loadMoreRuns()}>
                  {loadingMore && <LoaderCircle className="admin-spin" size={15} />}
                  {loadingMore ? "加载中…" : "加载更多记录"}
                </button>
              </div>
            )}
          </>}

      <Dialog open={Boolean(sourcePreview)} onOpenChange={(open) => { if (!open) setSourcePreview(null); }}>
        <DialogContent className="admin-dialog admin-source-dialog">
          <DialogHeader>
            <DialogTitle>{sourcePreview ? `${sourceKindLabel(sourcePreview.source.kind ?? null)} · ${sourcePreview.source.title}` : "来源原文"}</DialogTitle>
            <DialogDescription>
              {[sourcePreview?.source.locator, sourcePreview?.source.section, sourcePreview?.source.version_date, sourcePreview?.source.version_label, sourcePreview?.source.authors].filter(Boolean).join(" · ") || "用户检索到的公开来源详情"}
            </DialogDescription>
          </DialogHeader>
          <div className="admin-source-body">
            {sourcePreview?.loading ? <div className="admin-loading" style={{ minHeight: 160 }}><LoaderCircle className="admin-spin" size={18} />正在读取资料全文…</div>
              : sourcePreview?.doc ? <>
                <div className="admin-source-prose"><Markdown content={sourcePreview.doc.text} /></div>
                {isNavigableHref(sourcePreview.doc.source_url) && <a href={sourcePreview.doc.source_url} target="_blank" rel="noopener noreferrer" className="admin-cc-inline-link">查看原始链接<ExternalLink size={13} /></a>}
              </> : <p className="admin-cc-hint">{sourcePreview?.error}</p>}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(materialPreview)} onOpenChange={(open) => { if (!open) setMaterialPreview(null); }}>
        <DialogContent className="admin-dialog admin-source-dialog">
          <DialogHeader>
            <DialogTitle>{materialPreview ? `用户附件 · ${materialPreview.filename}` : "用户附件"}</DialogTitle>
            <DialogDescription>
              {materialPreview?.isImage && materialPreview.tab === "image" ? "正在预览原始上传图片（可切换到图片识别文本查看解析内容）"
                : materialPreview?.data ? `解析状态：${materialPreview.data.parse_status} · 已显示 ${materialPreview.data.chunks.length} 段` : "查看已解析的正文片段或下载原始附件"}
            </DialogDescription>
          </DialogHeader>
          <div className="admin-source-body">
            {materialPreview && (
              <div className="admin-preview-toolbar">
                <div className="admin-row-actions" style={{ justifyContent: "flex-start" }}>
                  {materialPreview.isImage && (
                    <div className="admin-segment" role="tablist" aria-label="附件预览视图">
                      <button type="button" role="tab" aria-selected={materialPreview.tab === "image"} className={materialPreview.tab === "image" ? "is-active" : ""} onClick={() => setMaterialPreview((p) => (p ? { ...p, tab: "image" } : p))}>原图预览</button>
                      <button type="button" role="tab" aria-selected={materialPreview.tab === "text"} className={materialPreview.tab === "text" ? "is-active" : ""} onClick={() => setMaterialPreview((p) => (p ? { ...p, tab: "text" } : p))}>图片识别文本</button>
                    </div>
                  )}
                  <button type="button" className="admin-row-action" disabled={downloadingKey !== null} onClick={() => void handleDownloadMaterial(materialPreview.materialId, materialPreview.filename)}>
                    {downloadingKey === `mat:${materialPreview.materialId}` ? <LoaderCircle className="admin-spin" size={14} /> : <Download size={14} />}
                    下载原文件
                  </button>
                </div>
                {materialPreview.isImage && materialPreview.tab === "image" && materialPreview.imageUrl && (
                  <button type="button" className="admin-row-action" onClick={() => setMaterialPreview((p) => (p ? { ...p, zoomed: !p.zoomed } : p))}>
                    {materialPreview.zoomed ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
                    {materialPreview.zoomed ? "适应窗口" : "原始尺寸"}
                  </button>
                )}
              </div>
            )}
            {materialPreview?.isImage && materialPreview.tab === "image" ? (
              materialPreview.imageLoading ? <div className="admin-loading" style={{ minHeight: 220 }}><LoaderCircle className="admin-spin" size={18} />正在加载原始图片…</div>
                : materialPreview.imageUrl ? <div className={`admin-image-preview-stage ${materialPreview.zoomed ? "is-zoomed" : ""}`}><img src={materialPreview.imageUrl} alt={materialPreview.filename} /></div>
                  : <p className="admin-cc-hint">{materialPreview.imageError || "图片暂时无法显示。"}</p>
            ) : materialPreview?.loading ? <div className="admin-loading" style={{ minHeight: 160 }}><LoaderCircle className="admin-spin" size={18} />正在读取附件内容…</div>
              : materialPreview?.data ? <>
                {materialPreview.data.notices.length > 0 && <p className="admin-cc-hint">{materialPreview.data.notices.join(" ")}</p>}
                {materialPreview.data.chunks.length === 0 ? <p className="admin-cc-hint">这份附件暂未提取出文本内容，请直接点击上方「下载原文件」。</p> : (
                  <ul className="admin-passage-list">
                    {materialPreview.data.chunks.map((chunk) => (
                      <li key={chunk.id} className="admin-passage-item">
                        <div className="admin-passage-meta">
                          <span>#{chunk.ordinal}</span>
                          {chunk.locator && <span>{chunk.locator}</span>}
                          {chunk.heading_path && chunk.heading_path.length > 0 && <span>{chunk.heading_path.join(" / ")}</span>}
                        </div>
                        <pre className="admin-passage-text">{chunk.text}</pre>
                      </li>
                    ))}
                  </ul>
                )}
                {materialPreview.data.next_cursor && (
                  <div className="admin-load-more">
                    <button type="button" className="admin-page-button" disabled={materialPreview.loadingMore} onClick={() => void loadMoreMaterialPassages()}>
                      {materialPreview.loadingMore && <LoaderCircle className="admin-spin" size={14} />}
                      {materialPreview.loadingMore ? "加载中…" : "加载更多片段"}
                    </button>
                  </div>
                )}
              </> : <p className="admin-cc-hint">{materialPreview?.error}</p>}
          </div>
        </DialogContent>
      </Dialog>

      <AlertDialog open={Boolean(deletingRun)} onOpenChange={(open) => { if (!open && !mutating) setDeletingRun(null); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>删除这条任务记录？</AlertDialogTitle>
            <AlertDialogDescription>若任务仍在运行会先强制终止，删除后将从会话与待处理列表中移除，无法恢复。</AlertDialogDescription>
          </AlertDialogHeader>
          {mutationError && <p className="admin-dialog-error" role="alert"><AlertCircle size={16} />{mutationError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mutating}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" disabled={mutating} onClick={(e) => { e.preventDefault(); void confirmDeleteRun(); }}>{mutating ? "删除中…" : "确认删除"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={deletingAccountOpen} onOpenChange={(open) => { if (!open && !mutating) setDeletingAccountOpen(false); }}>
        <AlertDialogContent className="admin-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>永久删除这个账户？</AlertDialogTitle>
            <AlertDialogDescription>将终止该账户未结束的任务，并永久删除 {owner?.email} 及其全部会话、资料和文件，删除后无法恢复。</AlertDialogDescription>
          </AlertDialogHeader>
          {mutationError && <p className="admin-dialog-error" role="alert"><AlertCircle size={16} />{mutationError}</p>}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mutating}>取消</AlertDialogCancel>
            <AlertDialogAction className="admin-danger-button" disabled={mutating} onClick={(e) => { e.preventDefault(); void confirmDeleteAccount(); }}>{mutating ? "删除中…" : "永久删除"}</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <RunTraceDrawer runId={traceRunId} onClose={() => setTraceRunId(null)} />
    </div>
  );
}
