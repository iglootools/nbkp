#!/usr/bin/env bash
# Create a restic repository: restic.sh PATH
#
# Its password is read from the standard input.
set -euo pipefail

read -r RESTIC_PASSWORD
export RESTIC_PASSWORD
restic --repo "$1" init >/dev/null
