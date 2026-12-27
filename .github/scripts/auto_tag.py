#!/usr/bin/env python3
"""SHA-256-safe Conventional Commits tagger for main-only releases.

Replaces ``python-semantic-release`` in ``.github/workflows/release.yml`` because
GitPython's reference parser rejects 64-character SHA-256 git object IDs
(``Failed to parse reference information from 'refs/heads/main'``).
Uses the ``git`` CLI directly and Python stdlib only.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_CC_RE = re.compile(r"^([a-zA-Z]+)(?:\([^)]+\))?(!)?:")
_BREAKING_RE = re.compile(r"^BREAKING[ -]CHANGE:", re.MULTILINE)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git executable not found in PATH")
    return subprocess.run(  # noqa: S603 - resolved git executable and fixed arguments
        [git, *args],
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
    )


def parse_version(tag: str) -> tuple[int, int, int] | None:
    """Parse ``vX.Y.Z`` into integer ``(major, minor, patch)`` or ``None``."""
    match = _TAG_RE.match(tag.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def read_pyproject_version(repo: Path) -> tuple[int, int, int]:
    """Read ``[project].version`` (``X.Y.Z``) from ``pyproject.toml``."""
    data = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    raw = str(data["project"]["version"]).strip()
    parsed = parse_version(f"v{raw}")
    if parsed is None:
        raise ValueError(f"Unsupported project.version in pyproject.toml: {raw!r}")
    return parsed


def determine_bump(messages: list[str], *, major_on_zero: bool = False) -> str | None:
    """Return ``'major'``, ``'minor'``, ``'patch'``, or ``None`` for Conventional Commits."""
    level = 0
    for msg in messages:
        subject = msg.splitlines()[0].strip() if msg.strip() else ""
        if not subject or "[skip ci]" in subject.lower():
            continue
        match = _CC_RE.match(subject)
        if not match:
            continue
        ctype = match.group(1).lower()
        breaking = bool(match.group(2)) or bool(_BREAKING_RE.search(msg))
        if breaking:
            level = max(level, 3 if major_on_zero else 2)
        elif ctype == "feat":
            level = max(level, 2)
        elif ctype in {"fix", "perf"}:
            level = max(level, 1)
    return {3: "major", 2: "minor", 1: "patch"}.get(level)


def next_version(current: tuple[int, int, int], bump: str) -> tuple[int, int, int]:
    """Compute the next ``(major, minor, patch)`` tuple."""
    major, minor, patch = current
    if bump == "major":
        return (major + 1, 0, 0)
    if bump == "minor":
        return (major, minor + 1, 0)
    if bump == "patch":
        return (major, minor, patch + 1)
    raise ValueError(f"Unknown bump level: {bump!r}")


def latest_tag(repo: Path) -> str | None:
    """Return the latest ``vX.Y.Z`` tag reachable from ``HEAD``, or ``None``."""
    proc = _git(
        repo,
        "describe",
        "--tags",
        "--abbrev=0",
        "--match",
        "v[0-9]*.[0-9]*.[0-9]*",
        check=False,
    )
    if proc.returncode != 0:
        return None
    tag = proc.stdout.strip()
    return tag if parse_version(tag) is not None else None


def commit_messages_since(repo: Path, tag: str) -> list[str]:
    """Return full commit messages in ``<tag>..HEAD`` separated safely."""
    sep = "\x1e"
    proc = _git(repo, "log", f"{tag}..HEAD", f"--format=%B{sep}")
    return [chunk.strip() for chunk in proc.stdout.split(sep) if chunk.strip()]


def tag_exists(repo: Path, tag: str) -> bool:
    """Return True if ``refs/tags/<tag>`` already exists locally."""
    proc = _git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False)
    return proc.returncode == 0


def main(argv: list[str] | None = None, repo: Path | None = None) -> int:
    """Compute, optionally create, and push the next semantic release tag."""
    parser = argparse.ArgumentParser(description="SHA-256-safe Conventional Commits tagger")
    parser.add_argument("--dry-run", action="store_true", help="print the tag without creating it")
    parser.add_argument("--push", action="store_true", help="push the created tag to origin")
    parser.add_argument("--major-on-zero", action="store_true", help="bump 0.x on breaking changes")
    args = parser.parse_args(argv)
    root = Path.cwd() if repo is None else repo

    prev = latest_tag(root)
    if prev is None:
        ver = read_pyproject_version(root)
        target = f"v{ver[0]}.{ver[1]}.{ver[2]}"
    else:
        parsed = parse_version(prev)
        assert parsed is not None
        messages = commit_messages_since(root, prev)
        bump = determine_bump(messages, major_on_zero=bool(args.major_on_zero))
        if bump is None:
            sys.stdout.write(f"no release bump since {prev}\n")
            return 0
        # Match pyproject.toml major_on_zero=false: breaking on 0.x stays minor.
        if bump == "major" and parsed[0] == 0 and not args.major_on_zero:
            bump = "minor"
        ver = next_version(parsed, bump)
        target = f"v{ver[0]}.{ver[1]}.{ver[2]}"

    if tag_exists(root, target):
        sys.stdout.write(f"tag {target} already exists\n")
        return 0

    if args.dry_run:
        sys.stdout.write(f"would tag {target}\n")
        return 0

    _git(root, "tag", "-a", target, "-m", f"koku {target}")
    if args.push:
        _git(root, "push", "origin", target)
    sys.stdout.write(f"tagged {target}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
