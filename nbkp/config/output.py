"""Human-readable and JSON rendering of the config and of config errors."""

from collections.abc import Mapping, Sequence
from pathlib import PurePath
from typing import Any, Literal, Protocol

from pydantic import ValidationError
from pydantic_core import ErrorDetails
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from nbkp.config import (
    DISKS_FILE,
    REPOSITORY_DIR,
    SYNCS_FILE,
    BorgSyncConfig,
    CommandSyncConfig,
    Config,
    ConfigError,
    ConfigErrorKind,
    ConfigFile,
    ConfigValidationErrorKind,
    DatabaseService,
    DatabaseSyncConfig,
    ForgeService,
    ForgeSyncConfig,
    GitSyncConfig,
    InPlaceSnapshotSyncConfig,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    ReferenceKind,
    RemoteVolume,
    RepositoryService,
    RepositorySyncConfig,
    ResticSyncConfig,
    RetentionConfig,
    RsyncSyncConfig,
    Service,
    SshEndpoint,
    SyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncEndSlug,
    VolumeSlug,
    is_short_uuid,
    join_subdir,
)
from nbkp.config.protocol.routes import EndKind, Route, Unserviced
from nbkp.config.protocol.volume import (
    ApfsMountConfig,
    DiskImageMountConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    MountConfig,
    UdisksMountConfig,
    VeraCryptMountConfig,
)
from nbkp.kebab import kebab


class SelectedEndpoint(Protocol):
    """
    The SSH endpoint chosen for a remote volume at runtime.

    Structural so that config display does not depend on ``remote``, where
    endpoint selection (and its ``ResolvedEndpoint`` model) lives.
    """

    @property
    def server(self) -> SshEndpoint:
        """Return the SSH endpoint selected for the volume."""
        ...


type SelectedEndpoints = Mapping[VolumeSlug, SelectedEndpoint]
"""Selected endpoint per remote volume slug (``remote.endpoints.SelectedEndpoints``)."""

_CONFIG_REFERENCE_URL = (
    "https://github.com/iglootools/nbkp/blob/main/docs/config-reference.md"
)
_CONFIG_EXAMPLES_URL = (
    "https://github.com/iglootools/nbkp/tree/main/docs/config-examples"
)


def format_volume_display(
    vol: LocalVolume | RemoteVolume,
    resolved_endpoints: SelectedEndpoints,
) -> str:
    """
    Return where a volume lives, for display: ``host:path`` or a local path.

    A remote volume shows its selected endpoint's host label, or its primary
    endpoint's slug when none was selected for it.
    """
    match vol:
        case RemoteVolume():
            ep = resolved_endpoints.get(vol.slug)
            if ep is None:
                return f"{vol.ssh_endpoint}:{_format_volume_path(vol)}"
            else:
                return f"{ep.server.host_label}:{_format_volume_path(vol)}"
        case LocalVolume():
            return _format_volume_path(vol)


def _format_volume_path(vol: LocalVolume | RemoteVolume) -> str:
    return vol.path if vol.path is not None else "(discovered at runtime)"


def host_label(
    vol: LocalVolume | RemoteVolume,
    resolved_endpoints: SelectedEndpoints,
) -> str:
    """
    Return the host a volume is on: ``this machine``, or the selected host.

    Raises ``KeyError`` for a remote volume with no entry in
    *resolved_endpoints*.
    """
    match vol:
        case LocalVolume():
            return "this machine"
        case RemoteVolume():
            ep = resolved_endpoints[vol.slug]
            return ep.server.host


def endpoint_path(
    vol: LocalVolume | RemoteVolume,
    subdir: str | None,
) -> str:
    """
    Return the volume's path joined with *subdir*, for display.

    Unlike :func:`resolve_endpoint_path`, a volume whose path is not yet known
    shows a placeholder instead of raising.
    """
    return join_subdir(_format_volume_path(vol), subdir)


def format_mount_summary(mount: MountConfig | None) -> str:
    """
    Return a short summary of a mount config: what it mounts, and how it is encrypted.

    Empty when the volume is not mount-managed.
    """
    match mount:
        case None:
            return ""
        case UdisksMountConfig():
            uuid = mount.device_uuid or mount.partition_uuid
            source = (
                f"image:{PurePath(mount.image).name}"
                if mount.image is not None
                else f"uuid:{uuid}"
                if uuid is not None and is_short_uuid(uuid)
                else f"uuid:{uuid[:8]}\u2026"
                if uuid is not None
                else "not set up"
            )
            parts = [
                source,
                mount.encryption.type if mount.encryption is not None else None,
                mount.logical_volume,
                f"volume:{mount.volume_uuid[:8]}\u2026"
                if mount.volume_uuid is not None
                else None,
            ]
            return " ".join(part for part in parts if part is not None)
        case ApfsMountConfig():
            return (
                f"uuid:{mount.volume_uuid[:8]}\u2026 apfs"
                if mount.volume_uuid is not None
                else "not set up apfs"
            )
        case DiskImageMountConfig():
            return f"image:{PurePath(mount.image).name}"
        case VeraCryptMountConfig():
            return f"image:{PurePath(mount.image).name} veracrypt"
        case GocryptfsMountConfig():
            return f"folder:{PurePath(mount.encrypted_dir).name} gocryptfs"
        case FscryptMountConfig():
            return "folder fscrypt"


def sync_endpoint_display(endpoint: SyncEndpoint | None) -> str:
    """
    Return a sync endpoint as ``volume`` or ``volume:/subdir``, for display.

    A dash for the end a sync does not have.
    """
    if endpoint is None:
        return "-"
    elif endpoint.subdir is not None:
        return f"{endpoint.volume}:/{endpoint.subdir}"
    else:
        return endpoint.volume


def sync_source_display(sync: SyncConfig, config: Config) -> str:
    """Return what a sync reads: an endpoint and the directory of it, or a service."""
    display = _end_display(sync.source, config)
    match sync:
        case (
            RcloneSyncConfig(source_subdir=str(subdir))
            | RepositorySyncConfig(source_subdir=str(subdir))
        ):
            separator = "/" if ":" in display else ":/"
            return f"{display}{separator}{subdir}"
        case _:
            return display


def sync_destination_display(sync: SyncConfig, config: Config) -> str:
    """Return what a sync writes: an endpoint or a service."""
    return _end_display(sync.destination, config)


def _end_display(end: SyncEndSlug | None, config: Config) -> str:
    return (
        end
        if end is not None and end in config.services
        else sync_endpoint_display(
            config.sync_endpoints[SyncEndpointSlug(end)] if end is not None else None,
        )
    )


def sync_options_summary(sync: SyncConfig, config: Config) -> str:
    """
    Build a comma-separated summary of notable sync options.

    Shown:
    - command: the sync runs a command instead of rsync
    - rsync-filter: filters or filter_file configured on the sync
    - src-snapshots: source reads from latest/ instead of volume root
      (btrfs, hard-link, reflink or zfs)
    - dst-snapshots: destination snapshot mode with what it keeps
      (btrfs, hard-link, reflink or zfs)

    Omitted (available via config show / JSON output):
    - rsync flags (compress, checksum, extra_options) — per-sync detail,
      not structural
    - filter rules — too verbose for a summary column
    - enabled/disabled — already in the Status column
    """
    src_ep = config.source_endpoint(sync)
    dst_ep = config.destination_endpoint(sync)
    return ", ".join(
        opt
        for opt in [
            _engine_summary(sync),
            f"src-snapshots:{src_ep.snapshot_mode}"
            if src_ep is not None and src_ep.snapshot_mode != "none"
            else "",
            _snapshot_label(
                f"dst-snapshots:{dst_ep.snapshot_mode}",
                dst_ep.retention_rules,
            )
            if dst_ep is not None and dst_ep.snapshot_mode != "none"
            else "",
        ]
        if opt
    )


