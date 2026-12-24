"""Tier-3 Read-Only Argv-Allowlisted CLI Adapters (``gh``, ``glab``, ``git``; M3 §5.2).

Never uses ``shell=True``. Every invocation is validated against a strict binary + read-only
subcommand allowlist so write operations (``create``, ``close``, ``delete``, ``merge``, ``edit``)
are rejected fail-closed with ``CTX-CLI-DENY``.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from koku.contracts.providers import ExternalItem, Locality, ProviderCaps
from koku.engine.errors import EngineError

_SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+$")
_SAFE_NUM_RE = re.compile(r"^[0-9]+$")


def _validate_repo(repo: str) -> str:
    clean = repo.strip()
    if not clean or clean.startswith("-") or not _SAFE_REPO_RE.fullmatch(clean):
        raise EngineError("CTX-CLI-DENY")
    return clean


def _validate_num(num: str) -> str:
    clean = num.strip()
    if not _SAFE_NUM_RE.fullmatch(clean):
        raise EngineError("CTX-CLI-DENY")
    return clean


#: Strict read-only argv allowlist: ``binary -> allowed (subcommand, action)`` pairs.
READONLY_ALLOWLIST: dict[str, frozenset[tuple[str, ...]]] = {
    "gh": frozenset(
        {
            ("issue", "list"),
            ("issue", "view"),
            ("pr", "list"),
            ("pr", "view"),
        }
    ),
    "glab": frozenset(
        {
            ("issue", "list"),
            ("issue", "view"),
            ("mr", "list"),
            ("mr", "view"),
        }
    ),
    "git": frozenset(
        {
            ("status",),
            ("log",),
            ("rev-parse",),
        }
    ),
}

SubprocessRunner = Callable[[Sequence[str]], str]


def validate_readonly_argv(argv: Sequence[str]) -> tuple[str, ...]:
    """Validate ``argv`` against :data:`READONLY_ALLOWLIST` or raise ``CTX-CLI-DENY``."""
    args = tuple(str(a) for a in argv)
    if len(args) < 2:
        raise EngineError("CTX-CLI-DENY")
    binary = args[0]
    allowed = READONLY_ALLOWLIST.get(binary)
    if allowed is None:
        raise EngineError("CTX-CLI-DENY")
    for prefix in allowed:
        if args[1 : 1 + len(prefix)] == prefix:
            return args
    raise EngineError("CTX-CLI-DENY")


def _exec_subprocess(argv: Sequence[str]) -> str:
    try:
        proc = subprocess.run(  # noqa: S603
            list(argv),
            capture_output=True,
            text=True,
            timeout=20.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EngineError("CTX-RES-050") from exc
    if proc.returncode != 0:
        raise EngineError("CTX-RES-050")
    return proc.stdout


def run_readonly_cli(argv: Sequence[str], *, runner: SubprocessRunner | None = None) -> str:
    """Execute one strictly allowlisted read-only CLI command."""
    safe_argv = validate_readonly_argv(argv)
    exec_fn = _exec_subprocess if runner is None else runner
    return exec_fn(safe_argv)


@dataclass(slots=True)
class GhCliConnector:
    """Tier-3 read-only GitHub CLI adapter (reuses developer's existing ``gh auth``)."""

    provider_id: str = "cli_gh"
    repo: str = ""
    runner: SubprocessRunner | None = None

    def capabilities(self) -> ProviderCaps:
        """Declare read-only local subprocess capabilities."""
        return ProviderCaps(
            provider_id=self.provider_id,
            kind="connector",
            locality=Locality.LOCAL_SUBPROCESS,
            supports_structured_json=True,
        )

    def fetch_item(self, uri: str) -> ExternalItem:
        """Fetch one issue by ``github://owner/repo#number`` via ``gh issue view``."""
        repo, number = _parse_gh_uri(uri, self.repo)
        safe_repo = _validate_repo(repo)
        safe_num = _validate_num(number)
        argv = [
            "gh",
            "issue",
            "view",
            safe_num,
            "--repo",
            safe_repo,
            "--json",
            "id,number,title,body,state,url,updatedAt",
        ]
        raw = json.loads(run_readonly_cli(argv, runner=self.runner))
        return _gh_row_to_item(raw, safe_repo, kind="issue")

    def list_updates(
        self, query: Mapping[str, object], since_iso: str | None = None
    ) -> list[ExternalItem]:
        """List GitHub issues or PRs via ``gh issue|pr list --json``."""
        raw_repo = str(query.get("repo") or self.repo).strip()
        if not raw_repo:
            raise EngineError("CTX-CLI-ARGS")
        repo = _validate_repo(raw_repo)
        kind = "pr" if str(query.get("kind", "issue")) == "pr" else "issue"
        limit = str(min(max(int(query.get("limit", 20)), 1), 100))  # type: ignore[call-overload]
        argv = [
            "gh",
            kind,
            "list",
            "--repo",
            repo,
            "--limit",
            limit,
            "--json",
            "id,number,title,body,state,url,updatedAt",
        ]
        rows = json.loads(run_readonly_cli(argv, runner=self.runner))
        if not isinstance(rows, list):
            return []
        items = [_gh_row_to_item(r, repo, kind=kind) for r in rows if isinstance(r, Mapping)]
        if since_iso:
            items = [it for it in items if not it.updated_at_iso or it.updated_at_iso >= since_iso]
        return items


@dataclass(slots=True)
class GlabCliConnector:
    """Tier-3 read-only GitLab CLI adapter (reuses developer's existing ``glab auth``)."""

    provider_id: str = "cli_glab"
    repo: str = ""
    runner: SubprocessRunner | None = None

    def capabilities(self) -> ProviderCaps:
        """Declare read-only local subprocess capabilities."""
        return ProviderCaps(
            provider_id=self.provider_id,
            kind="connector",
            locality=Locality.LOCAL_SUBPROCESS,
            supports_structured_json=True,
        )

    def fetch_item(self, uri: str) -> ExternalItem:
        """Fetch one GitLab issue via ``glab issue view --output json``."""
        iid = _validate_num(uri.rsplit("#", 1)[-1])
        argv = ["glab", "issue", "view", iid, "--output", "json"]
        if self.repo:
            argv.extend(["--repo", _validate_repo(self.repo)])
        raw = json.loads(run_readonly_cli(argv, runner=self.runner))
        return _glab_row_to_item(raw)

    def list_updates(
        self, query: Mapping[str, object], since_iso: str | None = None
    ) -> list[ExternalItem]:
        """List GitLab issues via ``glab issue list --output json``."""
        raw_repo = str(query.get("repo") or self.repo).strip()
        argv = ["glab", "issue", "list", "--output", "json"]
        if raw_repo:
            argv.extend(["--repo", _validate_repo(raw_repo)])
        rows = json.loads(run_readonly_cli(argv, runner=self.runner))
        if not isinstance(rows, list):
            return []
        items = [_glab_row_to_item(r) for r in rows if isinstance(r, Mapping)]
        if since_iso:
            items = [it for it in items if not it.updated_at_iso or it.updated_at_iso >= since_iso]
        return items


def _parse_gh_uri(uri: str, default_repo: str) -> tuple[str, str]:
    clean = uri.removeprefix("github://")
    if "#" in clean:
        repo_part, num_part = clean.split("#", 1)
        return (repo_part or default_repo), num_part
    return default_repo, clean


def _gh_row_to_item(raw: Mapping[str, object], repo: str, *, kind: str) -> ExternalItem:
    node_id = str(raw.get("id") or f"{repo}#{raw.get('number', '')}")
    number = str(raw.get("number", ""))
    display_uri = f"github://{repo}#{number}" if number else str(raw.get("url", ""))
    return ExternalItem(
        external_uid=f"gh_node:{node_id}",
        display_uri=display_uri,
        provider="github",
        kind=kind,
        title=str(raw.get("title", "")),
        body=str(raw.get("body", "")),
        status=str(raw.get("state", "open")).lower(),
        etag="",
        updated_at_iso=str(raw.get("updatedAt", "")),
        metadata={"repo": repo, "number": number, "url": str(raw.get("url", ""))},
    )


def _glab_row_to_item(raw: Mapping[str, object]) -> ExternalItem:
    gid = str(raw.get("id") or raw.get("iid") or "")
    iid = str(raw.get("iid", gid))
    web_url = str(raw.get("web_url", ""))
    return ExternalItem(
        external_uid=f"glab_id:{gid}",
        display_uri=web_url or f"gitlab://issue#{iid}",
        provider="gitlab",
        kind="issue",
        title=str(raw.get("title", "")),
        body=str(raw.get("description", "")),
        status=str(raw.get("state", "opened")).lower(),
        etag="",
        updated_at_iso=str(raw.get("updated_at", "")),
        metadata={"iid": iid, "web_url": web_url},
    )
