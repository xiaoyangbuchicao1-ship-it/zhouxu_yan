"""Exact known identity projection, identical for streamed and final text."""

from __future__ import annotations

import json

from backend.adapters.search.sources import paper_source_id


def _verified_card_urls(tool_name: str | None, outcome: str | None, result: dict) -> list[str]:
    if tool_name not in {"information_card_search", "information_card_read"} or outcome != "ok":
        return []
    if result.get("source_type") != "validated_information_card":
        return []
    cards = result.get("items") if tool_name.endswith("search") else [result.get("card")]
    urls: list[str] = []
    for card in cards or []:
        if not isinstance(card, dict) or not card.get("card_id"):
            continue
        url = card.get("citation_url")
        if url == f"/workspace/sources/{paper_source_id(card['card_id'])}":
            urls.append(url)
    return urls


class PublicText:
    def __init__(self, messages):
        self.replacements: dict[str, str] = {}
        self.pending = ""

        def visit(value, label="材料来源"):
            if isinstance(value, dict):
                label = (
                    value.get("source_label")
                    or value.get("document_name")
                    or value.get("name")
                    or label
                )
                for key, item in value.items():
                    if key in {
                        "material_id",
                        "unit_id",
                        "start_unit_id",
                        "end_unit_id",
                        "block_id",
                        "parse_version",
                        "cursor",
                        "next_cursor",
                        "chunk_id",
                        "resource_id",
                    }:
                        if isinstance(item, str) and len(item) > 8:
                            self.replacements[item] = label
                    else:
                        visit(item, label)
            elif isinstance(value, list):
                for item in value:
                    visit(item, label)

        def register_verified_urls(urls: list[str]) -> None:
            for url in urls:
                for target in (f"]({url})", f"](<{url}>)"):
                    self.replacements[target] = target

        for msg in messages or []:
            meta = getattr(msg, "meta", None) if not isinstance(msg, dict) else msg.get("meta")
            role = getattr(msg, "role", None) if not isinstance(msg, dict) else msg.get("role")
            tool_name = getattr(msg, "tool_name", None) if not isinstance(msg, dict) else msg.get("tool_name")
            content = getattr(msg, "content", None) if not isinstance(msg, dict) else msg.get("content")
            if role == "tool" and isinstance(content, str) and content.lstrip().startswith("{"):
                parsed = json.loads(content)
                if isinstance(parsed, dict):
                    visit(parsed)
                    outcome = parsed.get("outcome", "ok")
                    data = parsed.get("data") if "outcome" in parsed and isinstance(parsed.get("data"), dict) else parsed
                    register_verified_urls(_verified_card_urls(tool_name, outcome, data))

            body = getattr(msg, "body", None) if not isinstance(msg, dict) else msg.get("body")
            if isinstance(body, dict):
                visit(body)
                if role == "tool" or (getattr(msg, "type", None) == "resource" and getattr(msg, "source", None) != "user"):
                    result = body.get("result") if isinstance(body.get("result"), dict) else {}
                    register_verified_urls(_verified_card_urls(body.get("tool_name") or tool_name, body.get("outcome"), result))
                labels = getattr(msg, "identity_labels", None)
                if isinstance(labels, dict):
                    self.replacements.update(labels)

            if isinstance(meta, dict):
                if isinstance(meta.get("raw_result"), (dict, list)):
                    visit(meta["raw_result"])
                for mat in meta.get("raw_materials") or []:
                    visit(mat)
                if isinstance(meta.get("identity_labels"), dict):
                    self.replacements.update(meta["identity_labels"])
                for card in meta.get("validated_cards") or []:
                    if isinstance(card, dict) and card.get("card_id"):
                        url = card.get("citation_url")
                        if url == f"/workspace/sources/{paper_source_id(card['card_id'])}":
                            register_verified_urls([url])

        self.keys = sorted(self.replacements, key=len, reverse=True)

    def render(self, text: str) -> str:
        return self._project(text, final=True)[0]

    def push(self, text: str, *, final: bool = False) -> str:
        visible, self.pending = self._project(self.pending + text, final=final)
        return visible

    def _project(self, text: str, *, final: bool):
        pieces = []
        while text:
            if not final and any(len(key) > len(text) and key.startswith(text) for key in self.keys):
                break
            full = next((key for key in self.keys if text.startswith(key)), None)
            if full:
                pieces.append(self.replacements[full])
                text = text[len(full) :]
            else:
                pieces.append(text[0])
                text = text[1:]
        return "".join(pieces), text
