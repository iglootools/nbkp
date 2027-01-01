#!/bin/sh
# Prints the config of a restic repository, which has its id. Says why on standard error
# when restic cannot open it.
#
# usage: check.sh <repository> <seconds> <variable>...
#
# Standard input holds the value of each variable, one a line.
# Exits as restic does, or 124 when it had no answer after that many seconds.

set -u

RESTIC_REPOSITORY=$1
limit=$2
shift 2
export RESTIC_REPOSITORY
# They would win over the password and the repository given here.
unset RESTIC_PASSWORD_FILE RESTIC_PASSWORD_COMMAND RESTIC_REPOSITORY_FILE

for name; do
  IFS= read -r value || exit 1
  export "$name=$value"
done

# restic tries again for minutes, whether nobody answers or the keys are wrong. It says
# why each time, so that stopping it loses nothing.
restic cat config --no-lock </dev/null &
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
