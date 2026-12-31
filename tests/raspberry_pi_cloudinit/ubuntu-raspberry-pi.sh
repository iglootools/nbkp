#!/usr/bin/env bash
# Starts Ubuntu Server for Raspberry Pi for the first time, with the script of
# `nbkp hosts setup-script` on its boot partition: ubuntu-raspberry-pi.sh [release]
#
# It is the image that Raspberry Pi Imager writes, and its own cloud-init. It starts in a
# container of systemd, with the kernel of this machine, so this takes Linux on arm64, and
# sudo. What only a Pi has is not tested: its kernel, its boot loader and its drives.
set -euo pipefail

release=${1:-26.04}
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d /var/tmp/nbkp-raspberry-pi.XXXXXX)
machine=nbkp-raspberry-pi
disk=
# Where the config has the key of the backup user, and the volume to back up.
keys=~/.cache/nbkp-raspberry-pi
laptop=/var/tmp/nbkp-raspberry-pi

clean_up() {
    sudo machinectl terminate "$machine" 2>/dev/null || :
    # It takes a moment to let go of the disk.
    for _ in $(seq 20); do
        sudo systemctl is-active --quiet "$machine" || break
        sleep 1
    done
    for mounted in "$work/boot" "$work/root"; do
        if mountpoint -q "$mounted"; then sudo umount "$mounted"; fi
    done
    [ -z "$disk" ] || sudo losetup --detach "$disk"
    sudo rm -rf "$work" "$keys" "$laptop"
}
trap clean_up EXIT

nbkp() { uv run --no-sync nbkp "$@" --config "$here/config"; }
step() { printf '\n--- %s\n' "$*"; }
inside() { sudo systemd-run --quiet --expand-environment=no --machine="$machine" --wait --pipe "$@"; }
fail() {
    echo "FAILED: $*" >&2
    inside tail -n 60 /var/log/cloud-init-output.log >&2 || :
    exit 1
}

step "Download the image of Ubuntu $release"
from=https://cdimage.ubuntu.com/releases/$release/release
curl -fsSL --retry 3 "$from/SHA256SUMS" | grep 'preinstalled-server-arm64+raspi\.img\.xz$' |
    tail -n 1 | tee "$work/sums"
image=$(awk '{ sub(/^\*/, "", $2); print $2 }' "$work/sums")
curl -fsSL --retry 3 --output "$work/$image" "$from/$image"
(cd "$work" && sha256sum --check sums)
xz --decompress --threads=0 "$work/$image"
image=$work/${image%.xz}

step "Make room, as a card has"
truncate --size=+3G "$image"
echo ', +' | sfdisk --quiet -N 2 "$image"
disk=$(sudo losetup --show --find --partscan "$image")
sudo udevadm settle
sudo e2fsck -fp "${disk}p2" || [ $? -eq 1 ]
sudo resize2fs "${disk}p2"

step "Put the setup script on the boot partition"
script() {
    nbkp hosts setup-script --host nas --with-drive-tools --with-console-helpers
}
mkdir "$work/boot" "$work/root"
sudo mount -o "uid=$(id -u)" "${disk}p1" "$work/boot"
rm -rf "$keys" "$laptop"
mkdir -p "$keys" "$laptop/documents"
ssh-keygen -q -t ed25519 -N '' -f "$keys/id_ed25519"
# The key goes where Raspberry Pi Imager writes it.
sed "s|SSH_KEY|$(cat "$keys/id_ed25519.pub")|" "$here/boot/user-data" \
    >"$work/boot/user-data"
script >"$work/boot/vendor-data"
sudo umount "$work/boot"

step "Start it for the first time"
sudo mount "${disk}p2" "$work/root"
# It shares the network of this machine, whose own sshd can have the usual port.
printf 'Port 2222\nListenAddress 127.0.0.1\n' |
    sudo tee "$work/root/etc/ssh/sshd_config.d/10-test.conf" >/dev/null
# With its boot partition, by whose label its cloud-init finds the user-data.
sudo systemd-run --quiet --unit="$machine" --property=Type=notify --property=Delegate=yes \
    --property=DeviceAllow="${disk}p1 rwm" --property=DeviceAllow="${disk}p2 rwm" \
    systemd-nspawn --quiet --keep-unit --boot --machine="$machine" \
    --directory="$work/root" --bind="${disk}p1" --bind="${disk}p2" \
    --resolv-conf=off --link-journal=no
for _ in $(seq 60); do
    if inside true 2>/dev/null; then break; fi
    sleep 1
done
# It exits with 2 for what it could work around, such as a disk that a container cannot
# partition.
inside timeout 600 cloud-init status --wait --long || [ $? -eq 2 ] || fail "cloud-init"

step "Check what it set up"
inside test -e /run/imager-ran || fail "what Raspberry Pi Imager wrote was lost"
for tool in rsync udisksctl btrfs cryptsetup sgdisk mkfs.xfs mkfs.exfat tmux; do
    inside sh -c "command -v $tool" || fail "$tool is not installed"
done
inside systemctl is-active polkit udisks2 || fail "the services do not run"
inside grep user_subvol_rm_allowed /etc/udisks2/mount_options.conf || fail "mount options"
may() {
    inside runuser -u "$1" -- sh -c \
        "pkcheck --action-id org.freedesktop.udisks2.$2 --process \$\$" >/dev/null 2>&1
}
may ann encrypted-unlock-system || fail "ann may not unlock a drive"
may ann filesystem-mount-system || fail "ann may not mount a drive"
if may ann modify-device-system; then fail "ann may format a drive"; fi
if may nobody filesystem-mount-system; then fail "anybody may mount a drive"; fi

step "Check it from nbkp, as before a backup"
ssh-keyscan -p 2222 127.0.0.1 >"$keys/known_hosts" 2>/dev/null
touch "$laptop/.nbkp-vol" "$laptop/documents/.nbkp-src"
# What is wrong with the host, then with its drive, in one line.
preflight() {
    # It exits with 1, as there is no drive.
    nbkp preflight check --no-mount --output json >"$work/preflight.json" || :
    jq --raw-output '[
        (.ssh_endpoints[] | select(.slug == "nas") | .errors + .warnings),
        (.volumes[] | select(.slug == "drive") | .errors)
    ] | map(join(" ")) | join(" / ")' "$work/preflight.json"
}
expect() {
    found=$(preflight)
    echo "nbkp preflight check: $found"
    [ "$found" = "$1" ] || fail "nbkp preflight check: expected: $1"
}
only_the_drive=" / device-not-present"
expect "$only_the_drive"

step "Run the setup script on it: whole, then with a part missing"
script | inside sh -s || fail "the script on a host that is set up"
inside rm /etc/polkit-1/rules.d/50-nbkp.rules
inside apt-get remove -qq -y tmux rsync
if may ann encrypted-unlock-system; then fail "the rule was not needed"; fi
expect "rsync-not-found / device-not-present"
script | inside sh -s || fail "the script on a host that is partly set up"
inside sh -c "command -v tmux" || fail "tmux was not installed again"
may ann encrypted-unlock-system || fail "ann may not unlock a drive any more"
expect "$only_the_drive"

step "Passed"
