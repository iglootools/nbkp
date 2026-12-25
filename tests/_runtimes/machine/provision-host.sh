#!/usr/bin/env bash
# Provision a storage host of the machine test runtime, from here:
# provision-host.sh <worker number> <port of its sshd> <command that runs another as root there...>
set -euo pipefail

state=".cache/test-machine/$1" port="$2"
as_root=("${@:3}")

mkdir -p "$state"
[ -e "$state/id_ed25519" ] || ssh-keygen -q -t ed25519 -N '' -C nbkp-test -f "$state/id_ed25519"

"${as_root[@]}" bash -s -- "$(cat "$state/id_ed25519.pub")" \
  <nbkp/remote/testkit/dockerbuild/provision-systemd.sh
"${as_root[@]}" bash -c 'cat >/breakable-volume.sh && chmod 755 /breakable-volume.sh' \
  <tests/_runtimes/breakable-volume.sh
# The rule nbkp tells users to install, so the tests check that it is enough. It is the
# same for any config with a volume to mount; without --config, nbkp reads the developer's.
uv run --no-sync nbkp disks setup-auth --user testuser --output json \
  --config docs/config-examples/encrypted-removable-drives.yaml \
  | jq -er '.rules[0].content' \
  | "${as_root[@]}" tee /etc/polkit-1/rules.d/50-nbkp.rules >/dev/null

# Last: the tests run a worker per port file.
echo "$port" >"$state/port"
echo "Host $1 is ready on port $port."
