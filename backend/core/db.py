"""唯一 SQLAlchemy 数据库引擎与会话管理。"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = BACKEND_ROOT.parent


def resolve_database_url(value: str) -> str:
    if not value.startswith("sqlite:///"):
        return value
    raw = value.removeprefix("sqlite:///")
    if raw == ":memory:":
        return value
    parsed = urlparse(value)
    if parsed.netloc or Path(raw).is_absolute() or (len(raw) > 1 and raw[1] == ":"):
        return value
    return f"sqlite:///{(WORKSPACE_ROOT / raw).resolve().as_posix()}"


class Database:
    def __init__(self, url: str):
        self.url = resolve_database_url(url)
        is_sqlite = self.url.startswith("sqlite")
        connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}
        self.engine = create_engine(self.url, connect_args=connect_args, pool_pre_ping=True)
        if is_sqlite:
            @event.listens_for(self.engine, "connect")
            def _on_connect(dbapi_conn, _record) -> None:
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                if ":memory:" not in self.url:
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.close()
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            expire_on_commit=False,
        )
        self.fresh_bootstrap = False

    def session(self) -> Session:
        return self.session_factory()

    def sqlite_path(self) -> Path | None:
        if not self.url.startswith("sqlite:///"):
            return None
        raw = self.url.removeprefix("sqlite:///")
        if raw == ":memory:":
            return None
        return Path(raw)

    def initialize(self, *, seed_path: Path | None = None) -> list[str]:
        from backend.core.migrations import run_migrations

        db_path = self.sqlite_path()
        if db_path is not None:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        applied, self.fresh_bootstrap = run_migrations(self, seed_path=seed_path)
        return applied

    def health_check(self) -> bool:
        with self.engine.connect() as conn:
            val = conn.exec_driver_sql("SELECT 1").scalar()
            return val == 1

    def dispose(self) -> None:
        self.engine.dispose()
