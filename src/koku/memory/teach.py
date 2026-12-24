"""A person's actions on memory pointers and v1 statements: preview, apply, undo (ADR-069).

Every action is planned the same way: the rows it touches as they are (``before``) and as they
will be (``after``). ``preview`` returns the plan and a ``base`` fingerprint and writes nothing;
``apply`` re-plans, refuses when ``base`` no longer matches (``CTX-TCH-093``), writes the
``after`` rows and one ``mem_teach_log`` row. ``undo`` plans the stored ``before`` rows back,
and refuses when a node changed since (``CTX-TCH-094``).

Rules (ADR-069 §4): text and why at most 280 characters, refused when credential-shaped or when
the redactor finds anything; ``correct``/``add`` cite turns or are ``human_asserted``; a human
pointer has ``tier = "human"`` and trust at least :data:`HUMAN_TRUST`; ``relabel`` only
raises; ``forget`` is not an action here (CLI ``admin.forget``, ADR-059), it is only logged.

Sensitivity handling: rows hold pointer text (user content). They are written to the encrypted
file and returned to the caller, never logged. Events carry ids only.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import Any

from koku.engine.errors import EngineError
from koku.memory import ids as memory_ids
from koku.memory.overrides import CONFIRMED_TRUST, DEACTIVATED, statement_overrides
from koku.memory.store import MemoryStore, Pointer, aware, db_time, now_utc
from koku.memory.text import clip
from koku.model.enums import Sensitivity, StatementStatus
from koku.pointers.generator import HUMAN_TIER, HUMAN_TRUST, MERGED
from koku.pointers.rules import object_of, subject_of
from koku.redact.redactor import Redactor
from koku.security import policy
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import StatementRepo
from koku.vector.embed import Embedder, quantize
from koku.vector.index import text_hash

#: ADR-008 ``user_confirmed`` floors trust at 0.9; a person's own pointer sits just above the
#: best a rule can reach (T0 0.9), so it wins a tie in recall. Defined with the run that keeps it.
MAX_TEXT = 280
MAX_DETAIL = 2000
LEARN_TRUST = 0.95
PROMPT_VERSION = "teach-v1"
#: A node acted on (or skipped) is not asked about again for this long.
COOLDOWN = timedelta(days=14)
ACTORS = ("cli", "mcp", "ui")
POINTER_ACTIONS = (
    "correct",
    "confirm",
    "add",
    "deactivate",
    "reactivate",
    "relabel",
    "merge",
    "annotate",
    "keep_both",
    "skip",
)
STATEMENT_ACTIONS = ("confirm", "deactivate", "reactivate", "annotate", "skip")
#: A person's own links between any two nodes (ADR-069 D5, ADR-071): ``mem_links`` rows of type
#: :data:`HUMAN_LINK`. Only these can be unlinked; derived links are rebuilt from files and order.
LINK_ACTIONS = ("link", "unlink")
ACTIONS = (*POINTER_ACTIONS, *LINK_ACTIONS, "undo")
HUMAN_LINK = "human"
#: Node ids a person may link: memory nodes, v1 statements, concepts, assets and touched files.
LINKABLE = ("SE-", "EP-", "TU-", "PT-", "PF-", "S-", "C-", "A-", "path:")
POINTER_KINDS = (
    "decision",
    "preference",
    "correction",
    "open_thread",
    "who_decided",
    "domain_fact",
)
#: Labels a person may raise a pointer to; ``sealed`` is the Me node's alone.
RELABEL_TO = ("internal", "confidential", "personal")

#: Events per action (ids only; contracts.EVENT_TYPES lists them).
EVENT_OF = {
    "correct": "node.corrected",
    "confirm": "node.confirmed",
    "add": "node.added",
    "deactivate": "node.deactivated",
    "reactivate": "node.reactivated",
    "relabel": "node.relabeled",
    "merge": "nodes.merged",
    "annotate": "node.annotated",
    "keep_both": "contradiction.kept",
    "link": "nodes.linked",
    "unlink": "nodes.unlinked",
    "undo": "teach.undone",
}

Row = dict[str, Any]

__all__ = [
    "HUMAN_TIER",
    "HUMAN_TRUST",
    "MERGED",
    "Draft",
    "Guard",
    "Plan",
    "apply",
    "explain",
    "preview",
]


@dataclass(frozen=True, slots=True)
class Draft:
    """One proposed action. ``node_id`` is the target (a ``TX-`` id for ``undo``)."""

    action: str
    node_id: str = ""
    other_id: str = ""
    text: str = ""
    why: str = ""
    kind: str = ""
    evidence: tuple[str, ...] = ()
    human_asserted: bool = False
    sensitivity: str = ""
    base: str = ""

    @classmethod
    def of(cls, body: Mapping[str, object]) -> Draft:
        """A draft from wire params; unknown keys are ignored, wrong types are ``CTX-QRY-002``."""
        values: dict[str, object] = {}
        for item in fields(cls):
            if item.name not in body:
                continue
            value = body[item.name]
            if item.name == "evidence":
                if not isinstance(value, list | tuple) or not all(
                    isinstance(v, str) for v in value
                ):
                    raise EngineError("CTX-QRY-002")
                values[item.name] = tuple(str(v) for v in value)
            elif item.name == "human_asserted":
                if not isinstance(value, bool):
                    raise EngineError("CTX-QRY-002")
                values[item.name] = value
            elif not isinstance(value, str):
                raise EngineError("CTX-QRY-002")
            else:
                values[item.name] = value
        if not isinstance(values.get("action", ""), str) or not values.get("action"):
            raise EngineError("CTX-QRY-002")
        return cls(**values)  # type: ignore[arg-type]


@dataclass(slots=True)
class Plan:
    """What an action changes: rows before and after, keyed by node id (``None``: absent)."""

    action: str
    targets: list[str]
    before: dict[str, Row | None] = field(default_factory=dict)
    after: dict[str, Row | None] = field(default_factory=dict)
    result_id: str | None = None
    why: str = ""
    undo_of: str | None = None

    @property
    def base(self) -> str:
        """Fingerprint of the touched nodes as they are now (optimistic concurrency)."""
        return _digest(sorted((k, fingerprint(v)) for k, v in self.before.items() if v is not None))

    def accepts(self, base: str, node_id: str) -> bool:
        """Whether ``base`` still holds.

        Either the whole plan's, or the target node's alone (the form a candidate carries, which
        is the same for a one-node action).
        """
        if base == self.base:
            return True
        # A node's own base is enough only when the plan touches that node alone: a merge or
        # keep_both also depends on the other node (audit 2026-11-17).
        touched = [k for k, v in self.before.items() if v is not None]
        target = self.before.get(node_id)
        return touched == [node_id] and target is not None and base == node_base(node_id, target)


@dataclass(frozen=True, slots=True)
class Guard:
    """The text checks every action runs (``PolicyService.may_store`` and the redactor)."""

    may_store: Callable[[str], bool]
    redactor: Redactor


# -- rows and fingerprints ---------------------------------------------------------------------


def _iso(value: object) -> object:
    return value.isoformat() if isinstance(value, datetime) else value


def pointer_row(p: Pointer) -> Row:
    """A pointer as a JSON-able row (``node = "pointer"``)."""
    row: Row = {"node": "pointer"}
    for item in fields(Pointer):
        value = getattr(p, item.name)
        row[item.name] = [dict(e) for e in value] if item.name == "evidence" else _iso(value)
    return row


def pointer_of(row: Mapping[str, Any]) -> Pointer:
    """The pointer a row describes."""
    values: dict[str, Any] = {}
    for item in fields(Pointer):
        value = row.get(item.name)
        if item.name in {"valid_from", "valid_to", "reinforced_at", "created_at"}:
            value = aware(datetime.fromisoformat(value)) if isinstance(value, str) else None
        elif item.name == "evidence":
            value = [dict(e) for e in value or []]
        values[item.name] = value
    return Pointer(**values)


def statement_row(env: EnvironmentFile, statement_id: str) -> Row | None:
    """A statement's teachable fields: id, status, trust, and text for display."""
    statement = StatementRepo(env).get_statement(statement_id)
    if statement is None:
        return None
    return {
        "node": "statement",
        "id": statement.id,
        "type": statement.type.value,
        "text": statement.text,
        "status": statement.status.value,
        "trust": round(statement.trust, 4),
    }


