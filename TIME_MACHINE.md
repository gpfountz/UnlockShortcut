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

- Every five minutes, and at each unlock, UnlockShortcut runs
  `/usr/bin/tmutil startbackup --auto` if the screen is unlocked and
  `backup_interval_minutes` have passed since it last started a backup. The
  interval begins only once `tmutil status` shows the backup running; otherwise
  UnlockShortcut tries again at the next check.
- When a backup ends, the next check reads its result from the macOS log. If it
  failed, UnlockShortcut starts another right away instead of waiting for the
  interval. While the backup disk can't be reached, that means a new attempt every
  five minutes. A backup you cancel yourself still waits for the interval.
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
   backup_interval_minutes = 60
   stop_backup_on_lock = true
   ```

3. Restart the daemon with `./scripts/restart.sh`.

Activity is logged to `~/.config/UnlockShortcut/unlockshortcut.log`.

## Turn it off

Set `backup_interval_minutes = 0` (or remove the line), restart the daemon, and
turn the macOS schedule back on:

```zsh
sudo tmutil enable
```

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `backup_interval_minutes` | `0` | Minutes between backups while unlocked; `0` disables the feature |
| `stop_backup_on_lock` | `true` | Stop a running backup when the screen locks |
| `lock_notification` | `com.apple.screenIsLocked` | Private macOS lock notification, configurable like `unlock_notification` |
