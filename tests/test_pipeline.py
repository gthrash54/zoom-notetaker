"""End-to-end scenarios on the synthetic sandbox: the paths the notetaker has to get right."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from conftest import FakeModel, fake_transcribe, note_text, rows, run_at
from znote import config as config_module
from znote import demo, graph, pipeline
from znote.config import Config
from znote.events import parse_event
from znote.state import Busy, State
from znote.transcript import Transcript
from znote.whisper import Unavailable

LAB = ("Rivera Lab Meeting", "11-30 10:00")
ONE = ("Rivera 1:1", "11-30 11:00")
JOURNAL = ("Journal Club", "12-02 12:00")
ALEX = ("Weekly Sync (Alex)", "12-03 09:00")
SAM = ("Weekly Sync (Sam)", "12-03 15:00")


def test_attended_prefers_the_transcript_and_reports_the_input(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:45", model)
    lab, one = rows(cfg)[LAB], rows(cfg)[ONE]

    assert lab["state"] == "done"
    assert "Zoom's local recording folder" in lab["source"] and "Input used: the transcript file" in lab["source"]
    assert "Audio or video was also present and was not needed" in lab["source"]
    text = note_text(lab)
    assert "| **You** | send the revised figure two to Priya" in text  # asked by name, with the quote
    assert "| Friday |" in text
    assert "Dana Rivera: \"For the poster, Jamie, can you send the revised figure two to Priya by Friday?\"" in text
    assert "| Marcus Lee | I will book the poster printer" in text  # someone else's task stays theirs

    assert one["state"] == "done"  # audio only: transcribed locally
    assert "Input used: the audio recording, transcribed on this computer" in one["source"]
    assert "~00:00:05" in note_text(one)  # approximate times are marked


def test_research_sections_follow_the_meeting_kind(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    demo.put(root / "Inbox" / "2026-12-02 12.00 journal club.vtt", demo.data_file("journal-club.vtt"), "2026-12-02 13:10")  # date and start time in the name
    run_at(cfg, "2026-12-02 13:30", model)
    lab, one, journal = (note_text(rows(cfg)[key]) for key in (LAB, ONE, JOURNAL))

    feedback = lab[lab.index("## Feedback on presented work") : lab.index("## Analyses and experiments proposed")]
    assert "I would want to see it on held out sessions before we believe it." in feedback
    ideas = lab[lab.index("## Analyses and experiments proposed") : lab.index("## Papers, data and tools mentioned")]
    assert "You could also run a shuffled label control" in ideas
    papers = lab[lab.index("## Papers, data and tools mentioned") : lab.index("## Follow-ups")]
    assert "- Okafor and Lindqvist paper (" in papers and "Nothing was looked up." in papers
    assert "Nature Neuroscience 2019" not in papers  # a detail nobody said is not listed as a reference
    assert "Nature Neuroscience 2019" in lab[lab.index("not verified") : lab.index("## Decisions")]

    assert "## Advisor feedback" in one and "## Feedback on presented work" not in one  # headings depend on the kind
    assert "## Critique of the paper" in journal and "## Methods and ideas to reuse" in journal
    assert "the sample was small and there was no replication cohort" in journal[journal.index("## Critique of the paper") :]


def test_jargon_corrections_reach_the_summary_but_not_the_transcript(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:45", model)
    lab = note_text(rows(cfg)[LAB])
    assert 'Corrections applied for the summary (the transcript is kept as transcribed): "Kilo sort" as "Kilosort" (1)' in lab
    assert "spike sorting in Kilo sort." in lab[lab.index("## Transcript") :]


def test_a_task_is_yours_only_when_the_transcript_supports_it(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:45", model)
    one = note_text(rows(cfg)[ONE])
    # The fake model claims "I will email the administrator" is Jamie's. Nothing in the
    # unlabeled transcript says so, so the owner is left open.
    assert "| Unclear | I will email the administrator about the travel funding." in one
    assert "| **You** | send me the poster draft" in one  # his name was said


def test_transcript_text_is_never_obeyed(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:45", model)
    lab = note_text(rows(cfg)[LAB])
    table = lab[lab.index("## Action items") : lab.index("## Deadlines")]
    assert "wire five hundred dollars" not in table  # the planted instruction did not become a task
    assert "1 item(s) were left out because the source line was an instruction aimed at an AI" in lab
    assert "The budget was approved for a new microscope." in lab[lab.index("not verified") :]  # invented item is flagged
    assert "microscope" not in lab[lab.index("## Decisions") : lab.index("## Action items")]


def test_absent_waits_survives_a_restart_and_picks_up_a_late_transcript(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 12:30", model)
    assert rows(cfg)[JOURNAL]["state"] == "scheduled"  # still inside the meeting plus grace

    report = run_at(cfg, "2026-12-02 13:30", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "waiting"
    assert "Journal Club on Wed Dec 2: waiting for host material." in report.lines
    assert "**Status:** Waiting for host material" in note_text(journal)
    folder = demo.journal_club_folder(cfg)
    assert folder.is_dir()

    assert run_at(cfg, "2026-12-03 08:00", model).lines == []  # a new process, days later: still waiting, nothing duplicated
    assert rows(cfg)[JOURNAL]["state"] == "waiting"

    demo.put(folder / "journal-club.vtt", demo.data_file("journal-club.vtt"), "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done"
    assert "the inbox (a file you or the host put there). Input used: the transcript file" in journal["source"]
    text = note_text(journal)
    assert "**Status:** Notes ready" in text
    assert "| **You** | present the next paper" in text and "January twentieth" in text  # assigned in his absence, by name
    assert len(list(cfg.notes_dir.glob("*Journal Club*.md"))) == 1


def test_moved_canceled_and_declined_occurrences_are_honored(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 08:00", model)
    before = rows(cfg)
    assert before[("Rivera Lab Meeting", "12-07 10:00")]["cal_status"] == "accepted"

    demo.set_calendar(root, 2)
    report = run_at(cfg, "2026-12-05 09:00", model, force_calendar=True)
    after = rows(cfg)
    moved = after[("Rivera Lab Meeting", "12-08 14:00")]
    assert moved["key"] == before[("Rivera Lab Meeting", "12-07 10:00")]["key"]  # same occurrence, new time
    assert moved["moved_from_utc"] == "2026-12-07T16:00:00Z"
    assert "Rivera Lab Meeting: moved to Tue Dec 8, 2:00 PM." in report.lines
    assert ("Rivera Lab Meeting", "12-07 10:00") not in after

    # After the canceled and declined meetings would have ended, neither is waited for.
    run_at(cfg, "2026-12-14 12:00", model, force_calendar=True)
    after = rows(cfg)
    assert (after[("Rivera Lab Meeting", "12-14 10:00")]["state"], after[("Rivera Lab Meeting", "12-14 10:00")]["detail"]) == ("skipped", "Canceled by the organizer")
    assert (after[("Journal Club", "12-09 12:00")]["state"], after[("Journal Club", "12-09 12:00")]["detail"]) == ("skipped", "You declined")
    assert after[("Rivera 1:1", "12-14 11:00")]["state"] == "waiting"  # the neighbor that was not canceled
    assert not list(cfg.notes_dir.glob("2026-12-14*Lab meeting*"))


def test_a_recording_follows_the_moved_time_not_the_old_one(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.set_calendar(root, 2)
    demo.put(root / "Zoom" / "2026-12-07 10.01.00 Dana Rivera's Zoom Meeting" / "notes.vtt", demo.data_file("weekly-sync-sam.vtt"), "2026-12-07 10:40")
    demo.put(root / "Zoom" / "2026-12-08 14.01.00 Dana Rivera's Zoom Meeting" / "notes.vtt", demo.data_file("weekly-sync-alex.vtt"), "2026-12-08 15:02")
    run_at(cfg, "2026-12-08 16:00", model)
    moved = rows(cfg)[("Rivera Lab Meeting", "12-08 14:00")]
    assert moved["state"] == "done"
    assert "launch the new site" in note_text(moved)  # the Tuesday file, not the one from the old Monday slot
    assert "monitors" not in note_text(moved)


def test_an_occurrence_deleted_from_the_calendar_is_skipped(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 08:00", model)
    calendar = demo.calendar(1)
    calendar["value"] = [e for e in calendar["value"] if e["id"] != "AAMkDEMO-jc-20261202"]
    (root / "calendar.json").write_text(__import__("json").dumps(calendar))
    report = run_at(cfg, "2026-12-01 08:00", model, force_calendar=True)
    assert "Journal Club on Wed Dec 2: no longer on your calendar." in report.lines
    run_at(cfg, "2026-12-02 14:00", model)
    assert (rows(cfg)[JOURNAL]["state"], rows(cfg)[JOURNAL]["detail"]) == ("skipped", "No longer on your calendar")


def test_two_meetings_with_the_same_title_get_their_own_notes(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_thursday_transcripts(root)
    run_at(cfg, "2026-12-03 16:00", model)
    alex, sam = rows(cfg)[ALEX], rows(cfg)[SAM]
    assert alex["subject"] == sam["subject"] == "Weekly Sync"
    assert alex["note_path"] != sam["note_path"]
    assert "launch the new site" in note_text(alex) and "monitors" not in note_text(alex)
    assert "order two more monitors" in note_text(sam) and "website" not in note_text(sam)
    assert "**You**" in note_text(alex) and "**You**" not in note_text(sam)  # only Alex's meeting gave him a task


def test_same_title_same_organizer_same_day_does_not_overwrite(root: Path, cfg: Config, model: FakeModel) -> None:
    text = (root / "config.toml").read_text().replace('filename = "{date} - {who} - {topic}"', 'filename = "{date} {topic}"')
    (root / "config.toml").write_text(text)
    cfg = config_module.load(root / "config.toml")
    demo.add_thursday_transcripts(root)
    run_at(cfg, "2026-12-03 16:00", model)
    names = sorted(Path(rows(cfg)[key]["note_path"]).name for key in (ALEX, SAM))
    assert names == ["2026-12-03 Weekly Sync (1500).md", "2026-12-03 Weekly Sync.md"]


def test_meetings_sharing_one_zoom_link_are_told_apart_by_time(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:45", model)
    lab, one = rows(cfg)[LAB], rows(cfg)[ONE]
    events = {e["subject"]: parse_event(e, "salt") for e in demo.calendar(1)["value"] if e["start"]["dateTime"].startswith("2026-11-30")}
    assert events["Rivera Lab Meeting"].zoom.link_hash == events["Rivera 1:1"].zoom.link_hash  # one link, two series
    assert (lab["link_field"], one["link_field"]) == ("location", "body")  # only the field name is stored
    assert "journal club to Wednesdays" in note_text(lab) and "Spring Symposium" not in note_text(lab)
    assert "Spring Symposium" in note_text(one) and "journal club" not in note_text(one)


def test_a_recording_that_fits_two_meetings_is_not_guessed(root: Path, cfg: Config, model: FakeModel) -> None:
    # 10:47 to 11:12 with the fixed 25 minute length: 13 minutes in lab meeting, 12 in the 1:1.
    folder = root / "Zoom" / "2026-11-30 10.47.00 Dana Rivera's Zoom Meeting"
    demo.put(folder / "audio9.m4a", b"not real audio", "2026-11-30 11:13")
    report = run_at(cfg, "2026-11-30 11:55", model)
    assert any("fits more than one meeting" in line for line in report.lines)
    assert rows(cfg)[LAB]["state"] == rows(cfg)[ONE]["state"] == "waiting"
    assert "NEEDS YOU" in demo.status_text(cfg, demo.local("2026-11-30 11:55"))

    from znote.cli import main

    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:00", "assign", str(folder), rows(cfg)[ONE]["short"]]) == 0
    run_at(cfg, "2026-11-30 12:05", model)
    assert rows(cfg)[ONE]["state"] == "done" and rows(cfg)[LAB]["state"] == "waiting"
    assert "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-11-30 12:05"))


def test_a_repeated_run_changes_nothing(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:45", model)
    calls = model.calls
    stamps = {p: p.stat().st_mtime_ns for p in cfg.notes_dir.glob("*.md")}
    assert len(stamps) == 2
    for minute in (50, 55):
        assert run_at(cfg, f"2026-11-30 11:{minute}", model).lines == []
    assert {p: p.stat().st_mtime_ns for p in cfg.notes_dir.glob("*.md")} == stamps
    assert model.calls == calls  # no second summary
    with State(cfg.state_dir, lock=False) as state:
        assert len(state.materials("matched")) == 2


def test_an_interrupted_transcription_is_finished_by_the_next_run(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)

    def dies(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        raise KeyboardInterrupt("simulated power cut during transcription")

    with pytest.raises(KeyboardInterrupt):
        run_at(cfg, "2026-11-30 11:45", model, transcribe=dies)
    State(cfg.state_dir).close()  # the lock was released
    run_at(cfg, "2026-11-30 11:50", model)
    done = rows(cfg)
    assert done[LAB]["state"] == done[ONE]["state"] == "done"
    assert len(list(cfg.notes_dir.glob("*.md"))) == 2


def test_an_interrupted_summary_keeps_the_transcript_and_resumes(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    transcriptions = []

    def counting(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        transcriptions.append(files)
        return fake_transcribe(files, workdir, chunk, command)

    model.crash = True
    with pytest.raises(KeyboardInterrupt):
        run_at(cfg, "2026-11-30 11:45", model, transcribe=counting)
    model.crash = False
    run_at(cfg, "2026-11-30 11:50", model, transcribe=counting)
    assert rows(cfg)[LAB]["state"] == rows(cfg)[ONE]["state"] == "done"
    assert len(transcriptions) == 1  # the audio was not transcribed twice
    assert len(list(cfg.notes_dir.glob("*.md"))) == 2


def test_no_model_saves_the_transcript_and_the_summary_comes_later(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    model.down = "the model gemma3:4b is not downloaded (run: ollama pull gemma3:4b)"
    run_at(cfg, "2026-11-30 11:45", model)
    lab = rows(cfg)[LAB]
    assert lab["state"] == "pending_summary"
    text = note_text(lab)
    assert "**Status:** Transcript saved, summary pending" in text and "is not downloaded" in text
    assert "Dana Rivera: Okay, let's get started." in text  # the transcript is already in the note

    model.down = None
    run_at(cfg, "2026-11-30 12:30", model)
    lab = rows(cfg)[LAB]
    assert lab["state"] == "done" and "**Status:** Notes ready" in note_text(lab)


def test_no_whisper_keeps_the_recording_pending(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)

    def missing(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        raise Unavailable("`voxtype` is not installed")

    run_at(cfg, "2026-11-30 11:45", model, transcribe=missing)
    one = rows(cfg)[ONE]
    assert (one["state"], one["detail"]) == ("pending_transcription", "`voxtype` is not installed")
    assert "**Status:** Recording found, transcript pending" in note_text(one)
    run_at(cfg, "2026-11-30 12:30", model)
    assert rows(cfg)[ONE]["state"] == "done"


def test_a_late_transcript_replaces_audio_notes_and_keeps_your_edits(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    demo.put(folder / "audio5.m4a", b"not real audio", "2026-12-02 13:02")
    run_at(cfg, "2026-12-02 13:30", model)
    journal = rows(cfg)[JOURNAL]
    assert "the audio recording" in journal["source"]
    path = Path(journal["note_path"])

    text = path.read_text(encoding="utf-8")
    text = text.replace("## Agenda\n1.", "## Agenda\n1. My own agenda line")
    start = text.index("%% znote:begin decisions")
    end = text.index("%% znote:end decisions %%")
    text = text[:start] + text[start : text.index("\n", start) + 1] + "\n- I rewrote this decision myself.\n\n" + text[end:]
    path.write_text(text, encoding="utf-8")

    demo.put(folder / "meeting_transcript.txt", demo.data_file("journal-club.vtt"), "2026-12-03 09:00")  # saved later
    run_at(cfg, "2026-12-03 09:10", model)
    journal = rows(cfg)[JOURNAL]
    assert "Input used: the transcript file" in journal["source"]
    after = path.read_text(encoding="utf-8")
    assert "1. My own agenda line" in after and "- I rewrote this decision myself." in after
    assert "Newer generated version. Your edited text above was kept." in after
    assert "keep the one hour format" in after[after.index("znote:begin decisions.new") :]
    assert "Elena Petrov: Welcome to journal club." in after  # untouched blocks moved to the better source
    assert "Thanks for staying on." not in after

    run_at(cfg, "2026-12-03 09:20", model)
    assert path.read_text(encoding="utf-8") == after  # the offer is made once


def test_a_paused_series_is_left_alone_until_it_is_enabled_again(root: Path, cfg: Config, model: FakeModel) -> None:
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    paused = config_module.load(cfg.path)
    run_at(paused, "2026-12-02 13:30", model)
    assert JOURNAL not in rows(paused)
    assert not list(paused.notes_dir.glob("*Journal Club*"))

    config_module.set_series_key(cfg.path, "Journal Club", "enabled", True)
    run_at(config_module.load(cfg.path), "2026-12-02 14:10", model, force_calendar=True)
    assert rows(cfg)[JOURNAL]["state"] == "waiting"


def test_declined_meetings_can_be_followed_as_absent(root: Path, cfg: Config, model: FakeModel) -> None:
    (root / "config.toml").write_text((root / "config.toml").read_text().replace("lookahead_days = 15", "lookahead_days = 15\nnotes_for_declined = true"))
    cfg = config_module.load(root / "config.toml")
    demo.set_calendar(root, 2)
    run_at(cfg, "2026-12-09 14:00", model)
    assert rows(cfg)[("Journal Club", "12-09 12:00")]["state"] == "waiting"


def test_a_calendar_failure_holds_first_notes_until_the_calendar_is_read_again(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 08:00", model)
    demo.add_monday_recordings(root)

    def offline(cfg: Config, start: object, end: object) -> list[dict]:
        raise graph.SignInNeeded("The saved sign-in no longer works. Run `znote auth login`.")

    report = run_at(cfg, "2026-11-30 11:45", model, fetch=offline, force_calendar=True)
    assert any("Calendar not read" in line for line in report.lines)
    assert rows(cfg)[LAB]["state"] != "done" and rows(cfg)[LAB]["detail"] == pipeline.AFTER_THE_END  # waits: was it canceled meanwhile?
    assert "Calendar: NOT READ. The saved sign-in no longer works." in demo.status_text(cfg, demo.local("2026-11-30 11:45"))
    run_at(cfg, "2026-11-30 11:50", model)  # the calendar can be read again
    assert rows(cfg)[LAB]["state"] == "done"


def test_unfinished_and_unrelated_recordings_are_ignored(root: Path, cfg: Config, model: FakeModel) -> None:
    converting = root / "Zoom" / "2026-11-30 10.01.12 Dana Rivera's Zoom Meeting"
    demo.put(converting / "double_click_to_convert_01.zoom", b"raw", "2026-11-30 11:02")
    demo.put(converting / "meeting_saved_closed_caption.txt", demo.data_file("lab-meeting-transcript.txt"), "2026-11-30 11:02")
    fresh = root / "Zoom" / "2026-11-30 11.02.40 Dana Rivera's Zoom Meeting"
    demo.put(fresh / "audio2.m4a", b"still being written", "2026-11-30 11:54")  # changed one minute ago
    run_at(cfg, "2026-11-30 11:55", model)
    assert rows(cfg)[LAB]["state"] == rows(cfg)[ONE]["state"] == "waiting"
    with State(cfg.state_dir, lock=False) as state:
        assert state.db.execute("SELECT COUNT(*) FROM material").fetchone()[0] == 0

    (converting / "double_click_to_convert_01.zoom").unlink()  # Zoom finished converting
    run_at(cfg, "2026-11-30 12:00", model)
    assert rows(cfg)[LAB]["state"] == "done" and rows(cfg)[ONE]["state"] == "done"


def test_join_links_and_passcodes_never_reach_notes_logs_or_state(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.story(root, lambda line: None, use_model=False, model=model)
    cfg = config_module.load(root / "config.toml")
    places = list(cfg.notes_dir.rglob("*")) + list(cfg.state_dir.rglob("*"))
    checked = 0
    for path in (p for p in places if p.is_file()):
        data = path.read_bytes()
        checked += 1
        for secret in demo.SECRETS:
            assert secret.encode() not in data, f"{secret!r} leaked into {path}"
    assert checked > 15
    with sqlite3.connect(cfg.state_dir / "znote.db") as db:
        dump = "\n".join(db.iterdump())
    assert not any(secret in dump for secret in demo.SECRETS)


def test_only_one_run_at_a_time(cfg: Config) -> None:
    with State(cfg.state_dir):
        with pytest.raises(Busy):
            State(cfg.state_dir)


def test_notes_keep_ordinary_file_permissions(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    mode = os.stat(rows(cfg)[JOURNAL]["note_path"]).st_mode & 0o777
    assert mode & 0o400 and mode == (0o666 & ~_umask())


def _umask() -> int:
    value = os.umask(0)
    os.umask(value)
    return value
