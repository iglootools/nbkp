"""Fixes for sync errors."""

import shlex
from collections.abc import Callable

from rich.padding import Padding

from nbkp.config import (
    REPOSITORY_DIR,
    BaseSyncConfig,
    BorgService,
    BorgSyncConfig,
    CommandSyncConfig,
    CredentialId,
    DatabaseSyncConfig,
    ForgeService,
    ForgeSyncConfig,
    GitSyncConfig,
    HostSyncConfig,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    RepositoryService,
    RepositorySyncConfig,
    ResticService,
    ResticSyncConfig,
)
from nbkp.config.output import endpoint_path
from nbkp.fsprotocol import LATEST_LINK
from nbkp.identity.cloud import FolderLook
from nbkp.identity.output.cloud import shared_unsafely_message
from nbkp.lockfile import LOCK_FILE
from nbkp.preflight.output.identity import (
    service_conflict_message,
    source_conflict_message_of,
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
from nbkp.remote.ssh import shell_join, wrap_cmd
from nbkp.syncengine.command.command import fill_placeholders
from nbkp.syncengine.database.engine import connect_command
from nbkp.syncengine.engines import required_extra
from nbkp.syncengine.forge.mirroring import new_token_url
from nbkp.syncengine.git.mirror import server_urls
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.rclone.engine import (
    config_options,
    remote_path,
    sends_config_file,
)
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
    for, *service_refusal* what the service it talks to said, and *refusal_kind* why the
    sync cannot use it, when nbkp can tell.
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
        case SyncErrorKind.SERVICE_ID_CONFLICT:
            return [*_service_conflict_fix(sync, ctx), _until_then()]
        case SyncErrorKind.SERVICE_SOURCE_CONFLICT:
            message = source_conflict_message_of(ctx.identity, sync, ctx.config)
            return [format_line(FIX, f"{message}."), _until_then()]
        case SyncErrorKind.SERVICE_SHARED_UNSAFELY:
            return [*_shared_unsafely_fix(sync, ctx), _until_then()]
        case SyncErrorKind.CONFIG_FILE_REFUSED:
            return [
                *_config_file_fix(refusal_kind, service_refusal),
                format_line(
                    FIX,
                    "Until then, `nbkp run` skips this sync and fails once the others"
                    " have run.",
                ),
            ]
        case SyncErrorKind.LOCK_NOT_WRITTEN:
            return [
                format_line(
                    FIX,
                    "The sync uses a drive or a folder for the first time, and its id"
                    f" could not be written to {LOCK_FILE}, beside the config. Make the"
                    " file and its directory writable. Until then, `nbkp run` skips"
                    " this sync and fails once the others have run.",
                ),
            ]
        case SyncErrorKind.SERVICE_LOCAL_FOLDER:
            return [
                *_local_folder_fix(sync, service_refusal),
                format_line(
                    FIX,
                    "Until then, `nbkp run` skips this sync and fails once the others"
                    " have run.",
                ),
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
            return _service_unavailable_fix(sync, refusal_kind, ctx)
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


def _until_then() -> Padding:
    return format_line(
        FIX,
        "Until then, `nbkp run` skips this sync and fails once the others have run.",
    )


def _service_conflict_fix(sync: BaseSyncConfig, ctx: TroubleshootContext) -> Lines:
    """Return the fix for what *sync* has on its service, and is not what it was."""
    problem = format_line(FIX, f"{service_conflict_message(ctx.identity, sync.slug)}.")
    match sync:
        case ResticSyncConfig():
            versions, look = "snapshots", _restic_command(sync, ctx, "snapshots")
        case BorgSyncConfig():
            versions, look = "archives", _borg_command(sync, ctx, "repo-list")
        case _:
            return [problem]
    return [
        problem,
        format_line(FIX, f"Its {versions} tell which repository it is:"),
        *_mount_first(sync, ctx),
        format_command(look),
    ]


def _shared_unsafely_fix(sync: BaseSyncConfig, ctx: TroubleshootContext) -> Lines:
    """Return the fix for the other syncs that write to the cloud folder of *sync*."""
    look = (
        ctx.identity.service_conflict(sync.slug) if ctx.identity is not None else None
    )
    if not isinstance(look, FolderLook):
        return []
    others = ", ".join(other for other, _ in look.unshareable)
    return [
        format_line(FIX, f"{shared_unsafely_message(look)}."),
        format_line(
            FIX,
            "Only if you can guarantee that they never write the same file, add to this"
            " sync:",
        ),
        format_line(STEP, f"unsafe-share-folder-with: [{others}]"),
    ]


def _local_folder_fix(sync: BaseSyncConfig, folder: str) -> Lines:
    """Return the fix for a remote of rclone that is *folder*, on the sync's host."""
    return [
        format_line(
            FIX,
            "The remote of rclone leads to a folder of the host that runs the sync: ",
            folder,
            ". This hides from the config that the sync depends on the volume of that"
            " folder. A sync endpoint shows it: nbkp then mounts the volume, skips the"
            " sync while it is absent, and runs the syncs there in order.",
        ),
        *(
            [
                format_line(
                    STEP,
                    "For a copy, replace the service with a sync endpoint on that"
                    " volume, and make the sync an rsync one.",
                ),
                format_line(
                    STEP,
                    "For an encrypted copy, back up to a restic or Borg service that"
                    " has a `sync-endpoint`, or use a sync endpoint on an encrypted"
                    " volume.",
                ),
            ]
            if isinstance(sync, RcloneSyncConfig)
            else [
                format_line(
                    STEP,
                    "In the service, replace `repository` with `sync-endpoint`, a sync"
                    f" endpoint on that volume. Its directory `{REPOSITORY_DIR}` is the"
                    " repository: move an existing one there.",
                ),
            ]
        ),
    ]


def _config_file_fix(kind: RefusalKind, detail: str) -> Lines:
    """Return the fix for a file that is not used: *detail* is its path, or remotes."""
    match kind:
        case RefusalKind.FILE_NOT_ENCRYPTED:
            return [
                format_line(
                    FIX,
                    "nbkp only sends an rclone configuration that is encrypted. Encrypt"
                    " it on this machine, with the password that nbkp has:",
                ),
                format_command(
                    shell_join(
                        ["rclone", "config", "encryption", "set", "--config", detail],
                    ),
                ),
            ]
        case RefusalKind.FILE_RENEWS_SIGN_IN:
            return [
                format_line(
                    FIX,
                    "rclone saves renewed sign-ins in its configuration for these"
                    " remotes, and they would be lost with the copy: ",
                    detail,
                ),
                format_line(
                    STEP,
                    "if the sync uses another remote, give that one a file of its own",
                ),
                format_line(
                    STEP,
                    "otherwise, set up rclone on the host that runs the sync, and"
                    " remove `send-config-file` from the service",
                ),
            ]
        case RefusalKind.FILE_MISSING:
            problem = " does not exist on this machine."
        case _:
            problem = " cannot be read, or is to be sent and is not text."
    return [
        format_line(FIX, "The configuration file ", detail, problem),
    ]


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
    if isinstance(sync, ResticSyncConfig):
        return _restic_refused_fix(sync, kind, ids, ctx)
    if isinstance(sync, BorgSyncConfig):
        return _borg_refused_fix(sync, kind, ids, ctx)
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
        if isinstance(sync, ForgeSyncConfig)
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
    if not isinstance(sync, ForgeSyncConfig):
        return []
    fallback = ctx.config.service_of(sync, ForgeService).secret_fallback
    if fallback is None:
        return [
            format_line(
                FIX,
                "The service has no `credential-id`, so nbkp reads what is public. If"
                " the server asks for a sign-in, name a token there, and create one:",
            ),
            format_command(new_token_url(sync, ctx.config)),
        ]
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
    if not isinstance(sync, ForgeSyncConfig) or sync.protocol != "ssh":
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
            " agent. If git signs in at another address, set `ssh-url` on the service."
            " To use the token instead of a key, set `protocol: https`.",
        ),
    ]


