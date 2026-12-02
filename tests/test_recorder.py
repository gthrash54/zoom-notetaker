"""The recorder: this computer's audio during followed Zoom meetings you attend (series with record = true).

No real audio device, ffmpeg run or desktop notice is used here. PipeWire answers come from
fixed JSON, ffmpeg is a stand-in that writes a file, the calendar is the demo's fixture file,
and notices are collected in a list.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from conftest import FakeModel, fake_transcribe
from znote import config as config_module
from znote import demo, graph, pipeline, recorder
from znote.cli import main, render_service
from znote.config import Config, ConfigError
from znote.recorder import Call, Recording, Watcher, Window, decide, due, find_call
from znote.state import State, from_iso, iso

CALL = Call(speaker="alsa_output.headset.monitor", microphone="alsa_input.headset")
AT = demo.local


class FakeFfmpeg:
    """Stands in for ffmpeg: writes a small Ogg file at once and finishes when asked."""

    def __init__(self, args: list[str], **_: object) -> None:
        self.args = args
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
    pipeline.run(cfg, AT("2026-12-02 08:00"), use_config_model=False, transcribe=fake_transcribe)
    return cfg


def _rows(cfg: Config) -> list:
    with State(cfg.state_dir, lock=False) as state:
        return state.occurrences()


def _window(minutes_long: int = 60, short: str = "aaaa1111", start: str = "2026-12-02 12:00") -> Window:
    begin = AT(start)
    return Window(f"key-{short}", short, "Journal Club", "Journal Club", begin, begin + timedelta(minutes=minutes_long))


def _step(cfg: Config, when: str, seen: Watcher, call: Call | None, windows: list[Window], **kw: object) -> str:
    """One check with the stand-in ffmpeg and the demo calendar, read just now."""
    return recorder.step(cfg, AT(when), seen, call, windows, AT(when), popen=FakeFfmpeg, **kw)  # type: ignore[arg-type]


def _call_over(cfg: Config, seen: Watcher, when: str, windows: list[Window]) -> str:
    """Zoom's call audio gone for good: a check without it now, and another 40 seconds later. What waited is filed then."""
    _step(cfg, when, seen, None, windows)
    later = AT(when) + timedelta(seconds=40)
    return recorder.step(cfg, later, seen, None, windows, later, popen=FakeFfmpeg)


class Watched(FakeFfmpeg):
    """The stand-in ffmpeg, remembering the arguments of every start."""

    started: list[list[str]] = []

    def __init__(self, args: list[str], **kw: object) -> None:
        Watched.started.append(args)
        super().__init__(args, **kw)


def _ticking(start: str, seconds: float = 20):
    """A clock for the watch loop that moves on `seconds` every time it is read."""
    moment = [AT(start)]

    def clock():
        moment[0] += timedelta(seconds=seconds)
        return moment[0]

    return clock


def _age(path: Path, when: str) -> None:
    stamp = AT(when).timestamp()
    os.utime(path, (stamp, stamp))


# ---- the rules -------------------------------------------------------------------------------


def test_only_series_marked_record_and_accepted_are_due(cfg: Config) -> None:
    pipeline.run(cfg, AT("2026-12-02 08:00"), use_config_model=False, transcribe=fake_transcribe)
    assert due(cfg, _rows(cfg), AT("2026-12-02 12:05")) == []  # nothing is recorded unless you say so
    cfg = _recording_journal_club(cfg)
    found = due(cfg, _rows(cfg), AT("2026-12-02 12:05"))
    assert [(w.series, w.start) for w in found] == [("Journal Club", AT("2026-12-02 12:00"))]
    assert due(cfg, _rows(cfg), AT("2026-12-02 11:49")) == []  # more than 10 minutes early
    assert due(cfg, _rows(cfg), AT("2026-12-02 11:51"))
    assert due(cfg, _rows(cfg), AT("2026-12-02 13:29"))  # up to 30 minutes after the end
    assert due(cfg, _rows(cfg), AT("2026-12-02 13:31")) == []
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    assert due(config_module.load(cfg.path), _rows(cfg), AT("2026-12-02 12:05")) == []  # paused


def test_declined_meetings_are_never_recorded_also_with_notes_for_declined(cfg: Config) -> None:
    cfg = _recording_journal_club(cfg)
    pipeline.run(cfg, AT("2026-12-03 08:00"), use_config_model=False, transcribe=fake_transcribe, fetch=lambda *_: demo.calendar(2)["value"], force_calendar=True)
    rows = [r for r in _rows(cfg) if r["series"] == "Journal Club" and from_iso(r["start_utc"]) == AT("2026-12-09 12:00")]
    assert rows and rows[0]["cal_status"] == "declined"  # the demo declines the Dec 9 Journal Club in its second calendar
    assert due(cfg, rows, AT("2026-12-09 12:05")) == []
    cfg.path.write_text(cfg.path.read_text().replace("[calendar]\n", "[calendar]\nnotes_for_declined = true\n", 1))
    with_notes = config_module.load(cfg.path)
    assert with_notes.notes_for_declined and not pipeline.skip_reason(with_notes, rows[0])  # it gets a note
    assert due(with_notes, rows, AT("2026-12-09 12:05")) == []  # but it is not recorded


def test_decide_starts_only_in_a_call_and_never_twice_for_a_stopped_meeting(cfg: Config) -> None:
    now, window = AT("2026-12-02 12:01"), _window()
    assert decide(cfg, now, [window], None, None, set()) == ("wait", None)  # Zoom has no call open
    assert decide(cfg, now, [], CALL, None, set()) == ("wait", None)  # a call, but no followed meeting
    assert decide(cfg, now, [window], CALL, None, set()) == ("start", window)
    assert decide(cfg, now, [window], CALL, None, {"aaaa1111"}) == ("wait", None)  # you stopped it
    assert decide(cfg, AT("2026-12-02 13:05"), [window], CALL, None, set()) == ("start", window)  # offered, but step() refuses it after the end


def test_decide_stops_when_the_call_has_been_gone_a_while_and_at_the_limits(cfg: Config) -> None:
    window = _window()
    rec = Recording(window=window, started=AT("2026-12-02 12:00"), part=Path("x"))
    assert decide(cfg, AT("2026-12-02 12:30"), [window], CALL, rec, set())[0] == "keep"
    rec.quiet_since = AT("2026-12-02 12:30")
    assert decide(cfg, AT("2026-12-02 12:30") + timedelta(seconds=20), [window], None, rec, set())[0] == "keep"  # a short drop
    assert decide(cfg, AT("2026-12-02 12:30") + timedelta(seconds=30), [window], None, rec, set())[0] == "stop"
    rec.quiet_since = None
    assert decide(cfg, AT("2026-12-02 12:30"), [window], CALL, rec, {"aaaa1111"})[0] == "stop"  # `znote record stop`
    long = Recording(window=_window(600), started=AT("2026-12-02 12:00"), part=Path("x"))
    assert decide(cfg, AT("2026-12-02 16:00"), [long.window], CALL, long, set())[0] == "stop"  # four hours at most


def test_a_recording_stops_at_once_when_its_meeting_is_no_longer_due(cfg: Config, notices: list) -> None:
    """Paused, unmarked, canceled, declined or removed: due() leaves it out, and the recording stops."""
    window = _window()
    rec = Recording(window=window, started=AT("2026-12-02 12:00"), part=Path("x"))
    assert decide(cfg, AT("2026-12-02 12:30"), [], CALL, rec, set())[0] == "stop"
    assert decide(cfg, AT("2026-12-02 13:31"), [], CALL, rec, set())[0] == "stop"  # 30 minutes after the end

    cfg = _recording_journal_club(cfg)  # the same through the real rules: the series is paused mid-meeting
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    paused = config_module.load(cfg.path)
    assert _step(paused, "2026-12-02 12:20", seen, CALL, due(paused, _rows(paused), AT("2026-12-02 12:20"))).startswith("stopped")


def test_back_to_back_meetings_get_one_file_each(cfg: Config) -> None:
    first, second = _window(60, "aaaa1111", "2026-12-02 12:00"), _window(60, "bbbb2222", "2026-12-02 13:00")
    rec = Recording(window=first, started=AT("2026-12-02 12:00"), part=Path("x"))
    assert decide(cfg, AT("2026-12-02 12:59"), [first, second], CALL, rec, set())[0] == "keep"
    assert decide(cfg, AT("2026-12-02 13:00"), [first, second], CALL, rec, set())[0] == "stop"  # Zoom never closed
    assert decide(cfg, AT("2026-12-02 13:00"), [first, second], CALL, None, {"aaaa1111"}) == ("start", second)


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
PLAYING = [{"index": 60, "sink": 49, "properties": {"application.process.binary": "firefox"}}, {"index": 57, "sink": 49, "properties": ZOOM}]
HEARING = [{"index": 70, "source": 51, "properties": ZOOM}]


def test_find_call_records_the_devices_zoom_uses() -> None:
    assert find_call(_pactl({**DEVICES, "sink-inputs": PLAYING, "source-outputs": HEARING})) == Call("alsa_output.headset.monitor", "alsa_input.headset")


def test_a_microphone_test_or_zoom_without_a_call_is_not_a_call() -> None:
    assert find_call(_pactl({**DEVICES, "source-outputs": HEARING})) is None  # Zoom records, plays nothing: a mic test
    assert find_call(_pactl({**DEVICES, "sink-inputs": PLAYING})) is None  # Zoom plays a sound, records nothing
    assert find_call(_pactl({**DEVICES, "sink-inputs": PLAYING[:1], "source-outputs": HEARING})) is None  # only firefox plays
    assert find_call(_pactl({"sink-inputs": "not json", "source-outputs": "{}"})) is None


def test_find_call_falls_back_to_the_default_devices() -> None:
    unknown = {"sink-inputs": [{"index": 57, "sink": 99, "properties": ZOOM}], "source-outputs": [{"index": 71, "source": 98, "properties": ZOOM}], **DEVICES}
    assert find_call(_pactl(unknown)) == Call(recorder.DEFAULT_SPEAKER, recorder.DEFAULT_MICROPHONE)


def test_paused_streams_or_zoom_capturing_only_the_speaker_are_not_a_call() -> None:
    corked = [{**PLAYING[1], "corked": True}]
    assert find_call(_pactl({**DEVICES, "sink-inputs": corked, "source-outputs": HEARING})) is None
    assert find_call(_pactl({**DEVICES, "sink-inputs": PLAYING, "source-outputs": [{**HEARING[0], "corked": True}]})) is None
    shared_sound = [{"index": 71, "source": 52, "properties": ZOOM}]  # source 52 is the speaker's monitor
    assert find_call(_pactl({**DEVICES, "sink-inputs": PLAYING, "source-outputs": shared_sound})) is None


