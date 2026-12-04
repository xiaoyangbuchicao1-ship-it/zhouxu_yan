"""Stable contracts for message dispatch and run lifecycle.

These contracts describe application control state. They deliberately do not
contain maritime business fields or model-provider details.
"""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import Field, field_validator

from backend.contracts.schemas.core import Contract, Error

SessionStatus = Literal["open", "closed"]
RunStatus = Literal[
    "queued",
    "preparing",
    "running",
    "waiting_user",
    "pausing",
    "paused",
    "resuming",
    "retrying",
    "succeeded",
    "failed",
    "cancelled",
]
RecoveryMode = Literal["none", "checkpoint", "fresh_attempt"]
InputRequestStatus = Literal["pending", "answered", "cancelled"]
InputRequestKind = Literal["clarification", "mode_upgrade", "human_gate"]


class InputOption(Contract):
    """An optional selectable answer presented to the user."""

    value: str
    label: str


class ClarificationItem(Contract):
    """Single question item inside a batched clarification request."""

    key: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    options: list[InputOption] = Field(default_factory=list)
    allow_free_text: bool = True
    required: bool = True

    @field_validator("options", mode="before")
    @classmethod
    def _coerce_options(cls, value):
        if not isinstance(value, list):
            return value
        normalized = []
        for item in value:
            if isinstance(item, str):
                normalized.append({"value": item, "label": item})
            else:
                normalized.append(item)
        return normalized


class InputRequest(Contract):
    """A request that lets a waiting Run continue."""

    request_id: str = Field(default_factory=lambda: uuid4().hex, min_length=1)
    session_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    kind: InputRequestKind = "clarification"
    question: str = Field(min_length=1)
    options: list[InputOption] = Field(default_factory=list)
    questions: list[ClarificationItem] = Field(default_factory=list)
    allow_free_text: bool = True
    required: bool = True
    status: InputRequestStatus = "pending"
    answer: Any | None = None


class RunRecovery(Contract):
    """User-facing recovery choices for a terminal Run.

    Internal provider and context errors stay in the diagnostic Run state;
    the Workbench receives this actionable projection instead.
    """

    mode: RecoveryMode = "none"
    can_continue: bool = False
    can_retry: bool = False
    message: str | None = None


class RunEnvelope(Contract):
    """Scheduler-owned state for one user goal.

    ``account_id`` identifies the owner of account-scoped resources while
    ``session_id`` remains the stable conversation scheduler key.  It is
    optional for legacy, unauthenticated harness callers; authenticated
    workspace runs always populate it at submission time.

    ``payload`` stays open because the scheduler must not impose the business
    fields used by perception, materials, or dynamic RAG.
    """

    run_id: str = Field(default_factory=lambda: uuid4().hex, min_length=1)
    session_id: str = Field(min_length=1)
    # Public Workbench identity. ``session_id`` remains an internal Harness
    # routing key and is kept only for compatibility with existing callers.
    conversation_id: str | None = Field(default=None, min_length=1)
    account_id: str | None = Field(default=None, min_length=1)
    task_id: str | None = None
    payload: Any
    status: RunStatus = "queued"
    revision: int = 0
    pending_request_ids: list[str] = Field(default_factory=list)
    answers: dict[str, Any] = Field(default_factory=dict)
    output: str | None = None
    partial_output: str | None = None
    error: Error | None = None
    client_request_id: str | None = Field(default=None, min_length=1)
    retry_of_run_id: str | None = Field(default=None, min_length=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: datetime | None = None
    first_event_at: datetime | None = None
    first_delta_at: datetime | None = None
    completed_at: datetime | None = None
    last_sequence: int = 0
    completed_units: int | None = None
    total_units: int | None = None
    current_unit: str | None = None
    paused_at: datetime | None = None
    # Start of the execution segment currently running; cleared when it settles.
    segment_started_at: datetime | None = None
    # User guidance submitted while continuing a paused/failed Run. Keeping
    # it separate from the original payload preserves the task identity while
    # allowing the runtime to apply an explicit follow-up instruction.
    continuation_guidance: list[str] = Field(default_factory=list)
    active_elapsed_ms: int = Field(default=0, ge=0)
    wall_elapsed_ms: int = Field(default=0, ge=0)
    # User-visible explanation that older turns were condensed in this Run.
    context_compaction_count: int = Field(default=0, ge=0)
    # Count of automatic requeues after process restarts to prevent infinite
    # crash-restart loops for a Run that keeps killing the worker.
    restart_requeue_count: int = Field(default=0, ge=0)
    # Run recovery only. Public serialization must never contain evidence bodies.
    execution_state: dict[str, Any] = Field(default_factory=dict, exclude=True)


class DispatchResult(Contract):
    """The scheduler acknowledgement; it is not the final model answer."""

    session_id: str
    run_id: str
    status: RunStatus
    input_request_ids: list[str] = Field(default_factory=list)


class SessionSnapshot(Contract):
    """Read-only view used by tests and future admin/streaming adapters."""

    session_id: str
    status: SessionStatus = "open"
    active_run_id: str | None = None
    queued_run_ids: list[str] = Field(default_factory=list)
    waiting_run_ids: list[str] = Field(default_factory=list)
    runs: list[RunEnvelope] = Field(default_factory=list)


class PersistedSession(Contract):
    """Durable state required to reconstruct a scheduler session."""

    snapshot: SessionSnapshot
    input_requests: list[InputRequest] = Field(default_factory=list)
