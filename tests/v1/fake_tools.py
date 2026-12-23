#!/usr/bin/env python3
"""Fake ``uv``, ``claude``, ``cursor-agent``, ``koku`` and ``koku-shim`` for launcher tests.

The launcher tests put one shell wrapper per name on ``PATH``; each runs this file with its own
name first. Every call appends ``{"tool", "argv", "cwd", "env"}`` to
``$FAKE_TOOLS_STATE/calls.jsonl``. ``uv tool install`` creates the ``koku`` and
``koku-shim`` wrappers in ``$FAKE_TOOLS_STATE/bin-installed``, which ``uv tool dir --bin``
reports, as uv would. Nothing touches the network or the real tools.
"""

import json
import os
import stat
import sys
from pathlib import Path

_ENV = ("PYTHONPATH", "PYTHONHOME", "KOKU_ROOT")


def wrapper(directory: Path, name: str) -> Path:
    """Write an executable ``name`` in ``directory`` that runs this fake as ``name``."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(
        f"#!/bin/sh\nexec '{sys.executable}' '{Path(__file__).resolve()}' {name} \"$@\"\n"
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _uv(state: Path, argv: list[str]) -> int:
    if argv[:3] == ["tool", "dir", "--bin"]:
        print(state / "bin-installed")
        return 0
    if argv[:2] == ["tool", "install"]:
        if "--constraints" in argv:
            constraints = Path(argv[argv.index("--constraints") + 1])
            _record(state, "uv-constraints", [constraints.read_text(encoding="utf-8")])
        for name in ("koku", "koku-shim"):
            wrapper(state / "bin-installed", name)
        return 0
    if argv[:2] == ["tool", "uninstall"]:
        for name in ("koku", "koku-shim"):
            (state / "bin-installed" / name).unlink(missing_ok=True)
        return 0
    return 2


def _claude(state: Path, argv: list[str]) -> int:
    if argv[:2] == ["mcp", "remove"]:
        sys.stderr.write("No MCP server found with name: koku\n")
        return 1
    if argv[:2] == ["mcp", "add-json"]:
        json.loads(argv[3])
        print("Added stdio MCP server koku")
        return 0
    return 2


def _koku(state: Path, argv: list[str]) -> int:
    if argv[:1] == ["setup"]:
        print("env_id: env-fake")
        return 0
    if argv[:1] == ["doctor"]:
        print("fts: installed (fts extension was installed)")
        return int(os.environ.get("FAKE_DOCTOR_RC", "0"))
    if argv[:1] in (["engine"], ["service"]):
        return 0
    return 2


def _record(state: Path, tool: str, argv: list[str]) -> None:
    env = {name: os.environ[name] for name in _ENV if name in os.environ}
    line = {"tool": tool, "argv": argv, "cwd": os.getcwd(), "env": env}
    with (state / "calls.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


def main() -> int:
    tool, *argv = sys.argv[1:]
    state = Path(os.environ["FAKE_TOOLS_STATE"])
    _record(state, tool, argv)
    if tool == "uv":
        return _uv(state, argv)
    if tool == "claude":
        return _claude(state, argv)
    if tool == "koku":
        return _koku(state, argv)
    if tool == "koku-shim":
        return int(os.environ.get("FAKE_SHIM_RC", "0"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
