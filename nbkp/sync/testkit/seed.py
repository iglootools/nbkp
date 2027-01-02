"""
Seed data for demos and tests: sample files, sentinels and chain configs.

Seeds local volumes directly and remote ones through a caller-given command
runner.
"""

import subprocess
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import assert_never
from uuid import NAMESPACE_URL, UUID, uuid5

from nbkp.config import (
    Config,
    CredentialProvider,
    InPlaceSnapshotsEndpoint,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    RetentionConfig,
    RsyncOptions,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    VolumeInPlaceSnapshotsConfig,
    VolumeSlug,
    resolve_endpoint_path,
)
from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    DEVNULL_TARGET,
    LATEST_LINK,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
    VOLUME_SENTINEL,
)
from nbkp.lockfile import Lock, LockedPlace
from nbkp.remote.testkit.constants import (
    REMOTE_BACKUP_PATH,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_BTRFS_PATH,
)
from nbkp.sentinel import Sentinel, render_sentinel
from nbkp.snapshotengine.common import zfs_snapshots_target

_CHUNK_SIZE = 1024 * 1024

#: Filter rules that exclude the ``excluded/`` directory seeded
#: by :func:`seed_volume`.  Reuse in test configs to verify
#: that rsync filters are honoured end-to-end.
SEED_EXCLUDE_FILTERS: list[str] = ["- excluded/"]

_SAMPLE_FILES = [
    ("sample.txt", "Sample data for backup testing\n"),
    ("photo.jpg", "fake jpeg data\n"),
    ("document.pdf", "fake pdf data\n"),
    ("excluded/cache.tmp", "temporary cached data\n"),
    ("excluded/debug.log", "debug log output\n"),
]


def _write_zeroed_file(path: Path, size_bytes: int) -> None:
    """Write a zeroed file in chunks to avoid large allocs."""
    chunk = b"\x00" * min(_CHUNK_SIZE, size_bytes)
    with path.open("wb") as f:
        remaining = size_bytes
        while remaining > 0:
            f.write(chunk[:remaining])
            remaining -= len(chunk)


def seed_lock(config: Config) -> Lock:
    """Return the lock of *config* once :func:`create_seed_sentinels` marked it all."""
    return Lock(
        volumes={s: LockedPlace(id=_volume_id(s)) for s in config.volumes},
        sync_endpoints={
            slug: LockedPlace(
                id=_endpoint_id(slug),
                sources=tuple(
                    sorted(
                        _endpoint_id(source)
                        for sync in config.syncs.values()
                        if config.destination_slug(sync) == slug
                        and (source := config.source_slug(sync)) is not None
                    ),
                ),
            )
            for slug in config.sync_endpoints
        },
    )


def _volume_id(slug: VolumeSlug) -> UUID:
    return uuid5(NAMESPACE_URL, f"nbkp-seed:volume:{slug}")


def _endpoint_id(slug: SyncEndpointSlug) -> UUID:
    return uuid5(NAMESPACE_URL, f"nbkp-seed:endpoint:{slug}")


def _write_sentinel(path: Path, place_id: UUID) -> None:
    """Write the sentinel at *path*, also over one that another config left there."""
    path.write_text(f"{render_sentinel(Sentinel(id=place_id))}\n", encoding="utf-8")


def _sentinel_command(path: str, place_id: UUID) -> list[str]:
    """Return the command that does on a host what :func:`_write_sentinel` does."""
    script = 'printf "%s\\n" "$2" > "$1"'
    return ["sh", "-c", script, "sh", path, render_sentinel(Sentinel(id=place_id))]


def _unless_exists(path: str, *command: str) -> list[str]:
    """
    Run *command* unless *path* exists.

    The paths stay arguments, never shell text.
    """
    return ["sh", "-c", 'test -e "$1" || { shift; exec "$@"; }', "sh", path, *command]


