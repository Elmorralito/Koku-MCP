from __future__ import annotations

import plistlib
from collections.abc import Sequence
from pathlib import Path

import pytest

from koku import brand
from koku.engine import units


def _ok_runner() -> tuple[list[tuple[str, ...]], units.Runner]:
    calls: list[tuple[str, ...]] = []

    def run(cmd: Sequence[str]) -> tuple[int, str]:
        calls.append(tuple(cmd))
        # Pretend launchd target is not currently loaded on print check.
        if cmd[:2] == ["launchctl", "print"]:
            return 1, ""
        return 0, ""

    return calls, run


def test_unit_paths_across_platforms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localapp"))

    mac = units.unit_path(tmp_path, platform="darwin")
    assert mac == tmp_path / "Library" / "LaunchAgents" / f"{brand.MACOS_LAUNCHD_LABEL}.plist"

    lin = units.unit_path(tmp_path, platform="linux")
    assert lin == tmp_path / "xdg" / "systemd" / "user" / brand.LINUX_SYSTEMD_UNIT

    win = units.unit_path(tmp_path, platform="win32")
    assert win == tmp_path / "localapp" / brand.PACKAGE / "service" / "koku-engine.cmd"

    with pytest.raises(units.UnitError):
        units.unit_path(tmp_path, platform="freebsd")


def test_install_uninstall_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    calls, run = _ok_runner()
    path = units.install(
        home=tmp_path,
        program=("python3", "-m", "koku.cli"),
        environ={"KOKU_DATA_DIR": "/data", "KOKU_MASTER_KEY": "must-not-appear"},
        platform="linux",
        run=run,
    )
    text = path.read_text(encoding="utf-8")
    assert "koku engine" in text
    assert 'Environment="KOKU_DATA_DIR=/data"' in text
    assert "must-not-appear" not in text
    assert ("systemctl", "--user", "enable", brand.LINUX_SYSTEMD_UNIT) in calls
    assert ("systemctl", "--user", "restart", brand.LINUX_SYSTEMD_UNIT) in calls
    assert units.installed(tmp_path, platform="linux") == path
    assert units.uninstall(home=tmp_path, platform="linux", run=run) is True
    assert units.installed(tmp_path, platform="linux") is None


def test_install_uninstall_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localapp"))
    calls, run = _ok_runner()
    path = units.install(
        home=tmp_path,
        program=(r"C:\Python314\pythonw.exe", "-m", "koku.cli"),
        environ={"KOKU_DATA_DIR": r"C:\koku-data", "KOKU_MASTER_KEY": "secret"},
        platform="win32",
        run=run,
    )
    content = path.read_text(encoding="utf-8")
    assert 'set "KOKU_DATA_DIR=C:\\koku-data"' in content
    assert "secret" not in content
    assert any(c[:2] == ("schtasks", "/Create") and brand.WINDOWS_TASK_NAME in c for c in calls)
    assert any(c[:2] == ("schtasks", "/Run") for c in calls)
    assert units.uninstall(home=tmp_path, platform="win32", run=run) is True
    assert any(c[:2] == ("schtasks", "/Delete") for c in calls)


def test_install_macos_plist(tmp_path: Path) -> None:
    calls, run = _ok_runner()
    path = units.install(
        home=tmp_path,
        program=("/usr/bin/python3", "-m", "koku.cli"),
        environ={"KOKU_MASTER_KEY": "secret"},
        platform="darwin",
        run=run,
    )
    data = plistlib.loads(path.read_bytes())
    assert data["Label"] == brand.MACOS_LAUNCHD_LABEL
    assert data["ProgramArguments"] == ["/usr/bin/python3", "-m", "koku.cli", "engine"]
    assert "KOKU_MASTER_KEY" not in data["EnvironmentVariables"]
    assert any(c[:2] == ("launchctl", "bootstrap") for c in calls)
