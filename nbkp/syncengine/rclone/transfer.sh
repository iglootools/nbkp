#!/bin/sh
# Makes one side match the other: a directory and a path of an rclone remote.
#
# usage: transfer.sh export|import <directory> <remote:path> [rclone option...]

set -u

direction=$1
directory=$2
remote=$3
shift 3

if [ "$direction" = export ]; then
  # rclone refuses to start from a symlink, which `latest` is, when it is told to keep
  # the symlinks it finds.
  directory=$(cd -P "$directory" && pwd -P) || exit 1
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