def create_seed_sentinels(
    config: Config,
    remote_exec: Callable[[RemoteVolume, list[str]], object] | None = None,
) -> None:
    """
    Create volume, source, and destination sentinels, with the ids of :func:`seed_lock`.

    For local volumes, creates directories and sentinel files directly.  For
    remote volumes, uses *remote_exec(volume, argv)* to run each command on
    the remote host — the volume is passed so callers can route each command
    over that volume's own SSH endpoint (e.g. through a bastion), which
    matters when the volume is mounted by udisks over that same connection.

    A folder whose in-place snapshots btrfs takes is made a subvolume, unless it exists.
    """
    # First: the folder may be a whole volume, which is otherwise made a directory.
    for endpoint in config.sync_endpoints.values():
        if (
            isinstance(endpoint, InPlaceSnapshotsEndpoint)
            and endpoint.snapshot_mode == "btrfs"
        ):
            _create_captured_subvolume(
                config.volumes[endpoint.volume],
                endpoint.captures,
                remote_exec,
            )

    for slug, vol in config.volumes.items():
        match vol:
            case LocalVolume():
                vol_path = Path(resolve_endpoint_path(vol, None))
                vol_path.mkdir(parents=True, exist_ok=True)
                _write_sentinel(vol_path / VOLUME_SENTINEL, _volume_id(slug))
            case RemoteVolume():
                if remote_exec is not None:
                    vol_path = resolve_endpoint_path(vol, None)
                    remote_exec(vol, ["mkdir", "-p", vol_path])
                    marker = f"{vol_path}/{VOLUME_SENTINEL}"
                    remote_exec(vol, _sentinel_command(marker, _volume_id(slug)))

    # dict.fromkeys drops the repeats: several syncs may share an endpoint.
    syncs = config.syncs.values()
    for slug, sentinel_name in (
        *(
            (slug, SOURCE_SENTINEL)
            for slug in dict.fromkeys(config.source_slug(s) for s in syncs)
            if slug is not None
        ),
        *(
            (slug, DESTINATION_SENTINEL)
            for slug in dict.fromkeys(config.destination_slug(s) for s in syncs)
            if slug is not None
        ),
    ):
        endpoint = config.sync_endpoints[slug]
        volume = config.volumes[endpoint.volume]
        _create_endpoint_sentinels(volume, endpoint, sentinel_name, remote_exec)


def _create_captured_subvolume(
    vol: LocalVolume | RemoteVolume,
    subdir: str | None,
    remote_exec: Callable[[RemoteVolume, list[str]], object] | None,
) -> None:
    """Create the folder at *subdir* as a btrfs subvolume, unless it exists."""
    path = resolve_endpoint_path(vol, subdir)
    commands = [
        ["mkdir", "-p", str(PurePosixPath(path).parent)],
        _unless_exists(path, "btrfs", "subvolume", "create", path),
    ]
    for command in commands:
        match vol:
            case LocalVolume():
                subprocess.run(command, check=True)
            case RemoteVolume():
                if remote_exec is not None:
                    remote_exec(vol, command)


def _create_endpoint_sentinels(
    vol: LocalVolume | RemoteVolume,
    ep: SyncEndpoint,
    sentinel_name: str,
    remote_exec: Callable[[RemoteVolume, list[str]], object] | None,
) -> None:
    """Create sentinels and snapshot infrastructure for an endpoint."""
    match vol:
        case LocalVolume():
            _create_local_sentinels(
                Path(resolve_endpoint_path(vol, ep.subdir)),
                ep,
                sentinel_name,
            )
        case RemoteVolume():
            if remote_exec is not None:
                rp = resolve_endpoint_path(vol, ep.subdir)
                for command in _remote_sentinel_commands(rp, ep, sentinel_name):
                    remote_exec(vol, command)


