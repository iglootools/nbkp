"""Asking a cloud storage service whether an rclone sync can use it."""

import posixpath
import re
import subprocess
from collections.abc import Iterable
from dataclasses import KW_ONLY, dataclass, field

from nbkp.config import (
    Config,
    RcloneSyncConfig,
    RepositoryService,
    RepositorySyncConfig,
    SyncSlug,
    Volume,
)
from nbkp.credentials import CredentialFn
from nbkp.fsprotocol import DESTINATION_SENTINEL
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.configfile import ConfigFileError
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.process import (
    NO_SECRETS,
    Secrets,
    SentFiles,
    command_with_inputs,
    inputs_text,
)
from nbkp.syncengine.rclone.engine import (
    PACKAGE,
    PASSWORD_VARIABLE,
    config_argument,
    is_export,
    sent_files,
    service_of,
)
from nbkp.syncengine.rclone.mega import HEALTH_CHECK_FOLDER, MegaReachability
from nbkp.syncengine.rclone.sentinel import parse_sentinel, render_sentinel
from nbkp.syncengine.rclone.sharing import unsafe_owner
from nbkp.syncengine.repository import through_rclone
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import (
    NO_ANSWER,
    SERVICE_READY,
    RefusalKind,
    ServiceAnswer,
    ServiceState,
)

_RENEWS_SIGN_IN_EXIT_CODE = 70
"""How ``check.sh`` ends when a remote of the file would save a renewed sign-in."""

_LOCAL_FOLDER_EXIT_CODE = 71
"""How ``check.sh`` ends when the remote leads to a folder of the host."""

# A missing folder, and a missing file in a folder that is there.
_NOT_FOUND_EXIT_CODES = frozenset({3, 4})

# With another password, a "crypt" remote lists its folder as if it were empty.
_NAME_NOT_DECRYPTED = "undecryptable"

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


