"""The service layer (ADR-068): boundaries, the generated method table and the event feed."""

from __future__ import annotations

import ast
import inspect
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from koku.contracts import API_VERSION, EVENT_TYPES, METHODS
from koku.engine import client as client_module
from koku.engine import ipc
from koku.engine.client import Client, SocketClient
from koku.engine.errors import EngineError
from koku.engine.ipc import EngineServer
from koku.engine.keys import MemoryKeyStore
from koku.engine.service import Engine
from koku.services.events import EventBus
from koku.services.local import LocalClient
from koku.sources.claude_code import ClaudeCodeAdapter
from koku.storage.environment import EnvironmentFile
from koku.vector.embed import HashingEmbedder
from tests.support import Corpus

SRC = Path(__file__).resolve().parents[1] / "src" / "koku"
CANARY = "CANARY-service-layer-7f3a"
POLICY = f"| Approver | Limit |\n| --- | --- |\n| Director | 5000 {CANARY} |\n"


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.fixture
def engine(tmp_path: Path, corpus: Corpus) -> Iterator[Engine]:
    eng = Engine(
        tmp_path / "data",
        MemoryKeyStore(),
        sources={"claude_code": ClaudeCodeAdapter(corpus.claude)},
        embedder=HashingEmbedder(),
    )
    yield eng
    eng.close()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "policy.md").write_text(POLICY, encoding="utf-8")
    return root


# -- boundaries (ADR-068 §enforcement) ---------------------------------------------------------

#: Domain and storage packages a transport must reach through a service.
_DOMAIN = (
    "koku.storage",
    "koku.memory",
    "koku.retrieval",
    "koku.mining",
    "koku.pointers",
    "koku.vector",
    "koku.graph",
    "koku.engine.brain",
    "koku.engine.me",
    "koku.engine.push",
    "koku.engine.preserve",
    "koku.engine.session",
    "koku.engine.ingest",
    "koku.engine.recording",
)
#: Named, temporary exceptions: ``koku doctor`` reads the search extension's state directly.
_TRANSPORT_EXCEPTIONS = {("cli/__init__.py", "koku.storage.fts")}


def _transports() -> list[Path]:
    return [
        *(SRC / "shim").rglob("*.py"),
        *(SRC / "cli").rglob("*.py"),
        SRC / "engine" / "ipc.py",
        SRC / "engine" / "daemon.py",
    ]


def test_transports_reach_the_domain_only_through_services() -> None:
    for path in _transports():
        where = path.relative_to(SRC).as_posix()
        for name in _imports(path):
            if name.startswith(_DOMAIN) and (where, name) not in _TRANSPORT_EXCEPTIONS:
                pytest.fail(f"{where} imports {name}; call a service instead")
    for path in (SRC / "shim").rglob("*.py"):  # the shim does not even import the services
        assert not [n for n in _imports(path) if n.startswith("koku.services")], path


def test_contracts_stay_light() -> None:
    allowed = ("koku.contracts", "koku.model", "koku.engine.errors", "__future__")
    for path in (SRC / "contracts").rglob("*.py"):
        for name in _imports(path):
            if name.startswith("koku") or name == "__future__":
                assert name.startswith(allowed), f"{path.name} imports {name}"
            else:
                assert name.split(".")[0] in sys.stdlib_module_names, f"{path.name}: {name}"


def test_the_shim_loads_no_storage_and_no_services() -> None:
    probe = (
        "import sys, koku.shim, koku.contracts\n"
        "bad = [m for m in sys.modules if m.startswith(('koku.services', 'koku.storage',"
        " 'koku.mining', 'duckdb'))]\n"
        "print(','.join(sorted(bad)))\n"
    )
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


#: The documented service graph (``koku/services/__init__.py``). Infrastructure modules
#: (runtime, handles, base, events, encoders, policy) may be imported by any service.
_SERVICE_EDGES = {
    "environment": set(),
    "keys": set(),
    "remote": set(),
    "me": {"environment"},
    "session": set(),
    "knowledge": {"session"},
    "recall": {"me"},
    "graph": {"me"},
    "ingest": set(),
    "pointer": set(),
    "scheduler": {"ingest", "orchestration"},
    "authz": set(),
    "plugins": set(),
    "membrane": {"authz", "plugins"},
    "orchestration": {"authz"},
    "connector_sync": {"authz", "plugins", "membrane", "orchestration"},
}
_INFRASTRUCTURE = {"runtime", "handles", "base", "events", "encoders", "policy", "signals"}


