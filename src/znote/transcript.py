"""Read transcripts and host summaries in the formats Zoom produces.

Supported transcript files:
  .vtt / .srt        Zoom cloud "audio transcript" and other caption files
  saved captions     the text file Zoom writes when you save captions in a meeting
  plain text         one remark per line, with or without "Name:" and a time

Every format becomes the same thing: a list of `Line` (time, speaker, text). Times are seconds
from the start of the recording, or None when the file has no times.
"""

from __future__ import annotations

import email
import email.policy
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from .text import redact, scrub_rows

_CUE = re.compile(r"^\s*((?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})")
_CAPTION_HEAD = re.compile(r"^\[(?P<name>[^\]]{1,60})\]\s+(?P<time>\d{1,2}:\d{2}:\d{2})\s*$")
_TIME_FIRST = re.compile(r"^\[?(?P<time>\d{1,2}:\d{2}:\d{2})\]?\s+(?P<rest>.+)$")
_SPEAKER = re.compile(r"^(?P<name>[A-Z][\w.'’\-]*(?: [A-Z(][\w.'’\-()]*){0,3}):\s+(?P<text>\S.*)$")
_LABELS = {
    "Note", "Notes", "Summary", "Agenda", "Action", "Actions", "Decision", "Decisions", "Topic", "Attendees", "Date", "Time", "Subject", "Update",
    "Question", "Answer", "Result", "Results", "Warning", "Reminder", "Passcode", "Password", "Meeting", "Meeting ID", "Link", "Join", "Host",
    "Organizer", "Location", "Duration", "Recording", "Title", "From", "To", "Cc", "Sent", "When", "Where", "Dial", "Phone",
}
_VOICE_TAG = re.compile(r"<v(?:\.[^ >]*)?\s+([^>]+)>")
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Line:
    seconds: float | None  # offset from the start, None when unknown
    speaker: str  # "" when unknown
    text: str


@dataclass(frozen=True)
class Transcript:
    lines: tuple[Line, ...]
    approx_times: bool = False  # True when times are only known to the nearest audio chunk

    @property
    def has_speakers(self) -> bool:
        return any(line.speaker for line in self.lines)

    @property
    def speakers(self) -> list[str]:
        seen: list[str] = []
        for line in self.lines:
            if line.speaker and line.speaker not in seen:
                seen.append(line.speaker)
        return seen

    @property
    def duration(self) -> float | None:
        times = [line.seconds for line in self.lines if line.seconds is not None]
        return max(times) if times else None

    def to_json(self) -> str:
        rows = [[line.seconds, line.speaker, line.text] for line in self.lines]
        return json.dumps({"approx_times": self.approx_times, "lines": rows})

    @staticmethod
    def from_json(text: str) -> "Transcript":
        data = json.loads(text)
        return Transcript(tuple(Line(*row) for row in data["lines"]), bool(data["approx_times"]))


def clock(seconds: float | None, approx: bool = False) -> str:
    """Seconds as HH:MM:SS, with ~ in front when the time is approximate."""
    if seconds is None:
        return ""
    whole = int(seconds)
    return f"{'~' if approx else ''}{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def _seconds(stamp: str) -> float:
    parts = [float(p) for p in stamp.replace(",", ".").split(":")]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


_NOT_A_SPEAKER = re.compile(r"(?i)\b(?:pass\s?code|password|pin|code|id|dial[\s-]?in|url|access)\b")  # "Alex Link" stays a person


def _split_speaker(text: str) -> tuple[str, str]:
    match = _SPEAKER.match(text)
    if not match or _NOT_A_SPEAKER.search(match.group("name")):
        return "", text  # "Join Code: fern wren" is a label and its value, not a person speaking
    return match.group("name"), match.group("text")


def _parse_cues(text: str) -> list[Line]:
    """WebVTT and SRT: a time line with -->, then the words until a blank line."""
    lines: list[Line] = []
    rows = text.splitlines()
    i = 0
    while i < len(rows):
        cue = _CUE.match(rows[i])
        if not cue:
            i += 1
            continue
        body: list[str] = []
        i += 1
        while i < len(rows) and rows[i].strip():
            body.append(rows[i].strip())
            i += 1
        words = " ".join(body)
        voice = _VOICE_TAG.search(words)
        words = _TAG.sub("", words).strip()
        speaker, words = (voice.group(1).strip(), words) if voice else _split_speaker(words)
        if words:
            lines.append(Line(_seconds(cue.group(1)), speaker, words))
    return lines


def _parse_saved_captions(text: str) -> list[Line]:
    """Zoom saved captions: "[Name] 10:02:31" on one line, the words on the next lines."""
    lines: list[Line] = []
    first: float | None = None
    speaker, when, body = "", None, []

    def flush() -> None:
        if body:
            lines.append(Line(when, speaker, " ".join(body)))

    for row in text.splitlines():
        head = _CAPTION_HEAD.match(row.strip())
        if head:
            flush()
            stamp = _seconds(head.group("time"))
            first = stamp if first is None else first
            offset = stamp - first
            speaker, when, body = head.group("name").strip(), offset + (86400 if offset < 0 else 0), []
        elif row.strip():
            body.append(row.strip())
    flush()
    return lines


