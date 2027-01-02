# Installation

For users installing nbkp: the system requirements, the install command, the
optional extras and shell completion. Then follow [Usage](usage.md) to write a
first config and run it.

<!-- toc -->
**On this page**

- [System Requirements](#system-requirements)
- [Windows, in WSL2](#windows-in-wsl2)
- [Install with uv](#install-with-uv)
  - [Optional Extras](#optional-extras)
- [Shell Completion](#shell-completion)
<!-- tocstop -->

## System Requirements

- Python 3.15 (installed for you by `uv tool install` if your system lacks it —
  see below)
- rsync 3.1+ (macOS ships with openrsync which is not supported — install GNU
  rsync via `brew install rsync`)
- `btrfs-progs` (only if using btrfs snapshots), on the host of the volume that
  has them, as for the next two
- `zfsutils-linux` or your distribution's equivalent (only if using ZFS
  snapshots). On Debian, `zfs` is in `/usr/sbin`, which only root has in its
  `PATH`: `sudo ln -s /usr/sbin/zfs /usr/local/bin/zfs`
- `xfsprogs` (only if using reflink snapshots on XFS), so that preflight can
  tell whether the filesystem supports them
- git 2.9+ and ssh (only for git and forge syncs), on the host that holds their
  destination
- [git-lfs](https://git-lfs.com/) (only for git and forge syncs of repositories
  that use it), on the same host
- [rclone](https://rclone.org/install/) 1.46+ (only for rclone syncs), on the
  host that holds their endpoint
- [restic](https://restic.readthedocs.io/en/stable/020_installation.html)
  0.17.1+ (only for restic syncs), on the host that holds their source. Debian
  12 and Ubuntu 24.04 have an older one. A repository on a remote of rclone
  needs rclone too
- [Borg](https://github.com/borgbackup/borg/releases/tag/2.0.0b25) 2.0.0b25+
  (only for Borg syncs, which are an experiment), on the host that holds their
  source: [how to install it](usage.md#encrypted-backups-with-borg-2)
- The dump tools of your databases (only for database syncs), on the host that
  holds their destination: see
  [Database Sync](./config-reference.md#syncsslug--database-sync)
- What mounts your drives (only if nbkp is to
  [mount them](features.md#mount-management)), on the host of the drive:
  - udisks2 and polkit, on Linux: see [Prerequisites](usage.md#prerequisites)
  - [gocryptfs](usage.md#encrypted-folders) or
    [fscrypt](usage.md#folders-with-fscrypt), for encrypted folders on Linux
  - macOS 26 or later, on a Mac: see
    [Mount management on macOS](usage.md#mount-management-on-macos)
  - VeraCrypt with FUSE-T, for
    [VeraCrypt volumes on a Mac](usage.md#veracrypt-volumes-on-macos)
- Chrome, Edge, Brave or Chromium (only for `ordering graph -o svg` and
  `-o mp4`): see [See the backup graph](usage.md#see-the-backup-graph)

nbkp targets the latest stable Python rather than the one your distribution
ships. See the
[rationale for targeting the latest stable Python](https://github.com/iglootools/common/blob/main/guidelines/project-setup/python-tooling.md#target-the-latest-stable-python-unless-others-install-the-package-1).

## Windows, in WSL2

nbkp does not run on Windows itself, but it runs in
[WSL2](https://learn.microsoft.com/windows/wsl/install), the Linux that Windows
can run. **This is experimental.** The maintainer has no Windows computer and
does not use nbkp there. Only automated tests do, once a week in CI, so
[keep another copy of your data](features.md#production-readiness).

Install Ubuntu in WSL2, then nbkp in Ubuntu as on any Linux. Before the first
backup, let WSL keep file permissions on Windows drives. Add this to
`/etc/wsl.conf` in Ubuntu:

```ini
[automount]
options = "metadata"
```

Then run `wsl --shutdown` in PowerShell, and open Ubuntu again.

**Without it, files on a Windows drive have no permissions of their own**, and
rsync would take them all as changed: each hard-link snapshot would take the
space of a full copy. nbkp recognizes such a drive and runs rsync with
`--no-perms`, so that snapshots share their unchanged files, but a restored file
has lost its permissions. `nbkp preflight check` warns about it. It does so on
WSL2 hosts only, whether nbkp runs there or reaches them over SSH.

- To do without permissions and stop the warning, say so in the config:

  ```yaml
  syncs:
    documents:
      rsync-options:
        extra-options: ["--no-perms"]
  ```

- To compare them all the same, put `--perms` there instead. Each snapshot is
  then a full copy. `checksum: true` does not change that: files that share
  their space share their permissions too.

- To keep permissions without that setting, put the backups in a
  [disk image](usage.md#disk-images) on the drive. It holds a Linux filesystem,
  encrypted or not, and nbkp attaches it for each run.

What to expect:

- **Windows drives are under `/mnt`**: `C:` is `/mnt/c`. Use hard-link snapshots
  there, or none. btrfs and reflink snapshots need a Linux filesystem.

- **WSL2 has no ZFS**, so ZFS snapshots work only on a remote host.

- **WSL2 has no fscrypt**: its kernel is built without what
  [fscrypt](usage.md#folders-with-fscrypt) needs. Use
  [gocryptfs](usage.md#encrypted-folders) for encrypted folders.

- **Drives with a Linux filesystem or LUKS** work once Windows hands them to
  WSL2: with
  [`wsl --mount <disk> --bare`](https://learn.microsoft.com/windows/wsl/wsl2-mount-disk),
  or [with usbipd](https://learn.microsoft.com/windows/wsl/connect-usb) for a
  USB flash drive. The tests do this with a virtual disk, not with a real USB
  drive.

- **Scheduled runs are not properly supported yet.** cron is not reliable: WSL
  stops when nothing uses it, and cron with it. A Windows Task Scheduler task
  that runs `wsl.exe --distribution Ubuntu -- nbkp run` starts WSL if needed,
  but is not tested ([planned](https://github.com/iglootools/nbkp/issues/12)).

- **The [system keyring](usage.md#set-up-credentials) needs a package**, and
  unlocking each time WSL starts. The first time, choose its password. The
  `pkill` line stops a keyring that another program, such as `gh`, has already
  started: that one is locked, and nbkp would wait for it forever.

  ```bash
  sudo apt install gnome-keyring   # once
  read -rsp "Keyring password: " password
  pkill gnome-keyring
  printf %s "$password" | gnome-keyring-daemon --unlock --components=secrets
  unset password
  ```

If you use it, whether it works or not,
[a report helps](features.md#help-make-a-feature-production-ready).

## Install with uv

[uv](https://docs.astral.sh/uv/) installs CLI tools in isolated environments,
keeping your system Python clean:

```bash
uv tool install nbkp
```

If no Python 3.15 is installed, uv downloads a managed one and builds nbkp's
environment on it, leaving your system Python untouched.

[pipx](https://pipx.pypa.io/) does the same thing and is a fine alternative if
you already have it. Substitute `pipx install` for `uv tool install` throughout
this page, and `pipx upgrade` for `uv tool upgrade`. The one command that
differs in name is noted below.

Unlike uv, pipx does not fetch an interpreter for you by default. Point it at a
Python 3.15 you installed yourself, or the install fails on the version
requirement:

```bash
pipx install --python python3.15 nbkp
```

### Optional Extras

nbkp ships with optional extras that pull in additional dependencies:

| Extra | Pulls in | When you need it |
|---|---|---|
| `keyring` | `keyring` | Default `credential-provider: keyring` (passphrases of volumes and credentials from macOS Keychain / Linux SecretService). Not needed for `prompt`, `env`, or `command` providers. |
| `forge` | `PyGithub`, `requests`, `urllib3` | forge syncs (`type: forge`), which mirror the repositories of a GitHub, GitLab or Forgejo account. |
| `docker` | `docker` | `nbkp demo seed --docker` to try nbkp on a backup server in Docker (with `forge` too, unless `--no-forge`), and every `nbkp chaos` command. |

Install with a single extra:

```bash
uv tool install 'nbkp[keyring]'
```

Install with all extras:

```bash
uv tool install 'nbkp[keyring,forge,docker]'
```

Add a package to an existing install without reinstalling
(`pipx inject nbkp keyring`):

```bash
uv tool install nbkp --with keyring
```

Note that the `keyring` extra gives *nbkp* access to the Keychain /
SecretService, but does not put the `keyring` **command** on your PATH. Only the
entry points of the package you installed are exposed, not its dependencies'.
Storing a passphrase with `keyring set nbkp <id>` needs the CLI as well, as its
own app:

```bash
uv tool install keyring
```

Both share the same OS credential store, so it does not matter that they live in
separate tool environments.

To upgrade to the latest version (extras are preserved):

```bash
uv tool upgrade nbkp
```

## Shell Completion

nbkp supports tab completion for Bash, Zsh, Fish, and PowerShell. It completes
the commands, the options, and the names your config defines: the values of
`--sync`, `--volume`, `--host`, `--location` and `--exclude-location`.

Install completion for the shell you run it from, which nbkp detects (run it
from each shell you want completion in):

```bash
nbkp --install-completion
```

To preview the completion script without installing it:

```bash
nbkp --show-completion
```

Restart your shell (or source the relevant config file) for completions to take
effect.
