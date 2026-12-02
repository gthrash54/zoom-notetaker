"""One test per problem found in the third review. Each failed before its fix."""

from __future__ import annotations

import json
import os

import shlex
from pathlib import Path

import pytest

from conftest import FakeModel, fake_transcribe, note_text, rows, run_at
from znote import config as config_module
from znote import demo, graph, note
from znote.cli import main
from znote.config import Config, ConfigError
from znote.events import parse_event
from znote.state import State
from znote.text import inert, redact
from znote.transcript import Transcript
from znote.whisper import Unavailable, plan_cuts

LAB = ("Rivera Lab Meeting", "11-30 10:00")
ONE = ("Rivera 1:1", "11-30 11:00")
JOURNAL = ("Journal Club", "12-02 12:00")
LAB_FOLDER = "2026-11-30 10.01.12 Dana Rivera's Zoom Meeting"
ONE_FOLDER = "2026-11-30 11.02.40 Dana Rivera's Zoom Meeting"


def _config(root: Path, old: str, new: str) -> Config:
    text = (root / "config.toml").read_text(encoding="utf-8")
    assert old in text
    (root / "config.toml").write_text(text.replace(old, new), encoding="utf-8")
    return config_module.load(root / "config.toml")


def _assign(cfg: Config, when: str, *words: str) -> int:
    return main(["--config", str(cfg.path), "--now", when, "assign", *words])


# ---- commands znote prints for you to copy ---------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="Windows does not allow these characters in file names")
def test_the_assign_command_in_status_cannot_run_anything_from_a_file_name(root: Path, cfg: Config, model: FakeModel) -> None:
    one_meeting = root / "Inbox" / '2026-12-02 $(touch pwned) `id` "; echo x; ".vtt'
    two_meetings = root / "Inbox" / "2026-11-30 it's $HOME.vtt"
    for path in (one_meeting, two_meetings):
        demo.put(path, demo.data_file("journal-club.vtt"), "2026-12-02 13:10")
    run_at(cfg, "2026-12-02 13:30", model)
    status = demo.status_text(cfg, demo.local("2026-12-02 13:30"))
    journal = rows(cfg)[JOURNAL]
    confirm = next(line.split("If that is right: ")[1] for line in status.splitlines() if "If that is right: " in line)
    assert shlex.split(confirm) == ["znote", "assign", str(one_meeting), journal["short"]]  # the shell sees one plain argument
    picks = [shlex.split(line.split("Assign it with: ")[1]) for line in status.splitlines() if "Assign it with: " in line]
    assert len(picks) == 2 and all(pick[:3] == ["znote", "assign", str(two_meetings)] for pick in picks)  # one plain argument each
    assert {pick[3] for pick in picks} <= {row["short"] for row in rows(cfg).values()}  # a real meeting ID, no placeholder


# ---- reading only what was put there ---------------------------------------------------------


def test_a_recording_swapped_for_a_link_after_znote_saw_it_is_not_read(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)

    def not_installed(*args: object) -> None:
        raise Unavailable("speech to text is not installed")

    run_at(cfg, "2026-11-30 11:55", model, transcribe=not_installed)
    assert rows(cfg)[ONE]["state"] == "pending_transcription"  # znote knows the audio file now
    audio = root / "Zoom" / ONE_FOLDER / "audio2222222222.m4a"
    private = root / "somewhere else" / "private.m4a"
    demo.put(private, b"not for znote", "2026-11-01 09:00")
    audio.unlink()
    audio.symlink_to(private)

    read: list[Path] = []

    def spy(files: list[Path], *rest: object) -> object:
        read.extend(files)
        return fake_transcribe(files, *rest)  # type: ignore[arg-type]

    run_at(cfg, "2026-11-30 12:10", model, transcribe=spy)
    assert read == []  # nothing is read through the link
    assert rows(cfg)[ONE]["state"] == "waiting"


