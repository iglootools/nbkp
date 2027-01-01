#!/bin/bash
set -e

if [ -n "$NBKP_AUTHORIZED_KEY" ]; then
    echo "$NBKP_AUTHORIZED_KEY" > /home/testuser/.ssh/authorized_keys
    chmod 600 /home/testuser/.ssh/authorized_keys
    chown testuser:testuser /home/testuser/.ssh/authorized_keys
fi

if [ -z "$NBKP_BASTION_ONLY" ]; then
    # udev must run before the first disk is attached, to name it, and before udisksd,
    # which learns from it about the disks.
    /usr/lib/systemd/systemd-udevd --daemon

    # Constants — passed via environment from Python test fixtures to avoid hardcoding
    # values here.
    BACKUP_PATH="${NBKP_BACKUP_PATH:-/srv/backups}"
    BTRFS_PATH="${NBKP_BTRFS_PATH:-/srv/btrfs-backups}"

    # Persist the per-worker LUKS mapper name for setup-luks.sh, which runs
    # through sudo over SSH and so never sees this environment.
    # See "Parallel test execution" in docs/guidelines/testing.md.
    mkdir -p /srv
    echo "${NBKP_LUKS_MAPPER_NAME:-test-encrypted}" > /srv/luks-mapper-name

    # Detach only the loops of removed containers, never all of them: the loop
    # pool is shared with live sibling containers.
    # See "Parallel test execution" in docs/guidelines/testing.md.
    losetup -ln -O NAME,BACK-FILE 2>/dev/null \
        | awk '/\(deleted\)/ {print $1}' \
        | while read -r dev; do losetup -d "$dev" 2>/dev/null || true; done

    # Create loop nodes up front: no udev creates them in this /dev.
    # See "Parallel test execution" in docs/guidelines/testing.md.
    for n in $(seq 0 255); do
        [ -e "/dev/loop$n" ] || mknod "/dev/loop$n" b 7 "$n" 2>/dev/null || true
    done

    # The container knows its own disks by its hostname: see own-device.sh.
    BTRFS_IMG="${BTRFS_PATH}-$(hostname).img"
    truncate -s 256M "$BTRFS_IMG"
    mkfs.btrfs -f "$BTRFS_IMG"
    mkdir -p "$BTRFS_PATH"
    # `-o loop`, not an explicit losetup, so the loop is freed when the container
    # stops.
    # See "Parallel test execution" in docs/guidelines/testing.md.
    # commit=1: btrfs frees the space of deleted snapshots at its next commit, which is
    # every 30 s by default, and the volume is small.
    mount -o loop,user_subvol_rm_allowed,commit=1 "$BTRFS_IMG" "$BTRFS_PATH"

    # mkfs.xfs refuses anything smaller than 300M. The files are sparse.
    make_xfs() {
        local image
        image="$1-$(hostname).img"
        truncate -s 320M "$image"
        mkfs.xfs -q -f -m "reflink=$2" "$image"
        mkdir -p "$1"
        mount -o loop "$image" "$1"
        chown testuser:testuser "$1"
    }
    make_xfs "${NBKP_XFS_PATH:-/srv/xfs-backups}" 1
    make_xfs "${NBKP_XFS_NO_REFLINK_PATH:-/srv/xfs-no-reflink}" 0

    # windows_names: as udisks mounts NTFS. permissions: keeps its root testuser's.
    NTFS_PATH="${NBKP_NTFS_PATH:-/srv/ntfs-backups}"
    NTFS_IMG="${NTFS_PATH}-$(hostname).img"
    truncate -s 64M "$NTFS_IMG"
    mkfs.ntfs --quick --quiet --force "$NTFS_IMG"
    mkdir -p "$NTFS_PATH"
    mount -t ntfs-3g -o loop,windows_names,permissions "$NTFS_IMG" "$NTFS_PATH"
    chown testuser:testuser "$NTFS_PATH"

    mkdir -p "$BACKUP_PATH"
    chown -R testuser:testuser "$BACKUP_PATH"
    chown -R testuser:testuser "$BTRFS_PATH"

    # Until setup-luks.sh says otherwise, which the runtime runs over SSH.
    echo "0" > /srv/luks-available

    # nbkp mounts drives with udisksctl, which talks to udisksd over the system D-Bus and
    # is authorized by polkitd. This image has no systemd to start them.
    mkdir -p /run/dbus
    dbus-daemon --system --fork
    udevadm settle
    /usr/lib/polkit-1/polkitd --no-debug &
    # What `nbkp hosts setup` writes, for a btrfs drive without an fstab entry.
    printf '%s\n' '[defaults]' btrfs_allow=user_subvol_rm_allowed \
        btrfs_defaults=user_subvol_rm_allowed >/etc/udisks2/mount_options.conf
    /usr/libexec/udisks2/udisksd &
fi

ssh-keygen -A

# The test fixtures wait for this line in the container log (testcontainers'
# LogMessageWaitStrategy) before they connect.
echo "Server listening"
exec /usr/sbin/sshd -D -e
