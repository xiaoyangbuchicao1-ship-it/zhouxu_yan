from __future__ import annotations

import hashlib
import mimetypes
from dataclasses import dataclass
from pathlib import Path

from backend.contracts.modules.materials import MaterialInput


@dataclass
class ZipByteBudget:
    """Track actual decompressed bytes while reading ZIP members."""

    total_limit: int
    member_limit: int
    total_bytes: int = 0


def read_zip_member_limited(archive, member, budget: ZipByteBudget, *, chunk_size: int = 64 * 1024) -> bytes:
    """Read one ZIP member in chunks and enforce limits on bytes actually produced."""

    declared_size = getattr(member, "file_size", 0)
    if declared_size > budget.member_limit:
        raise ValueError("zip_member_too_large")
    chunks: list[bytes] = []
    member_bytes = 0
    with archive.open(member) as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            member_bytes += len(chunk)
            budget.total_bytes += len(chunk)
            if member_bytes > budget.member_limit:
                raise ValueError("zip_member_too_large")
            if budget.total_bytes > budget.total_limit:
                raise ValueError("zip_total_too_large")
            chunks.append(chunk)
    return b"".join(chunks)


def validate_zip_archive(path: Path, *, total_limit: int, member_limit: int) -> None:
    """Consume all ZIP members through the bounded reader before a library parses them."""

    from zipfile import ZipFile

    budget = ZipByteBudget(total_limit=total_limit, member_limit=member_limit)
    with ZipFile(path) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            read_zip_member_limited(archive, member, budget)


def infer_media_type(material: MaterialInput) -> str:
    if material.media_type:
        return material.media_type.lower().split(";", 1)[0]
    uri = material.uri.lower().split("?", 1)[0]
    if uri.startswith(("http://", "https://")):
        return "text/html"
    guessed, _ = mimetypes.guess_type(uri)
    return guessed or "application/octet-stream"


def material_name(material: MaterialInput) -> str:
    if material.name:
        return material.name
    return Path(material.uri.split("?", 1)[0]).name or material.uri


def material_id(material: MaterialInput) -> str:
    if material.material_id:
        return material.material_id
    digest = hashlib.sha256(material.uri.encode("utf-8")).hexdigest()[:16]
    return f"material-{digest}"


def unit_id(material_key: str, kind: str, value: str) -> str:
    digest = hashlib.sha256(f"{material_key}:{kind}:{value}".encode()).hexdigest()[:16]
    return f"{material_key}:{kind}:{digest}"


def local_path(material: MaterialInput) -> Path:
    uri = material.uri
    if uri.startswith("file://"):
        uri = uri[7:]
    return Path(uri)
