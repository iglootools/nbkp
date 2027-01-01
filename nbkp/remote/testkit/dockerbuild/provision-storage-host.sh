#!/usr/bin/env bash
# Make a Debian or Ubuntu machine the storage host of the demo, and of the machine and
# docker-systemd test runtimes.
# Runs as root, any number of times: provision-storage-host.sh <authorized key>
#
# It sets the machine up as docs/usage.md tells users to, with disk images in place of
# drives. Keep it free of workarounds: they belong to docker-nosystemd. One that turns
# out to be needed here too is listed in docs/test-runtimes.md.
set -euo pipefail

authorized_key="$1"
# In a container, its hostname is in the path: see own-device.sh.
images="${NBKP_IMAGES:-/var/lib/nbkp-test}"
mapper="${NBKP_MAPPER:-nbkp-provision}"
passphrase=test-passphrase # LUKS_PASSPHRASE in nbkp/remote/testkit/constants.py

packages=(
    btrfs-progs cryptsetup e2fsprogs exfatprogs fscrypt fuse3 gdisk git git-lfs gocryptfs
    ntfs-3g polkitd rsync udisks2 udisks2-btrfs xfsprogs
)
# NBKP_SERVICES=no where nothing backs up a database, or uses rclone or restic.
[ "${NBKP_SERVICES:-yes}" = yes ] && packages+=(mariadb-server postgresql rclone restic sqlite3)
# NBKP_ZFS=no where the kernel has no ZFS module.
[ "${NBKP_ZFS:-yes}" = yes ] && packages+=(zfsutils-linux)
# Not on a machine that has them: one that was stopped may have no DNS for minutes after it
# starts again, and apt waits for it.
if [ "${NBKP_PACKAGES:-}" != installed ] && ! dpkg --status "${packages[@]}" >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q
    # First: installed together with it, udisks2 starts before polkitd has its user, and then
    # authorizes nobody until it restarts.
    apt-get install -qy --no-install-recommends polkitd
    apt-get install -qy --no-install-recommends "${packages[@]}"
    if [ "${NBKP_ZFS:-yes}" = yes ]; then
        # The ZFS package adds the udev rule that opens /dev/zfs to every user, then loads
        # the module. udev can handle the device before it has read the rule, and /dev/zfs
        # then stays root's.
        udevadm control --reload
        udevadm trigger --settle /dev/zfs
    fi
fi

# Ubuntu 26.04 confines mariadbd to the directories of its package. The tests start one of
# their own, as testuser, on a directory of their own. The profile is there even where the
# kernel has no AppArmor to enforce it.
profile=/etc/apparmor.d/mariadbd
if [ -d /sys/kernel/security/apparmor ] && [ -e "$profile" ] &&
    [ ! -e /etc/apparmor.d/disable/mariadbd ]; then
    ln -s "$profile" /etc/apparmor.d/disable/
    apparmor_parser --remove "$profile"
fi

id testuser >/dev/null 2>&1 || useradd -m -s /bin/bash testuser
install -d -m 700 -o testuser -g testuser /home/testuser/.ssh
# Not `install /dev/stdin`: the one of Ubuntu 26.04 fails when the file exists already.
echo "$authorized_key" >/home/testuser/.ssh/authorized_keys
chown testuser:testuser /home/testuser/.ssh/authorized_keys
chmod 600 /home/testuser/.ssh/authorized_keys
# What the ZFS suite runs as root to create its pool. nbkp itself never calls sudo.
echo "testuser ALL=(root) NOPASSWD: /usr/sbin/zpool, /usr/sbin/zfs, /usr/bin/chown, /usr/bin/chmod" \
    >/etc/sudoers.d/nbkp-zfs-tests
# The drives that tests create and pull out. Whoever provisions the machine copies the
# scripts there.
echo "testuser ALL=(root) NOPASSWD: /breakable-volume.sh, /throwaway-disk.sh" \
    >/etc/sudoers.d/nbkp-breakable-volume
grep -q backup-server /etc/hosts || echo "127.0.0.1 backup-server" >>/etc/hosts

# As `nbkp hosts setup` does. udisks reads them when it starts: the first one's options,
# for a btrfs drive without an fstab entry, and whether the second one exists.
if [ ! -e /etc/udisks2/tcrypt.conf ] || [ ! -e /etc/udisks2/mount_options.conf ]; then
    printf '%s\n' '[defaults]' btrfs_allow=user_subvol_rm_allowed \
        btrfs_defaults=user_subvol_rm_allowed >/etc/udisks2/mount_options.conf
    touch /etc/udisks2/tcrypt.conf
    systemctl try-restart udisks2
fi

mkdir -p "$images"
install -d -o testuser -g testuser /srv/backups

# fstab_entry <device> <path> <type> <options>
fstab_entry() {
    mkdir -p "$2"
    grep -q " $2 " /etc/fstab || echo "$1 $2 $3 $4 0 0" >>/etc/fstab
}

