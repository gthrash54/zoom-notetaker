"""Two recurring series from one organizer with the same title (Codex round 19).

A morning and a noon cohort can both be called "Rivera Lab Meeting". A series followed by its
title alone cannot tell them apart, so znote follows neither until one is pinned, says so once,
and `series pin` asks for a meeting ID instead of guessing.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from znote import config as config_module
from znote import demo, pipeline, report
from znote.cli import main
from znote.config import Config
from znote.events import match_series, parse_event, shared_titles
from znote.state import State

NOW = "2026-11-30T08:00"
LAB = "AAMkDEMO-series-rivera-lab-meeting"
NOON = "AAMkDEMO-series-rivera-noon"


def _later(stamp: str, hours: int) -> str:
    """A Graph time string moved by some hours, in the same format."""
    moved = datetime.fromisoformat(stamp[:19]) + timedelta(hours=hours)
    return moved.strftime("%Y-%m-%dT%H:%M:%S") + stamp[19:]


def _with_noon_twin(subject: str | None = None, series_id: str = NOON) -> tuple[list[dict], list[dict]]:
    """The demo calendar, and the same calendar with a second lab meeting series three hours later."""
    raw = demo.calendar(1)["value"]
    if subject:
        raw = [dict(e, subject=subject) if e.get("seriesMasterId") == LAB else e for e in raw]
    twins = []
    for event in (e for e in raw if e.get("seriesMasterId") == LAB):
        twin = json.loads(json.dumps(event))
        twin["id"], twin["seriesMasterId"] = event["id"] + "-noon", series_id
        for key in ("start", "end"):
            twin[key] = dict(event[key], dateTime=_later(event[key]["dateTime"], 3))
        if event.get("originalStart"):
            twin["originalStart"] = _later(event["originalStart"], 3)
        twins.append(twin)
    return raw, raw + twins


def _follow_by_title(cfg: Config, subject: str = "Rivera Lab Meeting") -> Config:
    """The lab meeting entry written by hand: matched by its title, no pinned series ID."""
    text = cfg.path.read_text().replace(f'series_id = "{LAB}"', f'subject = "{subject}"')
    cfg.path.write_text(text)
    return config_module.load(cfg.path)


def _sync(cfg: Config, raw: list[dict]) -> pipeline.Report:
    out = pipeline.Report()
    with State(cfg.state_dir) as state:
        pipeline.sync_calendar(cfg, state, demo.local("2026-11-30 08:00"), out, lambda *_: raw, force=True)
    return out


def _keys(cfg: Config) -> dict[str, str]:
    with State(cfg.state_dir) as state:
        return {row["key"]: row["cal_status"] for row in state.occurrences("series = ?", ("Rivera Lab Meeting",))}


def test_two_series_with_one_title_are_both_held_back(cfg: Config) -> None:
    cfg = _follow_by_title(cfg)
    _, both = _with_noon_twin()
    events = [parse_event(e, "s") for e in both]
    assert shared_titles(events, cfg.series)
    assert all(match_series(e, cfg.series, shared_titles(events, cfg.series)) is None for e in events if e.series_id in (LAB, NOON))

    shown = report.upcoming(cfg, events, demo.local("2026-11-30 08:00"), 15, True)
    followed = shown[: shown.index("NOT FOLLOWED")]
    assert "Rivera Lab Meeting     accepted" not in followed  # neither is followed
    assert "has 2 recurring series with this title. No new meeting of either is followed until you pick one" in followed
    assert followed.count("znote series pin 'Rivera Lab Meeting' ") == 2  # one command per series, with a meeting ID
    assert shown[shown.index("NOT FOLLOWED") :].count("Rivera Lab Meeting") == 2  # both listed once, with their IDs

    told = _sync(cfg, both)
    assert _keys(cfg) == {}
    assert any("follows a series by its title" in line for line in told.lines) and told.failures == 1
    again = _sync(cfg, both)
    assert not again.lines and again.failures == 0  # said once


def test_meetings_followed_before_the_twin_appeared_stay_and_none_are_added(cfg: Config) -> None:
    cfg = _follow_by_title(cfg)
    one, both = _with_noon_twin()
    _sync(cfg, one)
    before = _keys(cfg)
    assert before and all(LAB in key for key in before)
    _sync(cfg, both)
    after = _keys(cfg)
    assert after.keys() == before.keys()  # the noon series added nothing
    assert "removed" not in after.values()  # and the morning meetings were not called deleted


def test_series_pin_asks_which_one_and_pins_the_meeting_you_name(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    cfg = _follow_by_title(cfg)
    _, both = _with_noon_twin()
    (Path(cfg.path).parent / "calendar.json").write_text(json.dumps({"value": both}))
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting"]) == 2
    said = capsys.readouterr().err
    assert "has 2 recurring series titled like 'Rivera Lab Meeting'. Pick one by a meeting ID" in said
    assert config_module.load(cfg.path).find_series("Rivera Lab Meeting").series_id == ""  # nothing guessed

    noon = next(parse_event(e, "preview") for e in both if e.get("seriesMasterId") == NOON and e["start"]["dateTime"] >= "2026-11-30T19")
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting", noon.short]) == 0
    pinned = config_module.load(cfg.path)
    assert pinned.find_series("Rivera Lab Meeting").series_id == NOON
    events = [parse_event(e, "s") for e in both]
    shared = shared_titles(events, pinned.series)
    assert {e.series_id for e in events if match_series(e, pinned.series, shared)} >= {NOON}
    assert not any(match_series(e, pinned.series, shared) for e in events if e.series_id == LAB)  # the morning series stays unfollowed

    other = next(parse_event(e, "preview") for e in both if e.get("organizer", {}).get("emailAddress", {}).get("address") != "dana.rivera@example.edu" and e.get("seriesMasterId"))
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting", other.short]) == 2  # another organizer's meeting


def test_a_recreated_series_whose_title_held_a_pin_can_be_pinned_again(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    """`series add` saves the cleaned title. `series pin` must still find the new series by it."""
    raw, _ = _with_noon_twin(subject="Rivera Lab Meeting (PIN # 4821)")
    moved = [dict(e, seriesMasterId="AAMkDEMO-series-rivera-v2") if e.get("seriesMasterId") == LAB else e for e in raw]
    text = cfg.path.read_text().replace(f'series_id = "{LAB}"', f'series_id = "{LAB}"\nsubject = "Rivera Lab Meeting (PIN # [removed])"')
    cfg.path.write_text(text)
    cfg = config_module.load(cfg.path)
    shown = report.upcoming(cfg, [parse_event(e, "s") for e in moved], demo.local("2026-11-30 08:00"), 15, False)
    assert "If it replaced the old one: znote series pin 'Rivera Lab Meeting' " in shown
    (Path(cfg.path).parent / "calendar.json").write_text(json.dumps({"value": moved}))
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting"]) == 2  # a pin is changed by an ID only
    meeting = next(line for line in shown.splitlines() if "If it replaced the old one: znote series pin" in line).split()[-1]
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting", meeting]) == 0
    assert config_module.load(cfg.path).find_series("Rivera Lab Meeting").series_id == "AAMkDEMO-series-rivera-v2"


def test_a_twin_seen_only_in_the_past_days_still_gets_a_pin_command(cfg: Config) -> None:
    """The old series held its last meeting last week, the new one starts this week: pin the new one."""
    cfg = _follow_by_title(cfg)
    _, both = _with_noon_twin()
    past_noon = [e for e in both if e.get("seriesMasterId") == NOON][:1]
    past_noon = [dict(e, start=dict(e["start"], dateTime="2026-11-23T19:00:00.0000000"), end=dict(e["end"], dateTime="2026-11-23T20:00:00.0000000"),
                      originalStart="2026-11-23T19:00:00Z", id=e["id"] + "-past") for e in past_noon]  # fmt: skip
    one, _ = _with_noon_twin()
    events = [parse_event(e, "s") for e in one + past_noon]
    shown = report.upcoming(cfg, events, demo.local("2026-11-30 08:00"), 15, False)
    assert "has 2 recurring series with this title" in shown
    assert shown.count("znote series pin 'Rivera Lab Meeting' ") == 1  # the series with meetings ahead
    assert "1 of them had meetings only in the past days" in shown


def test_doctor_says_when_the_saved_sign_in_has_another_permission(cfg: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    from znote import graph

    cfg.path.write_text(cfg.path.read_text().replace('source = "fixture"', 'source = "graph"') + '\n[graph]\ntenant = "t"\nclient_id = "c"\nscope = "Calendars.Read"\n')
    monkeypatch.setattr(graph, "signed_in_scope", lambda cfg: "Calendars.ReadBasic")
    main(["--config", str(cfg.path), "doctor"])
    assert "signed in with Calendars.ReadBasic, but the config asks for Calendars.Read. Run `znote auth login`" in capsys.readouterr().out


def test_a_meeting_further_ahead_than_35_days_can_be_pinned_by_its_id(cfg: Config) -> None:
    cfg = _follow_by_title(cfg)
    raw, _ = _with_noon_twin()
    far = json.loads(json.dumps(next(e for e in raw if e.get("seriesMasterId") == LAB)))
    for key in ("start", "end"):
        far[key] = dict(far[key], dateTime=far[key]["dateTime"].replace("2026-11-30", "2027-01-15"))
    far["originalStart"], far["id"], far["seriesMasterId"] = "2027-01-15T16:00:00Z", far["id"] + "-far", "AAMkDEMO-series-rivera-spring"
    (Path(cfg.path).parent / "calendar.json").write_text(json.dumps({"value": raw + [far]}))
    short = parse_event(far, "preview").short
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting", short]) == 0
    assert config_module.load(cfg.path).find_series("Rivera Lab Meeting").series_id == "AAMkDEMO-series-rivera-spring"


# ---- Codex round 36 ------------------------------------------------------------------------------


def _with_renamed_twin() -> dict:
    """The demo calendar with a second lab meeting series whose meetings in view were all renamed, and that series' own title."""
    _, both = _with_noon_twin()
    renamed = [dict(e, type="exception", subject="Rivera Lab Meeting: budget") if e.get("seriesMasterId") == NOON else e for e in both]
    return {"value": renamed, "masters": {NOON: {"subject": "Rivera Lab Meeting"}}}


