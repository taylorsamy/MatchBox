"""
Background music for MatchBox: playlists that follow the FTC scoring system, with a manual switch.

**Playlists** are folders of audio files (MP3, also M4A/AAC/FLAC/WAV/OGG/Opus), one per line in
the ``music_playlists`` setting, ``#`` starting a comment line::

    Walk-in = D:\\Music\\Walk-in
    Lunch = /Users/me/Music/Lunch
    D:\\Music\\Awards              # no name: the folder's name ("Awards") is used

Each playlist loops (in file-name order, or shuffled with ``music_shuffle``) and remembers where it
was, so switching back to it carries on with the same track from the same point.  Switching playlist,
stopping and pausing fade out over ``music_fade_seconds``.

**Rules** (``music_rules``) say what a scoring-system message does, one per line, in the same style as
the Companion mappings.  The left side is a message type from either scoring-system stream (display
commands' ``type``, e.g. ``SHOW_PREVIEW``/``SHOW_MATCH``/``START_MATCH``, or match events'
``updateType``, e.g. ``MATCH_START``/``MATCH_ABORT``/``MATCH_POST``), or MatchBox's own ``MATCH_END``
when the match timer runs out (``match_lineup.MatchEndTimer``)::

    SHOW_PREVIEW = play Walk-in
    MATCH_START = stop
    MATCH_END = play Between matches

Actions: ``play <playlist>``, ``stop``, ``pause``, ``resume``, ``next`` and ``volume <0-100>``.
``play`` of the playlist that's already playing does nothing, so repeated messages never restart it.

The **manual switch** (the Music tab, the web admin, and ``/music/api/...`` for Companion) calls the
same ``MusicPlayer`` methods.

Playback: the bundled ffmpeg decodes each file to 48 kHz stereo PCM, numpy applies the volume and
fades, and ``sounddevice`` (PortAudio) plays it, on one daemon worker thread that runs only while
something plays.  Both numpy and sounddevice are imported lazily; without sounddevice the music
controls report that playback isn't available.
"""

from __future__ import annotations

import logging
import random
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Protocol, cast, override

from local_video_processor import get_ffmpeg_path

if TYPE_CHECKING:
    from matchbox import MatchBoxConfig

logger = logging.getLogger("matchbox")

AUDIO_EXTENSIONS: frozenset[str] = frozenset({".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma"})
ACTIONS: tuple[str, ...] = ("play", "stop", "pause", "resume", "next", "volume")
# For the rule editors: action -> (description, what its argument is: "playlist", "volume" or "")
ACTION_OPTIONS: dict[str, tuple[str, str]] = {
    "play": ("Play playlist", "playlist"),
    "stop": ("Stop", ""),
    "pause": ("Pause", ""),
    "resume": ("Resume", ""),
    "next": ("Next track", ""),
    "volume": ("Set volume", "volume"),
}

SAMPLE_RATE = 48000
CHANNELS = 2
BYTES_PER_FRAME = 2 * CHANNELS  # 16-bit samples
CHUNK_FRAMES = 2400  # 50 ms: how quickly volume changes and fades react
CHUNK_BYTES = CHUNK_FRAMES * BYTES_PER_FRAME
CHUNK_SECONDS = CHUNK_FRAMES / SAMPLE_RATE
VOLUME_SMOOTHING_SECONDS = 0.3

_SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# ---- settings


@dataclass(frozen=True)
class PlaylistSetting:
    name: str
    folder: str


def parse_playlists(text: str) -> tuple[list[PlaylistSetting], list[str]]:
    """Parse the playlist setting.  Returns (playlists, errors); bad lines are skipped, not fatal."""
    playlists: list[PlaylistSetting] = []
    errors: list[str] = []
    seen: set[str] = set()
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            name, folder = (part.strip() for part in line.split("=", 1))
        else:
            name, folder = "", line
        folder = folder.strip().strip('"').strip("'").strip()
        if not folder:
            errors.append(f"Line {number}: no folder given (use Name = folder)")
            continue
        if not name:
            name = Path(folder).name or folder
        if name.casefold() in seen:
            errors.append(f"Line {number}: there's already a playlist called '{name}'")
            continue
        seen.add(name.casefold())
        playlists.append(PlaylistSetting(name, folder))
    return playlists, errors