def link_id(a: str, b: str) -> str:
    """The id of a person's link between ``a`` and ``b`` (undirected: the pair is sorted)."""
    src, dst = sorted((a, b))
    return f"LINK:{src}|{dst}"


def link_row(env: EnvironmentFile, node_id: str) -> Row | None:
    """A person's link as a row (``node = "link"``), or ``None``."""
    src, _, dst = node_id.removeprefix("LINK:").partition("|")
    found = env.execute(
        "SELECT weight, basis FROM mem_links WHERE src_id = ? AND dst_id = ? AND link_type = ?",
        [src, dst, HUMAN_LINK],
    ).fetchone()
    if found is None:
        return None
    return {"node": "link", "id": node_id, "src": src, "dst": dst, "basis": str(found[1])}


def current_row(env: EnvironmentFile, node_id: str) -> Row | None:
    """The row of a pointer, statement or link as it is now, or ``None``."""
    if node_id.startswith("LINK:"):
        return link_row(env, node_id)
    if node_id.startswith(("PT-", "PF-")):
        found = MemoryStore(env).pointers(ids=[node_id])
        return pointer_row(found[0]) if found else None
    return statement_row(env, node_id)


def fingerprint(row: Mapping[str, Any] | None) -> str:
    """What a person's approval depends on.

    Evidence, strength and ``reinforced_at`` are left out: the background run reinforcing a
    pointer does not change what the person approved.
    """
    if row is None:
        return "absent"
    if row.get("node") == "link":
        # The tx that wrote the link is part of it: undoing an old link must not remove a newer
        # one between the same nodes (review finding A4).
        return _digest(["link", row.get("src"), row.get("dst"), row.get("basis")])
    if row.get("node") == "statement":
        confirmed = float(row.get("trust", 0.0)) >= CONFIRMED_TRUST
        return _digest(["statement", row.get("status"), confirmed])
    keys = ("status", "text", "tier", "kind", "sensitivity", "superseded_by")
    return _digest(["pointer", *(row.get(k) for k in keys)])


def node_base(node_id: str, row: Mapping[str, Any] | None) -> str:
    """The ``base`` of one node, as a candidate hands it out."""
    return _digest(sorted([(node_id, fingerprint(row))]))


def _digest(parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, default=str).encode("utf-8")).hexdigest()[:16]


# -- validation --------------------------------------------------------------------------------


def checked_text(value: str, guard: Guard, *, required: bool) -> str:
    """Trimmed text, or ``CTX-TCH-091``: empty when required, too long, credential, redactable."""
    text = " ".join(value.split())
    if not text:
        if required:
            raise EngineError("CTX-TCH-091")
        return ""
    if len(text) > MAX_TEXT or not guard.may_store(text) or guard.redactor.redact(text).total:
        raise EngineError("CTX-TCH-091")
    return text


def _evidence(store: MemoryStore, draft: Draft, tx_id: str) -> list[dict[str, str]]:
    if draft.human_asserted and not draft.evidence:
        return [{"node_id": tx_id, "raw_hash": "", "session": "", "role": "human"}]
    if not draft.evidence:
        raise EngineError("CTX-TCH-092")
    turns = store.turns(draft.evidence)
    if set(turns) != set(draft.evidence) or any(not t.text for t in turns.values()):
        raise EngineError("CTX-TCH-092")
    return [
        {"node_id": t.id, "raw_hash": t.raw_hash, "session": t.session_id, "role": t.role}
        for t in (turns[e] for e in dict.fromkeys(draft.evidence))
    ]


def _pointer(store: MemoryStore, node_id: str) -> Pointer:
    found = store.pointers(ids=[node_id]) if node_id.startswith(("PT-", "PF-")) else []
    if not found or found[0].status in {"forgotten", "closure"}:
        raise EngineError("CTX-QRY-001")
    return found[0]


def _sensitivity(*labels: str) -> str:
    known = [Sensitivity(label) for label in labels if label in Sensitivity._value2member_map_]
    return max(known, key=lambda s: s.rank).value if known else "confidential"


# -- planning ----------------------------------------------------------------------------------


