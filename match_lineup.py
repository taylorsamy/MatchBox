"""
What the match overlay (``web_overlays/match.html``, served at ``/overlays/match.html``) shows:
the next match's lineup, or a finished match's result.

**Lineup** - FTC Live's display command stream sends ``SHOW_PREVIEW`` when the scorekeeper
previews a match on the audience display, with both alliances' teams::

    {"type": "SHOW_PREVIEW", "field": 1, "ts": 1795910191403,
     "params": {"matchName": "Qualification 12", "shortName": "Q12", "number": 12, "field": 1,
                "tournamentLevel": "QUALIFICATION",
                "red":  {"teams": [{"number": "10298", "name": "Brainstormz", "ranking": 3, ...}, ...], ...},
                "blue": {"teams": [...], ...}}}

**Result** - its match event stream sends ``MATCH_POST`` when the scores are posted::

    {"updateTime": 1795979967550, "updateType": "MATCH_POST",
     "payload": {"redScore": 62, "blueScore": 68, "winner": "BLUE", "number": 10,
                 "shortName": "Q10", "field": 1, "type": "ApiV2UpdateMatchResultsPayload"}}

**During the match** - ``SHOW_MATCH`` (either stream) puts the match on screen, and the match
start (``MATCH_START`` on the match event stream, or ``START_MATCH`` on the display stream,
whichever comes first) starts its timer; ``MATCH_ABORT`` stops it.  The overlay counts the
match's periods down from the start time.

**Timer sync** - the start time is the scoring system's own: ``START_MATCH``'s ``ts`` (display
stream, epoch ms on the scoring system's clock), or ``MATCH_START``'s ``updateTime`` (match event
stream) if that comes first; a later ``START_MATCH`` still moves the start to its ``ts``.
``ServerClock`` turns that into MatchBox's clock: every live message's timestamp (``ts`` /
``updateTime``; not ``init`` replays or the backlog) is the scoring system's "now" when it sent
it, so ``received - ts`` is the clock difference plus that message's delay, and the smallest value
of the last few minutes is the best estimate of the difference alone.  Each later message on the
field (``SCORE_UPDATE``s all through the match) refines it, and when the start moves by
``RESYNC_SECONDS`` or more the match is returned again, so the overlay and anything scheduled on
its timer follow.  Without timestamps the start is when MatchBox received it, as before.

``MATCH_POST`` and ``SHOW_MATCH`` don't name the teams, so they come from that match's earlier
preview (matched by short name, e.g. ``Q10``; recent previews are kept for that), else the latest
preview on that field.

**Score details** - the scoring system's messages with scores in them (``SCORE_UPDATE`` all
through the match, ``SHOW_RESULTS``, ``MATCH_COMMIT``, ``MATCH_POST``) are kept as they came, the
latest of each type per field, for season overlays (``web_overlays/biobuzz.html``) to read the
season's own score breakdown from.  They're dropped when another match or preview comes on that
field, so a match never shows the previous one's scores.

``LineupStore`` keeps the latest screen - preview, match or result - overall and per field.  ``overlay_payload()`` turns it into the overlay's JSON, with each
team's robot photo for its alliance: the red-sign photo (``<team>-red.png``) for red teams and the
blue-sign one for blue teams, else the team's single photo (``<team>.png``).
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from typing import Callable, cast

ALLIANCES: tuple[str, ...] = ("red", "blue")
PREVIEW_HISTORY = 200  # previews kept to find a result's teams (a long event day's matches)
CLOCK_WINDOW_SECONDS = 300.0  # clock difference samples kept (long enough to span a match and its lead-up)
RESYNC_SECONDS = 0.05  # a running match's start moves (and is returned again) by at least this much


@dataclass(frozen=True)
class LineupTeam:
    number: str  # as sent; test matches use "-1", "-2"...
    name: str
    ranking: int  # 0 when there's no ranking yet


@dataclass(frozen=True)
class Lineup:
    match_name: str
    short_name: str
    number: int
    field: int  # 0 if not given
    level: str  # tournamentLevel, e.g. QUALIFICATION, TEST
    red: tuple[LineupTeam, ...]
    blue: tuple[LineupTeam, ...]
    ts: int  # the scoring system's timestamp (ms), 0 if not given
    received: float  # when MatchBox received it


@dataclass(frozen=True)
class MatchResult:
    short_name: str
    number: int
    field: int
    red_score: int
    blue_score: int
    winner: str  # "red", "blue" or "tie"
    lineup: Lineup | None  # the match's preview, if MatchBox saw it
    ts: int
    received: float


@dataclass(frozen=True)
class LiveMatch:
    """A match on screen (``SHOW_MATCH``): before its start, running, or aborted."""
    short_name: str
    number: int
    field: int
    match_name: str
    lineup: Lineup | None  # the match's preview, if MatchBox saw it
    shown_at: float
    started_at: float | None = None  # the match start on MatchBox's clock (see ``server_started_at``)
    aborted_at: float | None = None
    server_started_at: float | None = None  # the start on the scoring system's clock (s), if it sent one
    resync: float = 0.0  # how far the last clock resync moved ``started_at`` (0 for the start itself)

    @property
    def key(self) -> str:
        return _match_key(self.short_name, self.number) if (self.short_name or self.number) else ""


Screen = Lineup | MatchResult | LiveMatch
SHOW_MATCH_TYPES: tuple[str, ...] = ("SHOW_MATCH",)
START_TYPES: tuple[str, ...] = ("MATCH_START", "START_MATCH")  # match event / display command stream
ABORT_TYPES: tuple[str, ...] = ("MATCH_ABORT", "ABORT_MATCH")
# Messages whose body (``params`` / ``payload``) carries scores, passed to the overlay as they came
SCORE_TYPES: tuple[str, ...] = ("SCORE_UPDATE", "SHOW_RESULTS", "MATCH_COMMIT", "MATCH_POST")


@dataclass(frozen=True)
class ScoreDetails:
    """The body of a message with scores in it (``SCORE_TYPES``), kept for the overlay."""
    kind: str
    short_name: str
    number: int
    field: int
    body: dict[str, object]
    received: float

    @property
    def key(self) -> str:
        return _match_key(self.short_name, self.number) if (self.short_name or self.number) else ""


def parse_score_details(data: object) -> ScoreDetails | None:
    """A ``SCORE_TYPES`` message's body, or None for anything else (or an ``init`` replay)."""
    if not isinstance(data, dict):
        return None
    message = cast(dict[str, object], data)
    kind = message.get("updateType") or message.get("type")
    if kind not in SCORE_TYPES or message.get("init") is True:
        return None
    body = message.get("payload") if "updateType" in message else message.get("params")
    if not isinstance(body, dict):
        return None
    b = cast(dict[str, object], body)
    return ScoreDetails(cast(str, kind), _str(b.get("shortName")), _int(b.get("number")),
                        _int(b.get("field"), _int(message.get("field"))), b, time.time())


