"""
Constants for the Docker test containers, their paths and LUKS setup.

Separated from ``docker.py`` so that modules without the optional
``docker`` pip package can import path constants without pulling in
heavy dependencies.
"""

from pathlib import Path

DOCKER_DIR = Path(__file__).resolve().parent / "dockerbuild"
"""What sets up a storage host: the Docker image, and the scripts for any machine."""

REMOTE_BACKUP_PATH = "/srv/backups"
REMOTE_BTRFS_PATH = "/srv/btrfs-backups"
REMOTE_BTRFS_ENCRYPTED_PATH = "/srv/btrfs-encrypted-backups"
REMOTE_XFS_PATH = "/srv/xfs-backups"
# Formatted without reflinks, as XFS was by default before xfsprogs 5.1.
REMOTE_XFS_NO_REFLINK_PATH = "/srv/xfs-no-reflink"
# NTFS mounted as udisks does, which refuses the names of snapshots.
REMOTE_NTFS_PATH = "/srv/ntfs-backups"
# Plain (unencrypted) ext4 volume for the udisks unencrypted-mount test.
REMOTE_UNENCRYPTED_PATH = "/srv/unencrypted-backups"
# Plain btrfs volume on two devices, for the udisks multi-device test.
REMOTE_MULTI_DEVICE_PATH = "/srv/multi-device-backups"

# Folders that stand for drives, where nothing may be mounted.
REMOTE_DRIVES_PATH = "/srv/drives"
# Where the folder of a drive is while the drive is unplugged.
REMOTE_UNPLUGGED_PATH = "/srv/unplugged"

LUKS_PASSPHRASE = "test-passphrase"  # noqa: S105 -- the throwaway test and demo LUKS passphrase

# The same, since the demo's credential-command prints one secret whatever it is asked.
DATABASE_PASSWORD = LUKS_PASSPHRASE
# The same, for the demo's restic repository.
RESTIC_PASSWORD = LUKS_PASSPHRASE
# The same, for its Borg repository.
BORG_PASSWORD = LUKS_PASSPHRASE
# The same, for what the demo's forge has.
FORGEJO_PASSWORD = LUKS_PASSPHRASE
# Long enough for an S3 server to take it. It is in rclone's configuration.
S3_SECRET_KEY = "demo-secret-key"  # noqa: S105 -- of the throwaway S3 server

FORGEJO_PORT = 3000
"""Where Forgejo answers in the storage container, which publishes it on loopback."""

STORAGE_CONTAINER_NAME = "nbkp-demo"
BASTION_CONTAINER_NAME = "nbkp-demo-bastion"
NETWORK_NAME = "nbkp-demo-net"

# To run in the storage container before it is removed.
DETACH_DRIVES = ["bash", "/detach-drives.sh"]
# To run in the storage container with the name of one of its throwaway disks, as root.
PLUG_IN_DRIVE = ["/throwaway-disk.sh", "attach"]
