# SPDX-FileCopyrightText: 2026 Greg Pfountz
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE for license terms and the warranty disclaimer.
"""Start Time Machine backups only while the user's session is unlocked.

macOS runs its own scheduled backups during brief dark wakes while the lid is
closed. A network backup that is still running when the Mac falls back asleep
loses its SMB connection, which macOS reports as "Disk Not Ejected Properly".
When automatic backups are turned off with ``sudo tmutil disable``, this
scheduler replaces them with backups that start only while the screen is
unlocked, and optionally stops a running backup as soon as the screen locks.
"""

from __future__ import annotations

import logging
import subprocess
import time
from collections.abc import Callable
from typing import Final

TMUTIL_EXECUTABLE: Final[str] = "/usr/bin/tmutil"
START_BACKUP_COMMAND: Final[tuple[str, ...]] = (TMUTIL_EXECUTABLE, "startbackup", "--auto")
STOP_BACKUP_COMMAND: Final[tuple[str, ...]] = (TMUTIL_EXECUTABLE, "stopbackup")
STATUS_COMMAND: Final[tuple[str, ...]] = (TMUTIL_EXECUTABLE, "status")
RUNNING_MARKER: Final[str] = "Running = 1;"
SECONDS_PER_MINUTE: Final[int] = 60
START_CONFIRMATION_ATTEMPTS: Final[int] = 5
START_CONFIRMATION_DELAY_SECONDS: Final[float] = 1.0


class BackupScheduler:
    """Starts Time Machine backups at an interval, but only while unlocked."""

    def __init__(
        self,
        interval_minutes: int,
        stop_on_lock: bool,
        execute: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Create a scheduler that assumes the session starts unlocked.

        The daemon starts at login, when the session is unlocked. Wall-clock time
        is used because the monotonic clock stops advancing while the Mac sleeps.
        """
        self._interval_seconds: int = interval_minutes * SECONDS_PER_MINUTE
        self._stop_on_lock: bool = stop_on_lock
        self._execute: Callable[..., subprocess.CompletedProcess[str]] = execute
        self._clock: Callable[[], float] = clock
        self._sleep: Callable[[float], None] = sleep
        self._locked: bool = False
        self._stop_pending: bool = False
        self._last_started: float | None = None

    @property
    def locked(self) -> bool:
        """Return whether the scheduler believes the screen is locked."""
        return self._locked

    def _run_tmutil(self, command: tuple[str, ...]) -> subprocess.CompletedProcess[str] | None:
        """Run one tmutil command, returning its result only when it succeeded."""
        result: subprocess.CompletedProcess[str] = self._execute(
            list(command), capture_output=True, check=False, text=True
        )
        if result.returncode == 0:
            return result
        logging.error(
            "%s failed (exit %s): %s",
            " ".join(command),
            result.returncode,
            result.stderr.strip(),
        )
        return None

    def _backup_is_running(self) -> bool:
        """Return whether tmutil reports a backup in progress."""
        result: subprocess.CompletedProcess[str] | None = self._run_tmutil(STATUS_COMMAND)
        return result is not None and RUNNING_MARKER in result.stdout

    def _backup_is_due(self) -> bool:
        """Return whether the interval has elapsed since the last started backup."""
        if self._last_started is None:
            return True
        return self._clock() - self._last_started >= self._interval_seconds

    def _backup_start_is_confirmed(self) -> bool:
        """Return whether a requested backup is seen running within a few seconds.

        ``tmutil startbackup`` succeeds even when macOS drops the request, so its
        exit status alone does not show that a backup began.
        """
        for _attempt in range(START_CONFIRMATION_ATTEMPTS):
            if self._backup_is_running():
                return True
            self._sleep(START_CONFIRMATION_DELAY_SECONDS)
        return False

    def _handle_backup_already_running(self) -> None:
        """Wait for a stopping backup, or count any other running backup as this one.

        macOS runs one backup at a time and silently drops further requests.
        """
        if self._stop_pending:
            logging.info("Previous Time Machine backup is still stopping; will check again")
            return
        logging.info("A Time Machine backup is already running; not starting another")
        self._last_started = self._clock()

    def _request_backup(self) -> None:
        """Request a backup, starting the interval only once it is seen running."""
        logging.info("Starting Time Machine backup")
        if self._run_tmutil(START_BACKUP_COMMAND) is None:
            return
        if self._backup_start_is_confirmed():
            self._last_started = self._clock()
        else:
            logging.warning("Time Machine backup did not start; will check again")

    def start_backup_if_due(self) -> None:
        """Start a backup when unlocked, due, and no other backup is running."""
        if self._locked:
            logging.debug("Screen locked; not starting a Time Machine backup")
            return
        if not self._backup_is_due():
            return
        if self._backup_is_running():
            self._handle_backup_already_running()
            return
        self._stop_pending = False
        self._request_backup()

    def handle_lock(self) -> None:
        """Record the locked session and optionally stop a running backup.

        A stopped backup no longer counts toward the interval, so a
        replacement starts at the first unlock or periodic check after it has
        finished stopping, which can take a minute.
        """
        self._locked = True
        if self._stop_on_lock and self._backup_is_running():
            logging.info("Screen locked; stopping the running Time Machine backup")
            if self._run_tmutil(STOP_BACKUP_COMMAND) is not None:
                self._last_started = None
                self._stop_pending = True

    def handle_unlock(self) -> None:
        """Record the unlocked session and start a backup if one is due."""
        self._locked = False
        self.start_backup_if_due()
