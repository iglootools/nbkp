#!/bin/sh
# Prints what Borg says of a repository, as JSON, which has its id. Says why on standard
# error when Borg cannot open it.
#
# usage: check.sh <program> <repository> <seconds> <variable>...
#
# Standard input holds the value of each variable, one a line.
# Exits as Borg does, or with 124 when it had no answer after that many seconds.
#
# Kept free of the tilde, of two backslashes in a row and of a backslash before a single
# quote: script.py says why.

set -u

program=$1
BORG_REPO=$2
limit=$3
shift 3
export BORG_REPO

for name; do
  IFS= read -r value || exit 1
  export "$name=$value"
done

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

"$program" repo-info --json </dev/null &
check=$!
{
  sleep "$limit"
  kill -TERM "$check"
  sleep 5
  kill -KILL "$check"
} </dev/null >/dev/null 2>&1 &
watcher=$!
wait "$check"
code=$?
kill "$watcher" 2>/dev/null
[ "$code" -lt 128 ] || code=124
exit "$code"
