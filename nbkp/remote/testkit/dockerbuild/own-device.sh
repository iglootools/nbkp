#!/bin/sh
# Whether a block device, such as loop3, its partition loop3p1 or dm-2, is of this
# container. Containers share the kernel's devices. Ours are those of the disk images with
# our hostname in their path, which Docker makes unique, and what is on top of them.
name=$1
if [ -e "/sys/class/block/$name/partition" ]; then
    name=$(basename "$(dirname "$(readlink -f "/sys/class/block/$name")")")
fi
case $name in
dm-*)
    for below in "/sys/block/$name/slaves"/*; do
        [ -e "$below" ] && "$0" "${below##*/}" && exit 0
    done
    exit 1
    ;;
esac
image=$(cat "/sys/block/$name/loop/backing_file" 2>/dev/null)
case $image in
*"$(hostname)"*) exit 0 ;;
/dev/*) exec "$0" "$(basename "$(readlink -f "$image")")" ;;
*) exit 1 ;;
esac
