"""Write the Obsidian note for one meeting, and update it later without touching your edits.

Each generated part of a note sits between two marker lines:

    %% znote:begin decisions 3f2a9c1e07 %%
    ...generated text...
    %% znote:end decisions %%

Obsidian hides `%% ... %%` comments. The ten characters are a fingerprint of the text znote
wrote. On a rerun:
  * text outside the markers is yours and is never changed
  * a block whose text still matches its fingerprint is replaced with the new version
  * a block you edited is left alone. If there is a newer generated version, it is added
    right below as "Newer generated version", once.
  * a block you deleted stays deleted
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .kinds import DEFAULT_KIND, KINDS, PAPERS_HEADING, Kind
from .summarize import Point, Summary, best_sentence
from .text import atomic_write, excerpt, inert, inert_block_line, safe_filename
from .transcript import Transcript, clock

BLOCK_ORDER = ("status", "discussion", "decisions", "actions", "deadlines", "questions", "feedback", "ideas", "papers", "transcript")
# "empty" marks a block that holds only a placeholder such as "Waiting for host material."
_BEGIN = re.compile(r"^%% znote:begin (?P<id>[a-z.]+) (?P<hash>[0-9a-f]{10})(?P<empty> empty)? %%\s*$")
_ID = re.compile(r"^%% znote:id (?P<short>[0-9a-f]{8}) %%\s*$", re.M)
_FENCE = "~~~~"


@dataclass
class NoteData:
    """Everything the note shows. The pipeline fills this in."""

    title: str
    date: str  # YYYY-MM-DD, local
    when: str  # for example "Monday, November 30, 2026, 10:00 to 11:00 AM CST"
    organizer: str
    project: str
    short: str
    status: str  # for example "Notes ready" or "Waiting for host material"
    status_lines: list[str] = field(default_factory=list)  # extra lines for the status box
    source: str = ""  # which input produced the notes
    kind: Kind = KINDS[DEFAULT_KIND]
    summary: Summary | None = None
    transcript: Transcript | None = None  # as transcribed. Shown at the bottom of the note.
    evidence: Transcript | None = None  # the same lines after jargon corrections. Quotes come from here.
    transcript_label: str = ""
    host_summary: str = ""  # text of a summary the host shared, shown as shared
    show_transcript: bool = True  # False keeps the transcript text out of the note
    transcript_note: str = ""  # shown in place of a transcript that is not in the note
    placeholder: str = "Nothing yet."  # shown in empty sections


def block_hash(content: str) -> str:
    """Fingerprint of a block's text. Only blank lines at the two ends are ignored."""
    return hashlib.sha256(content.strip("\n").encode("utf-8")).hexdigest()[:10]


def wrap(block_id: str, content: str, empty: bool = False) -> str:
    """A block between its two marker lines. `empty` says the text is only a placeholder."""
    content = content.strip("\n")
    return f"%% znote:begin {block_id} {block_hash(content)}{' empty' if empty else ''} %%\n\n{content}\n\n%% znote:end {block_id} %%"


# ---- rendering (no I/O) ----------------------------------------------------------------------


def _cite(index: int, transcript: Transcript | None, claim: str) -> str:
    """The evidence for an item: time, speaker and the sentence of the transcript that supports it."""
    if transcript is None or not (0 <= index < len(transcript.lines)):
        return ""
    line = transcript.lines[index]
    when = clock(line.seconds, transcript.approx_times)
    who = f"{inert(line.speaker)}: " if line.speaker else ""
    quote = inert(excerpt(best_sentence(line.text, claim))).replace('"', "'")
    return f" ({when + ' ' if when else ''}{who}\"{quote}\")"


def _later(index: int | None, transcript: Transcript | None, what: str) -> str:
    """" Changed later (00:33:38)." for an item that a later line changes or answers."""
    if index is None or transcript is None or not (0 <= index < len(transcript.lines)):
        return ""
    when = clock(transcript.lines[index].seconds, transcript.approx_times)
    return f" **{what} later{' (' + when + ')' if when else ''}.**"


def _bullets(rows: list[str], empty: str) -> str:
    return "\n".join(f"- {row}" for row in rows) if rows else f"- {empty}"


def _fenced(rows: list[str]) -> str:
    return "\n".join([f"{_FENCE}text", *rows, _FENCE])


def _transcript_rows(transcript: Transcript) -> list[str]:
    rows = []
    for line in transcript.lines:
        when = f"[{clock(line.seconds, transcript.approx_times)}] " if line.seconds is not None else ""
        who = f"{line.speaker}: " if line.speaker else ""
        rows.append(inert_block_line(f"{when}{who}{line.text}"))
    return rows


