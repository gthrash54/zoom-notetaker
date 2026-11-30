"""One test per problem found in the third review. Each failed before its fix."""

from __future__ import annotations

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
    pick = next(line.split("Assign it with: ")[1] for line in status.splitlines() if "Assign it with: " in line)
    assert shlex.split(pick) == ["znote", "assign", str(two_meetings), "ID"]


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
    assert "probably belongs to Journal Club on Wed Dec 2, 12:00 PM" in status
    confirm = next(line.split("If that is right: ")[1] for line in status.splitlines() if "If that is right: " in line)
    assert main(["--config", str(cfg.path), "--now", "2026-12-02T13:35", *shlex.split(confirm)[1:]]) == 0
    run_at(cfg, "2026-12-02 13:40", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "launch the new site" in note_text(journal)
    assert "assigned to this meeting by you" in journal["source"]
    assert "NEEDS YOU" not in demo.status_text(cfg, demo.local("2026-12-02 13:40"))


def test_a_transcript_saved_loose_in_the_zoom_folder_needs_times_or_your_word(root: Path, cfg: Config, model: FakeModel) -> None:
    no_times = root / "Zoom" / "meeting_transcript.txt"
    demo.put(no_times, "Elena Petrov: We decided to keep the one hour format.\n", "2026-12-02 13:04")
    run_at(cfg, "2026-12-02 13:30", model)
    assert rows(cfg)[JOURNAL]["state"] == "waiting"  # saved right after Journal Club, but nothing in it says when it started
    assert "probably belongs to Journal Club" in demo.status_text(cfg, demo.local("2026-12-02 13:30"))
    no_times.unlink()

    with_times = root / "Zoom" / "meeting_saved_transcript.txt"
    demo.put(with_times, demo.data_file("journal-club.vtt"), "2026-12-02 12:20")  # 90 seconds long, saved during the meeting
    run_at(cfg, "2026-12-02 13:40", model)
    assert rows(cfg)[JOURNAL]["state"] == "done"  # its length puts its start at 12:18, inside Journal Club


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
        ("lookahead_days = 15", "lookahead_days = 0"),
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
