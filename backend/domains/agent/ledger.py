"""Append-Only 标准化消息账本：单向追加、前缀哈希锁定与零中间重排。"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field

from backend.adapters.llm.reading import reading_view
from backend.contracts.modules.loop import LedgerMessage
from backend.contracts.schemas.core import Contract


def prefix_digest(system_prompt: str, tools: list[Any], messages: list[LedgerMessage], *, count: int | None = None) -> str:
    """对 (system_prompt, locked_tools, messages[:count]) 计算稳定前缀摘要，用于监测非预期缓存失效。"""
    slice_msgs = messages[:count] if count is not None else messages
    tool_dump = [
        t.model_dump(mode="json") if hasattr(t, "model_dump") else t
        for t in tools
    ]
    payload = {
        "system": system_prompt,
        "tools": tool_dump,
        "messages": [m.wire_signature() for m in slice_msgs],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def encode_tool_result_for_ledger(res) -> tuple[str, dict[str, Any]]:
    """把 ActionResult 规整为工具回执 JSON 字符串与非线上传输 meta。"""
    raw_res = res.result
    meta: dict[str, Any] = {}
    if isinstance(raw_res, dict) and raw_res.get("image_data_url"):
        cleaned = dict(raw_res)
        meta["image_data_url"] = cleaned.pop("image_data_url")
        meta["image_name"] = str(cleaned.get("name") or "用户材料")
        projected = reading_view(cleaned)
    else:
        projected = reading_view(raw_res)

    # 收集 PublicText 脱敏所需的标识与合法来源 URL
    meta["raw_result"] = raw_res
    if isinstance(raw_res, dict) and raw_res.get("source_type") == "validated_information_card":
        meta["validated_cards"] = raw_res.get("items") or ([raw_res["card"]] if isinstance(raw_res.get("card"), dict) else [])

    if getattr(res, "outcome", "ok") != "ok":
        err = res.error.model_dump(mode="json") if getattr(res, "error", None) else None
        projected = {"outcome": res.outcome, "error": err, "data": projected}
    return json.dumps(projected, ensure_ascii=False), meta


class MessageLedger(Contract):
    """严格只追加（Append-Only）的运行消息账本；平时只尾追不回改历史前缀。"""

    messages: list[LedgerMessage] = Field(default_factory=list)
    compacted_count: int = 0

    def append(self, message: LedgerMessage) -> LedgerMessage:
        self.messages.append(message)
        return message

    def replace_after_compaction(self, new_messages: list[LedgerMessage]) -> None:
        """显式压缩专用入口：用高保真交接摘要 + 最近几轮精确尾取代旧前缀。"""
        self.messages = list(new_messages)
        self.compacted_count += 1


def format_user_turn_message(
    *,
    text: str,
    facts: dict[str, Any] | None = None,
    constraints: list[str] | None = None,
    staged_inputs: list[dict[str, Any]] | None = None,
    material_summaries: list[dict[str, Any]] | None = None,
    run_id: str,
) -> tuple[LedgerMessage, LedgerMessage | None]:
    """构建本轮用户首条消息及（若有结构化追问答复时的）latest_user_response 尾消息。"""
    facts_dict = dict(facts or {})
    answers = facts_dict.pop("user_answers", None)
    user_memory = facts_dict.pop("user_memory", None)
    parts: list[str] = [text.strip()]
    if isinstance(user_memory, str) and user_memory.strip():
        parts.append(f"[用户长期研究偏好（除与系统事实规范冲突外请严格遵循）]\n{user_memory.strip()}")
    if constraints:
        parts.append("硬性约束：" + "；".join(str(c) for c in constraints if str(c).strip()))
    if facts_dict:
        filtered = {k: v for k, v in facts_dict.items() if v is not None and k != "task_mode"}
        if filtered:
            parts.append("任务附带参数：" + json.dumps(filtered, ensure_ascii=False))
    if staged_inputs:
        normalized_inputs = [
            {
                "name": m.get("name") or m.get("filename"),
                "markdown_path": m.get("markdown_path")
                or next((str(f) for f in (m.get("inputs_files") or []) if str(f).lower().endswith(".md")), None),
                "original_path": m.get("original_path")
                or m.get("raw_path")
                or next((str(f) for f in (m.get("inputs_files") or []) if str(f) and not str(f).lower().endswith(".md")), None),
            }
            for m in staged_inputs
        ]
        parts.append(
            "工作区只读挂载材料（inputs/）："
            + json.dumps(normalized_inputs, ensure_ascii=False)
            + "\n提示：请直接调用 read 读取 inputs/*.md 提取原稿信息，禁止写改 inputs/，禁止用 read_material 重复重读同名文件。"
        )
    elif material_summaries:
        parts.append("本轮可用材料摘要：" + json.dumps(material_summaries, ensure_ascii=False))

    primary = LedgerMessage(
        role="user",
        name="current_user_request",
        origin_run_id=run_id,
        content="\n\n".join(parts),
        meta={"raw_materials": material_summaries or []},
    )
    answer_msg: LedgerMessage | None = None
    if answers:
        answer_msg = LedgerMessage(
            role="user",
            name="latest_user_response",
            origin_run_id=run_id,
            content=json.dumps({"latest_user_response": answers}, ensure_ascii=False),
        )
    return primary, answer_msg
