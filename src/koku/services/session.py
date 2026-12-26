"""Session continuity for the hooks: session items, the compaction card and context pushes.

``record(scope="session")`` keeps pinned items, decisions and open items for the card
(:mod:`koku.engine.session`); ``PreToolUse`` and ``UserPromptSubmit`` push ``modify`` context
before an edit (ADR-046).

Sensitivity handling: items, cards and pushed text are user content. They are stored encrypted
or returned to the hook, and never logged. Events carry counts only.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from koku.engine import push
from koku.engine import session as sessions
from koku.engine.errors import EngineError
from koku.engine.recording import rejected
from koku.memory.store import MemoryStore
from koku.memory.text import estimate_tokens
from koku.retrieval.plans import QueryError, run_plan
from koku.services.base import Service, interactive, locked
from koku.services.handles import EnvironmentHandles
from koku.services.policy import PolicyService
from koku.services.runtime import Runtime
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, SessionRepo


class SessionService(Service):
    """Session items, the compaction card and hook pushes."""

    def __init__(self, rt: Runtime, handles: EnvironmentHandles, policy: PolicyService) -> None:
        #: Push (hooks) since the engine started: calls, deliveries, statements, tokens. Counts.
        self.stats: Counter[str] = Counter()
        super().__init__(rt, handles)
        self._policy = policy

    def record_item(self, env_id: str, text: str, kind: str, token: str) -> dict[str, object]:
        """Keep a pinned item, decision or open item for the card. Called under the lock."""
        text = " ".join(text.split())
        if kind not in sessions.KINDS or not text or len(text) > sessions.MAX_TEXT:
            raise EngineError("CTX-QRY-002")
        if not self._policy.may_store(text):
            return rejected("secret_like")
        row = sessions.SHIM_PREFIX + (token or "default")
        now = datetime.now(tz=UTC)

        def write(env: EnvironmentFile) -> dict[str, object]:
            session_repo = SessionRepo(env)
            items = session_repo.session_items(row)
            item = sessions.item_id(kind, text)
            if item not in {entry["id"] for entry in items}:
                if len(items) >= sessions.MAX_ITEMS:
                    raise EngineError("CTX-QRY-002")
                items.append({"id": item, "kind": kind, "text": text, "at": now.isoformat()})
                session_repo.put_session_items(row, env_id, items, now)
            return {"result_type": "stored", "id": item, "scope": "session"}

        return self.handles.with_env(env_id, write)

    @interactive
    @locked
    def items(self, env_id: str) -> dict[str, object]:
        """The session items recorded recently by any shim: ``id``, ``kind`` and ``text``.

        ``PreCompact`` filters them against its transcript and claims the ones that match.
        """
        since = datetime.now(tz=UTC) - sessions.TTL

        def read(env: EnvironmentFile) -> dict[str, object]:
            rows = SessionRepo(env).recent_sessions(sessions.SHIM_PREFIX, since)
            found = [item for _row, items in reversed(rows) for item in items]
            return {"items": found}

        return self.handles.with_env(env_id, read)

    @interactive
    @locked
    def save(self, env_id: str, session_id: str, item_ids: Sequence[str]) -> dict[str, object]:
        """Claim ``item_ids`` for a host session. Returns how many items the session now has."""
        if not session_id:
            raise EngineError("CTX-QRY-002")
        now = datetime.now(tz=UTC)

        def write(env: EnvironmentFile) -> dict[str, object]:
            session_repo = SessionRepo(env)
            wanted = set(item_ids)
            mine = session_repo.session_items(sessions.HOOK_PREFIX + session_id)
            have = {entry["id"] for entry in mine}
            for _row, items in reversed(
                session_repo.recent_sessions(sessions.SHIM_PREFIX, now - sessions.TTL)
            ):
                for item in items:
                    if item["id"] in wanted and item["id"] not in have:
                        mine.append(item)
                        have.add(item["id"])
            session_repo.put_session_items(sessions.HOOK_PREFIX + session_id, env_id, mine, now)
            session_repo.drop_sessions_before(now - sessions.TTL)
            self.handles.publish(env_id, "session.saved", counts={"items": len(mine)}, env=env)
            return {"saved": len(mine)}

        return self.handles.with_env(env_id, write)

    @interactive
    @locked
    def start(self, env_id: str, session_id: str, source: str) -> dict[str, object]:
        """The card to re-inject when a session resumes or restarts after compaction.

        A host may start the compacted session under a new id, so when ``session_id`` has no
        items the most recently saved host session of this environment is used.
        """
        if source not in {"compact", "resume"}:
            return {"card": ""}
        since = datetime.now(tz=UTC) - sessions.TTL

        def read(env: EnvironmentFile) -> dict[str, object]:
            session_repo = SessionRepo(env)
            if session_id and source == "compact":
                # What was pushed went with the discarded turns; the files touched stay (ADR-046).
                pushed, files = session_repo.session_delivery(push.PREFIX + session_id)
                if pushed:
                    session_repo.put_session_delivery(
                        push.PREFIX + session_id, env_id, [], files, datetime.now(tz=UTC)
                    )
            items = (
                session_repo.session_items(sessions.HOOK_PREFIX + session_id) if session_id else []
            )
            if not items:
                latest = session_repo.recent_sessions(sessions.HOOK_PREFIX, since)
                items = next((found for _row, found in latest if found), [])
            return {"card": sessions.render_card(items)}

        return self.handles.with_env(env_id, read)

    @interactive
    @locked
    def push_context(
        self, env_id: str, session_id: str, paths: Sequence[str], *, touch: bool = True
    ) -> dict[str, object]:
        """The ``modify`` context to push before ``paths`` change in host session ``session_id``.

        Statements already pushed in this session are listed as "already in context" and not
        sent again; a call with nothing new returns an empty ``text``. ``touch`` records the
        paths as edited now, for the ``UserPromptSubmit`` fallback. Returns ``text`` (content)
        and the ids it delivered; an unknown file or any plan error gives an empty ``text``.
        """
        if not session_id:
            raise EngineError("CTX-QRY-002")
        row = push.PREFIX + session_id
        now = datetime.now(tz=UTC)

        def write(env: EnvironmentFile) -> dict[str, object]:
            session_repo = SessionRepo(env)
            delivered, files = session_repo.session_delivery(row)
            seen = set(delivered)
            parts: list[str] = []
            sent: list[str] = []
            for path in dict.fromkeys(_resolved(item) for item in paths):
                if touch:
                    files[path] = now.isoformat()
                try:
                    pack = run_plan(
                        env, "modify", {"anchor": path}, max_tokens=push.BUDGET
                    ).to_dict()
                except QueryError:
                    continue
                text, ids = push.render(path, pack, seen)
                if text:
                    parts.append(text)
                    sent.extend(ids)
                    seen.update(ids)
            if len(files) > push.MAX_TRACKED:
                files = dict(sorted(files.items(), key=lambda item: item[1])[-push.MAX_TRACKED :])
            session_repo.put_session_delivery(row, env_id, sorted(seen), files, now)
            text = "\n\n".join(parts)
            self.stats["calls"] += 1
            if text:
                self.stats["deliveries"] += 1
                self.stats["statements"] += len(sent)
                self.stats["tokens_delivered"] += estimate_tokens(text)
            return {"text": text, "ids": sent}

        return self.handles.with_env(env_id, write)

    @interactive
    @locked
    def push_for_prompt(self, env_id: str, session_id: str, prompt: str) -> dict[str, object]:
        """The ``UserPromptSubmit`` fallback: context for files the prompt names or edited lately.

        Up to three files: those named in ``prompt`` that are stored assets first, then files
        edited in the last ten minutes. The delivered set is the one ``push_context`` keeps, so a
        host that honours ``PreToolUse`` context is not sent the same statements twice.
        """
        if not session_id:
            raise EngineError("CTX-QRY-002")
        now = datetime.now(tz=UTC)

        def known(env: EnvironmentFile) -> list[str]:
            named = [
                word
                for word in push.paths_in(prompt)
                if AssetRepo(env).find_asset_by_uri(word.split("#")[0])
            ]
            recent = push.recent_files(
                SessionRepo(env).session_delivery(push.PREFIX + session_id)[1], now
            )
            return list(dict.fromkeys([*named, *recent]))[: push.MAX_FILES]

        wanted = self.handles.with_env(env_id, known)
        file_result = (
            self.push_context(env_id, session_id, wanted, touch=False)
            if wanted
            else {"text": "", "ids": []}
        )
        prewarm_text, prewarm_ids = self._prewarm_prompt(env_id, session_id, prompt, now)
        base_text = str(file_result.get("text") or "")
        base_ids_raw = file_result.get("ids")
        base_ids = [str(i) for i in base_ids_raw] if isinstance(base_ids_raw, list) else []
        if not prewarm_text:
            return {"text": base_text, "ids": base_ids}
        combined = f"{base_text}\n\n{prewarm_text}" if base_text else prewarm_text
        return {"text": combined, "ids": [*base_ids, *prewarm_ids]}

    def _prewarm_prompt(
        self, env_id: str, session_id: str, prompt: str, now: datetime
    ) -> tuple[str, list[str]]:
        """Run deterministic push.py v2 pre-warming when the environment has Context Cards."""
        rec = self.handles.registry.get(env_id)
        root = Path(rec.root) if rec is not None else Path.cwd()
        row = push.PREFIX + session_id

        def _load_cards(
            env: EnvironmentFile,
        ) -> tuple[list[dict[str, object]], set[str], dict[str, str]]:
            cards = MemoryStore(env).context_cards()
            if not cards:
                return [], set(), {}
            delivered, files = SessionRepo(env).session_delivery(row)
            return cards, set(delivered), files

        cards, seen, files = self.handles.with_env(env_id, _load_cards)
        if not cards:
            return "", []
        signals = push.sense_workspace_signals(root, prompt)
        card_entries = [{**c, "urn": f"{env_id}:{c['card_id']}"} for c in cards]
        text, new_urns, _already = push.render_prewarm(
            signals=signals,
            cards=card_entries,
            items=[],
            delivered_urns=seen,
            token_cap=push.PREWARM_TOKEN_CAP,
        )
        if text and new_urns:
            seen.update(new_urns)
            self.handles.with_env(
                env_id,
                lambda env: SessionRepo(env).put_session_delivery(
                    row, env_id, sorted(seen), files, now
                ),
            )
        return text, new_urns


def _resolved(path: str) -> str:
    """An absolute path as the engine stored it (symlinks resolved); anything else unchanged."""
    return Path(path).resolve().as_posix() if Path(path).is_absolute() else path
