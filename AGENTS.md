<!-- SPDX-FileCopyrightText: 2026 Greg Pfountz -->
<!-- SPDX-License-Identifier: GPL-3.0-only -->

# Project guidance

Use Python for new automation. Annotate variables and function signatures, give
functions well-defined docstrings, and keep functions focused with meaningful
names and consistent formatting.

## Git workflow

- Make every change on its own branch, created from a freshly fetched
  `origin/main`: `git fetch origin && git switch -c <branch> origin/main`.
  Never commit to or push `main` directly.
- When a change is ready, always commit it, push the branch, and open a pull request
  against `main` without waiting to be asked. Further work for an open pull request
  goes on the same branch.
- Merge a pull request only when the user asks. Use a merge commit unless the user names
  squash or rebase. First bring the branch up to date (see below) and confirm CI passes.
- Run the daemon tests and the versioning tests before opening a pull request.

## Application versioning

- `src/unlockshortcut/_version.py` is the only application version source; package metadata and runtime consumers read it.
  Never edit the version by hand; keep platform build identifiers separate.
- Install the clone-local hooks before the first commit:
  `.venv/bin/python scripts/app_versioning.py install` (any Python 3.11+ works without the venv).
- Each branch and pull request is one patch increment, applied by the hook at the first
  commit. Further commits to the same branch do not increment again.
- When a change is more than a fix, such as a new user-visible capability or a notable
  behavior change, recommend a minor increment to the user in your reply and the pull
  request description. Apply it only after they agree: run
  `.venv/bin/python scripts/app_versioning.py kind minor`, then commit the staged version.
- Change the major version only on the user's explicit request, using
  `git -c appVersioning.manual=true commit`.
- If `main` moved ahead of an open pull request, run `git fetch origin`,
  `git merge origin/main`, then `git commit --no-edit` if the hook staged a new
  version, and push. Do not use GitHub's "Update branch" button.
- See [VERSIONING.md](VERSIONING.md) for details.

## Licensing

- Original project material uses GPL-3.0-only, credited to Greg Pfountz (2026).
  Preserve other contributors' notices and separate third-party terms.
- Keep the root `LICENSE` identical to the packaged copy in
  `src/unlockshortcut/licenses/LICENSE`; preserve upstream notice bytes.
- Package offline legal resources and test `--license` and
  `--third-party-notices` from real wheel and source artifacts when packaging changes.
- Never treat license adoption as authorization to publish, change repository
  visibility, distribute dependencies, or deploy over the working LaunchAgent.
