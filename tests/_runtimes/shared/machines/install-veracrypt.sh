#!/usr/bin/env bash
# Install the command line of VeraCrypt, for the tests to create the volumes they unlock:
# cryptsetup, which udisks uses, opens them but cannot create one.
# Runs as root on Ubuntu 26.04, any number of times.
#
# No distribution packages it, so it comes from VeraCrypt's own release. Renovate does not
# update it: change the version and both checksums together.
set -euo pipefail

version=1.26.31

# NBKP_VERACRYPT=no where the kernel cannot unlock its volumes.
[ "${NBKP_VERACRYPT:-yes}" = yes ] || exit 0
installed=$(dpkg-query --show --showformat='${Version}' veracrypt-console 2>/dev/null || true)
[[ "$installed" != "$version"-* ]] || exit 0

arch=$(dpkg --print-architecture)
case "$arch" in
    amd64) checksum=7bfcda12676679f162e0d4084638b9b0698566700a54194a90234a08cd92ad45 ;;
    arm64) checksum=83d0f6d9559629c1a4a1c85d05a340c207e92b9d7ddc00a1abdd145939121805 ;;
    *)
        echo "No VeraCrypt package for $arch." >&2
        exit 1
        ;;
esac

directory=$(mktemp -d)
trap 'rm -rf "$directory"' EXIT
# apt reads the package as its own user.
chmod 755 "$directory"
package="$directory/veracrypt.deb"
curl -fsSL --retry 3 --max-time 120 -o "$package" \
    "https://github.com/veracrypt/VeraCrypt/releases/download/VeraCrypt_$version/veracrypt-console-$version-Ubuntu-26.04-$arch.deb"
echo "$checksum  $package" | sha256sum --check --quiet
DEBIAN_FRONTEND=noninteractive apt-get install -qy --no-install-recommends "$package"