def _engine_summary(sync: SyncConfig) -> str:
    match sync:
        case InPlaceSnapshotSyncConfig():
            return "in-place-snapshot"
        case CommandSyncConfig():
            return f"command:{sync.command[0]}"
        case GitSyncConfig():
            return "git"
        case ForgeSyncConfig():
            return "forge"
        case RcloneSyncConfig():
            return "rclone"
        case ResticSyncConfig():
            return "restic"
        case BorgSyncConfig():
            return "borg"
        case DatabaseSyncConfig():
            return "database"
        case RsyncSyncConfig(filters=[], filter_file=None):
            return ""
        case RsyncSyncConfig():
            return "rsync-filter"


def _snapshot_label(name: str, retention_rules: RetentionConfig | None) -> str:
    return (
        f"{name} ({format_retention(retention_rules)})"
        if retention_rules is not None
        else name
    )


def format_retention(retention_rules: RetentionConfig) -> str:
    """Return the snapshots *retention_rules* keeps, e.g. ``keep 10 last, 4 weekly``."""
    within = retention_rules.within
    return "keep " + ", ".join(
        (
            *(() if within is None else (f"all within {within}",)),
            *(f"{n} {rule}" for rule, n in retention_rules.rules.items()),
        ),
    )


def format_human_config(
    config: Config,
    *,
    resolved_endpoints: SelectedEndpoints | None = None,
    files: Sequence[ConfigFile] = (),
) -> Group:
    """Format the tables of the config and its *files*, separated by a blank line."""
    resolved = resolved_endpoints or {}
    tables = [
        *([_files_table(files)] if files else []),
        *([_ssh_endpoints_table(config)] if config.ssh_endpoints else []),
        *([_locations_table(config)] if config.known_locations() else []),
        _volumes_table(config, resolved),
        *([_services_table(config)] if config.services else []),
        _syncs_table(config),
    ]
    return Group(*tables[:1], *(part for t in tables[1:] for part in (Text(""), t)))


def _files_table(files: Sequence[ConfigFile]) -> Table:
    table = Table(title="Files:")
    table.add_column("File", overflow="fold")
    table.add_column("Entries")
    for file in files:
        counts = (f"{section}: {n}" for section, n in _entry_counts(file).items())
        table.add_row(Text(str(file.path)), Text(", ".join(counts)))
    return table


def _entry_counts(file: ConfigFile) -> dict[str, int]:
    """Return how many entries each section of *file* has."""
    return {
        str(section): len(entries)
        for section in file.sections
        if (entries := file.entries(section))
    }


def config_file_json(file: ConfigFile) -> dict[str, Any]:
    """Return one file of the config as JSON-ready data."""
    return {"path": str(file.path), "entries": _entry_counts(file)}


def _ssh_endpoints_table(config: Config) -> Table:
    table = Table(title="SSH Endpoints:")
    table.add_column("Name", style="bold")
    table.add_column("Host")
    table.add_column("Port")
    table.add_column("User")
    table.add_column("Key")
    table.add_column("Proxy Jump")
    table.add_column("Locations")
    for server in config.ssh_endpoints.values():
        # Host / user / key / paths are free-form config values; Text
        # keeps a bracket in one of them from being read as a style tag.
        table.add_row(
            server.slug,
            Text(server.host),
            str(server.port),
            Text(server.user or ""),
            Text(server.key or ""),
            ", ".join(server.proxy_jump_chain) or "",
            Text(", ".join(server.location_list)),
        )
    return table


def endpoints_by_location(config: Config) -> dict[str, list[str]]:
    """Return the slugs of the SSH endpoints at each location, sorted by location."""
    return {
        location: [
            server.slug
            for server in config.ssh_endpoints.values()
            if location in server.location_list
        ]
        for location in config.known_locations()
    }


def _locations_table(config: Config) -> Table:
    table = Table(title="Locations:")
    table.add_column("Name", style="bold")
    table.add_column("SSH Endpoints")
    for location, endpoints in endpoints_by_location(config).items():
        table.add_row(Text(location), ", ".join(endpoints))
    return table


def _services_table(config: Config) -> Table:
    table = Table(title="Services:")
    table.add_column("Name", style="bold")
    table.add_column("Type")
    table.add_column("Address")
    table.add_column("Credential")
    for service in config.services.values():
        table.add_row(
            service.slug,
            service.type,
            Text(_service_address(service, config)),
            Text(", ".join(service.credential_ids)),
        )
    return table


def _service_address(service: Service, config: Config) -> str:
    match service:
        case ForgeService():
            return service.url
        case RcloneService():
            return f"{service.remote}:"
        case RepositoryService(sync_endpoint=str(slug)):
            return f"in {sync_endpoint_display(config.sync_endpoints[slug])}"
        case RepositoryService():
            return service.repository or ""
        case DatabaseService():
            return service.address


def _volume_type_and_endpoint(
    vol: LocalVolume | RemoteVolume,
    resolved: SelectedEndpoints,
) -> tuple[str, str]:
    match vol:
        case RemoteVolume():
            ep = resolved.get(vol.slug)
            return "remote", ep.server.slug if ep else vol.ssh_endpoint
        case LocalVolume():
            return "local", ""


def _in_place_snapshots_summary(vol: LocalVolume | RemoteVolume) -> str:
    """Return what takes the in-place snapshots on *vol*, and where they go."""
    match vol.in_place_snapshots:
        case None:
            return ""
        case settings:
            label = _snapshot_label(settings.engine, settings.retention_rules)
            return f"{label} in {settings.directory}"


def _volumes_table(config: Config, resolved: SelectedEndpoints) -> Table:
    table = Table(title="Volumes:")
    table.add_column("Name", style="bold")
    table.add_column("Type")
    table.add_column("SSH Endpoint")
    table.add_column("URI")
    table.add_column("Mount Config")
    has_in_place_snapshots = any(
        vol.in_place_snapshots is not None for vol in config.volumes.values()
    )
    if has_in_place_snapshots:
        table.add_column("In-Place Snapshots")
    for vol in config.volumes.values():
        vol_type, ssh_ep = _volume_type_and_endpoint(vol, resolved)
        table.add_row(
            vol.slug,
            vol_type,
            ssh_ep,
            Text(format_volume_display(vol, resolved)),
            format_mount_summary(vol.mount),
            *(
                [Text(_in_place_snapshots_summary(vol))]
                if has_in_place_snapshots
                else []
            ),
        )
    return table


def _syncs_table(config: Config) -> Table:
    table = Table(title="Syncs:")
    table.add_column("Name", style="bold")
    table.add_column("Source")
    table.add_column("Destination")
    table.add_column("Options")
    table.add_column("Enabled")
    for sync in config.syncs.values():
        enabled = (
            Text("yes", style="green") if sync.enabled else Text("no", style="red")
        )
        table.add_row(
            sync.slug,
            Text(sync_source_display(sync, config)),
            Text(sync_destination_display(sync, config)),
            sync_options_summary(sync, config),
            enabled,
        )
    return table


def _validation_kind(err: ErrorDetails) -> ConfigValidationErrorKind | None:
    """Return the kind of one of nbkp's own validation errors, None for pydantic's."""
    kinds = {kind.value: kind for kind in ConfigValidationErrorKind}
    return kinds.get(err["type"])


