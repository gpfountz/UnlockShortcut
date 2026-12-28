# SPDX-FileCopyrightText: 2026 Greg Pfountz
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE for license terms and the warranty disclaimer.
from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from unlockshortcut.backup import (
    START_BACKUP_COMMAND,
    STATUS_COMMAND,
    STOP_BACKUP_COMMAND,
    BackupOutcome,
    BackupScheduler,
    latest_outcome,
    outcome_command,
)
from unlockshortcut.state import StateStore

RUNNING_STATUS: str = "Backup session status:\n{\n    Running = 1;\n}\n"
IDLE_STATUS: str = "Backup session status:\n{\n    Running = 0;\n}\n"
# Result lines copied from the macOS log on December 24, 2026.
LOG_PREFIX: str = "backupd[19977:15126b] [com.apple.TimeMachine:BackupDispatching] "
REQUESTED_LOG: str = (
    f"2026-12-24 15:24:01.395 I  {LOG_PREFIX}Backup requested to next destination in rotation. "
    "specifiedOptions: TMBackupOptions(rawValue: 1)\n"
)
SUCCEEDED_LOG: str = (
    f"2026-12-24 10:38:32.040 I  {LOG_PREFIX}Backup succeeded\nElapsed time: About 23 minutes\n"
)
CANCELLED_LOG: str = (
    f"2026-12-24 15:23:54.776 I  {LOG_PREFIX}Backup cancelled: BACKUP_CANCELED (22)\n"
)
FAILED_LOG: str = (
    f"2026-12-24 15:24:03.837 E  {LOG_PREFIX}Backup failed: "
    "BACKUP_FAILED_DISCONNECTED_NETWORK (26)\n"
    'underlying error: Error Domain=com.apple.backupd.ErrorDomain Code=19 "(null)"\n'
)
DROPPED_LOG: str = (
    f"2026-12-24 09:58:25.706 E  {LOG_PREFIX}Backup failed: "
    "BACKUP_IN_PROGRESS_REQUEST_DROPPED (46)\n"
)


class FakeTmutil:
    """Simulate tmutil, which reports success even for requests macOS drops."""

    def __init__(self, running: bool = False, start_return_code: int = 0) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.running: bool = running
        self.drops_requests: bool = False
        self.start_return_code: int = start_return_code
        self.log_output: str = SUCCEEDED_LOG

    @property
    def start_count(self) -> int:
        """Return how many backups were requested."""
        return self.commands.count(START_BACKUP_COMMAND)

    def __call__(self, command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        """Return a completed process for one recorded tmutil command."""
        self.commands.append(tuple(command))
        if tuple(command) == START_BACKUP_COMMAND and self.start_return_code == 0:
            self.running = self.running or not self.drops_requests
        status: str = RUNNING_STATUS if self.running else IDLE_STATUS
        return_code: int = self.start_return_code if tuple(command) == START_BACKUP_COMMAND else 0
        stdout: str = status if tuple(command) == STATUS_COMMAND else ""
        if command[0] == "/usr/bin/log":
            stdout = self.log_output
        return subprocess.CompletedProcess(command, return_code, stdout=stdout, stderr="error")


class FakeClock:
    """A settable wall clock."""

    def __init__(self) -> None:
        self.now: float = 1_000_000.0

    def __call__(self) -> float:
        """Return the current fake time."""
        return self.now


def _scheduler(tmutil: FakeTmutil, clock: FakeClock, stop_on_lock: bool = True) -> BackupScheduler:
    return BackupScheduler(60, stop_on_lock, execute=tmutil, clock=clock, sleep=lambda _: None)


def test_starts_first_backup_while_unlocked() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    _scheduler(tmutil, FakeClock()).start_backup_if_due()

    assert tmutil.commands == [STATUS_COMMAND, START_BACKUP_COMMAND, STATUS_COMMAND]


def test_waits_for_interval_between_backups() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    tmutil.running = False
    clock.now += 59 * 60
    scheduler.start_backup_if_due()
    assert tmutil.start_count == 1
    clock.now += 60
    scheduler.start_backup_if_due()

    assert tmutil.start_count == 2


def test_never_starts_backup_while_locked() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock, stop_on_lock=False)

    scheduler.handle_lock()
    clock.now += 24 * 60 * 60
    scheduler.start_backup_if_due()

    assert scheduler.locked
    assert tmutil.commands == []


