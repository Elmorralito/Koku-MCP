r"""A per-user login service for the engine.

Supports:
- macOS: ``launchd`` LaunchAgent (``io.papita.koku.engine``)
- Linux: ``systemd --user`` unit (``koku-engine.service``)
- Windows: Task Scheduler ``ONLOGON`` task (``\\Papita\\koku-engine``) running ``pythonw.exe``

Sensitivity handling: units hold paths and variable names only. ``KOKU_MASTER_KEY`` is never
written to a unit; the engine reads its key from the OS keychain.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from koku import brand

LABEL = brand.MACOS_LAUNCHD_LABEL
UNIT = brand.LINUX_SYSTEMD_UNIT
TASK_NAME = brand.WINDOWS_TASK_NAME
#: Settings the engine reads that a unit carries over from the shell that installs it.
PASSED = (brand.ENV_DATA_DIR, brand.ENV_SOCKET)
_SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
#: An engine finishes the file it is mining and checkpoints before it exits.
_STOP_SECONDS = 30.0

#: Runs a command and returns its exit status and standard error.
Runner = Callable[[Sequence[str]], tuple[int, str]]


class UnitError(Exception):
    """The service cannot be installed here. Messages carry no user content."""


def _run(command: Sequence[str]) -> tuple[int, str]:
    result = subprocess.run(list(command), capture_output=True, text=True, check=False)  # noqa: S603
    return result.returncode, result.stderr


def default_program(platform: str = sys.platform) -> tuple[str, ...]:
    """The command the service runs the CLI with: this interpreter and ``-m koku.cli``."""
    executable = sys.executable
    if platform == "win32" and executable.lower().endswith("python.exe"):
        windowless = Path(executable).with_name("pythonw.exe")
        if windowless.exists():
            executable = str(windowless)
    return (executable, "-m", f"{brand.PACKAGE}.cli")


def unit_path(home: Path | None = None, platform: str = sys.platform) -> Path:
    """Where this platform keeps the user's unit or launcher script for the engine."""
    base = Path.home() if home is None else home
    if platform == "darwin":
        return base / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    if platform.startswith("linux"):
        config = os.environ.get("XDG_CONFIG_HOME")
        return (Path(config) if config else base / ".config") / "systemd" / "user" / UNIT
    if platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        root = Path(local_app) if local_app else base / "AppData" / "Local"
        return root / brand.PACKAGE / "service" / "koku-engine.cmd"
    raise UnitError("the engine service runs on macOS, Linux, and Windows only")


def log_path(home: Path | None = None) -> Path:
    """The launchd agent's log. On Linux the journal keeps it (``journalctl --user``)."""
    base = Path.home() if home is None else home
    return base / "Library" / "Logs" / brand.PACKAGE / "engine.log"


def install(
    *,
    home: Path | None = None,
    program: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
    platform: str = sys.platform,
    run: Runner = _run,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """Write the unit/task for this user and start it, restarting a service already running.

    Returns the unit path. ``program`` is the command that runs the CLI, by default
    :func:`default_program`, so the service uses the installation that installed it.
    """
    path = unit_path(home, platform)
    command = [*(program or default_program(platform)), "engine"]
    variables = _variables(os.environ if environ is None else environ, platform)
    path.parent.mkdir(parents=True, exist_ok=True)
    if platform == "darwin":
        log = log_path(home)
        log.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_plist(command, variables, log))
        domain = f"gui/{_posix_uid()}"
        target = f"{domain}/{LABEL}"
        if run(["launchctl", "print", target])[0] == 0:
            run(["launchctl", "bootout", target])
            _wait_until_unloaded(target, run, sleep)
        status, error = run(["launchctl", "bootstrap", domain, str(path)])
        if status != 0:
            raise UnitError(_failure("launchctl", status, error))
        return path
    if platform == "win32":
        path.write_text(_windows_cmd(command, variables), encoding="utf-8")
        cmd = [
            "schtasks",
            "/Create",
            "/F",
            "/SC",
            "ONLOGON",
            "/TN",
            TASK_NAME,
            "/TR",
            str(path),
        ]
        status, error = run(cmd)
        if status != 0:
            raise UnitError(_failure("schtasks", status, error))
        status, error = run(["schtasks", "/Run", "/TN", TASK_NAME])
        if status != 0:
            raise UnitError(_failure("schtasks", status, error))
        return path
    path.write_text(_systemd(command, variables), encoding="utf-8")
    run(["systemctl", "--user", "daemon-reload"])
    for action in ("enable", "restart"):
        status, error = run(["systemctl", "--user", action, UNIT])
        if status != 0:
            raise UnitError(_failure("systemctl", status, error))
    return path


