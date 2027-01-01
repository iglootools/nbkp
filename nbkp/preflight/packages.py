"""The packages that bring the programs a host needs to run its syncs."""

from collections.abc import Mapping
from dataclasses import dataclass

from nbkp.config import Config, VolumeSlug
from nbkp.hosts import BackupTools
from nbkp.preflight.needs import optional_programs_on, programs_on, tool_needs_on
from nbkp.syncengine.git.repositories import LFS_PROGRAM


@dataclass(frozen=True)
class _Package:
    """The name of a package, on the distributions with apt and those with dnf."""

    apt: str
    dnf: str


_POSTGRESQL = _Package("postgresql-client", "postgresql")
# With the programs of MySQL too, whose own package conflicts with this one.
_MARIADB = _Package("mariadb-client", "mariadb")

# Tried on Debian 13, Ubuntu 26.04 and Fedora 44. Not zfs, which each has its own way
# to install: Debian in contrib, and Fedora not at all.
_PACKAGES: Mapping[str, _Package] = {
    "btrfs": _Package("btrfs-progs", "btrfs-progs"),
    "fscrypt": _Package("fscrypt", "fscrypt"),
    "fusermount3": _Package("fuse3", "fuse3"),
    "git": _Package("git", "git"),
    LFS_PROGRAM: _Package("git-lfs", "git-lfs"),
    "gocryptfs": _Package("gocryptfs", "gocryptfs"),
    "mariadb": _MARIADB,
    "mariadb-dump": _MARIADB,
    "mysql": _MARIADB,
    "mysqldump": _MARIADB,
    "pg_dump": _POSTGRESQL,
    "pg_dumpall": _POSTGRESQL,
    "pg_isready": _POSTGRESQL,
    "psql": _POSTGRESQL,
    "rclone": _Package("rclone", "rclone"),
    "restic": _Package("restic", "restic"),
    "rsync": _Package("rsync", "rsync"),
    "sqlite3": _Package("sqlite3", "sqlite"),
    "ssh": _Package("openssh-client", "openssh-clients"),
}


def has_package(program: str) -> bool:
    """Return whether nbkp knows a package that brings *program*."""
    return program in _PACKAGES


def backup_tools_on(config: Config, volumes: list[VolumeSlug]) -> BackupTools:
    """Return what the syncs and encrypted folders of *volumes* need on their host."""
    needs = tool_needs_on(config, volumes, config.syncs)
    programs = dict.fromkeys(
        [
            *(["rsync"] if needs.has_rsync_syncs else []),
            *(
                ["gocryptfs", "fusermount3"]
                if "gocryptfs" in needs.mount_engines
                else []
            ),
            *(["fscrypt"] if "fscrypt" in needs.mount_engines else []),
            *(name for name in ("btrfs", "zfs") if name in needs.snapshot_engines),
            *programs_on(config, volumes, config.syncs),
            *optional_programs_on(config, volumes, config.syncs),
        ],
    )
    packages = dict.fromkeys(_PACKAGES[p] for p in programs if p in _PACKAGES)
    return BackupTools(
        apt=tuple(package.apt for package in packages),
        dnf=tuple(package.dnf for package in packages),
        unpackaged=tuple(p for p in programs if p not in _PACKAGES),
    )
