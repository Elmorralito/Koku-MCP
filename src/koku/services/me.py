"""The Me node: facts about the user, in a sealed environment of their own (ADR-048).

Opt-in: nothing creates it but :meth:`MeService.init`. It publishes no events, because it is
sealed.

Sensitivity handling: facts are personal data. They are stored encrypted, returned only to the
CLI or to a query that names ``me``, and never logged.
"""

from __future__ import annotations

from datetime import UTC, datetime

from koku.engine import me
from koku.engine.errors import EngineError
from koku.engine.registry import EnvironmentRecord
from koku.security import policy
from koku.services.base import Service, interactive, locked
from koku.services.environment import EnvironmentService
from koku.services.handles import EnvironmentHandles
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile


class MeService(Service):
    """Create, add to, list, forget from and wipe the Me node."""

    def __init__(
        self, rt: Runtime, handles: EnvironmentHandles, environment: EnvironmentService
    ) -> None:
        super().__init__(rt, handles)
        self._environment = environment

    def record(self) -> EnvironmentRecord | None:
        """The Me environment's registry record, or None before :meth:`init`."""
        return self.handles.registry.find_root(str(me.root_in(self.handles.data_dir).resolve()))

    def with_me(self, env_id: str, body: dict[str, object], *, asked: bool) -> dict[str, object]:
        """Add the Me node to a pack when asked for by name; otherwise note that it exists."""
        record = self.record()
        if record is None or record.env_id == env_id:
            return body
        withheld = body.get("withheld")
        if not policy.recallable("sealed", scopes=frozenset({me.NAME}) if asked else frozenset()):
            if isinstance(withheld, dict):
                sealed = withheld.get("sealed_not_searched")
                withheld["sealed_not_searched"] = [
                    *(sealed if isinstance(sealed, list) else []),
                    me.NAME,
                ]
            return body
        listed = self.handles.with_env(record.env_id, me.facts)
        body["me"] = [{"id": item.id, "text": item.text} for item in listed]
        return body

    @locked
    def init(self) -> dict[str, object]:
        """Create the Me environment, once. Opt-in: nothing else creates it (ADR-048)."""
        root = me.root_in(self.handles.data_dir)
        root.mkdir(parents=True, exist_ok=True)
        return {"env_id": self._environment.register(root, me.DOMAIN, me.LEVEL.value)["env_id"]}

    @interactive
    @locked
    def add(self, text: str) -> dict[str, object]:
        """Store a fact about the user.

        ``CTX-ME-090`` before ``init``; ``CTX-REC-030`` when the text is empty, too long,
        credential-shaped, or the node already holds 50 facts.
        """
        record = self.record()
        if record is None:
            raise EngineError("CTX-ME-090")
        now = datetime.now(tz=UTC)

        def write(env: EnvironmentFile) -> dict[str, object]:
            statement = me.add_fact(env, text, now)
            if statement is None:
                raise EngineError("CTX-REC-030")
            return {"id": statement.id}

        return self.handles.with_env(record.env_id, write)

    @interactive
    @locked
    def facts(self) -> dict[str, object]:
        """Whether the Me node exists and its facts (content; do not log)."""
        record = self.record()
        if record is None:
            return {"enabled": False, "facts": []}
        listed = self.handles.with_env(record.env_id, me.facts)
        return {"enabled": True, "facts": [{"id": item.id, "text": item.text} for item in listed]}

    @interactive
    @locked
    def forget(self, statement_id: str) -> dict[str, object]:
        """Stop serving one fact. ``CTX-ME-090`` before init, ``CTX-QRY-001`` for an unknown id."""
        record = self.record()
        if record is None:
            raise EngineError("CTX-ME-090")
        if not self.handles.with_env(record.env_id, lambda env: me.forget(env, statement_id)):
            raise EngineError("CTX-QRY-001")
        return {"forgotten": statement_id}

    @locked
    def wipe(self) -> dict[str, object]:
        """Delete the Me environment and its key. Nothing is left to recover."""
        record = self.record()
        if record is None:
            return {"wiped": False}
        self._environment.purge(record.env_id)
        return {"wiped": True}
