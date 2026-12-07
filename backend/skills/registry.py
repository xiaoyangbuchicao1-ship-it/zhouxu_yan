"""Explicit registry for declarative Skills.

Skills are versioned, read-only method packages. They remain separate from
executable tools: this registry owns discovery and loading while ``read_skill``
is the model-facing, read-only tool adapter.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from backend.config.settings import BACKEND_ROOT


@dataclass(frozen=True)
class SkillDescriptor:
    """The model-visible metadata for one explicitly registered Skill."""

    name: str
    description: str
    path: Path
    version: str = "1"
    method_path: Path | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    compatible_versions: tuple[str, ...] = ()
    supersedes: tuple[str, ...] = ()
    mode_scope: Literal["chat", "work"] = "work"
    ready: bool = True
    runtime_instructions: str = ""

    @property
    def skill_id(self) -> str:
        return self.name


_SKILL_ROOT = BACKEND_ROOT / "skills"
_BUILTIN_CSL_ROOT = _SKILL_ROOT / "csl-law-paper-generator"
_EXTERNAL_CSL_ROOT = Path(
    os.environ.get(
        "ZHOUXU_CSL_PAPER_SKILL_DIR",
        str(_BUILTIN_CSL_ROOT),
    )
).resolve()


def _load_method(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _descriptor(
    name: str,
    description: str,
    path: Path,
    *,
    method_path: Path | None = None,
    version: str = "1",
    metadata: dict[str, Any] | None = None,
    compatible_versions: tuple[str, ...] = (),
    supersedes: tuple[str, ...] = (),
    mode_scope: Literal["chat", "work"] = "work",
    ready: bool = True,
    runtime_instructions: str = "",
) -> SkillDescriptor:
    loaded = _load_method(method_path) if method_path else {}
    if metadata:
        loaded.update(metadata)
    return SkillDescriptor(
        name=name,
        description=description,
        path=path,
        version=str(loaded.get("version") or version),
        method_path=method_path,
        metadata=loaded,
        compatible_versions=compatible_versions,
        supersedes=supersedes,
        mode_scope=mode_scope,
        ready=ready,
        runtime_instructions=runtime_instructions,
    )


_CATALOG: dict[str, SkillDescriptor] = {
    "maritime-case-research": _descriptor(
        "maritime-case-research",
        "海事案例候选检索、原文读取、主张与法院认定分离，并在需要时核对现行法规。",
        _SKILL_ROOT / "maritime-case-research" / "SKILL.md",
        mode_scope="chat",
        ready=True,
    ),
    "maritime-legal-research": _descriptor(
        "maritime-legal-research",
        "通用海事法律问答的法规/案例来源选择、版本处理、证据边界和用户可读引用。",
        _SKILL_ROOT / "maritime-legal-research" / "SKILL.md",
        mode_scope="chat",
        ready=True,
    ),
    "maritime-paper-research": _descriptor(
        "maritime-paper-research",
        "海事法学术论文信息卡检索与原文核验流程，梳理学者观点、发表线索与期刊页码来源。",
        _SKILL_ROOT / "maritime-paper-research" / "SKILL.md",
        mode_scope="chat",
        ready=True,
    ),
}


_CSL_SKILL_PATH = (
    _EXTERNAL_CSL_ROOT / "SKILL.md"
    if (_EXTERNAL_CSL_ROOT / "SKILL.md").is_file()
    else _BUILTIN_CSL_ROOT / "SKILL.md"
)
if _CSL_SKILL_PATH.is_file():
    _CATALOG["csl-law-paper-generator"] = _descriptor(
        "csl-law-paper-generator",
        "中文海事法学论文写作、Typst 源稿和固定 PDF/Word 双链路编译规范。",
        _CSL_SKILL_PATH,
        version="4.0",
        metadata={
            "requires_work_mode": True,
            "required_tools": ["write", "paper_compile"],
            "preflight_tools": ["information_card_search", "dynamic_rag_search", "search_cases"],
            "required_artifacts": [".pdf", ".docx"],
            "convergence_hint": "检索阶段已收口；工作区 inputs/ 原稿与已核验依据均已就绪。严禁在内部思考中预演全文或单次写入整篇论文；请本轮仅先调用 write 写入轻量 ledger.md 与 paper.typ 的导语与第一章（约 3500~5000 字），后续按节 write(..., append=true) 续写后再调用 paper_compile 编译生成 PDF 与 Word。",
            "supersedes": ["maritime-paper-research", "maritime-legal-research", "maritime-case-research"],
        },
        compatible_versions=("3.5",),
        supersedes=("maritime-paper-research", "maritime-legal-research", "maritime-case-research"),
        mode_scope="work",
        ready=True,
        runtime_instructions=(
            "舟序运行适配：若工作区 inputs/ 已挂载用户初稿，先用 read 读取 inputs/ 下的 .md 全文并提取标题、作者、单位、基金与既有引注，"
            "初稿已有或可用常规占位表达的字段严禁向用户追问。按选题调用 capability_card_select 与 capability_card_read（无匹配方法时跳过），"
            "写作前必须分别调用 information_card_search（论文库）、dynamic_rag_search（法规库）、search_cases（案例库）至少一次；三库均须建证，不能只查法规或联网。按需读取原文，在 3~5 轮并发检索内完成核心依据核实，避免过度分散检索。工具未开放或无命中时如实说明证据边界，不得虚构。包内引注指南可通过 read_skill 的 resource 参数读取。"
            "完成核实后立即转入撰写：长篇 .typ 源稿请先用 write 创建头部与前半部分，再用 write(..., append=true) 分 2~3 次按章节追加，每次写入控制在 3500~5500 汉字以免单次输出过长截断；写完后立即调用 paper_compile(source_path=相对路径)。"
            "只有双端编译成功才能交付 PDF 和 Word；错误信息可用于局部 edit 修正源稿后重新编译。"
            "引注铁律：新增文献/法条/判例引注必须核实原文与页码；对用户上传初稿中既有引注，若因外网限制暂未抓到外文判决或国际组织决议全文，必须完整保留原稿引注与论证，仅在回复末尾另列待人工复核原文清单，严禁擅自删光原稿段落。"
            "能力卡、信息卡、工具名和检索状态只供内部组织工作，不写进论文正文。"
        ),
    )


class SkillNotFound(ValueError):
    pass


class SkillRegistry:
    """Read only explicitly registered Skills; never accept arbitrary paths."""

    def __init__(self, catalog: dict[str, SkillDescriptor] | None = None):
        self._catalog = dict(catalog or _CATALOG)

    @staticmethod
    def _allowed_roots() -> tuple[Path, ...]:
        return (_SKILL_ROOT.resolve(), _EXTERNAL_CSL_ROOT.resolve())

    def descriptors(
        self,
        *,
        ready_only: bool = False,
        mode: str | None = None,
    ) -> tuple[SkillDescriptor, ...]:
        items = tuple(self._catalog.values())
        if ready_only:
            items = tuple(item for item in items if item.ready)
        if mode == "chat":
            items = tuple(item for item in items if item.mode_scope == "chat")
        return items

    def contains(self, name: str) -> bool:
        """Return whether ``name`` belongs to the built-in catalog."""

        return name in self._catalog

    def descriptor(self, name: str) -> SkillDescriptor:
        value = self._catalog.get(name)
        if value is None:
            raise SkillNotFound("skill_not_found")
        return value

    @staticmethod
    def _safe_path(path: Path, *, roots: tuple[Path, ...], filename: str) -> Path:
        resolved = path.resolve()
        if not any(root == resolved.parent or root in resolved.parents for root in roots):
            raise SkillNotFound("skill_path_invalid")
        if resolved.name != filename:
            raise SkillNotFound("skill_path_invalid")
        return resolved

    def read(self, name: str) -> str:
        descriptor = self.descriptor(name)
        path = self._safe_path(
            descriptor.path, roots=self._allowed_roots(), filename="SKILL.md"
        )
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SkillNotFound("skill_unavailable") from exc

    def resources(self, name: str) -> tuple[str, ...]:
        if name == "csl-law-paper-generator":
            return ("references/clsci_citation_guide.md", "assets/csl_template.typ")
        # Other built-in skills may ship reference notes their SKILL.md points to.
        references = self.descriptor(name).path.parent / "references"
        if references.is_dir():
            return tuple(f"references/{item.name}" for item in sorted(references.glob("*.md")))
        return ()

    def read_resource(self, name: str, resource: str) -> str:
        if resource not in self.resources(name):
            raise SkillNotFound("skill_resource_not_found")
        root = self.descriptor(name).path.parent.resolve()
        path = (root / resource).resolve()
        if root not in path.parents:
            raise SkillNotFound("skill_path_invalid")
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise SkillNotFound("skill_resource_unavailable") from exc

    def method(self, name: str) -> dict[str, Any]:
        """Return method metadata without exposing a filesystem path."""

        descriptor = self.descriptor(name)
        if descriptor.method_path is None:
            return dict(descriptor.metadata)
        path = self._safe_path(
            descriptor.method_path, roots=self._allowed_roots(), filename="method.json"
        )
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise SkillNotFound("skill_metadata_unavailable") from exc
        if not isinstance(value, dict):
            raise SkillNotFound("skill_metadata_invalid")
        return value


def default_skill_registry() -> SkillRegistry:
    return SkillRegistry()
