"""Record this computer's audio during followed Zoom meetings you attend, for a note afterwards.

Nothing joins the meeting. While Zoom has a call open on this computer and the calendar says a
followed meeting you accepted is on, znote records with ffmpeg two things: the speaker or headset
Zoom plays to (everyone else, right channel) and the microphone Zoom uses (you, left channel),
in one Ogg Opus file. When the call ends, the file moves to that meeting's inbox folder, and the
next `znote run` transcribes it with Whisper and writes the note as usual.

Only series with `record = true` are recorded. Nobody in the meeting sees a recording notice,
so you tell the group yourself. The desktop notice at the start says so.

znote cannot see which Zoom meeting you are in. It records any Zoom call that is open during
the time of a followed meeting you accepted.

decide() and due() hold the rules and touch nothing. The rest is the thin layer that asks
PipeWire for Zoom's streams, runs ffmpeg and moves files.
"""

from __future__ import annotations

import json
import shutil
import signal
import sqlite3
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config as config_module
from .config import Config
from .pipeline import drop_folder, is_active, skip_reason
from .state import State, from_iso, iso

DEFAULT_SPEAKER = "@DEFAULT_MONITOR@"  # what this computer plays, when Zoom's own output cannot be found
DEFAULT_MICROPHONE = "@DEFAULT_SOURCE@"
QUICK_FAILURE_SECONDS = 5  # ffmpeg that dies this soon after starting failed to start
QUICK_FAILURES_ALLOWED = 3  # then znote stops trying for that meeting and says why
SMALLEST_RECORDING = 2048  # bytes. Anything smaller holds no speech and is deleted.
TELL_THE_GROUP = "I'm recording the audio on my computer for my notes. Tell me if you'd rather I didn't."

Run = Callable[[list[str]], str]  # runs a command and returns what it printed


@dataclass(frozen=True)
class Window:
    """A followed meeting that may be recorded."""

    key: str
    short: str
    series: str
    subject: str
    start: datetime  # scheduled start
    end: datetime  # scheduled end


@dataclass(frozen=True)
class Call:
    """Zoom's call audio on this computer, as PipeWire names it."""

    speaker: str  # the source to record everyone else from: the monitor of the output Zoom plays to
    microphone: str  # the source Zoom records you from


@dataclass
class Recording:
    """One recording in progress."""

    window: Window
    started: datetime
    part: Path  # the file ffmpeg writes. It gets its final name only when it is handed over.
    process: subprocess.Popen | None = None
    quiet_since: datetime | None = None  # when Zoom's call audio disappeared, if it has
    failures: int = 0


@dataclass
class Watcher:
    """What the watch loop remembers between checks."""

    current: Recording | None = None
    failures: dict[str, int] = field(default_factory=dict)  # quick ffmpeg failures per meeting
    given_up: set[str] = field(default_factory=set)  # meetings znote stopped trying to record


# ---- the rules -------------------------------------------------------------------------------


def holds(cfg: Config, window: Window, now: datetime) -> bool:
    """True while recording may run for this meeting: from a little before the start to a while after the end."""
    return window.start - timedelta(minutes=cfg.recorder_early_minutes) <= now <= window.end + timedelta(minutes=cfg.recorder_late_minutes)


def due(cfg: Config, rows: Iterable[Mapping], now: datetime) -> list[Window]:
    """Followed meetings with `record = true`, accepted, whose recording time holds `now`. Earliest first."""
    recordable = {s.name for s in cfg.series if s.record and s.enabled}
    found = []
    for row in rows:
        if row["series"] not in recordable or not is_active(cfg, row) or skip_reason(cfg, row):  # type: ignore[arg-type]
            continue
        window = Window(row["key"], row["short"], row["series"], row["subject"], from_iso(row["start_utc"]), from_iso(row["end_utc"]))
        if holds(cfg, window, now):
            found.append(window)
    return sorted(found, key=lambda w: w.start)


def decide(cfg: Config, now: datetime, windows: list[Window], call: Call | None, current: Recording | None, stopped: set[str]) -> tuple[str, Window | None]:
    """("start", window), ("stop", None), ("keep", None) or ("wait", None).

    `stopped` holds the short IDs of meetings you stopped by hand or znote gave up on. They are
    not started again. A recording starts from a little before the scheduled start until the
    scheduled end, and keeps going while the call lasts, up to `late_minutes` after the end.
    """
    if current is None:
        # A new recording starts only before the scheduled end. After it, a call is kept going
        # but not started: you may have moved on to another Zoom call.
        ready = [w for w in windows if w.short not in stopped and now < w.end]
        if call is not None and ready:
            return "start", ready[0]
        return "wait", None
    late = current.window.end + timedelta(minutes=cfg.recorder_late_minutes)
    quiet = current.quiet_since is not None and now - current.quiet_since >= timedelta(seconds=cfg.recorder_stop_after_seconds)
    too_long = now - current.started >= timedelta(hours=cfg.recorder_max_hours)
    # back to back: the next followed meeting has started and this one is over, even if Zoom never closed
    next_one = now >= current.window.end and any(w.key != current.window.key and w.start <= now for w in windows)
    if current.window.short in stopped or now >= late or quiet or too_long or next_one:
        return "stop", None
    return "keep", None