def render_blocks(data: NoteData) -> dict[str, str]:
    """The generated text of every block, keyed by block id."""
    summary, transcript = data.summary, data.transcript
    quoted = data.evidence or transcript
    status = ["> [!info] Zoom notetaker", f"> **Status:** {inert(data.status)}", f"> **Meeting:** {inert(data.title)}. {inert(data.when)}."]
    if data.organizer:
        status[-1] += f" Organizer: {inert(data.organizer)}."
    if data.source:
        status.append(f"> **Source:** {inert(data.source)}")
    if summary:
        status.append(f"> **Summary by:** {inert(summary.model)}, on this computer. It can be wrong. Check it against the transcript.")
    if transcript and transcript.speakers:
        status.append(f"> **Speakers in the transcript:** {inert(', '.join(transcript.speakers))}")
    status += [f"> {inert(row)}" for row in data.status_lines]
    if transcript or data.host_summary:
        status.append("> Join links, passcodes and meeting IDs are removed from this note.")

    empty = "None stated." if summary else data.placeholder
    discussion = _bullets([inert(text) for text in summary.overview] if summary else [], empty)
    if summary and summary.unverified:
        discussion += "\n\n**Model output with no matching transcript line (not verified):**\n" + _bullets([inert(t) for t in summary.unverified], "")
    if summary and summary.dropped:
        discussion += f"\n\n{summary.dropped} item(s) were left out because the source line was an instruction aimed at an AI, not meeting content."

    table = ["| Owner | Task | Due |", "|---|---|---|"]
    for action in summary.actions if summary else ():
        owner = "**You**" if action.mine else "You? (asked without your name)" if action.likely else (inert(action.owner, table_cell=True) or "Unclear")
        task = inert(action.task, table_cell=True) + inert_cell(_cite(action.line, quoted, action.task)) + _later(action.later, quoted, "Changed")
        table.append(f"| {owner} | {task} | {inert(action.due, table_cell=True)} |")
    if len(table) == 2:
        table.append(f"|  | {empty} |  |")

    parts = []
    if data.host_summary:
        parts.append("**Summary from the host, as shared:**\n\n" + _fenced([inert_block_line(row) for row in data.host_summary.splitlines() if row.strip()]))
    if transcript and data.show_transcript:
        label = f" ({inert(data.transcript_label)})" if data.transcript_label else ""
        parts.append(f"**Transcript**{label}:\n\n" + _fenced(_transcript_rows(transcript)))
    elif data.transcript_note:
        parts.append(inert(data.transcript_note))

    def points(items: tuple[Point, ...] | None, later: str = "Changed") -> str:
        return _bullets([inert(p.text) + _cite(p.line, quoted, p.text) + _later(p.later, quoted, later) for p in items or ()], empty)

    return {
        "status": "\n".join(status),
        "discussion": discussion,
        "decisions": points(summary.decisions if summary else None)
        + ("\n\nIn meeting order. If two of these disagree, the later one stands." if summary and len(summary.decisions) > 1 else ""),
        "actions": "\n".join(table),
        "deadlines": points(summary.deadlines if summary else None),
        "questions": points(summary.questions if summary else None, "Answered"),
        "feedback": points(summary.feedback if summary else None),
        "ideas": points(summary.ideas if summary else None),
        "papers": points(summary.papers if summary else None) + ("\n\nNames are as said in the meeting. Nothing was looked up." if summary and summary.papers else ""),
        "transcript": "\n\n".join(parts) if parts else data.placeholder,
    }


def inert_cell(text: str) -> str:
    """Evidence text is already inert. It only needs the table separator removed."""
    return text.replace("|", "/")


def _yaml(value: str) -> str:
    """A front matter value. Quoted unless it is plain words, so a colon or hash cannot break the YAML."""
    value = inert(value)
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _./-]*", value) or not value else json.dumps(value, ensure_ascii=False)


def offerable_blocks(data: NoteData) -> set[str]:
    """Blocks that hold real content right now (not a placeholder)."""
    names: set[str] = set()
    if data.summary is not None:
        names |= {"discussion", "decisions", "actions", "deadlines", "questions", "feedback", "ideas", "papers"}
    if data.transcript is not None or data.host_summary:
        names.add("transcript")
    return names


