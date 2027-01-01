#!/usr/bin/env bash
# The storage host of the demo in a container without special rights: sshd alone, and plain
# folders in place of drives. Runs in the image of the storage host, in place of systemd:
# unprivileged-storage.sh <authorized key>
set -euo pipefail

id testuser >/dev/null 2>&1 || useradd -m -s /bin/bash testuser
# REMOTE_BACKUP_PATH, REMOTE_DRIVES_PATH and REMOTE_UNPLUGGED_PATH in
# nbkp/remote/testkit/constants.py.
install -d -o testuser -g testuser /srv/backups /srv/drives /srv/unplugged
exec bash /bastion.sh "$1"
