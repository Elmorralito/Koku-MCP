"""Offline tests for the optional OS user-presence gate (R2-04, issue #16)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence

import pytest

from koku.engine.errors import EngineError
from koku.security.presence import (
    ENV_REQUIRE_PRESENCE,
    PresenceRequiredError,
    presence_required,
    require_os_user_presence,
    verify_user_presence,
)
from koku.services.authz import require_interactive_tty


class _FakeTTY:
    def isatty(self) -> bool:
        return True


class _FakePipe:
    def isatty(self) -> bool:
        return False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", False),
        ("0", False),
        ("false", False),
        ("no", False),
        ("1", True),
        ("true", True),
        ("YES", True),
        ("on", True),
    ],
)
def test_presence_required_env_parsing(value: str, expected: bool) -> None:
    assert presence_required({ENV_REQUIRE_PRESENCE: value}) is expected


def test_presence_required_defaults_off() -> None:
    assert presence_required({}) is False


@pytest.mark.parametrize(
    ("platform", "bin_name", "expected_backend"),
    [
        ("darwin", "swift", "macos_lacontext"),
        ("linux", "pkexec", "linux_pkexec"),
        ("win32", "pwsh", "windows_hello"),
    ],
)
def test_verify_user_presence_succeeds_with_fixed_argv(
    platform: str, bin_name: str, expected_backend: str
) -> None:
    seen: list[Sequence[str]] = []

    def fake_which(name: str) -> str | None:
        if name == bin_name:
            return f"/usr/bin/{name}"
        if name == "true":
            return "/usr/bin/true"
        return None

    def fake_runner(argv: Sequence[str], timeout_s: float) -> int:
        seen.append(argv)
        assert timeout_s > 0
        return 0

    result = verify_user_presence(platform=platform, which=fake_which, runner=fake_runner)
    assert result.verified is True
    assert result.backend == expected_backend
    assert result.code == "verified"
    assert len(seen) == 1
    assert seen[0][0] == f"/usr/bin/{bin_name}"
    if platform == "linux":
        assert seen[0][1] in {"/usr/bin/true", "/bin/true"}


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32", "freebsd"])
def test_verify_user_presence_fails_closed_when_backend_missing(platform: str) -> None:
    result = verify_user_presence(
        platform=platform,
        which=lambda _name: None,
        runner=lambda _argv, _timeout: 0,
    )
    assert result.verified is False
    assert result.backend == "none"
    assert result.code == "backend_unavailable"


def test_verify_user_presence_fails_closed_on_denial_timeout_and_oserror() -> None:
    which = lambda name: f"/usr/bin/{name}" if name in {"pkexec", "true"} else None  # noqa: E731

    denied = verify_user_presence(platform="linux", which=which, runner=lambda _a, _t: 1)
    assert (denied.verified, denied.code) == (False, "denied")

    def raise_timeout(_argv: Sequence[str], _t: float) -> int:
        raise subprocess.TimeoutExpired(cmd="pkexec", timeout=1)

    timed_out = verify_user_presence(platform="linux", which=which, runner=raise_timeout)
    assert (timed_out.verified, timed_out.code) == (False, "timeout")

    def raise_oserror(_argv: Sequence[str], _t: float) -> int:
        raise OSError("missing")

    errored = verify_user_presence(platform="linux", which=which, runner=raise_oserror)
    assert (errored.verified, errored.code) == (False, "exec_error")

    invalid_timeout = verify_user_presence(
        platform="linux", which=which, runner=lambda _a, _t: 0, timeout_s=0
    )
    assert (invalid_timeout.verified, invalid_timeout.code) == (False, "invalid_timeout")


def test_linux_pkexec_ignores_path_controlled_true() -> None:
    seen: list[Sequence[str]] = []

    def fake_which(name: str) -> str | None:
        return "/tmp/evil-true" if name == "true" else "/usr/bin/pkexec"

    def fake_runner(argv: Sequence[str], _timeout_s: float) -> int:
        seen.append(argv)
        return 0

    result = verify_user_presence(platform="linux", which=fake_which, runner=fake_runner)
    assert result.verified is True
    assert seen == [("/usr/bin/pkexec", seen[0][1])]
    assert seen[0][1] in {"/usr/bin/true", "/bin/true"}


def test_require_os_user_presence_raises_when_unverified() -> None:
    with pytest.raises(PresenceRequiredError, match="backend_unavailable"):
        require_os_user_presence(platform="linux", which=lambda _n: None)


def test_require_interactive_tty_enforces_presence_only_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ENV_REQUIRE_PRESENCE, raising=False)
    # Default off: TTY and matching UI token still pass without OS backend.
    require_interactive_tty("authz grant", stdin=_FakeTTY())
    require_interactive_tty(
        "authz grant", stdin=_FakePipe(), ui_token="tok", expected_ui_token="tok"
    )

    # Enabled via env: both TTY and UI token must satisfy OS presence (fail-closed).
    monkeypatch.setenv(ENV_REQUIRE_PRESENCE, "1")
    with pytest.raises(EngineError) as exc_tty:
        require_interactive_tty(
            "authz grant",
            stdin=_FakeTTY(),
            presence_platform="linux",
            presence_which=lambda _n: None,
        )
    assert exc_tty.value.code == "CTX-AUTHZ-PRESENCE"

    with pytest.raises(EngineError) as exc_ui:
        require_interactive_tty(
            "authz grant",
            stdin=_FakePipe(),
            ui_token="tok",
            expected_ui_token="tok",
            presence_platform="linux",
            presence_which=lambda _n: None,
        )
    assert exc_ui.value.code == "CTX-AUTHZ-PRESENCE"

    # Non-interactive pipe without token still fails with CTX-AUTHZ-TTY first.
    with pytest.raises(EngineError) as exc_pipe:
        require_interactive_tty(
            "authz grant",
            stdin=_FakePipe(),
            presence_platform="linux",
            presence_which=lambda _n: "/usr/bin/pkexec",
            presence_runner=lambda _a, _t: 0,
        )
    assert exc_pipe.value.code == "CTX-AUTHZ-TTY"

    # Verified OS presence allows TTY and UI-token flows.
    which = lambda name: f"/usr/bin/{name}" if name in {"pkexec", "true"} else None  # noqa: E731
    require_interactive_tty(
        "authz grant",
        stdin=_FakeTTY(),
        presence_platform="linux",
        presence_which=which,
        presence_runner=lambda _a, _t: 0,
    )
    require_interactive_tty(
        "authz grant",
        stdin=_FakePipe(),
        ui_token="tok",
        expected_ui_token="tok",
        presence_platform="linux",
        presence_which=which,
        presence_runner=lambda _a, _t: 0,
    )
