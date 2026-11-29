"""
The current match lineup (red and blue alliance teams) for the match lineup overlay
(``web_overlays/match.html``, served at ``/overlays/match.html``).

FTC Live's display command stream sends ``SHOW_PREVIEW`` when the scorekeeper previews a match
on the audience display, with both alliances' teams::

    {"type": "SHOW_PREVIEW", "field": 1, "ts": 1795910191403,
     "params": {"matchName": "Qualification 12", "shortName": "Q12", "number": 12, "field": 1,
                "tournamentLevel": "QUALIFICATION",
                "red":  {"teams": [{"number": "10298", "name": "Brainstormz", "ranking": 3, ...}, ...], ...},
                "blue": {"teams": [...], ...}}}

``LineupStore`` keeps the latest preview, overall and per field.  ``lineup_payload()`` turns one
into what the overlay shows, with each team's robot photo for its alliance: the red-sign photo
(``<team>-red.png``) for red teams and the blue-sign one for blue teams, else the team's single
photo (``<team>.png``).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, cast

ALLIANCES: tuple[str, ...] = ("red", "blue")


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


class LineupStore:
    """Latest previewed lineup, overall and per field (thread-safe)."""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._latest: Lineup | None = None
        self._by_field: dict[int, Lineup] = {}

    def update(self, data: object) -> Lineup | None:
        """Take a scoring system message; returns the new lineup if it was a match preview."""
        lineup = parse_preview(data)
        if lineup is not None:
            with self._lock:
                self._latest = lineup
                self._by_field[lineup.field] = lineup
        return lineup

    def get(self, field: int | None = None) -> Lineup | None:
        """The latest lineup, or the latest on ``field``."""
        with self._lock:
            return self._latest if field is None else self._by_field.get(field)


def lineup_payload(lineup: Lineup | None, photo_url: Callable[[str, str], str | None]) -> dict[str, object]:
    """JSON for the overlay.  ``photo_url(team, alliance)`` gives a robot photo URL or None."""
    if lineup is None:
        return {"lineup": None}

    def teams(alliance: str, members: tuple[LineupTeam, ...]) -> list[dict[str, object]]:
        return [{"number": t.number, "name": t.name, "ranking": t.ranking, "photo": photo_url(t.number, alliance)}
                for t in members]

    return {
        "lineup": {
            "match": {"name": lineup.match_name, "short_name": lineup.short_name, "number": lineup.number,
                      "field": lineup.field, "level": lineup.level},
            "red": teams("red", lineup.red),
            "blue": teams("blue", lineup.blue),
            "ts": lineup.ts,
            "received": lineup.received,
        }
    }
