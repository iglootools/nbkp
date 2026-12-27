#!/usr/bin/env bash
# Make a disk image that is a LUKS container with LVM in it, for the tests to mount its
# logical volumes. Only root can create one.
# Runs as root on Ubuntu 26.04, any number of times.
set -euo pipefail

image=/srv/lvm-image.img
uuid=6c766d00-0000-4000-8000-000000000001
# With what LVM and udisks each write in their own way in the names they derive.
group=nbkp-test_vg
mapper=nbkp-lvm-setup

# NBKP_LVM=no where the kernel may lack what LVM needs.
[ "${NBKP_LVM:-yes}" = yes ] || exit 0
packages=(lvm2 thin-provisioning-tools udisks2-lvm2)
dpkg --status "${packages[@]}" >/dev/null 2>&1 ||
    DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends "${packages[@]}"
[ ! -e "$image" ] || exit 0

close() {
    vgchange --quiet -an "$group" || true
    cryptsetup close "$mapper" || true
}
trap close EXIT

truncate -s 200M "$image.new"
printf test-passphrase | cryptsetup luksFormat --batch-mode --type luks2 \
    --pbkdf pbkdf2 --pbkdf-force-iterations 1000 --uuid "$uuid" "$image.new" -
printf test-passphrase | cryptsetup open "$image.new" "$mapper" -
vgcreate --quiet "$group" "/dev/mapper/$mapper"
lvcreate --quiet --yes --size 32M --name my-docs "$group"
lvcreate --quiet --yes --size 64M --type thin-pool --name pool "$group"
lvcreate --quiet --yes --virtualsize 64M --thinpool "$group/pool" --name photos
owner=$(id -u testuser):$(id -g testuser)
for volume in my-docs photos; do
    mkfs.ext4 -q -L "lvm-$volume" -E "root_owner=$owner" "/dev/$group/$volume"
done
close
trap - EXIT
chown testuser: "$image.new"
mv "$image.new" "$image"
