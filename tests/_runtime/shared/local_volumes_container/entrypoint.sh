#!/bin/bash
set -e

# This container's /dev has only the loop nodes that existed when it started. The other
# test containers can hold all of those, and mount then has no node for the next one.
for n in $(seq 0 255); do
    [ -e "/dev/loop$n" ] || mknod "/dev/loop$n" b 7 "$n"
done

truncate -s 128M /srv/btrfs-backups.img
mkfs.btrfs -f /srv/btrfs-backups.img
mkdir -p /srv/btrfs-backups
mount -o user_subvol_rm_allowed /srv/btrfs-backups.img /srv/btrfs-backups

truncate -s 320M /srv/xfs-backups.img
mkfs.xfs -q -m reflink=1 /srv/xfs-backups.img
mkdir -p /srv/xfs-backups
mount /srv/xfs-backups.img /srv/xfs-backups

# /app is a bind mount owned by the host user. On a Linux host, git refuses to read it as
# root ("detected dubious ownership") — and because fallback-version is set, the version
# lookup would then silently resolve to 0.0.0 instead of failing. Harmless on Docker Desktop
# for Mac, where bind-mounted files present as owned by the container user.
git config --global --add safe.directory /app

# Install into /tmp/venv, never the host's .venv or uv.lock; --all-extras to match
# the host-side [deps.uv] command.
# See "The local volumes container" in docs/guidelines/testing.md.
#
# import-linter and grimp are skipped: only the host-side lint-boundaries uses them, and
# grimp publishes no linux-aarch64 wheel for Python 3.15, which this image (no C toolchain)
# cannot build — so on an Apple Silicon host the whole sync would fail. Drop the two
# --no-install-package flags once grimp ships that wheel.
uv sync --frozen --all-extras --quiet \
    --no-install-package grimp --no-install-package import-linter

# Run the command passed as arguments (default: pytest)
exec "$@"
