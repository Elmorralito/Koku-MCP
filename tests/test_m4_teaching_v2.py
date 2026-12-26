from __future__ import annotations

import pytest

from koku.memory.teaching_v2 import (
    build_quick_learn_entry,
    compute_voi,
    detect_cross_agent_correction,
    detect_recurring_shorthand,
    detect_repeated_doc_reread,
)


def test_voi_boosts_active_stage_and_token_roi() -> None:
    base = compute_voi(p_wrong=0.7, impact=0.8, reach_factor=1.0)
    boosted = compute_voi(
        p_wrong=0.7,
        impact=0.8,
        reach_factor=1.0,
        in_active_stage=True,
        est_tokens_saved=1000,
    )
    assert boosted > base * 2.5


def test_three_new_token_economy_triggers() -> None:
    sh = detect_recurring_shorthand(
        [("s1", "Check KOKU_ORCH logs"), ("s2", "Update KOKU_ORCH schema")],
        in_active_stage=True,
    )
    assert len(sh) == 1
    assert sh[0].trigger == "recurring_shorthand"
    assert sh[0].action == "define_shorthand"
    assert sh[0].label == "KOKU_ORCH"

    rereads = detect_repeated_doc_reread(
        [("s1", "DESIGN.md", 3200), ("s2", "DESIGN.md", 3200), ("s3", "DESIGN.md", 3200)]
    )
    assert len(rereads) == 1
    assert rereads[0].trigger == "repeated_doc_reread"
    assert rereads[0].action == "create_card"

    xag = detect_cross_agent_correction([("cursor", "Always run ruff before commit", True)])
    assert len(xag) == 1
    assert xag[0].trigger == "cross_agent_correction"
    assert xag[0].action == "promote_global"


def test_quick_learn_entry_validation() -> None:
    entry = build_quick_learn_entry(
        "Use uv in this repo", detail="Python 3.14 target", scope="project"
    )
    assert entry.trust == 0.95
    with pytest.raises(ValueError, match="280"):
        build_quick_learn_entry("x" * 281)
    with pytest.raises(ValueError, match="empty"):
        build_quick_learn_entry("   ")
