# SPDX-FileCopyrightText: 2026 Greg Pfountz
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE for license terms and the warranty disclaimer.

"""Apply branch-per-change application versioning at commit time.

Every change is made on its own branch and merged through a pull request. The first
commit on a branch raises the version one patch above the published primary branch;
later commits on the same branch keep that version. A branch classified as ``minor``
receives one minor increment instead. Major changes need an explicit one-commit
override. Commits on the primary branch and pushes to it are refused locally.

Only the standard library is used. Hooks never commit, push, or fetch.
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

# --- Project settings ------------------------------------------------------------------
PROJECT: str = "UnlockShortcut"
VERSION_FILE: str = "src/unlockshortcut/_version.py"
SCRIPT: str = "scripts/app_versioning.py"
ASSIGNMENT: re.Pattern[str] = re.compile(
    r'(?m)^__version__(?:[ \t]*:[ \t]*str)?[ \t]*=[ \t]*(?P<quote>["\'])'
    r'(?P<version>[^"\'\r\n]+)(?P=quote)(?=[ \t]*(?:#[^\r\n]*)?$)'
)
DEFAULT_PRIMARY: str = "main"
MERGE_DRIVER: str = "app-version"
LEGACY_MARKERS: tuple[str, ...] = ("# Managed by UnlockShortcut app versioning.",)
# ---------------------------------------------------------------------------------------

HOOK_MARKER: str = f"# {PROJECT} branch versioning v2"
CONFIG: str = "appVersioning"
HOOKS: dict[str, str] = {
    "pre-commit": "prepare",
    "pre-merge-commit": "prepare --merge",
    "post-commit": "sync",
    "pre-push": 'guard-push "$@"',
}
LEGACY_HOOKS: tuple[str, ...] = (
    "commit-msg",
    "prepare-commit-msg",
    "post-merge",
    "post-rewrite",
    "post-checkout",
)
KINDS: dict[str, str] = {"patch": "patch", "fix": "patch", "minor": "minor", "feature": "minor"}
ZERO: str = "0" * 40


class VersioningError(RuntimeError):
    """A versioning step that needs the user's attention before Git continues."""


@dataclass(frozen=True, order=True)
class Version:
    """A canonical ``major.minor.patch`` application version."""

    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: str) -> Version:
        """Parse a canonical numeric version, rejecting prerelease or padded forms."""
        number: str = r"(?:0|[1-9][0-9]*)"
        if not re.fullmatch(rf"{number}\.{number}\.{number}", text):
            raise VersioningError(f"Invalid application version: {text!r}")
        major, minor, patch = (int(part) for part in text.split("."))
        return cls(major, minor, patch)

    def next_patch(self) -> Version:
        """Return the following patch release."""
        return Version(self.major, self.minor, self.patch + 1)

    def next_minor(self) -> Version:
        """Return the following minor release with patch reset to zero."""
        return Version(self.major, self.minor + 1, 0)

    def __str__(self) -> str:
        """Render the version as consumers expect it."""
        return f"{self.major}.{self.minor}.{self.patch}"


def git(*arguments: str, check: bool = True, data: str | None = None) -> str:
    """Run Git in the current repository, honoring the caller's index environment."""
    result: subprocess.CompletedProcess[str] = subprocess.run(
        ["git", *arguments], capture_output=True, text=True, input=data, check=False
    )
    if check and result.returncode:
        message: str = result.stderr.strip() or f"git {' '.join(arguments)} failed"
        raise VersioningError(message)
    return result.stdout if result.returncode == 0 else ""


def succeeds(*arguments: str) -> bool:
    """Report whether a quiet Git query succeeds."""
    return subprocess.run(["git", *arguments], capture_output=True, check=False).returncode == 0


def setting(key: str) -> str:
    """Read an effective Git configuration value, or an empty string."""
    return git("config", "--get", key, check=False).strip()


def enabled(key: str) -> bool:
    """Read a Git boolean configuration value, including ``git -c`` overrides."""
    return git("config", "--bool", "--get", key, check=False).strip() == "true"


def primary_branch() -> str:
    """Return the branch that only receives changes through pull requests."""
    return setting(f"{CONFIG}.primary") or DEFAULT_PRIMARY


def remote_name() -> str:
    """Return the remote whose primary branch is the version baseline."""
    return setting(f"{CONFIG}.remote") or "origin"


def repository_root() -> Path:
    """Return the working tree root."""
    return Path(git("rev-parse", "--show-toplevel").strip())


def git_path(name: str) -> Path:
    """Return an absolute path inside the Git directory."""
    return Path(git("rev-parse", "--path-format=absolute", "--git-path", name).strip())


