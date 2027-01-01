"""
Filesystem protocol: sentinel names, directory layout, and snapshot types.

This module is a leaf dependency with no internal imports, so any
module can use it without introducing circular dependencies.
"""

import re
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, ConfigDict

#: Sentinel file placed at the volume root to confirm it is mounted.
VOLUME_SENTINEL = ".nbkp-vol"

#: Sentinel file placed at a source endpoint to confirm it is ready.
SOURCE_SENTINEL = ".nbkp-src"

#: Sentinel file placed at a destination endpoint to confirm it is ready.
DESTINATION_SENTINEL = ".nbkp-dst"

#: Directory name that holds timestamped snapshots (whichever engine takes them).
SNAPSHOTS_DIR = "snapshots"

#: Symlink name that points to the most recent complete snapshot.
LATEST_LINK = "latest"

#: Canonical symlink target meaning "no snapshot yet".
DEVNULL_TARGET = "/dev/null"

#: Directory name syncs write into when the engine snapshots what they wrote.
STAGING_DIR = "staging"

#: Shell script run as ``sh -c NEAREST_DIR_SEARCHABLE_SCRIPT sh <path>`` after
#: ``test -f <path>`` failed. ``test -f`` fails alike for a missing file and for
#: one behind a directory the user cannot search, so the script climbs to the
#: nearest existing ancestor: when that one is searchable the file is absent
#: (exit 0), else nobody can tell (exit :data:`UNSEARCHABLE_EXIT`, the
#: directory printed on stderr). Shared by preflight and the script ``sh``
#: generates, so both read a sentinel the same way.
NEAREST_DIR_SEARCHABLE_SCRIPT = (
    'd=$(dirname -- "$1"); until test -d "$d"; do d=$(dirname -- "$d"); done; '
    'test -x "$d" && exit 0; printf "%s\\n" "$d" >&2; exit 3'
)

#: Shell script run as ``sh -c NEAREST_DIR_SCRIPT sh <path>``: prints the nearest
#: existing directory on the way to a file that was not found, then where its
#: filesystem is mounted, if ``df`` tells. That is all after the only ``%`` of its line,
#: as a device or a mountpoint can have spaces.
NEAREST_DIR_SCRIPT = (
    'd=$(dirname -- "$1"); until test -d "$d"; do d=$(dirname -- "$d"); done; '
    'printf "%s\\n" "$d"; '
    'df -P "$d" 2>/dev/null | sed -n "1d; s/^[^%]*% *//p"'
)

#: Exit status of :data:`NEAREST_DIR_SEARCHABLE_SCRIPT` when the nearest
#: existing directory cannot be searched; kept apart from ssh's 255.
UNSEARCHABLE_EXIT = 3

#: Filesystem types (as reported by ``stat -f -c %T``) that cannot hold hard links,
#: so hard-link snapshots are rejected on them.
NO_HARDLINK_FILESYSTEMS = ("vfat", "msdos", "exfat")

#: Filesystem types (``stat -f -c %T``) whose driver may refuse the colons of a
#: snapshot's name: those of NTFS on Linux. GNU ``stat`` has no name for ntfs3. ntfs-3g
#: is ``fuse`` on Debian 13 and ``fuseblk`` on Ubuntu 26.04, as others are.
COLON_REFUSING_FILESYSTEMS = (
    "ntfs",
    "ntfs3",
    "UNKNOWN (0x7366746e)",
    "fuse",
    "fuseblk",
)

#: Shell script run as ``sh -c SNAPSHOT_NAMES_REFUSED_SCRIPT sh <path>``: exit
#: :data:`SNAPSHOT_NAMES_REFUSED_EXIT` when *path* takes a new directory, but not one
#: with a colon in its name. It has to create one, and removes it: see "NTFS on Linux"
#: in docs/internals.md. Its colons are where those of a snapshot are: ntfs3 takes one
#: at the end. What fails for both names, such as a full disk, is not about
#: names.
SNAPSHOT_NAMES_REFUSED_SCRIPT = (
    'plain="$1/.nbkp-name-$$"; named="$plain-T14:30:00.000Z";'
    ' mkdir -- "$named" 2>/dev/null && { rmdir -- "$named"; exit 0; };'
    ' mkdir -- "$plain" 2>/dev/null && { rmdir -- "$plain"; exit 4; };'
    " exit 0"
)

#: Exit status of :data:`SNAPSHOT_NAMES_REFUSED_SCRIPT` when colons are refused; kept
#: apart from a failure of ``sh`` or ssh.
SNAPSHOT_NAMES_REFUSED_EXIT = 4

