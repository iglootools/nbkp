#!/usr/bin/env bash
# Create the key pair that the laptop logs in with, in the volume that the containers share.
set -euo pipefail

key=/keys/id_ed25519
[ -e "$key" ] || ssh-keygen -q -t ed25519 -N "" -C nbkp-demo -f "$key"
chown demo:demo "$key"
