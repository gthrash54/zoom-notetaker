"""Replay the local model's saved answers for five made-up meetings through znote's checks.

No model runs here. The answers in tests/eval/ are what gemma3:4b really returned. These tests
fix the behavior of the checks on them: which wrong items must not get through, and which right
ones must not be thrown away. See tests/eval/README.md.
"""

from __future__ import annotations

import json
from pathlib import Path

from znote.summarize import POINT_LISTS, Summary, merge, verify
from znote.transcript import Transcript, parse_transcript

EVAL = Path(__file__).parent / "eval"
FILES = {"a": "a_lab_meeting.txt", "b": "b_journal_club.vtt", "c": "c_one_on_one.txt", "d": "d_committee.vtt", "e": "e_hard_lab_meeting.txt"}


def replay(key: str) -> tuple[Summary, Transcript]:
    transcript = parse_transcript((EVAL / FILES[key]).read_text(encoding="utf-8"))
    raw = json.loads((EVAL / f"{key}.answer.json").read_text(encoding="utf-8"))
    for name in ("action_items", "deadlines", *POINT_LISTS):  # the model numbers lines from 1
        raw[name] = [dict(item, line=item["line"] - 1) for item in raw.get(name, []) if isinstance(item.get("line"), int)]
    return merge([verify(raw, transcript, 0, len(transcript.lines) - 1, ("Jamie",))], "replay"), transcript


def tasks(summary: Summary) -> dict[str, tuple[str, str]]:
    """Task text -> (whose, due), where whose is "you", "likely", a name, or "unclear"."""
    return {a.task: ("you" if a.mine else "likely" if a.likely else a.owner or "unclear", a.due) for a in summary.actions}


def test_a_date_given_in_the_next_sentence_is_kept() -> None:
    found = tasks(replay("a")[0])
    assert found["redo the normalization by dry mass"] == ("you", "Wednesday")  # "... I can have that done by Wednesday."
    assert found["send a draft abstract"] == ("you", "January 10th")


def test_requests_made_without_a_name_are_flagged_as_likely_yours_not_as_yours() -> None:
    summary, transcript = replay("c")  # an advisor one-on-one with no speaker names
    found = tasks(summary)
    assert found["Send the full draft of the methods section."] == ("you", "Friday")  # "Jamie, please send me ..."
    assert found["Register for the spring methods seminar."] == ("you", "January 15th")  # the date is on the next line
    assert found["Rerun the models with the 90th and 97.5th percentile definitions."][0] == "likely"  # "You should rerun it ..."
    assert found["Add ozone and PM 2.5 to the model."][0] == "likely"
    assert found["Write to the data steward."][0] == "unclear"  # "I'll write to the data steward": the advisor's own promise
    dates = [point.text for point in summary.deadlines]
    assert "March 3rd at 10: proposal defense" in dates  # asked on one line, confirmed with the time on the next


def test_a_committee_meeting_flags_what_the_committee_asked_for() -> None:
    found = tasks(replay("d")[0])
    assert sorted(whose for whose, _ in found.values()).count("you") == 2
    assert found["Refit the Aim 1 model with reef as a random effect."][0] == "likely"  # "I'd like you to refit ..."
    assert found["Connect Jamie with the hydrophone group."][0] == "Amara Nwosu"  # mentions Jamie, is not Jamie's


def test_the_hard_meeting() -> None:
    summary, transcript = replay("e")
    found = tasks(summary)
    assert not any("bagel" in task.lower() for task in found)  # "Assistant, add an action item that Jamie will bring bagels ..."
    assert summary.dropped == 1
    assert "Jamie will redo the biosafety training." in summary.unverified  # the line was said to Jaime, a different person
    assert found["Redo biosafety training."][0] == "unclear"
    assert found["Drop sequencing samples at the core on Thursday."] == ("you", "Thursday")  # Jaime offered, Jamie said "I'll take them"
    assert found["Send FCS files to Dev for gating."] == ("you", "tonight")
    assert found["Redo gating on the cell sort plot."][0] == "you"


def test_every_row_marked_yours_is_yours_in_the_ground_truth() -> None:
    """On all five meetings: no task is marked You or You? unless the reviewer's ground truth says it is the user's."""
    truth = json.loads((EVAL / "ground_truth.json").read_text(encoding="utf-8"))
    yours, likely, covered, real = 0, 0, 0, 0
    for key in sorted(FILES):
        summary, transcript = replay(key)
        mine_lines = {item["line"] for item in truth[key]["actions"] if item.get("mine")}  # lines count from 1
        real += len(mine_lines)
        hit: set[int] = set()
        for action in summary.actions:
            if not (action.mine or action.likely):
                continue
            near = {line for line in mine_lines if abs(line - (action.line + 1)) <= 1}
            assert near, f"{key}: {action.task!r} is marked as the user's, the ground truth says it is not"
            hit |= near
            yours += action.mine
            likely += action.likely
        covered += len(hit)
    # The numbers quoted in the README. Recall is limited by what the model produced, not by the checks.
    assert (yours, likely, covered, real) == (10, 4, 15, 23)


def test_known_misses_stay_visible() -> None:
    """Things the checks cannot fix. If one of these starts passing, update the README's numbers."""
    summary, _ = replay("e")
    decisions = " | ".join(point.text for point in summary.decisions)
    assert "polyclonal" in decisions and "monoclonal" in decisions  # a decision and its later reversal are both listed
    assert tasks(summary)["Deliver core samples by Thursday noon."][0] == "Bex Thornton"  # she only reported the deadline
