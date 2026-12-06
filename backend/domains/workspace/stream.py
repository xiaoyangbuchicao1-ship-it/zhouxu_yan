"""工作台公开文本脱敏、内存事件广播站（EventHub）与 NDJSON 续接流。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from time import monotonic
from typing import AsyncIterator

from backend.adapters.storage.run_store import SQLiteRunStore
from backend.contracts.events.streaming import StreamEvent
from backend.domains.agent.recovery import CHECKPOINT_CODES

logger = logging.getLogger(__name__)

_INTERNAL_PATH_RE = re.compile(
    r"(?:/workspace/)?(?:inputs|work|papers)/[A-Za-z0-9._/\-\u4e00-\u9fff]+",
    re.IGNORECASE,
)


_DEAD_LINK_RE = re.compile(r"\[([^\]]*)\]\((?:sandbox|file):[^)]*\)", re.IGNORECASE)


def sanitize_public_text(text: str | None) -> str:
    """移除模型正文里误泄出的工作区内部沙箱路径（C7）。"""
    if not text:
        return ""
    # Paths are scrubbed below, so sandbox:/file: links can never point anywhere: keep the label only.
    cleaned = _DEAD_LINK_RE.sub(lambda match: match.group(1), text)
    cleaned = _INTERNAL_PATH_RE.sub("工作区文件", cleaned)
    return re.sub(r"`工作区文件`", "工作区文件", cleaned)


def public_error_message(error) -> str:
    code = getattr(error, "code", None)
    if code in CHECKPOINT_CODES:
        return "已保留当前进度，可以继续处理。"
    return "这次处理没有完成。"


class EventHub:
    """向订阅当前会话的浏览器广播带增量 sequence 的公开事件并写入 runs.sqlite3。"""

    def __init__(self, store: SQLiteRunStore | None = None):
        self.store = store
        self._sequences: dict[str, int] = {}
        self._subscribers: dict[str, set[asyncio.Queue]] = {}
        self._run_conversations: dict[str, str] = {}
        self._events: dict[str, list[StreamEvent]] = {}

    def bind_run_conversation(self, run_id: str, conversation_id: str) -> None:
        self._run_conversations[run_id] = conversation_id

    def discard_runs(self, run_ids: list[str]) -> None:
        for rid in run_ids:
            self._sequences.pop(rid, None)
            self._run_conversations.pop(rid, None)
            self._events.pop(rid, None)

    def emit(self, event) -> None:
        return

    def emit_stream(self, event: StreamEvent) -> None:
        next_seq = self._sequences.get(event.run_id, 0) + 1
        if self.store is not None:
            _, persisted_seq = self.store.visible(event.run_id)
            if persisted_seq >= next_seq:
                next_seq = persisted_seq + 1
        self._sequences[event.run_id] = next_seq
        payload = event
        if event.type in {"delta", "answer", "done"} and isinstance(event.text, str):
            payload = event.model_copy(
                update={"sequence": next_seq, "text": sanitize_public_text(event.text)}
            )
        else:
            payload = event.model_copy(update={"sequence": next_seq})

        self._events.setdefault(event.run_id, []).append(payload)
        self._events[event.run_id] = self._events[event.run_id][-512:]

        if self.store is not None:
            self.store.append_event(payload)

        conv_id = self._run_conversations.get(event.run_id)
        if conv_id and conv_id in self._subscribers:
            for queue in list(self._subscribers[conv_id]):
                if not queue.full():
                    queue.put_nowait(payload)

    def visible(self, run_id: str) -> tuple[str, int]:
        if self.store is not None:
            return self.store.visible(run_id)
        return ("", 0)

    def stream_events_since(self, *, run_id: str, after_sequence: int = 0) -> list[StreamEvent]:
        if self.store is not None:
            return self.store.events_since(run_id, after_sequence)
        return [event for event in self._events.get(run_id, ()) if event.sequence > after_sequence]

    def subscribe(self, conversation_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=512)
        self._subscribers.setdefault(conversation_id, set()).add(q)
        return q

    def unsubscribe(self, conversation_id: str, q: asyncio.Queue) -> None:
        subs = self._subscribers.get(conversation_id)
        if subs:
            subs.discard(q)
            if not subs:
                self._subscribers.pop(conversation_id, None)


def _json_line(payload: dict) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


async def ndjson_event_stream(
    *,
    request,
    run_id: str,
    after_sequence: int,
    timeout_seconds: float,
    heartbeat_seconds: float,
    conversation_id: str | None = None,
    hub: EventHub,
    get_run,
    sync_run,
    to_run_view,
    is_authorized,
) -> AsyncIterator[bytes]:
    """按 sequence 顺序补发增量事件 + 生命周期快照，支持断流重连与心跳保活。"""
    request.app.state.active_sse_streams = getattr(request.app.state, "active_sse_streams", 0) + 1
    try:
        started = monotonic()
        last_emit = started
        cursor = after_sequence
        last_state_key = None
        queue = None
        subscribed_conversation = None
        while monotonic() - started < timeout_seconds:
            if await request.is_disconnected() or not is_authorized():
                return
            run = await get_run()
            if run is None:
                return
            if queue is None and hasattr(hub, "subscribe"):
                subscribed_conversation = conversation_id or getattr(run, "conversation_id", None) or getattr(run, "session_id", None)
                if subscribed_conversation:
                    queue = hub.subscribe(subscribed_conversation)
                    if hasattr(hub, "bind_run_conversation"):
                        hub.bind_run_conversation(run_id, subscribed_conversation)
            sync_run(run)
            emitted = False
            for event in hub.stream_events_since(run_id=run_id, after_sequence=cursor):
                run.last_sequence = event.sequence
                run.first_event_at = run.first_event_at or event.emitted_at
                if event.type == "delta":
                    run.first_delta_at = run.first_delta_at or event.emitted_at
                payload = {
                    "run_id": event.run_id,
                    "sequence": event.sequence,
                    "type": event.type,
                    "text": event.text,
                    "stage": event.stage,
                    "label": event.label,
                    "round": event.round,
                    "detail": event.detail,
                    "emitted_at": event.emitted_at.isoformat(),
                    "error": {"message": public_error_message(event.error)} if event.error else None,
                    "run": to_run_view(event.run) if event.run else None,
                }
                if not is_authorized():
                    return
                yield _json_line(payload)
                last_emit = monotonic()
                cursor = event.sequence
                emitted = True
            if emitted:
                # Persist the authoritative sequence immediately so a fresh
                # scheduler snapshot cannot lag behind the SSE cursor.
                sync_run(run)

            state_key = (
                run.status,
                run.revision,
                tuple(item.get("source_id") for item in (run.execution_state or {}).get("source_refs", []) if isinstance(item, dict)),
            )
            if state_key != last_state_key:
                last_state_key = state_key
                if not is_authorized():
                    return
                yield _json_line(
                    {"type": "lifecycle", "run_id": run.run_id, "sequence": cursor, "run": to_run_view(run)}
                )
                last_emit = monotonic()
                sync_run(run)

            if hub.stream_events_since(run_id=run_id, after_sequence=cursor):
                continue
            if run.status in {"succeeded", "failed", "cancelled", "paused", "waiting_user"}:
                return
            if heartbeat_seconds > 0 and monotonic() - last_emit >= heartbeat_seconds:
                if not is_authorized():
                    return
                yield b"\n"
                last_emit = monotonic()
            if queue is None:
                await asyncio.sleep(min(5.0, max(1.0, heartbeat_seconds or 5.0)))
                continue
            wait_seconds = min(5.0, max(1.0, heartbeat_seconds or 5.0))
            try:
                pending = await asyncio.wait_for(queue.get(), timeout=wait_seconds)
                if getattr(pending, "run_id", run_id) != run_id:
                    continue
            except asyncio.TimeoutError:
                logger.debug("event_hub_wait_timeout run_id=%s", run_id)
                continue
    finally:
        if queue is not None and subscribed_conversation:
            hub.unsubscribe(subscribed_conversation, queue)
        request.app.state.active_sse_streams = max(0, getattr(request.app.state, "active_sse_streams", 1) - 1)
