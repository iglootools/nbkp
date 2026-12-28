"""Fixes for sync errors."""

import shlex
from collections.abc import Callable

from rich.padding import Padding

from nbkp.config import (
    BaseSyncConfig,
    CommandSyncConfig,
    CredentialId,
    DatabaseSyncConfig,
    GithubService,
    GithubSyncConfig,
    GitSyncConfig,
    HostSyncConfig,
    RcloneService,
    RcloneSyncConfig,
)
from nbkp.config.output import endpoint_path
from nbkp.fsprotocol import (
    LATEST_LINK,
)
from nbkp.preflight.output.remediation.common import (
    FIX,
    STEP,
    Lines,
    TroubleshootContext,
    credential_lines,
    format_command,
    format_line,
)
from nbkp.preflight.status.sync import SyncErrorKind
from nbkp.remote.ssh import wrap_cmd
from nbkp.syncengine.command.command import fill_placeholders
from nbkp.syncengine.database.engine import connect_command
from nbkp.syncengine.engines import required_extra
from nbkp.syncengine.git.mirror import server_urls
from nbkp.syncengine.github.engine import new_token_url, ssh_address
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.rclone.engine import remote_path
from nbkp.syncengine.rclone.mega import reach_command
from nbkp.syncengine.service import RefusalKind
from nbkp.syncengine.versions import OutdatedProgram


def format_sync_error_fix(
    sync: BaseSyncConfig,
    error: SyncErrorKind,
    ctx: TroubleshootContext,
    *,
    missing_programs: tuple[str, ...] = (),
    outdated_programs: tuple[OutdatedProgram, ...] = (),
    missing_credentials: tuple[CredentialId, ...] = (),
    service_refusal: str = "",
    refusal_kind: RefusalKind = RefusalKind.OTHER,
) -> Lines:
    """
    Return the fix for the sync-level error *error* on *sync*.

    *missing_programs* are those its host lacks, *outdated_programs* those it has in too
    old a version, *missing_credentials* the ids the credential provider gives no secret
    for, *service_refusal* what the service it talks to said, and *refusal_kind* why it
    refused, when nbkp can tell.
    """
    match error:
        case SyncErrorKind.DISABLED:
            return [format_line(FIX, "Enable the sync in the configuration file.")]
        case SyncErrorKind.ENDPOINT_HOST_ERRORS:
            return [
                format_line(
                    FIX,
                    "A host this sync runs on is missing required tools. Fix the SSH"
                    " endpoint errors reported above (for local volumes, under"
                    " 'localhost').",
                ),
            ]
        case SyncErrorKind.ENGINE_TOOL_UNAVAILABLE if (
            missing_programs or outdated_programs
        ):
            return _programs_fix(missing_programs, outdated_programs)
        case SyncErrorKind.ENGINE_TOOL_UNAVAILABLE:
            return [
                format_line(
                    FIX,
                    "rsync is missing or too old on a host this sync runs on. Fix the"
                    " SSH endpoint error reported above (for local volumes, under"
                    " 'localhost'). Until then, `nbkp run` skips this sync and fails"
                    " once the others have run.",
                ),
            ]
        case SyncErrorKind.CREDENTIAL_UNAVAILABLE:
            return [
                format_line(
                    FIX,
                    "A credential this sync needs could not be retrieved. Until it can,"
                    " `nbkp run` skips this sync and fails once the others have run.",
                ),
                *credential_lines(missing_credentials, ctx),
            ]
        case SyncErrorKind.SERVICE_REFUSED:
            return [
                format_line(
                    FIX,
                    "The service this sync talks to answers, but refuses: ",
                    service_refusal or "it gave no reason",
                ),
                *_service_refused_fix(sync, refusal_kind, ctx),
            ]
        case SyncErrorKind.ENGINE_EXTRA_MISSING:
            return [
                format_line(
                    FIX,
                    "Install nbkp with the package this sync needs. Name the extras you"
                    " already use too, or they are removed. Until then, `nbkp run`"
                    " skips this sync and fails once the others have run:",
                ),
                format_command(f"uv tool install 'nbkp[{required_extra(sync)}]'"),
            ]
        case SyncErrorKind.SERVICE_UNAVAILABLE:
            return _service_unavailable_fix(sync, ctx)
        case SyncErrorKind.SRC_EP_LATEST_DEVNULL_NO_UPSTREAM:
            src_ep = ctx.config.source_endpoint(sync)
            path = (
                endpoint_path(ctx.config.volumes[src_ep.volume], src_ep.subdir)
                if src_ep is not None
                else ""
            )
            return [
                format_line(
                    FIX,
                    "Source ",
                    f"{path}/{LATEST_LINK}",
                    " points to /dev/null but no enabled upstream sync in this run"
                    " writes to this endpoint. Either run the upstream sync first"
                    " (or select it too with --sync) or reset the symlink to point"
                    " to a valid snapshot.",
                ),
            ]
        case SyncErrorKind.DRY_RUN_SRC_EP_SNAPSHOT_PENDING:
            return [
                format_line(
                    FIX,
                    "The source endpoint's latest symlink points to /dev/null (no"
                    " snapshot yet). In dry-run mode, the upstream sync does not"
                    " create a real snapshot, so this sync is skipped. Run without"
                    " --dry-run to execute the full chain.",
                ),
            ]
        case (
            SyncErrorKind.SOURCE_ENDPOINT_INACTIVE
            | SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE
        ):
            return [format_line(FIX, "Fix the endpoint errors reported above.")]


