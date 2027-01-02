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
- [ADR-008 — Give each place a UUID, and run only what a lock file recorded](#adr-008--give-each-place-a-uuid-and-run-only-what-a-lock-file-recorded)
  - [Context](#context-7)
  - [Decision](#decision-7)
  - [Rationale](#rationale-7)
  - [Consequences](#consequences-7)
- [ADR-009 — Make the lock a graph of UUIDs without loops, over every endpoint](#adr-009--make-the-lock-a-graph-of-uuids-without-loops-over-every-endpoint)
  - [Context](#context-8)
  - [Decision](#decision-8)
  - [Rationale](#rationale-8)
  - [Consequences](#consequences-8)
- [ADR-010 — Support Borg 2 as an experiment](#adr-010--support-borg-2-as-an-experiment)
  - [Context](#context-9)
  - [Decision](#decision-9)
  - [Rationale](#rationale-9)
  - [Consequences](#consequences-9)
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

## ADR-008 — Give each place a UUID, and run only what a lock file recorded

**Date:** 2027-01-02

**Status:** Accepted

### Context

A sync makes its destination match its source, and deletes the rest. So it
destroys a backup when a name of the config leads to the wrong place:

- **Another drive or folder is there**: another drive is mounted at the path, or
  the path leads to another folder. The sentinels of volumes and endpoints are
  empty files, so any drive that nbkp has prepared passes for any other.
- **The destination gets another source**: the sources of two syncs are swapped,
  or one is edited by mistake. Every place is the right one, and nothing stops
  the sync from replacing one backup with the files of another.

The `.nbkp-dst` of a cloud folder names its syncs, and a restic service has a
`repository-id`. Each protects one kind of place, in its own way.

Two backup tools have met the first mistake:

- **restic** gives each repository a random id when it creates it, and keeps a
  cache for each id. But it does not record which one was at an address. It
  opens whatever repository is there, as long as the password fits. In a
  terminal, it mentions that it made a new cache, and otherwise nothing.
- **Borg 2**, still a beta, has such an id too, and records for each one its
  address and its kind of encryption, outside its cache. It asks when a
  repository moved, and refuses one whose encryption changed. But it finds the
  record *by the id it reads*. Another encrypted repository at the usual
  address, which the same passphrase or key opens, is only one that it does not
  know yet. It records that one without a word. It only asks about an unknown
  one that is not encrypted.

### Decision

- **The lock is about identity, and nothing else:** which real places the names
  of the config lead to, and which source each destination is a copy of.

- **Giving an id is explicit, and recording it is not.** All later checks rely
  on the ids, so a person asks for each. The lock is what nbkp has seen: it
  grows by itself as long as nothing conflicts with what it has. Only ids and
  sources decide that, and never the files that a folder has.

- **A conflict stops the sync, and a person handles it.** nbkp says what
  differs, and names the command that accepts it.

- **Each place has a UUID**, in its sentinel: `.nbkp-vol`, `.nbkp-src` and
  `.nbkp-dst`, on volumes and on services. It is a random one (version 4), which
  `nbkp init` generates. A restic or Borg repository keeps the id that it has.

- **`nbkp.lock`, beside the config, holds what was locked**: the id of each
  volume, endpoint, service folder and repository, and for each destination the
  id of its sources. `repository-id` leaves the config for it.

  ```yaml
  sync-endpoints:
    photos:
      id: 7f3a…
    photos-on-usb:
      id: c41e…
      sources: [7f3a…]           # a copy of photos
  ```

- **A source that cannot hold a sentinel gets its UUID in the lock**, next to
  its address: the servers of databases, git and forges, and a cloud folder that
  is read-only. So `sources` only ever has ids.

  ```yaml
  services:
    shop-db:
      id: a6d3…
      address: db.example.com:5432
  ```

  The run that first uses it, or `nbkp lock`, gives this id, as `nbkp init`
  would have nothing to write there. An address never has a user name or a
  password.

- **Another address under the same name is a conflict.**
  `nbkp lock --service shop-db` accepts it, and says that the same source moved:
  only the address changes in the lock. The id stays, so the destinations need
  nothing. A server that is really another one gets another name in the config,
  and so another id, and its destinations are then a conflict of their own.

- **A destination can have several sources.** A folder on a volume has one, as
  the config refuses a second sync. A cloud folder has several when nbkp proves
  from the filters that its syncs leave each other's files alone, or when
  `unsafe-share-folder-with` says so. A repository can always have several, also
  when it is on a volume, as each sync has its own snapshots there.

  ```yaml
  services:
    my-cloud:
      backup/media:              # its path there, as it has no name
        id: 91b0…
        sources: [7f3a…, d25c…]  # photos and videos
  ```

  nbkp proves it again from the config before each run, so the lock does not
  record why it was safe.

- **Neither the sentinels nor the lock name syncs.** A `.nbkp-dst` holds an id,
  as the other two do, and is not edited afterwards. The config says which of
  its syncs share a folder.

- **A sync runs only without a conflict**: no place that it uses has another id
  than the lock has *for that name*, and its destination is not the copy of
  another source. If not, it is broken, and the others run. A dry run goes on,
  with a warning.

- **Two commands, as giving an id and recording it are two things:**

  | | `nbkp init` | `nbkp lock` |
  |---|---|---|
  | Does | gives an id to each place that has none, and creates its folders and snapshot layout | records the ids that it finds, and the sources of each destination |
  | Writes to | drives and cloud folders | `nbkp.lock` only |
  | Is for | a new place, once | a conflict to accept, and with `--prune`, places that were renamed or removed |
  | Never | replaces an id, or changes the lock | writes to a drive or a cloud folder |

  `nbkp init` replaces `nbkp syncs init`.

  ```bash
  nbkp init                         # only shows what has no id yet
  nbkp init --volume usb            # a drive, also before any sync uses it
  nbkp init --all
  nbkp lock                         # adds what is new, as a run does
  nbkp lock --dry-run               # only shows it, with the conflicts
  nbkp lock --sync photos-to-usb    # accepts the conflicts of a sync
  nbkp lock --volume usb            # or of a drive
  nbkp lock --service shop-db       # or the new address of a service
  nbkp lock --prune                 # removes what is not in the config
  nbkp lock --reset                 # from an empty lock, as a last resort
  ```

- **A run adds to the lock what does not conflict**, before it copies anything,
  and says what it added. It never changes or removes what is there. Neither a
  dry run nor the generated script adds anything.

- **Both are incremental**, as the drives are rarely all there at once. They do
  what they can with the places that they reach, say which ones they did not,
  and succeed. The others keep their entry in the lock. So a setup is completed
  over several times, one drive after the other.

  - The id of a source that is away comes from the lock. When that has none yet,
    the destination gets its id, and its source the next time.
  - A volume that is not there is away. It is not one that lost its sentinel.

- **`nbkp lock --reset` starts from an empty lock**, and records all that it
  reaches. It is for exceptional cases, such as a lock that is for another
  config, and no message suggests it. It compares the result with the former
  lock, and shows what it forgets, such as the places that are away, and each
  place whose id or sources are not the same. `--dry-run` only shows it.

- **`nbkp init` first makes sure that it is on the drive of the config**, as an
  id on the wrong drive makes that one pass from then on. It looks at the whole
  volume before it writes anything there, and writes nothing when one of these
  is not so:

  | It checks | So it refuses |
  |---|---|
  | with a `mount`: that what it names is mounted at the path, and the rest of its `drive`, such as the disk, labels and filesystem | another drive, one that was formatted again, a clone beside its original, an empty folder where the drive is not mounted |
  | with a `path` only: that it is not on the disk of the system | an empty folder where the drive is not mounted, as there is no UUID to tell |
  | the ids in the lock, for that name and for the others | a known place that became another, two paths swapped |
  | that the folder of a source is there, and not empty unless another sync fills it | a typo in a path, a drive without its files |
  | that the same disk is still there, right before it writes | a drive that was swapped or unplugged meanwhile |

- **`nbkp init --all` leaves out what it cannot be sure of**, which has to be
  named, after nbkp has shown what it knows of it:

  - a volume whose drive the config does not identify, as it has a `path` only.
    An image or an encrypted folder is identified by the volume that it is on;
  - a place that has an id in the lock and none in reality;
  - a destination that has files already, or `--allow-existing-files`;
  - such a volume on the disk of the system, which needs `--allow-system-disk`
    too.

- **The drive is checked in the same way before its id is recorded**, by a run
  and by `nbkp lock`.

- **What is a conflict, and what is not:**

  | What nbkp finds | What becomes of it |
  |---|---|
  | a place whose name and id the lock does not have | added |
  | one more sync for a folder that it can share with those that are there | its source is added |
  | a place with another id than in the lock | conflict, accepted by its name |
  | a service with another address than in the lock, and no sentinel | conflict, accepted by its name, and it keeps its id |
  | a place with an id in the lock, and none in reality | conflict: `nbkp init` has to give it one, by its name |
  | a destination whose recorded source has no sync to it any more, and that gets another | conflict, accepted by the name of the sync |
  | an entry whose volume, endpoint, service or service folder is not in the config | the whole run fails, until `nbkp lock --prune` |
  | a destination with several sources, one of which has no sync to it any more, and no new one | the same |
  | a place with the id of another name of the config | a mistake in the config, never accepted |
  | a cloud folder of another sync of the config, which the two cannot share | a mistake in the config, never accepted |

- **The lock has nothing that the config does not have**: no entry, and no
  source of a destination that several share. What is left over says that the
  lock is not the one of this config. So a run fails before it copies anything,
  and so do `preflight check` and `nbkp lock`. They all say to run
  `nbkp lock --prune`. A dry run only warns, and the other commands work. A sync
  that is not `enabled` is still in the config.

- **`nbkp lock --prune` removes that, and nothing else.** It shows it, and needs
  no drive, as it only compares the lock with the config.

- **It never makes way for another source:**

  | Sources in the lock | In the config | What becomes of it |
  |---|---|---|
  | photos, videos | photos | `--prune` removes videos |
  | photos, videos | photos, music | conflict: music may be there instead of videos |
  | photos | music | conflict: the folder is the copy of something else |
  | photos | no sync | kept, as the folder is still a copy of photos |

  Accepting such a conflict, with `nbkp lock --sync`, leaves the sources of the
  config.

- **The mistakes in the config** are such as two paths swapped, or a folder
  copied with its sentinel. Two volumes with the same UUID in `mount` are the
  exception: they are one drive under two names.

- **Both show all that nbkp knows of a drive**: its model, size, filesystem,
  labels and UUIDs, where it is mounted, its free space, and the names of its
  first folders. They neither count files nor add up their sizes.

- **The rest of a sync is not recorded**: its filters, `source-subdir`,
  retention, options and command. They say what to do with the right places.

### Rationale

- **An id, and not the address, says which place it is.** So a new mount path,
  another SSH route or a renamed host needs no locking, and another drive at the
  same path does.
- **A place is looked up by name first**, which is where Borg's check has its
  hole: nbkp knows which id `photos-drive` should have, and so that the one it
  found is wrong, and not new.
- **A run adds to the lock by itself.** The id of a place was given on purpose,
  after nbkp made sure of it. A command to confirm each new entry would be one
  that nobody reads, and then nobody reads the conflicts either.
- **An entry that is left over stops everything, and not one sync**, as it
  belongs to none. It happens right after an edit, when somebody is there, and
  one command settles it.
- **A file beside the config, and not hidden state:** it can be read, reviewed
  and committed, and a new computer gets it with the config. Hidden state would
  be lost with the computer, and everything would then have to be trusted again,
  in the situation where a mistake costs most.
- **A destination is a copy of something.** With another source, it is another
  backup, though its folder is the same. So its source is a part of what it is.
- **The source is recorded by its id, and not by its name.** Renaming it changes
  nothing for the destination. Replacing it does, and that is when a new and
  empty drive would empty the backup.
- **The config says what a person wants, and the lock what it cannot say.**
  Recording filters or retention would ask to confirm an edit that was just
  made. Whoever has to do that each time soon does it without reading, and then
  also locks the wrong drive.
- **Random ids**, as nbkp only compares them. One derived from the name would be
  the same on a replacement drive, and one with the time in it says nothing that
  nbkp uses.
- **No names of syncs in a `.nbkp-dst`**, which those of cloud folders had. The
  lock and the config tell all that the names did within one config. For several
  configs, names would have all their machines edit one file.
- **Two commands, and not one that does both.** A lock that was lost, or a
  second computer with the same config, needs no change on any drive. With one
  command, making the lock again would also prepare any wrong drive that is
  plugged in.
- **`nbkp init` checks more than a run would**, as all later checks rely on the
  id that it writes. The config is the only thing that it can compare with the
  first time, so the more a config says of a drive, the better the check.
- **Incremental, and not all or nothing.** Otherwise a lock could only be made
  with every drive plugged in, and each new drive would need all the others.
- **`--prune`, and not `--reset`, after an edit of the config.** A reset also
  forgets the places that are away. When they are back, they are added as new
  ones, and a wrong drive or another source is not noticed.
- **No signature.** Who can edit the config can edit the lock, or use the key. A
  signature would only stop somebody who can write to the storage and not to the
  computer, and who can delete the backup anyway. nbkp protects from mistakes
  here.
- **`nbkp init`, and not `nbkp syncs init`.** A drive is prepared before there
  is a sync for it, and `syncs init` only looks at the volumes that a sync uses:
  without one, it does nothing.
- **`nbkp lock` suggests a dry run, and does not run it.** It would be safer,
  but takes many minutes for a large config. For the same reason it counts no
  files: what tells drives apart is known at once.
- **Another id or another source is accepted by name only.** Another drive at a
  known path is not something to accept along with others.

### Consequences

- **Every existing setup stops once**, until
  `nbkp init --all --allow-existing-files`. A drive that is away needs it when
  it is next plugged in. Older sentinels are not read.
- **A new setup takes one command**, `nbkp init --all`, and the first run fills
  the lock.
- **Renaming or removing a volume or an endpoint takes one more command**,
  `nbkp lock --prune`, before the next run. Until then no sync runs, also on a
  schedule.
- **A run changes a file beside the config.** When nbkp cannot write it, the
  syncs that need a new entry stop, and the others run.
- **A source that is replaced is locked with its syncs**, since their
  destinations were copies of the former one. `nbkp lock --sync` does both.
- **A wrong filter, `source-subdir` or retention is not noticed**, and can
  delete files or snapshots from the right destination. This needs mechanisms of
  its own, such as a limit on what one run may delete, which are other
  decisions. An endpoint for the folder, rather than a `source-subdir`, gives it
  an id.
- **Whoever keeps the config in a repository copies the lock back to it**, also
  after a run that added to it. When an old one is deployed again, what is new
  is added again, and what changed is a conflict: it fails on the safe side.
- **Two people who lock at once** get a merge conflict in the lock, as in that
  of any package manager.
- **A missing endpoint sentinel becomes an error** once the volume has shown its
  UUID. Today it passes for a drive that is away.
- **The generated script checks the UUIDs too**, with those of the moment it was
  generated.
- **An import from a cloud folder gets a `.nbkp-src`** where nbkp can write one.
  A folder that is read-only is only known by its address, and so are the
  servers of git, forge and database syncs. Their UUID is a name for that
  address, and does not prove what answers there.
- **Two syncs that share a cloud folder can swap their sources** unnoticed, as
  the folder is still a copy of the same two. Recording which sync has which
  source would show it, but every renamed sync would then need locking.
- **A folder that another config writes to is taken like any new one**, as it
  has an id that the lock does not know. A path that leads there by mistake is
  not noticed, and the next run deletes what is in it. Noticing it would take a
  look at the files, or a question for each new destination.
- **After losing the lock, nothing can be compared**, and the next run fills it
  with the places as they are. A copy of the former lock is better.
- **What it does not notice either:** a clone of a whole disk, which has the
  same UUIDs, and a source that lost its files. A limit on deletions would also
  catch the second.
- **What would reopen it:** several people with one storage and no trust in each
  other, which needs signatures.

## ADR-009 — Make the lock a graph of UUIDs without loops, over every endpoint

**Date:** 2027-01-02

**Status:** Accepted. Extends ADR-008, and replaces its rule that a repository
keeps the id that it has.

### Context

Some places are both a source and a destination: a drive that is a relay, a
cloud folder that one sync fills and another one reads, and the originals when a
backup is restored. ADR-008 gives each one id, whatever its role, but left three
gaps:

- **A sync whose two ends are swapped was not a conflict.** The originals have
  no source in the lock, so the backup was added as one. The missing `.nbkp-dst`
  stops this only until the first restore gives them one.
- **A cloud folder did not order the syncs that use it,** and a loop through one
  passed, as only sync endpoints counted.
- **A repository had the id of restic in the lock, and everything else a UUID.**
  So nothing could be recorded as a copy of a repository.

### Decision

- **An endpoint is whatever a sync copies from or to,** on a volume or on a
  service: a sync endpoint, a cloud folder, a repository, a server. The order of
  the syncs, the loops that the config refuses, and the lock all use it.
- **Every entry of the lock has a UUID of nbkp.** Where nbkp cannot write one,
  it makes it up, and the lock has it next to what tells the place from another:
  the `address` of a server, or the `repository-id` of a repository.
  `nbkp lock --service` accepts another one, and the UUID stays.
- **The lock never has a loop.** A new source that is already a copy of the
  destination, directly or through others, is a conflict. `nbkp lock --sync`
  accepts the new direction and removes the former one.
- **Two syncs cannot use one cloud folder in opposite directions between the
  same two places,** also with filters that share no file, as on a volume.

### Rationale

- **The direction is a part of what a backup is.** The same two places with the
  copy going back would put an old state over the only new one.
- **One direction at a time.** With both in the lock, each would pass from the
  first restore on, and the mistake would never be noticed again.
- **The role is not in the lock.** It follows from the syncs and the sources,
  and one more field could only contradict them.
- **A UUID for a repository too,** so that one could be a source later, such as
  for a copy of a repository or a restore, without another format.

### Consequences

- **A restore through a sync takes one more command** each way.
- **A sync that reads a cloud folder is cancelled when the one that fills it did
  not run,** as it is for a relay on a volume.
- **A config with a loop through a cloud folder does not load any more.**

## ADR-010 — Support Borg 2 as an experiment

**Date:** 2027-01-01

**Status:** Accepted

### Context

Borg is, with restic, the most used tool that keeps encrypted and deduplicated
backups. nbkp has restic for that. Borg 1 is stable, and writes to a path or to
a server that has Borg. Borg 2 also writes to cloud storage and through rclone,
and has a new repository format, which Borg 1 repositories are copied into. It
has been in beta since 2022. Each beta can change the commands and the format.

### Decision

- **`borg` is a sync engine** for Borg 2, marked experimental.
- **Borg 1 is not supported.**
- **nbkp runs the beta that its tests run, and any later version.** With an
  older one, the sync is refused before anything is written.
- **Every check and every run prints a warning** when a sync uses Borg.
- **It shares with restic** what is not about the tool: where the repository is,
  its secrets, and that nbkp never creates one.

### Rationale

- **Borg 1 would bring little** that restic does not do, and its support would
  be thrown away with Borg 2: the commands, the exit codes and the format all
  differ.
- **The oldest version that works, and not an exact one.** A newer beta could
  write what the older one cannot read, or take the same command differently,
  and an exact version would stop it. But each beta would then need a release of
  nbkp before anyone could install it, and the same Borg is on servers that nbkp
  does not control. The warning says to read the release notes first.
- **A warning, and not a setting that accepts the risk.** A setting is written
  once and forgotten. The warning stays as long as the risk.

### Consequences

- A user can run a beta that nbkp was never tested with. When one breaks nbkp,
  the oldest version moves to it in the release that repairs it.
- A host with both Borgs gives the second another name, which `program` takes.
- No distribution packages it, so `hosts setup` leaves installing it to the
  user.
- **What would reopen it:** the release of Borg 2.0. Then the warning goes. If
  the betas stop, the engine goes.