def plan(  # noqa: PLR0911, PLR0912
    env: EnvironmentFile, draft: Draft, guard: Guard, *, when: datetime, tx_id: str
) -> Plan:
    """Plan ``draft`` against the file as it is now. Writes nothing."""
    if draft.action == "undo":
        return _plan_undo(env, draft, guard)
    if draft.action in LINK_ACTIONS:
        return _plan_link(env, draft, checked_text(draft.why, guard, required=False), tx_id)
    if draft.action not in POINTER_ACTIONS:
        raise EngineError("CTX-TCH-090")
    why = checked_text(draft.why, guard, required=draft.action == "annotate")
    if draft.action == "add":
        return _plan_add(env, draft, guard, why, when, tx_id)
    if not draft.node_id.startswith(("PT-", "PF-")):
        return _plan_statement(env, draft, why)
    store = MemoryStore(env)
    old = _pointer(store, draft.node_id)
    _teachable(old.sensitivity, draft.action)
    old_row = pointer_row(old)
    before: dict[str, Row | None] = {old.id: old_row}
    out = Plan(draft.action, [old.id], before=before, why=why)
    if draft.action in {"annotate", "skip"}:
        return out
    if draft.action == "correct":
        return _plan_correct(store, old, draft, guard, out, when, tx_id)
    if draft.action == "merge":
        return _plan_merge(store, old, draft, out, when)
    if draft.action == "keep_both":
        other = _pointer(store, draft.other_id)
        _teachable(other.sensitivity, draft.action)
        if old.status != "active" or other.status != "active" or other.id == old.id:
            raise EngineError("CTX-TCH-090")
        out.targets.append(other.id)
        out.before[other.id] = pointer_row(other)
        return out
    new = pointer_of(old_row)
    if draft.action == "confirm":
        if old.status != "active":
            raise EngineError("CTX-TCH-090")
        new.tier, new.trust = HUMAN_TIER, max(old.trust, HUMAN_TRUST)
    elif draft.action == "deactivate":
        if old.status != "active":
            raise EngineError("CTX-TCH-090")
        new.status, new.valid_to = "deactivated", when
    elif draft.action == "reactivate":
        if old.status != "deactivated":
            raise EngineError("CTX-TCH-090")
        new.status, new.valid_to = "active", None
    elif draft.action == "relabel":
        target = draft.sensitivity
        if target not in RELABEL_TO:
            raise EngineError("CTX-TCH-096")
        if Sensitivity(target).rank <= Sensitivity(old.sensitivity).rank:
            raise EngineError("CTX-TCH-096")
        new.sensitivity = target
    out.after[old.id] = pointer_row(new)
    return out


def _plan_correct(  # noqa: PLR0917
    store: MemoryStore,
    old: Pointer,
    draft: Draft,
    guard: Guard,
    out: Plan,
    when: datetime,
    tx_id: str,
) -> Plan:
    if old.status != "active":
        raise EngineError("CTX-TCH-090")
    text = checked_text(draft.text, guard, required=True)
    if text == old.text:
        raise EngineError("CTX-TCH-091")
    evidence = _evidence(store, draft, tx_id)
    turn_labels = [t.sensitivity for t in store.turns(e["node_id"] for e in evidence).values()]
    new = Pointer(
        id=memory_ids.pointer_id(old.kind, old.key_hash, tx_id),
        kind=old.kind,
        subject=old.subject,
        text=text,
        polarity=old.polarity,
        strength=1.0,
        trust=HUMAN_TRUST,
        tier=HUMAN_TIER,
        model=HUMAN_TIER,
        prompt_version=PROMPT_VERSION,
        evidence=evidence,
        key_hash=old.key_hash,
        valid_from=when,
        reinforced_at=when,
        sensitivity=_sensitivity(old.sensitivity, *turn_labels),
        created_at=when,
        object=object_of(text) or old.object,
    )
    replaced = pointer_of(out.before[old.id] or {})
    replaced.status, replaced.valid_to, replaced.superseded_by = "superseded", when, new.id
    out.after[old.id] = pointer_row(replaced)
    out.before[new.id] = None
    out.after[new.id] = pointer_row(new)
    out.result_id = new.id
    return out


def _plan_merge(store: MemoryStore, dup: Pointer, draft: Draft, out: Plan, when: datetime) -> Plan:
    keep = _pointer(store, draft.other_id)
    _teachable(keep.sensitivity, draft.action)  # the kept pointer changes too
    if keep.id == dup.id or keep.kind != dup.kind or {dup.status, keep.status} != {"active"}:
        raise EngineError("CTX-TCH-090")
    out.targets.append(keep.id)
    out.before[keep.id] = pointer_row(keep)
    gone = pointer_of(out.before[dup.id] or {})
    gone.status, gone.valid_to, gone.superseded_by = MERGED, when, keep.id
    kept = pointer_of(out.before[keep.id] or {})
    known = {e["node_id"] for e in kept.evidence}
    kept.evidence.extend(e for e in dup.evidence if e["node_id"] not in known)
    kept.trust = max(kept.trust, dup.trust)
    if HUMAN_TIER in {dup.tier, keep.tier}:
        # A person's assertion stays a person's: the run must not supersede what it merged into.
        kept.tier, kept.trust = HUMAN_TIER, max(kept.trust, HUMAN_TRUST)
    out.after[dup.id] = pointer_row(gone)
    out.after[keep.id] = pointer_row(kept)
    out.result_id = keep.id
    return out


def _plan_add(  # noqa: PLR0917
    env: EnvironmentFile, draft: Draft, guard: Guard, why: str, when: datetime, tx_id: str
) -> Plan:
    if draft.kind not in POINTER_KINDS:
        raise EngineError("CTX-TCH-090")
    store = MemoryStore(env)
    text = checked_text(draft.text, guard, required=True)
    evidence = _evidence(store, draft, tx_id)
    subject = subject_of(text)
    if not subject:
        raise EngineError("CTX-TCH-091")
    obj = object_of(text)
    basis = f"{draft.kind}|{subject}|{obj}|do"
    key_hash = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    existing = store.pointers_by_key([key_hash]).get(key_hash, [])
    if any(p.status in {"forgotten", "deactivated", "active"} for p in existing):
        raise EngineError("CTX-TCH-090")  # already known, deactivated or forgotten: act on it
    turn_labels = [t.sensitivity for t in store.turns(e["node_id"] for e in evidence).values()]
    labels = ["personal", *turn_labels] if draft.kind == "preference" else turn_labels
    new = Pointer(
        id=memory_ids.pointer_id(draft.kind, key_hash, tx_id),
        kind=draft.kind,
        subject=subject,
        text=text,
        polarity="do",
        strength=1.0,
        trust=HUMAN_TRUST,
        tier=HUMAN_TIER,
        model=HUMAN_TIER,
        prompt_version=PROMPT_VERSION,
        evidence=evidence,
        key_hash=key_hash,
        valid_from=when,
        reinforced_at=when,
        sensitivity=_sensitivity(*labels),
        created_at=when,
        object=obj,
    )
    return Plan(
        "add",
        [new.id],
        before={new.id: None},
        after={new.id: pointer_row(new)},
        result_id=new.id,
        why=why,
    )


