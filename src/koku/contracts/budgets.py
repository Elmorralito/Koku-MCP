"""Default token limits of a remote pointer pass (ADR-055).

One definition for the engine (``memory.settings``, ``pointers.generator.Budget``) and for the
pages that quote the limits to a person (``cli/demo_page``), which may not import the domain.
A project's ``pointers.budget_run`` / ``budget_day`` settings override these.
"""

from __future__ import annotations

REMOTE_RUN_TOKENS = 20_000
REMOTE_DAY_TOKENS = 200_000
