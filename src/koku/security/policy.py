"""The one declared policy: what each label allows, and every other guardrail (ADR-072).

This module is the single source of truth. Every gate decides here, through the functions
below, and records the decision in :data:`TALLY` (codes and counts, never content). The
services reach it through :class:`koku.services.policy.PolicyService`, which adds the on-disk
audit; the read paths (recall, graph, teach) call the same functions directly, because
``memory/`` must not import a service.

Two allowlists stay defined where ADR-066 enforces them, so that check keeps reading the code
that runs: ``mining.cli_provider.MODEL_CLIS`` and ``resolvers.mcp_caller.NOT_CONNECTORS``.
:data:`MODEL_CLIS` below is the declared copy; ``tests/security/test_policy.py`` fails if the two
ever differ.

Sensitivity handling: nothing here reads or keeps user content. A decision is a gate, a label,
an outcome and a fixed code.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from koku.model.enums import Sensitivity


class Gate(StrEnum):
    """Every place koku decides whether something may happen."""

    STORE = "store"  # credential-shaped text is never stored
    RECALL = "recall"  # what recall may deliver to an agent
    DISPLAY = "display"  # what a person's UI and ``ctx_explain`` may show
    TEACH = "teach"  # which teaching actions a label accepts
    REMOTE = "remote"  # whether text may reach a model CLI (ADR-005, ADR-066)
    PRESERVE = "preserve"  # whether a source file may be copied as evidence (ADR-052)
    MODEL_CLI = "model_cli"  # which programs may be run as a model (ADR-066)
    CONNECTOR = "connector"  # which MCP servers may be called as connectors (ADR-066)
    BOUNDARY = "boundary"  # which sessions belong to an environment (ADR-057)
    RETENTION = "retention"  # how long a turn is kept (ADR-059 amendment)


#: A teaching action set that means "every action" (ADR-069).
ALL_ACTIONS: Final = frozenset({"*"})


@dataclass(frozen=True, slots=True)
class LabelRule:
    """What one sensitivity label allows.

    - ``recall``: ``always`` (delivered to the user's own agents) or ``on_request`` (only when
      the call names the sealed scope, as ``ctx_search(sealed="me")`` does for the Me node).
    - ``display``: ``text`` or ``withheld`` (a placeholder with no text in any field).
    - ``teach``: the teaching actions a node with this label accepts.
    - ``remote``: whether text may reach a model CLI, and then only on an explicit ``--remote``.
    - ``preserve``: ``always`` or ``opt_in`` (needs ``evidence.allow_sensitive``).
    """

    recall: str
    display: str
    teach: frozenset[str]
    remote: bool
    preserve: str


_OPEN = LabelRule("always", "text", ALL_ACTIONS, remote=True, preserve="always")
_LOCAL = LabelRule("always", "text", ALL_ACTIONS, remote=False, preserve="opt_in")
#: A sealed node's text is never shown, so a person cannot review an edit to it. ``undo`` replays
#: what the log holds and ``unlink`` only removes; forgetting is ``koku memory forget``
#: (ADR-059), which every label allows and which is not a teaching action.
_SEALED = LabelRule(
    "on_request",
    "withheld",
    frozenset({"undo", "unlink"}),
    remote=False,
    preserve="opt_in",
)

#: The policy by label. Every label is stored (after redaction); the rows differ on the rest.
LABELS: Final[Mapping[Sensitivity, LabelRule]] = {
    Sensitivity.PUBLIC: _OPEN,
    Sensitivity.INTERNAL: _OPEN,
    Sensitivity.CONFIDENTIAL: _LOCAL,
    Sensitivity.PERSONAL: _LOCAL,
    Sensitivity.SEALED: _SEALED,
}

#: Declared copy of ``mining.cli_provider.MODEL_CLIS`` (ADR-073); a test keeps them equal.
MODEL_CLIS: Final = frozenset({"claude", "cursor-agent", "copilot", "gemini"})

#: Turns older than this many days are forgotten through the normal forget cascade. ``0`` turns
#: the limit off. Set per environment with ``memory.retention.max_age_days``.
MAX_AGE_DAYS: Final = 365

#: The redaction pipeline, in order, before anything is stored (ADR-056, ADR-072 D3).
REDACTION: Final = (
    "credentials",  # token formats incl. EXTRA_TOKENS, key = value assignments (patterns.py)
    "personal",  # e-mail, phone, card numbers (Luhn-checked)
    "home_path",  # the account's home folder and name
    "presidio",  # opt-in: names and places through Presidio (memory.redaction.presidio)
)

#: Boundary admission (ADR-057, ADR-072 D4): a session belongs to an environment when its folder
#: is the root or below it, or is exactly one of the extra folders listed for it on this machine.
BOUNDARY: Final = ("inside_root", "extra_folder_exact")


@dataclass(frozen=True, slots=True)
class Decision:
    """One gate decision. ``code`` is a fixed token, never user content."""

    allowed: bool
    code: str


class Tally:
    """Decisions counted by (gate, label, outcome, code). Thread-safe; holds no content."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: Counter[tuple[str, str, str, str]] = Counter()

    def record(self, gate: Gate, label: str, decision: Decision, n: int = 1) -> None:
        """Count ``n`` decisions."""
        if n <= 0:
            return
        key = (gate.value, label, "allow" if decision.allowed else "deny", decision.code)
        with self._lock:
            self._counts[key] += n

    def snapshot(self) -> dict[tuple[str, str, str, str], int]:
        """The counts so far."""
        with self._lock:
            return dict(self._counts)

    def drain(self) -> dict[tuple[str, str, str, str], int]:
        """The counts so far, and start again from zero."""
        with self._lock:
            out = dict(self._counts)
            self._counts.clear()
            return out


