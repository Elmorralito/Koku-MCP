# Releasing koku

> **Current flow (M0 / PR #21):** Releases run directly on `main` via `.github/workflows/release.yml`
> and `.github/scripts/auto_tag.py` (tag-only, SHA-256-safe; `v0.1.0`–`v0.2.2` tagged). The
> `dev`-branch instructions below are kept for history (`ADR-070`, superseded in part).

Branches, versions, dev pre-releases, promotion and releases. The decision record is
`docs/v2/decisions/ADR-070-dev-branch-and-release-tags.md`. Publishing to PyPI is not
part of this process yet.

## Branches

| Branch | What lands there | How |
|---|---|---|
| `feature/*`, `fix/*`, ... | Your work | Branch off `dev` |
| `dev` | Integrated work; dev pre-releases are cut from it | PRs from feature branches (any merge method). Never deleted |
| `main` | Released code | The promotion PR `dev` → `main` (**merge commit only**), or a hotfix PR |

Every check that runs on `main` also runs on `dev`. Branch-sync compares a PR with the branch it
targets, so a PR into `dev` must not be behind `dev`.

## Versions and tags

| Where | Form | Example |
|---|---|---|
| `pyproject.toml` on `dev` | `X.Y.Z.dev0` (the release being built) | `0.1.0.dev0` |
| `package.json` on `dev` | `X.Y.Z-dev.0` | `0.1.0-dev.0` |
| Dev pre-release tag | `vX.Y.Z-dev.N` | `v0.1.0-dev.3` |
| Release tag (on `main`) | `vX.Y.Z` | `v0.1.0` |

Only `X.Y.Z`, plus a dev number on `dev`. There are no alpha, beta or rc versions. CI fails when
the two files disagree. Change both with the helper:

```bash
python .github/scripts/release_version.py show
python .github/scripts/release_version.py set 0.2.0.dev0      # either notation works
python .github/scripts/release_version.py check
```

## Dev pre-release (automatic, or on demand)

**Automatic.** Every push to `dev` (a merged PR) starts **Dev pre-release**. It uses `dev`'s copy
of the workflow, so it needs no promotion first. The push is skipped, with a notice on the run
and without failing it, when the files on `dev` hold a release version (between release prep and
the next `.dev0` bump) or that `X.Y.Z` is already released. Pushes that arrive while a run is in
progress queue behind it; only the newest waiting push gets a run.

**On demand.** GitHub offers *Run workflow* only for workflows whose file is on `main`, the
default branch, so this works once `dev-prerelease.yml` has reached `main` (it has, after the
first promotion). A manual run fails with the reason instead of skipping, and can be a dry run.

1. Actions → **Dev pre-release** → Run workflow → branch **`dev`**. Tick *dry run* to build and
   see the tag without pushing anything.
2. Either way, the workflow runs all of `ci.yml` on the commit, then:
   - picks the next `vX.Y.Z-dev.N`;
   - stamps that version into both files in a commit off the branch, and tags that commit
     (`dev` itself is not pushed to);
   - builds the wheel, sdist and npx tarball, and attaches them to a GitHub **pre-release**.
3. Install that exact build:

   ```bash
   npx github:Elmorralito/koku-mcp#v0.1.0-dev.3 install
   ```

The workflow stops, and tells you what to do, when:
- the files on `dev` hold a release version (between release prep and the next bump), or
  `vX.Y.Z` is already tagged: bump `dev` first;
- the head of `dev` already has a pre-release: merge new work first.

Re-running a failed run is safe. If an earlier run of the same `dev` commit pushed its tag but
failed before the release was created, the re-run reuses that tag instead of taking a new number.

## Promotion (`dev` → `main`) and release

1. **Release prep PR into `dev`.**
   - `python .github/scripts/release_version.py set X.Y.Z`
   - In `CHANGELOG.md`, rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD` and add an empty
     `## [Unreleased]` above it.
2. **Promotion PR:** base `main`, head `dev`. Merge it with **Create a merge commit**. Never
   squash or rebase: either one makes `dev` look behind `main` from then on. Do not delete `dev`
   (the ruleset below blocks that).
3. **The release is tagged for you.** The push of the promotion to `main` starts **Tag release**
   (`tag-release.yml`). It reads the version in the files; if that is `X.Y.Z` and `vX.Y.Z`
   does not exist, it checks that CHANGELOG has the `[X.Y.Z]` section, tags the pushed commit
   `vX.Y.Z`, and starts **Release** on the tag. If `main` holds a dev version or `vX.Y.Z`
   already exists, it does nothing and passes. Missing CHANGELOG section: the run fails and
   nothing is tagged, so fix it with a hotfix PR to `main`.

   To tag by hand instead (the push starts **Release** directly):

   ```bash
   git fetch origin
   git tag -a vX.Y.Z -m "koku X.Y.Z" origin/main
   git push origin vX.Y.Z
   ```

   If **Tag release** pushed the tag but **Release** did not start, run it on that tag: Actions →
   Release → Run workflow → ref `vX.Y.Z`.

   `release.yml` checks that the tag is on `main`, that it matches both version files, and that
   CHANGELOG has the `[X.Y.Z]` section. It then runs `ci.yml`, builds, and publishes the GitHub
   Release with that section as its notes.
4. **Start the next cycle on `dev`:** a PR with
   `python .github/scripts/release_version.py set X.Y.(Z+1).dev0` (or the next minor).

`dev` stays open the whole time. You don't need to merge `main` back into `dev` after a normal
promotion: the promotion's merge commit is the only thing `dev` lacks, and the promotion and
drift checks ignore merge commits.

## Hotfixes and drift

A fix that cannot wait for a promotion goes in a PR straight to `main` (branch off `main`). The
same applies to Dependabot security updates, which always target `main`. Then:

1. On the push to `main`, the `dev-drift` job in **Branch sync** fails: `dev` is missing a
   commit. It also runs every weekday morning and on demand (Actions → Branch sync → Run
   workflow), so it turns green again without waiting for another push to `main`. If it fails
   with `Head ref not found: origin/dev`, `dev` was deleted: restore it as described under
   [Repository settings](#repository-settings-manual-by-a-repository-admin), then re-run the job.
2. Open a **back-merge PR**: base `dev`, head `main`. Merge it with a merge commit. Its own sync
   check is skipped, because `main` is always behind `dev` mid-cycle. Conflicts usually come
   from `CHANGELOG.md` (keep both sets of entries) and, after a hotfix release, from the version
   lines (keep `dev`'s).

To ship the hotfix as its own release, do these in the hotfix PR to `main` before tagging:

- `python .github/scripts/release_version.py set X.Y.(Z+1)`, where X.Y.Z is the release on
  `main`;
- add a `## [X.Y.(Z+1)] - YYYY-MM-DD` section to `CHANGELOG.md` with the fix. **Tag release**
  fails without tagging when it is missing.

Merging that PR to `main` tags `vX.Y.(Z+1)` and starts the release, as in step 3 of the
promotion. Then back-merge. In the back-merge,
keep `dev`'s version if it is already past the hotfix (for example `0.2.0.dev0` after hotfix
`0.1.1`). If `dev` was building that same version (`0.1.1.dev0`), set it to the next one in the
back-merge PR (`0.1.2.dev0` or `0.2.0.dev0`). Otherwise pushes to `dev` make no dev pre-release
(the run notice says "already released").

## Repository settings (manual, by a repository admin)

The workflows can't apply these settings themselves.

- **Ruleset for `refs/heads/dev`:** restrict deletions; block force pushes; require a pull
  request (1 approval, code owner review, as on `main`). Without the deletion rule, the
  repository's *Automatically delete head branches* setting would delete `dev` when the
  promotion PR merges. Check this on the first promotion. If `dev` is deleted anyway, restore it
  from the PR page and turn that setting off.
- **Ruleset for `refs/tags/v*`:** restrict updates and deletions. If you also restrict
  creation, let GitHub Actions bypass it, or the dev pre-release and tag-release workflows cannot
  push their tags.
- **Workflow permissions:** the workflows ask for `contents: write` (tags and releases) and
  `actions: write` (**Tag release** starts **Release**) in their own jobs, so the repository
  default can stay read-only. An organisation policy that forbids write tokens would block both.
- Required status checks for `dev` (optional): the `checks (…)` matrix jobs from **ci**, and
  `Not behind main` from **Branch sync**. That job keeps its old name even though it compares
  with the PR's base. It passes on back-merge PRs without checking them.

## First rollout

1. Merge this change into `dev` with a PR. Checks on pushes to `dev` start at once.
2. A repository admin adds the `dev` ruleset above, before the first promotion.
3. Promote `dev` → `main` with a merge commit. Once this is on `main`:
   - the Dev pre-release workflow can be run by hand, and the Release workflow answers `v*` tags
     and dispatches. **Tag release** starts tagging from this push: if the files already hold
     the release version, the promotion itself is tagged;
   - Dependabot reads its config from `main`, so version updates move to `dev` from then on.
     Check *Insights → Dependency graph → Dependabot* for config errors. The file defines each
     ecosystem twice (one entry for `dev`, one for security updates on `main`).
4. The first push to `dev` after step 1 already cuts `v0.1.0-dev.1` by itself. To rehearse the
   pre-release first, run **Dev pre-release** with *dry run* ticked, before step 1 lands.
5. Tag release stays idle until the files on `main` hold a release version, so the first
   promotion is not tagged unless release prep (`X.Y.Z` plus its CHANGELOG section) came first.

## Not yet

- **Publishing to PyPI (PyPI and npm):** *Decided (owner, 2026-12-26, #15):* Deferred past `v1.0.0`.
  `v1.0.0` targets a personal tool / team pilot distributed via GitHub Releases and `npx`. PyPI
  publishing will require GitHub Trusted Publishing (OIDC), target repositories, and an ADR.
- **Package classifier:** Update `Development Status :: 2 - Pre-Alpha` in `pyproject.toml` when
  cutting the `v1.0.0` release.
