#!/usr/bin/env bash
# Set up the storage host of the privileged demo once systemd runs, as
# nbkp/remote/testkit/docker.py does from outside.
set -euo pipefail

export NBKP_PACKAGES=installed NBKP_DRIVES=yes
# By its hostname, the container knows its own disks: see /own-device.sh.
NBKP_IMAGES="/var/lib/nbkp-test/$(hostname)"
# Containers share the kernel's device-mapper names.
NBKP_MAPPER="nbkp-$(hostname)"
export NBKP_IMAGES NBKP_MAPPER
bash /provision-storage-host.sh "$(cat /keys/id_ed25519.pub)"
# What the health check of demo/compose.yaml waits for.
touch /run/nbkp-demo-ready
