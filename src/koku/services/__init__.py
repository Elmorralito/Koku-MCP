"""The service layer between the transports and the engine's modules (ADR-068).

One module per service, each a plain class built by constructor injection in the composition
root (``koku.engine.service.Engine``). Shared infrastructure: :mod:`.runtime` (the one lock,
the idle clock, dirty marks), :mod:`.handles` (registry, open files, blobs), :mod:`.encoders`,
:mod:`.events`, :mod:`.policy` and :mod:`.signals` (unanswered recalls, ADR-069).
:mod:`.local` adapts the services to the ``Client`` protocol for in-process callers.

Import graph (a DAG, checked by ``tests/test_services.py``)::

    environment, keys, preserve, remote        → (infrastructure only)
    me        → environment
    session   → policy
    knowledge → session, policy, encoders, signals
    recall    → me, encoders, signals
    graph     → me
    ingest    → encoders
    pointer   → policy
    scheduler → ingest
"""
