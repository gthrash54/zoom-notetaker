"""Read the config file (TOML) and make the small edits the CLI offers.

Reading uses the standard library `tomllib`. Python has no TOML writer, so the edits
(`znote series enable`, `pause`, `add`) change single lines and leave every comment in place.
Each edit is checked by parsing the result before it replaces the file.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import tomllib
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from .kinds import DEFAULT_KIND, KINDS
from .text import atomic_write


class ConfigError(Exception):
    """The config file is missing, unreadable or has a wrong value."""


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(os.environ.get("ZNOTE_CONFIG") or Path(base).expanduser() / "znote" / "config.toml").expanduser()


def default_state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or "~/.local/state"
    return Path(base).expanduser() / "znote"


@dataclass(frozen=True)
class Series:
    """One recurring meeting on the allowlist."""

    name: str  # your own label, used in commands
    organizer: str  # organizer's email address. Must match.
    subject: str = ""  # invite subject. Used until series_id is pinned.
    series_id: str = ""  # Outlook's ID for the series. The reliable match.
    who: str = ""  # <who> part of the note file name
    topic: str = ""  # <topic> part of the note file name
    project: str = ""  # goes in the note's `project:` field
    kind: str = DEFAULT_KIND  # lab_meeting, journal_club, one_on_one, committee or general
    enabled: bool = True
    record: bool = False  # record this computer's audio while you attend (see recorder.py). Off unless you turn it on.


@dataclass(frozen=True)
class Config:
    path: Path
    state_dir: Path
    me_names: tuple[str, ...]
    tz: ZoneInfo
    # calendar
    calendar_source: str  # "graph" or "fixture"
    calendar_fixture: Path | None
    lookback_days: int
    lookahead_days: int
    refresh_minutes: int
    follow_tentative: bool
    notes_for_declined: bool
    # Microsoft Graph
    graph_tenant: str
    graph_client_id: str
    graph_scope: str
    graph_login: str  # "browser" or "device"
    graph_login_base: str
    graph_api_base: str
    # Zoom files
    recordings_dir: Path
    recording_tz: ZoneInfo | None  # the zone Zoom's folder names are in. None means this computer's own.
    settle_seconds: int
    grace_minutes: int
    inbox: Path
    extra_inboxes: tuple[Path, ...]
    # notes
    vault: Path
    notes_dir: Path
    filename: str
    transcript_in_note: bool
    placeholder_notes: bool
    waiting_days: int
    quiet_seconds: int  # a note changed this recently is left alone until the next pass
    # local models
    whisper_backend: str  # "voxtype", "command" or "none"
    whisper_command: tuple[str, ...]  # program and arguments. "{wav}" is replaced by the audio file.
    whisper_chunk_seconds: int
    terms: tuple[tuple[str, str], ...]  # (as heard, as it should read) for words speech-to-text gets wrong
    summary_backend: str  # "ollama" or "none"
    summary_url: str
    summary_model: str
    summary_autostart: bool
    # recording this computer's audio (only for series with record = true)
    recorder_early_minutes: int = 10  # may start this long before the scheduled start
    recorder_late_minutes: int = 30  # and keep going this long after the scheduled end
    recorder_stop_after_seconds: int = 30  # stops when Zoom's call audio has been gone this long
    recorder_max_hours: int = 4
    recorder_microphone: bool = True  # false: only what this computer plays is recorded, not your microphone
    recorder_every_call: bool = False  # true: every Zoom call you join is recorded, also one not on the calendar
    series: tuple[Series, ...] = field(default_factory=tuple)

    def find_series(self, name: str) -> Series:
        wanted = name.strip().casefold()
        hits = [s for s in self.series if s.name.casefold() == wanted]
        if len(hits) != 1:
            known = ", ".join(repr(s.name) for s in self.series) or "none"
            raise ConfigError(f"No series named {name!r} in {self.path}. Known series: {known}.")
        return hits[0]


KNOWN_KEYS = {
    "me": {"names", "timezone"},
    "paths": {"state"},
    "calendar": {"source", "fixture", "lookback_days", "lookahead_days", "refresh_minutes", "follow_tentative", "notes_for_declined"},
    "graph": {"tenant", "client_id", "scope", "login", "login_base", "api_base"},
    "zoom": {"recordings_dir", "timezone", "settle_seconds", "grace_minutes"},
    "inbox": {"path", "extra_paths"},
    "notes": {"vault", "folder", "filename", "transcript_in_note", "placeholder_notes", "waiting_days", "quiet_seconds"},
    "whisper": {"backend", "command", "chunk_seconds", "model", "program"},
    "summary": {"backend", "url", "model", "autostart"},
    "recorder": {"early_minutes", "late_minutes", "stop_after_seconds", "max_hours", "microphone", "every_call"},
}


def _section(data: dict, name: str) -> dict:
    """One table of the config. A key that znote does not know is an error, so a typo is not silently ignored."""
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table.")
    for key in value:
        if name in KNOWN_KEYS and key not in KNOWN_KEYS[name]:
            close = difflib.get_close_matches(key, KNOWN_KEYS[name], n=1)
            raise ConfigError(f"[{name}] has an unknown setting {key!r}." + (f" Did you mean {close[0]!r}?" if close else ""))
    return value


def _path(value: object, base: Path) -> Path:
    """Expand ~ and make a relative path relative to the config file's folder."""
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else (base / path)


