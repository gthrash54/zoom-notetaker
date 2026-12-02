"""Turn audio into text with a speech-to-text program on this computer.

The default is `voxtype transcribe`, which runs whisper.cpp locally (no network). Any other
local program works too if it takes a 16 kHz mono WAV file and prints the words (set
`backend = "command"` in the config). These programs print one block of text with no times,
so long audio is cut into chunks at pauses and each chunk is transcribed on its own. That
gives every sentence an approximate time (its chunk's start) and means an interrupted run
only repeats the chunk it was on.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from .materials import media_seconds
from .text import atomic_write, redact, scrub
from .transcript import Line, Transcript, sentences


class Unavailable(Exception):
    """A local model is not ready right now. The work is kept and tried again on a later run."""


_SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*([\d.]+)")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LOG_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}T\S+\s+(?:TRACE|DEBUG|INFO|WARN|ERROR)\b")  # voxtype's own log
_NOISE_TAG = re.compile(r"\[(?:BLANK_AUDIO|MUSIC|NOISE|SILENCE|INAUDIBLE)[^\]]*\]|\((?:silence|music|inaudible)\)", re.I)


_MODEL_SUFFIXES = {".bin", ".gguf", ".ggml", ".pt", ".onnx"}


def model_file(command: tuple[str, ...]) -> str | None:
    """The model file a whisper.cpp command names after -m. None when -m starts a Python module (`python -m package`)."""
    if "-m" not in command[:-1]:
        return None
    value = command[command.index("-m") + 1]
    names_a_file = "/" in value or "\\" in value or value.startswith("~") or Path(value).suffix.lower() in _MODEL_SUFFIXES
    return value if names_a_file else None


def check(command: tuple[str, ...]) -> str | None:
    """None when audio can be transcribed here, else the reason it cannot."""
    for tool in (command[0], "ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            return f"`{tool}` is not installed"
    model = model_file(command)
    if model is not None and not Path(model).expanduser().is_file():
        return f"the speech-to-text model file is missing: {model}"
    return None


def model_name(command: tuple[str, ...]) -> str:
    """What did the transcribing, for the note's source line."""
    if command[0] != "voxtype":
        model = model_file(command)
        if model is not None:  # whisper.cpp: the program and the model file
            return f"{Path(command[0]).name}, {Path(model).name}"
        return Path(command[0]).name
    base = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser()
    try:
        config = tomllib.loads((base / "voxtype" / "config.toml").read_text(encoding="utf-8"))
        return f"voxtype, Whisper {config['whisper']['model']}"
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return "voxtype, Whisper"


def parse_silences(ffmpeg_log: str) -> list[float]:
    """Midpoints of the pauses that ffmpeg's silencedetect filter reported."""
    starts = [float(x) for x in _SILENCE_START.findall(ffmpeg_log)]
    ends = [float(x) for x in _SILENCE_END.findall(ffmpeg_log)]
    return [(a + b) / 2 for a, b in zip(starts, ends, strict=False) if b > a]  # a pause at the very end has no end time


def plan_cuts(duration: float, pauses: list[float], chunk_seconds: int) -> list[float]:
    """Where to cut: about every `chunk_seconds`, moved to the nearest pause when one is close."""
    cuts: list[float] = []
    chunk_seconds = max(int(chunk_seconds), 10)  # the config checks this too. Zero would never move forward.
    target = float(chunk_seconds)
    while target < duration - chunk_seconds * 0.3:
        window = chunk_seconds / 3
        nearby = [p for p in pauses if abs(p - target) <= window and p > (cuts[-1] if cuts else 0) + 1]
        cut = min(nearby, key=lambda p: abs(p - target)) if nearby else target
        cuts.append(round(cut, 2))
        target = cut + chunk_seconds
    return cuts


def parse_voxtype(stdout: str) -> str:
    """The words from the program's output, without voxtype's progress and log lines."""
    rows = [_ANSI.sub("", row).strip() for row in stdout.splitlines()]
    for index, row in enumerate(rows):
        if row.startswith("Processing ") and "samples" in row:
            rows = rows[index + 1 :]
            break
    text = " ".join(row for row in rows if row and not _LOG_LINE.match(row))
    return re.sub(r"\s+", " ", _NOISE_TAG.sub(" ", text)).strip()


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired as err:
        raise RuntimeError(f"`{command[0]}` did not finish within {int(timeout)} s") from err


def _split(audio: Path, cuts: list[float], folder: Path) -> list[Path]:
    """Convert to 16 kHz mono WAV (what voxtype needs) and cut at the planned times."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("chunk*.wav"):
        old.unlink()
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio), "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le"]
    if cuts:
        command += ["-f", "segment", "-segment_times", ",".join(str(c) for c in cuts), str(folder / "chunk%04d.wav")]
    else:
        command += [str(folder / "chunk0000.wav")]
    done = _run(command, timeout=1800)
    if done.returncode != 0:
        raise RuntimeError(f"ffmpeg could not read {audio.name}: {redact(done.stderr.strip()[-300:])}")
    return sorted(folder.glob("chunk*.wav"))


def _transcribe_chunk(wav: Path, seconds: float, command: tuple[str, ...]) -> str:
    done = _run([part.replace("{wav}", str(wav)) for part in command], timeout=max(300.0, seconds * 8))
    if done.returncode != 0:
        raise RuntimeError(f"{command[0]} failed on {wav.name}: {redact(done.stderr.strip()[-300:])}")
    return parse_voxtype(done.stdout)


def transcribe(files: list[Path], workdir: Path, chunk_seconds: int, command: tuple[str, ...]) -> Transcript:
    """Transcribe one recording (one or more audio or video files, in order).

    `workdir` keeps each finished chunk's text, so a rerun after an interruption skips them.
    """
    problem = check(command)
    if problem:
        raise Unavailable(problem)
    lines: list[Line] = []
    offset = 0.0
    for number, audio in enumerate(files):
        duration = media_seconds(audio)
        if duration is None:
            raise RuntimeError(f"Could not read the length of {audio.name}. Is it a complete audio file?")
        log = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(audio), "-vn", "-af", "silencedetect=noise=-35dB:d=0.4", "-f", "null", "-"], timeout=1800)
        cuts = plan_cuts(duration, parse_silences(log.stderr), chunk_seconds)
        folder = workdir / f"part{number:02d}"
        plan = ",".join(str(c) for c in cuts)
        if not (folder / "cuts.txt").exists() or (folder / "cuts.txt").read_text(encoding="utf-8") != plan:
            shutil.rmtree(folder, ignore_errors=True)  # a different plan: old chunk texts do not apply
        starts = [0.0] + cuts
        pending = [i for i in range(len(starts)) if not (folder / f"chunk{i:04d}.txt").exists()]
        if pending:
            try:
                wavs = _split(audio, cuts, folder)
                atomic_write(folder / "cuts.txt", plan)
                for i in pending:
                    length = (starts[i + 1] if i + 1 < len(starts) else duration) - starts[i]
                    atomic_write(folder / f"chunk{i:04d}.txt", scrub(_transcribe_chunk(wavs[i], length, command)))
            finally:  # also after a failure: the finished chunk texts stay, the audio copies go
                for wav in folder.glob("chunk*.wav"):
                    wav.unlink(missing_ok=True)
        for i, start in enumerate(starts):
            text = (folder / f"chunk{i:04d}.txt").read_text(encoding="utf-8")
            lines += [Line(offset + start, "", sentence) for sentence in sentences(text)]
        offset += duration
    return Transcript(tuple(lines), approx_times=True)
