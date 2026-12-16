# SPDX-FileCopyrightText: 2026 Greg Pfountz
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE for license terms and the warranty disclaimer.

"""Exercise the installed branch-versioning hooks in disposable Git repositories."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY: Path = Path(__file__).resolve().parents[1]
SCRIPT: str = "scripts/app_versioning.py"
SOURCE: str = "src/unlockshortcut/_version.py"
PRIMARY: str = "main"
LINE: str = '__version__: str = "{version}"'
MERGE_DRIVER: str = "app-version"


def source(version: str, extra: str = "") -> str:
    """Return version-file text holding a version and optional unrelated content."""
    return f'"""Version source."""\n\n{LINE.format(version=version)}\n{extra}'


class Sandbox:
    """A clone with the real hooks installed and a local bare remote as origin."""

    def __init__(self, parent: Path) -> None:
        """Publish a primary branch at 1.0.0 and install the hooks in a fresh clone."""
        self.parent: Path = parent
        self.remote: Path = parent / "remote.git"
        self.path: Path = parent / "clone with spaces"
        self.environment: dict[str, str] = {
            key: value for key, value in os.environ.items() if not key.startswith("GIT_")
        }
        self.environment.update(
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "Version Test",
                "GIT_AUTHOR_EMAIL": "version@example.invalid",
                "GIT_COMMITTER_NAME": "Version Test",
                "GIT_COMMITTER_EMAIL": "version@example.invalid",
            }
        )
        seed: Path = parent / "seed"
        seed.mkdir()
        self.process(["git", "init", "-q", "--bare", "-b", PRIMARY, str(self.remote)], parent)
        self.process(["git", "init", "-q", "-b", PRIMARY], seed)
        (seed / SOURCE).parent.mkdir(parents=True, exist_ok=True)
        (seed / SOURCE).write_text(source("1.0.0"))
        (seed / SCRIPT).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPOSITORY / SCRIPT, seed / SCRIPT)
        shutil.copy2(REPOSITORY / ".gitattributes", seed / ".gitattributes")
        (seed / "app.txt").write_text("one\n")
        self.process(["git", "add", "."], seed)
        self.process(["git", "commit", "-q", "-m", "seed"], seed)
        self.process(["git", "push", "-q", str(self.remote), PRIMARY], seed)
        self.process(["git", "clone", "-q", str(self.remote), str(self.path)], parent)
        self.tool("install")

    def process(
        self, command: list[str], cwd: Path, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """Run a command with isolated Git configuration."""
        result: subprocess.CompletedProcess[str] = subprocess.run(
            command, cwd=cwd, env=self.environment, capture_output=True, text=True, check=False
        )
        if check and result.returncode:
            raise AssertionError(f"{command} failed:\n{result.stdout}\n{result.stderr}")
        return result

    def git(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Run Git in the clone."""
        return self.process(["git", *arguments], self.path, check)

    def tool(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Run the versioning script in the clone."""
        return self.process([sys.executable, SCRIPT, *arguments], self.path, check)

    def change(self, name: str = "app.txt", text: str | None = None) -> None:
        """Modify and stage a file."""
        path: Path = self.path / name
        current: str = path.read_text() if path.exists() else ""
        path.write_text(text if text is not None else current + "change\n")
        self.git("add", name)

    def commit(self, message: str = "change", *extra: str) -> subprocess.CompletedProcess[str]:
        """Stage a change and commit it."""
        self.change()
        return self.git("commit", "-q", "-m", message, *extra)

    def staged(self) -> str:
        """Return the version in the index."""
        return self.git("show", f":{SOURCE}").stdout

    def publish(self, branch: str) -> None:
        """Simulate merging a pull request: move the remote primary branch to a branch tip."""
        self.git(
            "-c", "appVersioning.allowPrimary=true", "push", "-q", "origin", f"{branch}:{PRIMARY}"
        )
        self.git("fetch", "-q", "origin")


def committed_version(sandbox: Sandbox, revision: str = "HEAD") -> str:
    """Read the version value at a revision using the project's assignment format."""
    text: str = sandbox.git("show", f"{revision}:{SOURCE}").stdout
    for line in text.splitlines():
        if line.startswith(LINE.split("{")[0].rstrip("\"'")):
            return line.split('"')[1] if '"' in line else line.split("'")[1]
    raise AssertionError(text)


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    """Provide a fresh clone for each test."""
    return Sandbox(tmp_path)


def test_branch_takes_one_patch_for_all_its_commits(sandbox: Sandbox) -> None:
    """Every commit on a branch shares the single patch increment."""
    sandbox.git("switch", "-q", "-c", "fix-a")
    sandbox.commit()
    assert committed_version(sandbox) == "1.0.1"
    sandbox.commit()
    sandbox.git("push", "-q", "-u", "origin", "fix-a")
    sandbox.commit()
    assert committed_version(sandbox) == "1.0.1"
    assert (sandbox.path / SOURCE).read_text() == source("1.0.1")


def test_branch_names_do_not_imply_minor(sandbox: Sandbox) -> None:
    """A feature-looking branch name still receives a patch by default."""
    sandbox.git("switch", "-q", "-c", "feature/new-thing")
    sandbox.commit()
    assert committed_version(sandbox) == "1.0.1"


def test_minor_classification_before_and_after_commits(sandbox: Sandbox) -> None:
    """A minor branch takes one minor increment, also when classified late."""
    sandbox.git("switch", "-q", "-c", "early")
    sandbox.tool("kind", "minor")
    sandbox.commit()
    sandbox.commit()
    assert committed_version(sandbox) == "1.1.0"
    sandbox.git("switch", "-q", PRIMARY)
    sandbox.git("switch", "-q", "-c", "late")
    sandbox.commit()
    assert committed_version(sandbox) == "1.0.1"
    result = sandbox.tool("classify", "feature")
    assert "Staged" in result.stdout
    sandbox.git("commit", "-q", "-m", "Raise to minor")
    assert committed_version(sandbox) == "1.1.0"
    sandbox.commit()
    assert committed_version(sandbox) == "1.1.0"


def test_primary_commits_and_pushes_are_refused(sandbox: Sandbox) -> None:
    """The primary branch only changes through pull requests."""
    sandbox.change()
    result = sandbox.git("commit", "-q", "-m", "direct", check=False)
    assert result.returncode and "every change needs its own branch" in result.stderr
    sandbox.git("switch", "-q", "-c", "topic")
    sandbox.git("commit", "-q", "-m", "moved")
    assert committed_version(sandbox) == "1.0.1"
    pushed = sandbox.git("push", "origin", f"topic:{PRIMARY}", check=False)
    assert pushed.returncode and "open a pull request" in pushed.stderr
    deleted = sandbox.git("push", "origin", f":{PRIMARY}", check=False)
    assert deleted.returncode
    sandbox.git("push", "-q", "origin", "topic")


def test_branch_rebumps_after_another_pull_request_merges(sandbox: Sandbox) -> None:
    """Merging an advanced primary branch takes a fresh increment above it."""
    sandbox.git("switch", "-q", "-c", "first")
    sandbox.commit("first")
    sandbox.git("switch", "-q", "-c", "second", PRIMARY)
    sandbox.change("other.txt", "other\n")
    sandbox.git("commit", "-q", "-m", "second")
    assert committed_version(sandbox) == "1.0.1"
    sandbox.publish("first")
    merged = sandbox.git("merge", "-q", "--no-edit", f"origin/{PRIMARY}", check=False)
    assert merged.returncode and "git commit --no-edit" in merged.stderr
    sandbox.git("commit", "-q", "--no-edit")
    assert committed_version(sandbox) == "1.0.2"
    assert len(sandbox.git("show", "-s", "--format=%P").stdout.split()) == 2
    assert (sandbox.path / "app.txt").read_text() == "one\nchange\n"


def test_minor_merged_first_lifts_patch_branch(sandbox: Sandbox) -> None:
    """A patch branch rebases its increment onto a newer minor via the merge driver."""
    sandbox.git("switch", "-q", "-c", "feature")
    sandbox.tool("kind", "minor")
    sandbox.commit("feature")
    sandbox.git("switch", "-q", "-c", "fix", PRIMARY)
    sandbox.change("other.txt", "other\n")
    sandbox.git("commit", "-q", "-m", "fix")
    sandbox.publish("feature")
    assert sandbox.git("merge", "-q", "--no-edit", f"origin/{PRIMARY}", check=False).returncode
    sandbox.git("commit", "-q", "--no-edit")
    assert committed_version(sandbox) == "1.1.1"


def test_rebase_does_not_bump_and_classify_restores(sandbox: Sandbox) -> None:
    """Rebased commits keep their versions; a staged increment repairs the branch."""
    sandbox.git("switch", "-q", "-c", "first")
    sandbox.commit("first")
    sandbox.git("switch", "-q", "-c", "second", PRIMARY)
    sandbox.change("other.txt", "other\n")
    sandbox.git("commit", "-q", "-m", "second")
    sandbox.publish("first")
    sandbox.git("rebase", "-q", f"origin/{PRIMARY}")
    assert committed_version(sandbox) == "1.0.1"
    assert sandbox.tool("check", "--base", f"origin/{PRIMARY}", check=False).returncode
    sandbox.tool("kind", "patch")
    sandbox.git("commit", "-q", "-m", "Take a new patch")
    assert committed_version(sandbox) == "1.0.2"
    assert sandbox.tool("check", "--base", f"origin/{PRIMARY}").returncode == 0


def test_empty_amend_and_retry_do_not_bump(sandbox: Sandbox) -> None:
    """No version-only commits, and repeated attempts keep the same version."""
    sandbox.git("switch", "-q", "-c", "topic")
    sandbox.git("commit", "-q", "--allow-empty", "-m", "empty")
    assert committed_version(sandbox) == "1.0.0"
    assert sandbox.git("commit", "-q", "-m", "nothing", check=False).returncode
    sandbox.commit()
    sandbox.change()
    sandbox.git("commit", "-q", "--amend", "--no-edit")
    assert committed_version(sandbox) == "1.0.1"
    sandbox.change()
    sandbox.git("-c", "core.editor=false", "commit", check=False)
    assert "1.0.1" in sandbox.staged()
    sandbox.git("commit", "-q", "-m", "retry")
    assert committed_version(sandbox) == "1.0.1"


def test_partial_staging_and_unstaged_version_file_edits(sandbox: Sandbox) -> None:
    """Only staged content and the version value are committed."""
    sandbox.git("switch", "-q", "-c", "topic")
    sandbox.change()
    (sandbox.path / "app.txt").write_text("one\nchange\nunstaged\n")
    (sandbox.path / SOURCE).write_text(source("1.0.0", "NOTE = 1\n"))
    sandbox.git("commit", "-q", "-m", "partial")
    assert sandbox.git("show", f"HEAD:{SOURCE}").stdout == source("1.0.1")
    assert (sandbox.path / SOURCE).read_text() == source("1.0.1", "NOTE = 1\n")
    assert "unstaged" not in sandbox.git("show", "HEAD:app.txt").stdout
    assert "unstaged" in (sandbox.path / "app.txt").read_text()


def test_selected_path_commit_keeps_index_in_step(sandbox: Sandbox) -> None:
    """A commit of named paths leaves no stale version in the real index."""
    sandbox.git("switch", "-q", "-c", "topic")
    (sandbox.path / "app.txt").write_text("selected\n")
    sandbox.git("commit", "-q", "-m", "selected", "--", "app.txt")
    assert committed_version(sandbox) == "1.0.1"
    assert sandbox.git("status", "--porcelain").stdout == ""


def test_major_requires_manual_override(sandbox: Sandbox) -> None:
    """Major edits are refused unless explicitly overridden for one commit."""
    sandbox.git("switch", "-q", "-c", "major")
    sandbox.change(SOURCE, source("2.0.0"))
    result = sandbox.git("commit", "-q", "-m", "major", check=False)
    assert result.returncode and "appVersioning.manual" in result.stderr
    sandbox.git("-c", "appVersioning.manual=true", "commit", "-q", "-m", "major")
    assert committed_version(sandbox) == "2.0.0"
    sandbox.commit()
    assert committed_version(sandbox) == "2.0.0"


def test_check_command(sandbox: Sandbox) -> None:
    """CI's check passes only when the branch is above its base."""
    sandbox.git("switch", "-q", "-c", "topic")
    sandbox.git("commit", "-q", "--allow-empty", "-m", "empty")
    assert sandbox.tool("check", "--base", f"origin/{PRIMARY}", check=False).returncode
    sandbox.commit()
    assert sandbox.tool("check", "--base", f"origin/{PRIMARY}").returncode == 0


def test_merge_driver_keeps_other_edits_and_real_conflicts(sandbox: Sandbox) -> None:
    """Non-version edits merge normally; overlapping edits still conflict."""
    sandbox.git("switch", "-q", "-c", "left")
    sandbox.change(SOURCE, source("1.0.0", "LEFT = 1\n"))
    sandbox.git("commit", "-q", "-m", "left")
    sandbox.git("switch", "-q", "-c", "right", PRIMARY)
    sandbox.tool("kind", "minor")
    sandbox.change(SOURCE, "# header\n" + source("1.0.0"))
    sandbox.git("commit", "-q", "-m", "right")
    sandbox.git("merge", "-q", "--no-edit", "left")
    assert sandbox.git("show", f"HEAD:{SOURCE}").stdout == "# header\n" + source(
        "1.1.0", "LEFT = 1\n"
    )
    sandbox.git("switch", "-q", "-c", "clash", PRIMARY)
    sandbox.change(SOURCE, source("1.0.0", "LEFT = 2\n"))
    sandbox.git("commit", "-q", "-m", "clash")
    assert sandbox.git("merge", "--no-edit", "left", check=False).returncode
    assert "<<<<<<<" in (sandbox.path / SOURCE).read_text()


def test_install_is_repeatable_and_respects_foreign_hooks(sandbox: Sandbox) -> None:
    """Reinstalling succeeds, legacy hooks are upgraded, foreign hooks are kept."""
    sandbox.tool("install")
    hooks: Path = Path(
        sandbox.git("rev-parse", "--path-format=absolute", "--git-path", "hooks").stdout.strip()
    )
    (hooks / "commit-msg").write_text("#!/bin/sh\nexit 0\n")
    assert sandbox.tool("install", check=False).returncode
    (hooks / "commit-msg").unlink()
    assert sandbox.tool("install").returncode == 0


def test_install_upgrades_legacy_hooks(sandbox: Sandbox) -> None:
    """Hooks from the earlier batch-versioning tool are replaced or removed."""
    hooks: Path = Path(
        sandbox.git("rev-parse", "--path-format=absolute", "--git-path", "hooks").stdout.strip()
    )
    legacy: str = "#!/bin/sh\n# Managed by UnlockShortcut app versioning.\nexit 1\n"
    (hooks / "prepare-commit-msg").write_text(legacy)
    (hooks / "pre-commit").write_text(legacy)
    managed: Path = sandbox.path / ".git" / "versioning-hooks"
    managed.mkdir()
    (managed / "post-commit").write_text(legacy)
    sandbox.git("config", "core.hooksPath", str(managed))
    stem: str = Path(SCRIPT).stem
    driver: str = f"merge.{MERGE_DRIVER}.driver"
    sandbox.git("config", driver, f'python -m scripts.{stem} merge "%O" "%A" "%B"')
    sandbox.tool("install")
    assert SCRIPT in sandbox.git("config", "--get", driver).stdout
    assert sandbox.git("config", "--get", "core.hooksPath", check=False).stdout == ""
    assert not (hooks / "prepare-commit-msg").exists()
    assert not (managed / "post-commit").exists()
    sandbox.git("switch", "-q", "-c", "topic")
    sandbox.commit()
    assert committed_version(sandbox) == "1.0.1"