#: Filesystem types (``stat -f -c %T``, or macOS's ``mount``) on which nbkp's reflink
#: snapshots are tested. Any other is refused: on macOS ``cp`` would silently copy the
#: data, and elsewhere it would fail only once the whole transfer is done.
REFLINK_FILESYSTEMS = ("apfs", "btrfs", "xfs")

#: Shell script run as ``sh -c XFS_REFLINK_DISABLED_SCRIPT sh <path>``: exit 0 when the
#: XFS filesystem at *path* was formatted without reflink support, as it was by default
#: before xfsprogs 5.1. Any other exit means it has it, or that nobody can tell
#: (``xfs_info`` is missing). ``xfs_info`` is in a directory Debian leaves out of a
#: normal user's ``PATH``.
XFS_REFLINK_DISABLED_SCRIPT = (
    'PATH="$PATH:/usr/sbin:/sbin"; xfs_info "$1" 2>/dev/null | grep -q "reflink=0"'
)


#: Where ZFS shows the snapshots of a dataset, below where it is mounted.
ZFS_SNAPSHOTS_SUBDIR = ".zfs/snapshot"

#: Shell script run as ``sh -c OTHER_FILESYSTEMS_SCRIPT sh <path> <self> <subvolumes>``:
#: prints what a snapshot of *path* would leave empty, one path per line. See "How nbkp
#: finds other filesystems in a folder" in docs/internals.md.
OTHER_FILESYSTEMS_SCRIPT = (
    'cd "$1" || exit 1; here=$(pwd -P);'
    " mount | sed -n -e 's/^.* on \\(\\/.*\\) type [^ ]* (.*)$/\\1/p' -e t"
    " -e 's/^.* on \\(\\/.*\\) (.*)$/\\1/p'"
    ' | while IFS= read -r at; do case "$at" in'
    " */.zfs/snapshot/*) ;;"
    ' "${here%/}"/?*) printf "%s\\n" "$at" ;;'
    ' "$here") if [ "$2" = yes ]; then printf "%s\\n" "$at"; fi ;;'
    " esac; done;"
    ' if [ "$3" = yes ]; then'
    ' find "$here" -mindepth 1 -xdev -type d'
    " \\( -name '.nbkp-*' -prune -o -inum 256 -print \\) 2>/dev/null;"
    " fi; exit 0"
)

#: Shell script run as ``sh -c ZFS_PERMISSIONS_MISSING_SCRIPT sh <path>``: exit 0
#: when the user is known to lack a permission nbkp needs on the dataset at *path*,
#: which ``zfs allow`` grants. ``mount`` is one: ZFS destroys no snapshot without it.
#: Any other exit means that the user has them or that it cannot tell, as with a
#: permission set (``@name``) or a permission somebody else was granted.
ZFS_PERMISSIONS_MISSING_SCRIPT = (
    '[ "$(id -u)" -ne 0 ] || exit 1;'
    ' dataset=$(zfs list -H -o name "$1" 2>/dev/null) || exit 1;'
    ' granted=$(zfs allow "$dataset" 2>/dev/null) || exit 1;'
    ' granted=$(printf "%s\\n" "$granted" | grep -v "^---- ");'
    ' case "$granted" in *@*) exit 1;; esac;'
    " for permission in snapshot destroy mount; do"
    ' printf "%s\\n" "$granted" | grep -qw "$permission" || exit 0;'
    " done;"
    " exit 1"
)


def format_snapshot_name(now: datetime, *, macos_local: bool = False) -> str:
    """
    Format a UTC timestamp as a snapshot directory name.

    Standard form uses colons (``2026-03-06T14:30:00.000Z``).
    When *macos_local* is True, colons are replaced with hyphens
    because APFS/HFS+ forbids colons in filenames.

    Raises :class:`ValueError` when *now* is naive or not at UTC: its name
    would lack the ``Z`` that :func:`parse_snapshot_name` requires, and the
    snapshot would be invisible to pruning and orphan cleanup.
    """
    if now.utcoffset() != timedelta(0):
        msg = f"snapshot time must be UTC-aware, got {now.isoformat()}"
        raise ValueError(msg)
    ts = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return ts.replace(":", "-") if macos_local else ts


#: The two snapshot name forms nbkp writes, matched in full: colons
#: (``2026-03-06T14:30:00.000Z``) or, on macOS local volumes, hyphens
#: (``2026-03-06T14-30-00.000Z``).  The generated shell script filters
#: listings with the same pattern (``nbkp_snapshot_names``).
_SNAPSHOT_NAME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"T([0-9]{2})([:-])([0-9]{2})\5([0-9]{2})\.([0-9]{3})Z",
)


