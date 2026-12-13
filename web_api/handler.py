"""
Extended HTTP handler with REST API routes and admin UI static file serving.
"""

from __future__ import annotations

import hmac
import json
import os
import sys
import logging
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
import socket
from socketserver import BaseServer
from typing import TYPE_CHECKING, cast, override
from urllib.parse import urlparse, parse_qs

from web_api import auth

if TYPE_CHECKING:
    from matchbox import MatchBoxCore

logger = logging.getLogger("matchbox")

_LOGIN_HTML = """<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>MatchBox Login</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 400px; margin: 80px auto; padding: 0 20px; background: #1e1e1e; color: #ddd; }}
        h1 {{ color: #fff; text-align: center; }}
        form {{ background: #272727; padding: 24px; border-radius: 12px; border: 1px solid #444; }}
        label {{ display: block; margin-bottom: 6px; font-weight: 600; }}
        input[type=password] {{ width: 100%; padding: 10px; border: 1px solid #444; border-radius: 6px; background: #363636; color: #ddd; box-sizing: border-box; font-size: 16px; }}
        input[type=password]:focus {{ outline: none; border-color: #4a9eff; }}
        button {{ width: 100%; padding: 10px; margin-top: 16px; border: none; border-radius: 6px; background: #4a9eff; color: #fff; font-weight: 600; font-size: 16px; cursor: pointer; }}
        button:hover {{ background: #6bb3ff; }}
        .error {{ color: #f44336; margin-bottom: 12px; text-align: center; }}
        .note {{ color: #bbb; margin: 0 0 14px; font-size: 14px; line-height: 1.4; }}
    </style>
</head>
<body>
    <h1>MatchBox</h1>
    <form method="POST" action="/admin/_auth">
        {error}
        <label for="password">Password</label>
        <input type="password" name="password" id="password" autofocus>
        <button type="submit">Log In</button>
    </form>
</body>
</html>"""


def get_web_admin_dir() -> Path:
    """Get path to web_admin static files directory"""
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if isinstance(meipass, str):
            return Path(meipass) / 'web_admin'
    return Path(__file__).parent.parent / 'web_admin'


def get_web_overlays_dir() -> Path:
    """Get path to web_overlays static files directory (OBS browser-source overlays)"""
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if isinstance(meipass, str):
            return Path(meipass) / 'web_overlays'
    return Path(__file__).parent.parent / 'web_overlays'


def get_web_photos_dir() -> Path:
    """Get path to web_photos static files directory (the robot photo capture page)"""
    if getattr(sys, 'frozen', False):
        meipass = getattr(sys, '_MEIPASS', None)
        if isinstance(meipass, str):
            return Path(meipass) / 'web_photos'
    return Path(__file__).parent.parent / 'web_photos'