def test_services_form_the_documented_dag() -> None:
    for name, allowed in _SERVICE_EDGES.items():
        used = {
            module.removeprefix("koku.services.")
            for module in _imports(SRC / "services" / f"{name}.py")
            if module.startswith("koku.services.")
        }
        assert used - _INFRASTRUCTURE == allowed, name
    for name in _INFRASTRUCTURE - {"base"}:  # infrastructure never imports a service
        used = {
            m.removeprefix("koku.services.")
            for m in _imports(SRC / "services" / f"{name}.py")
            if m.startswith("koku.services.")
        }
        assert used <= _INFRASTRUCTURE, name
    on_disk = {path.stem for path in (SRC / "services").glob("*.py")} - {"__init__", "local"}
    assert on_disk == set(_SERVICE_EDGES) | _INFRASTRUCTURE


# -- the method table (contracts.METHODS) -------------------------------------------------------


def test_the_ipc_table_is_generated_from_the_contracts(engine: Engine) -> None:
    assert set(ipc._METHODS) == {spec.wire for spec in METHODS}
    assert len(METHODS) == len(ipc._METHODS)
    for spec in METHODS:
        target = getattr(getattr(engine.services, spec.service), spec.verb)
        assert callable(target), spec.wire


def test_each_client_method_sends_its_wire_name() -> None:
    tree = ast.parse(inspect.getsource(client_module))
    bodies = {
        node.name: {
            inner.value
            for inner in ast.walk(node)
            if isinstance(inner, ast.Constant) and isinstance(inner.value, str)
        }
        for cls in tree.body
        if isinstance(cls, ast.ClassDef) and cls.name == "SocketClient"
        for node in cls.body
        if isinstance(node, ast.FunctionDef)
    }
    for spec in METHODS:
        assert spec.wire in bodies.get(spec.client, set()), f"{spec.client} → {spec.wire}"


def test_local_client_implements_the_client_protocol() -> None:
    wanted = {name for name in vars(Client) if not name.startswith("_")}
    for name in wanted:
        local = getattr(LocalClient, name, None)
        assert local is not None, name
        expected = list(inspect.signature(getattr(Client, name)).parameters)
        actual = list(inspect.signature(local).parameters)
        assert actual[: len(expected)] == expected, name


# -- events (ADR-068 §event feed) ---------------------------------------------------------------


def test_on_commit_runs_after_commit_and_never_after_rollback(env: EnvironmentFile) -> None:
    seen: list[str] = []
    env.on_commit(lambda: seen.append("now"))
    assert seen == ["now"]  # no transaction open: at once
    with env.transaction():
        env.on_commit(lambda: seen.append("outer"))
        with env.transaction():
            env.on_commit(lambda: seen.append("inner"))
        assert seen == ["now"]  # an inner block joins the outer one
    assert seen == ["now", "outer", "inner"]

    def rolled_back() -> None:
        with env.transaction():
            env.on_commit(lambda: seen.append("rolled back"))
            raise RuntimeError

    with pytest.raises(RuntimeError):
        rolled_back()
    with env.transaction():
        pass
    assert seen == ["now", "outer", "inner"]

    def broken() -> None:
        raise ValueError

    with env.transaction():  # a subscriber's failure does not fail the write
        env.on_commit(broken)
    assert not env.in_transaction


def test_the_ring_reports_a_gap() -> None:
    bus = EventBus(capacity=3)
    for _ in range(5):
        bus.publish("e", "asset.mined", counts={"statements": 1})
    polled = bus.poll(0)
    assert polled["gap"] is True
    events = polled["events"]
    assert isinstance(events, list)
    assert [event["seq"] for event in events] == [3, 4, 5]
    assert polled["next_seq"] == 5
    assert bus.poll(5) == {"events": [], "next_seq": 5, "gap": False}
    other = bus.poll(0, env_id="someone-else")
    assert other["events"] == []


def test_services_publish_ids_and_counts_never_text(
    engine: Engine, project: Path, corpus: Corpus
) -> None:
    env_id = engine.setup(project, "finance", "internal")
    engine.mine_path(env_id, project / "policy.md")
    stored = engine.record(
        env_id,
        f"Directors sign up to 5000 {CANARY}",
        f"| Director | 5000 {CANARY} |",
        (project / "policy.md").resolve().as_posix(),
        "environment",
    )
    assert stored["result_type"] == "stored"
    memory = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(memory, "claude_code", enabled=True)
    engine.memory_cycle(memory, pointers=False)
    engine.purge(env_id)

    polled = engine.events_poll(0)
    events = polled["events"]
    assert isinstance(events, list)
    kinds = [event["type"] for event in events]
    assert kinds[:3] == ["environment.registered", "asset.mined", "statement.recorded"]
    assert "memory.cycled" in kinds
    assert kinds[-1] == "environment.purged"
    assert set(kinds) <= EVENT_TYPES
    recorded = next(event for event in events if event["type"] == "statement.recorded")
    assert recorded["ids"] == [stored["id"]]
    wire = json.dumps(polled)
    assert CANARY not in wire
    assert "Director" not in wire
    assert str(project) not in wire
    assert str(corpus.root) not in wire


