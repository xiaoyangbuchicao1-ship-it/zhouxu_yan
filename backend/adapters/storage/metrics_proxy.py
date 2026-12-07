"""统一将工具遥测写入 runs.sqlite3 的 tool_calls 表（不再单建 telemetry.sqlite3）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.adapters.storage.run_store import SQLiteRunStore

_ACTIVE_STORE: "SQLiteRunStore | None" = None


def configure(store: "SQLiteRunStore | None") -> "SQLiteRunStore | None":
    global _ACTIVE_STORE
    _ACTIVE_STORE = store
    return _ACTIVE_STORE


def record_tool(**kwargs) -> None:
    if _ACTIVE_STORE is not None:
        _ACTIVE_STORE.record_tool(**kwargs)


def record_model_call(**kwargs) -> None:
    if _ACTIVE_STORE is not None:
        _ACTIVE_STORE.record_model_call(**kwargs)


def record_run_summary(**kwargs) -> None:
    if _ACTIVE_STORE is not None:
        _ACTIVE_STORE.record_run_summary(**kwargs)


def mark_run_running(**kwargs) -> None:
    if _ACTIVE_STORE is not None:
        _ACTIVE_STORE.mark_run_running(**kwargs)