def _screen_key(screen: Screen) -> str:
    if isinstance(screen, LiveMatch):
        return screen.key
    if isinstance(screen, MatchResult):
        return _match_key(screen.short_name, screen.number) if (screen.short_name or screen.number) else ""
    return ""


@dataclass(frozen=True)
class _MatchInfo:
    kind: str
    short_name: str
    number: int
    field: int
    match_name: str
    server_ts: float | None = None  # the message's ``ts`` / ``updateTime`` (s, scoring system clock)


def server_timestamp(data: object) -> float | None:
    """A live message's timestamp in seconds on the scoring system's clock: ``ts`` (display
    stream) or ``updateTime`` (match event stream).  None if missing or an ``init`` replay."""
    if not isinstance(data, dict):
        return None
    message = cast(dict[str, object], data)
    if message.get("init") is True:
        return None
    raw = message.get("updateTime") if "updateType" in message else message.get("ts")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
        return None
    return float(raw) / 1000.0


class ServerClock:
    """The difference between MatchBox's clock and the scoring system's (``local - server``, s).

    Each sample is ``received - ts``: the difference plus how long the message took to arrive,
    which is never negative, so the smallest sample of the last ``CLOCK_WINDOW_SECONDS`` is the
    best estimate (a slow message never makes it worse; drift and clock changes move it in a few
    minutes at most).  Not thread-safe: ``LineupStore`` holds its lock."""

    def __init__(self, window: float = CLOCK_WINDOW_SECONDS) -> None:
        self._window: float = window
        self._samples: deque[tuple[float, float]] = deque()  # (received, received - ts)
        self._offset: float | None = None

    @property
    def offset(self) -> float | None:
        return self._offset

    def sample(self, server_ts: float, received: float) -> None:
        offset = received - server_ts
        while self._samples and self._samples[-1][1] >= offset:  # keeps a rising queue: the front is the min
            _ = self._samples.pop()
        self._samples.append((received, offset))
        while self._samples[0][0] < received - self._window:
            _ = self._samples.popleft()
        self._offset = self._samples[0][1]

    def to_local(self, server_ts: float, received: float) -> float:
        """A scoring system time on MatchBox's clock (``received`` if there's no estimate yet)."""
        return received if self._offset is None else server_ts + self._offset


