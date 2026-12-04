import { useEffect, useMemo, useState } from "react";
import { ArrowUpRight, BookOpen, Search, X } from "lucide-react";
import { Loading, Modal } from "../../shared/workspace/Primitives";
import { SourcePreview } from "../../shared/workspace/SourcePreview";
import {
  maritimeApi,
  type CorpusSource,
  type LawDocumentGroup,
  type SearchResult,
} from "./api/maritime-api";
import Skills from "./Skills";
import "./styles/maritime-search.css";
import "./styles/maritime-skills.css";

export type OfficePage = "skills" | "research";
const LABEL_FOR = { skills: "技能", research: "海事检索" };
const errorText = (e: unknown) => (e instanceof Error ? e.message : "操作未完成，请重试。");

function publicLocator(source: CorpusSource) {
  if (source.kind === "cases") return "";
  if (Array.isArray(source.locator)) return source.locator.filter(Boolean).join(" · ");
  return source.locator || "法规原文";
}

export default function MaritimeSearchPage({
  page,
  token,
  accountId,
}: {
  page: OfficePage;
  token: string;
  accountId: string;
}) {
  const api = useMemo(() => maritimeApi(token), [token]);
  const [error, setError] = useState("");
  useEffect(() => setError(""), [page]);

  return (
    <section className="maritime-desk" aria-label={LABEL_FOR[page]}>
      {error && page !== "skills" && (
        <div className="md-error" role="alert">
          {error}
          <button onClick={() => setError("")} aria-label="关闭提示">
            <X size={16} />
          </button>
        </div>
      )}
      {page === "skills" && <Skills api={api} accountId={accountId} onError={setError} error={error} />}
      {page === "research" && <ResearchView api={api} accountId={accountId} onError={setError} />}
    </section>
  );
}

function ResearchView({
  api,
  accountId,
  onError,
}: {
  api: ReturnType<typeof maritimeApi>;
  accountId: string;
  onError: (text: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<"laws" | "cases" | "information_cards">("laws");
  const [current, setCurrent] = useState(true);
  const [result, setResult] = useState<SearchResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [modalText, setModalText] = useState<{ title: string; text: string } | null>(null);
  const [sourceId, setSourceId] = useState<string | null>(null);

  async function search() {
    setBusy(true);
    onError("");
    setResult(null);
    try {
      setResult(await api.search(query, kind, current));
    } catch (e) {
      onError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  function openLawHit(group: LawDocumentGroup, idx = 0) {
    const art = group.matched_articles[idx];
    const targetSourceId = art?.source_id || group.source_id;
    if (targetSourceId) {
      setSourceId(targetSourceId);
      return;
    }
    setModalText({
      title: `${group.document_name}${art?.article_no ? ` · ${art.article_no}` : ""}`,
      text: art?.excerpt || "暂无摘要文本。",
    });
  }

  const lawGroups = kind === "laws" && Array.isArray(result?.groups) && result.groups.length > 0 ? result.groups : null;

  return (
    <>
      <div className="md-heading">
        <div>
          <h1>海事检索</h1>
          <p>按法典聚合检索现行法规、海事案例与论文资料。</p>
        </div>
      </div>
      <form
        className="md-search"
        onSubmit={(e) => {
          e.preventDefault();
          void search();
        }}
      >
        <div className="md-tabs">
          <button type="button" aria-pressed={kind === "laws"} onClick={() => { setKind("laws"); setResult(null); }}>
            法规与公约
          </button>
          <button type="button" aria-pressed={kind === "cases"} onClick={() => { setKind("cases"); setResult(null); }}>
            海事案例
          </button>
          <button type="button" aria-pressed={kind === "information_cards"} onClick={() => { setKind("information_cards"); setResult(null); }}>
            论文资料
          </button>
        </div>
        <label className="md-search-field">
          <Search size={20} />
          <input
            aria-label="海事检索关键词"
            value={query}
            minLength={2}
            maxLength={500}
            required
            onChange={(e) => setQuery(e.target.value)}
            placeholder={
              kind === "laws"
                ? "例如：承运人 货损 责任限制"
                : kind === "cases"
                  ? "例如：提单 货损 无单放货"
                  : "例如：海上保险 代位求偿"
            }
          />
          <button className="ws-primary-button" disabled={busy}>
            {busy ? "检索中…" : "检索"}
          </button>
        </label>
        {kind === "laws" && (
          <label className="md-check">
            <input type="checkbox" checked={current} onChange={(e) => setCurrent(e.target.checked)} />
            只看现行有效的
          </label>
        )}
      </form>
      {busy && <Loading label="正在检索…" />}
      {!result && !busy && (
        <div className="md-empty md-research-empty">
          <BookOpen size={32} strokeWidth={1.2} />
          <p>输入主题或条文关键词开始检索。</p>
        </div>
      )}
      {result && (
        <>
          <div className="md-result-info">
            <span>
              {lawGroups
                ? `命中 ${lawGroups.length} 部相关法规`
                : `显示前 ${result.items.length} 条最相关的资料`}
            </span>
          </div>
          {lawGroups ? (
            lawGroups.map((group) => (
              <article className="md-result" key={group.document_id}>
                <span className="md-result-kind is-law">法规</span>
                <div className="md-result-copy">
                  <h2>{group.document_name}</h2>
                  <p className="md-result-locator">
                    {[group.version_status, group.version_date].filter(Boolean).join(" · ")}
                    {group.matched_articles.length > 0 ? ` · 命中 ${group.matched_articles.length} 条` : ""}
                  </p>
                  {group.matched_articles.length > 0 && (
                    <div className="md-law-articles">
                      {group.matched_articles.map((art, idx) => (
                        <button
                          key={`${group.document_id}:${art.chunk_id || idx}`}
                          type="button"
                          className="md-law-chip"
                          onClick={() => openLawHit(group, idx)}
                        >
                          {art.article_no || `命中条文 ${idx + 1}`}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <button className="ws-text-button md-result-open" onClick={() => openLawHit(group, 0)}>
                  查看原文 <ArrowUpRight size={15} />
                </button>
              </article>
            ))
          ) : (
            result.items.map((item) => (
              <article className="md-result" key={item.id}>
                <span className={"md-result-kind " + (kind === "laws" ? "is-law" : kind === "information_cards" ? "is-paper" : "is-case")}>
                  {kind === "laws" ? "法规" : kind === "cases" ? "案例" : "论文"}
                </span>
                <div className="md-result-copy">
                  <h2>{item.title}</h2>
                  {publicLocator(item) && <p className="md-result-locator">{publicLocator(item)}</p>}
                </div>
                <button
                  className="ws-text-button md-result-open"
                  onClick={() => {
                    if (item.source_id) setSourceId(item.source_id);
                    else setModalText({ title: item.title, text: item.text });
                  }}
                >
                  查看原文 <ArrowUpRight size={15} />
                </button>
              </article>
            ))
          )}
          {!lawGroups && !result.items.length && (
            <div className="md-empty">本次没有匹配结果，可尝试更换关键词。</div>
          )}
        </>
      )}
      <Modal
        open={Boolean(modalText)}
        onOpenChange={(open) => { if (!open) setModalText(null); }}
        title={modalText?.title || "原文"}
        description="舟序资料库中的完整原文"
      >
        <div className="md-source-text">{modalText?.text}</div>
      </Modal>
      <SourcePreview api={api} scope={["maritime", accountId]} sourceId={sourceId} onClose={() => setSourceId(null)} />
    </>
  );
}
