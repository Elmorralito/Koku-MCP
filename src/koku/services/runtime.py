"""The engine's runtime state that every service shares: one lock, the idle clock, dirty marks.

There is one :class:`Runtime` per engine. Its lock is reentrant and is the only lock a service
takes, so the socket thread and the scheduler share one writer (ADR-060) and a service may call
another (``refresh`` → ``sync`` + ``maintain``, ``me_wipe`` → ``purge``) without deadlock.

Sensitivity handling: nothing here sees user content. Background failures are kept by
exception class name only.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

from koku.contracts import API_VERSION
from koku.engine.errors import EngineError


class Runtime:
    """Lock, interactive tracking, dirty environments and background failure counts."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.registry_lock = threading.RLock()
        self._vault_locks_guard = threading.Lock()
        self._vault_locks: dict[str, threading.RLock] = {}
        # Idle time counts from start, so a fresh engine waits before its first sync.
        self._last_interactive = time.monotonic()
        self._waiting = 0
        self._dirty: set[str] = set()
        # Background failures per environment, by exception class name only (no content).
        self._failures: dict[str, dict[str, int]] = {}
        # Mine progress is counts only, so a poll can wait without the writer lock.
        self._mine_progress: dict[str, tuple[int, dict[str, int]]] = {}
        self._mine_cond = threading.Condition()
        self._deck_launcher: Callable[[int], dict[str, object]] | None = None
        self._deck_closer: Callable[[], None] | None = None

    def set_deck_hooks(
        self,
        launcher: Callable[[int], dict[str, object]],
        closer: Callable[[], None],
    ) -> None:
        """Register lazy Flight Deck lifecycle hooks owned by the Engine."""
        self._deck_launcher = launcher
        self._deck_closer = closer

    def deck_url(self, port: int = 0) -> dict[str, object]:
        """Ensure the loopback Flight Deck UI is running and return a fresh launch URL."""
        if self._deck_launcher is None:
            raise EngineError("CTX-IPC-002")
        return self._deck_launcher(port)

    def close_deck(self) -> None:
        """Shut down the loopback Flight Deck UI if it was started."""
        if self._deck_closer is not None:
            self._deck_closer()

    def vault_lock(self, vault_id: str) -> threading.RLock:
        """Return the reentrant lock scoped to ``vault_id``.

        Heavy CPU work (ONNX embedding, reranking, parsing, redaction) should run outside
        this lock so interactive push hooks never stall behind ingest.
        """
        with self._vault_locks_guard:
            lock = self._vault_locks.get(vault_id)
            if lock is None:
                lock = threading.RLock()
                self._vault_locks[vault_id] = lock
            return lock

    def ping(self) -> dict[str, object]:
        """The health check: the API version this engine speaks."""
        return {"api_version": API_VERSION}

    def note_mine(self, env_id: str, counts: Mapping[str, int]) -> None:
        """Publish how far a mine has got. Counts only, never a path."""
        with self._mine_cond:
            generation = self._mine_progress.get(env_id, (0, {}))[0] + 1
            self._mine_progress[env_id] = (generation, dict(counts))
            self._mine_cond.notify_all()

    def mine_progress(
        self, env_id: str, after: int = 0, timeout_s: float = 0.0
    ) -> dict[str, object]:
        """The newest mine counts newer than ``after``, waiting up to ``timeout_s``.

        This does not take the writer lock, so it can be read while a mine holds it.
        """
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._mine_cond:
            while self._mine_progress.get(env_id, (0, {}))[0] <= after:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._mine_cond.wait(left)
            generation, counts = self._mine_progress.get(env_id, (0, {}))
        body: dict[str, object] = {"generation": generation}
        body.update(counts)
        return body

    # -- interactive requests (docs/v1/04 §6) ------------------------------------------------

    def touch(self) -> None:
        """Note an interactive call now, so background work yields."""
        self._last_interactive = time.monotonic()

    def idle_for(self) -> float:
        """Seconds since the last interactive request."""
        return time.monotonic() - self._last_interactive

    @property
    def waiting(self) -> int:
        """Requests waiting for or running on the engine."""
        return self._waiting

    @contextmanager
    def interactive(self) -> Iterator[None]:
        """Hold background work off while a request waits for or runs on the engine.

        A sync stops at the next file however long the request has waited, and the idle time
        counts from when the request ends.
        """
        self._waiting += 1
        self.touch()
        try:
            yield
        finally:
            self._waiting -= 1
            self.touch()

    # -- dirty environments (maintenance owed) ----------------------------------------------

    def mark_dirty(self, env_id: str) -> None:
        """``env_id`` changed: maintain it on the next idle tick."""
        self._dirty.add(env_id)

    def mark_clean(self, env_id: str) -> None:
        """``env_id`` was maintained or no longer exists."""
        self._dirty.discard(env_id)

    def is_dirty(self, env_id: str) -> bool:
        """Whether ``env_id`` changed since it was last maintained."""
        return env_id in self._dirty

    # -- background failures ----------------------------------------------------------------

    def count_failure(self, env_id: str, exc: BaseException) -> None:
        """Count a background failure for ``env_id`` by exception class name."""
        failures = self._failures.setdefault(env_id, {})
        name = type(exc).__name__
        failures[name] = failures.get(name, 0) + 1

    def failures(self, env_id: str) -> dict[str, int]:
        """Background failures of ``env_id`` by class name (a copy)."""
        return dict(self._failures.get(env_id, {}))
