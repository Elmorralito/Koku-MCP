"""v1 storage and keys.

Encrypted environment files, schema guards, key rotation and recovery, the key file, and no
plaintext in errors or SQL.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from koku.engine import vault
from koku.engine.errors import EngineError
from koku.engine.keys import MemoryKeyStore, StaticKeyStore
from koku.engine.service import Engine
from koku.security.keys import DataKey, InvalidKeyError, generate_data_key, validate_data_key
from koku.storage import (
    SCHEMA_VERSION,
    EnvironmentFile,
    EnvironmentLockedError,
    StorageError,
    list_snapshots,
    snapshot_pre_migration,
)
from koku.storage.environment import (
    MigrationError,
    SchemaVersionError,
)
from koku.storage.repos import AssetRepo, SearchRepo, StatementRepo
from koku.storage.schema import CORE_TABLES, MEMORY_TABLES, ORCH_TABLES
from tests.v1.conftest import CANARY, make_asset, make_statement


def test_reopen_roundtrips_records(env_path: Path, data_key: DataKey) -> None:
    asset = make_asset()
    stmt = make_statement(asset)
    with EnvironmentFile.create(env_path, data_key) as env:
        AssetRepo(env).upsert_asset(asset)
        StatementRepo(env).insert_statement(stmt)
    with EnvironmentFile.open(env_path, data_key, read_only=True) as env:
        assert env.read_only
        assert AssetRepo(env).get_asset(asset.id) == asset
        assert StatementRepo(env).get_statement(stmt.id) == stmt
        assert StatementRepo(env).get_statement("S-missing") is None
        assert AssetRepo(env).get_asset("A-missing") is None


def test_wrong_key_is_reported_as_locked(env_path: Path, data_key: DataKey) -> None:
    EnvironmentFile.create(env_path, data_key).close()
    with pytest.raises(EnvironmentLockedError):
        EnvironmentFile.open(env_path, generate_data_key())


def test_newer_schema_is_refused(env_path: Path, data_key: DataKey) -> None:
    with EnvironmentFile.create(env_path, data_key) as env:
        env.execute(
            "INSERT INTO schema_version VALUES (?, ?, ?)",
            [SCHEMA_VERSION + 1, datetime.now(tz=UTC).replace(tzinfo=None), "future"],
        )
    with pytest.raises(SchemaVersionError, match="newer"):
        EnvironmentFile.open(env_path, data_key)


def test_failed_migration_is_transactional_and_wrapped(env_path: Path, data_key: DataKey) -> None:
    # Simulate a half-applied v1: tables exist but the version row is gone, so re-running the
    # migration collides on CREATE TABLE. The failure must be a StorageError and must roll
    # back entirely (the sentinel table created inside the same attempt must not persist).
    with EnvironmentFile.create(env_path, data_key) as env:
        env.execute("DELETE FROM schema_version")
    with pytest.raises(MigrationError, match="migration v1 failed"):
        EnvironmentFile.open(env_path, data_key)
    # Still openable with the right key; the rollback left exactly the v1 tables in place.
    env = EnvironmentFile(env_path, data_key, read_only=True)
    try:
        tables = {
            r[0]
            for r in env.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name = 'env'"
            ).fetchall()
        }
        assert set(CORE_TABLES) | set(MEMORY_TABLES) | set(ORCH_TABLES) == tables
    finally:
        env.close()


_TABLE = "| Approver | Limit |\n| --- | --- |\n| Director | 5000 |\n"


def _project(base: Path) -> tuple[Path, Path]:
    """A data directory and a project with one mineable table under ``base``."""
    folder = base / "proj"
    folder.mkdir(parents=True)
    (folder / "policy.md").write_text(_TABLE, encoding="utf-8")
    return base / "data", folder


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return _project(tmp_path)[1]


def _mined(data: Path, keys: MemoryKeyStore | StaticKeyStore, root: Path) -> tuple[Engine, str]:
    engine = Engine(data, keys)
    env_id = engine.setup(root, "finance", "internal")
    assert engine.sync(env_id)["mined"] == 1
    return engine, env_id


def _statements(data: Path, keys: MemoryKeyStore, env_id: str) -> object:
    engine = Engine(data, keys)
    try:
        return engine.status(env_id)["statements"]
    finally:
        engine.close()


def test_rotating_the_master_and_an_environment_key_keeps_every_file_open(
    tmp_path: Path,
) -> None:
    data, root = _project(tmp_path / "master")
    keys = MemoryKeyStore()
    engine, env_id = _mined(data, keys, root)
    old = keys.get_or_create("registry")
    try:
        assert engine.rotate_master() == {"rotated": "master", "recovery_key": False}
        assert engine.status(env_id)["statements"] == 1
    finally:
        engine.close()
    assert keys.get_or_create("registry") != old
    assert not (data / "registry.duckdb").exists()
    assert vault.describe(data) == {"layout": "wrapped", "recovery_key": False, "masters": 1}
    assert _statements(data, keys, env_id) == 1
    stale = MemoryKeyStore()
    stale.replace("registry", old)
    with pytest.raises(EngineError, match="CTX-KEY-001"):
        Engine(data, stale)

    again = Engine(data, keys)
    try:
        again.rotate_master()
    finally:
        again.close()
    assert sorted(path.name for path in data.glob("registry*.duckdb")) == ["registry.2.duckdb"]
    assert _statements(data, keys, env_id) == 1

    # Rotating an environment key copies its file, its index and its snapshots.
    data, root = _project(tmp_path / "environment")
    keys = MemoryKeyStore()
    engine, env_id = _mined(data, keys, root)
    try:
        fts = engine.maintain(env_id)["fts"]
        before = engine.handles.registry.get(env_id)
        assert before is not None
        old_path = data / "environments" / before.file_name
        snapshot = snapshot_pre_migration(old_path, from_version=1)

        assert engine.rotate_key(env_id) == {"env_id": env_id, "rotated": True}

        after = engine.handles.registry.get(env_id)
        assert after is not None
        assert after.file_name == f"{env_id}.1.duckdb"
        assert after.data_key != before.data_key
        assert not old_path.exists()
        assert not snapshot.exists()
        new_path = data / "environments" / after.file_name
        with pytest.raises(EnvironmentLockedError):
            EnvironmentFile.open(new_path, before.data_key)
        copies = list_snapshots(new_path)
        assert len(copies) == 1
        with EnvironmentFile(copies[0], after.data_key, read_only=True) as copy:
            assert copy.counts()["statements"] == 1
        with EnvironmentFile.open(new_path, after.data_key, read_only=True) as moved:
            assert moved.counts()["statements"] == 1
            if fts:
                assert SearchRepo(moved).fts_search("Director", 5) is not None
        assert engine.status(env_id)["statements"] == 1
        engine.rotate_key(env_id)
        assert engine.handles.registry.get(env_id).file_name == f"{env_id}.2.duckdb"  # type: ignore[union-attr]
    finally:
        engine.close()

    # A static master cannot be rotated.
    data, root = _project(tmp_path / "static")
    engine, _env_id = _mined(data, StaticKeyStore("ab" * 32), root)
    try:
        with pytest.raises(EngineError, match="CTX-KEY-002"):
            engine.rotate_master()
        assert vault.describe(data)["layout"] == "direct"
    finally:
        engine.close()


def test_the_recovery_key_restores_access_survives_rotations_and_refuses_misuse(
    tmp_path: Path,
) -> None:
    data, root = _project(tmp_path / "lost")
    keys = MemoryKeyStore()
    engine, env_id = _mined(data, keys, root)
    try:
        code = str(engine.issue_recovery_key()["recovery_key"])
    finally:
        engine.close()
    assert vault.describe(data)["recovery_key"] is True

    lost = MemoryKeyStore()  # the keychain entry is gone; the engine makes a new, wrong one
    with pytest.raises(EngineError, match="CTX-KEY-001"):
        Engine(data, lost)
    fresh = vault.recover(data, lost, code)
    assert fresh != code
    assert _statements(data, lost, env_id) == 1

    with pytest.raises(EngineError, match="CTX-KEY-004"):
        vault.recover(data, MemoryKeyStore(), code)
    other = MemoryKeyStore()
    vault.recover(data, other, fresh)
    assert _statements(data, other, env_id) == 1

    # The recovery key survives rotations and covers environments set up later.
    data, root = _project(tmp_path / "rotations")
    keys = MemoryKeyStore()
    engine, env_id = _mined(data, keys, root)
    later = tmp_path / "rotations" / "later"
    later.mkdir()
    try:
        code = str(engine.issue_recovery_key()["recovery_key"])
        assert engine.rotate_master() == {"rotated": "master", "recovery_key": True}
        engine.rotate_key(env_id)
        second = engine.setup(later, "finance", "internal")
    finally:
        engine.close()
    lost = MemoryKeyStore()
    vault.recover(data, lost, code)
    recovered = Engine(data, lost)
    try:
        assert recovered.status(env_id)["statements"] == 1
        assert recovered.status(second)["statements"] == 0
    finally:
        recovered.close()

    # Reissuing the recovery key needs replace and retires the old one.
    data, root = _project(tmp_path / "reissue")
    keys = MemoryKeyStore()
    engine, _env_id = _mined(data, keys, root)
    try:
        first = str(engine.issue_recovery_key()["recovery_key"])
        with pytest.raises(EngineError, match="CTX-KEY-005"):
            engine.issue_recovery_key()
        replaced = str(engine.issue_recovery_key(replace=True)["recovery_key"])
    finally:
        engine.close()
    with pytest.raises(EngineError, match="CTX-KEY-004"):
        vault.recover(data, MemoryKeyStore(), first)
    assert vault.recover(data, MemoryKeyStore(), replaced)

    # Recovery without an issued key, or with a wrong one, is refused.
    data, root = _project(tmp_path / "refused")
    keys = MemoryKeyStore()
    engine, env_id = _mined(data, keys, root)
    engine.close()
    with pytest.raises(EngineError, match="CTX-KEY-003"):
        vault.recover(data, MemoryKeyStore(), "anything")
    engine = Engine(data, keys)
    try:
        code = str(engine.issue_recovery_key()["recovery_key"])
    finally:
        engine.close()
    typo = code[:-1] + ("0" if code[-1] != "0" else "1")
    for wrong in (typo, "not a recovery key", ""):
        with pytest.raises(EngineError, match="CTX-KEY-004"):
            vault.recover(data, MemoryKeyStore(), wrong)
    with pytest.raises(EngineError, match="CTX-KEY-002"):
        vault.recover(data, StaticKeyStore("ab" * 32), code)
    assert _statements(data, keys, env_id) == 1


def _issued(tmp_path: Path) -> tuple[Path, MemoryKeyStore, str, str]:
    data, keys = tmp_path / "data", MemoryKeyStore()
    root = tmp_path / "proj"
    root.mkdir(parents=True)
    engine = Engine(data, keys)
    try:
        env_id = engine.setup(root, "finance", "internal")
        code = str(engine.issue_recovery_key()["recovery_key"])
        record = engine.handles.registry.get(env_id)
        assert record is not None
        data_key = record.data_key
    finally:
        engine.close()
    return data, keys, code, data_key


def test_keys_wrapped_is_private_and_holds_no_plaintext_key(tmp_path: Path) -> None:
    data, keys, code, data_key = _issued(tmp_path)
    path = data / vault.KEY_FILE
    assert (path.stat().st_mode & 0o777) == 0o600
    raw = path.read_text(encoding="utf-8")
    for secret in (keys.get_or_create("registry"), data_key, code, code.replace("-", "")):
        assert secret not in raw
    assert not (data / f"{vault.KEY_FILE}.tmp").exists()


def test_a_tampered_moved_or_missing_key_file_is_refused(tmp_path: Path) -> None:
    tampers: list[Callable[[dict[str, Any]], dict[str, Any]]] = [
        lambda body: {**body, "registry": "../../elsewhere.duckdb"},
        lambda body: {**body, "generation": body["generation"] + 1},
        lambda body: {**body, "master": []},
        lambda body: {**body, "format": "something-else"},
    ]
    for index, tamper in enumerate(tampers):
        data, keys, _code, _data_key = _issued(tmp_path / f"tampered-{index}")
        path = data / vault.KEY_FILE
        body = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(tamper(body)), encoding="utf-8")
        with pytest.raises(EngineError, match="CTX-STO-070"):
            Engine(data, keys)

    # A box moved to another generation does not open.
    data, keys, _code, _data_key = _issued(tmp_path / "moved")
    path = data / vault.KEY_FILE
    body = json.loads(path.read_text(encoding="utf-8"))
    (data / body["registry"]).rename(data / "registry.9.duckdb")
    path.write_text(
        json.dumps({**body, "generation": 9, "registry": "registry.9.duckdb"}), encoding="utf-8"
    )
    with pytest.raises(EngineError, match="CTX-KEY-001"):
        Engine(data, keys)

    # A missing registry is never replaced by an empty one.
    data, keys, _code, _data_key = _issued(tmp_path / "missing")
    body = json.loads((data / vault.KEY_FILE).read_text(encoding="utf-8"))
    (data / body["registry"]).unlink()
    with pytest.raises(EngineError, match="CTX-STO-070"):
        Engine(data, keys)
    assert not (data / body["registry"]).exists()


def test_keys_and_paths_cannot_break_the_attach_sql(tmp_path: Path, data_key: DataKey) -> None:
    k1, k2 = generate_data_key(), generate_data_key()
    assert k1 != k2
    assert validate_data_key(k1) == k1
    assert len(k1) == 64

    for bad in ("", "short", "A" * 64, "g" * 64, "0" * 63 + "'", "0" * 64 + "'); DROP TABLE x; --"):
        with pytest.raises(InvalidKeyError):
            validate_data_key(bad)
        with pytest.raises(InvalidKeyError):
            EnvironmentFile.create(tmp_path / "x.duckdb", DataKey(bad))
        assert not (tmp_path / "x.duckdb").exists(), bad

    odd = tmp_path / "it's here" / "env.duckdb"
    with EnvironmentFile.create(odd, data_key) as env:
        assert env.schema_version >= 1
    assert odd.exists()


def test_errors_reprs_and_str_carry_ids_not_content(env: EnvironmentFile) -> None:
    asset = make_asset()
    orphan = make_statement(asset, text=CANARY)
    with pytest.raises(StorageError) as excinfo:
        StatementRepo(env).insert_statement(orphan)
    assert CANARY not in str(excinfo.value)
    assert orphan.id in str(excinfo.value)

    AssetRepo(env).upsert_asset(asset)
    stmt = make_statement(asset, text=CANARY)
    StatementRepo(env).insert_statement(stmt)
    fetched = StatementRepo(env).get_statement(stmt.id)
    assert fetched is not None
    assert CANARY not in repr(fetched)
    assert CANARY not in str(fetched)
    assert fetched.text == CANARY  # content is still there for the caller
