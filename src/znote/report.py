"""Plain-text screens for the terminal: the upcoming-meetings preview and the status table.

These functions only format. They take data and return a string, so they are easy to test
and never touch the network or the disk.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from .config import Config
from .events import Event, calendar_status, match_series
from .pipeline import STATUS_TEXT, is_active, skip_reason
from .state import from_iso


def _when(cfg: Config, moment: datetime) -> str:
    return f"{moment.astimezone(cfg.tz):%a %b %e  %l:%M %p}"


def _link_note(event: Event, shared: dict[str, set[str]], name: str) -> str:
    if event.zoom is None:
        return "Zoom link: not visible"
    others = sorted(shared.get(event.zoom.link_hash, set()) - {name})
    note = f"Zoom link: in {event.zoom.found_in}"
    return note + (f", same link as {', '.join(others)}" if others else "")


def printable(text: str) -> str:
    """A file name as it is safe to print: control characters (which can drive a terminal) become "?"."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)


LINK_FIELDS = ("location", "locations", "onlineMeeting", "onlineMeetingUrl", "body", "bodyPreview")


def fields_seen(raw_events: list[dict]) -> str:
    """Which of the fields that can hold a join link came back at all, as one line of text.

    Microsoft does not document what the basic calendar permission returns, so this is how to find out.
    """
    if not raw_events:
        return ""
    present = {name: any(event.get(name) not in (None, "", [], {}) for event in raw_events) for name in LINK_FIELDS}
    return "Fields returned by the calendar: " + ", ".join(f"{name} {'yes' if seen else 'no'}" for name, seen in present.items())


def repin_hints(cfg: Config, events: list[Event]) -> list[str]:
    """A pinned series with no meetings, while the same organizer has a series with the same subject.

    That happens when the organizer recreates or edits the whole series. znote does not follow
    the new one by itself. It tells you how to.
    """
    hints = []
    for series in cfg.series:
        if not series.series_id or not series.enabled or any(e.series_id == series.series_id for e in events):
            continue
        twin = next((e for e in events if e.series_id and e.organizer_email == series.organizer and series.subject and e.subject.casefold() == series.subject.casefold()), None)
        if twin:
            hints.append(f'  "{series.name}" has no meetings in this window, but {series.organizer} has a series with the same subject. If it replaced the old one: znote series pin "{series.name}"')
    return hints


def upcoming(cfg: Config, events: list[Event], now: datetime, days: int, show_all: bool) -> str:
    """The dry-run preview: what znote would follow, and what it would skip."""
    events = sorted((e for e in events if e.end >= now), key=lambda e: e.start)
    local_now = now.astimezone(cfg.tz)
    out = [
        f"Upcoming meetings, {local_now:%a %b %-d} to {local_now + timedelta(days=days):%a %b %-d} ({cfg.tz.key})",
        "Dry run. Nothing is joined or recorded, and no note is written.",
        "",
    ]
    followed = [(e, match_series(e, cfg.series)) for e in events]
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
            what += f", moved from {event.original_start.astimezone(cfg.tz):%a %b %-d %-I:%M %p}"
        out.append(f"  {event.short}  {_when(cfg, event.start)}  {series.name:<22} {what}")
        out.append(f"{'':>12}{_link_note(event, shared, series.name)}")
    if not followed:
        out.append("  (none of your allowlisted series has a meeting in this window)")
    out += repin_hints(cfg, events)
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
            if match_series(event, cfg.series) or not event.series_id or event.series_id in seen:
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


def status(
    cfg: Config, rows: list[sqlite3.Row], ambiguous: list[sqlite3.Row], unsupported: list[str], meta: dict[str, str],
    problems: dict[str, str], now: datetime, timer: str, show_all: bool,
) -> str:
    """The status table: every followed occurrence and what it is waiting for."""
    local_now = now.astimezone(cfg.tz)
    out = [f"znote status, {local_now:%a %b %-d %-I:%M %p %Z}"]
    if meta.get("calendar_error"):
        out.append(f"Calendar: NOT READ. {meta['calendar_error']}")
    elif meta.get("calendar_synced_utc"):
        age = int((now - from_iso(meta["calendar_synced_utc"])).total_seconds() // 60)
        out.append(f"Calendar: read {max(age, 0)} min ago ({cfg.calendar_source})")
    else:
        out.append("Calendar: not read yet. Run `znote run`.")
    out += [f"Auto-run: {timer}", ""]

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
            detail = (detail + ". " if detail else "") + f"Moved from {from_iso(row['moved_from_utc']).astimezone(cfg.tz):%a %b %-d %-I:%M %p}"
        out.append(f"  {row['short']}  {when}  {row['series'][:22]:<22} {what}{'. ' + detail if detail else ''}")
        note_problem = problems.get("note:" + row["short"])
        if note_problem:
            out.append(f"{'':>12}NOTE NOT WRITTEN. {note_problem}")

    other = [text for key, text in problems.items() if not key.startswith(("note:", "calendar"))]
    if ambiguous or unsupported or other:
        out += ["", "NEEDS YOU"]
    out += [f"  {text}" for text in other]
    for item in ambiguous:
        shown = printable(item["path"])
        out.append(f"  This {item['kind']} fits more than one meeting ({item['candidates'].replace(',', ', ')}):")
        out.append(f"    {shown}")
        out.append(f'    Assign it with: znote assign "{shown}" ID')
    for path in unsupported:
        out.append(f"  Cannot read this file type. Save it as .txt, .vtt, .md, .html or .eml: {printable(path)}")
    return "\n".join(out)