def test_the_ffmpeg_command_puts_you_left_and_everyone_else_right(tmp_path: Path) -> None:
    command = recorder.record_command(tmp_path / "x.ogg.part", CALL)
    assert command[command.index("-i") + 1] == CALL.microphone and command[len(command) - command[::-1].index("-i")] == CALL.speaker
    assert "[you][others]amerge=inputs=2[both]" in command[command.index("-filter_complex") + 1]
    assert command[-3:] == ["-f", "ogg", str(tmp_path / "x.ogg.part")]
    alone = recorder.record_command(tmp_path / "x.ogg.part", CALL, microphone=False)  # [recorder] microphone = false
    assert alone.count("-i") == 1 and alone[alone.index("-i") + 1] == CALL.speaker and CALL.microphone not in alone


# ---- the calendar, asked again ---------------------------------------------------------------


def test_the_calendar_is_asked_again_right_before_a_start(cfg: Config, notices: list, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    assert recorder.still_on(cfg, windows[0]) == windows[0]  # the demo calendar has it as accepted, at the same times
    gone = Window("not-on-the-calendar", "cccc3333", "Journal Club", "Journal Club", windows[0].start, windows[0].end)
    assert recorder.still_on(cfg, gone) is False

    seen = Watcher()
    assert _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=lambda *_: False).startswith("not on the calendar")
    assert seen.current is None
    assert _step(cfg, "2026-12-02 12:03", seen, CALL, windows, check=lambda *_: True) == "wait"  # not asked again for 5 minutes
    assert _step(cfg, "2026-12-02 12:06", seen, CALL, windows, check=lambda *_: True).startswith("started")

    def unreachable(*_: object) -> list:
        raise graph.GraphError("offline")

    monkeypatch.setattr(recorder, "fetch_calendar", unreachable)
    assert recorder.still_on(cfg, windows[0]) is None


