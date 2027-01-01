"""Copying between a sync endpoint and a cloud storage service with rclone."""

import posixpath
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from nbkp.config import (
    Config,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.configfile import ConfigFileError, read_config_file
from nbkp.syncengine.host import host_suffix, host_volume, run_on_host
from nbkp.syncengine.paths import resolve_destination_path, resolve_source_path
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    ProcessRunner,
    SentFiles,
    command_with_inputs,
    inputs_text,
    run_local_process,
)
from nbkp.syncengine.rclone.mega import (
    HEALTH_CHECK_FOLDER,
    NO_ANSWER,
    MegaReachability,
)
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
_CONFIG_VARIABLE = "RCLONE_CONFIG"

_ENCRYPTED = "RCLONE_ENCRYPT_V"

_RENEWS_SIGN_IN_EXIT_CODE = 70
"""How ``check.sh`` ends when a remote of the file would save a renewed sign-in."""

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

# Whom rclone asked, whatever aliases its configuration goes through to get there.
_ASKED_HOST = re.compile(r"^Host: (\S+)", re.MULTILINE)
_THIS_HOST = re.compile(r"127\.|localhost\b|\[::1\]")

# MEGAcmd signs its listings, but not its errors.
_MEGACMD_LISTING = re.compile(r"^Server: MEGAsdk\b", re.MULTILINE)

_SHOW_HEADERS = "--dump=headers"
# What that adds, on lines of its own: entries of the lowest level, headers included.
_DEBUG_ENTRY = re.compile(
    r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d DEBUG *:.*\n?"
    r"(?:(?!\d{4}/\d\d/\d\d ).*\n)*",
    re.MULTILINE,
)

