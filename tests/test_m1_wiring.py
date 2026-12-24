"""Offline M1 wiring tests: chunked linking, off-lock embedding, ONNX/reranker, federated recall."""

from __future__ import annotations

import contextlib
import sys
import types
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

from koku.engine.keys import MemoryKeyStore
from koku.memory.link import LINK_CHUNK, link
from koku.memory.recall import _expand_aliases
from koku.memory.store import Episode, MemoryStore, Pointer
from koku.security.keys import generate_data_key
from koku.services.encoders import Encoders, _resolve_encoder
from koku.services.events import EventBus
from koku.services.handles import EnvironmentHandles
from koku.services.me import MeService
from koku.services.recall import RecallService
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder
from koku.vector.index import coverage, embed_missing
from koku.vector.onnx import FastEmbedOnnxEmbedder


def _make_pointer(
    pid: str,
    text: str,
    *,
    kind: str = "preference",
    subject: str = "packaging",
    when: datetime | None = None,
) -> Pointer:
    stamp = when or datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    return Pointer(
        id=pid,
        kind=kind,
        subject=subject,
        text=text,
        polarity="prefer",
        strength=0.9,
        trust=0.95,
        tier="curated",
        model="test",
        prompt_version="v1",
        evidence=[{"turn_id": f"t-{pid}", "role": "user"}],
        key_hash=f"kh-{pid}",
        valid_from=stamp,
        reinforced_at=stamp,
        created_at=stamp,
    )


