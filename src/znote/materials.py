"""Find meeting material on disk and decide which meeting it belongs to.

Material is a host-authorized recording, a transcript or a summary. znote looks in two places:
  the Zoom recording folder   Zoom writes a folder per meeting when you record or save captions.
                              Zoom only lets a participant record after the host allows it.
  the inbox                   a folder you (or a synced share) drop host-shared files into.

Matching never uses the meeting title or the Zoom link, because several meetings can share
both. It uses time: when the material starts compared with when each followed meeting runs.
If two meetings fit about equally well, or a file carries only a date or only the time it was
saved, or a recording just misses a meeting znote is waiting for, nothing is filed and the file
waits for `znote assign`.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

AUDIO_EXT = {".m4a", ".mp3", ".wav", ".ogg", ".opus", ".flac", ".aac"}
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov"}
PARTIAL_EXT = {".zoom", ".tmp", ".part", ".crdownload", ".download"}
RANK = {"transcript": 3, "audio": 2, "summary": 1}

EARLY = timedelta(minutes=15)  # a recording may start this long before the meeting is scheduled to
LATE_SAVE = timedelta(hours=6)
NEAR = timedelta(minutes=30)  # a recording this close to a waiting meeting, but outside the rule, is offered for it  # a loose transcript saved up to this long after a meeting is offered for it
MIN_OVERLAP = 300.0  # seconds a recording must share with the scheduled time (or half its length, if shorter)

_ZOOM_FOLDER = re.compile(r"^(\d{4})-(\d{2})-(\d{2}) (\d{2})\.(\d{2})\.(\d{2})\b")
_GMT_STAMP = re.compile(r"GMT(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})")
_LOCAL_STAMP = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ _T](\d{2})[.:\-]?(\d{2})")
_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DROP_FOLDER = re.compile(r"\(([0-9a-f]{8})\)\s*$")
_SUMMARY_WORD = re.compile(r"(?<![a-z])(?:summary|recap)(?![a-z])", re.I)
_CHAT_WORD = re.compile(r"(?<![a-z])chat(?![a-z])", re.I)  # "chat.txt", "meeting_saved_new_chat.txt", not "Chatterjee"


@dataclass(frozen=True)
class Found:
    """One piece of material, ready to be matched."""

    path: Path  # the folder or loose file it was found as
    origin: str  # "zoom_folder" or "inbox"
    kind: str  # "transcript", "audio" or "summary"
    files: tuple[Path, ...]  # the files to read, in order
    summaries: tuple[Path, ...]  # host summary files that came with it
    unused: str  # other inputs that were present, for the source line
    started: datetime | None  # UTC start, when the name gives one
    day: date | None  # local date, when the name gives only that
    saved: datetime | None  # UTC time a loose Zoom file was written, when its name has no time
    short: str  # occurrence id from an inbox drop folder name, else ""
    fingerprint: str  # changes when the files change


@dataclass(frozen=True)
class Slot:
    """When a followed meeting runs."""

    key: str
    short: str
    start: datetime
    end: datetime


def classify(path: Path) -> str:
    """transcript, audio, video, summary, partial, ignore or unsupported."""
    name, ext = path.name.lower(), path.suffix.lower()
    if ext in PARTIAL_EXT or name.startswith("double_click_to_convert"):
        return "partial"
    if name.startswith(".") or name == "recording.conf" or name.endswith("~"):
        return "ignore"
    if ext in (".vtt", ".srt"):
        return "transcript"
    if ext in (".eml", ".html", ".htm"):
        return "summary"
    if ext in (".txt", ".md"):
        if "transcript" in name or "caption" in name:
            return "transcript"
        if _CHAT_WORD.search(name):
            return "ignore"  # chat is not a transcript
        return "summary" if _SUMMARY_WORD.search(name) else "transcript"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in VIDEO_EXT:
        return "video"
    return "unsupported"


def _inside(path: Path, root: Path) -> bool:
    """True for a real file or folder inside `root`. A symlink is never followed out of it.

    A synced or shared folder can carry links that point anywhere on this computer. Reading
    through one would put some other file's text into a note.
    """
    try:
        return not path.is_symlink() and path.resolve().is_relative_to(root)
    except OSError:
        return False


def _files(folder: Path, root: Path) -> list[Path]:
    return [p for p in sorted(folder.iterdir()) if p.is_file() and _inside(p, root)]


def _transcript_order(path: Path) -> tuple[int, float, str]:
    """Which transcript to read when a place holds several: the best format, and of those the one saved last."""
    name = path.name.lower()
    best = 0 if name.endswith(".vtt") else 1 if ("caption" in name or "transcript" in name) else 2
    try:
        saved = path.stat().st_mtime
    except OSError:
        saved = 0.0
    return best, -saved, name


def _has_words(path: Path) -> bool:
    """False for a transcript file with nothing said in it, so that audio next to it is used instead."""
    from .transcript import parse_transcript  # imported here: transcript.py does not need this module

    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            sample = handle.read(2_000_000)  # enough to tell, however large the file is
        return bool(parse_transcript(sample, path.name).lines)
    except OSError:
        return False


def readable(path: Path, roots: list[Path]) -> bool:
    """True for a real file inside one of the watched folders. Checked again right before a file is read.

    A file znote saw earlier can be swapped for a link to something else. This is the check that
    stops such a link from being followed.
    """
    try:
        if path.is_symlink() or not path.is_file():
            return False
        real = path.resolve()
        return any(real.is_relative_to(root.resolve()) for root in roots if root.is_dir())
    except OSError:
        return False


def converting(path: Path) -> bool:
    """True while a recording folder still holds one of Zoom's unconverted files or a partial download."""
    try:
        return path.is_dir() and any(classify(p) == "partial" for p in path.iterdir())
    except OSError:
        return False


