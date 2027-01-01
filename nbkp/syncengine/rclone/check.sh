#!/bin/sh
# Asks rclone about a path of a remote. Standard output has what rclone found, and
# standard error its messages, which say why when it fails.
#
# usage: check.sh <config> any|encrypted|copy <action> <remote:path> [argument...]
#
# <action> is one of:
#   list    the names in a folder. The arguments are options of rclone
#   read    the start of a file. The arguments are options of rclone
#   write   create and delete a folder, to see whether that works
#   create  make a file, in a folder that may be missing. Each argument is a line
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
    echo "its configuration file is not encrypted, or does not exist: $config" >&2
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
    printf "%s" "$settings" >&2
    exit 1
  fi
  renewed=$(printf "%s" "$settings" | renewed_remotes)
  if [ -n "$renewed" ]; then
    echo "$renewed" >&2
    exit 70
  fi
fi

ask() {
  rclone "$@" --ask-password=false \
    --contimeout 10s --timeout 20s --retries 1 --low-level-retries 1
}

case $action in
list) ask lsf --max-depth 1 "$@" </dev/null ;;
read) ask cat --head 65536 "$@" </dev/null ;;
# A folder left by a check that got no answer is there already: deleting it asks too.
write) ask mkdir "$@" </dev/null && ask rmdir "$@" </dev/null ;;
create)
  file=$1
  shift
  printf "%s\n" "$@" | ask rcat "$file"
  ;;
esac
