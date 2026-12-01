"""Replay a local model's saved answers for one long, made-up meeting through znote's checks.

The meeting (tests/eval/long/meeting.vtt) runs 52 minutes and 553 lines, so the model read it
in seven parts. Its answers were saved (answers.json, from gemma3:4b on 2026-12-01), so no model
runs here. These tests fix how znote joins the parts: the overview covers the whole meeting,
answered questions are not listed as open, a later change is marked on what it changes, and a
request keeps the right owner. Line numbers below count from 1, as the note shows them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from znote.summarize import POINT_LISTS, Summary, _leaves_open, chunks, merge, verify
from znote.text import redact
from znote.transcript import Transcript, parse_transcript, redacted

HERE = Path(__file__).parent / "eval" / "long"
ME = ("Jamie", "Jamie Chen")


def _transcript() -> Transcript:
    """As the pipeline reads a saved transcript: links and labelled values out, parsed, then whole sentences."""
    return redacted(parse_transcript(redact((HERE / "meeting.vtt").read_text(encoding="utf-8")), "meeting.vtt"))


def _replay(answers: str) -> tuple[Summary, Transcript, list[dict]]:
    transcript = _transcript()
    parts = []
    for saved in json.loads((HERE / answers).read_text(encoding="utf-8")):
        first, last = (number - 1 for number in saved["lines"])
        raw = {key: (value if isinstance(value, list) else []) for key, value in saved["answer"].items()}
        for key in ("action_items", "deadlines", *POINT_LISTS):  # the model numbers lines from 1
            raw[key] = [dict(item, line=item["line"] - 1) for item in raw.get(key, []) if isinstance(item, dict) and isinstance(item.get("line"), int)]
        parts.append(verify(raw, transcript, first, last, ME))
    return merge(parts, "gemma3:4b", transcript), transcript, parts


@pytest.fixture(scope="module")
def replay() -> tuple[Summary, Transcript, list[dict]]:
    """The first run, made with the old cut points (the saved line ranges are used as they were)."""
    return _replay("answers.json")


@pytest.fixture(scope="module")
def second() -> tuple[Summary, Transcript, list[dict]]:
    """A second run, made with the current cut points."""
    return _replay("answers-run2.json")


def test_the_overview_covers_the_whole_meeting(replay: tuple[Summary, Transcript, list[dict]]) -> None:
    summary, _, parts = replay
    assert len(summary.overview) <= 8
    for part in parts:  # every part that has an overview sentence contributes its first one
        if part["overview"]:
            assert part["overview"][0] in summary.overview


def test_answered_questions_are_not_listed_as_open(replay: tuple[Summary, Transcript, list[dict]]) -> None:
    summary, _, _ = replay
    asked = {point.line + 1 for point in summary.questions}
    assert {250, 395, 473} <= asked  # still open at the end of the meeting
    assert not asked & {160, 255, 275, 281, 334, 456}  # each answered on the next line or the one after


def test_a_later_change_is_marked_on_what_it_changes(replay: tuple[Summary, Transcript, list[dict]]) -> None:
    summary, _, _ = replay
    later = {point.line + 1: point.later for point in [*summary.decisions, *summary.questions]}
    assert later[155] == 352 - 1  # "let's just drop M7" ... "Okay, then M7 stays in. Scratch what I said earlier"
    assert later[54] == 365 - 1  # "When is the progress report due?" ... "The progress report is due December 15th."
    headstages = next(a for a in summary.actions if a.line + 1 == 286)
    assert headstages.later == 421 - 1  # Lena orders the headstages ... Tomasz takes the order over


def test_requests_keep_the_right_owner(replay: tuple[Summary, Transcript, list[dict]]) -> None:
    summary, _, _ = replay
    owner = {a.line + 1: ("You" if a.mine else a.owner) for a in summary.actions}
    assert owner[196] == "Jaime"  # Ruth: "So, Jaime, can you rerun ...": not Ruth's task
    assert owner[367] == "Everyone"  # Ruth: "So, everyone, please update ..."
    spreadsheet = [a for a in summary.actions if "spreadsheet" in a.task]
    assert spreadsheet and all(a.mine and "Kofi" in a.task for a in spreadsheet)  # Kofi asked Jamie, Jamie sends it to Kofi
    assert "None" not in summary.unverified


def test_a_cut_never_falls_right_after_a_question_or_a_request() -> None:
    transcript = _transcript()
    ranges = chunks(transcript)
    assert len(ranges) == 7
    for first, last in ranges[:-1]:
        assert not _leaves_open(transcript.lines[last].text), (first + 1, last + 1)


# ---- the second run, with the current cut points ---------------------------------------------


def test_the_saved_ranges_are_the_current_cut_points() -> None:
    saved = [tuple(n - 1 for n in part["lines"]) for part in json.loads((HERE / "answers-run2.json").read_text(encoding="utf-8"))]
    assert saved == chunks(_transcript())


def test_a_request_and_its_answer_are_read_together(second: tuple[Summary, Transcript, list[dict]]) -> None:
    summary, _, _ = second
    reply = [a for a in summary.actions if "reviewer 2" in a.task]  # "Oh, Jamie, can you draft our reply ...?" / "... by Friday"
    assert reply and reply[0].mine and reply[0].due == "Friday"


def test_in_the_second_run_too_the_overview_spans_and_changes_are_marked(second: tuple[Summary, Transcript, list[dict]]) -> None:
    summary, _, parts = second
    for part in parts:
        if part["overview"]:
            assert part["overview"][0] in summary.overview
    later = {point.line + 1: point.later for point in summary.decisions}
    assert later[155] == 352 - 1  # the model wrote the reversal as only "M7 stays in." this time
    assert {a.line + 1: a.later for a in summary.actions}[286] == 421 - 1


def test_email_everyone_is_not_a_task_for_everyone() -> None:
    from znote.summarize import _owner_from_request
    from znote.transcript import Line

    said = Transcript((Line(0.0, "Dana", "Maya, can you email everyone the revised consent form?"),))
    assert _owner_from_request("Dana", 0, "email the revised consent form", said) == "Maya"
    told = Transcript((Line(0.0, "Dana", "So, everyone, please update your section by Monday."),))
    assert _owner_from_request("Dana", 0, "update your section", told) == "Everyone"
