"""The `znote` command.

    znote demo                     run the synthetic end-to-end demo
    znote init                     create the config file
    znote auth login|status|logout sign in to Microsoft (calendar, read-only)
    znote upcoming [--all]         preview upcoming meetings. A dry run.
    znote series list|add|enable|pause|pin
    znote run                      one pass now
    znote status [--all]           what every followed meeting is waiting for
    znote auto on|off|status       the systemd timer that runs `znote run` every 5 minutes
    znote assign FILE ID           attach a file to a meeting by hand
    znote summarize [ID]           retry pending summaries, or redo one
    znote doctor                   check the setup
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path

from . import __version__, demo, graph, pipeline, report, whisper
from . import config as config_module
from .config import Config, ConfigError, Series
from .events import Event, parse_event, title_key
from .kinds import DEFAULT_KIND, KINDS
from .state import Busy, State
from .summarize import Ollama
from .text import printable, redact, shell_word, strf
from .whisper import Unavailable

UNIT_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser() / "systemd" / "user"
LAUNCH_AGENT = Path("~/Library/LaunchAgents/org.znote.run.plist").expanduser()  # macOS
TASK_NAME = "znote"  # Windows Task Scheduler


def _now(args: argparse.Namespace, cfg: Config | None = None) -> datetime:
    """The current time, or a pinned one for the demo and the tests."""
    pinned = args.now or os.environ.get("ZNOTE_NOW")
    sandbox = demo.default_dir() if args.demo else Path(args.config).expanduser().parent if args.config else None
    if not pinned and sandbox is not None and (sandbox / demo.MARKER).exists() and (sandbox / "now.txt").exists():
        pinned = (sandbox / "now.txt").read_text(encoding="utf-8").strip()  # a demo sandbox keeps its own clock
    if pinned:
        moment = datetime.fromisoformat(pinned)
        return moment if moment.tzinfo else moment.replace(tzinfo=cfg.tz if cfg else demo.CHICAGO)
    return datetime.now().astimezone()


def _config(args: argparse.Namespace) -> Config:
    if args.demo:
        path = demo.default_dir() / "config.toml"
        if not path.exists():
            raise ConfigError("There is no demo sandbox yet. Run `znote demo` first.")
        return config_module.load(path)
    return config_module.load(Path(args.config) if args.config else None)


def _raw_events(cfg: Config, now: datetime, days: int) -> list[dict]:
    return pipeline.fetch_calendar(cfg, now - timedelta(hours=1), now + timedelta(days=days))


def _events(cfg: Config, now: datetime, days: int) -> list[Event]:
    """Parsed calendar events for a preview. No meeting is recorded and no note is written."""
    return [parse_event(item, "preview") for item in _raw_events(cfg, now, days)]


# ---- commands --------------------------------------------------------------------------------


def cmd_demo(args: argparse.Namespace) -> int:
    root = Path(args.dir).expanduser() if args.dir else demo.default_dir()
    print("znote demo. Made-up data only: no account, no network, no real meeting.")
    if args.no_model:
        print("Running without the local language model, so summaries stay pending.")
    else:
        print("Summaries use the local model and take about a minute each on this computer.")
    sample = demo.story(root, print, use_model=not args.no_model)
    print(f"\nSample note: {sample}")
    if args.dir:  # --demo looks in the default place, so name this one
        where = shell_word(str(root.absolute() / "config.toml"))
        print(f"Look around with: znote --config {where} status   |   znote --config {where} upcoming --all")
    else:
        print("Look around with: znote --demo status   |   znote --demo upcoming --all")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.config).expanduser() if args.config else config_module.default_config_path()
    if path.exists():
        print(f"A config file already exists at {path}. Nothing changed.")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    text = resources.files("znote").joinpath("config.example.toml").read_text(encoding="utf-8")
    if not sys.platform.startswith("linux") or not shutil.which("voxtype"):  # voxtype is Linux only: whisper.cpp elsewhere
        text = text.replace('backend = "voxtype"    #', 'backend = "whisper.cpp"   # set model below to the file you downloaded.', 1)
        text = text.replace('# model = "~/whisper-models/ggml-base.en.bin"', 'model = "~/whisper-models/ggml-base.en.bin"', 1)
    path.write_text(text, encoding="utf-8")
    print(f"Wrote {path}. Open it, set your vault path and your name, then run `znote doctor`.")
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    cfg = _config(args)
    if cfg.calendar_source != "graph":
        print("This config reads no calendar (source = \"none\"), so there is nothing to sign in to." if cfg.calendar_source == "none"
              else "This config reads the calendar from a fixture file, so there is nothing to sign in to.")
        return 0
    if args.action == "login":
        (graph.login_device if args.device or cfg.graph_login == "device" else graph.login_browser)(cfg)
        print(f"Signed in. Permission: {cfg.graph_scope} (read-only). Try `znote upcoming --all`.")
    elif args.action == "logout":
        print("Signed out. The saved sign-in was deleted from this computer." if graph.logout(cfg) else "There was no saved sign-in.")
        print("To end the access on Microsoft's side as well, delete the app registration (docs/microsoft-setup.md).")
    else:
        scope = graph.signed_in_scope(cfg)
        if scope and scope != cfg.graph_scope:
            print(f"Signed in with {scope}, but the config asks for {cfg.graph_scope}. Run `znote auth login`.")
        else:
            print(f"Signed in with {scope}." if scope else "Not signed in. Run `znote auth login`.")
    return 0


def cmd_upcoming(args: argparse.Namespace) -> int:
    cfg = _config(args)
    if cfg.calendar_source == "none":
        print('No calendar ([calendar] source = "none"): every Zoom recording or transcript znote finds becomes a note of its own. There is nothing to preview.')
        return 0
    now = _now(args, cfg)
    days = args.days or cfg.lookahead_days
    # from as far back as `znote run` reads, so that a series sharing a title in the past window shows up here too
    raw = pipeline.fetch_calendar(cfg, now - timedelta(days=cfg.lookback_days), now + timedelta(days=days))
    print(report.upcoming(cfg, [parse_event(item, "preview") for item in raw], now, days, args.all))
    if cfg.calendar_source == "graph" and raw:
        print(f"\n{report.fields_seen(raw)}  (permission: {cfg.graph_scope})")
    return 0


def _find_event(cfg: Config, now: datetime, short: str) -> Event:
    for days in (max(cfg.lookahead_days, 35), 366):  # the usual weeks first, then the year `upcoming --days` can show
        for event in _events(cfg, now, days):
            if event.short == short.strip().lower():
                return event
    raise ConfigError(f"No upcoming meeting has the ID {short!r}. Run `znote upcoming --all` to see the IDs.")


def cmd_series(args: argparse.Namespace) -> int:
    cfg = _config(args)
    if cfg.calendar_source == "none" and args.action in ("add", "pin"):
        raise ConfigError('Without a calendar ([calendar] source = "none") a series is written into the config by hand: a name and a kind are enough. It gives its kind to recordings whose Zoom title is that name.')
    if args.action == "list":
        for series in cfg.series:
            pinned = "pinned" if series.series_id else "matched by subject"
            print(f"  {'on ' if series.enabled else 'off'}  {series.name:<28} {series.kind:<13} {series.organizer:<34} {pinned}")
        if not cfg.series:
            print("No series yet. Preview with `znote upcoming --all`, then `znote series add ID`.")
    elif args.action in ("enable", "pause"):
        name = cfg.find_series(args.target).name
        config_module.set_series_key(cfg.path, name, "enabled", args.action == "enable")
        print(f"{name}: {'following again' if args.action == 'enable' else 'paused. Nothing is followed or written for it'}.")
    elif args.action == "pin":
        series = cfg.find_series(args.target)
        events = sorted(_events(cfg, _now(args, cfg), max(cfg.lookahead_days, 35)), key=lambda e: e.start)
        others = {s.series_id for s in cfg.series if s.series_id and s.name != series.name}
        if args.meeting:
            event = next((e for e in events if e.short == args.meeting.strip().lower()), None) or _find_event(cfg, _now(args, cfg), args.meeting)
            if not event.series_id:
                raise ConfigError("That meeting is a one-off. Only recurring series can be followed.")
            if event.organizer_email != series.organizer:
                raise ConfigError(f"That meeting is organized by {event.organizer_email}, but {series.name!r} follows {series.organizer}.")
            if event.series_id in others:
                raise ConfigError("That meeting's series is already followed under another name. See `znote series list`.")
        else:
            if series.series_id:  # your earlier choice is replaced only by a new choice, never by a title search
                raise ConfigError(
                    f"{series.name!r} is already pinned to an Outlook series. To pin it to another one, "
                    f"give a meeting ID of that one: znote series pin {shell_word(series.name)} ID (the IDs: znote upcoming --all)."
                )
            wanted = title_key(series.organizer, series.subject or series.name)
            twins: dict[str, Event] = {}
            for e in events:
                titles = (title_key(e.organizer_email, e.raw_subject), title_key(e.organizer_email, e.subject), title_key(e.organizer_email, e.series_subject))
                if e.series_id and e.series_id not in others and wanted in titles:  # also a series whose meetings in view were renamed
                    twins.setdefault(e.series_id, e)
            if not twins:
                raise ConfigError(f"No upcoming occurrence of {series.name!r} was found to pin.")
            if len(twins) > 1:  # never guess between two series that share a title
                choices = [f"  znote series pin {shell_word(series.name)} {e.short}   ({strf(e.start.astimezone(cfg.tz), '%a %b %-d %-I:%M %p')})" for e in twins.values()]
                raise ConfigError(f"{series.organizer} has {len(twins)} recurring series titled like {series.name!r}. Pick one by a meeting ID:\n" + "\n".join(choices))
            event = next(iter(twins.values()))
        config_module.set_series_key(cfg.path, series.name, "series_id", event.series_id)
        print(f"{series.name}: pinned to the Outlook series of the meeting on {strf(event.start.astimezone(cfg.tz), '%a %b %-d %-I:%M %p')}. A changed title no longer matters.")
    else:  # add
        event = _find_event(cfg, _now(args, cfg), args.target)
        if not event.series_id:
            raise ConfigError("That meeting is a one-off. Only recurring series can be followed.")
        name = args.name or event.subject
        if name.strip().casefold() == pipeline.CALLS.casefold():
            raise ConfigError(f'"{pipeline.CALLS}" is the name znote gives calls that are no followed meeting. Give this series another name with --name.')
        if any(s.name.casefold() == name.casefold() for s in cfg.series):
            raise ConfigError(f"A series named {name!r} already exists. Give this one another name with --name.")
        same = next((s for s in cfg.series if s.series_id and s.series_id == event.series_id), None)
        if same is not None:
            raise ConfigError(f"That series is already followed as {same.name!r}. See `znote series list`, and rename it in the config if you want another name.")
        config_module.append_series(cfg.path, Series(name=name, organizer=event.organizer_email, subject=event.subject, series_id=event.series_id, who=args.who or "", topic=args.topic or "", kind=args.kind))
        print(f"Now following {printable(name)!r} (organizer {printable(event.organizer_email)}). Pause it with: znote series pause {shell_word(name)}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = _config(args)
    now = _now(args, cfg)
    result = pipeline.run(cfg, now, force_calendar=args.calendar)
    for line in result.lines or ["Nothing new."]:
        print(line)
    return 1 if result.failures else 0  # a new problem makes the timer's failure alert fire, once


def cmd_status(args: argparse.Namespace) -> int:
    cfg = _config(args)
    print(demo.status_text(cfg, _now(args, cfg), timer=_timer_state(), show_all=args.all))
    return 0


def cmd_assign(args: argparse.Namespace) -> int:
    cfg = _config(args)
    now = _now(args, cfg)
    path = Path(args.file).expanduser().resolve()
    if not path.exists():
        raise ConfigError(f"No such file or folder: {path}")
    with State(cfg.state_dir) as state:
        row = state.by_short(args.id)
        if row is None:
            raise ConfigError(f"No followed meeting has the ID {args.id!r}. Run `znote status --all` to see the IDs.")
        print(pipeline.reassign(cfg, state, now, path, row, add=args.add), "Run `znote run` to process it now.")
    return 0


def cmd_summarize(args: argparse.Namespace) -> int:
    cfg = _config(args)
    now = _now(args, cfg)
    if args.id:
        model = pipeline.make_model(cfg)
        if model is None:
            raise ConfigError("Local summaries are turned off in the config ([summary] backend).")
        try:
            model.ready()  # check first: the old summary is only dropped when a new one can be made
        except Unavailable as why:
            raise ConfigError(f"The summary was left as it is, because {why}.") from why
        finally:
            model.close()
        with State(cfg.state_dir) as state:
            row = state.by_short(args.id)
            if row is None:
                raise ConfigError(f"No followed meeting has the ID {args.id!r}.")
            saved = pipeline._cached_for(pipeline._work(cfg, row)) == row["used_set"] != ""
            if row["state"] not in ("done", "pending_summary") and not (row["state"] == "failed" and saved):
                raise ConfigError(f"{row['series']} has no transcript to summarize yet ({pipeline.STATUS_TEXT[row['state']].lower()}).")
            for old in (cfg.state_dir / "work" / row["short"]).glob("summary-*.json"):
                old.unlink()
            state.update_occurrence(row["key"], now, state="pending_summary", detail="a new summary was requested", note_stale=1)
    result = pipeline.run(cfg, now)
    for line in result.lines or ["No summary was pending."]:
        print(line)
    return 1 if result.failures else 0


# ---- the timer -------------------------------------------------------------------------------


def _systemctl(*parts: str) -> subprocess.CompletedProcess:
    if not shutil.which("systemctl"):
        raise ConfigError("`systemctl` was not found. The timer needs systemd. Without it, run `znote run` from cron or by hand.")
    return subprocess.run(["systemctl", "--user", *parts], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


def scheduler() -> str:
    """What runs znote every 5 minutes here: systemd (Linux), launchd (macOS) or schtasks (Windows)."""
    if sys.platform == "darwin":
        return "launchd"
    return "schtasks" if os.name == "nt" else "systemd"


def _command(parts: list[str]) -> subprocess.CompletedProcess:
    if not shutil.which(parts[0]):
        raise ConfigError(f"`{parts[0]}` was not found. Run `znote run` by hand, or from a scheduler of your own.")
    return subprocess.run(parts, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


def znote_command() -> list[str]:
    """How a scheduler starts znote: the `znote` program, or `python -m znote` when it is not on the PATH."""
    found = shutil.which("znote")
    return [os.path.normpath(found)] if found else [sys.executable, "-m", "znote"]


def render_launch_agent(program: list[str], config_path: Path, log: Path, path_env: str) -> str:
    """The launchd job (macOS) that runs `znote run` every 5 minutes, at low priority."""
    job = {
        "Label": "org.znote.run",
        "ProgramArguments": [*program, "--config", str(config_path), "run"],
        "StartInterval": 300,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "Nice": 10,
        "EnvironmentVariables": {"PATH": path_env},  # launchd starts with a bare PATH, without Homebrew's ffmpeg, ollama and whisper-cli
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
    }
    return plistlib.dumps(job).decode()


def task_command(python: Path, config_path: Path) -> str:
    """The Windows scheduled task's command. pythonw runs it without opening a window every 5 minutes."""
    windowless = python.with_name("pythonw.exe")
    return f'"{windowless if windowless.exists() else python}" -m znote --config "{config_path}" run'


