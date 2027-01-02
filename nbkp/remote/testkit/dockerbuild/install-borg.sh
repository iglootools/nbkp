#!/usr/bin/env bash
# Install Borg 2, for the tests of borg syncs.
# Runs as root on Debian and Ubuntu, in an image or on a machine, any number of times.
#
# No distribution packages this beta, so it comes from Borg's own release, as the folder
# that its single file would unpack at each start. Renovate does not update it: change the
# version and both checksums together. It is the oldest that nbkp takes, MINIMUM_VERSION in
# nbkp/syncengine/borg/engine.py, for the tests to run that one.
set -euo pipefail

version=2.0.0b25
directory=/opt/borg-$version

if [ ! -e "$directory" ]; then
    case "$(dpkg --print-architecture)" in
        amd64) arch=x86_64 checksum=ddcdb6fd0d4c9c298e584de25a0d93c1d6620e9505783c8f8ca205538c49dbc7 ;;
        arm64) arch=arm64 checksum=066cbda9c8d9c9c2e3e81b067a4c9a06d22d8b7e0b022fb3412223bb57056a1f ;;
        *)
            echo "No release of Borg for $(dpkg --print-architecture)." >&2
            exit 1
            ;;
    esac
    partial=$(mktemp -d)
    trap 'rm -rf "$partial"' EXIT
    curl -fsSL --retry 3 --max-time 120 -o "$partial/borg.tgz" \
        "https://github.com/borgbackup/borg/releases/download/$version/borg-linux-glibc239-$arch-gh.tgz"
    echo "$checksum  $partial/borg.tgz" | sha256sum --check --quiet
    tar --extract --gzip --no-same-owner --file "$partial/borg.tgz" --directory "$partial"
    chmod 755 "$partial/borg-dir"
    mv "$partial/borg-dir" "$directory"
fi
ln -sf "$directory/borg.exe" /usr/local/bin/borg
