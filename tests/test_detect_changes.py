"""Tests for the CI change classifier (.github/scripts/detect_changes.py)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "detect_changes", REPO / ".github" / "scripts" / "detect_changes.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
dc = importlib.util.module_from_spec(_SPEC)
sys.modules["detect_changes"] = dc
_SPEC.loader.exec_module(dc)


@pytest.mark.parametrize(
    "files",
    [
        ["docs/architecture.md"],
        ["README.md", "CHANGELOG.md", "CONTRIBUTING.md"],
        ["plans/next.yaml"],
        [".github/workflows/gitleaks.yml"],
        [".github/workflows/bash-security.yml"],
        [".yamllint.yaml", ".pre-commit-config.yaml"],
        ["plugin/skills/demo/SKILL.md"],
    ],
)
def test_docs_and_meta_only_skip_all_ci_workloads(files: list[str]) -> None:
    plan = dc.classify_changes(files, event="pull_request", repo_root=REPO)
    assert plan.run_quality is False
    assert plan.run_version_check is False
    assert plan.run_python_tests is False
    assert plan.full_matrix is False
    assert plan.full_suite is False
    assert plan.pytest_targets == ()
    assert plan.need_duckdb is False
    assert plan.run_launcher is False


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
def test_full_events_run_everything(event: str) -> None:
    plan = dc.classify_changes(["docs/only.md"], event=event, repo_root=REPO)
    assert plan.run_quality is True
    assert plan.run_version_check is True
    assert plan.run_python_tests is True
    assert plan.full_matrix is True
    assert plan.full_suite is True
    assert plan.need_duckdb is True
    assert plan.run_launcher is True
    matrix = json.loads(plan.matrix_json)
    assert len(matrix["include"]) == 5


def test_launcher_only_runs_launcher_check_and_launcher_test() -> None:
    plan = dc.classify_changes(["launcher/koku-mcp.mjs"], event="pull_request", repo_root=REPO)
    assert plan.run_launcher is True
    assert plan.run_quality is False
    assert plan.run_python_tests is True
    assert plan.full_suite is False
    assert plan.pytest_targets == ("tests/test_multi_host_sources_and_launcher.py",)
    assert plan.need_duckdb is False
    assert plan.run_version_check is False


def test_package_json_runs_launcher_version_and_engine_adr073_checks() -> None:
    plan = dc.classify_changes(["package.json"], event="pull_request", repo_root=REPO)
    assert plan.run_launcher is True
    assert plan.run_version_check is True
    assert plan.run_python_tests is True
    assert plan.pytest_targets == ("tests/test_engine.py", "tests/test_release_version.py")
    assert plan.need_duckdb is False
    assert plan.full_matrix is False


def test_focus_and_sources_tests_enable_duckdb() -> None:
    plan = dc.classify_changes(
        ["tests/test_focus.py", "tests/test_sources.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert plan.need_duckdb is True
    assert plan.pytest_targets == ("tests/test_focus.py", "tests/test_sources.py")


def test_agent_hooks_run_hook_enforcement_test_without_duckdb() -> None:
    plan = dc.classify_changes(
        [".claude/hooks/block-external-models.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert plan.run_quality is True
    assert plan.run_python_tests is True
    assert plan.full_suite is False
    assert plan.full_matrix is False
    assert plan.pytest_targets == ("tests/test_agent_hooks.py",)
    assert plan.need_duckdb is False


def test_ci_script_runs_its_matching_test_only() -> None:
    plan = dc.classify_changes(
        [".github/scripts/auto_tag.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert plan.run_quality is True
    assert plan.run_python_tests is True
    assert plan.full_suite is False
    assert plan.pytest_targets == ("tests/test_auto_tag.py",)
    assert plan.need_duckdb is False


def test_targeted_module_change_runs_mapped_tests_on_single_runner() -> None:
    plan = dc.classify_changes(
        ["src/koku/eval/live.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert plan.run_quality is True
    assert plan.run_python_tests is True
    assert plan.full_suite is False
    assert plan.full_matrix is False
    assert plan.pytest_targets == ("tests/test_eval.py",)
    assert plan.need_duckdb is True
    matrix = json.loads(plan.matrix_json)
    assert len(matrix["include"]) == 1


def test_core_module_runs_full_suite_on_single_runner() -> None:
    plan = dc.classify_changes(
        ["src/koku/engine/brain.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert plan.run_quality is True
    assert plan.run_python_tests is True
    assert plan.full_suite is True
    assert plan.full_matrix is False
    assert plan.need_duckdb is True


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "poetry.lock",
        ".github/workflows/ci.yml",
        "src/koku/storage/db.py",
        "src/koku/shim/server.py",
        "src/koku/security/policy.py",
    ],
)
def test_high_impact_changes_trigger_full_matrix(path: str) -> None:
    plan = dc.classify_changes([path], event="pull_request", repo_root=REPO)
    assert plan.full_matrix is True
    assert plan.full_suite is True
    assert plan.run_python_tests is True
    assert plan.run_quality is True


def test_docs_plus_code_runs_code_checks() -> None:
    plan = dc.classify_changes(
        ["docs/guide.md", "src/koku/connectors/mcp.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert plan.run_quality is True
    assert plan.run_python_tests is True
    assert plan.full_suite is False
    assert "tests/test_m3_orchestration_and_connectors.py" in plan.pytest_targets


def test_single_test_file_runs_only_that_test() -> None:
    plan = dc.classify_changes(
        ["tests/test_redaction.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert plan.run_quality is True
    assert plan.run_python_tests is True
    assert plan.full_suite is False
    assert plan.pytest_targets == ("tests/test_redaction.py",)
    assert plan.need_duckdb is False


def test_empty_diff_falls_back_to_full_ci() -> None:
    plan = dc.classify_changes([], event="pull_request", repo_root=REPO)
    assert plan.full_matrix is True
    assert plan.full_suite is True


def test_unknown_file_falls_back_to_full_suite() -> None:
    plan = dc.classify_changes(["some_new_root_file.py"], event="pull_request", repo_root=REPO)
    assert plan.run_quality is True
    assert plan.full_suite is True
    assert plan.run_python_tests is True


def test_fixtures_trigger_full_suite_and_perf_skips_pytest() -> None:
    fixture_plan = dc.classify_changes(
        ["tests/fixtures/memory/cursor/composers.json"],
        event="pull_request",
        repo_root=REPO,
    )
    assert fixture_plan.full_suite is True
    assert fixture_plan.run_python_tests is True

    perf_plan = dc.classify_changes(
        ["tests/perf/test_recall_scale.py"],
        event="pull_request",
        repo_root=REPO,
    )
    assert perf_plan.run_quality is True
    assert perf_plan.run_python_tests is False
    assert perf_plan.need_duckdb is False


def test_cli_writes_github_output_and_summary(tmp_path: Path) -> None:
    out_file = tmp_path / "out.txt"
    summary_file = tmp_path / "summary.md"
    code = dc.main(
        [
            "--event",
            "pull_request",
            "--files",
            "docs/readme.md",
            "--github-output",
            str(out_file),
            "--github-summary",
            str(summary_file),
        ],
        repo_root=REPO,
    )
    assert code == 0
    outputs = dict(line.split("=", 1) for line in out_file.read_text().splitlines())
    assert outputs["run_python_tests"] == "false"
    assert outputs["run_quality"] == "false"
    assert outputs["run_launcher"] == "false"
    assert "CI Change Detection" in summary_file.read_text()


def test_mapped_test_paths_exist() -> None:
    for mod, tests in dc.MODULE_TESTS.items():
        for t in tests:
            assert (REPO / t).exists(), f"{mod} maps to missing test {t}"
    for script, tests in dc.SCRIPT_TESTS.items():
        assert (REPO / script).exists(), f"SCRIPT_TESTS references missing script {script}"
        for t in tests:
            assert (REPO / t).exists(), f"{script} maps to missing test {t}"
