from __future__ import annotations

from koku.memory.federated import (
    CrossRefEdge,
    FederatedCandidate,
    SessionLedger,
    pack_federated,
)
from koku.services.runtime import Runtime
from koku.vector.onnx import FastEmbedOnnxEmbedder, FlashRankReranker


def test_federated_rrf_overrides_and_adaptive_cutoff() -> None:
    candidates = [
        FederatedCandidate(
            urn="brain:PF-01",
            node_id="PF-01",
            scope="global",
            text="Prefer Poetry for Python packaging in every repo.",
            keyword_rank=1,
            vector_rank=1,
            ce_prob=0.90,
        ),
        FederatedCandidate(
            urn="prj:PT-09",
            node_id="PT-09",
            scope="project",
            text="Use uv for this project instead of Poetry.",
            keyword_rank=1,
            vector_rank=2,
            ce_prob=0.88,
        ),
        FederatedCandidate(
            urn="ws:PT-02",
            node_id="PT-02",
            scope="workspace",
            text="Run ruff and mypy --strict before every PR.",
            keyword_rank=2,
            vector_rank=3,
            ce_prob=0.62,
        ),
        FederatedCandidate(
            urn="brain:PT-99",
            node_id="PT-99",
            scope="global",
            text="Unrelated low-relevance historical note about an old deploy script.",
            keyword_rank=10,
            vector_rank=12,
            ce_prob=0.18,
        ),
    ]
    edges = [
        CrossRefEdge(
            local_urn="prj:PT-09",
            target_urn="brain:PF-01",
            relation="overrides",
            scope="project",
        )
    ]

    result = pack_federated(candidates, edges=edges, budget=350)
    urns = [item.urn for item in result.items]
    assert "prj:PT-09" in urns
    assert "ws:PT-02" in urns
    assert "brain:PF-01" not in urns
    assert "brain:PT-99" not in urns
    assert result.overridden == ("brain:PF-01",)
    assert result.cutoff_saved > 0
    assert result.verdict == "SUFFICIENT"


def test_session_ledger_delta_dedup_and_reset() -> None:
    ledger = SessionLedger()
    cands = [
        FederatedCandidate(
            urn="brain:PT-01",
            node_id="PT-01",
            scope="global",
            text="Keep functions small and type-annotated everywhere.",
            keyword_rank=1,
            ce_prob=0.85,
        )
    ]
    first = pack_federated(cands, ledger=ledger, agent_id="cursor", session_id="s1")
    assert len(first.items) == 1
    assert first.already_in_context == ()

    second = pack_federated(cands, ledger=ledger, agent_id="cursor", session_id="s1")
    assert second.items == ()
    assert second.already_in_context == ("brain:PT-01",)
    assert second.dedup_saved > 0

    ledger.reset("cursor", "s1")
    third = pack_federated(cands, ledger=ledger, agent_id="cursor", session_id="s1")
    assert len(third.items) == 1


def test_runtime_per_vault_locks_are_distinct_and_reentrant() -> None:
    rt = Runtime()
    l_brain = rt.vault_lock("brain")
    l_prj = rt.vault_lock("prj-1")
    assert l_brain is rt.vault_lock("brain")
    assert l_brain is not l_prj
    with l_brain, l_brain:
        assert rt.registry_lock is not None


def test_onnx_wrappers_expose_safe_model_ids_and_availability() -> None:
    embedder = FastEmbedOnnxEmbedder()
    assert embedder.model_id.startswith("fastembed:")
    assert isinstance(FastEmbedOnnxEmbedder.is_available(), bool)
    assert isinstance(FlashRankReranker.is_available(), bool)
