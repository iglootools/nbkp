# Related Projects

For someone choosing a backup tool, or wondering why nbkp does or does not work
with one: the projects nbkp runs and what it adds to them, those it leaves out,
and the reason for each.

nbkp's rule is to use the building blocks that exist, and to add only what
connects them: when each copy can run, in which order, and what happens when one
fails. [What nbkp adds to your tools](#what-nbkp-adds-to-your-tools) has the
details. Each project below falls in one of these groups:

| Group | What it means |
|---|---|
| [Integrated](#projects-nbkp-integrates) | nbkp runs it, and knows how it fails |
| [Could be integrated](#projects-nbkp-could-integrate) | It would fit, and nobody has done the work yet |
| [Other tools on top of restic and Borg](#other-tools-on-top-of-restic-and-borg) | They do nbkp's own job, for a single tool |
| [Other backup tools](#other-backup-tools) | They solve the same problem in another way. Choose between them and nbkp |
| [Different goals](#projects-with-different-goals) | They solve another problem, and some work well beside nbkp |

A tool that nbkp does not integrate can still be a step of a backup, with a
[command sync](features.md#sync-engines). nbkp then knows less about it: it
cannot tell a wrong password from a storage that is out of reach.

If something here is wrong, or a project is missing, please
[open an issue](https://github.com/iglootools/nbkp/issues) or a pull request.

<!-- toc -->
**On this page**

- [What nbkp Adds to Your Tools](#what-nbkp-adds-to-your-tools)
  - [What the tools gain from each other](#what-the-tools-gain-from-each-other)
  - [What nbkp leaves to you and your tools](#what-nbkp-leaves-to-you-and-your-tools)
- [Projects nbkp Integrates](#projects-nbkp-integrates)
  - [To copy data](#to-copy-data)
  - [To unlock and mount drives](#to-unlock-and-mount-drives)
  - [To keep snapshots](#to-keep-snapshots)
  - [Libraries](#libraries)
- [Projects nbkp Could Integrate](#projects-nbkp-could-integrate)
- [Other Tools on Top of restic and Borg](#other-tools-on-top-of-restic-and-borg)
  - [What resticprofile and autorestic have, and nbkp does not](#what-resticprofile-and-autorestic-have-and-nbkp-does-not)
- [Other Backup Tools](#other-backup-tools)
  - [With plain files](#with-plain-files)
  - [With a format of their own](#with-a-format-of-their-own)
  - [For snapshots](#for-snapshots)
- [Projects with Different Goals](#projects-with-different-goals)
  - [Keeping folders the same](#keeping-folders-the-same)
  - [Backing up many machines](#backing-up-many-machines)
  - [Protecting drives rather than copying them](#protecting-drives-rather-than-copying-them)
<!-- tocstop -->

## What nbkp Adds to Your Tools

nbkp coordinates backup tools. It does not replace them. rsync, rclone, restic,
Borg, git, the dump tools of your databases, your filesystem and your keyring
each do their own job. nbkp decides whether each copy can run now, in which
order, and what happens when one fails.

You need only the tools of the syncs you write. A config with one rsync sync
needs only rsync.

| For | The tool does this | nbkp adds this |
|---|---|---|
| Files | rsync copies what changed | It runs only when [both sides are proven to be there](features.md#volume-safety), and keeps [snapshots](features.md#snapshots) |
| Cloud storage | rclone knows each provider | A cloud out of reach is skipped, not a failure. An unplugged drive never empties the copy in the cloud |
| Encrypted history in the cloud | restic encrypts, stores each piece of data once, and deletes old snapshots | The repository is never filled from an absent or empty source, and a backup that misses files deletes no older one |
| A server that cannot delete | Borg 2, **a beta**, encrypts as restic does, and the Borg on the server can refuse deletions | It runs only when the source is proven to be there, and a backup that misses files deletes no older one. A warning at each run, for as long as Borg 2 is a beta |
| Repositories | git copies one repository | Every repository of an account, new ones included. The copy of one that was deleted is kept |
| Databases | `pg_dump` and others write a dump | Every database of a server. A dump that fails leaves the last good one |
| History | btrfs, ZFS and others share unchanged data | A snapshot after each successful sync, and the old ones pruned |
| Drives | udisks, macOS or VeraCrypt unlock them | Unlocked for the run, checked to be the right drive, then left as they were |
| Passwords | your keyring stores them | Each goes only to the command that needs it |
| Schedule | cron, systemd or launchd starts a run | One run at a time, and what is absent waits for the next |

**The gain is largest when the tools work together.** Take photos that go from a
drive to a server with snapshots, and to several cloud accounts, one for each
year or each group of people, as in the [MEGA tutorial](tutorials/mega.md):

- **One command runs all of it**, `nbkp run`, and
  [one graph](features.md#the-backup-graph) shows it. With the tools alone, that
  is a script for you to write, with a case for each thing that can be missing.
- **Each part waits for its own needs.** Away from home, the cloud accounts are
  brought up to date and the server waits. Without internet, it is the other way
  around.
- **A copy can feed the next one.** The server's drive can feed a second drive,
  from its last complete snapshot. If the first copy fails, the second does not
  run.
- **A problem with one account stops only that account.**
  `nbkp preflight troubleshoot` says which, and gives the commands that fix it.

### What the tools gain from each other

Each tool leaves a gap that another one fills, and nbkp runs them in the right
order for that:

| Tool | What it lacks on its own | What fills it, in one graph |
|---|---|---|
| restic | It reads the files while you change them | An [in-place snapshot](features.md#in-place-snapshots), taken first, on a filesystem that has them. restic then reads files that hold still |
| restic | Only restic can read the backup, and only with its password | An rsync copy of the same files on a drive, which opens without either |
| rsync | The copy has one version of each file | [Snapshots](features.md#snapshots-of-a-backup) of the copy, or a restic repository made from the same source |
| rclone | One version of each file too, unless the cloud keeps older ones | For files that live in a cloud: an import to a drive that keeps snapshots |
| restic, without its own server program | Whoever has the laptop can delete the backup, unless the storage keeps what was deleted | A [Borg 2 repository](tutorials/borg-server.md) of the same files, on a server that refuses deletions |
| Borg 2 | It is a beta, and may damage what it stores | A restic repository, or an rsync copy, of the same files |
| restic and Borg 2 | Neither reads the repositories of the other | A [migration](tutorials/restic-borg-migration.md): a command restores, a folder with snapshots holds the files, and the other tool backs them up |
| git | A mirror follows its server, and drops a branch that was deleted there | Snapshots of the mirrors, which still have it |
| `pg_dump` and others | A dump is one file, next to the database it came from | rsync, rclone or restic, which take the dump elsewhere once it has succeeded |
| btrfs, ZFS and reflinks | A snapshot is lost with its drive | Any sync, which copies the snapshot to another drive or a cloud |

**With restic, this is most of a backup plan.** restic is the copy away from
home: encrypted, with its history, on a storage you do not have to trust. nbkp
unlocks the drive that the files are on, checks that it is the right one, and
gives restic its password and the keys of the storage. The same run makes the
copies at home, which are faster to restore from. To
[check or restore](usage.md#use-a-service-by-hand) a repository, run restic
itself: nbkp does neither, and restic needs no nbkp.

**With Borg 2, this is a second opinion.** nbkp runs it as it runs restic: the
same drives, passwords, checks and order, and the same source, which both can
back up in one run. So you can try Borg 2 beside the restic backup that you rely
on, without a second setup. nbkp adds what Borg leaves to you: it gives Borg the
passphrase, never prunes after an incomplete backup, and stops when the
repository at the address is not the one of the runs before. It
[does not check or restore](usage.md#encrypted-backups-with-borg-2) this one
either: run Borg itself.

### What nbkp leaves to you and your tools

- **Your data stays in formats you can read without nbkp:** folders, git
  repositories, dumps, and whatever rclone writes. To restore, copy the files
  back. A restic or Borg repository is encrypted, and that tool restores it.
- **nbkp runs only when it is started, and starts no service.** A program that
  has to be running, such as MEGAcmd or a database, is yours to start, with
  systemd or launchd for instance.
- **Accounts stay in the tool that uses them**, such as rclone's own
  configuration.
- **nbkp encrypts nothing itself.** LUKS, VeraCrypt, macOS, restic, Borg or
  rclone's `crypt` do.

## Projects nbkp Integrates

Each one is the usual tool for its job. What nbkp leaves behind can be read or
restored with that tool alone, without nbkp. How nbkp calls each of them is in
the [architecture](architecture.md).

### To copy data

| Project | nbkp uses it to | Why this one |
|---|---|---|
| [rsync](https://rsync.samba.org/) | copy files between volumes, locally or over SSH | It copies only what changed, and the copy is plain files |
| [git](https://git-scm.com/) | mirror repositories | A mirror has the whole history, and is itself a git repository |
| [rclone](https://rclone.org/) | copy from and to cloud storage | It knows more than 70 providers, and keeps the accounts in its own encrypted configuration. Its `crypt` remotes encrypt |
| [restic](https://restic.net/) | back up to an encrypted repository | It keeps older versions on a storage that is not trusted, and stores each piece of data once. It writes to cloud storage directly |
| [Borg 2](https://www.borgbackup.org/), **a beta** | back up to an encrypted repository | It is there to be tried: [what it adds to restic](#restic-or-borg-2) |
| `pg_dump`, `mysqldump`, `mariadb-dump`, `sqlite3` | dump databases | They come with each database, which restores what they write |
| [PyGithub](https://github.com/PyGithub/PyGithub) | list the repositories of a GitHub account | git can copy a repository, but not find out which ones exist |

#### rclone or restic

They overlap, and nbkp has both on purpose:

- **rclone keeps one version of each file**, which the provider's own
  applications can open, unless the remote encrypts it.
- **restic keeps a history, always encrypted**, which only restic can read. It
  has no support for some providers, such as MEGA. It can reach those through
  rclone.

Both can encrypt what goes to a cloud:

| | rclone [`crypt`](usage.md#encrypted-copies-with-rclone-crypt) | [restic](usage.md#encrypted-backups-with-restic) |
|---|---|---|
| Older versions | none, unless the provider keeps some | as many as `retention-rules` says |
| What you back up with care | the password and the salt | the password: restic stores its own salt |
| A file that was renamed | uploaded again | not uploaded again |
| What the provider sees | how many files and folders, their sizes and dates | how much is stored, and when |
| To read it | rclone | restic |

On a storage that keeps no dates, such as MEGA, prefer restic:
[what `crypt` misses there](usage.md#encrypted-copies-with-rclone-crypt).

#### restic or Borg 2

Use restic. ⚠️ Borg 2 is a beta, and so is nbkp's support for it: a bug can
damage the repository, and the next beta may not read it. Borg's own authors
advise against a beta for backups that matter.

Both encrypt, keep a history and store each piece of data once. Try Borg 2, next
to another backup, when one of these counts:

- **A server that cannot delete.** With Borg on the server, its SSH key can be
  limited to adding archives, so that a stolen laptop cannot erase the backup:
  [the tutorial](tutorials/borg-server.md). restic needs its own server program
  for that.
- **Your tools are Borg's**, and you want to be ready for its next version.

**Borg 2 reaches no storage that restic does not.** The difference is how it
talks to a server:

| Where the repository is | restic | Borg 2 |
|---|---|---|
| A folder or a drive | yes | yes |
| A server, over SFTP | yes | yes |
| A server, over SSH, with the tool on it too | no | yes, `ssh://` |
| A server, over HTTP | yes, with [rest-server](https://github.com/restic/rest-server) | yes, with the server of Borg's own storage library |
| S3 and what speaks its API, Backblaze B2 | yes | yes |
| Azure, Google Cloud Storage, OpenStack Swift | yes | no |
| What rclone knows, such as MEGA or kDrive | yes | yes |

You can change your mind:
[a one-off graph moves a backup](tutorials/restic-borg-migration.md) from one to
the other.

**Borg 1 is not supported.** It writes to a path or to a server that has Borg
only, which restic does too, and Borg 2 cannot continue its repositories: it
copies them into a new one.
[ADR-010](architecture-decision-record.md#adr-010--support-borg-2-as-an-experiment)
has the whole argument.

### To unlock and mount drives

| Project | nbkp uses it to | Why this one |
|---|---|---|
| [udisks2](https://www.freedesktop.org/wiki/Software/udisks/) | unlock, mount, unmount and lock drives and disk images on Linux | It needs no root: [Why udisks2](internals.md#why-udisks2) |
| `diskutil`, part of macOS | do the same for APFS volumes and disk images | It is already there, and needs no root: [ADR-002](architecture-decision-record.md#adr-002--unlock-volumes-on-macos-with-diskutil-as-a-mount-engine) |
| [VeraCrypt](https://veracrypt.io) | open VeraCrypt volumes on macOS | macOS cannot, and the same volume also opens on Linux: [ADR-003](architecture-decision-record.md#adr-003--unlock-veracrypt-volumes-through-udisks-on-linux-and-with-veracrypt-on-macos) |
| [gocryptfs](https://nuetzlich.net/gocryptfs/) | open encrypted folders on Linux | It encrypts a folder on any filesystem, without root |
| [fscrypt](https://github.com/google/fscrypt) | unlock encrypted folders on Linux | The filesystem encrypts them itself, without FUSE |

[cryptsetup](https://gitlab.com/cryptsetup/cryptsetup) creates the LUKS volumes
that udisks unlocks. You run it once, and nbkp never does.

### To keep snapshots

nbkp takes snapshots with what the filesystem offers:
[btrfs](https://btrfs.readthedocs.io/), [ZFS](https://openzfs.org/), reflinks on
XFS and APFS, and hard links elsewhere. The first three share unchanged data, so
a snapshot takes almost no room.
[ADR-001](architecture-decision-record.md#adr-001--support-btrfs-zfs-reflink-and-hard-link-snapshots-and-leave-out-bcachefs-and-lvm-thin)
explains the choice, and why bcachefs and LVM thin are left out.

### Libraries

nbkp is written in Python, with [Typer](https://typer.tiangolo.com/) for the
commands, [Rich](https://rich.readthedocs.io/) for their output,
[Pydantic](https://pydantic.dev/) for the configuration and
[Fabric](https://www.fabfile.org/) for SSH.

## Projects nbkp Could Integrate

None of these is promised. The
[high-level priorities](https://github.com/iglootools/nbkp/issues/12) say what
is being considered, and are the place to ask for one.

- **[Kopia](https://kopia.io/)** — encrypted and deduplicated backups, as
  restic, with a graphical interface too. It writes to cloud storage directly.
  It would fit the way restic does. Not done yet because restic covers the same
  need, and is used more.
- **[Vykar](https://vykar.borgbase.com/)** — a more recent tool of the same
  kind, written in Rust, with a desktop application and a scheduler. It has a
  repository format of its own. Kopia, which more people use, would come first.
- **[Clevis](https://github.com/latchset/clevis)** and
  **[Tang](https://github.com/latchset/tang)** — they unlock a LUKS drive when a
  condition holds, such as another server answering on the network. Today, the
  passphrase comes from the machine that runs nbkp. This would let a server
  unlock its own drives, once it is clear what that still protects against.
- **[oc-rsync](https://github.com/oferchen/rsync)** — rsync written again in
  Rust. It could be a part of a faster agent on the servers.

## Other Tools on Top of restic and Borg

These do for one backup tool what nbkp does for several: they give it a
configuration file, and run it. nbkp runs restic itself rather than through one
of them, or you would write two configurations for one backup, and nbkp would
not know why a run failed.
[ADR-007](architecture-decision-record.md#adr-007--run-restic-itself-and-not-a-wrapper-around-it)
has the whole argument.

**If restic or Borg is all you need, one of these may suit you better than
nbkp.** nbkp is for backups that mix tools, or whose drives and servers come and
go.

- **[resticprofile](https://github.com/creativeprojects/resticprofile)** —
  profiles for restic in TOML, YAML, JSON or HCL, which can inherit from each
  other. It creates the schedules of launchd, systemd and the Windows Task
  Scheduler, and has the most features of the three for restic.
- **[autorestic](https://github.com/cupcakearmy/autorestic)** — one YAML file
  with locations to back up, and the restic repositories each one goes to. It
  can also back up Docker volumes. Its last release is from August 2024.
- **[Backrest](https://github.com/garethgeorge/backrest)** — a web interface for
  restic, to schedule backups, browse the snapshots and restore files. It can
  open a repository that nbkp writes to, as any tool that runs restic can.
- **[borgmatic](https://torsion.org/borgmatic/)** — YAML configuration for Borg,
  with database dumps, hooks and reports to monitoring services.

### What resticprofile and autorestic have, and nbkp does not

| Feature | resticprofile | autorestic | nbkp |
|---|---|---|---|
| Schedules | Creates those of launchd, systemd, cron and Windows | One cron entry for you to add, then a schedule for each location | You add [a cron entry or a timer](usage.md#scheduled-runs). Creating them is being considered |
| Telling someone about a failure | Calls a URL or a command, before or after a run | Runs commands, before or after a run | No. The exit code and the JSON output are there for a script to use |
| Monitoring | Prometheus metrics, and a status file | No | No. A history of the runs is being considered |
| Laptops | Skips scheduled runs on battery. Keeps the computer from going to sleep during a run, unless it is on battery | No | No |
| Checking a repository | Runs `restic check` before or after a backup, or on a schedule | Through its `exec` command, when asked | No: run it [with nbkp's credentials](usage.md#encrypted-backups-with-restic) |
| Copies between two repositories | Runs `restic copy` | Runs `restic copy` | No: use one sync for each repository |
| Creating the repository | When the profile asks for it | Yes, and makes up a password if you give none | On purpose, no: a repository that is missing may be a wrong address |
| Docker volumes | No | Yes | With a [command sync](features.md#sync-engines) |

What nbkp has and they do not:
[syncs that depend on each other](features.md#the-backup-graph), made by
different tools; [drives](features.md#mount-management) to unlock, mount and
recognize; and sources and destinations that may be absent without failing the
run.

## Other Backup Tools

These are complete backup tools, with their own way to copy, keep and delete.
Running one from nbkp would mean two tools deciding what to keep. Most expect
their destination to be there, where nbkp checks a drive
[with a sentinel file](features.md#volume-safety) and skips it when it is
absent.

### With plain files

- **[rsnapshot](https://github.com/rsnapshot/rsnapshot)** — snapshots with rsync
  and hard links, kept by the hour, day, week and month. Made for servers and
  cron.
- **[Back In Time](https://github.com/bit-team/backintime)** — the same idea
  with a desktop interface, a scheduler, and encryption with gocryptfs. A good
  choice to back up one Linux computer without a terminal.
- **[rsync-time-backup](https://github.com/laurent22/rsync-time-backup)** — one
  shell script, in the style of Time Machine, with rsync and hard links. There
  is no configuration file.
- **[rdiff-backup](https://rdiff-backup.net/)** — the latest version is plain
  files, and older ones are differences that rdiff-backup has to put together.
- **[Dirvish](https://web.archive.org/web/20260808042653/https://dirvish.org/)**
  — a server that fetches backups of other machines, with rsync and hard links.
- **[VaultSync](https://github.com/ATAC-Helicopter/VaultSync)** — a desktop
  application and a command, with rsync on macOS and Linux and robocopy on
  Windows. It has schedules, a history and encryption.
- **[BmuS](https://github.com/back-me-up-scotty/bmus)** — a bash script with
  rsync and hard links, for a Linux machine and a NAS. It also dumps MySQL
  databases, encrypts, uploads with rclone, and makes an HTML dashboard.

### With a format of their own

- **[Duplicity](https://duplicity.us/)** — archives encrypted with GPG, on many
  kinds of storage. A full backup is followed by incremental ones, and restoring
  needs the whole chain. restic has no such chain, which is one reason nbkp uses
  it instead.

Kopia, Borg and Vykar belong here too. They are above, since nbkp
[runs Borg 2](#restic-or-borg-2), and
[could run](#projects-nbkp-could-integrate) the others, the way it runs restic.

### For snapshots

These take snapshots at set times, by rules of their own. nbkp takes one when a
sync has succeeded, so that each snapshot is a complete backup. It calls `btrfs`
and `zfs` directly.

- **[btrbk](https://github.com/digint/btrbk)** — snapshots of btrfs, sent to
  another btrfs drive or server. A better fit than nbkp when every drive is
  btrfs, and is always there.
- **[Sanoid and Syncoid](https://github.com/jimsalterjrs/sanoid)** — the same
  for ZFS: Sanoid takes and deletes the snapshots, and Syncoid copies them to
  another ZFS pool.
- **[Snapper](http://snapper.io/)** — snapshots of a Linux system, to undo a
  change. They stay on the same drive, so they are not a backup. It works well
  beside nbkp.
- **[Timeshift](https://github.com/linuxmint/timeshift)** — the same purpose,
  with rsync or btrfs. It leaves your own files out by default, and nbkp can
  take care of these.

## Projects with Different Goals

### Keeping folders the same

These copy changes both ways, or all the time. A file deleted by mistake is then
deleted everywhere at once. nbkp makes one-way copies, when it is started.

They work well beside nbkp: let one of them keep your devices the same, and have
nbkp back up one of the copies.

- **[Syncthing](https://syncthing.net/)** — keeps folders the same on several
  devices, without a central server.
- **[Unison](https://github.com/bcpierce00/unison)** — copies changes both ways
  between two machines when it is run, and reports conflicts. It is the one nbkp
  could run, if a real need for two-way syncs came up.
- **[Lsyncd](https://lsyncd.github.io/lsyncd/)** — watches folders, and runs
  rsync each time something changes. Made for servers that are always there.

### Backing up many machines

These have a central server that manages the backups of a fleet. nbkp runs from
one machine, which [holds all the credentials](../README.md#non-goals). If you
need to back up many machines that are always on, use one of these instead.

- **[Bacula](https://www.bacula.org/)** and
  **[Bareos](https://www.bareos.com/)** — a director, storage servers and an
  agent on each machine, for a company. They take time to set up.
- **[Amanda](https://www.amanda.org/)** — a central server that backs up its
  clients to tapes or disks.
- **[UrBackup](https://www.urbackup.org/)** — a server with a web interface, for
  the files and the disk images of several computers.
- **[Velero](https://velero.io/)** — backs up the resources and the volumes of a
  Kubernetes cluster.

### Protecting drives rather than copying them

nbkp leaves these two out [on purpose](features.md#rejected-features).

#### MergerFS

[MergerFS](https://trapexit.github.io/mergerfs/latest/) shows several drives as
one directory. Avoid using such a pool as a volume:

- **A missing drive goes unnoticed.** Its files disappear from the pool, while
  the [sentinels](features.md#volume-safety) may still be there, on another
  drive. When the pool is a source, rsync then deletes those files from the
  backup, and only older snapshots keep them. When it is a destination, rsync
  copies them again to the drives that are left.
- **The best snapshots do not work through it.** Files cannot be cloned through
  a pool, nor hard-linked from one of its drives to another.
- **nbkp could not mount it.** A volume is mounted from one device UUID, and a
  pool has several.

Instead, make each drive a volume, and split the data between them with one sync
per directory.

#### SnapRAID

[SnapRAID](https://www.snapraid.it/) computes parity over a set of drives, to
rebuild one that fails and to repair files that were silently damaged.

- **A backup graph already has complete copies**, each readable without the
  other drives. A rebuild from parity needs the others.
- **It expects drives that stay together.** nbkp's come and go, and may be
  unlocked only for the time of a run.
- **It is made for large files that rarely change**, and does not keep their
  permissions or owners.

It can still protect the drives of a media server that nbkp backs up. nbkp needs
to know nothing about it.
