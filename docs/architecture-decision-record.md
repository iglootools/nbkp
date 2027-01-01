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
- [ADR-003 — Unlock VeraCrypt volumes through udisks on Linux, and with VeraCrypt on macOS](#adr-003--unlock-veracrypt-volumes-through-udisks-on-linux-and-with-veracrypt-on-macos)
  - [Context](#context-2)
  - [Decision](#decision-2)
  - [Rationale](#rationale-2)
  - [Consequences](#consequences-2)
- [ADR-004 — Narrow a broad udisks permission by what each request says](#adr-004--narrow-a-broad-udisks-permission-by-what-each-request-says)
  - [Context](#context-3)
  - [Decision](#decision-3)
  - [Rationale](#rationale-3)
  - [Consequences](#consequences-3)
- [ADR-005 — Split the config with directories, not with includes](#adr-005--split-the-config-with-directories-not-with-includes)
  - [Context](#context-4)
  - [Decision](#decision-4)
  - [Rationale](#rationale-4)
  - [Consequences](#consequences-4)
- [ADR-006 — Take in-place snapshots with a sync of their own, where the config asks for them](#adr-006--take-in-place-snapshots-with-a-sync-of-their-own-where-the-config-asks-for-them)
  - [Context](#context-5)
  - [Decision](#decision-5)
  - [Rationale](#rationale-5)
  - [Consequences](#consequences-5)
- [ADR-007 — Run restic itself, and not a wrapper around it](#adr-007--run-restic-itself-and-not-a-wrapper-around-it)
  - [Context](#context-6)
  - [Decision](#decision-6)
  - [Rationale](#rationale-6)
  - [Consequences](#consequences-6)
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

## ADR-003 — Unlock VeraCrypt volumes through udisks on Linux, and with VeraCrypt on macOS

**Date:** 2026-12-26

**Status:** Accepted

### Context

A VeraCrypt volume can be opened on Linux, macOS and Windows, which neither LUKS
nor an encrypted disk image can. nbkp has to open one as it does the others: as
a normal user, with nobody there to answer, and without showing the password to
other users of the host.

### Decision

- On Linux, the `udisks` engine unlocks them. nbkp calls the D-Bus interface of
  udisks itself, through `systemd-stdio-bridge`.
- On macOS, a `veracrypt` engine runs VeraCrypt, in the build that uses FUSE-T.
  It opens volumes in files only.
- `encryption.type` names the kind of encryption of a volume on Linux, and is
  required.

### Rationale

- **udisks needs no root,** and hosts that mount drives for nbkp have it
  already. VeraCrypt itself and cryptsetup both need root on Linux.
- **`udisksctl` cannot do it:** it has no option for a PIM, and udisks ignores
  the password it passes for such a volume. `busctl` and `gdbus` would show the
  password in their arguments. `systemd-stdio-bridge` comes with systemd and
  takes it on stdin.
- **FUSE-T rather than macFUSE:** macFUSE is a kernel extension, and few users
  want to lower the security of their Mac to allow one.
- **Files only on macOS:** a drive belongs to root there.

### Consequences

- **A host needs `/etc/udisks2/tcrypt.conf`,** or udisks leaves these volumes
  alone. Preflight reports it.
- **Volumes that use Argon2id do not unlock on Linux** until a cryptsetup that
  knows it is released and in the distributions.
- **What would reopen it:** a `udisksctl` that takes a PIM, or a way for a
  normal user to open a drive on macOS.

## ADR-004 — Narrow a broad udisks permission by what each request says

**Date:** 2026-12-26

**Status:** Accepted

### Context

The polkit rule that nbkp asks users to install grants only what a backup needs.
udisks has no permission that is narrow enough for two features:

- **Logical volumes** need `lvm2.manage-lvm`, which also allows to delete any
  logical volume of the host.
- **Partitions inside an encrypted volume** need `open-device-system`, which
  allows to read and write any disk of the host. That amounts to being root.

polkit runs the rule for each request, with details that udisks gives: a message
that says what is asked for, and the device. udisks documents these details as
not stable.

### Decision

- Both features are supported, and a host is granted such a permission only when
  one of its volumes needs it.
- **For logical volumes,** the rule allows only the messages for activating and
  deactivating one.
- **For partitions inside an encrypted volume,** the rule allows only the
  devices whose UUID, as the kernel has it, is that of a container in the
  config.

### Rationale

- **It fails closed.** If udisks changes a detail, it refuses the request. The
  backup then fails with an error, and nothing more is allowed.
- **The details have been the same since udisks 2.9.4,** the oldest version that
  was checked.
- **A warning instead would leave the choice to the user,** who then has to
  accept a backup account that amounts to root to get the feature.
- **The name of the device is not enough.** A label or `crypttab` can change it.

### Consequences

- **The rule names LUKS containers,** those with a `volume-uuid` only. Another
  one needs the setup of the host again.
- **A VeraCrypt volume has no UUID,** so with one, the rule allows any unlocked
  VeraCrypt volume of the host.
- **What only mounts and unlocks is not narrowed to devices.** See
  [Why polkit-only](internals.md#why-polkit-only).
- **LVM thin snapshots stay out.** The permission was only one of the reasons in
  ADR-001, and the others remain.

## ADR-005 — Split the config with directories, not with includes

**Date:** 2026-12-28

**Status:** Accepted

### Context

A config can have hundreds of entries that a script generates, such as a sync
for each of many cloud accounts. In `syncs.yaml`, the script had to replace the
part between two comments of a file that a person edits.

### Decision

Every `*.yaml` file of `disks.d/` and `syncs.d/` adds its entries to those of
`disks.yaml` and `syncs.yaml`. An entry in two files is an error.

### Rationale

- **The config is a directory already.** What is in it is the config, with
  nothing else to declare, and a script owns its file.
- **An `include` list in the main files** would report a file that is missing.
  It is a second place to say what the directory says, and each generated file
  would need an edit of a file that a person wrote.
- **Generators that nbkp runs itself** are never out of date. But one that fails
  would stop every command, and what it generates would run before anybody could
  read it, although it decides what a sync deletes.
- **Two directories, not one,** so that the commands about the drives work while
  a file about the syncs is broken.

### Consequences

- **A file that is missing goes unnoticed,** and so do its syncs.
- **What would reopen it:** entries that have to change between two runs with
  nobody to run the script. An executable file in these directories could then
  be a generator.

## ADR-006 — Take in-place snapshots with a sync of their own, where the config asks for them

**Date:** 2026-12-28

**Status:** Accepted

### Context

A sync that runs for an hour copies files that change meanwhile, and a file
deleted by mistake is only in the backup, which may be out of reach. A snapshot
of the folder, on its own volume, answers both.

The same goes for a folder that a sync fills and that people use too, such as
mirrors from GitHub. `snapshots` would turn it into a list of versions.

It was possible already with an extra rsync sync into a folder beside the first,
which takes the space of a full copy, and one more endpoint and sync for each
folder. Few would write that.

### Decision

- **`in-place-snapshots` on a volume,** or on a sync endpoint, asks for them.
- **nbkp adds the sync that takes the snapshot** when it loads the config, and
  the syncs that read the folder read the snapshot.
- **They apply to any folder without `snapshots`,** whether a sync writes it,
  reads it, or neither.
- **They are taken after a sync wrote the folder,** and before others read it.
- **They are off until asked for.** `preflight check` suggests them where the
  filesystem can take them.
- **They go in one folder of the volume,** `.nbkp-snapshots` unless the config
  names another.
- **Only the engines that share data without sharing files:** `btrfs`, `zfs` and
  `reflink`.

### Rationale

- **A sync of its own needs no new rules.** Order, failures, retention, `latest`
  and the generated script already handle a chain of syncs. A step inside each
  sync would take one snapshot per reader, and two backups of a folder could
  differ.
- **One setting for a volume** covers the folders added later. The user does not
  repeat an endpoint and a sync for each.
- **After the sync that writes, not before.** The version from before is the
  snapshot of the last run already. Taken after, it also gives the next syncs a
  complete folder to read, even when a later run fails halfway.
- **Named after where they are,** not after sources: a folder that a sync writes
  can have them, and one that no sync uses.
- **Not on by default.** They hold on to the space of deleted files, need a
  place on the user's own drive, and btrfs and ZFS need root to prepare it.
- **Not inside each folder,** as `photos/.nbkp`. It would mix nbkp's files with
  the user's in every folder. A whole volume leaves no choice, so there the name
  has to be one that every sync leaves out.
- **Not hard links.** A program that edits a file in place would change the
  snapshot with it. The snapshot would be wrong without anybody noticing.
- **Not APFS's own snapshots,** which would be of one moment: a normal user
  cannot take them for one volume, nor read them without mounting them
  ([Which snapshots nbkp leaves out](internals.md#which-snapshots-nbkp-leaves-out)).

### Consequences

- **`reflink` snapshots are not of one moment,** so on a Mac and on XFS the
  protection is weaker than on btrfs and ZFS. The documents and the suggestion
  say so. `preflight check` also suggests `btrfs` to who uses `reflink` on
  btrfs, unless `suggest-stronger-engine: false` says that this is a choice.
- **A failed snapshot cancels the backup of its folder.** A backup of files in
  use, without a word, is what the setting is there to avoid.
- **Names such as `snapshot-photos` appear in what nbkp prints** without being
  in the config, and cannot be used there.
- **What would reopen it:** a way for a normal user to take and mount a snapshot
  of one APFS volume.

## ADR-007 — Run restic itself, and not a wrapper around it

**Date:** 2027-01-01

**Status:** Accepted

### Context

A copy in the cloud has to be encrypted, and should keep older versions. An
rclone sync to a `crypt` remote does the first. For the second it depends on the
versions that the provider keeps, which `crypt` makes hard to browse, and a file
that is renamed is uploaded again. restic does both, and stores each piece of
data once.

Two tools run restic from a configuration file:
[resticprofile](https://github.com/creativeprojects/resticprofile) and
[autorestic](https://github.com/cupcakearmy/autorestic). nbkp's rule is to use
the building blocks that exist, so either could be what it runs.

### Decision

- **`restic` is a sync engine**, which runs the `restic` command.
- **No support for resticprofile or autorestic**, and no recipe that runs one in
  a command sync.
- **Retention is restic's**: nbkp passes the rules to `restic forget`.
- **The password is required**, and nbkp never creates a repository by itself.

### Rationale

- **restic is the building block.** Most of what the wrappers add, nbkp does
  already, for every engine: a config file, retention, secrets, and checks
  before a run. What it lacks, such as creating the schedules, is worth having
  for every engine too, and not for restic alone. With one of them below nbkp, a
  user would write two configurations for one backup, and nbkp would know
  neither the repository nor why a run failed.
- **resticprofile is well maintained**, and a good choice for someone who only
  uses restic. That is the reason to leave it on its own, not to run it.
- **autorestic is hardly maintained**: its last release, 1.8.3, is from August
  2024.
- **Not a command sync either.** That is for tools nbkp has no engine for. It
  could not tell a repository out of reach from a wrong password, nor keep
  `latest`, a symlink, from being backed up as an empty snapshot.
- **Not nbkp's own retention.** It would have to list and delete the snapshots
  of a format that is restic's.

### Consequences

- The syncs of one config can use rsync, rclone and restic side by side, with
  one order and one report.
- A restic repository is the first backup of nbkp that is not plain files: it
  needs restic, and its password, to be restored.
- nbkp follows restic's options and exit codes, and needs a recent version.
- **What would reopen it:** a feature of resticprofile that restic users need,
  and that is not about configuring or scheduling.
