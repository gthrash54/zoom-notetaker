"""What makes znote run on macOS and Windows as well as Linux.

These run on every system (the CI runs them on Linux, macOS and Windows). Where a test checks
how znote talks to another system's scheduler, the scheduler is a stand-in.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from znote import cli, whisper
from znote import config as config_module
from znote.cli import main
from znote.config import Config, ConfigError
from znote.locks import lock


class Done:
    def __init__(self, code: int = 0) -> None:
        self.returncode, self.stdout, self.stderr = code, "", ""


def test_the_lock_keeps_a_second_holder_out(tmp_path: Path) -> None:
    with open(tmp_path / "lock", "w") as first, open(tmp_path / "lock", "w") as second:
        lock(first, wait=False)
        with pytest.raises(OSError):
            lock(second, wait=False)


def test_the_macos_job_runs_znote_every_five_minutes_with_your_path(tmp_path: Path) -> None:
    job = plistlib.loads(cli.render_launch_agent(["/opt/homebrew/bin/znote"], Path("/Users/u/.config/znote/config.toml"), tmp_path / "log", "/opt/homebrew/bin:/usr/bin").encode())
    assert job["ProgramArguments"] == ["/opt/homebrew/bin/znote", "--config", str(Path("/Users/u/.config/znote/config.toml")), "run"]
    module = plistlib.loads(cli.render_launch_agent(["/usr/local/bin/python3", "-m", "znote"], Path("/c.toml"), tmp_path / "log", "").encode())
    assert module["ProgramArguments"][:3] == ["/usr/local/bin/python3", "-m", "znote"]  # installed from a wheel, not on the PATH
    assert job["StartInterval"] == 300 and job["EnvironmentVariables"]["PATH"].startswith("/opt/homebrew/bin")


def test_the_windows_task_runs_without_a_window(tmp_path: Path) -> None:
    python = tmp_path / "python.exe"
    python.write_text("")
    assert cli.task_command(python, Path("C:/Users/u/.config/znote/config.toml")) == f'"{python}" -m znote --config "{Path("C:/Users/u/.config/znote/config.toml")}" run'
    (tmp_path / "pythonw.exe").write_text("")
    assert cli.task_command(python, Path("C:/c.toml")).startswith(f'"{tmp_path / "pythonw.exe"}" -m znote')


@pytest.mark.parametrize("kind", ["launchd", "schtasks"])
def test_auto_on_and_off_use_the_scheduler_of_the_system(kind: str, cfg: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(cli, "scheduler", lambda: kind)
    monkeypatch.setattr(cli, "_command", lambda parts: ran.append(parts) or Done())
    monkeypatch.setattr(cli, "LAUNCH_AGENT", tmp_path / "org.znote.run.plist")
    if not hasattr(os, "getuid"):
        monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    assert main(["--config", str(cfg.path), "auto", "on"]) == 0
    if kind == "launchd":
        assert (tmp_path / "org.znote.run.plist").exists() and ran[-1][:2] == ["launchctl", "bootstrap"]
    else:
        create = ran[-1]
        assert create[:3] == ["schtasks", "/Create", "/TN"] and create[create.index("/MO") + 1] == "5" and "-m znote" in create[create.index("/TR") + 1]
    assert "Auto-run is on" in capsys.readouterr().out
    assert main(["--config", str(cfg.path), "auto", "off"]) == 0
    assert ran[-1][:2] == (["launchctl", "bootout"] if kind == "launchd" else ["schtasks", "/Delete"])
    assert not (tmp_path / "org.znote.run.plist").exists()


def test_whisper_cpp_needs_only_the_model_file(cfg: Config, tmp_path: Path) -> None:
    model = tmp_path / "ggml-base.en.bin"
    cfg.path.write_text(cfg.path.read_text(encoding="utf-8").replace('[whisper]\nbackend = "voxtype"\n', f'[whisper]\nbackend = "whisper.cpp"\nmodel = "{model.as_posix()}"\n', 1), encoding="utf-8")
    loaded = config_module.load(cfg.path)
    assert loaded.whisper_command == ("whisper-cli", "-m", str(model), "-nt", "-np", "-f", "{wav}")
    assert whisper.model_name(loaded.whisper_command) == "whisper-cli, ggml-base.en.bin"
    if all(whisper.shutil.which(tool) for tool in ("whisper-cli", "ffmpeg", "ffprobe")):
        assert "model file is missing" in (whisper.check(loaded.whisper_command) or "")
    cfg.path.write_text(cfg.path.read_text(encoding="utf-8").replace(f'model = "{model.as_posix()}"\n', ""), encoding="utf-8")
    with pytest.raises(ConfigError, match="needs model"):
        config_module.load(cfg.path)


def test_setup_picks_whisper_cpp_where_voxtype_is_not(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    target = tmp_path / "config.toml"
    assert main(["--config", str(target), "init"]) == 0
    text = target.read_text(encoding="utf-8")
    assert 'backend = "whisper.cpp"' in text and '\nmodel = "~/whisper-models/ggml-base.en.bin"' in text


def test_the_recorder_says_it_is_linux_only_elsewhere(cfg: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert main(["--config", str(cfg.path), "record", "on"]) == 2
    assert main(["--config", str(cfg.path), "record", "watch"]) == 2


def test_python_dash_m_znote_runs_the_command() -> None:
    src = str(Path(__file__).resolve().parents[1] / "src")
    done = subprocess.run([sys.executable, "-m", "znote", "--help"], capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONPATH": src}, check=False)
    assert done.returncode == 0 and "znote" in done.stdout


def test_a_windows_path_in_a_note_keeps_its_drive_while_links_still_break() -> None:
    from znote.text import inert

    assert inert("save it in: C:/Users/you/Zoom Inbox/2026-12-02 Journal Club (6c16370f)").endswith("C:/Users/you/Zoom Inbox/2026-12-02 Journal Club (6c16370f)")
    assert "https://" not in inert("see https://example.zoom.us/j/123") and "zoommtg:/" not in inert("zoommtg://zoom.us/join")