# ---- PipeWire: is Zoom in a call, and where does its audio go ---------------------------------


def _run(command: list[str]) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _listed(run: Run, what: str) -> list[dict]:
    """`pactl -f json list <what>`, or [] when it cannot be read."""
    try:
        data = json.loads(run(["pactl", "-f", "json", "list", what]) or "[]")
    except ValueError:
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _is_zoom(item: dict) -> bool:
    props = item.get("properties") or {}
    names = " ".join(str(props.get(key, "")) for key in ("application.process.binary", "application.name", "application.id", "node.name"))
    return "zoom" in names.lower()


def find_call(run: Run = _run) -> Call | None:
    """Zoom's call audio on this computer, or None when Zoom plays nothing and records nothing.

    Zoom opens a playback and a recording stream for the length of a call. The recording uses
    the devices those streams use, so a headset Zoom was set to is the one recorded.
    """
    playing = [item for item in _listed(run, "sink-inputs") if _is_zoom(item)]
    hearing = [item for item in _listed(run, "source-outputs") if _is_zoom(item)]
    if not playing and not hearing:
        return None
    sinks = {item.get("index"): item for item in _listed(run, "sinks")}
    sources = {item.get("index"): item for item in _listed(run, "sources")}
    monitors = [sinks[i.get("sink")].get("monitor_source") for i in playing if i.get("sink") in sinks]
    microphones = [sources[i.get("source")].get("name") for i in hearing if i.get("source") in sources]
    microphones = [m for m in microphones if m and not str(m).endswith(".monitor")]  # not the "share sound" capture
    speaker = next((str(m) for m in monitors if m), DEFAULT_SPEAKER)
    return Call(speaker=speaker, microphone=str(microphones[0]) if microphones else DEFAULT_MICROPHONE)


# ---- ffmpeg and files ------------------------------------------------------------------------


def record_command(part: Path, call: Call) -> list[str]:
    """ffmpeg arguments: you on the left channel, everyone else on the right, Ogg Opus at 48 kb/s."""
    graph = "[0:a]aformat=channel_layouts=mono[you];[1:a]aformat=channel_layouts=mono[others];[you][others]amerge=inputs=2[both]"
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "pulse", "-name", "znote", "-i", call.microphone,
        "-f", "pulse", "-name", "znote", "-i", call.speaker,
        "-filter_complex", graph, "-map", "[both]",
        "-c:a", "libopus", "-b:a", "48k", "-f", "ogg", str(part),
    ]  # fmt: skip


def staging(cfg: Config) -> Path:
    """Where recordings are written until they are handed over. Inside the private state folder."""
    return cfg.state_dir / "recorder"


def _sidecar(part: Path) -> Path:
    return part.with_name(part.name.removesuffix(".ogg.part") + ".json")


