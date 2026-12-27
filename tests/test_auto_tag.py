"""Tests for .github/scripts/auto_tag.py (SHA-256-safe tag-only release helper)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "auto_tag", REPO / ".github" / "scripts" / "auto_tag.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
at = importlib.util.module_from_spec(_SPEC)
sys.modules["auto_tag"] = at
_SPEC.loader.exec_module(at)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def test_determine_bump_rules() -> None:
    assert at.determine_bump(["chore: update docs", "docs: tweak readme"]) is None
    assert at.determine_bump(["chore: [skip ci] feat: ignored"]) is None
    assert at.determine_bump(["fix(ci): repair tagger"]) == "patch"
    assert at.determine_bump(["perf: speed up startup"]) == "patch"
    assert at.determine_bump(["fix: x", "feat(ui): add card"]) == "minor"
    assert at.determine_bump(["feat!: breaking"], major_on_zero=False) == "minor"
    assert at.determine_bump(["feat!: breaking"], major_on_zero=True) == "major"
    assert at.determine_bump(["feat: ok\n\nBREAKING CHANGE: drop flag"], major_on_zero=True) == (
        "major"
    )


def test_next_version() -> None:
    assert at.next_version((0, 1, 0), "patch") == (0, 1, 1)
    assert at.next_version((0, 1, 2), "minor") == (0, 2, 0)
    assert at.next_version((0, 2, 3), "major") == (1, 0, 0)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_auto_tag_works_on_sha256_repo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--object-format=sha256", "-b", "main")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-m", "feat: initial baseline")

    assert at.main(["--dry-run"], repo) == 0
    assert "would tag v0.1.0" in capsys.readouterr().out

    assert at.main([], repo) == 0
    assert "tagged v0.1.0" in capsys.readouterr().out
    assert at.latest_tag(repo) == "v0.1.0"

    # Non-release commit creates no tag.
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "docs: add readme")
    assert at.main([], repo) == 0
    assert "no release bump since v0.1.0" in capsys.readouterr().out

    # Fix commit bumps patch -> v0.1.1.
    (repo / "README.md").write_text("hi!\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "fix: typo")
    assert at.main([], repo) == 0
    assert "tagged v0.1.1" in capsys.readouterr().out
    assert at.latest_tag(repo) == "v0.1.1"