#: The process-wide tally every gate records into. ``PolicyService`` drains it to disk.
TALLY: Final = Tally()

ALLOWED: Final = Decision(allowed=True, code="allowed")


def _label(value: Sensitivity | str) -> Sensitivity:
    """The label for ``value``; an unknown label is treated as ``sealed`` (fail closed)."""
    try:
        return Sensitivity(value)
    except ValueError:
        return Sensitivity.SEALED


def strictest(*labels: Sensitivity | str) -> str:
    """The most sensitive of ``labels`` (an unknown one counts as sealed): what derived text gets.

    A turn, episode or pointer is never labelled below what it was drawn from: personal data
    found in a ``sealed`` environment's turn stays ``sealed``.
    """
    if not labels:
        return Sensitivity.SEALED.value
    return max((_label(label) for label in labels), key=lambda s: s.rank).value


def rule(label: Sensitivity | str) -> LabelRule:
    """The rule for ``label``; an unknown label gets the sealed rule."""
    return LABELS[_label(label)]


def remote(label: Sensitivity | str, *, remote_enabled: bool) -> Decision:
    """May text at ``label`` reach a model CLI? Only on ``--remote`` and only if the label may."""
    if not remote_enabled:
        found = Decision(allowed=False, code="remote_disabled")
    elif not rule(label).remote:
        found = Decision(allowed=False, code="label_not_allowed")
    else:
        found = ALLOWED
    TALLY.record(Gate.REMOTE, _label(label).value, found)
    return found


def shows_text(label: Sensitivity | str, *, n: int = 1) -> bool:
    """Whether a person's UI (or ``ctx_explain``) may show the text of a node at ``label``."""
    allowed = rule(label).display == "text"
    found = ALLOWED if allowed else Decision(allowed=False, code="withheld")
    TALLY.record(Gate.DISPLAY, _label(label).value, found, n)
    return allowed


def withheld_labels() -> tuple[str, ...]:
    """The labels whose text no UI may show, for SQL filters."""
    return tuple(label.value for label, r in LABELS.items() if r.display != "text")