def test_series_pin_asks_also_when_the_twin_series_was_renamed(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    cfg = _follow_by_title(cfg)
    (Path(cfg.path).parent / "calendar.json").write_text(json.dumps(_with_renamed_twin()))
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting"]) == 2  # never a guess
    assert "2 recurring series titled like" in capsys.readouterr().err
    assert main(["--config", str(cfg.path), "--now", NOW, "upcoming", "--all"]) == 0
    hints = [line for line in capsys.readouterr().out.splitlines() if "znote series pin" in line]
    assert len(hints) == 2  # one command for each series, also the renamed one


def test_a_series_followed_by_title_keeps_its_renamed_meetings(cfg: Config) -> None:
    cfg = _follow_by_title(cfg)
    raw = demo.calendar(1)["value"]
    first = next(e for e in raw if e.get("seriesMasterId") == LAB)
    renamed = [dict(e, type="exception", subject="Rivera Lab Meeting: guest talk") if e is first else e for e in raw]
    events = [parse_event(item, "salt") for item in pipeline.with_series_titles(cfg, renamed, lambda ids: {})]
    shared = shared_titles(events, cfg.series)
    talk = next(e for e in events if e.raw_subject == "Rivera Lab Meeting: guest talk")
    assert match_series(talk, cfg.series, shared) is not None and match_series(talk, cfg.series, shared).name == "Rivera Lab Meeting"


def test_series_pin_without_an_id_never_replaces_a_pin_that_still_has_meetings(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    raw, _ = _with_noon_twin()
    (Path(cfg.path).parent / "calendar.json").write_text(json.dumps({"value": raw}))
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting"]) == 2  # pinned in the demo config
    assert "already pinned" in capsys.readouterr().err
    assert config_module.load(cfg.path).find_series("Rivera Lab Meeting").series_id == LAB


def test_series_pin_without_an_id_keeps_a_pin_also_during_its_series_break(cfg: Config, capsys: pytest.CaptureFixture) -> None:
    _, both = _with_noon_twin()
    only_the_twin = [e for e in both if e.get("seriesMasterId") != LAB]  # the pinned series has no meetings in view
    (Path(cfg.path).parent / "calendar.json").write_text(json.dumps({"value": only_the_twin}))
    assert main(["--config", str(cfg.path), "--now", NOW, "series", "pin", "Rivera Lab Meeting"]) == 2
    assert "already pinned" in capsys.readouterr().err
    assert config_module.load(cfg.path).find_series("Rivera Lab Meeting").series_id == LAB
