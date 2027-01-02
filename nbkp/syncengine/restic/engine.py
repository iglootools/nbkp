"""Backing up a sync endpoint to a restic repository, and restoring it."""

import re
import subprocess
from collections.abc import Callable, Mapping

from nbkp.config import (
    Config,
    ResticRetentionConfig,
    ResticService,
    ResticSyncConfig,
    SyncSlug,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.host import host_suffix, host_volume, run_on_host
from nbkp.syncengine.paths import resolve_destination_path
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.repository import (
    ask_repository,
    backed_up_directory,
    endpoint_of,
    is_whole_volume,
    reads_snapshot,
    through_rclone,
)
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import (
    NO_ANSWER,
    SERVICE_READY,
    RefusalKind,
    ServiceAnswer,
    ServiceState,
)
from nbkp.syncengine.versions import Version

_PACKAGE = "nbkp.syncengine.restic"

PROGRAM = "restic"

MINIMUM_VERSION = Version((0, 17, 1))
"""The first restic whose exit code tells a missing repository and a wrong password."""

# Enough for its first two or three attempts, each of which says what went wrong.
_CHECK_SECONDS = 15
_TIMED_OUT_EXIT_CODE = 124

INCOMPLETE_EXIT_CODE = 3
"""What restic exits with when it could not read some of the files."""

_REFUSALS: Mapping[int, RefusalKind] = {
    10: RefusalKind.REPOSITORY_MISSING,
    12: RefusalKind.WRONG_PASSWORD,
}

# After what it could not do, and before the reason.
_RETRY = re.compile(r"returned error, retrying after \S+: (.+)$", re.MULTILINE)
_FATAL = re.compile(r"^Fatal: (.+)$", re.MULTILINE)

_KEEP_SENTINELS = ".nbkp-*"


def _service(sync: ResticSyncConfig, config: Config) -> ResticService:
    return config.service_of(sync, ResticService)


def required_programs(sync: ResticSyncConfig, config: Config) -> tuple[str, ...]:
    """Return restic, and the rclone it starts for a storage it does not know."""
    address = _service(sync, config).repository
    return (PROGRAM, *(("rclone",) if through_rclone(address) else ()))


def snapshot_tag(slug: SyncSlug) -> str:
    """Return the tag by which restic finds the snapshots of the sync *slug* again."""
    return f"nbkp:{slug}"


def _own_excludes(sync: ResticSyncConfig, config: Config) -> list[str]:
    """Return the patterns of what is not the user's: sentinels, and system files."""
    at_root = (
        system_files_at_root(sync.system_filters)
        if is_whole_volume(sync, config)
        else []
    )
    return [
        _KEEP_SENTINELS,
        *(f"/{name.removesuffix('/')}" for name in at_root),
        *(
            name.removesuffix("/")
            for name in system_files_anywhere(sync.system_filters)
        ),
    ]


def _options(sync: ResticSyncConfig, config: Config) -> list[str]:
    # Each snapshot of a source has new inodes or change times, by which restic would
    # take every file for a changed one, and read it again.
    is_backup = not is_restore(sync, config)
    return [
        *(["--ignore-inode"] if is_backup and reads_snapshot(sync, config) else []),
        # First, as the last pattern that matches wins.
        *(f"--exclude={p}" for p in (*_own_excludes(sync, config), *sync.exclude)),
        *sync.options,
    ]


def retention_options(rules: ResticRetentionConfig | None) -> list[str]:
    """Return the options of ``restic forget`` for *rules*, none to keep everything."""
    if rules is None:
        return []
    return [
        f"--keep-{name}={'unlimited' if value == 'all' else value}"
        for name, value in rules.rules.items()
    ]


def is_restore(sync: ResticSyncConfig, config: Config) -> bool:
    """Return whether *sync* reads the repository, rather than writes to it."""
    return sync.source in config.services


def _restored_directory(
    sync: ResticSyncConfig,
    config: Config,
    dest_suffix: str | None,
) -> str:
    slug = endpoint_of(sync, config).slug
    return resolve_destination_path(slug, config, dest_suffix)


def describe_transfer(
    sync: ResticSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None = None,
) -> tuple[str, ...]:
    """
    Return what a run backs up or restores, and where, in lines for a person.

    The command itself carries a whole script, and would tell nobody anything.
    """
    host = host_suffix(sync, config, resolved_endpoints)
    repository = config.repository_address(_service(sync, config))
    if is_restore(sync, config):
        directory = _restored_directory(sync, config, dest_suffix)
        part = f"{sync.source_subdir} in " if sync.source_subdir is not None else ""
        first = (
            f"make {directory}{host} match {part}the latest snapshot of"
            f" {sync.snapshots_of} in {repository} with restic"
        )
    else:
        source = backed_up_directory(sync, config)
        first = f"back up {source}{host} to {repository} with restic"
    return (
        first,
        *(f"without {pattern}" for pattern in sync.exclude),
        *(f"with {option}" for option in sync.options),
        *(
            f"then delete its older snapshots, except for {rules}"
            for rules in [" ".join(retention_options(sync.retention_rules))]
            if rules
        ),
    )


def _backup_command(
    sync: ResticSyncConfig,
    config: Config,
    *,
    dry_run: bool,
) -> list[str]:
    return script_command(
        _PACKAGE,
        "backup.sh",
        "preview" if dry_run else "run",
        config.repository_address(_service(sync, config)),
        backed_up_directory(sync, config),
        # Not the name of the host, which changes with the network on a laptop.
        endpoint_of(sync, config).volume,
        snapshot_tag(sync.slug),
        " ".join(retention_options(sync.retention_rules)),
        *_options(sync, config),
    )


def _restore_command(
    sync: ResticSyncConfig,
    config: Config,
    dest_suffix: str | None,
    *,
    dry_run: bool,
) -> list[str]:
    return script_command(
        _PACKAGE,
        "restore.sh",
        "preview" if dry_run else "run",
        config.repository_address(_service(sync, config)),
        _restored_directory(sync, config, dest_suffix),
        # Validation: a restore has it.
        snapshot_tag(sync.snapshots_of or sync.slug),
        sync.source_subdir or "",
        *_options(sync, config),
    )


def transfer(
    sync: ResticSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    dest_suffix: str | None = None,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    credential_fn: CredentialFn = no_credential_fn,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Add a snapshot of the source of *sync* to its repository, and delete old ones.

    Or make its destination match the latest snapshot of another sync. It runs on the
    host that holds the endpoint, with that host's restic. *dry_run* only has restic say
    what it would do. *dest_suffix* is where a snapshot mode has a restore write.

    Raises the :class:`~nbkp.credentials.CredentialError` of a secret that cannot be
    retrieved, before anything runs.
    """
    service = _service(sync, config)
    return run_on_host(
        _restore_command(sync, config, dest_suffix, dry_run=dry_run)
        if is_restore(sync, config)
        else _backup_command(sync, config, dry_run=dry_run),
        host_volume(sync, config),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets={
            name: credential_fn(credential_id)
            for name, credential_id in service.secret_variables.items()
        },
        run_process=run_process,
    )


def check_service(
    sync: ResticSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner = run_on_volume,
    timeout_seconds: int = _CHECK_SECONDS,
) -> ServiceAnswer:
    """
    Return whether restic opens the repository of *sync*, and the id it has.

    The host that will run the sync asks.

    Without *credential_fn* nothing can be asked, and the service passes for ready.
    """
    return ask_repository(
        sync,
        _service(sync, config),
        config,
        resolved_endpoints,
        package=_PACKAGE,
        args=(config.repository_address(_service(sync, config)), str(timeout_seconds)),
        credential_fn=credential_fn,
        run=run,
        classify=classify_answer,
    )


def classify_answer(exit_code: int, messages: str) -> ServiceAnswer:
    """
    Return what *messages* and *exit_code* of restic say about the repository.

    restic tries again in the same way when nobody answers and when the keys are wrong:
    only the reason it gives tells an expected absence from an error.
    """
    reasons = [*_FATAL.findall(messages)[:1], *_RETRY.findall(messages)[-1:]]
    reason = reasons[-1] if reasons else ""
    if exit_code == 0:
        return SERVICE_READY
    elif exit_code in _REFUSALS:
        return ServiceAnswer(ServiceState.REFUSED, reason, _REFUSALS[exit_code])
    elif NO_ANSWER.search(reason) or (
        exit_code == _TIMED_OUT_EXIT_CODE and not _RETRY.search(messages)
    ):
        return ServiceAnswer(ServiceState.NO_ANSWER)
    else:
        last_line = (messages.strip().splitlines() or [""])[-1]
        return ServiceAnswer(ServiceState.REFUSED, reason or last_line)