def _plan_statement(env: EnvironmentFile, draft: Draft, why: str) -> Plan:
    if draft.action not in STATEMENT_ACTIONS:
        raise EngineError("CTX-TCH-090")
    row = statement_row(env, draft.node_id)
    if row is None:
        raise EngineError("CTX-QRY-001")
    _teachable(_statement_label(env, draft.node_id), draft.action)
    out = Plan(draft.action, [draft.node_id], before={draft.node_id: row}, why=why)
    if draft.action in {"annotate", "skip"}:
        return out
    new = dict(row)
    status = row["status"]
    if draft.action == "confirm":
        if status != StatementStatus.ACTIVE.value:
            raise EngineError("CTX-TCH-090")
        new["trust"] = max(float(row["trust"]), CONFIRMED_TRUST)
    elif draft.action == "deactivate":
        if status != StatementStatus.ACTIVE.value:
            raise EngineError("CTX-TCH-090")
        new["status"] = DEACTIVATED.value
    else:  # reactivate: only what a person deactivated, never a security quarantine
        _confirmed, deactivated = statement_overrides(env, [draft.node_id]).get(
            draft.node_id, (False, False)
        )
        if status != DEACTIVATED.value or not deactivated:
            raise EngineError("CTX-TCH-090")
        new["status"] = StatementStatus.ACTIVE.value
        new["trust"] = _trust_before_deactivate(env, draft.node_id, float(row["trust"]))
    out.after[draft.node_id] = new
    return out


def node_exists(env: EnvironmentFile, node_id: str) -> bool:
    """Whether a linkable node exists and was not forgotten."""
    if not node_id.startswith(LINKABLE):
        return False
    if node_id.startswith(("PT-", "PF-")):
        found = MemoryStore(env).pointers(ids=[node_id])
        return bool(found) and found[0].status not in {"forgotten", "closure"}
    if node_id.startswith("path:"):
        sql = "SELECT 1 FROM mem_links WHERE link_type = 'touched' AND dst_id = ? LIMIT 1"
    else:
        sql = {
            # a forgotten session or episode keeps its row but not its words (ADR-059)
            "SE-": "SELECT 1 FROM mem_sessions s WHERE id = ? AND (title <> '' OR EXISTS "
            "(SELECT 1 FROM mem_turns t WHERE t.session_id = s.id AND t.text <> ''))",
            "EP-": "SELECT 1 FROM mem_episodes WHERE id = ? AND (title <> '' OR summary <> '')",
            "TU-": "SELECT 1 FROM mem_turns WHERE id = ? AND text <> ''",
            "S-": "SELECT 1 FROM statements WHERE id = ?",
            "C-": "SELECT 1 FROM concepts WHERE id = ?",
            "A-": "SELECT 1 FROM assets WHERE id = ?",
        }[next(p for p in ("SE-", "EP-", "TU-", "S-", "C-", "A-") if node_id.startswith(p))]
    try:
        return env.execute(sql, [node_id]).fetchone() is not None
    except Exception:  # a v1 table this file does not have: nothing to link
        return False


def _plan_link(env: EnvironmentFile, draft: Draft, why: str, tx_id: str) -> Plan:
    """``link`` adds a person's link between two nodes; ``unlink`` removes one a person made."""
    a, b = draft.node_id, draft.other_id
    if not a or not b or a == b or "|" in a or "|" in b:
        raise EngineError("CTX-TCH-090")  # "|" separates the pair in the link id
    for end in (a, b):  # both ends: a link changes what each node shows (ADR-072 D1)
        _teachable(_node_label(env, end), draft.action)
    key = link_id(a, b)
    now = link_row(env, key)
    out = Plan(draft.action, [a, b], before={key: now}, why=why, result_id=key)
    if draft.action == "link":
        if now is not None:
            raise EngineError("CTX-TCH-090")  # already linked
        if not node_exists(env, a) or not node_exists(env, b):
            raise EngineError("CTX-QRY-001")
        src, _, dst = key.removeprefix("LINK:").partition("|")
        out.after[key] = {
            "node": "link",
            "id": key,
            "src": src,
            "dst": dst,
            "basis": json.dumps({"tx": tx_id}, sort_keys=True),
        }
        return out
    if now is None:
        raise EngineError("CTX-TCH-090")  # nothing a person linked; derived links are rebuilt
    out.after[key] = None
    return out


def _trust_before_deactivate(env: EnvironmentFile, node_id: str, default: float) -> float:
    for before_text, targets in env.execute(
        "SELECT before, targets FROM mem_teach_log WHERE action = 'deactivate' "
        "AND undone_by IS NULL ORDER BY acted_at DESC, id DESC"
    ).fetchall():
        if node_id in json.loads(str(targets)):
            row = json.loads(str(before_text)).get(node_id) or {}
            return float(row.get("trust", default))
    return default


#: What undo puts back. Evidence, strength and ``reinforced_at`` stay as they are now, so an
#: undo does not erase what the background run learned since (review finding 5).
_RESTORED = (
    "status",
    "text",
    "tier",
    "kind",
    "sensitivity",
    "superseded_by",
    "valid_from",
    "valid_to",
    "trust",
    "subject",
    "object",
    "polarity",
    "model",
    "prompt_version",
)


def _ids(row: Mapping[str, Any] | None) -> set[str]:
    return {str(e["node_id"]) for e in (row or {}).get("evidence", []) or []}


def _undo_row(now: Row | None, was: Row | None, did: Row | None) -> Row | None:
    """The row an undo writes: ``was`` for the fields the action changed, ``now`` for the rest."""
    if was is None or now is None:
        return was  # created by the action: remove it; removed by it: bring it back (checked)
    if now.get("node") == "link":
        return was
    if now.get("node") == "statement":
        return {**now, "status": was["status"], "trust": was["trust"]}
    row = dict(now)
    for key in _RESTORED:
        row[key] = was.get(key)
    added = _ids(did) - _ids(was)
    kept = [e for e in now.get("evidence", []) if str(e["node_id"]) not in added]
    row["evidence"] = kept or list(was.get("evidence", []))
    return row


