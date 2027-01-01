"""Asking a cloud storage service whether an rclone sync can use it."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from nbkp.config import Config, RcloneService, RcloneSyncConfig
from nbkp.credentials import CredentialFn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.configfile import ConfigFileError
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.process import NO_SECRETS, command_with_inputs, inputs_text
from nbkp.syncengine.rclone.engine import (
    PACKAGE,
    PASSWORD_VARIABLE,
    config_argument,
    sent_files,
    service_of,
)
from nbkp.syncengine.rclone.mega import HEALTH_CHECK_FOLDER, MegaReachability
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
        files = sent_files(sync, config)
    except ConfigFileError as e:
        return e.answer
    credential_id = service_of(sync, config).credential_id
    if credential_id is not None and credential_fn is None:
        return SERVICE_READY
    secrets = (
        {PASSWORD_VARIABLE: credential_fn(credential_id)}
        if credential_id is not None and credential_fn is not None
        else NO_SECRETS
    )
    volume = host_volume(sync, config)
    reachability = mega or MegaReachability()

    def ask(action: str, path: str, *options: str) -> subprocess.CompletedProcess[str]:
        return run(
            command_with_inputs(
                script_command(
                    PACKAGE,
                    "check.sh",
                    config_argument(sync, config),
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
                    f"{service_of(sync, config).remote}:{HEALTH_CHECK_FOLDER}",
                ),
            )
        )

    try:
        return _ask(
            sync,
            service_of(sync, config),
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
