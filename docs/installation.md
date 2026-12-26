# Installation

For users installing nbkp: the system requirements, the install command, the
optional extras and shell completion. Then follow [Usage](usage.md) to write a
first config and run it.

<!-- toc -->
**On this page**

- [System Requirements](#system-requirements)
- [Install with uv](#install-with-uv)
  - [Optional Extras](#optional-extras)
- [Shell Completion](#shell-completion)
<!-- tocstop -->

## System Requirements

- Python 3.15 (installed for you by `uv tool install` if your system lacks it —
  see below)
- rsync 3.1+ (macOS ships with openrsync which is not supported — install GNU
  rsync via `brew install rsync`)
- `btrfs-progs` (only if using btrfs snapshots)
- `zfsutils-linux` or your distribution's equivalent (only if using ZFS
  snapshots). On Debian, `zfs` is in `/usr/sbin`, which only root has in its
  `PATH`: `sudo ln -s /usr/sbin/zfs /usr/local/bin/zfs`
- `xfsprogs` (only if using reflink snapshots on XFS), so that preflight can
  tell whether the filesystem supports them
- git 2.9+ and ssh (only for git and GitHub syncs), on the host that holds their
  destination
- [rclone](https://rclone.org/install/) 1.46+ (only for rclone syncs), on the
  host that holds their endpoint
- The dump tools of your databases (only for database syncs), on the host that
  holds their destination: see
  [Database Sync](./config-reference.md#syncsslug--database-sync)

nbkp targets the latest stable Python rather than the one your distribution
ships. See the
[rationale for targeting the latest stable Python](https://github.com/iglootools/common/blob/main/guidelines/project-setup/python-tooling.md#target-the-latest-stable-python-unless-others-install-the-package-1).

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
