"""工作模式真实交付物校验门禁（C7：完全由激活 Skill 元数据与用户显式产物请求驱动）。"""

from __future__ import annotations

import re
from pathlib import Path

from backend.skills.registry import SkillNotFound, SkillRegistry, default_skill_registry

_GENERIC_WRITE_EQUIVALENTS = frozenset({"write", "edit", "bash"})


def _skill_ids(selected_skill_id: object, active_skills: list[dict]) -> list[str]:
    ids: list[str] = []
    if isinstance(selected_skill_id, str) and selected_skill_id.strip():
        ids.append(selected_skill_id.strip())
    ids.extend(item["skill_id"] for item in active_skills if isinstance(item, dict) and isinstance(item.get("skill_id"), str))
    return list(dict.fromkeys(ids))


def delivery_tool_gaps(
    selected_skill_id: object, active_skills: list[dict], results: list[dict],
    *, available_tools: set[str] | None = None, registry: SkillRegistry | None = None,
) -> list[str]:
    """交付要求成功回执；当前开放的前置检索只要求真实尝试一次。"""
    required: list[str] = []
    preflight: list[str] = []
    reg = registry or default_skill_registry()
    for skill_id in _skill_ids(selected_skill_id, active_skills):
        try:
            meta = reg.descriptor(skill_id).metadata
        except SkillNotFound:  # cleanup: non-builtin account skill verified separately
            meta = {}
        for tool in meta.get("required_tools") or []:
            if isinstance(tool, str) and tool not in required:
                required.append(tool)
        for tool in meta.get("preflight_tools") or []:
            if isinstance(tool, str) and tool in (available_tools or set()) and tool not in preflight:
                preflight.append(tool)

    succeeded = {item.get("tool_name") for item in results if isinstance(item, dict) and item.get("outcome") == "ok"}
    called = {
        item.get("tool_name") for item in results
        if isinstance(item, dict) and not (isinstance(item.get("result"), dict) and item["result"].get("status") == "not_executed")
    }
    write_equiv = _GENERIC_WRITE_EQUIVALENTS | set(required)
    return [
        tool
        for tool in required
        if tool not in succeeded and not (tool == "write" and (write_equiv & succeeded))
    ] + [tool for tool in preflight if tool not in called]


def missing_paper_artifacts(
    active_skills: list[dict],
    artifacts: list[dict],
    *,
    request_text: str = "",
    registry: SkillRegistry | None = None,
) -> list[str]:
    """激活 Skill 声明了 required_artifacts 或请求明确指定 PDF/Word 时，核验真实非空产物。"""
    needed: list[str] = []
    reg = registry or default_skill_registry()
    for item in active_skills:
        sid = item.get("skill_id") if isinstance(item, dict) else None
        if not isinstance(sid, str):
            continue
        try:
            meta = reg.descriptor(sid).metadata
        except SkillNotFound:  # cleanup: non-builtin account skill verified separately
            meta = {}
        for ext in meta.get("required_artifacts") or []:
            if isinstance(ext, str) and ext.lower() not in needed:
                needed.append(ext.lower())
    if not needed and request_text:
        low = request_text.lower()
        if re.search(r"(?:生成|编译|导出|输出|制作|撰写)[^\n]{0,40}\bpdf\b", low):
            needed.append(".pdf")
        if re.search(r"(?:生成|编译|导出|输出|制作|撰写)[^\n]{0,40}\b(?:word|docx|docm)\b", low):
            needed.append(".docx")
    if not needed:
        return []
    valid_exts = {
        Path(str(a.get("name") or "")).suffix.lower()
        for a in artifacts
        if isinstance(a, dict) and int(a.get("size_bytes") or 0) > 0
    }
    missing: list[str] = []
    for ext in needed:
        if ext == ".docx":
            if ".docx" not in valid_exts and ".docm" not in valid_exts:
                missing.append(".docx")
        elif ext not in valid_exts:
            missing.append(ext)
    return missing
