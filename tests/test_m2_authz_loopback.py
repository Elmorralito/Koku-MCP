from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from koku.engine.authz import (
    ConfirmationRequiredError,
    Grant,
    hash_token,
    new_agent_token,
    require_interactive_confirmation,
)
from koku.engine.loopback_ipc import read_loopback_meta, write_loopback_meta


def test_r204_blocks_agent_and_noninteractive_yes() -> None:
    with pytest.raises(ConfirmationRequiredError):
        require_interactive_confirmation(is_tty=True, yes_flag=True, caller_is_agent=True)
    with pytest.raises(ConfirmationRequiredError):
        require_interactive_confirmation(is_tty=False, yes_flag=True, caller_is_agent=False)
    with pytest.raises(ConfirmationRequiredError):
        require_interactive_confirmation(is_tty=False, yes_flag=False, caller_is_agent=False)
    require_interactive_confirmation(is_tty=True, yes_flag=False, caller_is_agent=False)


def test_grant_active_expiration_and_revocation() -> None:
    now = datetime.now(tz=UTC)
    active = Grant(
        grant_id="GRT-1",
        subject_kind="trust_group",
        subject_id="trusted_local",
        scope_kind="project",
        scope_id="prj-1",
        capability="read",
        granted_by="ui",
        granted_at=now,
        expires_at=now + timedelta(hours=1),
    )
    assert active.is_active(now)
    assert not active.is_active(now + timedelta(hours=2))

    raw, digest = new_agent_token()
    assert hash_token(raw) == digest
    assert raw != digest


def test_loopback_ipc_meta_roundtrip_and_token_verify(tmp_path: Path) -> None:
    ep = write_loopback_meta(tmp_path, port=54321)
    assert ep.host == "127.0.0.1"
    loaded = read_loopback_meta(tmp_path)
    assert loaded is not None
    assert loaded.port == 54321
    assert loaded.verify_token(ep.token)
    assert not loaded.verify_token("wrong-token")
    assert not loaded.verify_token("")
