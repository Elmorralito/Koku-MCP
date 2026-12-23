"""Key lifecycle: master rotation, data-key rotation, the recovery key (docs/v1/04 §5; ADR-025).

Sensitivity handling: key material passes through here. A new recovery key is returned once to
the caller and never stored or logged; every other result carries ids only.
"""

from __future__ import annotations

from koku.engine import vault
from koku.engine.errors import EngineError
from koku.engine.placement import next_file_name
from koku.security.keys import generate_data_key
from koku.services.base import Service, interactive, locked
from koku.storage.environment import EnvironmentFile, StorageError, delete_files


class KeyService(Service):
    """Rotates the keychain master, the registry key and environment data keys."""

    @interactive
    @locked
    def rotate_master(self) -> dict[str, object]:
        """Replace the keychain master and the registry key (docs/v1/04 §5; ADR-025).

        The registry is copied under a new key wrapped under both masters, the keychain gets
        the new master, and then the old master's box is dropped, so a crash at any step leaves
        a master that opens the registry. A recovery key stays valid. ``KOKU_MASTER_KEY``
        cannot be rotated (``CTX-KEY-002``). Returns no key material.
        """
        handles = self.handles
        if not handles.keys.replaceable:
            raise EngineError("CTX-KEY-002")
        current = handles.keys.get_or_create("registry")
        fresh = generate_data_key()
        publics = vault.recovery_publics(handles.keyfile)
        handles.registry, keys, key = vault.rekey(
            handles.data_dir, handles.registry, handles.keyfile, [current, fresh], publics
        )
        handles.keyfile = keys
        handles.keys.replace("registry", fresh)
        handles.keyfile = vault.rewrap(handles.data_dir, keys, key, masters=[fresh])
        handles.publish("", "key.rotated")
        return {"rotated": "master", "recovery_key": bool(publics)}

    @interactive
    @locked
    def rotate(self, env_id: str) -> dict[str, object]:
        """Copy one environment into a file under a new data key, then drop the old ones.

        Its snapshots are re-encrypted along with it. The registry update is the commit
        point: before it the old file and key are untouched; after it the old key exists only
        in older copies of the registry. A copy that fails is ``CTX-STO-072``. Ids only.
        """
        record = self.handles.require(env_id)
        directory = self.handles.environments_dir
        name = next_file_name(record)
        target = directory / name
        # Left by an attempt that did not commit: the registry does not name it.
        delete_files(target)
        key = generate_data_key()

        def copy(env: EnvironmentFile) -> None:
            try:
                env.copy_to(target, key)
            except StorageError:
                raise EngineError("CTX-STO-072") from None

        self.handles.with_env(env_id, copy)
        self.handles.release(env_id)
        self.handles.registry.set_file(env_id, name, key)
        delete_files(directory / record.file_name)
        self.handles.publish(env_id, "key.rotated", (env_id,))
        return {"env_id": env_id, "rotated": True}

    @interactive
    @locked
    def issue_recovery(self, replace: bool = False) -> dict[str, object]:
        """Issue the recovery key (docs/v1/31): shown once, never stored by koku.

        The registry key is re-keyed and sealed to the new key's public half, so the code
        opens every environment if the keychain entry is lost. Replacing an existing recovery
        key needs ``replace`` (``CTX-KEY-005`` otherwise); the old one stops working. The
        result holds key material: show it to the user once and never log it.
        """
        handles = self.handles
        if handles.keyfile is not None and handles.keyfile.recovery and not replace:
            raise EngineError("CTX-KEY-005")
        master = handles.keys.get_or_create("registry")
        handles.registry, handles.keyfile, code = vault.issue(
            handles.data_dir, handles.registry, handles.keyfile, master
        )
        return {"recovery_key": code}