@dataclass(frozen=True)
class FolderCheck:
    """What the service said of the folder of a sync, and what the folder holds."""

    answer: ServiceAnswer
    names: tuple[str, ...] = ()
    """The names in an export's folder that no sentinel gives to a sync."""
    owners: tuple[SyncSlug, ...] = ()
    """The syncs that the sentinel of an export's folder names."""
    hides_names: bool = False
    """Whether rclone left out names that it cannot decrypt."""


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
    Return whether rclone can use the path of *sync*, on the host that will run it.

    It has to be able to list it and, for an export, the sentinel there has to name
    *sync*, and no other sync that it cannot share the folder with.

    When its configuration has a password and there is no *credential_fn* to get it,
    nothing can be asked, and the service passes for ready. *mega* remembers whether
    MEGA answers from one sync to the next; without it, it is asked again.

    A configuration file that cannot be sent is refused first, before its password is
    needed.
    """
    return check_folder(
        sync,
        config,
        resolved_endpoints,
        credential_fn=credential_fn,
        run=run,
        mega=mega,
    ).answer


def check_folder(
    sync: RcloneSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner = run_on_volume,
    mega: MegaReachability | None = None,
) -> FolderCheck:
    """Do what :func:`check_service` does, and return also what the folder holds."""
    try:
        files = sent_files(sync, config)
    except ConfigFileError as e:
        return FolderCheck(e.answer)
    credential_id = service_of(sync, config).credential_id
    if credential_id is not None and credential_fn is None:
        return FolderCheck(SERVICE_READY)
    asker = _Asker(
        sync,
        config,
        resolved_endpoints,
        secrets=_secrets(sync, config, credential_fn),
        files=files,
        run=run,
        mega=mega or MegaReachability(),
    )
    try:
        return (
            _check_export(asker)
            if is_export(sync, config)
            else FolderCheck(_listing_answer(asker, asker.list_folder(sync.path)))
        )
    except ssh_connection_errors():
        return FolderCheck(ServiceAnswer(ServiceState.NO_ANSWER))


def mark_folder(
    sync: RcloneSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    shared_with: Iterable[SyncSlug] = (),
    credential_fn: CredentialFn,
    run: VolumeCommandRunner = run_on_volume,
    mega: MegaReachability | None = None,
) -> ServiceAnswer:
    """
    Give the folder of *sync*, an export, to it, and return what a check says then.

    The folder is created if missing, and a sentinel that is there is replaced by one
    that names *sync* and those it is *shared_with*: whether *sync* may have the folder
    is for the caller to know.
    """
    try:
        asker = _Asker(
            sync,
            config,
            resolved_endpoints,
            secrets=_secrets(sync, config, credential_fn),
            files=sent_files(sync, config),
            run=run,
            mega=mega or MegaReachability(),
        )
        created = asker.ask(
            "create",
            _sentinel_path(sync),
            *render_sentinel({sync.slug, *shared_with}),
        )
        if created.returncode != 0:
            return _failure(asker, created)
    except ConfigFileError as e:
        return e.answer
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)
    return check_service(
        sync,
        config,
        resolved_endpoints,
        credential_fn=credential_fn,
        run=run,
        mega=mega,
    )


def _secrets(
    sync: RcloneSyncConfig,
    config: Config,
    credential_fn: CredentialFn | None,
) -> Secrets:
    credential_id = service_of(sync, config).credential_id
    return (
        {PASSWORD_VARIABLE: credential_fn(credential_id)}
        if credential_id is not None and credential_fn is not None
        else NO_SECRETS
    )


def _sentinel_path(sync: RcloneSyncConfig) -> str:
    return posixpath.join(sync.path, DESTINATION_SENTINEL)


@dataclass(frozen=True)
class _Reply:
    """What rclone said when asked something, and who answered it."""

    returncode: int
    output: str
    """What it found."""
    messages: str
    host: str
    """The first host that rclone asked."""
    is_from_megacmd: bool
    hides_names: bool

    @classmethod
    def of(cls, result: subprocess.CompletedProcess[str]) -> _Reply:
        asked = _ASKED_HOST.search(result.stderr)
        return cls(
            result.returncode,
            result.stdout,
            _DEBUG_ENTRY.sub("", result.stderr),
            asked[1] if asked is not None else "",
            _MEGACMD_LISTING.search(result.stderr) is not None,
            _NAME_NOT_DECRYPTED in result.stderr,
        )

    @property
    def is_missing(self) -> bool:
        return self.returncode in _NOT_FOUND_EXIT_CODES


@dataclass(frozen=True)
class _Asker:
    """Runs rclone for a sync on its host, to ask its service something."""

    sync: RcloneSyncConfig
    config: Config
    resolved_endpoints: ResolvedEndpoints
    _: KW_ONLY
    # Not in the representation, which could end up in a message.
    secrets: Secrets = field(repr=False)
    files: SentFiles = field(repr=False)
    run: VolumeCommandRunner
    mega: MegaReachability

    def ask(self, action: str, path: str, *args: str) -> _Reply:
        """Return what ``check.sh`` says for *action* on *path* of the remote."""
        return _Reply.of(self._run(action, path, *args))

    def list_folder(self, path: str) -> _Reply:
        return self.ask("list", path, _SHOW_HEADERS)

    def mega_answers(self) -> bool:
        return self.mega.answers(self._volume, self.resolved_endpoints, self.run)

    def is_cut_off(self, reply: _Reply) -> bool:
        """
        Return whether *reply* is what MEGAcmd remembers, as MEGA does not answer it.

        On this host, the gateway reaches what this host does. Asking that leaves
        nothing behind, which a write that gets no answer can.
        """
        if not reply.is_from_megacmd:
            return False
        return not (
            self.mega_answers()
            if _THIS_HOST.match(reply.host) is not None
            else self.mega.answers_through(
                reply.host,
                self._volume,
                self.resolved_endpoints,
                lambda: self._run("write", HEALTH_CHECK_FOLDER),
            )
        )

    @property
    def _volume(self) -> Volume:
        return host_volume(self.sync, self.config)

    def _run(
        self,
        action: str,
        path: str,
        *args: str,
    ) -> subprocess.CompletedProcess[str]:
        return self.run(
            command_with_inputs(
                script_command(
                    PACKAGE,
                    "check.sh",
                    config_argument(self.sync, self.config),
                    "copy" if self.files else "encrypted" if self.secrets else "any",
                    action,
                    f"{service_of(self.sync, self.config).remote}:{path}",
                    *args,
                ),
            ),
            self._volume,
            self.resolved_endpoints,
            stdin=inputs_text(self.secrets, self.files),
            idempotent=True,
        )


_CUT_OFF = ServiceAnswer(ServiceState.NO_ANSWER, refusal=RefusalKind.GATEWAY_CUT_OFF)


def _check_export(asker: _Asker) -> FolderCheck:
    sync = asker.sync
    read = asker.ask("read", _sentinel_path(sync), _SHOW_HEADERS)
    # Some services, such as S3, give nothing for a file that is missing, and no error.
    if read.returncode == 0 and read.output:
        return (
            FolderCheck(_CUT_OFF)
            if asker.is_cut_off(read)
            else _check_owners(sync, asker.config, parse_sentinel(read.output))
        )
    if NO_ANSWER.search(read.messages) and not read.is_from_megacmd:
        return FolderCheck(ServiceAnswer(ServiceState.NO_ANSWER))
    # A missing sentinel does not tell whether the remote is right, nor what is there.
    listed = asker.list_folder(sync.path)
    answer = _listing_answer(asker, listed)
    names = tuple(listed.output.splitlines()) if listed.returncode == 0 else ()
    if answer.state is not ServiceState.READY:
        return FolderCheck(answer)
    elif DESTINATION_SENTINEL not in names:
        return FolderCheck(
            _not_marked(RefusalKind.SENTINEL_MISSING),
            names,
            hides_names=listed.hides_names,
        )
    elif read.returncode == 0:
        return FolderCheck(_not_marked(RefusalKind.SENTINEL_UNREADABLE), names)
    else:
        return FolderCheck(_failure(asker, read), names)


def _check_owners(
    sync: RcloneSyncConfig,
    config: Config,
    owners: tuple[SyncSlug, ...] | None,
) -> FolderCheck:
    """Return what the *owners* that the sentinel names mean for *sync*."""
    if owners is None:
        answer = _not_marked(RefusalKind.SENTINEL_UNREADABLE)
    elif sync.slug not in owners:
        answer = _not_marked(RefusalKind.SENTINEL_OF_ANOTHER_SYNC, ", ".join(owners))
    elif (other := unsafe_owner(sync, owners, config)) is not None:
        answer = _not_marked(RefusalKind.SENTINEL_SHARED_UNSAFELY, other)
    else:
        answer = SERVICE_READY
    return FolderCheck(answer, owners=owners or ())


def _not_marked(kind: RefusalKind, detail: str = "") -> ServiceAnswer:
    return ServiceAnswer(ServiceState.FOLDER_NOT_MARKED, detail, kind)


def check_repository_remote(
    sync: RepositorySyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """
    Return whether the repository of *sync* is on no remote that is a local folder.

    It is for a repository that its tool reaches with rclone, and ready for any other.
    When rclone's configuration does not open, that tool is left to say so.
    """
    service = config.service_of(sync, RepositoryService)
    if not through_rclone(service.repository) or credential_fn is None:
        return SERVICE_READY
    try:
        result = run(
            command_with_inputs(
                script_command(
                    PACKAGE,
                    "check.sh",
                    *("", "any", "locate"),
                    (service.repository or "").removeprefix("rclone:"),
                ),
            ),
            host_volume(sync, config),
            resolved_endpoints,
            # Those of its configuration: rclone is asked for nothing else.
            stdin=inputs_text(
                {
                    name: credential_fn(credential_id)
                    for name, credential_id in service.secret_variables.items()
                    if name.startswith("RCLONE_")
                },
            ),
            idempotent=True,
        )
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)
    return (
        ServiceAnswer(ServiceState.LOCAL_FOLDER, result.stderr.strip())
        if result.returncode == _LOCAL_FOLDER_EXIT_CODE
        else SERVICE_READY
    )


def _listing_answer(asker: _Asker, listed: _Reply) -> ServiceAnswer:
    """Return what *listed*, the folder of the sync, says of the service."""
    sync = asker.sync
    # An export may create the folder of its path. When the one of the remote itself is
    # missing, it more likely moved, and an export would fail or fill another one. A
    # missing folder does not tell who answered either.
    root = asker.list_folder("") if listed.is_missing and sync.path else listed
    if root.is_missing:
        return _refusal(root.messages, RefusalKind.REMOTE_FOLDER_MISSING)
    elif listed.returncode == 0 or (
        listed.is_missing and is_export(sync, asker.config)
    ):
        # Offline, MEGAcmd still lists what it remembers.
        return _CUT_OFF if asker.is_cut_off(root) else SERVICE_READY
    else:
        return _failure(asker, listed)


def _failure(asker: _Asker, reply: _Reply) -> ServiceAnswer:
    if reply.returncode == _RENEWS_SIGN_IN_EXIT_CODE:
        return ServiceAnswer(
            ServiceState.FILE_REFUSED,
            ", ".join(dict.fromkeys(reply.messages.splitlines())),
            RefusalKind.FILE_RENEWS_SIGN_IN,
        )
    elif reply.returncode == _LOCAL_FOLDER_EXIT_CODE:
        return ServiceAnswer(ServiceState.LOCAL_FOLDER, reply.messages.strip())
    elif NO_ANSWER.search(reply.messages) or (
        _MEGA_SIGN_IN_FAILED in reply.messages and not asker.mega_answers()
    ):
        return ServiceAnswer(ServiceState.NO_ANSWER)
    else:
        return _refusal(reply.messages, _refusal_kind(reply.messages))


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
