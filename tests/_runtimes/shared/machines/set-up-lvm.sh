#!/usr/bin/env bash
# Install LVM, and make a disk image with logical volumes that are not encrypted, for the
# tests to mount them: `disks create-script` only makes encrypted ones.
# Runs as root on Ubuntu 26.04, any number of times.
set -euo pipefail

# NBKP_LVM=no where the kernel may lack what LVM needs.
[ "${NBKP_LVM:-yes}" = yes ] || exit 0
DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends \
    lvm2 thin-provisioning-tools udisks2-lvm2

image=/srv/lvm-plain.img
group=nbkp-test_plain
[ ! -e "$image" ] || exit 0
rm -f "$image.new"
truncate -s 200M "$image.new"
loop=$(losetup --find --show "$image.new")

# A thin volume, and one whose name LVM and udisks each write in their own way in the names
# they derive.
vgcreate --quiet "$group" "$loop"
lvcreate --quiet --yes --size 32M --name my-docs "$group"
lvcreate --quiet --yes --size 64M --type thin-pool --name pool "$group"
lvcreate --quiet --yes --virtualsize 64M --thinpool "$group/pool" --name photos
owner=$(id -u testuser):$(id -g testuser)
for volume in my-docs photos; do
    mkfs.ext4 -q -L "plain-${volume#my-}" -E "root_owner=$owner" "/dev/$group/$volume"
done
# udev activates a new group by itself, which must not come after this.
udevadm settle
vgchange --quiet -an "$group"
losetup --detach "$loop"

# A failure leaves no image under its final name, so the next run makes it again.
chown testuser: "$image.new"
mv "$image.new" "$image"
