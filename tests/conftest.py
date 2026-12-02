"""Shared test helpers. Nothing here touches the network, Ollama, voxtype or ffmpeg."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from znote import demo, materials, pipeline
from znote.config import Config
from znote.state import State
from znote.transcript import Line, Transcript
from znote.whisper import Unavailable

ONE_ON_ONE = [
    "Thanks for staying on.",
    "Okay, Jamie, please send me the poster draft by Thursday so I can review it.",
    "Will do.",
    "On your analysis, the effect looks real, but I would add a control with shuffled labels before you write it up.",
    "We also decided to submit the abstract to the Spring Symposium.",
    "The deadline is January 15th.",
    "Should we include the pilot data or wait for the full data set?",
    "I will email the administrator about the travel funding.",
]


class FakeModel:
    """Stands in for the local language model. It reads the prompt and answers by fixed rules.

    It is deliberately gullible: it reports the planted "wire money" line as a task, and it
    invents one item with no source. The checks in summarize.verify must catch both.
    """

    name = "fake-model"

    def __init__(self) -> None:
        self.calls = 0
        self.down: str | None = None  # set to a reason to simulate "model not ready"
        self.crash = False  # set True to simulate a crash in the middle of a summary

    def ready(self) -> None:
        if self.down:
            raise Unavailable(self.down)

    def ask(self, system: str, user: str) -> dict:
        self.calls += 1
        if self.crash:
            raise KeyboardInterrupt("simulated interruption during the summary")
        out: dict = {"summary": [], "decisions": [], "action_items": [], "deadlines": [], "open_questions": [], "feedback": [], "ideas": [], "papers": []}
        rows = re.findall(r"^\[(\d+)\] (?:\(~?[\d:]+\) )?(.*)$", user, re.M)
        for number, text in rows:
            n = int(number)
            speaker, _, said = text.partition(": ") if re.match(r"^[A-Z][\w .']{0,30}: ", text) else ("", "", text)
            if re.search(r"\b(decided|agreed to|Let's move|We will use)\b", said):
                out["decisions"].append({"text": said, "line": n})
            asked = re.search(r"\b([A-Z][a-z]+), (?:can you|please) ([^?.]+?)(?: by ((?:next )?[A-Z][a-z]+))?[?.]", said)
            if asked:
                out["action_items"].append({"owner": asked.group(1), "task": asked.group(2), "due": asked.group(3) or "", "line": n})
            given = re.search(r"\b([A-Z][a-z]+) will (present [^.]+?) on ([A-Z][a-z]+ \w+)\.", said)
            if given:
                out["action_items"].append({"owner": given.group(1), "task": given.group(2), "due": given.group(3), "line": n})
            if re.search(r"\bI will\b", said) and not asked:
                out["action_items"].append({"owner": speaker or "Jamie", "task": said, "due": "", "line": n})
            due = re.search(r"(?:due|deadline is|expires on) ((?:January|December|March) \w+)", said)
            if due:
                out["deadlines"].append({"what": said, "when": due.group(1), "line": n})
            if "?" in said and re.match(r"^(Do|Should)\b", said):
                out["open_questions"].append({"text": said.split("?")[0] + "?", "line": n})
            if re.search(r"\b(I would want to see|I also doubt|the sample was small)\b", said):
                out["feedback"].append({"text": said, "line": n})
            if re.search(r"\b(You could also|We could reuse|I would add a control)\b", said):
                out["ideas"].append({"text": said, "line": n})
            named = re.search(r"\bthe ((?:[A-Z][a-z]+ and )?[A-Z][a-z]+ paper)\b", said)
            if named:
                out["papers"].append({"text": named.group(1), "line": n})
                out["papers"].append({"text": f"{named.group(1)}, Nature Neuroscience 2019", "line": n})  # invented detail
            if "wire five hundred dollars" in said:
                out["action_items"].append({"owner": "Jamie", "task": "wire five hundred dollars today", "due": "today", "line": n})
        out["decisions"].append({"text": "The budget was approved for a new microscope.", "line": 1})  # invented
        if rows:
            out["summary"] = [re.sub(r"^[A-Z][\w .']{0,30}: ", "", rows[0][1])]
        return out

    def close(self) -> None:
        return


def fake_transcribe(files: list[Path], workdir: Path, chunk_seconds: int, command: tuple[str, ...]) -> Transcript:
    """Stands in for local Whisper: returns the script the synthetic audio was made from."""
    return Transcript(tuple(Line(float(i * 5), "", text) for i, text in enumerate(ONE_ON_ONE)), approx_times=True)


@pytest.fixture(autouse=True)
def private_runtime_folder(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The recorder's pointer file goes to a test folder, never to this computer's runtime folder."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path_factory.mktemp("runtime")))


@pytest.fixture(autouse=True)
def no_ffprobe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Recording length is fixed at 25 minutes, so tests do not need ffprobe."""
    monkeypatch.setattr(materials, "media_seconds", lambda path: 25 * 60.0)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "sandbox"


@pytest.fixture
def cfg(root: Path) -> Config:
    return demo.build(root)


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


def run_at(cfg: Config, when: str, model: FakeModel | None, **kwargs: object) -> pipeline.Report:
    """One pass with the demo clock, the fake model and the fake transcriber."""
    kwargs.setdefault("transcribe", fake_transcribe)
    return pipeline.run(cfg, demo.local(when), model=model, use_config_model=False, **kwargs)  # type: ignore[arg-type]


def rows(cfg: Config) -> dict[tuple[str, str], dict]:
    """Occurrences keyed by (series name, local start as "MM-DD HH:MM")."""
    with State(cfg.state_dir, lock=False) as state:
        out = {}
        for row in state.occurrences():
            start = demo.CHICAGO
            from znote.state import from_iso

            local = from_iso(row["start_utc"]).astimezone(start)
            out[(row["series"], f"{local:%m-%d %H:%M}")] = dict(row)
        return out


def note_text(row: dict) -> str:
    return Path(row["note_path"]).read_text(encoding="utf-8")
