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


MIGRATIONS: list[tuple[str, Callable[[Database], None]]] = [
    ("0001_clean_baseline", _m_0001_clean_baseline),
]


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