def unit_for(path: Path, roots: list[Path]) -> Path:
    """The folder the scanner treats as one piece of material, for a file inside it.

    A file in a meeting's folder (one level below a watched folder) is known to znote by that
    folder. Using the same path everywhere keeps one recording from being recorded twice.
    """
    for root in roots:
        if root.is_dir() and path.is_file() and path.parent.parent == root.resolve():
            return path.parent
        if root.is_dir() and path.is_file() and path.parent == root.resolve() and download_key(path):
            return download_key(path)  # type: ignore[return-value]  # one file of a cloud download
    return path


def _fingerprint(files: tuple[Path, ...]) -> str:
    digest = hashlib.sha256()
    for path in files:
        info = path.stat()
        digest.update(f"{path.name}|{info.st_size}|{info.st_mtime_ns}\n".encode())
    return digest.hexdigest()[:20]


def settled(files: list[Path], now: datetime, settle_seconds: int) -> bool:
    """True when nothing in the group changed in the last `settle_seconds`."""
    if not files:
        return False
    newest = max(path.stat().st_mtime for path in files)
    return now.timestamp() - newest >= settle_seconds


def _build(
    path: Path, origin: str, files: list[Path], started: datetime | None, day: date | None, short: str, saved: datetime | None = None
) -> Found | None:
    """Pick the best input from a group of files. None when the group has nothing usable."""
    kinds: dict[str, list[Path]] = {}
    for item in files:
        kinds.setdefault(classify(item), []).append(item)
    transcripts = [p for p in sorted(kinds.get("transcript", []), key=_transcript_order) if _has_words(p)]
    audio = sorted(kinds.get("audio", [])) or sorted(kinds.get("video", []))
    summaries = tuple(sorted(kinds.get("summary", [])))
    if transcripts:
        kind, chosen = "transcript", (transcripts[0],)
        unused = "Audio or video was also present and was not needed." if audio else ""
        if len(transcripts) > 1:  # two formats of the same words, usually. Said, so a second part is not lost quietly.
            unused = f"{unused} {len(transcripts) - 1} more transcript file(s) in the same place were not used.".strip()
    elif audio:
        kind, chosen, unused = "audio", tuple(audio), ""
    elif summaries:
        kind, chosen, summaries, unused = "summary", summaries, (), ""
    else:
        return None
    return Found(path, origin, kind, chosen, summaries, unused, started, day, saved, short, _fingerprint(chosen + summaries))


