"""Kinds of research meeting.

Each followed series has a `kind` in the config. The kind does two things: it adds two or
three sentences to the model's instructions, and it sets the headings of two note sections.
Every kind uses the same sections, so a note keeps its shape if you change the kind later.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Kind:
    key: str
    focus: str  # added to the model's instructions
    feedback_heading: str  # section for comments on work that was shown
    ideas_heading: str  # section for analyses, experiments and methods someone proposed


KINDS: dict[str, Kind] = {
    kind.key: kind
    for kind in (
        Kind(
            "lab_meeting",
            "This is a research lab meeting. People report progress, show results and plan work. "
            "Put comments on someone's results or plans in feedback. Put any analysis, control or "
            "experiment that someone suggests in ideas.",
            "Feedback on presented work",
            "Analyses and experiments proposed",
        ),
        Kind(
            "journal_club",
            "This is a journal club about one paper. In summary, say which paper it was and its main "
            "claim, as the speakers stated them. Put strengths, weaknesses and doubts about the paper "
            "in feedback. Put methods or ideas the group wants to reuse in ideas.",
            "Critique of the paper",
            "Methods and ideas to reuse",
        ),
        Kind(
            "one_on_one",
            "This is a one-on-one research meeting between a trainee and an advisor. Put the "
            "advisor's comments on the trainee's work in feedback. Put any analysis, control or "
            "experiment that was suggested in ideas.",
            "Advisor feedback",
            "Analyses and experiments proposed",
        ),
        Kind(
            "committee",
            "This is a thesis committee meeting. Put what the committee asked the student to change, "
            "add or justify in feedback. Put any analysis or experiment the committee suggested in ideas.",
            "What the committee asked for",
            "Analyses and experiments proposed",
        ),
        Kind(
            "general",
            "This is a working meeting. Put comments on someone's work in feedback and suggestions "
            "for things to try in ideas.",
            "Feedback",
            "Suggestions to try",
        ),
    )
}
DEFAULT_KIND = "lab_meeting"
PAPERS_HEADING = "Papers, data and tools mentioned"
