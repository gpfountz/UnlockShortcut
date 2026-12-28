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
Backups can be due at a fixed interval or once per local calendar day. The
schedule is saved in the state file, so it survives a restart of the daemon.
"""

from __future__ import annotations

import logging
import subprocess
import time
from collections.abc import Callable
from datetime import date, datetime
from enum import Enum
from typing import Final

from .state import StateStore

TMUTIL_EXECUTABLE: Final[str] = "/usr/bin/tmutil"
START_BACKUP_COMMAND: Final[tuple[str, ...]] = (TMUTIL_EXECUTABLE, "startbackup", "--auto")
STOP_BACKUP_COMMAND: Final[tuple[str, ...]] = (TMUTIL_EXECUTABLE, "stopbackup")
STATUS_COMMAND: Final[tuple[str, ...]] = (TMUTIL_EXECUTABLE, "status")
RUNNING_MARKER: Final[str] = "Running = 1;"
SECONDS_PER_MINUTE: Final[int] = 60
START_CONFIRMATION_ATTEMPTS: Final[int] = 5
START_CONFIRMATION_DELAY_SECONDS: Final[float] = 1.0
STOP_SETTLE_SECONDS: Final[float] = 120.0
LOG_EXECUTABLE: Final[str] = "/usr/bin/log"
OUTCOME_PREDICATE: Final[str] = (
    'subsystem == "com.apple.TimeMachine" AND category == "BackupDispatching"'
)
SUCCEEDED_MARKER: Final[str] = "] Backup succeeded"
FAILED_MARKER: Final[str] = "] Backup failed:"
CANCELLED_MARKER: Final[str] = "] Backup cancelled:"
DROPPED_REQUEST_MARKER: Final[str] = "BACKUP_IN_PROGRESS_REQUEST_DROPPED"
STATE_KEY: Final[str] = "time_machine"
LAST_STARTED_KEY: Final[str] = "last_started"
UNCHECKED_SINCE_KEY: Final[str] = "result_pending_since"


class BackupOutcome(Enum):
    """The result macOS logged for a finished backup."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


OUTCOME_MARKERS: Final[dict[str, BackupOutcome]] = {
    SUCCEEDED_MARKER: BackupOutcome.SUCCEEDED,
    FAILED_MARKER: BackupOutcome.FAILED,
    CANCELLED_MARKER: BackupOutcome.CANCELLED,
}


def local_date(timestamp: float) -> date:
    """Return the local calendar date of a Unix time."""
    return datetime.fromtimestamp(timestamp).date()


def timestamp_text(timestamp: float) -> str:
    """Return a Unix time as local ISO 8601 text with its UTC offset."""
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec="seconds")


def saved_timestamp(value: object, now: float) -> float | None:
    """Return the Unix time in saved text, or None if it is unusable.

    A time in the future, such as one saved before the clock was corrected, is
    rejected because it could postpone backups indefinitely.
    """
    if not isinstance(value, str):
        return None
    try:
        timestamp: float = datetime.fromisoformat(value).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return timestamp if timestamp <= now else None


def outcome_command(since: float) -> tuple[str, ...]:
    """Return the command that reads backup results logged since a Unix time."""
    return (
        LOG_EXECUTABLE,
        "show",
        "--start",
        f"@{int(since)}",
        "--info",
        "--style",
        "compact",
        "--predicate",
        OUTCOME_PREDICATE,
    )


def latest_outcome(log_output: str) -> BackupOutcome:
    """Return the last backup result in macOS log output.

    A request dropped because another backup was running is also logged as a
    failure, but it says nothing about the running backup, so it is ignored.
    """
    for line in reversed(log_output.splitlines()):
        if DROPPED_REQUEST_MARKER in line:
            continue
        for marker, outcome in OUTCOME_MARKERS.items():
            if marker in line:
                return outcome
    return BackupOutcome.UNKNOWN