def _validation_message(err: ErrorDetails) -> str:
    """
    Return the sentence for one validation error.

    nbkp's own validators carry a kind and its facts, worded here; pydantic's
    built-in errors (a missing field, a wrong type) carry their own message.
    """
    match _validation_kind(err):
        case ConfigValidationErrorKind() as kind:
            return format_validation_problem(kind, err.get("ctx", {}))
        case None:
            return str(err["msg"]).removeprefix("Value error, ")


_REFERENCES: dict[ReferenceKind, tuple[str, str]] = {
    ReferenceKind.EXTENDS: ("Endpoint", "extends unknown endpoint"),
    ReferenceKind.PROXY_JUMP: ("Server", "references unknown proxy-jump server"),
    ReferenceKind.SSH_ENDPOINT: ("Volume", "references unknown ssh-endpoint"),
    ReferenceKind.VOLUME: ("Sync endpoint", "references unknown volume"),
    ReferenceKind.ON_VOLUME: ("Volume", "has an on-volume that is not known:"),
    ReferenceKind.SYNC_ENDPOINT: ("Service", "references unknown sync endpoint"),
    ReferenceKind.SOURCE: ("Sync", "references unknown source"),
    ReferenceKind.DESTINATION: ("Sync", "references unknown destination"),
}


def _unknown_reference(ctx: Mapping[str, Any]) -> str:
    referrer, relation = _REFERENCES[ReferenceKind(ctx["reference"])]
    return f"{referrer} '{ctx['referrer']}' {relation} '{ctx['ref']}'"


type _CommandSyncErrorKind = Literal[
    ConfigValidationErrorKind.COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT,
    ConfigValidationErrorKind.SYNC_ACROSS_HOSTS,
    ConfigValidationErrorKind.HARD_LINK_DESTINATION,
    ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE,
    ConfigValidationErrorKind.CONFIG_FILES_ON_REMOTE,
    ConfigValidationErrorKind.COMMAND_SHARED_VARIABLE,
]


def _command_sync_problem(kind: _CommandSyncErrorKind, ctx: Mapping[str, Any]) -> str:
    """Return the sentence for a rule that only a command sync can break."""
    match kind:
        case ConfigValidationErrorKind.COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT:
            return (
                f"Sync '{ctx['sync']}' uses {ctx['placeholder']} but has no"
                f" {ctx['field']}"
            )
        case ConfigValidationErrorKind.SYNC_ACROSS_HOSTS:
            return (
                f"Sync '{ctx['sync']}' has its source and destination on different"
                " hosts. Its engine runs on one host, so both must be there: use a"
                " second sync, with rsync, to carry the data between the hosts."
            )
        case ConfigValidationErrorKind.HARD_LINK_DESTINATION:
            return (
                f"Sync '{ctx['sync']}' writes '{ctx['endpoint']}', which has hard-link"
                " snapshots, with a tool that may edit files in place. Snapshots share"
                " their unchanged files, so that would change the older ones too."
                " Use another snapshot engine, or no snapshots there and an rsync sync"
                " from it to the endpoint with snapshots."
            )
        case ConfigValidationErrorKind.COMMAND_SHARED_VARIABLE:
            return (
                f"Sync '{ctx['sync']}' gives {', '.join(ctx['variables'])} both in"
                " 'credentials' and in 'config-files': each needs a variable of its own"
            )
        case ConfigValidationErrorKind.CONFIG_FILES_ON_REMOTE:
            return (
                f"Sync '{ctx['sync']}' would send files of this machine"
                f" ({', '.join(repr(f) for f in ctx['files'])}) to a remote host, where"
                " whoever controls that host can read them. Check that none holds a"
                " secret in clear, then set 'allow-remote: true' on the sync."
            )
        case ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE:
            return (
                f"Sync '{ctx['sync']}' would send its credentials"
                f" ({', '.join(repr(c) for c in ctx['credential_ids'])}) to a remote"
                " host, where whoever controls that host can read them. Set"
                " 'allow-remote: true' on the sync to accept that, or have the sync"
                " here, on a local volume, and carry the data with an rsync sync."
            )


type _GitSyncErrorKind = Literal[
    ConfigValidationErrorKind.INVALID_GIT_URL,
    ConfigValidationErrorKind.GIT_LOCAL_PATH,
    ConfigValidationErrorKind.GIT_URL_WITH_PASSWORD,
    ConfigValidationErrorKind.GIT_WHAT_TO_MIRROR,
    ConfigValidationErrorKind.GIT_EXCLUDE_WITHOUT_SOURCE,
    ConfigValidationErrorKind.GIT_SHARED_MIRROR,
    ConfigValidationErrorKind.GIT_CREDENTIAL_SERVER,
    ConfigValidationErrorKind.FORGE_WHOSE_REPOSITORIES,
    ConfigValidationErrorKind.FORGE_FLAT_OWNERS,
    ConfigValidationErrorKind.FORGE_NESTED_OWNER,
]


def _git_sync_problem(kind: _GitSyncErrorKind, ctx: Mapping[str, Any]) -> str:
    """Return the sentence for a rule that only a git or forge sync can break."""
    match kind:
        case ConfigValidationErrorKind.INVALID_GIT_URL:
            return (
                f"{ctx['url']!r} is not the URL of a git repository: use https://,"
                " http://, ssh:// or git://, or the form user@host:path"
            )
        case ConfigValidationErrorKind.GIT_LOCAL_PATH:
            return (
                f"{ctx['url']!r} is a directory of the host that runs the sync, and"
                " 'repositories' is for those on a server. Replace 'repositories' with"
                " 'source', the name of a sync endpoint that has the repository in it."
                " The config then shows which volume the sync depends on: nbkp mounts"
                " it, skips the sync while it is absent, and has it wait for the syncs"
                " that write there"
            )
        case ConfigValidationErrorKind.GIT_URL_WITH_PASSWORD:
            return (
                f"a repository URL on '{ctx['host']}' has a password in it: store it"
                " as a credential, and name it in 'credential-id'"
            )
        case ConfigValidationErrorKind.GIT_WHAT_TO_MIRROR:
            return "a git sync needs either 'repositories' or a 'source'"
        case ConfigValidationErrorKind.GIT_EXCLUDE_WITHOUT_SOURCE:
            return (
                "'exclude' is only for the repositories below a 'source': take what"
                " you do not want out of 'repositories' instead"
            )
        case ConfigValidationErrorKind.GIT_SHARED_MIRROR:
            return (
                "several repositories would have the same mirror"
                f" ({', '.join(repr(path) for path in ctx['paths'])}): list each once,"
                " or put them in syncs with different destinations"
            )
        case ConfigValidationErrorKind.FORGE_WHOSE_REPOSITORIES:
            return (
                f"Sync '{ctx['sync']}' does not say whose repositories to mirror: list"
                f" 'owners', or give the service '{ctx['service']}' a 'credential-id'"
                " to mirror those of its account"
            )
        case ConfigValidationErrorKind.FORGE_FLAT_OWNERS:
            return (
                "'layout: flat' takes one owner, since two may have repositories of the"
                " same name: use a sync for each owner, or 'layout: nested'"
            )
        case ConfigValidationErrorKind.FORGE_NESTED_OWNER:
            return (
                f"the owner {ctx['owner']!r} is a group inside another, which the"
                f" service '{ctx['service']}' does not have: only GitLab does"
            )
        case ConfigValidationErrorKind.GIT_CREDENTIAL_SERVER:
            return (
                "'credential-id' needs 'repositories' that are all https:// and on"
                " one server, the only one to get the credential: use a sync for each"
                " server"
            )


