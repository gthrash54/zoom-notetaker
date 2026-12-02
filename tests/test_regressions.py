"""One test per problem found in review. Each failed before its fix."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import FakeModel, fake_transcribe, note_text, rows, run_at
from znote import config as config_module
from znote import demo, graph, note, pipeline
from znote.cli import main, render_service
from znote.config import Config, ConfigError
from znote.events import match_series, parse_event
from znote.state import State
from znote.summarize import Ollama, names_as_doer, said_in_order, verify
from znote.text import inert, redact
from znote.transcript import Line, Transcript
from znote.whisper import Unavailable

LAB = ("Rivera Lab Meeting", "11-30 10:00")
ONE = ("Rivera 1:1", "11-30 11:00")
JOURNAL = ("Journal Club", "12-02 12:00")

# ---- redaction -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dirty, secret",
    [
        ("The passcode is abc.", "abc"),  # shorter than four characters
        ("passcode: 7", "7"),
        ("Dial in with 91234567890 if the link fails", "91234567890"),  # a meeting ID with no label
        ("Use 912 3456 7890 to join", "912 3456 7890"),
        ("ID 912-345-6789.", "912-345-6789"),
    ],
)
def test_short_passcodes_and_bare_meeting_ids_are_removed(dirty: str, secret: str) -> None:
    assert secret not in redact(dirty)


@pytest.mark.parametrize(
    "ordinary",
    [
        "The folder is password-protected.",
        "2026-11-30 10.01.12 Dana Rivera's Zoom Meeting",
        "audio1631313039.m4a",
        "Accuracy went from 70 to 82 percent in 1200 trials.",
        "We recorded 0.123456789 volts on channel 12.",
        "GMT20261203-150130_Recording.transcript.vtt",
    ],
)
def test_ordinary_text_is_not_redacted(ordinary: str) -> None:
    assert redact(ordinary) == ordinary


@pytest.mark.parametrize("hostile", ["https:https:////evil.example/x", "hthttps://tps://evil.example", "obsidian:obsidian:////open?vault=x", "file:///etc/passwd"])
def test_a_link_cannot_survive_by_nesting_its_scheme(hostile: str) -> None:
    assert "://" not in inert(hostile)


def test_a_passcode_in_a_calendar_subject_is_not_stored(root: Path, cfg: Config, model: FakeModel) -> None:
    calendar = demo.calendar(1)
    for event in calendar["value"]:
        if event["subject"] == "Journal Club":
            event["subject"] = "Journal Club (Passcode: 424242)"
            event["organizer"]["emailAddress"]["name"] = "Elena https://example.zoom.us/j/91234567890"
    (root / "calendar.json").write_text(json.dumps(calendar))
    (root / "config.toml").write_text((root / "config.toml").read_text().replace('subject = "Journal Club"', 'subject = "Journal Club (Passcode: 424242)"'))
    cfg = config_module.load(root / "config.toml")
    event = parse_event(next(e for e in calendar["value"] if e["subject"].startswith("Journal Club")), "salt")
    assert "424242" not in event.subject and match_series(event, cfg.series).name == "Journal Club"

    run_at(cfg, "2026-12-02 13:30", model)
    assert rows(cfg)[JOURNAL]["state"] == "waiting"
    everything = b"".join(p.read_bytes() for p in list(cfg.state_dir.rglob("*")) + list(cfg.notes_dir.rglob("*")) + list(cfg.inbox.rglob("*")) if p.is_file())
    names = " ".join(str(p) for p in list(cfg.inbox.rglob("*")) + list(cfg.notes_dir.rglob("*")))
    assert b"424242" not in everything and b"zoom.us" not in everything and "424242" not in names


# ---- whose task, which date, which number ----------------------------------------------------


def _check(lines: list[tuple[str, str]], actions: list[dict] | None = None, **lists: list[dict]) -> dict:
    transcript = Transcript(tuple(Line(float(i * 5), speaker, text) for i, (speaker, text) in enumerate(lines)))
    raw = {"summary": [], "decisions": [], "action_items": actions or [], "deadlines": [], "open_questions": [], "feedback": [], "ideas": [], "papers": [], **lists}
    return verify(raw, transcript, 0, len(lines) - 1, ("Jamie",))


def test_being_mentioned_nearby_does_not_make_a_task_yours() -> None:
    out = _check(
        [("Priya", "I will order the electrodes."), ("Dana", "Jamie is on vacation."), ("Priya", "Priya will send Jamie the data on Monday.")],
        actions=[{"owner": "Jamie", "task": "order the electrodes", "due": "", "line": 0}, {"owner": "Jamie", "task": "send the data", "due": "Monday", "line": 2}],
    )
    assert [(a.mine, a.owner) for a in out["actions"]] == [(False, ""), (False, "")]


@pytest.mark.parametrize(
    "sentence, expected",
    [
        ("Jamie, can you send the slides?", True),
        ("Okay, Jamie, please send me the draft by Thursday.", True),
        ("For January, Jamie will present the next paper.", True),
        ("Can Jamie take that?", True),
        ("Let's ask Jamie to check the stats.", True),
        ("Priya and Jamie will draft it.", True),
        ("Priya will send Jamie the data.", False),
        ("Jamie is on vacation.", False),
        ("I talked with Jamie about it.", False),
        ("Jaime will present next week.", False),  # a different person
        ("Jamieson will present next week.", False),
    ],
)
def test_the_sentence_must_address_you_or_name_you_as_the_doer(sentence: str, expected: bool) -> None:
    assert names_as_doer(sentence, ("Jamie",)) is expected


def test_your_name_in_a_short_sentence_right_before_counts() -> None:
    named = _check([("Dana", "Jamie, quick thing. Can you send the slides to the committee?")], actions=[{"owner": "Jamie", "task": "send the slides to the committee", "due": "", "line": 0}])
    assert named["actions"][0].mine
    spoken = _check([("", "Jamie."), ("", "Can you send the slides to the committee?")], actions=[{"owner": "Jamie", "task": "send the slides to the committee", "due": "", "line": 1}])
    assert spoken["actions"][0].mine  # audio transcribed here: no speaker names, one sentence per line
    far = _check([("", "Jamie had a good point earlier about the reviewers and their comments."), ("", "Can you send the slides to the committee?")], actions=[{"owner": "Jamie", "task": "send the slides to the committee", "due": "", "line": 1}])
    assert not far["actions"][0].mine


def test_a_due_date_must_be_said_as_that_phrase() -> None:
    assert said_in_order("by Friday", "Can you send it by Friday?")
    assert said_in_order("December 15", "Abstracts are due December fifteenth.")
    assert not said_in_order("by Friday", "I will submit the report after Friday.")
    assert not said_in_order("end of month", "by the end of the month")
    out = _check([("Jamie", "I will submit the report after Friday.")], actions=[{"owner": "Jamie", "task": "submit the report", "due": "by Friday", "line": 0}])
    assert (out["actions"][0].mine, out["actions"][0].due) == (True, "")


def test_numbers_and_tool_names_get_nothing_that_was_not_said() -> None:
    out = _check(
        [("Ana", "We should order electrodes."), ("Ana", "We used Kilosort."), ("Ben", "We ran two controls.")],
        decisions=[{"text": "Order two electrodes", "line": 0}],
        papers=[{"text": "Kilosort 2", "line": 1}, {"text": "Kilosort", "line": 1}],
    )
    assert out["decisions"] == [] and [p.text for p in out["papers"]] == ["Kilosort"]
    assert out["unverified"] == ["Order two electrodes", "Kilosort 2"]


# ---- the local model connection ----------------------------------------------------------------


class _Recorder(ThreadingHTTPServer):
    def __init__(self, status: int = 200, location: str = "") -> None:
        super().__init__(("127.0.0.1", 0), _RecorderHandler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.status, self.location, self.hits = status, location, []
        threading.Thread(target=self.serve_forever, daemon=True).start()


class _RecorderHandler(BaseHTTPRequestHandler):
    server: _Recorder

    def log_message(self, *args: object) -> None:
        return

    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self.server.hits.append((self.command, self.path, self.rfile.read(length).decode(), self.headers.get("Authorization")))
        self.send_response(self.server.status)
        if self.server.location:
            self.send_header("Location", self.server.location)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"models": [{"name": "m"}], "message": {"content": "{}"}, "value": []}).encode())

    do_GET = do_POST = _answer  # noqa: N815


def test_meeting_text_does_not_go_through_a_proxy_or_follow_a_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    proxy, server, elsewhere = _Recorder(), _Recorder(), _Recorder()
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy.url)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    model = Ollama(server.url, "m", autostart=False)
    model.ready()
    model.ask("system", "the meeting text")
    assert proxy.hits == [] and any("the meeting text" in body for _, _, body, _ in server.hits)

    redirecting = _Recorder(status=307, location=elsewhere.url + "/api/chat")
    with pytest.raises((Unavailable, RuntimeError)):
        Ollama(redirecting.url, "m", autostart=False).ask("system", "the meeting text")
    assert elsewhere.hits == []
    for item in (proxy, server, elsewhere, redirecting):
        item.shutdown()


# ---- Microsoft Graph ---------------------------------------------------------------------------


def _graph_cfg(root: Path, base: str) -> Config:
    text = (root / "config.toml").read_text().replace('source = "fixture"', 'source = "graph"')
    head, tail = text.split("[[series]]", 1)
    (root / "config.toml").write_text(f'{head}[graph]\ntenant = "tenant-a"\nclient_id = "client-1"\nlogin_base = "{base}"\napi_base = "{base}/v1.0"\n\n[[series]]{tail}')
    return config_module.load(root / "config.toml")


def test_the_token_is_not_sent_to_another_server_for_the_next_page(root: Path, cfg: Config) -> None:
    other = _Recorder()

    class Paging(_RecorderHandler):
        def _answer(self) -> None:
            self.server.hits.append((self.command, self.path, "", self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"value": [], "@odata.nextLink": other.url + "/v1.0/me/calendarView?page=2"}).encode())

        do_GET = _answer  # noqa: N815

    first = ThreadingHTTPServer(("127.0.0.1", 0), Paging)
    first.hits = []  # type: ignore[attr-defined]
    threading.Thread(target=first.serve_forever, daemon=True).start()
    live = _graph_cfg(root, f"http://127.0.0.1:{first.server_port}")
    with pytest.raises(graph.GraphError, match="another server"):
        graph.calendar_view(live, "secret-token", demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00"))
    assert other.hits == []
    first.shutdown()
    other.shutdown()


def test_a_calendar_page_without_an_event_list_changes_nothing(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 08:00", model)
    assert rows(cfg)[JOURNAL]["cal_status"] == "accepted"

    class Empty(_RecorderHandler):
        def _answer(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = _answer  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), Empty)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    live = _graph_cfg(root, f"http://127.0.0.1:{server.server_port}")
    with pytest.raises(graph.GraphError, match="no event list"):
        graph.calendar_view(live, "t", demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00"))
    report = pipeline.run(live, demo.local("2026-12-01 08:00"), model=model, use_config_model=False, transcribe=fake_transcribe, force_calendar=True, fetch=lambda c, a, b: graph.calendar_view(c, "t", a, b))
    assert any("Calendar not read" in line for line in report.lines)
    assert all(row["cal_status"] != "removed" for row in rows(live).values())  # nothing looks deleted
    server.shutdown()


def test_a_saved_sign_in_is_tied_to_its_tenant_and_server(root: Path, cfg: Config) -> None:
    live = _graph_cfg(root, "http://127.0.0.1:9")
    graph._save_token(live, {"refresh_token": "rt-1"})
    assert graph.signed_in_scope(live) == "Calendars.ReadBasic"
    for old, new in (('tenant = "tenant-a"', 'tenant = "tenant-b"'), ('login_base = "http://127.0.0.1:9"', 'login_base = "http://127.0.0.1:10"')):
        (root / "config.toml").write_text((root / "config.toml").read_text().replace(old, new))
        moved = config_module.load(root / "config.toml")
        assert graph.signed_in_scope(moved) is None
        with pytest.raises(graph.SignInNeeded, match="Not signed in"):
            graph.access_token(moved)  # the token is not sent to the new tenant or server


def test_error_text_from_the_server_cannot_carry_a_token() -> None:
    shown = graph._token_error({"error": "invalid_grant", "error_description": "AADSTS70000: refresh_token=0.AXoAabcdefghijklmnopqrstuvwxyz0123456789ABCDEFGH was revoked. Trace ID: 1234"})
    assert "abcdefghijklmnop" not in shown and "Trace ID" not in shown and shown.startswith("invalid_grant: AADSTS70000")


# ---- the pipeline ------------------------------------------------------------------------------


def test_one_bad_recording_does_not_stop_the_other_meetings(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    calls: list[int] = []

    def broken(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        calls.append(1)
        raise RuntimeError("ffmpeg could not read audio2222222222.m4a")

    report = run_at(cfg, "2026-11-30 11:55", model, transcribe=broken)
    assert rows(cfg)[LAB]["state"] == "done"  # the meeting after the bad one in the list was still processed
    one = rows(cfg)[ONE]
    assert (one["state"], one["detail"]) == ("failed", "RuntimeError: ffmpeg could not read audio2222222222.m4a")
    assert report.failures == 1 and "Could not process this meeting's material" in note_text(one)
    assert "Could not process this meeting's material" in demo.status_text(cfg, demo.local("2026-11-30 11:55"))

    quiet = run_at(cfg, "2026-11-30 12:00", model, transcribe=broken)
    assert (quiet.lines, quiet.failures, len(calls)) == ([], 0, 1)  # no retry and no second alert within the hour
    run_at(cfg, "2026-11-30 13:00", model, transcribe=broken)
    assert len(calls) == 2  # tried again after an hour
    run_at(cfg, "2026-11-30 14:05", model)
    assert rows(cfg)[ONE]["state"] == "done"  # and it recovers by itself once the file can be read


def test_run_exits_with_an_error_once_for_a_new_failure(root: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    demo.add_monday_recordings(root)

    def broken(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(pipeline, "make_model", lambda cfg: FakeModel())
    monkeypatch.setattr(pipeline.run, "__kwdefaults__", {**pipeline.run.__kwdefaults__, "transcribe": broken})
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T11:55", "run"]) == 1
    assert "could not be processed (RuntimeError: unreadable)" in capsys.readouterr().out
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:00", "run"]) == 0


def test_a_summary_is_finished_from_the_saved_transcript_after_the_recording_is_gone(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    model.crash = True
    with pytest.raises(KeyboardInterrupt):
        run_at(cfg, "2026-11-30 11:55", model)
    for folder in (root / "Zoom").iterdir():
        for file in folder.iterdir():
            file.unlink()  # you tidy up the recordings before the next pass
    model.crash = False
    run_at(cfg, "2026-11-30 12:00", model)
    assert rows(cfg)[LAB]["state"] == "done" and "journal club to Wednesdays" in note_text(rows(cfg)[LAB])


def test_a_recording_waits_for_its_own_meeting_instead_of_the_one_before(root: Path, cfg: Config, model: FakeModel) -> None:
    config_module.set_series_key(cfg.path, "Rivera 1:1", "enabled", False)
    demo.add_monday_recordings(root)
    run_at(config_module.load(cfg.path), "2026-11-30 11:55", model)
    with State(cfg.state_dir, lock=False) as state:  # the 11:02 recording started after lab meeting ended: not filed under it
        assert [(m["kind"], m["status"]) for m in state.all_materials()] == [("transcript", "matched"), ("audio", "extra")]
    assert "Spring Symposium" not in note_text(rows(cfg)[LAB])
    assert "may be another part of Rivera Lab Meeting" in demo.status_text(cfg, demo.local("2026-11-30 11:55"))  # offered, since it began two minutes after

    config_module.set_series_key(cfg.path, "Rivera 1:1", "enabled", True)
    run_at(config_module.load(cfg.path), "2026-11-30 12:00", model, force_calendar=True)
    assert rows(cfg)[ONE]["state"] == "done" and "Spring Symposium" in note_text(rows(cfg)[ONE])


def test_assign_moves_the_material_and_resets_the_meeting_it_came_from(root: Path, cfg: Config, model: FakeModel, capsys: pytest.CaptureFixture) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    lab, one = rows(cfg)[LAB], rows(cfg)[ONE]
    assert "journal club to Wednesdays" in note_text(lab)
    transcript_file = root / "Zoom" / "2026-11-30 10.01.12 Dana Rivera's Zoom Meeting" / "meeting_saved_closed_caption.txt"

    # Pretend the match was wrong: hand the file itself (not its folder) to the 1:1.
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:00", "assign", str(transcript_file), one["short"]]) == 0
    assert "Taken away from Rivera Lab Meeting" in capsys.readouterr().out
    run_at(cfg, "2026-11-30 12:05", model)
    with State(cfg.state_dir, lock=False) as state:
        assert len([m for m in state.all_materials() if "10.01.12" in m["path"]]) == 1  # moved, not copied
    lab = rows(cfg)[LAB]
    assert lab["state"] == "waiting" and "journal club to Wednesdays" not in note_text(lab)
    assert "**Status:** Waiting for host material" in note_text(lab)


def test_a_note_you_just_changed_is_left_alone_until_the_next_pass(root: Path, cfg: Config, model: FakeModel) -> None:
    (root / "config.toml").write_text((root / "config.toml").read_text().replace("quiet_seconds = 0", "quiet_seconds = 30"))
    cfg = config_module.load(root / "config.toml")
    run_at(cfg, "2026-12-02 13:30", model)
    path = Path(rows(cfg)[JOURNAL]["note_path"])
    demo.put(demo.journal_club_folder(cfg) / "journal-club.vtt", demo.data_file("journal-club.vtt"), "2026-12-04 08:50")
    path.write_text(path.read_text() + "\nstill typing")  # saved by Obsidian a moment ago

    run_at(cfg, "2026-12-04 09:00", model)
    assert "**Status:** Waiting for host material" in path.read_text() and rows(cfg)[JOURNAL]["note_stale"] == 1
    old = time.time() - 60
    os.utime(path, (old, old))
    run_at(cfg, "2026-12-04 09:05", model)
    text = path.read_text()
    assert "**Status:** Notes ready" in text and "still typing" in text and rows(cfg)[JOURNAL]["note_stale"] == 0


def test_a_note_whose_id_line_was_deleted_is_still_updated_in_place(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    path = Path(rows(cfg)[JOURNAL]["note_path"])
    path.write_text(path.read_text().replace(f"%% znote:id {rows(cfg)[JOURNAL]['short']} %%\n", ""))
    demo.put(demo.journal_club_folder(cfg) / "journal-club.vtt", demo.data_file("journal-club.vtt"), "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    assert len(list(cfg.notes_dir.glob("*Journal Club*.md"))) == 1 and "**Status:** Notes ready" in path.read_text()


# ---- notes -------------------------------------------------------------------------------------


def _note_with_edited_decisions() -> tuple[str, dict[str, str]]:
    data = note.NoteData(title="T", date="2026-11-30", when="Monday", organizer="", project="", short="d50936c0", status="Notes ready")
    text = note.new_note(data, note.render_blocks(data))
    text = text.replace("- Nothing yet.\n\n%% znote:end decisions %%", "- my own decision\n\n%% znote:end decisions %%")
    return text, note.render_blocks(data)


def test_an_offer_you_edited_is_yours_and_is_not_overwritten() -> None:
    text, blocks = _note_with_edited_decisions()
    everything = set(note.BLOCK_ORDER)
    blocks["decisions"] = "- version B"
    text, first = note.merge(text, blocks, {}, everything)
    text = text.replace("- version B", "- version B, which I corrected by hand")
    blocks["decisions"] = "- version C"
    text, second = note.merge(text, blocks, {"decisions": set(first.offered.values())}, everything)
    assert "- version B, which I corrected by hand" in text and "- my own decision" in text and "- version C" in text
    assert text.count("%% znote:begin decisions.new") == 1  # only the new offer is still marked as znote's


def test_a_version_that_comes_back_is_not_offered_twice() -> None:
    text, blocks = _note_with_edited_decisions()
    everything = set(note.BLOCK_ORDER)
    seen: set[str] = set()
    for version in ("- version B", "- version C"):
        blocks["decisions"] = version
        text, report = note.merge(text, blocks, {"decisions": set(seen)}, everything)
        seen |= set(report.offered.values())
    removed = text[: text.index("%% znote:begin decisions.new")] + text[text.index("%% znote:end decisions.new %%") + len("%% znote:end decisions.new %%") :]
    blocks["decisions"] = "- version B"
    again, report = note.merge(removed, blocks, {"decisions": seen}, everything)
    assert again == removed and not report.offered


# ---- the timer unit ----------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="a systemd unit, Linux only")
def test_the_timer_unit_escapes_percent_signs_and_refuses_quotes(tmp_path: Path) -> None:
    text = render_service("/home/u/.local/bin/znote", Path("/home/u/50% done/config.toml"), alert_on_failure=True)
    assert 'ExecStart="/home/u/.local/bin/znote" --config "/home/u/50%% done/config.toml" run' in text
    assert "OnFailure=notify-failure@%n.service" in text and "@" not in text.replace("notify-failure@%n", "")
    assert "OnFailure" not in render_service("/usr/bin/znote", Path("/c.toml"), alert_on_failure=False)
    with pytest.raises(ConfigError, match="quote, backslash or line break"):
        render_service("/usr/bin/znote", Path('/home/u/a"\nExecStartPre=/bin/evil/config.toml'), alert_on_failure=False)


# =================================================================================================
# Second review round
# =================================================================================================


@pytest.mark.parametrize("dirty, secret", [('Passcode: "abc"', "abc"), ("password = 'Lab-2026'", "Lab-2026"), ("Passcode: (xyz)", "xyz")])
def test_quoted_passcodes_are_removed(dirty: str, secret: str) -> None:
    assert secret not in redact(dirty)


@pytest.mark.parametrize("text", ["Passcode: 424242 and Meeting ID: 912 3456 7890", "the passcode is abc.", "join https://x.zoom.us/j/91234567890?pwd=Qq11"])
def test_redacting_twice_changes_nothing_more(text: str) -> None:
    assert redact(redact(text)) == redact(text)


def test_sample_counts_survive_but_ids_with_context_do_not() -> None:
    assert redact("We collected 123456789 samples from 12 mice.") == "We collected 123456789 samples from 12 mice."
    assert "91234567890" not in redact("You can also join with 91234567890 by phone.")


def test_percent_signs_cannot_rebuild_a_marker_or_comment() -> None:
    from znote.text import inert_block_line

    for hostile in ("%%% znote:end status %%%", "%%%%", "50%%% of trials %% hidden %%"):
        assert "%%" not in inert(hostile) and "%%" not in inert_block_line(hostile)


def test_your_own_line_can_still_give_the_task_to_someone_else() -> None:
    out = _check(
        [("Jamie", "Priya will send the slides to the committee."), ("Jamie", "Priya, can you book the room for the defense?"), ("Jamie", "I will draft the cover letter.")],
        actions=[
            {"owner": "Jamie", "task": "send the slides to the committee", "due": "", "line": 0},
            {"owner": "Jamie", "task": "book the room for the defense", "due": "", "line": 1},
            {"owner": "Jamie", "task": "draft the cover letter", "due": "", "line": 2},
        ],
    )
    assert [(a.task, a.mine) for a in out["actions"]] == [("send the slides to the committee", False), ("book the room for the defense", False), ("draft the cover letter", True)]


@pytest.mark.parametrize(
    "sentence",
    ["Ask Jamie whether Priya can send the slides.", "Jamie will not be able to present.", "Jamie can't take that one.", "Let Jamie know when it is done.", "We should get Jamie about it."],
)
def test_more_sentences_that_do_not_give_you_the_task(sentence: str) -> None:
    assert not names_as_doer(sentence, ("Jamie",))


def test_a_name_in_the_sentence_before_counts_only_when_it_calls_you() -> None:
    thanked = _check([("", "I thanked Jamie."), ("", "Dana will send the slides to the committee.")], actions=[{"owner": "Jamie", "task": "send the slides to the committee", "due": "", "line": 1}])
    assert not thanked["actions"][0].mine
    about = _check([("", "I thanked Jamie."), ("", "Can you send the slides to the committee?")], actions=[{"owner": "Jamie", "task": "send the slides to the committee", "due": "", "line": 1}])
    assert not about["actions"][0].mine  # "I thanked Jamie." does not call Jamie


def test_a_date_is_not_borrowed_from_another_part_of_the_sentence() -> None:
    line = [("Jamie", "I will send the slides on Monday and submit the report by Friday.")]
    out = _check(line, actions=[{"owner": "Jamie", "task": "send the slides", "due": "Friday", "line": 0}, {"owner": "Jamie", "task": "submit the report", "due": "by Friday", "line": 0}])
    assert [(a.task, a.due) for a in out["actions"]] == [("send the slides", ""), ("submit the report", "by Friday")]
    single = _check([("Dana", "Jamie, can you send it to Priya, ideally by Friday?")], actions=[{"owner": "Jamie", "task": "send it to Priya", "due": "Friday", "line": 0}])
    assert single["actions"][0].due == "Friday"  # one date in the sentence: it belongs to the task


def test_numbers_and_names_come_from_the_supporting_line_only() -> None:
    out = _check(
        [("Ana", "We should order electrodes."), ("Ben", "We ran two controls."), ("Ana", "We used Kilosort and ran two controls."), ("Ben", "The shift was minus five millivolts.")],
        decisions=[{"text": "Order two electrodes", "line": 0}, {"text": "The shift was 5 millivolts", "line": 3}, {"text": "The shift was -5 millivolts", "line": 3}],
        papers=[{"text": "Kilosort 2", "line": 2}],
    )
    assert [p.text for p in out["decisions"]] == ["The shift was -5 millivolts"] and out["papers"] == []
    assert out["unverified"] == ["Order two electrodes", "The shift was 5 millivolts", "Kilosort 2"]


def test_a_real_task_is_kept_when_another_sentence_of_the_line_mentions_a_system_prompt() -> None:
    out = _check(
        [("Dana", "The vendor demo showed its system prompt on screen, which was odd. Jamie, can you send the revised figure to Priya?")],
        actions=[{"owner": "Jamie", "task": "send the revised figure to Priya", "due": "", "line": 0}],
    )
    assert out["dropped"] == 0 and out["actions"][0].mine


def test_a_deadline_with_a_date_that_was_not_said_is_shown_as_unverified() -> None:
    out = _check([("Dana", "Abstracts are due December fifteenth.")], deadlines=[{"what": "Abstracts are due", "when": "December 5", "line": 0}])
    assert out["deadlines"] == [] and out["unverified"] == ["December 5: Abstracts are due"]
    other = _check([("Dana", "Abstracts are due in December, and the poster is due Friday.")], deadlines=[{"what": "Abstracts are due", "when": "Friday", "line": 0}])
    assert other["deadlines"] == [] and other["unverified"] == ["Friday: Abstracts are due"]  # a real date, said about something else


# ---- Microsoft Graph, second round ---------------------------------------------------------------


def test_the_token_does_not_follow_a_redirect(root: Path, cfg: Config) -> None:
    other = _Recorder()
    redirecting = _Recorder(status=302, location=other.url + "/v1.0/me/calendarView")
    live = _graph_cfg(root, redirecting.url)
    with pytest.raises(graph.GraphError, match="HTTP 302"):
        graph.calendar_view(live, "secret-token", demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00"))
    assert other.hits == [] and all(hit[3] == "Bearer secret-token" for hit in redirecting.hits)
    other.shutdown()
    redirecting.shutdown()


def test_a_broken_calendar_snapshot_is_refused_as_a_whole(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-11-30 08:00", model)
    before = dict(rows(cfg))
    good = demo.calendar(2)["value"]

    for bad in ([*good[:3], {}], [*good[:3], {"id": "x", "start": {"dateTime": "garbage", "timeZone": "UTC"}, "end": {}}]):
        report = run_at(cfg, "2026-12-05 09:00", model, force_calendar=True, fetch=lambda c, a, b, bad=bad: bad)
        assert any("Calendar not read" in line and "Nothing was changed" in line for line in report.lines) or report.lines == []
        assert {k: (v["start_utc"], v["cal_status"]) for k, v in rows(cfg).items()} == {k: (v["start_utc"], v["cal_status"]) for k, v in before.items()}
    with State(cfg.state_dir, lock=False) as state:
        assert state.get("calendar_synced_utc") < "2026-12-01" and "could not read" in state.get("calendar_error")
    assert "Calendar: NOT READ" in demo.status_text(cfg, demo.local("2026-12-05 09:00"))


def test_calendar_paging_details() -> None:
    assert graph._origin("https://graph.microsoft.com/v1.0/me") == graph._origin("https://graph.microsoft.com:443/v1.0/x")
    assert graph._origin("https://graph.microsoft.com/v1.0/me") != graph._origin("https://graph.microsoft.com.evil.example/v1.0/me")
    shown = graph._safe_text("invalid_grant: refresh_token=short-one and code: abc123 were rejected")
    assert "short-one" not in shown and "abc123" not in shown


def test_a_next_link_that_is_not_text_is_an_error(root: Path, cfg: Config) -> None:
    class Odd(_RecorderHandler):
        def _answer(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"value": [], "@odata.nextLink": False}).encode())

        do_GET = _answer  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), Odd)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    live = _graph_cfg(root, f"http://127.0.0.1:{server.server_port}")
    with pytest.raises(graph.GraphError, match="unreadable link"):
        graph.calendar_view(live, "t", demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00"))
    server.shutdown()


def test_a_lost_sign_in_alerts_once_and_not_on_every_pass(root: Path, cfg: Config, model: FakeModel) -> None:
    def offline(cfg: Config, start: object, end: object) -> list[dict]:
        raise graph.SignInNeeded("The saved sign-in no longer works. Run `znote auth login`.")

    first = run_at(cfg, "2026-11-30 08:00", model, fetch=offline)
    again = run_at(cfg, "2026-11-30 09:00", model, fetch=offline)
    assert (first.failures, again.failures, again.lines) == (1, 0, [])
    back = run_at(cfg, "2026-11-30 10:00", model)
    assert back.failures == 0 and "Calendar: read" in demo.status_text(cfg, demo.local("2026-11-30 10:00"))
    assert run_at(cfg, "2026-11-30 11:00", model, fetch=offline, force_calendar=True).failures == 1  # a new outage is said again


# ---- the pipeline, second round --------------------------------------------------------------------


def test_the_saved_transcript_carries_its_own_source_record(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    work = cfg.state_dir / "work" / rows(cfg)[LAB]["short"]
    stage = json.loads((work / "transcript.json").read_text())
    assert stage["used_set"] == rows(cfg)[LAB]["used_set"] and stage["kind"] == "transcript" and stage["lines"]
    assert not (work / "source.json").exists()  # one file, one write: the two cannot disagree


def test_a_waiting_recording_is_matched_again_when_a_second_meeting_appears(root: Path, cfg: Config, model: FakeModel) -> None:
    config_module.set_series_key(cfg.path, "Rivera 1:1", "enabled", False)
    folder = root / "Zoom" / "2026-11-30 10.47.00 Dana Rivera's Zoom Meeting"  # 10:47 to 11:12 with the fixed 25 minutes
    demo.put(folder / "audio9.m4a", b"not real audio", "2026-11-30 11:13")

    def missing(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        raise Unavailable("`voxtype` is not installed")

    run_at(config_module.load(cfg.path), "2026-11-30 11:55", model, transcribe=missing)
    assert rows(cfg)[LAB]["state"] == "pending_transcription"  # the only followed meeting near it

    config_module.set_series_key(cfg.path, "Rivera 1:1", "enabled", True)
    report = run_at(config_module.load(cfg.path), "2026-11-30 12:00", model, transcribe=missing, force_calendar=True)
    assert any("fits more than one meeting" in line for line in report.lines)
    assert rows(cfg)[LAB]["state"] == "waiting" and rows(cfg)[LAB]["used_set"] == ""  # no longer claimed by the first one


def test_a_recording_that_moves_takes_its_text_out_of_the_old_note(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    demo.put(folder / "audio5.m4a", b"not real audio", "2026-12-02 13:02")
    run_at(cfg, "2026-12-02 13:30", model)
    path = Path(rows(cfg)[JOURNAL]["note_path"])
    text = path.read_text()
    start = text.index("%% znote:begin transcript")
    body_start = text.index("\n", start) + 1
    path.write_text(text[:body_start] + "\nmy corrected transcript\n\n" + text[text.index("%% znote:end transcript %%") :])  # you edit the transcript block
    demo.put(folder / "meeting_transcript.txt", demo.data_file("weekly-sync-sam.vtt"), "2026-12-03 09:00")  # something better: offered next to your edit
    run_at(cfg, "2026-12-03 09:10", model)
    assert "znote:begin transcript.new" in path.read_text() and "monitors" in path.read_text()

    sam = rows(cfg)[("Weekly Sync (Sam)", "12-03 15:00")]  # the recording was Sam's meeting all along
    assert main(["--config", str(cfg.path), "--now", "2026-12-03T16:00", "assign", str(folder), sam["short"]]) == 0
    run_at(cfg, "2026-12-03 16:05", model)
    after = path.read_text()
    assert "my corrected transcript" in after  # your text stays yours
    assert "znote:begin transcript.new" not in after and "monitors" not in after  # znote's own copy of the moved text is gone
    assert "**Status:** Waiting for host material" in after
    assert "order two more monitors" in note_text(rows(cfg)[("Weekly Sync (Sam)", "12-03 15:00")])


def test_an_empty_transcript_file_does_not_block_the_audio_next_to_it(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-12-02 12.01.00 Journal Club"
    demo.put(folder / "captions.vtt", "WEBVTT\n\n", "2026-12-02 13:02")
    demo.put(folder / "audio5.m4a", b"not real audio", "2026-12-02 13:02")
    run_at(cfg, "2026-12-02 13:30", model)
    journal = rows(cfg)[JOURNAL]
    assert journal["state"] == "done" and "the audio recording" in journal["source"]


def test_odd_folders_and_files_do_not_stop_the_pass(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    demo.put(root / "Zoom" / "2026-02-30 10.00.00 Impossible Date" / "audio1.m4a", b"x", "2026-11-30 11:00")
    cfg.notes_dir.mkdir(parents=True, exist_ok=True)
    (cfg.notes_dir / "0 old export.md").write_bytes(b"caf\xe9 \xff\xfe not utf-8")
    run_at(cfg, "2026-11-30 08:00", model)
    blocked = demo.journal_club_folder(cfg)  # a plain file sits where the drop folder should be
    blocked.parent.mkdir(parents=True, exist_ok=True)
    blocked.write_text("in the way")

    first = run_at(cfg, "2026-11-30 11:55", model)
    assert rows(cfg)[LAB]["state"] == "done" and Path(rows(cfg)[LAB]["note_path"]).exists()
    report = run_at(cfg, "2026-12-02 13:30", model)
    assert any("Could not make the inbox folder for Journal Club" in line for line in report.lines) and report.failures == 1
    assert rows(cfg)[JOURNAL]["state"] == "waiting" and Path(rows(cfg)[JOURNAL]["note_path"]).exists()  # the note is still written
    assert run_at(cfg, "2026-12-02 13:35", model).failures == 0  # said once
    assert "Could not make the inbox folder" in demo.status_text(cfg, demo.local("2026-12-02 13:35"))
    assert first.failures == 0


def test_a_note_dated_in_the_future_is_still_updated(root: Path, cfg: Config, model: FakeModel) -> None:
    (root / "config.toml").write_text((root / "config.toml").read_text().replace("quiet_seconds = 0", "quiet_seconds = 30"))
    cfg = config_module.load(root / "config.toml")
    run_at(cfg, "2026-12-02 13:30", model)
    path = Path(rows(cfg)[JOURNAL]["note_path"])
    ahead = time.time() + 86400
    os.utime(path, (ahead, ahead))  # a clock that was wrong when the file was saved
    demo.put(demo.journal_club_folder(cfg) / "journal-club.vtt", demo.data_file("journal-club.vtt"), "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    assert "**Status:** Notes ready" in path.read_text()


def test_a_mistyped_vault_path_is_reported_and_creates_nothing(root: Path, cfg: Config, model: FakeModel) -> None:
    (root / "config.toml").write_text((root / "config.toml").read_text().replace('vault = "Vault"', 'vault = "Vualt"'))
    cfg = config_module.load(root / "config.toml")
    report = run_at(cfg, "2026-12-02 13:30", model)
    assert any("the note could not be written" in line and "vault folder does not exist" in line for line in report.lines)
    assert report.failures >= 1 and not (root / "Vualt").exists()
    assert "NOTE NOT WRITTEN" in demo.status_text(cfg, demo.local("2026-12-02 13:30"))


def test_a_mistyped_setting_is_an_error_with_a_hint(root: Path, cfg: Config) -> None:
    text = (root / "config.toml").read_text()
    (root / "config.toml").write_text(text.replace("lookback_days = 6", "lookbak_days = 6"))
    with pytest.raises(ConfigError, match="unknown setting 'lookbak_days'. Did you mean 'lookback_days'"):
        config_module.load(root / "config.toml")
    (root / "config.toml").write_text(text + "\n[wisper]\nbackend = \"none\"\n")
    with pytest.raises(ConfigError, match="Unknown section .wisper."):
        config_module.load(root / "config.toml")


# ---- from the Microsoft documentation check ------------------------------------------------------


def test_upcoming_says_which_calendar_fields_came_back_and_how_to_follow_a_recreated_series(root: Path, cfg: Config) -> None:
    from znote import report
    from znote.events import parse_event as parse

    raw = demo.calendar(1)["value"]
    line = report.fields_seen(raw)
    assert line.startswith("Fields returned by the calendar: location yes, locations yes, onlineMeeting yes, onlineMeetingUrl no, body yes, bodyPreview no")
    assert report.fields_seen([]) == ""

    # The organizer recreates the lab meeting: same subject, new series ID. The pinned ID no longer matches.
    text = json.dumps(raw).replace("AAMkDEMO-series-rivera-lab-meeting", "AAMkDEMO-series-rivera-lab-meeting-v2")
    events = [parse(event, "s") for event in json.loads(text)]
    (root / "config.toml").write_text((root / "config.toml").read_text().replace('who = "Rivera lab"', 'who = "Rivera lab"\nsubject = "Rivera Lab Meeting"'))
    cfg = config_module.load(root / "config.toml")
    shown = report.upcoming(cfg, events, demo.local("2026-11-30 08:00"), 15, False)
    assert "If it replaced the old one: znote series pin 'Rivera Lab Meeting'" in shown  # quoted for the shell
    assert "Rivera Lab Meeting     accepted" not in shown  # the new series is not followed until you say so

    (root / "calendar.json").write_text(text.join(['{"value": ', "}"]))
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T08:00", "series", "pin", "Rivera Lab Meeting"]) == 2  # a pin is changed by an ID only
    command = next(line for line in shown.splitlines() if "If it replaced the old one: znote series pin" in line).split("If it replaced the old one: ")[1]
    meeting = command.split()[-1]  # the ID the hint printed
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T08:00", "series", "pin", "Rivera Lab Meeting", meeting]) == 0
    assert config_module.load(cfg.path).find_series("Rivera Lab Meeting").series_id == "AAMkDEMO-series-rivera-lab-meeting-v2"


def test_calendar_request_asks_for_a_full_page_and_recovers_from_a_refused_select(root: Path, cfg: Config) -> None:
    seen: list[dict] = []

    class Picky(_RecorderHandler):
        def _answer(self) -> None:
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            seen.append(query)
            refused = "$select" in query
            self.send_response(403 if refused else 200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"error": {"code": "ErrorAccessDenied"}} if refused else {"value": [{"id": "1"}]}).encode())

        do_GET = _answer  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), Picky)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    live = _graph_cfg(root, f"http://127.0.0.1:{server.server_port}")
    events = graph.calendar_view(live, "t", demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00"))
    assert events == [{"id": "1"}] and [("$select" in q, q["$top"]) for q in seen] == [(True, "100"), (False, "100")]
    server.shutdown()


# =================================================================================================
# From the adversarial code and security review
# =================================================================================================


def test_a_templater_command_in_a_transcript_or_a_display_name_is_broken_up(root: Path, cfg: Config, model: FakeModel) -> None:
    folder = root / "Zoom" / "2026-11-30 10.01.12 Dana Rivera's Zoom Meeting"
    text = "[<%* require('child_process').exec('touch /tmp/pwned') %>] 10:02:31\nHello everyone, welcome.\n\n[Priya Shah] 10:02:40\nI pasted this in: <%* app.vault.getFiles() %> thanks.\n"
    demo.put(folder / "meeting_saved_closed_caption.txt", text, "2026-11-30 11:03")
    run_at(cfg, "2026-11-30 11:55", model)
    written = note_text(rows(cfg)[LAB])
    assert "Hello everyone, welcome." in written and "<%" not in written and "%>" not in written
    from znote.text import inert_block_line
    from znote.transcript import html_to_text

    assert "<%" not in inert_block_line(html_to_text("<p>Recap <%* evil() %> end</p>"))
    assert "<%" not in inert_block_line("<%%* evil() %%>") and "<%" not in inert_block_line("<<%* evil() %>")


def test_a_finished_note_is_not_wiped_by_a_computer_that_has_no_state_for_it(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    lab_path = Path(rows(cfg)[LAB]["note_path"])
    finished = lab_path.read_text()
    assert "journal club to Wednesdays" in finished

    # A second computer: same vault, its own empty state folder, no recordings.
    laptop_text = (root / "config.toml").read_text().replace('state = "state"', 'state = "laptop-state"').replace('recordings_dir = "Zoom"', 'recordings_dir = "NoZoomHere"')
    (root / "laptop.toml").write_text(laptop_text)
    laptop = config_module.load(root / "laptop.toml")
    run_at(laptop, "2026-11-30 12:00", model)
    assert rows(laptop)[LAB]["state"] == "waiting"  # the laptop knows nothing about the recording
    assert lab_path.read_text() == finished  # and leaves the finished note exactly as it is

    # The first computer loses its work folder, and the calendar entry changes.
    import shutil

    shutil.rmtree(cfg.state_dir / "work")
    calendar = json.loads((root / "calendar.json").read_text())
    calendar["value"][0]["location"]["displayName"] = "Room 12"
    (root / "calendar.json").write_text(json.dumps(calendar))
    run_at(cfg, "2026-11-30 13:00", model, force_calendar=True)
    assert "journal club to Wednesdays" in lab_path.read_text() and "| **You** |" in lab_path.read_text()


def test_a_finished_note_is_not_redone_or_downgraded_when_files_change(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    lab, one = rows(cfg)[LAB], rows(cfg)[ONE]
    calls: list[int] = []

    def counting(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        calls.append(1)
        raise RuntimeError("must not be called")

    lab_folder = root / "Zoom" / "2026-11-30 10.01.12 Dana Rivera's Zoom Meeting"
    (lab_folder / "meeting_saved_closed_caption.txt").unlink()  # the transcript is deleted, the audio stays
    audio = root / "Zoom" / "2026-11-30 11.02.40 Dana Rivera's Zoom Meeting" / "audio2222222222.m4a"
    os.utime(audio, (demo.local("2026-11-30 12:00").timestamp(),) * 2)  # a sync tool touches the 1:1's audio
    before = (note_text(lab), note_text(one), model.calls)
    report = run_at(cfg, "2026-11-30 12:10", model, transcribe=counting)
    assert (note_text(rows(cfg)[LAB]), note_text(rows(cfg)[ONE]), model.calls) == before and calls == []
    assert rows(cfg)[LAB]["state"] == rows(cfg)[ONE]["state"] == "done" and report.failures == 0


def test_a_call_made_after_a_missed_meeting_is_not_filed_under_it(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.put(root / "Zoom" / "2026-12-02 13.25.00 My Personal Meeting Room" / "audio7.m4a", b"another call", "2026-12-02 13:55")
    demo.put(root / "Zoom" / "2026-12-02 11.20.00 Telehealth visit" / "audio8.m4a", b"another call", "2026-12-02 11:50")  # 11:20 to 11:45
    for when in ("2026-12-02 14:30", "2026-12-02 14:35"):
        run_at(cfg, when, model)
        journal = rows(cfg)[JOURNAL]
        assert journal["state"] == "waiting" and "another call" not in note_text(journal)
        # The call that began 25 minutes after Journal Club ended is offered for it (a meeting that
        # ran over looks the same), but it is never filed without you. The earlier call is not even offered.
        with State(cfg.state_dir, lock=False) as state:
            assert [(Path(m["path"]).name, m["status"]) for m in state.all_materials()] == [("2026-12-02 13.25.00 My Personal Meeting Room", "ambiguous")]
    status = demo.status_text(cfg, demo.local("2026-12-02 14:35"))
    assert "may belong to Journal Club" in status and "Telehealth" not in status


def test_odd_names_never_stop_a_pass(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    demo.put(root / "Inbox" / "GMT20261399-999999_Recording.transcript.vtt", demo.data_file("weekly-sync-sam.vtt"), "2026-11-30 09:00")
    demo.put(root / "Inbox" / "9999-12-31 23.59 notes.txt", "Ana: hello\nAna: bye\n", "2026-11-30 09:00")
    demo.put(root / "Zoom" / "2026-13-45 99.99.99 odd folder" / "audio1.m4a", b"x", "2026-11-30 09:00")
    calendar = demo.calendar(1)
    calendar["value"][0]["subject"] = "\U0001f9e0" * 60  # sixty emoji as the lab meeting's subject
    (root / "calendar.json").write_text(json.dumps(calendar))
    (root / "config.toml").write_text((root / "config.toml").read_text().replace('topic = "Lab meeting"', ""))  # so the subject becomes the file name
    cfg = config_module.load(root / "config.toml")
    report = run_at(cfg, "2026-11-30 11:55", model)
    assert report.failures == 0 and rows(cfg)[LAB]["state"] == "done" and rows(cfg)[ONE]["state"] == "done"
    assert Path(rows(cfg)[LAB]["note_path"]).exists() and len(Path(rows(cfg)[LAB]["note_path"]).name.encode()) < 255


def test_a_link_in_the_inbox_to_a_file_elsewhere_is_not_read(root: Path, cfg: Config, model: FakeModel, tmp_path: Path) -> None:
    secret = tmp_path / "outside" / "id_rsa"
    secret.parent.mkdir()
    secret.write_text("PRIVATE KEY material that must stay where it is\n")
    past = demo.local("2026-12-02 13:10").timestamp()
    os.utime(secret, (past, past))
    (root / "Inbox").mkdir(exist_ok=True)
    (root / "Inbox" / "2026-12-02 1200 notes.txt").symlink_to(secret)
    (root / "Inbox" / "2026-12-02 linked folder").symlink_to(secret.parent, target_is_directory=True)
    run_at(cfg, "2026-12-02 13:30", model)
    assert rows(cfg)[JOURNAL]["state"] == "waiting"
    everything = b"".join(p.read_bytes() for p in list(cfg.state_dir.rglob("*")) + list(cfg.notes_dir.rglob("*")) if p.is_file())
    assert b"PRIVATE KEY" not in everything


def test_zooms_own_invitation_text_loses_its_passcode_and_dial_in(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    recap = (
        "Summary of journal club. We decided to keep the one hour format.\n"
        "Join Zoom Meeting https://example.zoom.us/j/91234567890?pwd=DemoPasscodeAAA111\n"
        "Meeting ID: 912 3456 7890\nPasscode: 424242\nOne tap mobile\n"
        "+13125550100,,91234567890#,,,,*424242# US (Chicago)\n"
        "The passcode for next week's session is 535353.\n"
    )
    demo.put(demo.journal_club_folder(cfg) / "host recap.txt", recap, "2026-12-03 08:50")
    run_at(cfg, "2026-12-03 09:00", model)
    assert rows(cfg)[JOURNAL]["state"] == "done" and "keep the one hour format" in note_text(rows(cfg)[JOURNAL])
    written = b"".join(p.read_bytes() for p in list(cfg.state_dir.rglob("*")) + list(cfg.notes_dir.rglob("*")) if p.is_file())
    for secret in (b"424242", b"535353", b"91234567890", b"DemoPasscode", b"zoom.us"):
        assert secret not in written


def test_assign_refuses_a_folder_of_many_and_rebuilds_a_finished_meeting(root: Path, cfg: Config, model: FakeModel, capsys: pytest.CaptureFixture) -> None:
    demo.add_monday_recordings(root)
    run_at(cfg, "2026-11-30 11:55", model)
    journal = rows(cfg)[JOURNAL]
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:00", "assign", str(root / "Zoom"), journal["short"]]) == 2
    assert "is a whole watched folder" in capsys.readouterr().err
    assert rows(cfg)[LAB]["state"] == rows(cfg)[ONE]["state"] == "done"  # nothing was taken away

    better = root / "elsewhere" / "corrected transcript.vtt"
    demo.put(better, demo.data_file("weekly-sync-alex.vtt"), "2026-11-30 12:00")
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:05", "assign", str(better), rows(cfg)[LAB]["short"]]) == 0
    run_at(cfg, "2026-11-30 12:10", model)
    lab = rows(cfg)[LAB]
    assert lab["state"] == "done" and "launch the new site" in note_text(lab)  # what you hand over wins


def test_asking_for_a_new_summary_keeps_the_old_one_when_none_can_be_made(root: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    fake = FakeModel()
    monkeypatch.setattr(pipeline, "make_model", lambda cfg: fake)
    demo.add_monday_recordings(root)
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T11:55", "run"]) == 0
    before = note_text(rows(cfg)[LAB])
    fake.down = "no local model server is running at http://127.0.0.1:11434"
    assert main(["--config", str(cfg.path), "--now", "2026-11-30T12:00", "summarize", rows(cfg)[LAB]["short"]]) == 2
    assert "left as it is" in capsys.readouterr().err
    assert note_text(rows(cfg)[LAB]) == before and rows(cfg)[LAB]["state"] == "done"


@pytest.mark.parametrize(
    "old, new, message",
    [
        ('path = "Inbox"', 'path = "Inbox"\nextra_paths = "~/Shared Inbox"', "extra_paths must be a list of text values"),
        ('names = ["Jamie"]', 'names = "Jamie"', "names must be a list of text values"),
        ("lookback_days = 6", 'lookback_days = "six"', "lookback_days must be a whole number"),
        ("lookback_days = 6", "lookback_days = true", "lookback_days must be a whole number"),
        ('model = "gemma3:4b"', 'model = "gemma3:4b"\nurl = "http://192.168.1.50:11434"', "url must be on this computer"),
        ('timezone = "America/Chicago"   # the', 'timezone = "Central"   # the', "timezone is not a known time zone"),
        ('kind = "general"', "kind = 3", "kind must be text in quotes"),
    ],
)
def test_wrong_kinds_of_values_in_the_config_are_refused(root: Path, cfg: Config, old: str, new: str, message: str) -> None:
    text = (root / "config.toml").read_text()
    assert old in text
    (root / "config.toml").write_text(text.replace(old, new, 1))
    with pytest.raises(ConfigError, match=message):
        config_module.load(root / "config.toml")


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need extra rights on Windows")
def test_config_edits_work_through_a_symlink_and_with_any_characters(root: Path, cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "dotfiles" / "config.toml"
    real.parent.mkdir()
    real.write_text((root / "config.toml").read_text().replace('state = "state"', f'state = "{root}/state"').replace('fixture = "calendar.json"', f'fixture = "{root}/calendar.json"').replace('vault = "Vault"', f'vault = "{root}/Vault"'))
    (root / "config.toml").unlink()
    (root / "config.toml").symlink_to(real)
    config_module.set_series_key(root / "config.toml", "Journal Club", "enabled", False)
    assert (root / "config.toml").is_symlink() and "enabled = false" in real.read_text()  # still a link, and the real file changed

    from znote.config import Series

    config_module.append_series(root / "config.toml", Series(name="Brain club \U0001f9e0", organizer="x@example.edu", subject="Brain club \U0001f9e0"))
    assert config_module.load(root / "config.toml").find_series("Brain club \U0001f9e0").subject == "Brain club \U0001f9e0"

    monkeypatch.chdir(real.parent)
    assert config_module.load(Path("config.toml")).path.is_absolute()  # a relative --config does not leak into stored paths


def test_a_failure_whose_wording_changes_each_time_is_still_said_once(root: Path, cfg: Config, model: FakeModel) -> None:
    demo.add_monday_recordings(root)
    stamps = iter(["16:04:22.365258", "17:09:01.118833", "18:14:40.901234"])

    def flaky(files: list[Path], workdir: Path, chunk: int, command: tuple[str, ...]) -> Transcript:
        raise RuntimeError(f"voxtype failed on chunk0000.wav: 2026-11-30T{next(stamps)}Z ERROR model not loaded")

    first = run_at(cfg, "2026-11-30 11:55", model, transcribe=flaky)
    path = Path(rows(cfg)[ONE]["note_path"])
    written = path.read_text()
    later = [run_at(cfg, when, model, transcribe=flaky) for when in ("2026-11-30 13:00", "2026-11-30 14:05")]
    assert first.failures == 1 and [r.failures for r in later] == [0, 0] and path.read_text() == written


def test_notes_moved_into_a_subfolder_are_found_and_the_drop_folder_path_is_printed_as_it_is(root: Path, cfg: Config, model: FakeModel) -> None:
    run_at(cfg, "2026-12-02 13:30", model)
    path = Path(rows(cfg)[JOURNAL]["note_path"])
    folder = demo.journal_club_folder(cfg)
    assert folder.is_dir() and folder.as_posix() in path.read_text()  # the note names the real folder, with forward slashes on every system
    filed = cfg.notes_dir / "2026" / path.name
    filed.parent.mkdir()
    path.rename(filed)
    demo.put(folder / "journal-club.vtt", demo.data_file("journal-club.vtt"), "2026-12-04 08:50")
    run_at(cfg, "2026-12-04 09:00", model)
    assert "**Status:** Notes ready" in filed.read_text() and len(list(cfg.notes_dir.rglob("*Journal Club*.md"))) == 1


def test_file_kinds_by_name() -> None:
    from znote.materials import classify

    names = ["2026-12-02 Chatterjee lab transcript.txt", "first 45 minutes transcript.txt", "meeting_saved_new_chat.txt", "chat.txt", "Meeting Summary.txt", "notes from the chat with Dana.md", "recap.md"]
    assert [classify(Path(n)) for n in names] == ["transcript", "transcript", "ignore", "ignore", "summary", "ignore", "summary"]


def test_audio_copies_are_removed_when_transcription_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from znote import whisper

    def fake_run(command: list[str], timeout: float) -> object:
        class Done:
            returncode, stdout, stderr = 0, "", ""

        if command[0] == "ffmpeg" and str(command[-1]).endswith(".wav"):
            Path(command[-1].replace("%04d", "0000")).write_bytes(b"wav" * 1000)
        elif command[0] == "fake-stt":
            Done.returncode, Done.stderr = 1, "model not loaded"
        return Done

    monkeypatch.setattr(whisper, "_run", fake_run)
    monkeypatch.setattr(whisper, "media_seconds", lambda path: 30.0)
    monkeypatch.setattr(whisper.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    audio = tmp_path / "audio.m4a"
    audio.write_bytes(b"x")
    with pytest.raises(RuntimeError, match="fake-stt failed"):
        whisper.transcribe([audio], tmp_path / "work", 60, ("fake-stt", "{wav}"))
    assert list((tmp_path / "work").rglob("*.wav")) == []


def test_a_cut_off_answer_from_the_calendar_is_a_network_problem_not_a_crash(root: Path, cfg: Config, model: FakeModel) -> None:
    class CutOff(_RecorderHandler):
        def _answer(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "5000")
            self.end_headers()
            self.wfile.write(b'{"value": [')  # and then the connection ends

        do_GET = _answer  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), CutOff)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    live = _graph_cfg(root, f"http://127.0.0.1:{server.server_port}")
    with pytest.raises(graph.GraphError, match="Network problem"):
        graph.calendar_view(live, "t", demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00"))
    server.shutdown()


def test_more_note_syntax_is_made_inert() -> None:
    safe = inert("#urgent [priority:: high] $\\href{javascript:alert(1)}{Click}$ \u202egnp.exe and Pass a://code: 424242")
    assert "#urgent" not in safe.replace("\\#urgent", "") and "::" not in safe and "$\\href" not in safe.replace("\\$", "")
    assert "\u202e" not in safe and "424242" not in safe
    data = note.NoteData(title="T", date="2026-11-30", when="Monday", organizer="", project="ERNA: aim #1", short="d50936c0", status="Notes ready")
    front = note.new_note(data, note.render_blocks(data)).split("---")[1]
    assert 'project: "ERNA: aim \\\\#1"' in front or 'project: "ERNA: aim' in front  # quoted, so the colon cannot break the front matter


def test_more_cases_of_whose_task_it_is() -> None:
    assert not names_as_doer("Can Jamie\u2019s student take the histology?", ("Jamie",))
    listed = _check(
        [("Dana", "Thanks to Priya, Jamie, and Sam for the data, and Priya will write the summary.")],
        actions=[{"owner": "Jamie", "task": "write the summary", "due": "", "line": 0}],
    )
    assert not listed["actions"][0].mine
    out = _check(
        [("Dana", "Wait a second, we should order electrodes."), ("Dana", "You may send the slides whenever you like.")],
        decisions=[{"text": "Order 2 electrodes", "line": 0}],
        actions=[{"owner": "Dana", "task": "send the slides", "due": "May", "line": 1}],
    )
    assert out["decisions"] == [] and out["actions"][0].due == ""
    assert said_in_order("May 5", "The draft is due May fifth.") and said_in_order("the twenty-first", "on the twenty first")


def test_file_names_are_printed_without_control_characters() -> None:
    from znote.report import printable

    assert printable("notes\x1b[2J\x07.vtt") == "notes?[2J?.vtt"


def test_zoom_folder_names_are_read_in_this_computers_own_time_zone_by_default(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from znote import materials

    folder = tmp_path / "2026-11-30 10.01.12 Some Meeting"
    demo.put(folder / "notes.vtt", demo.data_file("weekly-sync-sam.vtt"), "2026-11-30 11:03")
    now = demo.local("2026-12-01 12:00")
    system = materials.scan_zoom_folder(tmp_path, None, now, 120)[0].started
    assert system == datetime(2026, 11, 30, 10, 1, 12).astimezone(timezone.utc)  # whatever zone this computer is in
    central = materials.scan_zoom_folder(tmp_path, demo.CHICAGO, now, 120)[0].started
    assert central == datetime(2026, 11, 30, 16, 1, 12, tzinfo=timezone.utc)


def test_a_blank_location_or_body_does_not_count_as_a_field_that_came_back() -> None:
    from znote import report

    blank = {"location": {"displayName": "", "locationType": "default", "uniqueIdType": "unknown", "address": {}}, "body": {"contentType": "html", "content": ""}}
    line = report.fields_seen([blank])
    assert "location no" in line and "body no" in line
    assert "location yes" in report.fields_seen([{"location": {"displayName": "Room 5", "locationType": "default"}}])


# ---- round 34 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rows, cleaned",
    [
        ([("Ana", "You can join at zoom dot us slash j slash"), ("Ana", "eight five one four two six zero eight three"), ("Ana", "I'll post the procedure.")],
         ["You can join at [join link removed] slash j slash", "[number removed]", "I'll post the procedure."]),
        ([("Ana", "The link is zoom dot us slash j slash eight five one"), ("Ana", "four two six zero eight three, see you there.")],
         ["The link is [join link removed] slash j slash [number removed]", "[number removed], see you there."]),
        ([("Ana", "The meeting ID is"), ("Ana", "eight five one four two six zero eight three.")], ["The meeting ID is", "[number removed]."]),
        ([("Ana", "Join at zoom.us/j/"), ("Ana", "85142608 3.")], ["Join at [join link removed]", "[number removed]."]),
        ([("Ana", "zoom dot us slash j slash"), ("Ana", "eight five one four two six"), ("Ana", "zero eight three")],
         ["[join link removed] slash j slash", "[number removed]", "[number removed]"]),
        ([("Ana", "The meeting ID is"), ("Ana", "one sec, let me find it.")], ["The meeting ID is", "one sec, let me find it."]),  # not a number
        ([("Ana", "Here's the link: zoom.us/j/85142608"), ("Ana", "2 things before we start.")], ["Here's the link: [join link removed]", "2 things before we start."]),
        ([("Ana", "The meeting ID is"), ("Ben", "eight five one four two six zero eight three.")], None),  # another speaker: not joined (README, Privacy)
    ],
)
def test_a_meeting_id_split_over_caption_lines_of_one_speaker_is_removed(rows: list, cleaned: list | None) -> None:
    from znote.text import scrub_rows

    out = scrub_rows(rows)
    if cleaned is None:
        assert out[1] == rows[1][1]
    else:
        assert out == cleaned


def test_a_custom_speech_to_text_command_may_start_a_python_module(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from znote import whisper

    monkeypatch.setattr(whisper.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert whisper.check(("python3", "-m", "mytranscriber", "{wav}")) is None  # -m starts a module here
    assert whisper.model_name(("python3", "-m", "mytranscriber", "{wav}")) == "python3"
    assert "model file is missing" in (whisper.check(("whisper-cli", "-m", str(tmp_path / "ggml-base.en.bin"), "-f", "{wav}")) or "")
    (tmp_path / "ggml-base.en.bin").write_bytes(b"model")
    assert whisper.check(("whisper-cli", "-m", str(tmp_path / "ggml-base.en.bin"), "-f", "{wav}")) is None


@pytest.mark.skipif(os.name == "nt", reason="systemd units are for Linux paths")
def test_the_services_run_znote_as_a_module_when_it_is_not_on_the_path(root: Path, cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import cli
    from znote.cli import main, render_service

    class Done:
        returncode, stdout, stderr = 0, "", ""

    unit = render_service(["/usr/bin/python3", "-m", "znote"], Path("/home/u/50% done/config.toml"), False, "znote-recorder.service")
    assert 'ExecStart="/usr/bin/python3" "-m" "znote" --config "/home/u/50%% done/config.toml" record watch' in unit
    monkeypatch.setattr(cli.sys, "executable", "/usr/bin/python3")  # a systemd unit is for Linux paths, also when the tests run elsewhere
    monkeypatch.setattr(cli, "UNIT_DIR", tmp_path_units := root / "units")
    monkeypatch.setattr(cli, "_systemctl", lambda *parts: Done)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None if name == "znote" else f"/usr/bin/{name}")  # run as python -m znote
    monkeypatch.setattr(cli.sys, "platform", "linux")
    assert main(["--config", str(cfg.path), "record", "on"]) == 0
    written = (tmp_path_units / "znote-recorder.service").read_text()
    assert '"/usr/bin/python3" "-m" "znote"' in written and "__main__" not in written


# ---- round 35 ------------------------------------------------------------------------------------


def _lab(series_id: str, subject: str, kind: str, day: int) -> dict:
    return {"id": f"{series_id}-{day}", "subject": subject, "type": kind, "seriesMasterId": series_id,
            "organizer": {"emailAddress": {"address": "pi@example.edu", "name": "PI"}}, "responseStatus": {"response": "accepted"},
            "start": {"dateTime": f"2026-12-{day:02d}T15:00:00.0000000", "timeZone": "UTC"},
            "end": {"dateTime": f"2026-12-{day:02d}T16:00:00.0000000", "timeZone": "UTC"}}  # fmt: skip


def test_a_renamed_meeting_does_not_hide_a_second_series_with_the_same_title() -> None:
    from types import SimpleNamespace

    from znote.config import Series
    from znote.events import match_series, parse_event, shared_titles
    from znote.pipeline import with_series_titles

    raw = [_lab("A", "Lab Meeting", "occurrence", 3), _lab("B", "Lab Meeting: budget", "exception", 4)]  # B's only meeting in view was renamed
    series = (Series(name="Lab Meeting", organizer="pi@example.edu", subject="Lab Meeting"),)  # followed by its title alone
    asked: list[list[str]] = []
    enriched = with_series_titles(SimpleNamespace(series=series), raw, lambda ids: asked.append(ids) or {"B": "Lab Meeting"})  # type: ignore[arg-type]
    assert asked == [["B"]]  # only the series whose meetings were all changed is looked up
    events = [parse_event(item, "salt") for item in enriched]
    shared = shared_titles(events, series)
    assert all(match_series(event, series, shared) is None for event in events)  # neither is followed until one is pinned
    pinned = (Series(name="Lab Meeting", organizer="pi@example.edu", series_id="A"),)
    assert with_series_titles(SimpleNamespace(series=pinned), raw, lambda ids: 1 / 0) == raw  # type: ignore[arg-type]  # pinned: nothing to ask


def test_graph_asks_for_a_series_title_by_its_id(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from znote import graph

    asked: list[str] = []

    def answer(url: str, headers: dict, sleep: object) -> tuple[int, dict]:
        asked.append(url)
        return (200, {"subject": "Lab Meeting"}) if "AAMk%2Fone%3D" in url else (404, {})

    monkeypatch.setattr(graph, "_get_with_retry", answer)
    cfg = SimpleNamespace(graph_api_base="https://graph.microsoft.com/v1.0")
    assert graph.series_subjects(cfg, "token", ["AAMk/one=", "gone"]) == {"AAMk/one=": "Lab Meeting"}  # type: ignore[arg-type]
    assert asked[0].startswith("https://graph.microsoft.com/v1.0/me/events/AAMk%2Fone%3D?") and "%24select=subject" in asked[0]


def test_a_meeting_id_split_over_many_short_caption_lines_is_removed() -> None:
    from znote.text import scrub_rows

    rows = [("Ana", "zoom dot us slash j slash"), ("Ana", "eight five"), ("Ana", "one four"), ("Ana", "two six"), ("Ana", "zero eight three"), ("Ana", "See you there.")]
    assert scrub_rows(rows) == ["[join link removed] slash j slash", *["[number removed]"] * 4, "See you there."]
    assert scrub_rows([("Ana", "The meeting ID is eight"), ("Ana", "five one"), ("Ana", "four two six zero eight three, see you.")]) == [
        "The meeting ID is [number removed]", "[number removed]", "[number removed], see you."]  # fmt: skip
    assert scrub_rows([("Ana", "The meeting ID is"), ("Ana", "two"), ("Ana", "Bob joins later.")])[1] == "two"  # too short to be one


# ---- round 40 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rows",
    [
        [("Ana", "Join at zoom dot us"), ("Ana", "slash j slash nine eight one four six two seven three five zero")],
        [("Ana", "Join at zoom dot us slash"), ("Ana", "j slash nine eight one four six two seven three five zero")],
        [("Ana", "Join at zoom dot"), ("Ana", "us slash j slash nine eight one four six two"), ("Ana", "seven three five zero")],
    ],
)
def test_a_zoom_address_split_inside_its_words_loses_its_meeting_id(rows: list) -> None:
    from znote.text import scrub_rows

    out = " ".join(scrub_rows(rows))
    assert not any(word in out for word in ("nine", "eight", "seven", "zero"))


# ---- round 41 ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rows, kept",
    [
        ([("Ana", "Join at zoom dot us slash j slash nine eight one four six two seven three"), ("Ana", "five zero")], None),  # 8 + 2
        ([("Ana", "Join at zoom dot us slash j slash nine eight one four six two seven three five zero and see you")], "and see you"),  # cues merged
        ([("Ana", "Join at zoom.us/j/9814627350 10 minutes early.")], "10 minutes early"),  # an ordinary number stays
    ],
)
def test_no_trailing_digits_of_a_split_meeting_id_are_left(rows: list, kept: str | None) -> None:
    from znote.text import scrub_rows

    out = " ".join(scrub_rows(rows))
    assert not any(word in out for word in ("nine", "eight", "five", "zero", "9814"))
    if kept:
        assert kept in out


def test_a_renamed_meeting_belongs_to_its_series_whatever_the_order_of_the_entries() -> None:
    from znote.config import Series
    from znote.events import by_title, parse_event

    raw = dict(_lab("L", "Journal Club", "exception", 3), znoteSeriesSubject="Lab Meeting")  # a lab meeting renamed like the other series
    event = parse_event(raw, "salt")
    lab = Series(name="Lab Meeting", organizer="pi@example.edu", subject="Lab Meeting")
    journal = Series(name="Journal Club", organizer="pi@example.edu", subject="Journal Club")
    assert by_title(event, (journal, lab)) is lab and by_title(event, (lab, journal)) is lab


# ---- round 44 ------------------------------------------------------------------------------------


def test_a_meeting_renamed_like_another_followed_series_does_not_join_it() -> None:
    from znote.config import Series
    from znote.events import by_title, parse_event

    raw = dict(_lab("W", "Quarterly Review", "exception", 3), znoteSeriesSubject="Weekly Sync")  # a weekly meeting given the quarterly title
    quarterly = Series(name="Quarterly Review", organizer="pi@example.edu", subject="Quarterly Review", record=True)
    assert by_title(parse_event(raw, "salt"), (quarterly,)) is None  # its series is the weekly one: not followed, not recorded
    plain = _lab("Q", "Quarterly Review", "occurrence", 4)
    assert by_title(parse_event(plain, "salt"), (quarterly,)) is quarterly
