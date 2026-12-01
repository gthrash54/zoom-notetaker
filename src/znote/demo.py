"""The synthetic demo. Everything here is made up: calendar, recordings, transcripts, names.

`build()` makes a sandbox folder with its own config, a fake Outlook calendar (in the exact
shape Microsoft Graph returns), a fake Zoom recording folder, an inbox and an empty vault.
`story()` then walks through two weeks with a pinned clock and runs the real pipeline at
each step. The tests use the same sandbox, so the demo and the tests cannot drift apart.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from . import config as config_module
from . import pipeline, report
from .config import Config, ConfigError
from .events import parse_event
from .state import State
from .summarize import LocalModel
from .text import strf

CHICAGO = ZoneInfo("America/Chicago")
MARKER = ".znote-demo"
LISTING = ".znote-demo-files"
LINK_RIVERA = "https://example.zoom.us/j/91234567890?pwd=DemoPasscodeAAA111"  # fake. Shared by two series on purpose.
LINK_ALEX = "https://example.zoom.us/j/92222222222?pwd=DemoPasscodeCCC333"
LINK_SAM = "https://example.zoom.us/j/93333333333?pwd=DemoPasscodeDDD444"
SECRETS = ("zoom.us/j/", "DemoPasscode", "424242", "91234567890", "912 3456 7890")  # must never reach a note or a log

SERIES = {
    "lab": ("AAMkDEMO-series-rivera-lab-meeting", "Rivera Lab Meeting", "dana.rivera@example.edu", "Dana Rivera"),
    "one": ("AAMkDEMO-series-rivera-one-on-one", "Rivera 1:1", "dana.rivera@example.edu", "Dana Rivera"),
    "jc": ("AAMkDEMO-series-journal-club", "Journal Club", "elena.petrov@example.edu", "Elena Petrov"),
    "alex": ("AAMkDEMO-series-weekly-sync-alex", "Weekly Sync", "alex.kim@example.edu", "Alex Kim"),
    "sam": ("AAMkDEMO-series-weekly-sync-sam", "Weekly Sync", "sam.ortiz@example.edu", "Sam Ortiz"),
    "writing": ("AAMkDEMO-series-thesis-writing", "Thesis Writing Group", "writing.group@example.edu", "Writing Group"),
    "seminar": ("AAMkDEMO-series-dept-seminar", "Department Seminar", "seminars@example.edu", "Seminar Office"),
}


def local(stamp: str) -> datetime:
    """A demo clock time, written in Central time, for example "2026-11-30 10:00"."""
    return datetime.fromisoformat(stamp).replace(tzinfo=CHICAGO)


def _graph_stamp(moment: datetime) -> dict:
    return {"dateTime": moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0000000"), "timeZone": "UTC"}


def graph_event(
    series: str, start: str, minutes: int, *, original: str | None = None, response: str = "accepted",
    cancelled: bool = False, location: str = "", body: str = "", teams: bool = False, single_id: str = "",
) -> dict:
    """One event in the shape calendarView returns it. `series` is a key of SERIES."""
    series_id, subject, address, name = SERIES[series]
    begin = local(start)
    first = local(original) if original else begin
    event = {
        "@odata.etag": 'W/"demo"',
        "id": single_id or f"AAMkDEMO-{series}-{first:%Y%m%d}",
        "subject": ("Canceled: " if cancelled else "") + subject,
        "type": "singleInstance" if single_id else ("exception" if original or cancelled else "occurrence"),
        "seriesMasterId": None if single_id else series_id,
        "isCancelled": cancelled,
        "isOrganizer": False,
        "isOnlineMeeting": teams,
        "onlineMeetingProvider": "teamsForBusiness" if teams else "unknown",
        "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/demo-not-real"} if teams else None,
        "onlineMeetingUrl": None,
        "responseStatus": {"response": response, "time": "2026-11-01T15:00:00Z"},
        "start": _graph_stamp(begin),
        "end": _graph_stamp(begin + timedelta(minutes=minutes)),
        "location": {"displayName": location, "locationType": "default"},
        "locations": [{"displayName": location}] if location else [],
        "organizer": {"emailAddress": {"name": name, "address": address}},
    }
    if not single_id:
        event["originalStart"] = first.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if body:
        event["body"] = {"contentType": "html", "content": body}
    return event


_SAFELINK_BODY = (
    "<html><body><p>Join Zoom Meeting<br>"
    '<a href="https://nam02.safelinks.protection.outlook.com/?url=https%3A%2F%2Fexample.zoom.us%2Fj%2F91234567890'
    '%3Fpwd%3DDemoPasscodeAAA111&amp;data=05%7C02%7Cdemo&amp;reserved=0">Click to join</a></p>'
    "<p>Meeting ID: 912 3456 7890<br>Passcode: 424242</p></body></html>"
)


def calendar(version: int) -> dict:
    """The fake calendar. Version 2 has one occurrence moved, one canceled and one declined."""
    changed = version >= 2
    events = [
        # Rivera Lab Meeting: Mondays 10:00 to 11:00 Central. The link is in the location field.
        graph_event("lab", "2026-11-30 10:00", 60, location=LINK_RIVERA),
        graph_event("lab", "2026-12-08 14:00", 60, original="2026-12-07 10:00", location=LINK_RIVERA)
        if changed else graph_event("lab", "2026-12-07 10:00", 60, location=LINK_RIVERA),
        graph_event("lab", "2026-12-14 10:00", 60, cancelled=changed, location=LINK_RIVERA),
        # Rivera 1:1: right after lab meeting, same Zoom link, which sits only in the invite text.
        *[graph_event("one", f"{day} 11:00", 30, location="Zoom", body=_SAFELINK_BODY) for day in ("2026-11-30", "2026-12-07", "2026-12-14")],
        # Journal Club: Wednesdays at noon. No link is visible in any field.
        graph_event("jc", "2026-12-02 12:00", 60, location="Zoom"),
        graph_event("jc", "2026-12-09 12:00", 60, location="Zoom", response="declined" if changed else "accepted"),
        # Two different series with the same title, same day.
        *[graph_event("alex", f"{day} 09:00", 30, location=LINK_ALEX) for day in ("2026-12-03", "2026-12-10")],
        *[graph_event("sam", f"{day} 15:00", 30, location=LINK_SAM) for day in ("2026-12-03", "2026-12-10")],
        # Not on the allowlist.
        *[graph_event("writing", f"{day} 16:00", 60, location="https://example.zoom.us/j/94444444444") for day in ("2026-12-01", "2026-12-08")],
        *[graph_event("seminar", f"{day} 12:00", 60, teams=True, location="Microsoft Teams Meeting") for day in ("2026-12-04", "2026-12-11")],
        graph_event("writing", "2026-12-01 15:00", 30, single_id="AAMkDEMO-single-vendor-demo", response="notResponded", location="https://example.zoom.us/j/95555555555"),
    ]
    return {"@odata.context": "https://graph.microsoft.com/v1.0/$metadata#users('demo')/calendarView", "value": events}


CONFIG = """# znote demo config. Everything it points at is inside this sandbox folder.
[me]
names = ["Jamie"]
timezone = "America/Chicago"

