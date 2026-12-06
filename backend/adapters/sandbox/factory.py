"""Configuration-driven execution provider construction."""

from __future__ import annotations

from backend.config.settings import Settings
from backend.contracts.ports import ExecutionProvider


def create_execution_provider(settings: Settings) -> ExecutionProvider:
    if settings.execution.provider == "native":
        from backend.adapters.sandbox.native import NativeProvider

        return NativeProvider(settings)
    if settings.execution.provider == "docker":
        from backend.adapters.sandbox.docker import DockerProvider

        return DockerProvider(settings)
    raise ValueError(f"unsupported_execution_provider:{settings.execution.provider}")
