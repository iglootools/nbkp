#!/usr/bin/env bash
# The laptop of demo/compose.yaml: seed the demo, back up once, and leave a shell to go on
# with, or go on with the demo that is there: laptop.sh --privileged|--no-privileged
set -euo pipefail

key=$HOME/.ssh/id_ed25519
install -d -m 700 "$HOME/.ssh"
install -m 600 /keys/id_ed25519 "$key"
cat >"$HOME/.ssh/config" <<CONFIG
Host bastion backup-server
    User testuser
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
    LogLevel ERROR
Host backup-server
    ProxyJump bastion
CONFIG

seed=$HOME/nbkp-demo
# On the storage host: that a seed started there, and that one finished since the container
# started, as /dev/shm and the servers that the seed starts end with it.
started=.nbkp-demo-started
ready=/dev/shm/nbkp-demo-ready

# shellcheck disable=SC2029  # meant to expand here
on_server() { ssh -n backup-server "$@"; }

# The servers accept connections a moment after they start.
tries=30
until on_server true 2>/dev/null || [ "$tries" -eq 0 ]; do
    tries=$((tries - 1))
    sleep 1
done
# Says why, when they do not.
on_server true

if [ -e "$seed" ] && on_server test -e "$ready"; then
    resumed=yes
elif on_server test -e "$started"; then
    cat >&2 <<'END'
The containers hold an earlier demo that cannot go on. Remove it, and run this again:

  docker compose -p nbkp-demo-compose down --volumes
END
    exit 1
else
    resumed=
    rm -rf "$seed"
    on_server touch "$started"
    nbkp demo seed "$1" --ssh-key "$key" --base-dir "$seed" \
        --credential-provider command --bandwidth-limit 0
    on_server touch "$ready"
fi

# nbkp takes a forge over plain HTTP on this computer alone, so Forgejo comes through SSH.
ssh -n -f -N -o ExitOnForwardFailure=yes -L 3000:127.0.0.1:3000 backup-server

# For the commands that the seed printed.
export CFG=$seed SH_CFG=$seed/rsync-only SH=$seed/backup.sh

if [ -n "$resumed" ]; then
    cat <<'END'
This is the demo from before, as you left it. `nbkp run --config "$CFG"` backs up again.
END
else
    echo
    echo "\$ nbkp run --config $seed"
    nbkp run --config "$seed"
    cat <<'END'

That was the first backup. It skipped the two drives that are not there, as it should.
This is a shell on the laptop, for the commands listed above.
END
fi
cat <<'END'
Type `exit` to leave, and run the same command as before to come back. To remove it all, once
you left:

  docker compose -p nbkp-demo-compose down --volumes

END
exec bash
