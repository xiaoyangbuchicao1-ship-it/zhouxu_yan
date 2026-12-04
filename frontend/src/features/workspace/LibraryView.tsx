import { useEffect, useRef, useState } from "react";
import { FileText, Search, Trash2, ArrowUpRight, FolderOpen, Upload } from "lucide-react";
import { isImageAttachment } from "../../shared/lib/image-attachment";
import { IconButton, Loading, LoadError } from "../../shared/workspace/Primitives";
import { ActivityIndicator } from "../../shared/workspace/ActivityIndicator";
import { materialStatus, type Resource } from "./api/workbench-api";
import type { useWorkspace } from "./hooks/use-workspace";
export { ResourcePreview } from "./ResourcePreview";
export { MaterialsPanel } from "./MaterialsPanel";

type Workspace = ReturnType<typeof useWorkspace>;

export function LibraryPage({
  ws,
  onPreview,
  onDelete,
}: {
  ws: Workspace;
  onPreview: (r: Resource) => void;
  onDelete: (r: Resource) => void;
}) {
  const [search, setSearch] = useState("");
  const [uploading, setUploading] = useState(false);
  const [failedFiles, setFailedFiles] = useState<File[]>([]);
  const fileInput = useRef<HTMLInputElement>(null);
  const uploadLock = useRef(false);
  const resources = ws.resources.data?.resources || [];
  const filtered = resources.filter((r) =>
    r.filename.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()),
  );

  async function upload(files: File[]) {
    if (uploadLock.current) return;
    uploadLock.current = true;
    setUploading(true);
    const failures: File[] = [];
    for (const file of files) {
      try {
        await ws.api.uploadResource(file);
        await ws.resources.refetch();
      } catch (error) {
        failures.push(file);
        ws.report(error);
      }
    }
    setFailedFiles(failures);
    setUploading(false);
    uploadLock.current = false;
  }

  return (
    <div className="ws-library-page">
      <header className="md-heading">
        <div>
          <h1>资料库</h1>
          <p>上传一次，之后在任何对话里都能选用。</p>
        </div>
        <button
          className="ws-primary-button"
          onClick={() => fileInput.current?.click()}
          disabled={uploading || ws.busy}
        >
          {uploading ? <ActivityIndicator size={17} /> : <Upload size={17} />}
          {uploading ? "正在上传与读取…" : "上传资料"}
        </button>
      </header>
      <input
        ref={fileInput}
        type="file"
        multiple
        className="ws-sr-only"
        tabIndex={-1}
        aria-label="上传资料库文件"
        onChange={(e) => {
          void upload(Array.from(e.target.files || []));
          e.target.value = "";
        }}
      />
      {failedFiles.length > 0 && (
        <div className="ws-interruption" role="alert">
          <p>
            以下文件未完成上传：{failedFiles.map((f) => f.name).join("、")}
            。已完成的文件不会受影响。
          </p>
          <button className="ws-text-button" onClick={() => void upload(failedFiles)} disabled={uploading}>
            重试这些文件
          </button>
          <button className="ws-text-button" onClick={() => setFailedFiles([])}>移除失败项</button>
        </div>
      )}
      <div className="ws-library-toolbar">
        <label className="ws-search">
          <Search size={17} />
          <span className="ws-sr-only">按文件名查找资料</span>
          <input type="search" placeholder="查找资料…" value={search} onChange={(e) => setSearch(e.target.value)} />
        </label>
        <span className="ws-muted">{resources.length} 份资料</span>
      </div>
      {ws.resources.isPending ? (
        <Loading label="正在载入资料库…" />
      ) : ws.resources.isError ? (
        <LoadError retry={() => void ws.resources.refetch()} />
      ) : !resources.length ? (
        <div className="ws-library-empty">
          <FolderOpen size={34} strokeWidth={1.2} />
          <h2>还没有资料</h2>
          <p>支持法律文本、合同范本和研究材料，单份不超过 30 MB。</p>
          <button className="ws-text-button" onClick={() => fileInput.current?.click()} disabled={uploading}>
            上传资料 <ArrowUpRight size={16} />
          </button>
        </div>
      ) : !filtered.length ? (
        <p className="ws-empty-text">没有找到“{search}”相关资料。换个文件名试试。</p>
      ) : (
        <ul className="ws-resource-list">
          {filtered.map((resource) => (
            <li key={resource.id} data-is-image={isImageAttachment(resource.filename, resource.content_type) ? "1" : "0"}>
              <button className="ws-resource-main" onClick={() => onPreview(resource)}>
                <span className="ws-file-icon"><FileText size={22} strokeWidth={1.4} /></span>
                <span>
                  <strong>{resource.filename}</strong>
                  <span className="ws-resource-meta">
                    {materialStatus(resource)}
                    <span>·</span>
                    {resource.conversation_count ?? 0} 个关联对话
                    {resource.issue && <span className="ws-resource-issue">{resource.issue}</span>}
                  </span>
                </span>
              </button>
              <IconButton label={`删除 ${resource.filename}`} disabled={ws.busy || Boolean(ws.turn)} onClick={() => onDelete(resource)}>
                <Trash2 size={17} />
              </IconButton>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
