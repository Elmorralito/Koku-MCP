"""Canonical brand identity constants for Koku (``koku-mcp``).

Centralizing names here keeps packaging, CLI help, login services, OS keychain entries,
IPC tokens, and plugin entry-point groups aligned without scattering literals across modules.
"""

from __future__ import annotations

NAME = "Koku"
PACKAGE = "koku"
MCP_PACKAGE = "koku-mcp"
CLI = "koku"
SHIM = "koku-shim"
SERVER_NAME = "koku"
SLOGAN = "Carved in local obsidian. Shared across every agent."

# URIs, headers, and OS-level identifiers
URI_SCHEME = "koku"
KEYRING_SERVICE = "koku"
MACOS_LAUNCHD_LABEL = "io.papita.koku.engine"
LINUX_SYSTEMD_UNIT = "koku-engine.service"
WINDOWS_TASK_NAME = r"\Papita\koku-engine"
SOCKET_FILENAME = "koku.sock"
IPC_META_FILENAME = "ipc.json"
TOKEN_HEADER = "X-Koku-Token"  # noqa: S105 - HTTP header name, not a secret
FOLDER_IDENTITY_XATTR = "user.koku.env"
FOLDER_IDENTITY_ADS = ":koku.env"

# Environment variable prefix and canonical names
ENV_PREFIX = "KOKU_"
ENV_DATA_DIR = "KOKU_DATA_DIR"
ENV_SOCKET = "KOKU_SOCKET"
ENV_MASTER_KEY = "KOKU_MASTER_KEY"
ENV_ROOT = "KOKU_ROOT"
ENV_AGENT_TOKEN = "KOKU_AGENT_TOKEN"  # noqa: S105 - env var name, not a secret
ENV_PERF = "KOKU_PERF"

# PEP 621 entry-point groups (populated in M2)
PLUGIN_GROUPS = (
    "koku.synthesis",
    "koku.embeddings",
    "koku.rerank",
    "koku.connectors",
    "koku.sources",
)

# AC-2 "Obsidian Amber Prism" palette tokens
PALETTE_DARK = {
    "bg_canvas": "#0b0b0e",
    "bg_surface": "#14151a",
    "border_subtle": "#262730",
    "border_accent": "#9c8368",
    "text_primary": "#f5f2eb",
    "text_muted": "#9ca3af",
    "accent_primary": "#f59e0b",
    "accent_prism": "#8b5cf6",
    "status_ok": "#10b981",
    "status_warn": "#fbbf24",
    "status_block": "#fb7185",
}
