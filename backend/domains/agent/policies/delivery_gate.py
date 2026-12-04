"""工作模式真实交付物校验门禁（C7）。"""

from __future__ import annotations

from pathlib import Path

from backend.skills.registry import SkillNotFound, default_skill_registry

_DELIVERY_TOOL_EQUIVALENTS: dict[str, frozenset[str]] = {
    "write": frozenset({"write", "edit", "bash", "paper_compile"}),
}


def delivery_tool_gaps(
    selected_skill_id: object, active_skills: list[dict], results: list[dict]
) -> list[str]:
    """返回已激活技能要求但尚未有成功回执的工具清单。"""
    ids: list[str] = []
    if isinstance(selected_skill_id, str) and selected_skill_id.strip():
        ids.append(selected_skill_id.strip())
    ids.extend(item["skill_id"] for item in active_skills if isinstance(item.get("skill_id"), str))

    required: list[str] = []
    registry = default_skill_registry()
    for skill_id in dict.fromkeys(ids):
        try:
            meta = registry.descriptor(skill_id).metadata
        except SkillNotFound:  # cleanup: non-builtin account skill verified separately
            meta = {}
        for tool in meta.get("required_tools") or []:
            if isinstance(tool, str) and tool not in required:
                required.append(tool)

    succeeded = {
        item.get("tool_name")
        for item in results
        if isinstance(item, dict) and item.get("outcome") == "ok"
    }
    return [
        tool
        for tool in required
        if tool not in succeeded and not (_DELIVERY_TOOL_EQUIVALENTS.get(tool, frozenset()) & succeeded)
    ]


def missing_paper_artifacts(active_skills: list[dict], artifacts: list[dict]) -> list[str]:
    """论文技能收官时必须核验工作区确实产出非空 PDF 与 Word 文档。"""
    using_paper_skill = any(
        item.get("skill_id") == "csl-law-paper-generator" for item in active_skills
    )
    if not using_paper_skill:
        return []
    valid_exts = {
        Path(str(a.get("name") or "")).suffix.lower()
        for a in artifacts
        if isinstance(a, dict) and int(a.get("size_bytes") or 0) > 0
    }
    missing: list[str] = []
    if ".pdf" not in valid_exts:
        missing.append(".pdf")
    if ".docx" not in valid_exts and ".docm" not in valid_exts:
        missing.append(".docx")
    return missing
