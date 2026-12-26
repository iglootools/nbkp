#!/bin/bash
# A volume whose drive can be pulled out: breakable-volume.sh <create FS | break | unmount | remove>
#
# Its device is a device-mapper one on a disk image. Broken, it answers every read and
# write with an error, as the device of a drive that is gone does.
#
# Called by the test fixtures, through sudo.
set -e

# As in setup-luks.sh: no udev sync, and a node of our own that no udev removes.
export DM_DISABLE_UDEV=1

path=/srv/breakable
image=$path.img
node=$path.node
# The device-mapper names are shared with the other test containers.
mapper="breakable-$(hostname)"

case "$1" in
create)
    truncate -s 400M "$image"
    loop=$(losetup --find --show "$image")
    dmsetup create "$mapper" --table "0 $(blockdev --getsz "$loop") linear $loop 0"
    numbers=$(dmsetup info --columns --noheadings --options major,minor "$mapper")
    mknod "$node" b "${numbers%%:*}" "${numbers##*:}"
    "mkfs.$2" -q "$node"
    mkdir -p "$path"
    case "$2" in
    btrfs) mount -o user_subvol_rm_allowed "$node" "$path" ;;
    *) mount "$node" "$path" ;;
    esac
    # ext4's, which testuser cannot read, so rsync would fail to look into it.
    rm -rf "$path/lost+found"
    chown testuser:testuser "$path"
    ;;
break)
    dmsetup wipe_table --noflush --nolockfs "$mapper"
    ;;
unmount)
    # What udisks does once the device of a mounted drive is gone.
    umount --lazy "$path"
    ;;
remove)
    umount "$path" 2>/dev/null || true
    dmsetup remove "$mapper"
    losetup --detach "$(losetup --noheadings --output NAME --associated "$image")"
    rm -f "$image" "$node"
    ;;
esac
