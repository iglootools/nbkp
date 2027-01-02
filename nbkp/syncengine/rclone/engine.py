"""Copying between a sync endpoint and a cloud storage service with rclone."""

import posixpath
import subprocess
from collections.abc import Callable

from nbkp.config import (
    Config,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.configfile import ConfigFileError, read_config_file
from nbkp.syncengine.host import host_suffix, host_volume, run_on_host
from nbkp.syncengine.paths import resolve_destination_path, resolve_source_path
from nbkp.syncengine.process import (
    NO_FILES,
    ProcessRunner,
    SentFiles,
    run_local_process,
)
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import (
    RefusalKind,
)
from nbkp.syncengine.versions import Version

PACKAGE = "nbkp.syncengine.rclone"
"""Where the scripts are."""

PROGRAM = "rclone"

MINIMUM_VERSION = Version((1, 46))
"""The first rclone with ``--links``."""

PASSWORD_VARIABLE = "RCLONE_CONFIG_PASS"  # noqa: S105 -- a variable name
"""What rclone takes the password of its configuration from."""
_CONFIG_VARIABLE = "RCLONE_CONFIG"

_ENCRYPTED = "RCLONE_ENCRYPT_V"

# Its own messages every ten seconds, and one at the end: by default it prints nothing.
_PROGRESS_OPTIONS = ("--stats=10s", "--stats-one-line", "--stats-log-level=NOTICE")

# Without one of these, rclone leaves symlinks out and still succeeds.
_KEEP_SYMLINKS = "--links"
_OTHER_SYMLINK_OPTIONS = frozenset({"--copy-links", "--skip-links"})

# What a filter leaves out is neither copied nor deleted.
_KEEP_SENTINELS = "- .nbkp-*"


def service_of(sync: RcloneSyncConfig, config: Config) -> RcloneService:
    """Return the service that *sync* writes to or reads from."""
    return config.service_of(sync, RcloneService)


def is_export(sync: RcloneSyncConfig, config: Config) -> bool:
    """Return whether *sync* copies to its service, and not from it."""
    return config.source_slug(sync) is not None


def remote_path(sync: RcloneSyncConfig, config: Config) -> str:
    """Return the path of *sync* on its service as rclone takes it: ``remote:path``."""
    return f"{service_of(sync, config).remote}:{sync.path}"


def config_options(service: RcloneService) -> list[str]:
    """Return the options for a person to run rclone with the remote of *service*."""
    return ["--config", service.config_file] if service.config_file is not None else []


def sends_config_file(sync: RcloneSyncConfig, config: Config) -> bool:
    """Return whether the host of *sync* gets a copy of the file that is here."""
    return service_of(sync, config).send_config_file and isinstance(
        host_volume(sync, config),
        RemoteVolume,
    )


def sent_files(sync: RcloneSyncConfig, config: Config) -> SentFiles:
    """
    Return rclone's configuration file, for a host that gets a copy, else nothing.

    Raises :class:`~nbkp.syncengine.configfile.ConfigFileError` when it cannot be sent.
    """
    path = service_of(sync, config).config_file
    if path is None or not sends_config_file(sync, config):
        return NO_FILES
    content = read_config_file(path)
    if not _is_encrypted(content):
        raise ConfigFileError(RefusalKind.FILE_NOT_ENCRYPTED, path)
    return {_CONFIG_VARIABLE: content}


def _is_encrypted(content: str) -> bool:
    """Return whether rclone takes *content* for a configuration that it encrypted."""
    # It looks at the first line that is no comment: further down, the marker is only
    # text, in a file that is in clear.
    lines = (line.strip() for line in content.split("\n"))
    first = next((line for line in lines if line and line[0] not in "#;"), "")
    return first.startswith(_ENCRYPTED)


def config_argument(sync: RcloneSyncConfig, config: Config) -> str:
    """Return the path of the configuration, as the scripts take it."""
    # The copy's path is in the environment already. A script cannot hold a tilde, which
    # stands for its newlines.
    return (
        ""
        if sends_config_file(sync, config)
        else (service_of(sync, config).config_file or "").removeprefix("~/")
    )


def _directory(sync: RcloneSyncConfig, config: Config, dest_suffix: str | None) -> str:
    source = config.source_endpoint(sync)
    destination = config.destination_slug(sync)
    if source is not None:
        return resolve_source_path(config.volumes[source.volume], source)
    assert destination is not None  # noqa: S101 -- validation: one of the two
    return resolve_destination_path(destination, config, dest_suffix)


def _exclude(name: str) -> str:
    """Return the rule for *name*: rules match files, so a directory's has a ``**``."""
    return f"- {name}**" if name.endswith("/") else f"- {name}"


def _own_filters(sync: RcloneSyncConfig, config: Config) -> list[str]:
    """Return the rules for what is not the user's: sentinels, and system files."""
    is_whole_volume = sync.source_subdir is None and all(
        endpoint.subdir is None for endpoint in config.endpoints_of(sync)
    )
    at_root = system_files_at_root(sync.system_filters) if is_whole_volume else []
    return [
        _KEEP_SENTINELS,
        *(_exclude(f"/{name}") for name in at_root),
        *(_exclude(name) for name in system_files_anywhere(sync.system_filters)),
    ]


def filter_rules(sync: RcloneSyncConfig, config: Config) -> tuple[str, ...]:
    """Return every filter rule that rclone gets for *sync*, in order."""
    # nbkp's own first, as the first rule that matches wins.
    return (*_own_filters(sync, config), *sync.filters)


def _options(sync: RcloneSyncConfig, config: Config, *, dry_run: bool) -> list[str]:
    return [
        *_PROGRESS_OPTIONS,
        *([] if _OTHER_SYMLINK_OPTIONS & {*sync.options} else [_KEEP_SYMLINKS]),
        *(f"--filter={rule}" for rule in filter_rules(sync, config)),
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
    copies: list[str] = (
        [f"with a copy of {service_of(sync, config).config_file}, deleted afterwards"]
        if sends_config_file(sync, config)
        else []
    )
    return (
        (
            f"make {remote} match {directory}{host} with rclone"
            if is_export(sync, config)
            else f"make {directory}{host} match {remote} with rclone"
        ),
        *copies,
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
    retrieved, and the :class:`~nbkp.syncengine.configfile.ConfigFileError` of a
    configuration that cannot be sent, before anything runs.
    """
    credential_id = service_of(sync, config).credential_id
    return run_on_host(
        script_command(
            PACKAGE,
            "transfer.sh",
            config_argument(sync, config),
            "export" if is_export(sync, config) else "import",
            _directory(sync, config, dest_suffix),
            sync.source_subdir or "",
            remote_path(sync, config),
            *_options(sync, config, dry_run=dry_run),
        ),
        host_volume(sync, config),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets=(
            {PASSWORD_VARIABLE: credential_fn(credential_id)}
            if credential_id is not None
            else {}
        ),
        files=sent_files(sync, config),
        run_process=run_process,
    )
