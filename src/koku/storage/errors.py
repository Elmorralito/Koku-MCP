"""Storage failures. Messages never contain user content."""

from __future__ import annotations


class StorageError(Exception):
    """Base class for storage failures. Messages never contain user content."""


class EnvironmentLockedError(StorageError):
    """The file is encrypted and the key is missing or wrong (docs/v1/04 §7 'locked')."""


class SchemaVersionError(StorageError):
    """The file was written by a newer engine (docs/v1/04 §7, §9)."""


class MigrationError(StorageError):
    """A migration step failed; the transaction was rolled back and the file left as it was."""


class StatementNotFoundError(StorageError):
    """``get_statement`` or an evidence span referenced an unknown id."""


class EdgeEndpointError(StorageError):
    """An edge endpoint is not an asset, statement or concept (docs/v1/03 §7)."""


class RelocationConflictError(StorageError):
    """A moved asset's new uri is already an asset in this file (ADR-025)."""
