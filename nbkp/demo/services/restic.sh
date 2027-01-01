#!/usr/bin/env bash
# Create a restic repository, and print what restic says of it: restic.sh PATH
#
# Its password is read from the standard input.
set -euo pipefail

read -r RESTIC_PASSWORD
export RESTIC_PASSWORD
restic --repo "$1" init --json