def _choice(value: str, allowed: tuple[str, ...], where: str) -> str:
    if value not in allowed:
        raise ConfigError(f"{where} must be one of {', '.join(allowed)} (got {value!r}).")
    return value


def _get(table: dict, section: str, key: str, kind: type, default: object) -> object:
    """One setting, checked for its type. `kind` is str, int, bool or list (a list of text values)."""
    if key not in table:
        return default
    value = table[key]
    wrong = not isinstance(value, kind) or (kind is int and isinstance(value, bool))
    if kind is list and not wrong:
        wrong = not all(isinstance(item, str) for item in value)
    if wrong:
        wanted = {str: 'text in quotes', int: "a whole number", bool: "true or false", list: 'a list of text values, such as ["a", "b"]'}[kind]
        raise ConfigError(f"[{section}] {key} must be {wanted} (got {value!r}).")
    return value


CALLS = "Zoom calls"  # the series of recorded calls that are no followed meeting (every_call, or no calendar). Reserved.


def _series(raw: dict, index: int, calendar: bool = True) -> Series:
    """One [[series]] table. Without a calendar (source = "none"), a series only names a kind for
    recordings whose Zoom title matches it, so it needs no organizer and no series_id."""
    known = {"name", "organizer", "subject", "series_id", "who", "topic", "project", "kind", "enabled", "record"}
    extra = set(raw) - known
    if extra:
        raise ConfigError(f"[[series]] number {index + 1} has unknown keys: {', '.join(sorted(extra))}.")
    for key in known - {"enabled", "record"}:
        if not isinstance(raw.get(key, ""), str):
            raise ConfigError(f"[[series]] number {index + 1}: {key} must be text in quotes (got {raw[key]!r}).")
    for key, default in (("enabled", True), ("record", False)):
        if not isinstance(raw.get(key, default), bool):
            raise ConfigError(f"[[series]] number {index + 1}: {key} must be true or false (got {raw[key]!r}).")
    for key in ("name", "organizer") if calendar else ("name",):
        if not str(raw.get(key, "")).strip():
            raise ConfigError(f"[[series]] number {index + 1} needs a {key!r}.")
    if str(raw.get("name", "")).strip().casefold() == CALLS.casefold():
        raise ConfigError(f'[[series]] number {index + 1}: "{CALLS}" is the name znote gives calls that are no followed meeting. Give this series another name.')
    if calendar and not (raw.get("subject") or raw.get("series_id")):
        raise ConfigError(f"[[series]] {raw['name']!r} needs a subject or a series_id to match on.")
    return Series(
        name=str(raw["name"]).strip(),
        organizer=str(raw.get("organizer", "")).strip().lower(),
        subject=str(raw.get("subject", "")).strip(),
        series_id=str(raw.get("series_id", "")).strip(),
        who=str(raw.get("who", "")).strip(),
        topic=str(raw.get("topic", "")).strip(),
        project=str(raw.get("project", "")).strip(),
        kind=_choice(str(raw.get("kind", DEFAULT_KIND)), tuple(KINDS), f"[[series]] {raw['name']!r} kind"),
        enabled=bool(raw.get("enabled", True)),
        record=bool(raw.get("record", False)),
    )


