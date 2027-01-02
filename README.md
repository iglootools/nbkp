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

[![asciicast](https://asciinema.org/a/9TfDFADSMmG0TsjX.svg)](https://asciinema.org/a/9TfDFADSMmG0TsjX)

To try it without installing anything but Docker:

```bash
docker compose -f https://github.com/iglootools/nbkp.git#main:demo run --rm demo
```

This seeds a demo, backs it up and leaves you in a shell to go on. It needs no
special rights. `demo-privileged` in place of `demo` also shows encrypted and
removable drives, but needs a container as powerful as root on your computer.
[What each shows](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/demo.md#see-it-live-with-docker-compose).

<!-- toc -->
**On this page**

- [Installation](#installation)
- [Usage](#usage)
- [Tutorials](#tutorials)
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

## Tutorials

Each goes from an empty config to a backup that runs:

- [A laptop, a NAS and a USB drive](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/home-nas.md)
  — the one to start with
- [Encrypted drives that you plug in](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/encrypted-drives.md)
  — unlocked for the run, then locked again
- [A Raspberry Pi backup hub](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/raspberry-pi-hub.md)
  — a laptop, its USB drives and your GitHub repositories, backed up to
  LUKS-encrypted btrfs drives and to the cloud. One drive passes what it
  receives on to the others
- [Photos on a second drive and on MEGA](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/mega.md)
  — one folder for each group of people, with snapshots
- [Documents in the cloud](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/README.md#documents-in-the-cloud-encrypted)
  — encrypted before they leave your computer, in the free storage of Backblaze
  B2, Infomaniak kDrive or MEGA
- [Everything at once, with the demo](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/demo.md)
  — most kinds of syncs, drives and snapshots, on a backup server in Docker

[All the tutorials](https://github.com/iglootools/nbkp/blob/main/docs/tutorials/README.md)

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
  [tools that back up many machines](https://github.com/iglootools/nbkp/blob/main/docs/related-projects.md#backing-up-many-machines).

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
- Snapshots are for volumes only -- an rclone copy in cloud storage is the
  latest one, unless the provider keeps versions itself. A restic repository has
  its own snapshots.
- Generated scripts (`nbkp sh`) handle rsync syncs only, and the snapshots of
  their sources.
- GitHub, GitLab and Forgejo backups hold the repositories, their LFS files and
  their wikis, not issues or pull request discussions.
- No bidirectional sync -- one-way copies, on purpose.
  [Tools that keep folders the same](https://github.com/iglootools/nbkp/blob/main/docs/related-projects.md#keeping-folders-the-same)
  work well beside nbkp.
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

nbkp runs rsync, git, rclone, restic and other tools, and leaves the copying to
them. Other projects solve the same problem in another way, such as rsnapshot,
Back In Time, BorgBackup and btrbk, or do part of nbkp's job for a single tool,
such as resticprofile, autorestic and Backrest for restic.

[Related Projects](https://github.com/iglootools/nbkp/blob/main/docs/related-projects.md)
describes each of them: the ones nbkp integrates and what it adds to them, the
ones it does not, and why. It also says when one of them would suit you better.

### Community

- **[r/Backup](https://www.reddit.com/r/Backup/)** — Reddit community for
  discussing backup strategies, tools, and best practices.

## License

This project is licensed under the
[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) - see the
LICENSE file for details.