def _timer_state() -> str:
    kind = scheduler()
    try:
        if kind == "launchd":
            on = _command(["launchctl", "print", f"gui/{os.getuid()}/org.znote.run"]).returncode == 0
        elif kind == "schtasks":
            on = _command(["schtasks", "/Query", "/TN", TASK_NAME]).returncode == 0
        elif not shutil.which("systemctl"):
            return "systemd not found"
        else:
            on = _systemctl("is-enabled", "znote.timer").stdout.strip() == "enabled" and _systemctl("is-active", "znote.timer").stdout.strip() == "active"
    except ConfigError as err:
        return str(err)
    return "on (every 5 minutes). Turn off with: znote auto off" if on else "off. Turn on with: znote auto on"


def render_service(program: str | list[str], config_path: Path, alert_on_failure: bool, unit: str = "znote.service") -> str:
    """The text of a znote systemd unit (znote.service or znote-recorder.service) for this program and config file.

    `program` is the `znote` program, or the words that start it (python, -m, znote): see znote_command().
    """
    words = [program] if isinstance(program, str) else list(program)
    for value in (*words, str(config_path)):
        if any(ch in value for ch in '"\\\n'):
            raise ConfigError(f"Cannot put this path in a systemd unit, it contains a quote, backslash or line break: {value}")
    text = resources.files("znote").joinpath("units").joinpath(unit).read_text(encoding="utf-8")
    # Each word is quoted. "%" starts a systemd specifier, so a literal percent sign is written "%%".
    start = " ".join(f'"{word.replace("%", "%%")}"' for word in words)
    text = text.replace('"@PROGRAM@"', start).replace("@CONFIG@", str(config_path).replace("%", "%%"))
    return text.replace("@ONFAILURE@\n", "OnFailure=notify-failure@%n.service\n" if alert_on_failure else "")


