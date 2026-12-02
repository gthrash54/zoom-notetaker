"""Record this computer's audio during followed Zoom meetings you attend, for a note afterwards.

Nothing joins the meeting. While Zoom has a call open on this computer and the calendar says a
followed meeting you accepted is on, znote records with ffmpeg two things: the speaker or headset
Zoom plays to (everyone else, right channel) and the microphone Zoom uses (you, left channel),
in one Ogg Opus file. When the call ends, the file moves to that meeting's inbox folder, and a
later `znote run` transcribes it with Whisper and writes the note as usual.

What it records, said before you turn it on: your microphone as it is, also while Zoom mutes
you, and every sound this computer plays, not only Zoom's. Nobody in the meeting sees a
recording notice, so you tell the group yourself. The desktop notice at the start says so.

When it starts:
- only for series with `record = true`, and only for an occurrence you accepted or organize
  (not a tentative or declined one, whatever the note settings say)
- only while Zoom both plays and records call audio on this computer (a microphone test alone
  does not count), from a little before the scheduled start until the scheduled end
- only after the calendar, asked again right then, still has the meeting as accepted, at a time
  that holds now (a meeting moved to later is not started at its old time). When the
  calendar cannot be reached, the last reading decides, if it is less than an hour old and
  tentative meetings are not followed (follow_tentative = false).
When it stops: when the call audio has been gone for a while, when the series is paused or
unmarked (at the next check), when the meeting is canceled or declined (the calendar is asked
again every 5 minutes while recording), at the limits in [recorder], or on `znote record stop`. A
capture shorter than a minute is deleted, not filed.

znote cannot see which Zoom meeting you are in. It records any Zoom call that is open during the
time of a followed meeting you accepted.

With `every_call = true` under [recorder], every Zoom call is recorded: one during a followed
meeting you accepted goes to that meeting, any other one becomes a meeting of its own in the
"Zoom calls" series (see pipeline.add_calls). `znote record discard` stops a recording and
deletes it, for a patient or private call.

decide() and due() hold the rules and touch nothing. The rest is the thin layer that asks
PipeWire for Zoom's streams, runs ffmpeg, asks the calendar and moves files.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config as config_module
from . import graph
from .config import Config, ConfigError
from .events import parse_event
from .pipeline import CALL_FILE, CALLS, drop_folder, fetch_calendar, is_active, skip_reason
from .state import State, from_iso, iso
from .text import shell_word

DEFAULT_SPEAKER = "@DEFAULT_MONITOR@"  # what this computer plays, when Zoom's own output cannot be found
DEFAULT_MICROPHONE = "@DEFAULT_SOURCE@"
MIN_SECONDS = 60  # a capture shorter than this is deleted: a microphone test, a call that never really started
FAILURES_ALLOWED = 3  # ffmpeg that ends by itself this often for one meeting is not started again for it
SETTLE = 0.5  # seconds to wait after PipeWire reports a stream event: Zoom opens or closes its two streams one after the other
LISTEN_RETRY = timedelta(minutes=1)  # how often to try again to follow PipeWire's stream events when that stopped
RECHECK = timedelta(minutes=5)  # a meeting the calendar says is off is asked about again after this long
CALENDAR_FALLBACK_AGE = timedelta(hours=1)  # when the calendar cannot be reached, a reading this recent still counts
SMALLEST_RECORDING = 2048  # bytes. Anything smaller holds no speech.
TELL_THE_GROUP = "I'm recording the audio on my computer for my notes. Tell me if you'd rather I didn't."
SCOPE = "Your microphone is recorded as it is, also while Zoom mutes you, and so is every sound played on the speaker or headset Zoom uses, not only Zoom's."
SCOPE_WITHOUT_MICROPHONE = "Every sound played on the speaker or headset Zoom uses is recorded, not only Zoom's. Your microphone is not ([recorder] microphone = false)."

Run = Callable[[list[str]], str]  # runs a command and returns what it printed
Check = Callable[[Config, "Window"], "Window | bool | None"]  # asks the calendar whether a meeting is still on, and when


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
    streams: frozenset[int] = field(default=frozenset(), compare=False)  # Zoom's playback and capture streams, by number. Empty when not known.


@dataclass
class Recording:
    """One recording in progress."""

    window: Window
    started: datetime
    part: Path  # the file ffmpeg writes. It gets its final name only when it is handed over.
    process: subprocess.Popen | None = None
    quiet_since: datetime | None = None  # when Zoom's call audio disappeared, if it has
    checked: datetime | None = None  # when the calendar was last asked whether the meeting is still on
    microphone: bool = True  # whether ffmpeg records the microphone
    before: timedelta = timedelta()  # already recorded for this meeting in earlier files (max_hours counts it all)
    call: Call | None = None  # the devices ffmpeg records. Zoom on other devices (a headset switch) means a new file.


@dataclass
class Watcher:
    """What the watch loop remembers between checks."""

    current: Recording | None = None
    failures: dict[str, int] = field(default_factory=dict)  # ffmpeg ending by itself, per meeting
    given_up: set[str] = field(default_factory=set)  # meetings znote stopped trying to record
    refused: dict[str, datetime] = field(default_factory=dict)  # meetings the calendar said were off, and when
    told: set[str] = field(default_factory=set)  # meetings a "not recorded" notice was already shown for
    recorded: dict[str, timedelta] = field(default_factory=dict)  # time recorded per meeting, over all its files (saved, see load_recorded)
    continuing: dict[str, datetime] = field(default_factory=dict)  # microphone switched off: the same call may go on in a new file, once, at once
    hold_call: bool = False  # you stopped or deleted a recording (or max_hours): nothing more is recorded until this call ends
    session: list[tuple[Path, datetime]] = field(default_factory=list)  # earlier parts recorded in this call (a switch, a hand-over), with their ends
    switching: Window | None = None  # parts wait in this call and nothing records them now: stop and discard still apply to them
    heard: Call | None = None  # Zoom's call audio when it was last found
    gone_since: datetime | None = None  # since when Zoom's call audio has been missing, if it is
    meeting_call: bool = False  # a followed meeting's recording stopped while its call went on: the rest of that call is no call of its own
    moved: dict[str, tuple[datetime, Window]] = field(default_factory=dict)  # a meeting's times as the calendar gave them when asked, and when
    last_call: tuple[Window, datetime] | None = None  # a call recording that just stopped for the microphone switch, and when


# ---- the rules -------------------------------------------------------------------------------


def scope(cfg: Config) -> str:
    """What is recorded, in one sentence, for the notices and commands."""
    return SCOPE if cfg.recorder_microphone else SCOPE_WITHOUT_MICROPHONE


def _command(cfg: Config, action: str) -> str:
    usual = (Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "znote" / "config.toml").absolute()
    return f"znote record {action}" if cfg.path == usual else f"znote --config {shell_word(str(cfg.path))} record {action}"


def discard_command(cfg: Config) -> str:
    """The command that stops a recording and deletes it, for a patient or private call."""
    return _command(cfg, "discard")


def stop_command(cfg: Config) -> str:
    """The command that stops a recording made with this config: with --config unless it is the usual file.

    The usual file is ~/.config/znote/config.toml, not ZNOTE_CONFIG: the recorder may have that
    variable while the terminal you type in does not.
    """
    return _command(cfg, "stop")


def holds(cfg: Config, window: Window, now: datetime) -> bool:
    """True while recording may run for this meeting: from a little before the start to a while after the end."""
    return window.start - timedelta(minutes=cfg.recorder_early_minutes) <= now <= window.end + timedelta(minutes=cfg.recorder_late_minutes)


def due(cfg: Config, rows: Iterable[Mapping], now: datetime) -> list[Window]:
    """Followed meetings with `record = true` (all of them with `every_call`), accepted, whose recording time holds `now`. Earliest first.

    Accepted means the calendar said accepted (or organizer). A declined meeting is never
    recorded, also when `notes_for_declined` gives it a note.
    """
    recordable = {s.name for s in cfg.series if s.enabled and (s.record or cfg.recorder_every_call)}
    found = []
    for row in rows:
        if row["series"] not in recordable or row["cal_status"] != "accepted":
            continue
        if not is_active(cfg, row) or skip_reason(cfg, row):  # type: ignore[arg-type]
            continue
        window = Window(row["key"], row["short"], row["series"], row["subject"], from_iso(row["start_utc"]), from_iso(row["end_utc"]))
        if holds(cfg, window, now):
            found.append(window)
    return sorted(found, key=lambda w: w.start)


def decide(cfg: Config, now: datetime, windows: list[Window], call: Call | None, current: Recording | None, stopped: set[str]) -> tuple[str, Window | None]:
    """("start", window), ("stop", None), ("keep", None) or ("wait", None).

    `windows` are the meetings due now (see due). `stopped` holds the short IDs of meetings that
    must not be started: stopped by hand, given up on, or refused by the calendar a moment ago.
    A recording starts from a little before the scheduled start until the scheduled end, and
    keeps going while the call lasts, up to `late_minutes` after the end. It stops at once when
    its meeting is no longer due: paused, unmarked, canceled, declined or removed.
    """
    if current is None:
        # Which of these may start now is settled by step(), after the calendar gives the current
        # times: a new recording starts only before the scheduled end, since after it you may be in another call.
        # Of meetings that have begun, the one that began last: at a boundary the next meeting takes over.
        ready = [w for w in windows if w.short not in stopped]
        if call is not None and ready:
            begun = [w for w in ready if w.start <= now]
            return "start", max(begun, key=lambda w: w.start) if begun else min(ready, key=lambda w: w.start)
        return "wait", None
    if current.window.series == CALLS:  # a call that is not a followed meeting: it lasts until it ends, or a followed meeting begins
        still_due, next_one = True, any(w.short not in stopped and w.start <= now < w.end for w in windows)
    else:
        still_due = any(w.key == current.window.key for w in windows)
        # back to back: a later followed meeting has started and this one is over, even if Zoom never closed
        next_one = now >= current.window.end and any(w.key != current.window.key and w.start > current.window.start and w.start <= now for w in windows)
    past_late = now >= current.window.end + timedelta(minutes=cfg.recorder_late_minutes)  # the window's own times, also when the calendar moved them
    # A short gap during the scheduled time is a network blip. After the scheduled end, or in a call that is
    # no followed meeting, any gap ends the recording: a call joined right after is another call.
    gap = current.quiet_since is not None
    quiet = gap and (now - current.quiet_since >= timedelta(seconds=cfg.recorder_stop_after_seconds) or now >= current.window.end or current.window.series == CALLS)
    too_long = current.before + (now - current.started) >= timedelta(hours=cfg.recorder_max_hours)
    withdrawn = current.window.series == CALLS and not cfg.recorder_every_call  # every_call was turned off
    if current.window.short in stopped or not still_due or past_late or quiet or too_long or next_one or withdrawn:
        return "stop", None
    return "keep", None


# ---- PipeWire: is Zoom in a call, and where does its audio go ---------------------------------


def _run(command: list[str]) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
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


def _is_monitor(source: dict | None) -> bool:
    """True for a source that only repeats what an output plays (Zoom's "share sound"), not a microphone."""
    if not source:
        return False
    return str(source.get("name", "")).endswith(".monitor") or str(source.get("monitor_of_sink", "n/a")) not in ("", "n/a", "None")


def find_call(run: Run = _run) -> Call | None:
    """Zoom's call audio on this computer, or None when Zoom is not both playing and recording.

    A call has both, and both active: Zoom plays the others and records you from a microphone.
    A paused ("corked") stream, Zoom capturing only what the computer plays, a microphone test,
    or Zoom open without a call does not count. The recording uses the devices those streams
    use, so a headset Zoom was set to is the one recorded. When they cannot be told, the
    defaults are used.
    """
    playing = [item for item in _listed(run, "sink-inputs") if _is_zoom(item) and not item.get("corked")]
    hearing = [item for item in _listed(run, "source-outputs") if _is_zoom(item) and not item.get("corked")]
    if not playing or not hearing:
        return None
    sources = {item.get("index"): item for item in _listed(run, "sources")}
    hearing = [item for item in hearing if not _is_monitor(sources.get(item.get("source")))]
    if not hearing:
        return None
    sinks = {item.get("index"): item for item in _listed(run, "sinks")}
    monitors = [sinks[i.get("sink")].get("monitor_source") for i in playing if i.get("sink") in sinks]
    microphones = [sources[i.get("source")].get("name") for i in hearing if i.get("source") in sources]
    speaker = next((str(m) for m in monitors if m), DEFAULT_SPEAKER)
    streams = frozenset(i["index"] for i in [*playing, *hearing] if isinstance(i.get("index"), int))
    return Call(speaker=speaker, microphone=str(next((m for m in microphones if m), DEFAULT_MICROPHONE)), streams=streams)


def another_call(before: Call | None, now: Call | None) -> bool:
    """True when Zoom's call audio now shares no stream with the last check: the call before ended in between.

    PipeWire numbers every new stream and never reuses a number (checked on PipeWire 1.6). Zoom is
    expected to open new streams for a new call (not yet checked in a real call), so a switch between
    two calls shows even when no check fell in the gap. A headset that PipeWire moves Zoom's streams
    to keeps them. Unknown numbers count as the same call.
    """
    if before is None or now is None or not before.streams or not now.streams:
        return False
    return not before.streams & now.streams


# ---- the calendar, asked in the background while recording ---------------------------------------


ASKING = object()  # a calendar answer that has not come yet


class Asker:
    """Asks the calendar in the background, so the checks of Zoom's audio go on while Outlook answers.

    Used for the rechecks while recording: a slow answer (up to 30 seconds) must never keep a
    recording going into the next call. Returns ASKING until the answer is in, then that answer once.
    """

    def __init__(self, check: Check) -> None:
        self.check = check
        self.lock = threading.Lock()
        self.asking: set[str] = set()
        self.answers: dict[str, tuple[float, object]] = {}

    def __call__(self, cfg: Config, window: Window) -> object:
        with self.lock:
            if window.short in self.answers:
                answered, verdict = self.answers.pop(window.short)
                if time.monotonic() - answered < RECHECK.total_seconds():
                    return verdict
            if window.short in self.asking:
                return ASKING
            self.asking.add(window.short)
        threading.Thread(target=self._ask, args=(cfg, window), name="znote-calendar", daemon=True).start()
        return ASKING

    def _ask(self, cfg: Config, window: Window) -> None:
        try:
            verdict: object = self.check(cfg, window)
        except Exception:  # noqa: BLE001  an answer that failed says nothing, as an unreadable calendar does
            verdict = None
        with self.lock:
            self.asking.discard(window.short)
            self.answers[window.short] = (time.monotonic(), verdict)


# ---- the calendar, asked again right before a start ---------------------------------------------


def same_call(before: Call | None, now: Call | None) -> bool:
    """True when Zoom's call audio now shares a stream with `before`: the same call, back after a dropout.

    Unknown stream numbers never count as the same call, so a call that cannot be told apart is not joined to one before it.
    """
    return before is not None and now is not None and bool(before.streams) and bool(now.streams) and bool(before.streams & now.streams)


def still_on(cfg: Config, window: Window) -> Window | bool | None:
    """The meeting as the calendar has it now: the window with its current times when it is
    accepted (or yours) and not canceled. A meeting that was moved comes back with its new times.

    False when it is declined, tentative, canceled or gone. None when the calendar cannot be read now.
    """
    try:
        raw = fetch_calendar(cfg, window.start - timedelta(hours=6), window.end + timedelta(hours=6))
        events = [parse_event(item, "") for item in raw]
    except (graph.GraphError, graph.SignInNeeded, ConfigError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    for event in events:
        if event.key == window.key:
            if event.cancelled or event.response not in ("accepted", "organizer"):
                return False
            return replace(window, start=event.start, end=event.end)
    return False


# ---- ffmpeg and files ------------------------------------------------------------------------


def call_window(cfg: Config, now: datetime) -> Window:
    """A window for a call that is not a followed meeting (every_call). It ends with the call, or at max_hours."""
    key = f"call|{iso(now)}"
    short = hashlib.sha1(key.encode()).hexdigest()[:8]
    return Window(key, short, CALLS, f"Zoom call {now.astimezone(cfg.tz):%H.%M}", now, now + timedelta(hours=cfg.recorder_max_hours))


def record_command(part: Path, call: Call, microphone: bool = True) -> list[str]:
    """ffmpeg arguments: you on the left channel, everyone else on the right, Ogg Opus at 48 kb/s.

    With `microphone = false` only what this computer plays is recorded, on one channel.
    """
    head = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    tail = ["-c:a", "libopus", "-b:a", "48k", "-f", "ogg", str(part)]
    if not microphone:
        return [*head, "-f", "pulse", "-name", "znote", "-i", call.speaker, "-ac", "1", *tail]
    graph_text = "[0:a]aformat=channel_layouts=mono[you];[1:a]aformat=channel_layouts=mono[others];[you][others]amerge=inputs=2[both]"
    return [
        *head,
        "-f", "pulse", "-name", "znote", "-i", call.microphone,
        "-f", "pulse", "-name", "znote", "-i", call.speaker,
        "-filter_complex", graph_text, "-map", "[both]", *tail,
    ]  # fmt: skip


def staging(cfg: Config) -> Path:
    """Where recordings are written until they are handed over. Inside the private state folder."""
    return cfg.state_dir / "recorder"


def _sidecar(part: Path) -> Path:
    return part.with_name(part.name.removesuffix(".ogg.part") + ".json")


def _private(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def begin(cfg: Config, window: Window, call: Call, now: datetime, popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> Recording:
    """Start ffmpeg for this meeting. What it is for is written next to the file, so a crash loses nothing."""
    folder = staging(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    stamp = now.astimezone(cfg.tz).strftime("%Y-%m-%d %H.%M.%S")
    part = folder / f"{window.short} {stamp}.ogg.part"
    about = {"key": window.key, "short": window.short, "series": window.series, "subject": window.subject,
             "start_utc": iso(window.start), "end_utc": iso(window.end), "started_utc": iso(now),
             "streams": sorted(call.streams)}  # fmt: skip
    _private(_sidecar(part), json.dumps(about))
    with open(folder / "ffmpeg.log", "a", encoding="utf-8") as log:
        process = popen(record_command(part, call, cfg.recorder_microphone), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
    _private(folder / "current.json", json.dumps(about))
    return Recording(window=window, started=now, part=part, process=process, microphone=cfg.recorder_microphone, call=call)


def load_recorded(cfg: Config, now: datetime) -> dict[str, timedelta]:
    """Time recorded per meeting, as saved by earlier runs of the watcher. Entries older than two days are dropped."""
    try:
        saved = json.loads((staging(cfg) / "recorded.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    totals = {}
    for short, (seconds, when) in saved.items() if isinstance(saved, dict) else []:
        try:
            if now - from_iso(when) <= timedelta(days=2):
                totals[short] = timedelta(seconds=float(seconds))
        except (ValueError, TypeError):
            continue
    return totals


def _count(cfg: Config, seen: Watcher, current: Recording, now: datetime) -> None:
    """Add a finished file's length to its meeting's total, which max_hours limits. Saved, so a restart keeps it.

    A part still in the recorder's folder is marked as counted, so recovery does not count it again.
    """
    _add_time(cfg, seen, current.window.short, now - current.started, now)
    try:
        about = json.loads(_sidecar(current.part).read_text(encoding="utf-8"))
        _private(_sidecar(current.part), json.dumps({**about, "counted": True}))
    except (OSError, ValueError, TypeError):
        pass  # already filed


def _recover(cfg: Config, seen: Watcher, parts: list[Path], now: datetime) -> None:
    """Recordings that a crash or a restart left behind, counted toward max_hours.

    A discard you asked for deletes them (however long ago), and a stop files them. Otherwise they
    wait as the start of the call they were recorded in, which may still be going on: a discard of
    that call deletes them too, and they are filed when it is over (the first checks tell, by its streams).
    """
    found = []
    for part in parts:
        try:
            about = json.loads(_sidecar(part).read_text(encoding="utf-8"))
            started, _ = from_iso(about["started_utc"]), about["short"]
            ended = datetime.fromtimestamp(part.stat().st_mtime, timezone.utc)
        except (OSError, ValueError, KeyError, TypeError):
            hand_over(cfg, part)
            continue
        found.append((part, about, started, ended))
    shorts = {str(about["short"]) for _, about, _, _ in found}
    if set(stop_requests(cfg, now, "discard", forget=False)) & shorts:
        for part, *_ in found:
            discard(part)  # you deleted this call, and the recorder stopped before it could: nothing of it is filed
        _hold(cfg, seen, True, now)  # and nothing more of that call is recorded
        return
    found.sort(key=lambda item: item[2])
    for _, about, started, ended in found:
        if not about.get("counted"):
            _add_time(cfg, seen, str(about["short"]), ended - started, now)
    if not found:
        return
    seen.session = [(part, ended) for part, _, _, ended in found]
    if set(stop_requests(cfg, now)) & shorts:  # you stopped it: filed now, and nothing more in that call
        _file_session(cfg, seen)
        _hold(cfg, seen, True, now)
        return
    last = found[-1][1]
    seen.switching = _window_of(last)
    seen.heard = Call("", "", streams=frozenset(int(n) for n in last.get("streams", []) if isinstance(n, int)))
    if seen.switching.series == CALLS:
        seen.last_call = (seen.switching, now)  # the same call goes on in the same note
    else:
        seen.continuing[seen.switching.short] = now  # the same meeting goes on, also in its time after the end
        _meeting_call(cfg, seen, True, now)  # and if it cannot (paused meanwhile), the rest of its call is no call of its own
    _private(staging(cfg) / "current.json", json.dumps({**last, "waiting": True}))


def _window_of(about: Mapping) -> Window:
    """The window a part was recorded for, from its sidecar."""
    return Window(str(about["key"]), str(about["short"]), str(about["series"]), str(about.get("subject", "")),
                  from_iso(about["start_utc"]), from_iso(about["end_utc"]))  # fmt: skip


def _hold(cfg: Config, seen: Watcher, on: bool, now: datetime) -> None:
    """Hold or free this call: after a stop, a discard or max_hours nothing more is recorded until it is over.

    Kept in the recorder's folder too, with the call's stream numbers, so a restart of the recorder during the call keeps it.
    """
    seen.hold_call = on
    _keep(cfg, "hold", on, now, seen.heard)


def _meeting_call(cfg: Config, seen: Watcher, on: bool, now: datetime) -> None:
    """Mark this call as no call of its own: a followed meeting's call whose recording stopped while it went on,
    or a call ffmpeg kept failing on. Kept over a restart, as the hold is, and freed by all-new streams too.
    """
    seen.meeting_call = on
    _keep(cfg, "meeting-call", on, now, seen.heard)


def _keep(cfg: Config, name: str, on: bool, now: datetime, call: Call | None) -> None:
    path = staging(cfg) / name
    try:
        if on:
            staging(cfg).mkdir(parents=True, exist_ok=True)
            _private(path, json.dumps({"at": iso(now), "streams": sorted(call.streams) if call is not None else []}))
        else:
            path.unlink(missing_ok=True)
    except OSError as err:
        print(f"{name} not saved: {err}", flush=True)


def _held(cfg: Config, now: datetime, name: str = "hold") -> bool:
    """Whether the hold (or "meeting-call") was saved less than a day ago (see _hold)."""
    saved = _saved(cfg, name)
    return saved is not None and now - saved[0] < timedelta(days=1)


def _saved(cfg: Config, name: str) -> tuple[datetime, frozenset[int]] | None:
    """When a flag was saved, and the stream numbers of the call it is for. None when it is not saved."""
    try:
        text = (staging(cfg) / name).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    try:
        data = json.loads(text)
        return from_iso(data["at"]), frozenset(n for n in data.get("streams", []) if isinstance(n, int))
    except (ValueError, KeyError, TypeError, AttributeError):
        try:
            return from_iso(text), frozenset()  # saved by an earlier version: a time only
        except ValueError:
            return None


def _add_time(cfg: Config, seen: Watcher, short: str, length: timedelta, now: datetime) -> None:
    """Add to a meeting's recorded total and save all totals (staging/recorded.json, 0600)."""
    seen.recorded[short] = seen.recorded.get(short, timedelta()) + max(length, timedelta())
    saved = {key: [total.total_seconds(), iso(now)] for key, total in seen.recorded.items()}
    try:
        staging(cfg).mkdir(parents=True, exist_ok=True)
        _private(staging(cfg) / "recorded.json", json.dumps(saved))
    except OSError as err:
        print(f"recorded time not saved: {err}", flush=True)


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


def discard(part: Path) -> None:
    part.unlink(missing_ok=True)
    _sidecar(part).unlink(missing_ok=True)


def hand_over(cfg: Config, part: Path, ended: datetime | None = None, minimum: bool = True) -> Path | None:
    """Move a finished recording into its meeting's inbox folder, where `znote run` picks it up.

    A capture shorter than MIN_SECONDS, or nearly empty, is deleted instead. `ended` is when
    it stopped. Without it (a crash), the file's last change stands in. Returns the new path,
    or None when nothing was kept.
    """
    about_path = _sidecar(part)
    try:
        about = json.loads(about_path.read_text(encoding="utf-8"))
        started = from_iso(about["started_utc"])
    except (OSError, ValueError, KeyError):
        return None  # not ours, or already handed over
    if not part.exists():
        about_path.unlink(missing_ok=True)
        return None
    stopped = ended or datetime.fromtimestamp(part.stat().st_mtime, timezone.utc)
    if part.stat().st_size < SMALLEST_RECORDING or (minimum and stopped - started < timedelta(seconds=MIN_SECONDS)):
        discard(part)
        return None
    folder = drop_folder(cfg, about)
    folder.mkdir(parents=True, exist_ok=True)
    if about.get("series") == CALLS:  # a call of its own: the pass makes a meeting for it from this file
        try:
            first = json.loads((folder / CALL_FILE).read_text(encoding="utf-8")).get("start_utc")
        except (OSError, ValueError, AttributeError):
            first = None
        record = {"key": about["key"], "short": about["short"], "subject": about["subject"], "start_utc": first or about["start_utc"], "end_utc": iso(stopped)}
        _private(folder / CALL_FILE, json.dumps(record))
    target = folder / f"znote recording {started.astimezone(cfg.tz):%H.%M.%S}.ogg"
    shutil.move(str(part), str(target))
    target.chmod(0o600)
    about_path.unlink(missing_ok=True)
    return target


def file_leftovers(cfg: Config, now: datetime) -> int:
    """File what an earlier run left in the recorder's folder, after `znote record off` stopped it.

    A discard you asked for deletes it instead. Returns the number of parts filed or deleted.
    """
    parts = leftovers(cfg)
    seen = Watcher(recorded=load_recorded(cfg, now))
    _recover(cfg, seen, parts, now)
    _file_session(cfg, seen)
    _clear(cfg)
    return len(parts)


def turn_off(folder: Path) -> None:
    """Tell the running recorder that it is being turned off, not restarted: it files what it has (see shut_down)."""
    _private(folder / "off", "")


def leftovers(cfg: Config) -> list[Path]:
    """Recordings a crash or a shutdown left behind. They are handed over when the watcher starts."""
    folder = staging(cfg)
    return sorted(folder.glob("*.ogg.part")) if folder.is_dir() else []


def stop_requests(cfg: Config, now: datetime, kind: str = "stop", forget: bool = True) -> set[str]:
    """Short IDs of meetings you stopped with `znote record stop` (or `discard`, with kind "discard").

    Forgotten after a day, except by crash recovery (`forget=False`): a discard holds however long the computer was off.
    """
    found = set()
    folder = staging(cfg)
    for path in folder.glob(f"{kind}-*") if folder.is_dir() else []:
        try:
            asked = from_iso(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            asked = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if forget and now - asked > timedelta(days=1):
            path.unlink(missing_ok=True)
        else:
            found.add(path.name.removeprefix(f"{kind}-"))
    return found


def waiting(cfg: Config | None, folder: Path | None = None) -> bool:
    """True when nothing records now but parts of this call wait to be filed when it is over."""
    try:
        return bool(json.loads(((folder or staging(cfg)) / "current.json").read_text(encoding="utf-8")).get("waiting"))  # type: ignore[arg-type]
    except (OSError, ValueError, AttributeError):
        return False


def request_stop(cfg: Config | None, now: datetime, discard_it: bool = False, folder: Path | None = None) -> str | None:
    """Ask the watcher to stop the recording in progress, and with `discard_it` to delete it.

    `folder` is the recorder's folder when the config cannot be read (see running_folder).
    Returns its series (or "Zoom calls"), or None when nothing is recording.
    """
    folder = folder or staging(cfg)  # type: ignore[arg-type]
    try:
        about = json.loads((folder / "current.json").read_text(encoding="utf-8"))
        short = str(about["short"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    _private(folder / f"stop-{short}", iso(now))
    if discard_it:
        _private(folder / f"discard-{short}", iso(now))
    return str(about.get("series", ""))


def pointer_path() -> Path | None:
    """A file in your private runtime folder that says where the running recorder keeps its files.

    `znote record stop` and `discard` read it when the config cannot be read. None where there is no such folder.
    """
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    if not base and hasattr(os, "getuid"):
        base = f"/run/user/{os.getuid()}"
    return Path(base) / "znote-recorder.json" if base and Path(base).is_dir() else None


def running_folder() -> Path | None:
    """The folder a running recorder records into, from its pointer file. None when no recorder said so."""
    path = pointer_path()
    try:
        folder = Path(json.loads(path.read_text(encoding="utf-8"))["staging"]) if path is not None else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return folder if folder is not None and folder.is_dir() else None


def notify(title: str, body: str) -> None:
    """A desktop notice. Skipped when notify-send is not installed, and never a reason to stop recording."""
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.run(["notify-send", "-a", "znote", title, body], check=False, timeout=10, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        print(f"desktop notice not shown: {title}", flush=True)


# ---- the watch loop --------------------------------------------------------------------------


def _windows(cfg: Config, now: datetime) -> tuple[list[Window], datetime | None] | None:
    """Recordable meetings now, and when the calendar was last read. None when the state cannot be read right now."""
    try:
        with State(cfg.state_dir, lock=False) as state:
            near = state.occurrences("start_utc <= ? AND end_utc >= ?", (iso(now + timedelta(hours=3)), iso(now - timedelta(hours=6))))
            synced = state.get("calendar_synced_utc")
            return due(cfg, near, now), from_iso(synced) if synced else None
    except sqlite3.Error:
        return None


def _clear(cfg: Config) -> None:
    (staging(cfg) / "current.json").unlink(missing_ok=True)


def _set_aside(cfg: Config, seen: Watcher, current: Recording, now: datetime, waiting: bool = False) -> None:
    """End this file but not the recording: the part waits in staging and is filed with the rest of the call (or deleted with it).

    `waiting` says that no new file follows at once (the recording stopped while the call goes on).
    """
    finish(current.process)
    seen.session.append((current.part, now))
    _count(cfg, seen, current, now)
    seen.switching = current.window  # current.json stays, so that `znote record stop` and `discard` still find these parts
    if waiting:
        try:
            about = json.loads((staging(cfg) / "current.json").read_text(encoding="utf-8"))
            _private(staging(cfg) / "current.json", json.dumps({**about, "waiting": True}))
        except (OSError, ValueError):
            pass


def _started(part: Path) -> datetime | None:
    try:
        return from_iso(json.loads(_sidecar(part).read_text(encoding="utf-8"))["started_utc"])
    except (OSError, ValueError, KeyError):
        return None


def _file_session(cfg: Config, seen: Watcher, current: Recording | None = None, now: datetime | None = None) -> Path | None:
    """File every part recorded in this call, oldest first. The one-minute minimum counts them together."""
    parts = [*seen.session, *([(current.part, now)] if current is not None and now is not None else [])]
    total = sum(((ended - start).total_seconds() for part, ended in parts if (start := _started(part)) is not None), 0.0)
    kept = None
    for part, ended in parts:
        kept = hand_over(cfg, part, ended, minimum=total < MIN_SECONDS) or kept
    seen.session.clear()
    seen.switching = None
    return kept


def _discard_session(seen: Watcher, current: Recording | None = None) -> None:
    """Delete every part recorded in this call: a patient or private call. Nothing of it is filed."""
    if current is not None:
        finish(current.process)
        discard(current.part)
    for part, _ in seen.session:
        discard(part)
    seen.session.clear()
    seen.switching = None


def _ended_by_itself(cfg: Config, now: datetime, seen: Watcher, current: Recording, call: Call | None, another: bool) -> str:
    """ffmpeg stopped without being asked: a device went away, or it never got going. The call may go on in a new file.

    A retry in the same call is for the same meeting or note, so after FAILURES_ALLOWED tries znote gives up on it,
    and the rest of that call is not recorded as a call of its own either.
    """
    short = current.window.short
    seen.current = None
    recorded = current.part.exists() and current.part.stat().st_size >= SMALLEST_RECORDING
    if not recorded:
        discard(current.part)
    if another:  # the call it recorded is over: all of that call is filed
        _file_session(cfg, seen, current if recorded else None, now)
        if recorded:
            _count(cfg, seen, current, now)
        _clear(cfg)
    else:
        if recorded:
            _set_aside(cfg, seen, current, now, waiting=call is None)
        # The same call may go on (also back from a dropout, known by its streams): the next check
        # tries again, for the same meeting or note.
        seen.continuing[short] = now
        if current.window.series == CALLS:
            seen.last_call = (current.window, now)
        if seen.session:
            seen.switching = seen.switching or current.window  # what was recorded in this call waits: stop and discard still reach it
        else:
            seen.switching = None
            _clear(cfg)  # nothing waits: no stale "Recording now"
    if not recorded or (current.process is not None and current.process.returncode not in (0, None)):
        seen.failures[short] = seen.failures.get(short, 0) + 1
        if seen.failures[short] >= FAILURES_ALLOWED:
            seen.given_up.add(short)  # what was recorded waits with the rest of the call, as after any stop
            if call is not None:
                _meeting_call(cfg, seen, True, now)
            notify(f"znote could not record {current.window.series}", f"ffmpeg stopped {FAILURES_ALLOWED} times. See {staging(cfg) / 'ffmpeg.log'}.")
            return f"gave up on {short}"
    return f"ffmpeg ended for {short}"


def _restart(cfg: Config, now: datetime, seen: Watcher, current: Recording, call: Call, popen: Callable[..., subprocess.Popen]) -> None:
    """End this file and go on at once in a new one of the same recording: on other devices, or without the microphone."""
    _set_aside(cfg, seen, current, now)
    seen.current = begin(cfg, current.window, call, now, popen)
    seen.current.checked, seen.current.quiet_since = current.checked, current.quiet_since
    seen.current.before = seen.recorded.get(current.window.short, timedelta())
    seen.switching = None


def _asked(cfg: Config, now: datetime, seen: Watcher) -> str | None:
    """`znote record stop` or `discard` for the recording in progress or the parts waiting in this call.

    Checked first, before anything is filed: a discard right before you leave the call still deletes it all.
    """
    window = seen.current.window if seen.current is not None else seen.switching
    if window is None and seen.session:  # parts wait, also when nothing said which recording they are: the last one's
        try:
            window = _window_of(json.loads(_sidecar(seen.session[-1][0]).read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            window = None
    if window is None:
        return None
    if window.short in stop_requests(cfg, now, "discard"):
        _discard_session(seen, seen.current)  # every part of this call, never filed: a patient or private call
        seen.current = None
        _clear(cfg)
        _hold(cfg, seen, True, now)
        notify("znote deleted the recording", f"{window.series}: nothing of it was kept.")
        return f"discarded {window.short}"
    if seen.current is None and window.short in stop_requests(cfg, now):
        _file_session(cfg, seen)
        _clear(cfg)
        _hold(cfg, seen, True, now)
        notify(f"znote stopped recording {window.series}", "The note follows after the meeting.")
        return f"stopped {window.short}"
    return None  # a stop of the recording in progress goes through decide()


def _ends_here(now: datetime, current: Recording, previous: Call | None, call: Call, another: bool) -> bool:
    """Whether the call this recording is of ended between the last check and this one.

    After the scheduled end, or in a call that is no followed meeting, that ends the recording,
    as a gap would. Without stream numbers, other devices after the scheduled end count as another call.
    """
    if current.window.series == CALLS:
        return another
    if now < current.window.end:
        return False  # during the scheduled time a change of call cannot be told from the meeting going on
    unknown = previous is None or not previous.streams or not call.streams
    return another or (unknown and current.call is not None and call != current.call)


def step(cfg: Config, now: datetime, seen: Watcher, call: Call | None, windows: list[Window], synced: datetime | None = None,
         popen: Callable[..., subprocess.Popen] = subprocess.Popen, check: Check = still_on,
         recheck: Callable[[Config, Window], object] | None = None) -> str:  # fmt: skip
    """One check: start, keep or stop. Returns what happened, for the log.

    `check` asks the calendar. The watch loop passes an Asker as `recheck`, which then asks it
    instead, in the background: before a start (which then waits for the answer, and starts with
    the call as it is when the answer is in) and again while recording (every RECHECK). So a
    slow answer never holds up these checks, and never starts a recording after the call ended.

    A call is over when Zoom's call audio has been gone for `stop_after_seconds`, or when all of
    its streams are new (another call). Until then what was recorded in it waits, and a stop,
    a discard or a followed meeting's end holds for the rest of it.
    """
    previous = seen.heard
    if call is not None:
        seen.heard = call
    another = another_call(previous, call)  # Zoom's audio is all new: the call before is over, even if no check saw a gap
    back = call is not None and seen.gone_since is not None  # Zoom's call audio is back after a gap
    if call is None:
        seen.gone_since = seen.gone_since or now
    over = seen.gone_since is not None and now - seen.gone_since >= timedelta(seconds=cfg.recorder_stop_after_seconds)
    if call is not None:
        seen.gone_since = None
    asked = _asked(cfg, now, seen)  # first, before anything is filed: a discard right before you leave still deletes it all
    if asked is not None:
        return asked
    if over and seen.hold_call:
        _hold(cfg, seen, False, now)  # Zoom's call audio has been gone a while: the call is over, the next one may be recorded
    if over or another:
        if seen.meeting_call:
            _meeting_call(cfg, seen, False, now)  # the next call is a call of its own
        if seen.current is None and seen.session:
            _file_session(cfg, seen)  # what waited for that call to be over is filed now
            _clear(cfg)
    if over or another or (back and not same_call(previous, call)):
        seen.continuing.clear()  # what may go on goes on only in the same call, known by its streams
        seen.last_call = None
    current = seen.current
    if current is not None and current.process is not None and current.process.poll() is not None:
        return _ended_by_itself(cfg, now, seen, current, call, another)
    if current is not None:
        if call is None or _ends_here(now, current, previous, call, another):
            current.quiet_since = current.quiet_since or now
        elif not (current.quiet_since is not None and now >= current.window.end):
            current.quiet_since = None  # a blip during the scheduled time. A gap that reaches past the end is kept: the call that came back is another call
        ending = current.quiet_since is not None and (now >= current.window.end or current.window.series == CALLS)
        if not ending and current.microphone and not cfg.recorder_microphone and current.call is not None:
            # [recorder] microphone = false while recording: the microphone stops now, also during a dropout, and the rest goes on in a new file
            _restart(cfg, now, seen, current, current.call, popen)
            notify(f"znote stopped recording your microphone ({current.window.series})", "The recording goes on without it.")
            return f"microphone off for {current.window.short}"
        if current.quiet_since is None and call is not None and current.call is not None and call != current.call:
            _restart(cfg, now, seen, current, call, popen)  # Zoom moved to other devices (a headset): the call goes on, recorded from them in a new file
            return f"devices changed for {current.window.short}"
        if current.window.series != CALLS and (current.checked is None or now - current.checked >= RECHECK):  # canceled, declined or moved while recording
            verdict = (recheck or check)(cfg, current.window)
            if verdict is not ASKING:  # while the answer is on its way, the next checks ask for it again
                current.checked = now
                if verdict is False:
                    seen.refused[current.window.short] = now
                    saw_off(cfg, current.window.short, now)
                elif isinstance(verdict, Window):
                    seen.moved[verdict.short] = (now, verdict)
                    current.window = verdict  # moved: the new times decide from now on
                    if now < verdict.start - timedelta(minutes=cfg.recorder_early_minutes):
                        seen.refused[current.window.short] = now  # moved later: this call is not that meeting
    # A meeting moved since the pipeline last read the calendar: the times the calendar gave when asked count.
    windows = [seen.moved[w.short][1] if w.short in seen.moved and (synced is None or seen.moved[w.short][0] > synced) else w for w in windows]
    if current is None and seen.last_call is not None:
        # A call of its own goes on (back after a dropout, ffmpeg ending or a restart): a followed meeting
        # takes it over only from its scheduled start, as it does a call that never stopped.
        windows = [w for w in windows if w.start <= now]
    refused = {short for short, when in seen.refused.items() if now - when < RECHECK}
    capped = {short for short, total in seen.recorded.items() if total >= timedelta(hours=cfg.recorder_max_hours)}
    stopped = stop_requests(cfg, now) | seen.given_up | refused | capped
    action, window = decide(cfg, now, windows, call, current, stopped)
    startable = [w for w in windows if w.short not in stopped and now < w.end]  # a meeting past its end, in its grace time, starts nothing
    asked_off = stop_requests(cfg, now) | stop_requests(cfg, now, "discard")
    stopped_meeting = any(w.short in asked_off and w.series != CALLS and holds(cfg, w, now) for w in windows)  # you stopped it: also not as a call of its own
    own_call = cfg.recorder_every_call and not seen.hold_call and not seen.meeting_call and not startable and not stopped_meeting
    if action == "wait" and current is None and call is not None and own_call:
        return _start_call(cfg, now, seen, call, popen)
    if action == "start" and seen.hold_call:
        return "wait"  # you stopped or deleted a recording in this call: nothing more until it is over
    if action == "start" and window is not None and call is not None:
        verdict = (recheck or check)(cfg, window)
        if verdict is ASKING:
            return f"asking the calendar about {window.short}"  # started at a later check, if the call is still there then
        # Without the calendar, the last reading decides only when it is recent, and only when it cannot
        # be a tentative meeting: with follow_tentative, "accepted" in the state may mean tentative.
        if verdict is None and (cfg.follow_tentative or synced is None or now - synced >= CALENDAR_FALLBACK_AGE):
            seen.refused[window.short] = now
            if window.short not in seen.told:
                seen.told.add(window.short)
                notify(f"znote did not record {window.series}", "The calendar could not be read just now, and the last reading is too old to be sure the meeting is on.")
            return f"calendar unknown for {window.short}"
        if verdict is False:
            seen.refused[window.short] = now
            if window.short in _waiting_shorts(seen):
                saw_off(cfg, window.short, now)  # earlier parts of it wait: their note must not be made either
            return f"not on the calendar as accepted: {window.short}"
        if isinstance(verdict, Window):  # the calendar's current times, also when the meeting was moved or extended
            seen.moved[verdict.short] = (now, verdict)
            window = verdict
        if seen.last_call is not None and now < window.start:
            # moved to later: the call of its own that it was to take over goes on in its note until the new start
            if cfg.recorder_every_call and not seen.hold_call and not seen.meeting_call:
                return _start_call(cfg, now, seen, call, popen)
            return f"not on now: {window.short}"
        switched = seen.continuing.pop(window.short, None)
        going_on = switched is not None and now - switched <= timedelta(seconds=cfg.recorder_stop_after_seconds)
        last_start = window.end + timedelta(minutes=cfg.recorder_late_minutes) if going_on else window.end
        if not window.start - timedelta(minutes=cfg.recorder_early_minutes) <= now < last_start:
            seen.refused[window.short] = now
            if own_call:
                return _start_call(cfg, now, seen, call, popen)  # not that meeting: a call of its own
            return f"not on now: {window.short}"
        seen.current = begin(cfg, window, call, now, popen)
        seen.current.checked = now
        seen.current.before = seen.recorded.get(window.short, timedelta())
        seen.switching = None
        if switched is not None:  # the same recording goes on: you were told when it started
            return f"started {window.short}, going on"
        notify(f"znote is recording {window.series}", f"{scope(cfg)} No one in the meeting sees a notice. Tell the group, for example: \"{TELL_THE_GROUP}\" To stop: {stop_command(cfg)}. To stop and delete it: {discard_command(cfg)}")
        return f"started {window.short}"
    if action == "stop" and current is not None:
        by_hand = current.window.short in stop_requests(cfg, now)
        at_cap = current.before + (now - current.started) >= timedelta(hours=cfg.recorder_max_hours)
        if by_hand or another or over:  # you stopped it, or its call is over: all of it is filed now
            finish(current.process)
            kept = _file_session(cfg, seen, current, now)
            _count(cfg, seen, current, now)
            if by_hand:
                _hold(cfg, seen, True, now)  # nothing more until Zoom's call audio has been gone a while
            seen.current = None
            _clear(cfg)
            notify(f"znote stopped recording {current.window.series}", "The note follows after the meeting." if kept else "Less than a minute was recorded, so nothing was kept.")
            return f"stopped {current.window.short}"
        # The call may go on: another meeting begins in it, this one is over or off, or Zoom's audio just
        # dropped. What was recorded waits until the call is over, so that a discard still reaches all of it.
        _set_aside(cfg, seen, current, now, waiting=True)
        seen.current = None
        if call is None:  # Zoom's audio is gone: if the same call comes back soon, it goes on in a new file of the same meeting or note
            if current.window.series == CALLS:
                seen.last_call = (current.window, now)
            else:
                seen.continuing[current.window.short] = now
        if at_cap:
            _hold(cfg, seen, True, now)  # max_hours: nothing more in this call
        if current.window.series != CALLS:
            _meeting_call(cfg, seen, True, now)  # the rest of a followed meeting's call is no call of its own
        if call is not None and not at_cap and any(w.key != current.window.key and w.short not in stopped and w.start <= now < w.end for w in windows):
            if current.window.series == CALLS:
                seen.last_call = (current.window, now)  # if that meeting does not take the call after all, it goes on in this note
            return f"handed over {current.window.short}"
        cap = f"It reached max_hours ({cfg.recorder_max_hours:g}). " if at_cap else ""
        notify(f"znote stopped recording {current.window.series}", f"{cap}What was recorded is filed once the call is over. To delete it instead: {discard_command(cfg)}")
        return f"stopped {current.window.short}, filed when the call is over"
    return action


def saw_off(cfg: Config, short: str, now: datetime) -> None:
    """Tell the pipeline that the calendar had this meeting off (canceled, declined, moved) while it was recorded.

    The pipeline then reads the calendar again, and makes nothing of the recording until a reading
    made after this one (see pipeline._needs_a_later_reading). Forgotten after a day.
    """
    try:
        staging(cfg).mkdir(parents=True, exist_ok=True)
        _private(staging(cfg) / f"calendar-off-{short}", iso(now))
    except OSError as err:
        print(f"calendar-off mark not saved: {err}", flush=True)


def _waiting_shorts(seen: Watcher) -> set[str]:
    """The meetings that parts waiting in this call were recorded for."""
    found = set()
    for part, _ in seen.session:
        try:
            found.add(str(json.loads(_sidecar(part).read_text(encoding="utf-8"))["short"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def _start_call(cfg: Config, now: datetime, seen: Watcher, call: Call, popen: Callable[..., subprocess.Popen]) -> str:
    """Record a call that is not a followed meeting (every_call). Its note is made from its own inbox folder."""
    window = None
    if seen.last_call is not None:  # cleared when the call is over or another call is there: this is the same call
        window = seen.last_call[0]  # it goes on (after a dropout, a restart, ffmpeg ending or a hand-over that did not happen): same note
    seen.last_call = None
    going_on = window is not None
    window = window or call_window(cfg, now)
    if window.short in seen.given_up:
        _meeting_call(cfg, seen, True, now)
        return f"gave up on {window.short}"
    if seen.recorded.get(window.short, timedelta()) >= timedelta(hours=cfg.recorder_max_hours):
        _hold(cfg, seen, True, now)
        return f"call at max_hours: {window.short}"
    seen.current = begin(cfg, window, call, now, popen)
    seen.current.checked = now
    seen.current.before = seen.recorded.get(window.short, timedelta())
    seen.switching = None
    if going_on:
        return f"started call {window.short}, going on"
    notify(
        "znote is recording this Zoom call",
        f"It is not a followed meeting, so it gets a note of its own. {scope(cfg)} No one in the meeting sees a notice. "
        f"Tell the group, for example: \"{TELL_THE_GROUP}\" To stop: {stop_command(cfg)}. A patient or private call? Delete the recording: {discard_command(cfg)}",
    )
    return f"started call {window.short}"


def watch(config_path: Path, *, check_seconds: float = 10, clock: Callable[[], datetime] | None = None, run: Run = _run,
          rounds: int | None = None, check: Check = still_on, popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:  # fmt: skip
    """Check every few seconds, and at once when Zoom's streams change, until stopped. A shutdown or `znote record off` files what it has first."""
    old_mask = os.umask(0o077)  # every file the recorder or ffmpeg makes is readable by you alone
    try:
        _watch(config_path, check_seconds, clock, run, rounds, check, popen)
    finally:
        os.umask(old_mask)


def listen(wake: threading.Event, popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> subprocess.Popen | None:
    """Wake the watch loop when PipeWire reports a playback or capture stream opening, closing or pausing.

    `pactl subscribe` prints a line for each event ("Event 'remove' on sink-input #5964"), so a call
    that ends is seen within about a second, not only at the next check. None when pactl cannot run.
    """
    try:
        process = popen(["pactl", "subscribe"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None

    def read() -> None:
        for line in process.stdout or []:
            if "sink-input" in line or "source-output" in line:
                wake.set()

    threading.Thread(target=read, name="znote-streams", daemon=True).start()
    return process


def _point(cfg: Config) -> Path | None:
    """Write the pointer file (see pointer_path). Returns it, or None when it could not be written."""
    path = pointer_path()
    if path is None:
        return None
    try:
        _private(path, json.dumps({"staging": str(staging(cfg)), "pid": os.getpid()}))
    except OSError:
        return None
    return path


def _unpoint(path: Path | None) -> None:
    try:
        if path is not None and json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError, AttributeError):
        pass


def _watch(config_path: Path, check_seconds: float, clock: Callable[[], datetime] | None, run: Run, rounds: int | None, check: Check,
           popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:  # fmt: skip
    stopping: list[bool] = []
    wake = threading.Event()

    def stop(signal_number: int, _frame: object) -> None:
        stopping.append(signal_number == signal.SIGINT)  # Ctrl+C on `znote record watch` turns it off
        wake.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    now = clock or (lambda: datetime.now(timezone.utc))
    cfg = config_module.load(config_path)
    seen = Watcher(recorded=load_recorded(cfg, now()), hold_call=_held(cfg, now()), meeting_call=_held(cfg, now(), "meeting-call"))  # kept from earlier runs
    (staging(cfg) / "off").unlink(missing_ok=True)
    _recover(cfg, seen, leftovers(cfg), now())
    if not seen.session:
        _clear(cfg)
    if seen.heard is None:  # the call a saved flag is for, so that a new call frees what only the old one held
        known = frozenset().union(*[saved[1] for name in ("hold", "meeting-call") if (saved := _saved(cfg, name)) is not None])
        if known:
            seen.heard = Call("", "", streams=known)
    pointer = _point(cfg)
    recheck = Asker(check)
    listener: subprocess.Popen | None = None
    tried: datetime | None = None
    done = 0
    try:
        while not stopping and (rounds is None or done < rounds):
            try:
                cfg = config_module.load(config_path)  # `znote record add` and `remove` take effect without a restart
            except ConfigError as err:
                print(f"Config not read, kept the last one: {err}", flush=True)
            read = _windows(cfg, now())
            if read is not None:
                windows, synced = read
                what = step(cfg, now(), seen, find_call(run), windows, synced, popen=popen, check=check, recheck=recheck)
                if what not in ("wait", "keep"):
                    print(what, flush=True)
            done += 1
            if rounds is None:
                if (listener is None or listener.poll() is not None) and (tried is None or now() - tried >= LISTEN_RETRY):
                    tried, listener = now(), listen(wake)
                if wake.wait(check_seconds) and not stopping:
                    time.sleep(SETTLE)  # let Zoom open or close its other stream too
                wake.clear()
        off = staging(cfg) / "off"
        shut_down(cfg, seen, now(), final=any(stopping) or off.exists())
        off.unlink(missing_ok=True)
    finally:
        if listener is not None and listener.poll() is None:
            listener.terminate()
        _unpoint(pointer)


def shut_down(cfg: Config, seen: Watcher, now: datetime, final: bool = True) -> None:
    """The recorder is stopping. A stop or discard you asked for just before is honored first.

    `final` (`znote record off`, or Ctrl+C on `znote record watch`): what it has is filed now, and
    its time counted. Otherwise (a restart, the computer shutting down) the files stay in the
    recorder's folder with their sidecars, and wait as the start of the call when it runs again.
    """
    _asked(cfg, now, seen)
    if seen.current is not None:
        finish(seen.current.process)
        _count(cfg, seen, seen.current, now)  # so that max_hours still holds when the recorder starts again
        if final:
            _file_session(cfg, seen, seen.current, now)
        seen.current = None
    elif final:
        _file_session(cfg, seen)
    if final:
        _clear(cfg)
        return
    try:
        about = json.loads((staging(cfg) / "current.json").read_text(encoding="utf-8"))
        _private(staging(cfg) / "current.json", json.dumps({**about, "waiting": True}))
    except (OSError, ValueError, TypeError):
        pass


