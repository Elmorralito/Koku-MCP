"""Names and status from the agent CLIs, with the address and the command left out."""

from __future__ import annotations

from koku.cli.agent_inventory import (
    _ordered,
    collect,
    parse_claude_mcp,
    parse_cursor_mcp,
    parse_plugins,
)
from koku.cli.teach_page import APP_JS

_CLAUDE = """Checking MCP server health…

claude.ai Slack: https://mcp.example.test/slack - ✔ Connected
claude.ai Atlassian MCP: https://mcp.example.test/jira - ✔ Connected
claude.ai Zoom: https://mcp.example.test/zoom - ! Needs authentication
koku: /usr/bin/env -u PYTHONPATH /tmp/koku-shim - ✔ Connected
"""


def test_claude_list_keeps_the_name_and_drops_the_address() -> None:
    found = {item["name"]: item["status"] for item in parse_claude_mcp(_CLAUDE)}
    assert found["claude.ai Slack"] == "connected"
    assert found["claude.ai Atlassian MCP"] == "connected"
    assert found["claude.ai Zoom"] == "needs sign-in"
    assert found["koku"] == "connected"
    assert "example.test" not in str(found)


def test_cursor_list_reads_a_status_without_an_address() -> None:
    text = "atlassian: not loaded (needs approval)\nkoku: not loaded (needs approval)\n"
    found = parse_cursor_mcp(text)
    assert found == [
        {"name": "atlassian", "status": "needs approval"},
        {"name": "koku", "status": "needs approval"},
    ]


def test_connected_servers_come_first_then_the_rest() -> None:
    text = (
        "zeta: https://x.test - ! Needs authentication\n"
        "alpha: https://x.test - ✔ Connected\n"
        "beta: https://x.test - ✔ Connected\n"
        "gamma: https://x.test - ! Needs authentication\n"
    )
    names = [item["name"] for item in _ordered(parse_claude_mcp(text))]
    assert names == ["alpha", "beta", "gamma", "zeta"]


def test_koku_is_not_listed_as_a_connector_to_mine() -> None:
    def run(argv: tuple[str, ...]) -> tuple[int, str]:
        if argv[:3] == ("claude", "mcp", "list"):
            return 0, _CLAUDE
        if argv[:3] == ("claude", "plugin", "list"):
            return 0, "[]"
        return 1, ""

    body = collect(run, installed=lambda name: name == "claude")
    claude = body["agents"][0]
    names = [item["name"] for item in claude["mcp"]]
    assert "koku" not in names
    assert claude["connected"] == 2
    assert len(claude["mcp"]) == 3


def test_plugin_names_come_from_the_json_list() -> None:
    assert parse_plugins("[]") == []
    assert parse_plugins('[{"name": "review@market"}, "local"]') == ["review", "local"]
    assert parse_plugins("not json") == []


def test_named_sources_follow_the_agents_that_have_them() -> None:
    def run(argv: tuple[str, ...]) -> tuple[int, str]:
        if argv[:3] == ("claude", "mcp", "list"):
            return 0, _CLAUDE
        if argv[:3] == ("claude", "plugin", "list"):
            return 0, "[]"
        if argv[:3] == ("cursor-agent", "mcp", "list"):
            return 0, "atlassian: not loaded (needs approval)\n"
        return 1, ""

    body = collect(run, installed=lambda name: name != "copilot")
    sources = {row["id"]: row for row in body["sources"]}
    assert sources["slack"]["available"] is True
    assert "Connected on Claude Code" in sources["slack"]["where"]
    assert sources["jira"]["available"] is True
    assert "Needs approval on Cursor" in sources["jira"]["where"]
    assert sources["databricks"]["available"] is False
    assert sources["slack"]["found"] is True
    assert sources["repo"]["found"] is False
    assert sources["repo"]["where"] == "No agent CLI has this connector yet."
    claude = body["agents"][0]
    assert claude["plugins"] == []
    assert "example.test" not in str(body)
    by_name = {item["name"]: item for item in claude["mcp"]}
    assert by_name["claude.ai Slack"]["source"] == "slack"
    assert by_name["claude.ai Atlassian MCP"]["source"] == "jira"
    assert "source" not in by_name["claude.ai Zoom"]
    assert [item["status"] for item in claude["mcp"]] == ["connected", "connected", "needs sign-in"]


def test_the_form_asks_for_that_inventory() -> None:
    assert "/api/agent-tools" in APP_JS