# "2026/12/24 13:05:40 NOTICE: ", without the level before version 1.70 or so.
_LOG_PREFIX = re.compile(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d ([A-Z]+ *: )?")


def _service(sync: RcloneSyncConfig, config: Config) -> RcloneService:
    return config.service_of(sync, RcloneService)


def remote_path(sync: RcloneSyncConfig, config: Config) -> str:
    """Return the path of *sync* on its service as rclone takes it: ``remote:path``."""
    return f"{_service(sync, config).remote}:{sync.path}"


def config_options(service: RcloneService) -> list[str]:
    """Return the options for a person to run rclone with the remote of *service*."""
    return ["--config", service.config_file] if service.config_file is not None else []


def sends_config_file(sync: RcloneSyncConfig, config: Config) -> bool:
    """Return whether the host of *sync* gets a copy of the file that is here."""
    return _service(sync, config).send_config_file and isinstance(
        host_volume(sync, config),
        RemoteVolume,
    )


def _sent_files(sync: RcloneSyncConfig, config: Config) -> SentFiles:
    """
    Return rclone's configuration file, for a host that gets a copy, else nothing.

    Raises :class:`~nbkp.syncengine.configfile.ConfigFileError` when it cannot be sent.
    """
    path = _service(sync, config).config_file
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


def _config_argument(sync: RcloneSyncConfig, config: Config) -> str:
    # The copy's path is in the environment already. A script cannot hold a tilde, which
    # stands for its newlines.
    return (
        ""
        if sends_config_file(sync, config)
        else (_service(sync, config).config_file or "").removeprefix("~/")
    )


def _directory(sync: RcloneSyncConfig, config: Config, dest_suffix: str | None) -> str:
    source = config.source_endpoint(sync)
    if source is not None:
        return resolve_source_path(config.volumes[source.volume], source)
    assert sync.destination is not None  # noqa: S101 -- validation: one of the two
    return resolve_destination_path(sync.destination, config, dest_suffix)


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


def _options(sync: RcloneSyncConfig, config: Config, *, dry_run: bool) -> list[str]:
    return [
        *_PROGRESS_OPTIONS,
        *([] if _OTHER_SYMLINK_OPTIONS & {*sync.options} else [_KEEP_SYMLINKS]),
        # First, as the first rule that matches wins.
        *(f"--filter={rule}" for rule in (*_own_filters(sync, config), *sync.filters)),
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
        [f"with a copy of {_service(sync, config).config_file}, deleted afterwards"]
        if sends_config_file(sync, config)
        else []
    )
    return (
        (
            f"make {remote} match {directory}{host} with rclone"
            if sync.source is not None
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
    credential_id = _service(sync, config).credential_id
    return run_on_host(
        script_command(
            _PACKAGE,
            "transfer.sh",
            _config_argument(sync, config),
            "export" if sync.source is not None else "import",
            _directory(sync, config, dest_suffix),
            sync.source_subdir or "",
            remote_path(sync, config),
            *_options(sync, config, dry_run=dry_run),
        ),
        host_volume(sync, config),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets=(
            {_PASSWORD_VARIABLE: credential_fn(credential_id)}
            if credential_id is not None
            else {}
        ),
        files=_sent_files(sync, config),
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

    A configuration file that cannot be sent is refused first, before its password is
    needed.
    """
    try:
        files = _sent_files(sync, config)
    except ConfigFileError as e:
        return e.answer
    credential_id = _service(sync, config).credential_id
    if credential_id is not None and credential_fn is None:
        return SERVICE_READY
    secrets = (
        {_PASSWORD_VARIABLE: credential_fn(credential_id)}
        if credential_id is not None and credential_fn is not None
        else NO_SECRETS
    )
    volume = host_volume(sync, config)
    reachability = mega or MegaReachability()

    def ask(action: str, path: str, *options: str) -> subprocess.CompletedProcess[str]:
        return run(
            command_with_inputs(
                script_command(
                    _PACKAGE,
                    "check.sh",
                    _config_argument(sync, config),
                    "copy" if files else "encrypted" if secrets else "any",
                    action,
                    path,
                    *options,
                ),
            ),
            volume,
            resolved_endpoints,
            stdin=inputs_text(secrets, files),
            idempotent=True,
        )

    def mega_answers() -> bool:
        return reachability.answers(volume, resolved_endpoints, run)

    def mega_answers_gateway(host: str) -> bool:
        # On this host, the gateway reaches what this host does. Asking that leaves
        # nothing behind, which a write that gets no answer can.
        return (
            mega_answers()
            if _THIS_HOST.match(host) is not None
            else reachability.answers_through(
                host,
                volume,
                resolved_endpoints,
                lambda: ask(
                    "write",
                    f"{_service(sync, config).remote}:{HEALTH_CHECK_FOLDER}",
                ),
            )
        )

    try:
        return _ask(
            sync,
            _service(sync, config),
            lambda path: _Listing.of(ask("list", path, _SHOW_HEADERS)),
            mega_answers,
            mega_answers_gateway,
        )
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)


@dataclass(frozen=True)
class _Listing:
    """What rclone said when asked to list a folder, and who answered it."""

    returncode: int
    messages: str
    host: str
    """The first host that rclone asked."""
    is_from_megacmd: bool

    @classmethod
    def of(cls, result: subprocess.CompletedProcess[str]) -> _Listing:
        asked = _ASKED_HOST.search(result.stdout)
        return cls(
            result.returncode,
            _DEBUG_ENTRY.sub("", result.stdout),
            asked[1] if asked is not None else "",
            _MEGACMD_LISTING.search(result.stdout) is not None,
        )

    @property
    def is_missing(self) -> bool:
        return self.returncode == _NOT_FOUND_EXIT_CODE


def _ask(
    sync: RcloneSyncConfig,
    service: RcloneService,
    list_folder: Callable[[str], _Listing],
    mega_answers: Callable[[], bool],
    mega_answers_gateway: Callable[[str], bool],
) -> ServiceAnswer:
    listed = list_folder(f"{service.remote}:{sync.path}")
    if listed.returncode == _RENEWS_SIGN_IN_EXIT_CODE:
        return ServiceAnswer(
            ServiceState.FILE_REFUSED,
            ", ".join(dict.fromkeys(listed.messages.splitlines())),
            RefusalKind.FILE_RENEWS_SIGN_IN,
        )
    # An export may create the folder of its path. When the one of the remote itself is
    # missing, it more likely moved, and an export would fail or fill another one. A
    # missing folder does not tell who answered either.
    root = (
        list_folder(f"{service.remote}:") if listed.is_missing and sync.path else listed
    )
    if root.is_missing:
        return _refusal(root.messages, RefusalKind.REMOTE_FOLDER_MISSING)
    if listed.returncode == 0 or (listed.is_missing and sync.source is not None):
        # Offline, MEGAcmd still lists what it remembers.
        return (
            SERVICE_READY
            if not root.is_from_megacmd or mega_answers_gateway(root.host)
            else ServiceAnswer(
                ServiceState.NO_ANSWER,
                refusal=RefusalKind.GATEWAY_CUT_OFF,
            )
        )
    elif NO_ANSWER.search(listed.messages) or (
        _MEGA_SIGN_IN_FAILED in listed.messages and not mega_answers()
    ):
        return ServiceAnswer(ServiceState.NO_ANSWER)
    else:
        return _refusal(listed.messages, _refusal_kind(listed.messages))


def _refusal_kind(output: str) -> RefusalKind:
    return (
        RefusalKind.REMOTE_MISSING if _REMOTE_MISSING in output else RefusalKind.OTHER
    )


def _refusal(output: str, kind: RefusalKind) -> ServiceAnswer:
    lines = output.strip().splitlines()
    return ServiceAnswer(
        ServiceState.REFUSED,
        _LOG_PREFIX.sub("", lines[-1]) if lines else "",
        kind,
    )