def _plan_undo(env: EnvironmentFile, draft: Draft, guard: Guard) -> Plan:
    entry = log_entry(env, draft.node_id)
    if entry is None:
        raise EngineError("CTX-QRY-001")
    if entry["undone_by"] or entry["scrubbed"] or entry["action"] in {"forget", "skip"}:
        raise EngineError("CTX-TCH-094")
    stored_before: dict[str, Row | None] = entry["before"]
    stored_after: dict[str, Row | None] = entry["after"]
    before: dict[str, Row | None] = {}
    for node_id, row in stored_after.items():
        now = current_row(env, node_id)
        if fingerprint(now) != fingerprint(row):
            raise EngineError("CTX-TCH-094")
        before[node_id] = now
    after = {
        node_id: _undo_row(before[node_id], stored_before.get(node_id), stored_after[node_id])
        for node_id in stored_after
    }
    store = MemoryStore(env)
    for node_id, row in after.items():
        now = before[node_id]
        if row is None and now is not None and now.get("node") == "pointer":
            # A pointer the action created goes; what the run added to it moves to the pointer
            # it replaced (same key), so no evidence is lost.
            extra = [
                e
                for e in now.get("evidence", [])
                if str(e["node_id"]) not in _ids(stored_after[node_id])
            ]
            for other in after.values():
                if other is not None and other.get("key_hash") == now.get("key_hash"):
                    known = _ids(other)
                    other["evidence"] = [
                        *other["evidence"],
                        *(e for e in extra if e["node_id"] not in known),
                    ]
        elif now is None and row is not None and row.get("node") == "pointer":
            _check_revival(store, row, after)  # review finding 7: never bring back forgotten words
        elif (
            now is None
            and row is not None
            and row.get("node") == "link"
            and not (node_exists(env, str(row["src"])) and node_exists(env, str(row["dst"])))
        ):
            raise EngineError("CTX-TCH-094")  # an end was forgotten since
    why = checked_text(draft.why, guard, required=False)
    return Plan(
        "undo", list(entry["targets"]), before=before, after=after, why=why, undo_of=entry["id"]
    )


def _check_revival(
    store: MemoryStore, row: Mapping[str, Any], planned: Mapping[str, Row | None]
) -> None:
    """Refuse to re-create a pointer that should not come back.

    Refused when its key was forgotten, when an evidence turn was, or when the key would have
    another live pointer (the run may have made one since the undo). Other rows on the key are
    judged as ``planned`` leaves them: a redo of ``correct`` brings the new pointer back while it
    supersedes the old one in the same plan.
    """
    key = str(row.get("key_hash", ""))
    for p in store.pointers_by_key([key]).get(key, []):
        if p.id == row.get("id"):
            continue
        if p.status == "forgotten":
            raise EngineError("CTX-TCH-094")
        if p.id in planned:
            then = planned[p.id]
            status = str(then.get("status", "")) if then is not None else ""
        else:
            status = p.status
        if status in {"active", "deactivated"}:
            raise EngineError("CTX-TCH-094")
    cited = [str(e["node_id"]) for e in row.get("evidence", []) if e.get("role") != "human"]
    turns = store.turns(cited)
    if set(turns) != set(cited) or any(not t.text for t in turns.values()):
        raise EngineError("CTX-TCH-094")


# -- applying ----------------------------------------------------------------------------------


def _teachable(label: str, action: str) -> None:
    """Refuse (``CTX-TCH-097``) an action the node's label does not accept (ADR-072 D1)."""
    if not policy.teach(label, action).allowed:
        raise EngineError("CTX-TCH-097")


def preview(env: EnvironmentFile, draft: Draft, guard: Guard, *, when: datetime) -> dict[str, Any]:
    """The plan for ``draft`` with its ``base``; nothing is written."""
    found = plan(env, draft, guard, when=when, tx_id="TX-preview")
    shown = changes(found)
    created = found.result_id is not None and found.before.get(found.result_id, "kept") is None
    if created and not str(found.result_id).startswith("LINK:"):
        # A new node's id depends on the audit row the apply will write; do not show a fake one.
        for change in shown:
            change["node"] = "(new)" if change["node"] == found.result_id else change["node"]
            if change["field"] == "superseded_by" and change["after"] == found.result_id:
                change["after"] = "(new)"
    return {
        "action": found.action,
        "targets": found.targets,
        "why": found.why,
        "changes": shown,
        "bases": {k: node_base(k, v) for k, v in found.before.items() if v is not None},
        "before": found.before,
        "after": found.after,
        "base": found.base,
    }


def changes(found: Plan) -> list[dict[str, Any]]:
    """Field-by-field differences, the form a person approves (elicitation, UI, CLI)."""
    shown = ("text", "status", "trust", "tier", "sensitivity", "superseded_by", "kind")
    out: list[dict[str, Any]] = []
    for node_id in found.after.keys() | found.before.keys():
        old, new = found.before.get(node_id), found.after.get(node_id)
        link = (new or old or {}).get("node") == "link"
        if link:
            pair = f"{(new or old or {}).get('src')} ↔ {(new or old or {}).get('dst')}"
            if old != new:
                out.append(
                    {
                        "node": node_id,
                        "field": "link",
                        "before": pair if old else None,
                        "after": pair if new else None,
                    }
                )
            continue
        if old is None and new is not None:
            out.append({"node": node_id, "field": "*", "before": None, "after": "created"})
            for key in ("text", "kind", "sensitivity", "trust"):
                if key in new:
                    out.append({"node": node_id, "field": key, "before": None, "after": new[key]})
            continue
        if new is None:
            if old is not None and node_id in found.after:
                out.append({"node": node_id, "field": "*", "before": "present", "after": None})
            continue
        for key in shown:
            if old is not None and old.get(key) != new.get(key):
                out.append(
                    {"node": node_id, "field": key, "before": old.get(key), "after": new.get(key)}
                )
    out.sort(key=lambda c: (c["node"], c["field"]))
    return out


