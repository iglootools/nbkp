"""The commands that prepare a ZFS dataset for snapshots, which only root can run."""

from rich.padding import Padding

from nbkp.config import LocalVolume, RemoteVolume
from nbkp.preflight.output.remediation.common import (
    FIX,
    Lines,
    TroubleshootContext,
    format_line,
    volume_command,
)
from nbkp.remote.ssh import wrap_cmd

# The names a fix cannot know: which pool to use is the user's choice.
_DATASET = "<pool>/<dataset>"
_ZFS_USER = "<user>"


def zfs_create_lines(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
    level: int = FIX,
) -> Lines:
    """Return how to create a dataset mounted at *path*, for the user nbkp runs as."""
    create = ["sudo", "zfs", "create", "-o", f"mountpoint={path}", _DATASET]
    return [
        volume_command(create, vol, ctx, level),
        volume_command(["sudo", "chown", "<user>:<group>", path], vol, ctx, level),
        _allow_command(vol, ctx, level),
    ]


def zfs_allow_lines(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return how to let the user nbkp runs as snapshot the dataset at *path*."""
    return [_allow_command(vol, ctx), _dataset_name_line(vol, path, ctx)]


def zfs_hide_lines(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Lines:
    """Return how to hide the snapshots of the dataset at *path*, and keep them."""
    hide = ["sudo", "zfs", "set", "snapdir=hidden", _DATASET]
    return [volume_command(hide, vol, ctx), _dataset_name_line(vol, path, ctx)]


def _allow_command(
    vol: LocalVolume | RemoteVolume,
    ctx: TroubleshootContext,
    level: int = FIX,
) -> Padding:
    permissions = "snapshot,destroy,mount"
    allow = ["sudo", "zfs", "allow", _ZFS_USER, permissions, _DATASET]
    return volume_command(allow, vol, ctx, level)


def _dataset_name_line(
    vol: LocalVolume | RemoteVolume,
    path: str,
    ctx: TroubleshootContext,
) -> Padding:
    command = ["zfs", "list", "-H", "-o", "name", path]
    return format_line(
        FIX,
        "Its name is what this prints: ",
        wrap_cmd(command, vol, ctx.resolved_endpoints),
    )
