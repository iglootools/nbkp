"""Building and running the rsync command of a sync, local or over SSH."""

import subprocess
from collections.abc import Callable, Sequence
from enum import StrEnum, auto

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SyncEndpoint,
    resolve_endpoint_path,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.fsprotocol import SNAPSHOTS_DIR
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.ssh import (
    build_ssh_base_args,
    build_ssh_e_option,
    format_remote_path,
    shell_join,
)
from nbkp.syncengine.paths import resolve_source_path
from nbkp.syncengine.process import (
    ProcessRunner,
    StopMethod,
    run_local_process,
    stoppable_remote_command,
)

RSYNC_VANISHED_FILES_EXIT = 24
"""rsync's exit code when source files vanished before it could transfer them."""


class ProgressMode(StrEnum):
    """
    How much transfer progress rsync reports.

    Overall progress and stats, per-file progress, both, or none.
    """

    NONE = auto()
    OVERALL = auto()
    PER_FILE = auto()
    FULL = auto()


_DEFAULT_RSYNC_OPTIONS: list[str] = [
    "-a",
    "--delete",
    "--delete-excluded",
    "--partial-dir=.rsync-partial",
    "--safe-links",
]

_SENTINEL_FILTERS: list[str] = [
    "--filter=H .nbkp-*",  # hide sentinels from transfer
    "--filter=P .nbkp-*",  # protect sentinels from deletion
]
"""
Always emitted, whatever ``default-options-override`` says.

Without them rsync copies the source's sentinels into the destination and, with
``--delete``, deletes the destination's own: the next preflight then reads the
destination as unmounted and skips the sync silently. They come before every user
filter, so that rsync's first-match rule lets no user rule override them.
"""


def _system_filters(
    sync: RsyncSyncConfig,
    source: SyncEndpoint,
    destination: SyncEndpoint,
    dest_suffix: str | None,
) -> list[str]:
    """
    Return the filters that leave out what operating systems keep on a drive.

    At the root of a volume, it is hidden from the transfer when the source is a whole
    volume, and protected from ``--delete`` when the destination is. Elsewhere, a folder
    of the same name is the user's.

    What is left out anywhere is only hidden. Protected, it would keep rsync from
    deleting the directory it is in.

    As :data:`_SENTINEL_FILTERS`, they come before every user filter.
    """
    at_root = system_files_at_root(sync.system_filters)
    return [
        *([f"--filter=H /{name}" for name in at_root] if source.subdir is None else []),
        *(
            [f"--filter=P /{name}" for name in at_root]
            if destination.subdir is None and dest_suffix is None
            else []
        ),
        *(f"--filter=H {name}" for name in system_files_anywhere(sync.system_filters)),
    ]


def _progress_args(progress: ProgressMode | None) -> list[str]:
    match progress:
        case ProgressMode.OVERALL:
            return ["--info=progress2", "--stats", "--human-readable"]
        case ProgressMode.PER_FILE:
            return ["-v", "--progress", "--human-readable"]
        case ProgressMode.FULL:
            return [
                "-v",
                "--progress",
                "--info=progress2",
                "--stats",
                "--human-readable",
            ]
        case ProgressMode.NONE | None:
            return []


def _base_rsync_args(
    sync: RsyncSyncConfig,
    *,
    dry_run: bool,
    link_dest: str | None,
    progress: ProgressMode | None = None,
    system_filters: Sequence[str] = (),
) -> list[str]:
    rsync_opts = sync.rsync_options
    options = (
        rsync_opts.default_options_override
        if rsync_opts.default_options_override is not None
        else _DEFAULT_RSYNC_OPTIONS
    )
    return [
        "rsync",
        *options,
        *_SENTINEL_FILTERS,
        *system_filters,
        *(["--checksum"] if rsync_opts.checksum else []),
        *(["--compress"] if rsync_opts.compress else []),
        *rsync_opts.extra_options,
        *_progress_args(progress),
        *(["--dry-run"] if dry_run else []),
        *([f"--link-dest={link_dest}"] if link_dest is not None else []),
    ]


