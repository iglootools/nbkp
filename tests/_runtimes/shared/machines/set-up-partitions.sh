#!/usr/bin/env bash
# Make disk images whose encrypted volume holds partitions, for the tests to mount them:
# in a LUKS container, in one with sectors of 4096 bytes, and in a VeraCrypt volume. Only
# root can make them.
# Runs as root on Ubuntu 26.04, any number of times, after install-veracrypt.sh.
set -euo pipefail

mapper=nbkp-partitions-setup

# NBKP_INNER_PARTITIONS=no where the kernel may lack what this needs.
[ "${NBKP_INNER_PARTITIONS:-yes}" = yes ] || exit 0

make_luks() {
    printf test-passphrase | cryptsetup luksFormat --batch-mode --type luks2 \
        --pbkdf pbkdf2 --pbkdf-force-iterations 1000 --sector-size "$2" \
        --uuid "70617274-0000-4000-8000-0000000000$3" "$1" -
    printf test-passphrase | cryptsetup open "$1" "$mapper" -
}

make_veracrypt() {
    rm -f "$1"
    veracrypt --text --non-interactive --create "$1" --size=100M --quick \
        --volume-type=normal --filesystem=none --encryption=AES --hash=SHA-512 --pim=0 \
        --keyfiles= --password=test-passphrase --random-source=/dev/urandom
    printf test-passphrase |
        cryptsetup open --type tcrypt --veracrypt "$1" "$mapper" -
}

# The UUIDs end in the number of the image, then in that of the partition.
make_partitions() {
    local number=$1 sector=$2 loop owner
    loop=$(losetup --find --show --partscan --sector-size "$sector" "/dev/mapper/$mapper")
    printf 'label: gpt\nsize=40M\nsize=40M\n' | sfdisk --quiet "$loop"
    udevadm settle
    owner=$(id -u testuser):$(id -g testuser)
    for partition in 1 2; do
        mkfs.ext4 -q -L "inner-$number-$partition" -E "root_owner=$owner" \
            -U "70617274-0000-4000-8000-00000000$number$partition" \
            "${loop}p$partition"
    done
    losetup --detach "$loop"
    udevadm settle
}

for kind in luks luks-4k veracrypt; do
    image=/srv/partitions-$kind.img
    [ ! -e "$image" ] || continue
    [ "$kind" != veracrypt ] || command -v veracrypt >/dev/null || continue
    rm -f "$image.new"
    truncate -s 100M "$image.new"
    case $kind in
        luks) make_luks "$image.new" 512 10 && make_partitions 001 512 ;;
        luks-4k) make_luks "$image.new" 4096 20 && make_partitions 002 4096 ;;
        veracrypt) make_veracrypt "$image.new" && make_partitions 003 512 ;;
    esac
    cryptsetup close "$mapper"
    # A failure leaves no image under its final name, so the next run makes it again.
    chown testuser: "$image.new"
    mv "$image.new" "$image"
done
