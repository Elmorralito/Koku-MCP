"""Cross-platform path resolution and private file ACL tests (Linux, macOS, Windows)."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from koku.engine import paths
from koku.security import fs_acl


def test_fs_acl_posix_permissions_and_exclusive_open(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX permission mode assertions apply on POSIX hosts")

    priv_dir = fs_acl.ensure_private_dir(tmp_path / "vaults" / "nested", platform="linux")
    assert priv_dir.is_dir()
    assert stat.S_IMODE(priv_dir.stat().st_mode) == 0o700

    secret_file = priv_dir / "keys.wrapped"
    fd = fs_acl.open_private_exclusive(secret_file, platform="linux")
    try:
        os.write(fd, b"wrapped-payload")
    finally:
        os.close(fd)

    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        fs_acl.open_private_exclusive(secret_file, platform="linux")

    secret_file.chmod(0o644)
    fs_acl.harden_private_file(secret_file, platform="linux")
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    fs_acl.fsync_dir(priv_dir, platform="linux")


def test_fs_acl_windows_simulation_safe(tmp_path: Path) -> None:
    win_dir = fs_acl.ensure_private_dir(tmp_path / "appdata" / "koku", platform="win32")
    assert win_dir.is_dir()

    target = win_dir / "ipc.json"
    fd = fs_acl.open_private_exclusive(target, platform="win32")
    try:
        os.write(fd, b'{"port": 49152}')
    finally:
        os.close(fd)

    assert target.read_text(encoding="utf-8") == '{"port": 49152}'
    fs_acl.harden_private_file(target, platform="win32")
    fs_acl.fsync_dir(win_dir, platform="win32")


def test_paths_linux_macos_windows_and_overrides(tmp_path: Path) -> None:
    # Linux with XDG vars
    linux_env = {
        "XDG_DATA_HOME": "/srv/xdg/data",
        "XDG_CONFIG_HOME": "/srv/xdg/config",
        "XDG_RUNTIME_DIR": "/run/user/1000",
    }
    assert paths.data_dir(platform="linux", environ=linux_env) == Path("/srv/xdg/data/koku")
    assert paths.config_dir(platform="linux", environ=linux_env) == Path("/srv/xdg/config/koku")
    assert paths.socket_path(platform="linux", environ=linux_env) == Path(
        "/run/user/1000/koku.sock"
    )

    # Linux fallback without XDG_RUNTIME_DIR uses data_dir/koku.sock
    linux_min: dict[str, str] = {}
    assert paths.data_dir(platform="linux", environ=linux_min) == (
        Path.home() / ".local" / "share" / "koku"
    )
    assert paths.config_dir(platform="linux", environ=linux_min) == (
        Path.home() / ".config" / "koku"
    )
    assert paths.socket_path(platform="linux", environ=linux_min) == (
        Path.home() / ".local" / "share" / "koku" / "koku.sock"
    )

    # macOS
    darwin_env = {"TMPDIR": "/var/folders/xx/T"}
    assert paths.data_dir(platform="darwin", environ=darwin_env) == (
        Path.home() / "Library" / "Application Support" / "koku"
    )
    assert paths.config_dir(platform="darwin", environ=darwin_env) == (
        Path.home() / "Library" / "Application Support" / "koku"
    )
    assert paths.socket_path(platform="darwin", environ=darwin_env) == Path(
        "/var/folders/xx/T/koku.sock"
    )

    # Windows (%LOCALAPPDATA%, %APPDATA%, ipc.json)
    win_env = {
        "LOCALAPPDATA": "/win/Users/alice/AppData/Local",
        "APPDATA": "/win/Users/alice/AppData/Roaming",
    }
    assert paths.data_dir(platform="win32", environ=win_env) == Path(
        "/win/Users/alice/AppData/Local/koku"
    )
    assert paths.config_dir(platform="win32", environ=win_env) == Path(
        "/win/Users/alice/AppData/Roaming/koku"
    )
    assert paths.socket_path(platform="win32", environ=win_env) == Path(
        "/win/Users/alice/AppData/Local/koku/ipc.json"
    )

    # Windows fallback when LOCALAPPDATA/APPDATA unset
    assert paths.data_dir(platform="win32", environ={}) == (
        Path.home() / "AppData" / "Local" / "koku"
    )
    assert paths.config_dir(platform="win32", environ={}) == (
        Path.home() / "AppData" / "Roaming" / "koku"
    )

    # Explicit KOKU_* overrides take precedence on every platform
    override_env = {
        "KOKU_DATA_DIR": str(tmp_path / "custom-data"),
        "KOKU_CONFIG_DIR": str(tmp_path / "custom-cfg"),
        "KOKU_SOCKET": str(tmp_path / "custom.sock"),
    }
    for plat in ("linux", "darwin", "win32"):
        assert paths.data_dir(platform=plat, environ=override_env) == tmp_path / "custom-data"
        assert paths.config_dir(platform=plat, environ=override_env) == tmp_path / "custom-cfg"
        assert paths.socket_path(platform=plat, environ=override_env) == tmp_path / "custom.sock"
