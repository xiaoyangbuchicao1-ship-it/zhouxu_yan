"""海事统一检索服务：直连 OpenSearch + CorpusSourceRepository 全文与法典聚合。"""

from __future__ import annotations

import logging
from urllib.parse import quote

from backend.adapters.search.corpus_reader import CorpusSourceRepository
from backend.adapters.search.sources import (
    _paper_reference,
    case_source_id,
    law_source_id,
)
from backend.config.settings import Settings
from backend.contracts.schemas.core import PortError
from backend.core.errors import AppError

logger = logging.getLogger(__name__)
_UNAVAILABLE_CODES = {"law_search_unavailable", "case_search_unavailable", "paper_search_unavailable"}


def group_law_hits(hits: list[dict]) -> list[dict]:
    """按 document_id / document_name 将同一部法规的多条命中条文聚合为单张法规文档卡。"""
    grouped: dict[str, dict] = {}
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        doc_name = str(hit.get("document_name") or hit.get("title") or "").strip()
        doc_id = str(hit.get("document_id") or "").strip()
        key = doc_id or doc_name or str(hit.get("chunk_id") or hit.get("id") or "")
        if not key:
            continue
        score_raw = hit.get("score")
        score = float(score_raw) if isinstance(score_raw, (int, float)) else 0.0
        article_item = {
            "chunk_id": hit.get("chunk_id") or hit.get("id"),
            "article_no": hit.get("article_no") or hit.get("locator") or "",
            "version_status": hit.get("version_status") or hit.get("legal_status") or ("现行" if hit.get("is_current", hit.get("current")) else "历史"),
            "excerpt": hit.get("excerpt") or hit.get("text") or hit.get("chunk_text") or "",
            "source_id": hit.get("source_id"),
            "score": score,
        }
        entry = grouped.get(key)
        if entry is None:
            entry = {
                "document_id": doc_id or key,
                "document_name": doc_name or doc_id or key,
                "version_status": article_item["version_status"],
                "version_date": hit.get("version_date") or hit.get("version"),
                "source_id": hit.get("source_id"),
                "max_score": score,
                "matched_articles": [article_item],
            }
            grouped[key] = entry
        else:
            entry["matched_articles"].append(article_item)
            if score > entry["max_score"]:
                entry["max_score"] = score
                if hit.get("source_id") and not entry.get("source_id"):
                    entry["source_id"] = hit["source_id"]

    result = list(grouped.values())
    for card in result:
        card["matched_articles"].sort(key=lambda a: float(a.get("score") or 0.0), reverse=True)
    result.sort(key=lambda c: float(c.get("max_score") or 0.0), reverse=True)
    return result