def version_in(source: str) -> Version:
    """Read the single version assignment from source text."""
    matches: list[re.Match[str]] = list(ASSIGNMENT.finditer(source))
    if len(matches) != 1:
        raise VersioningError(f"Expected exactly one version assignment in {VERSION_FILE}")
    return Version.parse(matches[0].group("version"))


def with_version(source: str, version: Version) -> str:
    """Replace only the version value, preserving annotations, quotes, and comments."""
    match: re.Match[str] | None = ASSIGNMENT.search(source)
    if match is None:
        raise VersioningError(f"Missing version assignment in {VERSION_FILE}")
    start, end = match.span("version")
    return source[:start] + str(version) + source[end:]


def version_at(revision: str) -> Version | None:
    """Read the version committed at a revision, or None when it is unavailable."""
    if not succeeds("cat-file", "-e", f"{revision}:{VERSION_FILE}"):
        return None
    return version_in(git("show", f"{revision}:{VERSION_FILE}"))


def current_branch() -> str | None:
    """Return the checked-out branch, or None for a detached HEAD."""
    name: str = git("symbolic-ref", "--quiet", "--short", "HEAD", check=False).strip()
    return name or None


def replaying() -> bool:
    """Report whether a rebase is replaying commits that already carry versions."""
    return any(git_path(name).is_dir() for name in ("rebase-merge", "rebase-apply"))


def merging() -> bool:
    """Report whether a merge is being concluded."""
    return git_path("MERGE_HEAD").is_file()


def has_staged_changes() -> bool:
    """Report whether the active index differs from HEAD."""
    return not succeeds("diff", "--cached", "--quiet", "HEAD", "--")


def branch_kind(branch: str) -> str:
    """Return the branch's increment kind; unclassified branches are patches."""
    value: str = setting(f"branch.{branch}.{CONFIG}Kind")
    if value and value not in KINDS:
        raise VersioningError(f"Unknown versioning kind {value!r} for branch {branch}")
    return KINDS.get(value, "patch")


def baseline() -> Version:
    """Read the published primary branch version that every branch increments."""
    ref: str = f"refs/remotes/{remote_name()}/{primary_branch()}"
    published: Version | None = version_at(ref)
    if published is None:
        raise VersioningError(
            f"Cannot read {VERSION_FILE} at {ref}; run 'git fetch {remote_name()}' first."
        )
    return published


def target_version(current: Version, base: Version, kind: str) -> Version:
    """Return the branch version: one increment above the base, never lower than current.

    ``current`` is the higher of HEAD's and the staged version. A branch that already
    holds its increment keeps it. When the primary branch moves past it, for example
    after another pull request merges, the next commit takes a fresh increment.
    """
    if current.major > base.major:
        return current
    wanted: Version = base.next_minor() if kind == "minor" else base.next_patch()
    return max(current, wanted)


def write_index(source: str) -> None:
    """Store version-file content in the active index, keeping its file mode."""
    entry: str = git("ls-files", "--stage", "--", VERSION_FILE).strip()
    mode: str = entry.split()[0] if entry else "100644"
    blob: str = git("hash-object", "-w", "--stdin", "--path", VERSION_FILE, data=source).strip()
    git("update-index", "--cacheinfo", f"{mode},{blob},{VERSION_FILE}")


def write_worktree(version: Version) -> None:
    """Update the working-tree version value, preserving any unstaged edits."""
    path: Path = repository_root() / VERSION_FILE
    if path.is_file():
        source: str = path.read_text(encoding="utf-8")
        updated: str = with_version(source, version)
        if updated != source:
            path.write_text(updated, encoding="utf-8")


def stage(version: Version, staged_source: str) -> None:
    """Stage only the version value in the active index and mirror it in the worktree."""
    write_index(with_version(staged_source, version))
    write_worktree(version)


def prepare(merge: bool = False) -> Version | None:
    """Set the staged version for the commit that Git is about to create."""
    if replaying():
        return None
    branch: str | None = current_branch()
    if branch is None or not has_staged_changes():
        return None
    staged_source: str = git("show", f":{VERSION_FILE}", check=False)
    if not staged_source:
        raise VersioningError(f"{VERSION_FILE} is missing from the index.")
    staged: Version = version_in(staged_source)
    head: Version | None = version_at("HEAD")
    if head is None:
        return staged
    concluding_merge: bool = merge or merging()
    if branch == primary_branch():
        if not concluding_merge and not enabled(f"{CONFIG}.allowPrimary"):
            raise VersioningError(
                f"Commits on {branch} are refused: every change needs its own branch.\n"
                "Move these staged changes to a new branch with 'git switch -c <name>' "
                "and commit there."
            )
        if staged < head:
            stage(head, staged_source)
            if merge:
                raise VersioningError(
                    f"Version {head} is staged for this merge; finish with 'git commit --no-edit'."
                )
            return head
        return staged
    if enabled(f"{CONFIG}.manual"):
        return staged
    base: Version = baseline()
    if staged.major != head.major and staged.major != base.major:
        raise VersioningError(
            f"Major changes need an explicit request and 'git -c {CONFIG}.manual=true commit'."
        )
    target: Version = target_version(max(head, staged), base, branch_kind(branch))
    if target != staged:
        stage(target, staged_source)
        if merge:
            raise VersioningError(
                f"This merge needs version {target}, now staged; Git does not reread the "
                "index for merge commits. Finish the merge with 'git commit --no-edit'."
            )
    return target


