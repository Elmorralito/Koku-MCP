"""The pointer generator, run on demand from the CLI (ADR-055).

T0 runs locally. A T3a tier calls a model only through the three CLIs (ADR-066), only for
``public`` and ``internal`` episodes, and only when the user passed ``--remote``; the remote
gate (``PolicyService.authorize_remote``) audits every decision.

Sensitivity handling: episodes are redacted before any model sees them
(``PolicyService.redactor``). Results and events carry counts and tokens only.
"""

from __future__ import annotations

from pathlib import Path

from koku.contracts import counts_of
from koku.engine import brain
from koku.services.base import Service, locked
from koku.services.handles import EnvironmentHandles
from koku.services.policy import PolicyService
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile


class PointerService(Service):
    """Run the pointer generator over one environment's memory."""

    def __init__(self, rt: Runtime, handles: EnvironmentHandles, policy: PolicyService) -> None:
        super().__init__(rt, handles)
        self._policy = policy

    @locked
    def run(self, env_id: str, max_tokens: int = 0, *, remote: bool = False) -> dict[str, object]:
        """Run the pointer generator now. Counts and tokens only.

        ``remote`` lets a T3a tier call Haiku for ``public``/``internal`` episodes; only the
        user's explicit ``koku pointers run --remote`` sets it (ADR-055 amendment).
        """
        record = self.handles.require(env_id)
        root = Path(record.root)
        settings = brain.memory_settings(root)
        model_for = None
        if settings.tier != "T0":
            from koku.mining.pointer_model import model_for as bind  # noqa: PLC0415

            audit = self.handles.data_dir / "audit" / "remote.jsonl"
            model_for = bind(settings, audit, remote=remote)

        def work(env: EnvironmentFile) -> dict[str, object]:
            from koku.memory.store import MemoryStore  # noqa: PLC0415
            from koku.pointers.generator import Budget, run  # noqa: PLC0415

            budget = Budget(run=max_tokens or settings.budget_run, day=settings.budget_day)
            redactor = self._policy.redactor()
            report = run(MemoryStore(env), redactor=redactor, model_for=model_for, budget=budget)
            body = report.as_dict()
            self.handles.publish(env_id, "pointers.generated", counts=counts_of(body), env=env)
            return body

        return self.handles.with_env(env_id, work)