class BackupScheduler:
    """Starts Time Machine backups at an interval or daily, but only while unlocked."""

    def __init__(
        self,
        interval_minutes: int,
        stop_on_lock: bool,
        execute: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        daily: bool = False,
        store: StateStore | None = None,
    ) -> None:
        """Create a scheduler that assumes the session starts unlocked.

        With ``daily`` set, a backup is due once per local calendar day and
        ``interval_minutes`` is ignored. The daemon starts at login, when the
        session is unlocked. Wall-clock time is used because the monotonic clock
        stops advancing while the Mac sleeps. The schedule resumes from ``store``
        and is saved there; without one it lasts only as long as the scheduler.
        """
        self._interval_seconds: int = interval_minutes * SECONDS_PER_MINUTE
        self._daily: bool = daily
        self._stop_on_lock: bool = stop_on_lock
        self._execute: Callable[..., subprocess.CompletedProcess[str]] = execute
        self._clock: Callable[[], float] = clock
        self._sleep: Callable[[float], None] = sleep
        self._locked: bool = False
        self._last_seen_stopping: float | None = None
        self._last_started: float | None = None
        self._unchecked_since: float | None = None
        self._store: StateStore | None = store
        self._restore_schedule()
        self._ran_before_restart: bool = self._unchecked_since is not None

    def _restore_schedule(self) -> None:
        """Load the saved schedule, leaving a backup due when nothing usable is saved."""
        if self._store is None:
            return
        saved: object | None = self._store.read().get(STATE_KEY)
        if not isinstance(saved, dict):
            return
        now: float = self._clock()
        self._last_started = saved_timestamp(saved.get(LAST_STARTED_KEY), now)
        self._unchecked_since = saved_timestamp(saved.get(UNCHECKED_SINCE_KEY), now)

    def _set_schedule(self, last_started: float | None, unchecked_since: float | None) -> None:
        """Change the schedule and save it, continuing in memory if saving fails."""
        self._last_started = last_started
        self._unchecked_since = unchecked_since
        self._ran_before_restart = False
        if self._store is None:
            return
        times: dict[str, float | None] = {
            LAST_STARTED_KEY: last_started,
            UNCHECKED_SINCE_KEY: unchecked_since,
        }
        saved: dict[str, str] = {
            key: timestamp_text(value) for key, value in times.items() if value is not None
        }
        try:
            self._store.update({STATE_KEY: saved or None})
        except OSError:
            logging.exception("Unable to save the Time Machine schedule")

    @property
    def locked(self) -> bool:
        """Return whether the scheduler believes the screen is locked."""
        return self._locked

    def _run_command(self, command: tuple[str, ...]) -> subprocess.CompletedProcess[str] | None:
        """Run one command, returning its result only when it succeeded."""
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
        result: subprocess.CompletedProcess[str] | None = self._run_command(STATUS_COMMAND)
        return result is not None and RUNNING_MARKER in result.stdout

    def _backup_is_due(self) -> bool:
        """Return whether a backup is due.

        In daily mode a backup is due until one starts on the current local day;
        otherwise it is due once the interval has elapsed since the last start.
        A failed or stopped backup clears the last start, so it is due again.
        """
        if self._last_started is None:
            return True
        if self._daily:
            return local_date(self._last_started) != local_date(self._clock())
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
        now: float = self._clock()
        if self._last_seen_stopping is not None:
            logging.info("Previous Time Machine backup is still stopping; will check again")
            self._last_seen_stopping = now
            return
        logging.info("A Time Machine backup is already running; not starting another")
        self._record_started(now)

    def _record_started(self, since: float) -> None:
        """Begin the interval and remember to check this backup's result."""
        self._set_schedule(last_started=self._clock(), unchecked_since=since)

    def _stop_is_settling(self) -> bool:
        """Return whether macOS may still be disconnecting a stopped backup's disk.

        A backup started during that cleanup fails as the disk is unmounted.
        """
        if self._last_seen_stopping is None:
            return False
        return self._clock() - self._last_seen_stopping < STOP_SETTLE_SECONDS

    def _check_finished_backup(self) -> None:
        """Make another backup due if the last one ended in failure.

        A backup the user cancelled, or one with no logged result, keeps its
        interval so that it is not restarted every few minutes. A backup that was
        running when the daemon last stopped counts only if it succeeded, because
        a shutdown may have interrupted it.
        """
        if self._unchecked_since is None or self._backup_is_running():
            return
        result: subprocess.CompletedProcess[str] | None = self._run_command(
            outcome_command(self._unchecked_since)
        )
        outcome: BackupOutcome = (
            BackupOutcome.UNKNOWN if result is None else latest_outcome(result.stdout)
        )
        interrupted: bool = self._ran_before_restart and outcome is not BackupOutcome.SUCCEEDED
        if outcome is BackupOutcome.FAILED:
            logging.warning("Time Machine backup failed; another is due now")
        elif interrupted:
            logging.warning("Time Machine backup may have been interrupted; another is due now")
        else:
            logging.info("Time Machine backup result: %s", outcome.value)
        needs_retry: bool = outcome is BackupOutcome.FAILED or interrupted
        self._set_schedule(None if needs_retry else self._last_started, unchecked_since=None)

    def _request_backup(self) -> None:
        """Request a backup, starting the interval only once it is seen running."""
        logging.info("Starting Time Machine backup")
        requested_at: float = self._clock()
        if self._run_command(START_BACKUP_COMMAND) is None:
            return
        if self._backup_start_is_confirmed():
            self._record_started(requested_at)
        else:
            logging.warning("Time Machine backup did not start; will check again")

    def start_backup_if_due(self) -> None:
        """Start a backup when unlocked, due, and clear of any other backup."""
        if self._locked:
            logging.debug("Screen locked; not starting a Time Machine backup")
            return
        self._check_finished_backup()
        if not self._backup_is_due():
            return
        if self._backup_is_running():
            self._handle_backup_already_running()
            return
        if self._stop_is_settling():
            logging.info("Previous Time Machine backup just stopped; will check again")
            return
        self._last_seen_stopping = None
        self._request_backup()

    def handle_lock(self) -> None:
        """Record the locked session and optionally stop a running backup.

        A stopped backup no longer counts toward the interval, so a
        replacement starts at the first unlock or periodic check after it has
        finished stopping and macOS has had time to disconnect its disk.
        """
        self._locked = True
        if self._stop_on_lock and self._backup_is_running():
            logging.info("Screen locked; stopping the running Time Machine backup")
            if self._run_command(STOP_BACKUP_COMMAND) is not None:
                self._set_schedule(last_started=None, unchecked_since=None)
                self._last_seen_stopping = self._clock()

    def handle_unlock(self) -> None:
        """Record the unlocked session and start a backup if one is due."""
        self._locked = False
        self.start_backup_if_due()
