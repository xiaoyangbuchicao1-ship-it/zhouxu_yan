"""遥测摘要统一脱敏与裁剪：绝不持久化或暴露密钥、请求头、宿主机路径。"""

from __future__ import annotations

import json
import re
from typing import Any

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{6,}")
_SK_RE = re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_\-]{6,}")
_HEADER_KEY_RE = re.compile(r"(?i)(x-api-key|x-goog-api-key|api[_-]?key|authorization|token|secret)\s*([:=])\s*['\"]?[^\s,;\"']{4,}['\"]?")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:[\\/]+(?:[^\\/:*?\"<>|\r\n\s'\"]+[\\/]+)*[^\\/:*?\"<>|\r\n\s'\"]*")
_HOST_UNIX_PATH_RE = re.compile(r"/(?:var/lib/zhouxu|app/data|app/opensearch|Users|home|tmp|root)/[^\s,;\"')\]>]+")
_WORKSPACE_REL_RE = re.compile(r"\b(?:work|inputs|papers)/[A-Za-z0-9_.\-/]+")
_SENSITIVE_FIELDS = {"api_key", "key", "token", "secret", "password", "authorization", "cookie"}


def sanitize_telemetry_text(value: str | None, *, max_chars: int = 240) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split()).strip()
    if not text:
        return None
    text = _BEARER_RE.sub("Bearer [REDACTED]", text)
    text = _SK_RE.sub("[REDACTED_KEY]", text)
    text = _HEADER_KEY_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
    text = _WIN_PATH_RE.sub("[PATH]", text)
    text = _HOST_UNIX_PATH_RE.sub("[PATH]", text)
    text = _WORKSPACE_REL_RE.sub("[WORKSPACE_FILE]", text)
    if len(text) > max_chars:
        return text[: max(0, max_chars - 1)] + "…"
    return text


def summarize_tool_arguments(arguments: Any, *, max_chars: int = 240) -> str | None:
    if arguments is None:
        return None
    if not isinstance(arguments, dict):
        return sanitize_telemetry_text(str(arguments), max_chars=max_chars)
    cleaned: dict[str, Any] = {}
    for k, v in arguments.items():
        if str(k).lower() in _SENSITIVE_FIELDS:
            cleaned[str(k)] = "[REDACTED]"
        elif isinstance(v, str):
            cleaned[str(k)] = sanitize_telemetry_text(v, max_chars=96) or ""
        elif isinstance(v, (int, float, bool)) or v is None:
            cleaned[str(k)] = v
        else:
            cleaned[str(k)] = sanitize_telemetry_text(json.dumps(v, ensure_ascii=False), max_chars=80)
    raw = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    return sanitize_telemetry_text(raw, max_chars=max_chars)


def summarize_tool_result(tool_name: str, outcome: str, result: Any, *, max_chars: int = 240) -> tuple[str | None, int | None]:
    if not isinstance(result, dict):
        return sanitize_telemetry_text(str(result) if result is not None else None, max_chars=max_chars), None
    hit_count: int | None = None
    for key in ("items", "results", "hits", "cases", "laws", "passages", "artifacts"):
        val = result.get(key)
        if isinstance(val, list):
            hit_count = len(val)
            break
    if hit_count is None and isinstance(result.get("total"), int):
        hit_count = result["total"]
    parts: list[str] = []
    if result.get("status"):
        parts.append(f"status={result['status']}")
    if hit_count is not None:
        parts.append(f"hits={hit_count}")
    if result.get("skill_id"):
        parts.append(f"skill={result['skill_id']}")
    if isinstance(result.get("bytes"), int):
        parts.append(f"bytes={result['bytes']}")
    if result.get("message"):
        parts.append(str(result["message"]))
    elif result.get("text"):
        parts.append(str(result["text"])[:120])
    elif not parts:
        parts.append(f"{tool_name}:{outcome}")
    return sanitize_telemetry_text(" | ".join(parts), max_chars=max_chars), hit_count
