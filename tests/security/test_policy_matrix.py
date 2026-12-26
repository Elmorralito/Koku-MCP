"""The enforcing gates themselves, as the code calls them (ADR-072; ADR-066 allowlists).

``tests/security/test_policy.py`` checks the declared policy, gate by label; this file checks
that each enforcing function applies it: the remote gate and its audit, the preserve gate, the
model-CLI and connector allowlists, the store check and the one redactor construction point.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from koku.mining.cli_provider import require_model_cli
from koku.mining.errors import MiningError
from koku.mining.remote_gate import AuditLog, authorize_remote
from koku.model.enums import Sensitivity
from koku.redact.redactor import for_home
from koku.resolvers.adapter import RemoteError
from koku.resolvers.mcp_caller import refuse_non_connector
from koku.services.policy import PolicyService

POLICY = PolicyService()
LABELS = tuple(Sensitivity)
LEAVES_THE_MACHINE = {Sensitivity.PUBLIC, Sensitivity.INTERNAL}


@pytest.mark.security
@pytest.mark.parametrize("label", LABELS)
@pytest.mark.parametrize("remote_enabled", [False, True])
def test_remote_gate(label: Sensitivity, remote_enabled: bool) -> None:
    audit = AuditLog()
    allowed = remote_enabled and label in LEAVES_THE_MACHINE
    if allowed:
        authorize_remote(label, remote_enabled=remote_enabled, audit=audit)
    else:
        with pytest.raises(MiningError, match="CTX-SEC-061"):
            authorize_remote(label, remote_enabled=remote_enabled, audit=audit)
    [entry] = audit.entries
    assert (entry.sensitivity, entry.allowed) == (label.value, allowed)
    assert entry.reason == (
        "allowed" if allowed else "label_not_allowed" if remote_enabled else "remote_disabled"
    )


@pytest.mark.security
@pytest.mark.parametrize(
    ("binary", "allowed"),
    [
        ("claude", True),
        ("cursor-agent", True),
        ("copilot", False),
        ("gemini", True),
        ("/usr/local/bin/claude", True),
        ("ollama", False),
        ("openai", False),
        ("llm", False),
        ("python3", False),
    ],
)
def test_model_cli_gate(binary: str, allowed: bool) -> None:
    if allowed:
        require_model_cli(binary)
    else:
        with pytest.raises(MiningError, match="CTX-SEC-062"):
            require_model_cli(binary)


@pytest.mark.security
@pytest.mark.parametrize(
    ("command", "allowed"),
    [
        (("atlassian-bridge",), True),
        (("/opt/bin/slack-mcp", "--stdio"), True),
        ((), False),
        (("claude", "mcp", "serve"), False),
        (("/opt/bin/aider",), False),
        (("ollama", "serve"), False),
    ],
)
def test_connector_gate(command: tuple[str, ...], allowed: bool) -> None:
    if allowed:
        refuse_non_connector(command)
    else:
        with pytest.raises(RemoteError, match="CTX-SEC-062"):
            refuse_non_connector(command)


@pytest.mark.security
def test_credential_shaped_text_is_never_stored() -> None:
    assert POLICY.may_store("Directors approve purchases up to 5000")
    assert POLICY.may_store()
    # The same credential shapes the v1 record test uses (tests/v1/test_engine.py).
    assert not POLICY.may_store("fine", "Use api_token: 3f9c1e to reach the vendor portal")
    assert not POLICY.may_store("db_password=hunter2")


@pytest.mark.security
def test_the_stored_text_redactor_is_built_in_one_place() -> None:
    # docs/v2/08 §5: one construction point for the redactor and its home-name rule.
    # Only koku.redact.redactor may call Redactor(...); everything else uses for_home().
    src = Path(__file__).resolve().parents[2] / "src" / "koku"
    allowed = src / "redact" / "redactor.py"
    callers = sorted(
        f"{path.relative_to(src)}:{node.lineno}"
        for path in src.rglob("*.py")
        if path != allowed
        for node in ast.walk(ast.parse(path.read_text("utf-8")))
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) or getattr(node.func, "attr", None)) == "Redactor"
    )
    assert callers == []


@pytest.mark.security
def test_the_redactor_hides_the_home_folder_name_when_long_enough(tmp_path: Path) -> None:
    redactor = POLICY.redactor()
    assert redactor is not POLICY.redactor()  # a fresh one per use, as before
    home = tmp_path / "drestx"
    assert "drestx" not in for_home(home).redact(f"{home}/code/a.py by drestx").text
    assert for_home(tmp_path / "me").redact("me and the team").text == "me and the team"