[paths]
state = "state"

[calendar]
source = "fixture"
fixture = "calendar.json"
lookback_days = 6
lookahead_days = 15

[zoom]
recordings_dir = "Zoom"
timezone = "America/Chicago"   # the made-up recordings are named in Central time, wherever the demo runs

[inbox]
path = "Inbox"

[notes]
vault = "Vault"
folder = "Meetings/Zoom"
filename = "{date} - {who} - {topic}"
quiet_seconds = 0   # the demo edits a note and runs again at once
transcript_in_note = true

[whisper]
backend = "voxtype"
chunk_seconds = 20

[summary]
backend = "ollama"
model = "gemma3:4b"

[terms]
"Kilo sort" = "Kilosort"

[[series]]
name = "Rivera Lab Meeting"
organizer = "dana.rivera@example.edu"
series_id = "AAMkDEMO-series-rivera-lab-meeting"
who = "Rivera lab"
topic = "Lab meeting"
kind = "lab_meeting"

[[series]]
name = "Rivera 1:1"
organizer = "dana.rivera@example.edu"
series_id = "AAMkDEMO-series-rivera-one-on-one"
who = "Dana Rivera"
topic = "One on one"
kind = "one_on_one"

[[series]]
name = "Journal Club"
organizer = "elena.petrov@example.edu"
subject = "Journal Club"
kind = "journal_club"

