"""A person's answers that must outlive a re-mine of a v1 statement (ADR-069 "Statements").

``persist_statements`` rewrites a statement's row on every mine and ``refresh_trust`` recomputes
its trust, so a person's ``confirm`` or ``deactivate`` would last until the next sync. The audit
log (``mem_teach_log``) is the record; this module reads its live rows and re-applies them.

Kept apart from :mod:`koku.memory.teach` so the mining and trust code can import it without
pulling in pointers, vectors or recall. It reads ids, actions and statuses only.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from koku.model.enums import StatementStatus
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import StatementRepo

#: ADR-008 ``user_confirmed``: a confirmed statement's trust never falls below this.
CONFIRMED_TRUST = 0.9
#: The status a person's ``deactivate`` gives a statement: ADR-008's zero-trust status, which
#: every plan already filters out.
DEACTIVATED = StatementStatus.QUARANTINED
_ACTIONS = ("confirm", "deactivate", "reactivate")


def statement_overrides(
    env: EnvironmentFile, statement_ids: Iterable[str] | None = None
) -> dict[str, tuple[bool, bool]]:
    """``{statement_id: (confirmed, deactivated)}`` from the live (not undone) log rows."""
    wanted = None if statement_ids is None else set(statement_ids)
    rows = env.execute(
        "SELECT action, targets FROM mem_teach_log WHERE undone_by IS NULL AND undo_of IS NULL "
        "AND list_contains(?, action) ORDER BY acted_at, id",
        [list(_ACTIONS)],
    ).fetchall()
    state: dict[str, tuple[bool, bool]] = {}
    for action, targets in rows:
        for node_id in json.loads(str(targets)):
            if node_id.startswith(("PT-", "PF-")) or (wanted is not None and node_id not in wanted):
                continue
            confirmed, deactivated = state.get(node_id, (False, False))
            if action == "confirm":
                confirmed = True
            elif action == "deactivate":
                deactivated = True
            else:
                deactivated = False
            state[node_id] = (confirmed, deactivated)
    return state


def reapply(env: EnvironmentFile, statement_ids: Iterable[str]) -> int:
    """Re-apply a person's confirm/deactivate to ``statement_ids`` after a mine. Changed count."""
    overrides = statement_overrides(env, statement_ids)
    if not overrides:
        return 0
    repo = StatementRepo(env)
    changed = 0
    for statement_id, statement in repo.get_statements(list(overrides)).items():
        confirmed, deactivated = overrides[statement_id]
        if deactivated and statement.status is StatementStatus.ACTIVE:
            repo.set_status(statement_id, DEACTIVATED)
            changed += 1
        elif (
            confirmed
            and statement.status is StatementStatus.ACTIVE
            and statement.trust < CONFIRMED_TRUST
        ):
            repo.set_trust(statement_id, CONFIRMED_TRUST)
            changed += 1
    return changed
