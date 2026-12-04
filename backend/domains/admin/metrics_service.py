"""管理台硬件/并发/延迟遥测与工具/双库目录视图（无 legacy telemetry.sqlite3 或 maritime-corpus.sqlite3）。"""

from __future__ import annotations

import base64
import ctypes
import json
import logging
import math
import os
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
from sqlalchemy import select

from backend.adapters.storage.orm_models import ConversationRunModel
from backend.adapters.storage.run_store import SQLiteRunStore, source_of
from backend.config.settings import BACKEND_ROOT
from backend.contracts.modules.loop import mode_tool_specs
from backend.core.db import Database

SOURCE_LABELS = {
    "laws": "法规库", "cases": "案例库", "papers": "论文库", "web": "联网",
    "materials": "用户资料", "skills": "技能", "sandbox": "沙箱", "other": "其他",
}
SOURCE_ORDER = list(SOURCE_LABELS)
STORE_LABELS = {
    "zhouxu.sqlite3": ("业务稳账", "账户、会话、材料、模型配置、技能包、审计"),
    "runs.sqlite3": ("运行热账", "任务检查点、增量事件流、工具调用统计"),
}
_ELASTIC_WARN_CAP_MB = 256
_logger = logging.getLogger(__name__)
_DIR_CACHE: dict[str, tuple[float, tuple[int, int]]] = {}
_DIR_RUNNING: set[str] = set()
_DIR_LOCK = threading.Lock()


def _scan_tree(path: Path) -> tuple[int, int]:
    size = files = 0
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            size += entry.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError as exc:
                        _logger.debug("disk_entry_unreadable path=%s err=%s", entry.path, exc)
        except OSError as exc:
            _logger.debug("disk_dir_unreadable path=%s err=%s", current, exc)
    return size, files


def _tree_stats(path: Path, *, ttl: float = 600.0) -> tuple[int, int] | None:
    key = str(path)
    with _DIR_LOCK:
        cached = _DIR_CACHE.get(key)
        fresh = cached is not None and time.time() - cached[0] < ttl
        start = not fresh and key not in _DIR_RUNNING
        if start:
            _DIR_RUNNING.add(key)
    if start:
        def work() -> None:
            try:
                result = _scan_tree(path) if path.is_dir() else (0, 0)
                with _DIR_LOCK:
                    _DIR_CACHE[key] = (time.time(), result)
            finally:
                with _DIR_LOCK:
                    _DIR_RUNNING.discard(key)

        threading.Thread(target=work, name="admin-disk-scan", daemon=True).start()
    return cached[1] if cached else None


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 1)
    idx = (len(sorted_vals) - 1) * pct
    low, high = math.floor(idx), math.ceil(idx)
    return round(sorted_vals[low], 1) if low == high else round(sorted_vals[low] * (1.0 - (idx - low)) + sorted_vals[high] * (idx - low), 1)


def _read_text(path: str) -> str | None:
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return p.read_text(encoding="utf-8").strip()
    except OSError as exc:
        _logger.debug("cgroup_metric_unreadable path=%s err=%s", path, exc)
        return None


def _parse_int(raw: str | None) -> int | None:
    if not raw or raw == "max":
        return None
    if not raw.lstrip("-").isdigit():
        return None
    val = int(raw)
    return None if val >= (1 << 50) else val


class HttpLatencyTracker:
    def __init__(self, *, max_samples: int = 2000):
        self._samples: deque[tuple[float, float, int]] = deque(maxlen=max_samples)
        self._lock = threading.Lock()
        self._inflight = 0

    def enter(self) -> None:
        with self._lock:
            self._inflight += 1

    def leave(self) -> None:
        with self._lock:
            self._inflight = max(0, self._inflight - 1)

    def record(self, duration_ms: float, status_code: int) -> None:
        now = time.monotonic()
        with self._lock:
            self._samples.append((now, max(0.0, float(duration_ms)), int(status_code)))

    def snapshot(self, *, window_seconds: int = 300) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            inflight, recent = self._inflight, [i for i in self._samples if i[0] >= now - window_seconds]
        if not recent:
            return {"window_seconds": window_seconds, "inflight_requests": inflight, "request_count": 0, "rpm": 0.0, "p50_ms": None, "p95_ms": None, "error_count": 0, "error_rate": 0.0}
        durs = sorted(i[1] for i in recent)
        errs = sum(1 for i in recent if i[2] >= 500)
        span = max(10.0, min(float(window_seconds), now - recent[0][0] + 1.0))
        return {"window_seconds": window_seconds, "inflight_requests": inflight, "request_count": len(recent), "rpm": round(len(recent) / (span / 60.0), 1), "p50_ms": _percentile(durs, 0.50), "p95_ms": _percentile(durs, 0.95), "error_count": errs, "error_rate": round(errs / len(recent), 4)}


