# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MatchBox is a Python desktop application that automates OBS scene switching and match video clipping for FIRST Tech Challenge (FTC) robotics events. It connects to the FTC scoring system via WebSocket, controls OBS via WebSocket, and serves clipped match videos via HTTP with mDNS discovery.

## Commands

**Install dependencies:**
```bash
pip install -r requirements.txt
```

**Run the GUI application:**
```bash
python matchbox.py
```

**Run in CLI mode:**
```bash
python matchbox-cli.py --ftc-host <host> --event-code <code>
```

**Build standalone executables:**
```bash
python build.py
```

Note: There is no test suite.

**Type checking:**
```bash
basedpyright matchbox.py matchbox-cli.py matchbox-sync.py build.py web_api/ local_video_processor.py companion.py robot_photos.py team_list.py scoring_events.py match_lineup.py music.py rule_editor.py
```

The project uses **basedpyright** in strict mode. When writing or modifying code:
- Avoid `Any` types — use `object`, `dict[str, object]`, or `cast()` instead
- Annotate class attributes, function parameters, and return types
- Use `_ =` for intentionally unused call results
- Prefix unused variables with `_` (e.g., `_dirs`)
- Use `from __future__ import annotations` with `TYPE_CHECKING` imports to avoid circular imports at runtime

## Architecture

### Core Components

**matchbox.py** - Main application containing:
- `MatchBoxConfig` - Configuration dataclass for all settings
- `MatchBoxCore` - Application controller handling WebSocket connections, OBS control, and video processing orchestration
- `MatchBoxGUI` - Tkinter GUI with sv-ttk theming

**matchbox-cli.py** - Command-line interface alternative to the GUI

**matchbox-sync.py** - Standalone rsync daemon for syncing match clips to a remote server

**local_video_processor.py** - Video clipping engine that uses ffmpeg subprocess calls to extract match segments from OBS recordings

**companion.py** - Bitfocus Companion integration. `CompanionClient.handle_message()` is called with every message from both scoring streams (the display stream's `type`/`params`, the match event stream's `updateType`/`payload`, e.g. `MATCH_POST`; `init` replays are ignored); it queues Companion HTTP API calls (button press by `page/row/column`, custom variables) on a background thread so Companion can never block the asyncio loop. Mappings are the text setting `companion_mappings` (`SIGNAL = page/row/column`)

