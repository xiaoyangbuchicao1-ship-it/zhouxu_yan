"""工作模式真实交付物校验门禁（C7）。"""

from __future__ import annotations

import re
from pathlib import Path

from backend.skills.registry import SkillNotFound, default_skill_registry

_DELIVERY_TOOL_EQUIVALENTS: dict[str, frozenset[str]] = {
    "write": frozenset({"write", "edit", "bash", "paper_compile"}),
}


def delivery_tool_gaps(
    selected_skill_id: object, active_skills: list[dict], results: list[dict],
    *, available_tools: set[str] | None = None,
) -> list[str]:
    """交付要求成功回执；当前开放的前置检索只要求真实尝试一次。"""
    ids: list[str] = []
    if isinstance(selected_skill_id, str) and selected_skill_id.strip():
        ids.append(selected_skill_id.strip())
    ids.extend(item["skill_id"] for item in active_skills if isinstance(item.get("skill_id"), str))

    required: list[str] = []
    preflight: list[str] = []
    registry = default_skill_registry()
    for skill_id in dict.fromkeys(ids):
        try:
            meta = registry.descriptor(skill_id).metadata
        except SkillNotFound:  # cleanup: non-builtin account skill verified separately
            meta = {}
        for tool in meta.get("required_tools") or []:
            if isinstance(tool, str) and tool not in required:
                required.append(tool)
        for tool in meta.get("preflight_tools") or []:
            if isinstance(tool, str) and tool in (available_tools or set()) and tool not in preflight:
                preflight.append(tool)

    succeeded = {
        item.get("tool_name")
        for item in results
        if isinstance(item, dict) and item.get("outcome") == "ok"
    }
    called = {
        item.get("tool_name") for item in results
        if isinstance(item, dict) and not (isinstance(item.get("result"), dict) and item["result"].get("status") == "not_executed")
    }
    return [
        tool
        for tool in required
        if tool not in succeeded and not (_DELIVERY_TOOL_EQUIVALENTS.get(tool, frozenset()) & succeeded)
    ] + [tool for tool in preflight if tool not in called]


def missing_paper_artifacts(active_skills: list[dict], artifacts: list[dict], *, request_text: str = "") -> list[str]:
    """论文技能或明确要求生成/编译 PDF/Word 时，必须核验工作区确实产出非空对应文档。"""
    using_paper_skill = any(
        item.get("skill_id") == "csl-law-paper-generator" for item in active_skills
    )
    need_pdf = using_paper_skill
    need_docx = using_paper_skill
    if not using_paper_skill and request_text:
        low = request_text.lower()
        if re.search(r"(?:生成|编译|导出|输出|制作|撰写)[^\n]{0,40}\bpdf\b", low):
            need_pdf = True
        if re.search(r"(?:生成|编译|导出|输出|制作|撰写)[^\n]{0,40}\b(?:word|docx|docm)\b", low):
            need_docx = True
    if not (need_pdf or need_docx):
        return []
    valid_exts = {
        Path(str(a.get("name") or "")).suffix.lower()
        for a in artifacts
        if isinstance(a, dict) and int(a.get("size_bytes") or 0) > 0
    }
    missing: list[str] = []
    if need_pdf and ".pdf" not in valid_exts:
        missing.append(".pdf")
    if need_docx and ".docx" not in valid_exts and ".docm" not in valid_exts:
        missing.append(".docx")
    return missing
