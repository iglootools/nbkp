#!/usr/bin/env bash
# The bastion: sshd alone, as a jump proxy. Runs in the image of the storage host, in place
# of systemd: bastion.sh <authorized key>
set -euo pipefail

id testuser >/dev/null 2>&1 || useradd -m -s /bin/bash testuser
install -d -m 700 -o testuser -g testuser /home/testuser/.ssh
echo "$1" >/home/testuser/.ssh/authorized_keys
chown testuser:testuser /home/testuser/.ssh/authorized_keys
chmod 600 /home/testuser/.ssh/authorized_keys
mkdir -p /run/sshd
exec /usr/sbin/sshd -D -e
