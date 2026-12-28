"""Copying between a sync endpoint and a cloud storage service with rclone."""

import posixpath
import re
import subprocess
from collections.abc import Callable

from nbkp.config import Config, RcloneService, RcloneSyncConfig
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.host import host_suffix, host_volume, run_on_host
from nbkp.syncengine.paths import resolve_destination_path, resolve_source_path
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.rclone.mega import NO_ANSWER, MegaReachability
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import (
    SERVICE_READY,
    RefusalKind,
    ServiceAnswer,
    ServiceState,
)
from nbkp.syncengine.versions import Version

_PACKAGE = "nbkp.syncengine.rclone"

PROGRAM = "rclone"

MINIMUM_VERSION: Version = (1, 46)
"""The first rclone with ``--links``."""

_PASSWORD_VARIABLE = "RCLONE_CONFIG_PASS"  # noqa: S105 -- a variable name

# Its own messages every ten seconds, and one at the end: by default it prints nothing.
_PROGRESS_OPTIONS = ("--stats=10s", "--stats-one-line", "--stats-log-level=NOTICE")

# Without one of these, rclone leaves symlinks out and still succeeds.
_KEEP_SYMLINKS = "--links"
_OTHER_SYMLINK_OPTIONS = frozenset({"--copy-links", "--skip-links"})

# What a filter leaves out is neither copied nor deleted.
_KEEP_SENTINELS = "- .nbkp-*"

_NOT_FOUND_EXIT_CODE = 3

# rclone's MEGA library hides why: offline, it only says that the JSON ends too soon.
_MEGA_SIGN_IN_FAILED = "couldn't login"

_REMOTE_MISSING = "didn't find section in config file"

# What MEGAcmd says of a folder it does not serve.
_FORBIDDEN = "403 Forbidden"

# Whom rclone asked, whatever aliases its configuration goes through to get there.
_ASKED_THIS_HOST = re.compile(r"^Host: (127\.|localhost\b|\[::1\])", re.MULTILINE)