[[series]]
name = "Weekly Sync (Alex)"
organizer = "alex.kim@example.edu"
subject = "Weekly Sync"
kind = "general"

[[series]]
name = "Weekly Sync (Sam)"
organizer = "sam.ortiz@example.edu"
subject = "Weekly Sync"
kind = "general"
"""


def default_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or "~/.cache"
    return Path(base).expanduser() / "znote-demo"


def data_file(name: str) -> bytes:
    return resources.files("znote.demo_data").joinpath(name).read_bytes()


def put(path: Path, content: bytes | str, written: str) -> None:
    """Create a file as if it had been written at the given demo clock time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        content = content.encode("utf-8")
    path.write_bytes(content)
    stamp = local(written).timestamp()
    os.utime(path, (stamp, stamp))


def _listing(root: Path) -> dict[str, list[int] | str]:
    """Everything you might have added or changed in the sandbox: files with size and time, folders and links by name."""
    found: dict[str, list[int] | str] = {}
    for folder, folders, files in os.walk(root, followlinks=False):
        here = Path(folder)
        if here == root:
            folders[:] = [name for name in folders if name != "state"]  # znote's own bookkeeping
        for name in folders:
            found[str((here / name).relative_to(root))] = "link" if (here / name).is_symlink() else "folder"
        for name in files:
            path = here / name
            if here == root and name in (MARKER, LISTING, "now.txt"):
                continue
            info = path.lstat()
            found[str(path.relative_to(root))] = "link" if path.is_symlink() else [info.st_size, info.st_mtime_ns]
    return found


def seal(root: Path) -> None:
    """Remember what the finished demo looks like, so a later run can tell whether you changed it."""
    (root / LISTING).write_text(json.dumps(_listing(root)), encoding="utf-8")


def _untouched(root: Path) -> bool:
    try:
        return json.loads((root / LISTING).read_text(encoding="utf-8")) == _listing(root)
    except (OSError, ValueError):
        return False  # no listing: the demo did not finish, so nobody can say what is yours


def build(root: Path, say: Callable[[str], None] | None = None) -> Config:
    """Create a fresh sandbox.

    An existing one is replaced only if znote made it and nothing in it was changed since the
    demo finished. Otherwise it is kept under another name, so nothing you added or edited is lost.
    """
    if root.exists() and any(root.iterdir()):
        if not (root / MARKER).exists():
            raise ConfigError(f"{root} is not empty and is not a znote demo folder. Pick another folder.")
        if _untouched(root):
            shutil.rmtree(root)
        else:
            kept = next(path for n in range(1, 10_000) if not (path := root.with_name(f"{root.name}.kept-{n}")).exists())
            root.rename(kept)
            if say:
                say(f"The earlier demo folder was changed after it was made, so it was kept as {kept}")
    for folder in ("Zoom", "Inbox", "Vault/Meetings/Zoom", "state"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / MARKER).write_text("Made by `znote demo`. Safe to delete.\n", encoding="utf-8")
    (root / "config.toml").write_text(CONFIG, encoding="utf-8")
    set_calendar(root, 1)
    return config_module.load(root / "config.toml")