type _ServiceErrorKind = Literal[
    ConfigValidationErrorKind.UNSUPPORTED_ROUTE,
    ConfigValidationErrorKind.SHARED_SLUG,
    ConfigValidationErrorKind.RCLONE_SUBDIR_OF_SERVICE,
    ConfigValidationErrorKind.RCLONE_SHARED_PATH,
    ConfigValidationErrorKind.RCLONE_SHARES_NO_FOLDER,
    ConfigValidationErrorKind.RCLONE_READ_ONLY,
    ConfigValidationErrorKind.RCLONE_SEND_INCOMPLETE,
    ConfigValidationErrorKind.INVALID_RCLONE_PATH,
    ConfigValidationErrorKind.INVALID_RCLONE_OPTION,
    ConfigValidationErrorKind.RESERVED_RCLONE_OPTION,
    ConfigValidationErrorKind.BORG_URL_WITH_PASSWORD,
    ConfigValidationErrorKind.RESERVED_BORG_VARIABLE,
    ConfigValidationErrorKind.INVALID_BORG_OPTION,
    ConfigValidationErrorKind.RESERVED_BORG_OPTION,
    ConfigValidationErrorKind.RESTIC_URL_WITH_PASSWORD,
    ConfigValidationErrorKind.RESERVED_RESTIC_VARIABLE,
    ConfigValidationErrorKind.INVALID_RESTIC_OPTION,
    ConfigValidationErrorKind.RESERVED_RESTIC_OPTION,
    ConfigValidationErrorKind.RESTIC_WITHIN_IN_WEEKS,
    ConfigValidationErrorKind.BORG_RULE_WITHOUT_EFFECT,
    ConfigValidationErrorKind.DATABASE_WHAT_TO_DUMP,
    ConfigValidationErrorKind.INVALID_DATABASE_NAME,
]


def _end_kind(kind: EndKind) -> str:
    """Return how a message calls a kind of end."""
    match kind:
        case Unserviced.SYNC_ENDPOINT:
            return "sync endpoint"
        case Unserviced.NOTHING:
            return "nothing"
        case _:
            return f"service of type '{kind}'"


def _route_display(route: Route) -> str:
    """Return what *route* goes from, and what to."""
    sources, destinations = (
        " or ".join(_end_kind(kind) for kind in kinds)
        for kinds in (route.sources, route.destinations)
    )
    return f"from {sources} to {destinations}"


def _unsupported_route(ctx: Mapping[str, Any]) -> str:
    source, destination = (
        f"{_end_kind(kind)} '{slug}'"
        if kind == Unserviced.SYNC_ENDPOINT
        else f"'{slug}' ({_end_kind(kind)})"
        for kind, slug in ctx["ends"]
    )
    goes = " or ".join(_route_display(route) for route in ctx["routes"])
    types = " or ".join(f"'{name}'" for name in ctx["types"])
    return (
        f"Sync '{ctx['sync']}' goes from {source} to {destination}. Type"
        f" '{ctx['sync_type']}' only goes {goes}."
        + (f" For this, set 'type' to {types}" if types else " No type goes this way")
    )


def _service_problem(kind: _ServiceErrorKind, ctx: Mapping[str, Any]) -> str:
    """Return the sentence for a rule on services, or on the syncs that use one."""
    match kind:
        case ConfigValidationErrorKind.UNSUPPORTED_ROUTE:
            return _unsupported_route(ctx)
        case ConfigValidationErrorKind.SHARED_SLUG:
            return (
                f"'{ctx['slug']}' is the name of a service and of a sync endpoint. A"
                " sync could mean either: rename one"
            )
        case ConfigValidationErrorKind.RCLONE_SUBDIR_OF_SERVICE:
            return (
                f"Sync '{ctx['sync']}' has a 'source-subdir', but its source is a"
                " service: to copy a part of it only, set 'path'"
            )
        case ConfigValidationErrorKind.RCLONE_SHARED_PATH:
            return (
                f"Syncs {' and '.join(f"'{s}'" for s in ctx['syncs'])} would delete"
                f" each other's files, as {' and '.join(repr(p) for p in ctx['paths'])}"
                " are one in the other: give each a folder of its own"
            )
        case ConfigValidationErrorKind.RCLONE_SHARES_NO_FOLDER:
            return (
                f"'unsafe-share-folder-with' of sync '{ctx['sync']}' has to name other"
                " rclone syncs of this config that write to a service, and is only for"
                " such a sync"
            )
        case ConfigValidationErrorKind.RCLONE_READ_ONLY:
            return (
                f"Sync '{ctx['sync']}' writes to service '{ctx['service']}', which is"
                " 'read-only'"
            )
        case ConfigValidationErrorKind.RCLONE_SEND_INCOMPLETE:
            return (
                f"Service '{ctx['service']}' has 'send-config-file' and no"
                f" {' and no '.join(repr(field) for field in ctx['missing'])}: nbkp"
                " needs the path of the file to send, and the password it is encrypted"
                " with"
            )
        case ConfigValidationErrorKind.INVALID_RCLONE_PATH:
            return (
                f"path {ctx['path']!r} has a '.' or '..' segment, or a character that"
                " cannot be shown"
            )
        case ConfigValidationErrorKind.INVALID_RCLONE_OPTION:
            return (
                f"{ctx['option']!r} is not an option: write each one as an item of its"
                " own, as '--name' or '--name=value'"
            )
        case ConfigValidationErrorKind.RESERVED_RCLONE_OPTION:
            return (
                f"{ctx['option']!r} cannot be set: nbkp sets it itself, or it could"
                " delete what nbkp needs. Choose files with 'filters'"
            )
        case (
            ConfigValidationErrorKind.BORG_URL_WITH_PASSWORD
            | ConfigValidationErrorKind.RESERVED_BORG_VARIABLE
            | ConfigValidationErrorKind.INVALID_BORG_OPTION
            | ConfigValidationErrorKind.RESERVED_BORG_OPTION
            | ConfigValidationErrorKind.RESTIC_URL_WITH_PASSWORD
            | ConfigValidationErrorKind.RESERVED_RESTIC_VARIABLE
            | ConfigValidationErrorKind.INVALID_RESTIC_OPTION
            | ConfigValidationErrorKind.RESERVED_RESTIC_OPTION
            | ConfigValidationErrorKind.RESTIC_WITHIN_IN_WEEKS
            | ConfigValidationErrorKind.BORG_RULE_WITHOUT_EFFECT
        ):
            return _backup_tool_problem(kind, ctx)
        case (
            ConfigValidationErrorKind.REPOSITORY_PLACE
            | ConfigValidationErrorKind.REPOSITORY_LOCAL_PATH
            | ConfigValidationErrorKind.REPOSITORY_WITH_SNAPSHOTS
        ):
            return _repository_problem(kind, ctx)
        case ConfigValidationErrorKind.DATABASE_WHAT_TO_DUMP:
            return (
                f"Sync '{ctx['sync']}' reads SQLite files, and does not say which: list"
                " their paths in 'databases'. To dump those of a server, name its"
                " service as the 'source'"
            )
        case ConfigValidationErrorKind.INVALID_DATABASE_NAME:
            return (
                f"Sync '{ctx['sync']}' has a wrong name in 'databases':"
                f" {ctx['name']!r} "
                + (
                    "is not the path of a file below the source endpoint"
                    if ctx["is_file"]
                    else "cannot name a dump: it has a '/' or starts with a '.'"
                )
            )


type _RepositoryErrorKind = Literal[
    ConfigValidationErrorKind.REPOSITORY_PLACE,
    ConfigValidationErrorKind.REPOSITORY_LOCAL_PATH,
    ConfigValidationErrorKind.REPOSITORY_WITH_SNAPSHOTS,
]


