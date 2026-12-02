"""One pass of the notetaker. `znote run` and the timer both call `run()`.

A pass does five things, in order, and every step saves its result before the next starts.
That is what makes a repeated run harmless and an interrupted run safe to repeat:

  1. calendar   read the followed meetings and record moved, canceled and declined ones
  2. material   look for finished recordings, transcripts and summaries, match them by time
  3. process    transcript (existing one, else local Whisper), then local summary
  4. states     decide what every other occurrence is waiting for
  5. notes      write or update the Obsidian note of every occurrence that changed
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from collections.abc import Mapping
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import graph, materials, note, whisper
from .config import CALLS, Config, ConfigError  # CALLS: calls that are no followed meeting
from .events import Event, by_title, calendar_status, match_series, parse_event, shared_titles, title_key
from .kinds import DEFAULT_KIND, KINDS, Kind
from .materials import Found, Slot
from .state import State, from_iso, iso
from .summarize import LocalModel, Ollama, Summary, summarize
from .text import atomic_write, printable, redact, redact_title, safe_filename, scrub, shell_word, strf
from .transcript import Line, Transcript, apply_terms, parse_transcript, read_document, redacted
from .whisper import Unavailable

Fetch = Callable[[Config, datetime, datetime], list[dict]]
Transcribe = Callable[[list[Path], Path, int, tuple[str, ...]], Transcript]

STATUS_TEXT = {
    "scheduled": "Scheduled",
    "waiting": "Waiting for host material",
    "expired": "No host material received",
    "pending_transcription": "Recording found, transcript pending",
    "pending_summary": "Transcript saved, summary pending",
    "done": "Notes ready",
    "failed": "Could not process this meeting's material",
    "skipped": "Skipped",
}
_HAS_NOTE = ("waiting", "expired", "pending_transcription", "pending_summary", "done", "failed")
_TEMP_NAME = re.compile(r"\.znote-[A-Za-z0-9_]{4,16}\.tmp")
STILL_CHANGING = "a file for this meeting changed a moment ago and may still be being written"
HOLD_LIMIT = timedelta(minutes=30)  # how long a moved recording's new note waits for the old note to be cleaned
RETRY_FAILED = timedelta(minutes=60)  # how long to wait before trying failed material again
_KIND_NAME = {"transcript": "a transcript", "audio": "a recording", "summary": "a written summary"}


@dataclass
class Report:
    """What one pass did, in plain sentences."""

    lines: list[str] = field(default_factory=list)
    failures: int = 0  # new problems in this pass. `znote run` exits with an error when there are any.

    def add(self, text: str) -> None:
        self.lines.append(printable(redact(text)))  # a file name cannot smuggle control characters into the terminal or the log


def problem(state: State, report: Report, key: str, message: str) -> None:
    """Report a problem once. The same problem on the next pass stays quiet, so the timer does not nag."""
    message = printable(_TEMP_NAME.sub(".znote-tmp", redact(message)))  # a temporary file name differs on every try
    if state.get(f"problem:{key}") != message:
        state.put(f"problem:{key}", message)
        report.add(message)
        report.failures += 1


def resolved(state: State, key: str) -> None:
    if state.get(f"problem:{key}"):
        state.put(f"problem:{key}", "")


# ---- 1. calendar -----------------------------------------------------------------------------


def fetch_calendar(cfg: Config, start: datetime, end: datetime) -> list[dict]:
    """Raw calendarView events from the configured source. None without a calendar."""
    if cfg.calendar_source == "none":
        return []
    if cfg.calendar_source == "fixture":
        if cfg.calendar_fixture is None:
            raise ConfigError("[calendar] source is \"fixture\" but no fixture file is set.")
        data = json.loads(cfg.calendar_fixture.read_text(encoding="utf-8"))
        parsed = [(parse_event(raw, ""), raw) for raw in data["value"]]
        masters = data.get("masters") if isinstance(data.get("masters"), dict) else {}  # series masters, as GET /me/events/{id} has them
        events = [raw for event, raw in parsed if event.start < end and event.end > start]  # what calendarView returns
        return with_series_titles(cfg, events, lambda ids: {i: str(masters[i]["subject"]) for i in ids if isinstance(masters.get(i), dict) and "subject" in masters[i]})
    token = graph.access_token(cfg)
    return with_series_titles(cfg, graph.calendar_view(cfg, token, start, end), lambda ids: graph.series_subjects(cfg, token, ids))


def with_series_titles(cfg: Config, events: list[dict], lookup: Callable[[list[str]], dict[str, str]]) -> list[dict]:
    """Give each meeting of a series whose meetings in view were all changed one by one that series' own title.

    A renamed meeting ("Lab Meeting: budget") hides the title its series has ("Lab Meeting"), and
    the series' title decides which series of an organizer share a title (events.shared_titles).
    Asked only for organizers that an entry follows by title alone, since only there it matters.
    """
    by_title = {entry.organizer for entry in cfg.series if not entry.series_id and entry.organizer}

    def organizer(raw: dict) -> str:
        return str(((raw.get("organizer") or {}).get("emailAddress") or {}).get("address") or "").strip().lower()

    renamed = [raw for raw in events if raw.get("type") == "exception" and raw.get("seriesMasterId") and organizer(raw) in by_title]
    if not renamed:
        return events
    titles = {str(raw["seriesMasterId"]): str(raw.get("subject") or "") for raw in events if raw.get("type") == "occurrence" and raw.get("seriesMasterId")}
    wanted = sorted({str(raw["seriesMasterId"]) for raw in renamed} - set(titles))  # no plain meeting of the series in view: ask
    if wanted:
        titles.update(lookup(wanted))
    return [{**raw, "znoteSeriesSubject": titles[raw["seriesMasterId"]]} if raw in renamed and raw["seriesMasterId"] in titles else raw for raw in events]


def sync_calendar(cfg: Config, state: State, now: datetime, report: Report, fetch: Fetch, force: bool = False) -> None:
    """Bring the occurrence table in line with the calendar."""
    last = state.get("calendar_synced_utc")
    fresh = last and now - from_iso(last) < timedelta(minutes=cfg.refresh_minutes) and now >= from_iso(last)
    unchecked = _awaiting_check(cfg, state, now)
    if not force and fresh and not unchecked and not _recorded_soon(cfg, state, now, last) and not _recorder_news(cfg, last):
        return
    start, end = now - timedelta(days=cfg.lookback_days), now + timedelta(days=cfg.lookahead_days)
    if unchecked:  # the reading reaches back to every recorded meeting still waiting for it, however long ago it was
        start = min(start, *(from_iso(row["start_utc"]) for row in unchecked))
    try:
        raw_events = fetch(cfg, start, end)
        events = [parse_event(raw, state.salt()) for raw in raw_events]  # all of it, before anything is changed
    except graph.GraphError as err:
        return _calendar_failed(state, report, str(err))
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        return _calendar_failed(state, report, f"The calendar sent an event znote could not read ({type(err).__name__}: {err}). Nothing was changed.")
    shared = shared_titles(events, cfg.series)
    seen: set[str] = set()
    held: set[str] = set()
    for event in events:
        series = match_series(event, cfg.series, shared)
        if series is None:
            waiting = by_title(event, cfg.series)  # its title is one that two series share
            if waiting is None:
                continue
            seen.add(event.key)  # still on the calendar, so not "removed"
            held.add(waiting.name)
            if waiting.enabled and state.occurrence(event.key) is not None:
                _record(cfg, state, now, report, event, waiting.name)  # followed before the second series appeared: kept current
            continue
        seen.add(event.key)
        if series.enabled:
            _record(cfg, state, now, report, event, series.name)
    for entry in cfg.series:
        if entry.name in held and entry.enabled:
            problem(state, report, f"shared-title:{entry.name}", (
                f'"{entry.name}" follows a series by its title, and {entry.organizer} has more than one recurring series with that title. '
                f"No new meeting of either is followed until you pick one. `znote upcoming` lists them with the command for each."
            ))
        else:
            resolved(state, f"shared-title:{entry.name}")
    # A followed occurrence inside the window that the calendar no longer returns was deleted
    # by the organizer or removed from your calendar. `fetch` returns the whole window or raises,
    # so a meeting cannot look deleted because of a half-read calendar.
    inside = state.occurrences("start_utc >= ? AND end_utc <= ? AND cal_status != 'removed'", (iso(start), iso(end)))
    for row in inside:
        if row["series"] == CALLS:
            continue  # a recorded call, not a calendar meeting
        if row["key"] not in seen and is_active(cfg, row):
            state.update_occurrence(row["key"], now, cal_status="removed", note_stale=1)
            report.add(f"{row['series']} on {_day(cfg, row)}: no longer on your calendar.")
    for row in unchecked:  # this reading covered them, after their end (and after any mark of the recorder)
        state.put(f"checked-after-end:{row['key']}", iso(now))
    # Recorded last. If the pass is cut short before this line, the next pass reads the calendar again.
    state.put("calendar_error", "")
    state.put("calendar_read_from_utc", iso(start))  # what this reading covered: see _checked
    state.put("calendar_synced_utc", iso(now))
    resolved(state, "calendar")


def _recorded_soon(cfg: Config, state: State, now: datetime, last: str | None = None) -> bool:
    """True when a meeting the recorder may record starts within 20 minutes, is on now, or ended since the last reading.

    Then the calendar is read on every pass, so that a meeting declined or canceled at the last
    minute is not recorded, and once after its end, so that a recording of a meeting canceled
    meanwhile is not transcribed (see _process_one).
    """
    names = {s.name for s in cfg.series if s.enabled and (s.record or cfg.recorder_every_call)}
    if not names:
        return False
    since = min(now, from_iso(last)) if last else now
    rows = state.occurrences("start_utc <= ? AND end_utc >= ?", (iso(now + timedelta(minutes=20)), iso(since)))
    return any(row["series"] in names for row in rows)


def _calendar_failed(state: State, report: Report, why: str) -> None:
    """The calendar could not be read. Files are still processed. Said once, and shown by `znote status`."""
    state.put("calendar_error", redact(why))
    problem(state, report, "calendar", f"Calendar not read: {why}")


def _record(cfg: Config, state: State, now: datetime, report: Report, event: Event, series_name: str) -> None:
    status = calendar_status(event, cfg)
    row = state.occurrence(event.key)
    link = event.zoom
    if row is None:
        state.insert_occurrence(
            key=event.key, short=event.short, series=series_name, subject=event.subject,
            organizer=event.organizer_email, organizer_name=event.organizer_name,
            start_utc=iso(event.start), end_utc=iso(event.end),
            moved_from_utc=iso(event.original_start) if event.moved and event.original_start else None,
            cal_status=status, link_field=link.found_in if link else None,  # which field held the link, never the link
            state="scheduled", updated_utc=iso(now),
        )
        return
    changes: dict[str, object] = {}
    if row["start_utc"] != iso(event.start) or row["end_utc"] != iso(event.end):
        changes.update(start_utc=iso(event.start), end_utc=iso(event.end), moved_from_utc=row["moved_from_utc"] or row["start_utc"])
        report.add(f"{series_name}: moved to {strf(_local(cfg, event.start), '%a %b %-d, %-I:%M %p')}.")
    if row["cal_status"] != status:
        changes["cal_status"] = status
        wording = {"cancelled": "canceled by the organizer", "declined": "you declined", "accepted": "accepted", "not_accepted": "not accepted"}[status]
        report.add(f"{series_name} on {strf(_local(cfg, event.start), '%a %b %-d')}: {wording}.")
    for column, value in (("subject", event.subject), ("series", series_name), ("link_field", link.found_in if link else None)):
        if row[column] != value:
            changes[column] = value
    if changes:
        state.update_occurrence(event.key, now, note_stale=1, **changes)


# ---- shared helpers --------------------------------------------------------------------------


def _local(cfg: Config, moment: datetime) -> datetime:
    return moment.astimezone(cfg.tz)


def _day(cfg: Config, row: sqlite3.Row) -> str:
    return f"{strf(_local(cfg, from_iso(row['start_utc'])), '%a %b %-d')}"


CALL_FILE = ".znote-call.json"  # hidden, so not taken for material. In such a call's inbox folder: when it was, for the pass that makes its note


def is_active(cfg: Config, row: sqlite3.Row) -> bool:
    """True when the row's series is on the allowlist and not paused, or it is a recorded call."""
    return row["series"] == CALLS or any(s.name == row["series"] and s.enabled for s in cfg.series)


