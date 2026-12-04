"""技能互斥与模式范围解析（C4）。"""

from __future__ import annotations

from backend.skills.registry import SkillNotFound, default_skill_registry


def resolve_active_skills(skill_ids: list[str], *, mode: str = "chat") -> list[str]:
    """根据 mode_scope 与 supersedes 解析当前应当保留激活的技能列表。"""
    registry = default_skill_registry()
    ordered = list(dict.fromkeys(s.strip() for s in skill_ids if isinstance(s, str) and s.strip()))

    superseded: set[str] = set()
    kept: list[str] = []
    for skill_id in ordered:
        try:
            desc = registry.descriptor(skill_id)
        except SkillNotFound:
            kept.append(skill_id)
            continue
        if mode == "chat" and desc.mode_scope != "chat":
            continue
        superseded.update(desc.supersedes)
        kept.append(skill_id)

    return [skill_id for skill_id in kept if skill_id not in superseded]