def _repository_problem(kind: _RepositoryErrorKind, ctx: Mapping[str, Any]) -> str:
    """Return the sentence for a rule on where a repository is."""
    match kind:
        case ConfigValidationErrorKind.REPOSITORY_PLACE if ctx["has_both"]:
            return (
                f"Service '{ctx['service']}' has a 'repository' and a 'sync-endpoint':"
                " its repository is in one of them. Remove the other"
            )
        case ConfigValidationErrorKind.REPOSITORY_PLACE:
            return (
                f"Nothing says where the repository of service '{ctx['service']}' is."
                " Give it a 'repository', its address, or a 'sync-endpoint', for one"
                " on a drive"
            )
        case ConfigValidationErrorKind.REPOSITORY_LOCAL_PATH:
            return (
                f"{ctx['repository']!r} is not the address of a remote repository. For"
                " one on a volume of the host that runs the sync, replace 'repository'"
                " with 'sync-endpoint', the name of a sync endpoint there. The config"
                " then shows which volume the backup depends on: nbkp mounts it, skips"
                " the backup while it is absent, and has the syncs that copy the"
                " repository wait for the backup. The repository"
                f" is the directory '{REPOSITORY_DIR}' of that sync endpoint: move an"
                " existing one there"
            )
        case ConfigValidationErrorKind.REPOSITORY_WITH_SNAPSHOTS:
            return (
                f"Service '{ctx['service']}' has its repository in"
                f" '{ctx['endpoint']}', which has 'snapshots'. The repository has its"
                " own history: remove them"
            )


type _BackupToolErrorKind = Literal[
    ConfigValidationErrorKind.BORG_URL_WITH_PASSWORD,
    ConfigValidationErrorKind.RESERVED_BORG_VARIABLE,
    ConfigValidationErrorKind.INVALID_BORG_OPTION,
    ConfigValidationErrorKind.RESERVED_BORG_OPTION,
    ConfigValidationErrorKind.RESTIC_URL_WITH_PASSWORD,
    ConfigValidationErrorKind.RESERVED_RESTIC_VARIABLE,
    ConfigValidationErrorKind.INVALID_RESTIC_OPTION,
    ConfigValidationErrorKind.RESERVED_RESTIC_OPTION,
    ConfigValidationErrorKind.RESTIC_WITHIN_IN_WEEKS,
    ConfigValidationErrorKind.BORG_RULE_WITHOUT_EFFECT,
]


def _backup_tool_problem(kind: _BackupToolErrorKind, ctx: Mapping[str, Any]) -> str:
    """Return the sentence for a rule on restic or Borg syncs and their repositories."""
    match kind:
        case ConfigValidationErrorKind.RESTIC_URL_WITH_PASSWORD:
            return (
                "the address of the repository has a password in it: give the ids of"
                " RESTIC_REST_USERNAME and RESTIC_REST_PASSWORD in 'credentials'"
            )
        case ConfigValidationErrorKind.BORG_URL_WITH_PASSWORD:
            return (
                "the address of the repository has a secret in it: give the ids of the"
                " variables that hold it in 'credentials', or use a key for SSH"
            )
        case (
            ConfigValidationErrorKind.RESERVED_RESTIC_VARIABLE
            | ConfigValidationErrorKind.RESERVED_BORG_VARIABLE
        ):
            return (
                f"{ctx['variable']!r} cannot be set: 'repository' and 'credential-id'"
                " say which repository it is, and what opens it"
            )
        case (
            ConfigValidationErrorKind.INVALID_RESTIC_OPTION
            | ConfigValidationErrorKind.INVALID_BORG_OPTION
        ):
            return (
                f"{ctx['option']!r} is not an option: write each one as an item of its"
                " own, as '--name' or '--name=value'"
            )
        case ConfigValidationErrorKind.RESTIC_WITHIN_IN_WEEKS:
            return (
                f"restic does not count 'within' in weeks: give '{ctx['days']}' rather"
                f" than '{ctx['within']}'"
            )
        case ConfigValidationErrorKind.BORG_RULE_WITHOUT_EFFECT:
            return (
                f"'{ctx['rule']}' adds nothing after '{ctx['all']}: all', and Borg"
                " refuses it: leave it out, or give a number to"
                f" '{ctx['all']}'"
            )
        case (
            ConfigValidationErrorKind.RESERVED_RESTIC_OPTION
            | ConfigValidationErrorKind.RESERVED_BORG_OPTION
        ):
            return (
                f"{ctx['option']!r} cannot be set: nbkp sets it itself, or it would"
                " undo a protection. Choose files with 'exclude'"
            )


type _SnapshotsErrorKind = Literal[
    ConfigValidationErrorKind.RETENTION_WITHOUT_RULE,
    ConfigValidationErrorKind.RETENTION_RULE_OF_ANOTHER_TOOL,
    ConfigValidationErrorKind.TWO_KINDS_OF_SNAPSHOTS,
    ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_SLUG_TAKEN,
    ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_NOT_HIDDEN,
    ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_OVERLAP,
    ConfigValidationErrorKind.DERIVED_SYNC_TYPE,
]


def _snapshots_problem(
    kind: _SnapshotsErrorKind,
    ctx: Mapping[str, Any],
) -> str:
    """Return the sentence for a rule on snapshots."""
    match kind:
        case ConfigValidationErrorKind.RETENTION_WITHOUT_RULE:
            return (
                "'retention-rules' has no rule: set one, such as 'last: 10', or leave"
                " out 'retention-rules' to keep every snapshot"
            )
        case ConfigValidationErrorKind.RETENTION_RULE_OF_ANOTHER_TOOL:
            return (
                f"'{ctx['rule']}' is not a rule that this tool has. Its rules are"
                f" {', '.join(ctx['rules'])}"
            )
        case ConfigValidationErrorKind.TWO_KINDS_OF_SNAPSHOTS:
            return (
                f"Sync endpoint '{ctx['endpoint']}' has both 'snapshots' and"
                " 'in-place-snapshots': keep 'snapshots' to have the folder hold"
                " nothing but its versions, or 'in-place-snapshots' to have it stay a"
                " plain folder, with its versions elsewhere on the volume"
            )
        case ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_SLUG_TAKEN:
            return (
                f"'{ctx['slug']}' in '{ctx['section']}' has the name nbkp gives to the"
                f" in-place snapshots of '{ctx['endpoint']}': rename it"
            )
        case ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_NOT_HIDDEN:
            return (
                f"Sync endpoint '{ctx['endpoint']}' is the whole volume"
                f" '{ctx['volume']}', so its in-place snapshots in"
                f" '{ctx['directory']}' would be backed up too: leave out 'directory',"
                " or give it a name that starts with '.nbkp-'"
            )
        case ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_OVERLAP:
            return (
                f"The in-place snapshots of '{ctx['endpoint']}' would be in"
                f" '{ctx['directory']}' on volume '{ctx['volume']}', which overlaps"
                f" sync endpoint '{ctx['other']}' in '{ctx['other_subdir']}': set"
                " another 'directory' in the 'in-place-snapshots' of the volume, or"
                " leave it out"
            )
        case ConfigValidationErrorKind.DERIVED_SYNC_TYPE:
            return (
                f"Sync '{ctx['sync']}' has type '{ctx['sync_type']}', which nbkp only"
                " uses itself: set 'in-place-snapshots' on the volume instead"
            )


