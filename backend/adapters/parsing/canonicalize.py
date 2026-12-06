"""Format canonicalization before parser dispatch (no legacy patches inside parsers)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from backend.adapters.parsing.adapters.common import local_path
from backend.contracts.modules.materials import MaterialInput

_LIBREOFFICE_TARGETS = {
    ".doc": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".xls": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
}


def decode_text_bytes(raw: bytes) -> tuple[str, bool]:
    """Decode text cleanly across UTF-8 BOM and Chinese GB18030 before lossy fallback."""
    try:
        return raw.decode("utf-8-sig"), False
    except UnicodeDecodeError:
        try:
            return raw.decode("gb18030"), False
        except UnicodeDecodeError:
            return raw.decode("utf-8-sig", errors="replace"), True


def _convert_with_libreoffice(
    path: Path,
    out_dir: Path,
    *,
    timeout_seconds: float = 60.0,
) -> tuple[Path, str]:
    suffix = path.suffix.lower()
    target_ext, target_mime = _LIBREOFFICE_TARGETS[suffix]
    profile_dir = out_dir / "lo-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = str(out_dir)
    subprocess.run(
        [
            "soffice",
            "--headless",
            "--nologo",
            "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile_dir.as_uri()}",
            "--convert-to",
            target_ext,
            "--outdir",
            str(out_dir),
            str(path),
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout_seconds,
        check=True,
    )
    converted = out_dir / f"{path.stem}.{target_ext}"
    if not converted.is_file():
        raise FileNotFoundError(f"libreoffice_missing_output:{converted}")
    return converted, target_mime


def canonicalize_for_parse(
    material: MaterialInput,
    temp_dir: Path,
    *,
    max_file_bytes: int,
    timeout_seconds: float = 60.0,
) -> tuple[MaterialInput, dict[str, str]]:
    """Normalize legacy Office containers into OpenXML when applicable."""
    if material.uri.lower().startswith(("http://", "https://")):
        return material, {}
    source = local_path(material)
    suffix = source.suffix.lower()
    if suffix not in _LIBREOFFICE_TARGETS:
        return material, {}
    if source.stat().st_size > max_file_bytes:
        return material, {}
    converted, target_mime = _convert_with_libreoffice(source, temp_dir, timeout_seconds=timeout_seconds)
    canonical = material.model_copy(
        update={
            "uri": str(converted),
            "media_type": target_mime,
            "name": material.name or source.name,
        }
    )
    return canonical, {"canonicalized_from": suffix.lstrip(".")}
