#!/usr/bin/env bash
# Release the loop devices of this container's drives. To run before the container is
# removed: they are the kernel's, which would keep them, and the disk images, until it stops.
set -euo pipefail
shopt -s nullglob

for image in /var/lib/nbkp-test/*/*.img /var/lib/nbkp-throwaway/*/*.img; do
    for device in $(losetup --noheadings --output NAME --associated "$image"); do
        losetup --detach "$device"
    done
done
