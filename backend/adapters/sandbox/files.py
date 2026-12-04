"""沙箱文件、只读输入挂载与交付产物收集辅助模块。"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from backend.config.settings import Settings
from backend.contracts.schemas.core import PortError


class CommandRuntime(Protocol):
    def exec(
        self,
        args: list[str],
        *,
        timeout: float | None = None,
        check: bool = True,
        input: bytes | None = None,
    ) -> subprocess.CompletedProcess: ...

    def python(
        self,
        code: str,
        args: list[str] | None = None,
        *,
        timeout: float | None = None,
        check: bool = True,
        input: bytes | None = None,
    ) -> subprocess.CompletedProcess: ...

    def bash(
        self, command: str, *, timeout: float | None = None, check: bool = True
    ) -> subprocess.CompletedProcess: ...

    def close(self) -> None: ...


_SAFE_PART = re.compile(r"[^A-Za-z0-9._-]+")
_VERSION = re.compile(r"(?:[-_. ]v|版本)[ _-]?(\d+)", re.IGNORECASE)
_DELIVERABLE_EXTENSIONS = {
    ".docx", ".docm", ".pdf", ".xlsx", ".xlsm", ".pptx", ".pptm",
    ".csv", ".txt", ".md", ".json", ".png", ".jpg", ".jpeg",
}


def _safe_part(value: str) -> str:
    result = _SAFE_PART.sub("_", value).strip("._")
    return result[:96] or "workspace"


def _decode(value: bytes) -> str:
    return value.decode("utf-8", errors="replace")


def _port_error(settings: Settings, code: str, *, retryable: bool = False) -> PortError:
    return PortError(settings.error(code, retryable=retryable))


@dataclass
class _RunWorkspace:
    run_id: str
    root: Path
    runtime: CommandRuntime
    before: dict[str, str] = field(default_factory=dict)


def _is_ignored_path(relative: Path) -> bool:
    if not relative.parts:
        return True
    if any(part.startswith(".") for part in relative.parts):
        return True
    return relative.parts[0] in {"work", "inputs"}


def snapshot_deliverables(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    result: dict[str, str] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if (
            path.is_symlink()
            or not path.is_file()
            or _is_ignored_path(relative)
            or path.suffix.lower() not in _DELIVERABLE_EXTENSIONS
        ):
            continue
        result[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def stage_run_inputs(root: Path, inputs: list[dict]) -> list[dict]:
    """将绑定材料原件和解析 Markdown 只读挂载到 <workspace>/inputs/。"""
    inputs_dir = root / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    manifest: list[dict] = []
    for idx, item in enumerate(inputs, start=1):
        filename = str(item.get("filename") or f"material_{idx}").strip()
        suffix = Path(filename).suffix
        stem = _safe_part(Path(filename).stem)[:48]
        safe_name = f"{idx:02d}_{stem}{suffix}"
        raw_target = inputs_dir / safe_name
        raw_bytes = item.get("raw_bytes")
        if isinstance(raw_bytes, (bytes, bytearray)) and raw_bytes:
            if raw_target.exists():
                raw_target.chmod(0o644)
            raw_target.write_bytes(bytes(raw_bytes))
            raw_target.chmod(0o444)

        md_rel: str | None = None
        md_text = item.get("markdown_text")
        if isinstance(md_text, str) and md_text.strip():
            md_target = inputs_dir / f"{idx:02d}_{stem}.md"
            if md_target.exists():
                md_target.chmod(0o644)
            md_target.write_text(md_text, encoding="utf-8")
            md_target.chmod(0o444)
            md_rel = f"inputs/{md_target.name}"

        manifest.append(
            {
                "material_id": item.get("material_id"),
                "filename": filename,
                "raw_path": f"inputs/{safe_name}" if raw_target.is_file() else None,
                "markdown_path": md_rel,
                "chars": len(md_text or ""),
            }
        )
    return manifest


def resolve_relative_path(arguments: dict, *, forbid_inputs_write: bool = False) -> str:
    value = arguments.get("path")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("path")
    value = value.replace("\\", "/").strip()
    path = Path(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("path")
    normalized = "/".join(path.parts)
    if forbid_inputs_write and (normalized == "inputs" or normalized.startswith("inputs/")):
        raise ValueError("inputs_readonly")
    return normalized


def build_artifact_metadata(
    root: Path,
    baseline: dict[str, str],
    owned_paths: tuple[str, ...] = (),
) -> list[dict]:
    current = snapshot_deliverables(root)
    changed = [
        path
        for path, digest in current.items()
        if baseline.get(path) != digest or path in owned_paths
    ]
    artifacts: list[dict] = []
    for relative in sorted(changed):
        path = root / relative
        digest = current[relative]
        suffix = path.suffix.lower()
        version_match = _VERSION.search(path.stem)
        version = int(version_match.group(1)) if version_match else 1
        kind = (
            "document"
            if suffix in {".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm"}
            else "file"
        )
        artifacts.append(
            {
                "artifact_id": hashlib.sha256(f"{relative}:{digest}".encode()).hexdigest()[:24],
                "name": path.name,
                "relative_path": relative,
                "media_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                "size_bytes": path.stat().st_size,
                "sha256": digest,
                "version": version,
                "kind": kind,
            }
        )
    for item in artifacts:
        rel_parts = Path(item["relative_path"]).parts
        if item["media_type"] == "application/pdf":
            document = next(
                (
                    candidate
                    for candidate in artifacts
                    if candidate is not item
                    and candidate["kind"] == "document"
                    and Path(candidate["relative_path"]).with_suffix("").as_posix()
                    == Path(item["relative_path"]).with_suffix("").as_posix()
                ),
                None,
            )
            if document and document["kind"] == "document":
                if not rel_parts or rel_parts[0] != "papers":
                    item["kind"] = "preview"
                item["preview_of_artifact_id"] = document["artifact_id"]
                document["preview_artifact_id"] = item["artifact_id"]
    return artifacts