def test_link_yields_on_should_stop_and_resumes(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    env = EnvironmentFile.create(tmp_path / "env.duckdb", generate_data_key())
    try:
        store = MemoryStore(env)
        now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        total = LINK_CHUNK + 5
        store.put_session(
            "sess-1",
            source="claude_code",
            external_id="ext-1",
            cwd=str(root),
            branch="main",
            title="chunked linking",
            sensitivity="internal",
            when=now,
        )
        episodes = [
            Episode(
                id=f"ep-{i:03d}",
                session_id="sess-1",
                first_seq=i * 2,
                last_seq=i * 2 + 1,
                started_at=now,
                ended_at=now,
                title=f"Episode {i}",
                summary=f"Touched module_{i}.py",
                files=(f"src/module_{i}.py",),
                sensitivity="internal",
            )
            for i in range(total)
        ]
        store.put_episodes("sess-1", episodes, now)

        checks = 0

        def stop_after_first_chunk() -> bool:
            nonlocal checks
            checks += 1
            return checks > 1

        first = link(store, root, should_stop=stop_after_first_chunk)
        assert first["episodes_linked"] == LINK_CHUNK

        second = link(store, root, should_stop=None)
        assert second["episodes_linked"] == total - LINK_CHUNK

        third = link(store, root, should_stop=None)
        assert third == {"links": 0, "episodes_linked": 0}
    finally:
        env.close()


def test_embed_missing_encodes_outside_write_lock(tmp_path: Path) -> None:
    env = EnvironmentFile.create(tmp_path / "embed.duckdb", generate_data_key())
    try:
        store = MemoryStore(env)
        now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        for idx in range(5):
            store.put_pointer(
                _make_pointer(f"p-{idx}", f"Pointer {idx} prefers deterministic builds.", when=now),
                now,
            )

        lock_held = False
        acquisitions = 0
        encode_saw_lock: list[bool] = []
        base = HashingEmbedder()

        @contextlib.contextmanager
        def acquire_write() -> Iterator[None]:
            nonlocal lock_held, acquisitions
            assert not lock_held
            lock_held = True
            acquisitions += 1
            try:
                yield
            finally:
                lock_held = False

        class SpyEmbedder:
            model_id = base.model_id
            dim = base.dim

            def encode(self, texts: Sequence[str]) -> list[list[float]]:
                encode_saw_lock.append(lock_held)
                return base.encode(texts)

        stats = embed_missing(store, SpyEmbedder(), acquire_write=acquire_write)
        assert stats == {"embedded": 5, "pending": 0}
        assert encode_saw_lock == [False]
        assert acquisitions >= 2  # initial missing query + commit batch
        cov = coverage(store, base.model_id)
        assert cov == {"embedded": 5, "not_embedded": 0}
    finally:
        env.close()


def test_fastembed_onnx_conforms_to_embedder_and_encoders_offline() -> None:
    class _FakeTextEmbedding:
        def __init__(self, *, model_name: str, local_files_only: bool) -> None:
            self.model_name = model_name
            self.local_files_only = local_files_only

        def embed(self, texts: list[str]) -> list[list[float]]:
            return [[3.0, 4.0, 0.0, 0.0] for _ in texts]

    fake_mod = types.ModuleType("fastembed")
    fake_mod.TextEmbedding = _FakeTextEmbedding  # type: ignore[attr-defined]
    # Use monkeypatch-style sys.modules swap cleanly.
    prev = sys.modules.get("fastembed")
    sys.modules["fastembed"] = fake_mod
    try:
        emb = FastEmbedOnnxEmbedder(model_name="BAAI/bge-small-en-v1.5")
        assert emb.model_id == "fastembed:BAAI/bge-small-en-v1.5"
        assert emb.dim == 384
        emb.load()
        vecs = emb.encode(["hello world"])
        assert len(vecs) == 1
        assert emb.dim == 4
        assert abs(vecs[0][0] - 0.6) < 1e-6
        assert abs(vecs[0][1] - 0.8) < 1e-6

        class _FakeReranker:
            model_name = "fake-rerank"

            def rerank(self, query: str, passages: Sequence[tuple[str, str]]) -> dict[str, float]:
                return {pid: 0.9 for pid, _ in passages}

        enc = Encoders(embedder=emb, reranker=_FakeReranker())
        assert enc.get(None) is emb
        assert enc.reranker() is not None
        assert isinstance(_resolve_encoder("hash"), HashingEmbedder)
    finally:
        if prev is None:
            sys.modules.pop("fastembed", None)
        else:
            sys.modules["fastembed"] = prev


def test_expand_aliases_matches_concept_alias(tmp_path: Path) -> None:
    env = EnvironmentFile.create(tmp_path / "aliases.duckdb", generate_data_key())
    try:
        env.execute(
            "INSERT INTO concepts (id, name, aliases, is_root, sense_of) "
            "VALUES ('c-k8s', 'kubernetes', '[\"k8s\", \"kube\"]'::JSON, TRUE, NULL)"
        )
        store = MemoryStore(env)
        expanded = _expand_aliases(store, "deploy k8s ingress controller")
        assert "kubernetes" in expanded
        unchanged = _expand_aliases(store, "deploy kubernetes ingress")
        assert unchanged == "deploy kubernetes ingress"
    finally:
        env.close()


def test_federated_memory_isolation_overrides_cards_reranker_and_telemetry(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    keys = MemoryKeyStore()
    events = EventBus()
    handles = EnvironmentHandles(data_dir, keys, events)
    rt = Runtime()
    embedder = HashingEmbedder()

    reranker_saw_locked: list[bool] = []

    class _SpyReranker:
        model_name = "fake-flashrank"

        def rerank(self, query: str, passages: Sequence[tuple[str, str]]) -> dict[str, float]:
            # Prove cross-encoder scoring executes outside every vault lock.
            for vid in ("brain", "ws-acme", "prj-alpha", "prj-beta"):
                lock = rt.vault_lock(vid)
                acquired = lock.acquire(blocking=False)
                if acquired:
                    lock.release()
                reranker_saw_locked.append(not acquired)
            scores: dict[str, float] = {}
            for pid, text in passages:
                lower = text.lower()
                if "uv" in lower or "poetry" in lower or "ruff" in lower:
                    scores[pid] = 0.92
                else:
                    scores[pid] = 0.15
            return scores

    encoders = Encoders(embedder=embedder, reranker=_SpyReranker())
    me_svc = MeService(rt, handles, encoders)
    recall = RecallService(rt, handles, encoders, me_svc)

    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    vaults_dir = data_dir / "vaults"
    vaults_dir.mkdir(parents=True, exist_ok=True)

    def _create_vault(
        vault_id: str,
        vault_kind: str,
        *,
        parent_ws_id: str | None = None,
    ) -> MemoryStore:
        rel = f"vaults/{vault_id}.duckdb"
        dkey = generate_data_key()
        env = EnvironmentFile.create(data_dir / rel, dkey)
        env.close()
        handles.registry.register_vault(
            vault_id=vault_id,
            vault_kind=vault_kind,
            name=vault_id,
            file_name=rel,
            data_key=dkey,
            parent_ws_id=parent_ws_id,
        )
        return handles.with_vault(vault_id, MemoryStore)

    # Populate 3-tier encrypted vaults: global brain -> workspace -> two isolated projects.
    _create_vault("brain", "brain")
    _create_vault("ws-acme", "workspace")
    _create_vault("prj-alpha", "project", parent_ws_id="ws-acme")
    _create_vault("prj-beta", "project", parent_ws_id="ws-acme")

    def _seed(vault_id: str, pointers: list[Pointer], card: tuple[str, str]) -> None:
        def _write(env: EnvironmentFile) -> None:
            store = MemoryStore(env)
            for ptr in pointers:
                store.put_pointer(ptr, now)
            store.put_context_card(
                card_id=card[0],
                card_kind="user_profile" if vault_id == "brain" else "project_snapshot",
                scope_id=vault_id,
                summary=card[1],
                token_est=24,
                when=now,
            )
            embed_missing(store, embedder, when=now)

        handles.with_vault(vault_id, _write)

    _seed(
        "brain",
        [_make_pointer("PF-01", "Prefer Poetry for Python packaging in every repository.")],
        ("card-global", "Global coding baseline: Python 3.14 + strict typing."),
    )
    _seed(
        "ws-acme",
        [_make_pointer("PT-WS", "Acme workspace enforces ruff and mypy strict for packaging.")],
        ("card-ws", "Workspace Acme CI rules."),
    )
    _seed(
        "prj-alpha",
        [_make_pointer("PT-A", "Project alpha uses uv for Python packaging instead of Poetry.")],
        ("card-alpha", "Project alpha uses uv workspace layout."),
    )
    handles.with_vault(
        "prj-alpha",
        lambda env: MemoryStore(env).put_cross_ref(
            local_id="PT-A",
            target_urn="brain:PF-01",
            relation="overrides",
            when=now,
        ),
    )
    _seed(
        "prj-beta",
        [_make_pointer("PT-B", "Project beta uses Poetry for Python packaging builds.")],
        ("card-beta", "Project beta deploys via Poetry."),
    )

    try:
        # 1. Alpha recall: sees PT-A + PT-WS, suppresses overridden brain:PF-01, never sees PT-B.
        res1 = recall.federated_memory(
            "prj-alpha",
            "What Python packaging tool should we use?",
            agent_id="claude",
            session_id="sess-alpha-1",
            explain=True,
        )
        assert res1["verdict"] in ("SUFFICIENT", "PARTIAL")
        assert res1["reranker"] == "fake-flashrank"
        assert reranker_saw_locked
        assert all(not locked for locked in reranker_saw_locked)

        urns1 = {str(node["urn"]) for node in res1["nodes"]}  # type: ignore[attr-defined]
        assert "prj-alpha:PT-A" in urns1
        assert "brain:PF-01" not in urns1
        assert "prj-beta:PT-B" not in urns1
        assert int(res1["overridden_count"]) >= 1  # type: ignore[arg-type]

        card_ids1 = {str(c["card_id"]) for c in res1["context_cards"]}  # type: ignore[attr-defined]
        assert {"card-alpha", "card-ws", "card-global"}.issubset(card_ids1)
        assert "card-beta" not in card_ids1

        # 2. Repeat query in same session: deduplicates delivered nodes & context cards.
        res2 = recall.federated_memory(
            "prj-alpha",
            "What Python packaging tool should we use?",
            agent_id="claude",
            session_id="sess-alpha-1",
        )
        assert res2["context_cards"] == []
        assert len(res2["already_in_context"]) >= 1  # type: ignore[arg-type]
        assert int(res2["dedup_saved"]) > 0  # type: ignore[arg-type]

        # 3. After session reset (compaction), cards and nodes are delivered fresh again.
        recall.reset_session("claude", "sess-alpha-1")
        res3 = recall.federated_memory(
            "prj-alpha",
            "What Python packaging tool should we use?",
            agent_id="claude",
            session_id="sess-alpha-1",
        )
        assert res3["already_in_context"] == []
        assert len(res3["context_cards"]) == 3  # type: ignore[arg-type]

        # 4. Beta recall: isolated from alpha, and brain:PF-01 is NOT overridden here.
        res_beta = recall.federated_memory(
            "prj-beta",
            "What Python packaging tool should we use?",
            agent_id="cursor",
            session_id="sess-beta-1",
        )
        urns_beta = {str(node["urn"]) for node in res_beta["nodes"]}  # type: ignore[attr-defined]
        assert "prj-beta:PT-B" in urns_beta
        assert "brain:PF-01" in urns_beta
        assert "prj-alpha:PT-A" not in urns_beta

        # 5. Token Economy telemetry accumulated counts-only (no user text stored).
        summary = handles.registry.token_economy_summary(vault_id="prj-alpha")
        assert summary["queries"] == 3
        assert summary["hits"] == 3
        assert summary["dedup_saved"] > 0
        assert summary["tokens_delivered"] > 0
    finally:
        handles.close()