def _topic(path: Path) -> str:
    """The meeting's name from a Zoom folder or file name: "2026-12-02 12.01.00 Journal Club" gives "Journal Club"."""
    known = {".vtt", ".srt", ".txt", ".md", ".html", ".htm", ".eml", *materials.AUDIO_EXT, *materials.VIDEO_EXT}
    name = path.stem if path.suffix.lower() in known else path.name  # "12.01.00 Journal Club" has no extension
    for stamp in (materials._ZOOM_FOLDER, materials._GMT_STAMP, materials._LOCAL_STAMP):
        name = stamp.sub(" ", name)
    name = re.sub(r"(?i)\b(?:recording|meeting_saved_closed_caption|closed_caption|transcript|captions?|audio\d*|video\d*)\b", " ", name.replace("_", " "))
    return redact_title(re.sub(r"\s+", " ", name).strip(" -.")) or "Zoom meeting"


def add_file_meetings(cfg: Config, state: State, now: datetime, report: Report, scanned: list[Found]) -> None:
    """Without a calendar (source = "none"): each recording or transcript found is a meeting of its own.

    It is titled from Zoom's folder or file name and filed to that meeting at once, so nothing is
    matched by time. A [[series]] whose name or subject is that title gives it its kind.
    """
    for item in scanned:
        if item.short or state.material_at(item.path) is not None:
            continue  # a meeting's own inbox folder (a recorded call), or filed already
        files = [p for p in item.files if p.exists()]
        when = item.started or item.saved  # the time in the name, or when a loose Zoom file was saved
        if when is None and item.day:  # only a date: noon that day
            when = (datetime.combine(item.day, datetime.min.time(), cfg.tz) + timedelta(hours=12)).astimezone(timezone.utc)
        if when is None:  # nothing in the name: when the file was written
            when = datetime.fromtimestamp(min(p.stat().st_mtime for p in files), timezone.utc) if files else now
        try:
            length = _duration(item)
        except (OSError, ValueError):
            length = None
        topic = _topic(item.path)
        series = next((s.name for s in cfg.series if s.enabled and title_key("", s.subject or s.name) == title_key("", topic)), CALLS)
        key = f"file|{hashlib.sha1(str(item.path).encode()).hexdigest()[:16]}"
        if state.occurrence(key) is None:
            state.insert_occurrence(
                key=key, short=hashlib.sha1(key.encode()).hexdigest()[:8], series=series, subject=topic,
                organizer="", organizer_name="", start_utc=iso(when), end_utc=iso(when + timedelta(seconds=length or 0)),
                moved_from_utc=None, cal_status="accepted", link_field=None, state="scheduled", updated_utc=iso(now),
            )
            report.add(f"{topic} on {strf(_local(cfg, when), '%a %b %-d')}: found a {item.kind}. Its note follows.")
        save_material(state, now, item, "assigned", key, "")


def add_calls(cfg: Config, state: State, now: datetime, report: Report) -> None:
    """A meeting for each call the recorder filed that is not a followed meeting (every_call).

    The recorder writes CALL_FILE into the call's inbox folder. Its note is made like any other.
    """
    if not cfg.inbox.is_dir():
        return
    for folder in sorted(p for p in cfg.inbox.iterdir() if p.is_dir()):
        try:
            about = json.loads((folder / CALL_FILE).read_text(encoding="utf-8"))
            key, start, end = str(about["key"]), str(about["start_utc"]), str(about["end_utc"])
            from_iso(start), from_iso(end)  # noqa: B018  readable times, or the file is skipped
        except (OSError, ValueError, KeyError, TypeError):
            continue
        row = state.occurrence(key)
        if row is None:
            state.insert_occurrence(
                key=key, short=str(about["short"]), series=CALLS, subject=str(about.get("subject") or "Zoom call"),
                organizer="", organizer_name="", start_utc=start, end_utc=end, moved_from_utc=None,
                cal_status="accepted", link_field=None, state="scheduled", updated_utc=iso(now),
            )
            report.add(f"A Zoom call recorded at {strf(_local(cfg, from_iso(start)), '%-I:%M %p')} was added. Its note follows.")
        elif row["end_utc"] != end and row["state"] != "done":
            state.update_occurrence(key, now, end_utc=end)  # the call went on in a second file


