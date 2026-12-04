import { useState } from "react";
import { ArrowUpRight, Check, FileText, Library, Search } from "lucide-react";
import { IconButton, Loading, LoadError } from "../../shared/workspace/Primitives";
import { materialStatus, type Resource } from "./api/workbench-api";
import type { useWorkspace } from "./hooks/use-workspace";

type Workspace = ReturnType<typeof useWorkspace>;

export function MaterialsPanel({
  ws,
  id,
  onPreview,
  goLibrary,
}: {
  ws: Workspace;
  id?: string;
  onPreview: (r: Resource) => void;
  goLibrary: () => void;
}) {
  const [tab, setTab] = useState<"current" | "library">("current");
  const [search, setSearch] = useState("");
  const current = ws.detail.data;
  const selected = current?.linked_resources || [];
  const sent = current?.messages.flatMap((m) => m.materials || []) || [];
  const files = [...(current?.pending_materials || []), ...sent];
  const available = (ws.resources.data?.resources || []).filter((r) =>
    r.filename.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()),
  );
  const receiving = ws.turn?.state === "receiving";

  async function toggleResource(resource: Resource) {
    await ws.act(async () => {
      const conversationId = await ws.ensureConversation();
      const removing = selected.some((r) => r.id === resource.id);
      await ws.api.link(conversationId, resource.id, removing);
      ws.stageMaterial(conversationId, resource, removing);
    });
  }

  return (
    <div className="ws-materials-panel">
      <div className="ws-panel-tabs" role="tablist" aria-label="资料范围">
        {(["current", "library"] as const).map((value) => (
          <button
            key={value}
            role="tab"
            id={`tab-${value}`}
            aria-controls={`panel-${value}`}
            aria-selected={tab === value}
            tabIndex={tab === value ? 0 : -1}
            onClick={() => setTab(value)}
            onKeyDown={(e) => {
              if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
                e.preventDefault();
                const next = e.key === "Home" ? "current" : e.key === "End" ? "library" : tab === "current" ? "library" : "current";
                setTab(next);
                document.getElementById(`tab-${next}`)?.focus();
              }
            }}
          >
            {value === "current" ? "当前对话" : "从资料库选用"}
          </button>
        ))}
      </div>
      <div className="ws-panel-scroll" role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === "current" ? (
          <>
            <section className="ws-panel-section">
              <h3>已选资料<span>{selected.length}</span></h3>
              {selected.length ? (
                <ul className="ws-panel-files">
                  {selected.map((r) => (
                    <li key={r.id}>
                      <FileText size={17} />
                      <span>
                        <strong>{r.filename}</strong>
                        <small>{materialStatus(r)}{r.issue ? ` · ${r.issue}` : ""}</small>
                      </span>
                      <IconButton label={`查看 ${r.filename}`} onClick={() => onPreview(r)}>
                        <ArrowUpRight size={15} />
                      </IconButton>
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="ws-panel-empty">
                  <Library size={24} strokeWidth={1.2} />
                  <span>还没有关联资料库文件</span>
                </div>
              )}
            </section>
            <section className="ws-panel-section">
              <h3>对话附件<span>{files.length}</span></h3>
              {files.length ? (
                <ul className="ws-panel-files">
                  {files.map((file) => (
                    <li key={file.id}>
                      <FileText size={17} />
                      <span>
                        <strong>{file.filename}</strong>
                        <small>{materialStatus(file)}{file.issue ? ` · ${file.issue}` : ""}</small>
                      </span>
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="ws-panel-empty">
                  <FileText size={24} strokeWidth={1.2} />
                  <span>还没有添加附件</span>
                </div>
              )}
            </section>
            {!id && <p className="ws-panel-footnote">选择资料或上传附件时，将为你建立新对话。</p>}
          </>
        ) : (
          <>
            <p className="ws-panel-intro">选择与问题相关的资料，为这段对话提供依据。</p>
            <label className="ws-search">
              <Search size={16} />
              <span className="ws-sr-only">搜索可选资料</span>
              <input type="search" placeholder="按文件名查找" value={search} onChange={(e) => setSearch(e.target.value)} />
            </label>
            {ws.resources.isPending ? (
              <Loading />
            ) : ws.resources.isError ? (
              <LoadError retry={() => void ws.resources.refetch()} />
            ) : !available.length ? (
              <div className="ws-panel-empty">
                <Library size={24} strokeWidth={1.2} />
                <span>{search ? "没有找到相关资料" : "资料库还是空的"}</span>
                <button className="ws-text-button" onClick={goLibrary}>前往资料库 <ArrowUpRight size={15} /></button>
              </div>
            ) : (
              <ul className="ws-picker-list">
                {available.map((resource) => {
                  const checked = selected.some((r) => r.id === resource.id);
                  return (
                    <li key={resource.id}>
                      <button
                        className={`ws-resource-toggle ${checked ? "is-selected" : ""}`}
                        onClick={() => void toggleResource(resource)}
                        disabled={ws.busy || receiving}
                        aria-pressed={checked}
                      >
                        <span className="ws-checkbox">{checked && <Check size={13} />}</span>
                        <span>
                          <strong>{resource.filename}</strong>
                          <small>{materialStatus(resource)}</small>
                        </span>
                      </button>
                      <IconButton label={`查看 ${resource.filename} 的正文`} onClick={() => onPreview(resource)}>
                        <ArrowUpRight size={15} />
                      </IconButton>
                    </li>
                  );
                })}
              </ul>
            )}
          </>
        )}
      </div>
    </div>
  );
}
