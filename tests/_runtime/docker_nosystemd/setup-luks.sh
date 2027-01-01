#!/bin/bash
# Set up a LUKS-encrypted file-backed btrfs volume for testing.
#
# Idempotent: exits immediately if LUKS was already set up
# (checks /srv/luks-available marker).
#
# Requires: cryptsetup, dm-crypt kernel module, privileged container.
# Called by the docker-nosystemd runtime, over SSH.
set -e

if [ -f /srv/luks-available ] && [ "$(cat /srv/luks-available)" = "1" ]; then
    exit 0
fi

# Fail loudly, with the reason on stderr: the fixtures fail the tests with it, where a
# skip would pass a run that tested no encryption.
trap 'echo "setup-luks.sh:$LINENO: failed: $BASH_COMMAND" >&2; exit 1' ERR

BTRFS_ENCRYPTED_PATH="${NBKP_BTRFS_ENCRYPTED_PATH:-/srv/btrfs-encrypted-backups}"
LUKS_PASSPHRASE="${NBKP_LUKS_PASSPHRASE:-test-passphrase}"
# The per-worker mapper name, from the file entrypoint.sh wrote when sudo
# stripped the environment.
# See "Parallel test execution" in docs/guidelines/testing.md.
LUKS_MAPPER="${NBKP_LUKS_MAPPER_NAME:-$(cat /srv/luks-mapper-name 2>/dev/null || echo test-encrypted)}"

# Close only this worker's mapper, left by an earlier run, never every luks-*
# one: the dm table is shared with live sibling containers.
cryptsetup close "$LUKS_MAPPER" 2>/dev/null || true

# plug_in <image>: print its device
plug_in() {
    losetup --find --show "$1"
    udevadm settle
}

# show_to_udev <device>...: have udev read what they were formatted with, one by one
#
# udev misses a change made while it handles the device, and never makes the by-uuid link.
# Settling before formatting is not enough: under load, an event can still come after it.
show_to_udev() {
    local device
    for device in "$@"; do udevadm trigger --settle "$device"; done
}

# The container knows its own disks by its hostname: see own-device.sh.
LUKS_IMG="${BTRFS_ENCRYPTED_PATH}-$(hostname).img"
truncate -s 128M "$LUKS_IMG"
LOOP_DEV=$(plug_in "$LUKS_IMG")
echo -n "$LUKS_PASSPHRASE" | cryptsetup luksFormat \
    --batch-mode --pbkdf pbkdf2 --pbkdf-force-iterations 1000 "$LOOP_DEV" -
LUKS_UUID=$(cryptsetup luksUUID "$LOOP_DEV")

# Open LUKS under the transient per-worker name, format as btrfs,
# set ownership, close — nbkp re-opens later via udisks (as
# luks-<uuid>).
echo -n "$LUKS_PASSPHRASE" | cryptsetup open \
    --type luks "$LOOP_DEV" "$LUKS_MAPPER" -
FMT_DEV=/dev/mapper/$LUKS_MAPPER
mkfs.btrfs -f "$FMT_DEV"

mkdir -p "$BTRFS_ENCRYPTED_PATH"
mount -o user_subvol_rm_allowed "$FMT_DEV" "$BTRFS_ENCRYPTED_PATH"
chown testuser:testuser "$BTRFS_ENCRYPTED_PATH"
umount "$BTRFS_ENCRYPTED_PATH"
cryptsetup close "$LUKS_MAPPER"
show_to_udev "$LOOP_DEV"

# Add an fstab entry so udisks mounts the volume at the fixed path. udisks
# names the device it unlocks `luks-<uuid>` (lowercase, no crypttab), so the
# entry names that.
#
# `users` departs from the entry nbkp recommends on purpose, so that udisksd
# does not abort mid-call (see "Known gaps" in docs/guidelines/testing.md).
LUKS_UUID_LC=$(echo "$LUKS_UUID" | tr '[:upper:]' '[:lower:]')
echo "/dev/mapper/luks-${LUKS_UUID_LC} $BTRFS_ENCRYPTED_PATH btrfs user_subvol_rm_allowed,noauto,nofail,x-udisks-auth,users 0 0" \
    >> /etc/fstab

# Save metadata for tests to read via SSH
echo "$LUKS_UUID" > /srv/luks-uuid

# udisks creates its object for the device asynchronously, and a test unlocking before that
# fails with "Error looking up object for device".
/wait-for-udisks.sh "/dev/disk/by-uuid/$LUKS_UUID"