def elastic_storage_status(base_quota_mb: int, host_storage: dict[str, Any] | None) -> dict[str, Any]:
    status, base = (host_storage or {}).get("status", "ok"), max(0, int(base_quota_mb))
    if status == "critical":
        return {"policy": "paused_critical", "base_quota_mb": base, "effective_default_quota_mb": 0, "uploads_paused": True}
    if status == "warn":
        eff = min(base, _ELASTIC_WARN_CAP_MB) if base > 0 else _ELASTIC_WARN_CAP_MB
        return {"policy": "tightened_warn", "base_quota_mb": base, "effective_default_quota_mb": eff, "uploads_paused": False}
    return {"policy": "normal", "base_quota_mb": base, "effective_default_quota_mb": base, "uploads_paused": False}


class SystemMetricsService:
    def __init__(self, *, settings: Any, database: Database | None = None):
        self.settings, self.database = settings, database
        self._cpu_lock = threading.Lock()
        self._prev_cpu: tuple[float, int] | None = None

    def _read_cpu_percent(self, cores: float) -> float | None:
        raw = _read_text("/sys/fs/cgroup/cpu.stat")
        if raw:
            usage = next((_parse_int(l.split()[1]) for l in raw.splitlines() if l.startswith("usage_usec ")), None)
            if usage is not None:
                now = time.monotonic()
                with self._cpu_lock:
                    prev, self._prev_cpu = self._prev_cpu, (now, usage)
                if prev and now > prev[0]:
                    return round(min(100.0, max(0.0, (max(0, usage - prev[1]) / ((now - prev[0]) * 1_000_000.0 * max(0.25, cores))) * 100.0)), 1)
        if hasattr(os, "getloadavg"):
            try:
                return round(min(100.0, max(0.0, (os.getloadavg()[0] / max(0.5, cores)) * 100.0)), 1)
            except OSError:  # cleanup: unsupported platform loadavg
                return None
        return None

    def _compute(self) -> dict[str, Any]:
        cores = float(os.cpu_count() or 1)
        if (cpu_max := _read_text("/sys/fs/cgroup/cpu.max")) and len(parts := cpu_max.split()) == 2 and parts[0] != "max":
            q, p = _parse_int(parts[0]), _parse_int(parts[1])
            if q and p:
                cores = round(q / p, 2)
        load_1m = None
        if hasattr(os, "getloadavg"):
            try:
                load_1m = round(os.getloadavg()[0], 2)
            except OSError:
                load_1m = None
        host_total = host_avail = None
        if (mi := _read_text("/proc/meminfo")):
            info = {p[0][:-1]: v * 1024 for l in mi.splitlines() if len(p := l.split()) >= 2 and p[0].endswith(":") and (v := _parse_int(p[1])) is not None}
            host_total, host_avail = info.get("MemTotal"), info.get("MemAvailable")
        elif os.name == "nt":
            try:
                class _MEM(ctypes.Structure):
                    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
                st = _MEM(dwLength=ctypes.sizeof(_MEM))
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                    host_total, host_avail = int(st.ullTotalPhys), int(st.ullAvailPhys)
            except Exception:  # cleanup: fallback win32 mem probe
                pass
        cg_used = _parse_int(_read_text("/sys/fs/cgroup/memory.current")) or _parse_int(_read_text("/sys/fs/cgroup/memory/memory.usage_in_bytes"))
        cg_limit = _parse_int(_read_text("/sys/fs/cgroup/memory.max")) or _parse_int(_read_text("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
        eff_limit = min(cg_limit, host_total) if cg_limit and host_total else (cg_limit or host_total)
        rss = None
        if (ps := _read_text("/proc/self/status")):
            for line in ps.splitlines():
                if line.startswith("VmRSS:") and len(parts := line.split()) >= 2 and (kb := _parse_int(parts[1])) is not None:
                    rss = kb * 1024
                    break
        eff_used = cg_used if cg_used is not None else ((host_total - host_avail) if (host_total is not None and host_avail is not None) else rss)
        mem_pct = round((eff_used / eff_limit) * 100.0, 1) if eff_used is not None and eff_limit else None
        return {"cpu_cores": cores, "cpu_percent": self._read_cpu_percent(cores), "load_1m": load_1m, "memory_used_bytes": eff_used, "memory_limit_bytes": eff_limit, "memory_percent": mem_pct, "process_rss_bytes": rss, "host_memory_total_bytes": host_total, "host_memory_available_bytes": host_avail, "in_container": bool(cg_used is not None or Path("/.dockerenv").exists())}

    def _probe_opensearch(self) -> dict[str, Any]:
        rag = getattr(self.settings, "rag", None)
        endpoint = str(getattr(rag, "endpoint", "") or "").strip().rstrip("/")
        if not endpoint:
            return {"status": "unconfigured"}
        req = urllib.request.Request(f"{endpoint}/_nodes/stats/jvm,os", method="GET")
        pw_name = getattr(rag, "password_name", "OPENSEARCH_INITIAL_ADMIN_PASSWORD")
        pw = os.environ.get(pw_name, "").strip() or os.environ.get("OPENSEARCH_INITIAL_ADMIN_PASSWORD", "").strip()
        if not pw and getattr(rag, "credential_file", ""):
            cp = Path(rag.credential_file)
            cp = cp if cp.is_absolute() else BACKEND_ROOT / cp
            if cp.is_file():
                vals = dotenv_values(stream=StringIO(cp.read_text(encoding="utf-8-sig")), interpolate=False)
                pw = str(vals.get(pw_name) or vals.get("OPENSEARCH_INITIAL_ADMIN_PASSWORD") or "").strip()
        if pw:
            token = base64.b64encode(f"{getattr(rag, 'username', 'admin') or 'admin'}:{pw}".encode("utf-8")).decode("ascii")
            req.add_header("Authorization", f"Basic {token}")
        ctx = ssl.create_default_context()
        if getattr(rag, "local_dev_certificate", False) or os.environ.get("ZHOUXU_OPENSEARCH_INSECURE", "").strip() == "1":
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=1.5, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            lat = round((time.monotonic() - started) * 1000.0, 1)
            nodes = list((data.get("nodes") or {}).values())
            if not nodes:
                return {"status": "degraded", "latency_ms": lat}
            jvm = (nodes[0].get("jvm") or {}).get("mem") or {}
            return {"status": "ready", "latency_ms": lat, "heap_used_bytes": jvm.get("heap_used_in_bytes"), "heap_max_bytes": jvm.get("heap_max_in_bytes"), "heap_used_percent": jvm.get("heap_used_percent"), "cpu_percent": ((nodes[0].get("os") or {}).get("cpu") or {}).get("percent")}
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            return {"status": "unavailable", "reason": type(exc).__name__}

    def _query_model_metrics(self) -> dict[str, Any]:
        if self.database is None:
            return {"window_minutes": 15, "recent_calls": 0, "recent_errors": 0, "recent_p50_ms": None, "recent_p95_ms": None, "calls_24h": 0, "errors_24h": 0, "p50_24h_ms": None, "p95_24h_ms": None}
        now = datetime.now(timezone.utc)
        c24, c15 = now - timedelta(hours=24), now - timedelta(minutes=15)
        with self.database.session() as session:
            rows = session.execute(select(ConversationRunModel.status, ConversationRunModel.created_at, ConversationRunModel.completed_at, ConversationRunModel.last_event_at).where(ConversationRunModel.created_at >= c24, ConversationRunModel.status.in_(("succeeded", "failed"))).order_by(ConversationRunModel.created_at.desc()).limit(2000)).all()
        l24, l15, e24, r_calls, r_errs = [], [], 0, 0, 0
        for status, created_at, completed_at, last_event_at in rows:
            is_err = status != "succeeded"
            if is_err:
                e24 += 1
            fin = completed_at or last_event_at
            lat = None
            if created_at and fin:
                cu = created_at.replace(tzinfo=timezone.utc) if created_at.tzinfo is None else created_at
                fu = fin.replace(tzinfo=timezone.utc) if fin.tzinfo is None else fin
                lat = max(0.0, (fu - cu).total_seconds() * 1000.0)
                l24.append(lat)
            ts = created_at.replace(tzinfo=timezone.utc) if created_at and created_at.tzinfo is None else created_at
            if ts and ts >= c15:
                r_calls += 1
                if is_err:
                    r_errs += 1
                if lat is not None:
                    l15.append(lat)
        l24.sort()
        l15.sort()
        return {"window_minutes": 15, "recent_calls": r_calls, "recent_errors": r_errs, "recent_p50_ms": _percentile(l15, 0.50), "recent_p95_ms": _percentile(l15, 0.95), "calls_24h": len(rows), "errors_24h": e24, "p50_24h_ms": _percentile(l24, 0.50), "p95_24h_ms": _percentile(l24, 0.95)}

    def collect(self, *, scheduler_stats: dict | None = None, active_sse_streams: int = 0, http_metrics: dict | None = None, host_storage: dict | None = None, elastic_storage: dict | None = None) -> dict[str, Any]:
        compute, os_stat, m_calls = self._compute(), self._probe_opensearch(), self._query_model_metrics()
        conc = {**(scheduler_stats or {"active_runs": 0, "waiting_for_slot": 0, "session_queued": 0, "queued_runs": 0, "active_sessions": 0, "max_concurrent_runs": 8}), "active_sse_streams": max(0, int(active_sse_streams))}
        http = http_metrics or {"window_seconds": 300, "inflight_requests": 0, "request_count": 0, "rpm": 0.0, "p50_ms": None, "p95_ms": None, "error_count": 0, "error_rate": 0.0}
        stor = {**(host_storage or {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0, "status": "ok"}), **(elastic_storage or {})}
        limit_b, cpu_c = compute.get("memory_limit_bytes") or (4 * 1024**3), float(compute.get("cpu_cores") or 2.0)
        headroom = max(0.5, (limit_b / (1024**3)) - 2.0)
        cap_mem, cap_cpu, max_runs = max(2, int(headroom / 0.25)), max(2, int(cpu_c * 4)), int(conc.get("max_concurrent_runs") or 8)
        rec_runs = min(max_runs or cap_mem, cap_mem, cap_cpu)
        level = "overloaded" if ((compute.get("memory_percent") or 0) >= 90 or (compute.get("cpu_percent") or 0) >= 90 or (max_runs > 0 and conc.get("queued_runs", 0) >= max_runs) or http.get("error_rate", 0) >= 0.05 or stor.get("status") == "critical") else ("busy" if ((compute.get("memory_percent") or 0) >= 75 or (compute.get("cpu_percent") or 0) >= 75 or conc.get("queued_runs", 0) > 0 or stor.get("status") == "warn") else "normal")
        cap = {"load_level": level, "recommended_concurrent_runs": rec_runs, "recommended_online_users": max(rec_runs * 3, min(80, int(headroom * 10))), "reasons": []}
        return {"collected_at": datetime.now(timezone.utc), "compute": compute, "opensearch": os_stat, "concurrency": conc, "http": http, "model_calls": m_calls, "storage": stor, "capacity": cap}


def build_tools_catalog(harness, run_store: SQLiteRunStore | None, source_health: dict[str, dict], days: int = 7) -> dict:
    specs = list(getattr(harness, "tools", []))
    for extra in (getattr(harness, "material_tool", None), getattr(harness, "material_search_tool", None)):
        if extra is not None:
            specs.append(extra.spec)
    act_mod = getattr(harness, "modules", {}).get("action") if hasattr(harness, "modules") else None
    chat = {t.name for t in mode_tool_specs(specs, "chat", action_module=act_mod)}
    work = {t.name for t in mode_tool_specs(specs, "work", action_module=act_mod)}
    for extra in (getattr(harness, "material_tool", None), getattr(harness, "material_search_tool", None)):
        if extra is not None:
            chat.add(extra.spec.name)
            work.add(extra.spec.name)
    usage = run_store.tool_summary(days=days) if run_store else {}
    rows = []
    for spec in specs:
        src = source_of(spec.name)
        health = source_health.get(src) or {"status": "ready", "reason": "无外部依赖"}
        st = usage.get(spec.name)
        props = (spec.parameters or {}).get("properties", {}) if isinstance(spec.parameters, dict) else {}
        req = set((spec.parameters or {}).get("required", [])) if isinstance(spec.parameters, dict) else set()
        rows.append({
            "name": spec.name, "summary": " ".join((spec.description or "").split())[:120], "kind": spec.kind,
            "read_only": bool(spec.read_only) or spec.kind == "skill_activation",
            "chat": spec.name in chat, "work": spec.name in work, "source": src,
            "source_label": SOURCE_LABELS.get(src, src), "status": health.get("status", "ready"), "status_reason": health.get("reason"),
            "parameters": [{"name": k, "required": k in req} for k in props],
            "calls": int(st["calls"]) if st else 0, "errors": int(st["errors"] or 0) if st else 0,
            "empty": int(st["empty"] or 0) if st else 0, "avg_ms": st["avg_ms"] if st else None,
            "last_call_at": st["last_ts"] if st else None, "last_error_code": st["last_error_code"] if st else None,
        })
    rows.sort(key=lambda r: (SOURCE_ORDER.index(r["source"]) if r["source"] in SOURCE_ORDER else 99, r["name"]))
    return {"window_days": days, "recording": run_store is not None, "summary": {"total": len(rows), "chat": sum(1 for r in rows if r["chat"]), "work": sum(1 for r in rows if r["work"]), "calls": sum(r["calls"] for r in rows), "errors": sum(r["errors"] for r in rows)}, "tools": rows}


def build_data_catalog(resource_health: dict, run_store: SQLiteRunStore | None, db_path: Path | None, run_store_path: Path | None, *, data_root: Path | None = None) -> dict:
    usage = run_store.source_summary(hours=24) if run_store else {}
    corpus = [
        {
            "key": k, "label": SOURCE_LABELS[k],
            "status": (resource_health.get("sources") or {}).get(k, {}).get("status", "unavailable"),
            "count": (resource_health.get("sources") or {}).get(k, {}).get("count"),
            "reason": (resource_health.get("sources") or {}).get(k, {}).get("reason"),
            "searches_24h": int(usage[k]["calls"]) if k in usage else 0,
            "empty_24h": int(usage[k]["empty"] or 0) if k in usage else 0,
            "errors_24h": int(usage[k]["errors"] or 0) if k in usage else 0,
            "avg_ms_24h": usage[k]["avg_ms"] if k in usage else None,
        }
        for k in ("laws", "cases", "papers")
    ]
    stores = []
    for path in (db_path, run_store_path):
        if path is None or not path.is_file():
            continue
        label, purpose = STORE_LABELS.get(path.name, (path.name, ""))
        wal = path.with_name(path.name + "-wal")
        tables = []
        try:
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
                for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
                    tables.append({"name": name, "rows": db.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]})
        except sqlite3.Error as exc:
            _logger.warning("sqlite_table_count_failed path=%s err=%s", path, exc)
            tables = []
        stat = path.stat()
        wal_bytes = wal.stat().st_size if wal.is_file() else 0
        stores.append({
            "file": path.name,
            "label": label,
            "purpose": purpose,
            "size_bytes": stat.st_size + wal_bytes,
            "wal_bytes": wal_bytes,
            "modified_at": stat.st_mtime,
            "tables": tables,
        })
    root = data_root or (BACKEND_ROOT.parent / "data")
    disk_targets = (
        ("用户上传资料", root / "files" / "originals"),
        ("资料解析结果", root / "files" / "derived"),
        ("任务生成文件", root / "files" / "generated"),
        ("论文与研究资料", root / "research"),
        ("案例原始数据", root / "cases"),
    )
    disk = [
        {
            "label": label,
            "size_bytes": stats[0] if stats else None,
            "files": stats[1] if stats else None,
        }
        for label, target in disk_targets
        for stats in (_tree_stats(target),)
    ]
    return {"recording": run_store is not None, "corpus": corpus, "stores": stores, "disk": disk}
