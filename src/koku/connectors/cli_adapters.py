"""Tier-3 read-only CLI adapters (``gh``, ``glab``, ``git``) with strict argv allowlists."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

from koku.connectors.sync import ExternalSnapshot

Runner = Callable[[Sequence[str], Path], tuple[int, str, str]]


class CliAdapterError(RuntimeError):
    """Raised when a Tier-3 CLI command is disallowed or exits non-zero."""


def _default_run(argv: Sequence[str], cwd: Path) -> tuple[int, str, str]:
    proc = subprocess.run(  # noqa: S603
        list(argv),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _validate_target(target: str) -> str:
    clean = target.strip()
    if not clean or clean.startswith("-"):
        raise CliAdapterError(f"invalid repository target: {target!r}")
    return clean


def fetch_github_issues(
    repo: str,
    *,
    cwd: Path,
    limit: int = 20,
    run: Runner = _default_run,
) -> list[ExternalSnapshot]:
    """Fetch open GitHub issues via ``gh issue list --json`` (read-only)."""
    clean_repo = _validate_target(repo)
    argv = [
        "gh",
        "issue",
        "list",
        "--repo",
        clean_repo,
        "--limit",
        str(max(1, min(limit, 100))),
        "--json",
        "id,number,title,body,state,updatedAt",
    ]
    code, out, err = run(argv, cwd)
    if code != 0:
        raise CliAdapterError(f"gh issue list failed: {err.strip()}")
    rows = json.loads(out or "[]")
    if not isinstance(rows, list):
        raise CliAdapterError("gh issue list returned non-list JSON")
    return [
        ExternalSnapshot(
            external_uid=f"gh_node:{item['id']}",
            display_uri=f"github://{clean_repo}#{item['number']}",
            provider="github",
            kind="issue",
            title=str(item.get("title", "")),
            body=str(item.get("body", "")),
            status=str(item.get("state", "OPEN")).lower(),
            updated_at_iso=str(item.get("updatedAt", "")),
        )
        for item in rows
    ]


def fetch_gitlab_issues(
    project: str,
    *,
    cwd: Path,
    limit: int = 20,
    run: Runner = _default_run,
) -> list[ExternalSnapshot]:
    """Fetch open GitLab issues via ``glab issue list --output json`` (read-only)."""
    clean_project = _validate_target(project)
    argv = [
        "glab",
        "issue",
        "list",
        "--repo",
        clean_project,
        "--per-page",
        str(max(1, min(limit, 100))),
        "--output",
        "json",
    ]
    code, out, err = run(argv, cwd)
    if code != 0:
        raise CliAdapterError(f"glab issue list failed: {err.strip()}")
    rows = json.loads(out or "[]")
    if not isinstance(rows, list):
        raise CliAdapterError("glab issue list returned non-list JSON")
    return [
        ExternalSnapshot(
            external_uid=f"gl_id:{item['id']}",
            display_uri=f"gitlab://{clean_project}#{item['iid']}",
            provider="gitlab",
            kind="issue",
            title=str(item.get("title", "")),
            body=str(item.get("description", "")),
            status=str(item.get("state", "opened")).lower(),
            updated_at_iso=str(item.get("updated_at", "")),
        )
        for item in rows
    ]
