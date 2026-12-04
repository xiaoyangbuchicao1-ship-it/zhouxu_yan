import { useEffect, useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { FileText, Maximize2, Minimize2 } from "lucide-react";
import { isImageAttachment } from "../../shared/lib/image-attachment";
import { Loading, LoadError, Modal } from "../../shared/workspace/Primitives";
import { materialStatus, type Resource } from "./api/workbench-api";
import type { useWorkspace } from "./hooks/use-workspace";

type Workspace = ReturnType<typeof useWorkspace>;

export function ResourcePreview({
  resource,
  ws,
  close,
}: {
  resource: Resource | null;
  ws: Workspace;
  close: () => void;
}) {
  const isImage = Boolean(resource && isImageAttachment(resource.filename, resource.content_type));
  const [viewTab, setViewTab] = useState<"image" | "text">("image");
  const [zoomed, setZoomed] = useState(false);
  const [imageUrl, setImageUrl] = useState<string | null>(null);

  useEffect(() => {
    setViewTab(isImage ? "image" : "text");
    setZoomed(false);
  }, [resource?.id, isImage]);

  const imageQuery = useQuery({
    queryKey: [...ws.scope, "material-blob", resource?.id],
    queryFn: ({ signal }) => ws.api.materialBlob(resource!.id, signal),
    enabled: Boolean(resource && isImage),
    retry: false,
  });

  useEffect(() => {
    if (!imageQuery.data) {
      setImageUrl(null);
      return;
    }
    const url = URL.createObjectURL(imageQuery.data);
    setImageUrl(url);
    return () => {
      URL.revokeObjectURL(url);
    };
  }, [imageQuery.data]);

  const passages = useInfiniteQuery({
    queryKey: [...ws.scope, "passages", resource?.id],
    queryFn: ({ signal, pageParam }) => ws.api.passages(resource!.id, signal, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    enabled: Boolean(resource),
    retry: false,
  });

  const chunks = passages.data?.pages.flatMap((page) => page.chunks) ?? [];
  const notices = [...new Set(passages.data?.pages.flatMap((page) => page.notices ?? []) ?? [])];

  return (
    <Modal
      open={Boolean(resource)}
      onOpenChange={(open) => {
        if (!open) close();
      }}
      title={resource?.filename || "资料内容"}
      description={
        isImage && viewTab === "image"
          ? "正在预览原始图片，也可切换查看解析文本。"
          : "此处展示服务已读取的正文片段，不是原文件预览。"
      }
      side="right"
    >
      {resource && (
        <div className="ws-preview-body">
          <div className="ws-preview-header-row">
            <p className="ws-status-line">
              <FileText size={16} />
              {materialStatus(resource)}
              {resource.issue && ` · ${resource.issue}`}
            </p>
            {isImage && (
              <div className="ws-preview-tabs" role="tablist" aria-label="附件预览方式">
                <button
                  type="button"
                  role="tab"
                  aria-selected={viewTab === "image"}
                  className={viewTab === "image" ? "is-active" : ""}
                  onClick={() => setViewTab("image")}
                >
                  原图预览
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={viewTab === "text"}
                  className={viewTab === "text" ? "is-active" : ""}
                  onClick={() => setViewTab("text")}
                >
                  图片识别文本
                </button>
                {viewTab === "image" && imageUrl && (
                  <button type="button" className="ws-preview-zoom-btn" onClick={() => setZoomed((v) => !v)}>
                    {zoomed ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
                    {zoomed ? "适应" : "原尺寸"}
                  </button>
                )}
              </div>
            )}
          </div>
          {isImage && viewTab === "image" ? (
            imageQuery.isPending ? (
              <Loading label="正在载入原图…" />
            ) : imageQuery.isError ? (
              <LoadError retry={() => void imageQuery.refetch()} />
            ) : imageUrl ? (
              <div className={`ws-image-preview-stage ${zoomed ? "is-zoomed" : ""}`}>
                <img src={imageUrl} alt={resource.filename} />
              </div>
            ) : null
          ) : passages.isPending ? (
            <Loading label="正在载入正文…" />
          ) : passages.isError ? (
            <LoadError retry={() => void passages.refetch()} />
          ) : !chunks.length ? (
            <p className="ws-muted">尚未读到可展示的正文。可检查文件内容后重新上传。</p>
          ) : (
            chunks.map((passage) => (
              <section className="ws-passage" key={passage.id}>
                {(passage.locator || passage.heading_path) && (
                  <h3>
                    {[
                      passage.locator,
                      Array.isArray(passage.heading_path) ? passage.heading_path.join(" / ") : passage.heading_path,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </h3>
                )}
                <p>{passage.text}</p>
                {passage.enabled === false && <span className="ws-muted">此段不参与检索</span>}
              </section>
            ))
          )}
          {(!isImage || viewTab === "text") && notices.map((notice) => <p className="ws-muted" key={notice}>{notice}</p>)}
          {(!isImage || viewTab === "text") && passages.hasNextPage && (
            <button
              type="button"
              className="ws-secondary-button"
              disabled={passages.isFetchingNextPage}
              onClick={() => void passages.fetchNextPage()}
            >
              {passages.isFetchingNextPage ? "载入中…" : "加载更多"}
            </button>
          )}
        </div>
      )}
    </Modal>
  );
}