def _match_info(data: object) -> _MatchInfo | None:
    """Kind and match of a message from either stream: ``type``/``params`` (display commands)
    or ``updateType``/``payload`` (match events)."""
    if not isinstance(data, dict):
        return None
    message = cast(dict[str, object], data)
    kind = message.get("updateType") or message.get("type")
    if not isinstance(kind, str):
        return None
    body = message.get("payload") if "updateType" in message else message.get("params")
    b = cast(dict[str, object], body) if isinstance(body, dict) else {}
    return _MatchInfo(kind, _str(b.get("shortName")), _int(b.get("number")),
                      _int(b.get("field"), _int(message.get("field"))), _str(b.get("matchName")),
                      server_timestamp(message))


def _int(value: object, default: int = 0) -> int:
    try:
        return int(cast(int, value))
    except (TypeError, ValueError):
        return default


def _str(value: object) -> str:
    return "" if value is None else str(value).strip()


def _teams(alliance: object) -> tuple[LineupTeam, ...]:
    if not isinstance(alliance, dict):
        return ()
    teams = cast(dict[str, object], alliance).get("teams")
    if not isinstance(teams, list):
        return ()
    result: list[LineupTeam] = []
    for team in cast(list[object], teams):
        if not isinstance(team, dict):
            continue
        t = cast(dict[str, object], team)
        number = _str(t.get("number"))
        if number:
            result.append(LineupTeam(number, _str(t.get("name")), _int(t.get("ranking"))))
    return tuple(result)


def parse_preview(data: object) -> Lineup | None:
    """The lineup in a display command stream ``SHOW_PREVIEW`` message, or None for anything else."""
    if not isinstance(data, dict):
        return None
    message = cast(dict[str, object], data)
    if message.get("type") != "SHOW_PREVIEW":
        return None
    params = message.get("params")
    if not isinstance(params, dict):
        return None
    p = cast(dict[str, object], params)
    red, blue = _teams(p.get("red")), _teams(p.get("blue"))
    if not red and not blue:
        return None
    return Lineup(
        match_name=_str(p.get("matchName")),
        short_name=_str(p.get("shortName")),
        number=_int(p.get("number")),
        field=_int(p.get("field"), _int(message.get("field"))),
        level=_str(p.get("tournamentLevel")),
        red=red,
        blue=blue,
        ts=_int(message.get("ts")),
        received=time.time(),
    )


def _winner(raw: object, red_score: int, blue_score: int) -> str:
    winner = _str(raw).lower()
    if winner in ALLIANCES:
        return winner
    if winner == "tie" or red_score == blue_score:
        return "tie"
    return "red" if red_score > blue_score else "blue"


def parse_result(data: object, lineup: Lineup | None = None) -> MatchResult | None:
    """The result in a match event stream ``MATCH_POST`` message, or None for anything else."""
    if not isinstance(data, dict):
        return None
    message = cast(dict[str, object], data)
    if message.get("updateType") != "MATCH_POST":
        return None
    payload = message.get("payload")
    if not isinstance(payload, dict):
        return None
    p = cast(dict[str, object], payload)
    if "redScore" not in p and "blueScore" not in p:
        return None
    red_score, blue_score = _int(p.get("redScore")), _int(p.get("blueScore"))
    return MatchResult(
        short_name=_str(p.get("shortName")),
        number=_int(p.get("number")),
        field=_int(p.get("field")),
        red_score=red_score,
        blue_score=blue_score,
        winner=_winner(p.get("winner"), red_score, blue_score),
        lineup=lineup,
        ts=_int(message.get("updateTime")),
        received=time.time(),
    )


def _match_key(short_name: str, number: int) -> str:
    return short_name.upper() if short_name else f"#{number}"