def _duplicate_endpoint_location(ctx: Mapping[str, Any]) -> str:
    subdir = f" subdir '{ctx['subdir']}'" if ctx.get("subdir") else ""
    return (
        f"Sync endpoints {' and '.join(f"'{e}'" for e in ctx['endpoints'])}"
        f" both target volume '{ctx['volume']}'{subdir}"
    )


type _MountProblem = Literal[
    ConfigValidationErrorKind.RELATIVE_IMAGE,
    ConfigValidationErrorKind.RELATIVE_FOLDER,
    ConfigValidationErrorKind.UNSUPPORTED_DISK_IMAGE,
    ConfigValidationErrorKind.DEVICE_UUID_REQUIRED,
    ConfigValidationErrorKind.PARTITION_UUID_UNUSED,
    ConfigValidationErrorKind.SHORT_DEVICE_UUID,
    ConfigValidationErrorKind.LOGICAL_VOLUME_LOCATION,
    ConfigValidationErrorKind.INNER_VOLUME_LOCATION,
    ConfigValidationErrorKind.RELATIVE_DISK,
    ConfigValidationErrorKind.DRIVE_OF_IMAGE,
    ConfigValidationErrorKind.APFS_VOLUME_UUID_REQUIRED,
    ConfigValidationErrorKind.ENCRYPTION_LABEL_UNUSED,
    ConfigValidationErrorKind.VERACRYPT_LOCATION,
    ConfigValidationErrorKind.ENCRYPTION_TYPE_REQUIRED,
    ConfigValidationErrorKind.MACOS_ENGINE_ON_REMOTE,
    ConfigValidationErrorKind.SAME_IMAGE_VOLUME,
    ConfigValidationErrorKind.CIRCULAR_IMAGES,
    ConfigValidationErrorKind.ON_VOLUME_WITHOUT_IMAGE,
    ConfigValidationErrorKind.ON_VOLUME_OF_OTHER_HOST,
]


def _format_mount_problem(kind: _MountProblem, ctx: Mapping[str, Any]) -> str:
    match kind:
        case ConfigValidationErrorKind.RELATIVE_IMAGE:
            return f"image must be an absolute path, got {ctx['image']!r}"
        case ConfigValidationErrorKind.RELATIVE_FOLDER:
            return f"encrypted-dir must be an absolute path, got {ctx['folder']!r}"
        case ConfigValidationErrorKind.UNSUPPORTED_DISK_IMAGE:
            return (
                f"macOS cannot attach the encrypted image {ctx['image']!r}: convert it"
                " to a .sparsebundle or a .dmg"
            )
        case ConfigValidationErrorKind.DEVICE_UUID_REQUIRED:
            return (
                "device-uuid is required, unless the volume is a VeraCrypt one. For a"
                " drive that is not set up yet, give `drive` its disk or its labels"
            )
        case ConfigValidationErrorKind.PARTITION_UUID_UNUSED:
            return (
                "partition-uuid is for VeraCrypt volumes, for LVM in a disk image"
                " without encryption, and for a partition whose filesystem has no full"
                " UUID, in the place of device-uuid: remove one of them"
            )
        case ConfigValidationErrorKind.SHORT_DEVICE_UUID:
            return (
                f"device-uuid {ctx['uuid']} is a short ID, which is only accepted for"
                " exFAT without encryption. If the volume is that, add `filesystem:"
                " exfat` under `drive`. Otherwise, give the full UUID of the filesystem"
                " or, with encryption, of the LUKS container"
            )
        case ConfigValidationErrorKind.LOGICAL_VOLUME_LOCATION:
            return (
                "without encryption, logical-volume is for LVM in a disk image: set"
                " image, and no device-uuid. On a drive, leave it out and give"
                " device-uuid the UUID of the filesystem"
            )
        case ConfigValidationErrorKind.INNER_VOLUME_LOCATION:
            return (
                "volume-uuid is for a partition inside an encrypted volume. Without"
                " encryption, device-uuid is the UUID of what the partition holds. In"
                " LVM, logical-volume is enough"
            )
        case ConfigValidationErrorKind.RELATIVE_DISK:
            return (
                "disk must be an absolute path, such as one in /dev/disk/by-id, got"
                f" {ctx['disk']!r}"
            )
        case ConfigValidationErrorKind.DRIVE_OF_IMAGE:
            return "disk is for a drive: leave it out when the volume has an image"
        case ConfigValidationErrorKind.APFS_VOLUME_UUID_REQUIRED:
            return (
                "volume-uuid is required. For a volume that is still to be created,"
                " give `drive: {}` instead"
            )
        case ConfigValidationErrorKind.ENCRYPTION_LABEL_UNUSED:
            return "encryption-label is for LUKS volumes: remove it"
        case ConfigValidationErrorKind.VERACRYPT_LOCATION:
            return (
                "a VeraCrypt volume has no UUID of its own: set image, partition-uuid"
                " or both, and no device-uuid"
            )
        case ConfigValidationErrorKind.SAME_IMAGE_VOLUME:
            return (
                f"volumes {' and '.join(f"'{v}'" for v in ctx['volumes'])} are the same"
                f" one in {ctx['image']!r}: remove one or, in a disk image, give each"
                " the UUID of its own"
            )
        case ConfigValidationErrorKind.ON_VOLUME_WITHOUT_IMAGE:
            return "on-volume says where a disk image is: it needs `image`"
        case ConfigValidationErrorKind.ON_VOLUME_OF_OTHER_HOST:
            return (
                f"volume '{ctx['volume']}' cannot be stored on volume"
                f" '{ctx['holder']}', which is on another host"
            )
        case ConfigValidationErrorKind.CIRCULAR_IMAGES:
            return (
                "none of these volumes can be mounted first, as each is stored"
                f" on another: {' -> '.join(ctx['cycle'])}"
            )
        case ConfigValidationErrorKind.ENCRYPTION_TYPE_REQUIRED:
            return "encryption needs a type: 'luks' or 'veracrypt'"
        case ConfigValidationErrorKind.MACOS_ENGINE_ON_REMOTE:
            return (
                f"engine '{ctx['engine']}' is for the volumes of the Mac nbkp runs on."
                " A remote volume has engine 'udisks', which opens VeraCrypt volumes"
                " too, with encryption type 'veracrypt'"
            )


type _FilterErrorKind = Literal[
    ConfigValidationErrorKind.INVALID_FILTER,
    ConfigValidationErrorKind.CLEARING_FILTER,
    ConfigValidationErrorKind.FILTERS_NOT_A_LIST,
    ConfigValidationErrorKind.UNKNOWN_DIR_MERGE_OPTION,
]


def _filter_problem(kind: _FilterErrorKind, ctx: Mapping[str, Any]) -> str:
    """Return the sentence for a rule on the filters of an rsync sync."""
    match kind:
        case ConfigValidationErrorKind.INVALID_FILTER:
            return (
                "Filter must be a string or a dict with exactly one"
                f" 'include'/'exclude'/'merge'/'dir-merge' key, got: {ctx['got']}"
            )
        case ConfigValidationErrorKind.CLEARING_FILTER:
            return (
                f"{ctx['got']!r} clears every filter before it, also those that keep"
                " rsync from deleting the .nbkp-* files. Without these, later syncs"
                " would be skipped. Remove it, and the filters it was meant to clear"
            )
        case ConfigValidationErrorKind.FILTERS_NOT_A_LIST if ctx["shape"] == "mapping":
            return (
                "filters must be a list, not a mapping. Add '- ' before each"
                f" filter rule. Got: {ctx['got']}"
            )
        case ConfigValidationErrorKind.FILTERS_NOT_A_LIST:
            return (
                "filters must be a list, not a single string. Write it as"
                f" a one-item list: filters: [{ctx['got']}]"
            )
        case ConfigValidationErrorKind.UNKNOWN_DIR_MERGE_OPTION:
            return (
                f"Unknown dir-merge option(s): {', '.join(ctx['unknown'])}."
                f" Allowed: {', '.join(ctx['allowed'])}"
            )


