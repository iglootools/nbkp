#!/bin/sh
# Makes one side match the other: a directory and a path of an rclone remote.
#
# usage: transfer.sh <config> export|import <directory> <subdir> <remote:path>
#                    [rclone option...]
#
# <config> is the path of rclone's configuration, from the home directory when it is
# relative, or empty for the one that rclone uses by itself.
# <subdir> is the part of <directory> to export, or empty for all of it.

set -u

config=$1
direction=$2
directory=$3
subdir=$4
remote=$5
shift 5

if [ -n "$config" ]; then
  case $config in
  /*) RCLONE_CONFIG=$config ;;
  *) RCLONE_CONFIG=$HOME/$config ;;
  esac
  export RCLONE_CONFIG
fi

if [ "$direction" = export ]; then
  # rclone refuses to start from a symlink, which `latest` is, when it is told to keep
  # the symlinks it finds.
  directory=$(cd -P "$directory${subdir:+/$subdir}" && pwd -P) || exit 1
  # No sentinel tells an empty subdir from one whose files are gone, and matching it
  # would delete everything that was exported so far.
  if [ -n "$subdir" ] && [ -z "$(ls -A "$directory")" ]; then
    echo "$directory is empty, so nothing was changed." >&2
    exit 1
  fi
  exec rclone sync --ask-password=false "$@" "$directory" "$remote"
fi

# On most cloud storage a folder that does not exist looks like an empty one, and
# matching it would delete everything that was imported so far.
first=$(rclone lsf --ask-password=false --max-depth 1 "$remote" | head -n 1)
if [ -z "$first" ]; then
  echo "Nothing was found at $remote, so nothing was changed." >&2
  exit 1
fi
exec rclone sync --ask-password=false "$@" "$remote" "$directory"