def cmd_auto(args: argparse.Namespace) -> int:
    if args.action == "status":
        print(f"Auto-run: {_timer_state()}")
        return 0
    kind = scheduler()
    if args.action == "off":
        if kind == "launchd":
            done = _command(["launchctl", "bootout", f"gui/{os.getuid()}", str(LAUNCH_AGENT)])
            LAUNCH_AGENT.unlink(missing_ok=True)
            print(f"Ran: launchctl bootout gui/{os.getuid()} {LAUNCH_AGENT}")
        elif kind == "schtasks":
            done = _command(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
            print(f"Ran: schtasks /Delete /TN {TASK_NAME} /F")
        else:
            done = _systemctl("disable", "--now", "znote.timer")
            print("Ran: systemctl --user disable --now znote.timer")
        print("Auto-run is off. Nothing runs until you type `znote run` or `znote auto on`." if done.returncode == 0 else done.stderr.strip())
        return done.returncode
    cfg = _config(args)  # fail early if the config is broken
    program = znote_command()  # the `znote` program, or python -m znote when it is not on the PATH
    if kind == "launchd":
        LAUNCH_AGENT.parent.mkdir(parents=True, exist_ok=True)
        LAUNCH_AGENT.write_text(render_launch_agent(znote_command(), cfg.path, cfg.state_dir / "auto-run.log", os.environ.get("PATH", "")), encoding="utf-8")
        _command(["launchctl", "bootout", f"gui/{os.getuid()}", str(LAUNCH_AGENT)])  # an older copy, if one is loaded
        done = _command(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(LAUNCH_AGENT)])
        print(f"Wrote {LAUNCH_AGENT}")
        print(f"Ran: launchctl bootstrap gui/{os.getuid()} {LAUNCH_AGENT}")
    elif kind == "schtasks":
        done = _command(["schtasks", "/Create", "/TN", TASK_NAME, "/SC", "MINUTE", "/MO", "5", "/TR", task_command(Path(sys.executable), cfg.path), "/F"])
        print(f"Ran: schtasks /Create /TN {TASK_NAME} /SC MINUTE /MO 5 /F")
    if kind != "systemd":
        print("Auto-run is on: `znote run` every 5 minutes. Turn off with: znote auto off" if done.returncode == 0 else (done.stderr or done.stdout).strip())
        return done.returncode
    service = render_service(program, cfg.path, (UNIT_DIR / "notify-failure@.service").exists())
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    (UNIT_DIR / "znote.service").write_text(service, encoding="utf-8")
    (UNIT_DIR / "znote.timer").write_text(resources.files("znote").joinpath("units").joinpath("znote.timer").read_text(encoding="utf-8"))
    _systemctl("daemon-reload")
    done = _systemctl("enable", "--now", "znote.timer")
    print(f"Wrote {UNIT_DIR / 'znote.service'} and znote.timer")
    print("Ran: systemctl --user enable --now znote.timer")
    print("Auto-run is on: `znote run` every 5 minutes. Turn off with: znote auto off" if done.returncode == 0 else done.stderr.strip())
    return done.returncode


