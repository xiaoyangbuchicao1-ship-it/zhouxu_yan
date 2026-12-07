"""精简智能体与模型适配器核心契约（v2 原生协议 + Append-Only 消息账本）。"""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from pydantic import Field

from backend.contracts.model_profiles import ModelRunSnapshot
from backend.contracts.modules.materials import MaterialInput
from backend.contracts.schemas.core import Contract, Error

ThinkingMode = Literal["none", "low", "medium", "high", "xhigh", "max"]
ConversationMode = Literal["chat", "work"]


class LedgerMessage(Contract):
    """三协议共通的原子消息单元（Append-Only）。"""

    msg_id: str = Field(default_factory=lambda: uuid4().hex[:16])
    role: Literal["system", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    origin_run_id: str | None = None
    name: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)

    def wire_signature(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "content": self.content,
            "tool_calls": self.tool_calls,
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "name": self.name,
        }


class RunInput(Contract):
    text: str
    mode: ConversationMode | None = None
    thinking_mode: ThinkingMode | None = None
    model_profile_id: str | None = None
    model_snapshot: ModelRunSnapshot | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    constraints: list[str] = Field(default_factory=list)
    materials: list[MaterialInput] = Field(default_factory=list)
    material_ids: list[str] = Field(default_factory=list)
    attached_material_ids: list[str] = Field(default_factory=list)


class ActionRequest(Contract):
    tool_name: str = Field(min_length=1)
    arguments: dict[str, Any]
    action_id: str = Field(default_factory=lambda: uuid4().hex)


class ActionResult(Contract):
    tool_name: str
    action_id: str
    result: Any
    outcome: Literal["ok", "partial", "empty", "error"] = "ok"
    error: Error | None = None
    side_effects: list[str] = Field(default_factory=list)
    resource_id: str | None = None
    session_summary: dict[str, Any] | None = Field(default=None, exclude=True)


class DecisionProposal(Contract):
    kind: Literal["answer", "action", "needs_input"]
    answer: str | None = None
    commentary: str | None = None
    action_requests: list[ActionRequest] = Field(default_factory=list)
    missing_inputs: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    finish_reason: str | None = None
    incomplete: bool = False
    complete: bool = True
    remaining_work: list[str] = Field(default_factory=list)
    blocked: bool = False


class ToolSpec(Contract):
    name: str
    description: str
    parameters: dict[str, Any]
    kind: Literal["business", "skill_activation", "control", "execution"] = "business"
    read_only: bool = False
    reuse_identical_results: bool = False


def resolve_tool_spec_for_mode(
    spec: ToolSpec,
    mode: ConversationMode | None,
    *,
    action_module: Any = None,
) -> ToolSpec:
    tools_map = getattr(action_module, "tools", None)
    executor = tools_map.get(spec.name) if isinstance(tools_map, dict) else None
    spec_for_mode = getattr(executor, "spec_for_mode", None)
    if callable(spec_for_mode):
        return spec_for_mode(mode)
    return spec


def tool_allowed_in_mode(spec: ToolSpec, mode: ConversationMode | None) -> bool:
    return mode is None or mode == "work" or spec.read_only


def mode_tool_specs(
    specs: list[ToolSpec] | tuple[ToolSpec, ...],
    mode: ConversationMode | None,
    *,
    action_module: Any = None,
) -> list[ToolSpec]:
    allowed: list[ToolSpec] = []
    for raw in specs:
        spec = resolve_tool_spec_for_mode(raw, mode, action_module=action_module)
        if tool_allowed_in_mode(spec, mode):
            allowed.append(spec)
    return allowed


class ReasoningInput(Contract):
    run_id: str = ""
    system_prompt: str = ""
    messages: list[LedgerMessage] = Field(default_factory=list)
    tools: list[ToolSpec] = Field(default_factory=list)
    purpose: Literal["main", "compaction", "finalization"] = "main"
    mode: ConversationMode | None = None
    delivered_prefix: str = ""
    thinking_override: str | None = None


class RunResult(Contract):
    run_id: str
    status: Literal["succeeded", "waiting_user", "failed", "cancelled"]
    answer: str | None = None
    missing_inputs: list[str] = Field(default_factory=list)
    input_requests: list[dict[str, Any]] = Field(default_factory=list)
    error: Error | None = None
    elapsed_seconds: float
    completed_units: int | None = None
    total_units: int | None = None
    current_unit: str | None = None
    execution_state: dict[str, Any] = Field(default_factory=dict, exclude=True)
