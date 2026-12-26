# ADR-070: A long-lived dev branch, on-demand dev pre-releases, and release tags on main

**Status:** Superseded in part (M0, 2026-12-23): `main`-only CI and tag-only `python-semantic-release` replaced the `dev`-branch promotion flow. Original decision (2026-11-17) kept for history. Publishing to PyPI
is out of scope here and needs its own ADR.

## Context
- Every change merged straight into `main`, and nothing was tagged or released. People
  installed koku with `npx github:Elmorralito/koku-mcp install`, which takes whatever is on
  `main`.
- A `dev` branch was created to integrate work faster than `main` can take it, and to hand out
  testable builds before a release.
- The gates that guard `main` (`ci.yml`, `gitleaks.yml`, `trivy.yml`,
  `supply-chain-check.yml`) ran on PRs to any branch but on pushes only to `main`.
  `branch-sync.yml` compared every PR with `main`.
- The repository deletes a PR's head branch on merge (`deleteBranchOnMerge`), and no ruleset
  covers `dev`. Without changes, the first `dev` → `main` PR would delete `dev`.
- One version lives in two files: `pyproject.toml` (PEP 440) and `package.json` (semver).
  CONTRIBUTING.md asked for them to stay equal, but nothing checked it.

## Decision
1. **Branches.** `dev` is the integration branch and is never deleted. Feature PRs target `dev`.
   `main` changes only through a promotion PR (`dev` → `main`), or a hotfix PR that is merged
   back into `dev` straight after.
2. **Same gates on `dev`.** Every workflow that runs on pushes to `main` also runs on pushes to
   `dev`. Branch-sync compares a PR with the branch it
   targets.
3. **Promotion is a merge commit.** Squash and rebase would rewrite `dev`'s commits on `main`,
   so `dev` would never again look in sync. A merge commit keeps both histories, at the cost of
   one merge commit on `main` per promotion that `dev` lacks. The promotion PR's sync check
   therefore ignores merge commits (`SYNC_IGNORE_MERGE_COMMITS=1`). Non-merge commits on `main`
   that are missing from `dev` still count. The `main` → `dev` back-merge PR is not checked,
   because `main` is behind `dev` mid-cycle by design.
4. **Drift is reported.** The `dev-drift` job in `branch-sync.yml` runs on every push to
   `main`, every weekday, and on demand. It fails if `main` has a non-merge commit that `dev`
   lacks: a hotfix, or a Dependabot security update. The fix is a `main` → `dev` PR.
   Dependabot version updates target `dev`. Once an entry sets `target-branch`, its options no
   longer apply to security updates, which always go to the default branch. So each ecosystem has
   a second entry, with no `target-branch` and `open-pull-requests-limit: 0`, which keeps the
   PyPI registry and labels for security updates on `main`.
5. **Versions and tags.** Valid versions are `X.Y.Z` and `X.Y.Z` with a dev number; there are
   no alpha, beta or rc versions. `dev` holds `X.Y.Z.dev0` for the release it is building
   toward. A dev pre-release is tagged `vX.Y.Z-dev.N`, and a release `vX.Y.Z`.
   `.github/scripts/release_version.py` owns the mapping between notations, and `ci.yml` checks
   that the two files agree.
6. **Dev pre-releases on every push to `dev`, or on demand.** `dev-prerelease.yml` (from `dev`
   only) runs the `ci.yml` checks and picks the next `N` from the existing tags. It commits the stamped
   version in a commit off the branch and tags that commit, then attaches the wheel, sdist and
   npx tarball to a GitHub pre-release. Because the tag is off the branch, the bot never needs
   to push to `dev`. `npx github:Elmorralito/koku-mcp#vX.Y.Z-dev.N install` installs exactly that
   build, and it reports that version. A re-run reuses a tag already cut from the same `dev`
   commit that has no release yet, so a failed run never skips a number. A push to `dev` that
   cannot pre-release (the files hold a release version, or that `X.Y.Z` is released) is skipped
   with a notice, not failed. The push trigger works from `dev`'s own copy of the file; GitHub
   offers `workflow_dispatch` only for workflows on the default branch, so the manual run needs
   the first promotion that carries it.
7. **Releases from main, tagged automatically.** The version bump to `X.Y.Z` and the CHANGELOG
   section go to `dev` in a release-prep PR, before the promotion. A push to `main` starts
   `tag-release.yml`: when the files hold a release version `X.Y.Z`, `vX.Y.Z` does not exist and
   CHANGELOG has the section, it tags the pushed commit and dispatches `release.yml` on the tag.
   Any other push to `main` (a dev version, an already tagged version) does nothing. A
   maintainer can still push `vX.Y.Z` by hand. `release.yml` checks that the tag is on `main`,
   that it matches both files, and that CHANGELOG has the section. It then runs `ci.yml`,
   builds, and creates the GitHub Release with the changelog section as notes. Next, `dev`
   moves to the next `.dev0`. The dispatch is needed because a tag pushed with `GITHUB_TOKEN`
   starts no workflow, and `workflow_dispatch` is the exception GitHub allows. A PAT or GitHub
   App token would avoid it, but it would be a new long-lived credential to own and rotate.

## Consequences
- Settings must change outside the code (RELEASING.md, "Repository settings"): a ruleset for
  `dev` that blocks deletion and force-push and requires PRs, and tag rules for `v*`.
- Tags are pushed with `GITHUB_TOKEN`, so pushing a tag does not start other workflows. That is
  also what keeps the pre-release tags from looping back into `dev-prerelease.yml`.
- The release tag is cut before `ci.yml` and the build in `release.yml` have run on it. If they
  fail, the tag stays (tag rules forbid moving it) and the failed **Release** run is re-run
  after the cause is fixed, or the fix ships as the next patch release.
- `tag-release.yml` queues pushes to `main` and GitHub keeps only the newest waiting run. If two
  pushes land while a run is in progress, the middle one is not evaluated. The release is then
  tagged on the later commit, which carries the same files, and a release version that a later
  push has already replaced (a hotfix bump straight after a promotion) is not tagged at all.
  The window is the length of one run, and tagging by hand stays available.
- Every merge to `dev` makes a GitHub pre-release, and runs `ci.yml` a second time (once for the
  push, once inside the pre-release workflow). Pre-releases are cheap to ignore, but they add up
  in the releases list.
- Dev tags sit on commits off the branch, so `git describe` on `dev` does not see them.
  `next-dev` reads the tag list instead.
- Until the first promotion, only the push-triggered checks are active on `dev`. The dev
  pre-release workflow and the Dependabot changes take effect once they are on `main`.
- A hotfix released on its own must bump the version and add its CHANGELOG section in the
  hotfix PR. The back-merge then keeps `dev`'s version, or moves it past the hotfix (RELEASING.md).
- The PR job for branch-sync keeps its name `Not behind main` so that existing status-check
  references still match, even on PRs into `dev`.

## Not done
- Publishing the wheel or npm package to PyPI, and the "working v1" gate for company-wide
  installs. That needs a deploy credential, the target repositories and an owner.
