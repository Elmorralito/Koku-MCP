"""The root walk reads ``.agents/skills`` and nothing else under ``.agents``."""

from __future__ import annotations

from pathlib import Path

from koku.engine.watch import _eligible, _walk_tree

_FILES = (
    "docs/guide.md",
    ".agents/skills/deploy/SKILL.md",
    ".agents/skills/deploy/reference/steps.md",
    ".cursor/rules/style.mdc",
    ".agents/rules/beads.mdc",
    ".agents/scripts/run.py",
    ".claude/worktrees/x/.agents/skills/y/SKILL.md",
    ".hidden/notes.md",
    "node_modules/pkg/readme.md",
)
_EXPECTED = {
    "docs/guide.md",
    ".agents/skills/deploy/SKILL.md",
    ".agents/skills/deploy/reference/steps.md",
    ".cursor/rules/style.mdc",
}


def _make_tree(root: Path) -> None:
    for name in _FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# text\n", encoding="utf-8")


def _relative(root: Path, found: list[Path]) -> set[str]:
    base = root.resolve()
    return {path.relative_to(base).as_posix() for path in found}


def test_the_walk_reads_root_skills_and_skips_the_rest_of_agents(tmp_path: Path) -> None:
    _make_tree(tmp_path)
    assert _relative(tmp_path, _walk_tree(tmp_path, 100)) == _EXPECTED


def test_folders_replace_the_default_docs_and_skills(tmp_path: Path) -> None:
    _make_tree(tmp_path)
    skills_only = _relative(tmp_path, _walk_tree(tmp_path, 100, include=(".agents/skills",)))
    assert "docs/guide.md" not in skills_only
    assert ".agents/skills/deploy/SKILL.md" in skills_only
    custom = _relative(tmp_path, _walk_tree(tmp_path, 100, include=("docs", ".hidden")))
    assert custom == {".cursor/rules/style.mdc", "docs/guide.md", ".hidden/notes.md"}


def test_a_git_listing_follows_the_same_rule(tmp_path: Path) -> None:
    _make_tree(tmp_path)
    listing = [*_FILES]
    found = _eligible(tmp_path, listing)
    assert _relative(tmp_path, found) == _EXPECTED
