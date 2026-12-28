"""Configs the tests share: one sync between two volumes."""

from collections.abc import Sequence
from pathlib import Path
from typing import TypedDict, Unpack

import yaml

from nbkp.config import (
    DISKS_FILE,
    SYNCS_FILE,
    Config,
    InPlaceSnapshotSyncConfig,
    LocalVolume,
    RsyncOptions,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
    Volume,
)
from nbkp.config.testkit import write_sections


class SyncFields(TypedDict, total=False):
    """The fields of the sync :func:`two_volume_config` builds that a test may set."""

    enabled: bool
    rsync_options: RsyncOptions
    filters: list[str]
    filter_file: str | None


def two_volume_config(
    *,
    slug: str = "s1",
    src: Volume | None = None,
    dst: Volume | None = None,
    ssh_endpoints: Sequence[SshEndpoint] = (),
    src_subdir: str | None = None,
    dst_subdir: str | None = None,
    src_snapshots: SnapshotsConfig | None = None,
    dst_snapshots: SnapshotsConfig | None = None,
    **sync_fields: Unpack[SyncFields],
) -> tuple[RsyncSyncConfig, Config]:
    """
    Return sync *slug* from endpoint ``ep-src`` on volume *src* to ``ep-dst`` on *dst*.

    *src* and *dst* default to local volumes ``/mnt/src`` and ``/mnt/dst``; they
    must be named ``src`` and ``dst``. *ssh_endpoints* are the SSH endpoints the
    remote volumes and their proxies name.
    """
    sync = RsyncSyncConfig(
        slug=slug,
        source="ep-src",
        destination="ep-dst",
        **sync_fields,
    )
    config = Config(
        ssh_endpoints={ep.slug: ep for ep in ssh_endpoints},
        volumes={
            "src": src or LocalVolume(slug="src", path="/mnt/src"),
            "dst": dst or LocalVolume(slug="dst", path="/mnt/dst"),
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(
                slug="ep-src",
                volume="src",
                subdir=src_subdir,
                snapshots=src_snapshots,
            ),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                subdir=dst_subdir,
                snapshots=dst_snapshots,
            ),
        },
        syncs={slug: sync},
    )
    return sync, config


def rsync_sync(config: Config, slug: SyncSlug) -> RsyncSyncConfig:
    """Return the sync *slug* of *config*, which runs rsync."""
    sync = config.syncs[slug]
    assert isinstance(sync, RsyncSyncConfig)
    return sync


def two_sided_sync(
    config: Config,
    slug: SyncSlug,
) -> RsyncSyncConfig | InPlaceSnapshotSyncConfig:
    """Return the sync *slug* of *config*, one that has a source and a destination."""
    sync = config.syncs[slug]
    assert isinstance(sync, RsyncSyncConfig | InPlaceSnapshotSyncConfig)
    return sync


def write_raw_config(directory: Path, text: str) -> Path:
    """
    Write the YAML *text* to the files its sections belong in, and return *directory*.

    Text that is not a YAML mapping goes to ``disks.yaml`` as it is.
    """
    try:
        sections = yaml.safe_load(text)
    except yaml.YAMLError:
        sections = None
    if isinstance(sections, dict):
        return write_sections(directory, sections)
    (directory / DISKS_FILE).write_text(text, encoding="utf-8")
    (directory / SYNCS_FILE).write_text("{}\n", encoding="utf-8")
    return directory
