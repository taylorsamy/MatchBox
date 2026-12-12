"""
Recording of FTC scoring system WebSocket messages, for the Scoring Events debug page.

FTC Live has two WebSocket streams for an event:

- the **display command** stream, ``/stream/display/command/?code=<event>``: what the
  audience display is told to show (``SHOW_PREVIEW``, ``SHOW_MATCH``, ``START_MATCH`` ...,
  with the details the display needs).  MatchBox acts on this one.
- the **match event** stream, ``/api/v2/stream/?code=<event>``: the match lifecycle
  (``MATCH_LOAD``, ``MATCH_START``, ``MATCH_ABORT``, ``MATCH_COMMIT``, ``MATCH_POST`` ...), used by
  other FTC OBS tools.  MatchBox records it, and the match overlay shows ``MATCH_POST`` results.

Neither stream is documented, so every message from both is kept: the latest ``MAX_EVENTS``
in memory for the debug page (``ScoringEventLog.since()``), a per-type summary of which fields
appear (``summary()``), and a JSON Lines file next to the MatchBox log for the whole day.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, cast

import websockets.client

logger = logging.getLogger("matchbox")

STREAM_DISPLAY = "display"  # /stream/display/command/ - MatchBox acts on it
STREAM_MATCH = "match_events"  # /api/v2/stream/ - recorded; MATCH_POST feeds the match overlay
STREAM_LABELS: dict[str, str] = {STREAM_DISPLAY: "Display commands", STREAM_MATCH: "Match events"}
MAX_EVENTS = 1000
MAX_PATHS = 200  # per event type, so a huge or odd message can't bloat the summary
RECONNECT_MAX_SECONDS = 30.0
HEALTHY_SECONDS = 10.0  # a connection that lasted this long was working (reset the backoff)

# Messages offered in the rule editors (Companion mappings, music rules), in match order, with a
# description.  Any other type can still be typed in, and the editors also offer every type seen
# on either stream (``ScoringEventLog.seen_types()``).
RULE_EVENTS: tuple[tuple[str, str], ...] = (
    ("SHOW_PREVIEW", "Match preview shown on the audience display"),
    ("MATCH_LOAD", "Match loaded on the field"),
    ("SHOW_MATCH", "Match screen shown on the audience display"),
    ("START_MATCH", "Match started (audience display)"),
    ("MATCH_START", "Match started (match events)"),
    ("MATCH_ABORT", "Match aborted"),
    ("MATCH_END", "Match timer ran out (MatchBox)"),
    ("MATCH_COMMIT", "Scores committed"),
    ("MATCH_POST", "Results posted"),
)


def rule_event_options(seen: list[str]) -> list[dict[str, str]]:
    """The events for the rule editors: ``RULE_EVENTS``, then other message types seen so far."""
    known = {name for name, _ in RULE_EVENTS}
    options = [{"name": name, "label": label} for name, label in RULE_EVENTS]
    options += [{"name": name, "label": "Seen from the scoring system"} for name in seen if name not in known]
    return options


def display_stream_url(host: str, port: int, code: str) -> str:
    return f"ws://{host}:{port}/stream/display/command/?code={code}"


def match_stream_url(host: str, port: int, code: str) -> str:
    return f"ws://{host}:{port}/api/v2/stream/?code={code}"


def event_type(data: object, raw: str) -> str:
    """The message's type: ``type`` (display stream), ``updateType`` (match events), or a stand-in."""
    if isinstance(data, dict):
        d = cast(dict[str, object], data)
        for key in ("type", "updateType"):
            value = d.get(key)
            if isinstance(value, str) and value:
                return value
        return "(no type)"
    if data is None:
        return raw.strip()[:40] or "(empty)"  # e.g. "pong"
    return "(not an object)"


def json_paths(data: object, prefix: str = "", out: set[str] | None = None, depth: int = 0) -> set[str]:
    """Every key path in a JSON value, e.g. ``params.field`` or ``params.teams[].number``."""
    out = set() if out is None else out
    if depth > 8 or len(out) >= MAX_PATHS:
        return out
    if isinstance(data, dict):
        for key, value in cast(dict[str, object], data).items():
            path = f"{prefix}.{key}" if prefix else key
            out.add(path)
            _ = json_paths(value, path, out, depth + 1)
    elif isinstance(data, list):
        for item in cast(list[object], data)[:20]:
            _ = json_paths(item, prefix + "[]", out, depth + 1)
    return out


@dataclass
class ScoringEvent:
    seq: int
    time: float
    stream: str
    type: str
    raw: str
    data: object  # the parsed JSON, or None if the message wasn't JSON
    backlog: bool = False  # received in the first seconds after connecting (old events replayed)

    def to_dict(self) -> dict[str, object]:
        return {
            "seq": self.seq, "time": self.time, "stream": self.stream, "type": self.type,
            "backlog": self.backlog, "data": self.data, "raw": None if self.data is not None else self.raw,
        }


@dataclass
class _TypeSummary:
    stream: str
    type: str
    count: int = 0
    first: float = 0.0
    last: float = 0.0
    paths: set[str] = field(default_factory=set)
    example: object = None


@dataclass
class StreamState:
    url: str = ""
    connected: bool = False
    error: str = ""
    since: float = 0.0  # when it (dis)connected

    def to_dict(self, stream: str) -> dict[str, object]:
        return {"label": STREAM_LABELS.get(stream, stream), "url": self.url, "connected": self.connected,
                "error": self.error, "since": self.since}