def _wait_until_unloaded(target: str, run: Runner, sleep: Callable[[float], None]) -> None:
    """Wait until launchd has removed ``target``; a bootstrap before that fails."""
    deadline = time.monotonic() + _STOP_SECONDS
    while run(["launchctl", "print", target])[0] == 0:
        if time.monotonic() > deadline:
            raise UnitError("the running engine did not stop within 30 s; try again")
        sleep(0.25)


def _failure(tool: str, status: int, error: str) -> str:
    lines = error.strip().splitlines()
    return f"{tool} could not start the engine service: {lines[-1] if lines else f'exit {status}'}"


def uninstall(
    *, home: Path | None = None, platform: str = sys.platform, run: Runner = _run
) -> bool:
    """Stop the service and remove its unit/task. False when none was installed."""
    path = unit_path(home, platform)
    if not path.exists():
        return False
    if platform == "darwin":
        run(["launchctl", "bootout", f"gui/{_posix_uid()}/{LABEL}"])
        path.unlink()
        return True
    if platform == "win32":
        run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME])
        path.unlink()
        return True
    run(["systemctl", "--user", "disable", "--now", UNIT])
    path.unlink()
    run(["systemctl", "--user", "daemon-reload"])
    return True


def installed(home: Path | None = None, platform: str = sys.platform) -> Path | None:
    """The unit path when the service is installed, else None."""
    path = unit_path(home, platform)
    return path if path.exists() else None


def _variables(environ: Mapping[str, str], platform: str) -> dict[str, str]:
    variables: dict[str, str] = {}
    if platform != "win32":
        search = list(_SYSTEM_PATH)
        git = shutil.which("git", path=environ.get("PATH"))
        if git is not None and str(Path(git).parent) not in search:
            search.insert(0, str(Path(git).parent))
        variables["PATH"] = ":".join(search)
    if platform == "darwin":
        # The engine's socket lives in TMPDIR (engine/paths.py); launchd jobs may not have it.
        variables["TMPDIR"] = environ.get("TMPDIR") or tempfile.gettempdir()
    variables.update({name: environ[name] for name in PASSED if environ.get(name)})
    return variables


def _plist(command: Sequence[str], variables: Mapping[str, str], log: Path) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": list(command),
            "RunAtLoad": True,
            "KeepAlive": {"Crashed": True},
            "EnvironmentVariables": dict(variables),
            "StandardOutPath": str(log),
            "StandardErrorPath": str(log),
        }
    )


def _systemd(command: Sequence[str], variables: Mapping[str, str]) -> str:
    environment = "\n".join(f'Environment="{name}={value}"' for name, value in variables.items())
    return (
        "[Unit]\n"
        f"Description={brand.PACKAGE} engine\n\n"
        "[Service]\n"
        f"ExecStart={' '.join(_quoted(part) for part in command)}\n"
        f"{environment}\n"
        "Restart=on-abnormal\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def _windows_cmd(command: Sequence[str], variables: Mapping[str, str]) -> str:
    lines = ["@echo off"]
    for name, value in variables.items():
        lines.append(f'set "{name}={value}"')
    lines.append(f'start "" /B {" ".join(_quoted(part) for part in command)}')
    return "\r\n".join(lines) + "\r\n"


def _posix_uid() -> int:
    getuid = getattr(os, "getuid", None)
    return int(getuid()) if getuid is not None else 0


def _quoted(part: str) -> str:
    return f'"{part}"' if any(char.isspace() for char in part) else part
