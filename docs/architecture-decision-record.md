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
- [ADR-002 — Unlock volumes on macOS with `diskutil`, as a mount engine](#adr-002--unlock-volumes-on-macos-with-diskutil-as-a-mount-engine)
  - [Context](#context-1)
  - [Decision](#decision-1)
  - [Rationale](#rationale-1)
  - [Consequences](#consequences-1)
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

## ADR-002 — Unlock volumes on macOS with `diskutil`, as a mount engine

**Date:** 2026-12-26

**Status:** Accepted

### Context

nbkp unlocked and mounted drives on Linux only, through udisks2. On a Mac,
encrypted drives and disk images had to be opened by hand before a run.

A solution has to fit how nbkp works:

- **It runs as a normal user.**
- **It runs unattended.** Only the keyring may ask something.
- **What is particular to a system can be removed** without touching the rest.

### Decision

- Mounting is behind engines, as snapshots and syncs are, and a volume names its
  engine: `udisks`, `apfs` or `disk-image`.
- The two engines for macOS run `diskutil`, for the volumes of the Mac nbkp runs
  on.
- Only recent versions of macOS are supported, from 26 on.

### Rationale

- **`diskutil` unlocks both without `sudo`,** and reads the passphrase on stdin.
- **`hdiutil attach` was the alternative for images,** and works on older
  versions. It is left out so that both engines mount and unmount in the same
  way, and because its manual on macOS 27 calls it deprecated. `hdiutil info`
  stays, since it is the only command found that lists the attached images
  without opening one.
- **The engine is named rather than guessed from the system,** because a drive
  and a disk image on the same Mac need different ones anyway.
- **A separate utility,** as first imagined, would have had to share the
  credentials, the checks and the cleanup after a failure with nbkp.

### Consequences

- **`engine` is required for a local volume.** A remote one can only have
  `udisks`, which is its default.
- **A dialog that a new version of macOS adds makes the run fail** after a time
  limit, instead of hanging.
- **What would reopen it:** a macOS without `hdiutil info`, or somebody who
  needs the encrypted volumes of a remote Mac.