class ScoringEventLog:
    """Thread-safe record of scoring system messages (written by the asyncio thread, read by web requests)."""

    def __init__(self, file_path: Callable[[], Path | None] | None = None, max_events: int = MAX_EVENTS) -> None:
        self._file_path: Callable[[], Path | None] = file_path or (lambda: None)
        self._lock: threading.Lock = threading.Lock()
        self._events: deque[ScoringEvent] = deque(maxlen=max_events)
        self._summary: dict[tuple[str, str], _TypeSummary] = {}
        self._streams: dict[str, StreamState] = {STREAM_DISPLAY: StreamState(), STREAM_MATCH: StreamState()}
        self._seq: int = 0
        self._file_error_logged: bool = False

    def add(self, stream: str, message: str | bytes, backlog: bool = False) -> ScoringEvent:
        raw = message.decode("utf-8", "replace") if isinstance(message, bytes) else message
        data: object = None
        try:
            data = cast(object, json.loads(raw))
        except ValueError:
            pass
        now = time.time()
        kind = event_type(data, raw)
        with self._lock:
            self._seq += 1
            event = ScoringEvent(self._seq, now, stream, kind, raw, data, backlog)
            self._events.append(event)
            summary = self._summary.get((stream, kind))
            if summary is None:
                summary = self._summary[(stream, kind)] = _TypeSummary(stream, kind, first=now)
            summary.count += 1
            summary.last = now
            if len(summary.paths) < MAX_PATHS:
                _ = json_paths(data, out=summary.paths)
            summary.example = data if data is not None else raw
        self._append_to_file(event)
        return event

    def _append_to_file(self, event: ScoringEvent) -> None:
        path = self._file_path()
        if path is None:
            return
        line = json.dumps({**event.to_dict(), "raw": event.raw}, default=str)
        try:
            with self._lock, open(path, "a", encoding="utf-8") as f:
                _ = f.write(line + "\n")
        except OSError as e:
            if not self._file_error_logged:
                self._file_error_logged = True
                logger.warning(f"Could not save scoring events to {path}: {e}")

    def set_stream_state(self, stream: str, connected: bool, url: str = "", error: str = "") -> None:
        with self._lock:
            state = self._streams.setdefault(stream, StreamState())
            if state.connected != connected or not state.since:
                state.since = time.time()
            state.connected, state.error = connected, error
            if url:
                state.url = url

    def since(self, after: int = 0, limit: int = 500) -> list[dict[str, object]]:
        """Events with ``seq`` greater than ``after``, oldest first (at most ``limit``, the newest ones)."""
        with self._lock:
            events = [e for e in self._events if e.seq > after]
        return [e.to_dict() for e in events[-limit:]]

    def snapshot(self, after: int = 0, limit: int = 500) -> dict[str, object]:
        """Everything the debug page needs in one response."""
        with self._lock:
            streams = {name: state.to_dict(name) for name, state in self._streams.items()}
            summary: list[dict[str, object]] = [
                {"stream": s.stream, "stream_label": STREAM_LABELS.get(s.stream, s.stream), "type": s.type,
                 "count": s.count, "first": s.first, "last": s.last, "fields": sorted(s.paths), "example": s.example}
                for s in sorted(self._summary.values(), key=lambda s: (s.stream, -s.count, s.type))
            ]
            last_seq = self._seq
            oldest = self._events[0].seq if self._events else last_seq + 1
        path = self._file_path()
        return {
            "events": self.since(after, limit),
            "last_seq": last_seq,
            "oldest_seq": oldest,
            "streams": streams,
            "summary": summary,
            "file": str(path.absolute()) if path else "",
        }

    def seen_types(self) -> list[str]:
        """Message types received so far on either stream (the rule editors offer them), sorted."""
        with self._lock:
            kinds = {s.type for s in self._summary.values()}
        return sorted(k for k in kinds if k.replace("_", "").isalnum() and k == k.upper())

    def clear(self) -> None:
        """Forget the events and the summary (the file is kept)."""
        with self._lock:
            self._events.clear()
            self._summary.clear()


async def record_match_event_stream(url: str, log: ScoringEventLog, keep_running: Callable[[], bool],
                                    on_message: Callable[[object], object] | None = None) -> None:
    """Listen to FTC Live's match event stream and record every message.  Reconnects until stopped.

    ``on_message`` gets each message's parsed JSON (the match overlay uses ``MATCH_POST``); a
    failure in it is logged, never stops the recording.  Never raises (except cancellation)."""
    delay = 2.0
    last_error = ""
    announced = False
    try:
        while keep_running():
            connected_at = 0.0
            try:
                async with websockets.client.connect(url, open_timeout=5) as ws:  # pyright: ignore[reportPrivateImportUsage]
                    connected_at = time.time()
                    log.set_stream_state(STREAM_MATCH, True, url)
                    if not announced:
                        announced = True
                        logger.info(f"Recording the scoring system's match event stream: {url}")
                    while keep_running():
                        try:
                            message = await asyncio.wait_for(ws.recv(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        event = log.add(STREAM_MATCH, message)
                        if on_message is not None and event.data is not None:
                            try:
                                _ = on_message(event.data)
                            except Exception as e:
                                logger.warning(f"Could not use match event {event.type}: {e}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                error = str(e) or type(e).__name__
                log.set_stream_state(STREAM_MATCH, False, url, error)
                if connected_at and time.time() - connected_at > HEALTHY_SECONDS:
                    # It had been working: retry quickly, and report a new failure even if it looks the same
                    delay, last_error, announced = 2.0, "", False
                if error != last_error:  # once per distinct problem, not every retry
                    last_error = error
                    logger.info(f"Match event stream not available ({error}); retrying in the background")
            if keep_running():
                await asyncio.sleep(delay)
                delay = min(delay * 2, RECONNECT_MAX_SECONDS)
    finally:
        log.set_stream_state(STREAM_MATCH, False, url)
