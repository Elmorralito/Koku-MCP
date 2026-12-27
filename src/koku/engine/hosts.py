"""5-Host x 3-OS MCP configuration sync, drift check, and clean uninstall (M2 §4.3 / 1B).

Manages user-local MCP entries for:
- ``claude_code`` (``~/.claude.json``)
- ``cursor`` (``~/.cursor/mcp.json``)
- ``gemini_cli`` (``~/.gemini/settings.json``)
- ``antigravity`` (``~/.gemini/config/mcp_config.json``)
- ``copilot`` (``~/.copilot/mcp-config.json``)

All merges are non-destructive: only the ``mcpServers.koku`` entry is written or removed, and
user-local config files are hardened with ``0o600`` on POSIX via :mod:`koku.security.fs_acl`.
Raw bearer tokens are never written to project-tracked files or logs.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import urlparse

from koku.engine.errors import EngineError
from koku.security import fs_acl

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _require_loopback_url(http_url: str) -> str:
    parsed = urlparse(http_url.strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in _LOOPBACK_HOSTS or parsed.username or parsed.password:
        raise EngineError("CTX-HTTP-LOOPBACK")
    return http_url.strip()


ALL_HOSTS: tuple[str, ...] = (
    "claude_code",
    "cursor",
    "gemini_cli",
    "antigravity",
    "copilot",
)
_STDIO_HOSTS = frozenset({"claude_code", "cursor"})


def _resolve_home(
    *,
    home: Path | None = None,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
) -> Path:
    if home is not None:
        return Path(home)
    env = os.environ if environ is None else environ
    if platform == "win32":
        profile = env.get("USERPROFILE")
        if profile:
            return Path(profile)
    return Path.home()


def shim_command(*, platform: str = sys.platform, launcher_path: Path | None = None) -> list[str]:
    """Return the cross-platform stdio shim command (``.exe`` on Windows)."""
    if launcher_path is not None:
        return [str(launcher_path)]
    return ["koku-shim.exe"] if platform == "win32" else ["koku-shim"]


def host_config_paths(
    *,
    home: Path | None = None,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Path]:
    """Return user-local MCP config file paths for all 5 supported hosts across 3 OSes."""
    root = _resolve_home(home=home, platform=platform, environ=environ)
    return {
        "claude_code": root / ".claude.json",
        "cursor": root / ".cursor" / "mcp.json",
        "gemini_cli": root / ".gemini" / "settings.json",
        "antigravity": root / ".gemini" / "config" / "mcp_config.json",
        "copilot": root / ".copilot" / "mcp-config.json",
    }


def build_host_entry(
    host: str,
    *,
    agent_id: str,
    bearer_token: str,
    http_url: str,
    platform: str = sys.platform,
    launcher_path: Path | None = None,
) -> dict[str, object]:
    """Construct the ``mcpServers.koku`` block for one host."""
    if host in _STDIO_HOSTS:
        cmd = shim_command(platform=platform, launcher_path=launcher_path)
        return {
            "command": cmd[0],
            "args": [*cmd[1:], "--consolidated", "--agent", agent_id],
            "env": {"KOKU_AGENT_TOKEN": bearer_token},
        }
    safe_url = _require_loopback_url(http_url)
    return {
        "type": "http",
        "url": safe_url,
        "headers": {"Authorization": f"Bearer {bearer_token}"},
    }


def _read_json_obj(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return {}
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise EngineError("CTX-HOST-CFG") from exc
    if not isinstance(raw, dict):
        raise EngineError("CTX-HOST-CFG")
    return dict(raw)


def _write_private_json(path: Path, data: Mapping[str, object], *, platform: str) -> None:
    fs_acl.ensure_private_dir(path.parent, platform=platform)
    payload = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    scratch = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = fs_acl.open_private_exclusive(scratch, platform=platform)
    try:
        os.write(fd, payload)
        os.fsync(fd)
    except Exception:
        os.close(fd)
        scratch.unlink(missing_ok=True)
        raise
    os.close(fd)
    os.replace(scratch, path)
    fs_acl.fsync_dir(path.parent, platform=platform)


def sync_hosts(
    *,
    tokens: Mapping[str, str],
    http_url: str,
    hosts: Sequence[str] = ALL_HOSTS,
    home: Path | None = None,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
    launcher_path: Path | None = None,
    check_only: bool = False,
) -> dict[str, object]:
    """Sync or drift-check ``mcpServers.koku`` across the requested hosts."""
    paths = host_config_paths(home=home, platform=platform, environ=environ)
    checked: list[str] = []
    updated: list[str] = []
    drift: list[str] = []

    for host in hosts:
        if host not in paths:
            continue
        token = tokens.get(host, "")
        if not token:
            drift.append(f"{host}:missing_token")
            continue
        cfg_path = paths[host]
        expected = build_host_entry(
            host,
            agent_id=host,
            bearer_token=token,
            http_url=http_url,
            platform=platform,
            launcher_path=launcher_path,
        )
        doc = _read_json_obj(cfg_path)
        servers_raw = doc.get("mcpServers")
        servers: dict[str, object] = dict(servers_raw) if isinstance(servers_raw, dict) else {}
        checked.append(host)
        if servers.get("koku") != expected:
            if check_only:
                drift.append(host)
            else:
                servers["koku"] = expected
                doc["mcpServers"] = servers
                _write_private_json(cfg_path, doc, platform=platform)
                updated.append(host)

    return {
        "ok": len(drift) == 0,
        "checked": checked,
        "updated": updated,
        "drift": drift,
    }


def uninstall_hosts(
    *,
    hosts: Sequence[str] = ALL_HOSTS,
    home: Path | None = None,
    platform: str = sys.platform,
    environ: Mapping[str, str] | None = None,
) -> dict[str, object]:
    """Remove only ``mcpServers.koku`` from each host config, preserving all other entries."""
    paths = host_config_paths(home=home, platform=platform, environ=environ)
    removed: list[str] = []
    for host in hosts:
        cfg_path = paths.get(host)
        if cfg_path is None or not cfg_path.is_file():
            continue
        doc = _read_json_obj(cfg_path)
        servers_raw = doc.get("mcpServers")
        if not isinstance(servers_raw, dict) or "koku" not in servers_raw:
            continue
        servers = dict(servers_raw)
        servers.pop("koku", None)
        doc["mcpServers"] = servers
        _write_private_json(cfg_path, doc, platform=platform)
        removed.append(host)
    return {"removed": removed}