def test_without_the_calendar_an_old_reading_does_not_start_a_recording(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen, unknown = Watcher(), (lambda *_: None)
    old = recorder.step(cfg, AT("2026-12-02 12:01"), seen, CALL, windows, AT("2026-12-02 10:30"), popen=FakeFfmpeg, check=unknown)
    assert old.startswith("calendar unknown") and seen.current is None and "did not record" in notices[-1][0]
    fresh = recorder.step(cfg, AT("2026-12-02 12:07"), seen, CALL, windows, AT("2026-12-02 11:55"), popen=FakeFfmpeg, check=unknown)
    assert fresh.startswith("started")  # a reading from 12 minutes ago still counts


def test_the_calendar_is_read_on_every_pass_near_a_recorded_meeting(cfg: Config) -> None:
    cfg.path.write_text(cfg.path.read_text().replace("[calendar]\n", "[calendar]\nrefresh_minutes = 30\n", 1))
    cfg = config_module.load(cfg.path)
    reads: list[str] = []

    def fetch(*args: object) -> list:
        reads.append("read")
        return demo.calendar(1)["value"]

    for when in ("2026-12-02 11:30", "2026-12-02 11:45"):
        pipeline.run(cfg, AT(when), fetch=fetch, use_config_model=False, transcribe=fake_transcribe)
    assert len(reads) == 1  # within refresh_minutes, nothing is recorded: read once
    config_module.set_series_key(cfg.path, "Journal Club", "record", True)
    cfg = config_module.load(cfg.path)
    pipeline.run(cfg, AT("2026-12-02 11:50"), fetch=fetch, use_config_model=False, transcribe=fake_transcribe)
    assert len(reads) == 2  # a recorded meeting starts within 20 minutes: read again


# ---- start, stop, hand over ------------------------------------------------------------------


def test_a_recording_goes_to_the_meetings_inbox_folder_and_becomes_its_note(cfg: Config, notices: list, model: FakeModel) -> None:
    cfg = _recording_journal_club(cfg)
    seen = Watcher()
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    assert _step(cfg, "2026-12-02 12:01", seen, CALL, windows) == f"started {windows[0].short}"
    assert seen.current is not None and seen.current.part.exists()
    title, body = notices[-1]
    assert "Tell the group" in body and recorder.TELL_THE_GROUP in body and recorder.SCOPE in body
    assert _step(cfg, "2026-12-02 13:02", seen, None, windows).startswith("stopped")  # the call ended after the scheduled end
    assert seen.current is None and recorder.waiting(cfg) and not list(demo.journal_club_folder(cfg).glob("*.ogg"))  # discard still reaches it
    _call_over(cfg, seen, "2026-12-02 13:02:10", windows)
    assert not recorder.leftovers(cfg) and not recorder.waiting(cfg)
    saved = list(demo.journal_club_folder(cfg).glob("znote recording *.ogg"))
    assert [p.name for p in saved] == ["znote recording 12.01.00.ogg"]
    assert os.name == "nt" or stat.S_IMODE(saved[0].stat().st_mode) == 0o600
    _age(saved[0], "2026-12-02 13:03")
    assert _step(cfg, "2026-12-02 13:04", seen, CALL, windows).startswith("not on now")  # the meeting is over: a new call is not recorded under it

    pipeline.run(cfg, AT("2026-12-02 13:30"), model=model, use_config_model=False, transcribe=fake_transcribe)
    row = next(r for r in _rows(cfg) if r["series"] == "Journal Club" and r["start_utc"].startswith("2026-12-02"))
    assert row["state"] == "done" and "**Status:** Notes ready" in Path(row["note_path"]).read_text()
    assert "znote's recording of this computer's audio while you attended" in row["source"]


def test_less_than_a_minute_is_not_kept(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    seen, start = Watcher(), AT("2026-12-02 11:55")
    windows = due(cfg, _rows(cfg), start)
    assert recorder.step(cfg, start, seen, CALL, windows, start, popen=FakeFfmpeg).startswith("started")  # it was a check, not the meeting
    assert recorder.step(cfg, start + timedelta(seconds=15), seen, None, windows, start, popen=FakeFfmpeg) == "keep"
    stopped = recorder.step(cfg, start + timedelta(seconds=50), seen, None, windows, start, popen=FakeFfmpeg)
    assert stopped.startswith("stopped") and "nothing was kept" in notices[-1][1]
    assert not list(demo.journal_club_folder(cfg).glob("*.ogg")) and not recorder.leftovers(cfg)


def test_a_stop_request_ends_the_recording_and_it_is_not_started_again(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    seen = Watcher()
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    assert recorder.request_stop(cfg, AT("2026-12-02 12:20")) == "Journal Club"
    assert _step(cfg, "2026-12-02 12:21", seen, CALL, windows).startswith("stopped")
    assert _step(cfg, "2026-12-02 12:22", seen, CALL, windows) == "wait"
    assert recorder.request_stop(cfg, AT("2026-12-02 12:23")) is None  # nothing is recording now
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]  # the 20 minutes are kept


def test_ffmpeg_that_keeps_failing_is_left_alone_after_three_tries(cfg: Config, notices: list) -> None:
    class Broken(FakeFfmpeg):
        def __init__(self, args: list[str], **kw: object) -> None:
            super().__init__(args, **kw)
            Path(args[-1]).write_bytes(b"")
            self.returncode = 1

    cfg = _recording_journal_club(cfg)
    seen, now = Watcher(), AT("2026-12-02 12:01")
    windows = due(cfg, _rows(cfg), now)
    result = ""
    for i in range(3):
        later = now + timedelta(seconds=30 * i)  # found only at the next check, 10 seconds or more later
        assert recorder.step(cfg, later, seen, CALL, windows, now, popen=Broken).startswith("started")
        result = recorder.step(cfg, later + timedelta(seconds=12), seen, CALL, windows, now, popen=Broken)
        assert not (recorder.staging(cfg) / "current.json").exists()  # no stale "Recording now"
    assert result.startswith("gave up") and "could not record" in notices[-1][0]
    assert recorder.step(cfg, now + timedelta(seconds=120), seen, CALL, windows, now, popen=Broken) == "wait"
    assert not list(demo.journal_club_folder(cfg).glob("*.ogg"))  # empty files are not handed over


def test_a_recording_left_by_a_crash_is_handed_over_when_the_watcher_starts(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    rec = recorder.begin(cfg, windows[0], CALL, AT("2026-12-02 12:01"), FakeFfmpeg)  # then the computer went down
    _age(rec.part, "2026-12-02 12:40")
    assert recorder.leftovers(cfg) == [rec.part]
    mask = os.umask(0o022)
    try:
        recorder.watch(cfg.path, clock=_ticking("2026-12-03 09:00"), run=_pactl({}), rounds=2, popen=FakeFfmpeg)  # no call: filed once it has been over 30 seconds
        assert os.name == "nt" or os.umask(0o022) == 0o022  # the watcher put the old mask back (Windows keeps no such mask)
    finally:
        os.umask(mask)
    assert not recorder.leftovers(cfg)
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]


# ---- commands and settings -------------------------------------------------------------------


def test_record_commands_mark_series_and_say_what_is_recorded(cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli

    class Done:
        returncode, stdout, stderr = 0, "inactive", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: Done)
    monkeypatch.setattr(recorder, "find_call", lambda *a: None)
    args = ["--config", str(cfg.path), "--now", "2026-11-30T08:00", "record"]
    assert main([*args, "add", "journal club"]) == 0
    assert config_module.load(cfg.path).find_series("Journal Club").record is True
    out = capsys.readouterr().out
    assert recorder.TELL_THE_GROUP in out and recorder.SCOPE in out  # said before it is turned on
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
    cfg.path.write_text(text + "\n[recorder]\nlate_minutes = 15\nmicrophone = false\n")
    loaded = config_module.load(cfg.path)
    assert loaded.recorder_late_minutes == 15 and loaded.recorder_microphone is False


@pytest.mark.skipif(os.name == "nt", reason="a systemd unit, Linux only")
def test_the_recorder_service_runs_the_watch_loop() -> None:
    unit = render_service("/usr/bin/znote", Path("/home/u/.config/znote/config.toml"), False, "znote-recorder.service")
    assert 'ExecStart="/usr/bin/znote" --config "/home/u/.config/znote/config.toml" record watch' in unit
    assert "Restart=on-failure" in unit and "@PROGRAM@" not in unit and "@CONFIG@" not in unit


# ---- round 21 --------------------------------------------------------------------------------


def test_record_stop_works_when_the_config_is_broken(cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli

    ran: list[tuple[str, ...]] = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: ran.append(parts) or Done)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder\n")  # a typo while a meeting is being recorded
    assert main(["--config", str(cfg.path), "record", "stop"]) == 0
    assert ("stop", "znote-recorder.service") in ran
    out = capsys.readouterr().out
    assert "The config could not be read" in out and "stays in its private folder" in out


def test_without_the_calendar_tentative_meetings_and_hour_old_readings_do_not_start(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    unknown = lambda *_: None  # noqa: E731
    hour_old = recorder.step(cfg, AT("2026-12-02 12:01"), Watcher(), CALL, windows, AT("2026-12-02 11:01"), popen=FakeFfmpeg, check=unknown)
    assert hour_old.startswith("calendar unknown")  # exactly an hour is not "less than an hour"
    cfg.path.write_text(cfg.path.read_text().replace("[calendar]\n", "[calendar]\nfollow_tentative = true\n", 1))
    tentative_ok = config_module.load(cfg.path)
    fresh = recorder.step(tentative_ok, AT("2026-12-02 12:01"), Watcher(), CALL, windows, AT("2026-12-02 11:59"), popen=FakeFfmpeg, check=unknown)
    assert fresh.startswith("calendar unknown")  # "accepted" in the state may be a tentative meeting


def test_a_meeting_canceled_during_the_recording_stops_it_within_five_minutes(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    seen, answers = Watcher(), iter([True, False])
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    check = lambda *_: next(answers)  # noqa: E731
    assert _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=check).startswith("started")
    assert _step(cfg, "2026-12-02 12:04", seen, CALL, windows, check=check) == "keep"  # not asked again yet
    assert _step(cfg, "2026-12-02 12:06", seen, CALL, windows, check=check).startswith("stopped")  # asked again: canceled


def test_a_notice_that_fails_does_not_stop_the_recorder(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    monkeypatch.setattr(recorder.shutil, "which", lambda tool: "/usr/bin/notify-send")

    def slow(*a: object, **k: object) -> None:
        raise subprocess.TimeoutExpired("notify-send", 10)

    monkeypatch.setattr(recorder.subprocess, "run", slow)
    recorder.notify("title", "body")  # no exception


def test_the_start_notice_says_what_is_recorded_with_the_microphone_off(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmicrophone = false\n")
    cfg = config_module.load(cfg.path)
    _step(cfg, "2026-12-02 12:01", Watcher(), CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    assert recorder.SCOPE_WITHOUT_MICROPHONE in notices[-1][1] and recorder.SCOPE not in notices[-1][1]


# ---- round 22 --------------------------------------------------------------------------------


def test_a_meeting_moved_to_later_is_not_started_at_its_old_time(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    moved = replace(windows[0], start=AT("2026-12-02 12:30"), end=AT("2026-12-02 13:30"))  # the organizer moved it, the state does not know yet
    seen = Watcher()
    assert _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=lambda *_: moved).startswith("not on now")
    assert seen.current is None
    started = _step(cfg, "2026-12-02 12:25", seen, CALL, windows, check=lambda *_: moved)  # within 10 minutes of the new start
    assert started.startswith("started") and seen.current is not None and seen.current.window.end == AT("2026-12-02 13:30")


def test_a_move_noticed_while_recording_takes_the_new_times(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    later = replace(windows[0], start=AT("2026-12-02 14:00"), end=AT("2026-12-02 15:00"))
    assert _step(cfg, "2026-12-02 12:06", seen, CALL, windows, check=lambda *_: later).startswith("stopped")  # this call is not that meeting


def test_turning_the_microphone_off_while_recording_stops_recording_it(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    assert seen.current is not None and seen.current.microphone
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmicrophone = false\n")
    off = config_module.load(cfg.path)
    assert recorder.step(off, AT("2026-12-02 12:20"), seen, CALL, windows, AT("2026-12-02 12:20"), popen=Watched).startswith("microphone off")
    assert CALL.microphone not in Watched.started[-1] and Watched.started[-1].count("-i") == 1  # the new file, at once, has no microphone
    assert _step(off, "2026-12-02 12:20:10", seen, CALL, windows) == "keep"
    assert not list(demo.journal_club_folder(cfg).glob("*.ogg"))  # parts are filed when the call is over
    assert _step(off, "2026-12-02 13:05", seen, None, windows).startswith("stopped")
    _call_over(off, seen, "2026-12-02 13:05:10", windows)
    assert sorted(p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")) == ["znote recording 12.01.00.ogg", "znote recording 12.20.00.ogg"]


def test_record_stop_also_works_when_the_config_has_a_bad_address(cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli

    ran: list[tuple[str, ...]] = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: ran.append(parts) or Done)
    cfg.path.write_text(cfg.path.read_text().replace("[summary]\n", '[summary]\nurl = "http://[::1:11434"\n', 1))
    with pytest.raises(ConfigError, match="not a valid address"):
        config_module.load(cfg.path)
    assert main(["--config", str(cfg.path), "record", "stop"]) == 0 and ("stop", "znote-recorder.service") in ran


# ---- round 23 --------------------------------------------------------------------------------


def _late(cfg: Config, minutes: int) -> Config:
    cfg.path.write_text(cfg.path.read_text() + f"\n[recorder]\nlate_minutes = {minutes}\n")
    return config_module.load(cfg.path)


def test_a_meeting_shortened_during_the_recording_stops_at_its_new_end(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _late(_recording_journal_club(cfg), 0)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    shorter = replace(windows[0], end=AT("2026-12-02 12:20"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=lambda *_: windows[0])
    assert _step(cfg, "2026-12-02 12:10", seen, CALL, windows, check=lambda *_: shorter) == "keep"  # the new end is noted
    assert _step(cfg, "2026-12-02 12:20", seen, CALL, windows, check=lambda *_: shorter).startswith("stopped")  # and kept


def test_a_meeting_extended_by_the_organizer_can_still_start(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 13:01"))  # the state still has the old end, 13:00
    longer = replace(windows[0], end=AT("2026-12-02 13:30"))
    assert _step(cfg, "2026-12-02 13:01", Watcher(), CALL, windows, check=lambda *_: longer).startswith("started")
    assert _step(cfg, "2026-12-02 13:01", Watcher(), CALL, windows, check=lambda *_: windows[0]).startswith("not on now")


def test_max_hours_counts_every_file_of_a_meeting(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _recording_journal_club(cfg)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmax_hours = 1\n")
    cfg = config_module.load(cfg.path)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    long = replace(windows[0], end=AT("2026-12-02 13:30"))  # a 90-minute meeting
    seen, check = Watcher(), (lambda *_: long)
    assert _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=check).startswith("started")
    assert _step(cfg, "2026-12-02 13:01", seen, CALL, windows, check=check).startswith("stopped")  # an hour
    assert _step(cfg, "2026-12-02 13:02", seen, CALL, windows, check=check) == "wait"  # no second file for the same meeting


def test_turning_the_microphone_off_during_an_overrun_goes_on_without_it(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmicrophone = false\n")
    off = config_module.load(cfg.path)
    late = due(off, _rows(off), AT("2026-12-02 13:10"))  # the meeting runs over
    assert _step(off, "2026-12-02 13:10", seen, CALL, late).startswith("microphone off")
    assert _step(off, "2026-12-02 13:10:10", seen, CALL, late) == "keep"  # after the scheduled end, the same recording goes on in the new file
    assert seen.current is not None and not seen.current.microphone


def test_an_earlier_meeting_in_its_grace_time_does_not_cut_a_later_one_short(cfg: Config) -> None:
    earlier, later = _window(60, "aaaa1111", "2026-12-02 11:00"), _window(30, "bbbb2222", "2026-12-02 12:00")
    rec = Recording(window=later, started=AT("2026-12-02 12:00"), part=Path("x"))
    assert decide(cfg, AT("2026-12-02 12:31"), [earlier, later], CALL, rec, set())[0] == "keep"  # 12:31 is still within 30 minutes of 12:30


def test_the_notice_names_the_config_the_recorder_uses(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    _step(cfg, "2026-12-02 12:01", Watcher(), CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    assert f"znote --config {cfg.path} record stop" in notices[-1][1] or f"--config '{cfg.path}' record stop" in notices[-1][1]
    assert recorder.stop_command(cfg).endswith("record stop") and "--config" in recorder.stop_command(cfg)



# ---- round 24 --------------------------------------------------------------------------------


def test_after_the_microphone_switch_only_the_same_call_goes_on_and_only_at_once(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmicrophone = false\n")
    off = config_module.load(cfg.path)
    late = due(off, _rows(off), AT("2026-12-02 13:05"))
    assert _step(off, "2026-12-02 13:05", seen, CALL, late).startswith("microphone off")
    assert _step(off, "2026-12-02 13:05:50", seen, CALL, late) == "keep"  # the same call goes on, without the microphone
    assert _step(off, "2026-12-02 13:06", seen, None, late).startswith("stopped")  # after the end, a gap ends it
    assert _step(off, "2026-12-02 13:06:10", seen, CALL, late).startswith("not on now")  # a call again: not taken for that meeting
    assert _step(off, "2026-12-02 13:10", seen, CALL, late) == "wait"  # asked again only after 5 minutes


def test_at_a_boundary_the_meeting_that_began_last_is_started(cfg: Config) -> None:
    first, second = _window(60, "aaaa1111", "2026-12-02 12:00"), _window(60, "bbbb2222", "2026-12-02 13:00")
    assert decide(cfg, AT("2026-12-02 13:00"), [first, second], CALL, None, set()) == ("start", second)
    assert decide(cfg, AT("2026-12-02 12:55"), [first, second], CALL, None, set()) == ("start", first)


def test_the_recording_cap_survives_a_restart_of_the_watcher(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _recording_journal_club(cfg)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmax_hours = 1\n")
    cfg = config_module.load(cfg.path)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    long = replace(windows[0], end=AT("2026-12-02 13:30"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=lambda *_: long)
    assert _step(cfg, "2026-12-02 13:01", seen, CALL, windows, check=lambda *_: long).startswith("stopped")
    restarted = Watcher(recorded=recorder.load_recorded(cfg, AT("2026-12-02 13:02")))  # the service restarted
    assert os.name == "nt" or stat.S_IMODE((recorder.staging(cfg) / "recorded.json").stat().st_mode) == 0o600
    assert _step(cfg, "2026-12-02 13:02", restarted, CALL, windows, check=lambda *_: long) == "wait"
    assert recorder.load_recorded(cfg, AT("2026-12-05 09:00")) == {}  # forgotten after two days


def test_the_stop_command_names_the_config_also_when_it_came_from_the_environment(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZNOTE_CONFIG", str(cfg.path))  # set for the recorder, perhaps not in your terminal
    assert "--config" in recorder.stop_command(cfg)
    monkeypatch.delenv("ZNOTE_CONFIG")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg.path.parent.parent))
    usual = cfg.path.parent.parent / "znote" / "config.toml"
    assert recorder.stop_command(replace_path(cfg, usual)) == "znote record stop"


def replace_path(cfg: Config, path: Path) -> Config:
    from dataclasses import replace

    return replace(cfg, path=path.absolute())


# ---- every call (record every Zoom call you join) --------------------------------------------


def _every_call(cfg: Config) -> Config:
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nevery_call = true\n")
    cfg = config_module.load(cfg.path)
    pipeline.run(cfg, AT("2026-12-02 08:00"), use_config_model=False, transcribe=fake_transcribe)  # the calendar, read once
    return cfg


def _call_folder(cfg: Config) -> Path:
    folders = [p for p in cfg.inbox.iterdir() if p.is_dir() and "Zoom call" in p.name]
    assert len(folders) == 1, folders
    return folders[0]


def test_every_call_records_a_call_that_is_no_meeting_and_gives_it_a_note(cfg: Config, notices: list, model: FakeModel) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    free = due(cfg, _rows(cfg), AT("2026-12-02 15:00"))  # nothing followed is on at three
    assert free == []
    assert _step(cfg, "2026-12-02 15:00", seen, CALL, free).startswith("started call")
    title, body = notices[-1]
    assert title == "znote is recording this Zoom call" and "record discard" in body and recorder.TELL_THE_GROUP in body
    assert _step(cfg, "2026-12-02 15:40", seen, None, free).startswith("stopped")  # a call that is no meeting ends with its first gap
    _call_over(cfg, seen, "2026-12-02 15:40:10", free)
    folder = _call_folder(cfg)
    assert folder.name.startswith("2026-12-02 Zoom call 15.00 (")
    assert sorted(p.name for p in folder.iterdir()) == [".znote-call.json", "znote recording 15.00.00.ogg"]
    _age(folder / "znote recording 15.00.00.ogg", "2026-12-02 15:41")  # filed once the call was over

    pipeline.run(cfg, AT("2026-12-02 16:30"), model=model, use_config_model=False, transcribe=fake_transcribe, force_calendar=True)
    row = next(r for r in _rows(cfg) if r["series"] == pipeline.CALLS)
    assert row["state"] == "done" and row["cal_status"] == "accepted"  # a calendar read does not call it removed
    text = Path(row["note_path"]).read_text()
    assert "Zoom call 15.00" in Path(row["note_path"]).name and "**Status:** Notes ready" in text


def test_without_every_call_a_call_that_is_no_meeting_is_not_recorded(cfg: Config, notices: list) -> None:
    pipeline.run(cfg, AT("2026-12-02 08:00"), use_config_model=False, transcribe=fake_transcribe)
    assert _step(cfg, "2026-12-02 15:00", Watcher(), CALL, due(cfg, _rows(cfg), AT("2026-12-02 15:00"))) == "wait"


def test_every_call_files_a_followed_meeting_under_that_meeting_and_hands_over_at_its_start(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)  # Journal Club is followed but not marked
    seen = Watcher()
    assert _step(cfg, "2026-12-02 11:40", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 11:40"))).startswith("started call")
    assert _step(cfg, "2026-12-02 11:55", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 11:55"))) == "keep"  # due, not begun
    assert _step(cfg, "2026-12-02 12:00", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:00"))).startswith("handed over")  # Journal Club takes over
    started = _step(cfg, "2026-12-02 12:00:10", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:00:10")))
    assert started.startswith("started") and seen.current is not None and seen.current.window.series == "Journal Club"


def test_a_stopped_call_is_not_recorded_again_until_the_call_ends(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen, free = Watcher(), []
    _step(cfg, "2026-12-02 15:00", seen, CALL, free)
    assert recorder.request_stop(cfg, AT("2026-12-02 15:10")) == pipeline.CALLS
    assert _step(cfg, "2026-12-02 15:10:05", seen, CALL, free).startswith("stopped")
    assert _step(cfg, "2026-12-02 15:10:15", seen, CALL, free) == "wait"  # the same call goes on, unrecorded
    assert _step(cfg, "2026-12-02 15:30", seen, None, free) == "wait"  # it ended
    assert _step(cfg, "2026-12-02 16:00", seen, CALL, free).startswith("started call")  # a new call is recorded again


def test_discard_deletes_the_recording_and_files_nothing(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen, free = Watcher(), []
    _step(cfg, "2026-12-02 15:00", seen, CALL, free)
    assert recorder.request_stop(cfg, AT("2026-12-02 15:20"), discard_it=True) == pipeline.CALLS
    assert _step(cfg, "2026-12-02 15:20:05", seen, CALL, free).startswith("discarded")
    assert "deleted" in notices[-1][0] and not recorder.leftovers(cfg)
    assert not [p for p in cfg.inbox.iterdir() if "Zoom call" in p.name]  # nothing filed, not even a folder
    assert _step(cfg, "2026-12-02 15:20:15", seen, CALL, free) == "wait"  # and not started again in this call


def test_the_microphone_switch_during_a_call_keeps_one_note(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen, free = Watcher(), []
    _step(cfg, "2026-12-02 15:00", seen, CALL, free)
    cfg.path.write_text(cfg.path.read_text() + "\nmicrophone = false\n")
    off = config_module.load(cfg.path)
    assert _step(off, "2026-12-02 15:10", seen, CALL, free).startswith("microphone off")
    assert _step(off, "2026-12-02 15:10:10", seen, CALL, free) == "keep"
    _call_over(off, seen, "2026-12-02 15:30", free)
    folder = _call_folder(off)
    assert sorted(p.name for p in folder.iterdir() if p.suffix == ".ogg") == ["znote recording 15.00.00.ogg", "znote recording 15.10.00.ogg"]


def test_record_discard_and_the_every_call_status(cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli

    class Done:
        returncode, stdout, stderr = 0, "inactive", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: Done)
    monkeypatch.setattr(recorder, "find_call", lambda *a: None)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nevery_call = true\n")
    args = ["--config", str(cfg.path), "--now", "2026-12-02T15:00", "record"]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "Every call: on" in out and "record discard" in out
    assert main([*args, "discard"]) == 0 and "Nothing is being recorded." in capsys.readouterr().out


# ---- round 25 --------------------------------------------------------------------------------


def test_after_a_call_drop_the_switch_restart_does_not_catch_the_next_call(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmicrophone = false\n")
    off = config_module.load(cfg.path)
    late = due(off, _rows(off), AT("2026-12-02 13:05"))  # after the scheduled end
    assert _step(off, "2026-12-02 13:05", seen, CALL, late).startswith("microphone off")
    assert _step(off, "2026-12-02 13:05:10", seen, None, late).startswith("stopped")  # the call dropped: after the end, that ends it
    assert _step(off, "2026-12-02 13:05:20", seen, CALL, late).startswith("not on now")  # a call again, not taken for that meeting


def test_max_hours_holds_across_a_clean_restart_and_a_crash(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _recording_journal_club(cfg)
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmax_hours = 1\n")
    cfg = config_module.load(cfg.path)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    long = replace(windows[0], end=AT("2026-12-02 14:00"))
    check = lambda *_: long  # noqa: E731
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=check)
    recorder.shut_down(cfg, seen, AT("2026-12-02 12:41"))  # `znote record off` after 40 minutes
    again = Watcher(recorded=recorder.load_recorded(cfg, AT("2026-12-02 12:42")))
    assert _step(cfg, "2026-12-02 12:42", again, CALL, windows, check=check).startswith("started")
    assert _step(cfg, "2026-12-02 13:01", again, CALL, windows, check=check) == "keep"
    assert _step(cfg, "2026-12-02 13:02", again, CALL, windows, check=check).startswith("stopped")  # 40 + 20 minutes

    crashed = recorder.begin(cfg, replace(long, key="other|key", short="dddd4444"), CALL, AT("2026-12-02 12:01"), FakeFfmpeg)
    _age(crashed.part, "2026-12-02 12:31")
    after = Watcher(recorded={})
    recorder._recover(cfg, after, [crashed.part], AT("2026-12-02 12:40"))
    assert after.recorded["dddd4444"] == timedelta(minutes=30)  # a recording a crash left behind counts too


def test_a_headset_switch_starts_a_new_file_on_the_new_devices(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen, headset = Watcher(), Call(speaker="bluez_output.headset.monitor", microphone="bluez_input.headset")
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    assert recorder.step(cfg, AT("2026-12-02 12:20"), seen, headset, windows, AT("2026-12-02 12:20"), popen=Watched).startswith("devices changed")
    assert headset.microphone in Watched.started[-1] and headset.speaker in Watched.started[-1]  # at once, on the new devices
    assert _step(cfg, "2026-12-02 12:20:10", seen, headset, windows) == "keep"
    assert not list(demo.journal_club_folder(cfg).glob("*.ogg"))  # the first part waits for the end of the call
    _step(cfg, "2026-12-02 13:02", seen, None, windows)
    _call_over(cfg, seen, "2026-12-02 13:02:10", windows)
    assert sorted(p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")) == ["znote recording 12.01.00.ogg", "znote recording 12.20.00.ogg"]


# ---- round 26 --------------------------------------------------------------------------------


def test_discard_deletes_every_part_also_after_a_headset_switch(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen, free, headset = Watcher(), [], Call(speaker="bluez_output.headset.monitor", microphone="bluez_input.headset")
    _step(cfg, "2026-12-02 15:00", seen, CALL, free)
    assert _step(cfg, "2026-12-02 15:10", seen, headset, free).startswith("devices changed")
    assert _step(cfg, "2026-12-02 15:10:10", seen, headset, free) == "keep"
    recorder.request_stop(cfg, AT("2026-12-02 15:20"), discard_it=True)
    assert _step(cfg, "2026-12-02 15:20:05", seen, headset, free).startswith("discarded")
    assert not [p for p in cfg.inbox.iterdir() if "Zoom call" in p.name] and not recorder.leftovers(cfg)  # neither part is anywhere


def test_a_stop_holds_until_the_call_ends_also_into_a_followed_meeting(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 11:40", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 11:40")))
    recorder.request_stop(cfg, AT("2026-12-02 11:45"))
    assert _step(cfg, "2026-12-02 11:45:05", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 11:45:05"))).startswith("stopped")
    assert _step(cfg, "2026-12-02 12:01", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01"))) == "wait"  # Journal Club began, same call: not recorded
    assert _step(cfg, "2026-12-02 13:35", seen, CALL, []) == "wait"  # nor after its grace time, while the call goes on
    assert _step(cfg, "2026-12-02 13:40", seen, None, []) == "wait"  # the call ended
    assert _step(cfg, "2026-12-02 14:00", seen, CALL, []).startswith("started call")  # a new call is recorded again


def test_after_an_overrun_a_gap_ends_the_recording_and_the_next_call_is_not_added(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:10"))
    assert _step(cfg, "2026-12-02 13:10", seen, CALL, late) == "keep"  # the meeting runs over
    assert _step(cfg, "2026-12-02 13:10:10", seen, None, late).startswith("stopped")  # you left: after the end, the first gap ends it
    assert _step(cfg, "2026-12-02 13:10:30", seen, CALL, late).startswith("not on now")  # another call, 20 seconds later: not added
    _call_over(cfg, seen, "2026-12-02 13:11", late)
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]


def test_turning_every_call_off_stops_a_call_recording(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen, free = Watcher(), []
    _step(cfg, "2026-12-02 15:00", seen, CALL, free)
    cfg.path.write_text(cfg.path.read_text().replace("every_call = true", "every_call = false"))
    off = config_module.load(cfg.path)
    assert _step(off, "2026-12-02 15:10", seen, CALL, free).startswith("stopped")
    assert _step(off, "2026-12-02 15:10:10", seen, CALL, free) == "wait"



# ---- round 27 --------------------------------------------------------------------------------


def test_discard_reaches_the_start_of_a_call_that_ran_into_a_followed_meeting(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 11:40", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 11:40")))  # a private call
    assert _step(cfg, "2026-12-02 12:00", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:00"))).startswith("handed over")
    _step(cfg, "2026-12-02 12:00:10", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:00:10")))  # Journal Club, same call
    recorder.request_stop(cfg, AT("2026-12-02 12:10"), discard_it=True)
    assert _step(cfg, "2026-12-02 12:10:05", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:10:05"))).startswith("discarded")
    assert not [p for p in cfg.inbox.rglob("*.ogg")] and not recorder.leftovers(cfg)  # neither the call's start nor the meeting's part


def test_a_stop_during_a_headset_switch_is_not_lost(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen, headset = Watcher(), Call(speaker="bluez_output.headset.monitor", microphone="bluez_input.headset")
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    assert _step(cfg, "2026-12-02 12:20", seen, headset, windows).startswith("devices changed")
    assert recorder.request_stop(cfg, AT("2026-12-02 12:20:03")) == "Journal Club"  # seconds after the switch
    assert _step(cfg, "2026-12-02 12:20:10", seen, headset, windows).startswith("stopped")
    assert _step(cfg, "2026-12-02 12:20:20", seen, headset, windows) == "wait"  # and not started again in this call
    assert sorted(p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")) == ["znote recording 12.01.00.ogg", "znote recording 12.20.00.ogg"]


def test_a_gap_that_reaches_past_the_end_ends_the_recording(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    assert _step(cfg, "2026-12-02 12:59:55", seen, None, windows) == "keep"  # a gap just before the end: maybe a blip
    assert _step(cfg, "2026-12-02 13:00:05", seen, CALL, windows).startswith("stopped")  # a call after the end is another call


def test_the_minute_minimum_counts_a_whole_recording_split_by_switches(cfg: Config, notices: list) -> None:
    from datetime import timedelta as minutes

    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen, headset = Watcher(), Call(speaker="bluez_output.headset.monitor", microphone="bluez_input.headset")
    start = AT("2026-12-02 12:01")
    recorder.step(cfg, start, seen, CALL, windows, start, popen=FakeFfmpeg)
    recorder.step(cfg, start + minutes(seconds=40), seen, headset, windows, start, popen=FakeFfmpeg)  # 40 seconds, then a headset
    recorder.step(cfg, start + minutes(seconds=45), seen, headset, windows, start, popen=FakeFfmpeg)
    recorder.request_stop(cfg, start + minutes(seconds=80))
    recorder.step(cfg, start + minutes(seconds=85), seen, headset, windows, start, popen=FakeFfmpeg)  # 40 more seconds
    assert len(list(demo.journal_club_folder(cfg).glob("*.ogg"))) == 2  # 80 seconds in all: both parts are kept


def test_with_every_call_a_new_call_in_a_meetings_grace_time_is_recorded(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:10"))  # Journal Club ended at one, its grace time runs to half past
    assert late and _step(cfg, "2026-12-02 13:10", seen, CALL, late, check=lambda *_: late[0]).startswith("started call")  # at once
    assert _step(cfg, "2026-12-02 13:10:10", seen, CALL, late) == "keep"


# ---- round 28 --------------------------------------------------------------------------------


def _in(numbers: set[int], call: Call = CALL) -> Call:
    """The call with Zoom's streams numbered as PipeWire would: a new call gets new numbers."""
    return Call(call.speaker, call.microphone, streams=frozenset(numbers))


def test_find_call_keeps_the_numbers_of_zooms_streams() -> None:
    found = find_call(_pactl({**DEVICES, "sink-inputs": PLAYING, "source-outputs": HEARING}))
    assert found is not None and found.streams == {57, 70}  # Zoom's playback and capture, not firefox
    assert recorder.another_call(found, _in({81, 82})) and not recorder.another_call(found, _in({57, 90}))
    assert not recorder.another_call(found, CALL) and not recorder.another_call(None, found)  # unknown numbers say nothing


def test_a_new_call_right_after_the_end_is_not_added_even_when_no_check_saw_a_gap(cfg: Config, notices: list) -> None:
    cfg = _every_call(_recording_journal_club(cfg))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:05"))
    assert _step(cfg, "2026-12-02 13:05", seen, _in({1, 2}), late) == "keep"  # the meeting runs over
    assert _step(cfg, "2026-12-02 13:05:10", seen, _in({7, 8}), late).startswith("stopped")  # left and joined another call within 7 seconds
    assert _step(cfg, "2026-12-02 13:05:20", seen, _in({7, 8}), late).startswith("started call")  # that call gets its own recording
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]


def test_the_next_call_on_another_headset_after_the_end_is_not_added(cfg: Config, notices: list) -> None:
    headset = Call(speaker="bluez_output.headset.monitor", microphone="bluez_input.headset")
    for before, after in [(_in({1, 2}), _in({7, 8}, headset)), (CALL, headset)]:  # new stream numbers, or none known
        cfg = _recording_journal_club(cfg)
        recorder.shut_down(cfg, Watcher(), AT("2026-12-02 11:00"))
        seen = Watcher()
        _step(cfg, "2026-12-02 12:01", seen, before, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
        late = due(cfg, _rows(cfg), AT("2026-12-02 13:05"))
        _step(cfg, "2026-12-02 13:05", seen, before, late)
        assert _step(cfg, "2026-12-02 13:05:10", seen, after, late).startswith("stopped")  # not "devices changed"
        assert _step(cfg, "2026-12-02 13:05:20", seen, after, late).startswith("not on now")
        _call_over(cfg, seen, "2026-12-02 13:06", late)
        assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]
        for path in demo.journal_club_folder(cfg).glob("*.ogg"):
            path.unlink()


def test_a_headset_that_keeps_zooms_streams_after_the_end_goes_on_in_a_new_file(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    headset = Call(speaker="bluez_output.headset.monitor", microphone="bluez_input.headset", streams=frozenset({1, 2}))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:05"))
    _step(cfg, "2026-12-02 13:05", seen, _in({1, 2}), late)
    assert _step(cfg, "2026-12-02 13:05:10", seen, headset, late).startswith("devices changed")  # PipeWire moved the same streams
    assert _step(cfg, "2026-12-02 13:05:20", seen, headset, late) == "keep"  # the meeting goes on in the new file


def test_a_stop_holds_through_a_short_loss_of_zooms_audio(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen, free = Watcher(), []
    _step(cfg, "2026-12-02 15:00", seen, _in({1, 2}), free)
    recorder.request_stop(cfg, AT("2026-12-02 15:10"))
    assert _step(cfg, "2026-12-02 15:10:05", seen, _in({1, 2}), free).startswith("stopped")
    assert _step(cfg, "2026-12-02 15:10:15", seen, None, free) == "wait"  # the audio drops for a moment
    assert _step(cfg, "2026-12-02 15:10:25", seen, _in({3, 4}), free) == "wait"  # and comes back, even as new streams: still stopped
    for second in (35, 45, 55):
        assert _step(cfg, f"2026-12-02 15:10:{second}", seen, None, free) == "wait"
    assert _step(cfg, "2026-12-02 15:11:05", seen, None, free) == "wait"  # 30 seconds without call audio: the call ended
    assert _step(cfg, "2026-12-02 15:20", seen, _in({5, 6}), free).startswith("started call")


def test_a_discard_right_before_leaving_during_a_hand_over_deletes_it_all(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 11:40", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 11:40")))  # a private call
    assert _step(cfg, "2026-12-02 12:00", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:00"))).startswith("handed over")
    assert recorder.request_stop(cfg, AT("2026-12-02 12:00:03"), discard_it=True) == pipeline.CALLS
    assert _step(cfg, "2026-12-02 12:00:10", seen, None, due(cfg, _rows(cfg), AT("2026-12-02 12:00:10"))).startswith("discarded")  # you left at once
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def _back_to_back(cfg: Config, seen: Watcher) -> list[Window]:
    """Two followed meetings in one call: A at noon, B at one, and nobody leaves at one."""
    windows = [_window(60, "aaaa1111", "2026-12-02 12:00"), _window(60, "bbbb2222", "2026-12-02 13:00")]
    same = lambda _cfg, window: window  # noqa: E731  the calendar: both on as planned
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows, check=same)
    assert _step(cfg, "2026-12-02 13:00", seen, CALL, windows, check=same).startswith("handed over aaaa1111")
    assert not list(cfg.inbox.rglob("*.ogg"))  # A waits with the rest of the call
    assert _step(cfg, "2026-12-02 13:00:10", seen, CALL, windows, check=same).startswith("started bbbb2222")
    return windows


def test_discard_reaches_an_earlier_meeting_of_the_same_call(cfg: Config, notices: list) -> None:
    seen = Watcher()
    windows = _back_to_back(cfg, seen)
    recorder.request_stop(cfg, AT("2026-12-02 13:20"), discard_it=True)
    assert _step(cfg, "2026-12-02 13:20:05", seen, CALL, windows).startswith("discarded")
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def test_at_the_end_of_the_call_each_meeting_gets_its_own_part(cfg: Config, notices: list) -> None:
    seen = Watcher()
    windows = _back_to_back(cfg, seen)
    assert _step(cfg, "2026-12-02 14:00:10", seen, None, windows).startswith("stopped")
    _call_over(cfg, seen, "2026-12-02 14:00:20", windows)
    folders = sorted(p.parent.name.rsplit("(", 1)[-1] for p in cfg.inbox.rglob("*.ogg"))
    assert folders == ["aaaa1111)", "bbbb2222)"]


def test_after_a_crash_the_minute_minimum_counts_the_parts_together(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    first = recorder.begin(cfg, windows[0], CALL, AT("2026-12-02 12:01"), FakeFfmpeg)
    _age(first.part, "2026-12-02 12:01:40")  # 40 seconds, then a headset switch
    second = recorder.begin(cfg, windows[0], CALL, AT("2026-12-02 12:01:50"), FakeFfmpeg)
    _age(second.part, "2026-12-02 12:02:30")  # 40 more seconds, then the computer went down
    recorder.watch(cfg.path, clock=_ticking("2026-12-02 12:10"), run=_pactl({}), rounds=2, popen=FakeFfmpeg)
    assert len(list(demo.journal_club_folder(cfg).glob("*.ogg"))) == 2


def test_the_status_says_when_parts_wait_for_the_call_to_end(cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, notices: list) -> None:
    from znote import cli

    class Done:
        returncode, stdout, stderr = 0, "inactive", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: Done)
    monkeypatch.setattr(recorder, "find_call", lambda *a: None)
    cfg = _recording_journal_club(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    args = ["--config", str(cfg.path), "--now", "2026-12-02T12:10", "record"]
    assert main(args) == 0 and "Recording now: Journal Club" in capsys.readouterr().out
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)  # paused while the call goes on
    paused = config_module.load(cfg.path)
    assert "filed when the call is over" in _step(paused, "2026-12-02 12:20", seen, CALL, due(paused, _rows(paused), AT("2026-12-02 12:20")))
    assert main(args) == 0 and "Waiting for the call to end: Journal Club" in capsys.readouterr().out
    assert main([*args, "stop"]) == 0 and "is filed now" in capsys.readouterr().out
    assert _step(paused, "2026-12-02 12:21", seen, CALL, []).startswith("stopped")  # filed at once, nothing more in this call
    assert _step(paused, "2026-12-02 12:30", seen, None, []) == "wait"  # the call ended
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]


# ---- round 29 --------------------------------------------------------------------------------


def test_a_discard_right_before_the_recorder_stops_is_still_honored(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, CALL, [])
    recorder.request_stop(cfg, AT("2026-12-02 15:20"), discard_it=True)
    recorder.shut_down(cfg, seen, AT("2026-12-02 15:20:05"))  # `znote record off` before the next check
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def test_a_discard_before_a_crash_is_honored_when_the_recorder_starts_again(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    _age(seen.current.part, "2026-12-02 12:30")  # type: ignore[union-attr]
    recorder.request_stop(cfg, AT("2026-12-02 12:30"), discard_it=True)  # then the computer went down
    recorder.watch(cfg.path, clock=lambda: AT("2026-12-02 12:35"), run=_pactl({}), rounds=1, popen=FakeFfmpeg)
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def _subscribed(lines: list[str]):
    """Stands in for `pactl subscribe`, printing these event lines."""

    class Subscribed:
        def __init__(self, args: list[str], **_: object) -> None:
            assert args == ["pactl", "subscribe"]
            self.stdout = iter(lines)

    return Subscribed


def test_stream_events_wake_the_recorder() -> None:
    import threading

    for lines, woken in (
        (["Event 'change' on sink #49\n", "Event 'new' on client #88\n"], False),  # not a stream: no check
        (["Event 'remove' on sink-input #5964\n"], True),  # Zoom closed its playback
        (["Event 'new' on source-output #71\n"], True),  # something opened a microphone
    ):
        wake = threading.Event()
        assert recorder.listen(wake, popen=_subscribed(lines)) is not None
        assert wake.wait(2 if woken else 0.2) is woken
    assert recorder.listen(threading.Event(), popen=lambda *a, **k: (_ for _ in ()).throw(OSError("no pactl"))) is None


def test_at_max_hours_the_recording_waits_for_the_call_and_discard_still_reaches_it(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    cfg.path.write_text(cfg.path.read_text() + "max_hours = 1\n")
    cfg = config_module.load(cfg.path)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, CALL, [])
    assert "filed when the call is over" in _step(cfg, "2026-12-02 16:00", seen, CALL, [])  # the workshop goes on
    assert recorder.waiting(cfg) and not list(cfg.inbox.rglob("*.ogg"))
    assert _step(cfg, "2026-12-02 16:00:10", seen, CALL, []) == "wait"  # nothing more in this call
    recorder.request_stop(cfg, AT("2026-12-02 16:05"), discard_it=True)
    assert _step(cfg, "2026-12-02 16:05:05", seen, CALL, []).startswith("discarded")
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def test_turning_the_microphone_off_during_a_dropout_takes_effect_at_once(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    assert _step(cfg, "2026-12-02 12:20", seen, None, windows) == "keep"  # Zoom reconnects
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder]\nmicrophone = false\n")
    off = config_module.load(cfg.path)
    assert recorder.step(off, AT("2026-12-02 12:20:10"), seen, None, windows, AT("2026-12-02 12:20"), popen=Watched).startswith("microphone off")
    assert CALL.microphone not in Watched.started[-1]
    assert _step(off, "2026-12-02 12:20:20", seen, CALL, windows) == "keep"  # the call is back: the same recording goes on


def _broken(cfg: Config) -> None:
    cfg.path.write_text(cfg.path.read_text() + "\n[recorder\n")  # a typo while a meeting is being recorded


def test_discard_reaches_the_running_recorder_when_the_config_is_broken(cfg: Config, notices: list, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli

    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(cli, "_systemctl", lambda *parts: ran.append(parts))
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, CALL, [])
    pointer = recorder._point(cfg)  # the running recorder says where it keeps its files
    assert pointer is not None and recorder.running_folder() == recorder.staging(cfg)
    _broken(cfg)
    assert main(["--config", str(cfg.path), "--now", "2026-12-02T15:20", "record", "discard"]) == 0
    assert "Stopping and deleting" in capsys.readouterr().out and not ran  # the service is not stopped: that would file it
    assert _step(cfg, "2026-12-02 15:20:05", seen, CALL, []).startswith("discarded")
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)
    recorder._unpoint(pointer)
    assert recorder.running_folder() is None
    assert main(["--config", str(cfg.path), "record", "discard"]) == 0
    assert "No running recorder was found" in capsys.readouterr().out and not ran


def test_the_watcher_points_to_its_folder_only_while_it_runs(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    recorder.watch(cfg.path, clock=lambda: AT("2026-12-02 15:00"), run=_pactl({}), rounds=1, popen=FakeFfmpeg)
    assert recorder.running_folder() is None  # removed when it stopped


def test_zoom_calls_is_not_a_name_for_a_series(cfg: Config) -> None:
    text = cfg.path.read_text()
    first = text.index('name = "', text.index("[[series]]"))
    end = text.index('"', first + len('name = "'))
    cfg.path.write_text(text[:first] + 'name = "zoom Calls' + text[end:])
    with pytest.raises(ConfigError, match="Zoom calls"):
        config_module.load(cfg.path)


def test_every_call_does_not_record_the_rest_of_a_followed_meetings_call_as_a_call_of_its_own(cfg: Config, notices: list) -> None:
    cfg = _every_call(_recording_journal_club(cfg))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    assert "filed when the call is over" in _step(cfg, "2026-12-02 13:30", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 13:30")))  # 30 minutes over
    assert _step(cfg, "2026-12-02 13:30:10", seen, _in({1, 2}), []) == "wait"  # the same call goes on: not a call of its own
    assert _step(cfg, "2026-12-02 13:31", seen, None, []) == "wait"  # a dropout
    assert _step(cfg, "2026-12-02 13:31:10", seen, _in({1, 2}), []) == "wait"  # and the same call again
    assert _step(cfg, "2026-12-02 13:45", seen, _in({7, 8}), []).startswith("started call")  # a new call is one
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]  # the meeting's call is over


def test_a_series_already_followed_is_not_added_again_under_another_name(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    pipeline.run(cfg, AT("2026-12-02 08:00"), use_config_model=False, transcribe=fake_transcribe)
    from znote import cli

    lab = next(e for e in cli._events(cfg, AT("2026-12-02 08:05"), 35) if e.series_id == "AAMkDEMO-series-rivera-lab-meeting")  # pinned in the demo config
    args = ["--config", str(cfg.path), "--now", "2026-12-02T08:05", "series", "add", lab.short, "--name", "Lab again"]
    assert main(args) == 2 and "already followed as 'Rivera Lab Meeting'" in "".join(capsys.readouterr())
    assert main([*args[:-1], "Zoom Calls"]) == 2 and "Zoom calls" in "".join(capsys.readouterr())


# ---- round 30 --------------------------------------------------------------------------------


def test_a_slow_calendar_answer_never_keeps_the_recording_going_into_the_next_call(cfg: Config, notices: list) -> None:
    import threading

    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    answer = threading.Event()
    asked: list[str] = []

    def slow(_cfg: Config, window: Window) -> Window:
        asked.append(window.short)
        answer.wait(5)  # Outlook takes its time
        return window

    recheck = recorder.Asker(slow)
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), windows)
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:06"))
    assert _step(cfg, "2026-12-02 13:06", seen, _in({1, 2}), late, recheck=recheck) == "keep"  # the recheck is on its way, the check goes on
    assert _step(cfg, "2026-12-02 13:06:01", seen, _in({7, 8}), late, recheck=recheck).startswith("stopped")  # another call: stopped at once
    assert asked and not answer.is_set()  # while Outlook had not answered yet
    answer.set()


def test_the_asker_answers_once_its_answer_is_in() -> None:
    import time as clock

    window = _window()
    recheck = recorder.Asker(lambda _cfg, w: False)
    assert recheck(None, window) is recorder.ASKING  # type: ignore[arg-type]
    for _ in range(200):
        verdict = recheck(None, window)  # type: ignore[arg-type]
        if verdict is not recorder.ASKING:
            break
        clock.sleep(0.01)
    assert verdict is False  # canceled
    failing = recorder.Asker(lambda _cfg, w: 1 / 0)
    failing(None, window)  # type: ignore[arg-type]
    for _ in range(200):
        verdict = failing(None, window)  # type: ignore[arg-type]
        if verdict is not recorder.ASKING:
            break
        clock.sleep(0.01)
    assert verdict is None  # an answer that failed says nothing


def _crash_during_the_call(cfg: Config) -> list[Window]:
    """Journal Club recorded from noon, then the recorder went down at 12:30 while the call went on."""
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), windows)
    _age(seen.current.part, "2026-12-02 12:30")  # type: ignore[union-attr]
    return windows


def test_after_a_restart_during_the_call_a_discard_still_deletes_all_of_it(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = _crash_during_the_call(cfg)
    again = Watcher()
    recorder._recover(cfg, again, recorder.leftovers(cfg), AT("2026-12-02 12:31"))
    assert recorder.waiting(cfg) and not list(cfg.inbox.rglob("*.ogg"))  # the start of the call waits with it
    assert _step(cfg, "2026-12-02 12:31", again, _in({1, 2}), windows).startswith("started")  # the same call: recorded on
    recorder.request_stop(cfg, AT("2026-12-02 12:40"), discard_it=True)
    assert _step(cfg, "2026-12-02 12:40:05", again, _in({1, 2}), windows).startswith("discarded")
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def test_after_a_restart_in_another_call_the_old_part_is_filed(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = _crash_during_the_call(cfg)
    again = Watcher()
    recorder._recover(cfg, again, recorder.leftovers(cfg), AT("2026-12-02 12:31"))
    _step(cfg, "2026-12-02 12:31", again, _in({7, 8}), windows)  # new streams: the call before is over
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]


def test_a_discard_is_honored_after_more_than_a_day_offline(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    _crash_during_the_call(cfg)
    recorder.request_stop(cfg, AT("2026-12-02 12:30"), discard_it=True)
    recorder.watch(cfg.path, clock=lambda: AT("2026-12-05 09:00"), run=_pactl({}), rounds=1, popen=FakeFfmpeg)  # back on three days later
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def test_a_stop_holds_across_a_restart_of_the_recorder(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, _in({1, 2}), [])
    recorder.request_stop(cfg, AT("2026-12-02 15:10"))
    assert _step(cfg, "2026-12-02 15:10:05", seen, _in({1, 2}), []).startswith("stopped")
    again = Watcher(hold_call=recorder._held(cfg, AT("2026-12-02 15:11")))  # `znote record off`, then on, in the same call
    assert _step(cfg, "2026-12-02 15:11", again, _in({1, 2}), []) == "wait"
    _call_over(cfg, again, "2026-12-02 15:20", [])
    assert not recorder._held(cfg, AT("2026-12-02 15:21")) and _step(cfg, "2026-12-02 15:30", again, _in({5, 6}), []).startswith("started call")



# ---- round 31 --------------------------------------------------------------------------------


def test_a_discard_during_the_restart_also_keeps_the_rest_of_the_call_unrecorded(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, _in({1, 2}), [])
    _age(seen.current.part, "2026-12-02 15:20")  # type: ignore[union-attr]
    recorder.request_stop(cfg, AT("2026-12-02 15:20:10"), discard_it=True)  # while the recorder was down
    again = Watcher(hold_call=recorder._held(cfg, AT("2026-12-02 15:20:30")))
    recorder._recover(cfg, again, recorder.leftovers(cfg), AT("2026-12-02 15:20:30"))
    assert not recorder.leftovers(cfg) and not list(cfg.inbox.rglob("*.ogg"))
    assert _step(cfg, "2026-12-02 15:20:30", again, _in({1, 2}), []) == "wait"  # the same call: not recorded again


def test_a_paused_meeting_stays_unrecorded_across_a_restart(cfg: Config, notices: list) -> None:
    cfg = _every_call(_recording_journal_club(cfg))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)
    paused = config_module.load(cfg.path)
    assert "filed when the call is over" in _step(paused, "2026-12-02 12:20", seen, _in({1, 2}), due(paused, _rows(paused), AT("2026-12-02 12:20")))
    recorder.shut_down(paused, seen, AT("2026-12-02 12:21"), final=False)  # the recorder restarts
    again = Watcher(hold_call=recorder._held(paused, AT("2026-12-02 12:21")), meeting_call=recorder._held(paused, AT("2026-12-02 12:21"), "meeting-call"))
    recorder._recover(paused, again, recorder.leftovers(paused), AT("2026-12-02 12:21"))
    assert _step(paused, "2026-12-02 12:21:10", again, _in({1, 2}), []) == "wait"  # not a call of its own


def test_a_restart_during_a_private_call_keeps_all_of_it_discardable_in_one_note(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, _in({1, 2}), [])
    first = seen.current.window.short  # type: ignore[union-attr]
    _age(seen.current.part, "2026-12-02 15:20")  # type: ignore[union-attr]
    recorder.shut_down(cfg, seen, AT("2026-12-02 15:20"), final=False)  # a restart, not `znote record off`
    assert not list(cfg.inbox.rglob("*.ogg")) and len(recorder.leftovers(cfg)) == 1  # nothing filed: it waits
    again = Watcher(recorded=recorder.load_recorded(cfg, AT("2026-12-02 15:20:30")))
    recorder._recover(cfg, again, recorder.leftovers(cfg), AT("2026-12-02 15:20:30"))
    assert again.recorded == seen.recorded  # its 20 minutes are not counted twice
    assert _step(cfg, "2026-12-02 15:20:30", again, _in({1, 2}), []).startswith("started call")
    assert again.current is not None and again.current.window.short == first  # the same call goes on in the same note
    _call_over(cfg, again, "2026-12-02 15:40", [])
    assert len([p for p in cfg.inbox.iterdir() if "Zoom call" in p.name]) == 1  # one call, one folder, one note
    assert len(list(_call_folder(cfg).glob("*.ogg"))) == 2


def test_after_a_restart_a_discard_deletes_the_whole_private_call(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, _in({1, 2}), [])
    _age(seen.current.part, "2026-12-02 15:20")  # type: ignore[union-attr]
    recorder.shut_down(cfg, seen, AT("2026-12-02 15:20"), final=False)
    again = Watcher()
    recorder._recover(cfg, again, recorder.leftovers(cfg), AT("2026-12-02 15:20:30"))
    _step(cfg, "2026-12-02 15:20:30", again, _in({1, 2}), [])
    recorder.request_stop(cfg, AT("2026-12-02 15:30"), discard_it=True)
    assert _step(cfg, "2026-12-02 15:30:05", again, _in({1, 2}), []).startswith("discarded")
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def test_record_off_files_what_the_recorder_has(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    _age(seen.current.part, "2026-12-02 12:30")  # type: ignore[union-attr]
    recorder.shut_down(cfg, seen, AT("2026-12-02 12:30"), final=False)  # the recorder went down in the call

    def off_meanwhile(command: list[str]) -> str:
        recorder.turn_off(recorder.staging(cfg))  # `znote record off` while it checks
        return ""

    recorder.watch(cfg.path, clock=lambda: AT("2026-12-02 12:31"), run=off_meanwhile, rounds=1, popen=FakeFfmpeg)
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]
    assert not recorder.leftovers(cfg) and not (recorder.staging(cfg) / "off").exists()


# ---- round 32 --------------------------------------------------------------------------------


def test_a_meeting_paused_during_a_restart_leaves_the_rest_of_its_call_unrecorded(cfg: Config, notices: list) -> None:
    cfg = _every_call(_recording_journal_club(cfg))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    _age(seen.current.part, "2026-12-02 12:20")  # type: ignore[union-attr]
    recorder.shut_down(cfg, seen, AT("2026-12-02 12:20"), final=False)  # the recorder restarts
    config_module.set_series_key(cfg.path, "Journal Club", "enabled", False)  # paused meanwhile
    paused = config_module.load(cfg.path)
    again = Watcher()
    recorder._recover(paused, again, recorder.leftovers(paused), AT("2026-12-02 12:20:30"))
    assert _step(paused, "2026-12-02 12:20:30", again, _in({1, 2}), due(paused, _rows(paused), AT("2026-12-02 12:20:30"))) == "wait"
    assert recorder._held(paused, AT("2026-12-02 12:20:40"), "meeting-call")  # also across another restart


def test_the_same_call_back_after_a_dropout_past_the_end_goes_on_in_a_new_file(cfg: Config, notices: list) -> None:
    cfg = _recording_journal_club(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:10"))
    assert _step(cfg, "2026-12-02 13:10", seen, None, late).startswith("stopped")  # a dropout in the overrun
    assert _step(cfg, "2026-12-02 13:10:10", seen, _in({1, 2}), late).startswith("started")  # the same streams: the same meeting goes on
    _call_over(cfg, seen, "2026-12-02 13:20", late)
    assert sorted(p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")) == ["znote recording 12.01.00.ogg", "znote recording 13.10.10.ogg"]


def test_another_call_after_a_dropout_past_the_end_is_not_the_meeting(cfg: Config, notices: list) -> None:
    cfg = _every_call(_recording_journal_club(cfg))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:10"))
    _step(cfg, "2026-12-02 13:10", seen, None, late)
    assert _step(cfg, "2026-12-02 13:10:10", seen, _in({7, 8}), late).startswith("started call")  # new streams: a call of its own
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"]


def test_the_same_call_back_after_a_dropout_keeps_one_note(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, _in({1, 2}), [])
    assert _step(cfg, "2026-12-02 15:20", seen, None, []).startswith("stopped")
    assert _step(cfg, "2026-12-02 15:20:10", seen, _in({1, 2}), []).startswith("started call")
    _call_over(cfg, seen, "2026-12-02 15:40", [])
    assert len(list(_call_folder(cfg).glob("*.ogg"))) == 2  # one call, one folder, one note


def test_record_off_files_what_a_recorder_that_was_not_running_left(cfg: Config, notices: list, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli

    class Done:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: Done)
    cfg = _recording_journal_club(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    _age(seen.current.part, "2026-12-02 12:30")  # type: ignore[union-attr]
    recorder.shut_down(cfg, seen, AT("2026-12-02 12:30"), final=False)  # stopped between two runs
    assert main(["--config", str(cfg.path), "--now", "2026-12-02T12:35", "record", "off"]) == 0
    assert "What it had recorded is filed" in capsys.readouterr().out
    assert [p.name for p in demo.journal_club_folder(cfg).glob("*.ogg")] == ["znote recording 12.01.00.ogg"] and not recorder.leftovers(cfg)


# ---- round 33 --------------------------------------------------------------------------------


def test_after_record_off_a_different_call_is_recorded_when_the_recorder_is_on_again(cfg: Config, notices: list, monkeypatch: pytest.MonkeyPatch) -> None:
    from znote import cli

    class Done:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(cli, "_systemctl", lambda *parts: Done)
    cfg = _every_call(_recording_journal_club(cfg))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    _age(seen.current.part, "2026-12-02 12:30")  # type: ignore[union-attr]
    recorder.shut_down(cfg, seen, AT("2026-12-02 12:30"), final=False)  # stopped between two runs
    assert main(["--config", str(cfg.path), "--now", "2026-12-02T12:35", "record", "off"]) == 0  # files the meeting's part
    recorder.watch(cfg.path, clock=lambda: AT("2026-12-02 15:00"), run=_pactl({**DEVICES, "sink-inputs": PLAYING, "source-outputs": HEARING}), rounds=1, popen=FakeFfmpeg)
    staged = [json.loads(recorder._sidecar(part).read_text()) for part in recorder.leftovers(cfg)]
    assert [about["series"] for about in staged] == [pipeline.CALLS]  # on again in another call (streams 57 and 70): recorded


def test_with_every_call_ffmpeg_that_keeps_failing_is_tried_three_times_in_a_call(cfg: Config, notices: list) -> None:
    class Broken(FakeFfmpeg):
        def __init__(self, args: list[str], **kw: object) -> None:
            super().__init__(args, **kw)
            Path(args[-1]).write_bytes(b"")
            self.returncode = 1

    cfg = _every_call(cfg)
    seen, start = Watcher(), AT("2026-12-02 15:00")
    said = []
    for i in range(6):
        later = start + timedelta(seconds=10 * i)
        said.append(recorder.step(cfg, later, seen, _in({1, 2}), [], later, popen=Broken))
    assert [w.split()[0] for w in said[:6]] == ["started", "ffmpeg", "started", "ffmpeg", "started", "gave"]
    assert len({w.split()[-1] for w in said if w.startswith("gave") or w.startswith("ffmpeg")}) == 1  # one call, one ID
    assert recorder.step(cfg, start + timedelta(seconds=70), seen, _in({1, 2}), [], start, popen=Broken) == "wait"  # not tried again
    assert sum(1 for title, _ in notices if title == "znote is recording this Zoom call") == 1  # one start notice
    assert recorder.step(cfg, start + timedelta(seconds=80), seen, _in({7, 8}), [], start, popen=FakeFfmpeg).startswith("started call")  # a new call is


# ---- round 35 --------------------------------------------------------------------------------


def test_a_start_waits_for_the_calendar_and_uses_the_call_as_it_is_then(cfg: Config, notices: list) -> None:
    import threading

    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    answer = threading.Event()

    def slow(_cfg: Config, window: Window) -> Window:
        answer.wait(5)  # Outlook takes its time
        return window

    ask = recorder.Asker(slow)
    seen = Watcher()
    assert _step(cfg, "2026-12-02 12:01", seen, CALL, windows, recheck=ask).startswith("asking the calendar")  # nothing starts yet
    assert seen.current is None
    answer.set()
    for _ in range(200):  # the answer comes in
        if ask.answers:
            break
        import time

        time.sleep(0.01)
    assert _step(cfg, "2026-12-02 12:01:10", seen, None, windows, recheck=ask) == "wait"  # you left meanwhile: no start
    assert seen.current is None and not recorder.leftovers(cfg)


# ---- round 36 --------------------------------------------------------------------------------


def test_a_recording_waits_for_a_calendar_reading_after_the_meeting(cfg: Config, notices: list, model: FakeModel, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _recording_journal_club(cfg)  # the calendar was read at 8:00
    seen = Watcher()
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    _step(cfg, "2026-12-02 13:02", seen, None, windows)
    _call_over(cfg, seen, "2026-12-02 13:02:10", windows)
    for path in demo.journal_club_folder(cfg).glob("*.ogg"):
        _age(path, "2026-12-02 13:03")
    with State(cfg.state_dir) as state:
        state.put("calendar_synced_utc", iso(AT("2026-12-02 12:30")))  # read before the end, while it was on
    unread = pipeline.Report()
    with State(cfg.state_dir) as state:  # a pass that did not read the calendar again (it was fresh)
        pipeline.collect(cfg, state, AT("2026-12-02 13:30"), unread)
        pipeline.process_all(cfg, state, AT("2026-12-02 13:30"), unread, model, fake_transcribe)
    row = next(r for r in _rows(cfg) if r["series"] == "Journal Club" and r["start_utc"].startswith("2026-12-02"))
    assert row["state"] != "done" and row["detail"] == pipeline.AFTER_THE_END  # not transcribed on an old reading
    pipeline.run(cfg, AT("2026-12-02 13:35"), model=model, use_config_model=False, transcribe=fake_transcribe)  # reads the calendar after the end
    row = next(r for r in _rows(cfg) if r["series"] == "Journal Club" and r["start_utc"].startswith("2026-12-02"))
    assert row["state"] == "done"


# ---- round 37 --------------------------------------------------------------------------------


def _journal_row(cfg: Config) -> dict:
    return next(r for r in _rows(cfg) if r["series"] == "Journal Club" and r["start_utc"].startswith("2026-12-02"))


def test_a_cancellation_the_recorder_saw_in_the_overrun_holds_back_the_note(cfg: Config, notices: list, model: FakeModel) -> None:
    cfg = _recording_journal_club(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, due(cfg, _rows(cfg), AT("2026-12-02 12:01")))
    late = due(cfg, _rows(cfg), AT("2026-12-02 13:06"))
    with State(cfg.state_dir) as state:
        state.put("calendar_synced_utc", iso(AT("2026-12-02 13:04")))  # read after the end: still accepted then
    assert _step(cfg, "2026-12-02 13:06", seen, CALL, late, check=lambda *_: False).startswith("stopped")  # canceled in the overrun
    _call_over(cfg, seen, "2026-12-02 13:07", late)
    for path in demo.journal_club_folder(cfg).glob("*.ogg"):
        _age(path, "2026-12-02 13:08")
    with State(cfg.state_dir) as state:  # a pass that did not read the calendar again
        report = pipeline.Report()
        pipeline.collect(cfg, state, AT("2026-12-02 13:20"), report)
        pipeline.process_all(cfg, state, AT("2026-12-02 13:20"), report, model, fake_transcribe)
    assert _journal_row(cfg)["state"] != "done" and _journal_row(cfg)["detail"] == pipeline.AFTER_THE_END
    with State(cfg.state_dir) as state:
        assert pipeline._recorder_news(cfg, state.get("calendar_synced_utc"))  # so the next pass reads it again
    pipeline.run(cfg, AT("2026-12-02 13:25"), model=model, use_config_model=False, transcribe=fake_transcribe)
    assert _journal_row(cfg)["state"] == "done"  # the reading after it still has the meeting on: the note is made


def test_with_every_call_a_meeting_you_stopped_is_not_recorded_as_a_call_of_its_own(cfg: Config, notices: list) -> None:
    cfg = _every_call(_recording_journal_club(cfg))
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, _in({1, 2}), windows)
    recorder.request_stop(cfg, AT("2026-12-02 12:10"))
    assert _step(cfg, "2026-12-02 12:10:05", seen, _in({1, 2}), windows).startswith("stopped")
    _call_over(cfg, seen, "2026-12-02 12:20", windows)  # you left for a while
    assert _step(cfg, "2026-12-02 12:30", seen, _in({7, 8}), windows) == "wait"  # and joined the same meeting again


def test_ffmpeg_ending_in_a_dropout_keeps_the_same_call_in_its_note(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 15:00", seen, _in({1, 2}), [])
    first = seen.current.window.short  # type: ignore[union-attr]
    seen.current.process.returncode = 1  # type: ignore[union-attr]  # ffmpeg ends while Zoom's audio is gone
    assert _step(cfg, "2026-12-02 15:10", seen, None, []).startswith("ffmpeg ended")
    assert _step(cfg, "2026-12-02 15:10:10", seen, _in({1, 2}), []).startswith("started call")  # the same streams back
    assert seen.current is not None and seen.current.window.short == first


# ---- round 38 --------------------------------------------------------------------------------


def test_a_discard_reaches_the_call_also_when_the_new_file_could_not_start(cfg: Config, notices: list) -> None:
    class Broken(FakeFfmpeg):
        def __init__(self, args: list[str], **kw: object) -> None:
            super().__init__(args, **kw)
            Path(args[-1]).write_bytes(b"")
            self.returncode = 1  # the new headset cannot be opened

    cfg = _recording_journal_club(cfg)
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    headset = Call(speaker="bluez_output.headset.monitor", microphone="bluez_input.headset")
    seen = Watcher()
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    assert recorder.step(cfg, AT("2026-12-02 12:20"), seen, headset, windows, AT("2026-12-02 12:20"), popen=Broken).startswith("devices changed")
    assert _step(cfg, "2026-12-02 12:20:10", seen, headset, windows).startswith("ffmpeg ended")
    assert recorder.request_stop(cfg, AT("2026-12-02 12:20:15"), discard_it=True) == "Journal Club"
    assert _step(cfg, "2026-12-02 12:20:20", seen, headset, windows).startswith("discarded")
    _call_over(cfg, seen, "2026-12-02 12:30", windows)
    assert not list(cfg.inbox.rglob("*.ogg")) and not recorder.leftovers(cfg)


def test_after_a_weekend_offline_the_reading_reaches_back_and_a_removed_meeting_is_not_transcribed(cfg: Config, notices: list, model: FakeModel) -> None:
    import re

    cfg.path.write_text(re.sub(r"(?m)^lookback_days = \d+", "lookback_days = 0", cfg.path.read_text()))
    cfg = _recording_journal_club(config_module.load(cfg.path))
    seen = Watcher()
    windows = due(cfg, _rows(cfg), AT("2026-12-02 12:01"))
    _step(cfg, "2026-12-02 12:01", seen, CALL, windows)
    _step(cfg, "2026-12-02 13:02", seen, None, windows)
    _call_over(cfg, seen, "2026-12-02 13:02:10", windows)
    for path in demo.journal_club_folder(cfg).glob("*.ogg"):
        _age(path, "2026-12-02 13:03")
    with State(cfg.state_dir) as state:  # the laptop was closed before a reading after the end: the file is only collected
        pipeline.collect(cfg, state, AT("2026-12-02 13:05"), pipeline.Report())
    journal = _journal_row(cfg)
    fixture = Path(cfg.path).parent / "calendar.json"
    raw = json.loads(fixture.read_text())
    raw["value"] = [e for e in raw["value"] if not (e.get("subject", "").startswith("Journal Club") and e["start"]["dateTime"].startswith("2026-12-02"))]
    fixture.write_text(json.dumps(raw))  # the organizer deleted it meanwhile
    asked: list[tuple] = []

    def fetch(_cfg: Config, start, end) -> list:
        asked.append((start, end))
        return pipeline.fetch_calendar(_cfg, start, end)

    pipeline.run(cfg, AT("2026-12-05 09:00"), model=model, use_config_model=False, transcribe=fake_transcribe, fetch=fetch)  # back three days later
    assert asked and asked[0][0] <= from_iso(journal["start_utc"])  # the reading reaches back to the recorded meeting
    after = _journal_row(cfg)
    assert after["cal_status"] == "removed" and after["state"] != "done" and not after["note_path"]  # not transcribed

# ---- round 41 --------------------------------------------------------------------------------


def test_a_call_handed_to_a_meeting_that_does_not_start_stays_in_one_note(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    _step(cfg, "2026-12-02 11:40", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 11:40")))
    assert _step(cfg, "2026-12-02 12:00", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:00"))).startswith("handed over")
    refused = _step(cfg, "2026-12-02 12:00:10", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:00:10")), check=lambda *_: False)
    assert refused.startswith("not on the calendar")  # the meeting was declined meanwhile
    assert _step(cfg, "2026-12-02 12:00:20", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:00:20"))).startswith("started call")
    _call_over(cfg, seen, "2026-12-02 12:30", [])
    assert len([p for p in cfg.inbox.iterdir() if "Zoom call" in p.name]) == 1  # one call, one note


# ---- round 42 --------------------------------------------------------------------------------


def test_a_call_of_its_own_back_after_a_dropout_is_not_taken_by_a_meeting_before_its_start(cfg: Config, notices: list) -> None:
    cfg = _every_call(cfg)
    seen = Watcher()
    assert _step(cfg, "2026-12-02 11:45", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 11:45"))).startswith("started call")
    first = seen.current.window.short  # type: ignore[union-attr]
    assert _step(cfg, "2026-12-02 11:52", seen, None, due(cfg, _rows(cfg), AT("2026-12-02 11:52"))).startswith("stopped")  # a dropout
    back = _step(cfg, "2026-12-02 11:52:10", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 11:52:10")))
    assert back.startswith("started call") and seen.current.window.short == first  # type: ignore[union-attr]  # not Journal Club, ten minutes early
    assert _step(cfg, "2026-12-02 12:00", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:00"))).startswith("handed over")  # from its start
    assert _step(cfg, "2026-12-02 12:00:10", seen, _in({1, 2}), due(cfg, _rows(cfg), AT("2026-12-02 12:00:10"))).startswith("started")
    assert seen.current.window.series == "Journal Club"  # type: ignore[union-attr]


# ---- round 43 --------------------------------------------------------------------------------


def test_a_call_is_handed_to_a_postponed_meeting_only_at_its_new_start(cfg: Config, notices: list) -> None:
    from dataclasses import replace

    cfg = _every_call(cfg)
    read = AT("2026-12-02 08:00")  # the pipeline read the calendar this morning: Journal Club at noon

    def at(when: str, call: Call | None, check=None) -> str:
        now = AT(when)
        windows = due(cfg, _rows(cfg), now)
        extra = {"check": check} if check else {}
        return recorder.step(cfg, now, seen, call, windows, read, popen=FakeFfmpeg, **extra)

    later = lambda _cfg, w: replace(w, start=AT("2026-12-02 12:05"), end=AT("2026-12-02 13:05"))  # noqa: E731  Outlook: moved to 12:05
    seen = Watcher()
    assert at("2026-12-02 11:40", _in({1, 2})).startswith("started call")
    call_note = seen.current.window.short  # type: ignore[union-attr]
    assert at("2026-12-02 12:00", _in({1, 2})).startswith("handed over")  # at the time the pipeline last read
    assert at("2026-12-02 12:00:10", _in({1, 2}), later).startswith("started call")  # the calendar says 12:05 now
    assert seen.current.window.short == call_note  # type: ignore[union-attr]  # the call goes on in its own note
    assert at("2026-12-02 12:02", _in({1, 2}), later) == "keep"
    assert at("2026-12-02 12:05", _in({1, 2}), later).startswith("handed over")  # its new start
    assert at("2026-12-02 12:05:10", _in({1, 2}), later).startswith("started")
    assert seen.current.window.series == "Journal Club" and seen.current.window.start == AT("2026-12-02 12:05")  # type: ignore[union-attr]