def make_admin_handler(core: MatchBoxCore) -> type[SimpleHTTPRequestHandler]:
    """Create an HTTP handler class with REST API and admin UI support.

    Clips are served from ``core.clips_dir``, which follows the current event code.

    Args:
        core: MatchBoxCore instance for API access
    """

    class AdminHandler(SimpleHTTPRequestHandler):
        _core: MatchBoxCore = core
        _web_admin_dir: str = str(get_web_admin_dir())
        _web_photos_dir: str = str(get_web_photos_dir())
        _web_overlays_dir: str = str(get_web_overlays_dir())
        path: str

        def __init__(self, request: socket.socket, client_address: tuple[str, int], server: BaseServer) -> None:
            # The current event's folder, looked up per request so an event code change takes effect
            super().__init__(request, client_address, server, directory=str(self._core.clips_dir))

        @override
        def log_message(self, format: str, *args: object) -> None:
            message = format % args
            if "Broken pipe" not in message and "Connection reset" not in message:
                print(f"HTTP: {message}")

        @override
        def address_string(self) -> str:
            return str(self.client_address[0])

        @override
        def end_headers(self) -> None:
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')
            self.send_header('Cache-Control', 'no-cache')
            super().end_headers()

        def send_json(self, data: object, status: int = 200, headers: dict[str, str] | None = None) -> None:
            """Send a JSON response"""
            body = json.dumps(data, default=str).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            _ = self.wfile.write(body)

        def read_body(self) -> dict[str, object]:
            """Read and parse JSON request body"""
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                return {}
            body = self.rfile.read(content_length)
            return cast(dict[str, object], json.loads(body))

        def _check_auth(self) -> bool:
            """Check if the request has a valid session cookie or is from localhost tunnel."""
            # Trust requests from localhost (tunnel client proxies relay-authenticated requests)
            if self.client_address[0] == '127.0.0.1':
                return True
            return auth.check_session_cookie(self._core.config, self.headers.get('Cookie', ''))

        def _send_login_page(self, error: str = '') -> None:
            """Serve the login page."""
            error_html = f'<p class="error">{error}</p>' if error else ''
            if not auth.login_configured(self._core.config):
                error_html += ('<p class="note">No password is set yet. In MatchBox on the computer running it, '
                               'set an <b>Admin password</b> on the Remote Access tab (or open this page on that '
                               'computer, which needs no password).</p>')
            body = _LOGIN_HTML.format(error=error_html).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            _ = self.wfile.write(body)

        @staticmethod
        def _cookie_header(cookie: str) -> str:
            return f'{auth.SESSION_COOKIE}={cookie}; Path=/; Max-Age={auth.SESSION_SECONDS}; HttpOnly; SameSite=Lax'

        def _send_redirect(self, location: str, cookie: str | None = None) -> None:
            """Send a 302 redirect, optionally setting a cookie."""
            self.send_response(302)
            self.send_header('Location', location)
            if cookie:
                self.send_header('Set-Cookie', self._cookie_header(cookie))
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_OPTIONS(self) -> None:
            """Handle CORS preflight"""
            self.send_response(204)
            self.end_headers()

        @override
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            # Login page (unauthenticated)
            if path == '/admin/_login':
                self._send_login_page()
                return

            # Robot photo capture page + API: open to the local network like the clip downloads
            # (uploads can be protected with the optional photo PIN)
            if path == '/photos':
                self._send_redirect('photos/')  # relative, so it also works behind a relay prefix
                return
            if path.startswith('/photos/'):
                self._handle_photos_get(path, parse_qs(parsed.query))
                return

            # Overlays for OBS browser sources: open to the local network too (OBS may run elsewhere)
            if path == '/overlays':
                self._send_redirect('overlays/match.html')
                return
            if path.startswith('/overlays/'):
                self._handle_overlays_get(path, parse_qs(parsed.query))
                return

            # Music control URLs for Companion etc.: open to the local network (optional music PIN)
            if path.startswith('/music/api/'):
                self._handle_music_remote(path, parse_qs(parsed.query))
                return

            # Auth check for /admin/*, /api/*, and /obs-web/*
            if path.startswith('/admin') or path.startswith('/api/') or path.startswith('/obs-web'):
                if not self._check_auth():
                    self._send_redirect('/admin/_login')
                    return

            # API routes
            if path == '/api/status':
                self.send_json(self._core.get_status())
                return

            if path == '/api/photos':
                self.send_json(self._photos_payload())
                return

            if path == '/api/music':
                self.send_json(self._music_payload())
                return

            if path == '/api/rule-options':
                self.send_json(self._rule_options_payload())
                return

            if path == '/api/scoring-events':
                # Scoring Events debug page: every scoring system message after ?after=<seq>
                query = parse_qs(parsed.query)
                try:
                    after = max(0, int(query.get('after', ['0'])[0]))
                    limit = max(1, min(1000, int(query.get('limit', ['500'])[0])))
                except ValueError:
                    after, limit = 0, 500
                self.send_json(self._core.scoring_events.snapshot(after, limit))
                return

            if path == '/api/config':
                self.send_json(self._core.get_config_dict())
                return

            if path == '/api/clips':
                clips: list[dict[str, object]] = []
                for f in self._core.scan_video_files():
                    clips.append({
                        'name': f.name,
                        'size': f.stat().st_size,
                        'mtime': f.stat().st_mtime,
                    })
                self.send_json(clips)
                return

            # obs-web static files (served at root /obs-web/ for iframe)
            if path == '/obs-web' or path == '/obs-web/':
                self.path = '/obs-web/index.html'
                return self._serve_admin_static()

            if path.startswith('/obs-web/'):
                self.path = path  # Keep full path, served from web_admin dir
                return self._serve_admin_static()

            # Admin UI static files
            if path == '/admin' or path == '/admin/':
                self.path = '/index.html'
                return self._serve_admin_static()

            if path.startswith('/admin/'):
                self.path = path[6:]  # Strip /admin prefix
                return self._serve_admin_static()

            # Favicon for clips page
            if path == '/favicon.ico':
                self.path = '/favicon.ico'
                return self._serve_admin_static()

            # Robot photos live inside the clips directory but are only served through /photos/img/
            # (so the untouched originals are never exposed)
            if path.rstrip('/') == '/robot_photos' or path.startswith('/robot_photos/'):
                self.send_error(404, "File not found")
                return

            # Fall through to clip-serving with range request support
            self._serve_clip_file()

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            # Auth endpoint (unauthenticated)
            if path == '/admin/_auth':
                content_length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_length).decode('utf-8') if content_length else ''
                params = parse_qs(body)
                password = params.get('password', [''])[0]
                if auth.check_password(self._core.config, password):
                    cookie = auth.make_session_cookie(self._core.config)
                    self._send_redirect('/admin/', cookie)
                else:
                    self._send_login_page('Invalid password')
                return

            # Robot photo upload (open to the local network; optional PIN checked inside)
            if path == '/photos/api/upload':
                self._handle_photo_upload(parse_qs(parsed.query))
                return

            # Music control URLs (Companion's Generic HTTP module may POST)
            if path.startswith('/music/api/'):
                self._handle_music_remote(path, parse_qs(parsed.query))
                return

            # Auth check for /api/*
            if path.startswith('/api/'):
                if not self._check_auth():
                    self.send_json({'error': 'Unauthorized'}, 401)
                    return

            if path.startswith('/api/music/'):
                try:
                    body = cast(object, self.read_body())  # may not be an object
                except ValueError:
                    body = {}
                params = {str(k): str(v) for k, v in cast(dict[object, object], body).items()
                          if isinstance(v, (str, int, float))} if isinstance(body, dict) else {}
                self._music_command(path[len('/api/music/'):], params, 'web admin')
                return

            if path == '/api/start':
                if self._core.running:
                    self.send_json({'ok': False, 'error': 'Already running'}, 400)
                else:
                    if not self._core.config.event_code:
                        self.send_json({'ok': False, 'error': 'Event code is required'}, 400)
                        return
                    # clips_dir follows the event code; make sure the folder exists
                    self._core.clips_dir.mkdir(exist_ok=True, parents=True)
                    # Start monitoring in a background thread
                    import asyncio
                    import threading

                    def _run() -> None:
                        loop = asyncio.new_event_loop()
                        asyncio.set_event_loop(loop)
                        loop.run_until_complete(self._core.monitor_ftc_websocket())

                    t = threading.Thread(target=_run, daemon=True)
                    t.start()
                    self.send_json({'ok': True})
                return

            if path == '/api/stop':
                if self._core.running:
                    # Just set running=False; the monitor loop will exit
                    # and its finally block handles cleanup via stop_monitoring()
                    self._core.running = False
                    self._core.notify_status_change()
                    self.send_json({'ok': True})
                else:
                    self.send_json({'ok': False, 'error': 'Not running'}, 400)
                return

            if path == '/api/configure-obs':
                result = self._core.configure_obs_scenes()
                self.send_json({'ok': result})
                return

            if path == '/api/sync/start':
                try:
                    if self._core.start_sync():
                        self.send_json({'ok': True})
                    else:
                        self.send_json({'ok': False, 'error': 'Check logs for details (missing host/module or already running)'}, 400)
                except Exception as e:
                    self.send_json({'ok': False, 'error': str(e)}, 500)
                return

            if path == '/api/sync/stop':
                try:
                    self._core.stop_sync()
                    self.send_json({'ok': True})
                except Exception as e:
                    self.send_json({'ok': False, 'error': str(e)}, 500)
                return

            if path == '/api/photos/reprocess':
                try:
                    count = self._core.robot_photos.reprocess_all()
                    self.send_json({'ok': True, 'count': count})
                except Exception as e:
                    self.send_json({'ok': False, 'error': str(e)}, 500)
                return

            if path == '/api/blank':  # send the end-of-match blank commands now
                ok = self._core.blank_field_screens()
                self.send_json({'ok': ok} if ok else {'ok': False, 'error': 'not sent'})
                return

            if path == '/api/blank/test-login':
                ok, message = self._core.scoring_control.check_login()
                self.send_json({'ok': ok} if ok else {'ok': False, 'error': message})
                return

            if path == '/api/scoring-events/clear':
                self._core.scoring_events.clear()
                self.send_json({'ok': True})
                return

            if path == '/api/photos/download-model':
                import threading
                _ = threading.Thread(target=self._core.robot_photos.download_model, daemon=True).start()
                self.send_json({'ok': True})
                return

            if path == '/api/config':
                try:
                    data = self.read_body()
                    before = (self._core.config.tunnel_password, self._core.config.admin_password_hash)
                    self._core.update_config(data, 'web')  # tells the GUI and other browsers (config_changed)
                    logger.info("Configuration updated via web API")
                    headers: dict[str, str] = {}
                    if (self._core.config.tunnel_password, self._core.config.admin_password_hash) != before:
                        # A password changed, which signs everyone out: keep this browser signed in
                        headers['Set-Cookie'] = self._cookie_header(auth.make_session_cookie(self._core.config))
                    self.send_json({'ok': True}, headers=headers)
                except Exception as e:
                    logger.error(f"Error updating configuration: {e}")
                    self.send_json({'ok': False, 'error': str(e)}, 400)
                return

            if path == '/api/save-config':
                try:
                    # Import here to avoid circular imports
                    from matchbox import get_config_path
                    config_path = get_config_path()
                    with open(config_path, "w") as f:
                        json.dump(vars(self._core.config), f, indent=2)
                    logger.info(f"Configuration saved to {config_path}")
                    self.send_json({'ok': True})
                except Exception as e:
                    logger.error(f"Error saving configuration: {e}")
                    self.send_json({'ok': False, 'error': str(e)}, 500)
                return

            if path == '/api/tunnel/start':
                try:
                    if self._core.start_tunnel():
                        self.send_json({'ok': True})
                    else:
                        self.send_json({'ok': False, 'error': 'Check logs for details (missing host or already running)'}, 400)
                except Exception as e:
                    self.send_json({'ok': False, 'error': str(e)}, 500)
                return

            if path == '/api/tunnel/stop':
                try:
                    self._core.stop_tunnel()
                    self.send_json({'ok': True})
                except Exception as e:
                    self.send_json({'ok': False, 'error': str(e)}, 500)
                return

            self.send_json({'error': 'Not found'}, 404)

        def do_PUT(self) -> None:
            # Treat PUT same as POST for API
            self.do_POST()

        # ---- Rule editors (Companion mappings, music rules)

        def _rule_options_payload(self) -> dict[str, object]:
            """What the rule editors' dropdowns offer: the events, and the actions for each kind of rule."""
            from companion import BUTTON_ACTIONS
            from music import ACTION_OPTIONS
            from scoring_events import rule_event_options
            return {
                'events': rule_event_options(self._core.scoring_events.seen_types()),
                'companion_actions': [{'name': name, 'label': label} for name, label in BUTTON_ACTIONS],
                'music_actions': [{'name': name, 'label': label, 'argument': argument}
                                  for name, (label, argument) in ACTION_OPTIONS.items()],
            }

        # ---- Music

        def _music_payload(self) -> dict[str, object]:
            from music import output_devices, playback_problem
            return {
                'status': self._core.music.status(),
                'devices': output_devices(),
                'problems': self._core.music.validate(),
                'playback_problem': playback_problem(),
            }

        def _handle_music_remote(self, path: str, query: dict[str, list[str]]) -> None:
            """/music/api/<status|play|stop|pause|resume|toggle|next|volume>?playlist=...&value=...&pin=...

            Simple URLs for a Companion button (Generic HTTP module, GET or POST)."""
            params = {k: v[0] for k, v in query.items() if v}
            pin = self._core.config.music_pin
            if pin:
                given = params.get('pin') or self.headers.get('X-Music-Pin') or ''
                if not hmac.compare_digest(given.encode('utf-8'), pin.encode('utf-8')):
                    self.send_json({'ok': False, 'error': 'Wrong or missing music PIN (add ?pin=...)'}, 403)
                    return
            self._music_command(path[len('/music/api/'):].strip('/'), params, 'remote')

        def _music_command(self, action: str, params: dict[str, str], source: str) -> None:
            music = self._core.music
            action = action.strip('/').lower()
            error: str | None
            if action in ('', 'status'):
                self.send_json({'ok': True, **music.status()})
                return
            if action == 'play':
                playlist = params.get('playlist') or params.get('name') or ''
                error = music.play(playlist, source) if playlist else 'add ?playlist=<name>'
            elif action == 'stop':
                error = music.stop(source)
            elif action == 'pause':
                error = music.pause(source)
            elif action == 'resume':
                error = music.resume(source)
            elif action == 'toggle':
                error = music.resume(source) if music.status().get('state') == 'paused' else music.pause(source)
            elif action == 'next':
                error = music.next_track(source)
            elif action == 'volume':
                raw = params.get('value', params.get('volume', '')).strip()
                try:
                    value = int(raw)
                    if raw[:1] in '+-':  # relative: volume?value=+5
                        value += self._core.config.music_volume
                    error = music.set_volume(value, source)
                except ValueError:
                    error = 'add ?value=<0-100> (or +5 / -5)'
            else:
                self.send_json({'ok': False, 'error': f"unknown music action '{action}'"}, 404)
                return
            if error:
                self.send_json({**music.status(), 'ok': False, 'error': error}, 400)
            else:
                self.send_json({'ok': True, **music.status()})

        # ---- Robot photos

        def _photos_payload(self) -> dict[str, object]:
            """Everything the capture page / admin tab needs: settings, capabilities and the photo list"""
            config = self._core.config
            teams = self._core.event_teams.get()
            photos = self._core.robot_photos.list_photos()
            for photo in photos:
                photo['name'] = teams.teams.get(str(photo['team']), '')
                # Stable address of the finished photo (for overlays):
                # /photos/img/processed/<team>.png, or <team>-red.png / <team>-blue.png
                photo['url'] = f"/photos/img/processed/{photo['key']}.png" if photo.get('has_image') else None
            return {
                'enabled': config.robot_photos_enabled,
                'alliance_colors': config.robot_photo_alliance_colors,
                'event_code': config.event_code,
                'pin_required': bool(config.robot_photo_pin),
                'capabilities': self._core.robot_photos.capabilities(),
                'team_list': {'count': len(teams.teams), 'source': teams.source,
                              'problem': teams.problem, 'loading': teams.loading},
                'photos': photos,
            }

        def _handle_overlays_get(self, path: str, query: dict[str, list[str]]) -> None:
            """GET /overlays/... : overlay pages, their fonts/assets, and the match lineup JSON"""
            if path in ('/overlays/', '/overlays/match'):
                self._send_redirect('match.html')  # relative, so it also works behind a relay prefix
                return
            if path == '/overlays/biobuzz':
                self._send_redirect('biobuzz.html')
                return
            if path == '/overlays/api/match':
                # Latest match preview or result (?field=N: the latest on that field), with robot photo URLs
                from match_lineup import overlay_payload
                field: int | None = None
                try:
                    field = int(query['field'][0]) if query.get('field', [''])[0] else None
                except ValueError:
                    pass
                store = self._core.match_lineup
                screen = store.get(field)
                self.send_json(overlay_payload(screen, self._robot_photo_url, store.scores(screen)))
                return
            self.path = path[len('/overlays'):]
            self._serve_admin_static(self._web_overlays_dir)

        def _robot_photo_url(self, team: str, alliance: str) -> str | None:
            """A team's processed robot photo for an alliance, relative to /overlays/: the photo with that
            alliance's signs, else the team's single photo.  None if there is neither."""
            from robot_photos import PhotoRejected, normalize_team
            if not self._core.config.robot_photos_enabled:
                return None
            try:
                number = normalize_team(team)
            except PhotoRejected:
                return None  # e.g. test match teams "-1"
            for key in (f"{number}-{alliance}", number):
                image = self._core.robot_photos.image_path('processed', key)
                if image is not None:
                    try:
                        version = int(image.stat().st_mtime)
                    except OSError:
                        continue
                    return f"../photos/img/processed/{key}.png?v={version}"  # ?v=: a retake shows at once
            return None

        def _handle_photos_get(self, path: str, query: dict[str, list[str]]) -> None:
            """GET /photos/... : the capture page, JSON API and processed images"""
            if path == '/photos/':
                self.path = '/index.html'
                return self._serve_admin_static(self._web_photos_dir)

            if not self._core.config.robot_photos_enabled:
                self.send_json({'error': 'Robot photos are disabled'}, 503)
                return

            if path == '/photos/api/photos':
                self.send_json(self._photos_payload())
                return

            if path == '/photos/api/teams':
                self.send_json(self._core.event_teams.get().to_dict())
                return

            if path == '/photos/api/status':
                from robot_photos import PhotoRejected, normalize_color, normalize_team
                try:
                    team = normalize_team(query.get('team', [''])[0])
                    color = normalize_color(query.get('color', [''])[0])
                except PhotoRejected as e:
                    self.send_json({'error': str(e)}, 400)
                    return
                status = self._core.robot_photos.status(team, color)
                if status is None:
                    self.send_json({'error': 'No photo for that team'}, 404)
                else:
                    self.send_json(status)
                return

            if path.startswith('/photos/img/'):
                # /photos/img/<processed|thumbs>/<team>[-red|-blue].png (originals are never served)
                parts = path[len('/photos/img/'):].split('/')
                image = None
                if len(parts) == 2 and parts[1].endswith('.png'):
                    image = self._core.robot_photos.image_path(parts[0], parts[1][:-4])
                if image is None:
                    self.send_error(404, "File not found")
                    return
                try:
                    body = image.read_bytes()
                except OSError:
                    self.send_error(404, "File not found")
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'image/png')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                _ = self.wfile.write(body)
                return

            self.send_error(404, "File not found")

        def _handle_photo_upload(self, query: dict[str, list[str]]) -> None:
            """POST /photos/api/upload?team=1234[&color=red|blue] with the raw image bytes as the request body"""
            from robot_photos import MAX_UPLOAD_BYTES, PhotoRejected

            config = self._core.config
            if not config.robot_photos_enabled:
                self.send_json({'error': 'Robot photos are disabled'}, 503)
                return

            length_header = self.headers.get('Content-Length')
            try:
                length = int(length_header) if length_header is not None else -1
            except ValueError:
                length = -1
            if length <= 0:
                self.send_json({'error': 'Upload must include a photo'}, 400)
                return
            if length > MAX_UPLOAD_BYTES:
                # Swallow (a bounded amount of) the body so the phone gets this message, not a reset connection
                remaining = min(length, 4 * MAX_UPLOAD_BYTES)
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                self.send_json({'error': 'Photo is too large (30 MB maximum)'}, 413)
                return
            # Read the whole body before answering so the phone sees our reply, not a reset connection
            body = self.rfile.read(length)

            pin = config.robot_photo_pin
            if pin and not hmac.compare_digest(self.headers.get('X-Photo-Pin', '').encode(), pin.encode()):
                self.send_json({'error': 'Wrong or missing PIN'}, 401)
                return
            if len(body) != length:
                self.send_json({'error': 'Upload was interrupted, please try again'}, 400)
                return

            try:
                job = self._core.robot_photos.submit(query.get('team', [''])[0], body, query.get('color', [''])[0])
            except PhotoRejected as e:
                self.send_json({'error': str(e)}, 400)
                return
            except ImportError:
                self.send_json({'error': 'Photo processing libraries are not installed on the MatchBox computer'}, 503)
                return
            except Exception as e:
                logger.error(f"Error saving robot photo: {e}")
                self.send_json({'error': 'Could not save the photo'}, 500)
                return
            self.send_json({'ok': True, **job.to_dict()}, 202)

        def _serve_admin_static(self, base_dir: str | None = None) -> None:
            """Serve static files from the web_admin directory (or another static directory)"""
            static_dir = base_dir or self._web_admin_dir
            # Sanitize path
            rel_path = self.path.lstrip('/')
            if not rel_path:
                rel_path = 'index.html'

            file_path = os.path.join(static_dir, rel_path)
            file_path = os.path.realpath(file_path)

            # Security: ensure we stay within the static dir
            if not file_path.startswith(os.path.realpath(static_dir)):
                self.send_error(403, "Forbidden")
                return

            if not os.path.isfile(file_path):
                self.send_error(404, "File not found")
                return

            # Determine content type
            content_type = self.guess_type(file_path)
            try:
                file_size = os.path.getsize(file_path)
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(file_size))
                self.end_headers()
                with open(file_path, 'rb') as f:
                    _ = self.wfile.write(f.read())
            except Exception:
                self.send_error(500, "Internal server error")

        def _serve_clip_file(self) -> None:
            """Serve clip files with range request support (original behavior)"""
            path = self.translate_path(self.path)

            if not os.path.isfile(path):
                return super().do_GET()

            try:
                file_size = os.path.getsize(path)
            except OSError:
                self.send_error(404, "File not found")
                return

            content_type = self.guess_type(path)
            range_header = self.headers.get('Range')

            if range_header:
                try:
                    range_match = range_header.replace('bytes=', '').split('-')
                    start = int(range_match[0]) if range_match[0] else 0
                    end = int(range_match[1]) if range_match[1] else file_size - 1

                    if start >= file_size or end >= file_size or start > end:
                        self.send_error(416, "Requested Range Not Satisfiable")
                        self.send_header('Content-Range', f'bytes */{file_size}')
                        self.end_headers()
                        return

                    self.send_response(206)
                    self.send_header('Content-Type', content_type)
                    self.send_header('Content-Range', f'bytes {start}-{end}/{file_size}')
                    self.send_header('Content-Length', str(end - start + 1))
                    self.send_header('Accept-Ranges', 'bytes')
                    self.end_headers()

                    with open(path, 'rb') as f:
                        _ = f.seek(start)
                        bytes_to_send = end - start + 1
                        chunk_size = 8192
                        while bytes_to_send > 0:
                            chunk = f.read(min(chunk_size, bytes_to_send))
                            if not chunk:
                                break
                            _ = self.wfile.write(chunk)
                            bytes_to_send -= len(chunk)

                except (ValueError, IndexError):
                    self.send_response(200)
                    self.send_header('Content-Type', content_type)
                    self.send_header('Content-Length', str(file_size))
                    self.send_header('Accept-Ranges', 'bytes')
                    self.end_headers()
                    with open(path, 'rb') as f:
                        _ = self.wfile.write(f.read())
            else:
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(file_size))
                self.send_header('Accept-Ranges', 'bytes')
                self.end_headers()
                with open(path, 'rb') as f:
                    chunk_size = 8192
                    while True:
                        chunk = f.read(chunk_size)
                        if not chunk:
                            break
                        _ = self.wfile.write(chunk)

        @override
        def handle_one_request(self) -> None:
            """Handle a single HTTP request with better error handling"""
            import time
            start_time = time.time()
            try:
                super().handle_one_request()
                duration = time.time() - start_time
                if duration > 1.0:
                    print(f"Slow HTTP request took {duration:.2f}s")
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                logger.error(f"Request handling error: {e}")

    return AdminHandler
