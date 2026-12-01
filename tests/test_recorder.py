"""The recorder: this computer's audio during followed Zoom meetings you attend (series with record = true).

No real audio device, ffmpeg run or desktop notice is used here. PipeWire answers come from
fixed JSON, ffmpeg is a stand-in that writes a file, and notices are collected in a list.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest

from conftest import FakeModel, fake_transcribe
from znote import config as config_module
from znote import demo, pipeline, recorder
from znote.cli import main, render_service
from znote.config import Config, ConfigError
from znote.recorder import Call, Recording, Watcher, Window, decide, due, find_call
from znote.state import State, from_iso

CALL = Call(speaker="alsa_output.headset.monitor", microphone="alsa_input.headset")


class FakeFfmpeg:
    """Stands in for ffmpeg: writes a small Ogg file at once and finishes when asked."""

    started: list[list[str]] = []

    def __init__(self, args: list[str], **_: object) -> None:
        FakeFfmpeg.started.append(args)
        Path(args[-1]).write_bytes(b"OggS" + b"\0" * 4096)
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def communicate(self, data: bytes | None = None, timeout: float | None = None) -> tuple[bytes, bytes]:
        assert data == b"q"  # asked to finish the file, not killed
        self.returncode = 0
        return b"", b""

    def terminate(self) -> None:
        self.returncode = -15

    def wait(self, timeout: float | None = None) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    said: list[tuple[str, str]] = []
    monkeypatch.setattr(recorder, "notify", lambda title, body: said.append((title, body)))
    return said


def _recording_journal_club(cfg: Config) -> Config:
    """Mark Journal Club (Wednesdays at noon) as recorded, and read the calendar once."""
    config_module.set_series_key(cfg.path, "Journal Club", "record", True)
    cfg = config_module.load(cfg.path)
    pipeline.run(cfg, demo.local("2026-12-02 08:00"), use_config_model=False, transcribe=fake_transcribe)
    return cfg


def _rows(cfg: Config) -> list:
    with State(cfg.state_dir, lock=False) as state:
        return state.occurrences()


def _window(minutes_long: int = 60, short: str = "aaaa1111", start: str = "2026-12-02 12:00") -> Window:
    begin = demo.local(start)
    return Window(f"key-{short}", short, "Journal Club", "Journal Club", begin, begin + timedelta(minutes=minutes_long))


# ---- the rules -------------------------------------------------------------------------------


def test_only_series_marked_record_and_accepted_are_due(cfg: Config) -> None:
    pipeline.run(cfg, demo.local("2026-12-02 08:00"), use_config_model=False, transcribe=fake_transcribe)
    assert due(cfg, _rows(cfg), demo.local("2026-12-02 12:05")) == []  # nothing is recorded unless you say so
    cfg = _recording_journal_club(cfg)
    found = due(cfg, _rows(cfg), demo.local("2026-12-02 12:05"))
    assert [(w.series, w.start) for w in found] == [("Journal Club", demo.local("2026-12-02 12:00"))]
    assert due(cfg, _rows(cfg), demo.local("2026-12-02 11:49")) == []  # more than 10 minutes early
    assert due(cfg, _rows(cfg), demo.local("2026-12-02 11:51"))
    assert due(cfg, _rows(cfg), demo.local("2026-12-02 13:29"))  # up to 30 minutes after the end
    assert due(cfg, _rows(cfg), demo.local("2026-12-02 13:31")) == []
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    assert due(config_module.load(cfg.path), _rows(cfg), demo.local("2026-12-02 12:05")) == []  # paused


def test_declined_meetings_are_not_recorded(cfg: Config) -> None:
    cfg = _recording_journal_club(cfg)
    declined = demo.local("2026-12-09 12:05")  # the demo declines the Dec 9 Journal Club in its second calendar
    pipeline.run(cfg, demo.local("2026-12-03 08:00"), use_config_model=False, transcribe=fake_transcribe, fetch=lambda *_: demo.calendar(2)["value"], force_calendar=True)
    rows = [r for r in _rows(cfg) if r["series"] == "Journal Club" and from_iso(r["start_utc"]) == demo.local("2026-12-09 12:00")]
    assert rows and rows[0]["cal_status"] == "declined"
    assert due(cfg, rows, declined) == []


def test_decide_starts_only_in_a_call_and_never_twice_for_a_stopped_meeting(cfg: Config) -> None:
    now, window = demo.local("2026-12-02 12:01"), _window()
    assert decide(cfg, now, [window], None, None, set()) == ("wait", None)  # Zoom has no call open
    assert decide(cfg, now, [], CALL, None, set()) == ("wait", None)  # a call, but no followed meeting
    assert decide(cfg, now, [window], CALL, None, set()) == ("start", window)
    assert decide(cfg, now, [window], CALL, None, {"aaaa1111"}) == ("wait", None)  # you stopped it
    assert decide(cfg, demo.local("2026-12-02 13:05"), [window], CALL, None, set()) == ("wait", None)  # after the end: another call, perhaps


def test_decide_stops_when_the_call_has_been_gone_a_while_and_at_the_limits(cfg: Config) -> None:
    window = _window()
    rec = Recording(window=window, started=demo.local("2026-12-02 12:00"), part=Path("x"))
    at = demo.local
    assert decide(cfg, at("2026-12-02 12:30"), [window], CALL, rec, set())[0] == "keep"
    rec.quiet_since = at("2026-12-02 12:30")
    assert decide(cfg, at("2026-12-02 12:30") + timedelta(seconds=20), [window], None, rec, set())[0] == "keep"  # a short drop
    assert decide(cfg, at("2026-12-02 12:30") + timedelta(seconds=30), [window], None, rec, set())[0] == "stop"
    rec.quiet_since = None
    assert decide(cfg, at("2026-12-02 13:30"), [window], CALL, rec, set())[0] == "stop"  # 30 minutes after the end
    assert decide(cfg, at("2026-12-02 12:30"), [window], CALL, rec, {"aaaa1111"})[0] == "stop"  # `znote record stop`
    long = Recording(window=_window(600), started=at("2026-12-02 12:00"), part=Path("x"))
    assert decide(cfg, at("2026-12-02 16:00"), [long.window], CALL, long, set())[0] == "stop"  # four hours at most


def test_back_to_back_meetings_get_one_file_each(cfg: Config) -> None:
    first, second = _window(60, "aaaa1111", "2026-12-02 12:00"), _window(60, "bbbb2222", "2026-12-02 13:00")
    rec = Recording(window=first, started=demo.local("2026-12-02 12:00"), part=Path("x"))
    assert decide(cfg, demo.local("2026-12-02 12:59"), [first, second], CALL, rec, set())[0] == "keep"
    assert decide(cfg, demo.local("2026-12-02 13:00"), [first, second], CALL, rec, set())[0] == "stop"  # Zoom never closed
    assert decide(cfg, demo.local("2026-12-02 13:00"), [first, second], CALL, None, {"aaaa1111"}) == ("start", second)


# ---- PipeWire --------------------------------------------------------------------------------


def _pactl(answers: dict[str, object]):
    def run(command: list[str]) -> str:
        assert command[:4] == ["pactl", "-f", "json", "list"]
        answer = answers.get(command[4], [])
        return answer if isinstance(answer, str) else json.dumps(answer)

    return run


ZOOM = {"application.name": "ZOOM VoiceEngine", "application.process.binary": "zoom"}
DEVICES = {
    "sinks": [{"index": 49, "name": "alsa_output.headset", "monitor_source": "alsa_output.headset.monitor"}],
    "sources": [{"index": 51, "name": "alsa_input.headset"}, {"index": 52, "name": "alsa_output.headset.monitor"}],
}


def test_find_call_records_the_devices_zoom_uses() -> None:
    answers = {**DEVICES, "sink-inputs": [{"index": 60, "sink": 49, "properties": {"application.process.binary": "firefox"}}, {"index": 57, "sink": 49, "properties": ZOOM}],
               "source-outputs": [{"index": 70, "source": 51, "properties": ZOOM}]}  # fmt: skip
    assert find_call(_pactl(answers)) == Call("alsa_output.headset.monitor", "alsa_input.headset")


def test_find_call_without_zoom_or_with_broken_answers_is_none_and_falls_back_to_the_defaults() -> None:
    assert find_call(_pactl({**DEVICES, "sink-inputs": [{"index": 60, "sink": 49, "properties": {"application.process.binary": "firefox"}}]})) is None
    assert find_call(_pactl({"sink-inputs": "not json", "source-outputs": "{}"})) is None
    shared_sound = {**DEVICES, "source-outputs": [{"index": 71, "source": 52, "properties": ZOOM}]}  # Zoom capturing the speaker to share sound
    assert find_call(_pactl(shared_sound)) == Call(recorder.DEFAULT_SPEAKER, recorder.DEFAULT_MICROPHONE)


def test_the_ffmpeg_command_puts_you_left_and_everyone_else_right(tmp_path: Path) -> None:
    command = recorder.record_command(tmp_path / "x.ogg.part", CALL)
    assert command[command.index("-i") + 1] == CALL.microphone and command[len(command) - command[::-1].index("-i")] == CALL.speaker
    assert "[you][others]amerge=inputs=2[both]" in command[command.index("-filter_complex") + 1]
    assert command[-3:] == ["-f", "ogg", str(tmp_path / "x.ogg.part")]


# ---- start, stop, hand over ------------------------------------------------------------------


def test_a_recording_goes_to_the_meetings_inbox_folder_and_becomes_its_note(cfg: Config, notices: list, model: FakeModel) -> None:
    cfg = _recording_journal_club(cfg)
    seen, at = Watcher(), demo.local
    windows = due(cfg, _rows(cfg), at("2026-12-02 12:01"))
    assert recorder.step(cfg, at("2026-12-02 12:01"), seen, CALL, windows, FakeFfmpeg) == f"started {windows[0].short}"
    assert seen.current is not None and seen.current.part.exists()
    assert "tell the group" in notices[-1][1] and recorder.TELL_THE_GROUP in notices[-1][1]
    assert recorder.step(cfg, at("2026-12-02 13:02"), seen, None, windows, FakeFfmpeg) == "keep"  # the call just ended
    assert recorder.step(cfg, at("2026-12-02 13:03"), seen, None, windows, FakeFfmpeg).startswith("stopped")
    assert seen.current is None and not recorder.leftovers(cfg)
    folder = demo.journal_club_folder(cfg)
    saved = list(folder.glob("znote recording *.ogg"))
    assert [p.name for p in saved] == ["znote recording 12.01.00.ogg"]
    stamp = at("2026-12-02 13:03").timestamp()
    os.utime(saved[0], (stamp, stamp))
    assert recorder.step(cfg, at("2026-12-02 13:04"), seen, CALL, windows, FakeFfmpeg) == "wait"  # the meeting is over: a new call is not recorded under it

    pipeline.run(cfg, at("2026-12-02 13:30"), model=model, use_config_model=False, transcribe=fake_transcribe)
    with State(cfg.state_dir, lock=False) as state:
        row = next(r for r in state.occurrences() if r["series"] == "Journal Club" and r["start_utc"].startswith("2026-12-02"))
    note = Path(row["note_path"]).read_text()
    assert row["state"] == "done" and "**Status:** Notes ready" in note
    assert "znote's recording of this computer's audio while you attended" in row["source"]


def test_a_stop_request_ends_the_recording_and_it_is_not_started_again(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    seen, at = Watcher(), demo.local
    windows = due(cfg, _rows(cfg), at("2026-12-02 12:01"))
    recorder.step(cfg, at("2026-12-02 12:01"), seen, CALL, windows, FakeFfmpeg)
    assert recorder.request_stop(cfg, at("2026-12-02 12:01")) == "Journal Club"
    assert recorder.step(cfg, at("2026-12-02 12:02"), seen, CALL, windows, FakeFfmpeg).startswith("stopped")
    assert recorder.step(cfg, at("2026-12-02 12:03"), seen, CALL, windows, FakeFfmpeg) == "wait"
    assert recorder.request_stop(cfg, at("2026-12-02 12:03")) is None  # nothing is recording now


def test_ffmpeg_that_fails_at_once_is_tried_three_times_then_left_alone(cfg: Config, notices: list) -> None:
    class Broken(FakeFfmpeg):
        def __init__(self, args: list[str], **kw: object) -> None:
            super().__init__(args, **kw)
            Path(args[-1]).write_bytes(b"")
            self.returncode = 1

    cfg = _recording_journal_club(cfg)
    seen, now = Watcher(), demo.local("2026-12-02 12:01")
    windows = due(cfg, _rows(cfg), now)
    for i in range(3):
        assert recorder.step(cfg, now + timedelta(seconds=2 * i), seen, CALL, windows, Broken).startswith("started")
        result = recorder.step(cfg, now + timedelta(seconds=2 * i + 1), seen, CALL, windows, Broken)
    assert result.startswith("gave up") and "could not record" in notices[-1][0]
    assert recorder.step(cfg, now + timedelta(seconds=10), seen, CALL, windows, Broken) == "wait"
    assert not list(demo.journal_club_folder(cfg).glob("*.ogg"))  # empty files are not handed over


def test_a_recording_left_by_a_crash_is_handed_over_when_the_watcher_starts(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), demo.local("2026-12-02 12:01"))
    rec = recorder.begin(cfg, windows[0], CALL, demo.local("2026-12-02 12:01"), FakeFfmpeg)  # then the computer went down
    assert recorder.leftovers(cfg) == [rec.part]
    recorder.watch(cfg.path, clock=lambda: demo.local("2026-12-03 09:00"), run=_pactl({}), rounds=1)
    assert not recorder.leftovers(cfg)
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]


# ---- commands and settings -------------------------------------------------------------------


def test_record_commands_mark_series_and_never_touch_the_system_in_tests(cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli

    class Done:
        returncode, stdout, stderr = 0, "inactive", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: Done)
    monkeypatch.setattr(recorder, "find_call", lambda *a: None)
    args = ["--config", str(cfg.path), "--now", "2026-11-30T08:00", "record"]
    assert main([*args, "add", "journal club"]) == 0
    assert config_module.load(cfg.path).find_series("Journal Club").record is True
    out = capsys.readouterr().out
    assert recorder.TELL_THE_GROUP in out
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "Series recorded: Journal Club" in out and "Zoom call audio on this computer: none right now" in out
    assert main([*args, "stop"]) == 0 and "Nothing is being recorded." in capsys.readouterr().out
    assert main([*args, "remove", "Journal Club"]) == 0
    assert config_module.load(cfg.path).find_series("Journal Club").record is False
    assert main([*args, "add"]) == 2  # no series named


def test_record_settings_are_checked(cfg: Config) -> None:
    text = cfg.path.read_text()
    cfg.path.write_text(text.replace('name = "Journal Club"', 'name = "Journal Club"\nrecord = "yes"'))
    with pytest.raises(ConfigError, match="record must be true or false"):
        config_module.load(cfg.path)
    cfg.path.write_text(text + "\n[recorder]\nmax_hours = 20\n")
    with pytest.raises(ConfigError, match=r"\[recorder\] max_hours must be between 1 and 12"):
        config_module.load(cfg.path)
    cfg.path.write_text(text + "\n[recorder]\nlate_minutes = 15\n")
    assert config_module.load(cfg.path).recorder_late_minutes == 15


def test_the_recorder_service_runs_the_watch_loop() -> None:
    unit = render_service("/usr/bin/znote", Path("/home/u/.config/znote/config.toml"), False, "znote-recorder.service")
    assert 'ExecStart="/usr/bin/znote" --config "/home/u/.config/znote/config.toml" record watch' in unit
    assert "Restart=on-failure" in unit and "@" not in unit.split("[Service]")[1].split("\n")[1]