def _ssh_sign_in(sync: ForgeSyncConfig, ctx: TroubleshootContext) -> str:
    """Return the command that signs in to the forge from the host of *sync*."""
    return wrap_cmd(
        ["ssh", "-T", ctx.config.service_of(sync, ForgeService).ssh_address],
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
        return format_command(_where_rclone_is_set_up(sync, [*cmd], ctx))

    place = (
        "on this machine"
        if sends_config_file(sync, ctx.config)
        else "where the sync runs"
    )
    service = ctx.config.service_of(sync, RcloneService)
    remote = service.remote
    options = config_options(service)
    match kind:
        case RefusalKind.REMOTE_MISSING:
            return [
                format_line(
                    FIX,
                    "rclone has no remote named ",
                    remote,
                    f" {place}. Compare with those it has, then correct the"
                    " service's `remote`, or add it:",
                ),
                on_host("rclone", "listremotes", *options),
                on_host("rclone", "config", *options),
            ]
        case RefusalKind.REMOTE_FOLDER_MISSING:
            return [
                format_line(
                    FIX,
                    "The folder that the remote ",
                    remote,
                    " stands for does not exist. If it was renamed, moved or deleted,"
                    " put it back, or correct its address in rclone's configuration,"
                    f" {place}:",
                ),
                on_host("rclone", "config", *options),
                format_line(FIX, "If the remote is new, create its folder once:"),
                on_host("rclone", "mkdir", f"{remote}:", *options),
            ]
        case _:
            return _rclone_other_refusal_fix(
                sync,
                credential_ids,
                ctx,
                on_host,
                place,
            )


def _where_rclone_is_set_up(
    sync: RcloneSyncConfig,
    cmd: list[str],
    ctx: TroubleshootContext,
) -> str:
    """Return *cmd* for the machine that has the configuration of *sync*."""
    return (
        shell_join(cmd)
        if sends_config_file(sync, ctx.config)
        else wrap_cmd(cmd, host_volume(sync, ctx.config), ctx.resolved_endpoints)
    )


def _rclone_other_refusal_fix(
    sync: RcloneSyncConfig,
    credential_ids: tuple[CredentialId, ...],
    ctx: TroubleshootContext,
    on_host: Callable[..., Padding],
    place: str,
) -> Lines:
    options = config_options(ctx.config.service_of(sync, RcloneService))
    return [
        format_line(FIX, f"See what rclone says {place}:"),
        on_host("rclone", "listremotes", *options),
        on_host(*_list_remote_command(sync, ctx)),
        *(
            [
                format_line(
                    FIX,
                    "rclone's configuration must be encrypted, with the password that"
                    " nbkp has. To encrypt it, or change its password:",
                ),
                on_host("rclone", "config", "encryption", "set", *options),
                *credential_lines(credential_ids, ctx),
            ]
            if credential_ids
            else []
        ),
    ]


def _restic_command(sync: ResticSyncConfig, ctx: TroubleshootContext, *cmd: str) -> str:
    """Return the command that runs restic on the repository of *sync* by hand."""
    service = ctx.config.service_of(sync, ResticService)
    return _repository_command(
        sync,
        service,
        ["restic", "--repo", ctx.config.repository_address(service), *cmd],
        ["restic", *cmd],
        ctx,
    )


def _repository_command(
    sync: RepositorySyncConfig,
    service: RepositoryService,
    with_address: list[str],
    without_address: list[str],
    ctx: TroubleshootContext,
) -> str:
    """
    Return the command that runs the tool of *service* by hand.

    *with_address* names the repository, where the setup of nbkp may not.
    """
    volume = host_volume(sync, ctx.config)
    return (
        # It asks for the password there, which nbkp only has here.
        wrap_cmd(
            with_address,
            volume,
            ctx.resolved_endpoints,
        )
        if service.is_on_host and isinstance(volume, RemoteVolume)
        # After the options of nbkp, which would otherwise reach the tool.
        else " ".join(
            [
                ctx.invocation.command(
                    *("services", "exec", service.slug),
                    endpoint_flags=False,
                ),
                "--",
                # nbkp may only learn the path of a volume when it mounts it.
                shell_join(
                    with_address if service.repository is None else without_address,
                ),
            ],
        )
    )


def _mount_first(sync: RepositorySyncConfig, ctx: TroubleshootContext) -> Lines:
    """Return how to mount the volume of a repository, if nbkp mounts it."""
    destination = ctx.config.destination_endpoint(sync)
    if destination is None or ctx.config.volumes[destination.volume].mount is None:
        return []
    return [
        format_line(STEP, "Mount its volume first, as nbkp umounts it after each use:"),
        format_command(
            ctx.invocation.command("disks", "mount", "--volume", destination.volume),
        ),
    ]


def _borg_command(sync: BorgSyncConfig, ctx: TroubleshootContext, *cmd: str) -> str:
    """Return the command that runs Borg on the repository of *sync* by hand."""
    service = ctx.config.service_of(sync, BorgService)
    return _repository_command(
        sync,
        service,
        [sync.program, "--repo", ctx.config.repository_address(service), *cmd],
        [sync.program, *cmd],
        ctx,
    )


def _restic_refused_fix(
    sync: ResticSyncConfig,
    kind: RefusalKind,
    credential_ids: tuple[CredentialId, ...],
    ctx: TroubleshootContext,
) -> Lines:
    return _repository_refused_fix(
        sync,
        kind,
        credential_ids,
        ctx,
        tool="restic",
        create=_restic_command(sync, ctx, "init"),
        see=_restic_command(sync, ctx, "cat", "config"),
    )


def _borg_refused_fix(
    sync: BorgSyncConfig,
    kind: RefusalKind,
    credential_ids: tuple[CredentialId, ...],
    ctx: TroubleshootContext,
) -> Lines:
    return _repository_refused_fix(
        sync,
        kind,
        credential_ids,
        ctx,
        tool="Borg 2",
        create=_borg_command(
            sync,
            ctx,
            *("repo-create", "--encryption", "aes256-ocb"),
        ),
        see=_borg_command(sync, ctx, "repo-info"),
    )


def _repository_refused_fix(
    sync: RepositorySyncConfig,
    kind: RefusalKind,
    credential_ids: tuple[CredentialId, ...],
    ctx: TroubleshootContext,
    *,
    tool: str,
    create: str,
    see: str,
) -> Lines:
    """
    Return how to fix a repository that *tool* could not open.

    *create* is the command that makes a new one, and *see* the one that opens it.
    """
    service = ctx.config.service_of(sync, RepositoryService)
    match kind:
        case RefusalKind.REPOSITORY_MISSING:
            return [
                format_line(
                    FIX,
                    f"There is no {tool} repository at ",
                    ctx.config.repository_address(service),
                    ". If there was one, correct the address, or find out what became"
                    " of it. If it is new, create it once:",
                ),
                *_mount_first(sync, ctx),
                format_command(create),
                format_line(
                    STEP,
                    "Keep a copy of its password elsewhere than on this machine:"
                    " without it, nobody can read the backup.",
                ),
            ]
        case RefusalKind.WRONG_PASSWORD:
            return [
                format_line(
                    FIX,
                    "The password that nbkp has does not open the repository. Store the"
                    " one it was created with:",
                ),
                *credential_lines((service.credential_id,), ctx),
            ]
        case _:
            return [
                format_line(FIX, f"See what {tool} says:"),
                format_command(see),
                format_line(
                    FIX,
                    "If the storage refused the keys, check that they have not expired"
                    " and may read, write and list there. Store new ones under the same"
                    " ids:",
                ),
                *credential_lines(credential_ids, ctx),
            ]


def _list_remote_command(sync: RcloneSyncConfig, ctx: TroubleshootContext) -> list[str]:
    return [
        *("rclone", "lsf", "--max-depth", "1", remote_path(sync, ctx.config)),
        *config_options(ctx.config.service_of(sync, RcloneService)),
    ]


def _service_unavailable_fix(
    sync: BaseSyncConfig,
    kind: RefusalKind,
    ctx: TroubleshootContext,
) -> Lines:
    """Return the check that failed, to run by hand: nbkp does not keep its output."""

    def on_host(sync: HostSyncConfig, check: list[str]) -> str:
        return wrap_cmd(
            check,
            host_volume(sync, ctx.config),
            ctx.resolved_endpoints,
        )

    is_cut_off = kind is RefusalKind.GATEWAY_CUT_OFF
    match sync:
        case CommandSyncConfig():
            command = fill_placeholders(sync.available_when, sync, ctx.config)
            checks = [on_host(sync, command)]
        case GitSyncConfig():
            checks = [
                on_host(sync, ["git", "ls-remote", url, "HEAD"])
                for url in server_urls(sync)
            ]
        case ForgeSyncConfig():
            curl = ["curl", "-sSI", ctx.config.service_of(sync, ForgeService).url]
            checks = (
                # From here, which lists the repositories, then from where git runs.
                [shlex.join(curl), _ssh_sign_in(sync, ctx)]
                if sync.protocol == "ssh"
                else [on_host(sync, curl)]
            )
        case RcloneSyncConfig():
            # A gateway that is cut off lists its folders all the same.
            checks = [
                on_host(sync, reach_command())
                if is_cut_off
                else _where_rclone_is_set_up(
                    sync,
                    _list_remote_command(sync, ctx),
                    ctx,
                ),
            ]
        case ResticSyncConfig():
            checks = [_restic_command(sync, ctx, "cat", "config")]
        case BorgSyncConfig():
            checks = [_borg_command(sync, ctx, "repo-info")]
        case DatabaseSyncConfig():
            checks = [on_host(sync, connect_command(sync, ctx.config))]
        case _:
            return []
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
                    "MEGAcmd answers, but MEGA does not answer it. When MEGAcmd runs on"
                    " another machine, that is the one that has to reach MEGA.",
                ),
            ]
            if is_cut_off
            else []
        ),
    ]
