"""Offline tests for #2: Gemini CLI, Copilot CLI, Antigravity adapters, launcher, and skills."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from koku.engine import brain
from koku.sources.antigravity import AntigravityAdapter
from koku.sources.base import SOURCES, ScanStats
from koku.sources.copilot_cli import CopilotCliAdapter
from koku.sources.gemini_cli import GeminiCliAdapter

ROOT = Path(__file__).resolve().parents[1]


def test_five_sources_registered_and_aliased() -> None:
    assert set(SOURCES) == {"claude_code", "cursor", "gemini_cli", "copilot_cli", "antigravity"}
    assert brain.source_name("gemini-cli") == "gemini_cli"
    assert brain.source_name("copilot") == "copilot_cli"
    assert brain.source_name("antigravity") == "antigravity"
    adapters = brain.default_adapters()
    assert set(adapters) == set(SOURCES)


def test_gemini_cli_adapter_incremental_boundary_and_minimization(tmp_path: Path) -> None:
    proj = tmp_path / "repo"
    other = tmp_path / "other"
    proj.mkdir()
    other.mkdir()
    base = tmp_path / "gemini_tmp"
    chats = base / "proj-hash" / "chats"
    chats.mkdir(parents=True)

    admitted = chats / "session-1.jsonl"
    admitted.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "m1",
                        "role": "user",
                        "cwd": str(proj),
                        "gitBranch": "main",
                        "content": "Fix pyproject packaging",
                        "timestamp": "2026-06-01T10:00:00Z",
                    }
                ),
                json.dumps(
                    {
                        "id": "m2",
                        "role": "model",
                        "cwd": str(proj),
                        "parts": [
                            {"thought": True, "text": "secret internal thought must be skipped"},
                            {"text": "I updated pyproject.toml."},
                        ],
                        "toolCalls": [
                            {
                                "name": "run_shell_command",
                                "args": {"command": "SECRET=1 pytest -q", "path": "pyproject.toml"},
                            }
                        ],
                        "timestamp": "2026-06-01T10:01:00Z",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    outside = chats / "session-2.jsonl"
    outside.write_text(
        json.dumps({"id": "o1", "role": "user", "cwd": str(other), "content": "outside"}) + "\n",
        encoding="utf-8",
    )

    adapter = GeminiCliAdapter(base)
    stats = ScanStats()
    batches = list(adapter.scan(proj, {}, stats))
    assert len(batches) == 1
    batch = batches[0]
    assert batch.session.source == "gemini_cli"
    assert batch.session.branch == "main"
    texts = [t.text for t in batch.turns]
    assert "Fix pyproject packaging" in texts
    assert "I updated pyproject.toml." in texts
    assert "run_shell_command:pytest" in texts
    assert all("secret internal thought" not in t for t in texts)
    assert all("SECRET=1" not in t for t in texts)

    # Second scan with stored cursor sees unchanged file (incremental!).
    stats2 = ScanStats()
    assert list(adapter.scan(proj, {batch.cursor.locator: batch.cursor}, stats2)) == []
    assert stats2.as_dict().get("unchanged") == 1


def test_copilot_cli_and_antigravity_adapters_read_and_enforce_boundary(tmp_path: Path) -> None:
    proj = tmp_path / "workspace"
    proj.mkdir()

    # Copilot CLI events.jsonl
    cop_base = tmp_path / "copilot"
    cop_sess = cop_base / "sess-cop-1"
    cop_sess.mkdir(parents=True)
    (cop_sess / "events.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "e1",
                        "type": "user.message",
                        "timestamp": "2026-06-01T11:00:00Z",
                        "data": {"cwd": str(proj), "content": "Run mypy strict"},
                    }
                ),
                json.dumps(
                    {
                        "id": "e2",
                        "type": "tool.execution_start",
                        "data": {
                            "cwd": str(proj),
                            "toolName": "bash",
                            "arguments": {"command": "TOKEN=abc mypy src/", "path": "src/a.py"},
                        },
                    }
                ),
                json.dumps(
                    {
                        "id": "e3",
                        "type": "tool.execution_result",
                        "data": {"cwd": str(proj), "output": "must not be stored"},
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    cop_batches = list(CopilotCliAdapter(cop_base).scan(proj, {}, ScanStats()))
    assert len(cop_batches) == 1
    assert cop_batches[0].session.external_id == "sess-cop-1"
    cop_texts = [t.text for t in cop_batches[0].turns]
    assert "Run mypy strict" in cop_texts
    assert "bash:mypy" in cop_texts
    assert all("must not be stored" not in t for t in cop_texts)
    assert all("TOKEN=abc" not in t for t in cop_texts)

    # Antigravity brain/<conv>/.system_generated/logs/transcript.jsonl
    agy_base = tmp_path / "agy_brain"
    agy_logs = agy_base / "conv-abc-123" / ".system_generated" / "logs"
    agy_logs.mkdir(parents=True)
    (agy_logs / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "a1",
                        "role": "user",
                        "cwd": str(proj),
                        "text": "Wire 5-host launcher",
                    }
                ),
                json.dumps(
                    {
                        "id": "a2",
                        "role": "tool_call",
                        "cwd": str(proj),
                        "tool": "edit_file",
                        "args": {"Path": str(proj / "launcher/koku-mcp.mjs")},
                    }
                ),
                json.dumps(
                    {
                        "id": "a3",
                        "role": "tool_result",
                        "cwd": str(proj),
                        "text": "tool result excluded",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    agy_batches = list(AntigravityAdapter(agy_base).scan(proj, {}, ScanStats()))
    assert len(agy_batches) == 1
    assert agy_batches[0].session.external_id == "conv-abc-123"
    agy_texts = [t.text for t in agy_batches[0].turns]
    assert "Wire 5-host launcher" in agy_texts
    assert "edit_file" in agy_texts
    assert all("tool result excluded" not in t for t in agy_texts)


def test_launcher_five_host_syntax_and_shipped_skills() -> None:
    node = shutil.which("node")
    if node is not None:
        proc = subprocess.run(
            [node, str(ROOT / "launcher" / "koku-mcp.mjs"), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0
        assert "gemini" in proc.stdout
        assert "antigravity" in proc.stdout
        assert "copilot" in proc.stdout

    koku_skill = (ROOT / "plugin" / "skills" / "koku" / "SKILL.md").read_text(encoding="utf-8")
    sync_skill = (ROOT / "plugin" / "skills" / "koku-sync" / "SKILL.md").read_text(encoding="utf-8")
    assert "orch_board" in koku_skill
    assert "koku deck" in koku_skill
    assert "sync_ingest" in sync_skill
    assert "external_uid" in sync_skill