def _programs_fix(
    missing: tuple[str, ...],
    outdated: tuple[OutdatedProgram, ...],
) -> Lines:
    return [
        *(
            [
                format_line(
                    FIX,
                    "Install what this sync needs on the host that holds its"
                    " endpoints, where nbkp does not find it on the PATH: ",
                    ", ".join(missing),
                    ".",
                ),
            ]
            if missing
            else []
        ),
        *(
            format_line(
                FIX,
                f"Upgrade {program.name} on the host that holds this sync's endpoints:"
                f" it has version {program.version}, and the sync needs"
                f" {program.minimum_version} or later.",
            )
            for program in outdated
        ),
        format_line(
            FIX,
            "Until then, `nbkp run` skips this sync and fails once the others have"
            " run.",
        ),
    ]


def _service_refused_fix(
    sync: BaseSyncConfig,
    kind: RefusalKind,
    ctx: TroubleshootContext,
) -> Lines:
    ids = ctx.config.credential_ids_of(sync)
    if isinstance(sync, RcloneSyncConfig):
        return _rclone_refused_fix(sync, kind, ids, ctx)
    if isinstance(sync, DatabaseSyncConfig):
        volume = host_volume(sync, ctx.config)
        command = connect_command(sync, ctx.config)
        return [
            format_line(FIX, "See what the server says where the sync runs:"),
            format_command(wrap_cmd(command, volume, ctx.resolved_endpoints)),
            *(credential_lines(ids, ctx) if ids else []),
        ]
    new_token = (
        [
            format_line(STEP, "create one, for all of the owner's repositories: "),
            format_command(new_token_url(sync, ctx.config), STEP),
        ]
        if isinstance(sync, GithubSyncConfig)
        else []
    )
    return [
        *_ssh_key_fix(sync, ctx),
        *(
            [
                format_line(
                    FIX,
                    "If it refused the token, check that it has not expired and may"
                    " read what is backed up. Store a new one under the same id:",
                ),
                *new_token,
                *credential_lines(ids, ctx),
            ]
            if ids
            else _fallback_fix(sync, ctx)
        ),
    ]


def _fallback_fix(sync: BaseSyncConfig, ctx: TroubleshootContext) -> Lines:
    """Return the fix for a token that the config does not name."""
    if not isinstance(sync, GithubSyncConfig):
        return []
    fallback = ctx.config.service_of(sync, GithubService).secret_fallback
    return [
        format_line(
            FIX,
            "If it refused the token, that is the one in ",
            " or ".join(fallback.variables),
            " in the environment, or else that of the account `gh` is signed in to."
            " Replace or unset the variable, or sign in again:",
        ),
        format_command(shlex.join(fallback.sign_in)),
    ]


def _ssh_key_fix(sync: BaseSyncConfig, ctx: TroubleshootContext) -> Lines:
    if not isinstance(sync, GithubSyncConfig) or sync.protocol != "ssh":
        return []
    return [
        format_line(
            FIX,
            "If it refused the SSH key, or its own is not known yet, sign in once by"
            " hand on the host that runs git:",
        ),
        format_command(_ssh_sign_in(sync, ctx)),
        format_line(
            STEP,
            "nbkp cannot answer a prompt: load a key that has a passphrase in an SSH"
            " agent. To use the token instead of a key, set `protocol: https`.",
        ),
    ]


def _ssh_sign_in(sync: GithubSyncConfig, ctx: TroubleshootContext) -> str:
    """Return the command that signs in to GitHub from the host of *sync*."""
    return wrap_cmd(
        ["ssh", "-T", ssh_address(ctx.config.service_of(sync, GithubService))],
        host_volume(sync, ctx.config),
        ctx.resolved_endpoints,
    )


