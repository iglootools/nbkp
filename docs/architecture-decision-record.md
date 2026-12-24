# Architecture Decision Record

The decisions that shaped nbkp and that someone would otherwise argue about
again. Entries are appended, newest at the bottom, and are not edited: a new
entry supersedes an old one.

<!-- toc -->
**On this page**

- [ADR-001 — Support btrfs, ZFS, reflink and hard-link snapshots, and leave out bcachefs and LVM thin](#adr-001--support-btrfs-zfs-reflink-and-hard-link-snapshots-and-leave-out-bcachefs-and-lvm-thin)
  - [Context](#context)
  - [Decision](#decision)
  - [Rationale](#rationale)
  - [Consequences](#consequences)
<!-- tocstop -->

## ADR-001 — Support btrfs, ZFS, reflink and hard-link snapshots, and leave out bcachefs and LVM thin

**Date:** 2026-12-24

**Status:** Accepted

### Context

nbkp took snapshots with btrfs, and with hard links on any other filesystem.
Four more ways were considered: bcachefs, XFS, OpenZFS, and LVM thin volumes.

An engine has to fit how nbkp works:

- **It runs as a normal user.** Root may prepare a destination once, but not act
  in each run.
- **`latest` and `snapshots/` can be read at any time,** also after a reboot and
  by a sync that nbkp runs on another day.
- **The snapshot covers one destination,** a directory of a volume, not the
  volume.
- **It can be tested,** against the real filesystem, in CI at least.

### Decision

Four engines: `btrfs`, `zfs`, `reflink` (XFS, and APFS on a Mac) and
`hard-link`. bcachefs and LVM thin are left out.

### Rationale

**ZFS** meets all four. `zfs allow` lets a normal user take and delete the
snapshots of one dataset, and ZFS shows them in a directory of it.

**XFS** has no snapshots. It can clone files, which gives the same saving for
files that do not change, needs no permission, and works on APFS too.

**bcachefs** would fit: the owner of a subvolume can take and delete its
snapshots, with no mount option. What it lacks is a way to get it:

- Linux 6.18 [removed it](https://lwn.net/Articles/1040120/). It is now a module
  built outside the kernel, and built again for every new kernel. When that
  build fails, the drive cannot be mounted, which is a poor property for a
  backup.
- In December 2026, Debian 13 and Ubuntu 26.04 do not package it. openSUSE
  Tumbleweed ships a built module, and Arch one that is built on the user's
  machine.

**LVM thin** does not fit. `udisks2-lvm2` does let a normal user take such
snapshots, but:

- A snapshot is a block device, to activate and mount before it can be read.
  `latest` would point to nothing after a reboot.
- It covers a whole logical volume, so each destination would need its own.
- XFS refuses to mount one beside its original without the `nouuid` option,
  which udisks does not allow by default.
- The permission to take snapshots is `org.freedesktop.udisks2.lvm2.manage-lvm`,
  which also allows deleting any logical volume of the host.

### Consequences

- **On bcachefs, use `hard-link`.** It can clone files too, but the `reflink`
  engine accepts only the filesystems it is tested on.
- **On an LVM volume, use the engine of the filesystem on it.**
- **ZFS is tested in CI only,** since neither macOS nor Docker Desktop has it.
- **An engine is a package of `nbkp/snapshotengine/`** and writes to `staging/`
  before it snapshots it, as `btrfs`, `zfs` and `reflink` do. That keeps the
  cost of adding one low.
- **What would reopen it, for bcachefs:** its return to the kernel, or a package
  in Debian or Ubuntu that brings the module. For LVM thin: nothing foreseen,
  since the reasons are in how it works.
