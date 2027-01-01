#!/usr/bin/env bash
# Disks made of image files, for the tests and the demo to create drives on and to break:
#
#   throwaway-disk.sh attach NAME [SECTOR] print the link that the disk is found by
#   throwaway-disk.sh format NAME LABEL    put ext4 on it, and print its UUID
#   throwaway-disk.sh run SCRIPT           run a script of nbkp's as root
#   throwaway-disk.sh clone NAME CLONE     copy all that a disk holds to a new one
#   throwaway-disk.sh detach NAME          as when its cable is pulled
#   throwaway-disk.sh pull-out NAME        detach it when the next transfer ends
#   throwaway-disk.sh image NAME           detach it, and print the path of its image
#   throwaway-disk.sh remove NAME          with the image
#
# It only knows the disks it made itself, so it can never reach a real one.
# Called through sudo.
set -euo pipefail

# A container knows its own disks by its hostname: see own-device.sh.
images=/var/lib/nbkp-throwaway/$(hostname)

# A user's shell finds this one before the real one.
armed_rsync=/usr/local/bin/rsync

link_of() { echo "/dev/disk/by-id/nbkp-throwaway-$1"; }

loops_of() { losetup --noheadings --output NAME --associated "$images/$1.img"; }

# Close whatever is open on a disk, the innermost first.
release() {
    local path type loop
    while read -r path type; do
        # Partitions in an encrypted volume are on a loop device of their own.
        if [ "$type" = crypt ]; then
            for loop in $(losetup --noheadings --output NAME --associated "$path"); do
                release "$loop"
                losetup --detach "$loop"
            done
        fi
        while findmnt --noheadings --source "$path" >/dev/null; do umount --lazy "$path"; done
        case "$type" in
        crypt | lvm) dmsetup remove --force --retry "$(basename "$path")" ;;
        esac
    done < <(lsblk --noheadings --raw --paths --output PATH,TYPE "$1" | tac)
}

detach() {
    local loop
    rm -f "$armed_rsync"
    for loop in $(loops_of "$1"); do
        release "$loop"
        losetup --detach "$loop"
    done
    rm -f "$(link_of "$1")"
    udevadm settle
}

case "$1" in
attach)
    image="$images/$2.img"
    mkdir -p "$images"
    [ -e "$image" ] || truncate -s 512M "$image"
    # Containers share the loop devices, and another can take the free one that it finds.
    for _ in 1 2 3 4 5; do
        loop=$(losetup --find --show --partscan --sector-size "${3:-512}" "$image") && break
        sleep 0.2
    done
    [ -n "$loop" ]
    # udev removes the folder with the last link of its own, also in between.
    for _ in 1 2 3 4 5; do
        mkdir -p /dev/disk/by-id
        ln -sfn "$loop" "$(link_of "$2")" && break
        sleep 0.2
    done
    [ -L "$(link_of "$2")" ]
    udevadm settle
    link_of "$2"
    ;;
format)
    device=$(readlink -f "$(link_of "$2")")
    mkfs.ext4 -q -L "$3" -E "root_owner=$SUDO_UID:$SUDO_GID" "$device"
    # udev can miss the change while it handles the device: see provision-storage-host.sh.
    udevadm trigger --settle "$device"
    blkid -s UUID -o value "$device"
    ;;
run)
    exec sh "$2"
    ;;
clone)
    sync
    cp --sparse=always "$images/$2.img" "$images/$3.img"
    ;;
detach)
    detach "$2"
    ;;
pull-out)
    # rsync's client waits for the end of this one, so nbkp goes on without the disk.
    cat >"$armed_rsync.new" <<EOF
#!/bin/sh
/usr/bin/rsync "\$@"
status=\$?
case " \$* " in
*" --server "*) sudo /throwaway-disk.sh detach "$2" >/dev/null ;;
esac
exit \$status
EOF
    chmod 755 "$armed_rsync.new"
    mv "$armed_rsync.new" "$armed_rsync"
    ;;
image)
    detach "$2"
    # Whoever may read and write it can attach it through udisks.
    chown "$SUDO_USER" "$images/$2.img"
    echo "$images/$2.img"
    ;;
remove)
    [ -e "$images/$2.img" ] || exit 0
    detach "$2"
    rm "$images/$2.img"
    ;;
*)
    echo "usage: throwaway-disk.sh attach|format|run|clone|detach|pull-out|image|remove ..." >&2
    exit 2
    ;;
esac
