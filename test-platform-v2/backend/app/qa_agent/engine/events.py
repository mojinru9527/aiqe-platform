"""Thread-safe SSE Event Broker with automatic redaction & Last-Event-ID replay.

100% project-agnostic: powers real-time visual streaming for all unified QA Agent runs.
"""

from __future__ import annotations

from contextlib import suppress

import asyncio
import json
import queue
from collections.abc import AsyncIterator, Callable, Iterable
from datetime import UTC, datetime
from threading import Lock
from typing import Any, Literal
from weakref import WeakValueDictionary

from pydantic import BaseModel, Field

from app.aiqe.services.evidence_redactor import redact

AgentEventType = Literal[
    "run_started",
    "plan_ready",
    "clarification_required",
    "confirm_required",
    "step_started",
    "thought",
    "frame_updated",
    "network_captured",
    "console_event",
    "sandbox_output",
    "vlm_verdict",
    "step_finished",
    "case_updated",
    "defect_created",
    "run_paused",
    "run_resumed",
    "run_completed",
    "run_failed",
    "run_cancelled",
]

TERMINAL_EVENT_TYPES: frozenset[str] = frozenset(
    {"run_completed", "run_failed", "run_cancelled"}
)

MAX_EVENTS_PER_RUN = 500
MAX_TRACKED_RUNS = 128

_EXTRA_SENSITIVE_FIELDS = (
    "accessToken",
    "refreshToken",
    "password",
    "token",
    "cookie",
    "Authorization",
    "userSig",
    "api_key",
    "apiKey",
    "secret",
)


class AgentEvent(BaseModel):
    """Canonical redacted SSE event emitted by the unified AgentRuntime."""

    seq: int = Field(ge=1)
    run_id: str = Field(min_length=1, max_length=80)
    event_type: AgentEventType
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    step_index: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class RunEventBroker:
    """In-memory pub/sub broker supporting Last-Event-ID replay and SSE fan-out."""

    def __init__(
        self,
        *,
        max_events_per_run: int = MAX_EVENTS_PER_RUN,
        max_tracked_runs: int = MAX_TRACKED_RUNS,
    ) -> None:
        self._lock = Lock()
        self._writers: WeakValueDictionary[str, Lock] = WeakValueDictionary()
        self._max_events_per_run = max(50, int(max_events_per_run))
        self._max_tracked_runs = max(16, int(max_tracked_runs))
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._next_seq: dict[str, int] = {}
        self._subscribers: dict[str, list[queue.Queue[dict[str, Any]]]] = {}

    def publish(
        self,
        run_id: str,
        event_type: AgentEventType,
        payload: dict[str, Any] | None = None,
        *,
        step_index: int | None = None,
        secrets: Iterable[str] = (),
        persist: Callable[[dict[str, Any]], None] | None = None,
    ) -> AgentEvent:
        """Serialize publishers per run, without blocking other runs or readers during a commit."""
        with self._lock:
            writer = self._writers.setdefault(run_id, Lock())
        with writer:
            return self._publish(run_id, event_type, payload, step_index, secrets, persist)

    def _publish(
        self,
        run_id: str,
        event_type: AgentEventType,
        payload: dict[str, Any] | None,
        step_index: int | None,
        secrets: Iterable[str],
        persist: Callable[[dict[str, Any]], None] | None,
    ) -> AgentEvent:
        clean_payload = redact(
            dict(payload or {}),
            known_secrets=list(secrets),
            extra_sensitive_fields=_EXTRA_SENSITIVE_FIELDS,
        )
        with self._lock:
            if run_id not in self._history and len(self._history) >= self._max_tracked_runs:
                oldest = next(iter(self._history))
                if not self._subscribers.get(oldest) and oldest not in self._writers:
                    self._history.pop(oldest, None)
                    self._next_seq.pop(oldest, None)
            seq = self._next_seq.get(run_id, 0) + 1
            event = AgentEvent(
                seq=seq,
                run_id=run_id,
                event_type=event_type,
                step_index=step_index,
                payload=clean_payload if isinstance(clean_payload, dict) else {"value": clean_payload},
            )
            serialized = event.model_dump(mode="json")
        if persist:
            # No reader or subscriber may observe a verdict its owner could not save.
            persist(serialized)
        with self._lock:
            self._next_seq[run_id] = seq
            buf = self._history.setdefault(run_id, [])
            buf.append(serialized)
            if len(buf) > self._max_events_per_run:
                del buf[: len(buf) - self._max_events_per_run]
            subs = list(self._subscribers.get(run_id, ()))

        for sub in subs:
            try:
                sub.put_nowait(serialized)
            except queue.Full:
                with suppress(queue.Empty):
                    sub.get_nowait()
                try:
                    sub.put_nowait(serialized)
                except queue.Full:
                    continue
        return event

    def list_events(self, run_id: str, *, since_seq: int = 0) -> list[dict[str, Any]]:
        """Return buffered events with `seq > since_seq`."""
        with self._lock:
            items = list(self._history.get(run_id, ()))
        return [ev for ev in items if int(ev.get("seq") or 0) > int(since_seq)]

    def clear_run(self, run_id: str) -> None:
        """Drop buffered history for a run (test/maintenance helper)."""
        with self._lock:
            self._history.pop(run_id, None)
            self._next_seq.pop(run_id, None)
            self._subscribers.pop(run_id, None)

    def clear_all(self) -> None:
        """Reset all broker state (test helper)."""
        with self._lock:
            self._history.clear()
            self._next_seq.clear()
            self._subscribers.clear()

    @staticmethod
    def format_sse(event: dict[str, Any]) -> str:
        """Encode one serialized AgentEvent dict as a standard SSE frame."""
        seq = event.get("seq", 0)
        event_type = event.get("event_type", "message")
        data = json.dumps(event, ensure_ascii=False, default=str)
        return f"id: {seq}\nevent: {event_type}\ndata: {data}\n\n"

    async def stream_sse(
        self,
        run_id: str,
        *,
        last_event_id: int = 0,
        heartbeat_seconds: float = 15.0,
        is_terminal: Callable[[], bool] | None = None,
        fallback_events: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[str]:
        """Replay missed events and stream live SSE frames until a terminal event."""
        sub: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=256)
        with self._lock:
            self._subscribers.setdefault(run_id, []).append(sub)
            buffered = list(self._history.get(run_id, ()))

        source_events = buffered if buffered else list(fallback_events or ())
        last_seen = int(last_event_id)
        saw_terminal = False

        try:
            for ev in source_events:
                seq = int(ev.get("seq") or 0)
                if seq <= last_seen:
                    continue
                last_seen = seq
                yield self.format_sse(ev)
                if ev.get("event_type") in TERMINAL_EVENT_TYPES:
                    saw_terminal = True

            if saw_terminal:
                return
            if is_terminal is not None and is_terminal():
                return

            while True:
                try:
                    ev = await asyncio.to_thread(sub.get, True, max(0.05, float(heartbeat_seconds)))
                except queue.Empty:
                    if is_terminal is not None and is_terminal():
                        return
                    yield ": keep-alive\n\n"
                    continue
                seq = int(ev.get("seq") or 0)
                if seq <= last_seen:
                    continue
                last_seen = seq
                yield self.format_sse(ev)
                if ev.get("event_type") in TERMINAL_EVENT_TYPES:
                    return
        finally:
            with self._lock:
                subs = self._subscribers.get(run_id)
                if subs and sub in subs:
                    subs.remove(sub)
                if subs == []:
                    self._subscribers.pop(run_id, None)


event_broker = RunEventBroker()