# Install the polkit rule that grants testuser the udisks actions
# nbkp needs over SSH (inactive session) — this mirrors what
# `nbkp hosts setup --user testuser` generates.  udisks is
# polkit-only: no sudoers entry is required for the mount path.
mkdir -p /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/50-nbkp.rules <<'POLKIT'
// Installed by nbkp test container (mirrors `nbkp hosts setup`)
var nbkpActions = [
    "org.freedesktop.udisks2.filesystem-mount",
    "org.freedesktop.udisks2.filesystem-mount-system",
    "org.freedesktop.udisks2.filesystem-mount-other-seat",
    "org.freedesktop.udisks2.filesystem-fstab",
    "org.freedesktop.udisks2.filesystem-unmount-others",
    "org.freedesktop.udisks2.encrypted-unlock",
    "org.freedesktop.udisks2.encrypted-unlock-system",
    "org.freedesktop.udisks2.encrypted-lock-others",
    "org.freedesktop.udisks2.loop-setup",
    "org.freedesktop.udisks2.loop-delete-others"
];
polkit.addRule(function(action, subject) {
    if (subject.user == "testuser" &&
        nbkpActions.indexOf(action.id) > -1) {
        return polkit.Result.YES;
    }
});
POLKIT
chmod 644 /etc/polkit-1/rules.d/50-nbkp.rules

# Plain unencrypted ext4 volume, for the udisks unencrypted-mount test.
# Exercises the non-LUKS udisks path: device_uuid is the filesystem
# UUID and nbkp mounts it directly (no unlock).
UNENC_PATH="/srv/unencrypted-backups"
UNENC_IMG="${UNENC_PATH}-$(hostname).img"
truncate -s 64M "$UNENC_IMG"
UNENC_LOOP=$(plug_in "$UNENC_IMG")
mkfs.ext4 -q "$UNENC_LOOP"
UNENC_UUID=$(blkid -s UUID -o value "$UNENC_LOOP")
mkdir -p "$UNENC_PATH"
mount "$UNENC_LOOP" "$UNENC_PATH"
chown testuser:testuser "$UNENC_PATH"
umount "$UNENC_PATH"
show_to_udev "$UNENC_LOOP"
# `users`: see the encrypted volume's fstab entry above.
echo "UUID=${UNENC_UUID} $UNENC_PATH ext4 noauto,nofail,x-udisks-auth,users 0 0" \
    >> /etc/fstab
echo "$UNENC_UUID" > /srv/unencrypted-uuid

# Plain btrfs volume on two devices.  The kernel reports it mounted by
# the first one, while the by-uuid link goes to the last one udev
# processed, so the second is triggered last: nbkp has to find the
# mount although the link names the other device.
MULTI_PATH="/srv/multi-device-backups"
MULTI_IMG="$MULTI_PATH-$(hostname)"
truncate -s 256M "$MULTI_IMG-1.img" "$MULTI_IMG-2.img"
MULTI_1=$(plug_in "$MULTI_IMG-1.img")
MULTI_2=$(plug_in "$MULTI_IMG-2.img")
mkfs.btrfs -q -f -d raid1 -m raid1 "$MULTI_1" "$MULTI_2"
MULTI_UUID=$(blkid -s UUID -o value "$MULTI_1")
mkdir -p "$MULTI_PATH"
mount "$MULTI_1" "$MULTI_PATH"
chown testuser:testuser "$MULTI_PATH"
umount "$MULTI_PATH"
# `users`: see the encrypted volume's fstab entry above.
echo "UUID=${MULTI_UUID} $MULTI_PATH btrfs noauto,nofail,x-udisks-auth,users 0 0" \
    >> /etc/fstab
show_to_udev "$MULTI_1" "$MULTI_2"
/wait-for-udisks.sh "$MULTI_1"
/wait-for-udisks.sh "$MULTI_2"
echo "$MULTI_UUID" > /srv/multi-device-uuid

# A LUKS-encrypted disk image that is left detached, for nbkp to attach.
IMAGE="/srv/encrypted-image-$(hostname).img"
truncate -s 32M "$IMAGE"
IMAGE_LOOP=$(plug_in "$IMAGE")
echo -n "$LUKS_PASSPHRASE" | cryptsetup luksFormat \
    --batch-mode --pbkdf pbkdf2 --pbkdf-force-iterations 1000 "$IMAGE_LOOP" -
echo -n "$LUKS_PASSPHRASE" | cryptsetup open --type luks "$IMAGE_LOOP" "$LUKS_MAPPER" -
mkfs.ext4 -q -E "root_owner=$(id -u testuser):$(id -g testuser)" "$FMT_DEV"
cryptsetup close "$LUKS_MAPPER"
losetup --detach "$IMAGE_LOOP"
mv "$IMAGE" /srv/encrypted-image.img
cryptsetup luksUUID /srv/encrypted-image.img > /srv/encrypted-image-uuid

echo 1 > /srv/luks-available
