"""Plain-text screens for the terminal: the upcoming-meetings preview and the status table.

These functions only format. They take data and return a string, so they are easy to test
and never touch the network or the disk.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta

from .config import Config
from .events import Event, by_title, calendar_status, match_series, shared_titles, title_key
from .pipeline import STATUS_TEXT, is_active, skip_reason
from .state import from_iso
from .materials import shown
from .text import printable, shell_word, strf


def _when(cfg: Config, moment: datetime) -> str:
    return strf(moment.astimezone(cfg.tz), "%a %b %e  %l:%M %p")


def _link_note(event: Event, shared: dict[str, set[str]], name: str) -> str:
    if event.zoom is None:
        return "Zoom link: not visible"
    others = sorted(shared.get(event.zoom.link_hash, set()) - {name})
    note = f"Zoom link: in {event.zoom.found_in}"
    return note + (f", same link as {', '.join(others)}" if others else "")


LINK_FIELDS = ("location", "locations", "onlineMeeting", "onlineMeetingUrl", "body", "bodyPreview")


def _filled(value: object) -> bool:
    """True when a calendar field holds some text: {"displayName": "", "locationType": "default"} does not.

    Keys that only name a kind of value (locationType, contentType) hold no link, so they do not count.
    """
    if isinstance(value, dict):
        return any(_filled(v) for k, v in value.items() if not str(k).endswith("Type"))
    if isinstance(value, list):
        return any(_filled(v) for v in value)
    return value not in (None, "")


def fields_seen(raw_events: list[dict]) -> str:
    """Which of the fields that can hold a join link came back at all, as one line of text.

    Microsoft does not document what the basic calendar permission returns, so this is how to find out.
    """
    if not raw_events:
        return ""
    present = {name: any(_filled(event.get(name)) for event in raw_events) for name in LINK_FIELDS}
    return "Fields returned by the calendar: " + ", ".join(f"{name} {'yes' if seen else 'no'}" for name, seen in present.items())


def repin_hints(cfg: Config, events: list[Event]) -> list[str]:
    """A pinned series with no meetings, while the same organizer has a series with the same title.

    That happens when the organizer recreates or edits the whole series. znote does not follow
    the new one by itself. It tells you how to, with the meeting ID, so that `series pin` cannot
    pick the wrong one of two series that share a title.
    """
    hints = []
    pinned = {s.series_id for s in cfg.series if s.series_id}
    for series in cfg.series:
        if not series.series_id or not series.enabled or not series.subject or any(e.series_id == series.series_id for e in events):
            continue
        wanted = title_key(series.organizer, series.subject)
        twins: dict[str, Event] = {}
        for event in sorted(events, key=lambda e: e.start):
            if event.series_id and event.series_id not in pinned and wanted in (title_key(event.organizer_email, event.subject), title_key(event.organizer_email, event.raw_subject)):
                twins.setdefault(event.series_id, event)
        if len(twins) == 1:
            event = next(iter(twins.values()))
            hints.append(f'  "{series.name}" has no meetings in this window, but {series.organizer} has a series with the same title. If it replaced the old one: znote series pin {shell_word(series.name)} {event.short}')
        elif twins:
            hints.append(f'  "{series.name}" has no meetings in this window, but {series.organizer} has {len(twins)} series with the same title. If one replaced the old one, pin that one:')
            hints += [f"    znote series pin {shell_word(series.name)} {e.short}   ({_when(cfg, e.start)})" for e in twins.values()]
    return hints


def shared_title_hints(cfg: Config, every: list[Event], ahead: list[Event], shared: frozenset[tuple[str, str]]) -> list[str]:
    """Entries that follow a series by title while two series of the organizer share that title.

    `every` is the whole calendar window `znote run` reads (the past part too), `ahead` the
    meetings still to come: a pin command needs one of those.
    """
    hints = []
    for series in cfg.series:
        held = {e.series_id for e in every if by_title(e, cfg.series) is series and match_series(e, cfg.series, shared) is None}
        if not held:
            continue
        upcoming: dict[str, Event] = {}
        for event in ahead:
            if event.series_id in held:
                upcoming.setdefault(event.series_id, event)
        hints.append(f'  "{series.name}": {series.organizer} has {len(held)} recurring series with this title. No new meeting of either is followed until you pick one:')
        hints += [f"    znote series pin {shell_word(series.name)} {e.short}   ({_when(cfg, e.start)})" for e in upcoming.values()]
        if len(upcoming) < len(held):
            hints.append(f"    ({len(held) - len(upcoming)} of them had meetings only in the past days. If one replaced the other, pin the one above.)")
    return hints


def upcoming(cfg: Config, events: list[Event], now: datetime, days: int, show_all: bool) -> str:
    """The dry-run preview: what znote would follow, and what it would skip."""
    every = list(events)  # also the past part of the window `znote run` reads
    events = sorted((e for e in every if e.end >= now), key=lambda e: e.start)
    local_now = now.astimezone(cfg.tz)
    out = [
        f"Upcoming meetings, {strf(local_now, '%a %b %-d')} to {strf(local_now + timedelta(days=days), '%a %b %-d')} ({cfg.tz.key})",
        "Dry run. Nothing is joined or recorded, and no note is written.",
        "",
    ]
    same_title = shared_titles(every, cfg.series)
    followed = [(e, match_series(e, cfg.series, same_title)) for e in events]
    followed = [(e, s) for e, s in followed if s is not None]
    shared: dict[str, set[str]] = {}
    for event, series in followed:
        if event.zoom:
            shared.setdefault(event.zoom.link_hash, set()).add(series.name)

    out.append("FOLLOWED")
    hidden_links = 0
    for event, series in followed:
        status = calendar_status(event, cfg)
        if not series.enabled:
            what = "paused, will be skipped"
        elif status == "cancelled":
            what = "canceled, will be skipped"
        elif status == "declined":
            what = "declined, will be " + ("followed as absent" if cfg.notes_for_declined else "skipped")
        elif status == "not_accepted":
            what = f"not accepted ({event.response}), will be skipped"
        else:
            what = "accepted" if event.response != "organizer" else "you are the organizer"
            hidden_links += event.zoom is None
        if event.moved and event.original_start:
            what += f", moved from {strf(event.original_start.astimezone(cfg.tz), '%a %b %-d %-I:%M %p')}"
        out.append(f"  {event.short}  {_when(cfg, event.start)}  {series.name:<22} {what}")
        out.append(f"{'':>12}{_link_note(event, shared, series.name)}")
    if not followed:
        out.append("  (none of your allowlisted series has a meeting in this window)")
    out += repin_hints(cfg, events)
    out += shared_title_hints(cfg, every, events, same_title)
    if hidden_links:
        out += [
            "",
            f"  {hidden_links} followed meeting(s) show no Zoom link with the current permission ({cfg.graph_scope}).",
            "  Notes still work, because matching uses time. To read the link from the invite text,",
            '  set scope = "Calendars.Read" under [graph] and run `znote auth login` again.',
        ]

    if show_all:
        out += ["", "NOT FOLLOWED (recurring meetings you accepted. Follow one with: znote series add ID)"]
        seen: set[str] = set()
        for event in events:
            if match_series(event, cfg.series, same_title) or not event.series_id or event.series_id in seen:
                continue
            if calendar_status(event, cfg) != "accepted":
                continue
            seen.add(event.series_id)
            link = f"Zoom link: in {event.zoom.found_in}" if event.zoom else "no Zoom link visible"
            out.append(f"  {event.short}  {_when(cfg, event.start)}  {event.subject[:40]}")
            out.append(f"{'':>12}organizer {event.organizer_email}. {link}")
        if not seen:
            out.append("  (none)")
    return "\n".join(out)


_A_KIND = {"transcript": "a transcript", "audio": "an audio recording", "summary": "a written summary"}


def _real_path(item: sqlite3.Row) -> str:
    """A path that exists, to show and to put in a command: the record's own, or else its first file (a cloud download)."""
    return shown(item["path"], json.loads(item["files"]))