class LineupStore:
    """What the overlay shows - the latest preview or result - overall and per field (thread-safe)."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._latest: Screen | None = None
        self._by_field: dict[int, Screen] = {}
        self._previews: OrderedDict[str, Lineup] = OrderedDict()  # match key -> its latest preview
        self._scores: dict[int, dict[str, ScoreDetails]] = {}  # field -> message type -> latest
        self.clock: ServerClock = ServerClock()

    def update(self, data: object, backlog: bool = False) -> Screen | None:
        """Take a message from either scoring system stream; returns the new screen if it changed.

        ``SHOW_PREVIEW`` shows that match's lineup, ``SHOW_MATCH`` the match itself, whose timer
        starts at ``MATCH_START`` / ``START_MATCH`` and stops at ``MATCH_ABORT``, and
        ``MATCH_POST`` shows its result.  From the ``backlog`` replayed on connecting (old
        commands) only previews are taken.  Every live message's timestamp also syncs the clock,
        and a running match whose start moves with it is returned again (``resync`` set)."""
        received = time.time()
        server_ts = None if backlog else server_timestamp(data)
        if server_ts is not None:
            with self._lock:
                self.clock.sample(server_ts, received)
        details = None if backlog else parse_score_details(data)
        if details is not None:
            with self._lock:
                self._scores.setdefault(details.field, {})[details.kind] = details
        lineup = parse_preview(data)
        if lineup is not None:
            with self._lock:
                key = _match_key(lineup.short_name, lineup.number)
                self._previews[key] = lineup
                self._previews.move_to_end(key)
                while len(self._previews) > PREVIEW_HISTORY:
                    _ = self._previews.popitem(last=False)
                self._show(lineup)
            return lineup

        result = parse_result(data)
        if result is not None:
            with self._lock:
                preview = self._previews.get(_match_key(result.short_name, result.number))
                if preview is not None:
                    field = result.field or preview.field
                    result = MatchResult(result.short_name or preview.short_name, result.number or preview.number,
                                         field, result.red_score, result.blue_score, result.winner, preview,
                                         result.ts, result.received)
                self._show(result)
            return result

        info = None if backlog else _match_info(data)
        if info is None:
            return None
        with self._lock:
            if info.kind in SHOW_MATCH_TYPES:
                return self._show_match(info) or self._resync(info)
            if info.kind in START_TYPES:
                return self._start(info, received)
            if info.kind in ABORT_TYPES:
                return self._abort(info, received)
            return self._resync(info)

    def _live(self, info: _MatchInfo) -> LiveMatch | None:
        """The match on screen that ``info`` is about (same field, and same match if it says)."""
        screen = self._by_field.get(info.field) if info.field else self._latest
        if not isinstance(screen, LiveMatch):
            return None
        key = _match_key(info.short_name, info.number) if (info.short_name or info.number) else ""
        return screen if not key or not screen.key or key == screen.key else None

    def _lineup_for(self, info: _MatchInfo) -> Lineup | None:
        if info.short_name or info.number:
            preview = self._previews.get(_match_key(info.short_name, info.number))
            if preview is not None:
                return preview
        for preview in reversed(self._previews.values()):  # else the latest preview on that field
            if not info.field or preview.field == info.field:
                return preview
        return None

    def _show_match(self, info: _MatchInfo) -> LiveMatch | None:
        if self._live(info) is not None:
            return None  # already on screen (e.g. SHOW_MATCH from both streams)
        lineup = self._lineup_for(info)
        live = LiveMatch(
            short_name=info.short_name or (lineup.short_name if lineup else ""),
            number=info.number or (lineup.number if lineup else 0),
            field=info.field or (lineup.field if lineup else 0),
            match_name=info.match_name or (lineup.match_name if lineup else ""),
            lineup=lineup,
            shown_at=time.time(),
        )
        self._show(live)
        return live

    def _start(self, info: _MatchInfo, received: float) -> LiveMatch | None:
        live = self._live(info)
        if live is None:  # started without being shown first
            live = self._show_match(info)
            if live is None:
                return None
        if live.started_at is not None and live.aborted_at is None:
            # Already running (the start comes on both streams): the display stream's START_MATCH
            # ts is the start, so it replaces a MATCH_START updateTime that came first
            if info.kind == "START_MATCH" and info.server_ts is not None and info.server_ts != live.server_started_at:
                return self._resync_live(replace(live, server_started_at=info.server_ts))
            return self._resync(info)
        started = received if info.server_ts is None else self.clock.to_local(info.server_ts, received)
        live = replace(live, started_at=started, aborted_at=None, server_started_at=info.server_ts, resync=0.0)
        self._show(live)
        return live

    def _abort(self, info: _MatchInfo, received: float) -> LiveMatch | None:
        live = self._live(info)
        if live is None or live.aborted_at is not None:
            return None
        aborted = received if info.server_ts is None else self.clock.to_local(info.server_ts, received)
        if live.started_at is not None:
            aborted = max(aborted, live.started_at)
        live = replace(live, aborted_at=min(aborted, received))
        self._show(live)
        return live

    def _resync(self, info: _MatchInfo) -> LiveMatch | None:
        """Move the running match on ``info``'s field to the latest clock estimate."""
        live = self._live(info)
        return None if live is None else self._resync_live(live)

    def _resync_live(self, live: LiveMatch) -> LiveMatch | None:
        """Put ``live`` (possibly with a new ``server_started_at``) in place of the stored match;
        returns it if its start moved by ``RESYNC_SECONDS`` or more."""
        moved = 0.0
        if (live.server_started_at is not None and live.started_at is not None and live.aborted_at is None
                and self.clock.offset is not None):
            started = live.server_started_at + self.clock.offset
            moved = started - live.started_at
            live = replace(live, started_at=started)
        stored = self._by_field.get(live.field)
        if abs(moved) < RESYNC_SECONDS:
            if live != stored:
                self._replace(live)  # keep it exact, quietly
            return None
        live = replace(live, resync=moved)
        self._replace(live)
        return live

    def _replace(self, live: LiveMatch) -> None:
        """Update a match on screen without making it the latest screen if it isn't."""
        if self._latest is self._by_field.get(live.field):
            self._latest = live
        self._by_field[live.field] = live

    def _show(self, screen: Screen) -> None:
        previous = self._by_field.get(screen.field)
        if (isinstance(screen, Lineup) or previous is None or isinstance(previous, Lineup)
                or _screen_key(previous) != _screen_key(screen)):
            self._drop_scores(screen, previous)
        self._latest = screen
        self._by_field[screen.field] = screen

    def _drop_scores(self, screen: Screen, previous: Screen | None) -> None:
        """Forget the scores on ``screen``'s field when another match (or a preview) comes on: but
        not those of the match itself, which can come before it's shown (``MATCH_POST`` before
        the result screen, a ``SCORE_UPDATE`` before ``SHOW_MATCH``)."""
        key = _screen_key(screen)
        for field in {screen.field, 0}:
            kept = {kind: d for kind, d in self._scores.get(field, {}).items()
                    if key and (d.key == key or (not d.key and previous is not None
                                                 and isinstance(previous, LiveMatch | MatchResult)
                                                 and _screen_key(previous) == key))}
            self._scores[field] = kept

    def scores(self, screen: Screen | None) -> dict[str, dict[str, object]]:
        """The score messages for ``screen``'s match: message type -> its body (latest each)."""
        if screen is None or isinstance(screen, Lineup):
            return {}
        key = _screen_key(screen)
        with self._lock:
            found: dict[str, ScoreDetails] = {}
            for field in (0, screen.field):  # a message without a field, then the field's own
                for kind, d in self._scores.get(field, {}).items():
                    if (not d.key or not key or d.key == key) and (kind not in found or d.received >= found[kind].received):
                        found[kind] = d
            return {kind: d.body for kind, d in found.items()}

    def get(self, field: int | None = None) -> Screen | None:
        """What to show: the latest preview or result, or the latest on ``field``."""
        with self._lock:
            return self._latest if field is None else self._by_field.get(field)


