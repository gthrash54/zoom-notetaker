"""Calendar events: read what Microsoft Graph returns and decide which ones to follow.

Nothing here talks to the network. `parse_event` turns one event from a calendarView response
into an `Event`. The join link itself is never kept: `find_zoom` only records which field held
it and a salted hash of the meeting ID.
"""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .config import Config, Series
from .text import ZOOM_MEETING, redact, redact_title, unwrap_links

UTC = timezone.utc
_CANCELED_PREFIX = re.compile(r"^\s*cancel+ed\s*:\s*", re.I)


@dataclass(frozen=True)
class ZoomRef:
    found_in: str  # the calendar field that held the link, for example "location"
    link_hash: str  # salted hash of the meeting ID. The ID and link are not stored.
    has_passcode: bool


@dataclass(frozen=True)
class Event:
    key: str  # stays the same when the occurrence is moved
    event_id: str
    series_id: str  # "" for a one-off meeting
    kind: str  # singleInstance, occurrence or exception
    subject: str
    organizer_email: str
    organizer_name: str
    start: datetime  # UTC
    end: datetime  # UTC
    original_start: datetime | None  # where a moved occurrence used to be
    cancelled: bool
    response: str  # accepted, organizer, tentativelyAccepted, declined, notResponded, none
    zoom: ZoomRef | None
    raw_subject: str = field(default="", repr=False)  # as Outlook has it, only for matching. Never stored or shown.
    series_subject: str = field(default="", repr=False)  # the series' own title, when a renamed meeting hides it. Only for shared_titles.

    @property
    def short(self) -> str:
        """Eight characters to type in commands."""
        return hashlib.sha1(self.key.encode()).hexdigest()[:8]

    @property
    def moved(self) -> bool:
        return self.original_start is not None and self.original_start != self.start


def clean_subject(subject: str) -> str:
    """Subject without Outlook's "Canceled:" prefix, extra spaces, or any link or passcode in it."""
    return redact_title(re.sub(r"\s+", " ", _CANCELED_PREFIX.sub("", subject or "")).strip())


def _graph_time(value: dict) -> datetime:
    """Graph dateTimeTimeZone, such as {"dateTime": "2026-11-30T16:00:00.0000000", "timeZone": "UTC"}."""
    zone = value.get("timeZone", "UTC")
    if zone not in ("UTC", "Etc/UTC", "tzone://Microsoft/Utc"):
        raise ValueError(f"Expected event times in UTC, got time zone {zone!r}.")
    stamp = value["dateTime"]
    stamp = re.sub(r"(\.\d{6})\d+", r"\1", stamp)  # Graph sends 7 decimal places
    return datetime.fromisoformat(stamp).replace(tzinfo=UTC)


def _offset_time(value: str | None) -> datetime | None:
    """Graph DateTimeOffset, such as "2026-11-30T16:00:00Z"."""
    if not value:
        return None
    stamp = re.sub(r"(\.\d{6})\d+", r"\1", value.replace("Z", "+00:00"))
    return datetime.fromisoformat(stamp).astimezone(UTC)


def find_zoom(raw: dict, salt: str) -> ZoomRef | None:
    """Look for a Zoom link in the online meeting field, then the location, then the invite text."""
    location = raw.get("location") or {}
    candidates: list[tuple[str, object]] = [
        ("onlineMeeting", (raw.get("onlineMeeting") or {}).get("joinUrl")),
        ("onlineMeetingUrl", raw.get("onlineMeetingUrl")),
        ("location", location.get("displayName")),
        ("location", location.get("locationUri")),
    ]
    for place in raw.get("locations") or []:
        candidates += [("locations", (place or {}).get("displayName")), ("locations", (place or {}).get("locationUri"))]
    candidates += [("body", (raw.get("body") or {}).get("content")), ("bodyPreview", raw.get("bodyPreview"))]

    for field_name, value in candidates:
        if not value:
            continue
        match = ZOOM_MEETING.search(unwrap_links(html.unescape(str(value))))
        if match:
            meeting, rest = match.group(1).lower(), match.group(2)
            digest = hashlib.sha256(f"{salt}:{meeting}".encode()).hexdigest()[:16]
            return ZoomRef(found_in=field_name, link_hash=digest, has_passcode="pwd=" in rest.lower())
    return None


