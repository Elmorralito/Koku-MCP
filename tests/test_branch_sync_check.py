"""The branch sync check (.github/scripts/branch_sync_check.sh) for the dev flow (ADR-070)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "branch_sync_check.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SYNC_", "GITHUB_"))}
    return {**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **extra}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        env=_env(),
        check=True,
        capture_output=True,
    )


def _sync(repo: Path, base: str, head: str, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=repo,
        env=_env(BASE_REF=base, HEAD_REF=head, **extra),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def promoted(tmp_path: Path) -> Path:
    """main and dev right after a dev -> main promotion with a merge commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    _git(repo, "checkout", "-q", "-b", "dev")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "feature")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "dev", "-m", "promote dev")
    return repo


def test_promotion_merge_commit_is_drift_only_in_strict_mode(promoted: Path) -> None:
    assert _sync(promoted, "main", "dev").returncode == 1
    result = _sync(promoted, "main", "dev", SYNC_IGNORE_MERGE_COMMITS="1")
    assert result.returncode == 0, result.stderr


def test_hotfix_on_main_is_drift_even_ignoring_merges(promoted: Path) -> None:
    _git(promoted, "commit", "-q", "--allow-empty", "-m", "hotfix")
    result = _sync(
        promoted, "main", "dev", SYNC_IGNORE_MERGE_COMMITS="1", SYNC_FIX_HINT="Open a PR."
    )
    assert result.returncode == 1
    assert "dev is 1 commit(s) behind main" in result.stderr
    assert "ERROR: Open a PR." in result.stderr


def test_back_merge_clears_the_drift(promoted: Path) -> None:
    _git(promoted, "commit", "-q", "--allow-empty", "-m", "hotfix")
    _git(promoted, "checkout", "-q", "dev")
    _git(promoted, "commit", "-q", "--allow-empty", "-m", "more dev work")
    _git(promoted, "merge", "-q", "--no-ff", "main", "-m", "back-merge main")
    assert _sync(promoted, "main", "dev", SYNC_IGNORE_MERGE_COMMITS="1").returncode == 0


def test_feature_branch_ahead_of_dev_passes_and_behind_fails(promoted: Path) -> None:
    _git(promoted, "checkout", "-q", "-b", "feature", "dev")
    _git(promoted, "commit", "-q", "--allow-empty", "-m", "work")
    assert _sync(promoted, "dev", "feature").returncode == 0
    _git(promoted, "checkout", "-q", "dev")
    _git(promoted, "commit", "-q", "--allow-empty", "-m", "someone else's work")
    result = _sync(promoted, "dev", "feature")
    assert result.returncode == 1
    assert "Merge dev into feature" in result.stderr


def test_missing_base_ref_fails(promoted: Path) -> None:
    result = _sync(promoted, "origin/", "dev")
    assert result.returncode == 1
    assert "Base ref not found" in result.stderr


def test_deleted_dev_fails_with_the_recovery_hint(promoted: Path, tmp_path: Path) -> None:
    _git(promoted, "branch", "-D", "dev")
    summary = tmp_path / "summary.md"
    result = _sync(
        promoted,
        "main",
        "dev",
        SYNC_IGNORE_MERGE_COMMITS="1",
        SYNC_MISSING_HINT="Restore dev.",
        GITHUB_ACTIONS="true",
        GITHUB_STEP_SUMMARY=str(summary),
    )
    assert result.returncode == 1
    assert "ERROR: Head ref not found: dev. Restore dev." in result.stderr
    assert "::error::Head ref not found: dev. Restore dev." in result.stdout
    assert "Head ref not found: dev. Restore dev." in summary.read_text()