def _lineup_dict(lineup: Lineup, photo_url: Callable[[str, str], str | None]) -> dict[str, object]:
    def teams(alliance: str, members: tuple[LineupTeam, ...]) -> list[dict[str, object]]:
        return [{"number": t.number, "name": t.name, "ranking": t.ranking, "photo": photo_url(t.number, alliance)}
                for t in members]

    return {
        "match": {"name": lineup.match_name, "short_name": lineup.short_name, "number": lineup.number,
                  "field": lineup.field, "level": lineup.level},
        "red": teams("red", lineup.red),
        "blue": teams("blue", lineup.blue),
        "ts": lineup.ts,
        "received": lineup.received,
    }


def overlay_payload(screen: Screen | None, photo_url: Callable[[str, str], str | None],
                    scores: dict[str, dict[str, object]] | None = None) -> dict[str, object]:
    """JSON for the overlay.  ``photo_url(team, alliance)`` gives a robot photo URL or None.
    ``scores`` (``LineupStore.scores()``) are the match's score messages, as ``scores``.

    ``mode`` is "lineup" (``lineup`` set), "match" (``match`` set: the match on screen, with its
    start time; ``lineup`` too when known), "results" (``results`` set, and ``lineup`` when known)
    or "none".  ``now`` is MatchBox's clock, so the overlay can run the timer on the same clock."""
    payload: dict[str, object] = {"mode": "none", "lineup": None, "results": None, "match": None,
                                  "scores": scores or {}, "now": time.time()}
    if isinstance(screen, Lineup):
        payload.update(mode="lineup", lineup=_lineup_dict(screen, photo_url))
    elif isinstance(screen, LiveMatch):
        payload.update(
            mode="match",
            lineup=_lineup_dict(screen.lineup, photo_url) if screen.lineup else None,
            match={"short_name": screen.short_name, "number": screen.number, "field": screen.field,
                   "name": screen.match_name, "shown_at": screen.shown_at, "started_at": screen.started_at,
                   "aborted_at": screen.aborted_at},
        )
    elif isinstance(screen, MatchResult):
        payload.update(
            mode="results",
            lineup=_lineup_dict(screen.lineup, photo_url) if screen.lineup else None,
            results={"short_name": screen.short_name, "number": screen.number, "field": screen.field,
                     "red_score": screen.red_score, "blue_score": screen.blue_score, "winner": screen.winner,
                     "ts": screen.ts, "received": screen.received},
        )
    return payload