def new_note(data: NoteData, blocks: dict[str, str]) -> str:
    """A complete new note. Follows the vault's meeting template, with generated blocks inside."""
    filled = offerable_blocks(data) | {"status"}
    b = {name: wrap(name, text, empty=name not in filled) for name, text in blocks.items()}
    return "\n".join(
        [
            "---",
            f"date: {data.date}",
            "type: meeting",
            "attendees: []",
            f"project: {_yaml(data.project)}".rstrip(),
            "tags: [meeting]",
            "---",
            "",
            f"# {inert(data.title)} ({data.date})",
            "",
            "**Attendees:**",
            "**Project / context:**",
            "",
            b["status"],
            "",
            "## Agenda",
            "1.",
            "",
            "## Discussion",
            b["discussion"],
            "",
            "## Decisions",
            b["decisions"],
            "",
            "## Action items",
            b["actions"],
            "",
            "## Deadlines",
            b["deadlines"],
            "",
            "## Open questions",
            b["questions"],
            "",
            f"## {data.kind.feedback_heading}",
            b["feedback"],
            "",
            f"## {data.kind.ideas_heading}",
            b["ideas"],
            "",
            f"## {PAPERS_HEADING}",
            b["papers"],
            "",
            "## Follow-ups",
            "- [ ]",
            "",
            "## Transcript",
            b["transcript"],
            "",
            f"%% znote:id {data.short} %%",
            "",
        ]
    )


# ---- merging into an existing note (no I/O) --------------------------------------------------


def _locate(rows: list[str], block_id: str) -> tuple[int, int, str] | None:
    """(begin line, end line, fingerprint in the marker) of a block, or None."""
    for start, row in enumerate(rows):
        begin = _BEGIN.match(row)
        if begin and begin.group("id") == block_id:
            closing = f"%% znote:end {block_id} %%"
            for end in range(start + 1, len(rows)):
                if rows[end].strip() == closing:
                    return start, end, begin.group("hash")
            return None  # the closing marker is gone: treat the block as yours now
    return None


def _is_empty(rows: list[str], start: int) -> bool:
    return bool(_BEGIN.match(rows[start]).group("empty"))  # type: ignore[union-attr]


def has_content(text: str) -> bool:
    """True when at least one block of the note holds real generated content, not a placeholder."""
    return any((m := _BEGIN.match(row)) and not m.group("empty") and m.group("id") != "status" for row in text.split("\n"))


@dataclass
class MergeReport:
    updated: list[str] = field(default_factory=list)  # blocks replaced with a new version
    kept: list[str] = field(default_factory=list)  # blocks you edited, left alone
    offered: dict[str, str] = field(default_factory=dict)  # block id -> fingerprint newly offered


def _release(rows: list[str], spot: tuple[int, int, str]) -> None:
    """Remove a block's two marker lines and keep its text. The text is yours from then on."""
    del rows[spot[1]]
    del rows[spot[0]]


def _drop_offer(rows: list[str], proposal_id: str) -> None:
    """Take an old "Newer generated version" block out. If you edited it, only its markers go."""
    spot = _locate(rows, proposal_id)
    if spot is None:
        return
    if block_hash("\n".join(rows[spot[0] + 1 : spot[1]])) == spot[2]:
        del rows[spot[0] : spot[1] + 1]
    else:
        _release(rows, spot)


def has_blocks(text: str) -> bool:
    """True when the text holds at least one znote block marker."""
    return any(_BEGIN.match(row) for row in text.split("\n"))


def merge(
    text: str, blocks: dict[str, str], already_offered: dict[str, set[str]], offerable: set[str], clear: bool = False
) -> tuple[str, MergeReport]:
    """Put new block text into an existing note without overwriting anything you changed.

    `offerable` names the blocks whose new text is real content. Two rules follow from it:
      * Only real content is ever offered next to a block you edited.
      * A placeholder never replaces real content, unless `clear` says the content no longer
        belongs to this meeting (its recording was assigned to another one). Without this rule
        a second computer, or a lost state folder, would wipe finished notes.
    """
    rows = text.split("\n")
    report = MergeReport()
    for block_id in BLOCK_ORDER:
        if block_id not in blocks:
            continue
        new = blocks[block_id].strip("\n")
        new_hash = block_hash(new)
        spot = _locate(rows, block_id)
        if spot is None:  # you removed this block
            if clear:
                _drop_offer(rows, f"{block_id}.new")  # what znote offered next to it no longer belongs here
            continue
        start, end, written_hash = spot
        current_hash = block_hash("\n".join(rows[start + 1 : end]))
        proposal_id = f"{block_id}.new"
        is_content = block_id in offerable or block_id == "status"
        if not is_content and not _is_empty(rows, start) and not clear:
            continue  # real content stays until there is real content to replace it
        if current_hash == written_hash:  # untouched since znote wrote it
            if new_hash != written_hash or _is_empty(rows, start) == is_content:
                rows[start : end + 1] = wrap(block_id, new, empty=not is_content).split("\n")
                report.updated.append(block_id)
            _drop_offer(rows, proposal_id)  # an earlier offer is no longer needed
            continue
        report.kept.append(block_id)
        if not is_content:
            _drop_offer(rows, proposal_id)  # the content it offered is gone (it was assigned elsewhere)
            continue
        if new_hash in (written_hash, current_hash) or new_hash in already_offered.get(block_id, set()):
            continue  # nothing newer than what you already have or were shown
        _drop_offer(rows, proposal_id)
        _, end, _ = _locate(rows, block_id)  # type: ignore[misc]
        offer = wrap(proposal_id, f"**Newer generated version. Your edited text above was kept.**\n\n{new}").split("\n")
        rows[end + 1 : end + 1] = ["", *offer]
        report.offered[block_id] = new_hash
    return "\n".join(rows), report


