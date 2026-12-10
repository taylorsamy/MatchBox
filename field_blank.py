"""
Blank the field screens when a match ends.

FTC Live's audience display is driven from its control page, whose buttons POST to
``/event/<code>/control/command/<command>/`` (``blank``, ``video``, ...).  Those routes need a
logged-in scorekeeper, unlike the WebSocket streams: ``ScoringControl`` logs in with the form
login (``POST /callback/`` with ``username``, ``password``, ``submit=Login``,
``client_name=FormClient``), keeps the ``FTCLIVE_SESSION`` / ``csrftoken`` cookies it gets, and
sends them with each command.  When the session has expired (a redirect to the login page, 401
or 403) it logs in again and retries once.

``MatchEndBlanker`` follows the match overlay's timer (``match_lineup.LiveMatch``: ``started_at``
is set by the first ``MATCH_START`` / ``START_MATCH``, ``aborted_at`` by ``MATCH_ABORT``): when a
match starts it schedules the commands for ``started_at + match_duration_seconds +
blank_delay_seconds``; a restart reschedules, a new match's start replaces the timer, and an
abort cancels it (and blanks straight away with ``blank_on_abort``).

Settings (``MatchBoxConfig``): ``blank_enabled``, ``scoring_username``, ``scoring_password``,
``blank_commands`` (comma-separated command names, default ``blank``), ``blank_delay_seconds``
(after ``match_duration_seconds``), ``blank_on_abort``.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import Message
from http.client import HTTPResponse
from http.cookies import SimpleCookie
from typing import TYPE_CHECKING, cast, override

from match_lineup import LiveMatch, Screen

if TYPE_CHECKING:
    from matchbox import MatchBoxConfig

logger = logging.getLogger("matchbox")

HTTP_TIMEOUT_SECONDS = 5.0
MAX_REDIRECTS = 5
SESSION_COOKIES: tuple[str, ...] = ("FTCLIVE_SESSION", "csrftoken")


def parse_commands(text: str) -> list[str]:
    """``"blank, video"`` -> ``["blank", "video"]`` (command names only: letters, digits, ``-``, ``_``)."""
    commands: list[str] = []
    for part in text.replace("\n", ",").split(","):
        name = part.strip().strip("/").lower()
        if name and all(c.isalnum() or c in "-_" for c in name):
            commands.append(name)
    return commands


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hand redirects back to the caller, so cookies set on the way can be kept and logins spotted."""

    @override
    def redirect_request(self, req: urllib.request.Request, fp: object, code: int, msg: str,
                         headers: object, newurl: str) -> urllib.request.Request | None:
        return None


class ScoringLoginError(Exception):
    pass