def apply(
    env: EnvironmentFile,
    draft: Draft,
    guard: Guard,
    *,
    actor: str,
    when: datetime | None = None,
    embedder: Embedder | None = None,
) -> dict[str, Any]:
    """Apply ``draft``: re-plan, check ``base``, write the rows and the audit row, one commit."""
    if actor not in ACTORS:
        raise EngineError("CTX-TCH-090")
    when = when or now_utc()
    tx_id = "TX-" + uuid.uuid4().hex[:16]
    found = plan(env, draft, guard, when=when, tx_id=tx_id)
    if actor != "cli" and not draft.base:
        raise EngineError("CTX-TCH-093")  # MCP and the UI apply only what a person previewed
    if draft.base and not found.accepts(draft.base, draft.node_id):
        raise EngineError("CTX-TCH-093")
    store = MemoryStore(env)
    with env.transaction():
        for node_id, row in found.after.items():
            _write(env, store, node_id, row, when)
        if found.undo_of is not None:
            _mark_undone(env, found.undo_of, tx_id)
        env.execute(
            "INSERT INTO mem_teach_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, false)",
            [
                tx_id,
                db_time(when),
                actor,
                found.action,
                json.dumps(found.targets),
                found.result_id,
                found.why,
                json.dumps(found.before, sort_keys=True),
                json.dumps(found.after, sort_keys=True),
                found.undo_of,
            ],
        )
    if embedder is not None:
        _embed(store, embedder, found, when)
    touched = sorted(found.after.keys() | set(found.targets))
    return {
        "result_type": "applied",
        "tx": tx_id,
        "action": found.action,
        "result_id": found.result_id,
        "targets": found.targets,
        "event": EVENT_OF.get(found.action, ""),
        "ids": touched,
    }


def _write(
    env: EnvironmentFile, store: MemoryStore, node_id: str, row: Row | None, when: datetime
) -> None:
    if node_id.startswith("LINK:"):
        src, _, dst = node_id.removeprefix("LINK:").partition("|")
        env.execute(
            "DELETE FROM mem_links WHERE src_id = ? AND dst_id = ? AND link_type = ?",
            [src, dst, HUMAN_LINK],
        )
        if row is not None:
            env.execute(
                "INSERT INTO mem_links VALUES (?, ?, ?, 1.0, ?, ?)",
                [src, dst, HUMAN_LINK, str(row.get("basis") or "{}"), db_time(when)],
            )
        return
    if row is None:
        if node_id.startswith(("PT-", "PF-")):
            env.execute("DELETE FROM mem_pointers WHERE id = ?", [node_id])
            env.execute("DELETE FROM mem_vectors WHERE node_id = ?", [node_id])
        return
    if row.get("node") == "statement":
        repo = StatementRepo(env)
        repo.set_status(node_id, StatementStatus(str(row["status"])))
        repo.set_trust(node_id, float(row["trust"]))
        return
    store.put_pointer(pointer_of(row), when)


def _mark_undone(env: EnvironmentFile, undone: str, by: str) -> None:
    """Record that ``by`` undid ``undone``, and keep the chain consistent.

    When ``undone`` was itself an undo of Y, Y's effect is back: Y is live again, and if Y was an
    undo of Z, Z is undone again (by Y). The log then always says which actions are in effect,
    which is what :mod:`koku.memory.overrides` reads.
    """
    env.execute("UPDATE mem_teach_log SET undone_by = ? WHERE id = ?", [by, undone])
    # Down the whole chain, each entry flips: live, undone (by the one above), live, ...
    # (audit 2026-11-17: stopping after two levels left deeper chains wrong).
    entry = log_entry(env, undone)
    above, below, live = undone, (entry["undo_of"] if entry else None), True
    while below:
        env.execute(
            "UPDATE mem_teach_log SET undone_by = ? WHERE id = ?", [None if live else above, below]
        )
        inner = log_entry(env, str(below))
        above, below, live = str(below), (inner["undo_of"] if inner else None), not live


def _embed(store: MemoryStore, embedder: Embedder, found: Plan, when: datetime) -> None:
    """Embed new or rewritten pointers now, so vector recall sees a correction at once."""
    todo = [
        (node_id, str(row["text"]))
        for node_id, row in found.after.items()
        if row is not None
        and row.get("node") == "pointer"
        and row.get("status") == "active"
        and (found.before.get(node_id) or {}).get("text") != row.get("text")
    ]
    if not todo:
        return
    try:
        vectors = embedder.encode([text for _, text in todo])
        pairs = list(zip(todo, vectors, strict=True))
    except Exception:  # an encoder failure leaves it to the next cycle; keyword recall still works
        return
    with store.env.transaction():
        for (node_id, text), vec in pairs:
            store.env.execute(
                "INSERT OR REPLACE INTO mem_vectors VALUES (?, ?, ?, ?, ?, ?)",
                [
                    node_id,
                    embedder.model_id,
                    embedder.dim,
                    quantize(vec),
                    text_hash(text),
                    db_time(when),
                ],
            )


# -- the log -----------------------------------------------------------------------------------

_LOG_COLUMNS = (
    "id, acted_at, actor, action, targets, result_id, why, before, after, undo_of, undone_by, "
    "scrubbed"
)


def _entry(r: Sequence[Any]) -> dict[str, Any]:
    at = aware(r[1])
    return {
        "id": str(r[0]),
        "at": at.isoformat() if at else None,
        "actor": str(r[2]),
        "action": str(r[3]),
        "targets": json.loads(str(r[4])),
        "result_id": r[5],
        "why": str(r[6]),
        "before": json.loads(str(r[7])),
        "after": json.loads(str(r[8])),
        "undo_of": r[9],
        "undone_by": r[10],
        "scrubbed": bool(r[11]),
    }


def log_entry(env: EnvironmentFile, tx_id: str) -> dict[str, Any] | None:
    """One audit row, or ``None``."""
    row = env.execute(
        f"SELECT {_LOG_COLUMNS} FROM mem_teach_log WHERE id = ?",  # noqa: S608
        [tx_id],
    ).fetchone()
    return _entry(row) if row else None


def answered_count(env: EnvironmentFile) -> int:
    """Decisions still in force.

    A skip comes back after the cooldown, a forget removes a node, and an undo reverses a
    decision, so none of those counts as answered. An undone row does not count either.
    """
    row = env.execute(
        "SELECT count(*) FROM mem_teach_log "
        "WHERE undone_by IS NULL AND action NOT IN ('skip', 'forget', 'undo')"
    ).fetchone()
    return int(row[0]) if row else 0