def _create_local_sentinels(path: Path, ep: SyncEndpoint, sentinel_name: str) -> None:
    """Create the sentinel and, if the endpoint snapshots, the snapshot layout."""
    path.mkdir(parents=True, exist_ok=True)
    _write_sentinel(path / sentinel_name, _endpoint_id(ep.slug))
    match ep.snapshot_mode:
        case "hard-link":
            _create_local_snapshot_layout(path)
        case "btrfs":
            if ep.has_staging:
                _create_local_btrfs_staging(path)
            _create_local_snapshot_layout(path)
        case "zfs":
            _create_local_zfs_layout(path, zfs_snapshots_target(ep))
        case "reflink":
            if ep.has_staging:
                (path / STAGING_DIR).mkdir(exist_ok=True)
            _create_local_snapshot_layout(path)
        case "none":
            pass  # no snapshots: the sentinel is all the endpoint needs
        case _:
            assert_never(ep.snapshot_mode)


def _create_local_btrfs_staging(path: Path) -> None:
    """Create the btrfs staging subvolume unless it exists."""
    staging = path / STAGING_DIR
    if not staging.exists():
        subprocess.run(["btrfs", "subvolume", "create", str(staging)], check=True)


def _create_local_zfs_layout(path: Path, target: str) -> None:
    """Create the links; only root can create the dataset that *target* is in."""
    snapshots = path / SNAPSHOTS_DIR
    if not snapshots.is_symlink():
        snapshots.symlink_to(target)
    latest = path / LATEST_LINK
    if not latest.is_symlink():
        latest.symlink_to(DEVNULL_TARGET)


def _create_local_snapshot_layout(path: Path) -> None:
    """Create the snapshots directory, and the latest link unless it exists."""
    (path / SNAPSHOTS_DIR).mkdir(exist_ok=True)
    latest = path / LATEST_LINK
    if not latest.exists():
        latest.symlink_to(DEVNULL_TARGET)


def _remote_sentinel_commands(
    rp: str,
    ep: SyncEndpoint,
    sentinel_name: str,
) -> list[list[str]]:
    """Return the commands creating an endpoint's sentinel and snapshots at *rp*."""
    latest = f"{rp}/{LATEST_LINK}"
    staging = f"{rp}/{STAGING_DIR}"
    sentinel_commands = [
        ["mkdir", "-p", rp],
        _sentinel_command(f"{rp}/{sentinel_name}", _endpoint_id(ep.slug)),
    ]
    snapshot_layout = [
        ["mkdir", "-p", f"{rp}/{SNAPSHOTS_DIR}"],
        _unless_exists(latest, "ln", "-sfn", DEVNULL_TARGET, latest),
    ]
    match ep.snapshot_mode:
        case "hard-link":
            return [*sentinel_commands, *snapshot_layout]
        case "btrfs":
            create = _unless_exists(staging, "btrfs", "subvolume", "create", staging)
            return [
                *sentinel_commands,
                *([create] if ep.has_staging else []),
                *snapshot_layout,
            ]
        case "reflink":
            return [
                *sentinel_commands,
                *([["mkdir", "-p", staging]] if ep.has_staging else []),
                *snapshot_layout,
            ]
        case "zfs":
            # As on a local volume, root made the dataset.
            link = ["ln", "-sfn", zfs_snapshots_target(ep), f"{rp}/{SNAPSHOTS_DIR}"]
            return [*sentinel_commands, link, snapshot_layout[-1]]
        case "none":
            return sentinel_commands


