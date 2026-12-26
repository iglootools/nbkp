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
- rsync 3.0+ (macOS ships with openrsync which is not supported — install GNU
  rsync via `brew install rsync`)
- `btrfs-progs` (only if using btrfs snapshots)
- `zfsutils-linux` or your distribution's equivalent (only if using ZFS
  snapshots). On Debian, `zfs` is in `/usr/sbin`, which only root has in its
  `PATH`: `sudo ln -s /usr/sbin/zfs /usr/local/bin/zfs`
- `xfsprogs` (only if using reflink snapshots on XFS), so that preflight can
  tell whether the filesystem supports them
- git and ssh (only for git and GitHub syncs), on the host that holds their
  destination
- [rclone](https://rclone.org/install/) (only for rclone syncs), on the host
  that holds their endpoint
- The dump tools of your databases (only for database syncs), on the host that
  holds their destination: see
  [Database Sync](./config-reference.md#syncsslug--database-sync)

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

**Without it, each hard-link snapshot on a Windows drive takes the space of a
full copy**: files have no permissions there, so rsync takes them all as
changed. It copies them on the drive itself, and never sends their content
again. `nbkp preflight check` warns about it.

To do without permissions instead, leave them out of the comparison. Snapshots
then share their unchanged files, but a restored file has lost its permissions:

```yaml
syncs:
  documents:
    rsync-options:
      extra-options: ["--no-perms"]
```

`checksum: true` does not help: a file whose permissions differ is copied even
if its content is the same, since files that share their space share their
permissions too.

What to expect:

- **Windows drives are under `/mnt`**: `C:` is `/mnt/c`. Use hard-link snapshots
  there, or none. btrfs and reflink snapshots need a Linux filesystem.
- **WSL2 has no ZFS**, so ZFS snapshots work only on a remote host.
- **USB drives are not tested.** WSL2 sees one with a Linux filesystem or LUKS
  only once it is
  [attached with usbipd](https://learn.microsoft.com/windows/wsl/connect-usb).
- **Schedule runs with the Windows Task Scheduler**, not cron: WSL stops when
  nothing uses it, and cron with it. A task that runs
  `wsl.exe --distribution Ubuntu -- nbkp run` starts WSL if needed. nbkp's own
  tests do not cover this.
- **The [system keyring](usage.md#set-up-credentials) is not tested** either.
  WSL2 comes without one.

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
| `github` | `PyGithub`, `requests` | GitHub syncs (`type: github`). |
| `docker` | `docker` | `nbkp demo seed --docker` for manual testing against a Docker container. |

Install with a single extra:

```bash
uv tool install 'nbkp[keyring]'
```

Install with all extras:

```bash
uv tool install 'nbkp[keyring,github,docker]'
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

nbkp supports tab completion for Bash, Zsh, Fish, and PowerShell.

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
