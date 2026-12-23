"""Policy at the service boundary: the declared rules and the audit of their decisions (ADR-072).

The rules live in one module, :mod:`koku.security.policy`. Every gate decides there and
counts the decision in its process-wide tally; this service is how the engine reaches them, and
it writes the tally to the policy audit.

Gates, their one decision point, and where each is called:

- Remote (ADR-005, ADR-066): ``security.policy.remote``, called by
  ``mining.remote_gate.authorize_remote`` before any model CLI runs.
- Model CLIs (ADR-066): ``mining.cli_provider.require_model_cli`` over ``MODEL_CLIS``;
  connectors: ``resolvers.mcp_caller.refuse_non_connector`` over ``NOT_CONNECTORS``. Both stay
  where the ADR-066 check reads them; ``security.policy.MODEL_CLIS`` is the declared copy.
- Store: ``mining.secrets.looks_like_secret`` (credential-shaped text is never stored), through
  :meth:`may_store`; the redactor (``redact.redactor.for_home``, one construction point).
- Recall, display, teach (ADR-069, ADR-071): ``security.policy.recallable``, ``shows_text``
  and ``teach``, called by ``memory/recall.py``, ``memory/graph.py`` and ``memory/teach.py``.
- Preserve (ADR-052): ``security.policy.preserve``, called by ``engine.preserve.may_preserve``.
- Boundary (ADR-057): ``sources.base.Boundary.admits``, built by each source adapter.
- Retention (ADR-059): ``memory.decay.expire``, run by every ingest cycle.

The audit holds codes and counts only: gate, label, allow or deny, a fixed code, and how many.
It never holds text, a query, a path or an id.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from koku.mining.secrets import looks_like_secret
from koku.redact.redactor import Redactor, for_home
from koku.security import policy
from koku.security.policy import TALLY, Decision, Gate

#: The audit file, one JSON object per line, below the engine's data folder.
AUDIT_FILE = Path("audit") / "policy.jsonl"
#: How often the scheduler's tick folds the counts into the file, and how long rows are kept.
FLUSH_SECONDS = 600.0
KEEP_DAYS = 400


class PolicyService:
    """The declared policy and its audit. Holds no content and takes no engine lock."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self._audit = None if data_dir is None else Path(data_dir) / AUDIT_FILE
        self._flushed = time.monotonic()
        self._lock = threading.Lock()  # a tick's flush and close's flush must not interleave

    # -- the gates ------------------------------------------------------------------------------

    def redactor(self) -> Redactor:
        """The redactor that runs before anything is stored (ADR-056)."""
        return for_home()

    def may_store(self, *texts: str) -> bool:
        """False when any text looks like a credential; such text is neither stored nor queued."""
        return not any(looks_like_secret(text) for text in texts)

    def show(self) -> dict[str, object]:
        """The declared policy, and the decisions counted since the engine started."""
        return {"policy": policy.describe(), "decisions": _rows(TALLY.snapshot())}

    def audit(self, days: int = 30) -> dict[str, object]:
        """Decision counts over the last ``days`` days (today included), saved and unsaved."""
        totals: Counter[tuple[str, str, str, str]] = Counter()
        first = datetime.now(UTC).date().toordinal() - max(days, 0) + 1
        for day, gate, label, outcome, code, n in self._saved():
            if datetime.fromisoformat(day).date().toordinal() >= first:
                totals[(gate, label, outcome, code)] += n
        totals.update(TALLY.snapshot())
        return {"days": days, "decisions": _rows({k: n for k, n in totals.items() if n > 0})}

    def flush(self, *, force: bool = True) -> int:
        """Fold the counted decisions into the audit file and start counting again.

        The file keeps one row per day, gate, label, outcome and code: today's counts are added
        to today's rows, rows older than :data:`KEEP_DAYS` (and unreadable rows) are dropped, and
        the file is replaced atomically. Without ``force`` (the scheduler's 5-second tick) this
        runs at most every :data:`FLUSH_SECONDS`. Returns how many keys were folded in. Any
        failure puts the counts back, so nothing is lost and nothing raises.
        """
        if self._audit is None:
            return 0
        with self._lock:
            now = time.monotonic()
            if not force and now - self._flushed < FLUSH_SECONDS:
                return 0
            self._flushed = now
            counts = TALLY.drain()
            if not counts:
                return 0
            try:
                self._write(self._audit, counts)
            except Exception:
                for (g, lb, o, c), n in counts.items():
                    TALLY.record(Gate(g), lb, Decision(allowed=o == "allow", code=c), n)
                return 0
            return len(counts)

    def _write(self, path: Path, counts: dict[tuple[str, str, str, str], int]) -> None:
        today = datetime.now(UTC).date()
        oldest = today.toordinal() - KEEP_DAYS
        merged: Counter[tuple[str, str, str, str, str]] = Counter()
        for day, gate, label, outcome, code, n in self._saved():
            if datetime.fromisoformat(day).date().toordinal() >= oldest:
                merged[(day, gate, label, outcome, code)] += n
        for (g, lb, o, c), n in counts.items():
            merged[(today.isoformat(), g, lb, o, c)] += n
        lines = [
            json.dumps(
                {"day": d, "gate": g, "label": lb, "outcome": o, "code": c, "n": n},
                sort_keys=True,
            )
            for (d, g, lb, o, c), n in sorted(merged.items())
        ]
        folder = path.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)  # mkdir leaves a folder that already exists as it was
        spare = path.with_name(path.name + ".tmp")
        spare.unlink(missing_ok=True)
        # O_EXCL and O_NOFOLLOW: never write through a file or link someone left there.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(spare, flags, 0o600), "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        os.replace(spare, path)

    def _saved(self) -> list[tuple[str, str, str, str, str, int]]:
        """The audit file's rows that read cleanly; anything else is skipped."""
        if self._audit is None or not self._audit.is_file():
            return []
        out: list[tuple[str, str, str, str, str, int]] = []
        with self._audit.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                    row = (
                        str(entry["day"]),
                        str(entry["gate"]),
                        str(entry["label"]),
                        str(entry["outcome"]),
                        str(entry["code"]),
                        int(entry["n"]),
                    )
                    datetime.fromisoformat(row[0])
                except (KeyError, TypeError, ValueError):
                    continue
                out.append(row)
        return out


def _rows(counts: dict[tuple[str, str, str, str], int]) -> list[dict[str, object]]:
    return [
        {"gate": g, "label": lb, "outcome": o, "code": c, "n": n}
        for (g, lb, o, c), n in sorted(counts.items())
    ]
