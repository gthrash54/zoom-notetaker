"""Microsoft sign-in and calendar reading against a fake server on this computer, and the CLI.

No request leaves the machine. The fake server speaks just enough of the Microsoft identity
platform and Graph calendarView protocol to exercise the client: device code and PKCE sign-in,
refresh token rotation, paging, throttling and the common errors.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import FakeModel, fake_transcribe, rows
from znote import config as config_module
from znote import demo, graph, pipeline, whisper
from znote.cli import main
from znote.config import Config


class FakeMicrosoft(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.challenge = ""  # PKCE code_challenge from the authorize request
        self.device_polls = 0
        self.refresh_count = 0
        self.calendar_requests: list[dict] = []
        self.throttle_once = True
        self.reject_select = False
        self.calendar_status = 200
        self.events = demo.calendar(1)["value"]


class _Handler(BaseHTTPRequestHandler):
    server: FakeMicrosoft

    def log_message(self, *args: object) -> None:
        return

    def _send(self, status: int, body: dict, headers: dict | None = None) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        srv = self.server
        if self.path.endswith("/devicecode"):
            return self._send(200, {"device_code": "dc-1", "user_code": "ABCD-1234", "verification_uri": "https://microsoft.com/devicelogin", "expires_in": 900, "interval": 0, "message": "Go to the page and enter ABCD-1234"})
        grant = form.get("grant_type")
        if grant == "urn:ietf:params:oauth:grant-type:device_code":
            srv.device_polls += 1
            if srv.device_polls < 3:
                return self._send(400, {"error": "authorization_pending" if srv.device_polls == 1 else "slow_down"})
            return self._send(200, {"access_token": "at-device", "refresh_token": "rt-1", "expires_in": 3600})
        if grant == "authorization_code":
            verifier = form.get("code_verifier", "")
            expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            if form.get("code") != "good-code" or expected != srv.challenge or "client_secret" in form:
                return self._send(400, {"error": "invalid_grant", "error_description": "bad code or verifier"})
            return self._send(200, {"access_token": "at-browser", "refresh_token": "rt-1", "expires_in": 3600})
        if grant == "refresh_token":
            if form.get("refresh_token") == "revoked":
                return self._send(400, {"error": "invalid_grant", "error_description": "AADSTS700082: expired. Trace ID: abc"})
            srv.refresh_count += 1
            return self._send(200, {"access_token": f"at-{srv.refresh_count}", "refresh_token": f"rt-{srv.refresh_count + 1}", "expires_in": 3600})
        self._send(400, {"error": "unsupported_grant_type"})

    def do_GET(self) -> None:  # noqa: N802
        srv = self.server
        parts = urllib.parse.urlparse(self.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        if not parts.path.endswith("/me/calendarView"):
            return self._send(404, {})
        srv.calendar_requests.append({"query": query, "prefer": self.headers.get("Prefer"), "auth": self.headers.get("Authorization")})
        if srv.calendar_status != 200:
            return self._send(srv.calendar_status, {"error": {"code": "ErrorAccessDenied", "message": "Access is denied."}})
        if srv.reject_select and "$select" in query:
            return self._send(400, {"error": {"code": "BadRequest", "message": "select not allowed"}})
        if srv.throttle_once:
            srv.throttle_once = False
            return self._send(429, {"error": {"code": "TooManyRequests"}}, {"Retry-After": "7"})
        page = int(query.get("$skip", 0))
        chunk = srv.events[page : page + 10]
        body: dict = {"value": chunk}
        if page + 10 < len(srv.events):
            body["@odata.nextLink"] = f"{srv.url}/v1.0/me/calendarView?{urllib.parse.urlencode({**query, '$skip': page + 10})}"
        self._send(200, body)


@pytest.fixture
def microsoft() -> FakeMicrosoft:
    server = FakeMicrosoft()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def live(root: Path, cfg: Config, microsoft: FakeMicrosoft) -> Config:
    """The demo sandbox, switched from the fixture file to the fake Microsoft server."""
    text = (root / "config.toml").read_text().replace('source = "fixture"', 'source = "graph"')
    text += f'\n[graph]\ntenant = "contoso-tenant-id"\nclient_id = "client-123"\nlogin_base = "{microsoft.url}"\napi_base = "{microsoft.url}/v1.0"\n'
    text = text.replace("[[series]]", "@@", 1)  # [graph] must come before the first [[series]] table
    head, tail = text.split("@@")
    graph_part = tail[tail.index("\n[graph]") :]
    (root / "config.toml").write_text(head + graph_part.strip() + "\n\n[[series]]" + tail[: tail.index("\n[graph]")] + "\n")
    return config_module.load(root / "config.toml")


def test_device_code_sign_in_saves_only_a_private_refresh_token(live: Config, microsoft: FakeMicrosoft, capsys: pytest.CaptureFixture) -> None:
    graph.login_device(live, sleep=lambda seconds: None)
    assert microsoft.device_polls == 3  # pending, slow down, then success
    saved = json.loads(graph.token_path(live).read_text())
    assert saved["refresh_token"] == "rt-1" and saved["scope"] == "Calendars.ReadBasic" and "access_token" not in saved
    assert os.name == "nt" or os.stat(graph.token_path(live)).st_mode & 0o777 == 0o600  # Windows has no such modes
    shown = capsys.readouterr().out
    assert "ABCD-1234" in shown and "rt-1" not in shown and "at-device" not in shown
    assert graph.signed_in_scope(live) == "Calendars.ReadBasic"
    assert graph.logout(live) and graph.signed_in_scope(live) is None and not graph.logout(live)


def _visit(url: str) -> None:
    try:
        urllib.request.urlopen(url.replace("localhost", "127.0.0.1")).read()
    except urllib.error.HTTPError:
        pass  # the listener answers 400 to a callback that is not its own


def test_browser_sign_in_uses_pkce_and_checks_state(live: Config, microsoft: FakeMicrosoft, capsys: pytest.CaptureFixture) -> None:
    def browser(answer_state: str | None = None, code: str = "good-code", forged_first: bool = False):
        def open_page(url: str) -> None:
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
            assert query["code_challenge_method"] == "S256" and query["response_type"] == "code"
            assert query["scope"] == "https://graph.microsoft.com/Calendars.ReadBasic offline_access"
            assert query["redirect_uri"].startswith("http://localhost:") and "client_secret" not in query
            microsoft.challenge = query["code_challenge"]

            def answer() -> None:
                if forged_first:  # another program on this computer hits the port with an error and a wrong state
                    _visit(f"{query['redirect_uri']}/?{urllib.parse.urlencode({'error': 'access_denied', 'state': 'forged'})}")
                _visit(f"{query['redirect_uri']}/?{urllib.parse.urlencode({'code': code, 'state': answer_state or query['state']})}")

            threading.Thread(target=answer, daemon=True).start()

        return open_page

    graph.login_browser(live, open_browser=browser(), wait_seconds=10)
    assert json.loads(graph.token_path(live).read_text())["refresh_token"] == "rt-1"
    assert "rt-1" not in capsys.readouterr().out
    graph.logout(live)
    graph.login_browser(live, open_browser=browser(forged_first=True), wait_seconds=10)  # the stray callback is ignored
    assert graph.signed_in_scope(live) == "Calendars.ReadBasic"
    with pytest.raises(graph.SignInNeeded, match="No answer from the sign-in page"):
        graph.login_browser(live, open_browser=browser(answer_state="forged"), wait_seconds=2)  # a wrong state never counts
    with pytest.raises(graph.SignInNeeded, match="Sign-in failed: invalid_grant"):
        graph.login_browser(live, open_browser=browser(code="stolen-code"), wait_seconds=10)
    with pytest.raises(graph.SignInNeeded, match="No answer from the sign-in page"):
        graph.login_browser(live, open_browser=lambda url: None, wait_seconds=1)


def test_refresh_rotates_the_token_and_reports_a_dead_sign_in(live: Config, microsoft: FakeMicrosoft) -> None:
    with pytest.raises(graph.SignInNeeded, match="Not signed in"):
        graph.access_token(live)
    graph.login_device(live, sleep=lambda seconds: None)
    assert graph.access_token(live) == "at-1"
    assert json.loads(graph.token_path(live).read_text())["refresh_token"] == "rt-2"  # replaced on use
    assert graph.access_token(live) == "at-2"

    record = json.loads(graph.token_path(live).read_text())
    graph.token_path(live).write_text(json.dumps({**record, "refresh_token": "revoked"}))
    with pytest.raises(graph.SignInNeeded, match="no longer works") as err:
        graph.access_token(live)
    assert "Trace ID" not in str(err.value)

    wider = config_module.load(_with(live, 'client_id = "client-123"', 'client_id = "client-123"\nscope = "Calendars.Read"'))
    with pytest.raises(graph.SignInNeeded, match="config changed since the last sign-in"):
        graph.access_token(wider)


def _with(cfg: Config, old: str, new: str) -> Path:
    cfg.path.write_text(cfg.path.read_text().replace(old, new))
    return cfg.path


def test_calendar_view_pages_waits_out_throttling_and_asks_for_least(live: Config, microsoft: FakeMicrosoft) -> None:
    waits: list[float] = []
    start, end = demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00")
    events = graph.calendar_view(live, "token-xyz", start, end, sleep=waits.append)
    assert len(events) == len(microsoft.events) == 17  # every page was read
    assert waits == [7]  # the Retry-After value from the 429
    first = microsoft.calendar_requests[0]
    assert first["auth"] == "Bearer token-xyz" and first["prefer"] == 'IdType="ImmutableId"'
    assert first["query"]["startDateTime"] == "2026-11-27T14:00:00Z" and first["query"]["endDateTime"] == "2026-12-15T14:00:00Z"
    assert "body" not in first["query"]["$select"].split(",")  # ReadBasic: the invite text is not requested

    read_all = config_module.load(_with(live, 'client_id = "client-123"', 'client_id = "client-123"\nscope = "Calendars.Read"'))
    graph.calendar_view(read_all, "t", start, end, sleep=waits.append)
    assert "body" in microsoft.calendar_requests[-1]["query"]["$select"].split(",")


def test_calendar_errors_are_explained(live: Config, microsoft: FakeMicrosoft) -> None:
    start, end = demo.local("2026-11-27 08:00"), demo.local("2026-12-15 08:00")
    microsoft.throttle_once = False
    microsoft.reject_select = True
    assert len(graph.calendar_view(live, "t", start, end)) == 17  # asked again without $select
    assert "$select" not in microsoft.calendar_requests[-1]["query"]
    microsoft.calendar_status = 401
    with pytest.raises(graph.SignInNeeded, match="znote auth login"):
        graph.calendar_view(live, "t", start, end)
    microsoft.calendar_status = 403
    with pytest.raises(graph.GraphError, match="may need to approve it"):
        graph.calendar_view(live, "t", start, end)
    microsoft.calendar_status = 503
    with pytest.raises(graph.GraphError, match="HTTP 503"):
        graph.calendar_view(live, "t", start, end, sleep=lambda seconds: None)
    insecure = config_module.load(_with(live, f'api_base = "{microsoft.url}/v1.0"', 'api_base = "http://graph.example.com/v1.0"'))
    with pytest.raises(graph.GraphError, match="non-HTTPS"):
        graph.calendar_view(insecure, "t", start, end)


def test_a_full_pass_reads_the_calendar_through_graph(live: Config, microsoft: FakeMicrosoft, model: FakeModel) -> None:
    microsoft.throttle_once = False
    report = pipeline.run(live, demo.local("2026-12-02 13:30"), model=model, use_config_model=False, transcribe=fake_transcribe)
    assert any("Calendar not read: Not signed in" in line for line in report.lines)  # no sign-in yet: said plainly, no crash
    graph.login_device(live, sleep=lambda seconds: None)
    pipeline.run(live, demo.local("2026-12-02 13:35"), model=model, use_config_model=False, transcribe=fake_transcribe)
    assert rows(live)[("Journal Club", "12-02 12:00")]["state"] == "waiting"
    assert len(rows(live)) == 12  # only allowlisted series were recorded


# ---- the command line --------------------------------------------------------------------------


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> FakeModel:
    """Make the CLI use the fake model and fake speech to text."""
    fake = FakeModel()
    monkeypatch.setattr(pipeline, "make_model", lambda cfg: fake)
    monkeypatch.setattr(pipeline.run, "__kwdefaults__", {**pipeline.run.__kwdefaults__, "transcribe": fake_transcribe})
    monkeypatch.setattr(whisper, "transcribe", fake_transcribe)
    return fake


def znote(cfg: Config, when: str, *args: str) -> int:
    return main(["--config", str(cfg.path), "--now", when, *args])


def test_upcoming_is_a_dry_run_with_central_times(root: Path, cfg: Config, capsys: pytest.CaptureFixture) -> None:
    assert znote(cfg, "2026-11-30T08:00", "upcoming", "--all") == 0
    out = capsys.readouterr().out
    assert "Dry run. Nothing is joined or recorded, and no note is written." in out
    assert "Mon Nov 30  10:00 AM  Rivera Lab Meeting     accepted" in out
    assert "Zoom link: in location, same link as Rivera 1:1" in out and "Zoom link: not visible" in out
    assert "Thesis Writing Group" in out[out.index("NOT FOLLOWED") :] and "Department Seminar" in out[out.index("NOT FOLLOWED") :]
    assert "zoom.us" not in out and "DemoPasscode" not in out
    assert not (root / "state" / "znote.db").exists() and not any((root / "Vault").rglob("*.md"))  # nothing written

    demo.set_calendar(root, 2)
    znote(cfg, "2026-12-05T09:00", "upcoming")
    out = capsys.readouterr().out
    assert "Tue Dec  8   2:00 PM  Rivera Lab Meeting     accepted, moved from Mon Dec 7 10:00 AM" in out
    assert "Mon Dec 14  10:00 AM  Rivera Lab Meeting     canceled, will be skipped" in out
    assert "Wed Dec  9  12:00 PM  Journal Club           declined, will be skipped" in out


def test_series_commands_edit_the_allowlist(root: Path, cfg: Config, capsys: pytest.CaptureFixture) -> None:
    assert znote(cfg, "2026-11-30T08:00", "series", "pause", "journal club") == 0
    znote(cfg, "2026-11-30T08:00", "upcoming")
    assert "Journal Club           paused, will be skipped" in capsys.readouterr().out
    assert znote(cfg, "2026-11-30T08:00", "series", "enable", "Journal Club") == 0

    znote(cfg, "2026-11-30T08:00", "upcoming", "--all")
    out = capsys.readouterr().out
    listed = out[out.index("NOT FOLLOWED") :]
    short = next(row.split()[0] for row in listed.splitlines() if "Thesis Writing Group" in row)
    assert znote(cfg, "2026-11-30T08:00", "series", "add", short, "--kind", "general", "--who", "Writing group") == 0
    added = config_module.load(cfg.path).find_series("Thesis Writing Group")
    assert (added.organizer, added.series_id, added.kind, added.who) == ("writing.group@example.edu", "AAMkDEMO-series-thesis-writing", "general", "Writing group")
    assert znote(cfg, "2026-11-30T08:00", "series", "add", short) == 2  # already followed
    assert znote(cfg, "2026-11-30T08:00", "series", "add", "ffffffff") == 2
    assert znote(cfg, "2026-11-30T08:00", "series", "pause", "No Such Series") == 2
    assert znote(cfg, "2026-11-30T08:00", "series", "pin", "Journal Club") == 0
    assert config_module.load(cfg.path).find_series("Journal Club").series_id == "AAMkDEMO-series-journal-club"
    capsys.readouterr()
    znote(cfg, "2026-11-30T08:00", "series", "list")
    assert "Thesis Writing Group" in capsys.readouterr().out


def test_run_status_and_summarize_from_the_command_line(root: Path, cfg: Config, offline: FakeModel, capsys: pytest.CaptureFixture) -> None:
    demo.add_monday_recordings(root)
    assert znote(cfg, "2026-11-30T11:55", "run") == 0
    assert "Rivera Lab Meeting on Mon Nov 30: notes ready." in capsys.readouterr().out
    assert znote(cfg, "2026-11-30T11:58", "run") == 0
    assert capsys.readouterr().out.strip() == "Nothing new."
    assert znote(cfg, "2026-11-30T12:00", "status") == 0
    out = capsys.readouterr().out
    assert "Rivera Lab Meeting     Notes ready. the transcript file" in out and "Calendar: read 5 min ago (fixture)" in out

    calls = offline.calls
    lab = rows(cfg)[("Rivera Lab Meeting", "11-30 10:00")]
    assert znote(cfg, "2026-11-30T12:05", "summarize", lab["short"]) == 0
    assert offline.calls == calls + 1 and rows(cfg)[("Rivera Lab Meeting", "11-30 10:00")]["state"] == "done"
    assert znote(cfg, "2026-11-30T12:05", "summarize", "ffffffff") == 2


def test_init_writes_the_example_config_once(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    target = tmp_path / "new" / "config.toml"
    assert main(["--config", str(target), "init"]) == 0 and target.exists()
    target.write_text(target.read_text() + "\n# my edit\n")
    assert main(["--config", str(target), "init"]) == 0 and "# my edit" in target.read_text()
    assert main(["--config", str(tmp_path / "nowhere.toml"), "status"]) == 2
    assert "znote init" in capsys.readouterr().err


def test_doctor_reports_each_part(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    main(["--config", str(cfg.path), "doctor"])
    out = capsys.readouterr().out
    for part in ("Config", "Your names", "Vault", "Zoom recording folder", "Calendar", "Local speech to text", "Local summary model", "Live capture in Zoom"):
        assert part in out