def set_calendar(root: Path, version: int) -> None:
    (root / "calendar.json").write_text(json.dumps(calendar(version), indent=1), encoding="utf-8")


def add_monday_recordings(root: Path) -> None:
    """Two finished local recordings from Monday, in two folders with the same Zoom room name."""
    lab = root / "Zoom" / "2026-11-30 10.01.12 Dana Rivera's Zoom Meeting"
    put(lab / "meeting_saved_closed_caption.txt", data_file("lab-meeting-transcript.txt"), "2026-11-30 11:03")
    put(lab / "audio1111111111.m4a", data_file("one-on-one-audio.m4a"), "2026-11-30 11:03")
    put(lab / "meeting_saved_new_chat.txt", "2026-11-30 10:05:00 From Demo to Everyone:\n\tsee https://example.zoom.us/j/91234567890\n", "2026-11-30 11:03")
    put(lab / "recording.conf", '{"items":[],"magic_number":1}', "2026-11-30 11:03")
    one = root / "Zoom" / "2026-11-30 11.02.40 Dana Rivera's Zoom Meeting"
    put(one / "audio2222222222.m4a", data_file("one-on-one-audio.m4a"), "2026-11-30 11:33")
    put(one / "recording.conf", '{"items":[],"magic_number":1}', "2026-11-30 11:33")
    # Folders znote must leave alone: chat only, and a recording of a meeting that is not followed.
    put(root / "Zoom" / "2026-12-01 09.15.03 Someone's Zoom Meeting" / "meeting_saved_new_chat.txt", "chat only\n", "2026-12-01 09:40")
    put(root / "Zoom" / "2026-11-28 14.00.00 Personal Meeting Room" / "audio3333333333.m4a", data_file("one-on-one-audio.m4a"), "2026-11-28 14:30")


def add_thursday_transcripts(root: Path) -> None:
    """Two host-shared cloud transcripts, named the way Zoom names downloads (GMT date and time)."""
    put(root / "Inbox" / "GMT20261203-150130_Recording.transcript.vtt", data_file("weekly-sync-alex.vtt"), "2026-12-03 15:40")
    put(root / "Inbox" / "GMT20261203-210045_Recording.transcript.vtt", data_file("weekly-sync-sam.vtt"), "2026-12-03 15:40")


def journal_club_folder(cfg: Config) -> Path:
    with State(cfg.state_dir, lock=False) as state:
        row = next(r for r in state.occurrences() if r["subject"] == "Journal Club" and r["start_utc"].startswith("2026-12-02"))
        return pipeline.drop_folder(cfg, row)


def edit_like_a_user(note_path: Path) -> None:
    """Change the note the way its owner might: one line of their own, and one generated block."""
    text = note_path.read_text(encoding="utf-8")
    text = text.replace("## Agenda\n1.", "## Agenda\n1. Ask Elena for the slides (my own line)")
    text = text.replace("- Waiting for host material.\n\n%% znote:end questions %%", "- My question: is the dataset public?\n\n%% znote:end questions %%")
    note_path.write_text(text, encoding="utf-8")


