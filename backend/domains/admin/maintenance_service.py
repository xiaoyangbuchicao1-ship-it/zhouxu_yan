"""安全存储清理与双库热备份（zhouxu.sqlite3 + runs.sqlite3）。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete, select

from backend.adapters.sandbox.workspace import _safe_part
from backend.adapters.storage.audit import add_audit_event
from backend.adapters.storage.ops_config import load_ops_config
from backend.adapters.storage.orm_models import (
    ConversationModel,
    ConversationRunModel,
    EmailVerificationCodeModel,
    MaterialModel,
    SessionModel,
)
from backend.config.settings import BACKEND_ROOT, Settings
from backend.core.db import Database

_BACKUP_NAME_RE = re.compile(r"^zhouxu-backup-[A-Za-z0-9_-]+\.zip$")
_WARN_FREE_BYTES = 20 * 1024 * 1024 * 1024
_CRITICAL_FREE_BYTES = 5 * 1024 * 1024 * 1024
_ACTIVE_RUN_STATUSES = ("queued", "running", "pausing", "paused", "waiting_user")
_DIR_CACHE: dict[str, tuple[float, tuple[int, int]]] = {}
_DIR_LOCK = threading.Lock()
_logger = logging.getLogger(__name__)


def _dir_size(path: Path) -> tuple[int, int]:
    total = files = 0
    if not path.is_dir():
        return 0, 0
    for item in path.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
                files += 1
        except OSError as exc:
            _logger.debug("stat_skipped path=%s err=%s", item, exc)
            continue
    return total, files


def _resolve_root(configured: str) -> Path:
    path = Path(configured)
    return path.resolve() if path.is_absolute() else (BACKEND_ROOT.parent / path).resolve()


class RuntimeMaintenanceService:
    def __init__(self, *, database: Database, settings: Settings, database_path: Path | None, run_store_path: Path | None, backups_dir: Path):
        self.database = database
        self.settings = settings
        self.database_path = database_path
        self.run_store_path = run_store_path
        self.data_root = BACKEND_ROOT.parent / "data"
        self.backups_dir = backups_dir
        self._lock = threading.Lock()
        self._last_cleanup_at: float | None = None
        self._last_cleanup_bytes = 0

    def host_storage(self) -> dict:
        target = self.data_root if self.data_root.exists() else (self.database_path.parent if self.database_path else BACKEND_ROOT.parent)
        usage = shutil.disk_usage(target)
        status = "critical" if usage.free < _CRITICAL_FREE_BYTES else ("warn" if usage.free < _WARN_FREE_BYTES else "ok")
        return {"total_bytes": usage.total, "used_bytes": usage.used, "free_bytes": usage.free, "status": status}

    def _safe_cleanup_targets(self) -> tuple[list[tuple[str, Path, int, int]], dict]:
        now_ts = time.time()
        min_age = 3600
        now_dt = datetime.now(timezone.utc)
        with self.database.session() as session:
            known_convs = {_safe_part(cid) for cid in session.scalars(select(ConversationModel.id)).all()}
            active_convs = {_safe_part(cid) for cid in session.scalars(select(ConversationModel.id).join(ConversationRunModel, ConversationRunModel.conversation_id == ConversationModel.id).where(ConversationRunModel.status.in_(_ACTIVE_RUN_STATUSES))).all()}
            materials = session.execute(select(MaterialModel.id, MaterialModel.checksum)).all()
            known_mats = {mid for mid, _ in materials}
            known_checksums = {checksum for _, checksum in materials if checksum}
            exp_sess = session.query(SessionModel).filter((SessionModel.expires_at < now_dt - timedelta(days=7)) | (SessionModel.revoked_at.is_not(None) & (SessionModel.revoked_at < now_dt - timedelta(days=30)))).count()
            exp_codes = session.query(EmailVerificationCodeModel).filter(EmailVerificationCodeModel.expires_at < now_dt - timedelta(days=1)).count()

        targets: list[tuple[str, Path, int, int]] = []
        ws_root = _resolve_root(self.settings.execution.workspace_root)
        if ws_root.is_dir():
            for acct_dir in ws_root.iterdir():
                if not acct_dir.is_dir():
                    continue
                if acct_dir.name == ".skill-packages":
                    for sub in acct_dir.iterdir():
                        if not sub.is_dir():
                            continue
                        for cdir in sub.iterdir():
                            if cdir.is_dir() and cdir.name not in known_convs and cdir.name not in active_convs:
                                try:
                                    if now_ts - cdir.stat().st_mtime > min_age:
                                        targets.append(("orphan_skill_cache", cdir, *_dir_size(cdir)))
                                except OSError as exc:
                                    _logger.debug("skill_cache_stat_skipped path=%s err=%s", cdir, exc)
                                    continue
                    continue
                for cdir in acct_dir.iterdir():
                    if not cdir.is_dir():
                        continue
                    is_active = cdir.name in active_convs
                    if not is_active and cdir.name not in known_convs:
                        try:
                            if now_ts - cdir.stat().st_mtime > min_age:
                                targets.append(("orphan_workspace", cdir, *_dir_size(cdir)))
                        except OSError as exc:
                            _logger.debug("workspace_stat_skipped path=%s err=%s", cdir, exc)
                            continue
                    elif not is_active and (rdir := cdir / ".zhouxu-render").is_dir():
                        try:
                            if now_ts - rdir.stat().st_mtime > min_age:
                                targets.append(("render_scratch", rdir, *_dir_size(rdir)))
                        except OSError as exc:
                            _logger.debug("render_stat_skipped path=%s err=%s", rdir, exc)
                            continue

        for kind, root_cfg in (("orphan_derived_material", self.settings.materials.cache_root), ("orphan_original_material", self.settings.materials.storage_root)):
            r = _resolve_root(root_cfg)
            if not r.is_dir():
                continue
            entries = [e for p in r.iterdir() if p.is_dir() for e in (p.iterdir() if kind == "orphan_original_material" else [p]) if e.is_dir()]
            for entry in entries:
                material_id = entry.name
                if kind == "orphan_derived_material":
                    try:
                        metadata = json.loads((entry / "material.json").read_text(encoding="utf-8"))
                        material_id = metadata["manifest"]["material_id"]
                        if not isinstance(material_id, str) or not material_id:
                            raise ValueError("missing_material_id")
                        # Parsing is shared by content: another live upload may reuse this cache.
                        if metadata["manifest"].get("content_fingerprint") in known_checksums:
                            continue
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        _logger.warning("material_cache_owner_unknown path=%s err=%s", entry, exc)
                        continue
                if material_id not in known_mats:
                    try:
                        if now_ts - entry.stat().st_mtime > min_age:
                            targets.append((kind, entry, *_dir_size(entry)))
                    except OSError as exc:
                        _logger.debug("material_stat_skipped path=%s err=%s", entry, exc)
                        continue
        return targets, {"expired_sessions": int(exp_sess or 0), "expired_codes": int(exp_codes or 0)}

    def cleanup_preview(self) -> dict:
        targets, db_rows = self._safe_cleanup_targets()
        grouped = {
            "render_scratch": {"key": "render_scratch", "label": "文档排版临时文件", "bytes": 0, "items": 0},
            "orphan_workspace": {"key": "orphan_workspace", "label": "已删会话残留草稿夹", "bytes": 0, "items": 0},
            "orphan_materials": {"key": "orphan_materials", "label": "已删附件孤立缓存", "bytes": 0, "items": 0},
            "expired_tokens": {"key": "expired_tokens", "label": "过期登录票据与验证码", "bytes": 0, "items": db_rows["expired_sessions"] + db_rows["expired_codes"]},
        }
        for kind, _, b, _ in targets:
            bucket = "render_scratch" if kind == "render_scratch" else ("orphan_workspace" if kind in {"orphan_workspace", "orphan_skill_cache"} else "orphan_materials")
            grouped[bucket]["bytes"] += b
            grouped[bucket]["items"] += 1
        return {
            "reclaimable_bytes": sum(v["bytes"] for v in grouped.values()),
            "reclaimable_items": sum(v["items"] for v in grouped.values()),
            "last_cleanup_at": self._last_cleanup_at,
            "last_cleanup_bytes": self._last_cleanup_bytes,
            "breakdown": [v for v in grouped.values() if v["items"] > 0 or v["bytes"] > 0],
        }

    async def cleanup_preview_async(self) -> dict:
        return await asyncio.to_thread(self.cleanup_preview)

    async def run_cleanup_async(self, *, actor_id: str | None = None, reason: str = "manual") -> dict:
        return await asyncio.to_thread(self.run_cleanup, actor_id=actor_id, reason=reason)

    def run_cleanup(self, *, actor_id: str | None = None, reason: str = "manual") -> dict:
        with self._lock:
            targets, _ = self._safe_cleanup_targets()
            cleaned_bytes = cleaned_dirs = 0
            allowed = (_resolve_root(self.settings.execution.workspace_root), _resolve_root(self.settings.materials.cache_root), _resolve_root(self.settings.materials.storage_root))
            for _, target, b, _ in targets:
                res = target.resolve()
                if any(r in res.parents for r in allowed) and res.is_dir():
                    shutil.rmtree(res, ignore_errors=True)
                    cleaned_bytes += b
                    cleaned_dirs += 1
            now_dt = datetime.now(timezone.utc)
            with self.database.session() as session:
                rs = session.execute(delete(SessionModel).where((SessionModel.expires_at < now_dt - timedelta(days=7)) | (SessionModel.revoked_at.is_not(None) & (SessionModel.revoked_at < now_dt - timedelta(days=30)))))
                rc = session.execute(delete(EmailVerificationCodeModel).where(EmailVerificationCodeModel.expires_at < now_dt - timedelta(days=1)))
                rows_deleted = int(rs.rowcount or 0) + int(rc.rowcount or 0)
                if actor_id:
                    add_audit_event(session, actor_id=actor_id, target_account_id=None, action="system.cleanup", resource_type="system", resource_id=reason, details={"cleaned_bytes": cleaned_bytes, "cleaned_dirs": cleaned_dirs, "cleaned_rows": rows_deleted})
                session.commit()
            self._last_cleanup_at, self._last_cleanup_bytes = time.time(), cleaned_bytes
            with _DIR_LOCK:
                _DIR_CACHE.clear()
            return {"cleaned_bytes": cleaned_bytes, "cleaned_dirs": cleaned_dirs, "cleaned_rows": rows_deleted}

    def list_backups(self) -> list[dict]:
        if not self.backups_dir.is_dir():
            return []
        items = [
            {"name": e.name, "size_bytes": e.stat().st_size, "modified_at": e.stat().st_mtime}
            for e in sorted(self.backups_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
            if e.is_file() and _BACKUP_NAME_RE.fullmatch(e.name)
        ]
        return items[:30]

    def resolve_backup_path(self, filename: str) -> Path | None:
        if not _BACKUP_NAME_RE.fullmatch(filename or ""):
            return None
        root = self.backups_dir.resolve()
        cand = (root / filename).resolve()
        return cand if root in cand.parents and cand.is_file() else None

    def create_backup(self, *, actor_id: str | None = None, reason: str = "manual", keep_count: int = 7) -> dict:
        with self._lock:
            self.backups_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            zip_name = f"zhouxu-backup-{stamp}.zip"
            final_path = self.backups_dir / zip_name
            if final_path.exists():
                zip_name = f"zhouxu-backup-{stamp}-{int(time.time() * 1000) % 1000:03d}.zip"
                final_path = self.backups_dir / zip_name
            sources: list[tuple[str, Path]] = []
            if self.database_path and self.database_path.is_file():
                sources.append(("zhouxu.sqlite3", self.database_path))
            if self.run_store_path and self.run_store_path.is_file():
                sources.append(("runs.sqlite3", self.run_store_path))

            manifest: dict[str, object] = {"created_at": datetime.now(timezone.utc).isoformat(), "reason": reason, "databases": {}}
            with tempfile.TemporaryDirectory(prefix="zx-hot-backup-") as tmpdir:
                tr = Path(tmpdir)
                tz = tr / zip_name
                with zipfile.ZipFile(tz, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for arcname, src in sources:
                        staged = tr / arcname
                        with closing(sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True, timeout=15)) as sc, closing(sqlite3.connect(staged)) as dc:
                            sc.backup(dc)
                            dc.execute("PRAGMA journal_mode=DELETE")
                            if dc.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                                raise RuntimeError(f"backup_integrity_failed:{arcname}")
                        manifest["databases"][arcname] = {"size_bytes": staged.stat().st_size, "sha256": hashlib.sha256(staged.read_bytes()).hexdigest()}
                        zf.write(staged, arcname=arcname)
                    zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                shutil.move(str(tz), str(final_path))
            for stale in [p for p in sorted(self.backups_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True) if p.is_file() and _BACKUP_NAME_RE.fullmatch(p.name)][max(1, keep_count):]:
                stale.unlink(missing_ok=True)
            st = final_path.stat()
            if actor_id:
                with self.database.session() as session:
                    add_audit_event(session, actor_id=actor_id, target_account_id=None, action="system.backup_created", resource_type="system", resource_id=zip_name, details={"size_bytes": st.st_size, "reason": reason})
                    session.commit()
            return {"name": zip_name, "size_bytes": st.st_size, "modified_at": st.st_mtime}

    async def background_loop(self, stop_event: asyncio.Event) -> None:
        logger = logging.getLogger(__name__)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=600)
            return
        except TimeoutError:  # cleanup: initial delay before background maintenance
            pass
        while not stop_event.is_set():
            try:
                cfg = await asyncio.to_thread(load_ops_config, self.database)
                if cfg.auto_maintenance_enabled:
                    await asyncio.to_thread(self.run_cleanup, actor_id=None, reason="scheduled")
                    existing = self.list_backups()
                    if not existing or (time.time() - existing[0]["modified_at"]) > 20 * 3600:
                        await asyncio.to_thread(self.create_backup, actor_id=None, reason="scheduled", keep_count=cfg.backup_keep_days)
            except Exception as exc:
                logger.warning("scheduled_maintenance_failed err=%s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=24 * 3600)
            except TimeoutError:
                _logger.debug("scheduled_maintenance_wakeup")
                continue