def _folder_time(stamp: re.Match, tz: ZoneInfo | None) -> datetime | None:
    """The start time in a Zoom folder name, as UTC. None for an impossible date such as 2026-02-30.

    Zoom writes the computer's local time. `tz=None` reads it in this computer's own time zone,
    which is right even when your config names another one.
    """
    try:
        local = datetime(*(int(g) for g in stamp.groups()), tzinfo=tz)
        return local.astimezone(timezone.utc)  # a naive time is taken as this computer's local time
    except (ValueError, OverflowError, OSError):
        return None


def scan_zoom_folder(root: Path, tz: ZoneInfo | None, now: datetime, settle_seconds: int) -> list[Found]:
    """One Found per finished meeting folder in Zoom's local recording folder.

    An entry that cannot be read is skipped. It never stops the others.
    """
    found: list[Found] = []
    if not root.is_dir():
        return found
    root = root.resolve()
    downloads: dict[str, list[Path]] = {}
    for entry in sorted(root.iterdir()):
        try:
            if not _inside(entry, root):
                continue
            stamped = _GMT_STAMP.search(entry.name) if entry.is_file() else None
            if stamped:  # a cloud download someone kept here: its files are one recording, as in the inbox
                downloads.setdefault(stamped.group(0), []).append(entry)
                continue
            if entry.is_file() and classify(entry) == "transcript":
                # "Save transcript" may write a text file straight into this folder. Its name carries
                # no meeting time, so the time it was saved stands in for the end of the meeting.
                if settled([entry], now, settle_seconds):
                    started, day = _time_from_name(entry.name, tz)
                    saved = None if started or day else datetime.fromtimestamp(entry.stat().st_mtime, timezone.utc)
                    item = _build(entry, "zoom_folder", [entry], started, day, "", saved)
                    if item:
                        found.append(item)
                continue
            stamp = _ZOOM_FOLDER.match(entry.name) if entry.is_dir() else None
            started = _folder_time(stamp, tz) if stamp else None
            if started is None:
                continue
            files = _files(entry, root)
            if any(classify(p) == "partial" for p in files):
                continue  # Zoom is still converting the recording
            usable = [p for p in files if classify(p) in ("transcript", "audio", "video", "summary")]
            if not usable or not settled(files, now, settle_seconds):  # also Zoom's own recording.conf, which it writes last
                continue
            item = _build(entry, "zoom_folder", usable, started, None, "")
            if item:
                found.append(item)
        except OSError:
            continue
    for stamp, files in downloads.items():
        try:
            started, _ = _time_from_name(stamp, tz)
            item = _ready(root / stamp, files, started, None, "", now, settle_seconds, origin="zoom_folder")
            if item:
                found.append(item)
        except OSError:
            continue
    return found


def _time_from_name(name: str, tz: ZoneInfo | None) -> tuple[datetime | None, date | None]:
    """Read a start time, or at least a date, from a file or folder name. (None, None) when there is none."""
    try:
        gmt = _GMT_STAMP.search(name)
        if gmt:  # Zoom cloud recording downloads: GMT20261203-150210_Recording...
            return datetime(*(int(g) for g in gmt.groups()), tzinfo=timezone.utc), None
        local = _LOCAL_STAMP.search(name)
        if local:
            return datetime(*(int(g) for g in local.groups()), tzinfo=tz).astimezone(timezone.utc), None
        day = _DAY.search(name)
        if day:
            return None, date(*(int(g) for g in day.groups()))
    except (ValueError, OverflowError, OSError):
        pass  # digits that are not a real date or time
    return None, None


