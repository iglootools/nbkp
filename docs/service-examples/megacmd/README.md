# MEGAcmd as a Service

Find here the files that run MEGAcmd as a service of your user, for rclone syncs
to MEGA. The [tutorial](../../tutorials/mega.md) installs the ones that start it
on demand, step by step.

| | On demand | Always |
|---|---|---|
| macOS, launchd | [macos/on-demand/](macos/on-demand/) | [macos/always/](macos/always/) |
| Linux, systemd | [linux/on-demand/](linux/on-demand/) | [linux/always/](linux/always/) |

- **On demand,** rclone connects to port 4443 and MEGAcmd serves on port 4444:
  `mega-webdav --port=4444 <folder>`. It stops ten minutes after the last
  connection. On macOS, what goes wrong is in
  `~/Library/Logs/megacmd-on-demand.log`.
- **Always,** both use port 4443, which is MEGAcmd's own default.
- **On macOS, keep `SoftResourceLimits`:** with the 256 open files that launchd
  allows by default, uploads stall once a few syncs run together, with
  `Too many open files` in `~/.megaCmd/megacmdserver.log`.
- **Sign in first,** by hand. MEGAcmd keeps the session and what it serves until
  you sign out.
- **Any `mega-` command starts MEGAcmd too,** when it is not running. On Linux,
  run `mega-quit` afterward, as systemd cannot take over one that it did not
  start.