def _terms(table: dict) -> tuple[tuple[str, str], ...]:
    """The [terms] table: "what speech to text writes" = "what was meant"."""
    for heard, actual in table.items():
        if not isinstance(actual, str) or not heard.strip():  # an empty replacement is fine: it removes a filler word
            raise ConfigError(f'[terms] {heard!r} must be text in quotes, for example "Kilo sort" = "Kilosort" (got {actual!r}).')
    return tuple((heard, actual) for heard, actual in table.items())


VOXTYPE_COMMAND = ("voxtype", "--quiet", "transcribe", "--engine", "whisper", "{wav}")


def _whisper_command(whisper: dict, base: Path) -> tuple[str, ...]:
    """The speech-to-text command.

    "voxtype" (Linux), "whisper.cpp" (macOS, Windows and Linux: whisper-cli and a model file),
    or "command", which names any local program that reads a 16 kHz WAV and prints the words.
    """
    command = tuple(_get(whisper, "whisper", "command", list, []))  # type: ignore[arg-type]  # checked whichever backend is on
    backend = str(whisper.get("backend", "voxtype"))
    if backend == "whisper.cpp":
        model = str(_get(whisper, "whisper", "model", str, ""))
        if not model:
            raise ConfigError('[whisper] backend = "whisper.cpp" needs model = "the model file", for example "~/whisper-models/ggml-base.en.bin".')
        found = "whisper-cpp" if not shutil.which("whisper-cli") and shutil.which("whisper-cpp") else "whisper-cli"  # older Homebrew builds name it whisper-cpp
        return (str(_get(whisper, "whisper", "program", str, found)), "-m", str(_path(model, base)), "-nt", "-np", "-f", "{wav}")
    if backend != "command":
        return VOXTYPE_COMMAND
    if not command or not any("{wav}" in part for part in command):
        raise ConfigError('[whisper] backend = "command" needs command = ["program", ..., "{wav}"].')
    return command


def _zone(name: object, where: str) -> ZoneInfo:
    try:
        return ZoneInfo(str(name))
    except Exception as err:
        raise ConfigError(f"{where} is not a known time zone: {err}") from err


