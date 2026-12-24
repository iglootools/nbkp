#!/bin/sh
# Succeeds as soon as one of the git servers answers, whatever the answer: a refused
# password is for the run to report.
#
# Usage: reachable.sh URL...
set -u

export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=true LC_ALL=C
cd / || exit 1
ssh=${GIT_SSH_COMMAND:-$(git config core.sshCommand || echo ssh)}
export GIT_SSH_COMMAND="$ssh -oBatchMode=yes -oConnectTimeout=10"

# Asks one server, without the user's credentials. git has one exit code for every
# failure, so only its message tells that nobody answered.
answers() {
  message=$(git -c credential.helper= ls-remote "$1" HEAD 2>&1 >/dev/null) && return 0
  case $message in
  # From curl, for http and https.
  *"Could not resolve"* | *"Couldn't resolve"* | *"Resolving timed out"*) return 1 ;;
  *"Failed to connect"* | *"Couldn't connect"* | *"Could not connect"*) return 1 ;;
  *"Connection timed out"* | *"Operation timed out"* | *"Connection refused"*) return 1 ;;
  *"Connection reset"* | *"Network is unreachable"* | *"No route to host"*) return 1 ;;
  # From ssh, and from git itself for its own protocol.
  *"connect to host"* | *"unable to connect to"* | *"unable to look up"*) return 1 ;;
  esac
}

# All at once: one that never answers must not hide another that does.
trap 'exit 0' USR1
for url; do
  { answers "$url" && kill -USR1 $$; } &
done
wait
exit 1
