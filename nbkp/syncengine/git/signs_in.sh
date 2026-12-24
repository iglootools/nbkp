#!/bin/sh
# Asks whether a git server takes the SSH key of whoever runs this, without a prompt.
# When it does not, says why on standard output, and exits 3 if nobody answered or 1 if
# the sign-in failed.
#
# Usage: signs_in.sh URL
#
# The repository of URL need not exist: a server that says so has let the key in.
set -u

export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=true LC_ALL=C
cd / || exit 1
ssh=${GIT_SSH_COMMAND:-$(git config core.sshCommand || echo ssh)}
export GIT_SSH_COMMAND="$ssh -oBatchMode=yes -oConnectTimeout=10 -oServerAliveInterval=10"

message=$(git ls-remote "$1" HEAD 2>&1 >/dev/null </dev/null) && exit 0

# Prints the first line of the message that holds a text, if one does.
says() {
  printf '%s\n' "$message" | grep -m 1 -F "$1"
}

for refusal in "Host key verification failed" "Permission denied" \
  "Too many authentication failures"; do
  ! says "$refusal" || exit 1
done
for silence in "connect to host" "Could not resolve hostname" "timed out" \
  "Connection closed by" "Connection reset by"; do
  ! says "$silence" >/dev/null || exit 3
done
# Anything else is an answer, and for the run to report.