def _parse_plain(text: str) -> list[Line]:
    """One remark per line. A leading time and a leading "Name:" are both optional."""
    raw: list[tuple[float | None, str]] = []
    for row in text.splitlines():
        row = row.strip()
        if not row:
            continue
        timed = _TIME_FIRST.match(row)
        raw.append((_seconds(timed.group("time")), timed.group("rest")) if timed else (None, row))
    stamps = [t for t, _ in raw if t is not None]
    first = stamps[0] if stamps else 0.0
    wall_clock = bool(stamps) and first > 3600  # "10:02:31" is a time of day, not an offset

    names = [_split_speaker(words)[0] for _, words in raw]
    mostly_named = sum(1 for name in names if name) * 2 >= len(names)  # the file is written as "Name: words"
    speakers = {name for name in names if name and name not in _LABELS and (mostly_named or names.count(name) > 1)}
    lines = []
    for when, words in raw:
        speaker, said = _split_speaker(words)
        if speaker not in speakers:  # "Note: ..." is a label, not a person
            speaker, said = "", words
        if when is not None and wall_clock:
            when = when - first + (86400 if when < first else 0)
        lines.append(Line(when, speaker, said))
    return lines


def _merge(lines: list[Line], gap: float = 30.0, limit: int = 400) -> list[Line]:
    """Join caption fragments that belong to one sentence.

    Captions often cut a sentence into several cues. A cue is joined to the one before it when
    the speaker is the same and the earlier cue did not finish its sentence.
    """
    merged: list[Line] = []
    for line in lines:
        last = merged[-1] if merged else None
        unfinished = last is not None and not last.text.rstrip().endswith((".", "?", "!"))
        close = last is not None and last.seconds is not None and line.seconds is not None and line.seconds - last.seconds <= gap
        if last and unfinished and last.speaker == line.speaker and close and len(last.text) + len(line.text) < limit:
            merged[-1] = Line(last.seconds, last.speaker, f"{last.text} {line.text}")
        else:
            merged.append(line)
    return merged


def parse_transcript(text: str, filename: str = "") -> Transcript:
    """Pick the parser from the content, so a wrong file extension does no harm."""
    text = text.lstrip("﻿")
    if text.lstrip()[:6] == "WEBVTT" or "-->" in text and _CUE.search(text) or any(_CUE.match(row) for row in text.splitlines()[:50]):
        lines = _parse_cues(text)
    elif sum(1 for row in text.splitlines() if _CAPTION_HEAD.match(row.strip())) >= 1:
        lines = _parse_saved_captions(text)
    else:
        lines = _parse_plain(text)
    return Transcript(tuple(_merge(lines)))


def redacted(transcript: Transcript) -> Transcript:
    """The same transcript with join links, passcodes and meeting IDs removed from every line."""
    texts = scrub_rows([(line.speaker, line.text) for line in transcript.lines])  # neighbours matter: a value can stand on the next line
    return Transcript(tuple(Line(l.seconds, redact(l.speaker), text) for l, text in zip(transcript.lines, texts, strict=True)), transcript.approx_times)


def apply_terms(transcript: Transcript, terms: tuple[tuple[str, str], ...]) -> tuple[Transcript, dict[str, int]]:
    """Replace words that speech-to-text gets wrong (whole words, any letter case).

    Returns the corrected transcript and how often each correction was used. The line count
    and order do not change, so a line number means the same line in both versions.
    """
    counts: dict[str, int] = {}
    lines = list(transcript.lines)
    for heard, actual in terms:
        pattern = re.compile(rf"(?<!\w){re.escape(heard)}(?!\w)", re.I)
        for index, line in enumerate(lines):
            fixed, n = pattern.subn(lambda match, actual=actual: actual, line.text)
            if n and fixed != line.text:
                lines[index] = Line(line.seconds, line.speaker, fixed)
                label = f'"{heard}" as "{actual}"'
                counts[label] = counts.get(label, 0) + n
    return Transcript(tuple(lines), transcript.approx_times), counts


def sentences(paragraph: str) -> list[str]:
    """Split Whisper's one-paragraph output into sentences."""
    parts = re.split(r"(?<=[.?!])\s+(?=[A-Z\"'(\[])", re.sub(r"\s+", " ", paragraph).strip())
    return [part for part in parts if part]


# ---- host summaries ---------------------------------------------------------------------------


class _TextOnly(HTMLParser):
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "ul", "ol"}
    _CELL = {"td", "th"}  # cells of one row stay on one line, with a space between them

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        if tag in self._BLOCK:
            self.parts.append("\n")
        elif tag in self._CELL:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    parser = _TextOnly()
    parser.feed(markup)
    rows = [re.sub(r"\s+", " ", row).strip() for row in "".join(parser.parts).splitlines()]
    return "\n".join(row for row in rows if row)


def read_document(path: Path) -> str:
    """Plain text of a host summary saved as .txt, .md, .html or .eml (a saved email)."""
    suffix = path.suffix.lower()
    if suffix == ".eml":
        message = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
        body = message.get_body(preferencelist=("plain", "html"))
        if body is None:
            return ""
        content = body.get_content()
        return html_to_text(content) if body.get_content_type() == "text/html" else content
    text = path.read_text(encoding="utf-8", errors="replace")
    return html_to_text(text) if suffix in (".html", ".htm") else text