# "2026/12/24 13:05:40 NOTICE: ", without the level before version 1.70 or so.
_LOG_PREFIX = re.compile(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d ([A-Z]+ *: )?")


def _service(sync: RcloneSyncConfig, config: Config) -> RcloneService:
    return config.service_of(sync, RcloneService)


def remote_path(sync: RcloneSyncConfig, config: Config) -> str:
    """Return the path of *sync* on its service as rclone takes it: ``remote:path``."""
    return f"{_service(sync, config).remote}:{sync.path}"


def _directory(sync: RcloneSyncConfig, config: Config, dest_suffix: str | None) -> str:
    source = config.source_endpoint(sync)
    if source is not None:
        return resolve_source_path(config.volumes[source.volume], source)
    assert sync.destination is not None  # noqa: S101 -- validation: one of the two
    return resolve_destination_path(sync.destination, config, dest_suffix)


def _options(sync: RcloneSyncConfig, *, dry_run: bool) -> list[str]:
    return [
        *_PROGRESS_OPTIONS,
        *([] if _OTHER_SYMLINK_OPTIONS & {*sync.options} else [_KEEP_SYMLINKS]),
        # First, as the first rule that matches wins.
        *(f"--filter={rule}" for rule in (_KEEP_SENTINELS, *sync.filters)),
        *sync.options,
        *(["--dry-run"] if dry_run else []),
    ]


def describe_transfer(
    sync: RcloneSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None = None,
) -> tuple[str, ...]:
    """
    Return what a run copies, and where, in lines for a person.

    The command itself carries a whole script, and would tell nobody anything.
    """
    directory = _directory(sync, config, dest_suffix)
    if sync.source_subdir is not None:
        directory = posixpath.join(directory, sync.source_subdir)
    remote = remote_path(sync, config)
    host = host_suffix(sync, config, resolved_endpoints)
    options = [*(f"--filter={rule}" for rule in sync.filters), *sync.options]
    return (
        (
            f"make {remote} match {directory}{host} with rclone"
            if sync.source is not None
            else f"make {directory}{host} match {remote} with rclone"
        ),
        *(f"with {option}" for option in options),
    )


def transfer(
    sync: RcloneSyncConfig,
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
    Make the service match the source of *sync*, or its destination match the service.

    It runs on the host that holds the endpoint, with that host's rclone and its
    configuration. *dest_suffix* is where a snapshot mode has it write.

    Raises the :class:`~nbkp.credentials.CredentialError` of a password that cannot be
    retrieved, before anything runs.
    """
    credential_id = _service(sync, config).credential_id
    return run_on_host(
        script_command(
            _PACKAGE,
            "transfer.sh",
            "export" if sync.source is not None else "import",
            _directory(sync, config, dest_suffix),
            sync.source_subdir or "",
            remote_path(sync, config),
            *_options(sync, dry_run=dry_run),
        ),
        host_volume(sync, config),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets=(
            {_PASSWORD_VARIABLE: credential_fn(credential_id)}
            if credential_id is not None
            else {}
        ),
        run_process=run_process,
    )


def check_service(
    sync: RcloneSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner = run_on_volume,
    mega: MegaReachability | None = None,
) -> ServiceAnswer:
    """
    Return whether rclone can list the path of *sync*, on the host that will run it.

    When its configuration has a password and there is no *credential_fn* to get it,
    nothing can be asked, and the service passes for ready. *mega* remembers whether
    MEGA answers from one sync to the next; without it, it is asked again.
    """
    credential_id = _service(sync, config).credential_id
    if credential_id is not None and credential_fn is None:
        return SERVICE_READY
    password = (
        credential_fn(credential_id)
        if credential_id is not None and credential_fn is not None
        else None
    )
    volume = host_volume(sync, config)

    def list_folder(path: str, *options: str) -> subprocess.CompletedProcess[str]:
        return run(
            script_command(
                _PACKAGE,
                "check.sh",
                "yes" if password is not None else "no",
                path,
                *options,
            ),
            volume,
            resolved_endpoints,
            stdin=(
                f"{password.get_secret_value()}\n" if password is not None else None
            ),
            idempotent=True,
        )

    def mega_answers() -> bool:
        return (mega or MegaReachability()).answers(volume, resolved_endpoints, run)

    try:
        return _ask(sync, _service(sync, config), list_folder, mega_answers)
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)


def _ask(
    sync: RcloneSyncConfig,
    service: RcloneService,
    list_folder: Callable[..., subprocess.CompletedProcess[str]],
    mega_answers: Callable[[], bool],
) -> ServiceAnswer:
    listed = list_folder(f"{service.remote}:{sync.path}")
    not_found = listed.returncode == _NOT_FOUND_EXIT_CODE
    if service.gateway is not None and not_found:
        # An export creates the folder of its path, but not the one the remote is.
        root = list_folder(f"{service.remote}:") if sync.path else listed
        if root.returncode == _NOT_FOUND_EXIT_CODE:
            return _refusal(root.stdout, RefusalKind.GATEWAY_FOLDER_MISSING)
    if listed.returncode == 0 or (not_found and sync.source is not None):
        # Offline, the gateway still lists what it remembers. What this host reaches
        # tells nothing of a gateway on another one.
        offline = (
            service.gateway is not None
            and not mega_answers()
            and _ASKED_THIS_HOST.search(
                list_folder(f"{service.remote}:", "--dump=headers").stdout,
            )
            is not None
        )
        return ServiceAnswer(ServiceState.NO_ANSWER) if offline else SERVICE_READY
    elif NO_ANSWER.search(listed.stdout) or (
        _MEGA_SIGN_IN_FAILED in listed.stdout and not mega_answers()
    ):
        return ServiceAnswer(ServiceState.NO_ANSWER)
    else:
        return _refusal(listed.stdout, _refusal_kind(listed.stdout, service))


def _refusal_kind(output: str, service: RcloneService) -> RefusalKind:
    if _REMOTE_MISSING in output:
        return RefusalKind.REMOTE_MISSING
    elif service.gateway is not None and _FORBIDDEN in output:
        return RefusalKind.GATEWAY_FOLDER_NOT_SERVED
    else:
        return RefusalKind.OTHER


def _refusal(output: str, kind: RefusalKind) -> ServiceAnswer:
    lines = output.strip().splitlines()
    return ServiceAnswer(
        ServiceState.REFUSED,
        _LOG_PREFIX.sub("", lines[-1]) if lines else "",
        kind,
    )
