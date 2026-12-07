"""结构化进度事件投影器（C6：输出 {stage, label, round, detail}，避免标题重复堆叠）。"""

from __future__ import annotations

from backend.config.settings import Settings
from backend.contracts.events.streaming import StreamEvent
from backend.contracts.modules.loop import ActionResult
from backend.contracts.ports import StreamSink

_STAGE_BY_TOOL = {
    "read_skill": "skill_reading",
    "read_material": "material_reading",
    "search_material": "material_searching",
    "search_cases": "case_searching",
    "read_case": "case_reading",
    "search_laws": "law_searching",
    "dynamic_rag_search": "law_searching",
    "search": "law_searching",
    "read_law": "source_reading",
    "information_card_search": "paper_searching",
    "information_card_read": "paper_reading",
    "web_search": "web_searching",
    "web_read": "source_reading",
    "write": "file_writing",
    "edit": "file_writing",
    "bash": "execution",
}


def action_stage(name: str, settings: Settings | None = None) -> str:
    if settings is not None and name in settings.progress.tool_stages:
        return settings.progress.tool_stages[name]
    return _STAGE_BY_TOOL.get(name, "action")


def action_label(name: str, arguments: dict, settings: Settings | None = None) -> str:
    args = arguments if isinstance(arguments, dict) else {}
    if name == "read_skill":
        return f"加载专业技能 · {args.get('skill_id') or args.get('name') or '内置技能'}"
    if name in {"dynamic_rag_search", "search_laws", "search"}:
        topic = " · ".join(str(args.get(k)).strip()[:16] for k in ("document_name", "location", "query") if args.get(k))
        return f"检索法规 · {topic}" if topic else "检索海事法规"
    if name == "search_cases":
        return f"检索案例 · {str(args.get('query') or '')[:20]}".rstrip(" ·")
    if name == "information_card_search":
        return f"检索论文 · {str(args.get('query') or '')[:20]}".rstrip(" ·")
    if name == "web_search":
        return f"联网检索 · {str(args.get('query') or '')[:20]}".rstrip(" ·")
    if name in {"web_read", "read_case", "read_law"}:
        return "核对来源原文"
    if name == "read_material":
        return "读取绑定材料"
    if name in {"write", "edit"}:
        fname = str(args.get("path") or "").replace("\\", "/").rsplit("/", 1)[-1][:40]
        return f"撰写与修改文稿 · {fname}" if fname else "撰写与修改文稿"
    stage = action_stage(name, settings)
    if settings is not None and stage in settings.progress.labels:
        return settings.progress.labels[stage]
    return "执行工具步骤"


def action_done_detail(name: str, result: ActionResult) -> str | None:
    if result.outcome == "error":
        return result.error.message if result.error else "执行失败"
    payload = result.result if isinstance(result.result, dict) else {}
    if name in {"dynamic_rag_search", "search_cases", "information_card_search", "web_search", "search_material"}:
        items = payload.get("items")
        if isinstance(items, list):
            return f"命中 {len(items)} 条" if items else "无直接命中"
    if any(k in payload for k in ("pdf_path", "docx_path", "artifacts")):
        return "构建交付文档通过"
    return "完成"


class ProgressProjector:
    def __init__(self, settings: Settings, streams: StreamSink | None, run_id: str):
        self.settings = settings
        self.streams = streams
        self.run_id = run_id
        self.current_stage: str | None = None
        self.last_label: str | None = None
        self.last_round: int | None = None

    def emit(
        self,
        stage: str,
        label: str | None = None,
        *,
        round_no: int | None = None,
        detail: str | None = None,
    ) -> None:
        text = label or self.settings.progress.labels.get(stage, stage)
        if not self.settings.progress.enabled or self.streams is None:
            return
        if stage == self.current_stage and text == self.last_label and round_no == self.last_round and not detail:
            return
        self.current_stage = stage
        self.last_label = text
        self.last_round = round_no
        self.streams.emit_stream(
            StreamEvent(
                type="progress",
                run_id=self.run_id,
                stage=stage,
                label=text,
                round=round_no,
                detail=detail,
            )
        )