MATCH_END = "MATCH_END"  # MatchBox's own message when a match's timer runs out (``MatchEndTimer``)


def match_end_message(live: LiveMatch) -> dict[str, object]:
    """The ``MATCH_END`` message, shaped like a display command so Companion and music rules take it as
    one (``type``, ``field``, ``params.matchName/shortName/number/field``)."""
    return {
        "type": MATCH_END,
        "field": live.field,
        "params": {"matchName": live.match_name, "shortName": live.short_name,
                   "number": live.number, "field": live.field},
    }


class MatchEndTimer:
    """Calls ``on_end(match)`` when a running match's timer runs out: ``started_at`` plus
    ``duration()`` seconds, on MatchBox's clock (the overlay's timer).

    ``on_screen()`` takes what ``LineupStore.update()`` returns and must be called on the asyncio
    loop (``on_end`` runs there too).  A start schedules the end, a resync moves it, an abort
    cancels it (no end for an aborted match), and a restart schedules it again.  One timer per
    field, so matches on two fields can overlap; a match ends only once, so a clock resync after its
    end doesn't repeat it."""

    def __init__(self, duration: Callable[[], float], on_end: Callable[[LiveMatch], None]) -> None:
        self._duration: Callable[[], float] = duration
        self._on_end: Callable[[LiveMatch], None] = on_end
        self._handles: dict[int, asyncio.TimerHandle] = {}
        self._ended: dict[int, tuple[str, float]] = {}  # field -> the match (key, shown_at) that ended there

    def on_screen(self, screen: Screen | None) -> float | None:
        """Follow a screen change; returns the seconds until the end when it (re)schedules one."""
        if not isinstance(screen, LiveMatch):
            return None
        field, ident = screen.field, (screen.key, screen.shown_at)
        if screen.aborted_at is not None:
            _ = self.cancel(field)
            return None
        if screen.started_at is None:
            return None  # on screen, not started yet
        if screen.resync:
            if self._ended.get(field) == ident:
                return None  # already over: a late clock correction doesn't end it again
        else:
            _ = self._ended.pop(field, None)  # a (re)start
        _ = self.cancel(field)
        delay = max(0.0, screen.started_at + self._duration() - time.time())
        loop = asyncio.get_running_loop()
        self._handles[field] = loop.call_at(loop.time() + delay, self._fire, screen)
        return delay

    def _fire(self, screen: LiveMatch) -> None:
        _ = self._handles.pop(screen.field, None)
        self._ended[screen.field] = (screen.key, screen.shown_at)
        self._on_end(screen)

    def cancel(self, field: int | None = None) -> bool:
        """Cancel the pending end on ``field`` (every field if None); True if one was pending."""
        fields = list(self._handles) if field is None else [field]
        cancelled = False
        for f in fields:
            handle = self._handles.pop(f, None)
            if handle is not None:
                handle.cancel()
                cancelled = True
        return cancelled