def seed_volume(
    vol: LocalVolume | RemoteVolume,
    subdir: str | None = None,
    *,
    big_file_size_bytes: int = 0,
    remote_exec: Callable[[list[str]], None] | None = None,
) -> None:
    """
    Write the sample files, ``excluded/`` included, into *vol* (under *subdir*).

    With *big_file_size_bytes*, also write a zeroed ``large-file.bin`` of that
    size. A remote volume is seeded by running each command with *remote_exec*,
    and left alone when it is ``None``.
    """
    match vol:
        case LocalVolume():
            path = Path(resolve_endpoint_path(vol, subdir))
            path.mkdir(parents=True, exist_ok=True)
            for name, content in _SAMPLE_FILES:
                file_path = path / name
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(content, encoding="utf-8")
            if big_file_size_bytes:
                _write_zeroed_file(
                    path / "large-file.bin",
                    big_file_size_bytes,
                )
        case RemoteVolume():
            if remote_exec is None:
                return
            rp = resolve_endpoint_path(vol, subdir)
            remote_exec(["mkdir", "-p", rp])
            for name, content in _SAMPLE_FILES:
                if "/" in name:
                    parent = name.rsplit("/", 1)[0]
                    remote_exec(["mkdir", "-p", f"{rp}/{parent}"])
                remote_exec(
                    [
                        "sh",
                        "-c",
                        'printf %s "$1" > "$2"',
                        "sh",
                        content,
                        f"{rp}/{name}",
                    ],
                )
            if big_file_size_bytes:
                remote_exec(
                    [
                        "truncate",
                        "-s",
                        str(big_file_size_bytes),
                        f"{rp}/large-file.bin",
                    ],
                )


def _source_volume(
    local_dir: Path,
    retention_rules: RetentionConfig | None,
    *,
    snapshot_source: bool,
) -> LocalVolume:
    """Return the volume a chain starts from, with in-place snapshots if asked."""
    return LocalVolume(
        slug="src-local-bare",
        path=str(local_dir / "src-local-bare"),
        in_place_snapshots=(
            VolumeInPlaceSnapshotsConfig(
                engine="reflink",
                retention_rules=retention_rules,
            )
            if snapshot_source
            else None
        ),
    )


def build_local_chain_config(
    local_dir: Path,
    *,
    rsync_options: RsyncOptions | None = None,
    retention_rules: RetentionConfig | None = None,
    snapshot_source: bool = False,
) -> Config:
    """
    Build a 2-step local-only chain config.

    Volumes::

      src-local-bare            — chain origin (bare source)
      stage-local-hl-snapshots  — HL dest / HL source
      dst-local-bare            — chain terminus (bare dest)

    Optional parameters:

    - *rsync_options*: applied to every sync (e.g. bandwidth limiting).
    - *retention_rules*: applied to every snapshot config.
    - *snapshot_source*: take reflink in-place snapshots of the chain origin, which
      its filesystem must support.

    The config is as a file has it: ``Config.with_in_place_snapshots`` adds the syncs
    that take the in-place snapshots.
    """
    hl = SnapshotsConfig(engine="hard-link", retention_rules=retention_rules)
    rsync_opts = rsync_options if rsync_options is not None else RsyncOptions()

    return Config(
        ssh_endpoints={},
        volumes={
            "src-local-bare": _source_volume(
                local_dir,
                retention_rules,
                snapshot_source=snapshot_source,
            ),
            "stage-local-hl-snapshots": LocalVolume(
                slug="stage-local-hl-snapshots",
                path=str(local_dir / "stage-local-hl-snapshots"),
            ),
            "dst-local-bare": LocalVolume(
                slug="dst-local-bare",
                path=str(local_dir / "dst-local-bare"),
            ),
        },
        sync_endpoints={
            "ep-src-local-bare": SyncEndpoint(
                slug="ep-src-local-bare",
                volume="src-local-bare",
            ),
            "ep-stage-local-hl": SyncEndpoint(
                slug="ep-stage-local-hl",
                volume="stage-local-hl-snapshots",
                snapshots=hl,
            ),
            "ep-dst-local-bare": SyncEndpoint(
                slug="ep-dst-local-bare",
                volume="dst-local-bare",
            ),
        },
        syncs={
            "step-1": RsyncSyncConfig(
                slug="step-1",
                source="ep-src-local-bare",
                destination="ep-stage-local-hl",
                rsync_options=rsync_opts,
                filters=SEED_EXCLUDE_FILTERS,
            ),
            "step-2": RsyncSyncConfig(
                slug="step-2",
                source="ep-stage-local-hl",
                destination="ep-dst-local-bare",
                rsync_options=rsync_opts,
                filters=SEED_EXCLUDE_FILTERS,
            ),
        },
    )