def compares_permissions(sync: RsyncSyncConfig) -> bool:
    """
    Return whether rsync takes a file whose permissions differ as changed.

    It does with ``--perms``, which the default ``-a`` implies. As for rsync, the last
    option that says something about it wins.
    """
    answers = [
        answer
        for option in _base_rsync_args(sync, dry_run=False, link_dest=None)
        if (answer := _sets_permissions(option)) is not None
    ]
    return bool(answers) and answers[-1]


def without_permissions(sync: RsyncSyncConfig) -> RsyncSyncConfig:
    """
    Return *sync* with ``--no-perms``, which its own ``extra-options`` can override.

    It comes before them, so ``--perms`` there still wins: see
    :func:`compares_permissions`.
    """
    options = sync.rsync_options
    extra = ["--no-perms", *options.extra_options]
    return sync.model_copy(
        update={"rsync_options": options.model_copy(update={"extra_options": extra})},
    )


def may_ignore_permissions(sync: RsyncSyncConfig) -> bool:
    """Return whether permissions are compared only by default, not by request."""
    return compares_permissions(sync) and not compares_permissions(
        without_permissions(sync),
    )


def _sets_permissions(option: str) -> bool | None:
    match option:
        case "--archive" | "--perms":
            return True
        case "--no-perms" | "--no-p":
            return False
        case _ if option.startswith("-") and not option.startswith("--"):
            return True if {"a", "p"} & set(option) else None
        case _:
            return None


def _filter_args(sync: RsyncSyncConfig) -> list[str]:
    return [
        *[f"--filter={rule}" for rule in sync.filters],
        *(
            [f"--filter=merge {sync.filter_file}"]
            if sync.filter_file is not None
            else []
        ),
    ]


def hard_link_dest_suffix(snapshot_name: str) -> str:
    """Hard-link syncs rsync straight into the new snapshot directory."""
    return f"{SNAPSHOTS_DIR}/{snapshot_name}"


def hard_link_link_dest(latest_name: str | None) -> str | None:
    """
    Return ``--link-dest`` to the snapshot ``latest`` designates.

    ``None`` before the first one. rsync resolves a relative ``--link-dest`` against the
    destination directory, which is the new snapshot's sibling.
    """
    return f"../{latest_name}" if latest_name is not None else None


# Before rsync 3.2.4 (preflight accepts 3.1.0 and later) the remote shell
# parses the remote rsync's arguments, so a path with a space or a shell
# metacharacter is split or expanded there. --protect-args (3.0.0 and later)
# sends them through rsync's protocol instead. Not needed remote to remote:
# rsync then runs on the remote host with local paths, quoted for its shell.
_PROTECT_ARGS = "--protect-args"


def _protected_remote_path(path: str) -> str:
    """
    Return a remote *path* with a leading ``~`` made relative to the home directory.

    With ``--protect-args`` no shell expands the ``~`` a remote volume path may start
    with, but the remote rsync starts in the SSH user's home directory, which a relative
    path resolves against.
    """
    match path.partition("/"):
        case ("~", _, rest):
            return rest.lstrip("/") or "."
        case _:
            return path


def _dest_target(base: str, dest_suffix: str | None) -> str:
    return f"{base}/{dest_suffix}/" if dest_suffix is not None else f"{base}/"


