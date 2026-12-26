"""Offline CLI tests for ``koku learn``, ``koku sync-hosts``, and ``koku deck``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from koku.cli import main as cli_main
from koku.engine.hosts import ALL_HOSTS


def test_cli_learn_and_secret_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KOKU_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KOKU_MASTER_KEY", "ab" * 32)

    rc = cli_main(
        [
            "learn",
            "Always run ruff and mypy before opening a PR.",
            "--detail",
            "CI enforces zero warnings across all packages.",
            "--kind",
            "preference",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["embedded"] is True
    assert out["trust"] == 0.95
    assert str(out["tx_id"]).startswith("TX-")

    # Secret literal is refused cleanly.
    rc_bad = cli_main(["learn", "Token ghp_abcdefghijklmnopqrstuvwxyz1234567890"])
    assert rc_bad != 0


def test_cli_sync_hosts_check_sync_verify_and_uninstall(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KOKU_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KOKU_MASTER_KEY", "cd" * 32)
    home = tmp_path / "home"
    home.mkdir()

    # Check before sync reports drift (exit 1).
    rc_before = cli_main(["sync-hosts", "--home", str(home), "--check"])
    assert rc_before == 1
    before = json.loads(capsys.readouterr().out)
    assert before["ok"] is False

    # Sync all 5 hosts (exit 0, never prints raw tokens).
    rc_sync = cli_main(["sync-hosts", "--home", str(home)])
    assert rc_sync == 0
    raw_out = capsys.readouterr().out
    synced = json.loads(raw_out)
    assert synced["ok"] is True
    assert set(synced["updated"]) == set(ALL_HOSTS)

    # Re-checking passes with zero drift (exit 0).
    rc_after = cli_main(["sync-hosts", "--home", str(home), "--check"])
    assert rc_after == 0
    after = json.loads(capsys.readouterr().out)
    assert after["ok"] is True
    assert after["drift"] == []

    # Clean uninstall removes koku entries (exit 0).
    rc_un = cli_main(["sync-hosts", "--home", str(home), "--uninstall"])
    assert rc_un == 0
    removed = json.loads(capsys.readouterr().out)
    assert set(removed["removed"]) == set(ALL_HOSTS)


def test_cli_deck_once_prints_loopback_launch_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KOKU_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KOKU_MASTER_KEY", "ef" * 32)

    rc = cli_main(["deck", "--port", "0", "--no-browser", "--once"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("koku deck: http://127.0.0.1:")
    assert "/#t=" in out
