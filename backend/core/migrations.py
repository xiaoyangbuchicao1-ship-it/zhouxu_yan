"""全局唯一有序版本化迁移引擎（取代历史散落脚本）。"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable

from sqlalchemy import inspect

from backend.adapters.storage.orm_models import Base
from backend.core.db import Database

logger = logging.getLogger(__name__)

_SEED_TABLES = (
    "accounts",
    "model_access_groups",
    "model_providers",
    "model_provider_revisions",
    "model_profiles",
    "model_profile_revisions",
    "admin_account_aliases",
    "account_capability_grants",
    "user_preferences",
    "user_prompt_commands",
    "system_settings",
)


def _m_0001_clean_baseline(db: Database) -> None:
    Base.metadata.create_all(db.engine)


def _m_0002_v2_status_cleanup(db: Database) -> None:
    """v2 终态收敛：删除历史 paused / pausing 运行记录，完整保留其他运行、会话与账号数据。"""
    with db.engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM conversation_runs WHERE status IN ('paused', 'pausing')")


MIGRATIONS: list[tuple[str, Callable[[Database], None]]] = [
    ("0001_clean_baseline", _m_0001_clean_baseline),
    ("0002_v2_status_cleanup", _m_0002_v2_status_cleanup),
]

_KNOWN_LEGACY_HOT_TABLES = {
    "run_checkpoints",
    "run_events",
    "run_visible",
    "tool_calls",
    "sqlite_sequence",
}


def _h_0001_v2_observability_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS run_checkpoints ("
        "run_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, status TEXT NOT NULL, "
        "body TEXT NOT NULL, input_requests_json TEXT NOT NULL DEFAULT '[]', updated_at TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS ix_run_checkpoints_conv ON run_checkpoints(conversation_id)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS run_events ("
        "run_id TEXT NOT NULL, sequence INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY(run_id, sequence))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS run_visible ("
        "run_id TEXT PRIMARY KEY, text TEXT NOT NULL, sequence INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS tool_calls ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, tool TEXT NOT NULL, source TEXT NOT NULL, "
        "outcome TEXT NOT NULL, duration_ms INTEGER NOT NULL, mode TEXT, account_id TEXT, "
        "conversation_id TEXT, run_id TEXT, error_code TEXT)"
    )
    existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(tool_calls)").fetchall()}
    for col, ddl in (
        ("round_index", "INTEGER"),
        ("action_id", "TEXT"),
        ("args_summary", "TEXT"),
        ("result_summary", "TEXT"),
        ("hit_count", "INTEGER"),
    ):
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE tool_calls ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_tool_calls_ts ON tool_calls(ts)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_tool_calls_tool ON tool_calls(tool, ts)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_tool_calls_run_round ON tool_calls(run_id, round_index, id)")

    conn.execute(
        "CREATE TABLE IF NOT EXISTS model_calls ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, run_id TEXT NOT NULL, "
        "conversation_id TEXT, account_id TEXT, round_index INTEGER NOT NULL, attempt_index INTEGER NOT NULL DEFAULT 1, "
        "purpose TEXT NOT NULL DEFAULT 'main', "
        "model_profile_id TEXT, upstream_model_id TEXT, protocol TEXT, thinking_mode TEXT, mode TEXT, "
        "status TEXT NOT NULL, http_status INTEGER, error_code TEXT, upstream_error_summary TEXT, "
        "input_tokens INTEGER, cached_tokens INTEGER, cache_creation_tokens INTEGER, output_tokens INTEGER, "
        "hit_ratio REAL, ttft_ms REAL, duration_ms INTEGER NOT NULL, prefix_hash TEXT, "
        "prefix_invalidated INTEGER NOT NULL DEFAULT 0, compaction_triggered INTEGER NOT NULL DEFAULT 0, "
        "compacted_from_tokens INTEGER, compacted_to_tokens INTEGER, finish_reason TEXT, created_at TEXT NOT NULL)"
    )
    for idx_sql in (
        "CREATE INDEX IF NOT EXISTS ix_model_calls_created ON model_calls(created_at)",
        "CREATE INDEX IF NOT EXISTS ix_model_calls_run_round ON model_calls(run_id, round_index, attempt_index)",
        "CREATE INDEX IF NOT EXISTS ix_model_calls_profile ON model_calls(model_profile_id, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_model_calls_protocol ON model_calls(protocol, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_model_calls_account ON model_calls(account_id, created_at)",
    ):
        conn.execute(idx_sql)

    conn.execute(
        "CREATE TABLE IF NOT EXISTS run_telemetry_summary ("
        "run_id TEXT PRIMARY KEY, conversation_id TEXT, account_id TEXT, mode TEXT, "
        "model_profile_id TEXT, protocol TEXT, thinking_mode TEXT, status TEXT NOT NULL, "
        "stop_reason TEXT, error_code TEXT, rounds INTEGER NOT NULL DEFAULT 0, "
        "model_call_count INTEGER NOT NULL DEFAULT 0, retry_count INTEGER NOT NULL DEFAULT 0, "
        "compaction_count INTEGER NOT NULL DEFAULT 0, prefix_invalidation_count INTEGER NOT NULL DEFAULT 0, "
        "total_input_tokens INTEGER, total_cached_tokens INTEGER, total_cache_creation_tokens INTEGER, "
        "total_output_tokens INTEGER, avg_cache_hit_ratio REAL, total_tool_calls INTEGER NOT NULL DEFAULT 0, "
        "tool_success_count INTEGER NOT NULL DEFAULT 0, wall_ms INTEGER, avg_round_ms INTEGER, "
        "avg_ttft_ms REAL, delivery_check_json TEXT, created_at TEXT NOT NULL, completed_at TEXT)"
    )
    for idx_sql in (
        "CREATE INDEX IF NOT EXISTS ix_rts_created ON run_telemetry_summary(created_at)",
        "CREATE INDEX IF NOT EXISTS ix_rts_profile ON run_telemetry_summary(model_profile_id, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_rts_account ON run_telemetry_summary(account_id, created_at)",
    ):
        conn.execute(idx_sql)

    legacy_ids = [
        (str(r[0]),)
        for r in conn.execute("SELECT run_id FROM run_checkpoints WHERE status IN ('paused', 'pausing')").fetchall()
    ]
    if legacy_ids:
        conn.executemany("DELETE FROM run_events WHERE run_id=?", legacy_ids)
        conn.executemany("DELETE FROM run_visible WHERE run_id=?", legacy_ids)
        conn.executemany("DELETE FROM tool_calls WHERE run_id=?", legacy_ids)
        conn.executemany("DELETE FROM run_checkpoints WHERE run_id=?", legacy_ids)


def _h_0002_model_calls_purpose(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(model_calls)").fetchall()}
    if "purpose" not in cols:
        conn.execute("ALTER TABLE model_calls ADD COLUMN purpose TEXT NOT NULL DEFAULT 'main'")


HOT_MIGRATIONS: list[tuple[str, Callable[[sqlite3.Connection], None]]] = [
    ("0001_v2_observability_tables", _h_0001_v2_observability_tables),
    ("0002_model_calls_purpose", _h_0002_model_calls_purpose),
]


def run_hot_migrations(run_store_path: Path) -> list[str]:
    """热账 runs.sqlite3 唯一有序迁移入口（兼容从无 run_schema_migrations 的 v1 热库平滑升至 v2）。"""
    run_store_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(run_store_path, timeout=30)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if tables and "run_schema_migrations" not in tables and not tables.issubset(_KNOWN_LEGACY_HOT_TABLES):
            raise RuntimeError(
                "explicit_migration_required: unexpected tables in hot database without run_schema_migrations"
            )
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS run_schema_migrations ("
                "version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            already = {
                str(r[0]) for r in conn.execute("SELECT version FROM run_schema_migrations").fetchall()
            }
            applied: list[str] = []
            for version, handler in HOT_MIGRATIONS:
                if version in already:
                    continue
                handler(conn)
                conn.execute(
                    "INSERT INTO run_schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                    (version,),
                )
                applied.append(version)
            return applied


def import_seed_snapshot(db: Database, seed_path: Path) -> int:
    """从纯净种子 SQLite 导入核心身份与模型配置表（仅空库首次启动执行）。"""
    if not seed_path.is_file():
        return 0
    total_rows = 0
    with closing(sqlite3.connect(f"file:{seed_path.as_posix()}?mode=ro", uri=True)) as src:
        src.row_factory = sqlite3.Row
        with db.engine.begin() as conn:
            for table in _SEED_TABLES:
                exists = src.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if not exists:
                    continue
                target_cols = {col["name"] for col in inspect(conn).get_columns(table)}
                rows = src.execute(f'SELECT * FROM "{table}"').fetchall()
                if not rows:
                    continue
                src_cols = [c for c in rows[0].keys() if c in target_cols]
                payload = [{c: row[c] for c in src_cols} for row in rows]
                orm_table = Base.metadata.tables.get(table)
                if orm_table is not None:
                    fk_valid_sets: dict[str, set] = {}
                    for col_name in src_cols:
                        orm_col = orm_table.columns.get(col_name)
                        if orm_col is None or not orm_col.foreign_keys:
                            continue
                        valid_keys: set | None = None
                        for fk in orm_col.foreign_keys:
                            parent_keys = {
                                r[0]
                                for r in conn.exec_driver_sql(
                                    f'SELECT "{fk.column.name}" FROM "{fk.column.table.name}"'
                                ).fetchall()
                            }
                            valid_keys = parent_keys if valid_keys is None else (valid_keys & parent_keys)
                        if valid_keys is not None:
                            fk_valid_sets[col_name] = valid_keys
                    if fk_valid_sets:
                        filtered = [
                            row
                            for row in payload
                            if all(
                                row[col_name] is None or row[col_name] in valid_keys
                                for col_name, valid_keys in fk_valid_sets.items()
                            )
                        ]
                        skipped = len(payload) - len(filtered)
                        if skipped > 0:
                            logger.warning("Skipping %s orphaned seed rows in %s", skipped, table)
                        payload = filtered
                if not payload:
                    continue
                col_list = ", ".join(f'"{c}"' for c in src_cols)
                bind_list = ", ".join(f":{c}" for c in src_cols)
                conn.exec_driver_sql(
                    f'INSERT OR IGNORE INTO "{table}" ({col_list}) VALUES ({bind_list})',
                    payload,
                )
                total_rows += len(payload)
    logger.info("Imported %s seed rows from %s", total_rows, seed_path.name)
    return total_rows


def run_migrations(db: Database, *, seed_path: Path | None = None) -> tuple[list[str], bool]:
    existing_tables = set(inspect(db.engine).get_table_names())
    was_empty_db = not existing_tables

    if existing_tables and "schema_migrations" not in existing_tables:
        raise RuntimeError(
            "explicit_migration_required: non-empty database lacks schema_migrations table"
        )

    with db.engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version TEXT PRIMARY KEY, "
            "applied_at TEXT NOT NULL)"
        )
        applied_rows = conn.exec_driver_sql(
            "SELECT version FROM schema_migrations"
        ).fetchall()
        already_applied = {row[0] for row in applied_rows}

    newly_applied: list[str] = []
    for version, handler in MIGRATIONS:
        if version in already_applied:
            continue
        handler(db)
        newly_applied.append(version)

    with db.engine.connect() as conn:
        core_count = conn.exec_driver_sql(
            "SELECT (SELECT COUNT(*) FROM accounts) + "
            "(SELECT COUNT(*) FROM model_profiles) + "
            "(SELECT COUNT(*) FROM conversations)"
        ).scalar_one()
    fresh_bootstrap = was_empty_db or (core_count == 0)

    if fresh_bootstrap and seed_path is not None and seed_path.is_file():
        import_seed_snapshot(db, seed_path)

    if newly_applied:
        with db.engine.begin() as conn:
            for version in newly_applied:
                conn.exec_driver_sql(
                    "INSERT INTO schema_migrations(version, applied_at) VALUES (:v, datetime('now'))",
                    {"v": version},
                )

    return newly_applied, fresh_bootstrap