def _meeting(cfg: Config, row: sqlite3.Row) -> str:
    return f"{row['series']} on {strf(from_iso(row['start_utc']).astimezone(cfg.tz), '%a %b %-d, %-I:%M %p')} ({row['short']})"


def status(
    cfg: Config, rows: list[sqlite3.Row], ambiguous: list[sqlite3.Row], unsupported: list[str], meta: dict[str, str],
    problems: dict[str, str], now: datetime, timer: str, show_all: bool, empty: list[sqlite3.Row] | None = None,
    unmatched: list[sqlite3.Row] | None = None, extra: list[sqlite3.Row] | None = None, kinds: dict[str, str] | None = None,
) -> str:
    """The status table: every followed occurrence and what it is waiting for."""
    local_now = now.astimezone(cfg.tz)
    out = [f"znote status, {strf(local_now, '%a %b %-d %-I:%M %p %Z')}"]
    if meta.get("calendar_error"):
        out.append(f"Calendar: NOT READ. {meta['calendar_error']}")
    elif meta.get("calendar_synced_utc"):
        age = int((now - from_iso(meta["calendar_synced_utc"])).total_seconds() // 60)
        out.append(f"Calendar: read {max(age, 0)} min ago ({cfg.calendar_source})")
    else:
        out.append("Calendar: not read yet. Run `znote run`.")
    out += [f"Auto-run: {timer}", ""]

    by_short = {r["short"]: r for r in rows}
    kinds = kinds or {}  # meeting ID -> the kind of input its note was made from
    if not show_all:
        rows = [r for r in rows if now - timedelta(days=14) <= from_iso(r["start_utc"]) <= now + timedelta(days=7) or r["state"] in ("waiting", "pending_summary", "pending_transcription")]
    if not rows:
        out.append("No followed meetings yet. Preview with `znote upcoming --all`.")
    for row in rows:
        when = _when(cfg, from_iso(row["start_utc"]))
        if not is_active(cfg, row):
            what, detail = "Paused", "series is paused or no longer in the config"
        elif row["state"] == "skipped" or (skip_reason(cfg, row) and row["state"] != "done"):
            what, detail = "Skipped", row["detail"] or skip_reason(cfg, row)
        else:
            what, detail = STATUS_TEXT[row["state"]], row["detail"]
            if row["state"] == "done":
                detail = row["source"].split(" Input used: ")[-1].rstrip(".")
            elif row["state"] == "waiting":
                days = (now - from_iso(row["end_utc"])).days
                detail = f"{days} day(s)" if days else "since today"
        if row["moved_from_utc"]:
            detail = (detail + ". " if detail else "") + f"Moved from {strf(from_iso(row['moved_from_utc']).astimezone(cfg.tz), '%a %b %-d %-I:%M %p')}"
        out.append(f"  {row['short']}  {when}  {row['series'][:22]:<22} {what}{'. ' + detail if detail else ''}")
        note_problem = problems.get("note:" + row["short"])
        if note_problem:
            out.append(f"{'':>12}NOTE NOT WRITTEN. {note_problem}")

    other = [text for key, text in problems.items() if not key.startswith(("note:", "calendar"))]
    recent = timedelta(days=14)  # older leftovers are not listed forever
    empty = [item for item in empty or [] if now - from_iso(item["first_seen_utc"]) <= recent]
    unmatched = [item for item in unmatched or [] if item["origin"] == "inbox" and now - from_iso(item["first_seen_utc"]) <= recent]
    ambiguous = [item for item in ambiguous if now - from_iso(item["first_seen_utc"]) <= recent]
    extra = [item for item in extra or [] if now - from_iso(item["first_seen_utc"]) <= recent]
    here = lambda items: [item for item in items if any(Path(name).exists() for name in json.loads(item["files"]))]  # noqa: E731 (removed since the last pass)
    ambiguous, extra, unmatched, empty = here(ambiguous), here(extra), here(unmatched), here(empty)
    if ambiguous or unsupported or other or empty or unmatched or extra:
        out += ["", "NEEDS YOU"]
    out += [f"  {text}" for text in other]
    for item in ambiguous:
        ids = [short for short in item["candidates"].split(",") if short]
        names = [_meeting(cfg, by_short[short]) if short in by_short else short for short in ids]
        where = _real_path(item)
        # The command is quoted for the shell, so a file name can never be read as part of the command.
        if len(ids) == 1:
            out.append(f"  This {item['kind']} may belong to {names[0]}. Its name and time do not settle it, so znote did not file it:")
            out.append(f"    {printable(where)}")
            out.append(f"    If that is right: znote assign {shell_word(where)} {ids[0]}")
        else:
            out.append(f"  This {item['kind']} fits more than one meeting. Run the line of the right one:")
            out.append(f"    {printable(where)}")
            for name, short in zip(names, ids, strict=True):
                out.append(f"      {name}")
                out.append(f"        Assign it with: znote assign {shell_word(where)} {short}")
    for item in extra:
        short = item["candidates"].split(",")[0]
        name = _meeting(cfg, by_short[short]) if short in by_short else short
        where = _real_path(item)
        out.append(f"  This {item['kind']} may be another part of {name}, which already has a recording. znote did not add it by itself:")
        out.append(f"    {printable(where)}")
        used = kinds.get(short, item["kind"])
        if used == item["kind"]:
            out.append(f"    If it is: znote assign --add {shell_word(where)} {short}")
        else:  # parts of different kinds cannot be joined
            out.append(f"    That note was made from {_A_KIND[used]}. To make it from this {item['kind']} instead: znote assign {shell_word(where)} {short}")
    for item in unmatched:
        where = _real_path(item)
        out.append(f"  This {item['kind']} in the inbox fits no followed meeting (znote goes by the date and time in the name, or the meeting's own folder):")
        out.append(f"    {printable(where)}")
        out.append(f"    Assign it with: znote assign {shell_word(where)} ID")
    for item in empty:
        out.append(f"  Nothing was said in this {item['kind']}, so it was set aside. It is read again if the file changes: {printable(_real_path(item))}")
    for path in unsupported:
        out.append(f"  Cannot read this file type. Save it as .txt, .vtt, .md, .html or .eml: {printable(path)}")
    return "\n".join(out)
