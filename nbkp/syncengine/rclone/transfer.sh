#!/bin/sh
# Makes one side match the other: a directory and a path of an rclone remote.
#
# usage: transfer.sh export|import <directory> <subdir> <remote:path> [rclone option...]
#
# <subdir> is the part of <directory> to export, or empty for all of it.

set -u

direction=$1
directory=$2
subdir=$3
remote=$4
shift 4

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
