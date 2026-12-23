"""Pull remote objects into an environment and re-check them by change signal (ADR-051).

``pull`` reads one object through its connector and mines the text as markdown, so a Jira
issue or a Confluence page answers ``define`` and ``why`` like a file does. The asset keeps the
last change signal in its resolver. ``recheck`` asks each *distinct* object for its signal once
(however many statements it holds), compares it with the stored one, and spends no model token:

* the same signal: the statements are verified now;
* another signal: the statements are marked stale, and ``pull_changed`` re-reads them;
* a connector that cannot answer: the statements are marked unreachable, never stale, and
  come back on the next answer that matches.

Sensitivity handling: remote text is user content. It is mined in memory and not logged.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from koku.engine.ingest import relink_asset
from koku.graph.code_refs import link_references_to
from koku.mining.markdown import mine_markdown, persist_markdown_mine
from koku.mining.pii import raise_label
from koku.model.enums import Sensitivity, StatementStatus
from koku.model.records import Asset, Resolver
from koku.resolvers.adapter import Adapter, RemoteError
from koku.resolvers.spec import Anchor, parse_anchor
from koku.security.trust import refresh_trust
from koku.storage.environment import EnvironmentFile
from koku.storage.repos import AssetRepo, StatementRepo

METHOD = "remote"
_LEVEL = 1  # verified_level of a statement whose source answered with the same signal


@dataclass(frozen=True, slots=True)
class RecheckReport:
    """What one recheck did. ``calls`` is what G4 compares with ``objects`` (the signals)."""

    objects: int = 0
    calls: int = 0
    unchanged: int = 0
    changed: int = 0
    unreachable: int = 0
    pulled: int = 0

    def to_dict(self) -> dict[str, int]:
        """JSON-ready counts."""
        return dataclasses.asdict(self)


def pull(
    env: EnvironmentFile,
    adapter: Adapter,
    anchor: Anchor,
    *,
    domain: str,
    sensitivity: Sensitivity,
    when: datetime,
) -> int:
    """Read ``anchor`` and mine it. Returns its statement count; ``RemoteError`` if unreadable."""
    signal, text = adapter.replay(anchor)
    uri = anchor.key
    level = raise_label(text, sensitivity, "en-US")
    mine = mine_markdown(text, uri=uri, domain=domain, sensitivity=level, extracted_at=when)
    persist_markdown_mine(env, mine)
    resolver = Resolver(
        method=METHOD,
        params={"scheme": anchor.scheme, "signal": signal},
        change_signal=signal,
        replayable=True,
        volatility="high",
    )
    AssetRepo(env).upsert_asset(dataclasses.replace(mine.asset, resolver=resolver))
    count = len(relink_asset(env, uri))
    link_references_to(env, uri)
    return count


def recheck(
    env: EnvironmentFile,
    adapters: Mapping[str, Adapter],
    *,
    when: datetime,
    pull_changed: bool = False,
) -> RecheckReport:
    """Re-check every remote asset whose scheme has an adapter."""
    grouped: dict[str, list[Asset]] = {}
    anchors: dict[str, Anchor] = {}
    for asset in AssetRepo(env).list_assets():
        anchor = parse_anchor(asset.uri)
        if anchor is None or anchor.scheme not in adapters or asset.resolver.method != METHOD:
            continue
        grouped.setdefault(anchor.key, []).append(asset)
        anchors[anchor.key] = anchor
    unchanged = changed = unreachable = pulled = 0
    for key, assets in grouped.items():
        anchor = anchors[key]
        adapter = adapters[anchor.scheme]
        try:
            signal = adapter.change_signal(anchor)
        except RemoteError:
            unreachable += 1
            _mark(env, assets, {StatementStatus.ACTIVE, StatementStatus.STALE}, _UNREACHABLE)
            continue
        if all(signal == asset.resolver.params.get("signal") for asset in assets):
            unchanged += 1
            _verify(env, assets, when)
            continue
        changed += 1
        _mark(env, assets, {StatementStatus.ACTIVE, StatementStatus.UNREACHABLE}, _STALE)
        if pull_changed and _repull(env, adapter, anchor, assets[0], when):
            pulled += 1
    calls = sum(adapter.api_calls_used for adapter in adapters.values())
    return RecheckReport(len(grouped), calls, unchanged, changed, unreachable, pulled)


_STALE = StatementStatus.STALE
_UNREACHABLE = StatementStatus.UNREACHABLE


def _repull(
    env: EnvironmentFile, adapter: Adapter, anchor: Anchor, asset: Asset, when: datetime
) -> bool:
    try:
        pull(
            env,
            adapter,
            anchor,
            domain=asset.domain,
            sensitivity=asset.sensitivity,
            when=when,
        )
    except RemoteError:
        return False
    return True


def _mark(
    env: EnvironmentFile,
    assets: list[Asset],
    from_status: set[StatementStatus],
    to_status: StatementStatus,
) -> None:
    statement_repo = StatementRepo(env)
    moved: list[str] = []
    for asset in assets:
        for statement in statement_repo.statements_for_asset(asset.id):
            if statement.status in from_status:
                statement_repo.set_status(statement.id, to_status)
                moved.append(statement.id)
    if moved:
        refresh_trust(env, moved)


def _verify(env: EnvironmentFile, assets: list[Asset], when: datetime) -> None:
    """The source answered with the signal we hold: its statements are verified now."""
    statement_repo = StatementRepo(env)
    back: list[str] = []
    for asset in assets:
        for statement in statement_repo.statements_for_asset(asset.id):
            if statement.status in {StatementStatus.UNREACHABLE, StatementStatus.STALE}:
                statement_repo.set_status(statement.id, StatementStatus.ACTIVE)
                back.append(statement.id)
            if statement.status in {
                StatementStatus.ACTIVE,
                StatementStatus.UNREACHABLE,
                StatementStatus.STALE,
            }:
                level = max(statement.verified_level, _LEVEL)
                statement_repo.replace_statement(
                    dataclasses.replace(
                        statement,
                        status=StatementStatus.ACTIVE,
                        verified_at=when,
                        verified_level=level,
                    )
                )
    if back:
        refresh_trust(env, back, restore=True)
