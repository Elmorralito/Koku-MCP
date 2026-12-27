"""Optional OS user-presence verification for privileged approvals (R2-04, issue #16).

Every local channel (CLI, socket, loopback UI) ends at the same engine, which cannot tell a
human from an agent that runs a CLI command with shell access. When ``KOKU_REQUIRE_USER_PRESENCE``
is enabled, privileged approvals additionally require an OS-level user-presence check:

- **macOS (``darwin``):** ``LocalAuthentication`` (``deviceOwnerAuthentication`` — Touch ID or
  login password) invoked via ``swift -e``.
- **Linux (``linux``):** polkit interactive authorization via ``pkexec /usr/bin/true``.
- **Windows (``win32``):** Windows Hello via ``UserConsentVerifier::RequestVerificationAsync``
  invoked through ``pwsh`` or ``powershell``.

Contract:
- **Opt-in by default:** off unless ``KOKU_REQUIRE_USER_PRESENCE`` is truthy (``1``, ``true``,
  ``yes``, ``on``).
- **Fail-closed when enabled:** if the OS backend is missing, times out, raises ``OSError``, or
  exits non-zero, verification returns ``verified=False`` and callers must refuse the action.
- **No user content in argv:** prompts use a fixed static reason string; nothing from vault
  content or secrets is passed to the OS helper.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

ENV_REQUIRE_PRESENCE = "KOKU_REQUIRE_USER_PRESENCE"
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_DEFAULT_TIMEOUT_S = 60.0
_LINUX_TRUE_PATHS = ("/usr/bin/true", "/bin/true")

_MACOS_LACONTEXT_SCRIPT = (
    "import Foundation, LocalAuthentication\n"
    "let ctx = LAContext()\n"
    "var err: NSError?\n"
    "guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) else { exit(2) }\n"
    "let sem = DispatchSemaphore(value: 0)\n"
    "var ok = false\n"
    "ctx.evaluatePolicy(.deviceOwnerAuthentication, "
    'localizedReason: "Approve privileged koku action") { success, _ in\n'
    "    ok = success\n"
    "    sem.signal()\n"
    "}\n"
    "sem.wait()\n"
    "exit(ok ? 0 : 1)\n"
)

_WINDOWS_HELLO_SCRIPT = (
    "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
    "$null = [Windows.Security.Credentials.UI.UserConsentVerifier,"
    "Windows.Security.Credentials.UI,ContentType=WindowsRuntime]; "
    "$op = [Windows.Security.Credentials.UI.UserConsentVerifier]::"
    "RequestVerificationAsync('Approve privileged koku action'); "
    "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | "
    "Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 "
    "-and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
    "$task = $asTask.MakeGenericMethod("
    "[Windows.Security.Credentials.UI.UserConsentVerificationResult]).Invoke($null, @($op)); "
    "if ($task.GetAwaiter().GetResult() -eq 'Verified') { exit 0 } else { exit 1 }"
)


class PresenceRequiredError(PermissionError):
    """Raised when an OS user-presence check is required but did not succeed."""


@dataclass(frozen=True, slots=True)
class PresenceResult:
    """Outcome of one OS user-presence check (never carries user text or secrets)."""

    verified: bool
    backend: str
    code: str


CommandRunner = Callable[[Sequence[str], float], int]
BinaryFinder = Callable[[str], str | None]


def presence_required(environ: Mapping[str, str] | None = None) -> bool:
    """Return True when ``KOKU_REQUIRE_USER_PRESENCE`` enables the OS presence gate."""
    env = os.environ if environ is None else environ
    value = env.get(ENV_REQUIRE_PRESENCE, "").strip().lower()
    return value in _TRUTHY


def _default_runner(argv: Sequence[str], timeout_s: float) -> int:
    proc = subprocess.run(  # noqa: S603 - fixed OS backend argv, shell=False
        argv,
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout_s,
    )
    return proc.returncode


def _linux_true_binary() -> str | None:
    for candidate in _LINUX_TRUE_PATHS:
        if Path(candidate).is_file():
            return candidate
    return None


def _resolve_command(
    platform: str,
    which: BinaryFinder,
) -> tuple[str, tuple[str, ...]] | None:
    resolved: tuple[str, tuple[str, ...]] | None = None
    if platform == "darwin":
        if swift := which("swift"):
            resolved = ("macos_lacontext", (swift, "-e", _MACOS_LACONTEXT_SCRIPT))
    elif platform.startswith("linux"):
        if (pkexec := which("pkexec")) and (true_bin := _linux_true_binary()):
            resolved = ("linux_pkexec", (pkexec, true_bin))
    elif platform == "win32" and (shell := which("pwsh") or which("powershell")):
        resolved = (
            "windows_hello",
            (shell, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_HELLO_SCRIPT),
        )
    return resolved


def verify_user_presence(
    *,
    platform: str | None = None,
    which: BinaryFinder | None = None,
    runner: CommandRunner | None = None,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
) -> PresenceResult:
    """Run the platform user-presence backend; fail closed on missing/denied/errored checks."""
    plat = sys.platform if platform is None else platform
    finder = shutil.which if which is None else which
    run = _default_runner if runner is None else runner

    resolved = _resolve_command(plat, finder)
    if resolved is None:
        return PresenceResult(verified=False, backend="none", code="backend_unavailable")
    backend, argv = resolved
    if timeout_s <= 0:
        return PresenceResult(verified=False, backend=backend, code="invalid_timeout")
    try:
        code = run(argv, timeout_s)
    except subprocess.TimeoutExpired:
        return PresenceResult(verified=False, backend=backend, code="timeout")
    except OSError:
        return PresenceResult(verified=False, backend=backend, code="exec_error")
    if code == 0:
        return PresenceResult(verified=True, backend=backend, code="verified")
    return PresenceResult(verified=False, backend=backend, code="denied")


def require_os_user_presence(
    *,
    platform: str | None = None,
    which: BinaryFinder | None = None,
    runner: CommandRunner | None = None,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
) -> PresenceResult:
    """Verify OS user presence or raise :class:`PresenceRequiredError`."""
    result = verify_user_presence(
        platform=platform,
        which=which,
        runner=runner,
        timeout_s=timeout_s,
    )
    if not result.verified:
        raise PresenceRequiredError(f"user presence verification failed ({result.code})")
    return result
