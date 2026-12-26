"""The release version helper (.github/scripts/release_version.py, ADR-070)."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "release_version", REPO / ".github" / "scripts" / "release_version.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
rv = importlib.util.module_from_spec(_SPEC)
sys.modules["release_version"] = rv  # dataclasses resolve annotations through sys.modules
_SPEC.loader.exec_module(rv)

CHANGELOG = """# Changelog

## [Unreleased]

### Added
- Something new.

## [0.2.0] - 2026-12-01

### Added
- The dev branch.

## [0.1.0] - 2026-11-20

- First release.
"""


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name in ("pyproject.toml", "package.json"):
        shutil.copy(REPO / name, tmp_path / name)
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, "utf-8")
    rv.set_version(rv.Version.parse("0.2.0.dev0"), tmp_path)
    return tmp_path


def test_repository_version_files_agree() -> None:
    assert rv.main(["check"], REPO) == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.1.0", rv.Version(0, 1, 0)),
        ("0.1.0.dev0", rv.Version(0, 1, 0, 0)),
        ("0.1.0-dev.3", rv.Version(0, 1, 0, 3)),
        ("v1.2.3-dev.12", rv.Version(1, 2, 3, 12)),
        ("v1.2.3", rv.Version(1, 2, 3)),
    ],
)
def test_parse_accepts_every_notation(text: str, expected: object) -> None:
    assert rv.Version.parse(text) == expected


@pytest.mark.parametrize("text", ["1.2", "1.2.3rc1", "1.2.3-beta.1", "1.2.3.dev", "x1.2.3", ""])
def test_parse_rejects_other_versions(text: str) -> None:
    with pytest.raises(rv.ReleaseError):
        rv.Version.parse(text)


def test_notations() -> None:
    dev = rv.Version(0, 1, 0, 2)
    assert (dev.pep440, dev.semver, dev.tag) == ("0.1.0.dev2", "0.1.0-dev.2", "v0.1.0-dev.2")
    final = rv.Version(0, 1, 0)
    assert (final.pep440, final.semver, final.tag) == ("0.1.0", "0.1.0", "v0.1.0")


def test_set_writes_both_files_and_keeps_formatting(root: Path) -> None:
    before = (root / "package.json").read_text("utf-8")
    rv.set_version(rv.Version.parse("v0.2.0-dev.4"), root)
    assert rv.read_versions(root) == (rv.Version(0, 2, 0, 4), rv.Version(0, 2, 0, 4))
    after = (root / "package.json").read_text("utf-8")
    assert after == before.replace('"0.2.0-dev.0"', '"0.2.0-dev.4"')
    assert 'version = "0.2.0.dev4"' in (root / "pyproject.toml").read_text("utf-8")


def test_check_fails_when_the_files_disagree(root: Path) -> None:
    package = root / "package.json"
    package.write_text(package.read_text("utf-8").replace("0.2.0-dev.0", "0.3.0"), "utf-8")
    with pytest.raises(rv.ReleaseError, match=r"but package\.json"):
        rv.check(root)


def test_check_dev_tags(root: Path) -> None:
    assert rv.check(root, "v0.2.0-dev.5") == rv.Version(0, 2, 0, 0)  # unstamped dev
    rv.set_version(rv.Version(0, 2, 0, 5), root)
    rv.check(root, "v0.2.0-dev.5")  # stamped
    for bad in ("v0.2.0-dev.6", "v0.3.0-dev.1", "0.2.0-dev.5", "v0.2.0.dev5"):
        with pytest.raises(rv.ReleaseError):
            rv.check(root, bad)
    with pytest.raises(rv.ReleaseError, match="dev version"):
        rv.check(root, final=True)


def test_check_release_tags(root: Path) -> None:
    with pytest.raises(rv.ReleaseError):
        rv.check(root, "v0.2.0", final=True)  # files still hold 0.2.0.dev0
    rv.set_version(rv.Version(0, 2, 0), root)
    assert rv.check(root, "v0.2.0", final=True) == rv.Version(0, 2, 0)
    with pytest.raises(rv.ReleaseError, match="dev tag"):
        rv.check(root, "v0.2.0-dev.1", final=True)
    with pytest.raises(rv.ReleaseError, match="does not match"):
        rv.check(root, "v0.2.1", final=True)


def test_next_dev_counts_only_tags_of_the_same_base() -> None:
    version = rv.Version(0, 2, 0, 0)
    assert rv.next_dev(version, []) == rv.Version(0, 2, 0, 1)
    tags = ["v0.1.0-dev.1", "v0.1.0-dev.9", "v0.1.0", "v0.2.0-dev.1", "v0.2.0-dev.3", "junk"]
    assert rv.next_dev(version, tags).tag == "v0.2.0-dev.4"


def test_next_dev_refuses_released_or_final_versions() -> None:
    with pytest.raises(rv.ReleaseError, match="already released"):
        rv.next_dev(rv.Version(0, 1, 0, 0), ["v0.1.0-dev.2", "v0.1.0"])
    with pytest.raises(rv.ReleaseError, match="next cycle"):
        rv.next_dev(rv.Version(0, 1, 0), [])


def test_changelog_section(root: Path) -> None:
    assert rv.changelog_section(rv.Version(0, 2, 0), root) == "### Added\n- The dev branch.\n"
    assert rv.changelog_section(rv.Version.parse("v0.1.0"), root) == "- First release.\n"
    with pytest.raises(rv.ReleaseError, match=r"no .## \[0\.3\.0\]."):
        rv.changelog_section(rv.Version(0, 3, 0), root)


def test_main_reports_errors_without_a_traceback(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert rv.main(["check", "--tag", "v9.9.9", "--final"], root) == 1
    assert capsys.readouterr().err.startswith("error: ")
    assert rv.main(["show"], root) == 0
    assert capsys.readouterr().out == "tag=v0.2.0-dev.0\npep440=0.2.0.dev0\nsemver=0.2.0-dev.0\n"


def _git(root: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_set_and_next_dev_commands_with_real_tags(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    for tag in ("v0.2.0-dev.1", "v0.2.0-dev.2", "v0.1.0"):
        _git(root, "tag", tag)
    assert rv.main(["next-dev"], root) == 0
    assert "tag=v0.2.0-dev.3\n" in capsys.readouterr().out
    assert rv.main(["set", "v0.2.0-dev.3"], root) == 0
    assert capsys.readouterr().out.startswith("tag=v0.2.0-dev.3\n")
    assert rv.main(["check", "--tag", "v0.2.0-dev.3"], root) == 0


def test_set_leaves_both_files_alone_when_it_fails(root: Path) -> None:
    pyproject = root / "pyproject.toml"
    package = root / "package.json"
    original = pyproject.read_text("utf-8")
    pyproject.write_text(
        'version = "9.9.9"\n\n' + original.replace('version = "', 'version="', 1),
        "utf-8",
    )
    before = (pyproject.read_text("utf-8"), package.read_text("utf-8"))
    with pytest.raises(rv.ReleaseError, match=r"not \[project\]\.version"):
        rv.set_version(rv.Version(0, 3, 0), root)
    assert (pyproject.read_text("utf-8"), package.read_text("utf-8")) == before

    pyproject.write_text(original, "utf-8")
    package.write_text('{"name": "koku-mcp"}\n', "utf-8")
    with pytest.raises(rv.ReleaseError, match=r"package\.json"):
        rv.set_version(rv.Version(0, 3, 0), root)
    assert pyproject.read_text("utf-8") == original


def test_changelog_heading_without_date_and_empty_section(root: Path) -> None:
    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [1.0.0]\n- Done.\n\n## [0.9.0] - 2026-01-01\n\n## [0.8.0]\n", "utf-8"
    )
    assert rv.changelog_section(rv.Version(1, 0, 0), root) == "- Done.\n"
    for empty in ((0, 9, 0), (0, 8, 0)):
        with pytest.raises(rv.ReleaseError, match="with entries"):
            rv.changelog_section(rv.Version(*empty), root)


def test_versions_compare_by_equality_only() -> None:
    assert rv.Version(0, 1, 0) != rv.Version(0, 1, 0, 0)
    with pytest.raises(TypeError):
        _ = rv.Version(0, 1, 0) < rv.Version(0, 1, 0, 1)  # type: ignore[operator]


def test_plan_release_tags_only_an_untagged_release_with_a_changelog(root: Path) -> None:
    # dev version: nothing to tag
    planned, reason = rv.plan_release(root, [])
    assert planned is None
    assert "dev version 0.2.0.dev0" in reason

    # release version with a CHANGELOG section: tag it
    rv.set_version(rv.Version(0, 2, 0), root)
    planned, reason = rv.plan_release(root, ["v0.1.0", "v0.2.0-dev.4"])
    assert planned is not None
    assert planned.tag == "v0.2.0"
    assert reason == ""

    # already tagged (a hotfix or Dependabot update after the release): nothing to tag
    planned, reason = rv.plan_release(root, ["v0.2.0"])
    assert planned is None
    assert "v0.2.0 is already tagged" in reason


def test_plan_release_stops_before_a_tag_that_release_yml_would_refuse(root: Path) -> None:
    rv.set_version(rv.Version(0, 3, 0), root)  # CHANGELOG has no [0.3.0]
    with pytest.raises(rv.ReleaseError, match=r"no .## \[0\.3\.0\]."):
        rv.plan_release(root, [])

    rv.set_version(rv.Version(0, 2, 0), root)
    (root / "package.json").write_text(
        (root / "package.json").read_text("utf-8").replace('"0.2.0"', '"0.2.1"'), "utf-8"
    )
    with pytest.raises(rv.ReleaseError, match=r"package\.json has 0\.2\.1"):
        rv.plan_release(root, [])


def test_plan_release_command_with_real_tags(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(root, "init", "-q", "-b", "main")
    rv.set_version(rv.Version(0, 2, 0), root)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "promote")
    assert rv.main(["plan-release"], root) == 0
    captured = capsys.readouterr()
    assert captured.out == "tag=v0.2.0\npep440=0.2.0\nsemver=0.2.0\n"

    _git(root, "tag", "v0.2.0")
    assert rv.main(["plan-release"], root) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "skip: v0.2.0 is already tagged; nothing to tag\n"