# mounted_image <name> <size> <type> <options> <mkfs command...>: always mounted, by fstab
mounted_image() {
    local image="$images/$1.img" path="/srv/$1"
    if [ ! -e "$image" ]; then
        truncate -s "$2" "$image"
        "${@:5}" "$image"
    fi
    fstab_entry "$image" "$path" "$3" "$4"
    mountpoint -q "$path" || mount "$path"
    chown testuser:testuser "$path"
}
# commit=1: btrfs frees the space of deleted snapshots at its next commit, every 30 s by
# default, and the volume is small.
mounted_image btrfs-backups 256M btrfs loop,user_subvol_rm_allowed,commit=1 mkfs.btrfs -q
mounted_image xfs-backups 320M xfs loop mkfs.xfs -q -m reflink=1
mounted_image xfs-no-reflink 320M xfs loop mkfs.xfs -q -m reflink=0
# windows_names: as udisks mounts NTFS. permissions: keeps its root testuser's.
mounted_image ntfs-backups 64M ntfs-3g loop,windows_names,permissions mkfs.ntfs --quick --quiet --force

# The demo without encryption needs no drive, and then works where the kernel has no dm-crypt.
[ "${NBKP_DRIVES:-yes}" = yes ] || exit 0

# plug_in <name> <size>: print the device of an image that stands for a drive
plug_in() {
    local image="$images/$1.img" device
    [ -e "$image" ] || truncate -s "$2" "$image"
    device=$(losetup --noheadings --output NAME --associated "$image")
    echo "${device:-$(losetup --find --show "$image")}"
    udevadm settle
}

# show_to_udev <device>...: have udev read what they were formatted with, one by one
#
# udev misses a change made while it handles the device, and never makes the by-uuid link.
# Settling before formatting is not enough: under load, an event can still come after it (2
# hosts in 86 had no link).
show_to_udev() {
    local device
    for device in "$@"; do udevadm trigger --settle "$device"; done
}

# owned_by_testuser <device> <path>: the owner of a filesystem's root is stored in it
owned_by_testuser() {
    mount "$1" "$2"
    chown testuser:testuser "$2"
    umount "$2"
}

cleartext=/dev/mapper/$mapper

# open_new_luks <device>: encrypt it, and open it as $cleartext
open_new_luks() {
    echo -n "$passphrase" | cryptsetup luksFormat --batch-mode \
        --pbkdf pbkdf2 --pbkdf-force-iterations 1000 "$1" -
    echo -n "$passphrase" | cryptsetup open "$1" "$mapper" -
}

close_luks() { cryptsetup close "$mapper"; }

encrypted=$(plug_in btrfs-encrypted-backups 128M)
if ! cryptsetup isLuks "$encrypted"; then
    path=/srv/btrfs-encrypted-backups
    open_new_luks "$encrypted"
    uuid=$(cryptsetup luksUUID "$encrypted")
    mkfs.btrfs -q "$cleartext"
    fstab_entry "/dev/mapper/luks-$uuid" "$path" btrfs \
        noauto,nofail,x-udisks-auth,user_subvol_rm_allowed
    owned_by_testuser "$cleartext" "$path"
    close_luks
    show_to_udev "$encrypted"
    echo "$uuid" >/srv/luks-uuid
    echo 1 >/srv/luks-available
fi

plain=$(plug_in unencrypted-backups 64M)
if [ ! -e /srv/unencrypted-uuid ]; then
    path=/srv/unencrypted-backups
    mkfs.ext4 -q "$plain"
    uuid=$(blkid -s UUID -o value "$plain")
    fstab_entry "UUID=$uuid" "$path" ext4 noauto,nofail,x-udisks-auth
    owned_by_testuser "$plain" "$path"
    show_to_udev "$plain"
    echo "$uuid" >/srv/unencrypted-uuid
fi

first=$(plug_in multi-device-backups-1 256M)
second=$(plug_in multi-device-backups-2 256M)
if [ ! -e /srv/multi-device-uuid ]; then
    path=/srv/multi-device-backups
    mkfs.btrfs -q -d raid1 -m raid1 "$first" "$second"
    uuid=$(blkid -s UUID -o value "$first")
    fstab_entry "UUID=$uuid" "$path" btrfs noauto,nofail,x-udisks-auth
    owned_by_testuser "$first" "$path"
    show_to_udev "$first" "$second"
    echo "$uuid" >/srv/multi-device-uuid
fi

# An encrypted disk image that is left detached, for nbkp to attach.
if [ ! -e /srv/encrypted-image-uuid ]; then
    image=$images/encrypted-image.img
    truncate -s 32M "$image"
    device=$(losetup --find --show "$image")
    open_new_luks "$device"
    mkfs.ext4 -q -E "root_owner=$(id -u testuser):$(id -g testuser)" "$cleartext"
    close_luks
    losetup --detach "$device"
    mv "$image" /srv/encrypted-image.img
    cryptsetup luksUUID /srv/encrypted-image.img >/srv/encrypted-image-uuid
fi