# ---- files -----------------------------------------------------------------------------------


def note_id(text: str) -> str:
    match = _ID.search(text)
    return match.group("short") if match else ""


def find_note(folder: Path, short: str) -> Path | None:
    """The note carrying this meeting's id, even if you renamed it."""
    if not folder.is_dir():
        return None
    for path in sorted(folder.rglob("*.md")):  # also in subfolders, in case you filed it
        try:
            if note_id(path.read_text(encoding="utf-8", errors="replace")) == short:
                return path
        except OSError:
            continue  # one unreadable file must not hide the others
    return None


def free_path(folder: Path, base: str, short: str, start_hhmm: str) -> Path:
    """A file name for a new note that never lands on another note."""
    base = safe_filename(base)
    for name in (base, f"{base} ({start_hhmm})", f"{base} ({short})"):
        path = folder / f"{name}.md"
        if not path.exists() and not path.is_symlink():  # a link that points nowhere holds the name too
            return path
    raise FileExistsError(f"Could not find a free file name for {base!r} in {folder}.")


def _read_settled(path: Path, tries: int = 20) -> str:
    """Read a file another program may be writing right now: wait until two reads in a row agree."""
    last = path.read_text(encoding="utf-8", errors="replace")
    for _ in range(tries):
        time.sleep(0.05)
        again = path.read_text(encoding="utf-8", errors="replace")
        if again == last:
            break
        last = again
    return last


def save(path: Path, new_text: str, expected: str | None, backup_dir: Path, stamp: str) -> bool:
    """Write the note if it is still what we read. Returns False if it changed under us.

    Before an existing note is replaced, the old version is copied to `backup_dir`.

    znote cannot lock a note against your editor, so it checks twice. Right before writing, the
    note must still be the text that was merged. Right after, the old file (kept reachable under
    a second name for that moment) must still be that text. If your editor saved into it in
    between, your version is put back and the caller merges again. What is left is an editor that
    replaces the whole file in the instant between two system calls.
    """
    if path.is_symlink():
        path = path.resolve()  # you keep this note somewhere else and linked it: write there, keep the link
    current = path.read_text(encoding="utf-8") if path.exists() else None
    if current != expected:
        return False
    if current == new_text:
        return True
    if current is None:
        return _create(path, new_text)
    backup_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(backup_dir / f"{stamp}.md", current)
    for old in sorted(backup_dir.glob("*.md"))[:-5]:
        old.unlink()

    held: Path | None = path.with_name(f".{path.name}.znote-held")
    try:
        held.unlink(missing_ok=True)  # type: ignore[union-attr]
        os.link(path, held)  # type: ignore[arg-type]  # a second name for the note as it is on disk now
    except OSError:
        held = None  # this file system has no hard links. The check before writing is all there is.
    try:
        if held is not None and held.read_text(encoding="utf-8", errors="replace") != current:
            return False  # saved by your editor since the read a few lines up
        atomic_write(path, new_text)
        if held is None or held.read_text(encoding="utf-8", errors="replace") == current:
            return True
        # Your editor wrote into the old file while znote was replacing it. Its text wins.
        yours = _read_settled(held)
        atomic_write(backup_dir / f"{stamp}-your-save.md", yours)
        if path.read_text(encoding="utf-8", errors="replace") == new_text:  # still znote's version: put yours back
            atomic_write(path, yours)
        return False
    finally:
        if held is not None:
            held.unlink(missing_ok=True)


def _create(path: Path, text: str) -> bool:
    """Create a new note. False if a file with that name appeared in the meantime: it is never overwritten."""
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f".{path.name}.znote-new")
    atomic_write(draft, text)
    try:
        try:
            os.link(draft, path)  # fails if the name is taken, and never shows a half-written note
        except FileExistsError:
            return False
        except OSError:  # no hard links here
            try:
                with open(path, "x", encoding="utf-8") as handle:
                    handle.write(text)
            except FileExistsError:
                return False
        return True
    finally:
        draft.unlink(missing_ok=True)