@dataclass(frozen=True)
class MusicAction:
    action: str  # one of ACTIONS
    argument: str = ""  # playlist name for play, 0-100 for volume

    @override
    def __str__(self) -> str:
        return f"{self.action} {self.argument}".strip()


Rules = dict[str, list[MusicAction]]


def parse_action(text: str) -> MusicAction | str:
    """``play Lunch`` -> MusicAction; a str is an error message."""
    words = text.strip().split(None, 1)
    if not words:
        return "no action given"
    verb = words[0].lower()
    argument = words[1].strip() if len(words) > 1 else ""
    if verb not in ACTIONS:
        return f"'{words[0]}' is not an action (use {', '.join(ACTIONS)})"
    if verb == "play" and not argument:
        return "play needs a playlist name (play Walk-in)"
    if verb == "volume":
        try:
            value = int(argument)
        except ValueError:
            return "volume needs a number from 0 to 100 (volume 60)"
        if not 0 <= value <= 100:
            return "volume needs a number from 0 to 100 (volume 60)"
        argument = str(value)
    elif verb != "play" and argument:
        return f"{verb} doesn't take anything after it"
    return MusicAction(verb, argument)


def parse_rules(text: str) -> tuple[Rules, list[str]]:
    """Parse the rules setting (``EVENT = action``).  Returns (rules, errors); bad lines are skipped."""
    rules: Rules = {}
    errors: list[str] = []
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        event, sep, rest = line.partition("=")
        event = event.strip().upper()
        if not sep or not event or not event.replace("_", "").isalnum():
            errors.append(f"Line {number}: expected EVENT = action (e.g. SHOW_PREVIEW = play Walk-in)")
            continue
        action = parse_action(rest)
        if isinstance(action, str):
            errors.append(f"Line {number}: {action}")
            continue
        rules.setdefault(event, []).append(action)
    return rules, errors


def find_tracks(folder: Path) -> list[Path]:
    """Audio files in a folder and its subfolders, in name order (hidden files such as macOS ``._x.mp3`` skipped)."""
    tracks = [
        path for path in folder.rglob("*")
        if path.suffix.lower() in AUDIO_EXTENSIONS
        and not any(part.startswith(".") for part in path.relative_to(folder).parts)
        and path.is_file()
    ]
    return sorted(tracks, key=lambda p: str(p.relative_to(folder)).casefold())


def volume_gain(volume: int) -> float:
    """0-100 volume -> amplitude factor (squared, so the slider feels even)."""
    return (max(0, min(100, volume)) / 100.0) ** 2


# ---- audio output


class AudioOutput(Protocol):
    def write(self, data: bytes) -> None: ...
    def close(self) -> None: ...


OutputFactory = Callable[[str], AudioOutput]


def output_devices() -> list[str]:
    """Names of the audio outputs (for the settings), or [] when sounddevice isn't available."""
    try:
        import sounddevice
        devices = cast(list[dict[str, object]], sounddevice.query_devices())
    except Exception:
        return []
    names: list[str] = []
    for device in devices:
        channels = device.get("max_output_channels")
        name = device.get("name")
        if isinstance(channels, int) and channels > 0 and isinstance(name, str) and name not in names:
            names.append(name)
    return names


def playback_problem() -> str | None:
    """Why music can't play on this computer, or None."""
    try:
        import sounddevice
        _ = sounddevice.get_portaudio_version()
    except Exception as e:
        return f"audio playback isn't available ({e}); install it with: pip install sounddevice"
    return None


