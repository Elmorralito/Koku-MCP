"""Recent memory recalls that found nothing: the ``unanswered`` teaching signal (ADR-069 D6).

Recall notes an INSUFFICIENT verdict here; a teaching session offers to teach the answer. The
query is redacted before it is kept and dropped when it looks like a credential. It lives in
memory only, at most :data:`PER_ENVIRONMENT` per environment, and is gone when the engine stops.

Sensitivity handling: holds redacted query text in process memory; never logged, never put in
an event, never written to disk.
"""

from __future__ import annotations

import threading
from collections import deque

from koku.mining.secrets import looks_like_secret
from koku.redact.redactor import for_home

PER_ENVIRONMENT = 50
MAX_QUERY = 200


class RecallSignals:
    """A bounded, thread-safe ring of unanswered queries per environment."""

    def __init__(self, per_environment: int = PER_ENVIRONMENT) -> None:
        self._size = per_environment
        self._rings: dict[str, deque[str]] = {}
        self._lock = threading.Lock()

    def unanswered(self, env_id: str, query: str) -> None:
        """Keep ``query`` (redacted) as unanswered for ``env_id``."""
        text = " ".join(query.split())[:MAX_QUERY]
        if not text or looks_like_secret(text):
            return
        redacted = for_home().redact(text).text
        with self._lock:
            ring = self._rings.setdefault(env_id, deque(maxlen=self._size))
            if redacted in ring:
                ring.remove(redacted)
            ring.append(redacted)

    def recent(self, env_id: str) -> list[str]:
        """Newest first."""
        with self._lock:
            return list(reversed(self._rings.get(env_id, ())))

    def answered(self, env_id: str, query: str) -> None:
        """Drop ``query`` once a person taught or skipped it."""
        with self._lock:
            ring = self._rings.get(env_id)
            if ring is not None and query in ring:
                ring.remove(query)