class MaritimeSearchService:
    """共享 agent 的 OpenSearch 检索层，不维护重复 SQLite。"""

    def __init__(
        self,
        settings: Settings,
        *,
        law_retriever=None,
        case_retriever=None,
        paper_retriever=None,
        source_repo: CorpusSourceRepository | None = None,
    ):
        self.settings = settings
        self.law_retriever = law_retriever
        self.case_retriever = case_retriever
        self.paper_retriever = paper_retriever
        self.source_repo = source_repo or CorpusSourceRepository(settings)

    async def opensearch_status(self) -> dict:
        retriever = self.law_retriever
        if retriever is None or not hasattr(retriever, "client"):
            return {"available": False, "counts": {}, "errors": {"cluster": "uninitialized"}}
        aliases = {
            "laws": self.settings.rag.read_alias,
            "cases": self.settings.cases.read_alias,
        }
        if self.settings.research_cards.enabled:
            aliases["papers"] = self.settings.research_cards.information_alias
        counts: dict[str, int] = {}
        errors: dict[str, str] = {}
        for kind, alias in aliases.items():
            try:
                resp = await retriever.client.get(f"/{alias}/_count")
                resp.raise_for_status()
                data = resp.json()
                if data.get("_shards", {}).get("failed", 0):
                    errors[kind] = "shards_failed"
                    continue
                cnt = int(data.get("count", 0))
                if cnt > 0:
                    counts[kind] = cnt
                else:
                    errors[kind] = "empty_index"
            except Exception as exc:
                errors[kind] = type(exc).__name__
        return {"available": bool(counts), "counts": counts, "errors": errors}

    async def search(self, *, query: str, kind: str = "laws", current_only: bool = True, limit: int = 8) -> dict:
        clean_q = (query or "").strip()
        if not 2 <= len(clean_q) <= 500:
            raise AppError("invalid_search_query", "请输入 2 至 500 字查询内容。", status_code=422)

        try:
            if kind == "laws":
                if self.law_retriever is None:
                    raise LookupError("law_search_unavailable")
                return await self._search_laws(clean_q, current_only=current_only, limit=limit)
            if kind == "cases":
                if self.case_retriever is None:
                    raise LookupError("case_search_unavailable")
                return await self._search_cases(clean_q, limit=limit)
            if kind == "information_cards":
                if self.paper_retriever is None:
                    raise LookupError("paper_search_unavailable")
                return await self._search_papers(clean_q, limit=limit)
        except PortError as exc:
            raise AppError("search_unavailable", "检索服务暂时不可用，请稍后重试。", status_code=503, recoverable=True) from exc
        except LookupError as exc:
            code = str(exc) if str(exc) in _UNAVAILABLE_CODES else "search_unavailable"
            raise AppError(code, "检索索引尚未就绪，请稍后重试。", status_code=503, recoverable=True) from exc
        except Exception as exc:
            logger.exception("maritime_search_failed kind=%s", kind)
            raise AppError("search_unavailable", "检索服务异常，请稍后重试。", status_code=503, recoverable=True) from exc
        raise AppError("invalid_search_kind", "不支持的检索类型。", status_code=422)

    async def _search_laws(self, query: str, *, current_only: bool, limit: int) -> dict:
        filters = [{"term": {"kind": "article"}}]
        if current_only:
            filters.append({"term": {"is_current": True}})
        hits = await self.law_retriever._search(
            {
                "size": min(max(limit * 3, limit), 30),
                "_source": {"excludes": ["embedding", "vector", "embed_text"]},
                "query": {
                    "bool": {
                        "must": [{"multi_match": {"query": query, "fields": ["document_name^4", "article_no^3", "chunk_text"]}}],
                        "filter": filters,
                    }
                },
            }
        )
        items: list[dict] = []
        for hit in hits:
            src = hit.get("_source") or {}
            cid = src.get("chunk_id") or hit.get("_id")
            doc_name = str(src.get("document_name") or "").strip()
            article_no = str(src.get("article_no") or "").strip()
            version_date = src.get("version_date") or None
            sid = law_source_id(doc_name, article_no, version_date) if (doc_name and article_no) else None
            raw_locator = article_no or src.get("section_path") or ""
            if isinstance(raw_locator, list):
                locator = " / ".join(str(part).strip() for part in raw_locator if str(part).strip())
            else:
                locator = str(raw_locator)
            items.append(
                {
                    "id": cid,
                    "chunk_id": cid,
                    "source_id": sid,
                    "kind": "laws",
                    "document_id": src.get("document_id"),
                    "document_name": doc_name or src.get("document_name"),
                    "title": doc_name or src.get("document_name"),
                    "article_no": locator,
                    "locator": locator,
                    "text": src.get("chunk_text") or "",
                    "excerpt": src.get("chunk_text") or "",
                    "current": src.get("is_current"),
                    "is_current": src.get("is_current"),
                    "version": version_date,
                    "version_date": version_date,
                    "legal_status": src.get("legal_status"),
                    "score": hit.get("_score") or 0.0,
                    "source_url": f"/api/workspace/sources/{quote(sid, safe='')}" if sid else None,
                }
            )
        groups = group_law_hits(items)[:limit]
        return {"query": query, "kind": "laws", "engine": "opensearch", "items": items[:limit], "groups": groups}

    async def _search_cases(self, query: str, *, limit: int) -> dict:
        data = await self.case_retriever.search(query, limit=limit)
        items: list[dict] = []
        for row in data.get("items", []):
            cid = str(row.get("case_id") or row.get("id") or "").strip()
            title = str(row.get("title") or "").strip()
            snap = row.get("snapshot_id") or data.get("snapshot_id")
            excerpt = str(row.get("excerpt") or row.get("text") or "")
            sid = case_source_id(cid, title, snap) if (cid and title) else None
            items.append(
                {
                    "id": row.get("reference_id") or row.get("chunk_id") or cid,
                    "case_id": row.get("case_id"),
                    "source_id": sid,
                    "kind": "cases",
                    "title": title,
                    "text": excerpt,
                    "excerpt": excerpt,
                    "locator": f"原文位置 {row['start']}–{row['end']}" if row.get("start") is not None and row.get("end") is not None else None,
                    "current": None,
                    "version": None,
                    "source_url": f"/api/workspace/sources/{quote(sid, safe='')}" if sid else None,
                }
            )
        return {"query": query, "kind": "cases", "engine": "opensearch", "items": items}

    async def _search_papers(self, query: str, *, limit: int) -> dict:
        data = await self.paper_retriever.search(query, limit=limit)
        items: list[dict] = []
        for card in data.get("items", []):
            ref = _paper_reference(card)
            if ref is None:
                continue
            sid = ref["source_id"]
            items.append(
                {
                    **ref,
                    "id": card["card_id"],
                    "kind": "information_cards",
                    "text": card.get("summary") or card.get("excerpt") or "",
                    "current": None,
                    "version": ref.get("version_date"),
                    "source_url": f"/api/workspace/sources/{quote(sid, safe='')}",
                }
            )
        return {"query": query, "kind": "information_cards", "engine": "opensearch", "items": items}
