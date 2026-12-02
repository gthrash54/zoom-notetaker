"""Microsoft Graph: sign in once, then read the calendar. Read-only, standard library only.

Sign-in is delegated (it acts as you, with the one permission you approve). Two flows:
  browser  authorization code with PKCE. Opens your browser, which sends the result back to a
           one-shot listener on this computer.
  device   device code. Prints a short code to type at a Microsoft page.

Only the refresh token is saved (in the state folder, readable by you alone). Access tokens
stay in memory. Nothing in this file prints or logs a token.

Docs used (read 2026-11-30):
  https://learn.microsoft.com/en-us/graph/api/user-list-calendarview
  https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow
  https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-device-code
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
from collections.abc import Iterable
import urllib.request
import webbrowser
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Iterator

from .config import Config
from .locks import lock
from .text import atomic_write, printable, redact

# Fields asked for. Calendars.ReadBasic leaves out the invite body, so `body` is only
# requested when the config says Calendars.Read.
SELECT = (
    "id,subject,organizer,start,end,originalStart,type,seriesMasterId,isCancelled,isOrganizer,"
    "responseStatus,isOnlineMeeting,onlineMeeting,onlineMeetingUrl,location,locations"
)
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class GraphError(Exception):
    """The calendar could not be read."""


class SignInNeeded(GraphError):
    """There is no usable sign-in. Run `znote auth login`."""


def _require_safe(url: str) -> None:
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" and parts.hostname not in _LOCAL_HOSTS:
        raise GraphError(f"Refusing to use a non-HTTPS address: {parts.scheme}://{parts.hostname}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # a redirect would carry the sign-in token to wherever it points


_OPENER = urllib.request.build_opener(_NoRedirect)


def _request(url: str, *, data: dict | None = None, headers: dict | None = None) -> tuple[int, dict, dict]:
    """One HTTP call, never following a redirect. Returns (status, response headers, parsed JSON body)."""
    _require_safe(url)
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    request = urllib.request.Request(url, data=body, headers=headers or {})
    try:
        with _OPENER.open(request, timeout=30) as response:
            status, head, raw = response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as err:
        status, head = err.code, dict(err.headers)
        try:
            raw = err.read()
        except (OSError, http.client.HTTPException):
            raw = b""  # the error page was cut off. The status code is what matters.
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as err:
        raise GraphError(f"Network problem reaching {urllib.parse.urlparse(url).hostname}: {type(err).__name__} {err}") from err
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        parsed = {}
    return status, head, parsed if isinstance(parsed, dict) else {}


def _scopes(cfg: Config) -> str:
    return f"https://graph.microsoft.com/{cfg.graph_scope} offline_access"


def _authority(cfg: Config) -> str:
    if not cfg.graph_tenant or not cfg.graph_client_id:
        raise SignInNeeded("Fill in [graph] tenant and client_id in the config file first. docs/microsoft-setup.md says where to find them.")
    return f"{cfg.graph_login_base}/{urllib.parse.quote(cfg.graph_tenant)}/oauth2/v2.0"


# ---- the saved refresh token ---------------------------------------------------------------------


def token_path(cfg: Config) -> Path:
    return cfg.state_dir / "graph_token.json"


def _owner(cfg: Config) -> dict:
    """What a saved sign-in belongs to. A token is never sent to a different app, tenant or server."""
    return {"client_id": cfg.graph_client_id, "tenant": cfg.graph_tenant, "login_base": cfg.graph_login_base}


def _save_token(cfg: Config, token: dict) -> None:
    record = {
        "refresh_token": token["refresh_token"],
        "scope": cfg.graph_scope,
        **_owner(cfg),
        "saved": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    atomic_write(token_path(cfg), json.dumps(record), mode=0o600)


def _load_token(cfg: Config) -> dict | None:
    """The saved sign-in, if it belongs to the app, tenant and login server in the config."""
    try:
        record = json.loads(token_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if all(record.get(key) == value for key, value in _owner(cfg).items()) else None


def signed_in_scope(cfg: Config) -> str | None:
    """The permission of the saved sign-in, or None when there is none."""
    record = _load_token(cfg)
    return record.get("scope") if record else None


def logout(cfg: Config) -> bool:
    """Delete the saved refresh token. True if there was one."""
    path = token_path(cfg)
    if path.exists():
        path.unlink()
        return True
    return False


_TOKEN_LIKE = re.compile(r"(?i)\b(?:access_token|refresh_token|id_token|client_secret|assertion|code)\s*[=:]\s*\S+|[A-Za-z0-9_\-.~+/=]{24,}")


def _safe_text(text: str) -> str:
    """Server text that is safe to show or log: no trace IDs, nothing that looks like a token."""
    return redact(_TOKEN_LIKE.sub("[removed]", text.split("Trace ID")[0].strip()))[:400]


def _token_error(parsed: dict) -> str:
    return _safe_text(f"{parsed.get('error', 'unknown_error')}: {parsed.get('error_description', '')}")


# ---- sign-in -----------------------------------------------------------------------------------


class _Catcher(HTTPServer):
    """Tiny local web server that receives the one redirect from the sign-in page."""

    expected_state = ""
    result: dict | None = None


class _CatcherHandler(BaseHTTPRequestHandler):
    timeout = 5  # a connection that sends nothing cannot hold the listener past the deadline

    def do_GET(self) -> None:  # noqa: N802 (name set by http.server)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        answer = {key: values[0] for key, values in query.items()}
        # Only the answer to this sign-in counts. Anything else that reaches the port is ignored.
        ours = secrets.compare_digest(answer.get("state", "").encode(), self.server.expected_state.encode())  # type: ignore[attr-defined]
        if ours and ("code" in answer or "error" in answer):
            self.server.result = answer  # type: ignore[attr-defined]
        self.send_response(200 if ours else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<p>znote: sign-in received. You can close this tab.</p>" if ours else b"<p>znote: not the sign-in it is waiting for.</p>")

    def log_message(self, *args: object) -> None:  # keep the code out of the terminal
        return


def login_browser(cfg: Config, open_browser: Callable[[str], object] = webbrowser.open, wait_seconds: int = 300) -> None:
    """Sign in through the browser (authorization code with PKCE) and save the refresh token."""
    authority = _authority(cfg)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    server = _Catcher(("127.0.0.1", 0), _CatcherHandler)
    server.timeout = 1
    server.expected_state = state
    redirect = f"http://localhost:{server.server_port}"
    params = {
        "client_id": cfg.graph_client_id,
        "response_type": "code",
        "redirect_uri": redirect,
        "response_mode": "query",
        "scope": _scopes(cfg),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    url = f"{authority}/authorize?{urllib.parse.urlencode(params)}"
    print("Opening your browser to sign in to Microsoft. If nothing opens, paste this address into it:")
    print(url)
    print('If the page says "Need admin approval" or "Approval required", your organization has to approve')
    print("the app first. Press Ctrl+C here and send your IT desk the note in docs/microsoft-setup.md.")
    open_browser(url)
    deadline = time.monotonic() + wait_seconds
    try:
        while server.result is None and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    result = server.result
    if result is None:
        raise SignInNeeded("No answer from the sign-in page before the time limit. Try again.")
    if "error" in result:
        raise SignInNeeded(f"Microsoft refused the sign-in: {_token_error(result)}")
    status, _, parsed = _request(
        f"{authority}/token",
        data={
            "client_id": cfg.graph_client_id,
            "grant_type": "authorization_code",
            "code": result["code"],
            "redirect_uri": redirect,
            "code_verifier": verifier,
            "scope": _scopes(cfg),
        },
    )
    _finish_login(cfg, status, parsed)


def login_device(cfg: Config, sleep: Callable[[float], None] = time.sleep) -> None:
    """Sign in with a device code and save the refresh token."""
    authority = _authority(cfg)
    status, _, start = _request(f"{authority}/devicecode", data={"client_id": cfg.graph_client_id, "scope": _scopes(cfg)})
    if status != 200 or "device_code" not in start:
        raise SignInNeeded(f"Could not start device sign-in: {_token_error(start)}")
    # Built from the two fields meant for you. The server's own "message" text is not printed as is.
    print(f"Go to {printable(str(start.get('verification_uri') or 'https://microsoft.com/devicelogin'))} and enter the code {printable(str(start.get('user_code', '')))}")
    interval = int(start.get("interval", 5))
    deadline = time.monotonic() + int(start.get("expires_in", 900))
    while time.monotonic() < deadline:
        sleep(interval)
        status, _, parsed = _request(
            f"{authority}/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": cfg.graph_client_id,
                "device_code": start["device_code"],
            },
        )
        error = parsed.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        _finish_login(cfg, status, parsed)
        return
    raise SignInNeeded("The device code expired before sign-in finished. Try again.")


def _finish_login(cfg: Config, status: int, parsed: dict) -> None:
    if status != 200 or "access_token" not in parsed:
        raise SignInNeeded(f"Sign-in failed: {_token_error(parsed)}")
    if "refresh_token" not in parsed:
        raise SignInNeeded("Microsoft returned no refresh token, so znote could not stay signed in.")
    _save_token(cfg, parsed)


@contextmanager
def _token_lock(cfg: Config) -> Iterator[None]:
    """One refresh at a time, also across processes (the 5-minute run and the recorder)."""
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with open(cfg.state_dir / "graph_token.lock", "w") as handle:
        lock(handle, wait=True)
        yield


def access_token(cfg: Config) -> str:
    """Trade the saved refresh token for a short-lived access token. Saves the replacement refresh token."""
    with _token_lock(cfg):
        return _access_token(cfg)


def _access_token(cfg: Config) -> str:
    record = _load_token(cfg)
    if record is None:
        raise SignInNeeded("Not signed in to Microsoft with this config. Run `znote auth login`.")
    if record.get("scope") != cfg.graph_scope:
        raise SignInNeeded("The permission in the config changed since the last sign-in. Run `znote auth login`.")
    status, _, parsed = _request(
        f"{_authority(cfg)}/token",
        data={
            "client_id": cfg.graph_client_id,
            "grant_type": "refresh_token",
            "refresh_token": record["refresh_token"],
            "scope": _scopes(cfg),
        },
    )
    if status != 200 or "access_token" not in parsed:
        if parsed.get("error") in ("invalid_grant", "interaction_required", "consent_required"):
            # The description carries Microsoft's AADSTS number, which tells "expired" from "blocked by a policy".
            raise SignInNeeded(f"The saved sign-in no longer works ({_token_error(parsed)}). Run `znote auth login`.")
        raise GraphError(f"Could not refresh the sign-in: {_token_error(parsed)}")
    if "refresh_token" in parsed:  # Microsoft replaces the refresh token on every use
        _save_token(cfg, parsed)
    return parsed["access_token"]


# ---- reading the calendar ----------------------------------------------------------------------


def _get_with_retry(url: str, headers: dict, sleep: Callable[[float], None], tries: int = 4) -> tuple[int, dict]:
    """GET that waits out throttling (429) and brief outages (503, 504)."""
    for attempt in range(tries):
        status, head, parsed = _request(url, headers=headers)
        if status not in (429, 503, 504) or attempt == tries - 1:
            return status, parsed
        retry_after = {key.lower(): value for key, value in head.items()}.get("retry-after", "")
        sleep(min(int(retry_after), 60) if retry_after.isdigit() else 2 ** (attempt + 1))
    raise AssertionError("unreachable")


def _origin(url: str) -> tuple[str, str | None, int | None]:
    """Scheme, host and port of a URL, with the default port filled in so equal servers compare equal."""
    parts = urllib.parse.urlparse(url)
    return parts.scheme, parts.hostname, parts.port or {"https": 443, "http": 80}.get(parts.scheme)


def _graph_error(status: int, parsed: dict) -> GraphError:
    error = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
    message = _safe_text(f"{error.get('code', 'error')}: {error.get('message', '')}")
    if status == 401:
        return SignInNeeded(f"Microsoft Graph rejected the sign-in ({message}). Run `znote auth login`.")
    if status == 403:
        return GraphError(
            f"Microsoft Graph refused the calendar request ({message}). "
            "The app may lack the calendar permission, or your organization may need to approve it."
        )
    return GraphError(f"Microsoft Graph returned HTTP {status} ({message}).")


def series_subjects(cfg: Config, token: str, ids: Iterable[str], sleep: Callable[[float], None] = time.sleep) -> dict[str, str]:
    """The titles of these recurring series as their organizer set them (the series master's subject).

    znote asks only about a series whose meetings in view were all changed one by one ("exception"):
    such a meeting can carry a title of its own, and the series' own title decides which series of
    an organizer share a title. A series that cannot be read is left out.
    """
    headers = {"Authorization": f"Bearer {token}", "Prefer": 'IdType="ImmutableId"', "Accept": "application/json"}
    found: dict[str, str] = {}
    for series_id in sorted(set(ids)):
        url = f"{cfg.graph_api_base}/me/events/{urllib.parse.quote(series_id, safe='')}?{urllib.parse.urlencode({'$select': 'subject'})}"
        status, parsed = _get_with_retry(url, headers, sleep)
        if status == 200 and isinstance(parsed.get("subject"), str):
            found[series_id] = parsed["subject"]
    return found


def calendar_view(
    cfg: Config, token: str, start: datetime, end: datetime, sleep: Callable[[float], None] = time.sleep
) -> list[dict]:
    """Every occurrence, exception and single meeting between start and end.

    Returns the complete list or raises. A partial list would make meetings look deleted.
    """
    select = SELECT + (",body,bodyPreview" if cfg.graph_scope == "Calendars.Read" else "")
    window = {
        "startDateTime": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endDateTime": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    # ImmutableId: the event ID stays the same when the event moves between folders.
    headers = {"Authorization": f"Bearer {token}", "Prefer": 'IdType="ImmutableId"', "Accept": "application/json"}
    base = f"{cfg.graph_api_base}/me/calendarView"
    window["$top"] = "100"  # calendarView allows 1 to 1000 per page
    url = f"{base}?{urllib.parse.urlencode({**window, '$select': select})}"
    events: list[dict] = []
    may_drop_select = True
    for _ in range(200):  # more pages than any real calendar window needs
        status, parsed = _get_with_retry(url, headers, sleep)
        if status in (400, 403) and may_drop_select:
            # Microsoft does not say what happens when $select names a field the permission hides.
            # If that is refused, ask once more for the default fields.
            may_drop_select = False
            url = f"{base}?{urllib.parse.urlencode(window)}"
            continue
        if status != 200:
            raise _graph_error(status, parsed)
        if not isinstance(parsed.get("value"), list):
            raise GraphError("Microsoft Graph sent a calendar page with no event list. Nothing was changed.")
        may_drop_select = False
        events.extend(parsed["value"])
        if "@odata.nextLink" not in parsed:
            return events
        url = parsed["@odata.nextLink"]
        if not isinstance(url, str) or not url:
            raise GraphError("Microsoft Graph sent a calendar page with an unreadable link to the next page. Nothing was changed.")
        if _origin(url) != _origin(base):  # the sign-in token goes to the Graph server and nowhere else
            raise GraphError("Microsoft Graph pointed to another server for the next calendar page. Stopped.")
    raise GraphError("The calendar response did not end after 200 pages.")
