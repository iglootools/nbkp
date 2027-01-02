# Internals

How nbkp works at runtime: execution flow, mount lifecycle, pre-flight
validation, snapshot management, and the design decisions behind them. For users
and contributors who want to understand what happens when nbkp runs, or audit
the external commands it invokes.

For the domain model (volumes, endpoints, syncs, snapshots), see
[Domain](./domain.md); for every config field, see the
[Configuration Reference](./config-reference.md). For the module dependency
graph, see [Architecture](./architecture.md).

<!-- toc -->
**On this page**

- [Runtime Behavior](#runtime-behavior)
  - [Snapshot Lifecycle](#snapshot-lifecycle)
  - [The `latest` Symlink](#the-latest-symlink)
  - [The Run Lock](#the-run-lock)
  - [Volume Mount Management](#volume-mount-management)
  - [Pre-flight Checks](#pre-flight-checks)
  - [How nbkp Tells Drives and Folders Apart](#how-nbkp-tells-drives-and-folders-apart)
  - [Endpoint Filtering](#endpoint-filtering)
  - [Shell Script Generation](#shell-script-generation)
  - [Outputs](#outputs)
  - [Command Syncs](#command-syncs)
  - [Git Syncs](#git-syncs)
  - [Forge Syncs](#forge-syncs)
  - [rclone Syncs](#rclone-syncs)
  - [restic Syncs](#restic-syncs)
  - [Borg Syncs](#borg-syncs)
  - [Database Syncs](#database-syncs)
  - [Using a Service by Hand](#using-a-service-by-hand)
  - [Rsync Defaults](#rsync-defaults)
  - [How the SSH key is chosen](#how-the-ssh-key-is-chosen)
  - [Retries](#retries)
  - [How nbkp names a drive](#how-nbkp-names-a-drive)
  - [The Page of the Backup Graph](#the-page-of-the-backup-graph)
- [External Commands Reference](#external-commands-reference)
  - [Credentials](#credentials)
  - [Preflight checks](#preflight-checks)
  - [Rsync synchronization](#rsync-synchronization)
  - [Flushing to the disk](#flushing-to-the-disk)
  - [Command syncs](#command-syncs-1)
  - [Git syncs](#git-syncs-1)
  - [rclone syncs](#rclone-syncs-1)
  - [restic syncs](#restic-syncs-1)
  - [Borg syncs](#borg-syncs-1)
  - [Database syncs](#database-syncs-1)
  - [Btrfs snapshot operations](#btrfs-snapshot-operations)
  - [ZFS snapshot operations](#zfs-snapshot-operations)
  - [Reflink snapshot operations](#reflink-snapshot-operations)
  - [Hard-link snapshot operations](#hard-link-snapshot-operations)
  - [Symlink management](#symlink-management)
  - [Mount management](#mount-management)
  - [Ids of volumes and folders](#ids-of-volumes-and-folders)
  - [The picture and the video of the backup graph](#the-picture-and-the-video-of-the-backup-graph)
  - [Scripts for drives](#scripts-for-drives)
  - [SSH transport](#ssh-transport)
<!-- tocstop -->

## Runtime Behavior

Domain rules — sentinels and the active/inactive distinction, the backup graph
(execution order and failure propagation), and the meaning of snapshots — are
described in [Domain](./domain.md). This document covers how they are carried
out.

### Snapshot Lifecycle

Every snapshot engine follows the same directory layout and lifecycle. Snapshot
directories are named with ISO 8601 UTC timestamps (e.g.
`2026-03-06T14:30:00.000Z`). On macOS local volumes, colons are replaced with
hyphens (`2026-03-06T14-30-00.000Z`) because APFS/HFS+ forbids colons in
filenames — the OS silently converts them to slashes, corrupting the directory
name.

```text
{destination}/
  latest           → symlink to the most recent complete snapshot
  snapshots/
    2026-03-06T14:30:00.000Z/
    2026-03-05T10:00:00.000Z/
    ...
  staging/         (all but hard-link — what the sync writes to)
```

#### Which engine for which filesystem

| Filesystem | Engine | Why |
|---|---|---|
| btrfs | `btrfs` | Atomic, read-only snapshots a normal user can take and delete |
| ZFS on Linux | `zfs` | The same, once root has delegated the permissions |
| XFS | `reflink` | It has no snapshots of its own, but can clone files |
| APFS, on a local macOS volume | `reflink` | Files that share their data, as on XFS. Its own snapshots are [left out](#which-snapshots-nbkp-leaves-out) |
| ext4 and others with hard links | `hard-link` | It needs nothing else of the filesystem |

#### Which snapshots nbkp leaves out

nbkp runs as a normal user. Root may prepare a destination once, but not act in
each run. So the first question about any kind of snapshot is whether a normal
user can take one, and for most of these the answer is no, or not safely:

| Snapshots | Can a normal user take them? | What else is in the way | Engine to use there |
|---|---|---|---|
| NILFS2 | No, only root | Each one has to be mounted before it can be read | `hard-link` |
| APFS's own, through the system call | No: root, and [an entitlement](https://keith.github.io/xcode-man-pages/fs_snapshot_create.2.html) that Apple grants on request | They cover a whole volume, and have to be mounted | `reflink` |
| APFS's own, through `tmutil localsnapshot` | Yes, but not of one volume | It snapshots every volume Time Machine backs up, macOS decides when to delete the result, and they have to be mounted | `reflink` |
| LVM thin | Only with a permission that also allows deleting any logical volume of the host | They cover a whole volume, and have to be mounted | that of the filesystem on the volume |
| bcachefs | Yes | It is no longer in the kernel, and most distributions do not package it | `hard-link` |
| NTFS's own, the shadow copies of Windows (VSS) | No, only an administrator of Windows | They cover a whole volume, and Linux can neither take nor delete them: [details](#shadow-copies-of-windows) | `hard-link` in WSL2, [none on Linux yet](#ntfs-on-linux) |

- **Why a snapshot that has to be mounted does not fit:** `latest` would point
  to nothing after a reboot.
- **For bcachefs and LVM thin**,
  [ADR-001](architecture-decision-record.md#adr-001--support-btrfs-zfs-reflink-and-hard-link-snapshots-and-leave-out-bcachefs-and-lvm-thin)
  has the details, and what would reopen the question.

#### Shadow copies of Windows

The Volume Shadow Copy Service (VSS) takes the snapshots of NTFS. It is a
service of Windows, not a part of the filesystem that another system could use,
and it fails what nbkp
[needs of an engine](guidelines/snapshot-engines.md#check-that-a-normal-user-can-take-the-snapshots):

- **Only an administrator can take or delete one.** nbkp never runs as root, and
  a run cannot wait for somebody to accept a prompt of Windows.
- **Linux cannot take one at all.**
  [libvshadow](https://github.com/libyal/libvshadow) reads those that Windows
  took, and the drivers of Linux know nothing of them. What Linux writes to the
  volume may damage those already there.
- **Each covers a whole volume,** not one destination.
- **On Linux, each has to be mounted before it can be read,** so `latest` would
  point to nothing after a reboot.
- **Windows deletes the oldest by itself** when the space set aside for them is
  full, whatever `retention-rules` says.

Nothing foreseen would reopen this, since the reasons are in how VSS works.
Reading a Windows drive from a shadow copy, so that files in use are copied
whole, would be another feature. It needs an administrator too.

#### NTFS on Linux

NTFS is not supported on Linux yet, neither for a drive that nbkp creates nor
for snapshots. Windows drives in WSL2 are another matter: Windows itself writes
to them, and `hard-link` [works there](installation.md#windows-in-wsl2).

The filesystem has what the `hard-link` engine needs. Linux has three drivers
for it, tried by hand in January 2027 on Ubuntu 26.04, with its kernel 7.3:

| | `ntfs`, new in Linux 7.1 | `ntfs3` | `ntfs-3g` |
|---|---|---|---|
| Hard links, and symlinks such as `latest` | Yes | Yes | Yes |
| Keeps permissions, so that snapshots share unchanged files | Yes | Yes | Only with an option, such as `acl` |
| A drive pulled out during a sync | Mounts again, but read-only with errors in 1 of 4 tries | Most often refuses to mount until root repairs it. The driver also crashed in the kernel | Not tried |

In every try where the drive could be read again, the older snapshot was whole.
What is in the way is the rest:

- **A pulled drive may need root to repair it.** The new driver does not replay
  the journal of NTFS: it checks it, then empties it. ext4, in the same test,
  always mounted again by itself.
- **The names of the snapshots are refused.** udisks mounts NTFS with
  `windows_names`, which forbids the colons of `2026-03-06T14:30:00.000Z`, with
  all three drivers. An entry in `/etc/fstab` does not have that option, but
  `ntfs3` refuses colons without it too, on Linux 7.3 and not on 7.0.
- **CI cannot test the new driver.** Its runners and the test VMs have Linux
  7.0.
- **The new driver is not the one that gets used.** udisks prefers `ntfs3`, and
  `mount -t ntfs` starts `ntfs-3g` where that is installed.

Until then, preflight refuses hard-link snapshots where their names cannot be
created (`VOL_REFUSES_SNAPSHOT_NAMES`), as the sync would otherwise fail
halfway. It finds out by creating an empty directory in the destination, and
removing it: each driver answers a lookup of such a name as of any other, and
`ntfs-3g` does not show its options. This is the only check that writes to a
destination, so it runs only on the filesystems that may refuse, and where the
sentinel is there.

What we wait for, before trying again:

1. The new driver replays the journal, or a drive pulled out during a sync
   otherwise mounts again without a repair.
2. The runners of GitHub have Linux 7.1 or later.
3. udisks mounts NTFS with the new driver.

nbkp then has to name snapshots without colons there, as it does on a Mac, and
`disks create-script` has to format a drive as NTFS. Until then, use exFAT
without snapshots for a drive shared with Windows, or a
[disk image](usage.md#a-disk-image-on-a-drive) on it to have them.

#### How each engine works

**Btrfs flow** — Rsync writes to a `staging/` subvolume. After a successful
sync, a read-only btrfs snapshot is created at `snapshots/{timestamp}`, and the
`latest` symlink is updated.

**ZFS flow** — `staging/` is a dataset of its own, mounted there, and Rsync
writes to it. After a successful sync, `zfs snapshot` takes a read-only snapshot
of it, named by the timestamp, and `latest` is updated.

- **`snapshots` is a symlink** to `staging/.zfs/snapshot`, the only place where
  ZFS shows the snapshots of a dataset. Everything that reads snapshots,
  `latest` included, then finds them where the other engines put theirs. ZFS
  mounts each one when something first reads it, and unmounts it later by
  itself.
- **The dataset is looked up from `staging/`** (`zfs list`) each time, so the
  configuration does not name it. When none is mounted there, `zfs list` answers
  with the one above, whose snapshots would be the wrong ones. So preflight
  requires `staging/.zfs/snapshot`, which only the root of a dataset has.
- **`snapdir` must stay `hidden`,** its default. `visible`, a sync that deletes
  what the source does not have would try to delete `.zfs`. `disabled`, the
  snapshots could not be read.
- **Each `zfs` command gets ten minutes.** When the drive is pulled out, ZFS
  makes a command wait until the drive is back and `zpool clear` has run, and
  nothing can stop the command meanwhile, not even `SIGKILL`. So nbkp stops
  waiting, fails the sync, and leaves the command behind. It may still complete
  later: the snapshot then appears, complete, and is pruned in its turn like any
  other.
- **No root:** `zfs allow` delegates `snapshot`, `destroy` and `mount`. Without
  `mount`, ZFS refuses to destroy a snapshot. Preflight reports a permission
  that nobody has. It accepts what it cannot be sure of, such as a permission
  set or another user's, and the snapshot then fails with ZFS's own message.
- **A snapshot in use is not deleted,** for instance when a shell is in it:
  pruning records a warning, and the next run tries again.

**Reflink flow** — Rsync writes to a `staging/` directory. After a successful
sync, `cp` clones it into a new `snapshots/{timestamp}/` directory: the files
are new ones that share their data with those of `staging/`, and the filesystem
copies a block only when one side changes it. Then `latest` is updated.

- **The clone is asked for, never assumed.** GNU `cp` gets `--reflink=always`,
  which fails where it cannot clone. macOS's `cp -c` copies the data instead,
  without a word, so preflight refuses a filesystem not known to support it.
- **Only tested filesystems are accepted:** xfs, btrfs, and apfs on a local
  macOS volume (`REFLINK_FILESYSTEMS`). Preflight also asks `xfs_info` whether
  an XFS filesystem was formatted with reflinks. Without `xfs_info` it assumes
  so, and `cp` then fails the sync if it was not.
- **It is not atomic,** unlike a btrfs snapshot. When `cp` fails, the partial
  snapshot is removed, and orphan cleanup handles what an interruption leaves.
- **The snapshots are ordinary writable directories,** as with hard links, but
  they share data and not files: an edit in one does not reach the others.

**Hard-link flow** — Rsync writes directly into a new `snapshots/{timestamp}/`
directory, using `--link-dest` to hard-link unchanged files from the previous
snapshot (saving disk space). On success, the `latest` symlink is updated. No
special filesystem commands are needed for creation or pruning.

**In-place snapshots** — The same engines capture a folder where it is, instead
of a `staging/`: see [below](#in-place-snapshots).

**Pruning** — When `retention-rules` is set, `run` deletes the snapshots that it
does not keep after each sync. The `snapshots prune` command does the same on
demand.

- **The snapshot `latest` points to is never deleted.** If `latest` exists but
  cannot be read, pruning stops with an error rather than lose that protection.
- **Each rule of `retention-rules` chooses on its own,** and a snapshot stays
  when one of them chose it. `last` takes the newest snapshots. The others take
  the last one of each hour, day, week, month, quarter or year, for as many of
  these as the rule says, or for `all` of them. `within` takes every snapshot of
  a duration.
- **The last of a period,** so the one of March has the files as they were at
  its end. The one of the current period changes with each run until the period
  is over.
- **The oldest snapshot too, until a rule has as many as it says.** Otherwise
  `monthly: 12` would hold a single snapshot for the first month.
- **`within` counts back from the latest snapshot,** not from now. On a drive
  that was away for longer, every snapshot would otherwise be too old. Its
  months and years are those of the calendar: a month before March 31 is the
  last day of February.
- **Periods without a snapshot do not count.** Counted from today, the months
  that a drive spent unplugged would push out the history it holds, on the first
  run after it is back.
- **Periods are in UTC, and weeks are ISO weeks,** from Monday. The choice then
  depends on the names of the snapshots only, not on the time zone of the
  machine that prunes.
- **The generated script chooses in `awk`,** since `date` does not compute weeks
  the same way on macOS and Linux. `test_prunable_snapshots.py` compares it with
  nbkp.
- **Snapshots newer than the one `latest` points to are left alone:** they are
  neither counted by a rule nor deleted. Failed syncs leave them behind,
  possibly incomplete, and counting them would push complete snapshots out.
  Orphan cleanup removes the hard-link and reflink ones.
- **A deletion that fails partway** still reports the snapshots already deleted:
  `pruned_paths` in `run`, `deleted` in `snapshots prune`, whose `kept` is then
  counted afresh.
- **A count that fails after the deletions** becomes the result's error. The
  number kept is then unknown (`kept`: `null` in JSON, `?` in the table), never
  0.
- **A btrfs snapshot's read-only flag is cleared before it is deleted,** as
  `user_subvol_rm_allowed` requires. If the delete then fails, nbkp sets the
  flag again, so a snapshot that stays is never left writable. The error message
  says whether restoring the flag worked; the generated script logs a warning
  when it did not.

**Orphan cleanup** — Before each run, a hard-link or reflink sync removes its
orphans: snapshot directories (`snapshots/{timestamp}/`) that a failed sync left
behind. Which directories count as orphans depends on `latest`:

| `latest` | Orphans | Why |
|---|---|---|
| points to a snapshot | the snapshot directories newer than it | a failed sync left them, possibly incomplete |
| points to `/dev/null` | every snapshot directory | no sync has completed yet; a first run interrupted before `latest` moved leaves a partial snapshot, which would otherwise sort before the next complete one and pass for complete |
| is absent | none: nothing is deleted, and an `orphan-cleanup` warning is recorded | nbkp never removes the link (`init` points it at `/dev/null`), so its absence is outside damage, and the snapshots may well be complete |

- **An orphan that cannot be removed fails the sync** (`failure`:
  `orphan-cleanup`) before a new snapshot is made. Otherwise the new snapshot
  would move `latest` past the orphan, out of the cleanup's reach, and retention
  and `snapshots show` would count the incomplete tree as a backup.
- **An absent `latest` is reported by preflight** as an infrastructure error, so
  `run` never attempts such a sync. The cleanup's handling covers a link removed
  after preflight.
- **After a failed rsync,** or a failed clone of `staging/`, the new snapshot
  directory is removed straight away.
- **The generated script does the same:** it removes every snapshot when
  `latest` points to `/dev/null`, fails the sync when a removal fails, and skips
  the cleanup when it cannot read `latest`.

Btrfs and ZFS snapshots need no orphan cleanup. A snapshot is created atomically
from a complete sync to `staging/`: a failed sync leaves `staging/` partial, but
never creates a snapshot directory.

**Snapshots only move forward** — A new snapshot must be named after the one
`latest` designates. Otherwise `latest` would move back in time, and the next
orphan cleanup would remove every complete snapshot newer than it.

- **When the new name would come before it, or equal it,** the sync fails before
  writing, and `latest` stays where it was. The name comes before it when the
  clock is behind (a host whose clock NTP has not set yet, a manual change). It
  equals it when two runs fall within the same name resolution.
- **The failure** is `mkdir` for hard-link, `snapshot` for the others.
- **A dry run applies the check too,** since it only reads `latest`, so it fails
  where the real run would. The generated script applies the same rule.

**Best-effort steps** — Three steps never fail a sync:

- pruning;
- removing the snapshot directory after a failed rsync;
- orphan cleanup when `latest` is absent or the listing fails.

The snapshot that matters is either complete (pruning runs after `latest` moved)
or absent. A leftover directory is removed by the next run's orphan cleanup,
which fails that run if it cannot. A failure in one of these steps is recorded
as a warning on the sync's result (`warnings` in JSON, a `Warning:` line in the
results table) instead of being silently ignored, and the remaining syncs carry
on.

**Interruption** — When a run is interrupted (Ctrl-C, or its output closed by
`| head`), it waits for rsync to stop everywhere before it removes the new
snapshot directory and unmounts. Otherwise rsync would go on writing and keep
the drive busy. rsync gets ten seconds, then nbkp kills the process it started.

- **rsync on the orchestrator** gets `SIGTERM`. `SIGKILL` would leave its second
  process, the one receiving files, still writing.
- **rsync on the remote host** (both volumes on one server) is started by a
  small `sh` wrapper that stops it once its standard input ends. Ending `ssh`
  alone would leave it running. The input also ends when nbkp is killed, and
  once the host notices that the connection is gone.

**Dry runs** — `--dry-run` never modifies a destination: no orphan cleanup, no
snapshot directory, no `latest` update, no pruning. A hard-link rsync previews
its transfer into the snapshot directory it would create
(`snapshots/<timestamp>/`, with `--link-dest` to the current `latest`). A dry
run walks the same plan as a real run (`sync/plan.py`), running only each step's
read-only preview: rsync with `--dry-run`, and the check that the new snapshot
would come after `latest`. A command sync runs with its `dry-run-args`; without
them nothing says how to run it harmlessly, so it is only shown, and its result
carries a `not-previewed` warning.

**Listing** — Only the entries of `snapshots/` named exactly as nbkp names
snapshots count as snapshots: `2026-03-06T14:30:00.000Z`, or
`2026-03-06T14-30-00.000Z` on macOS local volumes.

- **Anything else is ignored:** neither listed, pruned, nor removed as an
  orphan. That covers `lost+found` at the root of a dedicated filesystem,
  `.DS_Store`, a stray file, and a directory named like a shorter timestamp such
  as `2026-01-01T00`.
- **A `latest` whose target is not `snapshots/<such a name>` is an error,** not
  a guess. A hand-edited target elsewhere (`../other/snapshots/<timestamp>`)
  therefore never decides what pruning or orphan cleanup keeps.
- **An absent `snapshots/` directory lists as empty.** Any other listing failure
  is an error, so pruning never acts on a partial listing.

**Errors** — Every failing snapshot operation is reported as one structured
error. Failures include a non-zero exit status, a local `OSError` and an SSH
transport error. The error names the operation (create, mkdir, delete, list,
read/update `latest`, …), the path, and the underlying message.

- **`run`** turns it into a failed sync (`failure`: `snapshot`, `mkdir` or
  `symlink`) or a warning.
- **`snapshots show` and `snapshots prune`** report it in the result's `error`
  object: `kind` `operation-failed`, with `operation`, `path` and `message`.
- **A sync that preflight failed** carries `kind` `inactive` or
  `preflight-errors`, with the `preflight_errors` codes, instead.

#### In-place snapshots

The folder that is captured stays as it is. Its snapshots go to another
directory of the volume, with the layout of a destination without `staging/`:

```text
{volume}/
  photos/                       the folder
  .nbkp-snapshots/
    photos/
      .nbkp-src, .nbkp-dst
      latest       → snapshots/<newest>
      snapshots/
```

- **Loading the config adds a sync and an endpoint for each folder**
  (`Config.with_in_place_snapshots`), and points the syncs that read the folder
  to that endpoint. So the plan, the order, preflight, pruning and the generated
  script see a sync like any other, whose only step is the snapshot.
- **They are taken after a sync wrote the folder, not before.** The added sync
  reads the folder, so it comes after the one that writes it. The version from
  before is the snapshot of the run before. When the writing sync fails, no
  snapshot is taken, and the syncs that read the folder are cancelled.
- **`run --sync` takes those that go with the selected syncs:** of what they
  write, and of what they read when no sync writes it. A folder that a sync left
  out writes may be half written, so its last snapshot is read instead.
- **On ZFS, `snapshots` links to the `.zfs/snapshot` of the folder,** with a
  relative path, so that it holds wherever the pool is mounted. `snapdir` has to
  be `hidden` only when a sync writes the folder.
- **A whole volume holds its own snapshots.** Every sync leaves out `.nbkp-*`,
  so they never reach a backup, and a sync that writes the volume does not
  delete them. A reflink snapshot would clone them all again each time, so
  `find` gives `cp` everything at the top of the volume but that folder and
  [what macOS keeps there](#rsync-synchronization).
- **Preflight refuses a folder that holds other filesystems**
  (`FOLDER_HOLDS_FILESYSTEMS`). They are empty in a btrfs or ZFS snapshot, and
  rsync would then delete them from the backup. `cp` cannot clone from another
  filesystem: it fails on Linux, and on macOS copies all the data.
  [How it finds them](#how-nbkp-finds-other-filesystems-in-a-folder).
- **A missing place is an error, not an absent drive**
  (`IN_PLACE_SNAPSHOTS_NOT_SET_UP`). A user who just added `in-place-snapshots`
  would otherwise see their backups skipped without a word.

#### Limits of in-place snapshots

With any engine:

- **They are not a backup.** They are on the drive of the folder and share its
  data. A drive that fails, or a damaged block, takes both.
- **The whole folder is captured,** also what `filters` leave out, since several
  syncs with different ones can read one snapshot. For a home folder that you
  back up only in part, do without, or make each folder you back up a sync
  endpoint of its own.
- **Deleting files frees no space** until the snapshots that hold them are
  pruned.
- **An on-demand snapshot is pruned like the others.** With
  `retention-rules: {last: 10}`, ten later ones remove it.
- **An on-demand snapshot captures what is there.** In a folder whose last sync
  failed halfway, that is half an update, and it becomes `latest`. `run` never
  does this.
- **A folder that holds another filesystem is refused,** such as a disk image
  mounted in your home folder, even when `filters` leave it out. Set
  `in-place-snapshots: false` for a folder like that.
- **A database in use needs its own tool.** A snapshot of its files can be
  damaged. A [`database` sync](features.md#sync-engines) reads the original.
- **A failed snapshot cancels the syncs that read the folder.** They do not fall
  back on the folder in use.
- **A dry run takes no snapshot.** It previews the syncs from the last one, or
  shows them as pending when there is none yet.
- **A folder has one kind of snapshots.** With `snapshots`, it has a history
  already, and gets no other.

With `reflink`, on btrfs, XFS and APFS:

- **They are not of one moment.** Files are cloned one after the other, so what
  changes meanwhile can be half in the snapshot. That is still far shorter than
  a backup.
- **They can be written to.** What deletes or encrypts files in the directory of
  the snapshots does so there too. btrfs and ZFS ones are read-only.
- **Each file costs time and some space.** On an APFS SSD, 30,000 files took 4.5
  seconds and about 230 bytes each.
- **Every file has to be readable.** One that is not fails the snapshot. The
  copies belong to the user nbkp runs as.
- **What systems keep at the root of a volume is left out,** as most of it is
  readable by nobody: see [the list](config-reference.md#system-files). This
  does not depend on `system-filters`, as several syncs can read one snapshot.
- **APFS works on the Mac that runs nbkp only,** not on a remote one.

With `btrfs` and `zfs`:

- **The folder has to be a subvolume or a dataset,** which an existing one may
  first have to be [turned into](usage.md#prepare-a-btrfs-or-zfs-folder).
- **ZFS has no permission for snapshots only.** `destroy`, which pruning needs,
  covers the dataset itself too.

On ext4, HFS+, NTFS, FAT, exFAT and other filesystems, there are none. Hard
links do not help: an edit in the folder would reach the snapshot too. Keep a
full copy on the same volume instead: an rsync sync into a folder beside the
first, with `engine: hard-link` in its `snapshots`.

#### How nbkp finds other filesystems in a folder

`OTHER_FILESYSTEMS_SCRIPT`, in `nbkp/fsprotocol.py`, prints what a snapshot of a
folder would leave empty, one path per line. It is one `sh` script, so that it
is the same over SSH, on Linux and on macOS. It takes three arguments:

| Argument | Value |
|---|---|
| `$1` | The folder |
| `$2` | `yes` to also print the folder itself when something is mounted right there. Only for a `reflink` snapshot of a folder that is not the whole volume: `cp` clones to the volume, so the folder has to be on that filesystem |
| `$3` | `yes` to also print the btrfs subvolumes in the folder. Only for the `btrfs` engine, whose snapshots do not enter them. `cp` does |

1. **Go to the folder, and read its real path** with `pwd -P`. The table of
   mounts has no symlinks in its paths, so the two could not be compared
   otherwise. A folder that cannot be entered fails the script.

2. **List what is mounted, with `mount`,** the one command that Linux and macOS
   both have. `sed` takes the path out of either form:

   | System | A line of `mount` |
   |---|---|
   | Linux | `/dev/sdb1 on /mnt/data type ext4 (rw,relatime)` |
   | macOS | `/dev/disk4s1 on /Volumes/photos (apfs, local, journaled)` |

   The Linux form is tried first, and `-e t` skips the other once it matched:
   the macOS one fits a Linux line too, and would take `type ext4` as part of
   the path.

3. **Keep the paths below the folder.** The comparison includes the `/`, so
   `/data/photos-old` is not in `/data/photos`. ZFS mounts a snapshot under
   `.zfs/snapshot/` when somebody reads it, and those are passed over.

4. **For `btrfs`, look for subvolumes with `find`.** They need no mount, so
   `mount` does not list them. The top directory of a subvolume always has inode
   256, and `btrfs subvolume list` would need root.
   - `-xdev` prints a subvolume but does not go into it, as each has a device
     number of its own.
   - `.nbkp-*` is passed over: a whole volume holds its own snapshots there,
     each of them a subvolume.
   - A directory that cannot be read is passed over in silence, so a subvolume
     in it is missed.

#### Why a sync ends with a flush

rsync succeeds once its writes are in the host's memory. When the drive is
pulled out before they reach it, nothing says so: rsync has exited with 0, and
so does the unmount. Without a check, nbkp would report a backup that is not on
the disk.

So nbkp runs `sync -f` once everything is written, before it updates `latest`.
It fails when a write was lost, and the sync then fails too (`flush`).

- **It names the `.nbkp-dst` sentinel, not the directory.** Once the drive is
  gone, udisks unmounts it. The destination is then a directory of the system's
  own disk, whose flush succeeds. Only the drive has the sentinel.
- **It runs once.** The kernel reports a lost write to one flush only, so a
  retry would succeed.
- **btrfs and ZFS snapshots need none:** taking one already writes everything to
  the disk. When it cannot, btrfs fails. ZFS fails too once it has noticed that
  the drive is gone, which takes it a few seconds. A snapshot taken before that
  hangs, whatever the pool's `failmode`, and nbkp
  [stops waiting for it](#how-each-engine-works) after ten minutes.
- **On macOS it finds nothing out.** Its `sync` flushes every filesystem and
  always succeeds.

#### Why some engines cannot write into hard-link snapshots

A sync whose destination has snapshots writes straight into them, whatever its
engine: there is no plain directory in between. With hard-link snapshots, a file
that did not change is then one file on disk, with a name in each snapshot. That
is safe only as long as nothing ever edits it: a tool that does changes every
older snapshot too, without an error.

| Engine | Allowed | Why |
|---|---|---|
| `rsync` | yes | It fills an empty directory, and `--link-dest` links only the files whose content and attributes are the same. A changed file is a new one |
| `git`, `forge` | yes | The new snapshot starts as a local clone of each previous mirror. git hard-links the object files, which it never edits, and copies the rest. So are the files of Git LFS |
| `database` | yes | Each run writes whole dumps into an empty directory, so snapshots share nothing |
| `rclone` | no | To fetch only what changed, it must start from the previous files. When only the modification time of one differs, rclone changes it in place |
| `command` | no | nbkp cannot know what the command does to the files it finds |

- **Config validation refuses `rclone` and `command`**
  (`hard-link-destination`), so nothing depends on how a tool behaves at run
  time.
- **Starting them from an empty directory** would be safe, but every run would
  then fetch and store everything again.
- **The way around it** is a plain endpoint and an rsync sync from there into
  the snapshots. It costs one more full copy, so nbkp leaves the choice to the
  user rather than do it unasked.
- **Btrfs, ZFS and reflink snapshots have no such limit.** The tool works in
  `staging/`, and a snapshot shares blocks, not files: an edit in `staging/`
  writes new blocks and leaves the snapshots as they were.

### The `latest` Symlink

Snapshot-enabled syncs maintain a `latest` symlink at the destination endpoint
root. It always uses a relative target:

- **`/dev/null`** — The canonical "no snapshot yet" marker. This is the initial
  state before the first successful sync. For hard-link syncs, `--link-dest` is
  not used when `latest` points to `/dev/null`, and the next run deletes every
  snapshot directory as an orphan (see
  [Snapshot Lifecycle](#snapshot-lifecycle)). **Never point `latest` at
  `/dev/null` by hand while the endpoint holds snapshots**: the next hard-link
  or reflink sync deletes them all.
- **`snapshots/{timestamp}`** — Points to the most recent complete snapshot.

The `latest` symlink is only updated after a successful sync. If a sync fails
midway, `latest` still points to the previous complete snapshot (or `/dev/null`
if no sync has ever succeeded). This guarantees that `latest` always references
a consistent state.

When `latest` is used as a **source** (in chained syncs), `latest → /dev/null`
is accepted only when an enabled upstream sync that is part of the same run
writes to that endpoint (a sync left out by `--sync` never replaces the marker).
Otherwise, it is flagged as an error during pre-flight checks.

**Repairing `latest`** — When `latest` is missing or does not point to a
snapshot of the endpoint, `preflight troubleshoot` lists the endpoint's
`snapshots/` and suggests a fix:

- **Point `latest` at the newest snapshot**
  (`ln -sfn snapshots/<newest> latest`). If that snapshot was being written when
  a run was interrupted, point `latest` at the one before it.
- **Point it at `/dev/null` only when there is no snapshot,** since a hard-link
  or reflink sync deletes every snapshot while `latest` points to `/dev/null`.
- **When the listing fails,** the suggestion shows a `<newest-snapshot>`
  placeholder to replace.

### The Run Lock

Two runs writing the same destination at once would corrupt it: the second run's
orphan cleanup deletes the snapshot the first is still writing, two syncs share
one `staging/`, and the second run's umount pulls a drive from under the first.
A scheduled run that is still going when the next one starts is the usual way to
get there. Other commands do the same damage from the side: a `disks umount`, or
the umount at the end of a `preflight check`, pulls a drive from under a run,
and a run's umount pulls it from under a `snapshots prune` that is deleting
snapshots on it.

Every command that mounts (and so later umounts) a drive, or modifies a
destination, therefore holds an exclusive, non-blocking `flock(2)` on
`$XDG_STATE_HOME/nbkp/run.lock` (`~/.local/state/nbkp/run.lock` when
`XDG_STATE_HOME` is unset, empty or relative):

| Command | Holds the lock |
|---|---|
| `run` (not `--dry-run`) | from before the first mount to after the last umount, always, since it writes destinations |
| `snapshots create`, `snapshots prune` (not `--dry-run`) | the same, always, since they create or delete snapshots |
| `init --all`, `--volume` or `--sync` (not `--dry-run`) | the same, always, since it creates sentinels and directories, on drives and on cloud storage |
| `lock` (not `--dry-run`) | the same, always, since it writes `nbkp.lock`. `lock --prune` mounts nothing, and holds it while it writes the file |
| `run --dry-run`, `snapshots create --dry-run`, `snapshots prune --dry-run`, `snapshots show`, `init` when it only shows, `lock --dry-run`, `preflight check`, `preflight troubleshoot` | from before the first mount to after the last umount, when they mount: `--mount` is on (the default) and a mount-managed volume is in scope |
| `disks mount`, `disks umount` | while they unlock and mount, or umount and lock; drives `disks mount` mounted stay mounted after it exits, unlocked |
| `disks compact` (not `--dry-run`) | while it compacts, so that no other command attaches an image meanwhile |

A command that neither mounts nor writes runs without the lock, alongside
anything else:

- a dry run or a check whose config has no mount-managed volume in scope;
- a dry run or a check run with `--no-mount`, which skips the umount too;
- `disks mount --dry-run`, `disks umount --dry-run`, `disks compact --dry-run`,
  `disks status` and `config show`.

A dry run or a check that mounts a drive still takes it.

**When another command holds the lock,** the command exits 1 before mounting,
prompting for a passphrase or checking anything. Wait for the other command to
finish.

- **Its message** is
  `another nbkp command (a run, a mount, a prune, …) is in progress` on stderr.
  Under `-o json`, it is a JSON `{"error": ...}` object with reason
  `run-in-progress` and the `lock_path`.
- **A command that holds the lock only to mount** (a dry run, a check,
  `snapshots show`) also says that `--no-mount` lets it run alongside.
- **A lock file that cannot be created or locked** fails the same way (reason
  `run-lock-unavailable`), rather than letting the command run unprotected.

**The lock goes with the process,** so a command that is killed releases it:
there is no stale lock to remove. **It is per user and per machine:** commands
on two machines writing one destination, or run as two users, are not kept
apart.

**It is one lock for everything nbkp does on the machine,** whatever the config.
Two commands that touch nothing in common still exclude each other: runs of two
different config files, or runs on different volumes. A finer-grained lock (per
config, per destination or per drive) would let those run together, but it is
left out for simplicity.

The generated script takes the same lock with `flock -n` on the same path
(resolved on the host that runs the script), so it and the commands above
exclude each other. Its dry runs, which never mount or modify anything, skip it.
Where `flock(1)` is missing — it comes with util-linux, which stock macOS lacks
— the script logs a warning and runs unlocked.

### Volume Mount Management

Volumes can optionally declare a `mount` section to automate the mount/umount
lifecycle. This is useful for removable drives (encrypted or not) that need to
be mounted before syncing and umounted afterward.

**Engines** — The `engine` of the `mount` section says what does the work. The
rest of nbkp only sees the interface the engines share (`MountEngine`), so what
is particular to a system stays in the engine for it:

| `engine` | Mounts | With |
|---|---|---|
| `udisks` | the drives and disk images of a Linux host, encrypted with LUKS or VeraCrypt, or not | [udisks2](https://www.freedesktop.org/wiki/Software/udisks/) (`udisksctl`), authorized by polkit |
| `apfs` | an APFS volume, encrypted or not, on the Mac that runs nbkp | `diskutil` |
| `disk-image` | a disk image, encrypted or not, on the Mac that runs nbkp | `diskutil`, and `hdiutil` to list the images |
| `veracrypt` | a VeraCrypt volume in a file, on the Mac that runs nbkp | VeraCrypt, then `diskutil` and `hdiutil` |
| `gocryptfs` | a folder of a Linux host that gocryptfs encrypts | gocryptfs, and `fusermount3` to close it |
| `fscrypt` | a folder of a Linux host that its filesystem encrypts | fscrypt |

None of them uses `sudo`. The user names the engine, rather than nbkp guessing
it from the system: the engines do not take the same fields, and a config then
reads the same on every computer. The paragraphs below up to
**Credential providers** are about `udisks`.
[Encrypted folders](#encrypted-folders) is about `gocryptfs` and `fscrypt`, and
[Mounting on macOS](#mounting-on-macos) about the others.

**Mount order** — The order of the volumes in the config means nothing. nbkp
promises only that what a volume depends on is mounted before it, and unmounted
after it. What does not depend on each other may be mounted in any order, or in
parallel, so no code may count on more. `config/protocol/image_holders.py` tells
what a disk image is on, at any depth: the volume that `on-volume` names, or
those whose `path` it is under. A cycle is a config error.
`disks/mount_order.py` makes an order of it.

A volume without a `path` has a mountpoint that only mounting it tells: it comes
from a label, which encryption hides until it is unlocked. So nbkp finds out as
it goes. An image that could be on such a volume waits until its file is there,
or nothing else is left to mount. Unmounting goes by where the volumes really
are mounted, which `disks umount` asks each host first.

**Mount config** — With `udisks`, the `mount` section specifies a `device-uuid`
for drive detection (via `/dev/disk/by-uuid/`) and an optional `encryption`
block for LUKS-encrypted volumes. The `device-uuid` is the LUKS container UUID
for encrypted volumes, or the filesystem UUID for unencrypted volumes. With an
`image`, nbkp first attaches that file to get the device: see
[Disk images on Linux](#disk-images-on-linux). VeraCrypt volumes have no UUID,
and are [unlocked in another way](#veracrypt-on-linux).

**Encrypted volumes** — For LUKS-encrypted volumes, the `encryption` block
specifies only a `passphrase-id` (credential lookup key). nbkp does not assume a
mapper name: it unlocks the container with
`udisksctl unlock -b /dev/disk/by-uuid/<luks-uuid> --key-file /dev/stdin --no-user-interaction`
(passphrase piped without a trailing newline) and then **discovers** the
cleartext device with `lsblk -rno NAME,TYPE /dev/disk/by-uuid/<luks-uuid>` (the
`crypt` child → `/dev/mapper/<name>`). udisks names the unlocked device
`luks-<luks-uuid>` only by default: a **LUKS2 header label** takes precedence (a
container labelled `seagate8tb-luks` unlocks as `/dev/mapper/seagate8tb-luks`),
as does a crypttab custom name. All three are supported transparently because
the name is discovered rather than hardcoded. The discovered cleartext device is
then mounted with `udisksctl mount -b <device>` and, after the run, unmounted
with `udisksctl unmount -b <device>` and locked with
`udisksctl lock -b /dev/disk/by-uuid/<luks-uuid>`.

**Unencrypted volumes** — For unencrypted volumes, only `device-uuid` (the
filesystem UUID) is needed. The volume is mounted with
`udisksctl mount -b /dev/disk/by-uuid/<fs-uuid>` and unmounted with
`udisksctl unmount -b <device>`, where `<device>` is the node the kernel reports
as mounted, such as `/dev/sdb1`.

**Btrfs across several devices** — All the devices of a btrfs filesystem carry
its UUID, but the `by-uuid` link names only one of them, and the kernel reports
the filesystem mounted by one that may be another. `findmnt --source <link>`
then finds nothing, and udisks refuses to unmount by the link. So when that
query finds no mount for an unencrypted volume, nbkp looks its UUID up among the
mounted btrfs filesystems. Either way it unmounts by the device the kernel
reports, never by the link: udev may point the link at another of the devices
between the query and the unmount. Encrypted volumes are limited to one device:
a volume has one `device-uuid`, so nbkp could unlock only one of the LUKS
containers.

**Mount options (e.g. `user_subvol_rm_allowed`)** — nbkp runs `udisksctl mount`
**without `-o`**: it never injects mount options. The operator supplies them,
through the configuration of whichever of the two mount-point models applies
(below).

**Why:** udisks checks every `-o` option against an allowlist and rejects
anything not on it (`OptionNotPermitted`). Btrfs's `user_subvol_rm_allowed`,
which snapshot pruning needs, is not on it by default, so injecting it would
fail the mount outright on a host nobody configured.

- **fstab route (declared `path`)** — Put the option in the volume's
  `/etc/fstab` line. udisks applies fstab options as written, bypassing the
  allowlist. This is the simplest route, and the allowlist cannot refuse it. For
  example:

  ```text
  /dev/mapper/luks-<uuid>  /mnt/x  btrfs  noauto,nofail,x-udisks-auth,user_subvol_rm_allowed  0 0
  ```

- **discovered route (omitted `path`)** — Extend udisks's own allowlist in
  `/etc/udisks2/mount_options.conf`. udisks then applies the option when it
  mounts at `/run/media/<user>/<label>`.
  - The option must appear in **both** `<fstype>_allow`, which *permits* it, and
    `<fstype>_defaults`, which *applies* it by default. `_defaults` alone still
    yields `OptionNotPermitted`.
  - `udisksd` must be restarted to reload the file.
  - The section can be global (`[defaults]`) or per device
    (`[/dev/disk/by-uuid/<uuid>]`). A per-device section matches the *mounted*
    device: for an encrypted volume, the unlocked cleartext mapper.

Whatever the route, nbkp **verifies** the result rather than trusting the
configuration. A preflight check runs `findmnt -T <path> -n -o OPTIONS` against
the live mount, and flags `VOL_NOT_MOUNTED_USER_SUBVOL_RM` when a btrfs volume
lacks `user_subvol_rm_allowed`. This check is the safety net: however the option
was configured, it is present at run time.

**Credential providers** — The passphrases of volumes, and the credentials of
[command syncs](#command-syncs), are retrieved using the configured
`credential-provider`:

- **keyring** (default): `keyring.get_password("nbkp", passphrase_id)` — uses
  macOS Keychain or Linux SecretService. Store via
  `keyring set nbkp <passphrase-id>`.
- **prompt**: interactive password prompt via Typer's hidden input, asked at
  unlock time, when a check signs in to the service of a sync that can run, or
  just before a sync that needs the secret runs. The progress display is taken
  off screen while it asks.
- **env**: reads the `NBKP_PASSPHRASE_<ID>` environment variable. `<ID>` is the
  passphrase-id uppercased, with every character other than a letter or digit
  replaced by an underscore, so the name can always be exported. Ids that would
  share a variable are rejected when the config is loaded.
- **command**: runs a configurable command template (e.g.
  `["pass", "show", "nbkp/{id}"]`) with `{id}` replaced by the passphrase-id,
  and uses the first line of its output, without the line break, as the
  passphrase.

An empty passphrase (an empty variable, a command printing an empty first line)
is a retrieval failure naming the provider and the passphrase-id, never sent to
unlock.

Passphrases are cached in memory during a single run, so the user is only
prompted once per unique passphrase-id even if multiple volumes share it.

**Passphrase prefetching** — Before the first device is touched, nbkp retrieves
*every* credential the config declares, those of syncs too — including the ones
this run has no use for, because their drive is not plugged in or `--volume`
excluded them. All credential-store access therefore happens up front, in one
burst. See
[Why prefetch every passphrase](#why-prefetch-every-passphrase).

**Lifecycle** — `run`, and every command that needs the drives to check or
change what is on them, prefetch the passphrases and mount the volumes before
they start, and umount in a `finally` block, so even on failure. They are the
commands that [The Run Lock](#the-run-lock) lists as holding the lock from
before the first mount to after the last umount.

- **Mounting is idempotent:** a volume already unlocked is not unlocked again,
  and one already mounted is skipped.
- **A volume is left as it was found.** nbkp unmounts what it mounted and locks
  what it unlocked, and nothing else. `umount: always` or `never` in the
  volume's `mount` section changes that, and `--umount` overrides it for one
  command. See
  [Leaving volumes as they were found](#leaving-volumes-as-they-were-found).
- **A host out of reach is no failure,** unless `--strictness` is `ignore-none`,
  as for an [inactive error](#strictness).
  - When it never answered while mounting, umounting does not ask it again: no
    drive there was touched, and another try would only wait for the timeout.
    `run -o json` lists its volumes as `not-attempted`.
  - When it was lost after that, the `Umount failed:` line below is still
    printed, since a drive may be left unlocked there.
  - `disks umount` does fail, as unmounting is all it does.
- **A volume that cannot be unmounted or locked fails the command** (exit 1),
  with an `Umount failed:` line on stderr, since the drive may have been left
  mounted or unlocked. A command that failed or was interrupted on its own keeps
  its exit code, and still prints the line. `run -o json` also lists every
  umount under `umount`, each failure with its `failure_reason`, `detail` and
  `warning`.
- **A remote volume excluded by `--exclude-location`** (see
  [Endpoint Filtering](#endpoint-filtering)) is left out of mount, umount and
  their dry runs. `disks status` lists it as excluded without probing it.
- **With `-o json`,** each volume of `disks status` and each `disks mount` entry
  names the volume by slug and says in `status` whether it was probed: `probed`,
  `unreachable` (with its `error`), `tool-not-installed` (with its
  `missing_tool`), `not-managed` or `location-excluded`.

**Authorization** — `udisks` is authorized by **polkit only** (no sudoers). The
`hosts setup` command generates one polkit rules file for each host,
`/etc/polkit-1/rules.d/50-nbkp.rules`. See [Why polkit-only](#why-polkit-only).

**Setup of a host** — `hosts setup` shows the steps that prepare each host,
which `host_setup.py` lists. nbkp never does them itself: they take root, which
it never has. `hosts setup-script` writes a script that does them, from the same
list:

- **It can be run again,** also after it was stopped. Each step says what is to
  be there, not what to add. A file gets its name once it is whole.
- **It installs what preflight would look for,** as both read the needs of the
  host in `preflight/needs.py`. A program without a known package is named in
  the terminal, never in the script: it can be the user's own, and the script
  can be uploaded.
- **`main` is called on the last line,** so that a script cut short during a
  download does nothing.
- **It never replaces a configuration that is not nbkp's.** When
  `mount_options.conf` has other options, the script says what to add and stops.
- **`--upload` sends the script to dpaste.com.** That service needs no account,
  gives the text back unchanged, and deletes it after a day. paste.rs works too,
  but keeps it for longer. The printed command checks the SHA-256 of what it
  downloads, as whoever runs the service could change it. The script names
  neither the host nor its volumes. It still holds the name of the backup user,
  so uploading is never the default.
- **`--encrypt` hides the script from that service.** nbkp encrypts it with a
  new random key, in the format of `openssl enc`, which most hosts have.
  PrivateBin does the same in the browser, but takes a client of its own to
  download. The SHA-256 is that of the script itself, as this encryption does
  not detect a change.
- **cloud-init runs the script at the first start of a host,** as `vendor-data`.
  nbkp has no cloud-config of its own: `packages` and `runcmd` are lists, and
  cloud-init ignores those of the `vendor-data`, without a warning, when the
  `user-data` has them too. The one from Raspberry Pi Imager does.
- **Each step has two forms:** what to do by hand, in
  `mountengine/udisks/host_setup.py`, and what the script does, in
  `templates/setup-host.sh.j2` next to it. A change to one changes the other.
- **The script waits for apt's locks,** as a system that was just installed
  updates itself.
- **`--copy` involves no service.** It writes the script over the SSH connection
  that nbkp uses, to the home directory. It does not run it: that takes `sudo`,
  which may ask for a password.

**Shell script limitation** — The scripts `sh` generates leave mount management
out: credential retrieval depends on Python backends (keyring, prompt). Mount
the volumes with mount config before running a generated script, and umount them
after.

- **A script cannot discover a mountpoint,** since every path is written into
  it. For a volume that omits `path`, `sh` uses the mountpoint the drive has
  when the script is generated, found as `run` finds it, and says so on stderr.
- **If the drive is later mounted elsewhere,** the script finds no sentinel at
  the old mountpoint and reports the volume's syncs inactive, until the script
  is generated again.
- **When an enabled sync's volume is not mounted, or its state cannot be read,**
  `sh` names the volume and the reason, and exits 2.
- **A volume that no enabled sync uses is not probed:** a disabled sync on it is
  left as a comment.

For a complete end-to-end setup guide, including the fstab × crypttab
combinations and worked examples, see
[Mount management with udisks2](./usage.md#mount-management-with-udisks2) and
[Mount management on macOS](./usage.md#mount-management-on-macos).

#### Why udisks2

Earlier versions of nbkp shipped two hand-rolled mount backends — a systemd
strategy (`systemctl start/stop` + `sudo systemd-cryptsetup attach`) and a
direct strategy (raw `sudo mount/umount` + `sudo cryptsetup open/close`) —
selected by a `strategy: auto|systemd|direct` config field. udisks2 already
solves the entire problem through a single D-Bus daemon, so nbkp now delegates
to it for every Linux host:

- **One engine for Linux** — udisks handles unlocking, mounting, unmounting, and
  locking uniformly across removable and system devices, on systemd and
  non-systemd hosts alike.
- **No `sudo` anywhere** — udisks operations are authorized purely by polkit
  (see below), eliminating the sudoers half of the old hybrid authorization
  model.
- **No mapper-name in config** — udisks derives the unlocked device name itself
  (`luks-<luks-uuid>`, or the LUKS2 header label, or a crypttab name), and nbkp
  discovers whichever it chose at runtime, so the user-chosen `mapper-name`
  field is no longer needed.
- **Smaller config and code** — one authorization artifact (a single polkit
  rule), no `systemd-escape` mount-unit derivation, no `systemd-cryptsetup`
  binary-path detection.

#### Why polkit-only

udisks consults polkit (over D-Bus) for every privileged operation, so there is
exactly one authorization mechanism. A polkit rule at
`/etc/polkit-1/rules.d/50-nbkp.rules` grants the backup user — without a
password — the following udisks actions (all prefixed
`org.freedesktop.udisks2.`). The set is deliberately scoped to the unlock →
mount → umount → lock lifecycle across removable, system (fstab-listed), and
multi-seat devices; it includes no configuration-modifying or destructive
actions. A host is granted only what its own volumes need.

| Action | What it grants | Why nbkp needs it |
|---|---|---|
| `filesystem-mount` | Mount a filesystem on a *removable* device | mount step for removable drives |
| `filesystem-mount-system` | Mount a filesystem on a device udisks classifies as *system* (internal/fixed) | mount step for fixed/internal drives |
| `filesystem-mount-other-seat` | Mount a filesystem on a device attached to another login *seat* | nbkp runs headless / over SSH, not bound to the device's seat |
| `filesystem-fstab` | Act on a device configured in `/etc/fstab` (the action udisks checks for an `x-udisks-auth` entry) | the fixed-path (Option A) mount model. Only granted on a host with a volume that has a `path` |
| `filesystem-unmount-others` | Unmount a filesystem mounted by a *different* user | umount drives left mounted by another session or a prior run |
| `encrypted-unlock` | Unlock a LUKS container on a *removable* device | unlock step for encrypted removable drives. This action and the other `encrypted-*` ones are only granted on a host with an encrypted volume |
| `encrypted-unlock-system` | Unlock a LUKS container on a *system* device | unlock step for fixed/internal encrypted drives |
| `encrypted-unlock-other-seat` | Unlock a LUKS container on a device attached to another *seat* | the unlock counterpart of `filesystem-mount-other-seat` — same headless/SSH situation |
| `encrypted-unlock-crypttab` | Unlock a LUKS container listed in `/etc/crypttab` | crypttab-configured containers: a *separate* action from `filesystem-fstab`, needed for the fixed-path model and for hosts mid-migration away from it |
| `encrypted-lock-others` | Lock a LUKS container unlocked by a *different* user | lock drives left unlocked by another session or a prior run |
| `loop-setup` | Attach a file to a loop device | attach a disk image. Only granted on a host that has one |
| `loop-delete-others` | Detach a loop device set up by a *different* user | detach an image that another user attached, for `umount: always` and `disks umount`. Only granted with `loop-setup` |
| `lvm2.manage-lvm`, to activate and deactivate | Activate and deactivate logical volumes | activate the logical volumes of a container, and deactivate them to close it. Only granted on a host with a `logical-volume` |
| `open-device-system`, `open-device`, on the volumes of the config | Open the unlocked device for reading and writing | give the unlocked device a loop device, to reach the partitions in it. Only granted on a host with a `volume-uuid`, with the two `loop-*` actions |
| `rescan` | Have the kernel read a partition table again | the same, when the sectors are not of 512 bytes |

The `-system` variants cover devices udisks treats as internal/fixed rather than
removable; the `-others` / `-other-seat` variants cover acting on a device that
another user or seat set up — which is exactly nbkp's situation when it runs in
an inactive SSH/timer session. udisks checks a *distinct* action per device
class, so the mount and unlock halves must be granted symmetrically: authorizing
`filesystem-mount-other-seat` alone would let nbkp mount a drive from an
inactive session but not unlock it. Each action's upstream description and
prompt text live in the udisks2 polkit policy file,
[`org.freedesktop.UDisks2.policy`](https://github.com/storaged-project/udisks/blob/master/data/org.freedesktop.UDisks2.policy.in)
(see also the
[udisks2 reference manual](https://storaged.org/doc/udisks2-api/latest/)).

udisks defines many **other** actions that nbkp deliberately does *not* grant —
among them `manage-configuration` (edit `/etc/fstab` and `/etc/crypttab`),
`encrypted-change-passphrase`, `filesystem-take-ownership`, `power-off-drive` /
`eject-media`, `modify-device`, and the partition/format/SMART actions. Limiting
the grant to the lifecycle subset above means the backup user can mount,
unmount, unlock, and lock the configured drives, but cannot reconfigure,
repartition, reformat, re-key, or power them off.

This rule is **required** even though udisks normally allows an
interactively-logged-in user to mount removable media without authentication:
nbkp typically runs over SSH or from a cron/timer in an *inactive* login
session, where udisks would otherwise demand administrator authentication. The
polkit rule grants the backup user the actions in any session so the unattended
path works.

The rule is generated by `nbkp hosts setup`, one for each host. The udisks
actions are not device-specific, so it covers every mount-managed volume of the
host, and adding a drive like the others needs no regeneration. Two things
change it: the user, and what the volumes of that host use (`UdisksFeature`): a
fixed path, encryption, a disk image, LVM or partitions inside a volume. Each
adds its actions only where a volume uses it.

**Which endpoints are one host** has to be known, as a host has a single rules
file. Two are when a volume names both, or when they connect to the same
address, port and bastions, after the user's SSH config is applied. When they
connect as different users, the file has a rule for each, with what that user's
volumes need. An address that is never seen next to the other one makes two
hosts of what is one. The remedy is to name both in `ssh-endpoints`.

**`manage-lvm` is granted for two operations only.** It is the only action that
the LVM module of udisks has, and also covers creating, resizing and deleting
any logical volume. The rule tells them apart by the message that udisks passes
along for polkit to show ("Authentication is required to activate a logical
volume"), which polkit gives to the rule untranslated. That message is not a
stable interface either, but the risk is worth it here:

- the alternative is a permission to destroy data;
- the messages are the same from udisks 2.9.4 to 2.11.0;
- if one changes, udisks refuses the operation, and `test_lvm.py` fails on a
  machine with that udisks.

**`open-device-system` is granted for the volumes of the config only.** The
action covers any disk of the host, which amounts to being root. udisks passes
the device to the rule, but by a name that a LUKS label or `crypttab` can change
(`/dev/mapper/seagate8tb-luks`). So the rule looks up the device mapper UUID of
that device in `/sys`, which holds the UUID of the LUKS container, and compares
that to the `device-uuid` of the volumes with a `volume-uuid`. A VeraCrypt
volume has no UUID to compare, so with one, the rule allows any unlocked
VeraCrypt volume. This is also why such a container is the one thing that the
rule is specific to: another one needs the setup again. See
[ADR-004](architecture-decision-record.md#adr-004--narrow-a-broad-udisks-permission-by-what-each-request-says).

**The grant covers every block device, deliberately.** The rule says *which*
operations the backup user may perform, not *on which devices*: whoever holds
the backup account (or its SSH key) can mount any internal partition, unlock any
LUKS container whose passphrase they know, and unmount or lock other users'
filesystems, without a password. Scoping the rule to the configured drives was
considered and rejected for now:

- **The identifier the config holds is not the one udisks reports for every
  action.** udisks passes per-device details to polkit (`device`,
  `drive.serial`, `id.uuid`, …, see the
  [udisks polkit actions](https://storaged.org/doc/udisks2-api/latest/udisks-polkit-actions.html)),
  so `encrypted-unlock*` and `encrypted-lock-others` could match the LUKS
  container's `id.uuid`, which is the config's `device-uuid`. But mount and
  unmount act on the *cleartext* device, whose `id.uuid` is the inner
  filesystem's UUID and whose `device` is a mapper name nbkp only discovers
  after unlocking; neither is in the config, and a cleartext dm device has no
  `drive.*` to fall back on. A scoped rule would need an extra config field, or
  a rule regenerated after each unlock.
- **The details are not a stable interface.** udisks documents its polkit
  actions and their variables as "not considered stable and may change from
  release to release", and any key "may not be set" for a given request. A
  scoped rule that silently stops matching after a udisks upgrade turns into an
  unattended backup that fails to mount, on every host at once.
- **It would make the rule device-specific**, so every new drive would need the
  rule regenerated and reinstalled as root, which is the step the single-rule
  design removes.
- **The exposure is bounded by the account.** The grant adds nothing for someone
  who already has root, and the actions it lists exclude everything destructive
  (format, repartition, re-key, edit fstab/crypttab). Use a dedicated,
  unprivileged backup account whose SSH key is held only by the orchestrator, so
  that holding the account is already a trusted position.

Revisit this when nbkp records the cleartext filesystem's identity (for example
an optional `filesystem-uuid` in the `mount` section), or when udisks makes its
polkit details a stable interface: either removes the first reason, and then the
rule can match `id.uuid` against the configured devices.

#### Mount-point resolution (fstab vs discovered)

`path` is **optional** for mount-managed volumes. With `udisks`, this gives two
mount-point models:

- **Declared `path` (fstab)** — When `volume.path` is set, the operator is
  expected to have an `/etc/fstab` entry mapping the device to that path
  (`noauto,nofail`). udisks honors the fstab entry and mounts the volume at the
  declared path. Preflight verifies that the fstab entry for `path` names this
  device (its SOURCE, not just its TARGET); if none does, the volume is flagged
  with `FSTAB_MOUNTPOINT_MISMATCH` (udisks would otherwise land it elsewhere).
- **Omitted `path` (discovered)** — When `volume.path` is omitted, udisks mounts
  the volume at its default `/run/media/<user>/<label>` location. nbkp
  **discovers** the effective mountpoint after mounting (via
  `findmnt --source <device> -n --nofsroot -o SOURCE,TARGET`) and uses it as the
  volume's path for the rest of the run — sentinels, rsync source/destination,
  snapshot directories, and directory checks all use the discovered path. This
  requires zero system configuration beyond the polkit rule.

**Safety model** — In both models, udisks mounts strictly by UUID, so the
*correct physical device* is guaranteed regardless of where it lands in the
mount tree. The `.nbkp-vol` sentinel then confirms the mounted content is the
expected volume. Together, UUID matching plus the sentinel replace the old
reliance on a fixed, pre-configured mount unit for the wrong-drive guarantee.

#### Disk images on Linux

A volume with an `image` is in a file. `udisksctl loop-setup` attaches it: the
kernel then shows the file as a loop device such as `/dev/loop0`, and udev links
that under `/dev/disk/by-uuid/`. From there on, nbkp unlocks and mounts it by
its UUID, as it does a drive. Detaching comes last, after the lock.

- **`device-uuid` is still required,** although the path alone finds the image.
  It is what unlocking and mounting use, and it proves that the image holds what
  the config expects.
- **The UUID must be on the device of the image.** A copy of an image has the
  same UUID, and only one device gets the `by-uuid` link. When that is not the
  image's, nbkp stops with `image-mismatch` instead of mounting the copy, and
  detaches the image again if it had attached it. It never unmounts the other
  device either.
- **The state is read from `/sys/block/loop*/loop/backing_file`,** which every
  user can read. `losetup --list` tells the same, but Debian installs it in
  `/usr/sbin`, outside the `PATH` of a normal user.
- **`loop-setup` is run again only when it surely attached nothing.** On an
  image already attached it succeeds, and gives the file a second device. The
  one safe case is another program, such as snap or a container, taking the free
  loop device first: "Device or resource busy". After a dropped connection, the
  step [starts over](#retries) from the state, and attaches only what is still
  detached. Once attached, nbkp waits up to 10 seconds for udev to link the
  UUID.
- **A link that was there can be missing a moment later.** This was seen once,
  in CI, right after an image with partitions was attached. udev was most likely
  making the link again. So nbkp [looks again](#retries) for the device of an
  attached image, while a drive that is not there is reported at once.
- **Detaching is checked by reading the state again.** `loop-delete` succeeds on
  a device in use, and the kernel detaches it only when nothing uses it anymore.
  An image that is still attached after 10 seconds is a `detach-failed`.
- **The UUID can be on a partition of the image.** udisks has the kernel read
  the partition table when it attaches a file, so each partition gets a device
  (`/dev/loop0p1`) and its links. This needs no other permission.

##### A drive pulled out with an image on it attached

An image can be on a drive that comes and goes. When that drive is pulled out
while the image is attached, the system keeps what the image holds open: on
Linux until somebody closes it, on macOS for a moment. Its files can no longer
be relied on, but its sentinel can often still be read, from memory.

- **The image counts as absent,** whatever is still mounted. Preflight does not
  accept the sentinel then, and the syncs are skipped.
- **nbkp still closes it,** at the end of the run or with `disks umount`:
  unmount, lock and detach, as for an image that is there.
- **On Linux, the path alone does not find it.** Once the drive is unmounted,
  the kernel gives the path of the file from the root of that drive: `/docs.img`
  for `/mnt/usb/docs.img`. nbkp then looks at the loop devices whose file does
  not exist, when the path in the config ends with that path. A copy of the
  image that is attached does exist, so it is left alone.
- **nbkp closes such a device only when something tells that it is the
  volume's,** as an image on another drive can have the same path. One of these
  is enough:
  - udisks still knows that it attached the image there, by its whole path;
  - it has the configured UUID;
  - an LVM logical volume of the configured group is on it;
  - it is mounted at the `path` of the volume;
  - nbkp attached the image to it earlier in the same run.
- **udisks can forget the path.** Its `BackingFile` property is read again from
  the kernel when that reports a change on the device, or when udisks restarts,
  and is then the short path too. Pulling the drive out is no such change.
- **Otherwise it is named, and left alone.** That can only happen to a VeraCrypt
  volume, or to LVM that is not active, once udisks forgot the path and the run
  that attached it is over: nothing on such a device tells what it is.
  `disks umount` then fails with `image-left-open`, and prints the commands that
  close it. So do `disks mount`, which only names the device, and
  `preflight troubleshoot`.
- **Plugging the drive in again does not repair it.** Mounting stops with
  `image-left-open` until the old device is closed. Two devices with the same
  UUID, or the same LVM group, would be mistaken for each other.
- **On macOS, the full path is always known,** from `hdiutil info` and from
  `VeraCrypt --list`, so nothing else has to tell whose image it is.
- **On macOS, reading the disk of the image tells whether it still works.** Its
  file is cut off for good when the drive goes, but the volume stays mounted,
  and files even seem to be written to it. When the image is there and the first
  block of its disk gives an I/O error, mounting stops with `image-left-open`
  too. Preflight reads it as well, before it trusts a sentinel.
- **On macOS, the system may close the volume first.** A command that fails is
  then no failure, as long as nothing is left open.

#### Partitions inside a volume

A volume with a `volume-uuid` is on a partition inside an encrypted one. The
kernel makes no devices for the partitions of a device that it maps, such as an
unlocked container. It does for a loop device, so nbkp has udisks attach one to
the unlocked device, as if that were a disk image. From there on, the two are
read, waited for and detached by the same code.

- **`udisksctl loop-setup` cannot attach it,** as it opens the file itself, and
  only root can open a disk. `Block.OpenDevice` has udisks open it instead. It
  hands over the open file, which `Manager.LoopSetup` then takes.
- **It takes a script in Python on the host.** The open file goes through the
  socket of the bus, to a single process that has to pass it back.
  `systemd-stdio-bridge` and `busctl` cannot do that. The script uses the
  standard library only. nbkp builds the messages and reads the reply, so the
  script knows nothing of udisks.
- **The partitions are read again when the sectors are not of 512 bytes.** A
  partition table counts in sectors, and the kernel reads it before udisks sets
  their size on the loop device. LUKS2 often has sectors of 4096 bytes, as the
  drive does. A udisks older than 2.11 does not set the size at all, and the
  partitions are not found.
- **The loop device keeps the volume unlocked,** so it is detached before the
  lock. A container that was found unlocked stays so, with its loop device.
- **`lsblk` does not show that loop device under the image** that holds the
  container. What says whether an image is in use follows it.

#### Logical volumes (LVM)

A volume with a `logical-volume` is one of those that an encrypted volume or a
disk image holds. That container is opened and closed as any other. In between,
LVM has its own step: a logical volume has a device only while it is active.

- **The host activates them, most of the time.** After an unlock, udev has LVM
  activate all it finds. nbkp reads what is active with `lsblk`, and asks udisks
  to activate its own only when it is missing. Until udisks has seen the volume
  group, it answers that there is no such object, and nbkp
  [asks again](#retries) for up to 10 seconds. After that, the volume does not
  exist: `logical-volume-not-found`.
- **An active logical volume keeps the container open.** `udisksctl lock` fails
  with "Device or resource busy" until each of them is deactivated, whoever
  activated it. nbkp does so in the reverse order of `lsblk`, which lists a thin
  volume after its pool. It leaves out what LVM makes for its own use, such as
  `pool_tmeta`: that goes with the volume it is a part of.
- **The host can activate them late,** in the background, after nbkp has
  deactivated them. A run with nothing to copy is quick enough for that. When
  the container or the image is still in use, nbkp therefore looks once more,
  and deactivates those that are active again.
- **Volumes share the container as they share an image.** It is unlocked for the
  first one, and locked after the last. While something else in it is mounted,
  it stays unlocked (`container-in-use`). As with an image, how the first volume
  was found tells how all of them were.
- **`busctl` makes the calls,** as `udisksctl` has no command for LVM. It is
  told twice not to ask for a password: `--allow-interactive-authorization=no`
  for the bus, and `auth.no_user_interaction` for udisks.
- **udisks loads its LVM module on demand,** with `EnableModule`. nbkp asks for
  it before unlocking, not after: without the module, the container could be
  unlocked but not locked again. Preflight looks for the module's file
  (`udisks-lvm-module-missing`).
- **In an image without encryption, there is nothing to lock.** The logical
  volumes keep the image attached instead, so they are deactivated before it is
  detached. LVM has a UUID that udev makes no link for, so the image is found by
  its path, as for VeraCrypt.
- **On a drive without encryption, nbkp does nothing about LVM.** The host
  activates the volumes, and the filesystem has a UUID to find it by.
- **Object paths have their own spelling.** udisks writes `my-docs` as
  `my_2ddocs` in the path of the object, and the kernel writes it as `my--docs`
  in `/dev/mapper`.

#### VeraCrypt on Linux

udisks unlocks VeraCrypt volumes as it does LUKS ones, through cryptsetup. Once
one is unlocked, the same `udisksctl` commands mount, unmount and lock it. What
differs comes before that:

- **udisks ignores these volumes by default.** It handles them only when
  `/etc/udisks2/tcrypt.conf` exists as it starts. Preflight looks for the file
  (`tcrypt-not-enabled`), but cannot see that udisks was not restarted since.
- **`udisksctl` cannot unlock one.** It has no option for a PIM, and udisks
  ignores a passphrase given with `--key-file` unless the volume is LUKS or
  BitLocker: "No key available to unlock device". Without that option, it asks
  for the passphrase on a terminal.
- **So nbkp calls udisks over D-Bus,** as `udisksctl` does: the `Unlock` method
  takes the passphrase and the PIM. `busctl` and `gdbus` make such calls too,
  but take the passphrase as an argument, which every user of the host can read.
  nbkp builds the message itself, with
  [jeepney](https://gitlab.com/takluyver/jeepney), and sends it to
  `systemd-stdio-bridge`, a program of systemd that connects its stdin and
  stdout to the bus. A small `sh` script keeps that stdin open until the answer,
  as the bridge stops at its end. The passphrase only goes through pipes.
- **The answer is turned into the one `udisksctl` would give,** so that the same
  code [retries](#retries) and classifies it.
- **An encrypted volume cannot be told from random data,** so nothing says what
  a device holds before it is unlocked. That is why a drive is found by the UUID
  of its partition, and an image by its path only. The sentinel still confirms
  the content.
- **A wrong passphrase, a wrong PIM and an unsupported algorithm give the same
  error,** after about 10 seconds: udisks tries each algorithm in turn.
- **The unlocked device has a name that changes,** such as `tcrypt-1792`, from
  the number of the encrypted one. With several ciphers, each has a device on
  top of the one before, and nbkp mounts the last.

**Why not cryptsetup:** it needs root to unlock a volume, and nbkp never has it.

#### Encrypted folders

`mountengine/folders.py` opens and closes a folder, and an engine for a tool
only gives it the commands. One command decrypts such a folder and shows its
files at `path`, so it is never unlocked but not mounted. The exception is a
folder of fscrypt that was locked in part.

With gocryptfs:

- **It is there when its `gocryptfs.conf` is,** and open when `findmnt` lists it
  as a source. The list has a `_` for each comma in its name, which would
  otherwise end it.
- **It is never opened twice.** gocryptfs would show the same folder at a second
  path. nbkp reports one that is open elsewhere instead, as it does on macOS.
- **The passphrase goes to stdin,** which gocryptfs reads by itself when that is
  no terminal. It cannot be told to read `/dev/stdin`: that is a socket under
  sshd, which cannot be opened by name.
- **A wrong passphrase has an exit code of its own,** 12, so no message is read.
- **It is closed by the user who opened it,** with `fusermount3`, which needs
  neither root nor polkit. nbkp closes one whose drive was pulled out too: what
  shows its files outlives them.

With fscrypt:

- **`fscrypt status` tells its state,** from the filesystem. A folder that is
  not encrypted counts as one that is not there, so nothing is ever written to
  it.
- **It is unlocked and locked by the same user,** who needs no permission. The
  kernel keeps the key for that user, until the folder is locked.
- **It can be locked in part,** when a file in it is still open. The key is
  gone, so nothing else can be read, and fscrypt reports an error. nbkp takes
  the folder as unlocked then, and not mounted: a run unlocks it again, and
  `disks umount` locks the rest.
- **Every error has exit code 1,** so nbkp reads the message to tell a wrong
  passphrase or an open file from the rest. fscrypt is not translated.
- **The last step of the script encrypts the folder,** so one that was stopped
  leaves an empty folder at most, and can run again. Each time, the key gets
  another name, as fscrypt refuses one it has already.

**Why not on macOS:** fscrypt is for Linux, and gocryptfs works with macFUSE
only. [As for VeraCrypt](#veracrypt-on-macos), nbkp avoids it. With FUSE-T,
gocryptfs fails to mount.

#### Mounting on macOS

The engines differ in how a volume is found, unlocked and locked:

| | `apfs` | `disk-image` | `veracrypt` |
|---|---|---|---|
| Found by | the UUID of the volume | the path of the image | the path of the file |
| Unlock | `diskutil apfs unlockVolume` | attach the image | open it with VeraCrypt |
| Lock | `diskutil apfs lockVolume` | eject the disk of the image | close it with VeraCrypt |
| Without encryption | only mounted and unmounted | attached and ejected too | does not exist |

All the rest is shared (`mountengine/macos.py`): they all mount and unmount with
`diskutil`.

- **A volume in an image is found among the devices of that image.** nbkp asks
  `diskutil info` about each, and those with a volume UUID or a filesystem are
  the volumes: the partition table, an EFI partition and an APFS container have
  neither. Never by the UUID alone, which a copy of the image has too.
- **nbkp does not choose between volumes.** Without a `volume-uuid`, an image
  with several of them is a `volume-uuid-missing`. With one that it does not
  hold, it is an `image-mismatch`. The image is then ejected again.
- **Opening is one or two steps.** Attaching an encrypted image unlocks it, so
  nbkp counts that as the unlock. When the volume in it is encrypted itself,
  attaching is a step of its own, and the unlock is that of the volume. Closing
  takes the same steps backwards.
- **They work on the local Mac only.** The config refuses them on a remote
  volume. Nothing prevents it in principle, but nobody has asked for it, and
  macOS restricts what an SSH session may do with disks and the keychain.
- **A volume without a `passphrase-id` is not encrypted.** No passphrase is
  retrieved for it. When it turns out to be encrypted, nbkp stops with
  `passphrase-id-missing`, and leaves it closed.
- **Only recent versions of macOS are supported.** Attaching an image with
  `diskutil` is new in macOS 26. Preflight refuses an older one
  (`macos-too-old`) rather than let the unlock fail in the middle of a run.
- **An encrypted `.sparseimage` is refused,** as `diskutil` cannot attach one.
- **A volume that is busy is tried again** a few times, for some seconds:
  Spotlight often holds a volume that was just written to. nbkp never forces an
  unmount.

**The mountpoint.** `diskutil` mounts at a path only when that directory exists,
and a normal user cannot create one in `/Volumes`. So for a `path` in `/Volumes`
nbkp lets macOS choose, and macOS names the directory after the volume. When the
volume ends up elsewhere than its `path`, which happens when another one has the
same name, the mount fails with `mounted-elsewhere` instead of a backup going to
the wrong place.

**An APFS volume locks itself.** macOS locks an encrypted APFS volume as soon as
it is unmounted. Two consequences:

- Locking it then fails, as it is already locked. nbkp reads the state again,
  and reports a failure only when the volume is still unlocked.
- A volume found unlocked but not mounted ends up locked after a run, where
  [`restore`](#leaving-volumes-as-they-were-found) would leave it unlocked.

##### VeraCrypt on macOS

macOS cannot open a VeraCrypt volume, so nbkp runs VeraCrypt, whose app is also
a command. Through FUSE, VeraCrypt shows the decrypted volume as a disk image,
which macOS attaches. nbkp has it stop there (`--filesystem=none`), and mounts
that image with `diskutil` like any other.

- **Only the build for FUSE-T is supported.** The other one needs macFUSE, a
  kernel extension, which takes a lower security setting and a restart to allow.
  FUSE-T is an ordinary program.
- **Drives are not supported.** VeraCrypt must read the drive itself, which only
  root may do on macOS. A file belongs to its user.
- **Every question is answered in advance.** VeraCrypt would otherwise ask for a
  PIM, for key files and whether to protect a hidden volume. The password goes
  through stdin.
- **What is open comes from two lists.** `VeraCrypt --list` links the path of
  the file to a device, and `hdiutil info` that device to the volume it holds:
  with APFS, that is on a disk of its own.
- **`VeraCrypt --list` fails when nothing is open,** with a message in the
  user's language. nbkp takes it for that only when macOS has no image of
  VeraCrypt either, so that a volume left open by a real failure is reported.
- **Preflight looks at VeraCrypt without starting it:** whether it is there, for
  which FUSE it was built, and its version. Without its FUSE library it cannot
  start.
- **It is run by its full path,** as a scheduled run does not have
  `/usr/local/bin` in its `PATH`.

##### Compacting disk images

`hdiutil compact` removes the parts of a sparse image that its filesystem no
longer uses. `diskutil` has no such command. nbkp runs it on a sparse bundle
before it attaches it, unless `compact: false`, and on demand with
`disks compact`.

- **Only an image that is not attached.** nbkp reads the list of attached images
  first. `hdiutil` refuses one that is attached as well, also when somebody
  attached it in between: "Resource temporarily unavailable". macOS refuses to
  attach one that is being compacted in the same way.
- **Every time, rather than when it is worth it.** It took 0.6 seconds for an
  image of 8 GB with nothing to free, which is less than finding out would.
- **Interrupting it is harmless for a sparse bundle,** where it removes files,
  one for each part of the image. Killed at six moments, such an image kept all
  its files and passed `diskutil verifyVolume` each time. macOS still held the
  image for up to a second, and refused to attach it, so nbkp waits 2 seconds
  after it stopped a compaction.
- **A sparse image is another matter.** It is a single file, and the manual of
  `hdiutil` says that losing power may damage it. Only `disks compact` does one.
- **Not on battery.** `hdiutil` refuses that by itself. nbkp asks `pmset` first,
  to tell it apart from a failure.
- **It needs the passphrase of the image.** When that is refused or missing, the
  mount fails there, without attaching: no passphrase is tried twice.
- **Another failure is a warning.** The image is as good as before, so the
  backup goes on.

##### macOS never asks for a passphrase

A run must not depend on somebody being there: only the keyring may ask
something, as [explained below](#why-prefetch-every-passphrase). But several
macOS commands open a dialog when they lack a passphrase, and wait for the
answer without end. Even one that only reads does so: `diskutil image info` on
an encrypted image opens it, and so asks for its passphrase.

Hence these rules, for every command of these engines:

- **The passphrase is always on stdin,** with the option that makes the command
  read it there. A wrong one is then a plain error. It is not tried again.
- **An image without a `passphrase-id` gets a placeholder** the same way. One
  that is not encrypted ignores it. One that is refuses it, where macOS would
  otherwise ask for the passphrase.
- **A check never opens a volume.** The state of an image comes from
  `hdiutil info`, which lists the attached images, and that of an APFS volume
  from `diskutil info`. VeraCrypt lists the volumes it has open.
- **stdin is never the terminal,** also for a command that needs nothing.
- **Every command has a time limit:** 30 seconds to read a state, and 5 minutes
  to change one, since macOS may check a filesystem before it mounts it. Only
  `disks compact` gives an image an hour. A command that takes longer is stopped
  and reported. If a new version of macOS adds a dialog, the run fails instead
  of hanging.

**Checked by:** the unit tests, whose fake Mac refuses a command without a time
limit or without stdin.

Two dialogs are out of nbkp's hands:

- macOS asks for the passphrase itself when an encrypted drive is
  **plugged in**. nbkp does not wait for it, and the dialog can be closed.
- macOS asks **once whether VeraCrypt may access network volumes**, as FUSE-T
  works over a network protocol. Until somebody answers, opening the volume
  waits, up to its time limit.

#### Why keyring as the default credential provider

The `keyring` library provides a cross-platform abstraction over OS-native
secret stores (macOS Keychain, Linux SecretService/GNOME Keyring, KDE Wallet).
This was chosen as the default because:

- **No plaintext secrets** — Passphrases are stored in the OS credential store,
  encrypted at rest.
- **Interactive setup** — `keyring set nbkp <passphrase-id>` provides a simple
  one-time setup that non-technical users can follow.
- **Session integration** — On desktop Linux, the keyring is typically unlocked
  at login and stays available for the session.

The `keyring` package is an optional dependency
(`uv tool install 'nbkp[keyring]'`) to avoid pulling in D-Bus/SecretStorage
libraries on headless servers where `env` or `command` providers are more
appropriate.

#### Why prefetch every passphrase

OS secret stores gate access **per item and per accessing binary**. macOS
Keychain, for instance, records an ACL entry for the exact `python` binary that
read an item, and re-prompts for approval when that binary changes — which it
does on every Python or nbkp upgrade, or a `uv tool` reinstall. Linux
SecretService behaves similarly when the collection needs unlocking.

Retrieving passphrases lazily — only for the drives that happen to be plugged in
— spreads that approval across runs: the drive attached in January gets
approved, and the one attached in February blocks on a dialog nobody is there to
answer. An unattended `nbkp run` from a timer then hangs or fails on a drive
whose passphrase was never approved for the current binary.

So nbkp reads **all** configured passphrases before touching any device,
deliberately including the ones it does not need:

- **One approval pass covers every drive.** After a single interactive run
  following an upgrade, drives can be plugged and unplugged freely and
  subsequent runs are unattended.
- **It happens before device probing and mounting**, so the approval prompts
  arrive together at the start rather than interleaved with mount output.
- **It is not filtered by `--volume`.** Narrowing the mount set would defeat the
  purpose.
- **It is best-effort.** A passphrase that cannot be retrieved is reported as a
  warning and skipped, not fatal. Missing credentials only matter for a drive
  that is actually present, and that case surfaces at unlock time with the same
  error. Retrieval failures are not cached, so the unlock path retries.
- **The `prompt` provider is excluded.** Prefetching an interactive prompt would
  ask the operator to type the passphrase of every encrypted volume, absent
  drives included — the opposite of the unattended goal. `keyring`, `env`, and
  `command` are prefetched. Preflight still prompts for the password that the
  check of a service signs in with, once it knows that the sync can run.
  Skipping the check instead would take a service that refuses for a ready one.

`nbkp credentials keyring-status` performs the same sweep on demand, without
mounting anything, and is the way to trigger the approval pass deliberately
after an upgrade.

#### Leaving volumes as they were found

A command that mounts volumes puts each one back in the state it found it in.
The volume may be in use for something else: a drive opened from the desktop, or
one mounted with `disks mount` to look around. Unmounting it would pull it from
under its user.

nbkp does not track what it did. It records how each volume was
**before it changes anything**, unlocked or not and mounted or not, and at the
end undoes the difference (`plan_umount`):

| Found | `restore` (default) | `always` | `never` |
|---|---|---|---|
| Locked | unmount and lock | unmount and lock | leave |
| Unlocked, not mounted | unmount | unmount and lock | leave |
| Mounted | leave | unmount and lock | leave |

A [disk image on Linux](#disk-images-on-linux) has one more state, since
attaching it is a step of its own:

| Found | `restore` (default) | `always` | `never` |
|---|---|---|---|
| Not attached | unmount, lock and detach | unmount, lock and detach | leave |
| Attached, locked | unmount and lock | unmount, lock and detach | leave |
| Attached, unlocked, not mounted | unmount | unmount, lock and detach | leave |
| Mounted | leave | unmount, lock and detach | leave |

Whatever the policy, an image is detached only once nothing in it is mounted or
unlocked. Volumes can share an image, and the user may have mounted something in
it too:

- **The first volume nbkp mounts attaches the image, and the last one it
  unmounts detaches it.** The others are reported with `image-in-use`, or say
  that the image was left attached.
- **What counts as found is the image before the first of its volumes.** The
  others find it attached, but by nbkp itself (`found_with_image`).
- **On macOS this protects the other volumes:** ejecting an image unmounts all
  that it holds.

**Why the state, not the actions:** an action's outcome can be unknown. Ctrl-C
can land between the unlock and its answer, and a connection can drop during it.
The state recorded before the unlock stays right in both cases. A step done
again after such a cut keeps the first state recorded, since the second look
finds what the first try left.

**What `restore` cannot undo:** a run that is killed, or a computer that loses
power, leaves its volumes unlocked and mounted. The next run finds them mounted,
and leaves them so. Set `umount: always` on a drive that must be locked after
every run whatever happened before, such as one in a server that nobody uses
directly.

`disks umount` unmounts and locks the volumes it is given, whoever mounted them:
that is what it is asked to do.

#### Why no `dm-crypt` kernel module check

Pre-flight checks verify that udisks (`udisksctl` + a running `udisksd`) is
available, but deliberately do not probe for the `dm-crypt` kernel module:

- On any system where udisks/LUKS tooling is installed, `dm-crypt` is almost
  always available (built-in or auto-loaded on first use).
- The kernel may auto-load the module when udisks unlocks a container, so a
  pre-check could give false negatives.
- When `dm-crypt` is genuinely missing (e.g. Docker without `--privileged`),
  `udisksctl unlock` fails with a clear error — the failure is not silent.

### Pre-flight Checks

Before running any sync, nbkp validates that all required infrastructure is in
place. The `preflight check` command runs these validations independently; the
`run` command runs them before executing syncs.

Checks include:

- **Sentinel files** — `.nbkp-vol`, `.nbkp-src` and `.nbkp-dst` must exist at
  the expected paths, with
  [the ids of the lock](#how-nbkp-tells-drives-and-folders-apart).
  - A missing `.nbkp-vol` makes the volume inactive: an absent drive.
  - Without the sentinel of an endpoint, its syncs do not run
    (`SENTINEL_NOT_FOUND`), and the others do. Its drive is the right one, so
    the folder is not one that is away. This is an error also in a dry run.
  - A sentinel behind a directory the user cannot search may well be there, so
    it is an infrastructure error instead (`SENTINEL_UNREADABLE`).
  - `test -f` cannot tell the two apart. On a remote host, a failed `test -f` is
    therefore followed by a probe of the nearest existing directory on the
    sentinel's path (`NEAREST_DIR_SEARCHABLE_SCRIPT`, shared with the `sh`
    script). The sentinel counts as absent only when that directory is
    searchable.
  - When an endpoint's sentinel cannot be read, nothing else in its directory is
    probed.
  - The one on [cloud storage](#rclone-syncs) is read with the check of its
    service. A missing or wrong one is an error (`SERVICE_ID_CONFLICT`) that
    concerns its syncs only.
- **Disk images** — a missing image makes the volume inactive, as a missing
  drive does. One behind a directory the user cannot search is an error
  (`IMAGE_UNREADABLE`), told apart by the same probe as for a sentinel.
- **SSH connectivity** — Remote endpoints must be reachable, and DNS resolution
  must succeed.
  - A connection failure is `UNREACHABLE` (inactive), and records its cause.
  - A host that answers but refuses our key, or whose host key is unknown or
    changed, is `AUTH_FAILED`, an infrastructure error.
  - **Host keys are verified as OpenSSH verifies them for rsync,** on the
    Paramiko/Fabric connections behind checks, snapshot operations and the mount
    lifecycle. With `strict-host-key-checking` on (the default), keys are
    checked against `~/.ssh/known_hosts` and the system-wide
    `/etc/ssh/ssh_known_hosts`, or against `known-hosts-file` alone when it is
    set, and any host not listed there is refused. Fabric's own default trusts
    every host key, which would let a host impersonating a NAS on an untrusted
    network receive a LUKS passphrase at unlock time, so nbkp replaces it.
  - **A connection lost later in preflight** makes the volume or sync endpoint
    being probed unreachable in the same way, with its cause, instead of
    aborting the checks of every other host. (Each remote command connects anew,
    so a host can fall asleep half-way.) The host itself is then reported
    `UNREACHABLE` in the result, and the volume inactive, so the SSH table and
    `troubleshoot` show the drop, not only the cascade it leaves on the syncs.
  - Any other exception during the probe is a bug, and propagates instead of
    being reported as an unreachable host.
- **Rsync availability** — rsync must be installed, in version 3.1 or later, the
  first with `--info=progress2`. macOS `openrsync` is rejected.
  - **Tool errors apply to localhost too.** A remote host's errors cascade to
    its volumes (`SSH_ENDPOINT_INACTIVE`). The orchestrator's own errors mark
    every sync with a side on it `ENDPOINT_HOST_ERRORS`, since localhost is
    always "reachable".
  - **A missing or too old rsync blocks only the syncs that use it.** They get
    `ENGINE_TOOL_UNAVAILABLE`, whichever host lacks it, and the host's volumes
    are still checked. See [Strictness](#strictness) for what the run does.
  - **The other tools a host needs are computed once per host,** from every
    selected sync with an endpoint on it. One btrfs-snapshot endpoint makes
    `btrfs` and `findmnt` required for the whole host, so a host missing them
    fails its plain and hard-link syncs too.
  - This is deliberate. Those tools serve the host's volumes and snapshots, not
    one sync, and a host that lacks them is a setup error to fix, not a partial
    success to report. `--sync` narrows the selection, and with it the
    requirement, to the syncs given.
- **Btrfs readiness** — Correct filesystem type, subvolume existence, mount
  options, required directories
- **ZFS readiness** — The `zfs` tool, a dataset mounted at `staging/`, its
  `snapdir`, the permissions on it, and the `snapshots` link
- **Reflink readiness** — A filesystem that supports reflinks, a writable
  `staging/`, required directories
- **Hard-link readiness** — Filesystem hard-link support, required directory
  structure
  - A filesystem that keeps no permissions is a **warning**
    (`PERMISSIONS_NOT_KEPT`): rsync takes every file as changed there, and each
    snapshot is a full copy. nbkp tells from its sentinel, a file that nothing
    makes executable but such a filesystem, so it writes nothing to find out. It
    does not look when the sync runs rsync with `--no-perms`.
  - **On a WSL2 host, nbkp adds `--no-perms` itself** for a Windows drive that
    is mounted without `metadata`, and the warning is `PERMISSIONS_IGNORED`.
    Once the sentinel is executable, nbkp asks the host of the destination,
    local or remote, whether it has a host engine (`hostengine/`) that is sure
    of it. WSL2 has the only one: its kernel says how the drive is mounted, and
    `drvfs` without `metadata` keeps no permissions. `/etc/wsl.conf` would not
    tell, since a change to it waits for a restart. On any other host the answer
    is no, and the rsync command does not change. A script that `nbkp sh`
    generates asks the same when it runs. The option comes before
    `extra-options`, so that `--perms` there wins.
- **In-place snapshot readiness** — The place for the snapshots, and what the
  engine needs of the source: a subvolume of the user's for btrfs, a dataset for
  ZFS, and [no other filesystem inside](#how-each-engine-works) for all
- **`latest` symlink validity** — It must exist and point to `/dev/null` or to
  an existing snapshot of the endpoint, written `snapshots/<timestamp>` (see
  [The `latest` Symlink](#the-latest-symlink)).
  - On a btrfs destination, a snapshot `latest` points to that is no longer
    read-only is a **warning** (`LATEST_SNAPSHOT_WRITABLE`). A delete that
    failed after clearing the flag leaves it so, as does a change by hand.
    `check` and `troubleshoot` show the warning, with the command that sets the
    flag again, but the sync still runs.
- **Mount infrastructure** — For volumes with mount config:
  - `udisksctl`, a running `udisksd` daemon, `lsblk`, `findmnt` and `udevadm`;
  - the `50-nbkp.rules` polkit rule;
  - for a volume with a declared `path`, an `/etc/fstab` entry whose mountpoint
    is that path *and* whose device spec designates the volume's device:
    `UUID=<device-uuid>` or `/dev/disk/by-uuid/…`, the same with `PARTUUID` for
    a volume with a `partition-uuid`, or for an encrypted volume the cleartext
    mapper, never the LUKS container itself. Specs that cannot be resolved
    without extra probes (`LABEL=`, `/dev/sdX`, an encrypted volume's
    inner-filesystem `UUID=`) are accepted;
  - for a drive that is plugged in, its passphrase. One that cannot be retrieved
    is `PASSPHRASE_NOT_AVAILABLE`, an infrastructure error;
  - for a btrfs volume, the `udisks2-btrfs` module. A missing one is a
    **warning**: `check` and `troubleshoot` show it, but it never makes anything
    inactive or fatal.
- **Strictness mode** — See below

The `preflight troubleshoot` command runs the same checks, and shows
step-by-step remediation for each failure. First come the commands that fix
several at once: `hosts setup-script` for each host that lacks packages or
configuration, and `init` for the volumes that lack sentinels or folders. It
takes `--strictness`, and exits 1 under the same conditions as `check`. Its
`-o json` output gives each issue with its layer, subject, stable `code` (the
enum member name), severity, and the remediation as plain text, and the commands
to start with in `start_with`.

#### Strictness

Pre-flight checks distinguish between two categories of errors:

- **Inactive errors** — A missing `.nbkp-vol`, unavailable volumes, a failed
  `available-when`, disabled syncs, and pending snapshots in dry-run mode. These
  represent expected situations where a sync is not ready to run (e.g. a
  removable drive is not plugged in, a remote host is unreachable, or a volume
  is not mounted at the expected path).
- **Infrastructure errors** — Everything else: missing rsync or other tools (on
  localhost as well as remote hosts), SSH authentication / host key failures,
  wrong or undeterminable filesystem type, broken symlinks, a missing polkit
  rule or fstab entry, an unavailable passphrase for a plugged-in drive, an
  unreachable udisks daemon, etc. These indicate real problems that need fixing.

A sync with `enabled: false` is never fatal, under any strictness. The runner
never attempts it, its result is `skipped` with `failure: disabled`, and the
syncs it cancels are never fatal either. Warnings (the missing udisks btrfs
module, a writable `latest` snapshot) are outside this classification
altogether.

The `--strictness` flag controls how preflight errors affect the run and its
exit code:

| | `ignore-inactive` (default) | `ignore-none` |
|---|---|---|
| **Inactive errors** | Sync is skipped; other syncs still run | Fatal — aborts the entire run before any sync executes |
| **Infrastructure errors** | Fatal — aborts the entire run before any sync executes | Fatal |
| **A drive or a folder that is not the one of the lock, or a folder without its sentinel** | Fatal, but only the syncs that use it are skipped; the others run first | Fatal — aborts the entire run |
| **rsync, or another engine's program or credential, missing or too old** | Fatal, but only the syncs that need it are skipped; the others run first | Fatal — aborts the entire run |
| **Downstream of a skipped sync** | Cancelled, not fatal | (aborted earlier) |
| **Downstream of a failed sync** | Cancelled, fatal | Cancelled, fatal |
| **Host out of reach when umounting** | Not fatal | Fatal |
| **Exit code** | 0 if only inactive syncs were skipped (and their downstream syncs cancelled) | 1 if any sync is inactive |

**Why a missing program or credential does not abort the run.** It only says
that some syncs cannot run, not that the rest of the setup is wrong. The host's
volumes are still checked, and the other syncs run. The run exits 1 at the end,
so the problem is not missed.

**Why another drive does not abort the run either.** It is a mistake about one
place. The other drives have shown that they are the right ones.

A cancellation inherits the severity of its root cause:

| Upstream sync | Its downstream syncs are |
|---|---|
| skipped for inactivity | as expected as that skip |
| failed | part of that failure |
| disabled | never fatal, as the disabled sync is not |

Each result records the cause: `failure` `upstream-failed`, `upstream-skipped`
or `upstream-disabled`, plus `cancelled_by`. The cause propagates through a
chain: in `A → B → C` with `A` inactive, both `B` and `C` are
`upstream-skipped`.

**Why these two modes.** Each matches one way nbkp is run:

- **`ignore-inactive`** (default) is for the nomad setup nbkp is built for:
  sources and destinations that come and go. A USB drive connected only on
  weekends, a laptop away from home, a server reachable only from one network:
  each is a sync that is not ready *now*, which is normal, not a problem. The
  run succeeds as long as all *active* syncs complete, and the inactive ones are
  skipped without noise. A misconfiguration still aborts the run, since it will
  not fix itself.
- **`ignore-none`** is for runs that a script or a timer schedules on the
  expectation that every drive is there. A missing sentinel or an unreachable
  volume then likely means a problem (a drive not mounted, a server down) rather
  than an expected absence, and the operator wants to be alerted, not to find
  out later that a backup was silently skipped.

**No mode runs a sync with infrastructure errors.** Such a sync would write to a
destination preflight could not vouch for: a btrfs volume whose pruning will
fail, a `latest` that orphan cleanup would misread. When the problem is real,
the sync fails at run time anyway, in a less clear way than preflight reports
it. And a check that is wrong is a bug to fix, not something to work around on
every run. An earlier `ignore-all` mode did attempt such syncs, and was removed
for these reasons.

**Results** — Each sync result carries an `outcome` (`success`, `failed`,
`skipped`, `cancelled`) and, unless it succeeded, a `failure` saying why:

| `failure` | Meaning |
|---|---|
| `rsync`, `command`, `git`, `listing`, `rclone`, `restic`, `borg`, `database`, `sentinel-lost`, `credential`, `flush`, `mkdir`, `snapshot`, `symlink`, `orphan-cleanup` | a step failed |
| `inactive`, `dry-run-pending`, `preflight`, `disabled` | the sync was not attempted |
| `upstream-failed`, `upstream-skipped`, `upstream-disabled` | the sync was cancelled |

`run -o json` exposes them, along with `warnings`:

- for best-effort steps: the snapshot `op`, `path` and `stderr` of the failed
  step;
- under `vanished-files: warn`, for files that vanished from the source during
  the transfer (`vanished-files`): rsync's `exit_code`.

Each warning gives its `kind`, those facts, and the rendered `message`.

**Aborted runs** — When preflight aborts a run, `run` lists the offending syncs
and suggests the matching `nbkp preflight troubleshoot` command for step-by-step
fixes.

- **The suggested command keeps** the same config file (relative to the current
  directory), the endpoint-selection flags, `--strictness` and `--no-mount`. It
  cannot carry `--sync`, which `troubleshoot` does not take.
- **In JSON mode,** the command is the `hint` field.
- **Other commands print the same suggestion,** with the flags each takes:
  `preflight check`; `snapshots show` and `snapshots prune` when a sync failed
  preflight; `disks mount` and `disks umount` when a volume failed. The last
  three do so in human output only: their JSON output is a bare list, with no
  object to carry a `hint` field.

**`snapshots show` / `snapshots prune`** — They accept the same `--strictness`.
Any error makes the command exit 1.

| Sync | Outcome |
|---|---|
| without snapshots (or, for prune, without `retention-rules`) | skipped |
| disabled | skipped, always |
| expected-inactive | skipped (an error under `ignore-none`) |
| with infrastructure errors | an error |

A sync with infrastructure errors is an error because these commands never read
or delete snapshots on a destination preflight could not vouch for.

#### Probe real state, not proxies

Checks observe the actual condition that matters rather than an indirect
stand-in:

- **Daemon reachability** via `udisksctl status` (can we actually talk to
  udisks?), not `systemctl is-active udisks2`.
- **Live mount options** (e.g. `user_subvol_rm_allowed`) via
  `findmnt -o OPTIONS` on the mounted filesystem, not the `/etc/fstab` line or
  the config.
- **Authorization** by attempting the operation
  (`udisksctl unlock`/`mount --no-user-interaction`) and classifying a
  `NotAuthorized` failure, not by stat-ing the `50-nbkp.rules` polkit file. This
  stays correct however the grant is configured (a differently-named rule, a
  group-scoped rule, …) and avoids guessing the file's name or location on a
  remote host.
- **The unlocked cleartext device** by discovering it via `lsblk` (the `crypt`
  child of the LUKS container), not by assuming the `luks-<uuid>` mapper name —
  a LUKS2 label or crypttab entry changes it.
- **Filesystem type** via `stat -f` on the real filesystem (`df -P` and `mount`
  for a local volume on macOS, whose BSD `stat` cannot print it), not a config
  hint. A type that cannot be read is reported, never assumed to support hard
  links.

The deliberate exception is the **fstab-mapping** check
(`findmnt --fstab --target <path> -P -o SOURCE,TARGET`), which reads
`/etc/fstab` — the configuration that *determines* where udisks will mount —
rather than performing a trial mount. So the principle is "observe the actual
state or outcome; only fall back to reading the input config when attempting the
real operation would be destructive or premature." The cost is that detection
does real work (and real SSH round-trips) during preflight, in exchange for
accuracy that doesn't depend on how the host happens to be configured.

##### Why findmnt for every mount query, not udisks

nbkp asks three questions about mounts, and runs `findmnt` for each of them:

| Question | Command | What udisks offers |
|---|---|---|
| Where is this device mounted? | `findmnt --source <device> -n --nofsroot -o SOURCE,TARGET`, then `findmnt -t btrfs --list --json --nofsroot -o UUID,SOURCE,TARGET` | `Filesystem.MountPoints` |
| Which device does the fstab entry for this path name? | `findmnt --fstab --target <path> -n -P -o SOURCE,TARGET` | `Block.Configuration` |
| Which options is this filesystem mounted with? | `findmnt -T <path> -n -o OPTIONS` | nothing |

The third question decides it. udisks reports the options fstab and crypttab
configure (`Block.Configuration`), but not the live option string of a mounted
filesystem. `Block.Configuration` also shows only the options fstab supplies, so
a `user_subvol_rm_allowed` applied through `/etc/udisks2/mount_options.conf`
would be invisible there, and the check would miss one of the two
[mount option routes](#volume-mount-management). `findmnt` reads
`/proc/self/mountinfo`, the kernel's live mount table, so it sees the option
however it was applied.

udisks could answer the other two questions, but `findmnt` answers them too:

- **One source of truth:** the kernel's mount table, not udisks' cached view of
  it.
- **Clean output:** `-o` selects exactly the columns nbkp reads.
- **The same locally and over SSH.**

#### Preflight Conditional Probing

The preflight check system uses two layers: an **observation layer**
(`volume_checks.py`, `endpoint_checks.py`, built on the host probes in
`remote/probes.py`) that probes raw state, and an **error interpretation layer**
(the `status/` package, one module per layer) that decides what constitutes a
problem based on config. Not all capabilities are checked for every volume or
endpoint — probing is selective. This is an intentional design choice driven by
three categories of conditional logic.

##### Physical cascade dependencies

Probe B requires the result of probe A as input. These conditions live in the
observation layer because they represent physical impossibilities, not policy
decisions:

- `rsync_version_ok` requires `has_rsync` — can't run `rsync --version` if rsync
  isn't installed
- `is_btrfs_filesystem` and `hardlink_supported` require `has_stat` — need
  `stat -f -c %T`
- `ZfsDiagnostics` requires `has_zfs` and an existing `staging/`
- `snapshot_names_refused` requires a filesystem that may refuse them, the
  sentinel, and a writable destination
- `reflink_supported` requires a known filesystem type, and asks `xfs_info` only
  on XFS
- `btrfs_user_subvol_rm` requires `has_findmnt AND is_btrfs`
- the cleartext device discovery (`lsblk` of the LUKS container) requires
  `has_udisksctl` and a present LUKS container — can't mount/unmount/lock
  without the discovered device
- `staging_writable` requires `staging_exists`

##### Config-as-input probing

The probe itself needs config values as parameters — without them, the probe
cannot be formulated. These also live in the observation layer:

- Device-present and unlock/discovery probes need `device_uuid` from `mount` —
  the LUKS container or filesystem UUID is the only thing to query
- The fstab-mapping check needs `volume.path` — without a declared path there is
  no expected mountpoint to verify (the discovery model applies instead)

##### Config-as-filter probing

The probe is independent of config values, but only relevant when a feature is
enabled. These are skipped in the observation layer to avoid unnecessary SSH
round-trips (each check is a remote call):

- `snapshot_dirs` and `latest` symlink checks only run when
  `endpoint.snapshot_mode != "none"`
- `StagingDiagnostics` only probed when `endpoint.snapshot_mode` is `btrfs`,
  `zfs` or `reflink` (plus physical prerequisites)

The error interpretation layer already filters based on these same config flags,
so these probes could theoretically always run. However, always-probing would
add 2–5 extra SSH calls per non-snapshot endpoint, which adds up across configs
with many endpoints.

##### Asking a service again before its sync

Preflight asks every service before the first sync. In a run of many syncs, the
network can be gone hours later, and each sync left would then fail after its
own timeouts. So the runner asks the service again just before the sync
(`sync/orchestration.py`), with the same check:

- **No answer** skips the sync, as in preflight. The sync that was running when
  the connection dropped still fails.
- **A refusal** skips it too, and fails the run at the end. The result carries
  what the service said (`service_refusal`), as preflight did not show it.
- **A folder whose sentinel is gone, or has another id than in preflight,** does
  the same. In a dry run, which writes nothing, preflight only warned, and the
  sync goes on, so that a person can preview it before giving the folder an id.

The answer about MEGA is not kept here, unlike in preflight: it would hide the
change that this looks for.

##### Why not always-probe

Consolidating all conditional logic in the error interpretation layer was
considered and rejected:

- **Categories 1 and 2 cannot move** — they encode physical prerequisites, not
  policy. Moving them downstream would just replace cascade conditionals with
  null-checks in the error layer.
- **Category 3 saves real SSH round-trips** with minimal code complexity (2–3
  lines of guards per check site).
- **The `| None` type convention** (meaning "not probed / not applicable") is
  consistently applied across all diagnostics models and well-understood by the
  error interpretation layer.

### How nbkp Tells Drives and Folders Apart

A sync makes its destination match its source, and deletes the rest. When a name
of the config leads to the wrong place, it destroys a backup. Two things can be
wrong, and a path shows neither:

- **The place:** another drive is mounted there, or the path leads to another
  folder.
- **What is copied there:** the sources of two syncs were swapped, and each
  place is the right one.

So each place has an id, and `nbkp.lock` says which one each name of the config
had, and what each destination is a copy of.
[ADR-008](architecture-decision-record.md#adr-008--give-each-place-a-uuid-and-run-only-what-a-lock-file-recorded)
says why it works like this. [Usage](usage.md#prepare-the-drives-and-folders)
says what to run.

**Three rules decide all of the rest:**

1. **Giving an id is explicit.** Only `init` does it, as all later checks rely
   on it.
2. **Recording an id is not.** What does not conflict with the lock is added to
   it. Only ids and sources decide that, and never the files of a folder.
3. **A conflict stops what it concerns, and a person handles it.** nbkp neither
   repairs it nor chooses.

#### The Ids

A place has its id in its sentinel (`sentinel.py`): `.nbkp-vol` at the root of a
volume, `.nbkp-src` and `.nbkp-dst` in the folder of a sync endpoint, or in a
cloud folder.

```yaml
version: 3
id: "9d1e2f3a-4b5c-4d6e-8f70-8192a3b4c5d6"
```

- **It is a random UUID** (version 4), which `init` generates, and the file says
  nothing else. Names, paths and syncs can all change, and the id stays.
- **It never changes.** To give a place another id, a person deletes its
  sentinel first.
- **The two sentinels of a relay have the same id,** as it is one folder.
- **A folder and its in-place snapshots are two places,** each with its id.
- **An empty sentinel has no id.** They were all empty before nbkp had ids, and
  `init` fills them.
- **Each one is written beside itself first** (`.nbkp-dst.new`), then renamed,
  so that none is half there. nbkp never writes one through a link.

#### The Lock

`nbkp.lock` is beside the config (`lockfile.py`):

```yaml
version: 1
volumes:
  laptop:
    id: 5d0b7c1e-93a2-4f6b-8c57-2e41a9d3f608
  usb:
    id: 3b0c8f4e-6a57-4d0e-9a3f-1f2d5c7b8e90
sync-endpoints:
  photos:
    id: 7f3a1b2c-5d4e-4f60-9a8b-0c1d2e3f4a5b
  photos-on-usb:
    id: 9d1e2f3a-4b5c-4d6e-8f70-8192a3b4c5d6
    sources:
      - 7f3a1b2c-5d4e-4f60-9a8b-0c1d2e3f4a5b # the id of photos
services:
  my-cloud:
    backup/photos:
      id: 2c4e6a80-1b3d-4f5a-9c7e-8d0f2a4b6c8e
      sources:
        - 7f3a1b2c-5d4e-4f60-9a8b-0c1d2e3f4a5b
  my-repository: # nbkp made up the id, and restic or Borg the other
    id: 1e3f5a70-8c9d-4b2e-a6f4-7b8c9d0e1f2a
    repository-id: 90af9a3fe75d0c1f7b2e4a6c8d0e1f2a3b4c5d6e7f8091a2b3c4d5e6f708192a
    sources:
      - 7f3a1b2c-5d4e-4f60-9a8b-0c1d2e3f4a5b
  shop-db: # nbkp made up the id, as it cannot write there
    id: 4b6d8f02-3c5e-4a7b-8d9f-0e1a2b3c4d5f
    address: db.example.com:5432
git-servers:
  git.example.com:
    id: 6e8fa0b2-5d7c-4b9e-a1f3-2c4d6e8fa0b2
commands: # one for all of them
  id: 8f0a1b2c-7e6d-4c5b-b3a4-19283746af5e
```

- **The name of the config is the key,** so nbkp knows which id a name should
  have, and that another one is wrong, and not new.
- **`sources` has ids, and not names.** Renaming the source changes nothing for
  its copies, and replacing it does.
- **Every `id` is a UUID of nbkp,** so what is a copy of what is a graph of
  UUIDs. Where nbkp cannot write one, the lock has it next to what tells the
  place from another one there.
- **Syncs are not in it,** nor are their filters, `source-subdir`, retention or
  options. They say what to do with the right places, and not which ones these
  are.
- **It is written whole or not at all,** and sorted by name, so that a diff only
  shows what changed. A link to the file stays a link.
- **It refuses what it does not know,** since writing it again would lose what a
  newer nbkp added.

#### Looking at a Place

`init`, `lock` and the checks before a run start with the same look
(`identity/look.py`), which changes nothing. For each volume, in turn:

1. **Is it the drive of the config?** With a `mount`, nbkp compares the drive
   with all that the config says of it, as `disks check` does, and makes sure
   that it is mounted at the path. With a `path` only, it can only tell that the
   path is not on the disk of the system, as it is when a drive is not mounted.
   A volume that has an id passes: somebody already told it from an empty
   folder.

2. **Which place is it?** nbkp reads the sentinels, and compares the id with the
   lock (`identify`, in `identity/places.py`):

   | The lock has for its name | The sentinel has | `PlaceStatus` |
   |---|---|---|
   | no id | no id | `WITHOUT_ID` |
   | no id | an id that no other name has | `NOT_LOCKED` |
   | an id | the same | `LOCKED` |
   | an id | no id | `LOST_ID` |
   | an id | another | `ANOTHER` |
   | anything | the id of another name of the config | `OF_ANOTHER_NAME` |
   | anything | something that nbkp does not understand | `NOT_UNDERSTOOD` |
   | anything | two ids, in `.nbkp-src` and `.nbkp-dst` | `TWO_IDS` |

**`init` and `lock` also show what a person can recognize the drive by**
(`identity/drives.py`): the disk with its model and size, the filesystem with
its labels and UUID, where it is mounted, the free space, and the names of the
first folders. Nothing is counted, as a drive can hold millions of files. It is
only shown: a fact that cannot be read is left out, and decides nothing. The
checks before a run do not ask for it.

- **The volume comes first.** When it is not the right one, its folders are not
  those of the config, and nbkp leaves them out.
- **The other names count as well,** those of the lock and those that were just
  looked at. That is how two swapped paths, or a folder that was copied with its
  sentinel, show even before they are in the lock.
- **Two volumes with the same UUID in `mount` are one drive** under two names,
  as on two hosts, and share their ids.
- **A volume that is not mounted, or whose host does not answer, is away.** It
  did not lose its id. Both commands skip it and succeed, as the drives are
  rarely all there at once.

#### Giving an Id: `init`

`init` gives an id to the places that have none, and creates the folders and the
snapshot layout that their syncs need. It writes only to drives and cloud
folders, and never to the lock.

**It looks at the whole volume before it writes anything there.** It writes
nothing to the volume when one of these is not as expected:

| It checks | So it refuses |
|---|---|
| that the drive is the one that the config describes | another drive, one that was formatted again, an empty folder where the drive is not mounted |
| the ids in the lock, and those of the other names | a known place that became another, two swapped paths |
| that the folder of a source is there, and not empty unless another sync fills it | a typo in a path, a drive without its files |
| that the same disk is still there, right before it writes | a drive that was swapped or unplugged meanwhile |

The script that writes makes the last check itself: it gets the device and the
mountpoint that the look found, and stops when `df` no longer says the same.

**Without an option, it only shows what it finds.** `--all` sees to all of it,
apart from what nbkp cannot be sure of (`LeftOut`, in
`identity/init_volumes.py`), which has to be named:

| Left out | Why | What sees to it |
|---|---|---|
| A volume with a `path` only | Nothing says which drive it is on | `--volume` |
| The same, on the disk of the system | It may be where a drive is not mounted | `--volume` and `--allow-system-disk` |
| A place with an id in the lock, and none there | It may be another drive, or a new one | its name |
| A sentinel that nbkp does not understand | A newer nbkp may have written it | its name |
| A destination that has files | The next run deletes what its source does not have | `--sync`, or `--allow-existing-files` |

- **The name of a place** is `--volume` for a volume, and `--volume` or `--sync`
  for a folder. To name a drive says nothing of the files on it, so a
  destination that has some needs its sync.
- **A disk image or an encrypted folder** is known by the volume that it is on:
  it has to be named when that one has a `path` only (`is_identified`). One that
  is on no volume of the config is known by its own path.
- **What nbkp creates itself is not a file,** such as an empty `staging`.
- **The endpoint of a repository needs no such name.** A backup to it only adds
  snapshots, and deletes no file that is there.

#### Recording It: `lock`

`lock` takes the ids that it finds into `nbkp.lock`, and writes nothing else. It
is [pure logic](architecture.md#package-map) once the drives were looked at
(`identity/lock_update.py`).

**For each place:**

| `PlaceStatus` | What `lock` does |
|---|---|
| `LOCKED` | nothing |
| `NOT_LOCKED` | adds it |
| `ANOTHER` | conflict: `--volume` or `--sync` accepts it |
| `WITHOUT_ID`, `LOST_ID`, `NOT_UNDERSTOOD` | conflict: `init` has to give it an id |
| `OF_ANOTHER_NAME`, `TWO_IDS` | a mistake, which no option accepts: correct the config, or delete the sentinel that was copied |

**Then for each destination,** it compares the sources in the lock with those
that the config now has, whether their syncs are enabled or not
(`compare_sources`):

| Sources in the lock | In the config | `SourcesStatus` | What becomes of it |
|---|---|---|---|
| none | photos | `MORE` | photos is added |
| photos | photos, videos | `MORE` | videos is added |
| photos, videos | photos | `LEFT_OVER` | the lock has a leftover: `--prune` removes videos |
| photos, videos | photos, music | `REPLACED` | conflict: music may be there instead of videos |
| photos | music | `REPLACED` | conflict: the folder is the copy of something else |
| photos | no sync | `SAME` | kept, as the folder is still a copy of photos |

- **Only the name of the sync accepts another source.** The sources of the lock
  are then those of the config.
- **The lock never has a loop** (`copies_among`). When a new source is itself a
  copy of the destination, directly or through others, the sync goes the other
  way than before, and would put an older state over what is newer. It is a
  conflict, also for a destination that has no source yet, as the originals of a
  restore have none.
  - **`--sync` accepts the new direction and forgets the former one,** so going
    back to it has to be accepted as well. What the syncs of the config still
    copy stays.
  - **The sentinels do not tell.** After one restore, both folders have both of
    them, and either direction looks prepared.
- **Most destinations have one source,** as the config refuses a second sync to
  an endpoint. Several are for repositories, also for one on a volume, and for
  [cloud folders that syncs can share](#sharing-a-folder-on-a-service).
- **A source without an id in the lock counts as an unknown one.** Its copy gets
  its own id, and the source once it is known. It may also stand for a source
  that is gone, so this is a conflict, and not a leftover.
- **When a source gets another id,** such as on a new drive, its copies are a
  conflict too. `--sync` accepts both at once.

**What does not conflict is recorded, even next to a conflict.** The command
then exits with code 1.

#### What Left the Config

The lock has nothing that the config does not have. An entry whose volume,
endpoint, service, cloud folder or git server is gone, or a source that no sync
copies any more, says that the lock is not the one of this config (`leftovers`).
Something was renamed or removed, or the file belongs to another config.

- **It stops everything,** and not one sync, as it belongs to none. It happens
  right after an edit, when somebody is there.
- **`lock --prune` removes it, and nothing else.** It only compares the two
  files, so it needs no drive.
- **A renamed endpoint keeps its id,** as its folder has it: after `--prune`, it
  is added under its new name. Its copies still have the right source.
- **`lock --reset` is not for that.** It starts from an empty lock, and so
  forgets the places that are away. When they are back, a wrong drive among them
  would be added like a new one. It is for a lock that cannot be used any more,
  and no message suggests it. It shows what it forgets, and what is not the same
  as before.

#### What a Run Does

- **Before it copies anything,** it looks at the places that its syncs use, and
  adds what does not conflict to the lock. It says what it added, and never
  changes or removes an entry. The [pre-flight checks](#pre-flight-checks) do
  the looking (`preflight/identity_checks.py`), and the run records
  (`identity/findings.py`) once they are all done.
- **A conflict stops the syncs that use the place,** and the others run. It is
  an error of the volume (`ID_CONFLICT`) or of the endpoint (`ID_CONFLICT`, or
  `SOURCE_CONFLICT` for a copy of something else). A dry run goes on, with a
  warning, and adds nothing.
- **A drive that could not be looked at is an error, also in a dry run**
  (`ID_UNKNOWN`), as nothing says which one it is.
- **Leftovers fail the whole run,** and `preflight check` too, before anything
  is mounted. A dry run, `preflight troubleshoot`, `snapshots prune` and `sh`
  only warn.
- **When the lock cannot be written,** only the syncs that need a new entry stop
  (`LOCK_NOT_WRITTEN`). Otherwise, the next run would take whatever is there for
  new again.
- **A missing sentinel in the folder of an endpoint is an error,** once the
  volume has shown its own id. Before that, the drive is only away.
- **`preflight check` and `troubleshoot` say the same,** and record nothing.
- **`snapshots create` is a run. `snapshots prune` deletes, so it stops on a
  conflict too,** and records nothing. `snapshots show` does not look: reading
  the snapshots of another drive does no harm.
- **The [generated script](#shell-script-generation)** has the ids of the moment
  it was generated, and checks them without the lock.

#### On Services

- **A cloud folder** has a `.nbkp-dst`, or a `.nbkp-src` for an import, as a
  folder on a drive does (`identity/cloud.py`). The config has no name for it,
  so the lock has it under its service and its path (`CloudFolder`). Another
  spelling of a path is the same folder, and the whole remote has an empty path.
  - **The engine only says what is in the sentinel,** in its answer about the
    service, and `identity` compares it with the lock. So a run asks the service
    once for both.
  - **Another `path` is another folder,** and not a conflict. The former one is
    a leftover, which only `--prune` removes, so an edit is noticed all the
    same.
  - **Two remotes can lead to one folder,** which its id shows. It is no mistake
    when its syncs [can share it](#sharing-a-folder-on-a-service), so nbkp
    decides once it knows all the folders. If they cannot, it stops both, as
    nothing says whose files these are.
  - **Each sync only reads the sentinel of its direction,** so nbkp compares
    those of an export and an import of one folder. Two ids are a conflict that
    no option accepts (`TWO_IDS`), as on a volume.
  - **The folder of an import is a source,** and its id is in the `sources` of
    the endpoint that it is copied to. `init` gives it an id only when it has
    files, or when another sync fills it.
  - **The sentinels of nbkp before the lock** named the syncs, and had no id.
    They count as having none.
- **A repository** has an id of restic or Borg already, which is not a UUID.
  nbkp makes up one, and the lock has both under the name of the service
  (`Repository`): `id`, and `repository-id` to compare. `check.sh` prints the
  latter with the first answer of the repository, so nothing more is asked.
  - **`init` has nothing to do there.** A `repository-id` that the lock does not
    have is added. Another one is a conflict, which `lock --service` or `--sync`
    accepts. The `id` stays, as it is still what the name of the config is for.
  - **One on a volume is in a sync endpoint,** which has its own id too, and the
    sources. So the entry of the service only has the two ids.
  - **Two services can have one repository,** and then the same `id`. A backup
    only adds to it, so this is no mistake.
- **Where nothing can be written,** nbkp makes up the id, and the lock has it
  next to the address (`AddressLook`): for a database server or a forge
  (`Server`), and for a folder on a service that is `read-only`. An address
  never has a user name or a password.
  - **It is added once the service answered,** as an address that never did may
    be a mistake.
  - **Another address is a conflict.** `lock --service` or `--sync` accepts it,
    and the id stays: it is the same source, elsewhere. A source that is really
    another one gets another name.
  - **A service that gets another name** loses the id with `--prune`, as nothing
    there holds it. Its copies then conflict, and `--sync` accepts them.
- **A git server** has no name in the config, so its host is its name
  (`GitServer`), whether the URLs are for HTTPS or SSH. A sync can have several,
  and each is a source of its destination. With another host, it is another
  source, which `--sync` accepts.
- **The commands without a source** have one id together (`Commands`), as nbkp
  does not know what they fetch. It is there to tell them from other sources.

#### What It Does Not Notice

- **Another source behind the same address,** as its id is only in the lock.
- **Two commands without a source that swap their destinations.**
- **A clone of a whole disk,** sentinels included. With a `mount`, two drives
  with one UUID in one host are refused.
- **A wrong filter or `source-subdir`,** and a source that lost its files. The
  places are still the right ones.
- **A folder that another config writes to.** It has an id that the lock does
  not know, like any new one.
- **A lock that was lost.** The next one is filled with the places as they are,
  so keep it with the config.

### Endpoint Filtering

When a remote volume declares multiple SSH endpoints, nbkp selects the best
reachable one at runtime. This enables nomadic usage where the same config works
across different network contexts (e.g. home LAN vs public internet).

**Volume-level exclusion** — When `--exclude-location` is set and *all* of a
volume's candidate endpoints carry a matching location tag, the volume is
skipped entirely: no SSH connection is attempted. Syncs that reference it are
marked inactive, with a `LOCATION_EXCLUDED` reason.

- **This is the only hard filter.** It avoids slow SSH timeouts when a location
  is known to be unreachable.
- **Preflight's reachability-only probes** of the other endpoints (bastions,
  unselected alternates, unused endpoints) likewise skip every endpoint tagged
  with an excluded location. Under `--sync`, they cover only the endpoints the
  selected syncs' volumes can be reached through.

**Per-endpoint selection** — For volumes that are not excluded, the best
endpoint is selected using a soft filter chain:

1. Gather candidate endpoints: the volume's `ssh-endpoints` list, in order, or
   its `ssh-endpoint` alone when no list is set
2. Exclude endpoints whose host cannot be DNS-resolved
3. If `--exclude-location` is set, remove endpoints with a matching location tag
4. If `--location` is set, prefer endpoints with a matching location tag
5. If `--network` is set, prefer endpoints with matching network type (`private`
   for LAN, `public` for WAN)

Each step is a **soft filter**, applied per volume: when it would eliminate all
of that volume's remaining candidates, it is silently skipped, and the previous
candidates are kept. The first remaining candidate is used.

- **Filters degrade gracefully.** `--location office` has no effect on a volume
  none of whose endpoints is tagged `office`, rather than causing a failure.
- **Step 2 applies even when no flag is given.** A volume with a single
  candidate skips it, since no filter could change the choice.

**Unknown locations are rejected** — Before any selection, the location *values*
are checked against the config. A `--location` or `--exclude-location` value
that no SSH endpoint declares (in `location` or `locations`) is treated as a
typo: the command exits with code 2 without running anything. The error goes to
stderr, or under `-o json` to stdout as a JSON `{"error": ...}` object with
reason `unknown-location`. So `--location office` is accepted only when at least
one endpoint somewhere in the config is tagged `office`.

Preflight probes each remote volume through the endpoint selected for it and
reports the result under that endpoint, so two volumes sharing a primary
endpoint can be reached (and reported) through different routes.

Both `--location` and `--exclude-location` can be used together. Exclude is
applied first, then include narrows further. This is useful when most endpoints
lack location tags — instead of listing every location to include, you can
exclude the ones you want to skip (e.g. `--exclude-location home`).

### Shell Script Generation

The `sh` command compiles a config into a self-contained bash script that
reproduces the same backup operations as `run`, without requiring Python or the
config file at runtime. The generated script preserves all sync functionality:
rsync commands, SSH options, filters, snapshot creation and pruning, pre-flight
checks, dependency ordering, and failure propagation. See
[Usage](./usage.md#sh--generate-a-standalone-backup-shell-script) for details.

It follows the same run structure as `nbkp run`:

1. **Preflight, for every sync, before any sync starts.** Each sync has a
   generated `<sync>_preflight` function that classifies it:
   - *inactive*, checked first: a missing `.nbkp-vol`, or an unreachable host;
   - *blocked*, which skips that sync alone: a sentinel without the id that
     `nbkp.lock` had when the script was generated, a missing `.nbkp-src` or
     `.nbkp-dst`, or rsync missing, older than 3.1 or openrsync. In a dry run, a
     wrong id is only a warning;
   - *broken*: missing snapshot tools, a wrong filesystem, a missing
     `user_subvol_rm_allowed`, staging not a subvolume, FAT/exFAT under hard
     links, a missing or invalid `latest`, an unwritable directory, or a source
     whose snapshots are not set up or cannot be taken;
   - *pending*: a dry run whose source snapshot only an upstream sync would
     create;
   - *active* otherwise.

   Like `nbkp preflight`, it also logs a warning, without failing, when the
   snapshot a btrfs destination's `latest` points to is not read-only.

2. **Strictness.** `--strictness` (default `ignore-inactive`) decides whether
   those results abort the run, with the same matrix as
   [Strictness](#strictness).

3. **Syncs in dependency order:**
   - Inactive syncs are skipped without counting as failures.
   - Syncs downstream of a failed, skipped or disabled sync are cancelled, as in
     `run`. A cancellation caused by a disabled sync never counts as a failure.
   - Each sync function runs in a `set -e` subshell, so any failing step, not
     only rsync, stops that sync before `latest` moves. The script never calls a
     bash function in a `||` or `if` context, since that silently disables
     `set -e` inside it.

**The ids are in the script** (`sh/places.py`), as it runs where there is no
lock. A place that had none in the lock, or a destination that had another
source, blocks its syncs in the script too: nothing could tell the right drive.
`sh` names these syncs on stderr. The script never writes the lock.

The script takes the run lock `nbkp run` holds, with `flock(1)` where it is
installed (see [The Run Lock](#the-run-lock)).

Paths are quoted for each shell that interprets them: locally, and once more
inside the command string sent over SSH.

- **Only two things are expanded at runtime:** the snapshot timestamp and the
  snapshot-name loop variable.
- **Snapshot names read back from the destination** are filtered to
  timestamp-shaped names before use.

Only rsync syncs, with all their snapshots, are supported yet (see
[Command Syncs](#command-syncs)). What `sh` deliberately leaves out of `run` is
listed, with the reasons, in the header of every generated script: mount
management, endpoint re-selection, Rich and JSON output, Paramiko-only SSH
options, stopping a remote-to-remote rsync when interrupted, and the
orchestrator's own coreutils checks.

### Outputs

Commands print human-readable output (Rich tables, spinners, progress bars).
Every command also prints JSON for scripting, except those
[features.md › Outputs](features.md#outputs) lists.

`run` also has four progress display modes: `none`, `overall`, `per-file` and
`full`.

- **In human output with any mode but `none`,** rsync's output is shown as it
  streams.
- **Shown or not, a sync's result keeps only the last 65,536 characters of it,**
  stdout and stderr merged. The whole of it can run to hundreds of megabytes
  over millions of files (JSON output with `--progress per-file` included), and
  rsync's error, when it fails, comes last.

### Command Syncs

A command sync (`type: command`) runs on the host that holds its endpoints, as
the user nbkp runs as there, without a shell.

- **Directories.** `{source}` and `{destination}` are replaced in one pass, by
  the directories rsync would use: `latest/` for a source with snapshots, and
  `staging/` for a btrfs, ZFS or reflink destination, which is snapshotted once
  the command succeeds.
- **No hard-link destination**, since the command may edit files in place
  ([why](#why-some-engines-cannot-write-into-hard-link-snapshots)).
- **Sentinels.** rsync is told not to touch them. A command that mirrors a
  directory may delete them, and later runs would then take the drive for an
  absent one and skip the sync without failing. So they are checked again after
  the command, and the sync fails (`sentinel-lost`) when one is gone.
- **Programs.** The command's own and those in `requires` are looked up with the
  other host tools. A missing one gives the sync `ENGINE_TOOL_UNAVAILABLE`, and
  says nothing about the host's other syncs. rsync is not required on a host
  whose enabled syncs all run commands.
- **Availability.** `available-when` runs last in preflight, and only for an
  enabled sync whose endpoints are active and whose programs are there. It runs
  [again just before the sync](#asking-a-service-again-before-its-sync).
  - A check that fails, takes over 30 seconds, or loses its connection gives the
    sync `SERVICE_UNAVAILABLE`, an inactive error. An exit code cannot tell
    “unreachable” from “refused”, which is why the documentation asks for a
    check that tests nothing but reachability.
  - `snapshots show` and `snapshots prune` skip the check: they only touch what
    earlier syncs wrote.
- **Credentials.** The command gets each secret in its environment, which only
  the same user and root can read. It is never on a command line, in a file, in
  a plan or in a result.
  - **On a remote host,** the secrets are the first lines of the `ssh`'s
    standard input. The `sh` script that runs the command reads and exports them
    with shell builtins, so they are on no command line there either.
  - **Its output is masked:** a secret it prints becomes `***`, on screen and in
    the result. One that it transforms first, such as in base64, is not
    recognized.
  - **It gets no other secret.** The `NBKP_PASSPHRASE_*` variables, which hold
    them all for the `env` provider, are removed from the environment of every
    transfer.
  - **A missing one** gives the sync `CREDENTIAL_UNAVAILABLE`, which blocks that
    sync alone, as a missing program does. If its drive is absent too, it is
    only inactive: the credential is still asked for, so that the approval a
    credential store wants is not left to the day the drive is there.
  - **The `prompt` provider** is not asked during preflight, but just before the
    command runs: `available-when` does not get the secrets, so nothing in
    preflight needs them.
- **Files of this machine** (`config-files`). A local command gets their paths
  in its environment. A remote one gets copies, sent and deleted
  [as rclone's configuration is](#rclone-syncs).
  - **It takes `allow-remote`**, although the files should hold no secret: nbkp
    knows the format of rclone's file, and can refuse one in clear, but not that
    of any tool.
  - **A missing one** gives the sync `CONFIG_FILE_REFUSED`, which blocks that
    sync alone.
- **Interruption.** The command is stopped as rsync is, on a remote host too.
- **Generated scripts** do not support command syncs yet. `sh` refuses a config
  that has an enabled one, rather than write a script that does less than `run`.

### Git Syncs

A git sync (`type: git`) runs one POSIX shell script on the host that holds its
endpoints, `mirror.sh`. A script rather than a command per repository: over SSH,
several round trips for each of a few hundred repositories would take minutes.
It travels as an argument of `sh`, so the host needs nothing but `git`.

- **Which git.** 2.9 or later. nbkp gives an empty `credential.helper` to leave
  the user's own helpers out, which an older git ignores: it could then sign in
  with the user's password instead of the configured one. Preflight gives a sync
  with an older git `ENGINE_TOOL_UNAVAILABLE`.
- **New or known.** A repository without a mirror is cloned with `--mirror`, and
  one with a mirror is fetched with `--prune`, which also takes rewritten
  branches. A fetch does not follow a change of default branch, so the script
  does. Without that, a restored clone could check out a branch that is gone.
- **Hard-link snapshots.** The new snapshot starts as a local clone of each
  previous mirror, so a rewrite leaves the older ones as they were
  ([why](#why-some-engines-cannot-write-into-hard-link-snapshots)).
- **Never hard-linked to the original.** `git clone` would do that for a source
  on the same filesystem, and one bad sector would then hit both copies.
- **A repository that is gone keeps its mirror**, with a `mirror-kept` warning.
  A token that lost a permission sees fewer repositories, and deleting the
  others would spread the loss to the backup.
- **Git LFS files** are not in a repository, which only has a pointer to each,
  so a mirror of it looks complete without them. `git lfs fetch --all` gets
  those of every commit into the mirror, where a clone of it finds them.
  - **Who uses it** shows in the history: a commit that puts `filter=lfs` in a
    `.gitattributes`. Searching it takes long in a large repository, so the
    script keeps a hash of the refs in the mirror's configuration
    (`nbkp.lfs-refs`) once it has every file, and looks again only when they
    change.
  - **Without git-lfs on the host**, the run warns (`lfs-not-installed`) and the
    sync succeeds. Preflight cannot tell before the repositories are there, and
    asking everyone for git-lfs would stop syncs that do not need it.
    `hosts setup` installs it.
  - **A file that the server no longer has** is a warning too
    (`lfs-files-gone`), as it will not come back: failing would stop the backups
    of the sync for good. git lfs has one exit code for all, so the script reads
    its message. Any other failure fails the sync.
  - **Copied, never hard-linked to the original.** git lfs links the files of a
    repository on the same disk, without an option against it. The script finds
    those links by inode, and puts a copy in their place.
  - **In hard-link snapshots**, the files are linked from the previous mirror.
    git lfs writes a file beside its place, then renames it.
- **Failures.** The script goes on after a repository that fails, and exits 1 at
  the end, so no snapshot is taken from an incomplete run.
- **Nothing runs on after it.** git's automatic upkeep usually goes to the
  background, where it could write during a snapshot or keep a drive busy. It
  stays in the foreground, and stopping the script stops git.
- **Sign-in.** git never prompts. With a `credential-id`, the script sets a
  credential helper for that server alone, for its own git commands only, which
  reads the password from the environment. So a redirect to another server does
  not get it, and neither the command line nor the mirror's configuration holds
  it. [How the secret reaches the host](#command-syncs) is as for a command.
- **Availability.** `reachable.sh` asks each server for one repository, all at
  the same time and without the credential. Any answer counts, a refusal too:
  that is for the run to report. git has a single exit code for all failures, so
  the script reads its message to tell “nobody answered”. A message it does not
  know counts as an answer, so that the sync runs and shows it.
- **Generated scripts** do not support git syncs yet.

### Forge Syncs

A forge sync (`type: forge`) is a git sync whose list of repositories comes from
the API of a forge, a server that hosts git repositories. The `type` of its
service picks the engine that reads that API. All the rest is the same for every
forge.

- **Listing runs on the orchestrator**, with
  [PyGithub](https://github.com/PyGithub/PyGithub), so a remote host needs only
  `git` and `ssh`. PyGithub comes with the optional extra `nbkp[forge]`. Without
  it, the sync gets `ENGINE_EXTRA_MISSING`, and the others run.
- **Each engine is only the requests and the page that creates a token.** GitHub
  has a client library. The others need a few `GET` requests, which `rest.py`
  sends with `requests`, rather than a library each.
- **On GitHub, an owner takes one of three requests.** The listing of a user has
  public repositories only, even with that user's token. So the token's own
  account is listed with the request for the signed-in user, and an organization
  with its own.
- **On GitLab, an owner is a group or a user**, and only asking tells which. A
  group is listed with its subgroups, without the projects that others share
  with it. A project whose repository is turned off is left out, as git would
  fail on it. Someone who is not signed in gets a shorter answer for a user's
  projects, which does not say which are forks: `forks: false` then fails,
  rather than mirror forks.
- **On Forgejo, one request lists a user or an organization**, private
  repositories included when the token sees them. nbkp does not use the one for
  the signed-in user, which adds the repositories of others that the user works
  on. A private organization has an empty list for those who cannot see it, as
  if it had no repositories, so nbkp asks for the owner first and fails when
  there is none.
- **A wiki is a repository of its own**, at the address of its repository with
  `.wiki` before `.git`, on each of these forges. The API only tells whether it
  is turned on, which it is by default. Without a page, GitLab has an empty
  repository for it, and the others none, so the script has to ask.
  - **Only once its repository was mirrored**, so the server answers and takes
    the sign-in. “Not found” and a refusal then mean that there is no wiki:
    forges do not tell the two apart. Forgejo gives no reason at all, only git's
    own hint. Any other message fails the sync, such as a lost connection.
  - **A slash before the path of a mirror** asks for the wiki too. An argument
    of its own would take room, and [a remote host](#git-syncs) gets all of them
    in one command.
  - **A wiki that is gone keeps its mirror**, as a repository does.
- **A flat layout takes one owner.** `layout: flat` leaves the server and the
  owner out of a mirror's path. Validation refuses it for two owners even when
  no name is shared, since either could create a repository that is, later.
- **Timeouts and retries.** PyGithub retries 10 times by default, and waits as
  long as a rate limit asks, and so can `requests`. nbkp retries 3 times and
  waits 90 seconds at most when listing. In preflight it does not retry, as
  being offline must be found quickly.
- **No answer or a refusal.** A connection that fails and a server error give
  `SERVICE_UNAVAILABLE`, an inactive error. Any other error, such as a token
  that expired, gives `SERVICE_REFUSED`, which fails the run once the other
  syncs have run. The host that clones is asked too.
- **The address for SSH comes from the config**, `ssh-url` on the service, and
  by default is the host of `url`. Each forge gives one with every repository,
  but preflight needs it before anything is listed, and a run would then connect
  wherever the server says.
- **SSH by default.** The token then only lists the repositories: it needs no
  access to the code, and never leaves the orchestrator. `signs_in.sh` asks for
  a repository without a prompt, which need not exist. A server that says so has
  taken the key. An unknown host key or a refused one gives `SERVICE_REFUSED`,
  since neither will change by itself. Over HTTPS, `reachable.sh` asks a remote
  host whether it reaches the forge, and the token goes to git.
- **A refused token is masked** in what the forge says, since Forgejo repeats it
  in its message.
- **No password from `~/.netrc`.** `requests` would use one on its own, even in
  the place of the token, so `rest.py` always says who signs in, or that nobody
  does.
- **Where the token comes from.** The credential provider first, then for GitHub
  the variables `gh` reads (`gh help environment`), then `gh auth token`. That
  command finds the token wherever `gh` stored it, a keychain or a file. When it
  fails or is not installed, there is no token. `gh` puts the variables first,
  but a `credential-id` is an explicit choice, often of a token that can do less
  than the one a shell happens to export. nbkp never lets that second token go
  further than the config allows:
  - Only a credential that GitHub services alone use, all on the same server,
    falls back to them, so a LUKS passphrase never comes from `GH_TOKEN`.
  - Without a `credential-id`, validation cannot ask for `allow-remote`. The
    token is then left out of an HTTPS sync to a remote host.
- **An empty list is a failure.** Success would hide a typo in an owner, or a
  token that lost its access.

### rclone Syncs

An rclone sync (`type: rclone`) runs `rclone sync` on the host that holds its
endpoint, through a script (`transfer.sh`). It needs rclone 1.46, the first with
`--links`, which preflight checks. It is tested with 1.60, the version in Debian
13, and with a current one.

- **rclone owns the accounts.** nbkp passes the password of its configuration
  file in `RCLONE_CONFIG_PASS`, and rclone never prompts
  (`--ask-password=false`). rclone writes refreshed sign-ins back to that file,
  so nbkp could not hold them itself.

- **The configuration file** is the service's `config-file`, or rclone's own.
  The setting wins over `RCLONE_CONFIG`, as an explicit choice does elsewhere.
  The scripts resolve it, on the host that runs rclone, as only that host knows
  its home directory. They get a `~/` path without its `~`, which a script
  cannot hold (`syncengine/script.py`). The option `--config` stays refused in a
  sync, as the checks would not use it.

- **A file that is sent** (`send-config-file`) goes to the host for each rclone
  command, on standard input after [the secrets](#command-syncs). The `sh`
  script that runs the command writes it to a directory of `mktemp -d`, which
  only its owner can read, and deletes that when the command ends. The script
  ends with its input, so this holds for an interruption and a lost connection
  too.
  - **A copy for each command, not an installed file.** There is then nothing to
    compare or to bring up to date. What a crash leaves behind is encrypted.
  - **The file is checked here first**: it must be there, and have rclone's
    marker of an encrypted one. That gives `CONFIG_FILE_REFUSED`, before
    anything is sent.
  - **Renewed sign-ins are not brought back.** A lost connection would lose one,
    and some providers accept the old one only once. So `check.sh` refuses a
    file where a remote has a `token`, which is where rclone keeps every OAuth
    sign-in, or is of a type that keeps its own (Proton Drive, iCloud Drive,
    Internxt, PikPak). It asks rclone on the host (`rclone config dump`), as
    this machine may have none. What other types save, such as MEGA's session,
    they get again with the password in the file.
  - **The whole file counts**, not only the remote of the sync, as an alias or a
    `crypt` remote leads to others.

- **An unencrypted file is refused** when there is a `credential-id`, as rclone
  ignores a password it does not need. `check.sh` looks for the marker in the
  file, since `rclone config encryption check` only exists from version 1.69.

- **Sentinels are left out** with the first filter (`- .nbkp-*`), which also
  keeps an import from deleting them. The options that could undo it, such as
  `--delete-excluded` or `--include`, are refused when the config is loaded.

- **System files are left out** in the same way (`- .DS_Store`,
  `- /.Trashes/**`, ...), the second kind when the endpoint is a whole volume.
  Those already on the other side stay there, as rclone has no rule that only
  hides a file.

- **Symlinks need `--links`.** Without it, rclone leaves them out and still
  succeeds. With it, rclone refuses to start from a symlink, so the script
  resolves `latest` first.

- **An empty source empties the other side**, as `rclone sync` does. What tells
  that a source is the right one is its sentinel, and not its files. An import
  needs one too: some storage, such as S3, shows a folder that does not exist as
  an empty one, and a wrong `path` would delete what was imported.

- **A missing `source-subdir` fails the export**, as the script cannot enter it.

- **No hard-link destination**, since rclone may change files in place
  ([why](#why-some-engines-cannot-write-into-hard-link-snapshots)).

- **The folder has an id,** in a `.nbkp-dst` for an export and a `.nbkp-src` for
  an import ([why](domain.md#the-folder-of-a-sync-on-a-service)). `check.sh`
  reads it (`rclone cat`), in preflight and again before the sync, and
  [the lock](#on-services) says whether it is the right one.
  - **When it can be read, nothing else is asked**, which also tells that the
    service answers and that the remote is the right one.
  - **When it cannot, nbkp lists the folder**, as below, to find out why. Some
    storage, such as S3, gives nothing for a file that does not exist, and no
    error. So only the list tells a missing sentinel from an empty one.
  - **Only `init` writes it** (`rclone rcat`, which creates the folder too), and
    then checks again. A folder that has files is left to the person, who sees
    them first, as nothing says whose they are.
  - **With a wrong password, a `crypt` remote looks empty.** rclone leaves out
    the names that it cannot decrypt, and succeeds. A run would upload
    everything once more, beside the first copy. The missing sentinel stops it,
    and `init` does not mark such a folder with `--all`: rclone mentions those
    names among its messages.
  - **When another export has the same folder,** nbkp checks that they can
    [share it](#sharing-a-folder-on-a-service), each time it reads the sentinel:
    the filters may have changed since.

- **No answer or a refusal.** `check.sh` lists the folder, with short timeouts
  and no retries. rclone has one exit code for most failures, so its message
  tells whether nobody answered (`SERVICE_UNAVAILABLE`). Any other failure is
  `SERVICE_REFUSED`. The message also tells when the configuration has no such
  remote, which has a fix of its own (`RefusalKind`).

- **A remote that leads to a folder of the host is refused**
  (`SERVICE_LOCAL_FOLDER`), as it hides which volume the sync depends on
  ([the rule](guidelines/sync-engines.md#reach-data-on-a-volume-through-a-sync-endpoint-only)).
  Only rclone's configuration tells, so this is a check and not a config error.
  `check.sh` reads it with `rclone config dump`, and follows the `remote` and
  the `upstreams` of each remote, as an alias, `crypt`, `union` or `combine` has
  one. Before a restic or Borg repository at `rclone:<remote>:<path>` is opened,
  the same script looks at that remote. It does not see a remote that is only in
  the environment (`RCLONE_CONFIG_<NAME>_TYPE`), nor one that reaches the host
  through a server on it, such as SFTP.

- **A folder that does not exist** has its own exit code. For an export, nbkp
  then asks about the remote alone, as `init` creates the folder of the `path`,
  and not the remote's own. That one has to exist (`REMOTE_FOLDER_MISSING`): it
  more likely moved. Most cloud storage with buckets has no folders inside them,
  so there only a missing bucket is noticed.

- **A failed MEGA sign-in says nothing about the network**, as rclone's MEGA
  library drops the reason. So nbkp then asks for a page of MEGA, once a host
  and preflight. It does so with rclone, which is there anyway and goes through
  the same proxy as the sync.

- **A gateway hides the storage behind it.** nbkp recognizes MEGAcmd by the
  header of its listings, `Server: MEGAsdk`, which `check.sh` has rclone show
  (`--dump=headers`). It sees through aliases, and needs no setting. MEGAcmd's
  errors have no such header, and need none:

  | What MEGAcmd answers | The sync is |
  |---|---|
  | Nothing, as it is not running | skipped |
  | The folder, while MEGA is out of reach: it lists what it remembers, and only fails to read files | skipped, after asking MEGA (`GATEWAY_CUT_OFF`) |
  | 404, as the folder was renamed, moved or deleted | refused, as for any remote (`REMOTE_FOLDER_MISSING`) |
  | 403, as the folder is not served | refused, with what rclone says |

  - **MEGAcmd answers from memory whatever it can.** Only a change of a folder
    reaches MEGA for sure. So nbkp creates and deletes an empty folder,
    `.nbkp-health-check`, at the root of the remote, which every sync leaves
    out. A preflight does so once for each MEGAcmd, and a run once more before
    each sync, dry runs included.
  - **A check that got no answer can leave that folder behind.** MEGAcmd does
    not forget the request when nbkp stops waiting, after 20 seconds, and
    creates the folder once MEGA is back. The next check deletes it.
  - **On the host of the sync, nbkp asks MEGA itself instead,** as above. That
    is quicker, and writes nothing. Whether MEGAcmd is on that host is told by
    the address that rclone asked, in the same headers: a loopback one. A tunnel
    to another machine looks the same.
  - **A proxy set in MEGAcmd only** (`mega-proxy`) is unknown to rclone. When
    both are on one host without another way out, nbkp then finds MEGA out of
    reach. Set `HTTPS_PROXY` for nbkp too.

- **Generated scripts** do not support rclone syncs yet.

#### Sharing a Folder on a Service

Two exports can [have one folder](domain.md#two-syncs-in-one-folder) when no
file passes the filters of both. `syncengine/rclone/filters.py` looks for such a
file, and `sharing.py` says what follows from it.

- **Each rule becomes an automaton**, which reads a path one character at a
  time. A list of rules is the state of each of them, and the first rule that
  matches decides, as in rclone.
- **The search goes through the two lists at once,** breadth first, over every
  pair of states that some path leads to. When none lets a path through, no such
  path exists, whatever its length. Otherwise the path that led there is the
  example of the error, and one of the shortest.
- **Only the characters that the rules tell apart are tried**, with one that
  stands for all others, and a letter with an accent.
- **Two names can be one file.** macOS, Windows and much cloud storage ignore
  case, or how an accent is encoded, and a remote does not tell. So nbkp
  compares the names as such storage would, which is why `- *.jpg` and `+ *.jpg`
  are no proof: one leaves out `a.jpg`, and the other lets `a.JPG` through.
  `--ignore-case` has rclone's filters ignore it too, and counts here.
- **What is not understood is no proof:** regular expressions, `***`, a negated
  class such as `[!a]`, which has changed between versions of rclone, and the
  options that change the names of the files, such as `--suffix`. So are filters
  that take more than 50,000 pairs of states, a few seconds.
- **Directories are ignored.** rclone also skips whole directories that no rule
  can let through. This only leaves more out than nbkp takes into account.
- **The tests ask rclone** what it lets through, for the rules of each kind, and
  compare (`tests/integration_fs/test_rclone_sync.py`).

nbkp compares the filters when it checks the folder, and not when it loads the
config. Two remotes can lead to one folder, such as one that is encrypted and
one that is not, or one that adds checksums. Only the id shows it. Hence also
the single error for two exports on one remote: folders inside one another,
where no sentinel would show the conflict.

No option accepts two syncs that cannot share a folder. Only the config can
change that, or `unsafe-share-folder-with`, which names an export of the same
config.

### restic Syncs

A restic sync (`type: restic`) runs `restic backup` on the host that holds its
source, through a script (`backup.sh`), then `restic forget --prune` when it has
`retention-rules`. It needs restic 0.17.1, the first whose exit code tells a
wrong password. Why nbkp runs restic itself is in
[ADR-007](architecture-decision-record.md#adr-007--run-restic-itself-and-not-a-wrapper-around-it).

- **restic has the history.** nbkp takes no snapshot of the repository and
  prunes none.
- **The `retention-rules` of each tool are a model of their own,** without a
  base that they share. The tool applies them, and the same name does not mean
  the same in all of them. So a model has the rules of its tool only, the config
  reference says what each does there, and nbkp does not try to make them alike.
- **The sync finds its snapshots by a tag and a host,** `nbkp:<slug>` and the
  slug of the volume. It forgets no others, so a repository can be shared. The
  name of the machine is not used, as that of a laptop changes with the network.
- **It starts inside the directory** (`cd`, then `backup .`). Given `latest`,
  which is a symlink, restic would back up the link alone, and succeed. The path
  it records is the one in `PWD`, so it stays the same from run to run, and
  restic finds the previous snapshot to compare with.
- **`--ignore-inode` for a source with snapshots.** Each snapshot is made of new
  files, or of files whose links changed, and restic would read all of them
  again. Size and modification time still tell a changed file.
- **Every pattern of `exclude` is made absolute** by the script, as restic
  matches it against the whole path, which the config does not know: `/cache`
  becomes `<source>/cache`, and `*.tmp` becomes `<source>/**/*.tmp`. Otherwise,
  a pattern could match a directory above the source and leave everything out.
  So did nbkp's own `.nbkp-*` with in-place snapshots, which are in
  `.nbkp-snapshots`.
- **A backup that missed files deletes nothing.** restic exits with 3 when it
  could not read some. The snapshot is kept, the sync fails, and `forget` does
  not run, so that the last complete snapshot stays.
- **An empty source is an error** to restic, and no snapshot is made.
- **Locks.** A run that was killed leaves a lock, which would block every later
  `forget`. The script runs `restic unlock` first, which removes only those
  whose process is gone, or that are old. It waits ten minutes for the others.
- **No answer or a refusal.** `check.sh` reads the repository's config. A
  missing repository and a wrong password have exit codes of their own. For
  anything else, restic tries again for minutes, whether it is offline or the
  keys are wrong, so the script stops it after 15 seconds, and the reason restic
  gave tells which one it was.
- **A missing repository is never created**: the address may be wrong, and the
  older snapshots elsewhere. Preflight gives the command.
- **The id of the repository is in [the lock](#on-services)**, and `check.sh`
  prints the one restic reads. Another id is an error (`SERVICE_ID_CONFLICT`)
  that concerns the syncs of that service only. It guards against mistakes, not
  against an attacker.
- **A repository on a volume is in a sync endpoint**, which the service names,
  and `Config.destination_slug` says it is what the sync writes to. So nbkp
  mounts the drive, checks the sentinel and skips the sync without it, as for
  any other destination. A path in the service is refused
  (`REPOSITORY_LOCAL_PATH`), so that the config shows each volume a sync depends
  on
  ([why](guidelines/sync-engines.md#reach-data-on-a-volume-through-a-sync-endpoint-only)).
  The repository is in the directory `repository` of the endpoint, as the
  endpoint itself already holds the sentinel. Several syncs can write to it, and
  the graph shows what reads it below the first of them.
- **Secrets** go in the variables that restic and its storage read. Those that
  would replace the password or the repository (`RESTIC_PASSWORD_COMMAND` and
  such) are unset in the script, and refused in `credentials`.
- **Generated scripts** do not support restic syncs yet.

### Borg Syncs

A Borg sync (`type: borg`) is made as a [restic sync](#restic-syncs): a script
on the host that holds the source runs `borg create`, then `borg prune` and
`borg compact` when it has `retention-rules`. The repository can be at an
address, or on a volume. Why it is an experiment is in
[ADR-010](architecture-decision-record.md#adr-010--support-borg-2-as-an-experiment).
What differs from restic:

- **The beta that nbkp's tests run, or a later version.** Preflight compares it
  as that of any other program, and Borg 1 is too old. Versions know of betas
  for that (`versions.py`): `2.0.0b25` comes before `2.0.0rc1`, and that one
  before `2.0.0`. `mise.toml` and `install-borg.sh` install Borg for the tests.
- **The id of the repository comes from `borg repo-info --json`**, and the lock
  has it as that of restic.
- **The sync finds its archives by a name, a tag and a host**: the slug of the
  sync, `nbkp`, and the slug of the volume, given in `BORG_HOSTNAME`. The slug
  is not in the tag, as Borg refuses one of more than ten characters.
  `--group-by ""` has the rules apply to all of them together.
- **An empty source is archived like any other**, where restic refuses it. The
  sentinel tells that the source is the right one, and not what is in it.
- **A warning of Borg fails the sync**, and nothing is pruned: its exit codes
  100 to 127 mostly mean that files are missing from the archive. The one that
  does not is 100, for a file that changed while it was read. restic says
  nothing of those.
- **`--files-cache=mtime,size` for a source with snapshots**, for the reason of
  restic's `--ignore-inode`.
- **The patterns of `exclude` are not changed.** Borg matches them against the
  path below the source, as the script starts inside it.
- **A rule that adds nothing is refused in the config.** After a rule that keeps
  every day, Borg refuses one for months, but only once the backup is made.
- **An option is refused by the start of its name too**, since Borg takes
  `--dry` for `--dry-run`.
- **Borg is told not to ask.** It would, for a repository whose path changed,
  which that of a drive does (`BORG_RELOCATED_REPO_ACCESS_IS_OK`), and ssh for
  the key of an unknown host. That one is given a program to ask that never
  answers (`SSH_ASKPASS`). `BatchMode` in `BORG_RSH` would do, but with that
  variable Borg ignores the port in the address, and drops its own keep-alive.
- **No answer or a refusal.** Borg exits with 2 for both, and prints the error
  of the library below it, which differs between SSH, SFTP and S3. nbkp knows
  how each says that nobody answered. Borg tries four times, for up to 20
  seconds, so the check waits for 30.
- **Locks.** Borg removes the lock of a killed run by itself, when it ran on the
  same host. It waits ten minutes for the others.
- **Generated scripts** do not support Borg syncs yet.

### Database Syncs

A database sync (`type: database`) runs the dump tools of the database on the
host that holds its destination, through a script (`dump.sh`).

- **No password on disk.** The tools read it from the environment of their
  process (`PGPASSWORD`, `MYSQL_PWD`), which only the same user and root can
  read. PostgreSQL's and MySQL's documentation prefer a password file, because
  some systems show every user the environment of a process. Linux and macOS do
  not, and a crash could leave a file behind. MySQL deprecates `MYSQL_PWD` and
  plans to remove it. It works up to version 9, and once gone, the server would
  refuse the sign-in and preflight would report it.
- **Written aside, then renamed.** Each dump goes to `.nbkp-partial` first, so a
  failure never replaces a good dump. rsync syncs leave out that name.
- **PostgreSQL gets the name of a database in `PGDATABASE`.** As an argument, a
  name such as `host=elsewhere` would be read as the address of another server,
  which would get the password.
- **MySQL's `--set-gtid-purged=OFF`** keeps the server's transaction identifiers
  out of the dump, which otherwise could not be restored to the same server.
  Debian installs MariaDB's tool as `mysqldump` too. It has no such option, so
  the script asks for its version first.
- **SQLite uses `.backup`**, which includes what is still in the write-ahead
  log. `sqlite3` creates a file it does not find, so the script looks for it
  first.
- **No answer or a refusal.** For PostgreSQL, `check.sh` asks `pg_isready`,
  whose exit code tells. For MySQL and MariaDB, it reads the client's error
  number: 2002, 2003, 2005, 2006 and 2013 mean that no server was found, or that
  it was lost. A `pg_dump` older than the server is a refusal too.
- **Generated scripts** do not support database syncs yet.

### Using a Service by Hand

`services env` and `services exec` give a service's own tool what nbkp knows of
it, as environment variables (`nbkp/services/environment.py`). How to use them
is in [Usage](./usage.md#use-a-service-by-hand).

- **The output holds no secret.** It may end up in a log, a history or the
  transcript of an agent. Where a secret belongs, it calls
  `nbkp credentials get`, which the shell runs, or rclone itself each time it
  needs the password. That command refuses to print to a terminal.
- **rclone splits `RCLONE_PASSWORD_COMMAND` itself,** as CSV with spaces between
  the fields, and no shell reads it. So it is quoted for that
  (`format_rclone_command`), then again for the shell that evaluates it.
- **nbkp calls itself by its absolute path,** with the same `--config`. The
  terminal may move to a directory with another nbkp, and macOS lets a program
  read a secret without asking only when it is the one that was allowed.
- **Each secret is retrieved once before anything is printed.** A shell goes on
  after a `$(...)` that failed, and would leave an empty password in place. The
  `prompt` provider is left out, as it would ask twice.
- **`NBKP_SERVICE_VARIABLES` names what was set.** The next `services env`, and
  `--unset`, remove these and no other. Without it, a database without a `host`
  would be looked for at the address of the previous one. Only names of
  variables are taken from it, since a shell evaluates the result.
- **MySQL gets its password only.** `mysql` reads `MYSQL_HOST` and `mysqldump`
  does not, so the second would dump another server. No variable gives the user.
  nbkp names the options on stderr.
- **`services exec` becomes the command** (`execvpe`) rather than starting it.
  The command has the terminal and Ctrl-C to itself, and its exit code is the
  one the caller sees.
- **What belongs to a remote host is refused.** An rclone configuration is on
  the host that runs the sync, and the address of a database is as seen from
  there. So is a restic or Borg repository that is a path, or a remote of
  rclone. Here, each could lead elsewhere without an error. An rclone
  configuration that nbkp sends (`send-config-file`) is on this machine, so it
  is not refused. `find_only_host` decides it.

### Rsync Defaults

#### Why `--hard-links` is not enabled by default

The default rsync flags use `-a` (archive mode), which expands to `-rlptgoD`.
This preserves symlinks (`-l`) but does **not** include `-H` (`--hard-links`).
Hard-link preservation is deliberately left opt-in for four reasons:

1. **Memory overhead** — rsync must build an in-memory hash table of every
   `(device, inode)` pair on the source to detect hard-link relationships. For
   large file trees with millions of files, this can consume significant RAM on
   both the sending and receiving side.

2. **Slower transfer startup** — The hard-link detection pass adds time
   proportional to the number of files, even when no hard links exist in the
   source.

3. **Interaction with `--link-dest` in hard-link snapshots** — nbkp's hard-link
   snapshot mode uses `--link-dest` to deduplicate unchanged files across
   snapshots. Adding `-H` on top means rsync must also track *source-side*
   hard-link groups, which can interact unpredictably with `--link-dest` (e.g.
   files that are hard-linked on the source might get deduplicated differently
   than intended across snapshots).

4. **No benefit for most backup workloads** — Typical user data (documents,
   photos, media) rarely contains intentional hard links. The overhead would be
   paid on every run for no practical gain.

Users who need hard-link preservation for a specific sync (e.g. backing up a
filesystem that heavily uses hard links like a mail spool or package cache) can
enable it per-sync via `extra-options: ["--hard-links"]`.

### How the SSH key is chosen

A server hangs up after six wrong keys by default (`MaxAuthTries`), and an SSH
agent can hold more. So the key that the user chose for a host has to be offered
early, on both paths:

| The key is named in | Checks and snapshots (Paramiko) | rsync's `ssh` |
|---|---|---|
| nbkp's config (`key`) | that key only | that key only, with `IdentitiesOnly=yes` |
| `~/.ssh/config` (`IdentityFile`) | that key, then the agent's others, then `~/.ssh/id_*` | that key if the agent holds it, then the agent's others, then that key from its file |
| neither | the agent's keys, then `~/.ssh/id_*` | the same |

- **A key with a passphrase is used through the agent.** Paramiko cannot open
  its file, and on its own would go through the agent in the agent's order. So
  nbkp finds the key there by its fingerprint, and hands it over as the first to
  try. The passphrase is never asked for, and the agent does the signing.
- **`ssh-keygen -l` reads that fingerprint** without the passphrase. OpenSSH's
  format holds the public half in clear. An older format does not, and needs the
  `.pub` file next to the key. Without it, the key is not recognised.
- **Why only that key, for nbkp's `key`.** `ssh` offers a key that is only in a
  file after all of the agent's, and only `IdentitiesOnly` changes that. The
  checks follow the same rule. Otherwise they could sign in with another key of
  the agent, and rsync then be refused.
- **Why not for `~/.ssh/config`.** Its `IdentityFile` may be a default for every
  host, which this one does not accept. The user can add `IdentitiesOnly yes`
  there for `ssh`. nbkp's own connections ignore that option.
- **The connection to the agent is closed with the SSH connection it signs for**,
  or at once when that one fails to open.
- **`allow-agent: false`** also keeps nbkp from looking for the key in the
  agent, so its file must then open without a passphrase.

### Retries

nbkp retries a command only when running it again cannot do harm, so the first
question for any command is whether it is idempotent. Commands fall into three
kinds:

- **Read-only probes**: `test`, `ls`, `readlink`, `stat`, `df`, `mount`,
  `findmnt`, `lsblk`, `btrfs property get`, `udisksctl status`,
  `rsync --version`, `udevadm settle`, the remote tool lookup, and the read-only
  `sh -c` checks of preflight and the mount checks. Running one again changes
  nothing, so it is always safe to retry. They are most of preflight, device
  detection and snapshot listing.
- **Actions whose end state is the same however often they run**: udisks'
  unlock, mount, unmount and lock. Running one again is safe in effect but not
  word for word: a second unlock fails with "already unlocked". The retry is
  therefore not the command but its step, redone from the probe that starts it.
  Attaching and detaching a disk image are redone this way too: the probe tells
  whether the image is attached.
- **Actions that are not idempotent**: creating or deleting a snapshot,
  repointing `latest`, rsync. nbkp never retries these after a dropped
  connection; the next scheduled run is their retry.

A call site declares that its command is safe to retry by passing
`idempotent=True` to the volume command runner. Nothing else is retried, and the
test fakes record the flag, so a test can check which commands a run may retry.

What is retried, and when:

| What | Retried when | Attempts |
|---|---|---|
| A read-only probe on a remote host | Its connection drops, and the host has answered during this run | 3 in all, on a fresh connection, after 1 s then 3 s |
| A mount or umount step | Its connection drops during an `udisksctl` action, or udisksd exits before answering one ("Message recipient disconnected from message bus") | 3 in all, from the device detection, after 1 s then 3 s |
| Any remote command on a reused connection | The connection proves dead before the command starts | 2 in all, at once, on a new connection |
| An action of udisks | udisks has not caught up with udev yet ("looking up object", "Object does not exist at path", "no such interface", "is not a mountable filesystem"), or an unlock finds the mapping of a drive that was pulled out ("Failed to activate device: File exists") | Up to 20, 0.5 s apart, settling udev before each |
| Looking for the device of an attached disk image on Linux | Its link is missing, though it was there when the state of the image was read | Up to 20, 0.5 s apart, settling udev before each |
| Attaching a disk image on Linux | Another program took the loop device that udisks was about to use ("Device or resource busy"), so nothing was attached | Up to 20, 0.5 s apart |
| Reading the state of a volume that macOS has just attached or unlocked | It still asks for a step already taken, or has no device yet | 5 in all, 0.5 s apart |
| Looking for a disk image that macOS has attached | It is not in the list. macOS leaves out attached images, without an error, while another one is being attached or detached: 1 reading in 100, and never 2 in a row | 4 in all, at once |
| Reading the state of a volume that macOS has just mounted | It has no mountpoint yet | 5 in all, 0.5 s apart |
| Reading the state of a volume that macOS has just unmounted, locked or detached | It still shows as open, or as closed fewer than 3 times in a row: macOS can leave out an image that is attached | 5 in all, 0.5 s apart, and up to 2 more to complete a row |
| Closing an encrypted folder | A program still has something open in it ("busy") | 5 in all, 2 s apart |
| Closing a volume on macOS | A program still has something open in it ("busy", "Volume failed to eject") | 5 in all, 2 s apart |
| Creating a disk image, in the script of `disks create-script` on macOS | It fails. On a busy Mac, `diskutil` can fail to find the partition that it just made ("Newly created/modified partition disk not found"). The image has its temporary name, and is deleted first | 3 in all, 1 s apart |
| Closing a new image, in the script of `disks create-script` on macOS | It fails, such as while another program asks `diskutil` about its partitions. That held one for 138 s on a slow Mac | 30 in all, 2 s apart, saying so from the third |
| Closing what is new, in the script of `disks create-script` on Linux | The device is in use. udev can activate a volume group again after it was closed, so each attempt closes it again | 40 in all, 0.25 s apart, and then it fails |
| Reading the UUID of a new APFS volume, in the script for macOS | macOS does not list the volume yet | 10 in all, 1 s apart |
| Unmounting a volume on macOS | It still shows as open after that | 2 in all, from the state |
| A hard-link or reflink snapshot deletion | It fails on directories without write permission | 2 in all, after giving the directories their owner's `rwx` |

**A state is read again until it shows the change.** udev, udisks and macOS
report their state apart from the commands that change it, and do not document
that a change shows once its command returned. So nbkp repeats the reading, not
the change (`read_until`, in `nbkp/mountengine/readings.py`), and fails when the
expected state never shows. "Not listed" is weaker proof than "listed", so macOS
has to say several times in a row that a volume is closed.

**Only a host that has answered is retried.** A connection that fails while the
host has not answered during this run is not retried: that host is most likely
absent, a laptop away or a drive's server switched off, and absence must stay
quick to detect, while every retry would cost another `connect-timeout`. A host
that answered and then dropped points to a flaky network (a Wi-Fi roam, a NAT
rebinding), which a few seconds can outlast. The connection pool remembers which
hosts have answered, for the whole `nbkp` invocation.

**A host that did not answer is waited for once.** The pool remembers that too:
later commands to that host fail at once with the same error, so a server with
four drives costs one `connect-timeout`, not four. A host that comes within
reach during a run is therefore picked up by the next run. This applies to each
SSH endpoint and its proxy chain, not to a refused authentication, which is
quick, nor to a host that has already answered during the run.

**A refused authentication is never retried**: the host answered, and asking
again gets the same answer. A **local command** has no connection to lose and
runs once.

**A mount step redone after a drop does only what is left.** The steps start by
reading the device state, so a redo sees what the lost command did: an unlock
that went through before the connection dropped is not repeated, and the redo
goes straight to the mount. A host that cannot be reached at all is not redone,
since its probes have already retried it.

**udisksd can exit mid-action, and the bus starts it again.** udisks 2.10 with
libblockdev 3.3 (Debian 13) mounts and unmounts an fstab entry carrying
`x-udisks-auth` but not `user` first as the caller, and falls back to root once
libmount refuses. libblockdev closes the pipe of that refused attempt twice, so
the second close can hit a descriptor another udisksd thread has just opened,
and libudev aborts udisksd on it. The `udisksctl` call in flight then fails with
D-Bus' "NoReply: Message recipient disconnected", and the next call starts a new
udisksd. Rare on a quiet host, it is more likely while udev events arrive, as
they do right after an unlock. The step is redone as after a dropped connection.
A NoReply for a call that timed out is not redone: its action may still be
running.

**A pulled-out encrypted drive leaves its mapping behind.** When the drive goes,
udisks unmounts it and tries to remove `/dev/mapper/luks-<uuid>`, but a command
that still has a file open there makes that fail, and udisks does not try again
until something makes it check its devices. The umount at the end of the run
cannot: the drive's `by-uuid` link is gone, and udisks only locks a container
through its drive. Once the drive is back, the first unlock fails because the
mapping's name is taken, and that failure makes udisks remove the old mapping.
The second attempt then unlocks the drive.

**The cost is bounded.** A probe that keeps failing waits 4 s in all before it
reports the host unreachable; a mount step that keeps dropping waits 4 s more
between its attempts. A host that was never reachable costs what it did before:
one `connect-timeout`.

### How nbkp names a drive

On a Linux host, `disks status` and `disks add` find out what a person would
with these commands:

```bash
lsblk -o NAME,SIZE,TYPE,FSTYPE,UUID,LABEL,PARTLABEL,MODEL,MOUNTPOINT
udevadm info --query=symlink --name=/dev/sda   # the names of a disk
```

- **Never `/dev/sda`.** That name goes to whichever drive is found first, and
  `disks create-script` erases the disk that the config names.

- **A disk usually has several names in `/dev/disk/by-id`,** and nbkp prefers
  them in this order:
  1. `usb-<vendor>_<model>_<serial>` is the name of the enclosure of a USB
     drive.
  2. `nvme-` and `ata-` are the name of the drive itself. Behind USB, it is that
     of the drive inside, and no longer means the same thing once you put that
     drive in another enclosure.
  3. `scsi-` and `wwn-` come last. A USB enclosure often makes them up, such as
     `wwn-0x5000000000000001`, and another of the same make can have the same.

- **Each label is on another layer:**

  | Field | Layer | `lsblk` column | Visible when |
  |---|---|---|---|
  | `partition-label` | GPT partition | `PARTLABEL` | always |
  | `encryption-label` | LUKS2 container | `LABEL` | always |
  | `filesystem-label` | filesystem | `LABEL` | only once unlocked |

- **`disks add` gives the container and the filesystem different labels.** Both
  are a `LABEL=`. With the same one, they compete for one link in
  `/dev/disk/by-label/`, and a `LABEL=` line in `/etc/fstab` can mean either.

- **The small `EFI` partition** that macOS adds to a disk is not taken for a
  volume.

- **`disks status` does not call a host twice.** One that a volume was just
  found unreachable on is not asked for its disks, and neither are the other
  `ssh-endpoints` of a volume.

- **Two SSH endpoints with the same disks are shown as one host,** as the names
  hold serial numbers.

On a Mac they ask `diskutil list`:

- **A disk has no lasting name there.** `/dev/disk5` goes to whichever is found
  first, so it only says which disk to add, and the config gets the UUID of the
  APFS volume.
- **The volumes of a container are shown on its disk.** To macOS, an APFS
  container is a disk of its own, such as `disk6`, on a partition of `disk5`.
- **Attached disk images are left out,** as macOS keeps several of its own.

### The Page of the Backup Graph

`ordering graph -o html` puts the three files of
[nbkp/ordering/page/](../nbkp/ordering/page) and the output of `-o json` into
one page. Python only does that: `graph.js` places and draws everything.

- **No library, and no build step.** A page that loads one from a network does
  not work offline and tells a server that it was opened. One of the usual
  libraries inside the page would be many times its size, and nbkp would have to
  keep it up to date.
- **No text of the config can become code.** It is in the page as JSON, whose
  `<` are escaped so that none ends the `<script>` around it, and `graph.js`
  only sets it as text. The page also has a Content Security Policy that blocks
  every request.
- **The page records its own video,** in real time, by drawing each moment of
  the replay into a canvas that the browser encodes. `-o mp4`
  ([browser.py](../nbkp/ordering/browser.py)) opens the page in a browser
  without a window and asks it for that video, and `-o svg` for the picture. The
  commands go through a pipe (`--remote-debugging-pipe`): no port is open, and
  no library is needed. The page and the browser's profile are in a temporary
  directory that only the user can read, removed at the end.
- **A folder and its in-place snapshots are one row,** although they are two
  [endpoints](#runtime-behavior) with a sync between them. Drawn apart, the way
  of the data would end at the folder and start again at the snapshots.
- **Columns** come from the longest way to a card, so data goes from left to
  right. Two volumes can copy to each other: that loop is cut where it closes,
  and its link goes back.
- **The order in a column** comes from moving each card, row and passing link
  towards the average height of its neighbours, forty times over. It avoids most
  crossings, not all.
- **The lengths in a replay are for the eye.** nbkp keeps no history of runs, so
  the page cannot know them.

## External Commands Reference

This section documents every external command nbkp invokes on local or remote
hosts, organized by category. This gives users full visibility into what nbkp
does on their system.

### Credentials

All on the orchestrator. Each prints a secret, which nbkp reads and does not
store:

| Command | Purpose |
|---|---|
| your `credential-command` | Retrieve a passphrase or a credential, with `{id}` replaced by its id, when `credential-provider` is `command` |
| `nbkp credentials get -- <id>` | Print a secret for the tool of a service [used by hand](#using-a-service-by-hand). The shell or rclone runs it, not nbkp |
| `gh auth token --hostname <host>` | Find [the token of a GitHub service](#forge-syncs) that neither the provider nor the environment has |

### Preflight checks

| Command | Purpose |
|---|---|
| `uname -s` | Check that a remote host runs Linux |
| `test -f <path>` | Sentinel file existence (`.nbkp-vol`, `.nbkp-src`, `.nbkp-dst`) |
| `sh -c <script> sh <path>` | After a failed `test -f`, tell a missing sentinel from one behind an unsearchable directory (`NEAREST_DIR_SEARCHABLE_SCRIPT`) |
| `test -d <path>` | Directory existence |
| `test -w <path>` | Directory writability |
| `test -L <path>` | Tell an absent `latest` from an unreadable one, once `readlink` failed |
| `test -e /dev/disk/by-uuid/<UUID>`, or `by-partuuid` for VeraCrypt | Drive detection (mount management) |
| `test -e /etc/udisks2/tcrypt.conf` | Check that udisks was told to unlock VeraCrypt volumes |
| `sh -c 'command -v "$1"' sh <command>` | Command availability on a remote host (rsync, btrfs, stat, findmnt, udisksctl, lsblk, udevadm, systemd-stdio-bridge, and the programs of command and git syncs): the shell builtin, since minimal hosts ship no `which`. A local host is looked up in-process |
| `git --version`, `rclone --version`, `restic version` | Version check on the hosts of git, forge, rclone and restic syncs (git >= 2.9, rclone >= 1.46, restic >= 0.17.1) |
| `rsync --version` | Rsync version check (>= 3.1, reject macOS openrsync) |
| `stat -f -c %T <path>` | Detect the filesystem type (btrfs, FAT/exFAT and NTFS under hard links, xfs under reflinks) |
| `sh -c <script> sh <path>` | Ask `xfs_info` whether an XFS filesystem was formatted without reflinks (`XFS_REFLINK_DISABLED_SCRIPT`) |
| `zfs list -H -o name,snapdir <staging>` | Find the dataset at `staging/`, and whether its `.zfs` directory is hidden |
| `sh -c <script> sh <staging>` | Ask `zfs allow` whether the user lacks a permission on it (`ZFS_PERMISSIONS_MISSING_SCRIPT`) |
| `sh -c <script> sh <destination>` | Create and remove a directory with a colon in its name, on NTFS under hard links (`SNAPSHOT_NAMES_REFUSED_SCRIPT`) |
| `df -P <path>`, `mount` | Detect the filesystem type of a local volume on macOS |
| `stat -c %i <path>` | Check btrfs subvolume (inode == 256) |
| `test -O <path>` | Check that a btrfs source belongs to the user, for snapshots of it |
| `sh -c <script> sh <source> …` | List what is mounted in a source, with `mount`, and its btrfs subvolumes, with `find` (`OTHER_FILESYSTEMS_SCRIPT`) |
| `btrfs property get <snapshot> ro` | Check that the snapshot `latest` points to is still read-only |
| `findmnt -T <path> -n -o OPTIONS` | Check btrfs mount options (e.g. `user_subvol_rm_allowed`) |
| `readlink <path>` | Read `latest` symlink target |
| `sh -c <script> sh 30 5 <available-when>` | Run a command sync's `available-when`, stopped after 30 seconds |
| `sh -c <script> sh 30 5 sh -c <reachable.sh> …` | Ask the servers of a git sync whether one answers, with `git ls-remote`, stopped after 30 seconds |
| `udisksctl status` | Check the udisks daemon is reachable |
| `lsblk -rno NAME,TYPE <dev>` | Discover the unlocked cleartext device (LUKS unlocked check) |
| `lsblk -lno NAME,TYPE,MOUNTPOINT <dev>` | The same for a container that holds LVM, with its active logical volumes and what is mounted |
| `lsblk --json --output NAME,PATH,TYPE,SIZE,FSTYPE,UUID,LABEL,PARTLABEL,PARTUUID` | What each drive holds, for `disks check`, `disks detect` and `disks create-script`. Also `MODEL,MOUNTPOINT`, for `disks status` and `disks add` |
| `cat /sys/block/loop*/loop/backing_file` | Which loop device a disk image is attached to, for `disks check` |
| `readlink -m <disk>` | The device that the `disk` of a drive's description is, for `disks check` |
| `udevadm info --query=symlink --name=<dev>` | The lasting links to a disk: that of the drive when it is not the expected one, for `disks check`, and those of each disk, for `disks status`, `disks add` and `disks detect` |
| `findmnt --source <dev> -n --nofsroot -o SOURCE,TARGET` | Check if a device is mounted, and discover its mountpoint and the device node the kernel mounted |
| `findmnt -t btrfs --list --json --nofsroot -o UUID,SOURCE,TARGET` | The same for an unencrypted volume the query above did not find, which may be a btrfs filesystem on several devices |
| `findmnt --fstab --target <path> -n -P -o SOURCE,TARGET` | fstab entry for a declared mountpoint, and the device it names |
| `sh -c 'ls <udisks2-modules-dir>/libudisks2_btrfs.so … 2>/dev/null \| grep -q .'` | Detect the udisks2 btrfs module (`udisks2-btrfs` package) in the usual module directories. The same for `libudisks2_lvm2.so` (`udisks2-lvm2`) |

### Rsync synchronization

| Command | Purpose |
|---|---|
| `rsync -a --delete --delete-excluded --partial-dir=.rsync-partial --safe-links ...` | Data sync with default flags |
| `--filter=H .nbkp-*` / `--filter=P .nbkp-*` | Hide/protect sentinel files during transfer; always emitted, even with `default-options-override` |
| `--filter=H /.Trashes/` / `--filter=P /.Trashes/`, ... | The same for the [system files](config-reference.md#system-files) at the root of a volume, when the source or the destination is a whole volume |
| `--filter=H .DS_Store`, ... | Hide those that are anywhere. They are not protected: rsync could then not delete a directory that holds one |
| `--compress`, `--checksum` | Optional per-sync flags |
| `--link-dest=<prev-snapshot>` | Hard-link snapshots: reference previous snapshot for deduplication |
| `-e ssh ...` | SSH transport for remote syncs |
| `--protect-args` | Remote syncs: send paths through rsync's protocol, so the remote shell does not split or expand them (rsync before 3.2.4); a leading `~/` of a remote path is sent relative to the SSH user's home directory instead |

### Flushing to the disk

| Command | Purpose |
|---|---|
| `sync -f <destination>/.nbkp-dst` | Write to the disk what a sync wrote, and fail if some of it was lost ([why](#why-a-sync-ends-with-a-flush)) |

### Command syncs

| Command | Purpose |
|---|---|
| the sync's own `command` | Run as configured, with its placeholders replaced |
| `sh -c <script> sh <command>` | On a remote host: run it so that it stops when the run is interrupted |

### Git syncs

All run by `mirror.sh`, on the host of the volumes:

| Command | Purpose |
|---|---|
| `find <dir>/. -type d -name '*.git' -prune` | Find the repositories of a source, and the mirrors already there |
| `git clone --mirror --no-local <url> <mirror>` | Make a mirror |
| `git clone --mirror --local <previous> <mirror>` | Start a hard-link snapshot from the previous mirrors |
| `git fetch --prune origin` | Update a mirror |
| `git for-each-ref --count=1` | Tell whether a wiki has a page |
| `git ls-remote --symref origin HEAD`, `git symbolic-ref HEAD <ref>` | Follow a change of default branch |
| `git for-each-ref`, `git hash-object --stdin` | Tell whether a mirror changed since its LFS files were fetched |
| `git log --all -1 -m -G'filter=lfs' -- ':(glob)**/.gitattributes'` | Tell whether a repository uses Git LFS |
| `git lfs version`, `git lfs fetch --all origin` | Fetch the LFS files of every commit |
| `git lfs env`, `find <dir> -type f -links +1 -exec ls -i {} +` | Find the LFS files that are hard links to those of the original |
| `cp -Rl <previous>/lfs/objects <mirror>/lfs/` | Start a hard-link snapshot with the previous LFS files |

For a forge sync that clones over SSH, preflight also runs `signs_in.sh`, on the
host that holds the mirrors:

| Command | Purpose |
|---|---|
| `git config core.sshCommand` | Use the `ssh` command that git is set to, when `GIT_SSH_COMMAND` is unset |
| `git ls-remote <url> HEAD` | Ask whether the forge takes the SSH key, without a prompt |

### rclone syncs

| Command | Purpose |
|---|---|
| `rclone config file` | Find rclone's configuration file, whose first lines tell whether it is encrypted |
| `rclone config dump` | Tell whether the remote leads to a folder of the host and, for a configuration that is sent, whether a remote renews its sign-in |
| `rclone cat --head 65536 <remote:path>/.nbkp-dst` | Read the id of the folder, in preflight and before the sync. `.nbkp-src` for an import |
| `rclone lsf --max-depth 1 <remote:path>` | Ask the service for the folder, when that fails |
| `rclone rcat <remote:path>/.nbkp-dst` | Give the folder its id, in `init`. `.nbkp-src` for an import |
| `rclone lsf --config /dev/null --http-url https://g.api.mega.co.nz/cs :http:` | Ask whether MEGA can be reached, when the answer above does not tell |
| `rclone sync --links --filter='- .nbkp-*' ... <from> <to>` | Make one side match the other; with `--dry-run`, only say how |

### restic syncs

| Command | Purpose |
|---|---|
| `restic cat config --no-lock` | Ask whether the repository opens, and its id, in preflight and before each sync |
| `restic unlock` | Remove the locks that a killed run left |
| `restic backup . --host <volume> --tag nbkp:<slug> ...` | Add a snapshot; with `--dry-run --no-lock`, only say what it would add |
| `restic forget --prune --host <volume> --tag nbkp:<slug> --keep-...` | Delete the snapshots that `retention-rules` does not keep, and the data only they used |

### Borg syncs

| Command | Purpose |
|---|---|
| `borg --version` | Version check on the hosts of Borg syncs (>= 2.0.0b25) |
| `borg repo-info` | Ask whether the repository opens, in preflight |
| `borg create --json --tag nbkp ... <slug> .` | Add an archive; with `--dry-run`, only go through the files |
| `borg delete aid:<id>` | Delete the archive of a source that had nothing in it |
| `borg prune --group-by "" -a host:<volume> -a tags:nbkp --keep-... <slug>` | Delete the archives that `retention-rules` does not keep; with `--dry-run --list`, only name them |
| `borg compact` | Free the space of what was deleted |

### Database syncs

| Command | Purpose |
|---|---|
| `psql -XAtw -c ...`, `mysql -N -B -e ...`, `mariadb -N -B -e ...` | Check that the server lets nbkp in, and list its databases |
| `pg_isready` | Tell a PostgreSQL server that refuses from one that does not answer |
| `pg_dump -w --format=custom`, `pg_dumpall -w --globals-only` | Dump a PostgreSQL database, and the roles |
| `mysqldump` or `mariadb-dump` `--single-transaction --quick --routines --events --triggers --no-tablespaces --databases -- <name>` | Dump a MySQL or MariaDB database |
| `sqlite3 -batch -bail <file> ".backup .nbkp-partial"` | Dump an SQLite file |

### Btrfs snapshot operations

| Command | Purpose |
|---|---|
| `btrfs subvolume snapshot -r <staging> <snapshots/timestamp>` | Create read-only snapshot |
| `btrfs property set <snapshot> ro false` | Make snapshot writable (for deletion) |
| `btrfs property set <snapshot> ro true` | Make snapshot read-only again when its deletion fails |
| `btrfs subvolume delete <snapshot>` | Delete snapshot |

### ZFS snapshot operations

| Command | Purpose |
|---|---|
| `zfs list -H -o name <staging>` | Name the dataset mounted at `staging/` |
| `zfs snapshot <dataset>@<timestamp>` | Create read-only snapshot |
| `zfs destroy <dataset>@<timestamp>` | Delete snapshot |

Each runs through a small `sh` script that stops waiting for it after ten
minutes
([why](#how-each-engine-works)).

### Reflink snapshot operations

| Command | Purpose |
|---|---|
| `mkdir <snapshots/timestamp>` | Create snapshot directory (fails if it already exists) |
| `cp -a --reflink=always <staging>/. <snapshots/timestamp>/` | Clone the files of `staging/` into it |
| `/bin/cp -cpR <staging>/. <snapshots/timestamp>/` | The same on a local macOS volume. The full path keeps a GNU `cp` in the `PATH` out of the way |
| `find <source>/. -mindepth 1 -maxdepth 1 ! -name … -exec sh -c … {} +` | Run the same `cp` on all but nbkp's own folder and macOS's, for a source that is a whole volume |
| `rm -rf <snapshot>` | Delete snapshot directory (remote only; local uses Python `shutil.rmtree`) |

For the snapshot of a source, `<staging>` in the commands of these three engines
is the source itself.

### Hard-link snapshot operations

| Command | Purpose |
|---|---|
| `mkdir -p <snapshots>` | Create the snapshots directory if missing |
| `mkdir <snapshots/timestamp>` | Create snapshot directory (fails if it already exists) |
| `rm -rf <snapshot>` | Delete snapshot directory (remote only; local uses Python `shutil.rmtree`) |
| `ls <snapshots/>` | List snapshots for pruning/ordering |

### Symlink management

| Command | Purpose |
|---|---|
| `readlink <latest>` | Read current latest snapshot |
| `ln -sfn <target> <latest>` | Update latest symlink (remote only; local creates the link under a temporary name and renames it over `latest`, so `latest` is never missing) |

### Mount management

With the `udisks` engine, all mount operations go through `udisksctl`,
authorized by polkit (no `sudo`); `udevadm settle` only waits for udev to catch
up with device changes:

| Command | Purpose |
|---|---|
| `udevadm settle --timeout=10` | Wait for pending udev events before looking for a device, and between `udisksctl` retries. A timeout with events still queued is ignored; a `udevadm` the host cannot run is an error |
| `udisksctl unlock -b /dev/disk/by-uuid/<luks-uuid> --key-file /dev/stdin --no-user-interaction` | Unlock LUKS container (passphrase piped via stdin, without a trailing newline) |
| `lsblk -rno NAME,TYPE /dev/disk/by-uuid/<luks-uuid>` | Discover the unlocked cleartext device (`crypt` child → `/dev/mapper/<name>`) |
| `udisksctl mount -b <device> --no-user-interaction` | Mount volume (`<device>` = discovered cleartext mapper for encrypted, or `/dev/disk/by-uuid/<fs-uuid>` for unencrypted) |
| `findmnt --source <device> -n --nofsroot -o SOURCE,TARGET` | Discover the effective mountpoint (fstab path or `/run/media/<user>/<label>`) |
| `findmnt -t btrfs --list --json --nofsroot -o UUID,SOURCE,TARGET` | The same for an unencrypted btrfs filesystem on several devices |
| `udisksctl unmount -b <device> --no-user-interaction` | Umount volume (`<device>` = the node the kernel reports as mounted) |
| `udisksctl lock -b /dev/disk/by-uuid/<luks-uuid> --no-user-interaction` | Lock LUKS container |

A volume with an `image` also runs:

| Command | Purpose |
|---|---|
| `sh -c <script> sh <image> /dev/disk/by-uuid/<uuid>` | Read whether the image exists, the loop devices it is attached to, and the device that has the UUID |
| `udisksctl loop-setup --file <image> --no-user-interaction` | Attach the image |
| `udisksctl loop-delete -b /dev/loop<n> --no-user-interaction` | Detach it, once the volume is unmounted and locked |
| `busctl … get-property org.freedesktop.UDisks2 …/block_devices/loop<n> … BackingFile` | Read, in the script above, which path udisks attached a device from, once [its drive was pulled out](#a-drive-pulled-out-with-an-image-on-it-attached) |
| `busctl --system --allow-interactive-authorization=no call org.freedesktop.UDisks2 …/Manager … EnableModule sb lvm2 true` | Load the LVM module of udisks, for a volume with a `logical-volume` |
| `busctl … call org.freedesktop.UDisks2 …/lvm/<group>/<volume> … Activate`, `Deactivate` | Activate its logical volume, and deactivate all those of the container before locking it |

A volume with a `volume-uuid` also runs the first and the last command above on
the unlocked device, and:

| Command | Purpose |
|---|---|
| `readlink -f <unlocked device>` | Find the kernel's name of the device, which udisks names it by |
| `lsblk -dnro LOG-SEC <unlocked device>` | Read the size of its sectors |
| `python3 -c <script>` | Send the D-Bus messages given on stdin to udisks, which attach the unlocked device to a loop device, and print the reply |
| `busctl … call org.freedesktop.UDisks2 …/block_devices/loop<n> … Rescan` | Have the kernel read its partitions again |

A VeraCrypt volume is unlocked with these instead of `udisksctl unlock`:

| Command | Purpose |
|---|---|
| `readlink -f <device>` | Find the kernel's name of the device, which udisks names it by |
| `sh -c <script> sh 180` | Send the D-Bus messages given on stdin, one of which holds the passphrase, to udisks through `systemd-stdio-bridge`, and print the answer |

With `gocryptfs`:

| Command | Purpose |
|---|---|
| `test -e <encrypted-dir>/gocryptfs.conf` | Tell whether the folder is there. When it is not, a script checks that its directory can be searched |
| `readlink -f -- <directory>`, then `findmnt --json --list --output SOURCE,TARGET --type fuse.gocryptfs` | Find where it is open |
| `gocryptfs -q -- <encrypted-dir> <path>` | Open it (passphrase on stdin) |
| `fusermount3 -u -- <path>`, or `fusermount` without FUSE 3 | Close it |

With `fscrypt`:

| Command | Purpose |
|---|---|
| `test -e /etc/fscrypt.conf` | Tell whether fscrypt is set up |
| `test -d <path>`, `fscrypt status <path>` | Tell whether the folder is there, encrypted and unlocked |
| `fscrypt unlock --quiet <path>` | Unlock it (passphrase on stdin) |
| `fscrypt lock --quiet <path>` | Lock it |

With `apfs`, `disk-image` and `veracrypt`, on macOS, each command runs through a
small `sh` script that [stops it](#macos-never-asks-for-a-passphrase) when it
takes too long:

| Command | Purpose |
|---|---|
| `sw_vers -productVersion` | Check that macOS is recent enough |
| `diskutil info -plist <volume-uuid>` | Read the state of an APFS volume |
| `diskutil list -plist`, `diskutil list -plist physical`, then `diskutil info -plist <device>` | The disks of the Mac and what they hold, for `disks status` and `disks add` |
| `test -e <image>`, then `hdiutil info -plist` | Read the state of a disk image, without opening it. When it is not there, a script checks that its directory can be searched |
| `/bin/dd if=/dev/rdisk<n> of=/dev/null bs=4096 count=1` | Tell whether the disk of an image that is attached still works, as [it does not](#a-drive-pulled-out-with-an-image-on-it-attached) once its drive was pulled out |
| `diskutil apfs unlockVolume <volume-uuid> -stdinpassphrase -nomount` | Unlock an APFS volume (passphrase on stdin) |
| `pmset -g ps` | Tell whether the Mac is on battery, before compacting |
| `hdiutil compact -stdinpass <image>` | [Compact](#compacting-disk-images) a disk image that is not attached (passphrase on stdin) |
| `diskutil image attach --stdinpassphrase --noMount <image>` | Attach a disk image, which unlocks an encrypted one (passphrase on stdin) |
| `diskutil mount [-mountPoint <path>] <device>` | Mount the volume |
| `diskutil unmount <device>` | Unmount it |
| `diskutil apfs lockVolume <device>` | Lock an APFS volume |
| `diskutil eject <disk>` | Detach a disk image, which locks an encrypted one |

A VeraCrypt volume is opened and closed with these. `VeraCrypt` stands for the
full path in `/Applications/VeraCrypt.app`, and `--text --non-interactive`:

| Command | Purpose |
|---|---|
| `test -x`, `grep -q libfuse-t` and `plutil` on VeraCrypt, `test -e` on the library of FUSE-T | Check that VeraCrypt is the right build, and recent enough |
| `test -e <image>`, `VeraCrypt --list`, then `hdiutil info -plist` | Read the state of the volume |
| `/bin/dd if=/dev/rdisk<n> of=/dev/null bs=4096 count=1` | Tell whether the disk of an image that is attached still works, as [it does not](#a-drive-pulled-out-with-an-image-on-it-attached) once its drive was pulled out |
| `VeraCrypt --stdin --filesystem=none --pim=<pim> --keyfiles= --protect-hidden=no --mount <image>` | Open it without mounting it (password on stdin) |
| `VeraCrypt --dismount <image>` | Close it, once unmounted |

### Ids of volumes and folders

`init` and `lock` run three scripts on the host of each volume, with `sh -c`.
The first finds where the volume is. The second says what its syncs need, and
what its sentinels say. nbkp then
[decides](#how-nbkp-tells-drives-and-folders-apart). `init` runs the second once
more to create what is missing, with the sentinels to write. The third describes
the drive for a person:

| Command | Purpose |
|---|---|
| `df -P <path>`, `df -P /`, `df -P "$HOME"` | Tell the drive of the volume from that of the system |
| `df -Pk <path>` | Show the size of the drive and its free space |
| `ls -A <directory>` | Check that a source has files, and that no snapshot is left without a `latest` |
| `mkdir -p <directory>`, `btrfs subvolume create <staging>` | Create the directories of a destination |
| `ln -s <target> <latest>` | Create the `latest` symlink |

It reads the sentinels with `tr` and `head`, writes them with the shell and
`mv`, and reads the drive with the commands of `disks check`, in
[Preflight checks](#preflight-checks). The model and the labels of the drives
come from `lsblk --json` on Linux, and from `diskutil list` and `diskutil info`
on macOS, once for each host. On cloud storage, it runs the commands of
[rclone syncs](#rclone-syncs-1).

### The picture and the video of the backup graph

`ordering graph -o svg` and `-o mp4` run the first browser it finds, on the
orchestrator:

| Command | Purpose |
|---|---|
| `<browser> --headless=new --remote-debugging-pipe --user-data-dir=<temporary directory> --no-first-run --no-default-browser-check --disable-background-networking --disable-component-update --disable-sync about:blank` | [Draw the graph or record its replay](#the-page-of-the-backup-graph), with Chrome, Edge, Brave or Chromium |

### Scripts for drives

nbkp runs none of these itself. They are in the scripts that `disks` commands
write, for you to read and run: as root on Linux, and as yourself on a Mac. What
every Unix system has, such as `mktemp` or `chown`, is left out.

`disks create-script`
[partitions, encrypts and formats](usage.md#create-the-drives) new drives and
disk images, and creates [encrypted folders](usage.md#encrypted-folders):

| Command | Purpose |
|---|---|
| `lsblk`, `wipefs --noheadings --output TYPE <disk>`, `head -c 1048576 <disk>` | Check that the disk is a whole one, not in use, and blank |
| `blkid -p -o value -s PART_ENTRY_NAME <partition>` | Tell a drive that the script was stopped in the middle of |
| `vgs <group>` | Check that no other volume group has the name |
| `flock --timeout 60` | Keep udev away from the disk while its partitions change |
| `wipefs --all --quiet <device>` | Erase what the disk held |
| `sgdisk --new=… --typecode=… --partition-guid=… --change-name=… <disk>` | Create the partitions, and name them once all is done |
| `blockdev --rereadpt <disk>`, `blockdev --flushbufs <partition>`, `partx --update <disk>` | Have the kernel read the new partitions |
| `cryptsetup luksFormat --batch-mode --type=luks2 --uuid=<uuid> --label=<label> --key-file=- <partition>` | Encrypt a partition with LUKS (passphrase on stdin) |
| `cryptsetup open --key-file=- <partition> <name>`, `cryptsetup close <name>` | Unlock it to format it, and lock it again |
| `veracrypt --text --non-interactive --stdin --create --quick --volume-type=normal --encryption=AES --hash=SHA-512 --filesystem=none … <partition>` | Encrypt a partition with VeraCrypt (password on stdin) |
| `cryptsetup open --type=tcrypt --veracrypt [--veracrypt-pim=<pim>] <partition> <name> -` | Unlock that one to format it |
| `vgcreate <group> <device>`, `lvcreate --size <size> --name <volume> <group>`, `vgchange -an <group>` | Create the logical volumes in an encrypted volume or an image, and close them |
| `losetup --find --show --partscan --sector-size <size> <device>`, `losetup --detach <loop>` | Show the partitions inside an encrypted volume, to format them |
| `truncate -s <size>M <image>.nbkp-new`, `sync <image>.nbkp-new` | Create a disk image, which takes its name once all of it is there |
| `losetup --find --show --partscan <image>.nbkp-new`, `losetup --noheadings --output NAME --associated <image>.nbkp-new` | Attach the image, and wait until it is detached |
| `mkfs.btrfs -q -U <uuid> -L <label> <device>` | Format as btrfs |
| `mkfs.ext4 -q -U <uuid> -L <label> <device>` | Format as ext4 |
| `mkfs.xfs -q -m uuid=<uuid> -L <label> <device>` | Format as XFS |
| `mkfs.exfat -L <label> <device>` | Format as exFAT |
| `tune.exfat -I 0x<id> <device>` | Give it the short ID that `device-uuid` has, which `mkfs.exfat` cannot choose |
| `mount <device> <directory>`, `mountpoint -q <directory>`, `umount <directory>` | Give the filesystem to the backup user |
| `udevadm trigger --settle --action=change <partition>`, `udevadm settle` | Have udev make the link that nbkp finds the drive by |
| `runuser -u <user> -- gocryptfs -init -q -- <encrypted-dir>.nbkp-new` | Create an encrypted folder as the backup user, which takes its name once all of it is there (passphrase on stdin) |
| `findmnt --noheadings --output <SOURCE, TARGET or FSTYPE> --target <directory>` | Find the filesystem that a folder for fscrypt is to be on |
| `[ -e /sys/fs/ext4/features/encryption ]` | Tell whether the kernel can encrypt folders of ext4 |
| `tune2fs -l <device>`, `tune2fs -O encrypt <device>` | Turn on encryption in an ext4 |
| `fscrypt setup --quiet`, `fscrypt setup <filesystem> --quiet --all-users` | Write `/etc/fscrypt.conf`, and set up a filesystem for every user, unless that was done |
| `runuser -u <user> -- fscrypt encrypt <path> --quiet --source=custom_passphrase --name=<name>`, `fscrypt lock <path> --quiet` | Have the filesystem encrypt a folder, as the backup user (passphrase on stdin), and lock it |

On a Mac, it writes another script, which
[creates images and APFS volumes](usage.md#create-images-and-volumes):

| Command | Purpose |
|---|---|
| `diskutil list external physical` | Show the drives to choose from |
| `diskutil list -plist <disk>`, `diskutil info -plist <disk>`, `diskutil apfs list -plist <container>` | Read what a disk holds, whether it is inside the Mac, and the UUID of a new volume |
| `plutil -extract <key> raw -o - -` | Read one value of what these answer |
| `diskutil image create blank [--encrypt --stdinpassphrase] --size <bytes> --fs <APFS, ExFAT or None> [--volumeName <name>] <image>` | Create a `.dmg` or a `.sparsebundle` (passphrase on stdin) |
| `hdiutil create -type <type> [-encryption AES-256 -stdinpass] -size <size>m -layout NONE <image>` | Create a `.sparseimage`, which `diskutil` cannot make, without a filesystem |
| `diskutil image attach --noMount [--stdinpassphrase] --plist <image>`, `diskutil eject <disk>` | Attach an image to format it or to add volumes to it, and detach it. It is attached twice when it has partitions, as macOS reads their UUIDs only then |
| `diskutil partitionDisk <disk> GPT [<type> %noformat% <size>MiB]… <type> %noformat% R` | Erase a drive, or the inside of a new image, and make its partitions: one for each volume that is not APFS, and one for all that are |
| `diskutil apfs createContainer <partition>` | Make an APFS container without a volume |
| `diskutil apfs addVolume <container> APFS <name> [-stdinpassphrase] -nomount` | Add an APFS volume, encrypted or not (passphrase on stdin) |
| `veracrypt --text --non-interactive --create <file> --stdin --size=<size>M --volume-type=normal --encryption=AES --hash=SHA-512 --filesystem=none …` | Create a VeraCrypt volume (password on stdin) |
| `veracrypt --text --non-interactive --stdin --filesystem=none --mount <file>`, `veracrypt --text --list`, `veracrypt --text --dismount <file>` | Open it to format it, and close it |
| `newfs_apfs -v <name> <disk>`, `newfs_hfs -J -v <name> <disk>`, `newfs_exfat -I <serial> -v <name> <disk>` | Format it, a blank image or a partition of an image. The random serial number gives each exFAT volume its own UUID |

`disks fix-script` [corrects the labels](usage.md#fix-the-labels-of-a-drive):

| Command | Purpose |
|---|---|
| `sgdisk --backup=<file> <disk>`, `cryptsetup luksHeaderBackup <partition> --header-backup-file <file>` | Keep a copy of what it changes |
| `sgdisk --change-name=<number>:<label> <disk>`, `partx --update <disk>` | Name a partition |
| `cryptsetup isLuks --type luks2 <partition>`, `cryptsetup config <partition> --label <label>` | Label a LUKS container |
| `btrfs filesystem label`, `e2label`, `xfs_admin -L`, `exfatlabel` | Label a filesystem |

### SSH transport

Remote commands other than rsync (preflight probes, snapshot operations, the
mount lifecycle) run over Fabric/Paramiko. Within one `nbkp` invocation they
share a single connection per endpoint and proxy chain: it is opened on first
use and closed when the command ends, after unmounting. A reused connection
found dead is replaced, and a command it failed to start is retried once on the
new connection. A connection lost after the command started is retried only for
a command declared idempotent, on a host that has answered (see
[Retries](#retries)); otherwise, like a connection that fails to open, it is
reported as an unreachable host, never as the command's answer. rsync opens its
own `ssh` process for each sync.

To find the key of an endpoint in the SSH agent, nbkp runs
`ssh-keygen -l -E sha256 -f <key>` on the orchestrator, which prints the key's
fingerprint.

SSH arguments are constructed dynamically per endpoint
([how the key is chosen](#how-the-ssh-key-is-chosen)). Common options:

| Option | Purpose |
|---|---|
| `-o ConnectTimeout=X` | Connection timeout |
| `-o BatchMode=yes` | Disable interactive prompts |
| `-o Compression=yes` | Enable SSH compression |
| `-o ServerAliveInterval=X` | Keepalive interval: ssh gives up on a server that leaves three unanswered, and [`keepalive.py`](../nbkp/remote/keepalive.py) does the same for the commands nbkp runs itself |
| `-o StrictHostKeyChecking=no` | Disable host key verification (when configured) |
| `-o UserKnownHostsFile=X` | Custom known hosts file (double-quoted when the path holds whitespace, which OpenSSH would otherwise split into several files) |
| `-o LogLevel=ERROR` | Suppress SSH warnings, only when host key verification is fully disabled (`strict-host-key-checking: false` with `known-hosts-file: /dev/null`) |
| `-o ForwardAgent=yes` | Forward SSH agent |
| `-p PORT` | Custom SSH port |
| `-i KEY_FILE` | SSH identity file |
| `-o IdentitiesOnly=yes` | Offer no other key, when nbkp's config names one |
| `-o ProxyCommand=ssh [hop options] -W %h:%p <hop>` | Proxy jump chains: one nested `ProxyCommand` per hop rather than `-J`, so each hop carries its own port, key and connection options |
