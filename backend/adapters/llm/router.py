"""Per-run model routing over the existing Harness model ports."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar

from backend.config.settings import Settings, load_key
from backend.contracts.modules.loop import DecisionProposal, LedgerMessage, ReasoningInput, ToolSpec
from backend.contracts.schemas.core import Error, ModuleRequest, PortError
from backend.adapters.llm.deepseek import DeepSeekModel
from backend.adapters.llm.protocols import adapter_for
from backend.adapters.llm.registry import ModelRegistry
from backend.adapters.llm.relay_config import load_relay_config


_BLOCKED_CUSTOM_HEADERS = {
    "authorization", "x-api-key", "x-goog-api-key", "host", "content-length",
    "transfer-encoding", "connection", "cookie", "proxy-authorization",
}


def _apply_provider_headers(adapter, revision, key) -> None:
    """Apply one immutable provider revision without leaking auth across it."""

    headers = adapter.client.headers
    for name in ("Authorization", "x-api-key", "x-goog-api-key"):
        if name in headers:
            del headers[name]
    secret = key.get_secret_value()
    if revision.auth_style == "bearer":
        headers["Authorization"] = "Bearer " + secret
    elif revision.auth_style == "x-api-key":
        headers["x-api-key"] = secret
    elif revision.auth_style == "x-goog-api-key":
        headers["x-goog-api-key"] = secret
    elif revision.auth_style != "none":
        raise ValueError("model_auth_style_invalid")
    for name, value in revision.extra_headers.items():
        if name.lower() in _BLOCKED_CUSTOM_HEADERS:
            raise ValueError("model_extra_header_forbidden")
        headers[name] = value


def build_profile_adapter(registry: ModelRegistry, profile_id: str, events, *, profile_revision_id: str | None = None, key=None) -> DeepSeekModel:
    """The one way a profile becomes a wire adapter: Runs and admin probes share it."""
    selected = registry.runtime_settings(profile_id, profile_revision_id=profile_revision_id)
    revision = registry.resolve(profile_id, profile_revision_id=profile_revision_id)
    key = key if key is not None else registry.credential(revision)
    adapter = adapter_for(selected, key, events)
    if hasattr(adapter, "client"):
        _apply_provider_headers(adapter, revision, key)
    return adapter


class RoutedModel:
    """One Harness-facing model that selects an adapter by immutable Run input."""

    def __init__(self, settings: Settings, events, *, registry=None):
        self.settings = settings
        self.events = events
        self.registry = registry or ModelRegistry(settings)
        self._adapters: dict[str | tuple[str, str], DeepSeekModel] = {}
        self._retired_adapters: list = []
        self._closing_tasks: set[asyncio.Task] = set()
        self._run_profiles: dict[str, str] = {}
        self._run_revisions: dict[str, str | None] = {}
        self._active_run: ContextVar[str | None] = ContextVar(
            f"model_run_{id(self)}", default=None
        )

    def bind_run(
        self,
        run_id: str,
        profile_id: str | None,
        snapshot=None,
    ) -> None:
        if snapshot is not None and profile_id is not None and snapshot.profile_id != profile_id:
            raise PortError(Error(
                code="model_profile_changed",
                message="本次任务保存的模型与当前选择不一致，请重新开始。",
            ))
        if profile_id:
            selected = profile_id
        elif snapshot is not None:
            selected = snapshot.profile_id
        else:
            default_fn = getattr(self.registry, "default_profile_id", None)
            selected = default_fn() if callable(default_fn) else self.settings.model.name
        requested_revision = getattr(snapshot, "profile_revision_id", None) if snapshot is not None else None
        if hasattr(self.registry, "resolve"):
            revision = self.registry.resolve(selected, profile_revision_id=requested_revision)
            profile = revision.profile
            revision_id = revision.profile_revision_id
        else:
            profile = self.registry.get(selected)
            revision = None
            revision_id = getattr(profile, "profile_revision_id", None)
        if not profile.configured and profile.provider != "deepseek":
            raise PortError(self.settings.error("model_profile_invalid"))
        # Historical snapshots remain routable after a profile is disabled;
        # only a new submission without a snapshot is blocked.
        if profile_id is not None and snapshot is None and not profile.available:
            raise PortError(self.settings.error("model_profile_invalid"))
        bound_profile = self._run_profiles.get(run_id)
        bound_revision = self._run_revisions.get(run_id)
        if bound_profile is not None and (bound_profile != selected or bound_revision != revision_id):
            raise PortError(self.settings.error("context_configuration"))
        if snapshot is not None:
            facts = {
                "provider": profile.provider,
                "model_id": profile.model_id,
                "protocol": profile.protocol,
            }
            for name, expected in facts.items():
                if getattr(snapshot, name, expected) != expected:
                    raise PortError(Error(
                        code="model_profile_changed",
                        message="本次任务保存的模型配置已变化，请重新开始。",
                    ))
            expected_profile_revision = getattr(snapshot, "profile_revision_id", None)
            if expected_profile_revision is not None and expected_profile_revision != revision_id:
                raise PortError(Error(
                    code="model_profile_changed",
                    message="本次任务保存的模型版本已不存在，无法继续。",
                ))
            expected_provider_revision = getattr(snapshot, "provider_revision_id", None)
            if expected_provider_revision is not None and revision is not None and expected_provider_revision != revision.provider_revision_id:
                raise PortError(Error(
                    code="model_profile_changed",
                    message="本次任务保存的连接版本已不存在，无法继续。",
                ))
            if getattr(snapshot, "thinking_mode", None) not in profile.thinking_modes:
                raise PortError(Error(
                    code="model_profile_changed",
                    message="本次任务保存的思考档位已不可用，请重新选择模型。",
                ))
            if snapshot.thinking_mode != self.settings.model.thinking_mode:
                raise PortError(Error(
                    code="model_profile_changed",
                    message="本次任务的思考档位与执行配置不一致，请重新开始。",
                ))
        self._run_profiles[run_id] = selected
        self._run_revisions[run_id] = revision_id
        self._active_run.set(run_id)

    def _adapter_for(self, run_id: str) -> DeepSeekModel:
        if run_id not in self._run_profiles:
            raise PortError(Error(
                code="model_run_unbound", message="任务尚未绑定模型，无法开始调用。"
            ))
        profile_id = self._run_profiles[run_id]
        revision_id = self._run_revisions.get(run_id)
        cache_key = profile_id if revision_id is None else (profile_id, revision_id)
        adapter = self._adapters.get(cache_key)
        if adapter is not None:
            return adapter
        if all(hasattr(self.registry, name) for name in ("runtime_settings", "resolve", "credential")):
            adapter = build_profile_adapter(self.registry, profile_id, self.events, profile_revision_id=revision_id)
        else:
            selected = self.registry.runtime_settings(
                profile_id, profile_revision_id=revision_id
            ) if hasattr(self.registry, "runtime_settings") else self.settings
            key = (
                load_key(selected)
                if selected.model.provider == "deepseek"
                else load_relay_config(selected.model.credential_file).key
            )
            adapter = adapter_for(selected, key, self.events)
        self._adapters[cache_key] = adapter
        self._evict_unused_stale_adapters(profile_id, keep_key=cache_key)
        return adapter

    @staticmethod
    async def _close_adapter(adapter) -> None:
        if hasattr(adapter, "__aexit__"):
            await adapter.__aexit__(None, None, None)
        elif hasattr(adapter, "aclose"):
            await adapter.aclose()

    def _schedule_close(self, adapter) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._retired_adapters.append(adapter)
            return
        task = loop.create_task(self._close_adapter(adapter))
        self._closing_tasks.add(task)
        task.add_done_callback(self._closing_tasks.discard)

    def _evict_unused_stale_adapters(
        self, profile_id: str, *, keep_key: str | tuple[str, str] | None = None
    ) -> None:
        active_keys: set[str | tuple[str, str]] = {
            bound_profile
            if self._run_revisions.get(bound_run) is None
            else (bound_profile, self._run_revisions[bound_run])
            for bound_run, bound_profile in self._run_profiles.items()
        }
        profile_keys = [
            key
            for key in list(self._adapters)
            if (key == profile_id) or (isinstance(key, tuple) and key[0] == profile_id)
        ]
        if keep_key is None and len(profile_keys) <= 1:
            return
        for key in profile_keys:
            if keep_key is not None and key == keep_key:
                continue
            if key in active_keys:
                continue
            # If called from close_run without an explicit keep_key, keep the newest adapter unless inactive ones remain.
            if keep_key is None and key == profile_keys[-1]:
                continue
            stale = self._adapters.pop(key)
            self._schedule_close(stale)

    def _current(self) -> DeepSeekModel:
        return self._adapter_for(self._active_run.get() or "")

    def context_budget(self):
        return self._current().context_budget()

    def estimate_context(
        self,
        system_prompt: str,
        messages: list[LedgerMessage],
        tools: list[ToolSpec],
        *,
        run_id: str,
        mode: str | None = None,
        purpose: str = "main",
    ):
        adapter = self._adapter_for(run_id)
        return adapter.estimate_context(system_prompt, messages, tools, run_id=run_id, mode=mode, purpose=purpose)

    def last_input_tokens(self, run_id: str) -> int:
        fn = getattr(self._adapter_for(run_id), "last_input_tokens", None)
        return int(fn(run_id) or 0) if callable(fn) else 0

    def last_usage(self, run_id: str) -> dict | None:
        fn = getattr(self._adapter_for(run_id), "last_usage", None)
        return fn(run_id) if callable(fn) else None

    def supports_images(self) -> bool:
        return self._current().supports_images()

    def allocate_tool_context(self, used_tokens: int, call_count: int, image_count: int = 0):
        return self._current().allocate_tool_context(used_tokens, call_count, image_count)

    async def decide(self, request: ModuleRequest[ReasoningInput]) -> DecisionProposal:
        return await self._adapter_for(request.run_id).decide(request)

    async def decide_stream(self, request, on_delta):
        return await self._adapter_for(request.run_id).decide_stream(request, on_delta)

    def export_run_state(self, run_id: str) -> dict:
        return self._adapter_for(run_id).export_run_state(run_id)

    def restore_run_state(self, run_id: str, value: dict) -> None:
        # The Run owns the model choice. A checkpoint may restore protocol
        # state, but must never silently replace that choice.
        self._adapter_for(run_id).restore_run_state(run_id, value)

    def close_run(self, run_id: str) -> None:
        profile_id = self._run_profiles.pop(run_id, None)
        revision_id = self._run_revisions.pop(run_id, None)
        cache_key = profile_id if revision_id is None else (profile_id, revision_id)
        adapter = self._adapters.get(cache_key)
        if adapter is not None:
            adapter.close_run(run_id)
        if profile_id is not None:
            self._evict_unused_stale_adapters(profile_id)
        if self._active_run.get() == run_id:
            self._active_run.set(None)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        for adapter in list(self._adapters.values()):
            await self._close_adapter(adapter)
        while self._retired_adapters:
            await self._close_adapter(self._retired_adapters.pop())
        if self._closing_tasks:
            await asyncio.gather(*list(self._closing_tasks), return_exceptions=True)
            self._closing_tasks.clear()
        self._adapters.clear()
        self._run_profiles.clear()
        self._run_revisions.clear()
        self._active_run.set(None)


@asynccontextmanager
async def open_routed_model(*, settings: Settings, events, directory=None):
    model = RoutedModel(settings, events, registry=ModelRegistry(settings, directory=directory))
    async with model:
        yield model


__all__ = ["RoutedModel", "build_profile_adapter", "open_routed_model"]