**music.py** - Background music. `MusicPlayer` plays one playlist at a time: playlists are the text setting `music_playlists` (`Name = folder` per line, `parse_playlists()`), rules the text setting `music_rules` (`MESSAGE = play <playlist>|stop|pause|resume|next|volume <n>`, `parse_rules()`). `handle_message()` is called with every message from both scoring streams (the display stream's `type`, the match event stream's `updateType`; backlog messages are not passed). The bundled ffmpeg decodes each track to 48 kHz s16 PCM, numpy applies volume and fades, `sounddevice` plays it (`OutputFactory`, swappable for tests), on one daemon worker driven by a `Condition` and a command generation counter. `play` of the current playlist is a no-op; each playlist keeps its order/track/position (`_PlaylistState`). Manual control: the Music tab, `/api/music[/<action>]` (authenticated, web admin) and `/music/api/<action>` (open to the local network for Companion's Generic HTTP module, optional `music_pin`). Changes call the core's `_on_music_change()`, which updates the status and Companion's `matchbox_music` variable

**rule_editor.py** / **web_admin/rule-editor.js** - The Companion mappings and music rules editors: one row per rule, a dropdown of scoring system messages (`scoring_events.RULE_EVENTS` plus every type seen, `ScoringEventLog.seen_types()`; any other type can be typed in) and a dropdown of actions (`companion.BUTTON_ACTIONS`, `music.ACTION_OPTIONS`) with what the action needs (button location, playlist, volume). The settings stay text: the editors parse it into rows and write it back, keeping lines they can't show (comments, typos) as they are. The web admin gets its lists from `/api/rule-options` and keeps the text in the hidden textareas (shown by "Edit as text")

**robot_photos.py** - Robot photo pipeline. `RobotPhotoProcessor` stores uploads under `<clips_dir>/robot_photos/` (`originals/`, `processed/<key>.png`, `thumbs/`), where a photo's key is `<team>` or, with the `robot_photo_alliance_colors` option (two photos per team), `<team>-red` / `<team>-blue` (`photo_key()`, `PHOTO_KEY_RE`; jobs, status and listing are per key). It processes them one at a time on a worker thread: EXIF rotate, background removal through `onnxruntime` (`BackgroundRemover`; models in `MODEL_SPECS` with per-model input size/normalisation; default `birefnet-512`, low-resource `u2net`; downloaded lazily to `~/.u2net`, SHA-256 pinned; memory arena off; released after 10 idle minutes), then `RobotPhotoProcessor._clean_up()`: people removal (`people_mask()`: YOLOX-S person boxes + `u2net_human_seg`, the `HELPER_SPECS`/`PEOPLE_MODELS`; skipped with a logged warning if unavailable), `keep_main_subject()` (largest blob only, plus big pieces right next to it; pure numpy run-length connected components, no OpenCV), a second model pass on a crop around the robot (`zoom_box()`), limited to near the first result (`limit_to_near()`), then crop to subject and fit onto a fixed transparent canvas. Pillow/numpy/onnxruntime are imported lazily; without the model/onnxruntime photos are still resized and flagged `bg_removed: false`. Model choices and the clean-up steps are backed by `experiments/background_removal/` (`benchmark.py` compares models; `cleanup.py` is round 3, the clean-up on real event photos)

**team_list.py** - Event team list for the photo page's team picker. `TeamDirectory.get()` merges the `robot_photo_teams` setting (`number name` per line) with a best-effort, cached, background fetch of the scoring system's `/api/v1/events/<code>/teams/` (+ `/teams/<n>/` for names; several response shapes accepted, since that API is only documented in the scoring software's Swagger page). Never blocks on the network

**scoring_events.py** - Scoring Events debug page backend. FTC Live has two undocumented WebSocket streams: the display command stream (`/stream/display/command/?code=`, `type`/`params`; MatchBox acts on it in `monitor_ftc_websocket()`) and the match event stream (`/api/v2/stream/?code=`, `updateType`/`payload`, `MATCH_LOAD/START/ABORT/COMMIT/POST`...; `record_match_event_stream()` records it, reconnecting with backoff, and hands each message to `on_message`: the core's `_on_match_event()`, which gives `MATCH_POST` to the match overlay). `ScoringEventLog` keeps every message from both (latest 1000 in memory, a per-type summary of the JSON field paths seen, and `scoring_events_<date>.jsonl` next to the log file); served at `/api/scoring-events?after=<seq>` and shown on the web admin's Scoring Events tab (`/admin/#scoring`)

**match_lineup.py** - Match overlay backend. `LineupStore.update()` takes every message from both scoring streams: a display command `SHOW_PREVIEW` (live or backlog; `params.red/blue.teams[].number/name`, `matchName`, `shortName`, `field`) becomes a `Lineup`, `SHOW_MATCH` (either stream) a `LiveMatch`, whose `started_at` is set by the first `MATCH_START` (match events) / `START_MATCH` (display) and `aborted_at` by `MATCH_ABORT` (duplicates from both streams are ignored; backlog messages only count as previews), and a match event `MATCH_POST` (`payload.redScore/blueScore/winner/shortName/field`) a `MatchResult`. A match's start is the scoring system's timestamp (`START_MATCH` `ts`, else `MATCH_START` `updateTime`) put on MatchBox's clock by `ServerClock`, which estimates the clock difference as the smallest `received - ts` of every live message (not `init` replays) in the last 5 minutes; later messages on the field (e.g. `SCORE_UPDATE`) resync a running match, and a move of 50 ms or more returns it again with `resync` set (so the overlay and the field screen blanking follow). Matches and results take their teams from that match's earlier preview (matched by short name; the last 200 previews are kept), else the latest preview on that field. The store keeps the latest of the two (the overlay's screen), overall and per field. `overlay_payload()` gives `mode` (lineup/match/results/none), `now` (MatchBox's clock, which the overlay's timer runs on), `match`, `lineup` with each team's robot photo for its alliance (`<team>-red.png` / `<team>-blue.png`, else `<team>.png`, resolved by `handler._robot_photo_url()` as URLs relative to `/overlays/`) and `results`

**field_blank.py** - Blanks the field screens when a match ends. `ScoringControl` logs in to FTC Live (form login `POST /callback/`, keeps the `FTCLIVE_SESSION`/`csrftoken` cookies, settings `scoring_username`/`scoring_password`) and POSTs control commands (`/event/<code>/control/command/<name>/`), logging in again once on a redirect to the login page, 401 or 403. `MatchEndBlanker.on_screen()` takes each `LineupStore.update()` result (via the core's `_on_overlay_screen()`): a `LiveMatch` start schedules `blank_commands` (default `blank`, e.g. `blank, video`) at `started_at + match_duration_seconds + blank_delay_seconds` (0.25), a new start replaces it, an abort cancels it (and blanks at once with `blank_on_abort`). Manual: `/api/blank`, `/api/blank/test-login` (authenticated), GUI Field Screens tab, CLI `--blank-after-match`

**web_api/** - Web server components:
- `handler.py` - HTTP request handler with REST API routes, admin UI static file serving, and session-cookie authentication
- `websocket_server.py` - WebSocket server for real-time log streaming, status updates, and OBS WebSocket proxy
- `ws_tunnel_client.py` - WebSocket tunnel client that connects to a relay server for remote access
- `auth.py` - Admin page passwords (`check_password`, `set_admin_password`) and signed session cookies

**web_admin/** - Static HTML/CSS/JS for the browser-based admin dashboard (served by `handler.py` at `/admin/`)

**web_overlays/** - OBS Browser Source overlays (served by `handler.py` at `/overlays/`, open to the local network like `/photos/`). `match.html` polls `/overlays/api/match[?field=N]` every second and re-renders (replaying its entrance animation) when the screen changes: the lineup, the match (transparent with the teams along the bottom; or with `?fullscreen=1`, the background kept, robots down each side and a large timer in the middle; a timer running from `started_at` through the periods set in the URL: 30 s autonomous, 8 s transition, 120 s teleop with its last 60 s "Flowers"), or a result (winning alliance's robots, scores, background in the winner's colour; both alliances on a tie); URL options are documented at its top. Fonts are bundled (`fonts/`, Barlow Condensed, OFL) so it works offline

`biobuzz.html` is the BioBuzz (2026-27) version: same data and URL options, black/honey look, plus FTC Live's score details: `overlay_payload()`'s `scores` (`LineupStore.scores()`: the latest `SCORE_UPDATE` / `SHOW_RESULTS` / `MATCH_COMMIT` / `MATCH_POST` body per field for the screen's match, dropped when another match or preview comes on) has `params.redScores/blueScores` (`BiobuzzScoreDetail`: `autoRobotNLeave/Park`, `teleopRobotNPark`, `auto/teleopHiveTips`, `flowersOwned`, `*Points`, `preFoulTotal`, `foulPointsCommitted` (goes to the other alliance), `swarmRP`/`pollinator1RP`/`pollinator2RP`); `scoreModel()` in the page maps it. Scores update in place; `demo=` shows sample data

**web_photos/** - Single-page phone/tablet UI for photographing robots (served by `handler.py` at `/photos/`). Uses `<input type="file" capture>` rather than `getUserMedia`, because the server is plain HTTP and browsers only allow live camera access on HTTPS

**pi-server/relay_server.py** - Relay server (designed to run on a VPS/Pi) that bridges remote browser clients to MatchBox instances via WebSocket tunneling

### Data Flow

```
FTC Scoring WebSocket → MatchBoxCore → OBS Scene Switch
                              ↓
                     Match Start Event
                              ↓
                  LocalVideoProcessor (delayed)
                              ↓
                     ffmpeg Clip Extraction
                              ↓
                   match_clips/<event_code>/
                              ↓
                   HTTP Server (mDNS: ftcvideo.local)
```

### Threading Model

- Main thread: Tkinter GUI event loop
- Background thread: asyncio event loop for WebSocket monitoring (the scoring system's display command stream, plus a task recording its match event stream)
- Web server: ThreadingHTTPServer with multi-threaded request handling
- WebSocket server: Separate daemon thread with its own asyncio event loop
- Companion: one daemon worker thread draining a queue of HTTP requests
- Music: one daemon worker thread (started on the first play) that runs an ffmpeg decoder per track and writes to the audio output
- Robot photos: one daemon worker thread processing uploads sequentially (ONNX session limited to 2 threads so OBS isn't starved)
- Team list: short-lived daemon thread refreshing the scoring system's team list (cached 5 min)
- mDNS: Separate daemon thread for Zeroconf registration

### Web Admin & Remote Access

- **Local access**: Admin UI served at `/admin/`, API at `/api/`, clip downloads at `/`
- **Remote access**: WS tunnel client connects to relay server; relay proxies HTTP/WS requests back through the tunnel
- **Authentication** (`web_api/auth.py`): HMAC-signed session cookies (`mb_session`), 24h expiry, signed with a random per-install `session_secret` mixed with both passwords (changing one logs everyone out). Two passwords: the Browser Password (`tunnel_password`, plain, shared with staff) and the admin password, set in the UI and stored only as a salted SHA-256 hash (`admin_password_salt`/`admin_password_hash`, the format the relay checks; accepted while `tunnel_allow_admin`). There is no default password. `get_config_dict()` never returns `auth.SECRET_FIELDS`, and `update_config()` takes `admin_password` / `admin_password_clear` instead. Localhost requests bypass auth (for tunnel-proxied requests).
- **Robot photos**: `/photos/` (page), `/photos/api/photos|status|teams|upload` (status and upload take `team` and an optional `color=red|blue`) and `/photos/img/<processed|thumbs>/<team>[-red|-blue].png` are open to the local network like clip downloads (uploads take the raw image as the body, with an optional `X-Photo-Pin` header when `robot_photo_pin` is set). Originals are never served, and `/robot_photos/` is blocked from the clip file server. `/api/photos`, `/api/photos/reprocess` and `/api/photos/download-model` are authenticated admin routes. The rsync sync excludes `robot_photos/`
- **WebSocket paths**: `/ws/logs` (log streaming), `/ws/status` (status updates), `/ws/obs` (OBS WebSocket proxy)

### Key Technical Details

- Uses `obs-websocket-py` for OBS control with fallback methods for older API versions
- Custom HTTP handler implements Range requests for progressive video playback
- Configuration stored as JSON (`matchbox_config.json`) with CLI args taking priority
- `scoring_enabled` / `obs_enabled` (Connection settings; CLI `--no-scoring` / `--no-obs`) let `monitor_ftc_websocket()` run without the scoring system (`_run_without_scoring_system()` idles until stopped) or without OBS (no scene switching or clips); `get_status()` reports both so the UIs can grey them out
- Version derived from git tags via setuptools-scm

### Build System

PyInstaller builds configured in `matchbox.spec`:
- Downloads platform-specific ffmpeg binaries automatically
- Produces standalone executables for Windows, macOS, and Linux
- CI/CD via GitHub Actions (`.github/workflows/pyinstaller.yml`)
