"""Synthetic paraphrased T0 pointer precision/recall evaluation (spike Q1, issue #14)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from koku.memory.store import TurnRow
from koku.pointers.rules import drafts_for

FIXTURE = Path(__file__).parent / "fixtures" / "eval" / "t0_paraphrased.json"


def _to_turns(case_id: str, raw_turns: list[dict[str, str]]) -> list[TurnRow]:
    base = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    return [
        TurnRow(
            id=f"{case_id}-t{idx}",
            session_id=f"{case_id}-s",
            seq=idx,
            role=entry["role"],
            kind="text",
            text=entry["text"],
            at=base,
            files=(),
            raw_hash=f"hash-{case_id}-{idx}",
            sensitivity="internal",
        )
        for idx, entry in enumerate(raw_turns)
    ]


def test_t0_paraphrased_precision_and_recall_baseline() -> None:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    cases: list[dict[str, object]] = payload["cases"]

    tp = fp = fn = tn = 0
    for case in cases:
        case_id = str(case["id"])
        expected = case["expected_kind"]
        raw_turns = case["turns"]
        assert isinstance(raw_turns, list)
        drafts = drafts_for(_to_turns(case_id, raw_turns))
        got_kinds = {draft.kind for draft in drafts}

        if expected is None:
            if got_kinds:
                fp += 1
            else:
                tn += 1
        elif expected in got_kinds:
            tp += 1
            fp += len(got_kinds - {expected})
        else:
            fn += 1
            fp += len(got_kinds)

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    print(
        f"T0 synthetic paraphrased eval: tp={tp} fp={fp} fn={fn} tn={tn} "
        f"precision={precision:.2f} recall={recall:.2f} f1={f1:.2f}"
    )

    assert precision >= 0.70, f"T0 precision regressed: {precision:.2f}"
    assert recall >= 0.70, f"T0 recall regressed: {recall:.2f}"


def test_t0_audit_negative_patterns_filtered() -> None:
    # 1. Leading "yes" with adversative pushback/question is not a who_decided approval.
    pushback = _to_turns(
        "audit-1",
        [
            {"role": "assistant", "text": "Should I enable Cognito login for the portal?"},
            {
                "role": "user",
                "text": "yes but I don't want to login to cognito, what is the purpose?",
            },
        ],
    )
    assert all(d.kind != "who_decided" for d in drafts_for(pushback))

    # 2. Truncated bullet stub, immediate next-step command, and generic chatter are dropped.
    noisy_open = _to_turns(
        "audit-2",
        [
            {"role": "user", "text": "Address the pending items:"},
            {"role": "user", "text": "Start the next step implementation"},
            {"role": "user", "text": "check what is pending for this item"},
            {
                "role": "user",
                "text": "Implement the attached plan as specified. Do not edit the plan.",
            },
        ],
    )
    assert all(d.kind != "open_thread" for d in drafts_for(noisy_open))

    # 3. Concrete domain open thread still passes.
    concrete_open = _to_turns(
        "audit-3",
        [
            {
                "role": "user",
                "text": "Delete the atlantis.yaml symlink as follow-up in this PR.",
            }
        ],
    )
    assert any(d.kind == "open_thread" for d in drafts_for(concrete_open))
