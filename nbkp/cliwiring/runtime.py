"""
The host I/O a command performs, gathered in one object tests can replace.

The root callback installs the real :class:`Runtime` on the Typer context
unless the caller already put one there; every command reads it with
:func:`runtime_of` and hands its members to the core functions, which take
them as keyword arguments defaulting to the same real implementations.  A
test drives a whole command against fake hosts by passing its own::

    CliRunner().invoke(app, ["run", "-c", path], obj=Runtime(run=fake, ...))

Only the boundaries a command cannot avoid live here: commands on the hosts
holding the volumes, tools on the orchestrator's ``PATH``, rsync, the clock
and platform that name snapshots, where the config files are searched for, and
where credentials and the local user name come from (the ``prompt``
provider's terminal prompt among them), and the lock that
keeps two commands touching the drives and destinations apart.
"""

import getpass
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import typer
from platformdirs import site_config_dir, user_config_dir

from nbkp.clipboard import ClipboardFn, copy_to_clipboard
from nbkp.cliwiring.credentials import prompt_credential
from nbkp.config import (
    ConfigDirFn,
    LoadedConfig,
    SyncsFile,
    find_config_dir,
    load_config_files,
)
from nbkp.credentials import CommandFn, PromptFn, run_captured
from nbkp.ordering.video import RecordRunFn, record_run
from nbkp.paste import UploadFn, upload_text
from nbkp.remote.dispatch import VolumeCommandRunner, WhichFn, run_on_volume
from nbkp.runlock import RunLockFn, hold_run_lock, resolve_run_lock_path
from nbkp.sync.modes import RsyncRunner
from nbkp.syncengine.rsync.command import run_rsync


def utc_now() -> datetime:
    """Return the current time as an aware UTC datetime."""
    return datetime.now(UTC)


def stdout_is_terminal() -> bool:
    """Return whether stdout is a terminal, at the time of the call."""
    return bool(sys.stdout.isatty())


@dataclass(frozen=True)
class Runtime:
    """The ports of a command, real by default."""

    run: VolumeCommandRunner = run_on_volume
    """Runs a command on the host holding a volume (probes, udisks, snapshots)."""
    which: WhichFn = shutil.which
    """Finds a tool on the orchestrator's ``PATH``."""
    rsync: RsyncRunner = run_rsync
    """Runs the transfer of a sync."""
    clock: Callable[[], datetime] = utc_now
    """The current UTC time, which names snapshots."""
    platform: str = sys.platform
    """Decides the macOS-safe snapshot name form."""
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    """The process environment: where the ``env`` credential provider looks
    passphrases up, and ``XDG_CONFIG_HOME`` for the config search."""
    home: Callable[[], Path] = Path.home
    """The user's home directory, where the config search starts."""
    user_config_dir: ConfigDirFn = user_config_dir
    """The platform user config directory of an app."""
    site_config_dir: ConfigDirFn = site_config_dir
    """The platform site config directory of an app."""
    run_credential_command: CommandFn = run_captured
    """Runs the ``command`` credential provider's command."""
    prompt_credential: PromptFn = prompt_credential
    """Asks the operator for a passphrase (``prompt`` credential provider)."""
    local_user: Callable[[], str] = getpass.getuser
    """The orchestrator user named in suggested polkit rules."""
    is_terminal: Callable[[], bool] = stdout_is_terminal
    """Whether the output is shown to somebody, and not saved to a file."""
    upload: UploadFn = upload_text
    """Makes a text public, for ``hosts setup-script --upload``."""
    copy_to_clipboard: ClipboardFn = copy_to_clipboard
    """Replaces the user's clipboard, for ``--clipboard``."""
    record_run: RecordRunFn = record_run
    """Records the replay of the backup graph, for ``ordering graph -o mp4``."""
    run_lock: RunLockFn = hold_run_lock
    """Holds the lock that keeps two commands touching the drives and
    destinations apart (``run``, ``disks mount``, …), at the path
    :meth:`run_lock_path` gives."""

    def run_lock_path(self) -> Path:
        """Return the run lock under this runtime's ``XDG_STATE_HOME`` or home."""
        return resolve_run_lock_path(self.environ, self.home())

    def ssh_config_path(self) -> Path:
        """Return the OpenSSH client config under this runtime's home."""
        return self.home() / ".ssh" / "config"

    def find_config_dir(self, config_dir: str | Path | None) -> Path:
        """Return the directory that :meth:`load_config_files` reads."""
        return find_config_dir(
            config_dir,
            self.environ,
            home=self.home(),
            user_dir=self.user_config_dir,
            site_dir=self.site_config_dir,
        )

    def load_config_files(
        self,
        config_dir: str | Path | None,
        syncs: SyncsFile = SyncsFile.REQUIRED,
    ) -> LoadedConfig:
        """
        Load the config in *config_dir*, or search for it, with the files it is from.

        The search covers this runtime's environment, home and platform directories.
        """
        return load_config_files(
            config_dir,
            self.environ,
            syncs=syncs,
            home=self.home(),
            user_dir=self.user_config_dir,
            site_dir=self.site_config_dir,
        )


def runtime_of(ctx: typer.Context) -> Runtime:
    """
    Return the runtime a command runs with.

    The one on *ctx* (a test's, or the real one the root callback installed), else a new
    real one, as when a sub-app runs on its own (``nbkp-demo``).
    """
    return ctx.ensure_object(Runtime)
