"""``koku eval --live``: recall on your own sessions, local-only (ADR-062, docs/v2/07).

The eval module is imported inside the command so that ``koku engine`` keeps its cold-start
path. Output is aggregate numbers only; question and answer text stay in the private folder.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def add_eval_arguments(evaluation: argparse.ArgumentParser) -> None:
    """Add the ``eval`` options to ``evaluation``."""
    evaluation.add_argument(
        "--live",
        action="store_true",
        help=(
            "recall on your own Claude Code, Cursor, Gemini CLI, and Antigravity sessions;"
            " local-only (ADR-062)"
        ),
    )
    evaluation.add_argument("--sessions", type=int, default=40)
    evaluation.add_argument("--questions", type=int, default=60)
    evaluation.add_argument(
        "--encoder", action="append", default=None, choices=["hash", "onnx", "bge-m3"]
    )
    evaluation.add_argument("--k", type=int, action="append", default=None)
    evaluation.add_argument("--out", default=None, help="root for .koku/heldout/private/live")
    evaluation.add_argument(
        "--root", default=None, help="the project whose sessions to use (default: cwd)"
    )
    evaluation.add_argument(
        "--all-projects", action="store_true", help="every project below the home folder"
    )
    evaluation.add_argument(
        "--holdout", type=float, default=0.15, help="share of sessions kept out of memory"
    )
    evaluation.add_argument("--budget", type=int, default=1200, help="recall budget")
    evaluation.add_argument("--seed", type=int, default=7)
    evaluation.add_argument(
        "--questions-file", default=None, help="score a frozen (or hand-edited) set"
    )
    evaluation.add_argument(
        "--freeze", action="store_true", help="keep this question set as frozen.jsonl"
    )
    evaluation.add_argument(
        "--labels", default=None, help="a labelled pointers_to_label.jsonl to score"
    )
    evaluation.add_argument(
        "--quiet", "-q", action="store_true", help="suppress stage notes and progress bars"
    )
    evaluation.add_argument(
        "--rerank",
        action="store_true",
        help="apply local FlashRank cross-encoder reranking (`pip install flashrank`)",
    )


def run_eval(parsed: argparse.Namespace) -> int:
    """Run the live eval and print its aggregate metrics."""
    if not parsed.live:
        sys.stderr.write("usage: koku eval --live [options]  (see docs/v2/07-evaluation.md)\n")
        return 2
    from koku.eval.live import render, run_live  # noqa: PLC0415

    report, out_dir = run_live(
        root=Path(parsed.root) if parsed.root else None,
        all_projects=parsed.all_projects,
        sessions=max(1, parsed.sessions),
        questions=max(1, parsed.questions),
        holdout=min(0.5, max(0.0, parsed.holdout)),
        ks=tuple(parsed.k or (1, 5, 10)),
        encoders=tuple(parsed.encoder or ("hash",)),
        out_root=Path(parsed.out) if parsed.out else None,
        seed=parsed.seed,
        budget=max(200, parsed.budget),
        questions_file=Path(parsed.questions_file) if parsed.questions_file else None,
        freeze=parsed.freeze,
        labels_file=Path(parsed.labels) if parsed.labels else None,
        progress=None if parsed.quiet else sys.stderr,
        rerank=parsed.rerank,
    )
    sys.stdout.write(render(report))
    sys.stdout.write(f"private outputs (never commit): {out_dir}\n")
    return 0
