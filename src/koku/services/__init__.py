"""The service layer between the transports and the engine's modules (ADR-068).

One module per service, each a plain class built by constructor injection in the composition
root (``koku.engine.service.Engine``). Shared infrastructure: :mod:`.runtime` (writer, registry,
and per-vault locks, idle clock, dirty marks), :mod:`.handles` (registry, ref-counted open-file
LRU, watcher, event bus), :mod:`.encoders`, :mod:`.events`, :mod:`.policy`, and :mod:`.signals`
(unanswered recalls, ADR-069). :mod:`.local` adapts the services to the ``Client`` protocol for
in-process callers.

Import graph (a DAG, AST-checked by ``tests/test_services.py``)::

    environment, keys, remote, session, ingest, pointer, authz, plugins -> (infrastructure only)
    me             -> environment
    knowledge      -> session
    recall         -> me
    graph          -> me
    membrane       -> authz, plugins
    orchestration  -> authz
    connector_sync -> authz, plugins, membrane, orchestration
    scheduler      -> ingest, orchestration
"""