def test_unlock_starts_overdue_backup() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock, stop_on_lock=False)

    scheduler.start_backup_if_due()
    scheduler.handle_lock()
    tmutil.running = False
    clock.now += 8 * 60 * 60
    scheduler.handle_unlock()

    assert not scheduler.locked
    assert tmutil.start_count == 2


def test_unlock_does_not_start_backup_before_interval() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock, stop_on_lock=False)

    scheduler.start_backup_if_due()
    scheduler.handle_lock()
    clock.now += 10 * 60
    scheduler.handle_unlock()

    assert tmutil.start_count == 1


def test_lock_stops_running_backup() -> None:
    tmutil: FakeTmutil = FakeTmutil(running=True)
    _scheduler(tmutil, FakeClock()).handle_lock()

    assert tmutil.commands == [STATUS_COMMAND, STOP_BACKUP_COMMAND]


def test_lock_leaves_tmutil_alone_when_no_backup_is_running() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    _scheduler(tmutil, FakeClock()).handle_lock()

    assert tmutil.commands == [STATUS_COMMAND]


def test_lock_does_not_stop_backup_when_disabled() -> None:
    tmutil: FakeTmutil = FakeTmutil(running=True)
    _scheduler(tmutil, FakeClock(), stop_on_lock=False).handle_lock()

    assert tmutil.commands == []


def test_failed_start_is_retried_at_next_check() -> None:
    tmutil: FakeTmutil = FakeTmutil(start_return_code=1)
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    clock.now += 5 * 60
    scheduler.start_backup_if_due()

    assert tmutil.start_count == 2


def test_dropped_start_is_retried_at_next_check() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    tmutil.drops_requests = True
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    tmutil.drops_requests = False
    clock.now += 5 * 60
    scheduler.start_backup_if_due()
    clock.now += 5 * 60
    scheduler.start_backup_if_due()

    assert tmutil.start_count == 2


def test_quick_unlock_waits_for_stopping_backup_then_restarts() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    clock.now += 14
    scheduler.handle_lock()
    clock.now += 6
    scheduler.handle_unlock()
    assert tmutil.start_count == 1

    tmutil.running = False
    clock.now += 5 * 60
    scheduler.start_backup_if_due()

    assert tmutil.start_count == 2


def test_backup_started_elsewhere_counts_toward_interval() -> None:
    tmutil: FakeTmutil = FakeTmutil(running=True)
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    tmutil.running = False
    clock.now += 59 * 60
    scheduler.start_backup_if_due()
    assert tmutil.start_count == 0
    clock.now += 60
    scheduler.start_backup_if_due()

    assert tmutil.start_count == 1


def test_unlock_restarts_backup_stopped_on_lock() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    clock.now += 4 * 60
    scheduler.handle_lock()
    tmutil.running = False
    clock.now += 3 * 60
    scheduler.handle_unlock()

    assert tmutil.commands.count(STOP_BACKUP_COMMAND) == 1
    assert tmutil.start_count == 2


def test_unlock_waits_after_lock_when_backup_had_finished() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    tmutil.running = False
    clock.now += 20 * 60
    scheduler.handle_lock()
    clock.now += 60
    scheduler.handle_unlock()

    assert STOP_BACKUP_COMMAND not in tmutil.commands
    assert tmutil.start_count == 1


def test_latest_outcome_reads_real_log_lines() -> None:
    assert latest_outcome(REQUESTED_LOG + SUCCEEDED_LOG) is BackupOutcome.SUCCEEDED
    assert latest_outcome(REQUESTED_LOG + CANCELLED_LOG) is BackupOutcome.CANCELLED
    assert latest_outcome(CANCELLED_LOG + REQUESTED_LOG + FAILED_LOG) is BackupOutcome.FAILED
    assert latest_outcome(SUCCEEDED_LOG + DROPPED_LOG) is BackupOutcome.SUCCEEDED
    assert latest_outcome(REQUESTED_LOG) is BackupOutcome.UNKNOWN


