"""工具调用指纹去噪与连续重复死循环熔断器（C6）。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from backend.contracts.modules.loop import ActionRequest, ActionResult

_VOLATILE_RESULT_KEYS = frozenset({"duration_ms", "elapsed_ms", "ts", "retrieved_at"})
_VOLATILE_ARG_KEYS = frozenset({"duration_ms", "timeout_seconds"})


def tool_fingerprint(
    tool_name: str,
    arguments: dict[str, Any] | None,
    result: ActionResult | None = None,
) -> str:
    """剔除耗时等动态噪声，用于准确检测相同动作空转死循环。"""
    clean_args = {
        k: v
        for k, v in (arguments or {}).items()
        if k not in _VOLATILE_ARG_KEYS
    }
    res_part: Any = None
    if result is not None:
        raw_res = result.result
        if isinstance(raw_res, dict):
            raw_res = {k: v for k, v in raw_res.items() if k not in _VOLATILE_RESULT_KEYS}
        res_part = [
            result.outcome,
            raw_res,
            result.error.model_dump() if result.error else None,
        ]
    payload = json.dumps([tool_name, clean_args, res_part], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class LoopGuard:
    def __init__(self, *, consecutive_limit: int = 3):
        self.consecutive_limit = max(2, int(consecutive_limit))
        self.fingerprints: dict[str, int] = {}
        self.request_counts: dict[str, int] = {}
        self.previous_results: dict[str, ActionResult] = {}
        self._last_req_key: str | None = None
        self._last_fp: str | None = None
        self._consecutive_count = 0

    @staticmethod
    def request_key(action: ActionRequest) -> str:
        clean_args = {
            k: v for k, v in (action.arguments or {}).items() if k not in _VOLATILE_ARG_KEYS
        }
        return json.dumps([action.tool_name, clean_args], sort_keys=True, ensure_ascii=False)

    def note(self, action: ActionRequest, result: ActionResult) -> tuple[int, int]:
        req_key = self.request_key(action)
        fp = tool_fingerprint(action.tool_name, action.arguments, result)
        self.fingerprints[fp] = self.fingerprints.get(fp, 0) + 1
        self.request_counts[req_key] = self.request_counts.get(req_key, 0) + 1
        self.previous_results[req_key] = result
        if self._last_req_key == req_key and self._last_fp == fp:
            self._consecutive_count += 1
        else:
            self._last_req_key = req_key
            self._last_fp = fp
            self._consecutive_count = 1
        return self.fingerprints[fp], self._consecutive_count

    def is_looping(self) -> bool:
        return self._consecutive_count >= self.consecutive_limit

    def invalidate_workspace_tools(self, tool_names: set[str] | frozenset[str] | list[str] | tuple[str, ...]) -> None:
        """文件变更后清空调用方指定的只读检视与下游构建工具重复计数。"""
        targets = set(tool_names)
        if not targets:
            return
        stale = [k for k in self.request_counts if json.loads(k)[0] in targets]
        for key in stale:
            self.request_counts.pop(key, None)
            self.previous_results.pop(key, None)
        if self._last_req_key in stale:
            self._last_req_key = self._last_fp = None
            self._consecutive_count = 0

    def is_repeated_request(self, action: ActionRequest, *, reuse_identical: bool, limit: int) -> bool:
        if self.is_looping():
            return True
        req_key = self.request_key(action)
        count = self.request_counts.get(req_key, 0)
        if reuse_identical and req_key in self.previous_results and count >= 1:
            return True
        return count >= max(2, int(limit))
