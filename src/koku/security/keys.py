"""Data keys for environment files (ADR-002; docs/v1/04 §5; docs/v1/31).

Phase 1 slice: per-file data keys are 256-bit random values rendered as 64 lowercase hex
characters, which is the form DuckDB accepts in ``ATTACH … (ENCRYPTION_KEY '…')``. The engine
stores those keys in the registry file. The registry opens with the master key (OS keychain,
or ``KOKU_MASTER_KEY`` in tests) directly, or with a registry key that ``keys.wrapped`` holds
wrapped under the master and sealed to the recovery key (``koku.security.wrap``, ADR-025).
Both kinds of key rotate.

Sensitivity handling: keys are never logged, never written to disk in plaintext by this
module, and are validated before being interpolated into SQL (they cannot carry quotes).
"""

from __future__ import annotations

import re
import secrets
from typing import Final, NewType

DataKey = NewType("DataKey", str)

_KEY_RE: Final = re.compile(r"^[0-9a-f]{64}$")
KEY_BYTES: Final = 32


class InvalidKeyError(ValueError):
    """The value is not a well-formed koku data key."""


def generate_data_key() -> DataKey:
    """Return a fresh 256-bit data key as 64 lowercase hex characters."""
    return DataKey(secrets.token_hex(KEY_BYTES))


def validate_data_key(value: str) -> DataKey:
    """Validate ``value`` as a data key; raises :class:`InvalidKeyError` otherwise.

    The regex check doubles as the SQL-injection guard for ``ENCRYPTION_KEY`` literals, which
    DuckDB does not accept as bound parameters.
    """
    if not _KEY_RE.match(value):
        raise InvalidKeyError("data key must be 64 lowercase hex characters")
    return DataKey(value)