def sync() -> None:
    """After a selected-path commit, bring a lower index version up to HEAD's version."""
    committed: Version | None = version_at("HEAD")
    source: str = git("show", f":{VERSION_FILE}", check=False)
    if committed is None or not source:
        return
    if version_in(source) < committed:
        write_index(with_version(source, committed))
        write_worktree(committed)


def classify(kind: str) -> Version | None:
    """Record the current branch's increment kind and stage it when commits exist."""
    branch: str | None = current_branch()
    if branch is None or branch == primary_branch():
        raise VersioningError("Classify a named change branch, not the primary branch.")
    normalized: str = KINDS[kind]
    git("config", "--local", f"branch.{branch}.{CONFIG}Kind", normalized)
    base: Version = baseline()
    head: Version | None = version_at("HEAD")
    upstream: str = f"refs/remotes/{remote_name()}/{primary_branch()}"
    ahead: str = git("rev-list", "--count", f"{upstream}..HEAD", check=False).strip()
    if head is None or ahead in ("", "0"):
        return None
    target: Version = target_version(head, base, normalized)
    if target == head:
        return None
    staged_source: str = git("show", f":{VERSION_FILE}")
    stage(target, staged_source)
    return target


def guard_push(remote: str, lines: list[str]) -> None:
    """Refuse local pushes that would update or delete the primary branch."""
    if enabled(f"{CONFIG}.allowPrimary"):
        return
    protected: str = f"refs/heads/{primary_branch()}"
    for line in lines:
        fields: list[str] = line.split()
        if len(fields) == 4 and fields[2] == protected:
            raise VersioningError(
                f"Pushes to {primary_branch()} on {remote} are refused. Push your branch "
                "and open a pull request instead."
            )


def check(base_ref: str) -> Version:
    """Verify that HEAD's version is above the pull request's base branch version."""
    base: Version | None = version_at(base_ref)
    head: Version | None = version_at("HEAD")
    if base is None or head is None:
        raise VersioningError(f"Cannot read {VERSION_FILE} at HEAD and {base_ref}.")
    if head <= base:
        raise VersioningError(
            f"Version {head} must be above {base} on {base_ref}. Merge the base branch "
            "into this branch locally, with the versioning hooks installed, and push again."
        )
    if head.major == base.major and head not in (base.next_patch(), base.next_minor()):
        print(f"Note: {base} -> {head} is more than one increment.", file=sys.stderr)
    return head


def merge_versions(base: Path, ours: Path, theirs: Path) -> int:
    """Merge driver: keep the higher version and merge all other edits normally."""
    texts: list[str] = [path.read_text(encoding="utf-8") for path in (base, ours, theirs)]
    try:
        selected: Version = max(version_in(texts[1]), version_in(texts[2]))
        anchor: Version = version_in(texts[0])
    except VersioningError:
        return subprocess.run(
            ["git", "merge-file", str(ours), str(base), str(theirs)], check=False
        ).returncode
    normalized: list[str] = [with_version(text, anchor) for text in texts]
    with tempfile.TemporaryDirectory() as directory:
        paths: list[Path] = [Path(directory) / name for name in ("base", "ours", "theirs")]
        for path, text in zip(paths, normalized, strict=True):
            path.write_text(text, encoding="utf-8")
        status: int = subprocess.run(
            ["git", "merge-file", str(paths[1]), str(paths[0]), str(paths[2])], check=False
        ).returncode
        merged: str = paths[1].read_text(encoding="utf-8")
    if status:
        ours.write_text(merged, encoding="utf-8")
        return status
    ours.write_text(with_version(merged, selected), encoding="utf-8")
    return 0


def owned(path: Path) -> bool:
    """Report whether a hook file was written by this or an earlier versioning tool."""
    text: str = path.read_text(encoding="utf-8", errors="replace")
    return HOOK_MARKER in text or any(marker in text for marker in LEGACY_MARKERS)


