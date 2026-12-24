# SPDX-FileCopyrightText: 2026 Greg Pfountz
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE for license terms and the warranty disclaimer.
from __future__ import annotations

import subprocess
from typing import Any

from unlockshortcut.backup import (
    START_BACKUP_COMMAND,
    STATUS_COMMAND,
    STOP_BACKUP_COMMAND,
    BackupScheduler,
)

RUNNING_STATUS: str = "Backup session status:\n{\n    Running = 1;\n}\n"
IDLE_STATUS: str = "Backup session status:\n{\n    Running = 0;\n}\n"


class FakeTmutil:
    """Simulate tmutil, which reports success even for requests macOS drops."""

    def __init__(self, running: bool = False, start_return_code: int = 0) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.running: bool = running
        self.drops_requests: bool = False
        self.start_return_code: int = start_return_code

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
    clock.now += 60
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