def begin(cfg: Config, window: Window, call: Call, now: datetime, popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> Recording:
    """Start ffmpeg for this meeting. What it is for is written next to the file, so a crash loses nothing."""
    folder = staging(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    stamp = now.astimezone(cfg.tz).strftime("%Y-%m-%d %H.%M.%S")
    part = folder / f"{window.short} {stamp}.ogg.part"
    about = {"key": window.key, "short": window.short, "series": window.series, "subject": window.subject,
             "start_utc": iso(window.start), "end_utc": iso(window.end), "started_utc": iso(now)}  # fmt: skip
    _sidecar(part).write_text(json.dumps(about))
    with open(folder / "ffmpeg.log", "a", encoding="utf-8") as log:
        process = popen(record_command(part, call), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
    (folder / "current.json").write_text(json.dumps(about))
    return Recording(window=window, started=now, part=part, process=process)


def finish(process: subprocess.Popen | None) -> None:
    """Let ffmpeg write the end of the file ("q"), and make sure it is gone."""
    if process is None or process.poll() is not None:
        return
    try:
        process.communicate(b"q", timeout=15)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def hand_over(cfg: Config, part: Path) -> Path | None:
    """Move a finished recording into its meeting's inbox folder, where `znote run` picks it up.

    Returns the new path, or None when there was nothing worth keeping.
    """
    about_path = _sidecar(part)
    try:
        about = json.loads(about_path.read_text())
    except (OSError, ValueError):
        return None  # not ours, or already handed over
    if not part.exists() or part.stat().st_size < SMALLEST_RECORDING:
        part.unlink(missing_ok=True)
        about_path.unlink(missing_ok=True)
        return None
    folder = drop_folder(cfg, about)
    folder.mkdir(parents=True, exist_ok=True)
    started = from_iso(about["started_utc"]).astimezone(cfg.tz)
    target = folder / f"znote recording {started:%H.%M.%S}.ogg"
    shutil.move(str(part), str(target))
    about_path.unlink(missing_ok=True)
    return target


def leftovers(cfg: Config) -> list[Path]:
    """Recordings a crash or a shutdown left behind. They are handed over when the watcher starts."""
    folder = staging(cfg)
    return sorted(folder.glob("*.ogg.part")) if folder.is_dir() else []


def stop_requests(cfg: Config, now: datetime) -> set[str]:
    """Short IDs of meetings you stopped with `znote record stop`. A request is forgotten after a day."""
    found = set()
    folder = staging(cfg)
    for path in folder.glob("stop-*") if folder.is_dir() else []:
        try:
            asked = from_iso(path.read_text().strip())
        except (OSError, ValueError):
            asked = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if now - asked > timedelta(days=1):
            path.unlink(missing_ok=True)
        else:
            found.add(path.name.removeprefix("stop-"))
    return found


def request_stop(cfg: Config, now: datetime) -> str | None:
    """Ask the watcher to stop the recording in progress. Returns its series, or None when nothing is recording."""
    current = staging(cfg) / "current.json"
    try:
        about = json.loads(current.read_text())
    except (OSError, ValueError):
        return None
    (staging(cfg) / f"stop-{about['short']}").write_text(iso(now))
    return str(about["series"])


def notify(title: str, body: str) -> None:
    """A desktop notice. Skipped when notify-send is not installed."""
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-a", "znote", title, body], check=False, timeout=10, capture_output=True)


# ---- the watch loop --------------------------------------------------------------------------


def _windows(cfg: Config, now: datetime) -> list[Window] | None:
    """Recordable meetings now, read without the run lock. None when the state cannot be read right now."""
    try:
        with State(cfg.state_dir, lock=False) as state:
            near = state.occurrences("start_utc <= ? AND end_utc >= ?", (iso(now + timedelta(hours=3)), iso(now - timedelta(hours=6))))
            return due(cfg, near, now)
    except sqlite3.Error:
        return None


def step(cfg: Config, now: datetime, seen: Watcher, call: Call | None, windows: list[Window], popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> str:
    """One check: start, keep or stop. Returns what happened, for the log."""
    current = seen.current
    if current is not None:
        if current.process is not None and current.process.poll() is not None:  # ffmpeg ended by itself
            quick = (now - current.started).total_seconds() < QUICK_FAILURE_SECONDS
            hand_over(cfg, current.part)
            seen.current = None
            if quick:
                seen.failures[current.window.short] = seen.failures.get(current.window.short, 0) + 1
                if seen.failures[current.window.short] >= QUICK_FAILURES_ALLOWED:
                    seen.given_up.add(current.window.short)
                    notify(f"znote could not record {current.window.series}", f"ffmpeg stopped right away {QUICK_FAILURES_ALLOWED} times. See {staging(cfg) / 'ffmpeg.log'}.")
                    return f"gave up on {current.window.short}"
            return f"ffmpeg ended for {current.window.short}"
        current.quiet_since = None if call is not None else (current.quiet_since or now)
    stopped = stop_requests(cfg, now) | seen.given_up
    action, window = decide(cfg, now, windows, call, current, stopped)
    if action == "start" and window is not None and call is not None:
        seen.current = begin(cfg, window, call, now, popen)
        notify(f"znote is recording {window.series}", f"Only on this computer. No one in the meeting sees a notice, so tell the group, for example in the chat: \"{TELL_THE_GROUP}\" To stop: znote record stop")
        return f"started {window.short}"
    if action == "stop" and current is not None:
        finish(current.process)
        moved = hand_over(cfg, current.part)
        seen.current = None
        (staging(cfg) / "current.json").unlink(missing_ok=True)
        notify(f"znote stopped recording {current.window.series}", "The note follows after the meeting." if moved else "Nothing was recorded.")
        return f"stopped {current.window.short}"
    return action


def watch(config_path: Path, *, check_seconds: float = 10, clock: Callable[[], datetime] | None = None, run: Run = _run, rounds: int | None = None) -> None:
    """Check every few seconds until stopped. A shutdown or `znote record off` finishes the file first."""
    stopping = []
    signal.signal(signal.SIGTERM, lambda *_: stopping.append(True))
    signal.signal(signal.SIGINT, lambda *_: stopping.append(True))
    now = clock or (lambda: datetime.now(timezone.utc))
    cfg = config_module.load(config_path)
    for part in leftovers(cfg):
        hand_over(cfg, part)
    (staging(cfg) / "current.json").unlink(missing_ok=True)
    seen = Watcher()
    done = 0
    while not stopping and (rounds is None or done < rounds):
        try:
            cfg = config_module.load(config_path)  # `znote record add` takes effect without a restart
        except config_module.ConfigError as err:
            print(f"Config not read, kept the last one: {err}", flush=True)
        windows = _windows(cfg, now())
        if windows is not None:
            what = step(cfg, now(), seen, find_call(run), windows)
            if what not in ("wait", "keep"):
                print(what, flush=True)
        done += 1
        time.sleep(check_seconds if rounds is None else 0)
    if seen.current is not None:
        finish(seen.current.process)
        hand_over(cfg, seen.current.part)
        (staging(cfg) / "current.json").unlink(missing_ok=True)
