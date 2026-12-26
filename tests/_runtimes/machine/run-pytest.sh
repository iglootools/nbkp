#!/usr/bin/env bash
# Runs on the machine, as the tests' user: run-pytest.sh <URL of uv> <its SHA-256> <pytest arguments...>
# The checkout is in ~/nbkp already.
set -euo pipefail

if ! echo "$2  uv.tar.gz" | sha256sum --check --status 2>/dev/null; then
  curl -fsSL -o uv.tar.gz "$1"
  echo "$2  uv.tar.gz" | sha256sum --check --quiet
fi
shift 2
mkdir -p bin && tar -xzf uv.tar.gz --strip-components=1 -C bin
cd nbkp
# grimp and import-linter: see ../shared/local_volumes_container/entrypoint.sh.
~/bin/uv sync --frozen --all-extras --quiet \
  --no-install-package grimp --no-install-package import-linter
~/bin/uv run --no-sync pytest "$@"
