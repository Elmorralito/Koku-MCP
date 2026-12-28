"""The bar ``koku mine`` redraws while a pass is running.

``tqdm`` owns the line: it throttles redraws and clears the tail of the previous one.
The engine reports counts only. This module never prints a path.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from threading import Event
from typing import TextIO

from tqdm import tqdm

from koku.engine.client import Client
from koku.engine.errors import EngineError

#: How long one progress poll waits for the next file. The mine itself waits much longer.
_POLL_SECONDS = 0.25
#: Skip redraws closer together than this. A fast pass was painting every file on top of the last.
_MIN_INTERVAL = 0.3


class MineBar:
    """One tqdm bar positioned by the engine's ``done`` / ``total`` counts."""

    def __init__(
        self, out: TextIO, *, disable: bool | None = None, mininterval: float = _MIN_INTERVAL
    ) -> None:
        self._out = out
        self._disable = disable
        self._mininterval = mininterval
        self._bar: tqdm | None = None

    def update(self, counts: Mapping[str, object]) -> None:
        """Move the bar to ``done`` of ``total`` and show the mined, unchanged and failed counts."""
        done = _count(counts, "done")
        total = _count(counts, "total")
        if total <= 0:
            return
        if self._bar is None:
            self._bar = tqdm(
                total=total,
                initial=min(done, total),
                desc="mining",
                unit="file",
                file=self._out,
                ascii=True,
                leave=True,
                dynamic_ncols=False,
                mininterval=self._mininterval,
                disable=self._disable,
            )
        else:
            self._bar.total = total
            delta = min(done, total) - self._bar.n
            if delta:
                self._bar.update(delta)
        indexing = done >= total
        self._bar.set_description("indexing the search" if indexing else "mining", refresh=False)
        self._bar.set_postfix_str(
            f"mined {_count(counts, 'mined')}"
            f" unchanged {_count(counts, 'unchanged')}"
            f" failed {_count(counts, 'failed')}",
            refresh=False,
        )
        if indexing:
            self._bar.refresh()

    def close(self) -> None:
        """Leave the finished bar on screen and release it."""
        if self._bar is not None:
            self._bar.close()
            self._bar = None


def follow(client: Client, env_id: str, stop: Event, out: TextIO) -> None:
    """Redraw ``out`` until ``stop`` is set. An engine without this call is left quiet."""
    bar = MineBar(out)
    try:
        try:
            current = client.mine_progress(env_id, 0, 0.0)
        except EngineError:
            return
        after = _count(current, "generation")
        while not stop.is_set():
            try:
                body = client.mine_progress(env_id, after, _POLL_SECONDS)
            except EngineError:
                return
            generation = _count(body, "generation")
            if generation <= after or "done" not in body:
                continue
            after = generation
            bar.update(body)
    finally:
        bar.close()


def _count(counts: Mapping[str, object], key: str) -> int:
    value = counts.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


class StageProgress:
    """Counts-only stage notes and ``tqdm`` bars for CLI commands (never prints user text)."""

    def __init__(
        self,
        out: TextIO | None,
        *,
        disable: bool | None = None,
        mininterval: float = _MIN_INTERVAL,
    ) -> None:
        self._out = out
        self._disable = disable
        self._mininterval = mininterval

    def note(self, text: str) -> None:
        """Write one counts-only stage line to ``out`` (no-op when quiet)."""
        if self._out is None:
            return
        self._out.write(f"{text}\n")
        self._out.flush()

    def bar(
        self,
        desc: str,
        *,
        unit: str = "item",
    ) -> tuple[Callable[[int, int], None], Callable[[], None]]:
        """Return ``(on_progress, finish)`` backed by a single ``tqdm`` bar."""
        if self._out is None:
            return (lambda _done, _total: None, lambda: None)
        out = self._out
        holder: list[tqdm[object]] = []

        def tick(done: int, total: int) -> None:
            if total <= 0:
                return
            if not holder:
                holder.append(
                    tqdm(
                        total=total,
                        initial=min(done, total),
                        desc=desc,
                        unit=unit,
                        file=out,
                        ascii=True,
                        leave=True,
                        dynamic_ncols=False,
                        mininterval=self._mininterval,
                        disable=self._disable,
                    )
                )
                return
            bar = holder[0]
            bar.total = total
            delta = min(done, total) - bar.n
            if delta > 0:
                bar.update(delta)

        def finish() -> None:
            if holder:
                holder[0].close()
                holder.clear()

        return tick, finish

    def memory_cycle_callbacks(
        self,
    ) -> tuple[Callable[[str], None], Callable[[int, int], None], Callable[[], None]]:
        """Return ``(on_stage, on_embed_progress, finish)`` for ``memory_cycle()``."""
        if self._out is None:
            return (lambda _stage: None, lambda _done, _total: None, lambda: None)
        on_embed, finish_embed = self.bar("embedding", unit="node")
        labels = {
            "ingest": "koku: ingesting agent sessions...",
            "consolidate": "koku: consolidating episodes...",
            "link": "koku: linking episodes...",
            "pointers": "koku: extracting T0 pointers...",
            "embed": "koku: embedding memory nodes...",
            "decay": "koku: applying decay & retention...",
        }

        def on_stage(stage: str) -> None:
            if stage != "embed":
                finish_embed()
            label = labels.get(stage)
            if label:
                self.note(label)

        return on_stage, on_embed, finish_embed
