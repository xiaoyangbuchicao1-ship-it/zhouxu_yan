"""Model provider and profile admin contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from backend.contracts.schemas.core import Contract


class AdminProviderCreateRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    notes: str = Field(default="", max_length=240)
    preset_type: str = Field(default="custom", max_length=32)
    default_protocol: str
    auth_style: str | None = None
    base_url: str = Field(min_length=1)
    extra_headers: dict[str, str] = Field(default_factory=dict)
    credential_mode: Literal["env_ref", "encrypted_db"] | None = None
    credential_ref: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    enabled: bool = True


class AdminProviderView(Contract):
    id: str
    name: str
    notes: str = ""
    preset_type: str
    default_protocol: str
    auth_style: str
    base_url: str
    extra_headers: dict[str, str] = Field(default_factory=dict)
    credential_mode: str
    credential_ref: str | None = None
    api_key_hint: str | None = None
    enabled: bool
    credential_configured: bool = False
    revision: int = 1
    updated_at: datetime


class AdminProviderUpdateRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=240)
    default_protocol: str | None = None
    auth_style: str | None = None
    base_url: str | None = None
    extra_headers: dict[str, str] | None = None
    credential_mode: Literal["env_ref", "encrypted_db"] | None = None
    credential_ref: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    enabled: bool | None = None


class AdminModelCreateRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    profile_id: str | None = Field(default=None, min_length=1, max_length=160)
    provider_id: str = Field(min_length=1, max_length=64)
    upstream_model_id: str = Field(min_length=1, max_length=200)
    label: str = Field(min_length=1, max_length=160)
    family: Literal["deepseek", "gpt", "claude", "gemini", "glm", "qwen", "kimi", "other"] | None = None
    protocol_override: str | None = None
    context_tokens: int | None = Field(default=None, ge=1024)
    max_output_tokens: int | None = Field(default=None, ge=256)
    thinking_modes: list[Literal["none", "low", "medium", "high", "xhigh", "max"]] | None = None
    default_thinking: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None
    capabilities: dict[str, str] = Field(default_factory=dict)
    enabled: bool = False
    access_scope: Literal["all", "admin_only", "allowlist"] | None = None
    is_default: bool = False
    sort_order: int = 100
    source: str = "admin"
    checked_on: str = "2026-11-22"


class AdminModelUpdateRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    upstream_model_id: str | None = Field(default=None, min_length=1, max_length=200)
    label: str | None = Field(default=None, min_length=1, max_length=160)
    family: Literal["deepseek", "gpt", "claude", "gemini", "glm", "qwen", "kimi", "other"] | None = None
    protocol_override: str | None = None
    context_tokens: int | None = Field(default=None, ge=1024)
    max_output_tokens: int | None = Field(default=None, ge=256)
    thinking_modes: list[Literal["none", "low", "medium", "high", "xhigh", "max"]] | None = None
    default_thinking: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None
    capabilities: dict[str, str] | None = None
    enabled: bool | None = None
    access_scope: Literal["all", "admin_only", "allowlist"] | None = None
    is_default: bool | None = None
    sort_order: int | None = None


class AdminModelView(Contract):
    profile_id: str
    provider_id: str
    upstream_model_id: str
    label: str
    family: str
    protocol_override: str | None = None
    protocol: str
    context_tokens: int
    max_output_tokens: int
    thinking_modes: list[str]
    default_thinking: str
    capabilities: dict[str, str] = Field(default_factory=dict)
    enabled: bool
    access_scope: str
    is_default: bool = False
    is_domestic: bool = False
    sort_order: int = 100
    source: str = "admin"
    checked_on: str | None = None
    connectivity_status: Literal["unverified", "verified", "failed"] = "unverified"
    connectivity_checked_at: datetime | None = None
    connectivity_latency_ms: int | None = None
    connectivity_error: str | None = None
    connectivity_stage: str | None = None
    connectivity_message: str | None = None
    revision: int
    updated_at: datetime


class AdminModelDirectoryResponse(Contract):
    credential_encryption_ready: bool = False
    local_hosts_allowed: bool = False
    providers: list[AdminProviderView]
    models: list[AdminModelView]


class AdminProviderTestRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    model_id: str | None = Field(default=None, max_length=200)


class AdminDiscoveredModelView(Contract):
    id: str
    family: str
    label: str
    already_added: bool = False
    context_tokens: int = 131_072
    max_output_tokens: int = 16_384
    thinking_modes: list[str] = Field(default_factory=lambda: ["none"])
    default_thinking: str = "none"
    inferred_matched: bool = False
    inferred_source: str = "通用默认值"


class AdminProviderDiscoverResponse(Contract):
    supported: bool
    models: list[AdminDiscoveredModelView] = Field(default_factory=list)
    notice: str | None = None


class AdminProviderBalanceResponse(Contract):
    status: Literal["ok", "unknown", "unsupported", "auth_failed", "unreachable"]
    supported: bool
    display: str | None = None
    currency: str | None = None
    total_balance: str | None = None
    granted_balance: str | None = None
    topped_up_balance: str | None = None
    used_amount: str | None = None
    source: str | None = None
    notice: str | None = None


class AdminModelInferResponse(Contract):
    model_id: str
    family: str
    context_tokens: int
    max_output_tokens: int
    thinking_modes: list[str]
    default_thinking: str
    matched: bool
    source_hint: str


class AdminConnectivityTestResponse(Contract):
    ok: bool
    connectivity_status: Literal["verified", "failed"]
    latency_ms: int | None = None
    http_status: int | None = None
    error_code: str | None = None
    stage: str | None = None
    upstream_message: str | None = None


class AdminModelGroupView(Contract):
    id: str
    name: str
    description: str = ""
    allowed_models: list[str] = Field(default_factory=list)
    member_count: int = Field(default=0, ge=0)
    created_at: datetime
    updated_at: datetime


class AdminModelGroupListResponse(Contract):
    groups: list[AdminModelGroupView]


class AdminModelGroupCreateRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=240)
    allowed_models: list[str] = Field(default_factory=list)


class AdminModelGroupUpdateRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=240)
    allowed_models: list[str] | None = None


class AdminDomesticDefaultRequest(Contract):
    model_config = ConfigDict(extra="forbid")
    dry_run: bool = False


class AdminDomesticDefaultChange(Contract):
    profile_id: str
    label: str
    is_domestic: bool
    previous_scope: str
    target_scope: str


class AdminDomesticDefaultResponse(Contract):
    dry_run: bool
    changes: list[AdminDomesticDefaultChange] = Field(default_factory=list)
    default_profile_id: str | None = None
    default_profile_label: str | None = None
    domestic_open_count: int = Field(default=0, ge=0)
