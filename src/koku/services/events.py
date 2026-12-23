"""The in-process event bus: a ring of recent events and a long poll (ADR-068 §event feed).

Services publish after the write that caused an event committed (see
:meth:`koku.services.handles.EnvironmentHandles.publish`). Readers poll with the last ``seq``
they saw. The ring keeps the newest events only; a reader that fell further behind is told so
with ``gap`` and resynchronises from a fresh read.

The bus has its own condition variable, never the engine lock: a poll waits without holding
up a request or the scheduler.

Sensitivity handling: an event carries ids, a type and counts only (:mod:`koku.contracts.events`).
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime

from koku.contracts.events import Event

#: Events kept in memory per engine. Persistence is legacy-item's call (ADR-068 D3).
CAPACITY = 10_000
#: Events returned by one poll.
MAX_BATCH = 500


class EventBus:
    """Publish and poll domain events. Thread-safe."""

    def __init__(self, capacity: int = CAPACITY) -> None:
        self._ring: deque[Event] = deque(maxlen=capacity)
        self._seq = 0
        self._cond = threading.Condition()
        self._closed = False

    @property
    def last_seq(self) -> int:
        """The ``seq`` of the newest event, 0 before the first."""
        with self._cond:
            return self._seq

    def publish(
        self,
        env_id: str,
        type_: str,
        ids: tuple[str, ...] = (),
        counts: Mapping[str, int] | None = None,
    ) -> Event:
        """Append an event and wake the pollers. Ids and counts only, never text."""
        with self._cond:
            self._seq += 1
            event = Event(
                seq=self._seq,
                ts=datetime.now(tz=UTC),
                env_id=env_id,
                type=type_,
                ids=tuple(ids),
                counts=dict(counts or {}),
            )
            self._ring.append(event)
            self._cond.notify_all()
            return event

    def poll(
        self, after_seq: int = 0, timeout_s: float = 0.0, env_id: str = ""
    ) -> dict[str, object]:
        """Events newer than ``after_seq``, waiting up to ``timeout_s`` for the first one.

        ``env_id`` keeps one environment's events (plus engine-wide ones, whose ``env_id`` is
        empty). ``gap`` is true when events after ``after_seq`` already left the ring.
        """
        deadline = time.monotonic() + max(0.0, timeout_s)
        with self._cond:
            while True:
                found = self._after(after_seq, env_id)
                left = deadline - time.monotonic()
                if found or self._closed or left <= 0:
                    break
                self._cond.wait(left)
            oldest = self._ring[0].seq if self._ring else self._seq + 1
            batch = found[:MAX_BATCH]
            return {
                "events": [event.to_dict() for event in batch],
                "next_seq": batch[-1].seq if len(found) > MAX_BATCH else self._seq,
                "gap": after_seq + 1 < oldest and self._seq > after_seq,
            }

    def _after(self, after_seq: int, env_id: str) -> list[Event]:
        return [
            event
            for event in self._ring
            if event.seq > after_seq and (not env_id or event.env_id in {env_id, ""})
        ]

    def close(self) -> None:
        """Wake every poller; later polls return at once."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()
