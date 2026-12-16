<!-- SPDX-FileCopyrightText: 2026 Greg Pfountz -->
<!-- SPDX-License-Identifier: GPL-3.0-only -->

# Development versioning

The authoritative application version is `src/unlockshortcut/_version.py`.
Setuptools reads it for wheel metadata, and Python code can import
`unlockshortcut.__version__`. Builds, tests, saves, and pushes do not edit the
version, and platform build identifiers stay separate.

## Branch-per-change workflow

Every change is made on its own branch and reaches `main` only through a pull
request. GitHub branch protection requires a pull request for `main` and blocks force pushes and deletion; the repository administrator can bypass it in an emergency. The local `pre-commit` hook refuses ordinary commits on
`main` and the `pre-push` hook refuses pushes that update or delete it.

## Clone setup

Install the hooks once per clone (the script uses only the standard library):

```sh
.venv/bin/python scripts/app_versioning.py install
```

This installs `pre-commit`, `pre-merge-commit`, `post-commit`, and `pre-push` hooks and
the `app-version` merge driver named in `.gitattributes`. Installation is repeatable. It
upgrades hooks left by the earlier batch-versioning workflow, including its message
hooks and any managed `core.hooksPath`, and refuses to replace unrelated hooks.
Reinstall after cloning, moving the checkout, or recreating the virtual environment.
The baseline is `origin/main`; `git config appVersioning.remote NAME` and
`git config appVersioning.primary BRANCH` select others.

## Version rules

| Event | Version |
| --- | --- |
| First nonempty commit on a new branch | One patch above `origin/main`, such as `1.4.2` to `1.4.3` |
| More commits and pushes on the same branch or PR | Keep the branch's version |
| Branch classified as minor | One minor above `origin/main`, such as `1.4.2` to `1.5.0` |
| `main` moves past the branch and is merged in | A fresh increment above the new `main` |
| Pull request merged into `main`, by any method | Keeps the branch's version; no extra bump |
| Empty commit, amend, or rebase replay | No new increment |
| Major change | Only on the maintainer's explicit request, with the override below |

Branch names never choose the increment; every branch is a patch unless classified:

```sh
.venv/bin/python scripts/app_versioning.py kind minor   # alias: classify feature
.venv/bin/python scripts/app_versioning.py kind patch   # alias: classify fix
```

Classify before the first commit, or later: when the branch already has commits, the
command stages the new version for you to commit. Raising a patch branch to minor
works at any time. Returning a minor branch to patch needs the manual override.
Fetch `origin` before starting a branch so the baseline is current.

## Keeping a pull request current

The `Version check` workflow requires each pull request's version to be above its base
branch (Dependabot pull requests are exempt). When another pull request merges first:

```sh
git fetch origin
git merge origin/main
git commit --no-edit   # only when the hook says it staged a new version
git push
```

Git does not reread the index for merge commits, so when a merge needs a new version
the `pre-merge-commit` hook stages it and stops; `git commit --no-edit` completes the
merge. A merge that stopped on conflicts receives its version when you commit it.
After a rebase, run `kind patch` (or `kind minor`) and commit the staged version.
GitHub's "Update branch" button bypasses the hooks, so update locally instead.

## Overrides

For an explicitly requested major release, edit and stage the version, then commit
with `git -c appVersioning.manual=true commit ...`. The override commits the staged
version exactly; later commits on that branch keep it. For a one-off emergency,
`git -c appVersioning.allowPrimary=true commit` or `... push` permits a commit on, or
push to, `main`. Use neither to silence an error you have not understood.

## Limits

Hooks are clone-local and can be bypassed with `--no-verify`. They do not run for
GitHub web edits or CI-created commits. Concurrent pull requests can hold the same
version until one merges; the version check then requires the other to update.
Selected-path commits and alternate indexes are supported, and unrelated unstaged
edits in the version file are preserved.
