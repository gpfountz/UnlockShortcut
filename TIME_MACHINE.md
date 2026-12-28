<!-- SPDX-FileCopyrightText: 2026 Greg Pfountz -->
<!-- SPDX-License-Identifier: GPL-3.0-only -->

# Time Machine backups while unlocked

UnlockShortcut can replace macOS's automatic Time Machine schedule with one that
starts backups only while your screen is unlocked. It is off by default.

## Why

macOS runs scheduled backups during brief dark wakes while the lid is closed.
A network backup that is still running when the Mac falls back asleep loses its
SMB connection, and macOS then reports "Disk Not Ejected Properly". Backups that
do finish while the Mac is locked are usually marked as failed anyway, because
some encrypted files can't be read while the Mac is locked.

## How it works

- Backups are due either once per day (`time_machine_daily = true`) or every
  `backup_interval_minutes`. In daily mode, the first unlock of each local
  calendar day starts the backup, like the daily Shortcuts, and no other backup
  starts that day unless one fails or is stopped.
- Every five minutes, and at each unlock, UnlockShortcut runs
  `/usr/bin/tmutil startbackup --auto` if the screen is unlocked and a backup is
  due. A backup counts as started only once `tmutil status` shows it running;
  otherwise UnlockShortcut tries again at the next check.
- When a backup ends, the next check reads its result from the macOS log. If it
  failed, UnlockShortcut starts another right away instead of waiting for the
  interval or the next day. While the backup disk can't be reached, that means a new attempt every
  five minutes. A backup you cancel yourself still waits for the interval or the next day.
- If another backup, such as one from **Back Up Now**, is already running when one
  is due, UnlockShortcut counts it instead of starting a second.
- Nothing is started while the screen is locked, including during dark wakes.
- With `stop_backup_on_lock = true` (the default), locking the screen or closing
  the lid runs `tmutil stopbackup` if `tmutil status` reports a running backup.
  macOS then shows a "Backup Not Completed… was skipped" notification, and the
  next unlock restarts the backup without waiting for the interval. Stopping the
  backup and disconnecting its disk can take over a minute, so after a lock and
  unlock within two minutes the restart waits for the next five-minute check.
- The daemon assumes the screen is unlocked when it starts, which is the case at
  login and during deployment.
- The daily or interval schedule is saved under `time_machine` in
  `~/.config/UnlockShortcut/state.json`, beside the daily Shortcut progress, so a
  restart or deployment does not start an extra backup. If a backup was running
  when the daemon stopped, it counts only if the macOS log shows that it succeeded;
  otherwise another one starts.

The schedule depends on the screen locking when the lid closes or the display
sleeps. Check **System Settings > Lock Screen > Require password after screen
saver begins or display is turned off**.

## Turn it on

1. Turn off the macOS automatic schedule. This keeps the backup destination and
   history; manual and UnlockShortcut-started backups still run.

   ```zsh
   sudo tmutil disable
   ```

2. Add these lines to `~/.config/UnlockShortcut/config.toml`:

   ```toml
   time_machine_daily = true
   stop_backup_on_lock = true
   ```

   For backups at a fixed interval instead, leave out `time_machine_daily` and set
   `backup_interval_minutes`, for example `60`.

3. Restart the daemon with `./scripts/restart.sh`.

Activity is logged to `~/.config/UnlockShortcut/unlockshortcut.log`.

## Turn it off

Set `time_machine_daily = false` and `backup_interval_minutes = 0` (or remove
both lines), restart the daemon, and
turn the macOS schedule back on:

```zsh
sudo tmutil enable
```

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `time_machine_daily` | `false` | Start one backup per day, at the first unlock; overrides `backup_interval_minutes` |
| `backup_interval_minutes` | `0` | Minutes between backups while unlocked; `0` with `time_machine_daily = false` disables the feature |
| `stop_backup_on_lock` | `true` | Stop a running backup when the screen locks |
| `lock_notification` | `com.apple.screenIsLocked` | Private macOS lock notification, configurable like `unlock_notification` |