class _SoundDeviceOutput:
    def __init__(self, device: str) -> None:
        import sounddevice
        self._stream: sounddevice.RawOutputStream = sounddevice.RawOutputStream(
            samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16",
            device=self._resolve(device), latency="high",  # a bigger buffer rides out a busy computer
        )
        self._stream.start()

    @staticmethod
    def _resolve(setting: str) -> str | None:
        setting = setting.strip()
        if not setting:
            return None  # the system's default output
        names = output_devices()
        for name in names:
            if name == setting:
                return name
        for name in names:
            if setting.casefold() in name.casefold():
                return name
        raise ValueError(f"no audio output called '{setting}' (outputs: {', '.join(names) or 'none found'})")

    def write(self, data: bytes) -> None:
        _ = self._stream.write(data)

    def close(self) -> None:
        try:
            self._stream.stop()
        finally:
            self._stream.close()


def sounddevice_output(device: str) -> AudioOutput:
    return _SoundDeviceOutput(device)


class _Decoder:
    """One track decoded by ffmpeg to raw 48 kHz stereo 16-bit PCM."""

    def __init__(self, path: Path, start_seconds: float) -> None:
        cmd = [get_ffmpeg_path("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error"]
        if start_seconds > 0:
            cmd += ["-ss", f"{start_seconds:.2f}"]
        cmd += ["-i", str(path), "-vn", "-map", "0:a:0", "-f", "s16le", "-acodec", "pcm_s16le",
                "-ac", str(CHANNELS), "-ar", str(SAMPLE_RATE), "-"]
        self._process: subprocess.Popen[bytes] = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=_SUBPROCESS_FLAGS,
        )

    def read(self) -> bytes:
        stdout = self._process.stdout
        if stdout is None:
            return b""
        data = cast(bytes, stdout.read(CHUNK_BYTES))
        return data[: len(data) - len(data) % BYTES_PER_FRAME]

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
        try:
            _ = self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        if self._process.stdout is not None:
            self._process.stdout.close()


# ---- the player


@dataclass
class _PlaylistState:
    order: list[Path]
    index: int = 0
    position: float = 0.0  # seconds into order[index]