def scan_inbox(roots: list[Path], tz: ZoneInfo, now: datetime, settle_seconds: int) -> list[Found]:
    """Material in the inbox folders: drop folders, dated folders and loose files.

    An entry that cannot be read is skipped. It never stops the others.
    """
    found: list[Found] = []
    for root in roots:
        if not root.is_dir():
            continue
        root = root.resolve()
        loose: dict[str, list[Path]] = {}
        for entry in sorted(root.iterdir()):
            try:
                if entry.name.startswith((".", "_")) or not _inside(entry, root):
                    continue
                if entry.is_dir():
                    files = _files(entry, root)
                    drop = _DROP_FOLDER.search(entry.name)
                    started, day = (None, None) if drop else _time_from_name(entry.name, tz)
                    if not drop and started is None and day is None and files:
                        started, day = _time_from_name(files[0].name, tz)
                    item = _ready(entry, files, started, day, drop.group(1) if drop else "", now, settle_seconds)
                    if item:
                        found.append(item)
                elif entry.is_file():
                    gmt = _GMT_STAMP.search(entry.name)  # files of one Zoom download share this stamp
                    loose.setdefault(gmt.group(0) if gmt else entry.name, []).append(entry)
            except OSError:
                continue
        for files in loose.values():
            try:
                started, day = _time_from_name(files[0].name, tz)
                item = _ready(download_key(files[0]) or files[0], files, started, day, "", now, settle_seconds)
                if item:
                    found.append(item)
            except OSError:
                continue
    return found


def download_key(path: Path) -> Path | None:
    """The name znote keeps for a cloud download: its folder plus the time stamp its files share.

    The transcript, audio and video of one download are one piece of material. Naming it after
    the stamp, and not after one of the files, keeps it the same record when a file arrives
    later or is deleted. None for a file that carries no such stamp.
    """
    stamp = _GMT_STAMP.search(path.name)
    return path.parent / stamp.group(0) if stamp else None


def _download_files(key: Path) -> list[Path]:
    """The files on disk that belong to the download with this name."""
    if not key.parent.is_dir():
        return []
    return [p for p in sorted(key.parent.iterdir()) if p.is_file() and not p.is_symlink() and key.name in p.name]


def _ready(
    path: Path, files: list[Path], started: datetime | None, day: date | None, short: str, now: datetime, settle: int, origin: str = "inbox"
) -> Found | None:
    if any(classify(p) == "partial" for p in files):
        return None  # still downloading
    usable = [p for p in files if classify(p) in ("transcript", "audio", "video", "summary")]
    if not settled(usable, now, settle):
        return None
    return _build(path, origin, usable, started, day, short)


def describe(path: Path, origin: str = "inbox") -> Found | None:
    """A file, a folder or a download you point at by hand (`znote assign`). No time is read from its name."""
    if path.is_dir():
        files = [p for p in sorted(path.iterdir()) if p.is_file() and not p.is_symlink()]
    elif path.exists():
        files = [path]
    else:
        files = _download_files(path) if _GMT_STAMP.fullmatch(path.name) else []
    usable = [p for p in files if classify(p) in ("transcript", "audio", "video", "summary")]
    return _build(path, origin, usable, None, None, "")


def shown(row_path: str, files: list[str]) -> str:
    """A path that exists, for messages and for the command to copy.

    The record's own path if it is on disk. For a cloud download (which is named by its time
    stamp, not by a file) the first of its files that is still there.
    """
    if Path(row_path).exists():
        return row_path
    there = [name for name in files if Path(name).exists()] or [str(p) for p in _download_files(Path(row_path))]
    return there[0] if there else row_path


def all_files(row_path: str, files: list[Path]) -> list[Path]:
    """Every file whose change means "still being written": the whole recording folder, not only the files znote reads."""
    folder = Path(row_path)
    try:
        if folder.is_dir():
            return [p for p in folder.iterdir() if p.is_file() and not p.is_symlink()] or files
    except OSError:
        pass
    return files


def unsupported_files(roots: list[Path]) -> list[Path]:
    """Inbox files znote cannot read (for example .docx or .pdf), so `status` can say so."""
    hits: list[Path] = []
    for root in roots:
        if root.is_dir():
            root = root.resolve()
            for folder in [root, *(p for p in sorted(root.iterdir()) if p.is_dir() and _inside(p, root))]:
                hits += [p for p in _files(folder, root) if classify(p) == "unsupported" and not p.name.startswith((".", "_"))]
    return hits


