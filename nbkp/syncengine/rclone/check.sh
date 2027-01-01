#!/bin/sh
# Asks whether rclone can list a path of a remote, or create and delete a folder there.
# Says why on standard output if not.
#
# usage: check.sh <config> any|encrypted|copy list|write <remote:path>
#                 [rclone option...]
#
# <config> is the path of rclone's configuration, from the home directory when it is
# relative, or empty for the one that rclone uses by itself, such as that of
# $RCLONE_CONFIG. With "encrypted" and "copy", $RCLONE_CONFIG_PASS is its password.
#
# With "copy", the configuration is deleted afterwards. It ends with 70, and the names of
# the remotes, when some save a sign-in there each time it is renewed.

set -u

config=$1
kind=$2
action=$3
shift 3

if [ -n "$config" ]; then
  case $config in
  /*) RCLONE_CONFIG=$config ;;
  *) RCLONE_CONFIG=$HOME/$config ;;
  esac
  export RCLONE_CONFIG
fi

if [ "$kind" != any ]; then
  # rclone says nothing when it gets a password for a file that is not encrypted. It has
  # a command that tells, but only since version 1.69.
  config=$(rclone config file --ask-password=false 2>/dev/null | tail -n 1)
  if ! grep -q "^RCLONE_ENCRYPT_V" "$config" 2>/dev/null; then
    echo "its configuration file is not encrypted, or does not exist: $config"
    exit 1
  fi
fi

# The names, from what rclone prints as JSON: each remote, indented once, then its
# settings. Most providers renew a "token". The others have a storage type of their own.
renewed_remotes() {
  name=
  while IFS= read -r line; do
    case $line in
    '    "'*'": {')
      name=${line#*'"'}
      name=${name%'": {'}
      ;;
    '        "token": "'[!'"']* | \
      '        "type": "iclouddrive"'* | \
      '        "type": "internxt"'* | \
      '        "type": "pikpak"'* | \
      '        "type": "protondrive"'*)
      echo "$name"
      ;;
    esac
  done
}

if [ "$kind" = copy ]; then
  if ! settings=$(rclone config dump --ask-password=false 2>&1); then
    printf "%s" "$settings"
    exit 1
  fi
  renewed=$(printf "%s" "$settings" | renewed_remotes)
  if [ -n "$renewed" ]; then
    echo "$renewed"
    exit 70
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