def build_rsync_command(
    sync: RsyncSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    link_dest: str | None = None,
    progress: ProgressMode | None = None,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None = None,
    stoppable: bool = False,
) -> list[str]:
    """
    Return the argument list that runs rsync for *sync*, on the orchestrator.

    The source is read from its endpoint, or from its ``latest/`` when the source
    endpoint has snapshots. rsync writes into ``<destination>/<dest_suffix>/``
    (``snapshots/<name>`` for hard-link snapshots, ``staging`` for the other engines),
    or into the destination endpoint itself when *dest_suffix* is ``None``. *link_dest*,
    when set, is passed as ``--link-dest`` and resolved by rsync against that
    target directory.

    The command takes one of four shapes:

    - local to local: plain ``rsync <src>/ <dst>/``;
    - remote to local, local to remote: rsync runs here and reaches the remote
      volume over ``-e ssh``, with ``--protect-args`` so the remote shell does not
      split or expand the paths;
    - remote to remote: both volumes are on one server (config validation enforces
      it), so the whole rsync command is run there over SSH, with local paths.
      *stoppable* then wraps it so that it ends with its standard input, which the
      caller must keep open. The other shapes ignore it.

    ``nbkp sh`` and ``run --dry-run`` leave *stoppable* out. A script has no input to
    keep open under cron, where the wrapper would stop rsync at once, so a script
    interrupted during a remote-to-remote sync leaves rsync running on that host.

    Raises :class:`KeyError` when a remote volume is missing from
    *resolved_endpoints*: the caller resolves every endpoint the sync touches.
    """
    resolved = resolved_endpoints
    src_ep = config.source_endpoint(sync)
    dst_ep = config.destination_endpoint(sync)
    src_vol = config.volumes[src_ep.volume]
    dst_vol = config.volumes[dst_ep.volume]
    src_path = resolve_source_path(src_vol, src_ep)
    dst_path = resolve_endpoint_path(dst_vol, dst_ep.subdir)
    rsync_args = [
        *_base_rsync_args(
            sync,
            dry_run=dry_run,
            link_dest=link_dest,
            progress=progress,
            system_filters=_system_filters(sync, src_ep, dst_ep, dest_suffix),
        ),
        *_filter_args(sync),
    ]

    match (src_vol, dst_vol):
        case (RemoteVolume(), RemoteVolume() as dv):
            # Same server (enforced by config validation): SSH in once and
            # run rsync there with local paths.
            dst_re = resolved[dv.slug]
            local_cmd = [
                *rsync_args,
                f"{src_path}/",
                _dest_target(dst_path, dest_suffix),
            ]
            return [
                *build_ssh_base_args(dst_re.server, dst_re.proxy_chain),
                stoppable_remote_command(local_cmd)
                if stoppable
                else shell_join(local_cmd),
            ]
        case (RemoteVolume() as sv, LocalVolume()):
            src_re = resolved[sv.slug]
            remote_src = _protected_remote_path(src_path)
            return [
                *rsync_args,
                _PROTECT_ARGS,
                *build_ssh_e_option(src_re.server, src_re.proxy_chain),
                format_remote_path(src_re.server, remote_src) + "/",
                _dest_target(dst_path, dest_suffix),
            ]
        case (LocalVolume(), RemoteVolume() as dv):
            dst_re = resolved[dv.slug]
            remote_dst = _protected_remote_path(dst_path)
            dst_target = format_remote_path(dst_re.server, remote_dst)
            return [
                *rsync_args,
                _PROTECT_ARGS,
                *build_ssh_e_option(dst_re.server, dst_re.proxy_chain),
                f"{src_path}/",
                _dest_target(dst_target, dest_suffix),
            ]
        case _:
            return [*rsync_args, f"{src_path}/", _dest_target(dst_path, dest_suffix)]


def run_rsync(
    sync: RsyncSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    link_dest: str | None = None,
    progress: ProgressMode | None = None,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None = None,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Run rsync for *sync*.

    *run_process* runs the built command: :func:`run_local_process` by default, a fake
    in tests.
    """
    cmd = build_rsync_command(
        sync,
        config,
        dry_run=dry_run,
        link_dest=link_dest,
        progress=progress,
        resolved_endpoints=resolved_endpoints,
        dest_suffix=dest_suffix,
        stoppable=True,
    )
    return run_process(
        cmd,
        on_output,
        stop=(
            StopMethod.END_OF_INPUT
            if _runs_on_remote_host(sync, config)
            else StopMethod.SIGNAL
        ),
    )


def _runs_on_remote_host(sync: RsyncSyncConfig, config: Config) -> bool:
    """Return whether rsync itself runs over SSH: both volumes are on one server."""
    return all(
        isinstance(config.volumes[endpoint.volume], RemoteVolume)
        for endpoint in (
            config.source_endpoint(sync),
            config.destination_endpoint(sync),
        )
    )