def log(
    env: EnvironmentFile, *, node_id: str = "", limit: int = 50, detail: bool = False
) -> list[dict[str, Any]]:
    """Newest audit rows first, optionally only those touching ``node_id``.

    Without ``detail`` the rows carry no ``before``/``after`` (they hold pointer text).
    """
    rows = env.execute(
        f"SELECT {_LOG_COLUMNS} FROM mem_teach_log ORDER BY acted_at DESC, id DESC",  # noqa: S608
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        entry = _entry(r)
        if node_id and node_id not in entry["targets"] and entry["result_id"] != node_id:
            continue
        if not detail:
            entry.pop("before")
            entry.pop("after")
        out.append(entry)
        if len(out) >= max(1, min(limit, 500)):
            break
    return out


def asked_recently(env: EnvironmentFile, when: datetime) -> set[str]:
    """Node ids a person acted on or skipped within :data:`COOLDOWN`."""
    since = when - COOLDOWN
    out: set[str] = set()
    for targets, result_id in env.execute(
        "SELECT targets, result_id FROM mem_teach_log WHERE acted_at >= ?", [db_time(since)]
    ).fetchall():
        out.update(json.loads(str(targets)))
        if result_id:
            out.add(str(result_id))
    return out


def kept_pairs(env: EnvironmentFile) -> set[frozenset[str]]:
    """Contradiction pairs a person accepted as both true (``keep_both``, not undone)."""
    return {
        frozenset(json.loads(str(r[0])))
        for r in env.execute(
            "SELECT targets FROM mem_teach_log WHERE action = 'keep_both' AND undone_by IS NULL"
        ).fetchall()
    }


def record_forget(
    env: EnvironmentFile,
    node_id: str | Sequence[str],
    actor: str = "cli",
    when: datetime | None = None,
) -> str:
    """Log an ADR-059 forget (ids only, never text) and scrub the log of forgotten words.

    ``node_id`` may list several nodes forgotten together (retention, ADR-072 D5).
    """
    when = when or now_utc()
    targets = [node_id] if isinstance(node_id, str) else list(node_id)
    tx_id = "TX-" + uuid.uuid4().hex[:16]
    with env.transaction():
        env.execute(
            "INSERT INTO mem_teach_log VALUES (?, ?, ?, 'forget', ?, NULL, '', '{}', '{}', NULL, "
            "NULL, true)",
            [tx_id, db_time(when), actor, json.dumps(targets)],
        )
        scrub_forgotten(env)  # after the forget row, so the node it names counts as gone
    return tx_id


def scrub_forgotten(env: EnvironmentFile, deleted: Iterable[str] = ()) -> int:
    """Drop the text of every audit row that touched a forgotten pointer (ADR-069 §7).

    ``deleted`` names nodes whose rows are gone altogether (a removed source's turns).
    """
    gone = {
        str(r[0])
        for r in env.execute(
            "SELECT id FROM mem_pointers WHERE status = 'forgotten' "
            "UNION SELECT node_id FROM mem_tombstones "
            "UNION SELECT id FROM mem_turns WHERE text = ''"
        ).fetchall()
    }
    # Episodes and sessions a person forgot by id (a person's link may name them, ADR-071).
    for (targets,) in env.execute(
        "SELECT targets FROM mem_teach_log WHERE action = 'forget'"
    ).fetchall():
        gone.update(str(t) for t in json.loads(str(targets)))
    gone.update(deleted)
    if not gone:
        return 0
    scrubbed = 0
    for r in env.execute(
        f"SELECT {_LOG_COLUMNS} FROM mem_teach_log WHERE NOT scrubbed",  # noqa: S608
    ).fetchall():
        entry = _entry(r)
        touched = set(entry["targets"]) | set(entry["before"]) | set(entry["after"])
        for row in (*entry["before"].values(), *entry["after"].values()):
            touched |= _ids(row)  # rows that cite a forgotten turn hold its words too
        if entry["result_id"]:
            touched.add(str(entry["result_id"]))
        if touched & gone:
            env.execute(
                "UPDATE mem_teach_log SET before = '{}', after = '{}', why = '', scrubbed = true "
                "WHERE id = ?",
                [entry["id"]],
            )
            scrubbed += 1
    return scrubbed


# -- explain -----------------------------------------------------------------------------------


def explain(env: EnvironmentFile, node_id: str) -> dict[str, Any]:
    """A node with its trust parts, supersession chain, audit history and notes."""
    if node_id.startswith("TX-"):
        entry = log_entry(env, node_id)
        if entry is None:
            raise EngineError("CTX-QRY-001")
        entry.pop("before")
        entry.pop("after")
        return {"id": node_id, "kind": "teach_action", **entry}
    history = log(env, node_id=node_id, limit=100)
    notes = [
        {"tx": e["id"], "at": e["at"], "actor": e["actor"], "why": e["why"]}
        for e in history
        if e["action"] == "annotate" and not e["undone_by"]
    ]
    if not node_id.startswith(("PT-", "PF-")):
        row = statement_row(env, node_id)
        if row is None:
            raise EngineError("CTX-QRY-001")
        confirmed, deactivated = statement_overrides(env, [node_id]).get(node_id, (False, False))
        if _statement_sealed(env, node_id):
            return _withheld({k: v for k, v in row.items() if k != "text"}, history)
        return {
            **row,
            "confirmed": confirmed,
            "deactivated_by_person": deactivated,
            "history": history,
            "notes": notes,
        }
    store = MemoryStore(env)
    found = store.pointers(ids=[node_id])
    if not found:
        raise EngineError("CTX-QRY-001")
    p = found[0]
    if not policy.shows_text(p.sensitivity):
        return _withheld(
            {"id": p.id, "kind": p.kind, "status": p.status, "sensitivity": p.sensitivity},
            history,
        )
    turns = store.turns(e["node_id"] for e in p.evidence)
    sessions = {e.get("session", "") for e in p.evidence} - {""}
    return {
        "id": p.id,
        "kind": p.kind,
        "text": p.text,
        "status": p.status,
        "sensitivity": p.sensitivity,
        "valid_from": _iso(p.valid_from),
        "valid_to": _iso(p.valid_to),
        "trust": round(p.trust, 3),
        "strength": round(p.strength, 3),
        "trust_parts": {
            "tier": p.tier,
            "human": p.tier == HUMAN_TIER,
            "sessions": len(sessions),
            "origin": "quotes_assistant" if p.quotes_assistant else "user_words",
        },
        "evidence": [
            {
                "id": e["node_id"],
                "role": e.get("role", ""),
                "text": clip(turns[e["node_id"]].text, 300)
                if e["node_id"] in turns and policy.shows_text(turns[e["node_id"]].sensitivity)
                else "",
            }
            for e in p.evidence
        ],
        "chain": chain(store, p),
        "history": history,
        "notes": notes,
    }


_LABEL_TABLES = {
    "PT-": "mem_pointers",
    "PF-": "mem_pointers",
    "TU-": "mem_turns",
    "EP-": "mem_episodes",
    "SE-": "mem_sessions",
}


def _node_label(env: EnvironmentFile, node_id: str) -> str:
    """The label of any linkable node; an unknown id is left to the existence check."""
    table = next((t for prefix, t in _LABEL_TABLES.items() if node_id.startswith(prefix)), "")
    if not table:
        return _statement_label(env, node_id) if node_exists(env, node_id) else "internal"
    found = env.execute(
        f"SELECT sensitivity FROM {table} WHERE id = ?",  # noqa: S608 - fixed table names
        [node_id],
    ).fetchone()
    return str(found[0]) if found is not None else "internal"


def _statement_label(env: EnvironmentFile, statement_id: str) -> str:
    found = env.execute(
        "SELECT sensitivity FROM statements WHERE id = ?", [statement_id]
    ).fetchone()
    return str(found[0]) if found is not None else "sealed"


def _statement_sealed(env: EnvironmentFile, statement_id: str) -> bool:
    return not policy.shows_text(_statement_label(env, statement_id))


def _withheld(head: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    """A sealed node's explanation: what it is, never what it says (ADR-071 D4)."""
    return {
        **head,
        "text": "",
        "withheld": True,
        "history": [{**h, "why": ""} for h in history],
        "notes": [],
    }


def chain(store: MemoryStore, p: Pointer) -> list[dict[str, Any]]:
    """The supersession chain through ``p``: what it replaced, then what replaced it."""
    every = {
        q.id: q
        for q in store.pointers(
            statuses=("active", "superseded", "decayed", "deactivated", MERGED), kind=p.kind
        )
    }
    back: dict[str, str] = {q.superseded_by: q.id for q in every.values() if q.superseded_by}
    order: list[str] = []
    cursor: str | None = p.id
    while cursor is not None and cursor in back and back[cursor] not in order:
        cursor = back[cursor]
        order.insert(0, cursor)
    order.append(p.id)
    cursor = p.superseded_by
    while cursor and cursor in every and cursor not in order:
        order.append(cursor)
        cursor = every[cursor].superseded_by
    return [
        {
            "id": every[i].id,
            "text": every[i].text if policy.shows_text(every[i].sensitivity) else "",
            "status": every[i].status,
            "tier": every[i].tier,
            "valid_from": _iso(every[i].valid_from),
            "valid_to": _iso(every[i].valid_to),
        }
        for i in order
        if i in every
    ]


def learn(
    store: MemoryStore,
    *,
    summary: str,
    detail: str = "",
    kind: str = "domain_fact",
    sensitivity: str = "internal",
    embedder: Embedder | None = None,
    redactor: Redactor | None = None,
    when: datetime | None = None,
) -> dict[str, Any]:
    """Proactive ``koku learn`` / UI Quick-Teach: store human fact + synchronous embed (<5 ms).

    Enforces ``summary <= 280`` chars, ``detail <= 2000`` chars, refuses credentials/redactions
    (``CTX-TCH-091``), sets ``tier = 'human'`` and ``trust = 0.95``, and writes the vector into
    ``mem_vectors`` synchronously when ``embedder`` is provided.
    """
    clean_summary = summary.strip()
    clean_detail = detail.strip()
    if (
        not clean_summary
        or len(clean_summary) > MAX_TEXT
        or len(clean_detail) > MAX_DETAIL
        or kind not in POINTER_KINDS
        or sensitivity not in RELABEL_TO
    ):
        raise EngineError("CTX-TCH-091")
    if redactor is not None and (
        redactor.redact(clean_summary).counts
        or (clean_detail and redactor.redact(clean_detail).counts)
    ):
        raise EngineError("CTX-TCH-091")
    stamp = when or now_utc()
    subject = subject_of(clean_summary)
    obj = object_of(clean_summary)
    key_hash = hashlib.sha256(f"{kind}:{subject}:{clean_summary}".encode()).hexdigest()[:16]
    pid = memory_ids.pointer_id(kind, subject, key_hash)
    pointer = Pointer(
        id=pid,
        kind=kind,
        subject=subject,
        text=clean_summary,
        polarity="prefer" if kind == "preference" else "assert",
        strength=1.0,
        trust=LEARN_TRUST,
        tier=HUMAN_TIER,
        model="human",
        prompt_version="learn-v2",
        evidence=[{"node_id": pid, "human_asserted": "true", "detail": clean_detail}],
        key_hash=key_hash,
        valid_from=stamp,
        reinforced_at=stamp,
        sensitivity=sensitivity,
        created_at=stamp,
        object=obj,
    )
    tx_id = f"TX-{uuid.uuid4().hex[:12]}"
    embedded = False
    with store.env.transaction():
        store.put_pointer(pointer, stamp)
        if embedder is not None:
            vec = embedder.encode([clean_summary])[0]
            store.env.execute(
                "INSERT OR REPLACE INTO mem_vectors VALUES (?, ?, ?, ?, ?, ?)",
                [
                    pid,
                    embedder.model_id,
                    embedder.dim,
                    quantize(vec),
                    text_hash(clean_summary),
                    db_time(stamp),
                ],
            )
            embedded = True
        store.env.execute(
            "INSERT INTO mem_teach_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, false)",
            [
                tx_id,
                db_time(stamp),
                "cli",
                "add",
                json.dumps([pid]),
                pid,
                "learn",
                "{}",
                json.dumps({"id": pid, "trust": LEARN_TRUST}, sort_keys=True),
                None,
            ],
        )
    store.env.checkpoint()
    return {
        "tx_id": tx_id,
        "id": pid,
        "kind": kind,
        "trust": LEARN_TRUST,
        "embedded": embedded,
    }


def distill_context_card(
    store: MemoryStore,
    *,
    card_id: str,
    card_kind: str,
    scope_id: str,
    summary: str,
    source_urns: Sequence[str] = (),
    redactor: Redactor | None = None,
    when: datetime | None = None,
) -> dict[str, Any]:
    """Create or update a compact zero-read Context Card in ``mem_context_cards``."""
    clean = summary.strip()
    if not clean or len(clean) > MAX_DETAIL:
        raise EngineError("CTX-TCH-091")
    safe = redactor.redact(clean).text if redactor is not None else clean
    token_est = max(1, (len(safe) + 3) // 4)
    stamp = when or now_utc()
    with store.env.transaction():
        store.put_context_card(
            card_id=card_id,
            card_kind=card_kind,
            scope_id=scope_id,
            summary=safe,
            token_est=token_est,
            source_urns=source_urns,
            when=stamp,
        )
    store.env.checkpoint()
    return {
        "card_id": card_id,
        "card_kind": card_kind,
        "scope_id": scope_id,
        "token_est": token_est,
        "source_urns": list(source_urns),
    }