def _run_backup_then_check(log_output: str) -> FakeTmutil:
    """Start a backup, end it with the given log, and check five minutes later."""
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    tmutil.running = False
    tmutil.log_output = log_output
    clock.now += 5 * 60
    scheduler.start_backup_if_due()
    return tmutil


def test_failed_backup_is_retried_at_next_check() -> None:
    tmutil: FakeTmutil = _run_backup_then_check(REQUESTED_LOG + FAILED_LOG)

    assert outcome_command(1_000_000.0) in tmutil.commands
    assert tmutil.start_count == 2


def test_other_results_wait_for_interval() -> None:
    for log_output in (SUCCEEDED_LOG, CANCELLED_LOG, REQUESTED_LOG, ""):
        assert _run_backup_then_check(log_output).start_count == 1


def test_result_is_not_read_while_backup_is_running_or_read_twice() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)
    log_command: tuple[str, ...] = outcome_command(clock.now)

    scheduler.start_backup_if_due()
    clock.now += 5 * 60
    scheduler.start_backup_if_due()
    assert log_command not in tmutil.commands

    tmutil.running = False
    for _check in range(2):
        clock.now += 5 * 60
        scheduler.start_backup_if_due()

    assert tmutil.commands.count(log_command) == 1


def test_restart_waits_while_stopped_backup_disconnects() -> None:
    """Replay December 24: locked 3:23:34 PM, stopped by 3:23:54, unlocked 3:24:01."""
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    scheduler: BackupScheduler = _scheduler(tmutil, clock)

    scheduler.start_backup_if_due()
    clock.now += 11 * 60
    scheduler.handle_lock()
    tmutil.running = False
    clock.now += 27
    scheduler.handle_unlock()
    assert tmutil.start_count == 1

    clock.now += 60
    scheduler.start_backup_if_due()
    assert tmutil.start_count == 1

    clock.now += 5 * 60
    scheduler.start_backup_if_due()
    assert tmutil.start_count == 2


def _local_time(day: int, hour: int, minute: int = 0) -> float:
    """Return a Unix time for a local date and time in December 2026."""
    return datetime(2026, 12, day, hour, minute).timestamp()


def _daily_scheduler(tmutil: FakeTmutil, clock: FakeClock) -> BackupScheduler:
    return BackupScheduler(0, True, execute=tmutil, clock=clock, sleep=lambda _: None, daily=True)


def test_daily_backup_starts_once_per_day() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(26, 9)
    scheduler: BackupScheduler = _daily_scheduler(tmutil, clock)

    scheduler.handle_unlock()
    tmutil.running = False
    clock.now = _local_time(26, 23, 55)
    scheduler.handle_unlock()

    assert tmutil.start_count == 1


def test_daily_backup_is_due_on_next_day_even_within_24_hours() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(26, 22)
    scheduler: BackupScheduler = _daily_scheduler(tmutil, clock)

    scheduler.handle_unlock()
    tmutil.running = False
    clock.now = _local_time(27, 7)
    scheduler.handle_unlock()

    assert tmutil.start_count == 2


def test_daily_failed_backup_is_retried_the_same_day() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(26, 9)
    scheduler: BackupScheduler = _daily_scheduler(tmutil, clock)

    scheduler.handle_unlock()
    tmutil.running = False
    tmutil.log_output = REQUESTED_LOG + FAILED_LOG
    clock.now = _local_time(26, 9, 30)
    scheduler.start_backup_if_due()

    assert tmutil.start_count == 2


def test_daily_backup_stopped_on_lock_restarts_the_same_day() -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(26, 9)
    scheduler: BackupScheduler = _daily_scheduler(tmutil, clock)

    scheduler.handle_unlock()
    scheduler.handle_lock()
    tmutil.running = False
    clock.now = _local_time(26, 12)
    scheduler.handle_unlock()

    assert tmutil.start_count == 2


def _saved_scheduler(
    tmutil: FakeTmutil, clock: FakeClock, state_path: Path, daily: bool
) -> BackupScheduler:
    """Create a scheduler as the daemon does at each start, using a state file."""
    return BackupScheduler(
        0 if daily else 60,
        True,
        execute=tmutil,
        clock=clock,
        sleep=lambda _: None,
        daily=daily,
        store=StateStore(state_path),
    )


