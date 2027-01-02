#!/bin/sh
# Backs up a directory to a Borg repository, then deletes the archives to prune.
#
# usage: backup.sh run|preview <program> <repository> <directory> <host> <name>
#                  <rules> [borg create option...]
#
# <rules> are the options of `borg prune` that say what to keep, or empty to keep all.
# The secrets are in the variables that Borg reads.
# Exits as Borg does.
#
# Kept free of the tilde, of two backslashes in a row and of a backslash before a single
# quote: script.py says why.

set -u

mode=$1
program=$2
BORG_REPO=$3
directory=$4
host=$5
name=$6
rules=$7
shift 7
# Not the name of the machine, which changes with the network on a laptop.
BORG_HOSTNAME=$host
export BORG_REPO BORG_HOSTNAME
# They would win over the password given here.
unset BORG_PASSCOMMAND BORG_PASSPHRASE_FD
# A drive is not always mounted in the same place, and nobody is there to confirm it.
BORG_RELOCATED_REPO_ACCESS_IS_OK=yes
BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=no
BORG_EXIT_CODES=modern
# ssh asks this program instead of the terminal, and it never answers. An option in
# BORG_RSH would do, but Borg then ignores the port in the address.
SSH_ASKPASS=false
SSH_ASKPASS_REQUIRE=force
export BORG_RELOCATED_REPO_ACCESS_IS_OK BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK
export BORG_EXIT_CODES SSH_ASKPASS SSH_ASKPASS_REQUIRE

# From inside, so that the archives hold relative paths, and `latest`, a symlink, is
# followed.
cd "$directory" || exit 1

child=
report=
stop() {
  [ -z "$child" ] || { kill -TERM "$child" 2>/dev/null; wait "$child"; }
  exit 143
}
trap stop TERM INT HUP
trap '[ -z "$report" ] || rm -f "$report"' EXIT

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
  run "$program" create --dry-run "$@" "$name" . || exit
  # shellcheck disable=SC2086 # several options, without spaces
  [ -z "$rules" ] || run "$program" prune --dry-run --list --group-by "" -a "host:$host" -a tags:nbkp $rules "$name"
  exit
fi

report=$(mktemp) || exit 1
run "$program" create --json --lock-wait 600 --tag nbkp "$@" "$name" . >"$report"
code=$?
# 100: a file changed while it was read. Any other warning means that files are missing
# from the archive, which must not take the place of an older one.
[ "$code" -eq 0 ] || [ "$code" -eq 100 ] || exit "$code"
sed -n -e 's/^ *"nfiles": /files: /p' -e 's/^ *"original_size": /bytes: /p' \
  -e 's/^ *"deduplicated_size": /new bytes: /p' "$report"

[ -n "$rules" ] || exit 0
# shellcheck disable=SC2086 # several options, without spaces
run "$program" prune --list-pruned --lock-wait 600 --group-by "" -a "host:$host" -a tags:nbkp $rules "$name" || exit
# Until then, what was pruned still takes its place.
run "$program" compact --lock-wait 600
