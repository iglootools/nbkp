#!/bin/bash
# A volume whose drive can be pulled out: breakable-volume.sh <create FS | pull | break | unmount | remove>
#
# Its device is a device-mapper one on a disk image. Broken, it answers every read and
# write with an error, as the device of a drive that is gone does.
#
# Called by the test fixtures, through sudo.
set -e

path=/srv/breakable
# The hostname tells whose they are: the test containers share the devices and their names.
image=$path-$(hostname).img
mapper="breakable-$(hostname)"
device=/dev/mapper/$mapper
pool=nbkp-breakable

loop_device() { losetup --noheadings --output NAME --associated "$image"; }
whole_loop() { echo "0 $(blockdev --getsz "$1") linear $1 0"; }

case "$1" in
create)
    truncate -s 400M "$image"
    loop=$(losetup --find --show "$image")
    dmsetup create "$mapper" --table "$(whole_loop "$loop")"
    mkdir -p "$path"
    case "$2" in
    btrfs)
        mkfs.btrfs -q "$device"
        mount -o user_subvol_rm_allowed "$device" "$path"
        ;;
    zfs)
        zpool create -m "$path" "$pool" "$device"
        zfs create "$pool/staging"
        zfs allow testuser snapshot,destroy,mount "$pool/staging"
        chown testuser:testuser "$path/staging"
        ;;
    *)
        "mkfs.$2" -q "$device"
        mount "$device" "$path"
        ;;
    esac
    # ext4's, which testuser cannot read, so rsync would fail to look into it.
    rm -rf "$path/lost+found"
    chown testuser:testuser "$path"
    ;;
pull)
    # So that there is always something that is not on the drive yet. Containers share the
    # kernel, and another one's `sync`, which sgdisk calls, writes out all that rsync wrote.
    echo unwritten >"$path/.unwritten"
    dmsetup wipe_table --noflush --nolockfs "$mapper"
    ;;
break)
    "$0" pull
    # ZFS finds out when it next writes, within seconds. A snapshot taken before then waits
    # for the drive to come back, as every command that writes does: that is `pull`.
    state=/proc/spl/kstat/zfs/$pool/state
    if [ -e "$state" ]; then
        timeout 60 bash -c "until grep -q SUSPENDED '$state'; do sleep 0.2; done"
    fi
    ;;
unmount)
    # What udisks does once the device of a mounted drive is gone.
    umount --lazy "$path"
    ;;
remove)
    if [ -e "/proc/spl/kstat/zfs/$pool" ]; then
        # Without its device, a pool cannot be destroyed.
        dmsetup load "$mapper" --table "$(whole_loop "$(loop_device)")"
        dmsetup resume "$mapper"
        zpool clear "$pool"
        zpool destroy -f "$pool"
    fi
    umount "$path" 2>/dev/null || true
    # The udev of the computer that runs Docker sees it too, and can have it open.
    dmsetup remove --retry "$mapper"
    losetup --detach "$(loop_device)"
    rm -f "$image"
    ;;
esac