class MusicPlayer:
    """Plays one playlist at a time.  Every method is safe to call from any thread and returns quickly."""

    def __init__(self, config: MatchBoxConfig, output_factory: OutputFactory | None = None) -> None:
        self._config: MatchBoxConfig = config
        self._output_factory: OutputFactory = output_factory or sounddevice_output
        self._cond: threading.Condition = threading.Condition()
        self._thread: threading.Thread | None = None
        self._shutdown: bool = False
        # What should happen (set by commands, carried out by the worker)
        self._wanted: str | None = None  # playlist name, None = stopped
        self._paused: bool = False
        self._skip: bool = False
        self._generation: int = 0  # bumped by every command the worker must react to
        # What is happening (set by the worker)
        self._states: dict[str, _PlaylistState] = {}
        self._track: Path | None = None
        self._track_playlist: str | None = None  # the playlist _track belongs to
        self._track_number: int = 0
        self._track_count: int = 0
        self._position: float = 0.0
        self._error: str = ""
        self._last_action: str = ""
        self._listeners: list[Callable[[], None]] = []
        self._parsed_rules_text: str | None = None
        self._parsed_rules: Rules = {}

    # ---- commands

    def playlists(self) -> list[PlaylistSetting]:
        return parse_playlists(self._config.music_playlists)[0]

    def play(self, name: str, source: str = "manual") -> str | None:
        """Start (or carry on with) a playlist.  Returns an error message, or None."""
        problem = self._check_can_play()
        if problem:
            return problem
        playlist = self._find_playlist(name)
        if playlist is None:
            names = ", ".join(p.name for p in self.playlists()) or "none set up"
            return f"there's no playlist called '{name}' (playlists: {names})"
        with self._cond:
            if self._wanted == playlist.name and not self._paused:
                return None  # already playing: don't restart it
            self._wanted = playlist.name
            self._paused = False
            self._error = ""
            self._command(f"{source}: play {playlist.name}")
        self._ensure_thread()
        return None

    def stop(self, source: str = "manual") -> str | None:
        with self._cond:
            if self._wanted is None:
                return None
            self._wanted = None
            self._paused = False
            self._command(f"{source}: stop")
        return None

    def pause(self, source: str = "manual") -> str | None:
        with self._cond:
            if self._wanted is None or self._paused:
                return None
            self._paused = True
            self._command(f"{source}: pause")
        return None

    def resume(self, source: str = "manual") -> str | None:
        problem = self._check_can_play()
        if problem:
            return problem
        with self._cond:
            if self._wanted is None:
                return "nothing to resume: no playlist is playing"
            if not self._paused:
                return None
            self._paused = False
            self._command(f"{source}: resume")
        self._ensure_thread()
        return None

    def next_track(self, source: str = "manual") -> str | None:
        with self._cond:
            if self._wanted is None:
                return "no playlist is playing"
            self._skip = True
            self._paused = False
            self._command(f"{source}: next track")
        self._ensure_thread()
        return None

    def set_volume(self, volume: int, source: str = "manual") -> str | None:
        volume = max(0, min(100, int(volume)))
        self._config.music_volume = volume
        with self._cond:
            self._last_action = f"{source}: volume {volume}"
        # A dragged slider sends many changes: log the ones from rules and Companion only
        (logger.debug if source in ("manual", "web admin") else logger.info)(f"🎵 Music volume {volume} ({source})")
        self._notify()
        return None

    def run_action(self, action: MusicAction, source: str = "manual") -> str | None:
        if action.action == "play":
            return self.play(action.argument, source)
        if action.action == "stop":
            return self.stop(source)
        if action.action == "pause":
            return self.pause(source)
        if action.action == "resume":
            return self.resume(source)
        if action.action == "next":
            return self.next_track(source)
        if action.action == "volume":
            return self.set_volume(int(action.argument), source)
        return f"unknown action '{action.action}'"

    def handle_message(self, message: object) -> None:
        """Called with every parsed message from both scoring-system streams.  Never raises, never blocks."""
        try:
            if not self._config.music_enabled or not isinstance(message, dict):
                return
            data = cast(dict[str, object], message)
            raw_type = data.get("type") or data.get("updateType")
            if not isinstance(raw_type, str) or not raw_type:
                return
            event = raw_type.upper()
            for action in self._rules().get(event, []):
                error = self.run_action(action, source=event)
                if error:
                    logger.warning(f"🎵 Music rule '{event} = {action}': {error}")
        except Exception as e:
            logger.error(f"Music: unexpected error handling message: {e}")

    def validate(self) -> list[str]:
        """Problems with the current settings (for the UI and the log)."""
        playlists, errors = parse_playlists(self._config.music_playlists)
        errors = [f"Playlists, {e}" for e in errors]
        for playlist in playlists:
            folder = Path(playlist.folder).expanduser()
            if not folder.is_dir():
                errors.append(f"Playlist '{playlist.name}': folder not found ({playlist.folder})")
        rules, rule_errors = parse_rules(self._config.music_rules)
        errors += [f"Rules, {e}" for e in rule_errors]
        for event, actions in rules.items():
            for action in actions:
                if action.action == "play" and self._find_playlist(action.argument) is None:
                    errors.append(f"Rule '{event} = {action}': there's no playlist called '{action.argument}'")
        return errors

    def add_listener(self, callback: Callable[[], None]) -> None:
        """``callback()`` runs (on any thread) when what's playing changes."""
        self._listeners.append(callback)

    def status(self) -> dict[str, object]:
        with self._cond:
            state = "stopped" if self._wanted is None else "paused" if self._paused else "playing"
            track = self._track if self._wanted is not None and self._track_playlist == self._wanted else None
            return {
                "enabled": self._config.music_enabled,
                "state": state,
                "playlist": self._wanted,
                "track": track.stem if track else None,
                "track_number": self._track_number if track else 0,
                "track_count": self._track_count if track else 0,
                "position": round(self._position, 1) if track else 0.0,
                "volume": self._config.music_volume,
                "error": self._error,
                "last_action": self._last_action,
                "playlists": [p.name for p in self.playlists()],
            }

    def shutdown(self) -> None:
        with self._cond:
            self._shutdown = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=3)

    # ---- internals

    def _check_can_play(self) -> str | None:
        if not self._config.music_enabled:
            return "music is turned off (Music settings)"
        return None

    def _find_playlist(self, name: str) -> PlaylistSetting | None:
        wanted = name.strip().casefold()
        for playlist in self.playlists():
            if playlist.name.casefold() == wanted:
                return playlist
        return None

    def _rules(self) -> Rules:
        text = self._config.music_rules
        if text != self._parsed_rules_text:
            self._parsed_rules, errors = parse_rules(text)
            self._parsed_rules_text = text
            for error in errors:
                logger.warning(f"Music rule: {error}")
        return self._parsed_rules

    def _command(self, description: str) -> None:
        """Record a command (caller holds the lock) and wake the worker."""
        self._generation += 1
        self._last_action = description
        self._cond.notify_all()
        logger.info(f"🎵 Music {description}")
        threading.Thread(target=self._notify, daemon=True).start()  # not under the lock

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception as e:
                logger.debug(f"Music listener failed: {e}")

    def _ensure_thread(self) -> None:
        with self._cond:
            if self._thread is None or not self._thread.is_alive():
                self._shutdown = False
                self._thread = threading.Thread(target=self._run, name="music", daemon=True)
                self._thread.start()

    def _fail(self, message: str) -> None:
        """Stop with an error the UIs show."""
        logger.error(f"🎵 Music stopped: {message}")
        with self._cond:
            self._error = message
            self._wanted = None
            self._paused = False
            self._generation += 1
        self._notify()

    def _state_for(self, name: str, tracks: list[Path]) -> _PlaylistState:
        """This playlist's play order and place, rebuilt (keeping the current track) if its files changed."""
        key = name.casefold()
        state = self._states.get(key)
        if state is not None and set(state.order) == set(tracks):
            return state
        order = list(tracks)
        if self._config.music_shuffle:
            random.shuffle(order)
        new_state = _PlaylistState(order)
        if state is not None and state.order:
            current = state.order[min(state.index, len(state.order) - 1)]
            if current in order:
                new_state.index = order.index(current)
                new_state.position = state.position
        self._states[key] = new_state
        return new_state

    @staticmethod
    def _advance(state: _PlaylistState, shuffle: bool) -> None:
        state.index += 1
        state.position = 0.0
        if state.index >= len(state.order):
            state.index = 0
            if shuffle and len(state.order) > 1:
                last = state.order[-1]
                random.shuffle(state.order)
                if state.order[0] == last:  # don't play the same track twice in a row
                    state.order.append(state.order.pop(0))

    def _run(self) -> None:
        output: AudioOutput | None = None
        output_device = ""
        fade_in = True
        failures = 0
        try:
            while True:
                with self._cond:
                    if (self._wanted is None or self._paused) and output is not None:
                        output.close()  # release the sound card while silent
                        output = None
                    while not self._shutdown and (self._wanted is None or self._paused):
                        fade_in = True
                        failures = 0
                        _ = self._cond.wait()
                    if self._shutdown:
                        return
                    name = self._wanted
                    generation = self._generation
                    if name is None:
                        continue

                playlist = self._find_playlist(name)
                if playlist is None:
                    self._fail(f"the playlist '{name}' was removed from the settings")
                    continue
                folder = Path(playlist.folder).expanduser()
                tracks = find_tracks(folder) if folder.is_dir() else []
                if not tracks:
                    problem = "folder not found" if not folder.is_dir() else "no audio files in it"
                    self._fail(f"playlist '{name}': {problem} ({playlist.folder})")
                    continue

                with self._cond:
                    if generation != self._generation:
                        continue  # changed while scanning: look again
                    state = self._state_for(name, tracks)
                    if self._skip:
                        self._skip = False
                        self._advance(state, self._config.music_shuffle)
                    track = state.order[state.index]
                    start = state.position if state.position > 1.0 else 0.0
                    self._track, self._track_number, self._track_count = track, state.index + 1, len(state.order)
                    self._track_playlist = name
                    self._position = start

                device = self._config.music_output_device
                if output is not None and device != output_device:
                    output.close()
                    output = None
                if output is None:
                    try:
                        output = self._output_factory(device)
                        output_device = device
                    except Exception as e:
                        self._fail(f"can't open the audio output: {e}")
                        continue

                logger.info(f"🎵 Now playing: {name} - {track.stem} ({state.index + 1}/{len(state.order)})")
                self._notify()
                try:
                    finished, played_any = self._play_track(output, output_device, track, start, generation, fade_in)
                except FileNotFoundError:
                    self._fail("ffmpeg not found (it decodes the music)")
                    continue
                except Exception as e:
                    try:
                        output.close()
                    except Exception:
                        pass
                    output = None
                    self._fail(f"playback error: {e}")
                    continue

                with self._cond:
                    if finished:
                        if played_any:
                            failures = 0
                        else:
                            failures += 1
                            logger.warning(f"🎵 Couldn't play {track.name}, skipping it")
                        self._advance(state, self._config.music_shuffle)
                        self._skip = False  # it ended while fading out for "next": that's the skip done
                        fade_in = False  # tracks follow each other without a fade
                    else:
                        state.position = self._position
                        fade_in = True
                if failures and failures >= len(state.order):
                    self._fail(f"playlist '{name}': none of its files could be played")
        finally:
            if output is not None:
                try:
                    output.close()
                except Exception:
                    pass

    def _play_track(self, output: AudioOutput, device: str, track: Path, start: float, generation: int,
                    fade_in: bool) -> tuple[bool, bool]:
        """Play until the track ends -> (True, played_any), or until told to change -> (False, True) after fading out."""
        import numpy as np

        decoder = _Decoder(track, start)
        frames = 0
        env = 0.0 if fade_in else 1.0
        volume = volume_gain(self._config.music_volume)
        try:
            while True:
                with self._cond:
                    if not self._config.music_enabled and self._wanted is not None:
                        self._wanted = None  # turned off in the settings
                        self._generation += 1
                        self._last_action = "music turned off"
                    leaving = (generation != self._generation or self._shutdown
                               or self._config.music_output_device != device)
                fade_seconds = max(0.0, float(self._config.music_fade_seconds))
                if self._shutdown:
                    fade_seconds = min(fade_seconds, 0.5)
                env_step = 1.0 if fade_seconds <= 0 else CHUNK_SECONDS / fade_seconds
                if leaving and env <= 0.0:
                    return False, True
                data = decoder.read()
                if not data:
                    return True, frames > 0
                samples = np.frombuffer(data, dtype=np.int16).reshape(-1, CHANNELS).astype(np.float32)
                count = samples.shape[0]
                new_env = max(0.0, env - env_step) if leaving else min(1.0, env + env_step)
                target_volume = volume_gain(self._config.music_volume)
                new_volume = volume + (target_volume - volume) * min(1.0, CHUNK_SECONDS / VOLUME_SMOOTHING_SECONDS)
                gain = np.linspace(env * volume, new_env * new_volume, count, endpoint=False, dtype=np.float32)
                env, volume = new_env, new_volume
                out = np.clip(samples * gain[:, None], -32768, 32767).astype(np.int16)
                output.write(out.tobytes())
                frames += count
                with self._cond:
                    self._position = start + frames / SAMPLE_RATE
        finally:
            decoder.close()
