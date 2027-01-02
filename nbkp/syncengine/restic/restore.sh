#!/bin/sh
# Makes a directory match the latest snapshot that a sync added to a restic repository.
#
# usage: restore.sh run|preview <repository> <directory> <tag> <subdir> [restic option...]
#
# <subdir> is the directory of the snapshot to restore, or empty for all of it. The
# secrets are in the variables that restic reads.
#
# Kept free of the tilde, of two backslashes in a row and of a backslash before a single
# quote: script.py says why.

set -u

mode=$1
RESTIC_REPOSITORY=$2
directory=$3
tag=$4
subdir=$5
shift 5
export RESTIC_REPOSITORY
# They would win over the password and the repository given here.
unset RESTIC_PASSWORD_FILE RESTIC_PASSWORD_COMMAND RESTIC_REPOSITORY_FILE
# Otherwise it says nothing until the end when its output is not a terminal.
RESTIC_PROGRESS_FPS=0.1
export RESTIC_PROGRESS_FPS

# restic would create it.
cd "$directory" || exit 1

child=
stop() {
  [ -z "$child" ] || { kill -TERM "$child" 2>/dev/null; wait "$child"; }
  exit 143
}
trap stop TERM INT HUP

# In the background, as a shell handles a signal only once the command it waits for ends.
run() {
  "$@" </dev/null &
  child=$!
  wait "$child"
  code=$?
  child=
  return "$code"
}

snapshot=latest${subdir:+:/$subdir}

if [ "$mode" = preview ]; then
  run restic restore "$snapshot" --dry-run --no-lock --tag "$tag" --target . --delete "$@"
  exit
fi

# Only those that a run left behind when it was killed: restic knows them by their age,
# or by their process, which is gone.
run restic unlock --quiet || exit

run restic restore "$snapshot" --retry-lock=10m --tag "$tag" --target . --delete "$@"