def test_a_forwarded_email_is_not_copied_into_the_note_unless_source_text_is_turned_on(root: Path, cfg: Config, model: FakeModel) -> None:
    cfg = _config(root, "transcript_in_note = true", "transcript_in_note = false")
    run_at(cfg, "2026-12-02 13:30", model)
    mail = (
        "From: host@example.edu\nTo: me@example.edu\nSubject: Fwd: Journal Club recap\nContent-Type: text/plain; charset=utf-8\n\n"
        "Recap: we decided to keep the one hour format.\n\n> On Monday Dana wrote:\n> next year's stipend numbers are in the attached sheet, do not circulate\n"
    )
    demo.put(demo.journal_club_folder(cfg) / "recap.eml", mail, "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    text = note_text(rows(cfg)[JOURNAL])
    assert rows(cfg)[JOURNAL]["state"] == "done" and "keep the one hour format" in text  # the summary and its quote
    assert "do not circulate" not in text and "kept outside the vault" in text  # not the whole email

    cfg = _config(root, "transcript_in_note = false", "transcript_in_note = true")  # you asked for the source text
    main(["--config", str(cfg.path), "--now", "2026-12-04T09:05", "run"])
    with State(cfg.state_dir) as state:
        state.update_occurrence(rows(cfg)[JOURNAL]["key"], demo.local("2026-12-04 09:06"), note_stale=1)
    run_at(cfg, "2026-12-04 09:10", model)
    assert "do not circulate" in note_text(rows(cfg)[JOURNAL])


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ('Passcode: "alpha.beta"', "beta"),  # a quoted value is removed whole
        ("Passcode: abc.def, see you there", "def"),  # so is an unquoted one with a dot in it
        ("Passcode: [removed-draft]", "draft"),  # a real value that only looks like znote's own mark
        ("The passcode is 'two words' today", "words"),
    ],
)
def test_no_part_of_a_passcode_is_left_behind(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and "[removed]" in clean and redact(clean) == clean
    assert "[[" not in redact("Passcode: [secret]")  # never a wikilink


def test_a_backslash_in_the_text_cannot_switch_math_back_on() -> None:
    shown = inert(r"it costs \$5 and $x$")
    assert r"\\\$5" in shown and r"\$x\$" in shown  # every dollar sign has an odd number of backslashes before it


# ---- matching --------------------------------------------------------------------------------


def test_a_file_named_with_only_a_date_is_filed_after_you_confirm_it(root: Path, cfg: Config, model: FakeModel) -> None:
    loose = root / "Inbox" / "2026-12-02 notes.vtt"
    demo.put(loose, demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:10")  # some other meeting that day
    run_at(cfg, "2026-12-02 13:30", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "waiting" and "launch the new site" not in note_text(journal)
    status = demo.status_text(cfg, demo.local("2026-12-02 13:30"))
    assert "may belong to Journal Club on Wed Dec 2, 12:00 PM" in status
    confirm = next(line.split("If that is right: ")[1] for line in status.splitlines() if "If that is right: " in line)
    assert main(["--config", str(cfg.path), "--now", "2026-12-02T13:35", *shlex.split(confirm)[1:]]) == 0
    run_at(cfg, "2026-12-02 13:40", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "launch the new site" in note_text(journal)
    assert "assigned to this meeting by you" in journal["source"]
    assert "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-12-02 13:40"))


def test_a_transcript_saved_loose_in_the_zoom_folder_is_offered_not_filed(root: Path, cfg: Config, model: FakeModel) -> None:
    loose = root / "Zoom" / "meeting_saved_transcript.txt"
    demo.put(loose, demo.data_file("journal-club.vtt"), "2026-12-02 13:04")  # saved right after Journal Club ended
    run_at(cfg, "2026-12-02 13:30", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "waiting"  # the save time is a hint. Another call could have ended at 13:04 too.
    status = demo.status_text(cfg, demo.local("2026-12-02 13:30"))
    assert "may belong to Journal Club" in status
    confirm = next(line.split("If that is right: ")[1] for line in status.splitlines() if "If that is right: " in line)
    assert main(["--config", str(cfg.path), "--now", "2026-12-02T13:35", *shlex.split(confirm)[1:]]) == 0
    run_at(cfg, "2026-12-02 13:40", model)
    assert rows(cfg)[JOURNAL]["state"] == "done"


# ---- assigning by hand -----------------------------------------------------------------------


def test_assigning_a_file_before_its_folder_was_scanned_does_not_file_it_twice(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 08:00", model)  # the calendar is known. Nothing is recorded yet.
    demo.add_monday_recordings(root)
    transcript = root / "Zoom" / LAB_FOLDER / "meeting_saved_closed_caption.txt"
    assert _assign(cfg, "2026-11-30T11:40", str(transcript), rows(cfg)[ONE]["short"]) == 0
    run_at(cfg, "2026-11-30 11:55", model)
    lab, one = rows(cfg)[LAB], rows(cfg)[ONE]
    assert "journal club to Wednesdays" in note_text(one)  # where you put it
    assert lab["state"] == "waiting" and "journal club to Wednesdays" not in note_text(lab)  # and nowhere else
    with State(cfg.state_dir, lock=False) as state:
        assert len([m for m in state.all_materials() if LAB_FOLDER in m["path"]]) == 1


def test_a_second_assignment_replaces_the_first_and_add_joins_two_parts(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    short = rows(cfg)[JOURNAL]["short"]
    wrong, right, second_part = (root / "elsewhere" / name for name in ("wrong.vtt", "right.vtt", "second part.vtt"))
    demo.put(wrong, demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:20")
    demo.put(right, demo.data_file("journal-club.vtt"), "2026-12-02 13:20")
    demo.put(second_part, demo.data_file("weekly-sync-sam.vtt"), "2026-12-02 13:20")

    assert _assign(cfg, "2026-12-02T13:35", str(wrong), short) == 0
    run_at(cfg, "2026-12-02 13:40", model)
    assert "launch the new site" in note_text(rows(cfg)[JOURNAL])

    assert _assign(cfg, "2026-12-02T13:45", str(right), short) == 0  # the correction
    run_at(cfg, "2026-12-02 13:50", model)
    text = note_text(rows(cfg)[JOURNAL])
    assert "keep the one hour format" in text and "launch the new site" not in text  # replaced, not joined
    with State(cfg.state_dir, lock=False) as state:
        assert [Path(m["path"]).name for m in state.materials_for(rows(cfg)[JOURNAL]["key"])] == ["right.vtt"]

    assert _assign(cfg, "2026-12-02T13:55", "--add", str(second_part), short) == 0  # a recording that came in two parts
    run_at(cfg, "2026-12-02 14:00", model)
    text = note_text(rows(cfg)[JOURNAL])
    assert "keep the one hour format" in text and "order two more monitors" in text and "2 files, joined in order" in rows(cfg)[JOURNAL]["source"]


def test_an_offer_whose_block_you_deleted_goes_when_the_recording_moves_away() -> None:
    offer = note.wrap("decisions.new", "**Newer generated version. Your edited text above was kept.**\n\n- Decided in the other meeting.")
    text = f"# Note\n\nmy own words\n\n{offer}\n"
    blocks = {"decisions": "- Waiting for host material."}
    kept, _ = note.merge(text, blocks, {}, set())
    assert "Decided in the other meeting." in kept  # nothing moved: the offer stays
    cleared, _ = note.merge(text, blocks, {}, set(), clear=True)
    assert "Decided in the other meeting." not in cleared and "my own words" in cleared


# ---- your text -------------------------------------------------------------------------------


def test_a_demo_folder_you_changed_is_kept_when_the_demo_runs_again(tmp_path: Path) -> None:
    root = tmp_path / "demo"
    demo.build(root)
    demo.seal(root)
    demo.build(root)  # untouched since it finished: rebuilt in place
    assert not list(tmp_path.glob("demo.kept-*"))
    demo.seal(root)
    (root / "Vault" / "my own note.md").write_text("something I wrote", encoding="utf-8")
    said: list[str] = []
    demo.build(root, said.append)
    assert (tmp_path / "demo.kept-1" / "Vault" / "my own note.md").read_text(encoding="utf-8") == "something I wrote"
    assert "kept as" in said[0] and not (root / "Vault" / "my own note.md").exists()
    demo.build(root)  # a demo that never finished: nobody can say what is yours, so it is kept too
    assert (tmp_path / "demo.kept-2").is_dir()


def test_a_save_by_your_editor_while_znote_writes_is_not_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "note.md"
    path.write_text("as znote read it\n", encoding="utf-8")
    real, saved = note.atomic_write, []

    def editor_saves_first(target: Path, text: str, mode: int | None = None) -> None:
        if target == path and not saved:
            saved.append(True)
            with open(path, "r+", encoding="utf-8") as handle:  # in place, the way Obsidian writes
                handle.write("as znote read it\nmy new line\n")
                handle.truncate()
        real(target, text, mode)

    monkeypatch.setattr(note, "atomic_write", editor_saves_first)
    assert note.save(path, "merged by znote\n", "as znote read it\n", tmp_path / "backups", "stamp") is False
    assert path.read_text(encoding="utf-8") == "as znote read it\nmy new line\n"  # your save won. znote merges again.
    assert (tmp_path / "backups" / "stamp-your-save.md").read_text(encoding="utf-8") == "as znote read it\nmy new line\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["backups", "note.md"]  # nothing left lying around
    assert note.save(path, "merged again\n", "as znote read it\nmy new line\n", tmp_path / "backups", "stamp2") is True
    assert path.read_text(encoding="utf-8") == "merged again\n"


def test_a_new_note_never_lands_on_a_file_that_appeared_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "2026-12-02 Journal Club.md"
    real = note.atomic_write

    def someone_creates_it_first(target: Path, text: str, mode: int | None = None) -> None:
        path.write_text("a note of yours with the same name", encoding="utf-8")
        real(target, text, mode)

    monkeypatch.setattr(note, "atomic_write", someone_creates_it_first)
    assert note.save(path, "znote's new note", None, tmp_path / "backups", "stamp") is False
    assert path.read_text(encoding="utf-8") == "a note of yours with the same name"
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


def test_pausing_a_series_keeps_the_comment_on_that_line(root: Path, cfg: Config) -> None:
    cfg = _config(root, 'kind = "journal_club"', 'kind = "journal_club"\nenabled = true # "Keep this during term"')
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    assert 'enabled = false # "Keep this during term"' in cfg.path.read_text(encoding="utf-8")
    config_module.set_series_key(cfg.path, "Journal Club", "subject", "Journal #2")  # a "#" inside the value is not a comment
    config_module.set_series_key(cfg.path, "Journal Club", "subject", "Club")
    assert 'subject = "Club"\n' in cfg.path.read_text(encoding="utf-8")
    assert not config_module.load(cfg.path).find_series("Journal Club").enabled


# ---- settings and files that could stall a pass ----------------------------------------------


@pytest.mark.parametrize(
    "old, new",
    [
        ("chunk_seconds = 20", "chunk_seconds = 0"),
        ("lookahead_days = 15", "lookahead_days = -1"),
        ("quiet_seconds = 0", "quiet_seconds = -5"),
        ("lookback_days = 6", "lookback_days = 100000000000"),
    ],
)
def test_a_number_that_cannot_work_is_refused_when_the_config_is_read(root: Path, cfg: Config, old: str, new: str) -> None:
    with pytest.raises(ConfigError, match="must be between"):
        _config(root, old, new)
    assert plan_cuts(100.0, [], 0) == plan_cuts(100.0, [], 10)  # and the cutting loop always moves forward


def test_other_settings_of_the_wrong_shape_get_a_plain_message(root: Path, cfg: Config) -> None:
    text = (root / "config.toml").read_text(encoding="utf-8")
    with pytest.raises(ConfigError, match=r"\[terms\] 'Kilo sort' must be text"):
        _config(root, '"Kilo sort" = "Kilosort"', '"Kilo sort" = 4')
    (root / "config.toml").write_text(text[: text.index("[[series]]")] + '[series]\nname = "Journal Club"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="double brackets"):
        config_module.load(root / "config.toml")


def test_a_caption_file_with_a_note_and_an_empty_cue_does_not_block_the_audio(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    demo.put(folder / "captions.vtt", "WEBVTT\n\nNOTE exported by the host\n\n00:00:01.000 --> 00:00:04.000\n\n", "2026-12-02 13:02")
    demo.put(folder / "audio5.m4a", b"not real audio", "2026-12-02 13:02")
    run_at(cfg, "2026-12-02 13:30", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "the audio recording" in journal["source"]


def _silence(*args: object) -> Transcript:
    return Transcript(())


def test_a_summary_filed_with_silent_audio_is_used_in_its_place(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    folder = demo.journal_club_folder(cfg)
    demo.put(folder / "audio.m4a", b"silence", "2026-12-02 13:35")
    demo.put(folder / "host summary.txt", "We decided to keep the one hour format.\n", "2026-12-02 13:35")
    run_at(cfg, "2026-12-02 13:40", model, transcribe=_silence)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "The recording that came with it had no words in it" in journal["source"]
    assert "keep the one hour format" in note_text(journal)


def test_silent_audio_is_set_aside_so_other_material_is_used(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "audio5.m4a", b"silence", "2026-12-02 13:02")
    said = run_at(cfg, "2026-12-02 13:35", model, transcribe=_silence).lines
    assert any("had no words in it and was set aside" in line for line in said)
    assert rows(cfg)[JOURNAL]["state"] == "waiting"  # not stuck on "Transcript pending"
    assert "Nothing was said in this audio, so it was set aside" in demo.status_text(cfg, demo.local("2026-12-02 13:35"))
    assert run_at(cfg, "2026-12-02 13:40", model, transcribe=_silence).lines == []  # and not tried again every five minutes

    demo.put(demo.journal_club_folder(cfg) / "host summary.txt", "We decided to keep the one hour format.\n", "2026-12-02 13:42")
    run_at(cfg, "2026-12-02 13:50", model, transcribe=_silence)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "the host's written summary" in journal["source"]


def test_better_but_empty_material_is_skipped_in_the_same_pass(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "audio5.m4a", b"silence", "2026-12-02 13:02")
    demo.put(demo.journal_club_folder(cfg) / "host summary.txt", "We decided to keep the one hour format.\n", "2026-12-02 13:32")
    run_at(cfg, "2026-12-02 13:40", model, transcribe=_silence)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "the host's written summary" in journal["source"]


# ---- calendar and sign-in --------------------------------------------------------------------


def test_only_a_real_true_means_cancelled() -> None:
    raw = dict(demo.calendar(1)["value"][0], isCancelled="false")  # text where a yes or no belongs
    assert parse_event(raw, "salt").cancelled is False


def test_device_sign_in_prints_only_the_address_and_the_code(root: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    def fake_request(url: str, **kwargs: object) -> tuple[int, dict, dict]:
        if url.endswith("/devicecode"):
            return 200, {}, {"device_code": "private-device-code", "user_code": "ABCD-1234", "verification_uri": "https://microsoft.com/devicelogin",
                             "expires_in": 0, "interval": 0, "message": "Use private-device-code \x1b[2J at the page"}
        raise AssertionError("no polling expected: the code is already expired")

    monkeypatch.setattr(graph, "_request", fake_request)
    live = _config(root, 'source = "fixture"', 'source = "graph"')
    live = _config(root, "[zoom]", '[graph]\ntenant = "tenant-a"\nclient_id = "client-1"\n\n[zoom]')
    with pytest.raises(graph.SignInNeeded):
        graph.login_device(live, sleep=lambda seconds: None)
    shown = capsys.readouterr().out
    assert "https://microsoft.com/devicelogin" in shown and "ABCD-1234" in shown
    assert "private-device-code" not in shown and "\x1b" not in shown


# ---- found after the third review ------------------------------------------------------------


def test_an_inbox_file_that_fits_no_meeting_is_named_in_status_not_ignored(root: Path, cfg: Config, model: FakeModel) -> None:
    stray = root / "Inbox" / "notes from the host.vtt"  # no date, no time, not in a meeting's folder
    demo.put(stray, demo.data_file("journal-club.vtt"), "2026-12-02 13:10")
    said = run_at(cfg, "2026-12-02 13:30", model).lines
    assert any("in the inbox fits no followed meeting" in line for line in said)
    status = demo.status_text(cfg, demo.local("2026-12-02 13:30"))
    command = next(line.split("Assign it with: ")[1] for line in status.splitlines() if "Assign it with: " in line)
    assert shlex.split(command) == ["znote", "assign", str(stray), "ID"]
    assert not any("fits no followed meeting" in line for line in run_at(cfg, "2026-12-02 13:35", model).lines)  # said once
    assert _assign(cfg, "2026-12-02T13:36", str(stray), rows(cfg)[JOURNAL]["short"]) == 0
    run_at(cfg, "2026-12-02 13:40", model)
    assert rows(cfg)[JOURNAL]["state"] == "done" and "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-12-02 13:40"))


def test_an_unrelated_recording_in_the_zoom_folder_is_not_reported(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)  # includes a personal recording from two days earlier
    run_at(cfg, "2026-11-30 11:55", model)
    assert "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-11-30 11:55"))


def test_a_folder_or_link_you_added_also_keeps_the_demo_folder(tmp_path: Path) -> None:
    root, outside = tmp_path / "demo", tmp_path / "my files"
    outside.mkdir()
    (outside / "thesis.md").write_text("mine", encoding="utf-8")
    demo.build(root)
    demo.seal(root)
    (root / "Vault" / "linked").symlink_to(outside, target_is_directory=True)
    demo.build(root)
    assert (tmp_path / "demo.kept-1" / "Vault" / "linked").is_symlink() and (outside / "thesis.md").read_text(encoding="utf-8") == "mine"
    demo.seal(root)
    (root / "Vault" / "empty folder of mine").mkdir()
    demo.build(root)
    assert (tmp_path / "demo.kept-2" / "Vault" / "empty folder of mine").is_dir()


def test_a_note_you_keep_elsewhere_through_a_link_stays_linked(tmp_path: Path) -> None:
    real, link = tmp_path / "elsewhere" / "note.md", tmp_path / "vault" / "note.md"
    real.parent.mkdir()
    link.parent.mkdir()
    real.write_text("old\n", encoding="utf-8")
    link.symlink_to(real)
    assert note.save(link, "new\n", "old\n", tmp_path / "backups", "stamp") is True
    assert link.is_symlink() and real.read_text(encoding="utf-8") == "new\n"
    assert sorted(p.name for p in real.parent.iterdir()) == ["note.md"] and sorted(p.name for p in link.parent.iterdir()) == ["note.md"]


# ---- fourth review ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("**Passcode:** Synthetic73", "Synthetic73"),  # the way a Markdown recap writes it
        ("**Passcode**: 424242", "424242"),
        ("Passcode: **ab12cd**", "ab12cd"),
        ("_Passcode:_ hunter2", "hunter2"),
        ("| Passcode | 424242 |", "424242"),  # a table row
        ("**Passcode** 424242", "424242"),
    ],
)
def test_a_passcode_behind_a_markdown_label_is_removed(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and "[removed]" in clean and redact(clean) == clean


def test_a_markdown_recap_with_a_passcode_does_not_carry_it_into_state_or_the_note(root: Path, cfg: Config, model: FakeModel) -> None:
    cfg = _config(root, "transcript_in_note = true", "transcript_in_note = false")
    run_at(cfg, "2026-12-02 13:30", model)
    recap = "# Journal Club recap\n\n**Passcode:** Synthetic73\n\nWe decided to keep the one hour format.\n"
    demo.put(demo.journal_club_folder(cfg) / "summary.md", recap, "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    assert rows(cfg)[JOURNAL]["state"] == "done"
    written = b"".join(p.read_bytes() for p in [*cfg.state_dir.rglob("*"), *cfg.notes_dir.rglob("*")] if p.is_file())
    assert b"Synthetic73" not in written


def test_a_cloud_download_keeps_one_record_when_its_audio_arrives_later(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 08:00", model)
    transcript = root / "Inbox" / "GMT20261130-160100_Recording.transcript.vtt"  # 10:01 Central: the lab meeting's time
    demo.put(transcript, demo.data_file("weekly-sync-alex.vtt"), "2026-11-30 11:35")
    assert _assign(cfg, "2026-11-30T11:40", str(transcript), rows(cfg)[ONE]["short"]) == 0  # but you say it is the 1:1
    run_at(cfg, "2026-11-30 11:55", model)
    assert "launch the new site" in note_text(rows(cfg)[ONE])

    demo.put(root / "Inbox" / "GMT20261130-160100_Recording.m4a", b"its audio", "2026-11-30 11:57")
    run_at(cfg, "2026-11-30 12:05", model)
    lab = rows(cfg)[LAB]
    assert lab["state"] == "waiting" and "launch the new site" not in note_text(lab)  # your word still holds
    with State(cfg.state_dir, lock=False) as state:
        assert len([m for m in state.all_materials() if "GMT20261130-160100" in m["path"]]) == 1


def test_a_moved_recording_is_not_published_before_its_old_note_is_cleaned(root: Path, cfg: Config, model: FakeModel) -> None:
    import os
    import time

    cfg = _config(root, "quiet_seconds = 0", "quiet_seconds = 30")
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    lab_note = Path(rows(cfg)[LAB]["note_path"])
    old = time.time() - 300
    os.utime(Path(rows(cfg)[ONE]["note_path"]), (old, old))
    lab_note.write_text(lab_note.read_text(encoding="utf-8").replace("## Agenda\n1.", "## Agenda\n1. typing right now"), encoding="utf-8")
    assert _assign(cfg, "2026-11-30T12:00", str(root / "Zoom" / LAB_FOLDER), rows(cfg)[ONE]["short"]) == 0
    run_at(cfg, "2026-11-30 12:05", model)
    assert "journal club to Wednesdays" in lab_note.read_text(encoding="utf-8")  # you are typing in it, so it was left alone
    assert "journal club to Wednesdays" not in note_text(rows(cfg)[ONE])  # and so the text is not published a second time yet

    os.utime(lab_note, (old, old))  # you stopped typing
    run_at(cfg, "2026-11-30 12:10", model)
    assert "journal club to Wednesdays" not in lab_note.read_text(encoding="utf-8") and "typing right now" in lab_note.read_text(encoding="utf-8")
    assert "journal club to Wednesdays" in note_text(rows(cfg)[ONE])


def test_add_joins_a_part_from_the_inbox_with_one_from_the_zoom_folder(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    shared = root / "Inbox" / "second half from the host.vtt"
    demo.put(shared, demo.data_file("weekly-sync-sam.vtt"), "2026-11-30 11:50")
    assert _assign(cfg, "2026-11-30T12:00", "--add", str(shared), rows(cfg)[LAB]["short"]) == 0
    run_at(cfg, "2026-11-30 12:05", model)
    lab = rows(cfg)[LAB]
    assert "2 files, joined in order" in lab["source"]
    assert "journal club to Wednesdays" in note_text(lab) and "order two more monitors" in note_text(lab)


def test_silent_audio_you_assigned_is_used_for_that_meeting_once_it_is_replaced(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    part = root / "elsewhere" / "part.m4a"
    demo.put(part, b"silence", "2026-12-02 13:31")
    assert _assign(cfg, "2026-12-02T13:35", str(part), rows(cfg)[JOURNAL]["short"]) == 0
    run_at(cfg, "2026-12-02 13:40", model, transcribe=_silence)
    assert rows(cfg)[JOURNAL]["state"] == "waiting"
    assert "Nothing was said in this audio" in demo.status_text(cfg, demo.local("2026-12-02 13:40"))

    demo.put(part, b"the real recording this time", "2026-12-02 13:50")
    said = run_at(cfg, "2026-12-02 13:55", model).lines
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "assigned to this meeting by you" in journal["source"]
    assert any("has changed and is read again" in line for line in said)


def test_a_known_file_that_is_being_rewritten_is_not_read_yet(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)

    def not_installed(*args: object) -> None:
        raise Unavailable("speech to text is not installed")

    run_at(cfg, "2026-11-30 11:55", model, transcribe=not_installed)
    audio = root / "Zoom" / ONE_FOLDER / "audio2222222222.m4a"
    demo.put(audio, b"a new copy, half written", "2026-11-30 12:09")
    read: list[Path] = []

    def spy(files: list[Path], *rest: object) -> object:
        read.extend(files)
        return fake_transcribe(files, *rest)  # type: ignore[arg-type]

    run_at(cfg, "2026-11-30 12:10", model, transcribe=spy)
    assert read == [] and rows(cfg)[ONE]["state"] == "pending_transcription"  # it changed a minute ago
    run_at(cfg, "2026-11-30 12:15", model, transcribe=spy)
    assert read == [audio] and rows(cfg)[ONE]["state"] == "done"


def test_a_file_that_waited_for_you_and_is_gone_leaves_status(root: Path, cfg: Config, model: FakeModel) -> None:
    loose = root / "Inbox" / "2026-12-02 notes.vtt"
    demo.put(loose, demo.data_file("journal-club.vtt"), "2026-12-02 13:10")
    run_at(cfg, "2026-12-02 13:30", model)
    assert "NEEDS YOU" in demo.status_text(cfg, demo.local("2026-12-02 13:30"))
    loose.unlink()
    run_at(cfg, "2026-12-02 13:35", model)
    assert "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-12-02 13:35"))


def test_old_recordings_are_not_measured_on_every_pass(root: Path, cfg: Config, model: FakeModel, monkeypatch: pytest.MonkeyPatch) -> None:
    from znote import materials

    measured: list[str] = []

    def count(path: Path) -> float:
        measured.append(str(path))
        return 25 * 60.0

    monkeypatch.setattr(materials, "media_seconds", count)
    demo.add_monday_recordings(root)  # includes a personal recording from two days before any followed meeting
    run_at(cfg, "2026-11-30 11:55", model)
    run_at(cfg, "2026-11-30 12:00", model)
    assert not any("2026-11-28" in path for path in measured)


def test_less_usual_but_valid_config_lines_can_still_be_edited(root: Path, cfg: Config) -> None:
    text = (root / "config.toml").read_text(encoding="utf-8")
    spaced = text.replace('[[series]]\nname = "Journal Club"', '[[ series ]]\nname = "Journal Club"\n"enabled" = true')
    assert spaced != text
    (root / "config.toml").write_text(spaced, encoding="utf-8")
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    assert not config_module.load(cfg.path).find_series("Journal Club").enabled
    assert (root / "config.toml").read_text(encoding="utf-8").count("enabled") == 1  # changed in place, not added a second time

    assert _config(root, "lookahead_days = 15", "lookahead_days = 0").lookahead_days == 0
    assert ("um", "") in _config(root, '"Kilo sort" = "Kilosort"', '"Kilo sort" = "Kilosort"\n"um" = ""').terms  # removes a filler word
    with pytest.raises(ConfigError, match=r"\[whisper\] command must be a list"):
        _config(root, 'backend = "voxtype"', 'backend = "none"\ncommand = 17')


def test_a_link_that_points_nowhere_does_not_block_a_new_note(tmp_path: Path) -> None:
    (tmp_path / "2026-12-02 Journal Club.md").symlink_to(tmp_path / "gone.md")
    assert note.free_path(tmp_path, "2026-12-02 Journal Club", "6c16370f", "1200").name == "2026-12-02 Journal Club (1200).md"


@pytest.mark.skipif(os.name == "nt", reason="Windows does not allow line breaks in file names, and the check runs bash")
def test_a_file_name_with_a_line_break_gets_a_command_that_names_that_file() -> None:
    import shutil
    import subprocess

    from znote.text import shell_word

    name = "notes\nfrom $(the) 'host'.vtt"
    word = shell_word(name)
    assert "\n" not in word and "$'" in word  # one line, nothing for a terminal or a shell to act on
    if shutil.which("bash"):
        assert subprocess.run(["bash", "-c", f"printf %s {word}"], capture_output=True, check=True).stdout.decode() == name


def test_a_file_of_yours_named_like_an_internal_one_also_keeps_the_demo_folder(tmp_path: Path) -> None:
    root = tmp_path / "demo"
    demo.build(root)
    demo.seal(root)
    (root / "Vault" / "now.txt").write_text("mine", encoding="utf-8")
    demo.build(root)
    assert (tmp_path / "demo.kept-1" / "Vault" / "now.txt").read_text(encoding="utf-8") == "mine"


# ---- adversarial re-test after the third review ----------------------------------------------


def test_a_finished_note_keeps_its_recording_when_the_file_no_longer_fits(root: Path, cfg: Config, model: FakeModel) -> None:
    import os

    from znote.state import iso

    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    before = note_text(rows(cfg)[LAB])
    assert "journal club to Wednesdays" in before
    with State(cfg.state_dir) as state:  # the organizer moves the past meeting on the calendar, and the file is touched
        state.update_occurrence(rows(cfg)[LAB]["key"], demo.local("2026-11-30 12:00"), start_utc=iso(demo.local("2026-11-30 15:00")), end_utc=iso(demo.local("2026-11-30 16:00")))
    stamp = demo.local("2026-11-30 12:01").timestamp()
    os.utime(root / "Zoom" / LAB_FOLDER / "meeting_saved_closed_caption.txt", (stamp, stamp))
    with State(cfg.state_dir) as state:
        state.put("calendar_synced_utc", iso(demo.local("2026-11-30 12:09")))  # no calendar read in the next pass
    run_at(cfg, "2026-11-30 12:10", model)
    lab = rows(cfg)[("Rivera Lab Meeting", "11-30 15:00")]  # still moved: the calendar was not read again
    assert lab["state"] == "done" and note_text(lab) == before  # not wiped, not rebuilt


def test_assigning_one_file_out_of_a_folder_never_uses_another_file_from_it(root: Path, cfg: Config, model: FakeModel, capsys: pytest.CaptureFixture) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    folder = demo.journal_club_folder(cfg)
    demo.put(folder / "a journal club.vtt", demo.data_file("journal-club.vtt"), "2026-12-02 13:32")
    demo.put(folder / "b one on one.vtt", demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:32")
    run_at(cfg, "2026-12-02 13:40", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "1 more transcript file(s) in the same place were not used" in journal["source"]
    before = note_text(journal)

    assert _assign(cfg, "2026-12-02T13:45", str(folder / "b one on one.vtt"), rows(cfg)[ONE]["short"]) == 2
    said = capsys.readouterr().err
    assert "from that folder it uses a journal club.vtt" in said and "Move b one on one.vtt" in said
    run_at(cfg, "2026-12-02 13:50", model)
    assert note_text(rows(cfg)[JOURNAL]) == before  # nothing was taken away from Journal Club


def test_nothing_is_final_before_the_meeting_was_scheduled_to_end(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    whole = demo.data_file("journal-club.vtt").decode("utf-8")
    half = whole[: whole.index("\n\n", len(whole) // 2)] + "\n"
    demo.put(folder / "meeting_saved_closed_caption.vtt", half, "2026-12-02 12:20")  # saved 20 minutes in
    run_at(cfg, "2026-12-02 12:25", model)
    assert rows(cfg)[JOURNAL]["state"] == "scheduled" and not rows(cfg)[JOURNAL]["note_path"]
    demo.put(folder / "meeting_saved_closed_caption.vtt", whole, "2026-12-02 12:58")  # saved again at the end
    run_at(cfg, "2026-12-02 13:05", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "keep the one hour format" in note_text(journal)


def test_a_transcript_saved_again_after_the_note_was_made_is_read_again(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    whole = demo.data_file("journal-club.vtt").decode("utf-8")
    half = whole[: whole.index("\n\n", len(whole) // 2)] + "\n"
    last_words = whole.strip().rsplit("\n", 1)[-1].split(": ", 1)[-1]
    demo.put(folder / "meeting_saved_closed_caption.vtt", half, "2026-12-02 12:55")
    run_at(cfg, "2026-12-02 13:05", model)  # the meeting ran over. This is all there was at its scheduled end.
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and last_words not in note_text(journal)
    path = Path(journal["note_path"])
    path.write_text(path.read_text(encoding="utf-8").replace("## Agenda\n1.", "## Agenda\n1. my own line"), encoding="utf-8")

    demo.put(folder / "meeting_saved_closed_caption.vtt", whole, "2026-12-02 13:20")  # saved again when it really ended
    run_at(cfg, "2026-12-02 13:25", model)
    text = note_text(rows(cfg)[JOURNAL])
    assert last_words in text and "1. my own line" in text  # the rest of the meeting is there, and so is your edit

    stamp = demo.local("2026-12-02 14:00").timestamp()
    import os

    os.utime(folder / "meeting_saved_closed_caption.vtt", (stamp, stamp))  # only touched: nothing is built again
    calls = model.calls
    run_at(cfg, "2026-12-02 14:05", model)
    assert model.calls == calls


def test_a_recording_that_started_late_is_offered_for_the_waiting_meeting(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 11:55", model)
    assert rows(cfg)[ONE]["state"] == "waiting"  # the 1:1 was 11:00 to 11:30
    late = root / "Zoom" / "2026-11-30 11.31.10 Dana Rivera's Zoom Meeting"  # lab meeting ran over, so the 1:1 began at 11:31
    demo.put(late / "audio9.m4a", demo.data_file("one-on-one-audio.m4a"), "2026-11-30 11:58")
    run_at(cfg, "2026-11-30 12:05", model)
    assert rows(cfg)[ONE]["state"] == "waiting"  # outside the rule, so not filed
    status = demo.status_text(cfg, demo.local("2026-11-30 12:05"))
    assert "may belong to Rivera 1:1" in status
    confirm = next(line.split("If that is right: ")[1] for line in status.splitlines() if "If that is right: " in line)
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:06", *shlex.split(confirm)[1:]]) == 0
    run_at(cfg, "2026-11-30 12:10", model)
    assert rows(cfg)[ONE]["state"] == "done" and "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-11-30 12:10"))


@pytest.mark.parametrize(
    "ordinary",
    [
        "The password for the REDCap server is on the lab wiki.",
        "Password protection is required for PHI.",
        "Our password manager was down yesterday.",
        "We ran 30000*384 samples and 65536*2 bins.",
        "The docs are at https://napari.org/howtos/zoom.html and https://github.com/zoom/meetingsdk",
        "می‌خواهم and a family \U0001f468‍\U0001f469‍\U0001f467",  # joiners that Persian and emoji need
    ],
)
def test_ordinary_sentences_are_left_as_they_were_said(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


@pytest.mark.parametrize("dirty, secret", [("The passcode is 424 242 today", "242"), ("the passcode is four two four, two four two", "two four"), ("the passcode is tiger", "tiger")])
def test_a_passcode_said_in_groups_or_in_words_is_removed_whole(dirty: str, secret: str) -> None:
    assert secret not in redact(dirty) and "[removed]" in redact(dirty)


def test_an_edit_that_would_change_something_else_in_the_config_is_refused(root: Path, cfg: Config) -> None:
    text = (root / "config.toml").read_text(encoding="utf-8")
    odd = text.replace('subject = "Journal Club"', 'subject = """Journal Club\nenabled = true\n"""')
    assert odd != text
    (root / "config.toml").write_text(odd, encoding="utf-8")
    with pytest.raises(ConfigError, match="could not make this change safely"):
        config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    assert (root / "config.toml").read_text(encoding="utf-8") == odd  # nothing was saved


@pytest.mark.skipif(os.name == "nt", reason="a read-only folder works differently on Windows")
def test_a_notes_folder_that_cannot_be_written_alerts_once(root: Path, cfg: Config, model: FakeModel) -> None:
    import os

    if os.geteuid() == 0:
        pytest.skip("root can write anywhere")
    demo.add_monday_recordings(root)
    cfg.notes_dir.chmod(0o555)
    try:
        first = run_at(cfg, "2026-11-30 11:55", model)
        again = [run_at(cfg, f"2026-11-30 12:{minute:02d}", model).failures for minute in (0, 5, 10)]
    finally:
        cfg.notes_dir.chmod(0o755)
    assert first.failures >= 1 and again == [0, 0, 0]  # not an alert every five minutes
    assert run_at(cfg, "2026-11-30 12:15", model).failures == 0 and "journal club to Wednesdays" in note_text(rows(cfg)[LAB])


@pytest.mark.skipif(os.name == "nt", reason="Windows does not allow control characters in folder names")
def test_control_characters_in_a_folder_name_do_not_reach_the_terminal_or_the_log(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 \x1b[2J\x1b]0;pwned\x07 room" / "audio5.m4a", b"silence", "2026-12-02 13:02")
    said = run_at(cfg, "2026-12-02 13:40", model, transcribe=_silence).lines
    assert any("had no words in it" in line for line in said) and not any("\x1b" in line or "\x07" in line for line in said)
    assert "\x1b" not in (cfg.state_dir / "log").read_text(encoding="utf-8")


def test_three_more_things_that_are_not_your_task() -> None:
    from znote.summarize import addressed_to_me, supports_me
    from znote.transcript import Line

    def one(speaker: str, said: str) -> Transcript:
        return Transcript((Line(0.0, "Jamie", "Morning."), Line(5.0, speaker, said), Line(9.0, "Jamie", "Okay.")))

    me = ("Jamie",)
    assert not supports_me(1, "redo the figure", one("Dana Rivera", "Jamie, you don't need to redo the figure."), me)
    assert not supports_me(1, "book the room", one("Dana Rivera", "Jamie, no need to book the room, Priya already did."), me)
    assert not supports_me(1, "get the access card", one("Dana Rivera", "Did you get Jamie the access card yet?"), me)
    assert not addressed_to_me(1, "send the spike sorting config to the group", one("Dana Rivera", "Marcus, can you send your spike sorting config to the group?"), me)
    assert supports_me(1, "send the slides", one("Dana Rivera", "Jamie, can you send the slides?"), me)  # still yours
    assert addressed_to_me(1, "rerun it with the new threshold", one("Dana Rivera", "You should rerun it with the new threshold."), me)


# ---- found by the author between reviews -----------------------------------------------------


@pytest.mark.parametrize(
    "ordinary",
    [
        "We stimulated at 130 160 185 hertz in three blocks.",  # three numbers, not a nine-digit meeting ID
        "Participant 1002 had 250 300 350 microamp steps",
        "The password policy changed in 2024.",
        "IRB protocol 300012345 was approved",
    ],
)
def test_numbers_from_a_research_meeting_are_not_taken_for_meeting_ids(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("Meeting ID 912 345 678 for the standup", "345"),
        ("zoom room 123 456 789 is open", "456"),
        ("Join with 912 3456 7890", "3456"),
        ("The passcode is the same as last week: 424242", "424242"),
    ],
)
def test_ids_and_a_passcode_given_later_in_the_sentence_are_still_removed(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and redact(clean) == clean


def test_only_the_part_that_was_waved_off_stops_being_your_task() -> None:
    from znote.summarize import supports_me
    from znote.transcript import Line

    said = "Jamie, you don't need to redo the figure, but please send the legend."
    transcript = Transcript((Line(0.0, "Jamie", "Hi."), Line(1.0, "Dana Rivera", said), Line(2.0, "Jamie", "Okay.")))
    assert supports_me(1, "send the legend", transcript, ("Jamie",)) and not supports_me(1, "redo the figure", transcript, ("Jamie",))


# ---- fifth review and second adversarial re-test ---------------------------------------------

ALEX = ("Weekly Sync (Alex)", "12-03 09:00")
SAM = ("Weekly Sync (Sam)", "12-03 15:00")


def _all_written(cfg: Config) -> bytes:
    return b"".join(p.read_bytes() for p in [*cfg.state_dir.rglob("*"), *cfg.notes_dir.rglob("*")] if p.is_file())


def test_a_plain_passcode_line_in_a_text_transcript_is_not_read_as_a_speaker(root: Path, cfg: Config, model: FakeModel) -> None:
    cfg = _config(root, "transcript_in_note = true", "transcript_in_note = false")
    run_at(cfg, "2026-12-02 13:30", model)
    shared = "Meeting ID: 912 3456 7890\nPasscode: BlueFox93\nDana: We agreed to keep this format.\nJamie: Thanks.\n"
    demo.put(demo.journal_club_folder(cfg) / "transcript from the host.txt", shared, "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    assert rows(cfg)[JOURNAL]["state"] == "done"
    written = _all_written(cfg)
    assert b"BlueFox93" not in written and b"3456" not in written


def test_a_cloud_download_is_one_record_whichever_of_its_files_you_name(root: Path, cfg: Config, model: FakeModel, capsys: pytest.CaptureFixture) -> None:
    demo.add_thursday_transcripts(root)
    audio = root / "Inbox" / "GMT20261203-150130_Recording.m4a"
    demo.put(audio, b"its audio", "2026-12-03 15:40")
    run_at(cfg, "2026-12-03 16:00", model)
    assert "launch the new site" in note_text(rows(cfg)[ALEX])  # matched by its time stamp

    transcript = root / "Inbox" / "GMT20261203-150130_Recording.transcript.vtt"  # the file you can read, not the one znote lists first
    assert _assign(cfg, "2026-12-03T16:05", str(transcript), rows(cfg)[SAM]["short"]) == 0
    assert "Taken away from Weekly Sync (Alex)" in capsys.readouterr().out
    run_at(cfg, "2026-12-03 16:10", model)
    assert "launch the new site" in note_text(rows(cfg)[SAM]) and "launch the new site" not in note_text(rows(cfg)[ALEX])

    audio.unlink()  # you delete the audio you do not need
    run_at(cfg, "2026-12-03 16:20", model)
    assert "launch the new site" in note_text(rows(cfg)[SAM]) and "launch the new site" not in note_text(rows(cfg)[ALEX])
    with State(cfg.state_dir, lock=False) as state:
        assert [m["status"] for m in state.all_materials() if "GMT20261203-150130" in m["path"]] == ["assigned"]


def test_a_second_recording_is_offered_and_never_added_to_a_finished_note_by_itself(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "audio1.m4a", b"the meeting", "2026-12-02 12:40")
    run_at(cfg, "2026-12-02 13:05", model)  # it ended early, and its note is finished
    journal = rows(cfg)[JOURNAL]
    before = note_text(journal)
    assert journal["state"] == "done"

    other = root / "Zoom" / "2026-12-02 12.42.00 Quick call with a colleague"  # another call in the unused time
    demo.put(other / "audio2.m4a", b"another call", "2026-12-02 13:10")
    said = run_at(cfg, "2026-12-02 13:15", model).lines
    assert note_text(rows(cfg)[JOURNAL]) == before and rows(cfg)[JOURNAL]["source"] == journal["source"]  # nothing was appended
    assert any("may be another part of Journal Club" in line for line in said)
    status = demo.status_text(cfg, demo.local("2026-12-02 13:15"))
    command = next(line.split("If it is: ")[1] for line in status.splitlines() if "If it is: " in line)
    assert shlex.split(command) == ["znote", "assign", "--add", str(other), journal["short"]]

    assert main(["--config", str(cfg.path), "--now", "2026-12-02T13:20", *shlex.split(command)[1:]]) == 0  # it really was a second part
    run_at(cfg, "2026-12-02 13:25", model)
    assert "2 files, joined in order" in rows(cfg)[JOURNAL]["source"] and "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-12-02 13:25"))


def test_a_recording_restarted_after_the_scheduled_end_is_offered_as_another_part(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.put(root / "Zoom" / "2026-12-02 12.01.10 Elena's Zoom Meeting" / "audio1.m4a", b"first part", "2026-12-02 12:58")
    demo.put(root / "Zoom" / "2026-12-02 13.06.00 Elena's Zoom Meeting" / "audio2.m4a", b"second part", "2026-12-02 13:40")
    run_at(cfg, "2026-12-02 13:45", model)
    assert rows(cfg)[JOURNAL]["state"] == "done" and "2 files" not in rows(cfg)[JOURNAL]["source"]
    assert "may be another part of Journal Club" in demo.status_text(cfg, demo.local("2026-12-02 13:45"))


def test_a_file_you_assign_is_processed_at_once_and_a_skipped_meeting_says_why(root: Path, cfg: Config, model: FakeModel, capsys: pytest.CaptureFixture) -> None:
    run_at(cfg, "2026-11-30 08:00", model)
    early = root / "elsewhere" / "we met on monday instead.vtt"
    demo.put(early, demo.data_file("journal-club.vtt"), "2026-11-30 09:00")
    assert _assign(cfg, "2026-11-30T09:30", str(early), rows(cfg)[JOURNAL]["short"]) == 0  # Wednesday's meeting, held today
    run_at(cfg, "2026-11-30 09:35", model)
    assert rows(cfg)[JOURNAL]["state"] == "done"  # not held back until Wednesday

    demo.set_calendar(root, 2)  # the organizer's changes: you declined the Journal Club of December 9
    run_at(cfg, "2026-12-05 09:00", model, force_calendar=True)
    declined = rows(cfg)[("Journal Club", "12-09 12:00")]
    capsys.readouterr()
    assert _assign(cfg, "2026-12-05T09:05", str(early), declined["short"]) == 2
    assert "is not followed (you declined)" in capsys.readouterr().err


@pytest.mark.parametrize(
    "speaker, said, task",
    [
        ("Dana Rivera", "Jamie, you don't need to redo the figure, but please update the caption by Friday.", "update the caption"),
        ("Dana Rivera", "Jamie, no need to rush, but send me the draft when it is ready.", "send the draft"),
        ("Dana Rivera", "Jamie, never mind the old figure, please make a new one with error bars.", "make a new figure with error bars"),
        ("Dana Rivera", "Jamie will send the consent forms, there is no need to wait for Priya.", "send the consent forms"),
        ("Dana Rivera", "Jamie, you do not have to finish the whole analysis, just send me the first two figures.", "send the first two figures"),
        ("Jamie", "I don't have to be there, but I will send the slides beforehand.", "send the slides"),
        ("Dana Rivera", "Jamie, send the slides and don't bother with the appendix.", "send the slides"),
        ("Dana Rivera", "Let's get Jamie on the schedule to present next week.", "present next week"),
        ("Dana Rivera", "We will have Jamie in charge of the animal protocol renewal.", "take charge of the animal protocol renewal"),
    ],
)
def test_a_real_task_of_yours_survives_a_sentence_that_also_waves_something_off(speaker: str, said: str, task: str) -> None:
    from znote.summarize import supports_me
    from znote.transcript import Line

    transcript = Transcript((Line(0.0, "Jamie", "Morning."), Line(5.0, speaker, said), Line(9.0, "Priya Shah", "Okay.")))
    assert supports_me(1, task, transcript, ("Jamie",))


@pytest.mark.parametrize(
    "said, task, expected",
    [
        ("Unfortunately, you will need to redo the IRB training by Friday.", "redo the IRB training", True),  # an opening word, not a person
        ("Hopefully, you can rerun the model with the ozone term this week.", "rerun the model with the ozone term", True),
        ("Monday, can you present the pilot data?", "present the pilot data", True),
        ("Okay, Marcus, can you send the slides?", "send the slides", False),  # said to Marcus
        ("Priya, your training expired, you should redo it.", "redo the training", False),
    ],
)
def test_a_request_without_your_name_is_yours_only_if_nobody_else_is_called(said: str, task: str, expected: bool) -> None:
    from znote.summarize import addressed_to_me
    from znote.transcript import Line

    transcript = Transcript((Line(0.0, "Jamie", "Morning."), Line(5.0, "Dana Rivera", said), Line(9.0, "Jamie", "Okay.")))
    assert addressed_to_me(1, task, transcript, ("Jamie",)) is expected


def test_a_transcript_saved_again_under_a_new_name_is_the_one_that_counts(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    whole = demo.data_file("journal-club.vtt").decode("utf-8")
    half = whole[: whole.index("\n\n", len(whole) // 2)] + "\n"
    last_words = whole.strip().rsplit("\n", 1)[-1].split(": ", 1)[-1]
    demo.put(folder / "captions 1.txt", half, "2026-12-02 12:55")
    run_at(cfg, "2026-12-02 13:05", model)
    assert rows(cfg)[JOURNAL]["state"] == "done" and last_words not in note_text(rows(cfg)[JOURNAL])
    demo.put(folder / "captions 2.txt", whole, "2026-12-02 13:20")  # saved again when the meeting really ended
    run_at(cfg, "2026-12-02 13:25", model)
    journal = rows(cfg)[JOURNAL]
    assert last_words in note_text(journal) and "1 more transcript file(s) in the same place were not used" in journal["source"]


def test_a_known_recording_that_zoom_is_converting_again_is_left_alone(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)

    def not_installed(*args: object) -> None:
        raise Unavailable("speech to text is not installed")

    run_at(cfg, "2026-11-30 11:55", model, transcribe=not_installed)
    marker = root / "Zoom" / ONE_FOLDER / "double_click_to_convert_01.zoom"
    demo.put(marker, b"zoom is converting", "2026-11-30 11:40")
    read: list[Path] = []

    def spy(files: list[Path], *rest: object) -> object:
        read.extend(files)
        return fake_transcribe(files, *rest)  # type: ignore[arg-type]

    run_at(cfg, "2026-11-30 12:10", model, transcribe=spy)
    assert read == [] and rows(cfg)[ONE]["state"] == "pending_transcription"
    marker.unlink()
    run_at(cfg, "2026-11-30 12:15", model, transcribe=spy)
    assert rows(cfg)[ONE]["state"] == "done"


def test_a_weak_hint_is_not_shown_for_meetings_that_have_their_notes(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    demo.put(root / "Zoom" / "meeting_saved_transcript.txt", "Dana: hello there everyone\n", "2026-11-30 11:35")  # some other call
    run_at(cfg, "2026-11-30 12:05", model)
    assert "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-11-30 12:05"))


def test_an_inbox_folder_problem_is_gone_once_the_meeting_has_its_note(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 12:30", model)
    blocked = demo.journal_club_folder(cfg)
    blocked.parent.mkdir(parents=True, exist_ok=True)
    blocked.write_text("a file where the folder should go", encoding="utf-8")
    run_at(cfg, "2026-12-02 13:30", model)
    assert "Could not make the inbox folder" in demo.status_text(cfg, demo.local("2026-12-02 13:30"))
    blocked.unlink()
    transcript = root / "elsewhere" / "journal club.vtt"
    demo.put(transcript, demo.data_file("journal-club.vtt"), "2026-12-02 13:31")
    assert _assign(cfg, "2026-12-02T13:35", str(transcript), rows(cfg)[JOURNAL]["short"]) == 0
    run_at(cfg, "2026-12-02 13:40", model)
    status = demo.status_text(cfg, demo.local("2026-12-02 13:40"))
    assert rows(cfg)[JOURNAL]["state"] == "done" and "Could not make the inbox folder" not in status


@pytest.mark.parametrize(
    "ordinary",
    [
        "The cluster password is rotated every 90 days",
        "The password is case sensitive",
        "The password is updated by the core every semester",
        "The passcode requirement is annoying for guests",
        "Password: none needed, the folder is open",
        "Password policy: at least twelve characters",
        "Budget line 10000# was cut",
        "The comparison is at https://notzoom.comparison.org/a",
    ],
)
def test_more_ordinary_sentences_are_left_as_they_were_said(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


@pytest.mark.parametrize("dirty, leftover", [("The passcode is 4 2 4 2 4 2", "2 4"), ("Meeting ID: 281 234 567 890 12", "12"), ("the passcode is tiger and the room is 5", "tiger")])
def test_spaced_digits_and_long_ids_are_removed_whole(dirty: str, leftover: str) -> None:
    clean = redact(dirty)
    assert leftover not in clean.replace("the room is 5", "") and redact(clean) == clean


# ---- sixth review ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("Passcode: Secret", "Secret"),  # after a label, a word that also reads like a remark is still the value
        ("The passcode is the same as last week: bluebird", "bluebird"),
        ("join at teams.microsoft.com/l/meetup-join/19%3ameeting_abc", "meetup-join"),  # no https in front
        ("meet.google.com/abc-defg-hij works too", "abc-defg"),
    ],
)
def test_word_passcodes_after_a_label_and_bare_join_addresses_are_removed(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and redact(clean) == clean


@pytest.mark.parametrize(
    "ordinary",
    [
        "The comparison is at https://example.org/lib/zoom.us",  # a path that ends in the words, not a Zoom meeting
        "The password is on the wiki: check the onboarding page.",
        "The password policy is described here: section 4 of the handbook.",
    ],
)
def test_sentences_that_only_look_like_they_hold_a_credential_are_kept(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


def test_a_cloud_download_kept_in_the_zoom_folder_is_one_record_too(root: Path, cfg: Config, model: FakeModel) -> None:
    transcript = root / "Zoom" / "GMT20261203-150130_Recording.transcript.vtt"
    audio = root / "Zoom" / "GMT20261203-150130_Recording.m4a"
    demo.put(transcript, demo.data_file("weekly-sync-alex.vtt"), "2026-12-03 15:40")
    demo.put(audio, b"its audio", "2026-12-03 15:40")
    run_at(cfg, "2026-12-03 16:00", model)
    assert "launch the new site" in note_text(rows(cfg)[ALEX])
    assert _assign(cfg, "2026-12-03T16:05", str(audio), rows(cfg)[SAM]["short"]) == 0  # naming the audio file this time
    run_at(cfg, "2026-12-03 16:10", model)
    assert "launch the new site" in note_text(rows(cfg)[SAM]) and "launch the new site" not in note_text(rows(cfg)[ALEX])
    with State(cfg.state_dir, lock=False) as state:
        assert [(Path(m["path"]).name, m["status"]) for m in state.all_materials()] == [("GMT20261203-150130", "assigned")]


def test_a_second_call_with_captions_does_not_take_over_a_finished_audio_note(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "audio1.m4a", b"the meeting", "2026-12-02 12:40")
    run_at(cfg, "2026-12-02 13:05", model)
    journal = rows(cfg)[JOURNAL]
    before = note_text(journal)
    assert journal["state"] == "done" and "the audio recording" in journal["source"]

    other = root / "Zoom" / "2026-12-02 12.42.00 Quick call with a colleague"  # another call in the unused time, this one with captions
    demo.put(other / "meeting_saved_closed_caption.txt", demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:10")
    run_at(cfg, "2026-12-02 13:15", model)
    assert note_text(rows(cfg)[JOURNAL]) == before  # a transcript is the better input, but this is another recording
    status = demo.status_text(cfg, demo.local("2026-12-02 13:15"))
    assert "may be another part of Journal Club" in status
    assert "That note was made from an audio recording. To make it from this transcript instead: znote assign" in status and "--add" not in status


def test_a_stuck_conversion_next_to_unused_audio_does_not_hold_up_a_transcript_you_assign(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    assert "the audio recording" in rows(cfg)[ONE]["source"]
    demo.put(root / "Zoom" / ONE_FOLDER / "double_click_to_convert_01.zoom", b"zoom never finished this", "2026-11-30 11:56")
    better = root / "elsewhere" / "one on one.vtt"
    demo.put(better, demo.data_file("weekly-sync-alex.vtt"), "2026-11-30 11:57")
    assert _assign(cfg, "2026-11-30T12:00", str(better), rows(cfg)[ONE]["short"]) == 0
    run_at(cfg, "2026-11-30 12:05", model)
    one = rows(cfg)[ONE]
    assert one["state"] == "done" and "the transcript file" in one["source"] and "launch the new site" in note_text(one)


def test_status_only_offers_files_that_are_still_there(root: Path, cfg: Config, model: FakeModel) -> None:
    loose = root / "Inbox" / "2026-12-02 notes.vtt"
    demo.put(loose, demo.data_file("journal-club.vtt"), "2026-12-02 13:10")
    transcript = root / "Inbox" / "GMT20261202-203000_Recording.transcript.vtt"  # 14:30 Central: fits no followed meeting
    audio = root / "Inbox" / "GMT20261202-203000_Recording.m4a"
    demo.put(transcript, demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 15:10")
    demo.put(audio, b"its audio", "2026-12-02 15:10")
    run_at(cfg, "2026-12-02 15:30", model)
    status = demo.status_text(cfg, demo.local("2026-12-02 15:30"))
    assert str(loose) in status and shlex.quote(str(transcript)) in status

    loose.unlink()
    transcript.unlink()  # no pass has run since
    status = demo.status_text(cfg, demo.local("2026-12-02 15:31"))
    assert str(loose) not in status and str(transcript) not in status  # gone, so not offered
    run_at(cfg, "2026-12-02 15:35", model)
    status = demo.status_text(cfg, demo.local("2026-12-02 15:35"))
    assert "This audio in the inbox fits no followed meeting" in status and shlex.quote(str(audio)) in status  # what is left of the download, as what it is


def test_a_request_that_ends_with_someone_elses_name_is_not_yours() -> None:
    from znote.summarize import addressed_to_me
    from znote.transcript import Line

    def said(text: str) -> Transcript:
        return Transcript((Line(0.0, "Jamie", "Morning."), Line(5.0, "Dana Rivera", text), Line(9.0, "Jamie", "Okay.")))

    assert not addressed_to_me(1, "send the slides", said("Could you send the slides, Marcus?"), ("Jamie",))
    assert addressed_to_me(1, "send the slides", said("Could you send the slides, please?"), ("Jamie",))


def test_a_known_recording_waits_while_zoom_still_writes_its_own_files(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)

    def not_installed(*args: object) -> None:
        raise Unavailable("speech to text is not installed")

    run_at(cfg, "2026-11-30 11:55", model, transcribe=not_installed)
    demo.put(root / "Zoom" / ONE_FOLDER / "recording.conf", '{"items":[],"magic_number":2}', "2026-11-30 12:09")  # Zoom touched the folder a minute ago
    run_at(cfg, "2026-11-30 12:10", model)
    assert rows(cfg)[ONE]["state"] == "pending_transcription"
    run_at(cfg, "2026-11-30 12:15", model)
    assert rows(cfg)[ONE]["state"] == "done"


# ---- seventh review --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("the passcode is the same as last week: bluebird, if you need it", "bluebird"),  # more words follow the value
        ('The passcode is the same as last week: "bluebird"', "bluebird"),
        ("The passcode is unchanged: 424242, if you need it.", "424242"),  # the word after "is" must not hide the value
        ("Passcode: Optional", "Optional"),
        ("link https://example.com/r?u=https%3A%2F%2Fschool.zoom.us%2Flaunch%2Fjoin%3Fpwd%3DAbC123x", "AbC123x"),
    ],
)
def test_a_passcode_after_a_later_colon_is_removed_whatever_follows_it(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and redact(clean) == clean


def test_a_finished_note_is_not_replaced_by_another_recording_from_any_folder(root: Path, cfg: Config, model: FakeModel) -> None:
    import shutil

    first = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    demo.put(first / "audio1.m4a", b"the meeting", "2026-12-02 12:40")
    run_at(cfg, "2026-12-02 13:05", model)
    journal = rows(cfg)[JOURNAL]
    before = note_text(journal)
    assert journal["state"] == "done" and "the audio recording" in journal["source"]

    shutil.move(str(first), str(root / "archive of old recordings"))  # you tidy the finished recording away
    other = root / "Zoom" / "2026-12-02 12.42.00 Quick call with a colleague"  # another call, with captions, in the time left
    demo.put(other / "meeting_saved_closed_caption.txt", demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:10")
    shared = root / "Inbox" / "GMT20261202-184500_Recording.transcript.vtt"  # 12:45 Central: a third call's transcript, from the inbox
    demo.put(shared, demo.data_file("weekly-sync-sam.vtt"), "2026-12-02 13:10")
    run_at(cfg, "2026-12-02 13:15", model)
    assert note_text(rows(cfg)[JOURNAL]) == before  # better inputs, but other recordings: the note is left as it is
    status = demo.status_text(cfg, demo.local("2026-12-02 13:15"))
    assert status.count("may be another part of Journal Club") == 2
    command = next(line.split("instead: ")[1] for line in status.splitlines() if "instead: " in line and "GMT20261202" in line)
    assert shlex.split(command) == ["znote", "assign", str(shared), journal["short"]]

    assert main(["--config", str(cfg.path), "--now", "2026-12-02T13:20", *shlex.split(command)[1:]]) == 0  # it really was this meeting's transcript
    run_at(cfg, "2026-12-02 13:25", model)
    assert "order two more monitors" in note_text(rows(cfg)[JOURNAL])


def test_a_file_in_the_meetings_own_inbox_folder_still_replaces_a_weaker_note(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "audio1.m4a", b"the meeting", "2026-12-02 12:40")
    run_at(cfg, "2026-12-02 13:05", model)
    assert "the audio recording" in rows(cfg)[JOURNAL]["source"]
    demo.put(demo.journal_club_folder(cfg) / "from the host.vtt", demo.data_file("journal-club.vtt"), "2026-12-04 08:50")  # put there on purpose
    run_at(cfg, "2026-12-04 09:00", model)
    journal = rows(cfg)[JOURNAL]
    assert "the transcript file" in journal["source"] and "Welcome to journal club" in note_text(journal)


def test_an_offered_folder_that_was_emptied_leaves_status(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 11:55", model)
    late = root / "Zoom" / "2026-11-30 11.31.10 Dana Rivera's Zoom Meeting"
    demo.put(late / "audio9.m4a", b"a call", "2026-11-30 11:58")
    run_at(cfg, "2026-11-30 12:05", model)
    assert "may belong to Rivera 1:1" in demo.status_text(cfg, demo.local("2026-11-30 12:05"))
    (late / "audio9.m4a").unlink()  # the folder itself stays
    assert "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-11-30 12:06"))
    run_at(cfg, "2026-11-30 12:10", model)
    with State(cfg.state_dir, lock=False) as state:
        assert state.all_materials() == []


# ---- eighth review ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("The passcode is unchanged: bluebird (all lowercase).", "bluebird"),  # a bracket follows the value
        ("The passcode is unchanged: bluebird — all lowercase", "bluebird"),  # a dash follows it
        ("The passcode for the 10 a.m. session: bluebird", "bluebird"),  # "a.m." is not the end of the sentence
        ("Passcode: 4242 3131.", "3131"),  # digits in two groups
        ("see pwd%3DAbC123%2Bz here", "2Bz"),
        ("The passcode is tiger and the room is 5", "tiger"),
        ("Passcode — 424242", "424242"),
    ],
)
def test_the_passcode_procedure_finds_the_value_in_each_of_these(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and "[removed]" in clean and redact(clean) == clean


@pytest.mark.parametrize(
    "ordinary",
    [
        "The password is hard to remember",
        "The password is used for the portal",
        "The password changed. Agenda: budget review",  # the colon belongs to the next sentence
        "ask me for the passcode.",
        "The comparison is at https://zoom.usability.gov/guide",  # not a Zoom address
        "passcode is one of the things",
    ],
)
def test_the_passcode_procedure_leaves_these_alone(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


def test_a_recording_matched_earlier_but_not_used_does_not_take_over_when_its_captions_arrive(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "audio1.m4a", b"the meeting", "2026-12-02 12:40")
    other_audio = root / "Inbox" / "GMT20261202-184500_Recording.m4a"  # 12:45 Central: a separate call, downloaded from the cloud
    demo.put(other_audio, b"another call", "2026-12-02 13:01")
    run_at(cfg, "2026-12-02 13:05", model)
    journal = rows(cfg)[JOURNAL]
    before = note_text(journal)
    assert journal["state"] == "done" and "1 file" not in journal["source"] and "2 files" not in journal["source"]

    demo.put(root / "Inbox" / "GMT20261202-184500_Recording.transcript.vtt", demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:10")  # its captions, later
    run_at(cfg, "2026-12-02 13:15", model)
    assert note_text(rows(cfg)[JOURNAL]) == before  # the finished note is not handed to the other call
    status = demo.status_text(cfg, demo.local("2026-12-02 13:15"))
    assert "may be another part of Journal Club" in status and "To make it from this transcript instead: znote assign" in status


def test_add_joins_the_named_part_and_nothing_else(root: Path, cfg: Config, model: FakeModel, capsys: pytest.CaptureFixture) -> None:
    import shutil

    run_at(cfg, "2026-12-02 12:30", model)
    demo.put(demo.journal_club_folder(cfg) / "from the host.vtt", demo.data_file("journal-club.vtt"), "2026-12-02 13:02")
    stray = root / "Zoom" / "2026-12-02 12.42.00 Quick call with a colleague" / "meeting_saved_closed_caption.txt"  # an unrelated call that also fits the time
    demo.put(stray, demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:02")
    run_at(cfg, "2026-12-02 13:05", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "launch the new site" not in note_text(journal)
    with State(cfg.state_dir, lock=False) as state:  # the call was matched by its time, and the host's transcript was the one used
        assert sorted(m["status"] for m in state.all_materials()) == ["matched", "matched"]

    second = root / "elsewhere" / "journal club, second half.vtt"
    demo.put(second, demo.data_file("weekly-sync-sam.vtt"), "2026-12-02 13:06")
    assert _assign(cfg, "2026-12-02T13:10", "--add", str(second), journal["short"]) == 0
    run_at(cfg, "2026-12-02 13:15", model)
    journal = rows(cfg)[JOURNAL]
    text = note_text(journal)
    assert "2 files, joined in order" in journal["source"] and "order two more monitors" in text  # the host's transcript and the part you named
    assert "launch the new site" not in text  # not the unrelated call

    shutil.move(str(second), str(root / "archive of old files.vtt"))  # one of the two parts is tidied away
    third = root / "elsewhere" / "a third part.vtt"
    demo.put(third, demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:20")
    capsys.readouterr()
    assert _assign(cfg, "2026-12-02T13:25", "--add", str(third), journal["short"]) == 2  # joining would silently lose that part
    assert "the parts cannot be joined" in capsys.readouterr().err
    run_at(cfg, "2026-12-02 13:30", model)
    assert note_text(rows(cfg)[JOURNAL]) == text  # nothing changed


# ---- ninth review ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("Passcode for the 10:30 a.m. session: BlueFox42", "BlueFox42"),  # the colon in the time is not the label's
        ("Password for the 10:30 meeting: bluebird", "bluebird"),
        ("The passcode is BlueFox42, valid until 4:30 p.m.", "BlueFox42"),
        ("| **Passcode:** | BlueFox42 |", "BlueFox42"),  # the value is in the next table cell
        ("| Passcode for 10:30 a.m. | BlueFox42 |", "BlueFox42"),
        ("Password: \u201cBlue Fox 42\u201d (include the spaces).", "Fox 42"),  # curly quotes
        ("Password: O'Brien42", "Brien42"),
        ("Passcode-RedPine42", "RedPine42"),
        ("Passcode:\nBlueFox42", "BlueFox42"),  # the label alone on its line
        ("Passcode:424242", "424242"),
        ("pwd=AbC+12~z", "12~z"),
        ("https://example.com/r?u=https%3A%2F%2Fzoom.com.cn%2Fj%2F91234567890", "91234567890"),
    ],
)
def test_passcodes_next_to_clock_times_tables_and_quotes_are_removed(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and redact(clean) == clean


@pytest.mark.parametrize(
    "ordinary",
    [
        "The password expires at 4:30 p.m.",
        "Password policy: minimum 12 characters.",  # about the policy, not a passcode
        "Password reset: contact the help desk.",
        "Password managers are recommended.",
        "The password is case-sensitive.",
        "Password manager: Bitwarden",
        "This file is password-protected.",
        "Your password must have 12 characters.",
        "docs at https://example.org/help/zoom.us/meeting",
    ],
)
def test_remarks_about_passwords_and_times_are_left_alone(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


def test_asking_for_a_new_summary_does_not_let_an_offered_recording_take_over(root: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    from znote import pipeline

    fake = FakeModel()
    monkeypatch.setattr(pipeline, "make_model", lambda cfg: fake)
    monkeypatch.setattr(pipeline.whisper, "transcribe", fake_transcribe)
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "audio1.m4a", b"the meeting", "2026-12-02 12:40")
    run_at(cfg, "2026-12-02 13:05", fake)
    journal = rows(cfg)[JOURNAL]
    demo.put(root / "Inbox" / "GMT20261202-184500_Recording.transcript.vtt", demo.data_file("weekly-sync-alex.vtt"), "2026-12-02 13:10")  # another call
    run_at(cfg, "2026-12-02 13:15", fake)
    assert "may be another part of Journal Club" in demo.status_text(cfg, demo.local("2026-12-02 13:15"))  # offered, and you do nothing

    assert main(["--config", str(cfg.path), "--now", "2026-12-02T14:00", "summarize", journal["short"]]) == 0  # say, after adding a term
    after = rows(cfg)[JOURNAL]
    assert after["state"] == "done" and "the audio recording" in after["source"] and "launch the new site" not in note_text(after)
    assert "may be another part of Journal Club" in demo.status_text(cfg, demo.local("2026-12-02 14:00"))  # still only offered


# ---- tenth review ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("Passcode (case sensitive): BlueFox42", "BlueFox42"),  # a remark in the label
        ("The passcode has changed: BlueFox42", "BlueFox42"),
        ("The passcode has changed: bluebird", "bluebird"),
        ("Passcode for the 10:30 a.m. Journal Club: BlueFox42", "BlueFox42"),  # "a.m." before a capital is not a sentence end
        ("Passcode-BlueFox", "BlueFox"),
        ("Password: ‘O’Brien42’", "Brien42"),  # an apostrophe inside curly single quotes
        ("https://example.com/r?u=https%3A%2F%2Fzoom.us%3A443%2Fj%2F91234567890", "91234567890"),
    ],
)
def test_qualified_passcode_labels_are_removed(dirty: str, secret: str) -> None:
    clean = redact(dirty)
    assert secret not in clean and redact(clean) == clean


@pytest.mark.parametrize("ordinary", ["The portal is password-free now.", "Use a password manager, e.g. Bitwarden. It is free.", "Password etiquette: never share one."])
def test_other_names_with_password_in_them_are_left_alone(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


def test_a_passcode_on_the_line_after_its_label_in_a_saved_email_is_removed(root: Path, cfg: Config, model: FakeModel) -> None:
    cfg = _config(root, "transcript_in_note = true", "transcript_in_note = false")
    run_at(cfg, "2026-12-02 13:30", model)
    mail = "From: host@example.edu\nSubject: Journal Club recap\nContent-Type: text/plain; charset=utf-8\n\nPasscode:\nBlueFox42\n\nWe decided to keep the one hour format.\n"
    demo.put(demo.journal_club_folder(cfg) / "recap.eml", mail, "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    assert rows(cfg)[JOURNAL]["state"] == "done" and b"BlueFox42" not in _all_written(cfg)


def test_a_new_summary_is_made_from_the_saved_transcript_whatever_happened_to_the_files(root: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    from znote import pipeline

    fake = FakeModel()
    monkeypatch.setattr(pipeline, "make_model", lambda cfg: fake)
    demo.add_monday_recordings(root)
    stray = root / "Inbox" / "GMT20261130-161500_Recording.m4a"  # 10:15 Central: another call that fits lab meeting's time, never used
    demo.put(stray, b"another call", "2026-11-30 11:20")
    run_at(cfg, "2026-11-30 11:55", fake)
    lab = rows(cfg)[LAB]
    assert lab["state"] == "done" and "the transcript file" in lab["source"]

    shutil.move(str(root / "Zoom" / LAB_FOLDER), str(root / "archive of old recordings"))  # the processed recording is tidied away
    run_at(cfg, "2026-11-30 12:05", fake)
    calls = fake.calls
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:30", "summarize", lab["short"]]) == 0
    after = rows(cfg)[LAB]
    assert fake.calls > calls and after["state"] == "done"  # a new summary was made
    assert after["source"] == lab["source"] and "journal club to Wednesdays" in note_text(after)  # from the same saved transcript


def test_a_restart_after_the_end_is_still_offered_when_the_first_part_was_archived(root: Path, cfg: Config, model: FakeModel) -> None:
    import shutil

    first = root / "Zoom" / "2026-12-02 12.01.10 Elena's Zoom Meeting"
    demo.put(first / "audio1.m4a", b"first part", "2026-12-02 12:58")
    run_at(cfg, "2026-12-02 13:05", model)
    assert rows(cfg)[JOURNAL]["state"] == "done"
    shutil.move(str(first), str(root / "archive"))
    demo.put(root / "Zoom" / "2026-12-02 13.06.00 Elena's Zoom Meeting" / "audio2.m4a", b"second part", "2026-12-02 13:40")
    run_at(cfg, "2026-12-02 13:45", model)
    assert "may be another part of Journal Club" in demo.status_text(cfg, demo.local("2026-12-02 13:45"))


# ---- eleventh review -------------------------------------------------------------------------


def test_a_summary_that_fails_is_tried_again_from_the_same_saved_transcript(root: Path, cfg: Config, model: FakeModel) -> None:
    import shutil

    demo.add_monday_recordings(root)
    stray = root / "Inbox" / "GMT20261130-161500_Recording.m4a"  # another call that fits lab meeting's time, matched and never used
    demo.put(stray, b"another call", "2026-11-30 11:20")
    run_at(cfg, "2026-11-30 11:55", model)
    lab = rows(cfg)[LAB]
    shutil.move(str(root / "Zoom" / LAB_FOLDER), str(root / "archive of old recordings"))

    for old in (cfg.state_dir / "work" / lab["short"]).glob("summary-*.json"):  # what `znote summarize ID` does
        old.unlink()
    with State(cfg.state_dir) as state:
        state.update_occurrence(lab["key"], demo.local("2026-11-30 12:00"), state="pending_summary", detail="a new summary was requested", note_stale=1)

    class Broken(FakeModel):  # the model answers the readiness check and then fails
        def ask(self, system: str, user: str) -> dict:
            raise RuntimeError("HTTP 500 from the model")

    assert run_at(cfg, "2026-11-30 12:10", Broken()).failures == 1
    failed = rows(cfg)[LAB]
    assert failed["state"] == "failed" and failed["used_set"] == lab["used_set"]

    run_at(cfg, "2026-11-30 12:15", model)  # five minutes later: not retried yet, and no other recording is picked up
    assert rows(cfg)[LAB]["state"] == "failed" and rows(cfg)[LAB]["used_set"] == lab["used_set"]
    run_at(cfg, "2026-11-30 13:15", model)  # an hour later: the summary is made, from the same transcript
    after = rows(cfg)[LAB]
    assert after["state"] == "done" and after["source"] == lab["source"] and "journal club to Wednesdays" in note_text(after)


# ---- twelfth review --------------------------------------------------------------------------


def test_doctor_says_when_the_inbox_is_a_file(root: Path, cfg: Config, capsys: pytest.CaptureFixture) -> None:
    import shutil

    if cfg.inbox.is_dir():
        shutil.rmtree(cfg.inbox)
    cfg.inbox.write_text("not a folder", encoding="utf-8")
    main(["--config", str(cfg.path), "doctor"])
    line = next(row for row in capsys.readouterr().out.splitlines() if "Inbox" in row)
    assert "FIX" in line and "is a file, not a folder" in line


def test_a_demo_in_another_folder_prints_commands_for_that_folder(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    target = tmp_path / "my demo"
    assert main(["demo", "--no-model", "--dir", str(target)]) == 0
    hint = next(row for row in capsys.readouterr().out.splitlines() if row.startswith("Look around with:"))
    command = hint.split(": ", 1)[1].split("   |   ")[0]
    assert shlex.split(command)[:3] == ["znote", "--config", str((target / "config.toml").absolute())]


def test_a_new_summary_can_be_asked_for_while_a_failed_one_waits(root: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    from znote import pipeline

    demo.add_monday_recordings(root)

    class Broken(FakeModel):
        def ask(self, system: str, user: str) -> dict:
            raise RuntimeError("HTTP 500 from the model")

    run_at(cfg, "2026-11-30 11:55", Broken())
    lab = rows(cfg)[LAB]
    assert lab["state"] == "failed"
    fake = FakeModel()
    monkeypatch.setattr(pipeline, "make_model", lambda cfg: fake)
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:00", "summarize", lab["short"]]) == 0
    assert rows(cfg)[LAB]["state"] == "done" and "journal club to Wednesdays" in note_text(rows(cfg)[LAB])


# ---- thirteenth review -----------------------------------------------------------------------


def test_commands_on_a_demo_in_another_folder_use_the_demo_clock(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    target = tmp_path / "my demo"
    assert main(["demo", "--no-model", "--dir", str(target)]) == 0
    capsys.readouterr()
    assert main(["--config", str(target / "config.toml"), "upcoming", "--all"]) == 0
    assert capsys.readouterr().out.startswith("Upcoming meetings, Sat Dec 5")  # where the demo's story ended, not today


# ---- Codex round 36 --------------------------------------------------------------------------


def test_assigning_one_file_never_brings_in_the_others_of_its_folder(root: Path, cfg: Config, model: FakeModel, capsys: pytest.CaptureFixture) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    folder = demo.journal_club_folder(cfg)
    demo.put(folder / "a journal club.vtt", demo.data_file("journal-club.vtt"), "2026-12-02 13:32")
    demo.put(folder / "host summary.eml", "From: host@example.edu\nSubject: Summary\nContent-Type: text/plain\n\nWe discussed the paper.\n", "2026-12-02 13:32")
    assert _assign(cfg, "2026-12-02T13:45", str(folder / "a journal club.vtt"), rows(cfg)[JOURNAL]["short"]) == 2
    said = capsys.readouterr().err
    assert "together with host summary.eml" in said and "give the folder" in said and "move it into a folder of its own" in said
    assert _assign(cfg, "2026-12-02T13:46", str(folder), rows(cfg)[JOURNAL]["short"]) == 0  # the whole folder, said so


def test_a_meeting_removed_late_gets_no_note_from_a_saved_transcript_also_with_lookback_days_0(root: Path, cfg: Config, model: FakeModel) -> None:
    import re

    cfg.path.write_text(re.sub(r"(?m)^lookback_days = \d+", "lookback_days = 0", cfg.path.read_text()))
    cfg = config_module.load(cfg.path)
    assert cfg.lookback_days == 0
    run_at(cfg, "2026-12-02 11:00", model)  # the calendar read before the meeting
    fixture = Path(cfg.path).parent / "calendar.json"
    raw = json.loads(fixture.read_text())
    raw["value"] = [e for e in raw["value"] if not (e.get("subject", "").startswith("Journal Club") and e["start"]["dateTime"].startswith("2026-12-02"))]
    fixture.write_text(json.dumps(raw))  # deleted by the organizer at the end
    demo.put(demo.journal_club_folder(cfg) / "meeting_saved_closed_caption.vtt", demo.data_file("journal-club.vtt"), "2026-12-02 13:02")
    run_at(cfg, "2026-12-02 13:20", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["cal_status"] == "removed" and journal["state"] != "done" and not journal["note_path"]
