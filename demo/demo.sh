#!/usr/bin/env bash
# Demo script for recording with asciinema + demo-magic.
#
# This script runs nbkp commands against a deterministic
# seed directory. It is designed to be executed inside
# an asciinema recording session, which this records after
# checking every requirement (demo/preflight.sh):
#
#   mise exec -- uv run --no-sync iglootools repo demo record
#
# Requirements:
#   uv tool install nbkp  # or: mise run install (dev)
#   pv, for simulated typing: mise install provides it (or: brew install pv)

set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=demo-magic.sh
source "$SCRIPT_DIR/demo-magic.sh"

# Auto-advance (no ENTER required) for scripted recording
NO_WAIT=true
TYPE_SPEED=40
DEMO_COMMENT_COLOR=$CYAN

# A fresh private directory, never a fixed path under the shared /tmp: another local user
# could create that path first, or plant a symlink there, before the demo seeds into it.
DEMO_DIR="$(mktemp -d "${TMPDIR:-/tmp}/nbkp-demo.XXXXXX")"
CFG="$DEMO_DIR"
# The generated script only runs rsync syncs, so it gets the config that has no others.
SH_CFG="$DEMO_DIR/rsync-only"
SH="$DEMO_DIR/backup.sh"

# Pause between commands so the viewer can read the output
pause() { sleep "${1:-2}"; }

p "# Display nbkp version"
pe "nbkp --version"
pause

p "# Seed demo data: local folders, a storage server, git repositories, drives, S3, a database, restic, Borg and a command"
pe "nbkp demo seed --base-dir $DEMO_DIR --docker --privileged --luks --git --drives --s3 --database --restic --borg --command --credential-provider env"
pause

p "# Configure the passphrase, and the passwords of the database, restic and Borg (in non-demo env, this would be a one-time setup step using the system keyring)"
pe "export NBKP_PASSPHRASE_TEST_LUKS=test-passphrase"
pe "export NBKP_PASSPHRASE_DEMO_DATABASE=test-passphrase"
pe "export NBKP_PASSPHRASE_DEMO_RESTIC=test-passphrase"
pe "export NBKP_PASSPHRASE_DEMO_BORG=test-passphrase"
pause

p "# Show parsed configuration"
pe "nbkp config show --config $CFG"
pause 3

p "# Disk and sync health checks"
pe "nbkp preflight check --config $CFG"
pause 3

p "# Preview what rsync would do (dry run)"
pe "nbkp run --config $CFG --dry-run"
pause 3

p "# Execute backup syncs: those to the missing drive and to the wrong one are skipped"
pe "nbkp run --config $CFG"
pause 3

p "# Plug the missing drive in, and back up to it"
pe "docker exec nbkp-demo /throwaway-disk.sh attach drive-missing"
pe "nbkp run --config $CFG --sync copy-to-drive-missing"
pause 3

p "# Show snapshot details"
pe "nbkp snapshots show --config $CFG"
pause 3

p "# Prune old snapshots"
pe "nbkp snapshots prune --config $CFG"
pause 3

p "# Generate standalone bash script, for the rsync syncs"
pe "nbkp sh --config $SH_CFG -o $SH"
pause

p "# Mount the disks (the standalone bash script does not handle disk management)"
pe "nbkp disks mount --config $CFG"
pause

p "# Show the status of the disks"
pe "nbkp disks status --config $CFG"
pause 3

p "# Validate and run the generated script"
pe "bash -n $SH"
pe "$SH --dry-run"
pause 3
pe "$SH"
pause 3

p "# Unmount the disks"
pe "nbkp disks umount --config $CFG"
pause

p "# The disk is unmounted"
pe "nbkp disks status --config $CFG"
pause 3