def format_validation_problem(
    kind: ConfigValidationErrorKind,
    ctx: Mapping[str, Any],
) -> str:
    """Return the sentence for a config validation error of *kind*, from its facts."""
    match kind:
        case ConfigValidationErrorKind.UNKNOWN_REFERENCE:
            return _unknown_reference(ctx)
        case ConfigValidationErrorKind.SLUG_MISMATCH:
            return (
                f"Entry '{ctx['entry']}' declares slug {ctx['declared']}: omit"
                " 'slug', or make it equal to the key the entry is declared under"
            )
        case ConfigValidationErrorKind.RESERVED_SLUG:
            return (
                f"SSH endpoint slug '{ctx['slug']}' is reserved for the machine nbkp"
                f" runs on: rename the endpoint (its host may stay '{ctx['slug']}')"
            )
        case ConfigValidationErrorKind.CIRCULAR_EXTENDS:
            return f"Circular extends chain: {' -> '.join(ctx['chain'])}"
        case ConfigValidationErrorKind.CIRCULAR_PROXY_JUMP:
            return (
                "Circular proxy-jump chain detected starting from server"
                f" '{ctx['endpoint']}'"
            )
        case ConfigValidationErrorKind.MUTUALLY_EXCLUSIVE:
            return f"{' and '.join(ctx['keys'])} are mutually exclusive"
        case ConfigValidationErrorKind.DUPLICATE_ENDPOINT_LOCATION:
            return _duplicate_endpoint_location(ctx)
        case ConfigValidationErrorKind.NESTED_ENDPOINT:
            return (
                f"Sync endpoint '{ctx['child']}' is nested inside '{ctx['parent']}'"
                f" on volume '{ctx['volume']}': overlapping endpoint paths are not"
                " supported because sync dependencies cannot be detected between them"
            )
        case ConfigValidationErrorKind.INVALID_SUBDIR:
            return (
                f"subdir {ctx['subdir']!r} contains a '..' segment: a subdir must"
                " name a directory inside the one it starts from"
            )
        case (
            ConfigValidationErrorKind.RETENTION_WITHOUT_RULE
            | ConfigValidationErrorKind.RETENTION_RULE_OF_ANOTHER_TOOL
            | ConfigValidationErrorKind.TWO_KINDS_OF_SNAPSHOTS
            | ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_SLUG_TAKEN
            | ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_NOT_HIDDEN
            | ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_OVERLAP
            | ConfigValidationErrorKind.DERIVED_SYNC_TYPE
        ):
            return _snapshots_problem(kind, ctx)
        case ConfigValidationErrorKind.SELF_SYNC:
            return (
                f"Sync '{ctx['sync']}' has endpoint '{ctx['endpoint']}' as both its"
                " source and its destination"
            )
        case ConfigValidationErrorKind.SHARED_DESTINATION:
            return (
                f"Syncs {' and '.join(f"'{s}'" for s in ctx['syncs'])} share"
                f" destination endpoint '{ctx['endpoint']}'"
            )
        case ConfigValidationErrorKind.CYCLIC_DEPENDENCY:
            return f"Cyclic sync dependency: {' -> '.join(ctx['cycle'])}"
        case ConfigValidationErrorKind.CROSS_SERVER_SYNC:
            return (
                f"Sync '{ctx['sync']}' has source on"
                f" {', '.join(ctx['source_endpoints'])} and destination on"
                f" {', '.join(ctx['destination_endpoints'])}."
                " Cross-server remote-to-remote syncs are not supported: both"
                " volumes must use the same SSH endpoints, in the same order."
                " Use two separate syncs through the local machine instead."
            )
        case ConfigValidationErrorKind.SYNC_WITHOUT_ENDPOINT:
            return f"Sync '{ctx['sync']}' needs a source, a destination or both"
        case (
            ConfigValidationErrorKind.COMMAND_PLACEHOLDER_WITHOUT_ENDPOINT
            | ConfigValidationErrorKind.SYNC_ACROSS_HOSTS
            | ConfigValidationErrorKind.HARD_LINK_DESTINATION
            | ConfigValidationErrorKind.CREDENTIALS_ON_REMOTE
            | ConfigValidationErrorKind.CONFIG_FILES_ON_REMOTE
            | ConfigValidationErrorKind.COMMAND_SHARED_VARIABLE
        ):
            return _command_sync_problem(kind, ctx)
        case (
            ConfigValidationErrorKind.INVALID_GIT_URL
            | ConfigValidationErrorKind.GIT_LOCAL_PATH
            | ConfigValidationErrorKind.GIT_URL_WITH_PASSWORD
            | ConfigValidationErrorKind.GIT_WHAT_TO_MIRROR
            | ConfigValidationErrorKind.GIT_EXCLUDE_WITHOUT_SOURCE
            | ConfigValidationErrorKind.GIT_SHARED_MIRROR
            | ConfigValidationErrorKind.GIT_CREDENTIAL_SERVER
            | ConfigValidationErrorKind.FORGE_WHOSE_REPOSITORIES
            | ConfigValidationErrorKind.FORGE_FLAT_OWNERS
            | ConfigValidationErrorKind.FORGE_NESTED_OWNER
        ):
            return _git_sync_problem(kind, ctx)
        case (
            ConfigValidationErrorKind.UNSUPPORTED_ROUTE
            | ConfigValidationErrorKind.SHARED_SLUG
            | ConfigValidationErrorKind.RCLONE_SUBDIR_OF_SERVICE
            | ConfigValidationErrorKind.RCLONE_SHARED_PATH
            | ConfigValidationErrorKind.RCLONE_SHARES_NO_FOLDER
            | ConfigValidationErrorKind.RCLONE_READ_ONLY
            | ConfigValidationErrorKind.RCLONE_SEND_INCOMPLETE
            | ConfigValidationErrorKind.INVALID_RCLONE_PATH
            | ConfigValidationErrorKind.INVALID_RCLONE_OPTION
            | ConfigValidationErrorKind.RESERVED_RCLONE_OPTION
            | ConfigValidationErrorKind.BORG_URL_WITH_PASSWORD
            | ConfigValidationErrorKind.RESERVED_BORG_VARIABLE
            | ConfigValidationErrorKind.INVALID_BORG_OPTION
            | ConfigValidationErrorKind.RESERVED_BORG_OPTION
            | ConfigValidationErrorKind.RESTIC_URL_WITH_PASSWORD
            | ConfigValidationErrorKind.RESERVED_RESTIC_VARIABLE
            | ConfigValidationErrorKind.INVALID_RESTIC_OPTION
            | ConfigValidationErrorKind.RESERVED_RESTIC_OPTION
            | ConfigValidationErrorKind.RESTIC_WITHIN_IN_WEEKS
            | ConfigValidationErrorKind.BORG_RULE_WITHOUT_EFFECT
            | ConfigValidationErrorKind.DATABASE_WHAT_TO_DUMP
            | ConfigValidationErrorKind.INVALID_DATABASE_NAME
        ):
            return _service_problem(kind, ctx)
        case (
            ConfigValidationErrorKind.REPOSITORY_PLACE
            | ConfigValidationErrorKind.REPOSITORY_LOCAL_PATH
            | ConfigValidationErrorKind.REPOSITORY_WITH_SNAPSHOTS
        ):
            return _repository_problem(kind, ctx)
        case ConfigValidationErrorKind.REMOTE_MERGE_FILTER:
            return (
                f"Sync '{ctx['sync']}' is remote-to-remote and reads a filter file"
                f" ({', '.join(repr(rule) for rule in ctx['rules'])}). Its rsync"
                " runs on the server, which cannot open a file on this machine."
                " Write the rules inline in 'filters', or use a 'dir-merge' file"
                " kept in the source tree."
            )
        case ConfigValidationErrorKind.CREDENTIAL_COMMAND_REQUIRED:
            return (
                "credential-command is required when credential-provider is 'command'"
            )
        case ConfigValidationErrorKind.CREDENTIAL_COMMAND_PLACEHOLDER:
            return "credential-command must contain the '{id}' placeholder"
        case ConfigValidationErrorKind.PASSPHRASE_ENV_VAR_COLLISION:
            return (
                f"credential ids {', '.join(repr(c) for c in ctx['credential_ids'])}"
                f" all read {ctx['env_var']} with credential-provider 'env':"
                " rename all but one"
            )
        case ConfigValidationErrorKind.PATH_REQUIRED:
            return (
                f"volume '{ctx['volume']}': 'path' is required for volumes without a"
                " 'mount' section"
            )
        case ConfigValidationErrorKind.PATH_REQUIRED_BY_ENGINE:
            return (
                f"volume '{ctx['volume']}': 'path' is required with this 'mount'"
                " engine, for where the decrypted files are"
            )
        case ConfigValidationErrorKind.RELATIVE_PATH:
            return f"path must be absolute (or start with ~), got {ctx['path']!r}"
        case (
            ConfigValidationErrorKind.RELATIVE_IMAGE
            | ConfigValidationErrorKind.RELATIVE_FOLDER
            | ConfigValidationErrorKind.UNSUPPORTED_DISK_IMAGE
            | ConfigValidationErrorKind.DEVICE_UUID_REQUIRED
            | ConfigValidationErrorKind.PARTITION_UUID_UNUSED
            | ConfigValidationErrorKind.SHORT_DEVICE_UUID
            | ConfigValidationErrorKind.LOGICAL_VOLUME_LOCATION
            | ConfigValidationErrorKind.INNER_VOLUME_LOCATION
            | ConfigValidationErrorKind.RELATIVE_DISK
            | ConfigValidationErrorKind.DRIVE_OF_IMAGE
            | ConfigValidationErrorKind.APFS_VOLUME_UUID_REQUIRED
            | ConfigValidationErrorKind.ENCRYPTION_LABEL_UNUSED
            | ConfigValidationErrorKind.VERACRYPT_LOCATION
            | ConfigValidationErrorKind.ENCRYPTION_TYPE_REQUIRED
            | ConfigValidationErrorKind.MACOS_ENGINE_ON_REMOTE
            | ConfigValidationErrorKind.SAME_IMAGE_VOLUME
            | ConfigValidationErrorKind.CIRCULAR_IMAGES
            | ConfigValidationErrorKind.ON_VOLUME_WITHOUT_IMAGE
            | ConfigValidationErrorKind.ON_VOLUME_OF_OTHER_HOST
        ):
            return _format_mount_problem(kind, ctx)
        case (
            ConfigValidationErrorKind.INVALID_FILTER
            | ConfigValidationErrorKind.CLEARING_FILTER
            | ConfigValidationErrorKind.FILTERS_NOT_A_LIST
            | ConfigValidationErrorKind.UNKNOWN_DIR_MERGE_OPTION
        ):
            return _filter_problem(kind, ctx)


