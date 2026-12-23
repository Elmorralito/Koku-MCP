#!/usr/bin/env python3
"""Version and tag helper for the dev -> main release flow (ADR-070, RELEASING.md).

koku carries one version in two files: ``pyproject.toml`` (PEP 440, ``0.1.0.dev0``) and
``package.json`` (semver, ``0.1.0-dev.0``). Tags use the semver form with a ``v`` prefix:
``v0.1.0-dev.3`` for a dev pre-release, ``v0.1.0`` for a release. Only ``X.Y.Z`` and
``X.Y.Z`` plus a dev number are valid; there are no alpha, beta or rc versions.

Commands (stdlib only, so CI can run it before ``poetry install``)::

    release_version.py show                 # the version in the files, in every form
    release_version.py check [--tag TAG] [--final]
    release_version.py set VERSION          # write both files (either notation)
    release_version.py next-dev             # next dev tag, from the files and the git tags
    release_version.py changelog VERSION    # the CHANGELOG.md section of a release
    release_version.py plan-release         # the release tag to push on main, or why none

``show``, ``next-dev`` and ``plan-release`` print ``key=value`` lines that can go to
``$GITHUB_OUTPUT``; ``plan-release`` prints nothing, and ``skip: reason`` on stderr, when no tag
is due.
The script reads and writes only the two version files and CHANGELOG.md, and runs only
``git tag --list``. It touches no user content.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_FORMS = (
    re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$"),
    re.compile(r"^v?(\d+)\.(\d+)\.(\d+)\.dev(\d+)$"),  # PEP 440
    re.compile(r"^v?(\d+)\.(\d+)\.(\d+)-dev\.(\d+)$"),  # semver / tag
)
_PYPROJECT_VERSION = re.compile(r'^version = "[^"]*"$', re.MULTILINE)
_PACKAGE_VERSION = re.compile(r'^(\s*"version":\s*)"[^"]*"', re.MULTILINE)


class ReleaseError(Exception):
    """A version, tag or file that breaks the release rules."""


@dataclass(frozen=True)
class Version:
    """A koku version: ``X.Y.Z``, optionally with a dev number.

    Equality only; versions are not ordered here (nothing needs it, and ``None`` against an
    ``int`` dev number has no natural order).
    """

    major: int
    minor: int
    patch: int
    dev: int | None = None

    @classmethod
    def parse(cls, text: str) -> Version:
        """Parse any accepted notation: PEP 440, semver or a tag.

        Raises:
            ReleaseError: when ``text`` is none of them.
        """
        for form in _FORMS:
            match = form.match(text.strip())
            if match:
                major, minor, patch, *dev = (int(g) for g in match.groups())
                return cls(major, minor, patch, dev[0] if dev else None)
        raise ReleaseError(
            f"not a koku version: {text!r} (expected X.Y.Z, X.Y.Z.devN or X.Y.Z-dev.N)"
        )

    @property
    def base(self) -> str:
        """The ``X.Y.Z`` part."""
        return f"{self.major}.{self.minor}.{self.patch}"

    @property
    def is_final(self) -> bool:
        """True for a release version, False for a dev version."""
        return self.dev is None

    @property
    def pep440(self) -> str:
        """The notation in pyproject.toml."""
        return self.base if self.dev is None else f"{self.base}.dev{self.dev}"

    @property
    def semver(self) -> str:
        """The notation in package.json."""
        return self.base if self.dev is None else f"{self.base}-dev.{self.dev}"

    @property
    def tag(self) -> str:
        """The git tag for this version."""
        return f"v{self.semver}"


def read_versions(root: Path = ROOT) -> tuple[Version, Version]:
    """Return the versions in pyproject.toml and package.json, in that order."""
    pyproject = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))
    package = json.loads((root / "package.json").read_text("utf-8"))
    return (
        Version.parse(pyproject["project"]["version"]),
        Version.parse(package["version"]),
    )


def current_version(root: Path = ROOT) -> Version:
    """Return the version the two files agree on.

    Raises:
        ReleaseError: when the files disagree.
    """
    py, js = read_versions(root)
    if py != js:
        raise ReleaseError(
            f"pyproject.toml has {py.pep440} but package.json has {js.semver}; "
            "set both with: release_version.py set VERSION"
        )
    return py


def check(root: Path = ROOT, tag: str | None = None, *, final: bool = False) -> Version:
    """Check the files agree and, when given, that ``tag`` names their version.

    A release tag must equal the files exactly. A dev tag needs the files to hold the same
    ``X.Y.Z`` as ``.dev0`` (what dev commits) or with the tag's own dev number (what the dev
    pre-release workflow stamps before it builds). ``final`` rejects dev versions and dev tags.

    Raises:
        ReleaseError: when a rule is broken.
    """
    version = current_version(root)
    if final and not version.is_final:
        raise ReleaseError(f"the files hold dev version {version.pep440}, not a release")
    if tag is None:
        return version
    wanted = Version.parse(tag)
    if not tag.startswith("v") or tag != wanted.tag:
        raise ReleaseError(f"tag {tag!r} is not in the form {wanted.tag!r}")
    if final and not wanted.is_final:
        raise ReleaseError(f"{tag} is a dev tag, not a release tag")
    if wanted.is_final and wanted != version:
        raise ReleaseError(f"tag {tag} does not match the files' version {version.pep440}")
    # Unstamped (dev0, as committed on dev) or stamped with this very number.
    if not wanted.is_final and (
        version.is_final or wanted.base != version.base or version.dev not in (0, wanted.dev)
    ):
        raise ReleaseError(
            f"dev tag {tag} needs {wanted.base}.dev0 or {wanted.pep440} in the files, "
            f"found {version.pep440}"
        )
    return version


def set_version(version: Version, root: Path = ROOT) -> None:
    """Write ``version`` to pyproject.toml and package.json, keeping their formatting.

    Both new texts are built and checked before either file is written, so a failure leaves
    both files as they were.

    Raises:
        ReleaseError: when a file has no version to replace, or the replaced line in
            pyproject.toml is not ``[project].version``.
    """
    pyproject = root / "pyproject.toml"
    py_text, count = _PYPROJECT_VERSION.subn(
        f'version = "{version.pep440}"', pyproject.read_text("utf-8"), count=1
    )
    if count != 1:
        raise ReleaseError("no top-level version line in pyproject.toml")
    if tomllib.loads(py_text).get("project", {}).get("version") != version.pep440:
        raise ReleaseError("the first version line in pyproject.toml is not [project].version")

    package = root / "package.json"
    js_text, count = _PACKAGE_VERSION.subn(
        lambda m: f'{m.group(1)}"{version.semver}"', package.read_text("utf-8"), count=1
    )
    if count != 1 or json.loads(js_text).get("version") != version.semver:
        raise ReleaseError('no top-level "version" field in package.json')

    pyproject.write_text(py_text, "utf-8")
    package.write_text(js_text, "utf-8")


def next_dev(version: Version, tags: Iterable[str]) -> Version:
    """Return the next dev pre-release of ``version``'s ``X.Y.Z``, given the existing tags.

    Raises:
        ReleaseError: when the files hold a release version, or that release is tagged.
    """
    if version.is_final:
        raise ReleaseError(
            f"the files hold release version {version.base}; start the next cycle first, "
            f"e.g. release_version.py set {version.major}.{version.minor}.{version.patch + 1}.dev0"
        )
    numbers = [0]
    for tag in tags:
        try:
            seen = Version.parse(tag)
        except ReleaseError:
            continue
        if seen.base != version.base:
            continue
        if seen.is_final:
            raise ReleaseError(f"{seen.tag} is already released; bump the files past it")
        numbers.append(seen.dev or 0)
    return Version(version.major, version.minor, version.patch, max(numbers) + 1)


def plan_release(root: Path, tags: Iterable[str]) -> tuple[Version | None, str]:
    """Decide whether the files on main call for a new release tag (tag-release.yml).

    Returns ``(version, "")`` when ``vX.Y.Z`` should be tagged, or ``(None, reason)`` when
    there is nothing to tag: the files hold a dev version, or the release is already tagged.

    Raises:
        ReleaseError: when the files disagree, or the release has no CHANGELOG section. Both
            stop the run before a tag is pushed; a pushed tag is never moved.
    """
    version = current_version(root)
    if not version.is_final:
        return None, f"the files hold dev version {version.pep440}; nothing to tag"
    if version.tag in set(tags):
        return None, f"{version.tag} is already tagged; nothing to tag"
    changelog_section(version, root)
    return version, ""


def git_tags(root: Path = ROOT) -> list[str]:
    """Return the repository's tags (the caller fetches them first)."""
    result = subprocess.run(  # fixed argv, no shell
        ["git", "tag", "--list"],  # noqa: S607 - git from PATH, as in every CI step
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.split()


def changelog_section(version: Version, root: Path = ROOT) -> str:
    """Return the body of ``## [X.Y.Z]`` in CHANGELOG.md.

    Raises:
        ReleaseError: when the section is missing or empty.
    """
    lines = (root / "CHANGELOG.md").read_text("utf-8").splitlines()
    heading = re.compile(rf"^## \[{re.escape(version.pep440)}\]")
    body: list[str] | None = None
    for line in lines:
        if body is None:
            if heading.match(line):
                body = []
        elif line.startswith("## "):
            break
        else:
            body.append(line)
    text = "\n".join(body or []).strip()
    if not text:
        raise ReleaseError(f"CHANGELOG.md has no '## [{version.pep440}]' section with entries")
    return text + "\n"


def _outputs(version: Version) -> str:
    return f"tag={version.tag}\npep440={version.pep440}\nsemver={version.semver}\n"


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    """Run one command; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    p_check = sub.add_parser("check")
    p_check.add_argument("--tag")
    p_check.add_argument("--final", action="store_true")
    sub.add_parser("set").add_argument("version")
    sub.add_parser("next-dev")
    sub.add_parser("changelog").add_argument("version")
    sub.add_parser("plan-release")
    args = parser.parse_args(argv)

    try:
        if args.command == "show":
            sys.stdout.write(_outputs(current_version(root)))
        elif args.command == "check":
            version = check(root, args.tag, final=args.final)
            print(f"ok: {version.pep440}" + (f" matches {args.tag}" if args.tag else ""))
        elif args.command == "set":
            set_version(Version.parse(args.version), root)
            sys.stdout.write(_outputs(current_version(root)))
        elif args.command == "next-dev":
            sys.stdout.write(_outputs(next_dev(current_version(root), git_tags(root))))
        elif args.command == "plan-release":
            planned, reason = plan_release(root, git_tags(root))
            if planned is None:
                print(f"skip: {reason}", file=sys.stderr)
            else:
                sys.stdout.write(_outputs(planned))
        else:
            sys.stdout.write(changelog_section(Version.parse(args.version), root))
    except ReleaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
