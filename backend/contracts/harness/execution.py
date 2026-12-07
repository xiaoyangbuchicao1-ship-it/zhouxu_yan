"""Private checkpoint shared by the v2 Agent Kernel and lifecycle adapters."""

from typing import Any, Literal

from pydantic import Field

from backend.contracts.schemas.core import Contract


class ExecutionState(Contract):
    schema_version: Literal[2, 3] = 3
    messages: list[dict[str, Any]] = Field(default_factory=list)
    records: list[dict[str, Any]] = Field(default_factory=list)
    tool_results: list[dict[str, Any]] = Field(default_factory=list)
    tool_counts: dict[str, int] = Field(default_factory=dict)
    rounds_completed: int = 0
    stop_reason: str | None = None
    material_statuses: dict[str, str] = Field(default_factory=dict)
    context_compaction_count: int = Field(default=0, ge=0)
    last_prefix_hash: str | None = None
    last_prefix_len: int = 0
    last_input_tokens: int = 0
    source_refs: list[dict[str, Any]] = Field(default_factory=list)
    active_skills: list[dict[str, Any]] = Field(default_factory=list)
    workspace_baseline: dict[str, str] | None = None
    workspace_baseline_origin: Literal["run_start", "migration_cutover"] = "run_start"
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    thinking_override: str | None = None
    model_continuation: dict[str, Any] = Field(default_factory=dict, repr=False)