def test_events_poll_over_ipc(engine: Engine, project: Path) -> None:
    def call(**params: object) -> dict:
        body = {"api_version": API_VERSION, **params}
        raw = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "events.poll", "params": body})
        return json.loads(ipc._dispatch(engine, raw.encode()))

    assert call()["result"] == {"events": [], "next_seq": 0, "gap": False}
    started = time.monotonic()
    assert call(timeout_s=0.2)["result"]["events"] == []
    assert time.monotonic() - started >= 0.15
    engine.setup(project, "finance", "internal")
    answer = call(after_seq=0, timeout_s=5)["result"]
    assert [event["type"] for event in answer["events"]] == ["environment.registered"]
    idle = engine.idle_for()
    call(timeout_s=0)  # a poll is background work: it does not reset the idle clock
    assert engine.idle_for() >= idle
    for bad in ({"after_seq": -1}, {"after_seq": "1"}, {"timeout_s": "2"}, {"timeout_s": True}):
        assert call(**bad)["error"]["message"] == "CTX-QRY-002"
    assert call(env_id=5)["error"]["message"] == "CTX-IPC-001"


def test_a_long_poll_does_not_hold_up_other_requests(engine: Engine, project: Path) -> None:
    path = Path(f"/tmp/koku-poll-{os.getpid()}.sock")
    server = EngineServer(engine, path)
    server.start()
    try:
        client = SocketClient(path)
        answers: list[dict[str, object]] = []
        poller = threading.Thread(
            target=lambda: answers.append(dict(client.events_poll(0, timeout_s=10)))
        )
        poller.start()
        time.sleep(0.2)
        started = time.monotonic()
        assert client.ping()
        env_id = client.setup(project, "finance", "internal")
        assert time.monotonic() - started < 5
        poller.join(timeout=10)
        assert not poller.is_alive()
        events = answers[0]["events"]
        assert isinstance(events, list)
        assert [event["ids"] for event in events] == [[env_id]]
        with pytest.raises(EngineError, match="CTX-QRY-002"):
            client.events_poll(-1)
    finally:
        server.close()
        path.unlink(missing_ok=True)


def test_a_mine_reports_progress_without_paths(engine: Engine, project: Path) -> None:
    env_id = engine.setup(project, "finance", "internal")
    seen: list[dict[str, object]] = []

    def watch() -> None:
        seen.append(engine.mine_progress(env_id, 0, 5))

    watcher = threading.Thread(target=watch)
    watcher.start()
    time.sleep(0.05)
    engine.refresh(env_id)
    watcher.join(timeout=2)
    assert seen
    assert str(project) not in json.dumps(seen[0])
    final = engine.mine_progress(env_id, 0, 0)
    assert final["done"] == final["total"]
    assert final["total"] >= 1
    assert final["mined"] >= 1


def test_a_folder_mine_reads_that_folder_and_leaves_the_rest(
    engine: Engine, project: Path, tmp_path: Path
) -> None:
    docs = project / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text(POLICY, encoding="utf-8")
    (project / "other.md").write_text(POLICY, encoding="utf-8")
    env_id = engine.setup(project, "finance", "internal")
    counts = engine.refresh(env_id, (str(docs),))
    assert counts["mined"] == 1
    assert engine.status(env_id)["assets"] == 1
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(EngineError, match="CTX-QRY-002"):
        engine.refresh(env_id, (str(outside),))


