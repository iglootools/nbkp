"""Backing up a sync endpoint to a Borg 2 repository."""

import re
import subprocess
from collections.abc import Callable, Mapping

from nbkp.config import (
    BorgRetentionConfig,
    BorgService,
    BorgSyncConfig,
    Config,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.host import host_suffix, host_volume, run_on_host
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.repository import (
    ask_repository,
    backed_up_directory,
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

_PACKAGE = "nbkp.syncengine.borg"

MINIMUM_VERSION = Version((2, 0, 0), "b", 25)
"""
The oldest Borg that nbkp runs, which its tests run.

Later ones are taken to work, though a beta may still change its commands or the format
of the repository: the warning of preflight says so.
"""

# Its four attempts to reach a server take up to 20 seconds, and then it says why.
_CHECK_SECONDS = 30
_TIMED_OUT_EXIT_CODE = 124

_WARNING_EXIT_CODES = range(100, 128)

_REFUSALS: Mapping[int, RefusalKind] = {
    # Nothing there, and something there that is no repository.
    13: RefusalKind.REPOSITORY_MISSING,
    15: RefusalKind.REPOSITORY_MISSING,
    52: RefusalKind.WRONG_PASSWORD,
}

_NO_ANSWER = re.compile(
    # ssh
    r"connection (refused|reset|timed out|closed by)|operation timed out"
    r"|could not resolve hostname|no route to host|network is (unreachable|down)"
    r"|host is down"
    # The libraries for SFTP, S3 and HTTP
    r"|unable to connect to port|could not connect to the endpoint|connect timeout"
    r"|name or service not known|nodename nor servname|name resolution"
    r"|max retries exceeded",
    re.IGNORECASE,
)
"""How what Borg reaches a repository with words that nobody answered."""


def _service(sync: BorgSyncConfig, config: Config) -> BorgService:
    return config.service_of(sync, BorgService)


def required_programs(sync: BorgSyncConfig, config: Config) -> tuple[str, ...]:
    """Return Borg, and the rclone it starts for a storage it does not know."""
    address = _service(sync, config).repository
    return (sync.program, *(("rclone",) if through_rclone(address) else ()))


def _options(sync: BorgSyncConfig, config: Config) -> list[str]:
    at_root = (
        system_files_at_root(sync.system_filters)
        if is_whole_volume(sync, config)
        else []
    )
    anywhere = system_files_anywhere(sync.system_filters)
    own_excludes = [
        *(f"sh:{name.removesuffix('/')}" for name in at_root),
        # Also at the top, as `**/` can stand for nothing.
        *(f"sh:**/{name.removesuffix('/')}" for name in (".nbkp-*", *anywhere)),
    ]
    return [
        # Each snapshot of a source has new inodes or change times, by which Borg would
        # take every file for a changed one, and read it again.
        *(["--files-cache=mtime,size"] if reads_snapshot(sync, config) else []),
        *(f"--exclude={pattern}" for pattern in (*own_excludes, *sync.exclude)),
        *sync.options,
    ]


def retention_options(rules: BorgRetentionConfig | None) -> list[str]:
    """Return the options of ``borg prune`` for *rules*, none to keep everything."""
    if rules is None:
        return []
    return [
        f"--keep={value}" if name == "last" else f"--keep-{name}={value}"
        for name, value in rules.rules.items()
    ]


def describe_backup(
    sync: BorgSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
) -> tuple[str, ...]:
    """
    Return what a run backs up, and where, in lines for a person.

    The command itself carries a whole script, and would tell nobody anything.
    """
    host = host_suffix(sync, config, resolved_endpoints)
    repository = config.repository_address(_service(sync, config))
    return (
        f"back up {backed_up_directory(sync, config)}{host} to {repository}",
        "with Borg 2, which is a beta",
        *(f"without {pattern}" for pattern in sync.exclude),
        *(f"with {option}" for option in sync.options),
        *(
            f"then delete its older archives, except for {rules}"
            for rules in [" ".join(retention_options(sync.retention_rules))]
            if rules
        ),
    )


def back_up(
    sync: BorgSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    credential_fn: CredentialFn = no_credential_fn,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Add an archive of the source of *sync* to its repository, and delete old ones.

    It runs on the host that holds the source, with that host's Borg. *dry_run* only
    has Borg go through the files, and say which archives it would delete.

    Raises the :class:`~nbkp.credentials.CredentialError` of a secret that cannot be
    retrieved, before anything runs.
    """
    service = _service(sync, config)
    return run_on_host(
        script_command(
            _PACKAGE,
            "backup.sh",
            "preview" if dry_run else "run",
            sync.program,
            config.repository_address(_service(sync, config)),
            backed_up_directory(sync, config),
            config.sync_endpoints[sync.source].volume,
            sync.slug,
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


def is_incomplete(exit_code: int | None) -> bool:
    """Return whether Borg made an archive, and could not put every file in it."""
    return exit_code in _WARNING_EXIT_CODES


def check_service(
    sync: BorgSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner = run_on_volume,
    timeout_seconds: int = _CHECK_SECONDS,
) -> ServiceAnswer:
    """
    Return whether Borg can open the repository, on the host that will run it.

    Without *credential_fn* nothing can be asked, and the service passes for ready.
    """
    return ask_repository(
        sync,
        _service(sync, config),
        config,
        resolved_endpoints,
        package=_PACKAGE,
        args=(
            sync.program,
            config.repository_address(_service(sync, config)),
            str(timeout_seconds),
        ),
        credential_fn=credential_fn,
        run=run,
        classify=classify_answer,
    )


def classify_answer(exit_code: int, output: str) -> ServiceAnswer:
    """
    Return what *output* and *exit_code* of Borg say about the repository.

    Borg exits with 2, and often a whole traceback, both when nobody answers and when
    the keys are wrong: only the words of the library below tell which.
    """
    if exit_code == 0:
        return SERVICE_READY
    elif exit_code in _REFUSALS:
        return ServiceAnswer(
            ServiceState.REFUSED,
            _reason(output),
            _REFUSALS[exit_code],
        )
    elif (
        _NO_ANSWER.search(output)
        or NO_ANSWER.search(output)
        or (exit_code == _TIMED_OUT_EXIT_CODE and not output.strip())
    ):
        return ServiceAnswer(ServiceState.NO_ANSWER)
    else:
        return ServiceAnswer(ServiceState.REFUSED, _reason(output))


# The last line of a traceback, before what Borg adds about the computer.
_EXCEPTION = re.compile(
    r"^(?:[\w.]+\.)?\w*(?:Error|Exception|Denied)\w*: (.+)$",
    re.MULTILINE,
)


# How Borg writes an address in its messages. The path is the part that tells.
_ADDRESS = re.compile(r"proto='\w+', .*?path='([^']*)'")


def _reason(output: str) -> str:
    output = _ADDRESS.sub(r"\1", output)
    found = _EXCEPTION.findall(output)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return str(found[-1]) if found else next(iter(lines), "")