def _format_validation_error(err: ErrorDetails) -> str:
    loc = " → ".join(str(p) for p in err["loc"])
    msg = _validation_message(err)
    return f"{loc}: {msg}" if loc else msg


def _config_error_message(e: ConfigError) -> str:
    """Render the sentence that tells the user why the config could not be loaded."""
    match e.kind:
        case ConfigErrorKind.FILE_NOT_FOUND:
            return f"Config file not found: {e.path}"
        case ConfigErrorKind.UNREADABLE:
            return f"Cannot read config file {e.path}: {e.detail}"
        case ConfigErrorKind.NOT_A_DIRECTORY:
            return (
                f"{e.path} is a file. Give the directory that holds {DISKS_FILE} and"
                f" {SYNCS_FILE}"
            )
        case ConfigErrorKind.FORMER_FILE:
            return (
                f"{e.path} is now two files, beside it. Move `credential-provider`,"
                " `credential-command`, `ssh-endpoints` and `volumes` to"
                f" {DISKS_FILE}, and the other sections to {SYNCS_FILE}"
            )
        case ConfigErrorKind.MISPLACED_SECTION:
            return f"In {e.path}, {e.detail}"
        case ConfigErrorKind.DUPLICATE_ENTRY:
            return f"{e.detail} is in both {e.other_path} and {e.path}. Keep one"
        case ConfigErrorKind.WRONG_EXTENSION:
            return f"nbkp only reads .yaml files here. Rename {e.path}"
        case ConfigErrorKind.NO_CONFIG_FOUND:
            searched = ", ".join(str(p) for p in e.searched)
            return (
                f"No config found. Searched: {searched}."
                f" Create {DISKS_FILE} and {SYNCS_FILE} in {e.searched[0]}, or pass"
                " --config DIR"
                f" (format: {_CONFIG_REFERENCE_URL}). Example configs to start"
                f" from: {_CONFIG_EXAMPLES_URL}."
            )
        case ConfigErrorKind.INVALID_YAML:
            return f"Invalid YAML in {e.path}: {e.detail}"
        case ConfigErrorKind.NOT_A_MAPPING:
            return f"Config file {e.path} must be a YAML mapping"
        case ConfigErrorKind.VALIDATION:
            return f"Invalid config {e.path}: {e.detail}"
        case ConfigErrorKind.INVALID_SSH_CONFIG:
            return f"Invalid SSH config {e.path}: {e.detail}"


def _config_error_body(e: ConfigError) -> str:
    match e.__cause__:
        case ValidationError() as cause:
            # The heading names the file: the search covers several locations.
            return "\n".join(
                [
                    f"Invalid config {e.path}:",
                    *(_format_validation_error(err) for err in cause.errors()),
                ],
            )
        case _:
            return _config_error_message(e)


def _validation_errors_json(cause: ValidationError) -> list[dict[str, Any]]:
    return [
        {
            "loc": [str(p) for p in err["loc"]],
            "type": _validation_kind(err) or err["type"],
            "message": _validation_message(err),
        }
        for err in cause.errors()
    ]


def config_error_json(e: ConfigError) -> dict[str, Any]:
    """
    Return a ConfigError as JSON-ready data for ``--output json``.

    Validation failures also list each problem with its location and its
    stable ``type`` code (see ``ConfigValidationErrorKind``).
    """
    cause = e.__cause__
    return {
        "error": {
            "reason": e.kind,
            "message": _config_error_body(e),
            **(
                {"errors": _validation_errors_json(cause)}
                if isinstance(cause, ValidationError)
                else {}
            ),
        },
    }


def format_config_error(e: ConfigError) -> Panel:
    """Format a ConfigError as a Rich panel, for stderr."""
    body = _config_error_body(e)
    # Both wrapped in Text: the title's own brackets would be read as a style
    # tag (rendering a bare "Config error"), and the body carries YAML parser
    # and pydantic messages, which embed "[type=..., input_value=...]".
    title = Text(f"Config error [{kebab(e.kind)}]")
    return Panel(Text(body), title=title, style="red")