def _rclone_refused_fix(
    sync: RcloneSyncConfig,
    kind: RefusalKind,
    credential_ids: tuple[CredentialId, ...],
    ctx: TroubleshootContext,
) -> Lines:
    def on_host(*cmd: str) -> Padding:
        volume = host_volume(sync, ctx.config)
        return format_command(wrap_cmd([*cmd], volume, ctx.resolved_endpoints))

    remote = ctx.config.service_of(sync, RcloneService).remote
    match kind:
        case RefusalKind.REMOTE_MISSING:
            return [
                format_line(
                    FIX,
                    "rclone has no remote named ",
                    remote,
                    " where the sync runs. Compare with those it has, then correct the"
                    " service's `remote`, or add it:",
                ),
                on_host("rclone", "listremotes"),
                on_host("rclone", "config"),
            ]
        case RefusalKind.GATEWAY_FOLDER_MISSING:
            return [
                format_line(
                    FIX,
                    "MEGAcmd has no folder at the address of the remote ",
                    remote,
                    ": it was renamed, moved or deleted. See what MEGAcmd serves, on"
                    " the machine where it runs:",
                ),
                format_command("mega-webdav"),
                *_new_address_fix(remote, on_host),
            ]
        case RefusalKind.GATEWAY_FOLDER_NOT_SERVED:
            return [
                format_line(
                    FIX,
                    "MEGAcmd runs, but does not serve the folder of the remote ",
                    remote,
                    ". On the machine where it runs, see what it serves, and serve that"
                    " folder again:",
                ),
                format_command("mega-webdav"),
                format_command("mega-webdav <folder>"),
                *_new_address_fix(remote, on_host),
            ]
        case RefusalKind.OTHER:
            return _rclone_other_refusal_fix(sync, credential_ids, ctx, on_host)


def _new_address_fix(remote: str, on_host: Callable[..., Padding]) -> Lines:
    return [
        format_line(
            FIX,
            "Then give the address it prints to the remote, where the sync runs."
            " If that is an alias, change the remote it stands for instead:",
        ),
        on_host("rclone", "config", "update", remote, "url=<address>"),
    ]


def _rclone_other_refusal_fix(
    sync: RcloneSyncConfig,
    credential_ids: tuple[CredentialId, ...],
    ctx: TroubleshootContext,
    on_host: Callable[..., Padding],
) -> Lines:
    return [
        format_line(FIX, "See what rclone says where the sync runs:"),
        on_host("rclone", "listremotes"),
        on_host(*_list_remote_command(sync, ctx)),
        *(
            [
                format_line(
                    FIX,
                    "rclone's configuration must be encrypted, with the password that"
                    " nbkp has. To encrypt it, or change its password:",
                ),
                on_host("rclone", "config", "encryption", "set"),
                *credential_lines(credential_ids, ctx),
            ]
            if credential_ids
            else []
        ),
    ]


def _list_remote_command(sync: RcloneSyncConfig, ctx: TroubleshootContext) -> list[str]:
    return ["rclone", "lsf", "--max-depth", "1", remote_path(sync, ctx.config)]


def _service_unavailable_fix(sync: BaseSyncConfig, ctx: TroubleshootContext) -> Lines:
    """Return the check that failed, to run by hand: nbkp does not keep its output."""

    def on_host(sync: HostSyncConfig, check: list[str]) -> str:
        return wrap_cmd(
            check,
            host_volume(sync, ctx.config),
            ctx.resolved_endpoints,
        )

    match sync:
        case CommandSyncConfig():
            command = fill_placeholders(sync.available_when, sync, ctx.config)
            checks = [on_host(sync, command)]
        case GitSyncConfig():
            checks = [
                on_host(sync, ["git", "ls-remote", url, "HEAD"])
                for url in server_urls(sync)
            ]
        case GithubSyncConfig():
            curl = ["curl", "-sSI", ctx.config.service_of(sync, GithubService).url]
            checks = (
                # From here, which lists the repositories, then from where git runs.
                [shlex.join(curl), _ssh_sign_in(sync, ctx)]
                if sync.protocol == "ssh"
                else [on_host(sync, curl)]
            )
        case RcloneSyncConfig():
            checks = [
                on_host(sync, _list_remote_command(sync, ctx)),
                *(
                    [on_host(sync, reach_command())]
                    if ctx.config.service_of(sync, RcloneService).gateway is not None
                    else []
                ),
            ]
        case DatabaseSyncConfig():
            checks = [on_host(sync, connect_command(sync, ctx.config))]
        case _:
            return []
    gateway = (
        isinstance(sync, RcloneSyncConfig)
        and ctx.config.service_of(sync, RcloneService).gateway is not None
    )
    return [
        format_line(
            FIX,
            "Nothing to do if what this sync talks to is expected to be away: it runs"
            " once that answers. Otherwise, see why it does not:",
        ),
        *map(format_command, checks),
        *(
            [
                format_line(
                    FIX,
                    "On the machine where MEGAcmd runs, see what it serves. This also"
                    " starts it if it is not running:",
                ),
                format_command("mega-webdav"),
            ]
            if gateway
            else []
        ),
    ]
