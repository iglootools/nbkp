# Built from the root of the repository, for what it shares with the demo's image.
#
# Pinned to a point release and its digest, not `latest`: udisks2, polkitd, rsync,
# cryptsetup and openssh all come from this release, so a new Debian major would change the
# software under test with no diff in the repository. Renovate's dockerfile manager bumps
# both the tag and the digest.
FROM debian:13.8@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2

# Tells what a build leaves, which has no name, from other projects': `iglootools repo project clean`.
LABEL io.github.iglootools.project=nbkp

# udisks2 + udisks2-btrfs provide the production mount backend; dbus and
# policykit-1 provide the system bus and polkitd that udisksd authorizes
# against (no systemd in this image — the daemons are started directly by
# entrypoint.sh).  cryptsetup/btrfs-progs are still needed by setup-luks.sh
# to *create* the encrypted btrfs volume that udisks later unlocks/mounts.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    git \
    git-lfs \
    rclone \
    restic \
    postgresql \
    mariadb-server \
    sqlite3 \
    openssh-server \
    rsync \
    btrfs-progs \
    xfsprogs \
    ntfs-3g \
    cryptsetup \
    ca-certificates \
    curl \
    sudo \
    e2fsprogs \
    fdisk \
    gdisk \
    exfatprogs \
    fscrypt \
    fuse3 \
    gocryptfs \
    udisks2 \
    udisks2-btrfs \
    polkitd \
    dbus \
    udev \
    util-linux \
    && rm -rf /var/lib/apt/lists/*

# The S3 server and the forge, as in nbkp/remote/testkit/dockerbuild/Dockerfile.
COPY --from=versity/versitygw:v1.12.0@sha256:6c597c8e9f7aa4ea25ebc1c414349949d1b385a08eac84705e1ec2a876bb8158 /usr/local/bin/versitygw /usr/local/bin/
COPY --from=code.forgejo.org/forgejo/forgejo:15.0.13@sha256:a05953aea0bb35ddd226309964ce06adf8d2eaba0efe31f3583a0c1eed483a48 /app/gitea/gitea /usr/local/bin/forgejo

COPY nbkp/remote/testkit/dockerbuild/install-borg.sh /
RUN bash /install-borg.sh

RUN useradd -m -s /bin/bash testuser && \
    mkdir -p /home/testuser/.ssh && \
    chmod 700 /home/testuser/.ssh && \
    chown testuser:testuser /home/testuser/.ssh

RUN mkdir -p /run/sshd

COPY tests/_runtime/docker_nosystemd/entrypoint.sh /entrypoint.sh
COPY tests/_runtime/docker_nosystemd/setup-luks.sh /setup-luks.sh
COPY tests/_runtime/docker_nosystemd/wait-for-udisks.sh /wait-for-udisks.sh
COPY tests/_runtime/shared/breakable-volume.sh /breakable-volume.sh
COPY nbkp/remote/testkit/dockerbuild/own-device.sh /own-device.sh
COPY nbkp/remote/testkit/dockerbuild/throwaway-disk.sh /throwaway-disk.sh
COPY nbkp/remote/testkit/dockerbuild/56-own-devices.rules /etc/udev/rules.d/
RUN chmod +x /entrypoint.sh /setup-luks.sh /wait-for-udisks.sh /breakable-volume.sh \
      /own-device.sh /throwaway-disk.sh && \
    printf '%s\n' \
      'testuser ALL=(root) NOPASSWD: /setup-luks.sh, /breakable-volume.sh, /throwaway-disk.sh' \
      > /etc/sudoers.d/nbkp-setup && \
    chmod 440 /etc/sudoers.d/nbkp-setup

EXPOSE 22

ENTRYPOINT ["/entrypoint.sh"]
