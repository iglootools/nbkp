#!/bin/sh
# Asks whether rclone can list a path of a remote, or create and delete a folder there.
# Says why on standard output if not.
#
# usage: check.sh <config> yes|no list|write <remote:path> [rclone option...]
#
# <config> is the path of rclone's configuration, from the home directory when it is
# relative, or empty for the one that rclone uses by itself. With "yes", standard input
# holds its password.

set -u

config=$1
has_password=$2
action=$3
shift 3

if [ -n "$config" ]; then
  case $config in
  /*) RCLONE_CONFIG=$config ;;
  *) RCLONE_CONFIG=$HOME/$config ;;
  esac
  export RCLONE_CONFIG
fi

if [ "$has_password" = yes ]; then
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

ask() {
  rclone "$@" --ask-password=false \
    --contimeout 10s --timeout 20s --retries 1 --low-level-retries 1 \
    </dev/null 2>&1 >/dev/null
}

case $action in
list) ask lsf --max-depth 1 "$@" ;;
# A folder left by a check that got no answer is there already: deleting it asks too.
write) ask mkdir "$@" && ask rmdir "$@" ;;
esac
