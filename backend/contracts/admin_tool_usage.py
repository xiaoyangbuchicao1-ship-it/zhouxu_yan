"""管理台会话工具与技能调用仪表合同。"""

from __future__ import annotations

from backend.contracts.schemas.core import Contract


class AdminToolTotalsView(Contract):
    calls: int
    ok: int
    partial: int
    empty: int
    error: int
    avg_ms: int | None = None
    max_ms: int | None = None


class AdminToolUsageToolView(AdminToolTotalsView):
    tool: str
    source: str | None = None
    error_codes: dict[str, int]


class AdminSkillUsageView(Contract):
    skill_id: str
    reads: int
    activated: bool


class AdminRunToolUsageView(Contract):
    run_id: str
    status: str
    mode: str
    recorded: bool
    totals: AdminToolTotalsView
    tools: list[AdminToolUsageToolView]
    skills: list[AdminSkillUsageView]


class AdminToolUsageResponse(Contract):
    conversation_id: str
    totals: AdminToolTotalsView
    runs: list[AdminRunToolUsageView]
