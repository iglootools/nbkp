#!/bin/sh
# Asks whether rclone can list a path of a remote. Says why on standard output if not.
#
# usage: check.sh yes|no <remote:path> [rclone option...]
# With "yes", standard input holds the password of rclone's configuration file.

set -u

if [ "$1" = yes ]; then
  IFS= read -r RCLONE_CONFIG_PASS
  export RCLONE_CONFIG_PASS
  # rclone says nothing when it gets a password for a file that is not encrypted. It has
  # a command that tells, but only since version 1.69.
  config=$(rclone config file --ask-password=false 2>/dev/null | tail -n 1)
  if ! grep -q "^RCLONE_ENCRYPT_V" "$config" 2>/dev/null; then
    echo "its configuration file is not encrypted, or does not exist: $config"
    exit 1
  fi
fi
shift

exec rclone lsf --ask-password=false --max-depth 1 \
  --contimeout 10s --timeout 20s --retries 1 --low-level-retries 1 \
  "$@" </dev/null 2>&1 >/dev/null