def install() -> None:
    """Install or upgrade clone-local hooks, refusing to replace unrelated ones."""
    root: Path = repository_root()
    if not (root / VERSION_FILE).is_file():
        raise VersioningError(f"Missing version source {VERSION_FILE}.")
    hooks_path: str = setting("core.hooksPath")
    legacy_directory: Path | None = None
    if hooks_path:
        candidate: Path = Path(hooks_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        files: list[Path] = [
            item
            for item in (candidate.iterdir() if candidate.is_dir() else [])
            if item.is_file() and not item.name.endswith(".sample")
        ]
        if not files or not all(owned(item) for item in files):
            raise VersioningError(
                f"core.hooksPath is set to {hooks_path}; integrate these hooks there manually."
            )
        legacy_directory = candidate
    common: str = git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    directory: Path = Path(common) / "hooks"
    if directory != legacy_directory:
        for name in (*HOOKS, *LEGACY_HOOKS):
            path: Path = directory / name
            if path.is_file() and not owned(path):
                raise VersioningError(
                    f"Existing hook {path} is not managed here; chain it manually first."
                )
    command: str = (
        f"{shlex.quote(str(Path(sys.executable).absolute()))} "
        f'"$(git rev-parse --show-toplevel)/{SCRIPT}"'
    )
    driver: str = f'{command} merge "%O" "%A" "%B"'
    existing: str = setting(f"merge.{MERGE_DRIVER}.driver")
    if existing and Path(SCRIPT).name not in existing:
        raise VersioningError(f"Existing merge driver {MERGE_DRIVER} is not managed here.")
    if legacy_directory is not None:
        git("config", "--local", "--unset", "core.hooksPath")
        for item in legacy_directory.iterdir():
            if item.is_file():
                item.unlink()
    directory.mkdir(parents=True, exist_ok=True)
    for name in LEGACY_HOOKS:
        stale: Path = directory / name
        if stale.is_file() and owned(stale):
            stale.unlink()
    for name, action in HOOKS.items():
        hook: Path = directory / name
        hook.write_text(f"#!/bin/sh\n{HOOK_MARKER}\nexec {command} {action}\n", encoding="utf-8")
        hook.chmod(0o755)
    git("config", "--local", f"merge.{MERGE_DRIVER}.name", f"{PROJECT} application version")
    git("config", "--local", f"merge.{MERGE_DRIVER}.driver", driver)
    print(f"Installed {PROJECT} versioning hooks; baseline {remote_name()}/{primary_branch()}.")


def main(argv: list[str] | None = None) -> int:
    """Dispatch the command-line interface used by hooks, CI, and maintainers."""
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    commands: argparse._SubParsersAction[argparse.ArgumentParser] = parser.add_subparsers(
        dest="command", required=True
    )
    commands.add_parser("install", help="install or upgrade this clone's hooks")
    prepare_parser: argparse.ArgumentParser = commands.add_parser("prepare")
    prepare_parser.add_argument("--merge", action="store_true")
    commands.add_parser("sync")
    for name in ("kind", "classify"):
        kind_parser: argparse.ArgumentParser = commands.add_parser(
            name, help="set this branch to a patch (default) or minor increment"
        )
        kind_parser.add_argument("kind", choices=sorted(KINDS))
    push_parser: argparse.ArgumentParser = commands.add_parser("guard-push")
    push_parser.add_argument("remote", nargs="?", default="")
    push_parser.add_argument("url", nargs="?", default="")
    check_parser: argparse.ArgumentParser = commands.add_parser(
        "check", help="verify a pull request raises the version above its base"
    )
    check_parser.add_argument("--base", required=True)
    merge_parser: argparse.ArgumentParser = commands.add_parser("merge")
    merge_parser.add_argument("files", nargs=3, type=Path)
    arguments: argparse.Namespace = parser.parse_args(argv)
    try:
        if arguments.command == "install":
            install()
        elif arguments.command == "prepare":
            version: Version | None = prepare(merge=arguments.merge)
            if version is not None:
                print(f"{PROJECT} version: {version}")
        elif arguments.command == "sync":
            sync()
        elif arguments.command in ("kind", "classify"):
            staged: Version | None = classify(arguments.kind)
            print(f"Branch increment: {KINDS[arguments.kind]}")
            if staged is not None:
                print(f"Staged {VERSION_FILE} at {staged}; commit it on this branch.")
        elif arguments.command == "guard-push":
            guard_push(arguments.remote, sys.stdin.read().splitlines())
        elif arguments.command == "check":
            print(f"{PROJECT} version: {check(arguments.base)}")
        else:
            return merge_versions(*arguments.files)
    except (OSError, VersioningError) as error:
        print(f"Versioning: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
