#!/usr/bin/env bash
# Provision a storage host of the systemd test runtime, from here:
# provision-host.sh <worker number> <port of its sshd> <command that runs another as root there...>
set -euo pipefail

state=".cache/systemd-vm/$1" port="$2"
as_root=("${@:3}")

mkdir -p "$state"
[ -e "$state/id_ed25519" ] || ssh-keygen -q -t ed25519 -N '' -C nbkp-test -f "$state/id_ed25519"

"${as_root[@]}" bash -s -- "$(cat "$state/id_ed25519.pub")" <tests/_runtimes/provision-systemd.sh
"${as_root[@]}" install -m 755 /dev/stdin /breakable-volume.sh \
  <nbkp/remote/testkit/dockerbuild/breakable-volume.sh
# The rule nbkp tells users to install, so the tests check that it is enough. It is the
# same for any config with a volume to mount; without --config, nbkp reads the developer's.
uv run --no-sync nbkp disks setup-auth --user testuser --output json \
  --config docs/config-examples/encrypted-removable-drives.yaml \
  | jq -er '.rules[0].content' \
  | "${as_root[@]}" tee /etc/polkit-1/rules.d/50-nbkp.rules >/dev/null

# Last: `systemd-tests` runs a worker per port file.
echo "$port" >"$state/port"
echo "Host $1 is ready on port $port."
