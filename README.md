# Nomad Backup (nbkp)

![Stable Version](https://img.shields.io/pypi/v/nbkp?label=stable)
![Pre-release Version](https://img.shields.io/github/v/release/iglootools/nbkp?label=pre-release&include_prereleases&sort=semver)
![Python Versions](https://img.shields.io/pypi/pyversions/nbkp)
![Download Stats](https://img.shields.io/pypi/dm/nbkp)
![GitHub Stars](https://img.shields.io/github/stars/iglootools/nbkp)
![License](https://img.shields.io/github/license/iglootools/nbkp)
![CI Status](https://github.com/iglootools/nbkp/actions/workflows/preflight.yml/badge.svg?branch=main)

A backup tool for people and data on the move, on Linux and macOS, and
experimentally on Windows through WSL2.

Your laptop travels, drives get unplugged, the home server is only there when
you are home, and part of what you own lives on GitHub, in a database or in the
cloud. Describe once what should be copied where. On each run, nbkp looks at
what is within reach and backs up what it can, in the right order. The rest
waits for a later run.

It travels light: no server, and no storage format of its own. The tool made for
the job makes each copy: rsync, git, rclone, restic, `pg_dump` or a command of
yours. nbkp adds what they lack together: knowing what is present, ordering,
snapshots, and passwords kept in your keyring.

[![asciicast](https://asciinema.org/a/849UKcGs6WqqAe6i.svg)](https://asciinema.org/a/849UKcGs6WqqAe6i)

<!-- toc -->
**On this page**

- [Installation](#installation)
- [Usage](#usage)
- [Tutorial](#tutorial)
- [Main Use Cases](#main-use-cases)
- [Non-Goals](#non-goals)
- [Known Limitations](#known-limitations)
- [Philosophy](#philosophy)
  - [Design Principles](#design-principles)
  - [Implementation Principles](#implementation-principles)
  - [Nomad backup metaphor](#nomad-backup-metaphor)
- [Contribute](#contribute)
- [Resources](#resources)
- [Related Projects](#related-projects)
  - [Dependencies](#dependencies)
  - [Similar Tools](#similar-tools)
  - [Community](#community)
- [License](#license)
<!-- tocstop -->

## Installation

See
[docs/installation.md](https://github.com/iglootools/nbkp/blob/main/docs/installation.md).

## Usage

See [docs/usage.md](https://github.com/iglootools/nbkp/blob/main/docs/usage.md).

Reference:
[every command and option](https://github.com/iglootools/nbkp/blob/main/docs/cli-reference.md),
[every configuration key](https://github.com/iglootools/nbkp/blob/main/docs/config-reference.md),
and
[the concepts behind them](https://github.com/iglootools/nbkp/blob/main/docs/domain.md).

## Tutorial

For a complete end-to-end walkthrough — backing up a laptop to a Raspberry Pi
*backup hub* with LUKS-encrypted btrfs drives, a *relay* drive that fans data
out to the rest of them, snapshots, automatic mount management, and
keyring-stored passphrases — see
[docs/tutorial.md](https://github.com/iglootools/nbkp/blob/main/docs/tutorial.md).

For photos that go to a second drive and to MEGA, one folder for each group of
people, with rclone and snapshots, see
[docs/tutorial-mega.md](https://github.com/iglootools/nbkp/blob/main/docs/tutorial-mega.md).

## Main Use Cases

nbkp is made for backups between places that are not always there:

- **Laptop to Server** — back up to your home server whenever you're on the home
  network
- **Laptop to External Drive** — back up to an external drive whenever it's
  connected
- **External Drive to Server** — replicate an external drive to your home server
  when both are available
- **Server to External Drive** — back up your home server to an external drive

What you own elsewhere joins the same backups:

- **GitHub, GitLab, Forgejo and git** — mirror every repository of an account,
  new ones included, or the repositories you list
- **Databases** — dump PostgreSQL, MySQL, MariaDB and SQLite
- **Cloud storage** — copy a backup to any provider rclone supports, or back up
  what is stored there
- **Encrypted history in the cloud** — back up to a restic repository, such as
  in a bucket, which keeps older versions and stores each piece of data once
- **Anything else** — run a command of yours as a step of the backup

Together, these copies form a **backup graph**: what one sync writes, the next
one can read. Here, everything goes to a drive that keeps snapshots, then on to
a NAS, and the documents to the cloud too. `nbkp ordering graph` shows it:

```text
github.github-to-drive
└── github-to-drive -> drive-repositories (hard-link, max: 30)
    └── repositories-to-nas -> nas-repositories
laptop-documents
└── documents-to-drive -> drive-documents (hard-link, max: 30)
    ├── documents-to-nas -> nas-documents
    └── documents-to-cloud -> rclone.documents-to-cloud
```

At home with the drive plugged in, all of it runs. Without the drive, nothing
here can, and nbkp says so and tries again next time. With the drive but away
from home, the drive and the cloud are up to date, and the NAS catches up later.
The whole config:
[backup-graph](https://github.com/iglootools/nbkp/tree/main/docs/config-examples/backup-graph).

It replaces the shell scripts you'd normally maintain, adding:

- **Availability checks** — a sync only runs when its drives, hosts and services
  are there. Marker files (sentinels) prove that a drive is really mounted
- **Ordering** — syncs that depend on each other run in order, and a failure
  stops only what depends on it
- **Btrfs, ZFS, reflink and hard-link snapshots** — keeps point-in-time copies
  so a bad sync can't wipe good backups
- **Snapshots of the folders you work in** — on btrfs, ZFS, XFS and APFS, a file
  deleted or changed by mistake can be taken back from the same drive, with or
  without a backup. Backups then copy a snapshot, not files that change
  meanwhile
- **Declarative config** — two YAML files describe the whole graph: your disks,
  and what to back up between them
- **Credentials in your keyring** — nbkp writes no password or token to a file,
  and sends those of a service to another host only where you allow it
- **Structured output** — human-readable for convenience and JSON output for
  scripting and automation
- **Encrypted drives unlocked and mounted for you** — on Linux, drives and disk
  images encrypted with LUKS or VeraCrypt, and folders encrypted with gocryptfs
  or fscrypt. On macOS, encrypted APFS volumes, encrypted disk images and
  VeraCrypt files. nbkp unlocks and mounts them before the syncs, with
  passphrases from the keyring of your laptop, and afterward leaves them as it
  found them. Drives and images without encryption are mounted too. nbkp
  encrypts nothing itself — see
  [Encryption](https://github.com/iglootools/nbkp/blob/main/docs/domain.md#encryption).
- **Easy setup** — run everything from your laptop. A server needs only the
  standard tools its syncs use, such as `rsync` and `btrfs`

Full feature list:
[docs/features.md](https://github.com/iglootools/nbkp/blob/main/docs/features.md).

Also check
[Why I wrote Nomad Backup (nbkp) to replace my rsync shell scripts](https://www.reddit.com/r/Backup/comments/1rrf97n/i_wrote_nomad_backup_nbkp_to_replace_my_rsync/)
for additional context.

## Non-Goals

nbkp is designed around a single orchestrator (typically a laptop) that
initiates all syncs. It intentionally does not support multi-server topologies
where data flows directly between remote servers, for several reasons:

- **SSH credentials are local.** Keys, proxy-jump chains, and connection options
  in the config describe how the orchestrator reaches each server — not how
  servers reach each other. Forwarding credentials between servers adds security
  risk and configuration complexity.
- **Checks and transfers take different paths.** Pre-flight checks (sentinel
  files, rsync availability, btrfs detection) run from the orchestrator to each
  server independently, but a server-to-server transfer would bypass the
  orchestrator entirely — meaning checks can pass while the actual sync fails.
- **Post-sync operations (snapshots, pruning) assume orchestrator access.**
  Snapshot management connects from the orchestrator to the destination, not
  from the source server.

If you need server-to-server replication:

- **Install nbkp on one of the servers** and configure separate syncs from
  there, treating that server as the orchestrator.
- **Compile a standalone script** with `nbkp sh` and deploy it to the server —
  no Python or nbkp installation required on the target server.
- **Use tools designed for multi-server topologies**: check the
  [Similar Tools](#similar-tools) section for options that support enterpris-y /
  multi-host setups.

## Known Limitations

- Windows only through WSL2, and experimental -- the maintainer does not use
  Windows, so nbkp is tested there in CI only, never in real life. See
  [Windows, in WSL2](https://github.com/iglootools/nbkp/blob/main/docs/installation.md#windows-in-wsl2).
- A remote host has to run Linux -- preflight asks it, and fails for any other
  system, such as macOS or FreeBSD. nbkp itself runs on macOS too, so the files
  of a Mac are backed up from that Mac. A bastion host can run anything.
- No NTFS on Linux yet -- a drive that is pulled out during a backup may need
  root to repair it, and CI has no Linux with the new driver. See
  [what we wait for](https://github.com/iglootools/nbkp/blob/main/docs/internals.md#ntfs-on-linux).
- Encrypted folders on Linux only -- fscrypt is for filesystems of Linux, and on
  a Mac, gocryptfs does not work with FUSE-T. It needs macFUSE, which nbkp
  avoids: it is a kernel extension, and allowing one lowers the security of the
  Mac. Encrypted disk images do the same there.
- Snapshots are for volumes only -- a copy in cloud storage is the latest one,
  unless the provider keeps versions itself.
- Generated scripts (`nbkp sh`) handle rsync syncs only, and the snapshots of
  their sources.
- GitHub, GitLab and Forgejo backups hold the repositories and their LFS files,
  not issues, pull request discussions or wikis.
- No bidirectional sync -- one-way copies, on purpose. It could be interesting
  to explore [unison](https://www.cis.upenn.edu/~bcpierce/unison/) integration
  for bidirectional syncs, but I don't have a use case for it for now.
- Not designed for always-on server-to-server replication (though you can deploy
  a generated shell script on a server for that).

## Philosophy

### Design Principles

- Laptop-centric workflows
- Changing networks
- Drives being plugged/unplugged
- Backups happening when possible
- Services that are sometimes out of reach, treated like an absent drive
- Not always-on infrastructure
- Personal homelab / Raspberry Pi setups

### Implementation Principles

No custom storage format, protocol, or encryption — just proven tools composed
together:

- **rsync + SSH** — transfers files between volumes, locally or remotely
- **git, rclone, restic and the databases' own dump tools** — reach what rsync
  cannot. nbkp does not repeat what they do well: rclone, for one, keeps your
  cloud accounts in its own encrypted configuration
- **Plain files** — no storage format of nbkp's own. Files are stored as-is and
  restoring is just a copy, except from a restic repository, which restic reads.
  A repository is a bare git repository, and a database is a dump that its own
  tools restore
- **Btrfs snapshots (optional)** — space-efficient point-in-time copies via
  copy-on-write, with automatic pruning. Each snapshot is a read-only subvolume
  exposing a plain directory tree
- **ZFS snapshots (optional)** — ZFS's own snapshots of a dataset, taken and
  pruned without root once you allow it
- **Reflink snapshots (optional)** — the same copy-on-write saving on XFS, and
  on the APFS drives of a Mac. Each snapshot is an ordinary directory whose
  files share their data with the previous ones
- **Hard-link snapshots (optional)** — for any other filesystem that supports
  hard links, such as ext4, but less efficient and more fragile
- **LUKS, VeraCrypt and macOS's own encryption (optional)** — encryption at
  rest, for whole drives or disk images. nbkp unlocks and locks them through
  udisks2 on Linux, and through `diskutil` or VeraCrypt on macOS. gocryptfs and
  fscrypt encrypt a folder on Linux. Data in transit to a server is protected by
  SSH

### Nomad backup metaphor

| A nomad | nbkp |
|---|---|
| Moves between places | Runs on a laptop, across changing networks |
| Relies on what is present | Runs only the syncs whose drives, hosts and services answer |
| Sets up temporary camp | Unlocks and mounts a drive, then unmounts and locks it |
| Follows a route, stage by stage | Follows the backup graph: GitHub, then the drive, then the NAS |
| Trades with the towns on the way | Copies from and to GitHub, databases and cloud storage |
| Carries only the essentials | Uses existing tools, plain files and two config files |

## Contribute

See
[CONTRIBUTING.md](https://github.com/iglootools/nbkp/blob/main/CONTRIBUTING.md)
for development setup, guidelines, and the documentation of the code.

## Resources

- [Releases](https://pypi.org/project/nbkp/#history)
- [Issue Tracker](https://github.com/iglootools/nbkp/issues)

## Related Projects

### Dependencies

- [rsync](https://rsync.samba.org/) — to copy files between volumes
- [git](https://git-scm.com/) — to mirror repositories
- [PyGithub](https://github.com/PyGithub/PyGithub) — to list the repositories of
  a GitHub account
- [rclone](https://rclone.org/) — to copy from and to cloud storage
- [restic](https://restic.net/) — to back up to encrypted repositories
- [btrfs](https://btrfs.wiki.kernel.org/index.php/Main_Page) — for
  space-efficient point-in-time copies via copy-on-write
- [cryptsetup](https://gitlab.com/cryptsetup/cryptsetup) — to create LUKS
  volumes for full-volume encryption
- [VeraCrypt](https://veracrypt.io) — to create VeraCrypt volumes, and to open
  them on macOS
- [gocryptfs](https://nuetzlich.net/gocryptfs/) — to create encrypted folders on
  Linux hosts, and to open them
- [fscrypt](https://github.com/google/fscrypt) — to create folders on Linux
  hosts that their filesystem encrypts, and to unlock them
- [udisks2](https://www.freedesktop.org/wiki/Software/udisks/) — to unlock,
  mount, unmount and lock drives and disk images on Linux hosts, with LUKS,
  VeraCrypt or no encryption
- `diskutil`, part of macOS — to do the same there for APFS volumes and disk
  images
- [typer](https://typer.tiangolo.com/) — for building the CLI interface
- [pydantic](https://pydantic.dev/) — for data modeling and validation

### Similar Tools

There are a number of open source backup tools that use rsync, btrfs, or similar
principles. This section describes how `nbkp` compares to some of the popular
ones.

One difference applies to every tool below that encrypts its backups. They
encrypt on the client, so the storage never sees cleartext. nbkp keeps plain
directories and relies on disk encryption, so the host holding the drive must be
trusted (see
[Encryption](https://github.com/iglootools/nbkp/blob/main/docs/domain.md#encryption)).

If you believe that the representation is inaccurate or if there are other tools
that should be included in this list, please submit an issue or PR to update
this section.

#### Rsync-related

- **[rsnapshot](https://github.com/rsnapshot/rsnapshot)** — periodic snapshots
  via rsync + hard links (hourly/daily/weekly/monthly). Designed for server/cron
  use with no awareness of removable or intermittent targets. Files stored as
  plain directories.
- **[Back In Time](https://github.com/bit-team/backintime)** — GUI/CLI tool
  using rsync + hard links with scheduling and encfs encryption. Provides a Qt
  interface; uses hard links instead of btrfs snapshots; no sentinel-file
  mechanism for removable drives.
- **[rsync-time-backup](https://github.com/laurent22/rsync-time-backup)** — Time
  Machine-style shell script using rsync `--link-dest`. Single script, no config
  file; uses hard links instead of btrfs snapshots; no volume detection.
- **[rdiff-backup](https://rdiff-backup.net/)** — keeps the latest backup as a
  plain mirror, stores reverse diffs for older versions. Older versions require
  the tool to reconstruct; no removable-drive awareness.
- **[Dirvish](https://web.archive.org/web/20260808042653/https://dirvish.org/)**
  — rotating network backup system using rsync + hard links. Oriented toward
  server-pull workflows; no removable-drive detection or btrfs support.
- **[VaultSync](https://github.com/ATAC-Helicopter/VaultSync)** — cross-platform
  desktop and CLI backup tool using rsync (macOS/Linux) and robocopy (Windows).
  Provides a GUI, scheduled backups, snapshot history, encryption, and retention
  policies. Stores backups as plain directories; no btrfs integration or
  sentinel-file mechanism.
- **[BmuS](https://github.com/back-me-up-scotty/bmus)** — bash-based backup tool
  using rsync + hard-link snapshots with GFS retention, gocryptfs/GPG
  encryption, MySQL/MariaDB dumps, and rclone cloud uploads. Stores backups as
  plain directories; generates an HTML dashboard; no btrfs integration or
  sentinel-file mechanism.
- **[Duplicity](https://duplicity.us/)** — GPG-encrypted tar volumes with
  librsync incremental transfers. Not browsable as plain directories;
  full+incremental chain model; no btrfs integration.

#### Deduplicating

- **[BorgBackup](https://www.borgbackup.org/)** — chunk-level deduplication with
  compression and authenticated encryption. Proprietary repository format (not
  plain directories); requires `borg` on the remote side; no removable-drive
  detection.
- **[borgmatic](https://torsion.org/borgmatic/)** — configuration-driven wrapper
  around BorgBackup that adds YAML config, scheduling, database dumps
  (PostgreSQL, MySQL, SQLite, etc.), monitoring integrations, and credential
  management. Same proprietary Borg format underneath; no rsync or
  removable-drive support.
- **[Restic](https://restic.net/)** — content-addressable backups with
  encryption by default, supporting many backends (local, S3, SFTP, B2). A
  format of its own; restoring requires the restic tool; no volume detection.
  nbkp runs it for its restic syncs.
- **[Backrest](https://github.com/garethgeorge/backrest)** — web-based backup
  orchestrator built on restic, distributed as a single Go binary. Provides a
  web UI for cron-scheduled backups, snapshot browsing, and file restoration
  across all restic backends (local, SFTP, S3, B2, rclone). Proprietary restic
  format; no rsync, btrfs, or removable-drive support.
- **[Kopia](https://kopia.io/)** — content-addressable storage with encryption,
  compression, and both CLI/GUI. Proprietary format; includes an optional
  scheduling server; no removable-drive or btrfs support.
- **[Vykar](https://vykar.borgbase.com/)** — fast, encrypted, deduplicated
  backup tool written in Rust with content-defined chunking. Supports local, S3,
  SFTP, and a dedicated REST server; includes a desktop GUI and built-in WebDAV
  for browsing snapshots. Proprietary repository format; no rsync, btrfs, or
  removable-drive support.

#### Btrfs, ZFS / snapshot-focused

- **[btrbk](https://github.com/digint/btrbk)** — btrfs-native snapshot
  management with send/receive for remote transfers. Keeps hourly to yearly
  snapshots, as `retention-rules` does in nbkp. Btrfs-only (no rsync); no
  non-btrfs filesystem support.
- **[Sanoid and Syncoid](https://github.com/jimsalterjrs/sanoid)** — the same
  for ZFS: Sanoid takes, prunes and monitors snapshots by policy, from hourly to
  yearly, and Syncoid replicates them with send/receive. ZFS-only (no rsync):
  both ends need a ZFS pool.
- **[Snapper](http://snapper.io/)** — automated btrfs snapshot creation with
  timeline-based retention and rollback. Local snapshot management only; no
  rsync or remote transfer; no external backup targets.
- **[Timeshift](https://github.com/linuxmint/timeshift)** — system restore via
  rsync + hard links or btrfs snapshots. Targets root filesystem for
  system-level rollback; excludes user data by default; no remote backup.

#### Continuous / real-time

- **[Syncthing](https://syncthing.net/)** — continuous peer-to-peer file
  synchronization across devices. Decentralized (no central server); syncs
  bidirectionally in real time; no snapshots or point-in-time recovery; designed
  for keeping folders in sync rather than creating backups.
- **[Lsyncd](https://lsyncd.github.io/lsyncd/)** — monitors directories via
  inotify and triggers rsync (or other tools) on changes. Daemon-based,
  continuous replication; designed for server-to-server mirroring; no snapshot
  management or removable-drive awareness.

#### Cloud / multi-backend

- **[Rclone](https://rclone.org/)** — syncs files to and between 70+ cloud and
  remote backends (S3, SFTP, Google Drive, etc.). Can transfer server-to-server
  directly; not rsync-based; no btrfs integration or volume detection. nbkp runs
  it for its rclone syncs.

#### Bidirectional sync

- **[Unison](https://github.com/bcpierce00/unison)** — bidirectional file
  synchronization between two hosts. Detects conflicts; requires Unison on both
  sides with matching versions; no snapshots or removable-drive awareness.

#### Enterprise / multi-host

- **[Bacula](https://www.bacula.org/) / [Bareos](https://www.bareos.com/)** —
  enterprise client-server backup with a director, storage daemons, and file
  daemons across multiple hosts. Full multi-server topology; proprietary catalog
  and storage format; significant setup complexity.
- **[Amanda](https://www.amanda.org/)** — network backup orchestrating multiple
  clients from a central server. Designed for tape and disk pools; uses native
  dump/tar; heavier infrastructure than nbkp targets.
- **[UrBackup](https://www.urbackup.org/)** — client-server backup system with a
  web UI for managing image and file backups across multiple machines. Requires
  a dedicated server process; proprietary transfer protocol; no rsync or btrfs
  integration.
- **[Velero](https://velero.io/)** — backup and disaster recovery for Kubernetes
  clusters, snapshotting persistent volumes and cluster resources.
  Kubernetes-specific; not applicable to general-purpose file backups.

### Community

- **[r/Backup](https://www.reddit.com/r/Backup/)** — Reddit community for
  discussing backup strategies, tools, and best practices.

## License

This project is licensed under the
[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) - see the
LICENSE file for details.