def media_seconds(path: Path) -> float | None:
    """Length of an audio or video file, from ffprobe. None when it cannot be read."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
        )
        return float(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _overlap(started: datetime, seconds: float, slot: Slot) -> float:
    """Seconds a recording shares with a meeting's scheduled time."""
    ended = started + timedelta(seconds=seconds)
    return max(0.0, (min(ended, slot.end) - max(started, slot.start)).total_seconds())


def choose(found: Found, slots: list[Slot], tz: ZoneInfo, duration: Callable[[], float | None]) -> tuple[str, list[Slot]]:
    """Which meeting this material belongs to.

    Returns ("matched", [slot]), ("ambiguous", [slots that fit]) or ("unmatched", []).
    "ambiguous" means znote will not file it by itself: you confirm with `znote assign`.

    A recording fits a meeting when it starts between 15 minutes before the meeting and the
    meeting's scheduled end. When its length is known it must also share real time with the
    meeting. Something recorded after a followed meeting ended belongs to another call. A file
    that only carries a date, or only the time it was saved, is never filed automatically. A
    wrong match puts another conversation in your note, so when in doubt the answer is not "matched".
    """
    if found.short:
        hits = [s for s in slots if s.short == found.short]
        return ("matched", hits) if hits else ("unmatched", [])
    if found.started is not None:
        return _by_start(found.started, slots, duration)
    if found.saved is not None:
        # A loose transcript only says when it was saved. That is a hint and never a match: the
        # save can come well after the meeting, and another call may have ended in between.
        near = [s for s in slots if s.start - EARLY <= found.saved <= s.end + LATE_SAVE]
        return ("ambiguous", near) if near else ("unmatched", [])
    if found.day is not None:
        # A date without a time is also too weak to file something on its own.
        same_day = [s for s in slots if s.start.astimezone(tz).date() == found.day]
        return ("ambiguous", same_day) if same_day else ("unmatched", [])
    return "unmatched", []


def near_miss(started: datetime, slots: list[Slot]) -> list[Slot]:
    """Meetings a recording may belong to although it misses the rule: it began within half an hour of one.

    A meeting that started late or ran over looks like this. So does an unrelated call, which
    is why the answer is only offered to you and never filed.
    """
    near = [s for s in slots if s.start - NEAR <= started <= s.end + NEAR]
    return sorted(near, key=lambda s: abs((started - s.start).total_seconds()))


def _by_start(started: datetime, slots: list[Slot], duration: Callable[[], float | None]) -> tuple[str, list[Slot]]:
    """Match on a known start time (and length, when it can be read)."""
    near = [s for s in slots if s.start - EARLY <= started < s.end]
    if not near:
        return "unmatched", []  # decided without measuring the file. Most recordings on disk end here.
    seconds = duration()
    if seconds:
        near = [s for s in near if _overlap(started, seconds, s) >= min(MIN_OVERLAP, seconds / 2)]
    if len(near) <= 1:
        return ("matched", near) if near else ("unmatched", [])
    return _closest(started, near, seconds)


def _closest(started: datetime, near: list[Slot], seconds: float | None) -> tuple[str, list[Slot]]:
    """Several meetings fit this start time. Decide by overlap, then by distance, or give up."""
    if seconds:
        ranked = sorted(near, key=lambda s: _overlap(started, seconds, s), reverse=True)
        best, second = _overlap(started, seconds, ranked[0]), _overlap(started, seconds, ranked[1])
        if best > 0 and best >= 2 * second:
            return "matched", [ranked[0]]
        if best > 0:
            return "ambiguous", ranked
    ranked = sorted(near, key=lambda s: abs((started - s.start).total_seconds()))
    gap = abs((started - ranked[1].start).total_seconds()) - abs((started - ranked[0].start).total_seconds())
    if gap >= 20 * 60:
        return "matched", [ranked[0]]
    return "ambiguous", ranked