# ---- recording this computer's audio ---------------------------------------------------------


def _recorder_state() -> str:
    if not shutil.which("systemctl"):
        return "systemd not found"
    active = _systemctl("is-active", "znote-recorder.service").stdout.strip() == "active"
    return "on. Turn off with: znote record off" if active else "off. Turn on with: znote record on"


def _ask_recorder(cfg: Config | None, args: argparse.Namespace, folder: Path | None = None) -> int:
    """`znote record stop` and `discard`: ask the watcher through its folder, and say what happens.

    `folder` is the running recorder's folder when the config cannot be read.
    """
    from . import recorder

    discard_it = args.action == "discard"
    waits = recorder.waiting(cfg, folder)
    which = recorder.request_stop(cfg, _now(args, cfg), discard_it=discard_it, folder=folder)
    what = "call" if which == pipeline.CALLS else "meeting"
    if not which:
        print("Nothing is being recorded.")
    elif waits:
        done = "deleted. Nothing of it is kept" if discard_it else "filed now"
        print(f"What was recorded of {which} in this call is {done}, and nothing more is recorded until the call is over.")
    elif discard_it:
        print(f"Stopping and deleting the recording of {which}. Nothing of it is kept, and it is not started again for this {what}.")
    else:
        print(f"Stopping the recording of {which}. It is not started again for this {what}.")
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    from . import recorder  # imported here: only this command needs it

    if args.action == "off":
        folder = recorder.running_folder()
        if folder is not None:
            recorder.turn_off(folder)  # off, not a restart: it files what it has
        done = _systemctl("disable", "--now", "znote-recorder.service")  # waits until the recorder has stopped
        print("Ran: systemctl --user disable --now znote-recorder.service")
        if done.returncode != 0:
            print(done.stderr.strip())
            return done.returncode
        try:
            cfg = _config(args)
            recorder.file_leftovers(cfg, _now(args, cfg))  # what a recorder that was not running left behind
        except Exception as err:  # noqa: BLE001  off must work whatever is wrong with the config
            print(f"The config could not be read ({err}), so anything the recorder left in its private folder stays there. Fix it, then run: znote record off")
            return 0
        print("The recorder is off. What it had recorded is filed, and nothing more is recorded.")
        return 0
    if args.action in ("stop", "discard"):
        try:
            cfg = _config(args)
        except Exception as err:  # noqa: BLE001  a stop must work whatever is wrong with the config
            print(f"The config could not be read: {err}")
            folder = recorder.running_folder()  # the running recorder said where it keeps its files
            if folder is not None:
                return _ask_recorder(None, args, folder)
            if args.action == "discard":  # stopping the service would file the recording: never for a discard
                print("No running recorder was found, so nothing is being recorded.")
                return 0
            done = _systemctl("stop", "znote-recorder.service")
            print("No running recorder was found. Ran: systemctl --user stop znote-recorder.service, to be sure.")
            print("Anything it recorded stays in its private folder. Fix the config, then go on with: znote record on (or file it with: znote record off)")
            return done.returncode
        return _ask_recorder(cfg, args)
    cfg = _config(args)
    if args.action in ("add", "remove"):
        if not args.series:
            raise ConfigError(f"Name the series: znote record {args.action} NAME")
        series = cfg.find_series(args.series)
        config_module.set_series_key(cfg.path, series.name, "record", args.action == "add")
        if args.action == "add":
            print(f"{series.name}: recorded on this computer while you attend, once the recorder is on (znote record on).")
            print(recorder.scope(cfg))
            print(f'No one in the meeting sees a notice. Tell the group, for example in the chat: "{recorder.TELL_THE_GROUP}"')
        else:
            print(f"{series.name}: no longer recorded.")
        return 0
    if args.action in ("watch", "on") and not sys.platform.startswith("linux"):
        raise ConfigError("The recorder works on Linux only for now: it finds Zoom's audio through PipeWire or PulseAudio.")
    if args.action == "watch":
        recorder.watch(cfg.path)
        return 0
    if args.action == "on":
        for tool in ("ffmpeg", "pactl"):
            if not shutil.which(tool):
                raise ConfigError(f"`{tool}` was not found. The recorder needs ffmpeg and pactl (PipeWire or PulseAudio).")
        program = znote_command()  # the `znote` program, or python -m znote when it is not on the PATH
        UNIT_DIR.mkdir(parents=True, exist_ok=True)
        (UNIT_DIR / "znote-recorder.service").write_text(render_service(program, cfg.path, False, "znote-recorder.service"), encoding="utf-8")
        _systemctl("daemon-reload")
        done = _systemctl("enable", "--now", "znote-recorder.service")
        print(f"Wrote {UNIT_DIR / 'znote-recorder.service'}")
        print("Ran: systemctl --user enable --now znote-recorder.service")
        if done.returncode != 0:
            print(done.stderr.strip())
            return done.returncode
        print("The recorder is on. Turn off with: znote record off")
    recordable = [s.name for s in cfg.series if s.record and s.enabled]
    print(f"Recorder: {_recorder_state()}")
    print(f"Series recorded: {', '.join(recordable) if recordable else 'none. Add one with: znote record add NAME'}")
    if "on (every" not in _timer_state():
        print("The recorder learns when meetings are from the calendar readings of `znote run`, and the 5-minute timer that runs it is off. Turn it on with: znote auto on")
    try:
        about = json.loads((recorder.staging(cfg) / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        about = None
    if isinstance(about, dict):
        what = printable(f"{about.get('series', '')} ({about.get('subject', '')})")[:200]
        if about.get("waiting"):
            print(f"Waiting for the call to end: {what}. What was recorded in it is filed then. To delete it all instead: {recorder.discard_command(cfg)}")
        else:
            print(f"Recording now: {what}")
    call = recorder.find_call()
    print(f"Zoom call audio on this computer: {'found (speaker ' + call.speaker + ', microphone ' + call.microphone + ')' if call else 'none right now'}")
    print(f"What is recorded: {recorder.scope(cfg)}")
    if cfg.recorder_every_call:
        print("Every call: on. Every Zoom call you join is recorded, also one that is not a followed meeting, and gets a note.")
        print(f"A patient or private call? Stop and delete its recording with: {recorder.discard_command(cfg)}")
    else:
        print("Every call: off. Only marked meetings are recorded ([recorder] every_call = true records every call).")
    print(f'No one in the meeting sees a notice. Tell the group, for example in the chat: "{recorder.TELL_THE_GROUP}"')
    return 0


# ---- doctor ----------------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _config(args)
    rows: list[tuple[str, str, str]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        rows.append(("ok  " if ok else "FIX ", name, detail))

    check("Config", True, str(cfg.path))
    placeholder = any(name.lower().startswith("your ") for name in cfg.me_names)
    check("Your names", not placeholder, ", ".join(cfg.me_names) if not placeholder else "still the example names. Set [me] names to what transcripts call you")
    if cfg.vault.is_dir():
        check("Vault", True, f"notes go to {cfg.notes_dir}" + ("" if cfg.notes_dir.exists() else " (made with the first note)"))
    else:
        check("Vault", False, f"folder not found: {cfg.vault}. Set [notes] vault to your Obsidian vault")
    found = cfg.recordings_dir.is_dir()
    check("Zoom recording folder", True, str(cfg.recordings_dir) if found else f"{cfg.recordings_dir} is not there yet. Zoom makes it with your first recording")
    if cfg.inbox.exists() and not cfg.inbox.is_dir():
        check("Inbox", False, f"{cfg.inbox} is a file, not a folder. Set [inbox] path to a folder")
    else:
        check("Inbox", True, f"{cfg.inbox} (made when first needed)" if not cfg.inbox.exists() else str(cfg.inbox))
    if cfg.calendar_source == "none":
        check("Calendar", True, "none: every Zoom recording or transcript becomes a note of its own (no Microsoft setup)")
    elif cfg.calendar_source == "fixture":
        check("Calendar", bool(cfg.calendar_fixture and cfg.calendar_fixture.exists()), f"fixture file {cfg.calendar_fixture}")
    else:  # in the order you do them
        scope = graph.signed_in_scope(cfg)
        ready = bool(cfg.graph_tenant and cfg.graph_client_id)
        check("Calendar app registration", ready, "tenant and client_id are set" if ready else "set [graph] tenant and client_id (see docs/microsoft-setup.md)")
        stale = bool(scope) and scope != cfg.graph_scope  # the config asks for another permission than the saved sign-in has
        if stale:
            check("Calendar sign-in", False, f"signed in with {scope}, but the config asks for {cfg.graph_scope}. Run `znote auth login`")
        else:
            check("Calendar sign-in", bool(scope), f"signed in, {scope}" if scope else "run `znote auth login`" if ready else "after the app registration: `znote auth login`")
    on, paused = sum(s.enabled for s in cfg.series), sum(not s.enabled for s in cfg.series)
    if cfg.calendar_source == "none":
        check("Series (optional)", True, f"{on} give a kind to recordings with their title" if cfg.series else "none. Every recording gets the general kind")
    else:
        check("Series to follow", bool(on), f"{on} on, {paused} paused" if cfg.series else "none yet. After sign-in: `znote upcoming --all`, then `znote series add ID`")
    problem = whisper.check(cfg.whisper_command) if cfg.whisper_backend != "none" else "turned off in the config"
    check("Local speech to text", problem is None, whisper.model_name(cfg.whisper_command) if problem is None else problem)
    if cfg.summary_backend == "ollama":
        model = Ollama(cfg.summary_url, cfg.summary_model, autostart=False)
        try:
            model.ready()
            check("Local summary model", True, f"{cfg.summary_model} at {cfg.summary_url}")
        except Unavailable as why:
            hint = " (znote starts Ollama itself when it needs it)" if "no local model server" in str(why) and cfg.summary_autostart and shutil.which("ollama") else ""
            check("Local summary model", bool(hint), f"{why}{hint}")
    else:
        check("Local summary model", False, "turned off in the config. Transcripts are saved without a summary")
    check("Auto-run", True, _timer_state())
    check("Live capture in Zoom", True, "not used. Zoom's live routes need paid credits and host approval (docs/zoom-options.md)")
    for mark, name, detail in rows:
        print(f"  {mark} {name:<28} {detail}")
    return 0 if all(mark.startswith("ok") for mark, _, _ in rows) else 1


# ---- entry point -----------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="znote", description="Personal Zoom notetaker. Everything runs on this computer.")
    parser.add_argument("--version", action="version", version=f"znote {__version__}")
    parser.add_argument("--config", help="config file to use (default: ~/.config/znote/config.toml)")
    parser.add_argument("--demo", action="store_true", help="use the demo sandbox made by `znote demo`")
    parser.add_argument("--now", help=argparse.SUPPRESS)  # pinned clock for the demo and tests
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("demo", help="run the synthetic end-to-end demo")
    p.add_argument("--no-model", action="store_true", help="skip the local language model")
    p.add_argument("--dir", help="sandbox folder (default: ~/.cache/znote-demo)")
    p.set_defaults(func=cmd_demo)

    sub.add_parser("init", help="create the config file").set_defaults(func=cmd_init)

    p = sub.add_parser("auth", help="sign in to Microsoft for calendar reading")
    p.add_argument("action", choices=["login", "status", "logout"])
    p.add_argument("--device", action="store_true", help="sign in with a device code instead of the browser")
    p.set_defaults(func=cmd_auth)

    p = sub.add_parser("upcoming", help="preview upcoming meetings (dry run)")
    p.add_argument("--days", type=int, help="how many days ahead")
    p.add_argument("--all", action="store_true", help="also list recurring meetings that are not followed")
    p.set_defaults(func=cmd_upcoming)

    p = sub.add_parser("series", help="list, add, enable or pause a followed series")
    p.add_argument("action", choices=["list", "add", "enable", "pause", "pin"], nargs="?", default="list")
    p.add_argument("target", nargs="?", help="series name, or a meeting ID for `add`")
    p.add_argument("meeting", nargs="?", help="for `pin`: one meeting's ID from `znote upcoming --all`, to pick its series")
    p.add_argument("--name", help="your own label for an added series")
    p.add_argument("--who", help="<who> part of the note file name")
    p.add_argument("--topic", help="<topic> part of the note file name")
    p.add_argument("--kind", choices=sorted(KINDS), default=DEFAULT_KIND, help="what kind of research meeting it is")
    p.set_defaults(func=cmd_series)

    p = sub.add_parser("run", help="one pass now")
    p.add_argument("--calendar", action="store_true", help="read the calendar even if it was read recently")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("status", help="what every followed meeting is waiting for")
    p.add_argument("--all", action="store_true", help="include older and later meetings")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("auto", help="turn the 5-minute timer on or off")
    p.add_argument("action", choices=["on", "off", "status"])
    p.set_defaults(func=cmd_auto)

    p = sub.add_parser("record", help="record this computer's audio during followed Zoom meetings you attend (series with record = true)")
    p.add_argument("action", choices=["status", "on", "off", "add", "remove", "stop", "discard", "watch"], nargs="?", default="status")
    p.add_argument("series", nargs="?", help="for `add` and `remove`: the series name")
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("assign", help="attach a file or folder to a meeting by hand. It replaces what the meeting was built from")
    p.add_argument("file")
    p.add_argument("id")
    p.add_argument("--add", action="store_true", help="use it together with what the meeting already has (a second part of the same kind)")
    p.set_defaults(func=cmd_assign)

    p = sub.add_parser("summarize", help="retry pending summaries, or redo the summary of one meeting")
    p.add_argument("id", nargs="?")
    p.set_defaults(func=cmd_summarize)

    sub.add_parser("doctor", help="check the setup").set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    if not (sys.argv[1:] if argv is None else argv):
        parser.print_help()  # `znote` on its own: show what it can do
        print("\nNew here? Start with `znote demo`, then `znote init`.")
        return 0
    args = parser.parse_args(argv)
    if args.command == "series" and args.action != "list" and not args.target:
        print("znote: that needs a series name (or a meeting ID for `add`).", file=sys.stderr)
        return 2
    try:
        return args.func(args)
    except (ConfigError, graph.GraphError, Busy) as err:
        print(f"znote: {err}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("znote: stopped. Nothing is lost. The next run continues from here.", file=sys.stderr)
        return 130
    except Exception as err:  # noqa: BLE001 (a bug: say so in one line, with the way to get the details)
        if os.environ.get("ZNOTE_DEBUG"):
            raise
        print(f"znote: unexpected error ({type(err).__name__}: {redact(str(err))}). Set ZNOTE_DEBUG=1 and run again for the full trace.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
