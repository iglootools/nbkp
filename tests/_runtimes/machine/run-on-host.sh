#!/usr/bin/env bash
# Run pytest on a machine host, as the tests' user:
# run-on-host.sh <the host's state directory> <pytest arguments...>
set -euo pipefail

state="$1"
port="$(cat "$state/port")"
shift

on_host() {
  ssh -p "$port" -i "$state/id_ed25519" -o IdentitiesOnly=yes -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR testuser@127.0.0.1 "$@"
}

# The uv mise.lock pins for the host's platform, by checksum.
case "$(on_host uname -m)" in
  aarch64) platform=linux-arm64 ;;
  *) platform=linux-x64 ;;
esac
read -r uv_url uv_checksum < <(uv run --no-sync python - "$platform" <<'PY'
import sys, tomllib
from pathlib import Path

uv = tomllib.loads(Path("mise.lock").read_text())["tools"]["uv"][0]
asset = uv[f"platforms.{sys.argv[1]}"]
print(asset["url"], asset["checksum"].removeprefix("sha256:"))
PY
)

# The files as they are here: with the uncommitted ones, less those only deleted so far.
git ls-files -z --cached --others --exclude-standard --deduplicate \
  | while IFS= read -r -d '' file; do if [ -e "$file" ] || [ -L "$file" ]; then printf '%s\0' "$file"; fi; done \
  | tar --null -czf - -T - \
  | on_host 'rm -rf nbkp && mkdir nbkp && tar -xzf - -C nbkp 2>/dev/null'
# Quoted once more: ssh joins its arguments into one line for the shell over there.
on_host "bash -s -- $(printf '%q ' "$uv_url" "$uv_checksum" "$@")" <<'HOST'
set -euo pipefail
if ! echo "$2  uv.tar.gz" | sha256sum --check --status 2>/dev/null; then
  curl -fsSL -o uv.tar.gz "$1"
  echo "$2  uv.tar.gz" | sha256sum --check --quiet
fi
shift 2
mkdir -p bin && tar -xzf uv.tar.gz --strip-components=1 -C bin
cd nbkp
# grimp and import-linter: see ../docker-on-host/entrypoint.sh.
~/bin/uv sync --frozen --all-extras --quiet \
  --no-install-package grimp --no-install-package import-linter
NBKP_TEST_RUNTIME=machine ~/bin/uv run --no-sync pytest "$@"
HOST