@pytest.mark.parametrize(("daily", "due_after"), [(True, 24 * 60 * 60), (False, 60 * 60)])
def test_restart_keeps_schedule(tmp_path: Path, daily: bool, due_after: int) -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(day=28, hour=9)
    state_path: Path = tmp_path / "state.json"

    _saved_scheduler(tmutil, clock, state_path, daily).start_backup_if_due()
    tmutil.running = False
    clock.now += 30 * 60
    _saved_scheduler(tmutil, clock, state_path, daily).start_backup_if_due()
    clock.now += 5 * 60
    _saved_scheduler(tmutil, clock, state_path, daily).start_backup_if_due()
    assert tmutil.start_count == 1

    clock.now = _local_time(day=28, hour=9) + due_after
    _saved_scheduler(tmutil, clock, state_path, daily).start_backup_if_due()
    assert tmutil.start_count == 2


@pytest.mark.parametrize("log_output", [FAILED_LOG, CANCELLED_LOG, REQUESTED_LOG, ""])
def test_restart_retries_interrupted_backup_once(tmp_path: Path, log_output: str) -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(day=28, hour=9)
    state_path: Path = tmp_path / "state.json"

    _saved_scheduler(tmutil, clock, state_path, daily=True).start_backup_if_due()
    tmutil.running = False
    tmutil.log_output = log_output
    clock.now += 5 * 60
    restarted: BackupScheduler = _saved_scheduler(tmutil, clock, state_path, daily=True)
    restarted.start_backup_if_due()
    assert tmutil.start_count == 2

    tmutil.running = False
    tmutil.log_output = ""
    clock.now += 5 * 60
    restarted.start_backup_if_due()
    assert tmutil.start_count == 2


def test_restart_waits_for_backup_still_running(tmp_path: Path) -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(day=28, hour=9)
    state_path: Path = tmp_path / "state.json"

    _saved_scheduler(tmutil, clock, state_path, daily=True).start_backup_if_due()
    restarted: BackupScheduler = _saved_scheduler(tmutil, clock, state_path, daily=True)
    restarted.start_backup_if_due()
    tmutil.running = False
    clock.now += 5 * 60
    restarted.start_backup_if_due()

    assert tmutil.start_count == 1


def test_backup_stopped_on_lock_is_due_after_restart(tmp_path: Path) -> None:
    tmutil: FakeTmutil = FakeTmutil()
    clock: FakeClock = FakeClock()
    clock.now = _local_time(day=28, hour=9)
    state_path: Path = tmp_path / "state.json"
    scheduler: BackupScheduler = _saved_scheduler(tmutil, clock, state_path, daily=True)

    scheduler.start_backup_if_due()
    scheduler.handle_lock()
    tmutil.running = False
    assert "time_machine" not in json.loads(state_path.read_text())

    _saved_scheduler(tmutil, clock, state_path, daily=True).handle_unlock()
    assert tmutil.start_count == 2


@pytest.mark.parametrize(
    "saved", ["not an object", {"last_started": 5}, {"last_started": "2099-01-01T00:00:00-05:00"}]
)
def test_unusable_saved_schedule_leaves_backup_due(tmp_path: Path, saved: object) -> None:
    tmutil: FakeTmutil = FakeTmutil()
    state_path: Path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"time_machine": saved}))

    _saved_scheduler(tmutil, FakeClock(), state_path, daily=False).start_backup_if_due()

    assert tmutil.start_count == 1


def test_backup_continues_when_schedule_cannot_be_saved(tmp_path: Path) -> None:
    tmutil: FakeTmutil = FakeTmutil()
    blocked_directory: Path = tmp_path / "file"
    blocked_directory.write_text("")
    scheduler: BackupScheduler = _saved_scheduler(
        tmutil, FakeClock(), blocked_directory / "state.json", daily=True
    )

    scheduler.start_backup_if_due()
    scheduler.start_backup_if_due()

    assert tmutil.start_count == 1
