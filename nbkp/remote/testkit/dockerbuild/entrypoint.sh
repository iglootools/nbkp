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

    # Persist the LUKS mapper name for setup-luks.sh. That script is
    # invoked later via `sudo` over SSH, where the container's
    # environment is NOT available: sudo strips it, and SSH sessions do
    # not inherit PID 1's environment. The mapper name is per-worker
    # unique (so concurrent privileged containers don't collide on the
    # shared /dev/mapper namespace), so it must be threaded through this
    # file rather than relying on the env reaching setup-luks.
    mkdir -p /srv
    echo "${NBKP_LUKS_MAPPER_NAME:-test-encrypted}" > /srv/luks-mapper-name

    # Detach ONLY stale loop devices left behind by previously-removed
    # containers. We must NOT run a global `losetup -D`: Docker Desktop
    # shares the kernel (and loop-device pool) across all containers, so
    # detaching every loop would yank the backing devices out from under
    # sibling containers running concurrently (e.g. under pytest-xdist).
    # A removed container's overlay filesystem is gone, so its loop's
    # backing file shows as "(deleted)"; live siblings back existing
    # files. Detaching only the deleted-backing loops reclaims the pool
    # without touching any live container, and self-heals leaks.
    losetup -ln -O NAME,BACK-FILE 2>/dev/null \
        | awk '/\(deleted\)/ {print $1}' \
        | while read -r dev; do losetup -d "$dev" 2>/dev/null || true; done

    # Pre-create a generous pool of loop-device nodes. The loop driver's
    # device pool is shared across all containers on the host VM kernel,
    # but Docker only pre-populates /dev/loop0..14 in each container's
    # private /dev, and there is no udev inside the container to create
    # nodes on demand. Under pytest-xdist, N concurrent containers each
    # need their own loop device(s); once the global pool exhausts the
    # pre-created nodes, losetup allocates a higher number (e.g. loop15)
    # whose /dev node does not exist -> "device node is lost". Creating
    # the nodes up front lets losetup --find allocate freely: opening a
    # node auto-instantiates the kernel device for that minor. The pool
    # is sized well above any realistic concurrency (each worker uses a
    # handful of loops) so that even leaked loops accumulated across many
    # local runs cannot exhaust the addressable node range before the
    # stale-loop cleanup above reclaims them. mknod is essentially free.
    for n in $(seq 0 255); do
        [ -e "/dev/loop$n" ] || mknod "/dev/loop$n" b 7 "$n" 2>/dev/null || true
    done

    BTRFS_IMG="${BTRFS_PATH}.img"
    truncate -s 256M "$BTRFS_IMG"
    mkfs.btrfs -f "$BTRFS_IMG"
    mkdir -p "$BTRFS_PATH"
    # Use mount's implicit `-o loop` rather than an explicit
    # `losetup --find` + `mount <dev>`: `mount -o loop` sets the loop
    # device's LO_FLAGS_AUTOCLEAR flag, so the device is automatically
    # detached when the filesystem is unmounted (i.e. when this container
    # stops). An explicit losetup does NOT set autoclear, which leaks one
    # loop device per container run on the shared VM kernel and, across
    # many pytest-xdist runs, eventually exhausts the global pool. The
    # pre-created node pool above gives the implicit allocator enough
    # free nodes to avoid contention at high concurrency.
    mount -o loop -o user_subvol_rm_allowed "$BTRFS_IMG" "$BTRFS_PATH"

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
# Trigger only this container's own loop device, which it attached before its udevd
# started. /dev and /run/udev are shared with every test container, each running its
# own udevd, and every udevd receives every kernel event, so the others' devices need
# no trigger from here. A global `udevadm trigger` queued an event for every device
# on the VM in every running udevd, each carrying the device's disk sequence at that
# moment. A udevd that reached one after another container had reattached that loop
# minor probed the new device under the old sequence, found nothing, and removed its
# /dev/disk/by-uuid link: the intermittent DEVICE_NOT_PRESENT in the LUKS tests.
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
