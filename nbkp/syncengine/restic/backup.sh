#!/bin/sh
# Backs up a directory to a restic repository, then deletes the snapshots to forget.
#
# usage: backup.sh run|preview <repository> <directory> <host> <tag> <rules>
#                  [restic option...]
#
# <rules> are the options of `restic forget` that say what to keep, or empty to keep
# all. The secrets are in the variables that restic reads.
# An --exclude that starts with a slash is for the top of <directory>, and any other for
# what is in it.
#
# Kept free of the tilde, of two backslashes in a row and of a backslash before a single
# quote: script.py says why.

set -u

mode=$1
RESTIC_REPOSITORY=$2
directory=$3
host=$4
tag=$5
rules=$6
shift 6
export RESTIC_REPOSITORY
# They would win over the password and the repository given here.
unset RESTIC_PASSWORD_FILE RESTIC_PASSWORD_COMMAND RESTIC_REPOSITORY_FILE
# Otherwise it says nothing until the end when its output is not a terminal.
RESTIC_PROGRESS_FPS=0.1
export RESTIC_PROGRESS_FPS

# restic backs up a symlink, which `latest` is, as a symlink: a backup of nothing that
# succeeds. From inside, it reads the files. And it records the path in PWD, which
# stays the same from one snapshot to the next.
cd "$directory" || exit 1
PWD=$(pwd -L)
export PWD

backslash=$(printf "\134")
# restic compares a pattern with the whole path. On its own, one without a slash in front
# would also match the directories above <directory>, and so leave everything out. The
# in-place snapshots, for one, are in .nbkp-snapshots, and every sync excludes .nbkp-*.
here=$(printf "%s" "${PWD%/}" | sed "s/[][*?$backslash$backslash]/$backslash$backslash&/g")
for option; do
  shift
  case $option in
  --exclude=/*) option="--exclude=$here${option#--exclude=}" ;;
  --exclude=!/*) option="--exclude=!$here${option#--exclude=!}" ;;
  --exclude=!*) option="--exclude=!$here/**/${option#--exclude=!}" ;;
  --exclude=*) option="--exclude=$here/**/${option#--exclude=}" ;;
  esac
  set -- "$@" "$option"
done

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

if [ "$mode" = preview ]; then
  run restic backup . --dry-run --no-lock --host "$host" --tag "$tag" --group-by host,tags "$@" || exit
  # shellcheck disable=SC2086 # several options, without spaces
  [ -z "$rules" ] || run restic forget --dry-run --no-lock --host "$host" --tag "$tag" --group-by "" $rules
  exit
fi

# Only those that a run left behind when it was killed: restic knows them by their age,
# or by their process, which is gone.
run restic unlock --quiet || exit

# Exits with 3 when it could not read some files. The snapshot then lacks them, so it
# must not take the place of an older one. Another sync may be pruning the repository.
run restic backup . --retry-lock=10m --host "$host" --tag "$tag" --group-by host,tags "$@" || exit

# shellcheck disable=SC2086 # several options, without spaces
[ -z "$rules" ] || run restic forget --prune --retry-lock=10m --host "$host" --tag "$tag" --group-by "" $rules