def story(root: Path, say: Callable[[str], None], *, use_model: bool = True, model: LocalModel | None = None) -> Path:
    """Run the whole demo. Returns the path of the lab meeting note."""

    def step(title: str, now: str, **kwargs: object) -> None:
        say(f"\n=== {title}  (demo clock: {strf(local(now), '%a %b %-d, %-I:%M %p')} Central) ===")
        result = pipeline.run(cfg, local(now), use_config_model=use_model, model=model, **kwargs)  # type: ignore[arg-type]
        for line in result.lines or ["Nothing new."]:
            say(f"  {line}")
        (root / "now.txt").write_text(now, encoding="utf-8")

    say(f"Sandbox: {root}")
    say("It is rebuilt on every run. A folder you changed after an earlier run is kept under another name.")
    cfg = build(root, say)
    now = "2026-11-30 08:00"
    say(f"\n=== 1. Preview: what would be followed  (demo clock: {strf(local(now), '%a %b %-d, %-I:%M %p')} Central) ===")
    start, end = local(now) - timedelta(days=cfg.lookback_days), local(now) + timedelta(days=cfg.lookahead_days)
    events = [parse_event(raw, "demo") for raw in pipeline.fetch_calendar(cfg, start, end)]
    say(report.upcoming(cfg, events, local(now), cfg.lookahead_days, show_all=True))

    add_monday_recordings(root)
    step("2. You attended Monday's two meetings and recorded with the host's permission", "2026-11-30 11:45")

    step("3. You missed Wednesday's Journal Club. Nothing from the host yet", "2026-12-02 13:30")
    step("4. The computer restarts. znote runs again", "2026-12-02 13:35")
    with State(cfg.state_dir, lock=False) as state:
        journal = next(Path(r["note_path"]) for r in state.occurrences() if r["subject"] == "Journal Club" and r["note_path"])
    edit_like_a_user(journal)
    say("  (You edit the placeholder note: one line of your own, and one generated block.)")

    add_thursday_transcripts(root)
    step("5. Two meetings with the same title. The hosts shared both transcripts", "2026-12-03 16:00")

    put(journal_club_folder(cfg) / "journal-club.vtt", data_file("journal-club.vtt"), "2026-12-04 08:50")
    step("6. The Journal Club transcript arrives two days late", "2026-12-04 09:00")

    set_calendar(root, 2)
    step("7. The organizer moves one meeting and cancels another. You decline a third", "2026-12-05 09:00", force_calendar=True)

    before = {p: p.stat().st_mtime_ns for p in cfg.notes_dir.glob("*.md")}
    step("8. The same run again. Nothing may change", "2026-12-05 09:05")
    rewritten = sum(1 for p, stamp in before.items() if p.stat().st_mtime_ns != stamp)
    say(f"  Notes rewritten by the repeated run: {rewritten}")

    say("\n=== Status at the end ===")
    say(status_text(cfg, local("2026-12-05 09:05")))
    leaked = [p.name for p in list(cfg.notes_dir.glob("*.md")) + [cfg.state_dir / "log"] if p.exists() and any(s in p.read_text(encoding="utf-8") for s in SECRETS)]
    say(f"\nJoin links or passcodes found in notes or the log: {len(leaked)}")
    say(f"Journal Club note kept your edits: {'my own line' in journal.read_text(encoding='utf-8') and 'is the dataset public' in journal.read_text(encoding='utf-8')}")
    say(f"\nNotes are in: {cfg.notes_dir}")
    seal(root)
    with State(cfg.state_dir, lock=False) as state:
        return next(Path(r["note_path"]) for r in state.occurrences() if r["subject"] == "Rivera Lab Meeting" and r["note_path"])


def status_text(cfg: Config, now: datetime, timer: str = "off", show_all: bool = True) -> str:
    """The status screen for a config, read without taking the run lock."""
    from . import materials  # local import keeps this module's top light

    with State(cfg.state_dir, lock=False) as state:
        meta = {key: state.get(key) for key in ("calendar_error", "calendar_synced_utc")}
        unsupported = [str(p) for p in materials.unsupported_files([cfg.inbox, *cfg.extra_inboxes])]
        kinds = {}  # what each note was or is being made from, so a hint can offer the command that fits
        for row in state.occurrences():
            stage = pipeline._stage(pipeline._work(cfg, row))
            if stage:
                kinds[row["short"]] = stage.get("kind", "")
        return report.status(
            cfg, state.occurrences(), state.materials("ambiguous"), unsupported, meta, state.problems(), now, timer, show_all,
            state.materials("empty"), state.materials("unmatched"), state.materials("extra"), kinds,
        )
