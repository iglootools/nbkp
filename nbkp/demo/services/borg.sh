#!/usr/bin/env bash
# Create a Borg repository: borg.sh PATH
#
# Its password is read from the standard input.
set -euo pipefail

read -r BORG_PASSPHRASE
export BORG_PASSPHRASE
mkdir -p "$(dirname "$1")"
borg --repo "$1" repo-create --encryption aes256-ocb
