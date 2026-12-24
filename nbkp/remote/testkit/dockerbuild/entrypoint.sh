#!/bin/bash
set -e

if [ -f /mnt/ssh-authorized-keys ]; then
    cp /mnt/ssh-authorized-keys /home/testuser/.ssh/authorized_keys
    chmod 600 /home/testuser/.ssh/authorized_keys
    chown testuser:testuser /home/testuser/.ssh/authorized_keys
fi

if [ -z "$NBKP_BASTION_ONLY" ]; then
    # Constants — passed via environment from Python test fixtures
    # and the demo CLI to avoid hardcoding values here.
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

    BTRFS_IMG="${BTRFS_PATH}.img"
    truncate -s 256M "$BTRFS_IMG"
    mkfs.btrfs -f "$BTRFS_IMG"
    mkdir -p "$BTRFS_PATH"
    # `-o loop`, not an explicit losetup, so the loop is freed when the container
    # stops.
    # See "Parallel test execution" in docs/guidelines/testing.md.
    mount -o loop -o user_subvol_rm_allowed "$BTRFS_IMG" "$BTRFS_PATH"

    # mkfs.xfs refuses anything smaller than 300M. The files are sparse.
    make_xfs() {
        truncate -s 320M "$1.img"
        mkfs.xfs -q -f -m "reflink=$2" "$1.img"
        mkdir -p "$1"
        mount -o loop "$1.img" "$1"
        chown testuser:testuser "$1"
    }
    make_xfs "${NBKP_XFS_PATH:-/srv/xfs-backups}" 1
    make_xfs "${NBKP_XFS_NO_REFLINK_PATH:-/srv/xfs-no-reflink}" 0

    mkdir -p "$BACKUP_PATH"
    chown -R testuser:testuser "$BACKUP_PATH"
    chown -R testuser:testuser "$BTRFS_PATH"

    # The LUKS-encrypted volume is disabled by default to speed up container startup (~5-10s).
    # Tests that need LUKS trigger setup lazily via SSH
    # (calling /setup-luks.sh), or set NBKP_LUKS_ENABLED=1 to
    # run it at startup.
    LUKS_ENABLED="${NBKP_LUKS_ENABLED:-0}"
    if [ "$LUKS_ENABLED" = "1" ]; then
        /setup-luks.sh
    else
        echo "0" > /srv/luks-available
    fi
fi

# nbkp drives mount management through udisksctl, which talks to udisksd
# over the system D-Bus and is authorized by polkitd.  This image has no
# systemd, so start the three daemons directly.  Best-effort: guarded with
# `|| true` so a container without /dev/disk access still boots for the
# non-mount tests.
mkdir -p /run/dbus
dbus-daemon --system --fork 2>/dev/null || true
# udev must run *before* udisksd so udisks can enumerate block devices over
# netlink (udisks's D-Bus object tree is otherwise empty and unlock/mount
# fail with "object not found").
for ud in /lib/systemd/systemd-udevd /usr/lib/systemd/systemd-udevd; do
    [ -x "$ud" ] && { "$ud" --daemon 2>/dev/null && break; }
done
# Trigger only this container's own loop device, which it attached before its
# udevd started; a global trigger made other containers' by-uuid links vanish.
# See "Parallel test execution" in docs/guidelines/testing.md.
if [ -n "${BTRFS_IMG:-}" ]; then
    for dev in $(losetup -j "$BTRFS_IMG" -O NAME -n 2>/dev/null); do
        udevadm trigger "$dev" 2>/dev/null || true
    done
fi
udevadm settle 2>/dev/null || true
# polkitd / udisksd live under /usr/lib or /usr/libexec depending on distro.
for p in /usr/lib/polkit-1/polkitd /usr/libexec/polkit-1/polkitd; do
    [ -x "$p" ] && { "$p" --no-debug & break; }
done
for u in /usr/libexec/udisks2/udisksd /usr/lib/udisks2/udisksd; do
    [ -x "$u" ] && { "$u" & break; }
done

# udisksd enumerates block devices asynchronously after it starts, and the test harness only
# waits for sshd, so a test that unlocks early would reach udisks before it has an object for
# the LUKS device: the intermittent unlock failures in TestLuksLifecycle and
# TestDiscoverCleartextDevice. setup-luks.sh waits the same way when LUKS is set up lazily.
if [ -f /srv/luks-uuid ]; then
    /wait-for-udisks.sh "/dev/disk/by-uuid/$(cat /srv/luks-uuid)"
fi

ssh-keygen -A

# The test fixtures wait for this line in the container log (testcontainers'
# LogMessageWaitStrategy) before they connect.
echo "Server listening"
exec /usr/sbin/sshd -D -e