class ScoringControl:
    """Logged-in access to FTC Live's control commands.  Thread-safe (one request at a time)."""

    def __init__(self, config: MatchBoxConfig) -> None:
        self._config: MatchBoxConfig = config
        self._lock: threading.Lock = threading.Lock()
        self._cookies: dict[str, str] = {}
        self._session_key: tuple[str, int, str] = ("", 0, "")  # host, port, username the cookies are for
        self._opener: urllib.request.OpenerDirector = urllib.request.build_opener(_NoRedirect())

    def _base(self) -> str:
        host = self._config.scoring_host.strip()
        port = self._config.scoring_port
        return f"http://{host}" if port in (0, 80) else f"http://{host}:{port}"

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self._cookies.items())

    def _keep_cookies(self, headers: Message | None) -> None:
        values: list[str] = [str(v) for v in (headers.get_all("Set-Cookie") or [])] if headers is not None else []
        for value in values:
            jar: SimpleCookie = SimpleCookie()
            try:
                jar.load(value)
            except Exception:
                continue
            for name, morsel in jar.items():
                if morsel.value:
                    self._cookies[name] = morsel.value
                else:
                    _ = self._cookies.pop(name, None)

    def _request(self, url: str, data: bytes | None, headers: dict[str, str]) -> tuple[int, str]:
        """One request without following redirects: (status, Location header)."""
        if self._cookies:
            headers = {**headers, "Cookie": self._cookie_header()}
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            with cast(HTTPResponse, self._opener.open(req, timeout=HTTP_TIMEOUT_SECONDS)) as response:
                self._keep_cookies(response.headers)
                _ = response.read()
                return response.status, ""
        except urllib.error.HTTPError as e:
            self._keep_cookies(e.headers)
            location = e.headers.get("Location") if e.headers else None
            e.close()
            return e.code, location or ""

    def _login(self) -> None:
        """Log in (lock held).  Raises ``ScoringLoginError``."""
        config = self._config
        if not config.scoring_username or not config.scoring_password:
            raise ScoringLoginError("no scoring system username/password in the settings")
        self._cookies = {}
        base = self._base()
        body = urllib.parse.urlencode({
            "username": config.scoring_username,
            "password": config.scoring_password,
            "submit": "Login",
            "client_name": "FormClient",
        }).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": base, "Referer": f"{base}/login/"}
        url, data = f"{base}/callback/", body
        status, location = self._request(url, data, headers)
        for _ in range(MAX_REDIRECTS):
            if status not in (301, 302, 303, 307, 308) or not location:
                break
            url = urllib.parse.urljoin(url, location)
            if urllib.parse.urlparse(url).path.rstrip("/").endswith("/login"):
                raise ScoringLoginError("the scoring system refused the username or password")
            status, location = self._request(url, None, {})
        if status >= 400:
            raise ScoringLoginError(f"login returned HTTP {status}")
        if "FTCLIVE_SESSION" not in self._cookies:
            raise ScoringLoginError("the scoring system didn't send a session cookie")
        self._session_key = (config.scoring_host, config.scoring_port, config.scoring_username)
        logger.info("🔑 Logged in to the scoring system as " + config.scoring_username)

    @staticmethod
    def _needs_login(status: int, location: str) -> bool:
        return status in (401, 403) or (300 <= status < 400 and "login" in location.lower())

    def command(self, name: str) -> tuple[bool, str]:
        """POST ``/event/<code>/control/command/<name>/``, logging in first if needed.  (ok, message)."""
        config = self._config
        code = urllib.parse.quote(config.event_code.strip())
        with self._lock:
            try:
                key = (config.scoring_host, config.scoring_port, config.scoring_username)
                if "FTCLIVE_SESSION" not in self._cookies or key != self._session_key:
                    self._login()
                url = f"{self._base()}/event/{code}/control/command/{name}/"
                status, location = self._request(url, b"", {})
                if self._needs_login(status, location):
                    logger.info("🔑 Scoring system session expired: logging in again")
                    self._login()
                    status, location = self._request(url, b"", {})
            except ScoringLoginError as e:
                self._cookies = {}
                return False, f"can't log in to the scoring system: {e}"
            except (OSError, ValueError) as e:  # URLError, timeouts, bad host
                return False, f"can't reach the scoring system: {e}"
            if 200 <= status < 300:
                return True, f"HTTP {status}"
            if self._needs_login(status, location):
                self._cookies = {}
                return False, f"not allowed (HTTP {status}): does this account have scorekeeper access?"
            return False, f"HTTP {status}"

    def check_login(self) -> tuple[bool, str]:
        """Log in now (for a settings "Test" button).  (ok, message)."""
        with self._lock:
            try:
                self._login()
            except ScoringLoginError as e:
                return False, str(e)
            except (OSError, ValueError) as e:
                return False, f"can't reach the scoring system: {e}"
        return True, "logged in"

    def blank(self, reason: str) -> bool:
        """Send the configured commands (``blank_commands``, default ``blank``), logging each result."""
        commands = parse_commands(self._config.blank_commands) or ["blank"]
        all_ok = True
        for name in commands:
            ok, message = self.command(name)
            if ok:
                logger.info(f"🖥️ Field screens: sent '{name}' ({reason})")
            else:
                all_ok = False
                logger.error(f"❌ Field screens: '{name}' failed ({reason}): {message}")
        return all_ok


class MatchEndBlanker:
    """Blanks the field screens at the end of each match, on the overlay's match timer.

    ``on_screen()`` takes what ``LineupStore.update()`` returns and must be called on the asyncio
    loop; the HTTP requests run in a worker thread."""

    def __init__(self, config: MatchBoxConfig, control: ScoringControl) -> None:
        self._config: MatchBoxConfig = config
        self._control: ScoringControl = control
        self._task: asyncio.Task[None] | None = None

    def on_screen(self, screen: Screen | None) -> None:
        if not isinstance(screen, LiveMatch) or not self._config.blank_enabled:
            return
        name = screen.short_name or screen.match_name or "match"
        if screen.aborted_at is not None:
            if self._task is not None and not self._task.done():
                self.cancel()
                logger.info(f"🖥️ Match {name} aborted: end-of-match blank cancelled")
            if self._config.blank_on_abort and screen.started_at is not None:
                self._run(0.0, f"match {name} aborted")
            return
        if screen.started_at is None:
            return
        end = screen.started_at + self._config.match_duration_seconds + max(0.0, self._config.blank_delay_seconds)
        delay = max(0.0, end - time.time())
        self.cancel()
        logger.info(f"🖥️ Match {name}: field screens will blank in {delay:.2f} s")
        self._run(delay, f"match {name} over")

    def _run(self, delay: float, reason: str) -> None:
        async def run() -> None:
            try:
                await asyncio.sleep(delay)
                _ = await asyncio.to_thread(self._control.blank, reason)
            except asyncio.CancelledError:
                pass
        task = asyncio.get_running_loop().create_task(run())
        if delay > 0:
            self._task = task

    def cancel(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            _ = task.cancel()
