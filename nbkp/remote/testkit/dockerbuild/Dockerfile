# The storage host of `nbkp demo seed --docker` and of the docker-systemd test runtime: a
# Debian that boots with systemd, as a server does. provision-storage-host.sh sets up the rest, as
# on a machine. The bastion runs bastion.sh in it instead.
#
# Pinned to a point release and its digest, not `latest`: udisks2, polkitd, rsync,
# cryptsetup and openssh all come from this release, so a new Debian major would change the
# software under test with no diff in the repository. Renovate's dockerfile manager bumps
# both the tag and the digest.
FROM debian:13.8@sha256:3cda3ca472ce45507a5109c6a3907093e24d9ae67d55954c9a07a45665dafba2

# Tells what a build leaves, which has no name, from other projects': `iglootools repo project clean`.
LABEL io.github.iglootools.project=nbkp

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    btrfs-progs ca-certificates cryptsetup curl dbus e2fsprogs exfatprogs fdisk fscrypt fuse3 gdisk git git-lfs gocryptfs \
    mariadb-server \
    ntfs-3g openssh-server \
    polkitd postgresql rclone restic rsync sqlite3 sudo systemd systemd-sysv udev udisks2 \
    udisks2-btrfs xfsprogs \
    && rm -rf /var/lib/apt/lists/*

# Units that change the kernel, which is the host's. At every boot, systemd-binfmt erases
# the binary formats Docker Desktop runs other architectures with, systemd-sysctl and
# systemd-modules-load set the host's, and a global udev trigger has the udev of every
# container process every device again.
RUN systemctl mask systemd-binfmt.service proc-sys-fs-binfmt_misc.automount \
    proc-sys-fs-binfmt_misc.mount systemd-sysctl.service systemd-modules-load.service \
    systemd-udev-trigger.service

# There is no terminal to log in on, and a unit that fails makes the boot look degraded.
RUN systemctl mask getty@tty1.service && \
    systemctl disable mariadb postgresql

# The S3 server and the forge of the demo and of the tests. Debian has no package of either.
COPY --from=versity/versitygw:v1.12.0@sha256:6c597c8e9f7aa4ea25ebc1c414349949d1b385a08eac84705e1ec2a876bb8158 /usr/local/bin/versitygw /usr/local/bin/
COPY --from=code.forgejo.org/forgejo/forgejo:17.0.5@sha256:cc87192575a363d76959d00d45a59d6412e965b48f06d43dca326fbbfaa0a8c5 /app/gitea/gitea /usr/local/bin/forgejo

COPY install-borg.sh /
RUN bash /install-borg.sh

COPY provision-storage-host.sh unprivileged-storage.sh bastion.sh detach-drives.sh own-device.sh throwaway-disk.sh /
COPY 56-own-devices.rules /etc/udev/rules.d/
RUN chmod 755 /own-device.sh /throwaway-disk.sh

EXPOSE 22
# What systemd takes as a request to shut down.
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
