"""Without a calendar ([calendar] source = "none"): every Zoom recording or transcript becomes a note.

No Microsoft setup and no IT approval: each recording folder or transcript file that znote finds
is a meeting of its own, titled from Zoom's folder or file name.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import FakeModel, fake_transcribe
from znote import config as config_module
from znote import demo, pipeline
from znote.cli import main
from znote.config import Config, ConfigError
from znote.state import State

AT = demo.local


def _no_calendar(cfg: Config) -> Config:
    cfg.path.write_text(cfg.path.read_text(encoding="utf-8").replace('source = "fixture"', 'source = "none"'), encoding="utf-8")
    return config_module.load(cfg.path)


def _occurrences(cfg: Config) -> list:
    with State(cfg.state_dir, lock=False) as state:
        return state.occurrences()


def _never(*_: object) -> list:
    raise AssertionError("no calendar is read")


def test_every_recording_and_transcript_becomes_a_note_of_its_own(root: Path, cfg: Config, model: FakeModel) -> None:
    cfg = _no_calendar(cfg)
    demo.add_monday_recordings(root)
    demo.add_thursday_transcripts(root)
    demo.put(root / "Zoom" / "2026-12-02 12.01.00 Journal Club" / "journal-club.vtt", demo.data_file("journal-club.vtt"), "2026-12-02 13:02")
    pipeline.run(cfg, AT("2026-12-04 09:00"), fetch=_never, model=model, use_config_model=False, transcribe=fake_transcribe)
    rows = _occurrences(cfg)
    titles = sorted(r["subject"] for r in rows)
    assert titles == ["Dana Rivera's Zoom Meeting", "Dana Rivera's Zoom Meeting", "Journal Club", "Personal Meeting Room", "Zoom meeting", "Zoom meeting"]
    assert {r["state"] for r in rows} == {"done"}  # the folder with only a chat file is not a meeting
    club = next(r for r in rows if r["subject"] == "Journal Club")
    assert club["series"] == "Journal Club"  # the series of that name gives it its kind
    assert "## Critique of the paper" in Path(club["note_path"]).read_text(encoding="utf-8")
    other = next(r for r in rows if r["subject"] == "Personal Meeting Room")
    assert other["series"] == pipeline.CALLS and "## Suggestions to try" in Path(other["note_path"]).read_text(encoding="utf-8")

    pipeline.run(cfg, AT("2026-12-04 09:10"), fetch=_never, model=model, use_config_model=False, transcribe=fake_transcribe)
    assert len(_occurrences(cfg)) == len(rows)  # nothing is added twice


def test_the_commands_say_there_is_no_calendar(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    cfg = _no_calendar(cfg)
    assert main(["--config", str(cfg.path), "upcoming"]) == 0
    assert "No calendar" in capsys.readouterr().out
    assert main(["--config", str(cfg.path), "series", "add", "abcd1234"]) == 2
    main(["--config", str(cfg.path), "doctor"])
    assert "none: every Zoom recording or transcript becomes a note" in capsys.readouterr().out
    assert main(["--config", str(cfg.path), "auth", "status"]) == 0


def test_a_series_needs_no_organizer_without_a_calendar(cfg: Config) -> None:
    text = cfg.path.read_text(encoding="utf-8") + '\n[[series]]\nname = "Data club"\nkind = "journal_club"\n'
    cfg.path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="needs a 'organizer'"):
        config_module.load(cfg.path)  # with a calendar it does
    loaded = _no_calendar(cfg)
    assert any(s.name == "Data club" and s.kind == "journal_club" for s in loaded.series)


def test_titles_come_from_zoom_names() -> None:
    assert pipeline._topic(Path("2026-12-02 12.01.00 Journal Club")) == "Journal Club"
    assert pipeline._topic(Path("GMT20261203-150130_Recording.transcript.vtt")) == "Zoom meeting"
    assert pipeline._topic(Path("2026-12-02 12.01.00 Lab sync (Passcode: 424242)")) == "Lab sync (Passcode: [removed])"