def recallable(label: Sensitivity | str, *, scopes: frozenset[str] = frozenset()) -> bool:
    """Whether recall may deliver a node at ``label``; ``on_request`` labels need a named scope."""
    allowed = rule(label).recall == "always" or bool(scopes)
    found = ALLOWED if allowed else Decision(allowed=False, code="scope_not_requested")
    TALLY.record(Gate.RECALL, _label(label).value, found)
    return allowed


def teach(label: Sensitivity | str, action: str) -> Decision:
    """Whether a node at ``label`` accepts the teaching ``action``."""
    actions = rule(label).teach
    allowed = actions == ALL_ACTIONS or action in actions
    found = ALLOWED if allowed else Decision(allowed=False, code="label_refuses_action")
    TALLY.record(Gate.TEACH, _label(label).value, found)
    return found


def preserve(label: Sensitivity | str, *, allow_sensitive: bool) -> bool:
    """Whether a file at ``label`` may be preserved; ``opt_in`` labels need the setting."""
    allowed = rule(label).preserve == "always" or allow_sensitive
    found = ALLOWED if allowed else Decision(allowed=False, code="needs_allow_sensitive")
    TALLY.record(Gate.PRESERVE, _label(label).value, found)
    return allowed


def count(gate: Gate, decision: Decision, n: int = 1, *, label: str = "-") -> None:
    """Record ``n`` decisions of a gate that does not depend on a label (store, boundary...)."""
    TALLY.record(gate, label, decision, n)


def plugin_locality(
    label: Sensitivity | str,
    locality: str,
    *,
    kind: str = "connector",
    remote_approved: bool = False,
    allow_sealed_local_index: bool = False,
) -> Decision:
    """Fail-closed ``Locality x Sensitivity`` gate for plugins (M2 §4.2, ADR-072).

    - ``sealed``: denied for all synthesis & connector plugins regardless of locality; allowed
      only for ``local_in_process`` embedding/rerank when ``allow_sealed_local_index=True``.
    - ``confidential`` / ``personal``: allowed for local localities; hard-denied
      (``CTX-SEC-061``) for ``remote_network``.
    - ``public`` / ``internal``: allowed locally, and remotely only with ``remote_approved=True``.
    """
    resolved = _label(label)
    is_remote = locality == "remote_network"
    is_local = locality in ("local_in_process", "local_subprocess", "local_loopback")
    gate = Gate.REMOTE if is_remote else Gate.CONNECTOR

    if resolved == Sensitivity.SEALED:
        if (
            locality == "local_in_process"
            and kind in ("embedding", "rerank")
            and allow_sealed_local_index
        ):
            decision = ALLOWED
        else:
            decision = Decision(allowed=False, code="CTX-SEC-061")
    elif not rule(resolved).remote:
        decision = ALLOWED if is_local else Decision(allowed=False, code="CTX-SEC-061")
    elif is_local or (is_remote and remote_approved):
        decision = ALLOWED
    else:
        decision = Decision(allowed=False, code="remote_disabled")

    TALLY.record(gate, resolved.value, decision)
    return decision


def describe() -> dict[str, object]:
    """The whole policy as plain data, for ``koku policy show`` and the docs."""
    return {
        "labels": {
            label.value: {
                "store": True,
                "recall": r.recall,
                "display": r.display,
                "teach": "all" if r.teach == ALL_ACTIONS else sorted(r.teach),
                "remote": "with --remote" if r.remote else "never",
                "preserve": r.preserve,
            }
            for label, r in LABELS.items()
        },
        "store": "credential-shaped text is never stored; everything else is redacted first",
        "model_clis": sorted(MODEL_CLIS),
        "connectors": "any stdio MCP server except a model or an agent (NOT_CONNECTORS)",
        "redaction": list(REDACTION),
        "boundary": list(BOUNDARY),
        "retention": {
            "max_age_days": MAX_AGE_DAYS,
            "then": "forget cascade, tombstoned; what newer sessions back is kept or rebuilt",
            "committed_config": "may only lengthen it",
            "this_machine": "koku policy retention: 0 (off) or at least 30 days",
        },
    }
