"""Backing up a sync endpoint to a restic repository."""

import posixpath
import re
import subprocess
from collections.abc import Callable, Mapping

from nbkp.config import (
    Config,
    ResticRetentionConfig,
    ResticService,
    ResticSyncConfig,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.host import host_suffix, host_volume, run_on_host
from nbkp.syncengine.paths import resolve_source_path
from nbkp.syncengine.process import ProcessRunner, run_local_process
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

_REPOSITORY_ID = re.compile(r'"id":\s*"([0-9a-f]{64})"')

_KEEP_SENTINELS = ".nbkp-*"


def _service(sync: ResticSyncConfig, config: Config) -> ResticService:
    return config.service_of(sync, ResticService)


def required_programs(sync: ResticSyncConfig, config: Config) -> tuple[str, ...]:
    """Return restic, and the rclone it starts for a storage it does not know."""
    through_rclone = _service(sync, config).repository.startswith("rclone:")
    return (PROGRAM, *(("rclone",) if through_rclone else ()))


def snapshot_tag(sync: ResticSyncConfig) -> str:
    """Return the tag by which restic finds the snapshots of *sync* again."""
    return f"nbkp:{sync.slug}"


def _directory(sync: ResticSyncConfig, config: Config) -> str:
    source = config.sync_endpoints[sync.source]
    directory = resolve_source_path(config.volumes[source.volume], source)
    return (
        directory
        if sync.source_subdir is None
        else posixpath.join(directory, sync.source_subdir)
    )


def _own_excludes(sync: ResticSyncConfig, config: Config) -> list[str]:
    """Return the patterns of what is not the user's: sentinels, and system files."""
    is_whole_volume = (
        sync.source_subdir is None and config.sync_endpoints[sync.source].subdir is None
    )
    at_root = system_files_at_root(sync.system_filters) if is_whole_volume else []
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
    reads_snapshot = config.sync_endpoints[sync.source].snapshot_mode != "none"
    return [
        *(["--ignore-inode"] if reads_snapshot else []),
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


def describe_backup(
    sync: ResticSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
) -> tuple[str, ...]:
    """
    Return what a run backs up, and where, in lines for a person.

    The command itself carries a whole script, and would tell nobody anything.
    """
    host = host_suffix(sync, config, resolved_endpoints)
    repository = _service(sync, config).repository
    return (
        f"back up {_directory(sync, config)}{host} to {repository} with restic",
        *(f"without {pattern}" for pattern in sync.exclude),
        *(f"with {option}" for option in sync.options),
        *(
            f"then delete its older snapshots, except for {rules}"
            for rules in [" ".join(retention_options(sync.retention_rules))]
            if rules
        ),
    )


def back_up(
    sync: ResticSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    credential_fn: CredentialFn = no_credential_fn,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Add a snapshot of the source of *sync* to its repository, and delete old ones.

    It runs on the host that holds the source, with that host's restic. *dry_run* only
    has restic say what it would do.

    Raises the :class:`~nbkp.credentials.CredentialError` of a secret that cannot be
    retrieved, before anything runs.
    """
    service = _service(sync, config)
    return run_on_host(
        script_command(
            _PACKAGE,
            "backup.sh",
            "preview" if dry_run else "run",
            service.repository,
            _directory(sync, config),
            # Not the name of the host, which changes with the network on a laptop.
            config.sync_endpoints[sync.source].volume,
            snapshot_tag(sync),
            " ".join(retention_options(sync.retention_rules)),
            *_options(sync, config),
        ),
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
    Return whether restic opens the repository that the config names by its id.

    The host that will run the sync asks.

    Without *credential_fn* nothing can be asked, and the service passes for ready.
    """
    if credential_fn is None:
        return SERVICE_READY
    service = _service(sync, config)
    secrets = {
        name: credential_fn(credential_id).get_secret_value()
        for name, credential_id in service.secret_variables.items()
    }
    try:
        result = run(
            script_command(
                _PACKAGE,
                "check.sh",
                service.repository,
                str(timeout_seconds),
                *secrets,
            ),
            host_volume(sync, config),
            resolved_endpoints,
            stdin="".join(f"{value}\n" for value in secrets.values()),
            idempotent=True,
        )
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)
    answer = classify_answer(result.returncode, result.stderr)
    return (
        identify_repository(result.stdout, service.repository_id)
        if answer.state is ServiceState.READY
        else answer
    )


def identify_repository(
    repository_config: str,
    expected_id: str | None,
) -> ServiceAnswer:
    """
    Return whether *repository_config*, as restic prints it, has *expected_id*.

    *expected_id* may be only the start of the id.
    """
    match _REPOSITORY_ID.search(repository_config):
        case None:
            return ServiceAnswer(ServiceState.REFUSED)
        case found if expected_id is None:
            refusal = RefusalKind.REPOSITORY_ID_NOT_WRITTEN
        case found if not found[1].startswith(expected_id):
            refusal = RefusalKind.ANOTHER_REPOSITORY
        case _:
            return SERVICE_READY
    return ServiceAnswer(ServiceState.REPOSITORY_NOT_CONFIRMED, found[1], refusal)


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