def skip_reason(cfg: Config, row: sqlite3.Row) -> str:
    """Why this occurrence is not followed, or "" when it is."""
    status = row["cal_status"]
    if status == "cancelled":
        return "Canceled by the organizer"
    if status == "removed":
        return "No longer on your calendar"
    if status == "declined" and not cfg.notes_for_declined:
        return "You declined"
    if status == "not_accepted":
        return "Not accepted"
    return ""


def _work(cfg: Config, row: sqlite3.Row) -> Path:
    return cfg.state_dir / "work" / row["short"]


def _kind(cfg: Config, row: sqlite3.Row) -> Kind:
    series = next((s for s in cfg.series if s.name == row["series"]), None)
    return KINDS[series.kind if series else "general" if row["series"] == CALLS else DEFAULT_KIND]


def watched(cfg: Config) -> list[Path]:
    """The folders znote reads from."""
    return [cfg.recordings_dir, cfg.inbox, *cfg.extra_inboxes]


def usable_materials(cfg: Config, state: State, key: str, now: datetime | None = None) -> list[sqlite3.Row]:
    """Material matched to this occurrence that can be read right now.

    Every file must still be a real file inside a watched folder. A file you assigned by hand
    may be anywhere, but it must be a real file too, not a link. With `now`, a file that changed
    in the last `settle_seconds` does not count yet: it may still be being written.
    """
    rows = []
    for row in state.materials_for(key):
        files = [Path(p) for p in json.loads(row["files"]) + json.loads(row["summaries"])]
        by_hand = row["status"] == "assigned"
        try:
            real = bool(files) and all(materials.readable(p, watched(cfg)) or (by_hand and p.is_file() and not p.is_symlink()) for p in files)
            still = now is not None and (
                materials.converting(Path(row["path"])) or not materials.settled(materials.all_files(row["path"], files), now, cfg.settle_seconds)
            )
            if real and not still:
                rows.append(row)
        except OSError:
            continue  # it vanished while we looked
    return rows


