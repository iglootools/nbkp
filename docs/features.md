# Features

For someone deciding whether nbkp fits: everything it can do, and what it leaves
out on purpose.

To understand how to use these features, refer to the [Usage](./usage.md)
documentation. To understand how these features are implemented, refer to the
[Domain](./domain.md) and [Internals](./internals.md) documentation. Every
config field is listed in the [Configuration Reference](./config-reference.md).
Which features are proven and which are experimental is in
[Production Readiness](#production-readiness).

<!-- toc -->
**On this page**

- [What nbkp Adds to Your Tools](#what-nbkp-adds-to-your-tools)
- [Nomadic Use](#nomadic-use)
- [The Backup Graph](#the-backup-graph)
- [Sync Engines](#sync-engines)
- [Snapshots](#snapshots)
  - [In-Place Snapshots](#in-place-snapshots)
  - [Snapshots of a Backup](#snapshots-of-a-backup)
- [SSH and Remote Access](#ssh-and-remote-access)
- [Endpoint Filtering](#endpoint-filtering)
- [Volume Safety](#volume-safety)
- [Mount Management](#mount-management)
- [Pre-flight Checks](#pre-flight-checks)
- [Configuration](#configuration)
- [Shell Script Generation (`sh`)](#shell-script-generation-sh)
- [Outputs](#outputs)
- [Production Readiness](#production-readiness)
  - [Help Make a Feature Production-Ready](#help-make-a-feature-production-ready)
- [Rejected Features](#rejected-features)
  - [MergerFS](#mergerfs)
  - [SnapRAID](#snapraid)
- [Testing and QA](#testing-and-qa)
- [Supported Commands](#supported-commands)
<!-- tocstop -->

## What nbkp Adds to Your Tools

nbkp coordinates backup tools. It does not replace them. rsync, rclone, restic,
git, the dump tools of your databases, your filesystem and your keyring each do
their own job. nbkp decides whether each copy can run now, in which order, and
what happens when one fails.

You need only the tools of the syncs you write. A config with one rsync sync
needs only rsync.

| For | The tool does this | nbkp adds this |
|---|---|---|
| Files | rsync copies what changed | It runs only when [both sides are proven to be there](#volume-safety), and keeps [snapshots](#snapshots) |
| Cloud storage | rclone knows each provider | A cloud out of reach is skipped, not a failure. An unplugged drive never empties the copy in the cloud |
| Encrypted history in the cloud | restic encrypts, stores each piece of data once, and deletes old snapshots | The repository is never filled from an absent or empty source, and a backup that misses files deletes no older one |
| Repositories | git copies one repository | Every repository of an account, new ones included. The copy of one that was deleted is kept |
| Databases | `pg_dump` and others write a dump | Every database of a server. A dump that fails leaves the last good one |
| History | btrfs, ZFS and others share unchanged data | A snapshot after each successful sync, and the old ones pruned |
| Drives | udisks, macOS or VeraCrypt unlock them | Unlocked for the run, checked to be the right drive, then left as they were |
| Passwords | your keyring stores them | Each goes only to the command that needs it |
| Schedule | cron, systemd or launchd starts a run | One run at a time, and what is absent waits for the next |

**The gain is largest when the tools work together.** Take photos that go from a
drive to a server with snapshots, and to several cloud accounts, one for each
year or each group of people, as in the [MEGA tutorial](tutorial-mega.md):

- **One command runs all of it**, `nbkp run`, and [one graph](#the-backup-graph)
  shows it. With the tools alone, that is a script for you to write, with a case
  for each thing that can be missing.
- **Each part waits for its own needs.** Away from home, the cloud accounts are
  brought up to date and the server waits. Without internet, it is the other way
  around.
- **A copy can feed the next one.** The server's drive can feed a second drive,
  from its last complete snapshot. If the first copy fails, the second does not
  run.
- **A problem with one account stops only that account.**
  `nbkp preflight troubleshoot` says which, and gives the commands that fix it.

**What nbkp leaves to you and your tools:**

- **Your data stays in formats you can read without nbkp:** folders, git
  repositories, dumps, and whatever rclone writes. To restore, copy the files
  back. A restic repository is encrypted, and restic restores it.
- **nbkp runs only when it is started, and starts no service.** A program that
  has to be running, such as MEGAcmd or a database, is yours to start, with
  systemd or launchd for instance.
- **Accounts stay in the tool that uses them**, such as rclone's own
  configuration.
- **nbkp encrypts nothing itself.** LUKS, VeraCrypt, macOS, restic or rclone's
  `crypt` do.

## Nomadic Use

nbkp is made for data in places that are not always within reach. Each run backs
up what it can and leaves the rest for a later one.

- **Runs what is present**: a sync runs only when its volumes, hosts and
  services are there. An unplugged drive, a home server seen from a café and a
  service that does not answer are all normal, and fail nothing
- **Safe with removable drives**: [sentinel files](#volume-safety) prove that a
  drive is really mounted
- **Follows you across networks**: the same config works at home and
  [on the road](#endpoint-filtering)
- **Unlocks and mounts drives** for the time of a run, on
  [Linux and macOS](#mount-management)
- **One machine in charge**: the laptop starts everything and holds the
  credentials

## The Backup Graph

What one sync writes, another can read. So a set of syncs forms a graph, such as
GitHub → drive → NAS and laptop → drive → cloud, whichever tool makes each copy.

- **Sync dependencies**: when one sync's destination endpoint is another's
  source endpoint, syncs are automatically ordered topologically
- **Failure propagation**: a failed sync cancels all downstream dependents;
  independent syncs continue normally
- **One tool missing does not stop the rest**: it blocks only the syncs that
  need it
- **All direction combinations**: local-to-local, local-to-remote,
  remote-to-local, remote-to-remote (same server)
- **Dry-run mode**: preview what would happen without making changes.
  - The output is labeled `[dry-run]`; its JSON carries `"dry_run": true`.
  - `run --dry-run` also lists, for each active sync, the commands a real run
    would execute.
  - A command sync's command is shown but not run, unless its `dry-run-args` say
    how to make it preview its own work.
  - A git or forge sync lists the repositories it would mirror, and an rclone
    sync the files it would copy or delete.
- **Visible**: `ordering graph` draws it as a tree, JSON, a Mermaid diagram, or
  [a page to explore](./usage.md#see-the-backup-graph)

## Sync Engines

Each sync has an engine, the tool that makes the copy, named by its `type`.
Every engine takes part in the availability checks, ordering, snapshots and
reports. Two exceptions: command syncs and rclone imports cannot write into
hard-link snapshots, and [generated scripts](#shell-script-generation-sh) handle
rsync only.

- **Rsync syncs**, the default: copy files between volumes
  - **Real-time progress**: four display modes (none, overall, per-file, full)
  - **Per-sync rsync options**: checksum, compression, custom flags, default
    overrides, extra options, and whether files that vanish from a busy source
    during the transfer fail the sync or only warn (`vanished-files`)
  - **Rsync filters**: structured include/exclude rules, `merge`/`dir-merge`
    directives (per-directory filter files), raw rsync filter strings, and
    external filter files
  - **System files left out by default**: `.DS_Store`, `Thumbs.db`, the Trash,
    `lost+found` and the like, with a preset each for macOS, Linux and Windows
    ([the whole list](config-reference.md#system-files)). Rclone syncs do the
    same
- **Git syncs**: mirror git repositories as bare ones (`type: git`), from a list
  of URLs or every repository below a directory, except in the folders you
  exclude
  - A mirror has every branch, tag and other ref with their history, and only
    fetches what changed. Snapshots keep what was rewritten or deleted since
  - The files that [Git LFS](https://git-lfs.com/) keeps out of a repository are
    fetched too, those of every commit. A run warns when it cannot get them
  - The mirror of a repository that is gone is kept, and reported
  - A server that does not answer makes the sync inactive, like an absent drive
  - Your own git setup signs in, or a token from the credential provider, which
    only its server gets
- **Forge syncs**: mirror every repository of a user or an organization on
  GitHub or Forgejo, or a group on GitLab (`type: forge`), new ones included,
  without listing them
  - Private repositories too. A token from the credential provider, or the one
    that `gh` uses, lists them and needs no access to the code: git clones with
    your SSH key, or with the token if you prefer
  - The wikis of the repositories are mirrored too
  - Patterns leave repositories out, and forks can be
  - Mirrors work as those of git syncs
- **rclone syncs**: copy an endpoint to cloud storage, or cloud storage into an
  endpoint (`type: rclone`), with any provider rclone supports
  - Accounts stay in rclone's own encrypted configuration. nbkp stores only the
    password that opens it
  - For a remote volume, nbkp can send that configuration along for each run,
    and leave nothing on the host: for remotes that use a key or a password, not
    those that sign in with a browser
    ([which ones](config-reference.md#which-rclone-configurations-can-be-sent))
  - An export can copy one directory of the endpoint, without its path
  - A sync fails before it starts when the folder of its remote no longer exists
  - MEGA can also be reached through MEGAcmd: nbkp notices when MEGA is out of
    reach
  - Two exports cannot overlap, and an import that finds nothing deletes nothing
- **restic syncs**: back up an endpoint to an encrypted
  [restic](https://restic.net/) repository (`type: restic`), in a bucket, on a
  server or on a drive
  - restic encrypts everything before it leaves the host: the content of the
    files, their names and the folders. The storage provider can read none of it
    ([what it still sees](config-reference.md#what-the-storage-can-see))
  - Every run adds a snapshot, and uploads only data the repository lacks, also
    when a file was moved or renamed. `retention-rules` says which to keep
  - It fits storage without snapshots of its own. An rclone sync keeps a single
    version, which any provider's own tools can read
  - A repository that is missing is never created by a run: its address may be
    wrong
  - With any storage restic supports, or a remote of rclone
- **Database syncs**: dump PostgreSQL, MySQL, MariaDB and SQLite databases with
  their own tools (`type: database`), each into a file of its own
  - Every database of a server, new ones included, or only those you list
  - Consistent while the database stays in use, and a dump that fails leaves the
    last good one
  - The password comes from the credential provider, and is written to no file
- **Command syncs**: where rsync is not the right tool, a sync runs a command of
  yours instead (`type: command`), between two endpoints of one host, or from or
  to somewhere nbkp does not manage. It takes part in availability checks,
  ordering, snapshots other than hard-link ones, and reports like any other sync
  - Passwords and tokens it needs come from the credential provider, such as the
    system keyring (`credentials`). They reach only that command, are never on a
    command line, and are masked in its output
  - It can get configuration files of the machine that runs nbkp
    (`config-files`). A remote host gets a copy for each run. nbkp cannot tell
    whether
    [such a file holds a secret](config-reference.md#which-files-a-command-can-be-sent)

## Snapshots

A snapshot is a folder as it was at a given time. It looks like any other
folder: you can open it, and copy a file out of it. Files that did not change
since the last one take almost no more space, so you can keep many.

**What they are good for:**

- **Getting something back.** A file you deleted, overwrote or broke is still in
  an older snapshot, even if you only notice weeks later.
- **Trying something risky.** Take one before you clean up a folder, run a
  script on it or let a program convert your files. If it goes wrong, you still
  have the folder from before.
- **Backing up files that are in use.** A backup that copies a snapshot copies
  files that hold still.

**What they do not do:** protect from losing the drive. A snapshot is on the
same drive as the folder it is of. That is why nbkp makes backups, and can keep
snapshots at both ends:

| | [`snapshots`](#snapshots-of-a-backup) | [`in-place-snapshots`](#in-place-snapshots) |
|---|---|---|
| Of what | A backup, each time a sync has updated it | A folder that you or a sync work in |
| The folder itself | Holds nothing but its versions | Stays an ordinary folder |
| Good for | Going back when the original is lost or damaged | Undoing a mistake on the spot, without the backup at hand |
| Need a backup? | Yes, they are its history | No. They work for any folder you name |
| Filesystems | All but FAT, exFAT, and NTFS on Linux | btrfs, ZFS, XFS and APFS |

### In-Place Snapshots

These protect the folders you work in, whether or not you back them up. With
this, the last ten versions of your photos stay on the photo drive:

```yaml
volumes:
  photos-drive:
    type: local
    path: /Volumes/photos
    in-place-snapshots:
      engine: reflink
      retention-rules:
        last: 10
```

- **On their own:** `nbkp snapshots create` takes one now, by hand, from a timer
  or before a risky change. No sync is needed.
- **With backups:** `nbkp run` takes them by itself, and copies the snapshot
  rather than the folder in use.
- **For what comes from a service too,** such as mirrors of your GitHub
  repositories. Each run takes a snapshot once the mirror is updated, and before
  it is copied further. A repository deleted on GitHub or overwritten there is
  still in the older ones.
- **`snapshots show` and `snapshots prune`** list and prune them with the
  others.

How to [set them up](usage.md#take-in-place-snapshots), and the
[fields](config-reference.md#volumesslugin-place-snapshots). What a folder needs
depends on its filesystem:

| Filesystem | Engine | Of one moment? | What the folder has to be |
|---|---|---|---|
| btrfs | `btrfs` | Yes | A subvolume that belongs to the user nbkp runs as |
| btrfs | `reflink` | No | Any folder |
| ZFS, on Linux | `zfs` | Yes | A mounted dataset |
| XFS made with reflinks | `reflink` | No | Any folder |
| APFS, on a drive of the Mac that runs nbkp | `reflink` | No | Any folder |
| ext4, HFS+, NTFS, FAT, exFAT and others | none | | |

Before you rely on them, know that:

- **They are not a backup,** as they are on the same drive.
- **`reflink` clones one file after the other.** What changes in those seconds
  or minutes can be half in the snapshot. btrfs and ZFS capture one moment.
- **The whole folder is captured,** also what `filters` leave out. For a home
  folder that you back up only in part, do without.
- **Deleting files frees no space** until the snapshots that hold them are
  pruned. Set `retention-rules`.

There are more, such as for databases, unreadable files and other drives mounted
inside the folder: [all the limits](internals.md#limits-of-in-place-snapshots).

### Snapshots of a Backup

With `snapshots`, a sync endpoint keeps a history of what syncs write there,
with automatic pruning. Four engines are supported, and the filesystem of the
destination decides which one to use:

| Filesystem | Engine | Why |
|---|---|---|
| btrfs | `btrfs` | Its own snapshots: instant, read-only, and they share unchanged data |
| ZFS, on Linux | `zfs` | Its own snapshots too. Needs a dataset, and permissions on it that root gives once |
| XFS | `reflink` | Files that share their data. XFS formatted with xfsprogs before 5.1 (2019) usually lacks it: use `hard-link` there |
| APFS, on a drive of the Mac that runs nbkp | `reflink` | As on XFS |
| ext4 and other filesystems with hard links | `hard-link` | Unchanged files are shared whole |
| NTFS, on a Windows drive in WSL2 | `hard-link` | As on ext4, [with a setting of WSL](installation.md#windows-in-wsl2) |
| NTFS, on Linux | none yet | A drive that was pulled out may need a repair: [what we wait for](internals.md#ntfs-on-linux) |
| FAT, exFAT | none | No way to share files: use a plain destination |

When you have snapshots with a weaker engine than this table gives,
`preflight check` suggests the better one, and the older versions can be kept:
[how to switch](usage.md#switch-to-a-stronger-engine).

NILFS2, LVM thin, bcachefs, and the own snapshots of APFS and NTFS are left out,
mainly because nbkp runs as a normal user, who cannot take most of them safely:
[what is in the way of each](internals.md#which-snapshots-nbkp-leaves-out).

- **A complete copy at every step of the graph**: a sync that fails halfway
  leaves a plain directory half-updated, but not the last snapshot, which is
  what later syncs read. This matters most for what comes from a service, since
  that copy may be the only one
- **Btrfs snapshots**: rsync to staging area, then create read-only btrfs
  snapshot with `latest` symlink
- **ZFS snapshots**: rsync to staging area, which is a dataset, then
  `zfs snapshot`. How to [set one up](usage.md#quick-start)
- **Reflink snapshots**: rsync to staging area, then copy it to a new snapshot
  with `cp`, whose files share their data with the originals until one side
  changes. Unlike with hard links, editing a file in one snapshot leaves the
  others as they were. What it costs:
  - Every file is created anew in every snapshot, without its data. With
    millions of files, that takes time, and some space of its own.
  - A file that changed is stored again whole, as with hard links, since rsync
    writes a new file. For large files that change a little, such as disk
    images, `extra-options: ["--inplace", "--no-whole-file"]` stores only the
    parts that changed.
- **Hard-link snapshots**: rsync with `--link-dest` for space-efficient
  incremental snapshots on any filesystem supporting hard links (ext4, xfs,
  btrfs, etc.). How the filesystem type is read:
  - On a remote host, with GNU `stat -f`.
  - On a local macOS volume, with `df` and `mount` instead.
- **Not every sync can write straight into hard-link snapshots**: rclone and
  command syncs cannot, because an older snapshot could change with the new one.
  Give them snapshots of another kind, or a plain directory that an rsync sync
  then copies into the snapshots. See
  [what works with which sync](config-reference.md#which-syncs-can-write-into-snapshots)
  and
  [why](internals.md#why-some-engines-cannot-write-into-hard-link-snapshots).
- **Automatic pruning**: `retention-rules` says which snapshots to keep, and
  each run deletes the others. Keep the last ones or those of the last days, and
  one for each hour, day, week, month, quarter or year, so that the history
  reaches years back without growing without end:
  [the rules](config-reference.md#sync-endpointsslugsnapshotsretention-rules)
- **Safety**:
  - The `latest` symlink is only updated after a successful sync.
  - Orphaned snapshot directories are cleaned up automatically.
  - One run at a time per machine: a run lock is shared by `run`, generated
    scripts and every command that mounts or umounts drives or deletes
    snapshots.

## SSH and Remote Access

Remote volumes are accessed over SSH. Endpoints are defined once and shared
across volumes, with support for bastion hosts, agent forwarding, and automatic
enrichment from `~/.ssh/config`. Connection options are fully configurable per
endpoint.

- **Reusable SSH endpoints** shared across multiple remote volumes
- **Proxy jump / bastion hosts**: single-hop (`proxy-jump`) or multi-hop chains
  (`proxy-jumps`) through bastion hosts
- **SSH agent forwarding**: forward the local agent to the destination host
- **`~/.ssh/config` integration**: unset endpoint fields (`port`, `user`, `key`)
  are automatically filled from SSH config
- **Endpoint inheritance** (`extends`): child endpoints inherit and selectively
  override parent fields
- **Structured connection options**: connect timeout, compression, keepalive,
  host key verification, known hosts file, agent forwarding, algorithm selection
- **Dual SSH paths**: SSH CLI for rsync, Fabric/Paramiko for status checks and
  btrfs operations

## Endpoint Filtering

A single remote volume can declare multiple SSH endpoints for different network
contexts (home network access vs WAN). At runtime, nbkp selects the best
reachable endpoint based on location tags or network type, so the same config
works whether you're on the home LAN or on the road.

- **Location-aware endpoints**: tag endpoints with a `location` (e.g. `home`,
  `travel`) and select at runtime with `--location` (prefer) or
  `--exclude-location` (skip)
- **Network-aware selection**: `--network private` prefers LAN endpoints,
  `--network public` prefers WAN endpoints
- **Multiple endpoints per volume**: declare candidate endpoints and let the
  tool pick the best reachable one
- **DNS-based filtering**: unreachable endpoints (failed DNS resolution) are
  automatically excluded

## Volume Safety

nbkp uses lightweight sentinel files to guard against syncing to the wrong
place. A sync only activates when both its source and destination volumes are
confirmed present, which is especially important for removable drives that may
not always be mounted.

- **Sentinel files**: volumes require `.nbkp-vol`, sources require `.nbkp-src`,
  destinations require `.nbkp-dst`
- **Removable drive awareness**: syncs only activate when both source and
  destination sentinels are present, preventing data loss from unmounted drives
- **Remote reachability checks**: SSH connectivity verified before attempting
  any sync

## Mount Management

nbkp can unlock and mount volumes before a backup, and unmount and lock them
after it. The `engine` of a volume says how:

| `engine` | Mounts | Runs on | Setup guide |
|---|---|---|---|
| `udisks` | a drive or a disk image, encrypted with LUKS or VeraCrypt, or not | a Linux host, local or remote | [Mount management with udisks2](./usage.md#mount-management-with-udisks2) |
| `apfs` | an APFS volume of a drive, encrypted or not | the Mac that runs nbkp | [Mount management on macOS](./usage.md#mount-management-on-macos) |
| `disk-image` | a disk image, encrypted or not: `.dmg`, `.sparsebundle` or `.sparseimage` | the Mac that runs nbkp | [Mount management on macOS](./usage.md#mount-management-on-macos) |
| `veracrypt` | a VeraCrypt volume in a file | the Mac that runs nbkp | [VeraCrypt volumes](./usage.md#veracrypt-volumes) |
| `gocryptfs` | a folder that gocryptfs encrypts, file by file | a Linux host, local or remote | [Encrypted folders](./usage.md#encrypted-folders) |
| `fscrypt` | a folder that its filesystem encrypts, with fscrypt | a Linux host, local or remote | [Folders with fscrypt](./usage.md#folders-with-fscrypt) |

A VeraCrypt volume has engine `udisks` on Linux and `veracrypt` on macOS:
[VeraCrypt volumes](./usage.md#veracrypt-volumes) compares the two, and says
what is not supported.

`gocryptfs` and `fscrypt` are for Linux only. fscrypt is for filesystems that
macOS does not have. gocryptfs needs macFUSE there, a kernel extension that
takes a lower security setting, and does not work with FUSE-T, which nbkp uses
[instead](./usage.md#encrypted-folders).

A drive or an image can hold several volumes, each encrypted or not. nbkp mounts
the ones that the config names, each by its UUID. On Linux, an encrypted volume
can hold several too, [with LVM](./usage.md#logical-volumes-lvm) or
[partitions of its own](./usage.md#partitions-inside-an-encrypted-volume).

nbkp does not encrypt anything itself. LUKS, VeraCrypt, gocryptfs, fscrypt or
macOS provides encryption at rest and SSH protection in transit. Mount
management only automates the unlock/lock routine: encrypted volumes work
without it too, unlocked by hand. What this protects against, and what it
doesn't:
[Encryption](./domain.md#encryption).

- **No `sudo`**: every engine runs as a normal user. On Linux, one polkit rule
  installed beforehand allows it. macOS needs no setup, except for VeraCrypt
  volumes
- **No dialogs**: on macOS, nbkp gives each command its passphrase, and stops
  one that takes too long, so that a run never waits for somebody to answer
- **Encrypted volumes**: unlocked before the run, and locked after it.
  - Passphrases come from the operator's own machine (e.g. the laptop's
    keyring). They are sent to the server only transiently, at unlock time.
  - **No passwords are stored on the server**, which holds only the encrypted
    drives.
  - A passphrase that is refused is not tried again.
  - The unlocked device is discovered at runtime: there is no `mapper-name` to
    configure.
- **Fixed or discovered mountpoint**: declare `path` to mount at a fixed path,
  which takes an `/etc/fstab` entry on Linux. Or omit it, and nbkp discovers at
  runtime where the system mounted the volume, such as
  `/run/media/<user>/<label>` or `/Volumes/<name>`
- **Credential providers**: retrieve the passphrases of volumes, and the
  credentials of syncs, from keyring, interactive prompt, environment variable,
  or external command (e.g. `pass`, 1Password CLI).
  - The keyring provider delegates to the
    [keyring](https://github.com/jaraco/keyring) library, which supports macOS
    Keychain, GNOME Keyring / libsecret, KDE Wallet, and Windows Credential
    Locker.
  - The `keyring` package is an optional dependency
    (`uv tool install 'nbkp[keyring]'`).
  - [Use a service by hand](usage.md#use-a-service-by-hand) with the same
    secrets: `nbkp services env` sets up a terminal for rclone, `gh`, `glab` or
    the client of a database, and `nbkp services exec` runs one command.
- **Idempotent**: skips already-unlocked and already-mounted volumes
- **Integrated into `run` and every command that needs the drives**, such as
  `preflight check`, `snapshots show` and `syncs init`:
  - Mount before running, umount in a `finally` block (even on failure).
  - Leave each volume as it was found: only what nbkp mounted is unmounted, and
    only what it unlocked is locked. `umount: always` or `never` changes that
    for a volume, and `--umount` for one command.
  - `--no-mount` leaves mounting out.
- **Drive checks**: `disks check` compares each drive, disk image and Mac volume
  with what the config says of it (disk, partition, encryption, filesystem,
  labels, size), without sudo and without changing anything
  - `disks check-script` prints a shell script that makes the same checks
    without nbkp.
  - `preflight` makes the same checks before each run, and a drive that is not
    the one described is an error.
- **Setup of the drives**, with a script to read and run:
  - `disks create-script` creates what the config describes. It refuses a disk
    that is not blank unless told otherwise.
    - On Linux, it partitions, encrypts and formats a new drive or a disk image:
      one or several volumes, with LUKS, VeraCrypt or neither, and with LVM or
      partitions inside the encryption.
    - On Linux, it creates encrypted folders too.
    - On a Mac, it creates disk images, VeraCrypt volumes in a file, and APFS
      volumes on a drive, encrypted or not. It takes no root there.
  - `disks fix-script` corrects the labels.
- **Drives described for you**:
  - `disks status` shows the disks that are plugged into each host and that no
    volume uses, with what they hold.
  - `disks add` turns one into a volume of the config: as it is or, for a drive
    to create, as `disks create-script` is to make it.
  - `disks detect` adds what the config leaves out of a drive of a Linux host.
- **Setup of the volumes**: `syncs init` creates the sentinels, the folders and
  the snapshot layout, only on the right drive
- **Standalone commands**: `disks mount` and `disks umount` for manual lifecycle
  management
- **Disk images that shrink**: on macOS, a sparse bundle gives the space of
  deleted files back [before it is mounted](usage.md#space-of-deleted-files), or
  when you run `disks compact`
- **Setup of each Linux host**: `hosts setup` works out what each host needs
  from the config, and shows the steps: the packages to install, for the volumes
  and for the syncs, and the configuration.
  - `--no-install-apps` or `--no-write-conf` leaves out one of these two parts.
  - `hosts setup-script` writes a shell script that does them, with a function
    for each. It is safe to run again on a host that is partly set up.
    - `--copy` copies it to each host over SSH, and `--clipboard` to the
      clipboard.
    - `--upload` makes it public for a day, and prints a command that downloads,
      checks and runs it. With `--encrypt`, only that command can read it.
    - Ubuntu Server for Raspberry Pi runs it at its first start, from the boot
      partition of its card.
  - `--with-drive-tools` and `--with-console-helpers` add the tools to prepare a
    drive, and `tmux`, `htop` and `ncdu`.
- **Polkit-only authorization on Linux**: one of these steps is a polkit rule
  (`/etc/polkit-1/rules.d/50-nbkp.rules`). It grants the backup user the udisks
  actions that the volumes of that host need for passwordless mount/umount. This
  is required because nbkp runs over SSH / in inactive sessions.
- **Pre-flight validation**, with troubleshoot output that starts with the
  commands that fix the most, then explains each problem. It checks:
  - on Linux, `udisksctl` availability and a running `udisksd`, the polkit rule,
    the fstab mapping of declared paths and, for btrfs volumes, the
    `udisks2-btrfs` module, or for VeraCrypt volumes, that udisks unlocks them
  - on macOS, that the host is a Mac, that its version is recent enough, that
    the volume is not mounted elsewhere than its declared path and, for
    VeraCrypt volumes, that VeraCrypt can open them

## Pre-flight Checks

Before running any sync, nbkp validates that all required infrastructure is in
place: volumes are reachable, tools are installed at the right version, and
filesystem capabilities match the configured snapshot mode.

- **Volume reachability**: sentinel files, SSH connectivity, DNS resolution
- **Rsync verification**: checks rsync is installed and version is 3.1+ (rejects
  macOS openrsync)
- **Programs of command, git, forge, rclone, restic and database syncs**: checks
  that they are installed on the host, and that git, rclone, restic and the dump
  tools are recent enough. A missing or too old one, or a missing rsync, blocks
  only the syncs that need it
- **Services that syncs depend on**: checks that a git server, a forge, cloud
  storage or a database server answers, or runs a command of yours for a command
  sync (`available-when`), and skips the sync when it does not. It asks again
  just before each sync, in case the connection is lost during a run
- **Btrfs readiness**: filesystem type, subvolume existence, mount options
  (`user_subvol_rm_allowed`), required directories
- **ZFS readiness**: a mounted dataset at `staging/`, the link to its snapshots,
  and the permissions on it
- **Reflink readiness**: a filesystem that supports reflinks, required
  directories
- **Hard-link readiness**: filesystem hard-link support, required directory
  structure
- **In-place snapshot readiness**: that the folder is a subvolume or a dataset
  where the engine needs one, that it holds no other filesystem, and that the
  place for its snapshots is there. `preflight troubleshoot` gives each way out,
  such as another engine
- **Suggestions**: `preflight check` says which sources could have snapshots and
  have none, with the engines that work on their volume. It also says which
  snapshots could be taken by a stronger engine that their filesystem has, such
  as `btrfs` instead of `hard-link` or `reflink`, and how to
  [switch](usage.md#switch-to-a-stronger-engine). This never changes the exit
  code
- **Orphan detection**: warns about SSH endpoints, volumes, and sync endpoints
  that are defined but not referenced by anything
- **Strictness control**: two modes control how preflight errors affect the run
  and its exit code. `ignore-inactive` (the default) skips the syncs whose drive
  or host is absent, for setups where drives come and go; `ignore-none` makes
  that fatal too, for scheduled runs that expect every drive. Available on
  `run`, `preflight check`, `preflight troubleshoot`, `snapshots show` and
  `snapshots prune`.

## Configuration

Backup configuration is two YAML files: `disks.yaml` for the SSH endpoints and
volumes, `syncs.yaml` for the sync endpoints and syncs. The config is validated
at load time with detailed error messages.

- **Split or generated config**: every file of `disks.d/` and `syncs.d/` adds
  its entries to those of the two files (see
  [Config File Location](./config-reference.md#config-file-location))
- **YAML config** with standard search order: explicit directory,
  `$XDG_CONFIG_HOME/nbkp`, then the platform user and site config directories
  (see [Config File Location](./config-reference.md#config-file-location))
- **Reusable sync endpoints**: define (volume, subdir, snapshot config) once,
  reference by slug from syncs — prevents duplication and conflicting
  configurations
- **Pydantic validation**: structured errors with context for invalid configs
- **Config display**: `config show` renders the parsed config as tables or JSON,
  with the files it comes from, how many entries each has, and the SSH endpoints
  at each location
- **Graph visualization**: `ordering graph -o` displays the backup graph as a
  Rich tree (`human`), JSON, raw Mermaid syntax (`mermaid`), Mermaid drawn as
  ASCII art (`mermaid-ascii`), or a page (`html`) that shows where each folder
  goes, replays a run, and exports a picture or a video. `mp4` makes that video
  directly, with a browser that is installed. `--file` writes any of them to a
  file
- **Cross-reference validation**: circular `extends` and `proxy-jump` chains,
  unique (volume, subdir) per endpoint, unique destination per sync — all
  detected at load time

## Shell Script Generation (`sh`)

The `sh` command compiles a config into a self-contained bash script that
reproduces the same backup operations as `run`, without requiring Python or the
config file at runtime. Useful for deploying backups on minimal systems or
embedding scripts alongside the data they protect.

- **Standalone bash scripts**: no Python or config file required at runtime
- **Portable paths**: `--relative-src` / `--relative-dst` make paths relative to
  the script location
- **Runtime flags**: generated scripts support `--dry-run`, `--progress`,
  `--strictness` and `--help`, and exit with `nbkp run`'s codes (2 on a usage
  error)
- **Full feature parity for rsync syncs**: rsync, SSH options, filters,
  snapshots with every engine, pre-flight checks (sentinels gate syncs exactly
  as in `run`), strictness, dependency ordering, failure propagation
- **In-place snapshots** too, after the sync that writes the folder and before
  those that read it
- **Only rsync syncs yet**: a config with an enabled sync of another type is
  refused, naming it
- **Disabled syncs preserved**: appear as commented-out blocks for easy
  re-enabling

## Outputs

Commands support both human-friendly and machine-readable output, making nbkp
suitable for interactive use and scripting alike:

- **Human-readable output**: Rich-formatted tables, spinners, and progress bars
- **JSON output** (`--output json`): machine-readable format for scripting and
  automation, on every command except `sh` (which writes a script) and the
  `demo` and `chaos` helpers

## Production Readiness

Which features have proven themselves in daily use, and which have not yet.

- **Production-ready**: the maintainer's own backups depend on it.
- **Experimental**: it has automated tests, but no known regular use on real
  data. It may have bugs that only real servers, drives and accounts reveal, and
  its configuration may still change.

A level is about the feature as nbkp runs it, not about the tool behind it:
rclone and ZFS are mature, nbkp's use of them is new.

**Before you rely on an experimental feature**, keep another copy of the data,
preview the sync with `nbkp run --dry-run`, and restore a few files from the
backup.

| Feature | Module | Level |
|---|---|---|
| `rsync` syncs: local to local, local to remote, and between two drives of one server | `syncengine.rsync` | Production-ready |
| `rsync` syncs from a remote volume to a local one | `syncengine.rsync` | Experimental |
| `git` syncs | `syncengine.git` | Experimental |
| `forge` syncs, from GitHub | `syncengine.forge.github` | Experimental |
| `forge` syncs, from GitLab | `syncengine.forge.gitlab` | Experimental |
| `forge` syncs, from Forgejo | `syncengine.forge.forgejo` | Experimental |
| `rclone` syncs | `syncengine.rclone` | Experimental |
| `restic` syncs | `syncengine.restic` | Experimental |
| `database` syncs | `syncengine.database` | Experimental |
| `command` syncs | `syncengine.command` | Experimental |
| `btrfs` snapshots, on a remote Linux host | `snapshotengine.btrfs` | Production-ready |
| `btrfs` snapshots, on the machine that runs nbkp | `snapshotengine.btrfs` | Experimental |
| `hard-link` snapshots, on a local APFS drive | `snapshotengine.hardlink` | Production-ready |
| `hard-link` snapshots, on other filesystems or a remote host | `snapshotengine.hardlink` | Experimental |
| `reflink` snapshots | `snapshotengine.reflink` | Experimental |
| `zfs` snapshots | `snapshotengine.zfs` | Experimental |
| In-place snapshots, with any engine | `snapshotengine` | Experimental |
| Running nbkp on macOS | all | Production-ready |
| Running nbkp on Linux | all | Experimental |
| Running nbkp on Windows, [in WSL2](installation.md#windows-in-wsl2), which the maintainer tests only in CI | all | Experimental |
| Remote volumes on a Linux server, over a direct SSH connection | `remote` | Production-ready |
| Bastion hosts (`proxy-jump`, `proxy-jumps`) | `remote` | Experimental |
| Several SSH endpoints for one volume, chosen by location or network | `remote` | Experimental |
| Unlocking and mounting LUKS drives, at the path udisks chooses | `disks` | Production-ready |
| Mounting drives without encryption, or at a fixed `path` from `/etc/fstab` | `disks` | Experimental |
| Mounting disk images on Linux, encrypted with LUKS or not | `disks` | Experimental |
| Mounting LVM logical volumes | `disks` | Experimental |
| Unlocking VeraCrypt volumes on Linux | `disks` | Experimental |
| Mounting APFS volumes and disk images on macOS, encrypted or not | `disks` | Experimental |
| Unlocking VeraCrypt volumes on macOS | `disks` | Experimental |
| Opening gocryptfs folders on Linux | `disks` | Experimental |
| Unlocking fscrypt folders on Linux | `disks` | Experimental |
| Secrets from the system keyring | `credentials` | Production-ready |
| Secrets from a prompt, an environment variable or a command | `credentials` | Experimental |
| Using a service by hand (`services env`, `services exec`) | `services` | Experimental |
| `run`, with its ordering, preflight checks and pruning | `backup`, `ordering`, `preflight`, `sync` | Production-ready |
| Scripts generated by `sh` | `sh` | Experimental |

For rsync syncs, the default options, `checksum: false`, raw filter rules and
`dir-merge` files are production-ready. The other `rsync-options` and filter
forms are experimental.

The commands not listed inspect or prepare the features above, and have the
level of the feature they are used with.

### Help Make a Feature Production-Ready

An experimental feature needs people who use it on real data. If you run one,
[open an issue](https://github.com/iglootools/nbkp/issues/new), whether it
worked or not. Success reports are what moves a feature up. Useful to include:

- the feature, and the version of nbkp (`nbkp --version`)
- the operating system of each host, and the filesystem, server or cloud
  provider involved, with its version
- how long and how often you have run it, and on roughly how much data
- whether you restored files from the backup, and whether they were intact
- what went wrong, was confusing or was missing from the documentation

Leave out what identifies you or your data: passwords, tokens, host names and
paths from your configuration.

A feature becomes production-ready once such reports, or the maintainer's own
use, show regular runs and a successful restore. The pull request that changes
its level here links to them.

## Rejected Features

What was considered and decided against, so that nobody has to look into it
twice. Ideas that are still open are in the
[high-level priorities](https://github.com/iglootools/nbkp/issues/12), and what
is missing without having been rejected is in the README's
[Known Limitations](../README.md#known-limitations). How nbkp compares with
other backup tools is in [Related Projects](related-projects.md).

| Rejected | Why |
|---|---|
| Support for [MergerFS](https://trapexit.github.io/mergerfs/latest/) pools | A pool with a missing drive still looks complete: [details](#mergerfs) |
| Support for [SnapRAID](https://www.snapraid.it/) | It protects drives that are always there, with files that rarely change: [details](#snapraid) |
| Syncs between two remote servers | One machine holds the credentials and runs the checks: [Non-Goals](../README.md#non-goals) |
| Bidirectional syncs | A backup is a one-way copy: [Known Limitations](../README.md#known-limitations) |
| restic through [resticprofile](https://github.com/creativeprojects/resticprofile) or [autorestic](https://github.com/cupcakearmy/autorestic) | They configure and schedule restic, as nbkp does: [ADR-007](architecture-decision-record.md#adr-007--run-restic-itself-and-not-a-wrapper-around-it) |
| Snapshots with bcachefs or LVM thin | Hard to install for one, hard to read for the other: [ADR-001](architecture-decision-record.md#adr-001--support-btrfs-zfs-reflink-and-hard-link-snapshots-and-leave-out-bcachefs-and-lvm-thin) |
| Snapshots with NILFS2, or APFS's own | A normal user cannot take them, or not of one volume: [what is in the way of each](internals.md#which-snapshots-nbkp-leaves-out) |
| Snapshots with the shadow copies of Windows (VSS) | Only an administrator of Windows can take them, and they cover a whole volume: [details](internals.md#shadow-copies-of-windows) |

### MergerFS

MergerFS shows several drives as one directory. Avoid using such a pool as a
volume:

- **A missing drive goes unnoticed.** Its files disappear from the pool, while
  the [sentinels](#volume-safety) may still be there, on another drive. When the
  pool is a source, rsync then deletes those files from the backup, and only
  older snapshots keep them. When it is a destination, rsync copies them again
  to the drives that are left.
- **The best snapshots do not work through it.** Files cannot be cloned through
  a pool, nor hard-linked from one of its drives to another.
- **nbkp could not mount it.** A volume is mounted from one device UUID, and a
  pool has several.

Instead, make each drive a volume, and split the data between them with one sync
per directory.

### SnapRAID

SnapRAID computes parity over a set of drives, to rebuild one that fails and to
repair files that were silently damaged.

- **A backup graph already has complete copies**, each readable without the
  other drives. A rebuild from parity needs the others.
- **It expects drives that stay together.** nbkp's come and go, and may be
  unlocked only for the time of a run.
- **It is made for large files that rarely change**, and does not keep their
  permissions or owners.

It can still protect the drives of a media server that nbkp backs up. nbkp needs
to know nothing about it.

## Testing and QA

Built-in helpers make it easy to stand up a realistic test environment or
preview all output formats without a real backup config.

- **Demo/Docker environment setup**: Easily create a reproducible test
  environment with volumes, syncs, optional Docker containers (bastion + storage
  with btrfs), and test data
- **Chaos testing**: `chaos start` makes a throwaway drive, in a container or a
  VM, and gives you a config to run nbkp on. `chaos unplug`, `pull-out`, `fill`,
  `relabel`, `clone` and `change-passphrase` each break it in one way,
  `chaos verify` checks that nbkp says so and never backs up to the wrong place,
  and `chaos repair` puts it right. `chaos run` does it all in one go. The drive
  can be encrypted with LUKS or VeraCrypt, with LVM or partitions inside
- **Output rendering demo**: Render all formatting functions with sample data
  for visual QA and documentation examples

## Supported Commands

Look up every command and its options in the [CLI Reference](cli-reference.md),
and follow the worked examples by task in [Usage](./usage.md).