class InvalidSnapshotNameError(ValueError):
    """*name* is not a snapshot directory name nbkp creates."""

    def __init__(self, name: str) -> None:
        """Build the error from the rejected *name*."""
        super().__init__(f"not a snapshot name: {name!r}")
        self.name = name


def parse_snapshot_name(name: str) -> datetime:
    """
    Parse a snapshot directory name back to an aware UTC datetime.

    Only the exact forms :func:`format_snapshot_name` produces are
    accepted; anything else (``2026-01-01T00``, a naive timestamp, an
    offset other than ``Z``) raises :class:`InvalidSnapshotNameError`, a
    :class:`ValueError`, so a directory
    nbkp did not create is never mistaken for a snapshot.
    """
    match = _SNAPSHOT_NAME.fullmatch(name)
    if match is None:
        raise InvalidSnapshotNameError(name)
    year, month, day, hour, _, minute, second, millis = match.groups()
    try:
        return datetime(
            int(year),
            int(month),
            int(day),
            int(hour),
            int(minute),
            int(second),
            int(millis) * 1000,
            tzinfo=UTC,
        )
    except ValueError as e:
        # A well-formed name naming a date that does not exist (month 13).
        raise InvalidSnapshotNameError(name) from e


class Snapshot(BaseModel):
    """A point-in-time snapshot identified by its filesystem directory name."""

    model_config = ConfigDict(frozen=True)

    name: str
    """Filesystem folder name (e.g. ``2026-03-06T14:30:00.000Z`` or
    ``2026-03-06T14-30-00.000Z`` on macOS local volumes)."""
    timestamp: datetime
    """Parsed UTC datetime."""

    @staticmethod
    def create(now: datetime, *, macos_local: bool = False) -> Snapshot:
        """
        Create a Snapshot from a UTC timestamp.

        Its timestamp is the one its name holds, truncated to the
        millisecond, so it equals the timestamp of the same snapshot listed
        back from disk.
        """
        return Snapshot.from_name(format_snapshot_name(now, macos_local=macos_local))

    @staticmethod
    def from_name(name: str) -> Snapshot:
        """Parse a bare snapshot directory name into a Snapshot."""
        return Snapshot(name=name, timestamp=parse_snapshot_name(name))

    @staticmethod
    def from_path(path: str) -> Snapshot:
        """
        Parse the last component of a snapshot *path* into a Snapshot.

        Raises :class:`InvalidSnapshotNameError` when it is not a snapshot name.
        """
        return Snapshot.from_name(path.rsplit("/", 1)[-1])

    @staticmethod
    def from_latest_target(target: str) -> Snapshot:
        """
        Return the snapshot a ``latest`` symlink *target* designates.

        Only ``snapshots/<name>``, as nbkp writes it, qualifies: a hand-edited
        target whose last component merely looks like a timestamp
        (``../other/snapshots/<name>``) would make downstream syncs read
        another tree, and pruning or orphan cleanup key off a snapshot that
        is not this endpoint's.  Anything else raises :class:`ValueError`.
        """
        snapshot = Snapshot.from_path(target)
        if target != f"{SNAPSHOTS_DIR}/{snapshot.name}":
            msg = f"not a target under {SNAPSHOTS_DIR}/: {target!r}"
            raise ValueError(msg)
        return snapshot


def _parse_snapshot_name(name: str) -> Snapshot | None:
    try:
        return Snapshot.from_name(name)
    except ValueError:
        return None


def parse_snapshot_listing(stdout: str) -> list[Snapshot]:
    """
    Parse ``ls`` output into snapshots sorted oldest-first.

    Entries that are not snapshot timestamps (``lost+found`` at the root
    of a dedicated filesystem, ``.DS_Store``, a stray file an operator
    left behind) are ignored rather than treated as errors: nbkp never
    created them, so it neither counts nor prunes them.  The generated
    shell script filters the same way (``nbkp_snapshot_names``).

    Sorted by time, not by name: a destination written from both Linux
    (``10:15``) and macOS (``10-30``) holds both name forms, and ``:``
    sorts after ``-``, so name order would put the older one last.
    """
    snapshots = [
        snapshot
        for line in stdout.splitlines()
        for snapshot in [_parse_snapshot_name(line.strip())]
        if snapshot is not None
    ]
    return sorted(snapshots, key=lambda s: (s.timestamp, s.name))