def load(path: Path | None = None) -> Config:
    """Read and check the config file."""
    path = (path or default_config_path()).expanduser().absolute()  # absolute, so stored paths do not depend on where znote was started
    if not path.exists():
        raise ConfigError(f"No config file at {path}. Run `znote init` to create one.")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{path} is not valid TOML: {err}") from err
    base = path.parent

    me, cal, graph = _section(data, "me"), _section(data, "calendar"), _section(data, "graph")
    zoom, inbox, notes = _section(data, "zoom"), _section(data, "inbox"), _section(data, "notes")
    whisper, summary, paths = _section(data, "whisper"), _section(data, "summary"), _section(data, "paths")
    recorder = _section(data, "recorder")

    names = tuple(n.strip() for n in _get(me, "me", "names", list, []) if n.strip())  # type: ignore[union-attr]
    if not names:
        raise ConfigError("[me] names must list at least one name, for example names = [\"Jamie\"].")
    tz = _zone(_get(me, "me", "timezone", str, "America/Chicago"), "[me] timezone")
    recording_zone = _get(zoom, "zoom", "timezone", str, "system")
    if not _get(notes, "notes", "vault", str, ""):
        raise ConfigError("[notes] vault must be the path of your Obsidian vault.")
    vault = _path(notes["vault"], base)
    fixture = _get(cal, "calendar", "fixture", str, "")
    summary_url = str(_get(summary, "summary", "url", str, "http://127.0.0.1:11434")).rstrip("/")
    try:
        summary_host = urllib.parse.urlparse(summary_url).hostname
    except ValueError as err:  # "http://[::1:11434" (no closing bracket)
        raise ConfigError(f"[summary] url is not a valid address ({err}): {summary_url!r}") from err
    if summary_host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError(f"[summary] url must be on this computer (127.0.0.1, localhost or ::1), got {summary_url!r}. Meeting text is never sent anywhere else.")

    unknown = set(data) - set(KNOWN_KEYS) - {"terms", "series"}
    if unknown:
        raise ConfigError(f"Unknown section [{sorted(unknown)[0]}] in {path}. Sections: {', '.join(sorted(KNOWN_KEYS))}, terms, series.")
    listed = data.get("series", [])
    if not isinstance(listed, list) or not all(isinstance(raw, dict) for raw in listed):
        raise ConfigError("Each followed meeting needs its own [[series]] table, with double brackets.")
    source = _choice(str(_get(cal, "calendar", "source", str, "graph")), ("graph", "fixture", "none"), "[calendar] source")
    series = tuple(_series(raw, i, calendar=source != "none") for i, raw in enumerate(listed))
    labels = [s.name.casefold() for s in series]
    if len(labels) != len(set(labels)):
        raise ConfigError("Two [[series]] entries have the same name. Names must be unique.")

    def number(table: dict, section: str, key: str, default: int, low: int, high: int) -> int:
        value = int(_get(table, section, key, int, default))  # type: ignore[call-overload]
        if not low <= value <= high:
            raise ConfigError(f"[{section}] {key} must be between {low} and {high} (got {value}).")
        return value

    return Config(
        path=path,
        state_dir=_path(paths["state"], base) if _get(paths, "paths", "state", str, "") else default_state_dir(),
        me_names=names,
        tz=tz,
        calendar_source=source,
        calendar_fixture=_path(fixture, base) if fixture else None,
        lookback_days=number(cal, "calendar", "lookback_days", 14, 0, 366),
        lookahead_days=number(cal, "calendar", "lookahead_days", 14, 0, 366),
        refresh_minutes=number(cal, "calendar", "refresh_minutes", 30, 0, 10080),
        follow_tentative=bool(_get(cal, "calendar", "follow_tentative", bool, False)),
        notes_for_declined=bool(_get(cal, "calendar", "notes_for_declined", bool, False)),
        graph_tenant=str(_get(graph, "graph", "tenant", str, "")).strip(),
        graph_client_id=str(_get(graph, "graph", "client_id", str, "")).strip(),
        graph_scope=_choice(str(_get(graph, "graph", "scope", str, "Calendars.ReadBasic")), ("Calendars.ReadBasic", "Calendars.Read"), "[graph] scope"),
        graph_login=_choice(str(_get(graph, "graph", "login", str, "browser")), ("browser", "device"), "[graph] login"),
        graph_login_base=str(_get(graph, "graph", "login_base", str, "https://login.microsoftonline.com")).rstrip("/"),
        graph_api_base=str(_get(graph, "graph", "api_base", str, "https://graph.microsoft.com/v1.0")).rstrip("/"),
        recordings_dir=_path(_get(zoom, "zoom", "recordings_dir", str, "~/Documents/Zoom"), base),
        recording_tz=None if recording_zone == "system" else _zone(recording_zone, "[zoom] timezone"),
        settle_seconds=number(zoom, "zoom", "settle_seconds", 120, 0, 86400),
        grace_minutes=number(zoom, "zoom", "grace_minutes", 20, 0, 1440),
        inbox=_path(_get(inbox, "inbox", "path", str, "~/Documents/Zoom Inbox"), base),
        extra_inboxes=tuple(_path(p, base) for p in _get(inbox, "inbox", "extra_paths", list, [])),  # type: ignore[union-attr]
        vault=vault,
        notes_dir=vault / str(_get(notes, "notes", "folder", str, "Meetings")),
        filename=str(_get(notes, "notes", "filename", str, "{date} {topic}")),
        transcript_in_note=bool(_get(notes, "notes", "transcript_in_note", bool, False)),
        placeholder_notes=bool(_get(notes, "notes", "placeholder_notes", bool, True)),
        waiting_days=number(notes, "notes", "waiting_days", 30, 0, 3660),
        quiet_seconds=number(notes, "notes", "quiet_seconds", 30, 0, 86400),
        whisper_backend=_choice(str(_get(whisper, "whisper", "backend", str, "voxtype")), ("voxtype", "whisper.cpp", "command", "none"), "[whisper] backend"),
        whisper_command=_whisper_command(whisper, base),
        whisper_chunk_seconds=number(whisper, "whisper", "chunk_seconds", 60, 10, 1800),
        terms=_terms(_section(data, "terms")),
        summary_backend=_choice(str(_get(summary, "summary", "backend", str, "ollama")), ("ollama", "none"), "[summary] backend"),
        summary_url=summary_url,
        summary_model=str(_get(summary, "summary", "model", str, "gemma3:4b")),
        summary_autostart=bool(_get(summary, "summary", "autostart", bool, True)),
        recorder_early_minutes=number(recorder, "recorder", "early_minutes", 10, 0, 120),
        recorder_late_minutes=number(recorder, "recorder", "late_minutes", 30, 0, 240),
        recorder_stop_after_seconds=number(recorder, "recorder", "stop_after_seconds", 30, 5, 3600),
        recorder_max_hours=number(recorder, "recorder", "max_hours", 4, 1, 12),
        recorder_microphone=bool(_get(recorder, "recorder", "microphone", bool, True)),
        recorder_every_call=bool(_get(recorder, "recorder", "every_call", bool, False)),
        series=series,
    )


