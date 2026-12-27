#!/usr/bin/env bash
# Make disk images with LVM in them, for the tests to mount its logical volumes: in a LUKS
# container, in a VeraCrypt volume, and without encryption. Only root can create them.
# Runs as root on Ubuntu 26.04, any number of times, after install-veracrypt.sh.
set -euo pipefail

mapper=nbkp-lvm-setup

# NBKP_LVM=no where the kernel may lack what LVM needs.
[ "${NBKP_LVM:-yes}" = yes ] || exit 0
DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends \
    lvm2 thin-provisioning-tools udisks2-lvm2

# Put on a device a thin volume, and one whose name LVM and udisks each write in their own
# way in the names they derive.
make_volumes() {
    local group=$1 device=$2 owner
    vgcreate --quiet "$group" "$device"
    lvcreate --quiet --yes --size 32M --name my-docs "$group"
    lvcreate --quiet --yes --size 64M --type thin-pool --name pool "$group"
    lvcreate --quiet --yes --virtualsize 64M --thinpool "$group/pool" --name photos
    owner=$(id -u testuser):$(id -g testuser)
    for volume in my-docs photos; do
        mkfs.ext4 -q -L "${group#nbkp-test_}-${volume#my-}" -E "root_owner=$owner" \
            "/dev/$group/$volume"
    done
    # udev activates a new group by itself, which must not come after this.
    udevadm settle
    vgchange --quiet -an "$group"
}

# A failure leaves no image under its final name, so the next run makes it again.
publish() {
    chown testuser: "$1.new"
    mv "$1.new" "$1"
}

make_luks() {
    printf test-passphrase | cryptsetup luksFormat --batch-mode --type luks2 \
        --pbkdf pbkdf2 --pbkdf-force-iterations 1000 \
        --uuid 6c766d00-0000-4000-8000-000000000001 "$1" -
    printf test-passphrase | cryptsetup open "$1" "$mapper" -
}

make_veracrypt() {
    rm -f "$1"
    veracrypt --text --non-interactive --create "$1" --size=200M --quick \
        --volume-type=normal --filesystem=none --encryption=AES --hash=SHA-512 --pim=0 \
        --keyfiles= --password=test-passphrase --random-source=/dev/urandom
    printf test-passphrase |
        cryptsetup open --type tcrypt --veracrypt "$1" "$mapper" -
}

for kind in luks veracrypt; do
    image=/srv/lvm-$kind.img
    [ ! -e "$image" ] || continue
    [ "$kind" != veracrypt ] || command -v veracrypt >/dev/null || continue
    rm -f "$image.new"
    truncate -s 200M "$image.new"
    "make_$kind" "$image.new"
    make_volumes "nbkp-test_$kind" "/dev/mapper/$mapper"
    cryptsetup close "$mapper"
    publish "$image"
done

image=/srv/lvm-plain.img
if [ ! -e "$image" ]; then
    rm -f "$image.new"
    truncate -s 200M "$image.new"
    loop=$(losetup --find --show "$image.new")
    make_volumes nbkp-test_plain "$loop"
    losetup --detach "$loop"
    publish "$image"
fi