def parse_event(raw: dict, salt: str) -> Event:
    """Turn one Graph event into an Event."""
    kind = raw.get("type") or "singleInstance"
    start, end = _graph_time(raw["start"]), _graph_time(raw["end"])
    original = _offset_time(raw.get("originalStart"))
    series_id = raw.get("seriesMasterId") or ""
    if kind in ("occurrence", "exception") and series_id:
        # originalStart does not change when the organizer moves this occurrence.
        key = f"{series_id}|{(original or start):%Y-%m-%dT%H:%MZ}"
    else:
        key, original = raw["id"], None

    address = (raw.get("organizer") or {}).get("emailAddress") or {}
    response = (raw.get("responseStatus") or {}).get("response") or "none"
    if raw.get("isOrganizer"):
        response = "organizer"
    subject = raw.get("subject") or ""
    return Event(
        key=key,
        event_id=raw["id"],
        series_id=series_id,
        kind=kind,
        subject=clean_subject(subject),
        raw_subject=re.sub(r"\s+", " ", _CANCELED_PREFIX.sub("", subject)).strip(),
        series_subject=re.sub(r"\s+", " ", str(raw.get("znoteSeriesSubject") or "")).strip(),
        organizer_email=str(address.get("address", "")).strip().lower(),
        organizer_name=redact(str(address.get("name", "")).strip()),
        start=start,
        end=end,
        original_start=original,
        cancelled=raw.get("isCancelled") is True or bool(_CANCELED_PREFIX.match(subject)),
        response=response,
        zoom=find_zoom(raw, salt),
    )


def title_key(organizer: str, subject: str) -> tuple[str, str]:
    """How titles are compared: the same organizer and the same words, case and spacing aside."""
    return organizer.strip().lower(), re.sub(r"\s+", " ", subject).strip().casefold()


def shared_titles(events: Iterable[Event], series: tuple[Series, ...]) -> frozenset[tuple[str, str]]:
    """(organizer, title) pairs that two or more recurring series use. Series pinned by an entry do not count.

    A morning and a noon cohort can both be called "Weekly Lab Sync". An entry that follows a
    series by its title alone cannot tell them apart, so znote follows neither until one is pinned.
    """
    pinned = {entry.series_id for entry in series if entry.series_id}
    ids: dict[tuple[str, str], set[str]] = {}
    for event in events:
        if event.series_id and event.series_id not in pinned:
            for subject in {event.raw_subject, event.series_subject} - {""}:  # a renamed meeting still counts under its series' title
                ids.setdefault(title_key(event.organizer_email, subject), set()).add(event.series_id)
    return frozenset(key for key, found in ids.items() if len(found) > 1)


def by_title(event: Event, series: tuple[Series, ...]) -> Series | None:
    """The entry without a pinned ID whose title is this event's title as Outlook has it, or its series' own title.

    A renamed meeting of the series ("Lab Meeting: budget") still belongs to it by the series'
    title (see pipeline.with_series_titles). Never the cleaned title: "Orientation (PIN # 4821,
    new students)" and "Orientation (PIN # 7614, returning students)" clean to the same text.
    """
    if not event.series_id:
        return None
    for subject in (event.series_subject, event.raw_subject):  # the series' own title first: it says which series this is
        if subject:
            key = title_key(event.organizer_email, subject)
            entry = next((entry for entry in series if not entry.series_id and title_key(entry.organizer, entry.subject) == key), None)
            if entry is not None:
                return entry
    return None


def match_series(event: Event, series: tuple[Series, ...], shared: frozenset[tuple[str, str]] = frozenset()) -> Series | None:
    """The allowlist entry this event belongs to, if any.

    The organizer must match. Then the pinned series ID decides (`znote series add` always pins
    one). Without a pinned ID, the title must match as Outlook has it, the event must be part of
    a recurring series, and no other series of that organizer may use the same title (`shared`,
    from shared_titles over the same calendar window).
    """
    for entry in series:  # a pinned series ID decides first
        if entry.series_id and entry.series_id == event.series_id and entry.organizer == event.organizer_email:
            return entry
    entry = by_title(event, series)
    if entry is not None and title_key(entry.organizer, entry.subject) in shared:
        return None  # two series share this title: neither is followed until one is pinned
    return entry


def calendar_status(event: Event, cfg: Config) -> str:
    """accepted, cancelled, declined or not_accepted. Only "accepted" is followed."""
    if event.cancelled:
        return "cancelled"
    if event.response in ("accepted", "organizer"):
        return "accepted"
    if event.response == "tentativelyAccepted" and cfg.follow_tentative:
        return "accepted"
    if event.response == "declined":
        return "declined"
    return "not_accepted"