def _stage(work: Path) -> dict | None:
    """What stage 1 saved: the transcript together with the record of where it came from."""
    try:
        return json.loads((work / "transcript.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _cached_for(work: Path) -> str:
    """The material set the saved transcript was made from, or "" when there is no saved transcript."""
    stage = _stage(work)
    return stage.get("used_set", "") if stage else ""


def drop_folder(cfg: Config, row: sqlite3.Row | Mapping[str, str]) -> Path:
    """The inbox folder for one occurrence. A file saved here cannot be matched to the wrong meeting."""
    day = _local(cfg, from_iso(row["start_utc"])).strftime("%Y-%m-%d")
    return cfg.inbox / f"{day} {safe_filename(row['subject'], 60)} ({row['short']})"


# ---- 2. material -----------------------------------------------------------------------------


def _slots(cfg: Config, state: State) -> list[Slot]:
    rows = [r for r in state.occurrences() if is_active(cfg, r) and not skip_reason(cfg, r)]
    return [Slot(r["key"], r["short"], from_iso(r["start_utc"]), from_iso(r["end_utc"])) for r in rows]


def _duration(found: Found) -> float | None:
    if found.kind == "audio":
        lengths = [materials.media_seconds(path) for path in found.files]
        return sum(lengths) if all(lengths) else None  # type: ignore[arg-type]
    if found.kind == "transcript":
        return parse_transcript(found.files[0].read_text(encoding="utf-8", errors="replace")).duration
    return None


def _used_by(state: State, row: sqlite3.Row) -> sqlite3.Row | None:
    """The occurrence whose transcript or note was built from this material, if any."""
    owner = state.occurrence(row["occurrence_key"]) if row["occurrence_key"] else None
    if owner is not None and any(part.split(":")[0] == str(row["id"]) for part in owner["used_set"].split(",") if part):
        return owner
    return None


def _in_use(cfg: Config, state: State, row: sqlite3.Row) -> bool:
    """True when a finished note, or a saved transcript, was built from this material. Only such a match is no longer reopened."""
    owner = _used_by(state, row)
    if owner is None:
        return False
    return owner["state"] == "done" or (owner["state"] in ("pending_summary", "failed") and _cached_for(_work(cfg, owner)) == owner["used_set"] != "")


def _scan(cfg: Config, state: State, now: datetime, report: Report) -> list[Found]:
    found: list[Found] = []
    for name, scan in (
        ("zoom", lambda: materials.scan_zoom_folder(cfg.recordings_dir, cfg.recording_tz, now, cfg.settle_seconds)),
        ("inbox", lambda: materials.scan_inbox([cfg.inbox, *cfg.extra_inboxes], cfg.tz, now, cfg.settle_seconds)),
    ):
        try:
            found += scan()
            resolved(state, f"scan:{name}")
        except (OSError, ValueError) as err:  # an unreadable folder must not stop everything else
            problem(state, report, f"scan:{name}", f"Could not read the {'Zoom recording folder' if name == 'zoom' else 'inbox'}: {err}")
    return found


def collect(cfg: Config, state: State, now: datetime, report: Report) -> None:
    """Find finished material and attach each piece to the one meeting it belongs to.

    A match is looked at again on every pass until a note has been built from it, so a calendar
    change that makes it ambiguous is noticed. Whatever is not certain is offered to you under
    NEEDS YOU and never filed: a weak hint (a date, a save time), a recording that just misses a
    meeting, and a second recording for a meeting that already has one.
    """
    slots = _slots(cfg, state)
    states = {r["key"]: r["state"] for r in state.occurrences()}
    over = [slot for slot in slots if slot.end <= now]
    scanned = _scan(cfg, state, now, report)
    if cfg.calendar_source == "none":
        add_file_meetings(cfg, state, now, report, scanned)
    here = {str(item.path) for item in scanned}
    for key in state.problems():
        if key.startswith("material:") and key[len("material:") :] not in here:
            resolved(state, key)  # the file that could not be read is gone
    _forget_missing(state, here)
    for item in scanned:
        row = state.material_at(item.path)
        if row is not None and row["status"] == "assigned":
            if row["fingerprint"] != item.fingerprint:  # you assigned it by hand: keep that, note the new files
                save_material(state, now, item, "assigned", row["occurrence_key"], "")
            continue
        if row is not None and row["status"] == "empty":
            if row["fingerprint"] == item.fingerprint:
                continue  # it had no words in it, and it has not changed
            if row["occurrence_key"]:  # you had assigned it by hand, and the file is different now
                _try_again_by_hand(cfg, state, now, report, item, row)
                continue
        if row is not None and row["status"] == "matched" and _in_use(cfg, state, row):
            if row["fingerprint"] != item.fingerprint:  # the files changed. The match does not: a finished note keeps its recording.
                save_material(state, now, item, "matched", row["occurrence_key"], "")
            continue
        try:
            status, hits = materials.choose(item, slots, cfg.tz, lambda item=item: _duration(item))
        except OSError as err:
            problem(state, report, f"material:{item.path}", f"Could not read {item.path.name}: {err}")
            continue
        resolved(state, f"material:{item.path}")
        if status == "ambiguous" and item.started is None:
            # A date or a save time is a weak hint. It is only worth your attention for a meeting that still lacks a note.
            hits = [slot for slot in hits if states.get(slot.key) != "done"]
            status = "ambiguous" if hits else "unmatched"
        if status == "matched" and _has_another(cfg, state, hits[0].key, item, row):
            status = "extra"  # that meeting already has a recording. Another one is added, or takes its place, only on your word.
        if status == "unmatched" and item.started is not None:
            # A meeting that began late or ran over leaves a recording just outside the rule. So does an unrelated call.
            near = materials.near_miss(item.started, over)
            grace = timedelta(minutes=cfg.grace_minutes)
            lacking = [
                slot for slot in near
                if states.get(slot.key) == "waiting" or (states.get(slot.key) == "scheduled" and now >= slot.end + grace and not usable_materials(cfg, state, slot.key))
            ]
            having = [slot for slot in near if states.get(slot.key) == "done" or usable_materials(cfg, state, slot.key)]
            if lacking:
                status, hits = "ambiguous", lacking
            elif having:
                status, hits = "extra", having[:1]
        key = hits[0].key if status == "matched" else None
        candidates = ",".join(slot.short for slot in hits) if status in ("ambiguous", "extra") else ""
        if row is None and status == "unmatched":
            if item.origin == "inbox":
                # The inbox is only for znote, so a file there that fits nothing is worth a hint.
                # (The Zoom folder holds every recording you ever made. Those are left alone.)
                save_material(state, now, item, "unmatched", None, "")
                report.add(f"{_KIND_NAME[item.kind].capitalize()} in the inbox fits no followed meeting. Run `znote status` to assign it.")
            continue  # nothing to do with a followed meeting
        if row is not None and (row["status"], row["occurrence_key"], row["fingerprint"], row["candidates"]) == (status, key, item.fingerprint, candidates):
            continue  # same answer as last time
        previous = _used_by(state, row) if row is not None and row["occurrence_key"] != key else None
        if previous is not None:  # it now belongs elsewhere: the meeting it was matched to must not keep its text
            _forget_material(cfg, state, now, previous)
            if key:
                state.put(f"hold:{key}", iso(now))  # its new note waits until the old one is cleaned
        told = row is not None and (row["status"], row["candidates"]) == (status, candidates)  # only the files changed
        save_material(state, now, item, status, key, candidates)
        place = f"{_KIND_NAME[item.kind].capitalize()} in the {_origin_name(item.origin)}"
        if status == "matched":
            report.add(f"Found {_KIND_NAME[item.kind]} for {state.occurrence(key)['series']} in the {_origin_name(item.origin)}.")
        elif status == "ambiguous" and not told:
            why = "fits more than one meeting" if len(hits) > 1 else f"may belong to {state.occurrence(hits[0].key)['series']}, but its name and time do not settle it"
            report.add(f"{place} {why}. Run `znote status` to confirm it.")
        elif status == "extra" and not told:
            report.add(f"{place} may be another part of {state.occurrence(hits[0].key)['series']}, which already has a recording. Run `znote status` to add it.")
    for row in state.materials("empty"):  # set aside, assigned by you, and not seen by the scan (it may lie anywhere)
        if row["occurrence_key"] and row["path"] not in here:
            try:
                item = materials.describe(Path(row["path"]), row["origin"]) if Path(row["path"]).exists() else None
            except OSError:
                item = None
            if item is not None and item.fingerprint != row["fingerprint"]:
                _try_again_by_hand(cfg, state, now, report, item, row)


def _has_another(cfg: Config, state: State, key: str, item: Found, row: sqlite3.Row | None) -> bool:
    """True when this recording must not go to the meeting by itself, because the meeting already has one.

    A finished note (or a saved transcript) is never handed to a different recording on the strength of its time alone,
    wherever that recording lies and whatever it is made of: a call in the time left when a
    meeting ended early looks exactly like that. A file in the meeting's own inbox folder is
    your word, and so is `znote assign`. Before a note is finished, the first recording from a
    place holds it against a second one from the same place.
    """
    owner = state.occurrence(key)
    used = {part.split(":")[0] for part in owner["used_set"].split(",") if part} if owner is not None else set()
    # "Finished" here also covers a note whose summary is being made again (`znote summarize`): its transcript is saved.
    done = owner is not None and (owner["state"] == "done" or bool(_cached_for(_work(cfg, owner))))
    mine = row is not None and row["status"] == "matched" and row["occurrence_key"] == key
    if mine and (not done or str(row["id"]) in used):
        return False  # this is the one it has
    if done and not item.short:
        if mine:
            # Matched before the note was made, but the note was made from something else. A weaker
            # input stays where it is, unused. One that is as good or better (its captions arrived
            # later, say) would take the note over, so it is offered like any other recording.
            stage = _stage(_work(cfg, owner)) if owner is not None else None
            return stage is None or materials.RANK[item.kind] >= materials.RANK.get(stage["kind"], 0)
        return True
    others = [m for m in usable_materials(cfg, state, key) if m["origin"] == item.origin and (row is None or m["id"] != row["id"])]
    if item.origin == "zoom_folder":
        return bool(others)  # each folder there is a recording of its own, with captions or without
    return any(m["kind"] == item.kind for m in others)  # in the inbox, a transcript may still replace a summary


def _forget_missing(state: State, here: set[str]) -> None:
    """Drop the record of a file that waited for you (under NEEDS YOU) and is gone now."""
    for status in ("ambiguous", "unmatched", "extra", "empty"):
        for row in state.materials(status):
            if row["occurrence_key"]:
                continue  # set aside, but assigned by you: remembered until you say otherwise
            gone = not any(Path(name).exists() for name in json.loads(row["files"]))  # an emptied folder counts as gone too
            if row["path"] not in here and gone:
                state.db.execute("DELETE FROM material WHERE id = ?", (row["id"],))
    state.db.commit()


def _try_again_by_hand(cfg: Config, state: State, now: datetime, report: Report, item: Found, row: sqlite3.Row) -> None:
    """A file you assigned had no words in it and was set aside. It has changed: use it for that meeting after all."""
    target = state.occurrence(row["occurrence_key"])
    if target is None:
        return
    save_material(state, now, item, "assigned", target["key"], "")
    _rebuild_by_hand(cfg, state, now, target)
    report.add(f"{target['series']} on {_day(cfg, target)}: {redact(item.path.name)} has changed and is read again.")


def _rebuild_by_hand(cfg: Config, state: State, now: datetime, target: sqlite3.Row) -> None:
    """What you assign by hand wins. The meeting is built again from it, and text from an earlier file leaves its note."""
    if target["state"] in ("done", "failed") or target["used_set"]:
        shutil.rmtree(_work(cfg, target), ignore_errors=True)
        state.update_occurrence(target["key"], now, state="scheduled", detail="", source="", used_set="", retry_after_utc=None, clear_note=1, note_stale=1)
    else:
        state.update_occurrence(target["key"], now, note_stale=1)


def save_material(state: State, now: datetime, item: Found, status: str, key: str | None, candidates: str) -> int:
    """Record one piece of material and the meeting it belongs to."""
    return state.save_material(
        item.path, now, fingerprint=item.fingerprint, kind=item.kind, origin=item.origin,
        files=json.dumps([str(p) for p in item.files]), summaries=json.dumps([str(p) for p in item.summaries]),
        unused=item.unused, occurrence_key=key, status=status, candidates=candidates,
        started_utc=iso(item.started) if item.started else None,
    )


def reassign(cfg: Config, state: State, now: datetime, path: Path, target: sqlite3.Row, add: bool = False) -> str:
    """Attach the material at `path` to `target` by hand (`znote assign`).

    It replaces whatever the meeting was built from. With `add`, it is used together with what
    the meeting already has (a recording that came in two parts). If znote already knows this
    material (the same path, the folder it is in, or a file inside it), that record is moved
    instead of adding a second one, and the meeting it came from is reset so its note no longer
    shows the wrong transcript. Returns a sentence saying what was done.
    """
    roots = [root.resolve() for root in watched(cfg) if root.is_dir()]
    given = path.resolve()
    if given in roots:
        raise ConfigError(f"{given} is a whole watched folder. Give one meeting's own folder or file.")
    skipped = skip_reason(cfg, target)
    if skipped:
        raise ConfigError(
            f"{target['series']} on {_day(cfg, target)} is not followed ({skipped.lower()}), so no note is written for it. "
            "znote follows the occurrences you accepted in Outlook."
        )
    path = materials.unit_for(given, roots)
    if path != given and path.is_dir():  # a file inside a meeting's folder. znote reads such a folder as one recording.
        whole = materials.describe(path)
        if whole is None or given not in (*whole.files, *whole.summaries):
            reads = " and ".join(p.name for p in whole.files) if whole else "nothing"
            raise ConfigError(
                f"{given.name} is in a folder that znote reads as one recording, and from that folder it uses {reads}. "
                f"Move {given.name} into a folder of its own, or into the inbox folder of the meeting it belongs to."
            )
        others = [p.name for p in (*whole.files, *whole.summaries) if p != given]
        if others:  # assigning this file would bring the others in with it
            raise ConfigError(
                f"{given.name} is in a folder that znote reads as one recording, together with {', '.join(others)}. "
                f"To use them all, give the folder: znote assign {shell_word(str(path))} {target['short']}. "
                f"To use {given.name} alone, move it into a folder of its own first."
            )
    inside = [m for m in state.all_materials() if path in Path(m["path"]).parents]
    if len(inside) > 1:
        raise ConfigError(f"{path} holds {len(inside)} recordings. Give one meeting's own folder or file.")
    known = [m for m in state.all_materials() if Path(m["path"]) == path or Path(m["path"]) in path.parents or str(given) in json.loads(m["files"])] or inside
    in_zoom_folder = cfg.recordings_dir.is_dir() and path.is_relative_to(cfg.recordings_dir.resolve())
    described = None if known else materials.describe(path, "zoom_folder" if in_zoom_folder else "inbox")
    if not known and described is None:
        raise ConfigError("That file type cannot be read. Use .vtt, .srt, .txt, .md, .html, .eml, or an audio or video file.")
    keep = {m["id"] for m in known}
    if add:
        # What the note was made from becomes "by hand" too, so the two parts are joined. Other
        # recordings that merely fit the meeting's time are not pulled in with them.
        used = {int(part.split(":")[0]) for part in target["used_set"].split(",") if part}
        present = usable_materials(cfg, state, target["key"])
        base = [m for m in present if m["id"] in used] if used else (_pick_group(present, "") if present else [])
        if used and len(base) < len(used):
            raise ConfigError(
                "A file this note was made from is no longer where it was, so the parts cannot be joined. "
                "Put it back, or run `znote assign` without --add to make the note from this file alone."
            )
        for m in base:
            state.db.execute("UPDATE material SET status = 'assigned', candidates = '' WHERE id = ?", (m["id"],))
    else:
        # An earlier assignment to this meeting is dropped. That file goes back to being matched by time.
        for old in state.materials_for(target["key"]):
            if old["status"] == "assigned" and old["id"] not in keep:
                state.db.execute("DELETE FROM material WHERE id = ?", (old["id"],))
    state.db.commit()
    moved_from: list[str] = []
    for row in known:
        previous = state.occurrence(row["occurrence_key"]) if row["occurrence_key"] else None
        if previous is not None and previous["key"] != target["key"]:
            # Reset the old meeting first. If znote is interrupted right here, the file still belongs
            # to the old meeting, which simply processes it again: nothing is left half moved.
            _forget_material(cfg, state, now, previous)
            state.put(f"hold:{target['key']}", iso(now))  # the new note waits until the old one is cleaned
            moved_from.append(previous["series"])
        state.db.execute("UPDATE material SET status = 'assigned', occurrence_key = ?, candidates = '' WHERE id = ?", (target["key"], row["id"]))
        state.db.commit()
    if described is not None:
        save_material(state, now, described, "assigned", target["key"], "")
    _rebuild_by_hand(cfg, state, now, target)
    return f"{'Added' if add else 'Assigned'} to {target['series']} ({target['short']})." + (f" Taken away from {', '.join(moved_from)}." if moved_from else "")


def _forget_material(cfg: Config, state: State, now: datetime, row: sqlite3.Row) -> None:
    """Put an occurrence back to "nothing received" after its material was assigned elsewhere."""
    shutil.rmtree(_work(cfg, row), ignore_errors=True)
    state.update_occurrence(row["key"], now, state="scheduled", detail="", source="", used_set="", retry_after_utc=None, clear_note=1, note_stale=1)


def _origin_name(origin: str) -> str:
    return "Zoom recording folder" if origin == "zoom_folder" else "inbox"


# ---- 3. process ------------------------------------------------------------------------------


def _pick_group(rows: list[sqlite3.Row], used_set: str) -> list[sqlite3.Row]:
    """The material to build the note from.

    What you assigned by hand comes first. Otherwise the best kind wins (transcript, then audio,
    then a written summary), and material already in use is kept unless something better exists.
    """
    by_hand = [r for r in rows if r["status"] == "assigned"]
    if by_hand:  # every part you assigned, of the best kind among them, in the order you gave them
        best = max(materials.RANK[r["kind"]] for r in by_hand)
        return sorted((r for r in by_hand if materials.RANK[r["kind"]] == best), key=lambda r: r["id"])
    used_ids = {int(part.split(":")[0]) for part in used_set.split(",") if part}
    best = max(materials.RANK[r["kind"]] for r in rows)
    used = [r for r in rows if r["id"] in used_ids]
    if used and materials.RANK[used[0]["kind"]] >= best:
        kind, origin = used[0]["kind"], used[0]["origin"]
    else:
        top = [r for r in rows if materials.RANK[r["kind"]] == best]
        prefer = "inbox" if top[0]["kind"] == "transcript" else "zoom_folder"
        kind, origin = top[0]["kind"], (prefer if any(r["origin"] == prefer for r in top) else top[0]["origin"])
    group = [r for r in rows if r["kind"] == kind and r["origin"] == origin]
    return sorted(group, key=lambda r: (r["started_utc"] or "", r["id"]))


def _total_size(group: list[sqlite3.Row]) -> int:
    """Bytes in the files of this material, to tell later whether a file has grown."""
    total = 0
    for row in group:
        for name in json.loads(row["files"]) + json.loads(row["summaries"]):
            try:
                total += Path(name).stat().st_size
            except OSError:
                pass
    return total


def _join(parts: list[Transcript]) -> Transcript:
    """Several recordings of one meeting, back to back."""
    lines: list[Line] = []
    offset = 0.0
    for part in parts:
        lines += [Line(None if l.seconds is None else l.seconds + offset, l.speaker, l.text) for l in part.lines]
        offset += (part.duration or 0.0) + 1.0
    return Transcript(tuple(lines), approx_times=any(p.approx_times for p in parts))


def _source_text(group: list[sqlite3.Row], how: str) -> str:
    first = group[0]
    files = [Path(f).name for row in group for f in json.loads(row["files"] or "[]")]
    if first["origin"] == "zoom_folder":
        place = "Zoom's local recording folder on this computer (you attended)"
    elif files and all(name.startswith("znote recording ") for name in files):
        place = "znote's recording of this computer's audio while you attended (no recording notice was shown in Zoom)"
    else:
        place = "the inbox (a file you or the host put there)"
    if first["status"] == "assigned":
        place += ", assigned to this meeting by you"
    count = f" {len(group)} files, joined in order." if len(group) > 1 else ""
    return f"{place}. Input used: {how}.{count} {first['unused']}".strip()


def _pending(cfg: Config, state: State, now: datetime, report: Report, row: sqlite3.Row, new_state: str, why: str, used_set: str, source: str = "") -> None:
    """Record that a step could not run yet. Reported once, then tried again on every pass."""
    if (row["state"], row["detail"], row["used_set"]) != (new_state, why, used_set):
        state.update_occurrence(row["key"], now, state=new_state, detail=why, used_set=used_set, source=source or row["source"], note_stale=1)
        report.add(f"{row['series']} on {_day(cfg, row)}: {STATUS_TEXT[new_state].lower()} ({why}).")


class _SetAside(Exception):
    """The chosen material had no words in it and was set aside. Other material may still work."""


def build_transcript(cfg: Config, state: State, now: datetime, report: Report, row: sqlite3.Row, group: list[sqlite3.Row], transcribe: Transcribe) -> bool:
    """Stage 1: read or make the transcript and save it. False when it has to wait."""
    used_set = ",".join(f"{r['id']}:{r['fingerprint']}" for r in group)
    work = _work(cfg, row)
    material_kind = group[0]["kind"]
    files = [Path(p) for r in group for p in json.loads(r["files"])]
    host_summary = scrub("\n\n".join(read_document(Path(p)) for r in group for p in json.loads(r["summaries"])))  # as whole text

    if material_kind == "transcript":
        # Links and labelled values go first, as whole text, so that "Passcode: X" cannot be read as a speaker.
        # Whole sentences are removed after parsing (redacted() below), once caption fragments are joined.
        transcript = _join([parse_transcript(redact(p.read_text(encoding="utf-8", errors="replace")), p.name) for p in files])
        how, label = "the transcript file", "from the transcript file"
    elif material_kind == "summary":
        host_summary = scrub("\n\n".join(read_document(p) for p in files))  # as whole text, before it is cut into lines
        transcript = Transcript(tuple(Line(None, "", text.strip()) for text in host_summary.splitlines() if text.strip()))
        how, label = "the host's written summary. No transcript or recording was available", ""
    else:
        cache = work / f"whisper-{hashlib.sha256(used_set.encode()).hexdigest()[:16]}.json"
        if cache.exists():
            transcript = Transcript.from_json(cache.read_text(encoding="utf-8"))
        else:
            waiting = _source_text(group, "the audio recording, not transcribed yet")
            if cfg.whisper_backend == "none":
                _pending(cfg, state, now, report, row, "pending_transcription", "local transcription is turned off in the config", used_set, waiting)
                return False
            try:
                transcript = transcribe(files, work / cache.stem, cfg.whisper_chunk_seconds, cfg.whisper_command)
            except Unavailable as why:
                _pending(cfg, state, now, report, row, "pending_transcription", str(why), used_set, waiting)
                return False
            transcript = redacted(transcript)
            atomic_write(cache, transcript.to_json())
        how = f"the audio recording, transcribed on this computer ({whisper.model_name(cfg.whisper_command)})"
        label = "from audio, times are approximate"
    if not transcript.lines and material_kind != "summary" and host_summary.strip():
        # Nothing was said in the recording, but the host's written summary came with it. Use that.
        material_kind = "summary"
        transcript = Transcript(tuple(Line(None, "", text.strip()) for text in host_summary.splitlines() if text.strip()))
        how, label = "the host's written summary. The recording that came with it had no words in it", ""
    if not transcript.lines:
        # Nothing was said in it. It is set aside until the file changes, so that other material
        # for this meeting is used instead.
        for used in group:  # an assignment you made is remembered, so the file is used there once it has words
            keep = used["occurrence_key"] if used["status"] == "assigned" else None
            state.db.execute("UPDATE material SET status = 'empty', occurrence_key = ? WHERE id = ?", (keep, used["id"]))
        state.db.commit()
        names = ", ".join(Path(used["path"]).name for used in group)
        report.add(f"{row['series']} on {_day(cfg, row)}: {redact(names)} had no words in it and was set aside.")
        if row["state"] != "done" and row["used_set"] == used_set:
            state.update_occurrence(row["key"], now, state="scheduled", detail="", used_set="", note_stale=1)
        raise _SetAside

    transcript, host_summary = redacted(transcript), scrub(host_summary)  # before anything is saved
    source = _source_text(group, how)
    # One file, written in one step, so a transcript can never be paired with the wrong source record.
    stage = {
        **json.loads(transcript.to_json()), "used_set": used_set, "source": source, "label": label, "host_summary": host_summary,
        "kind": material_kind, "size": _total_size(group),
    }
    atomic_write(work / "transcript.json", json.dumps(stage))
    # Saved before the summary starts. If the summary is interrupted, the next pass resumes here.
    state.update_occurrence(row["key"], now, state="pending_summary", detail="the summary has not been made yet", source=source, used_set=used_set, retry_after_utc=None, note_stale=1)
    return True


def build_summary(cfg: Config, state: State, now: datetime, report: Report, row: sqlite3.Row, model: LocalModel | None) -> None:
    """Stage 2: summarize the saved transcript. Needs no recording, only what stage 1 saved."""
    work = _work(cfg, row)
    transcript = Transcript.from_json((work / "transcript.json").read_text(encoding="utf-8"))  # extra keys are ignored
    kind = _kind(cfg, row)
    corrected, _ = apply_terms(transcript, cfg.terms)
    digest = hashlib.sha256((corrected.to_json() + (model.name if model else "") + kind.key).encode()).hexdigest()[:16]
    summary_file = work / f"summary-{digest}.json"
    if not summary_file.exists():
        if model is None:
            return _pending(cfg, state, now, report, row, "pending_summary", "local summaries are turned off in the config", row["used_set"])
        try:
            summary = summarize(corrected, cfg.me_names, model, kind)
        except Unavailable as why:
            return _pending(cfg, state, now, report, row, "pending_summary", str(why), row["used_set"])
        atomic_write(summary_file, summary.to_json())
    atomic_write(work / "summary.txt", summary_file.name)  # which summary belongs to the current transcript
    state.update_occurrence(row["key"], now, state="done", detail="", retry_after_utc=None, note_stale=1)
    report.add(f"{row['series']} on {_day(cfg, row)}: notes ready. Source: {row['source']}")


def _process_one(cfg: Config, state: State, now: datetime, report: Report, row: sqlite3.Row, model: LocalModel | None, transcribe: Transcribe) -> None:
    if row["state"] in ("pending_summary", "failed") and row["used_set"] and _cached_for(_work(cfg, row)) == row["used_set"]:
        # The transcript is saved and only its summary is missing: the model was not running, the
        # summary failed, or you asked for a new one. It is made from that transcript. What has
        # turned up since, or gone since, plays no part here.
        if row["state"] == "failed" and row["retry_after_utc"] and now < from_iso(row["retry_after_utc"]):
            return  # it failed less than an hour ago. Try again later.
        try:
            build_summary(cfg, state, now, report, row, model)
        except Exception as err:  # noqa: BLE001 (recorded, reported and retried: see _fail)
            _fail(cfg, state, now, report, state.occurrence(row["key"]), err, row["used_set"])
        return
    rows = usable_materials(cfg, state, row["key"])
    ready = {r["id"] for r in usable_materials(cfg, state, row["key"], now)}
    if rows and any(r["id"] not in ready for r in _pick_group(rows, row["used_set"])):
        # A file it would read changed a moment ago, or Zoom is still converting it. Next pass.
        # (Other material of this meeting that is not going to be read does not hold it up.)
        if row["state"] in ("scheduled", "waiting") and row["detail"] != STILL_CHANGING:
            state.update_occurrence(row["key"], now, detail=STILL_CHANGING)
        return
    cached = _cached_for(_work(cfg, row))
    if rows and _needs_a_later_reading(cfg, state, row, _pick_group(rows, row["used_set"])):
        if row["state"] in ("scheduled", "waiting") and row["detail"] != AFTER_THE_END:
            state.update_occurrence(row["key"], now, detail=AFTER_THE_END)
        return
    if rows:
        group = _pick_group(rows, row["used_set"])
        used_set = ",".join(f"{r['id']}:{r['fingerprint']}" for r in group)
    else:
        group, used_set = [], row["used_set"]  # the files are gone. A saved transcript can still be summarized.
    unchanged = row["used_set"] == used_set
    if row["state"] == "done":
        # A finished note is never built again because a file was touched, moved or deleted.
        # Only something better replaces it: a transcript where the note came from audio or a summary.
        stage = _stage(_work(cfg, row))
        used_rank = materials.RANK.get(stage["kind"], 0) if stage else 0
        rank = materials.RANK[group[0]["kind"]] if group else 0
        better = stage is None or rank > used_rank
        # The same files, larger than when the note was made: saved again later in a meeting that ran over.
        # Another recording that turned up since is not "growth". That one is offered to you (see collect).
        same_files = {str(r["id"]) for r in group} == {part.split(":")[0] for part in row["used_set"].split(",") if part}
        grown = stage is not None and same_files and rank == used_rank and _total_size(group) > stage.get("size", float("inf"))
        if unchanged or not group or not (better or grown):
            return
    if unchanged and row["state"] == "failed" and row["retry_after_utc"] and now < from_iso(row["retry_after_utc"]):
        return  # it failed less than an hour ago. Try again later.
    try:
        if group and not (unchanged and cached == used_set):
            if not build_transcript(cfg, state, now, report, row, group, transcribe):
                return
        elif not (cached and cached == used_set):
            return  # nothing to work from
        build_summary(cfg, state, now, report, state.occurrence(row["key"]), model)
    except _SetAside:
        _process_one(cfg, state, now, report, state.occurrence(row["key"]), model, transcribe)  # with what is left
    except Exception as err:  # noqa: BLE001 (recorded, reported and retried: see _fail)
        _fail(cfg, state, now, report, state.occurrence(row["key"]), err, used_set)


AFTER_THE_END = "Waits for a calendar reading made after the meeting, to be sure it was not canceled."


def _needs_a_later_reading(cfg: Config, state: State, row: sqlite3.Row, group: list[sqlite3.Row]) -> bool:
    """True when this would make the meeting's first note before a calendar reading made after its end covered it.

    The meeting may have been canceled or declined late (the recorder may have seen it), while the
    pass still has it as accepted. A finished note is not held back, a file you assigned by hand
    is your word, and without a calendar there is nothing to wait for.
    """
    if row["state"] == "done" or cfg.calendar_source == "none" or row["series"] == CALLS or any(r["status"] == "assigned" for r in group):
        return False
    return not _checked(cfg, state, row)


def _awaiting_check(cfg: Config, state: State, now: datetime) -> list[sqlite3.Row]:
    """Meetings whose material waits for a calendar reading that covers them before their first note (see _needs_a_later_reading).

    However long ago they ended (a computer that was off over a weekend), the next reading reaches
    back to them. A meeting the calendar has canceled, declined or removed waits no more: it is not processed.
    """
    if cfg.calendar_source == "none":
        return []
    found = state.db.execute(
        "SELECT DISTINCT o.key FROM occurrence o JOIN material m ON m.occurrence_key = o.key WHERE o.state != 'done' AND o.end_utc <= ?", (iso(now),)
    )
    keys = {row[0] for row in found if row[0]}
    waiting = []
    for key in sorted(keys):
        row = state.occurrence(key)
        if row is None or row["state"] == "done" or row["series"] == CALLS or from_iso(row["end_utc"]) > now:
            continue
        if is_active(cfg, row) and not skip_reason(cfg, row) and not _checked(cfg, state, row):
            waiting.append(row)
    return waiting


def _checked(cfg: Config, state: State, row: sqlite3.Row) -> bool:
    """Whether a calendar reading that covered this meeting was made after its end and after any recorder mark.

    Either a reading marked it (it reached back for it), or the last reading's window began before it.
    """
    end = from_iso(row["end_utc"])
    needed = max(end, _recorder_saw_off(cfg, row["short"]) or end)
    marked = state.get(f"checked-after-end:{row['key']}")
    if marked and from_iso(marked) > needed:
        return True
    last, read_from = state.get("calendar_synced_utc"), state.get("calendar_read_from_utc")
    return bool(last and read_from) and from_iso(last) > needed and from_iso(read_from) <= from_iso(row["start_utc"])


def _recorder_saw_off(cfg: Config, short: str) -> datetime | None:
    """When the recorder last found this meeting off the calendar while recording it (recorder.saw_off), if it did."""
    try:
        return from_iso((cfg.state_dir / "recorder" / f"calendar-off-{short}").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _recorder_news(cfg: Config, last: str | None) -> bool:
    """True when the recorder found a meeting off the calendar after the last reading: read it again now."""
    folder = cfg.state_dir / "recorder"
    for path in folder.glob("calendar-off-*") if folder.is_dir() else []:
        try:
            seen = from_iso(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if not last or seen >= from_iso(last):
            return True
    return False


def process_all(cfg: Config, state: State, now: datetime, report: Report, model: LocalModel | None, transcribe: Transcribe) -> None:
    """Process every followed occurrence that has something new. One bad file does not stop the others."""
    for row in state.occurrences():
        if not is_active(cfg, row) or skip_reason(cfg, row):
            continue
        # Not before the scheduled end: a transcript saved halfway through is not the whole meeting.
        # A file you assigned by hand is your word that it is, so that goes at once.
        if now >= from_iso(row["end_utc"]) or any(m["status"] == "assigned" for m in state.materials_for(row["key"])):
            _process_one(cfg, state, now, report, row, model, transcribe)


def _shape(text: str) -> str:
    """A message with its numbers blanked, to tell "the same problem again" from a new one."""
    return re.sub(r"\d+", "#", text)[:120]


def _fail(cfg: Config, state: State, now: datetime, report: Report, row: sqlite3.Row, err: Exception, used_set: str) -> None:
    """Record a failure on the occurrence. Said once, shown in status and the note, retried hourly."""
    detail = redact(f"{type(err).__name__}: {err}")[:300]
    same = row["state"] == "failed" and row["used_set"] == used_set and _shape(row["detail"]) == _shape(detail)
    fresh = not same
    detail = row["detail"] if same else detail  # keep the first wording, so the note is not rewritten every hour
    state.update_occurrence(row["key"], now, state="failed", detail=detail, used_set=used_set, retry_after_utc=iso(now + RETRY_FAILED), note_stale=1 if fresh else row["note_stale"])
    if fresh:
        report.add(f"{row['series']} on {_day(cfg, row)}: could not be processed ({detail}). znote tries again every hour.")
        report.failures += 1


# ---- 4. states -------------------------------------------------------------------------------


def advance(cfg: Config, state: State, now: datetime, report: Report) -> None:
    """Move every open occurrence to the state the clock and the calendar call for."""
    for key in state.problems():
        if key.startswith("folder:"):
            owner = state.by_short(key[len("folder:") :])
            if owner is None or owner["state"] != "waiting":
                resolved(state, key)  # that meeting no longer needs an inbox folder
    for row in state.occurrences("state NOT IN ('done')"):
        if not is_active(cfg, row):
            continue
        reason = skip_reason(cfg, row)
        end = from_iso(row["end_utc"])
        resumable = row["state"] in ("pending_summary", "failed") and row["used_set"] and _cached_for(_work(cfg, row)) == row["used_set"]
        if reason:
            new, detail = "skipped", reason
        elif usable_materials(cfg, state, row["key"]) or resumable:
            continue  # the process step decides
        elif now < end + timedelta(minutes=cfg.grace_minutes):
            new, detail = "scheduled", ""
        elif now - end > timedelta(days=cfg.waiting_days):
            new, detail = "expired", f"Stopped waiting after {cfg.waiting_days} days"
        else:
            new, detail = "waiting", ""
        if (new, detail) != (row["state"], row["detail"]):
            state.update_occurrence(row["key"], now, state=new, detail=detail, note_stale=1)
            if new == "waiting":
                report.add(f"{row['series']} on {_day(cfg, row)}: waiting for host material.")
        if new == "waiting":
            try:
                drop_folder(cfg, row).mkdir(parents=True, exist_ok=True)
                resolved(state, f"folder:{row['short']}")
            except OSError as err:
                problem(state, report, f"folder:{row['short']}", f"Could not make the inbox folder for {row['series']} on {_day(cfg, row)}: {err}")


# ---- 5. notes --------------------------------------------------------------------------------


def note_data(cfg: Config, row: sqlite3.Row) -> note.NoteData:
    """Collect everything the note shows from the state folder."""
    start, end = _local(cfg, from_iso(row["start_utc"])), _local(cfg, from_iso(row["end_utc"]))
    when = f"{strf(start, '%A, %B %-d, %Y')}, {strf(start, '%-I:%M %p')} to {strf(end, '%-I:%M %p %Z')}"
    if row["moved_from_utc"]:
        when += f" (moved from {strf(_local(cfg, from_iso(row['moved_from_utc'])), '%A, %B %-d, %-I:%M %p')})"
    series = next((s for s in cfg.series if s.name == row["series"]), None)
    data = note.NoteData(
        title=row["subject"], date=f"{start:%Y-%m-%d}", when=when,
        organizer=row["organizer_name"] or row["organizer"], project=series.project if series else "",
        short=row["short"], status=STATUS_TEXT[row["state"]], source=row["source"], kind=_kind(cfg, row),
    )
    state_name, detail = row["state"], row["detail"]
    if state_name == "skipped":
        data.status = detail
    elif state_name in ("waiting", "expired"):
        data.placeholder = "Waiting for host material."
        if detail:
            data.status_lines.append(f"{detail}.")
        data.status_lines.append(f"When the host shares a transcript, recording or summary, save it in: {drop_folder(cfg, row).as_posix()}")
        data.status_lines.append("A calendar invite alone does not authorize recording, so znote does not join or record.")
    elif state_name.startswith("pending"):
        data.placeholder = "Summary pending." if state_name == "pending_summary" else "Transcript pending."
        data.status_lines.append(f"Not finished because {detail}. znote tries again on every run.")
    elif state_name == "failed":
        data.placeholder = "Not available yet."
        data.status_lines.append(f"What went wrong: {detail}. znote tries again every hour. `znote status` shows the meeting's ID.")

    work = _work(cfg, row)
    stage = _stage(work)
    if state_name in ("pending_summary", "done", "failed") and stage and stage.get("used_set") == row["used_set"] != "":
        data.transcript = Transcript.from_json(json.dumps(stage))
        data.transcript_label = stage["label"]
        if stage["kind"] == "summary":
            data.show_transcript = False  # the host's summary is the source. It is shown once, as shared.
        if cfg.transcript_in_note:
            data.host_summary = stage["host_summary"]
        else:  # the full source text (a transcript, or what the host wrote) stays out of the vault
            data.show_transcript = False
            data.transcript_note = f"The full source text is kept outside the vault, in {(work / 'transcript.json').as_posix()}"
        data.evidence, corrections = apply_terms(data.transcript, cfg.terms)
        if corrections:
            used = ", ".join(f"{pair} ({count})" for pair, count in corrections.items())  # '"heard" as "actual"'
            data.status_lines.append(f"Corrections applied for the summary (the transcript is kept as transcribed): {used}")
        if data.transcript.approx_times:
            data.status_lines.append("Times marked ~ are approximate, to the nearest audio chunk.")
        if state_name == "done":
            name = (work / "summary.txt").read_text(encoding="utf-8").strip()
            data.summary = Summary.from_json((work / name).read_text(encoding="utf-8"))
    return data


def _file_base(cfg: Config, row: sqlite3.Row) -> str:
    series = next((s for s in cfg.series if s.name == row["series"]), None)
    start = _local(cfg, from_iso(row["start_utc"]))
    fields = {
        "date": f"{start:%Y-%m-%d}",
        "time": f"{start:%H%M}",
        "who": (series.who if series else "") or row["organizer_name"] or row["organizer"].split("@")[0] or "Meeting",
        "topic": (series.topic if series else "") or row["subject"],
        "series": row["series"],
    }
    try:
        return cfg.filename.format(**fields)
    except (KeyError, IndexError) as err:
        raise ConfigError(f"[notes] filename uses an unknown placeholder {err}. Use date, time, who, topic or series.") from err


def _existing_note(cfg: Config, row: sqlite3.Row) -> Path | None:
    """The note that already belongs to this occurrence, if there is one."""
    path = Path(row["note_path"]) if row["note_path"] else None
    if path is not None and path.exists():
        text = path.read_text(encoding="utf-8")
        if note.note_id(text) == row["short"] or (not note.note_id(text) and note.has_blocks(text)):
            return path  # ours, even if the id line at the bottom was deleted
    return note.find_note(cfg.notes_dir, row["short"])


def write_note(cfg: Config, state: State, now: datetime, row: sqlite3.Row) -> Path | None:
    """Create the note, or merge new generated text into it while keeping your edits.

    Returns None when the note was changed in the last few seconds (you are probably typing in
    it). It stays marked for the next pass.
    """
    data = note_data(cfg, row)
    blocks = note.render_blocks(data)
    backups = cfg.state_dir / "backups" / row["short"]
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for _ in range(3):  # the note may be saved by Obsidian while we work. Read it again and retry.
        path = _existing_note(cfg, row)
        if path is None:
            if not cfg.vault.is_dir():  # a mistyped vault path must not quietly create a new folder tree
                raise ConfigError(f"The vault folder does not exist: {cfg.vault}. Fix [notes] vault in the config.")
            start = _local(cfg, from_iso(row["start_utc"]))
            cfg.notes_dir.mkdir(parents=True, exist_ok=True)
            path = note.free_path(cfg.notes_dir, _file_base(cfg, row), row["short"], f"{start:%H%M}")
            done = note.save(path, note.new_note(data, blocks), None, backups, stamp)
        else:
            if 0 <= time.time() - path.stat().st_mtime < cfg.quiet_seconds:
                return None
            old = path.read_text(encoding="utf-8")
            filled = note.offerable_blocks(data)
            if not filled and note.has_content(old) and not row["clear_note"]:
                # This computer has nothing for a note that already holds real content (another
                # computer wrote it, or the state folder was lost). Leave every line of it alone.
                state.update_occurrence(row["key"], now, note_path=str(path), note_stale=0)
                return path
            offered = {name: state.offered(row["key"], name) for name in note.BLOCK_ORDER}
            text, merged = note.merge(old, blocks, offered, filled, clear=bool(row["clear_note"]))
            done = note.save(path, text, old, backups, stamp)
            if done:
                for name, digest in merged.offered.items():
                    state.add_offered(row["key"], name, digest)
        if done:
            state.update_occurrence(row["key"], now, note_path=str(path), note_stale=0, clear_note=0)
            return path
    raise RuntimeError(f"The note for {row['subject']} kept changing while znote tried to update it.")


def refresh_notes(cfg: Config, state: State, now: datetime, report: Report) -> None:
    """Write every note whose occurrence changed. A note that cannot be written does not stop the others."""
    # Notes that must lose text (their recording was moved to another meeting) come first, so the
    # same text is not in two notes any longer than it has to be.
    cleaning_left = False
    stale = [(state.get(f"hold:{row['key']}"), row) for row in state.occurrences("note_stale = 1")]
    for held, row in sorted(stale, key=lambda pair: (bool(pair[0]), -pair[1]["clear_note"])):
        if held:
            if cleaning_left and now - from_iso(held) < HOLD_LIMIT:
                continue  # its recording was moved here from another meeting, whose note still shows it
            state.put(f"hold:{row['key']}", "")
        wants_note = row["state"] in _HAS_NOTE and (cfg.placeholder_notes or row["state"] not in ("waiting", "expired"))
        try:
            if wants_note or row["note_path"]:
                if write_note(cfg, state, now, row) is not None:
                    resolved(state, f"note:{row['short']}")
                elif row["clear_note"]:
                    cleaning_left = True  # you are editing that note. It is cleaned on a later pass.
            else:
                state.update_occurrence(row["key"], now, note_stale=0)
                resolved(state, f"note:{row['short']}")
        except Exception as err:  # noqa: BLE001 (reported once, and the note stays marked for the next pass)
            cleaning_left = cleaning_left or bool(row["clear_note"])
            problem(state, report, f"note:{row['short']}", f"{row['series']} on {_day(cfg, row)}: the note could not be written ({type(err).__name__}: {err}).")
        if row["state"] in ("done", "skipped"):  # an empty drop folder is no longer needed
            folder = drop_folder(cfg, row)
            try:
                if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
                    folder.rmdir()
            except OSError:
                pass  # it can stay


def write_log(cfg: Config, now: datetime, report: Report) -> None:
    """Append what this pass did to the log in the state folder. Lines are already redacted."""
    if not report.lines:
        return
    log = cfg.state_dir / "log"
    if log.exists() and log.stat().st_size > 1_000_000:
        log.replace(cfg.state_dir / "log.1")
    with open(log, "a", encoding="utf-8") as handle:
        for line in report.lines:
            handle.write(f"{_local(cfg, now):%Y-%m-%d %H:%M}  {line}\n")


# ---- the whole pass --------------------------------------------------------------------------


def make_model(cfg: Config) -> Ollama | None:
    return Ollama(cfg.summary_url, cfg.summary_model, cfg.summary_autostart) if cfg.summary_backend == "ollama" else None


def run(
    cfg: Config,
    now: datetime,
    *,
    fetch: Fetch = fetch_calendar,
    model: LocalModel | None = None,
    use_config_model: bool = True,
    transcribe: Transcribe = whisper.transcribe,
    force_calendar: bool = False,
) -> Report:
    """One full pass. Safe to repeat and safe to interrupt.

    Tests pass their own `fetch`, `model` and `transcribe`. With `use_config_model=False` and no
    `model`, summaries stay pending.
    """
    report = Report()
    local_model = model if model is not None or not use_config_model else make_model(cfg)
    with State(cfg.state_dir) as state:
        try:
            if cfg.calendar_source != "none":
                sync_calendar(cfg, state, now, report, fetch, force_calendar)
            add_calls(cfg, state, now, report)
            collect(cfg, state, now, report)
            if _awaiting_check(cfg, state, now):  # material that just came in for a meeting the last reading did not cover after its end
                sync_calendar(cfg, state, now, report, fetch, force=True)
            process_all(cfg, state, now, report, local_model, transcribe)
            advance(cfg, state, now, report)
            refresh_notes(cfg, state, now, report)
        finally:
            write_log(cfg, now, report)  # also when the pass is cut short, so what it did is on record
            if local_model is not None:
                local_model.close()
    return report
