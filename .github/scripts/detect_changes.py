"""Classify changed repository paths into targeted CI workloads.

Stdlib-only helper used by `.github/workflows/ci.yml` to skip irrelevant jobs
and narrow PR unit test runs to impacted modules while keeping `main` pushes,
scheduled runs, and high-impact changes comprehensive.

Usage:
    detect_changes.py --event pull_request --base origin/main --head HEAD
    detect_changes.py --event push --base <before> --head <sha>
    detect_changes.py --event schedule
    detect_changes.py --files docs/guide.md README.md
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

FULL_MATRIX: tuple[dict[str, str], ...] = (
    {"os": "ubuntu-latest", "python": "3.12"},
    {"os": "ubuntu-latest", "python": "3.13"},
    {"os": "ubuntu-latest", "python": "3.14"},
    {"os": "macos-latest", "python": "3.12"},
    {"os": "macos-latest", "python": "3.14"},
)

PR_MATRIX: tuple[dict[str, str], ...] = (
    {"os": "ubuntu-latest", "python": "3.14"},
)

FULL_EVENTS: frozenset[str] = frozenset({"push", "schedule", "workflow_dispatch"})

# Files that always trigger the full 5-cell matrix, full suite, and coverage gate.
FULL_MATRIX_EXACT: frozenset[str] = frozenset(
    {
        ".github/workflows/ci.yml",
        ".python-version",
        "poetry.lock",
        "poetry.toml",
        "pyproject.toml",
        "tests/test_cross_platform.py",
    }
)
FULL_MATRIX_PREFIXES: tuple[str, ...] = (
    "src/koku/security/",
    "src/koku/shim/",
    "src/koku/storage/",
)

# Shared core paths that require the full offline test suite (single OS/Python on PR).
FULL_SUITE_EXACT: frozenset[str] = frozenset(
    {
        "src/koku/__init__.py",
        "src/koku/brand.py",
        "src/koku/plugin.py",
        "tests/conftest.py",
        "tests/support.py",
    }
)
FULL_SUITE_PREFIXES: tuple[str, ...] = (
    "src/koku/contracts/",
    "src/koku/engine/",
    "src/koku/memory/",
    "src/koku/services/",
    "src/koku/sources/",
    "src/koku/vector/",
)

VERSION_FILES: frozenset[str] = frozenset(
    {
        ".github/scripts/release_version.py",
        ".github/workflows/ci.yml",
        "package.json",
        "pyproject.toml",
    }
)

# Mapping from src/koku/<subpackage>/ to the tests that import or enforce it.
# Derived from static imports across tests/ plus ADR-073 enforcement invariants.
MODULE_TESTS: dict[str, tuple[str, ...]] = {
    "cli": (
        "tests/security/test_policy.py",
        "tests/test_agent_demo.py",
        "tests/test_agent_inventory.py",
        "tests/test_engine.py",
        "tests/test_explore_surfaces.py",
        "tests/test_m4_cli_commands.py",
        "tests/test_m4_teaching_and_flight_deck.py",
        "tests/test_mine_progress.py",
        "tests/test_pointers.py",
        "tests/test_teach.py",
        "tests/test_teach_surfaces.py",
        "tests/test_watch_skills.py",
    ),
    "connectors": (
        "tests/test_m3_orchestration_and_connectors.py",
        "tests/test_refine_hardening.py",
    ),
    "eval": (
        "tests/test_eval.py",
    ),
    "graph": (
        "tests/test_graph.py",
        "tests/v1/test_engine.py",
    ),
    "mining": (
        "tests/security/test_policy.py",
        "tests/security/test_policy_matrix.py",
        "tests/test_agent_hooks.py",
        "tests/test_config_lists.py",
        "tests/test_engine.py",
        "tests/test_focus.py",
        "tests/test_mine_progress.py",
        "tests/test_pointers.py",
        "tests/test_services.py",
    ),
    "model": (
        "tests/security/test_policy.py",
        "tests/security/test_policy_matrix.py",
        "tests/test_config_lists.py",
        "tests/test_engine.py",
        "tests/test_m2_plugins_and_transport.py",
        "tests/test_teach.py",
        "tests/v1/test_engine.py",
    ),
    "pointers": (
        "tests/security/test_no_secret_leaks.py",
        "tests/test_eval.py",
        "tests/test_pointers.py",
        "tests/test_teach.py",
    ),
    "redact": (
        "tests/security/test_no_secret_leaks.py",
        "tests/security/test_policy.py",
        "tests/security/test_policy_matrix.py",
        "tests/test_eval.py",
        "tests/test_focus.py",
        "tests/test_m4_teaching_and_flight_deck.py",
        "tests/test_memory.py",
        "tests/test_redaction.py",
    ),
    "resolvers": (
        "tests/security/test_policy_matrix.py",
        "tests/test_agent_hooks.py",
        "tests/test_engine.py",
        "tests/test_m2_plugins_and_transport.py",
        "tests/test_m3_orchestration_and_connectors.py",
    ),
    "retrieval": (
        "tests/v1/test_engine.py",
    ),
    "ui_dist": (
        "tests/test_engine_surface.py",
        "tests/v1/test_surface.py",
    ),
}

SCRIPT_TESTS: dict[str, tuple[str, ...]] = {
    ".github/scripts/auto_tag.py": ("tests/test_auto_tag.py",),
    ".github/scripts/branch_sync_check.sh": ("tests/test_branch_sync_check.py",),
    ".github/scripts/detect_changes.py": ("tests/test_detect_changes.py",),
    ".github/scripts/release_version.py": ("tests/test_release_version.py",),
}

# Tests that connect to DuckDB or load the fts extension (or depend on tests/conftest.py).
DUCKDB_TESTS: frozenset[str] = frozenset(
    {
        "tests/test_eval.py",
        "tests/test_focus.py",
        "tests/test_m1_schema_v6.py",
        "tests/test_m1_wiring.py",
        "tests/test_m2_plugins_and_transport.py",
        "tests/test_m3_orchestration_and_connectors.py",
        "tests/test_m4_teaching_and_flight_deck.py",
        "tests/test_memory.py",
        "tests/test_pointers.py",
        "tests/test_refine_hardening.py",
        "tests/test_runtime_wiring.py",
        "tests/test_services.py",
        "tests/test_sources.py",
        "tests/test_spill_directory.py",
        "tests/v1/test_engine.py",
        "tests/v1/test_storage.py",
        "tests/v1/test_surface.py",
    }
)

# Paths that never require Python quality checks, unit tests, or launcher checks.
IGNORED_PREFIXES: tuple[str, ...] = (
    "docs/",
    "plans/",
    ".impeccable/",
    ".github/ISSUE_TEMPLATE/",
    ".github/PULL_REQUEST_TEMPLATE/",
    ".github/semgrep/",
    "plugin/",
    "rules/",
)
IGNORED_EXACT: frozenset[str] = frozenset(
    {
        ".gitignore",
        ".pre-commit-config.yaml",
        ".yamllint.yaml",
        "CODEOWNERS",
        "LICENSE",
    }
)


@dataclass(frozen=True)
class ChangePlan:
    """Resolved CI execution plan for a push, PR, or scheduled run."""

    reason: str
    run_quality: bool
    run_version_check: bool
    run_python_tests: bool
    full_matrix: bool
    full_suite: bool
    pytest_targets: tuple[str, ...]
    need_duckdb: bool
    run_launcher: bool

    @property
    def matrix_json(self) -> str:
        """Return the GitHub Actions matrix JSON for ``unittests-python``."""
        matrix = FULL_MATRIX if self.full_matrix else PR_MATRIX
        return json.dumps({"include": list(matrix)})

    def to_outputs(self) -> dict[str, str]:
        """Serialize plan fields as string outputs for ``$GITHUB_OUTPUT``."""
        return {
            "reason": self.reason,
            "run_quality": _bool(self.run_quality),
            "run_version_check": _bool(self.run_version_check),
            "run_python_tests": _bool(self.run_python_tests),
            "full_matrix": _bool(self.full_matrix),
            "full_suite": _bool(self.full_suite),
            "pytest_targets": " ".join(self.pytest_targets),
            "need_duckdb": _bool(self.need_duckdb),
            "run_launcher": _bool(self.run_launcher),
            "matrix_json": self.matrix_json,
        }


@dataclass
class _Accumulator:
    """Mutable classification state folded over changed paths."""

    run_quality: bool = False
    run_version_check: bool = False
    run_launcher: bool = False
    full_matrix: bool = False
    full_suite: bool = False
    selected_tests: set[str] = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _normalize(path: str) -> str:
    posix = PurePosixPath(path.strip().replace("\\", "/")).as_posix()
    while posix.startswith("./"):
        posix = posix[2:]
    return posix.lstrip("/")


def _is_doc_or_meta(path: str) -> bool:
    if path in IGNORED_EXACT or path.startswith(IGNORED_PREFIXES):
        return True
    if path in {"AGENTS.md", "CLAUDE.md"}:
        return False
    lower = path.lower()
    return lower.endswith((".md", ".mdx", ".rst", ".txt"))


def _is_other_workflow(path: str) -> bool:
    return path.startswith(".github/workflows/") and path != ".github/workflows/ci.yml"


def full_plan(reason: str) -> ChangePlan:
    """Return a plan that runs the full matrix, full suite, and all checks."""
    return ChangePlan(
        reason=reason,
        run_quality=True,
        run_version_check=True,
        run_python_tests=True,
        full_matrix=True,
        full_suite=True,
        pytest_targets=(),
        need_duckdb=True,
        run_launcher=True,
    )


def _needs_duckdb(targets: Sequence[str]) -> bool:
    return any(target in DUCKDB_TESTS or target in {"tests/v1", "tests/v1/"} for target in targets)


def _filter_existing(targets: set[str], repo_root: Path | None) -> tuple[str, ...]:
    if repo_root is None:
        return tuple(sorted(targets))
    existing = [t for t in targets if (repo_root / t).exists()]
    return tuple(sorted(existing))


def _classify_source_or_test(path: str, state: _Accumulator) -> None:
    if path in FULL_SUITE_EXACT or path.startswith(FULL_SUITE_PREFIXES):
        state.run_quality = True
        state.full_suite = True
        state.reasons.append(f"core:{path}")
        return

    if path.startswith("src/koku/"):
        state.run_quality = True
        parts = path.split("/")
        subpkg = parts[2] if len(parts) > 3 else ""
        if subpkg in MODULE_TESTS:
            state.selected_tests.update(MODULE_TESTS[subpkg])
            state.reasons.append(f"module:{subpkg}")
        else:
            state.full_suite = True
            state.reasons.append(f"unmapped-src:{path}")
        return

    if path.startswith("tests/"):
        state.run_quality = True
        if path.startswith("tests/fixtures/"):
            state.full_suite = True
            state.reasons.append(f"fixtures:{path}")
        elif path.startswith("tests/perf/"):
            # Perf tests are excluded by -m "not perf" in CI; just lint/typecheck.
            state.reasons.append(f"perf-test:{path}")
        elif path.endswith(".py") and Path(path).name.startswith("test_"):
            state.selected_tests.add(path)
            state.reasons.append(f"test:{path}")
        else:
            state.full_suite = True
            state.reasons.append(f"test-support:{path}")
        return

    # Any unknown file falls back to full suite so we never miss a real impact.
    state.run_quality = True
    state.full_suite = True
    state.reasons.append(f"unmapped:{path}")


def _classify_path(path: str, state: _Accumulator) -> None:
    if path in VERSION_FILES:
        state.run_version_check = True

    if path in FULL_MATRIX_EXACT or path.startswith(FULL_MATRIX_PREFIXES):
        state.run_quality = True
        state.full_matrix = True
        state.full_suite = True
        if path in {".github/workflows/ci.yml", "package.json"}:
            state.run_launcher = True
        state.reasons.append(f"high-impact:{path}")
        return

    if path in {"launcher/koku-mcp.mjs", "package.json"} or path.startswith("launcher/"):
        state.run_launcher = True
        if path == "package.json":
            state.run_version_check = True
            state.selected_tests.update({"tests/test_release_version.py", "tests/test_engine.py"})
        else:
            state.selected_tests.add("tests/test_multi_host_sources_and_launcher.py")
        state.reasons.append(f"launcher:{path}")
        return

    if path in {"AGENTS.md", "CLAUDE.md"} or path.startswith((".claude/", ".cursor/")):
        state.selected_tests.add("tests/test_agent_hooks.py")
        if path.endswith(".py"):
            state.run_quality = True
        state.reasons.append(f"agent-hooks:{path}")
        return

    if path.startswith(".github/scripts/"):
        state.run_quality = True
        targets = SCRIPT_TESTS.get(path, tuple(sorted(set().union(*SCRIPT_TESTS.values()))))
        state.selected_tests.update(targets)
        state.reasons.append(f"ci-script:{path}")
        return

    if _is_doc_or_meta(path) or _is_other_workflow(path):
        return

    _classify_source_or_test(path, state)


def classify_changes(
    files: Sequence[str],
    event: str = "pull_request",
    repo_root: Path | None = None,
) -> ChangePlan:
    """Classify changed repository paths into a targeted ``ChangePlan``."""
    if event in FULL_EVENTS:
        return full_plan(f"event={event}")

    normalized = [_normalize(f) for f in files if f and f.strip()]
    if not normalized:
        return full_plan("no changed files detected; falling back to full CI")

    state = _Accumulator()
    for path in normalized:
        _classify_path(path, state)

    reason = ", ".join(sorted(set(state.reasons)))[:200]
    if state.full_suite:
        return ChangePlan(
            reason=reason or "full-suite",
            run_quality=True,
            run_version_check=state.run_version_check,
            run_python_tests=True,
            full_matrix=state.full_matrix,
            full_suite=True,
            pytest_targets=(),
            need_duckdb=True,
            run_launcher=state.run_launcher,
        )

    existing_targets = _filter_existing(state.selected_tests, repo_root)
    run_python_tests = bool(existing_targets)
    if not any((state.run_quality, state.run_version_check, run_python_tests, state.run_launcher)):
        reason = "docs/meta/other-workflow only — no CI workloads needed"

    return ChangePlan(
        reason=reason,
        run_quality=state.run_quality,
        run_version_check=state.run_version_check,
        run_python_tests=run_python_tests,
        full_matrix=False,
        full_suite=False,
        pytest_targets=existing_targets,
        need_duckdb=_needs_duckdb(existing_targets),
        run_launcher=state.run_launcher,
    )


def git_changed_files(base: str, head: str, repo_root: Path) -> list[str]:
    """Return paths changed between ``base`` and ``head`` via ``git diff``."""
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git executable not found on PATH")
    result = subprocess.run(  # noqa: S603
        [git, "diff", "--name-only", f"{base}...{head}"],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _write_github_output(outputs: dict[str, str], output_path: str | None) -> None:
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as fh:
        for key, value in outputs.items():
            fh.write(f"{key}={value}\n")


def _write_summary(plan: ChangePlan, file_count: int, summary_path: str | None) -> None:
    if not summary_path:
        return
    targets = "full suite (--cov)" if plan.full_suite else (
        " ".join(plan.pytest_targets) if plan.pytest_targets else "none"
    )
    lines = [
        "### CI Change Detection",
        "",
        f"- **Files changed**: {file_count}",
        f"- **Reason**: {plan.reason}",
        f"- **Quality (ruff/mypy/build)**: `{_bool(plan.run_quality)}`",
        f"- **Version parity check**: `{_bool(plan.run_version_check)}`",
        f"- **Python tests**: `{_bool(plan.run_python_tests)}` ({targets})",
        f"- **Full 5-cell matrix**: `{_bool(plan.full_matrix)}`",
        f"- **DuckDB fts install**: `{_bool(plan.need_duckdb)}`",
        f"- **Launcher check**: `{_bool(plan.run_launcher)}`",
        "",
    ]
    with open(summary_path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def main(argv: Sequence[str] | None = None, repo_root: Path | None = None) -> int:
    """CLI entry point for classifying changed paths and writing CI outputs."""
    parser = argparse.ArgumentParser(description="Classify changed files for CI.")
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_NAME", "pull_request"))
    parser.add_argument("--base", default=None, help="Git base ref or SHA for diff.")
    parser.add_argument("--head", default="HEAD", help="Git head ref or SHA for diff.")
    parser.add_argument("--files", nargs="*", default=None, help="Explicit changed file list.")
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))
    parser.add_argument("--github-summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    args = parser.parse_args(argv)

    root = repo_root or Path(__file__).resolve().parents[2]
    files: list[str]
    if args.event in FULL_EVENTS:
        files = []
        plan = full_plan(f"event={args.event}")
    elif args.files is not None:
        files = list(args.files)
        plan = classify_changes(files, event=args.event, repo_root=root)
    elif args.base:
        try:
            files = git_changed_files(args.base, args.head, root)
        except subprocess.CalledProcessError as exc:
            print(f"warning: git diff failed ({exc}); falling back to full CI", file=sys.stderr)
            files = []
            plan = full_plan("git diff failed; falling back to full CI")
        else:
            plan = classify_changes(files, event=args.event, repo_root=root)
    else:
        files = []
        plan = full_plan("no --base or --files provided; falling back to full CI")

    outputs = plan.to_outputs()
    _write_github_output(outputs, args.github_output)
    _write_summary(plan, len(files), args.github_summary)
    print(json.dumps(outputs, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
