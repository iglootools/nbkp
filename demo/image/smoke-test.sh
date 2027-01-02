#!/usr/bin/env bash
# Run both demos of demo/compose.yaml as a user would, and remove them. Uses the image that
# `docker buildx bake` made.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."
logs=$(mktemp -d)

compose() { docker compose --project-name "nbkp-smoke-$1" --file demo/compose.yaml "${@:2}"; }

# check <demo>: seed it and back up, then come back to it
check() {
    local demo=$1
    compose "$demo" run --rm -T "$demo" </dev/null &&
        compose "$demo" run --rm -T "$demo" </dev/null | grep "This is the demo from before"
}

# shellcheck disable=SC2329  # the trap runs it
clean_up() {
    for demo in demo demo-privileged; do
        compose "$demo" down --volumes >/dev/null 2>&1 || true
    done
    rm -rf "$logs"
}
trap clean_up EXIT

# In projects of their own, at the same time.
check demo >"$logs/demo" 2>&1 &
demo=$!
check demo-privileged >"$logs/demo-privileged" 2>&1 &
demo_privileged=$!

status=0
report() {
    if wait "$2"; then
        echo "✓ $1"
    else
        status=1
        echo "✗ $1"
        cat "$logs/$1"
        compose "$1" logs || true
    fi
}
report demo "$demo"
report demo-privileged "$demo_privileged"
exit "$status"