def test_progress_is_readable_while_sync_holds_the_writer(
    engine: Engine, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_id = engine.setup(project, "finance", "internal")
    from koku.services import ingest as ingest_service  # noqa: PLC0415 (patched below)

    real_ingest = ingest_service.ingest_file

    def slow_ingest(*args: object, **kwargs: object) -> object:
        time.sleep(0.3)
        return real_ingest(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest_service, "ingest_file", slow_ingest)
    path = Path(f"/tmp/koku-mine-{os.getpid()}.sock")
    server = EngineServer(engine, path)
    server.start()
    try:
        client = SocketClient(path)
        when: dict[str, float] = {}

        def watch() -> None:
            client.mine_progress(env_id, 0, 5)
            when["progress"] = time.monotonic()

        watcher = threading.Thread(target=watch)
        watcher.start()
        time.sleep(0.1)
        client.refresh(env_id)
        when["refresh"] = time.monotonic()
        watcher.join(timeout=2)
        assert not watcher.is_alive()
        assert when["progress"] < when["refresh"]
    finally:
        server.close()
        path.unlink(missing_ok=True)


def test_background_tick_yields_to_a_concurrent_ipc_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # docs/v2/08 §10: one shared RLock, so a request must neither deadlock with the scheduler
    # nor wait for a whole background pass. The tick stops at the next file and a later tick
    # mines what it deferred.
    files = 40
    root = tmp_path / "slow"
    root.mkdir()
    (root / "warm-up.md").write_text("# Warm up\n\nLoads the mining pipeline.\n", "utf-8")
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    env_id = eng.setup(root, "general", "internal")
    # The first file a process mines loads the redaction models (seconds, under the lock);
    # mine one first so the test measures yielding between files, not that one-time load.
    eng.refresh(env_id)
    for index in range(files):
        (root / f"note-{index:02d}.md").write_text(f"# Note {index}\n\nBody {index}.\n", "utf-8")
    from koku.services import ingest as ingest_service  # noqa: PLC0415 (patched below)

    real_ingest = ingest_service.ingest_file
    first_file = threading.Event()

    def slow_ingest(*args: object, **kwargs: object) -> object:
        first_file.set()
        time.sleep(0.05)  # 40 files: a 2 s pass unless the tick yields
        return real_ingest(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ingest_service, "ingest_file", slow_ingest)
    path = Path(f"/tmp/koku-tick-{os.getpid()}.sock")
    server = EngineServer(eng, path)
    server.start()
    try:
        ticker = threading.Thread(target=lambda: eng.tick(idle_seconds=0.0))
        ticker.start()
        assert first_file.wait(timeout=10)
        started = time.monotonic()
        status = SocketClient(path).status(env_id)
        waited = time.monotonic() - started
        ticker.join(timeout=10)
        assert not ticker.is_alive(), "the tick did not end: deadlock or no yield"
        assert waited < 1.5, f"the request waited {waited:.2f} s for the background pass"
        assert int(str(status["assets"])) < files + 1, "the pass ran to the end, no yield"
        eng.tick(idle_seconds=0.0)
        assert SocketClient(path).status(env_id)["assets"] == files + 1
    finally:
        server.close()
        path.unlink(missing_ok=True)
        eng.close()


class _SlowAnalyzer:
    """Stands in for Presidio: building it takes seconds; it finds nothing."""

    builds = 0
    seconds = 3.0

    def __init__(self, started: threading.Event) -> None:
        type(self).builds += 1
        started.set()
        time.sleep(type(self).seconds)

    def analyze(self, *, text: str, language: str) -> list[object]:
        return []


@pytest.fixture
def slow_pii(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """A cold PII analyzer that is slow to build; the event is set when a build starts."""
    from koku.mining import pii  # noqa: PLC0415 (patched below)

    started = threading.Event()
    monkeypatch.setattr(_SlowAnalyzer, "builds", 0)
    monkeypatch.setattr(_SlowAnalyzer, "seconds", 3.0)
    monkeypatch.setattr(pii, "_engine", None)
    monkeypatch.setattr(pii, "_scanner", None)
    monkeypatch.setattr(pii, "pii_available", lambda: True)
    monkeypatch.setattr(pii, "_build_analyzer", lambda: _SlowAnalyzer(started))
    return started


def test_the_tick_loads_the_pii_models_outside_the_engine_lock(
    tmp_path: Path, slow_pii: threading.Event
) -> None:
    # docs/v2/08 §0: the first file a process mines used to build the analyzer under the lock,
    # so a request then waited seconds and timed out (CTX-IPC-001 after 2 s).
    root = tmp_path / "cold"
    root.mkdir()
    for index in range(3):
        (root / f"note-{index}.md").write_text(f"# Note {index}\n\nBody {index}.\n", "utf-8")
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    env_id = eng.setup(root, "general", "internal")
    path = Path(f"/tmp/koku-pii-{os.getpid()}.sock")
    server = EngineServer(eng, path)
    server.start()
    try:
        ticker = threading.Thread(target=lambda: eng.tick(idle_seconds=0.0))
        ticker.start()
        assert slow_pii.wait(timeout=10)
        started = time.monotonic()
        SocketClient(path).status(env_id)
        waited = time.monotonic() - started
        ticker.join(timeout=15)
        assert not ticker.is_alive()
        assert waited < 1.0, f"the request waited {waited:.2f} s for the PII models"
        eng.tick(idle_seconds=0.0)  # the request above deferred the pass; this one mines
        assert SocketClient(path).status(env_id)["assets"] == 3
        assert _SlowAnalyzer.builds == 1
    finally:
        server.close()
        path.unlink(missing_ok=True)
        eng.close()


def test_warm_loads_the_pii_models_only_when_an_environment_exists(
    tmp_path: Path, project: Path, slow_pii: threading.Event
) -> None:
    _SlowAnalyzer.seconds = 0.2
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=HashingEmbedder())
    try:
        eng.warm()
        assert _SlowAnalyzer.builds == 0, "an engine with no environment loaded the models"
        eng.setup(project, "finance", "internal")
        assert eng.warm() == 1
        assert _SlowAnalyzer.builds == 1
        eng.warm()
        assert _SlowAnalyzer.builds == 1
    finally:
        eng.close()


def test_pii_preload_builds_one_analyzer_across_threads(slow_pii: threading.Event) -> None:
    from koku.mining import pii  # noqa: PLC0415

    _SlowAnalyzer.seconds = 0.5  # long enough for the four threads to overlap
    results: list[bool] = []
    threads = [threading.Thread(target=lambda: results.append(pii.preload())) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert results == [True] * 4
    assert _SlowAnalyzer.builds == 1
    assert pii.entity_counts("Call me at 555-0100") == {}


def test_api_version_is_one_until_an_approved_rename() -> None:
    assert API_VERSION == 1
    assert client_module.API_VERSION == API_VERSION


# -- recall: warm-up, result cache and use counts -----------------------------------


class _LoadCounter(HashingEmbedder):
    """The hashing encoder with a ``load`` that counts, standing in for BGE-M3's weights."""

    loads = 0

    def load(self) -> None:
        type(self).loads += 1


def test_warm_loads_the_encoder_before_the_first_query(tmp_path: Path, project: Path) -> None:
    _LoadCounter.loads = 0
    eng = Engine(tmp_path / "data", MemoryKeyStore(), embedder=_LoadCounter())
    try:
        eng.warm()
        assert _LoadCounter.loads == 0  # no environment, nothing to warm
        eng.setup(project, "finance", "internal")
        eng.warm()
        assert _LoadCounter.loads == 1
    finally:
        eng.close()


def test_the_encoder_cache_loads_one_model_across_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    from koku.mining import embedder_bge  # noqa: PLC0415
    from koku.services.encoders import Encoders  # noqa: PLC0415

    made: list[int] = []

    def slow(name: str) -> HashingEmbedder:
        made.append(1)
        time.sleep(0.05)
        return HashingEmbedder()

    monkeypatch.setattr(embedder_bge, "load_encoder", slow)
    encoders = Encoders()
    threads = [threading.Thread(target=encoders.get) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(made) == 1


def test_a_repeated_question_is_answered_from_the_cache_until_memory_changes(
    engine: Engine, corpus: Corpus
) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env_id, "claude_code", enabled=True)
    engine.memory_cycle(env_id)
    question = "which package manager did we pick?"
    first = engine.memory_recall(env_id, question)
    first["nodes"].append({"id": "tampered"})  # type: ignore[union-attr]
    again = engine.memory_recall(env_id, question)
    assert {"id": "tampered"} not in again["nodes"]  # type: ignore[operator]
    stats = engine.memory_status(env_id)["recall"]
    assert stats["calls"] == 2  # type: ignore[index]
    assert stats["repeated"] == 1  # type: ignore[index]
    assert stats["tokens_delivered"] > 0  # type: ignore[index, operator]
    engine.handles.events.publish(env_id, "memory.cycled", (), {"turns": 1})  # memory changed
    engine.memory_recall(env_id, question)
    assert engine.memory_status(env_id)["recall"]["repeated"] == 1  # type: ignore[index]


def test_an_idle_cycle_publishes_nothing_and_dropping_a_source_empties_the_cache(
    engine: Engine, corpus: Corpus
) -> None:
    env_id = engine.setup(corpus.root, "general", "internal")
    engine.memory_sources(env_id, "claude_code", enabled=True)
    engine.memory_cycle(env_id)
    seq = engine.handles.events.last_seq
    engine.memory_cycle(env_id)  # nothing new: no event, so the cache stays warm
    assert engine.handles.events.last_seq == seq
    question = "which package manager did we pick?"
    engine.memory_recall(env_id, question)
    engine.memory_sources(env_id, "claude_code", enabled=False, forget=True)
    assert engine.handles.events.last_seq > seq
    with pytest.raises(EngineError):  # dropped and nothing opted in: not served from the cache
        engine.memory_recall(env_id, question)
