"""Fake config builders for manual testing, and writing a config to its files."""

from collections.abc import Mapping
from pathlib import Path

import yaml

from nbkp.config import (
    DISKS_FILE,
    SYNCS_FILE,
    Config,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SshEndpointSlug,
    SyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)


def bastion_server() -> SshEndpoint:
    """Return the ``bastion`` endpoint: the first hop to the NAS."""
    return SshEndpoint(
        slug="bastion",
        host="bastion.example.com",
        user="admin",
    )


def bastion2_server() -> SshEndpoint:
    """Return the ``bastion2`` endpoint: the second hop to the NAS."""
    return SshEndpoint(
        slug="bastion2",
        host="bastion2.internal",
        user="admin",
    )


def nas_server() -> SshEndpoint:
    """Return the ``nas`` endpoint: custom port and key, two jumps, two locations."""
    return SshEndpoint(
        slug="nas",
        host="nas.example.com",
        port=5022,
        user="backup",
        key="~/.ssh/nas_ed25519",
        proxy_jumps=["bastion", "bastion2"],
        locations=["home", "travel"],
    )


def nas_public_server() -> SshEndpoint:
    """Return the ``nas-public`` endpoint: the NAS reached directly while travelling."""
    return SshEndpoint(
        slug="nas-public",
        host="nas.public.example.com",
        port=5022,
        user="backup",
        key="~/.ssh/nas_ed25519",
        location="travel",
    )


def base_volumes() -> dict[VolumeSlug, LocalVolume | RemoteVolume]:
    """Return three local volumes and a remote NAS volume, keyed by slug."""
    return {
        VolumeSlug("laptop"): LocalVolume(slug="laptop", path="/mnt/data"),
        # Dedicated volume for the whole-volume (no-subdir) `laptop-root`
        # endpoint.  It can't share the `laptop` volume with the photos/docs/
        # music subdir endpoints: a root endpoint overlaps every subdir
        # endpoint on the same volume, which config validation rejects.
        VolumeSlug("laptop-system"): LocalVolume(
            slug="laptop-system",
            path="/mnt/system",
        ),
        VolumeSlug("usb-drive"): LocalVolume(slug="usb-drive", path="/mnt/usb-backup"),
        VolumeSlug("nas-backup"): RemoteVolume(
            slug="nas-backup",
            ssh_endpoint="nas",
            ssh_endpoints=["nas", "nas-public"],
            path="/volume1/backups",
        ),
    }


def base_ssh_endpoints() -> dict[SshEndpointSlug, SshEndpoint]:
    """Return the bastion, bastion2, nas and nas-public endpoints, keyed by slug."""
    return {
        SshEndpointSlug("bastion"): bastion_server(),
        SshEndpointSlug("bastion2"): bastion2_server(),
        SshEndpointSlug("nas"): nas_server(),
        SshEndpointSlug("nas-public"): nas_public_server(),
    }


def base_sync_endpoints() -> dict[SyncEndpointSlug, SyncEndpoint]:
    """
    Return sync endpoints on :func:`base_volumes`, keyed by slug.

    They cover no snapshots, btrfs and hard-link snapshots, and a
    whole-volume endpoint.
    """
    return {
        SyncEndpointSlug("laptop-photos"): SyncEndpoint(
            slug="laptop-photos",
            volume="laptop",
            subdir="photos",
        ),
        SyncEndpointSlug("usb-photos"): SyncEndpoint(
            slug="usb-photos",
            volume="usb-drive",
            subdir="photos",
            snapshots=SnapshotsConfig(
                engine="btrfs",
                retention_rules=RetentionConfig(last=10),
            ),
        ),
        SyncEndpointSlug("laptop-docs"): SyncEndpoint(
            slug="laptop-docs",
            volume="laptop",
            subdir="documents",
        ),
        SyncEndpointSlug("nas-docs"): SyncEndpoint(
            slug="nas-docs",
            volume="nas-backup",
            subdir="docs",
            snapshots=SnapshotsConfig(
                engine="hard-link",
                retention_rules=RetentionConfig(last=10),
            ),
        ),
        SyncEndpointSlug("laptop-music"): SyncEndpoint(
            slug="laptop-music",
            volume="laptop",
            subdir="music",
        ),
        SyncEndpointSlug("usb-music"): SyncEndpoint(
            slug="usb-music",
            volume="usb-drive",
            subdir="music",
            snapshots=SnapshotsConfig(
                engine="hard-link",
                retention_rules=RetentionConfig(last=5),
            ),
        ),
        SyncEndpointSlug("laptop-root"): SyncEndpoint(
            slug="laptop-root",
            volume="laptop-system",
        ),
    }


def base_syncs() -> dict[SyncSlug, SyncConfig]:
    """Return three syncs between :func:`base_sync_endpoints`, keyed by slug."""
    return {
        SyncSlug("photos-to-usb"): RsyncSyncConfig(
            slug="photos-to-usb",
            source="laptop-photos",
            destination="usb-photos",
            filters=["+ *.jpg", "- *.tmp"],
        ),
        SyncSlug("docs-to-nas"): RsyncSyncConfig(
            slug="docs-to-nas",
            source="laptop-docs",
            destination="nas-docs",
        ),
        SyncSlug("music-to-usb"): RsyncSyncConfig(
            slug="music-to-usb",
            source="laptop-music",
            destination="usb-music",
        ),
    }


def config_show_config() -> Config:
    """Config exercising all display paths for config show."""
    return Config(
        ssh_endpoints=base_ssh_endpoints(),
        volumes=base_volumes(),
        sync_endpoints=base_sync_endpoints(),
        syncs=base_syncs(),
    )


def write_sections(directory: Path, sections: Mapping[str, object]) -> Path:
    """
    Write the *sections* of a config to its two files in *directory*, and return it.

    Lets a CLI test or the demo pass a real directory to ``-c`` so the loader and
    the search run, instead of injecting a ``Config`` past them.
    """
    of_syncs = ("services", "sync-endpoints", "syncs")
    files = {
        DISKS_FILE: {k: v for k, v in sections.items() if k not in of_syncs},
        SYNCS_FILE: {k: v for k, v in sections.items() if k in of_syncs},
    }
    for name, content in files.items():
        (directory / name).write_text(
            yaml.safe_dump(content, default_flow_style=False, sort_keys=False),
            encoding="utf-8",
        )
    return directory


def write_config(directory: Path, config: Config) -> Path:
    """
    Write ``config`` as :func:`write_sections` does, and return the directory.

    Creates the directory if needed.
    """
    directory.mkdir(parents=True, exist_ok=True)
    return write_sections(directory, config.model_dump(by_alias=True, mode="json"))