def build_chain_config(
    local_dir: Path,
    bastion_endpoint: SshEndpoint,
    proxied_endpoint: SshEndpoint,
    *,
    luks_uuid: str | None = None,
    rsync_options: RsyncOptions | None = None,
    retention_rules: RetentionConfig | None = None,
    snapshot_source: bool = False,
    credential_provider: CredentialProvider = CredentialProvider.KEYRING,
    credential_command: list[str] | None = None,
) -> Config:
    """
    Build a 6-hop chain config across local and remote volumes.

    Volumes::

      src-local-bare                — chain origin (bare source)
      stage-local-hl-snapshots      — HL dest / HL source
      stage-remote-bare             — bare dest / HL source
      stage-remote-btrfs-snapshots  — btrfs dest / btrfs source (encrypted)
      stage-remote-btrfs-bare       — bare dest / source, btrfs in-place snapshots
      stage-remote-hl-snapshots     — HL dest / HL source
      dst-local-bare                — chain terminus (bare dest)

    When *luks_uuid* is provided, ``stage-remote-btrfs-snapshots``
    gets a ``UdisksMountConfig`` so that ``mount_volumes`` /
    ``umount_volumes`` manage the LUKS lifecycle as part of the
    chain — same code path as ``nbkp run``.

    Optional parameters:

    - *rsync_options*: applied to every sync (e.g. bandwidth limiting).
    - *retention_rules*: applied to every snapshot config.
    - *snapshot_source*: take reflink in-place snapshots of the chain origin, which
      its filesystem must support.
    - *credential_command*: required by the ``command`` *credential_provider*.

    The config is as a file has it: ``Config.with_in_place_snapshots`` adds the syncs
    that take the in-place snapshots.
    """
    volumes: dict[VolumeSlug, LocalVolume | RemoteVolume] = {
        VolumeSlug("src-local-bare"): _source_volume(
            local_dir,
            retention_rules,
            snapshot_source=snapshot_source,
        ),
        VolumeSlug("stage-local-hl-snapshots"): LocalVolume(
            slug="stage-local-hl-snapshots",
            path=str(local_dir / "stage-local-hl-snapshots"),
        ),
        VolumeSlug("stage-remote-bare"): RemoteVolume(
            slug="stage-remote-bare",
            ssh_endpoint="via-bastion",
            path=f"{REMOTE_BACKUP_PATH}/bare",
        ),
        VolumeSlug("stage-remote-btrfs-snapshots"): RemoteVolume(
            slug="stage-remote-btrfs-snapshots",
            ssh_endpoint="via-bastion",
            path=(
                REMOTE_BTRFS_ENCRYPTED_PATH
                if luks_uuid is not None
                else f"{REMOTE_BTRFS_PATH}/snapshots"
            ),
            mount=(
                UdisksMountConfig(
                    device_uuid=luks_uuid,
                    encryption=LuksEncryptionConfig(
                        passphrase_id="test-luks",  # noqa: S106 -- an id naming the secret, not the secret
                    ),
                )
                if luks_uuid is not None
                else None
            ),
        ),
        VolumeSlug("stage-remote-btrfs-bare"): RemoteVolume(
            slug="stage-remote-btrfs-bare",
            ssh_endpoint="via-bastion",
            path=f"{REMOTE_BTRFS_PATH}/bare",
            in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                engine="btrfs",
                retention_rules=retention_rules,
            ),
        ),
        VolumeSlug("stage-remote-hl-snapshots"): RemoteVolume(
            slug="stage-remote-hl-snapshots",
            ssh_endpoint="via-bastion",
            path=f"{REMOTE_BACKUP_PATH}/hl",
        ),
        VolumeSlug("dst-local-bare"): LocalVolume(
            slug="dst-local-bare",
            path=str(local_dir / "dst-local-bare"),
        ),
    }

    hl = SnapshotsConfig(engine="hard-link", retention_rules=retention_rules)
    btrfs = SnapshotsConfig(engine="btrfs", retention_rules=retention_rules)

    sync_endpoints: dict[SyncEndpointSlug, SyncEndpoint] = {
        SyncEndpointSlug("ep-src-local-bare"): SyncEndpoint(
            slug="ep-src-local-bare",
            volume="src-local-bare",
        ),
        SyncEndpointSlug("ep-stage-local-hl"): SyncEndpoint(
            slug="ep-stage-local-hl",
            volume="stage-local-hl-snapshots",
            snapshots=hl,
        ),
        SyncEndpointSlug("ep-stage-remote-bare"): SyncEndpoint(
            slug="ep-stage-remote-bare",
            volume="stage-remote-bare",
        ),
        SyncEndpointSlug("ep-stage-remote-btrfs"): SyncEndpoint(
            slug="ep-stage-remote-btrfs",
            volume="stage-remote-btrfs-snapshots",
            snapshots=btrfs,
        ),
        SyncEndpointSlug("ep-stage-remote-btrfs-bare"): SyncEndpoint(
            slug="ep-stage-remote-btrfs-bare",
            volume="stage-remote-btrfs-bare",
        ),
        SyncEndpointSlug("ep-stage-remote-hl"): SyncEndpoint(
            slug="ep-stage-remote-hl",
            volume="stage-remote-hl-snapshots",
            snapshots=hl,
        ),
        SyncEndpointSlug("ep-dst-local-bare"): SyncEndpoint(
            slug="ep-dst-local-bare",
            volume="dst-local-bare",
        ),
    }

    rsync_opts = rsync_options if rsync_options is not None else RsyncOptions()

    syncs: dict[SyncSlug, SyncConfig] = {
        # local->local, HL destination
        SyncSlug("step-1"): RsyncSyncConfig(
            slug="step-1",
            source="ep-src-local-bare",
            destination="ep-stage-local-hl",
            filters=SEED_EXCLUDE_FILTERS,
            rsync_options=rsync_opts,
        ),
        # local->remote (bastion), bare destination
        SyncSlug("step-2"): RsyncSyncConfig(
            slug="step-2",
            source="ep-stage-local-hl",
            destination="ep-stage-remote-bare",
            filters=SEED_EXCLUDE_FILTERS,
            rsync_options=rsync_opts,
        ),
        # remote->remote same-server (bastion), btrfs destination
        SyncSlug("step-3"): RsyncSyncConfig(
            slug="step-3",
            source="ep-stage-remote-bare",
            destination="ep-stage-remote-btrfs",
            filters=SEED_EXCLUDE_FILTERS,
            rsync_options=rsync_opts,
        ),
        # remote->remote same-server (bastion), bare dest on btrfs
        SyncSlug("step-4"): RsyncSyncConfig(
            slug="step-4",
            source="ep-stage-remote-btrfs",
            destination="ep-stage-remote-btrfs-bare",
            filters=SEED_EXCLUDE_FILTERS,
            rsync_options=rsync_opts,
        ),
        # remote->remote same-server (bastion), HL destination
        SyncSlug("step-5"): RsyncSyncConfig(
            slug="step-5",
            source="ep-stage-remote-btrfs-bare",
            destination="ep-stage-remote-hl",
            filters=SEED_EXCLUDE_FILTERS,
            rsync_options=rsync_opts,
        ),
        # remote (bastion)->local, bare destination
        SyncSlug("step-6"): RsyncSyncConfig(
            slug="step-6",
            source="ep-stage-remote-hl",
            destination="ep-dst-local-bare",
            filters=SEED_EXCLUDE_FILTERS,
            rsync_options=rsync_opts,
        ),
    }

    return Config(
        credential_provider=credential_provider,
        credential_command=credential_command,
        ssh_endpoints={
            "bastion": bastion_endpoint,
            "via-bastion": proxied_endpoint,
        },
        volumes=volumes,
        sync_endpoints=sync_endpoints,
        syncs=syncs,
    )
