"""Master key for the registry (ADR-002, ADR-025).

The master key opens the registry: directly (``registry.duckdb``) until the first key
operation, then by unwrapping the registry key in ``keys.wrapped`` (``koku.engine.vault``).
Per-environment data keys live in the registry, so they are protected by it. Tests pass
:class:`MemoryKeyStore` or :class:`StaticKeyStore`; the process default is the OS keychain.

Sensitivity handling: keys are never logged and never placed in an exception.
"""

from __future__ import annotations

from typing import Protocol

from koku.engine.errors import EngineError
from koku.security.keys import generate_data_key, validate_data_key


class KeyStore(Protocol):
    """Something that can return a stable master key for ``account``."""

    @property
    def replaceable(self) -> bool:
        """Whether :meth:`replace` can store a new key (rotation and recovery need it)."""

    def get_or_create(self, account: str) -> str:
        """Return the existing key, or store a fresh one and return it."""

    def replace(self, account: str, key: str) -> None:
        """Store ``key`` for ``account`` in place of the current one."""


class MemoryKeyStore:
    """Process-local keys. For tests; the keys disappear when the object does."""

    replaceable = True

    def __init__(self) -> None:
        self._keys: dict[str, str] = {}

    def get_or_create(self, account: str) -> str:
        """Return the key already issued for ``account``, or a new one."""
        found = self._keys.get(account)
        if found is None:
            found = generate_data_key()
            self._keys[account] = found
        return found

    def replace(self, account: str, key: str) -> None:
        """Keep ``key`` for ``account``."""
        self._keys[account] = validate_data_key(key)


class StaticKeyStore:
    """Always return one validated key. Used when ``KOKU_MASTER_KEY`` is set."""

    replaceable = False

    def __init__(self, key: str) -> None:
        self._key = validate_data_key(key)

    def get_or_create(self, account: str) -> str:
        """Return the configured key. ``account`` is ignored."""
        return self._key

    def replace(self, account: str, key: str) -> None:
        """Refuse: the variable belongs to whoever set it (``CTX-KEY-002``)."""
        raise EngineError("CTX-KEY-002")


class KeyringStore:
    """OS keychain via :mod:`keyring`. The service name is ``koku``."""

    replaceable = True

    def get_or_create(self, account: str) -> str:
        """Return the keychain entry, creating one on the first call."""
        import keyring  # noqa: PLC0415
        from keyring.errors import KeyringError, NoKeyringError  # noqa: PLC0415

        try:
            found = keyring.get_password("koku", account)
            if found:
                return validate_data_key(found)
            fresh = generate_data_key()
            keyring.set_password("koku", account, fresh)
            return fresh
        except NoKeyringError:
            raise EngineError("CTX-KEY-006") from None
        except KeyringError:
            raise EngineError("CTX-KEY-001") from None

    def replace(self, account: str, key: str) -> None:
        """Overwrite the keychain entry. Missing backend is ``CTX-KEY-006``."""
        import keyring  # noqa: PLC0415
        from keyring.errors import KeyringError, NoKeyringError  # noqa: PLC0415

        try:
            keyring.set_password("koku", account, validate_data_key(key))
        except NoKeyringError:
            raise EngineError("CTX-KEY-006") from None
        except KeyringError:
            raise EngineError("CTX-KEY-001") from None