# ---- small, comment-preserving edits ----------------------------------------------------------

_SERIES_HEADER = re.compile(r"^\s*\[\[\s*series\s*\]\]\s*(#.*)?$")
_TABLE_HEADER = re.compile(r"^\s*\[\[?[^\[\]=]+\]\]?\s*(#.*)?$")


def _series_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """Line ranges (start, end) of each [[series]] table."""
    blocks = []
    for start, line in enumerate(lines):
        if not _SERIES_HEADER.match(line):
            continue
        end = len(lines)
        for j in range(start + 1, len(lines)):
            if _TABLE_HEADER.match(lines[j]):
                end = j
                break
        blocks.append((start, end))
    return blocks


def _find_block(lines: list[str], name: str) -> tuple[int, int]:
    for start, end in _series_blocks(lines):
        try:
            table = tomllib.loads("\n".join(lines[start + 1 : end]))
        except tomllib.TOMLDecodeError:
            continue
        if str(table.get("name", "")).strip().casefold() == name.strip().casefold():
            return start, end
    raise ConfigError(f"No [[series]] named {name!r} in the config file.")


def _save_checked(path: Path, lines: list[str], expected: dict) -> None:
    """Save the edited lines, but only if the file then reads exactly as `expected`.

    The edits are made line by line so your comments survive. A line editor can be fooled by
    unusual TOML (a multi-line text that happens to hold "enabled = true"), so the result is
    read back and compared before anything is written.
    """
    text = "\n".join(lines) + "\n"
    try:
        after = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"Refusing to save: the edit would break {path} ({err}).") from err
    if after != expected:
        raise ConfigError(f"znote could not make this change safely in {path}. Nothing was saved. Edit that entry by hand.")
    atomic_write(path.resolve(), text)  # through a symlink, so a config kept in a dotfiles folder stays linked


_ONE_VALUE = re.compile(r"""^\s*["']?[A-Za-z0-9_\-]+["']?\s*=\s*(?:"(?:[^"\\]|\\.)*"|'[^']*'|[^#"']*?)(\s*#.*)?$""")


def _trailing_comment(line: str) -> str:
    """The comment after a `key = value` line, with the spaces before it. "" when there is none.

    A "#" inside the quoted value is not a comment. A comment may hold quotes of its own.
    """
    found = _ONE_VALUE.match(line)
    return (found.group(1) or "") if found else ""


def set_series_key(path: Path, name: str, key: str, value: str | bool) -> None:
    """Set one key of one [[series]] table. Other lines and comments stay as they are."""
    lines = path.read_text(encoding="utf-8").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    expected = tomllib.loads("\n".join(lines) + "\n")
    for entry in expected.get("series", []):
        if str(entry.get("name", "")).strip().casefold() == name.strip().casefold():
            entry[key] = value
    start, end = _find_block(lines, name)
    rendered = f"{key} = {json.dumps(value, ensure_ascii=False)}"  # JSON strings and booleans are valid TOML
    for i in range(start + 1, end):
        if re.match(rf"""^\s*["']?{re.escape(key)}["']?\s*=""", lines[i]):
            lines[i] = rendered + _trailing_comment(lines[i])
            break
    else:
        last = max(i for i in range(start, end) if lines[i].strip())  # after the last filled line
        lines.insert(last + 1, rendered)
    _save_checked(path, lines, expected)


def append_series(path: Path, series: Series) -> None:
    """Add a [[series]] table at the end of the config file."""
    lines = path.read_text(encoding="utf-8").rstrip("\n").split("\n")
    expected = tomllib.loads("\n".join(lines) + "\n")
    added = {key: getattr(series, key) for key in ("name", "organizer", "subject", "series_id", "who", "topic", "project", "kind") if getattr(series, key)}
    expected.setdefault("series", []).append({**added, "enabled": series.enabled})
    block = ["", "[[series]]"]
    for key in ("name", "organizer", "subject", "series_id", "who", "topic", "project", "kind"):
        value = getattr(series, key)
        if value:
            block.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    block.append(f"enabled = {json.dumps(series.enabled)}")
    _save_checked(path, lines + block, expected)
