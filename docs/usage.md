# Usage

For users setting up and running backups who want worked examples by task:
installing, a first config, scheduled runs and the common commands. Look up
every command in the [CLI Reference](cli-reference.md) and every config field in
the [Configuration Reference](config-reference.md); learn the whole setup end to
end in the tutorials, for a [backup hub](tutorials/raspberry-pi-hub.md), for
[photos on MEGA](tutorials/mega.md), or for documents in the cloud, encrypted:
[on Backblaze B2](tutorials/restic-b2.md),
[on kDrive](tutorials/rclone-crypt-kdrive.md) or
[on MEGA](tutorials/restic-mega.md).

Some features are still experimental: before choosing one, look up its level in
[Production Readiness](features.md#production-readiness).

<!-- toc -->
**On this page**

- [Installation](#installation)
- [Quick Start](#quick-start)
- [Commands](#commands)
  - [Scheduled runs](#scheduled-runs)
  - [What needs root](#what-needs-root)
- [Config](#config)
  - [The config files](#the-config-files)
  - [Config File Location](#config-file-location)
  - [Configuration Reference](#configuration-reference)
  - [Example 1: Home NAS backup](#example-1-home-nas-backup)
  - [Example 2: Multi-hop chained backups](#example-2-multi-hop-chained-backups)
  - [Example 3: Encrypted removable drives](#example-3-encrypted-removable-drives)
  - [Example 4: A Raspberry Pi Backup Hub](#example-4-a-raspberry-pi-backup-hub)
  - [Example 5: GitHub, a database and the cloud](#example-5-github-a-database-and-the-cloud)
  - [Example 6: Photos on a second drive and on MEGA](#example-6-photos-on-a-second-drive-and-on-mega)
  - [Example 7: Encrypted documents in the cloud](#example-7-encrypted-documents-in-the-cloud)
- [`sh` — generate a standalone backup shell script](#sh--generate-a-standalone-backup-shell-script)
- [See the backup graph](#see-the-backup-graph)
- [Take in-place snapshots](#take-in-place-snapshots)
  - [Set them up](#set-them-up)
  - [Without a backup](#without-a-backup)
  - [For what a sync brings](#for-what-a-sync-brings)
  - [Prepare a btrfs or ZFS folder](#prepare-a-btrfs-or-zfs-folder)
  - [Take one before a risky change](#take-one-before-a-risky-change)
  - [Get a file back](#get-a-file-back)
  - [Stop taking them](#stop-taking-them)
- [Switch to a stronger engine](#switch-to-a-stronger-engine)
- [Set up credentials](#set-up-credentials)
  - [Store a secret](#store-a-secret)
  - [GitHub](#github)
  - [GitLab](#gitlab)
  - [Forgejo](#forgejo)
  - [SSH keys](#ssh-keys)
  - [Git over HTTPS](#git-over-https)
  - [Cloud storage, with rclone](#cloud-storage-with-rclone)
  - [Encrypted copies, with rclone crypt](#encrypted-copies-with-rclone-crypt)
  - [Encrypted backups, with restic](#encrypted-backups-with-restic)
  - [Encrypted backups, with Borg 2](#encrypted-backups-with-borg-2)
  - [Databases](#databases)
  - [Commands of your own](#commands-of-your-own)
- [Use a service by hand](#use-a-service-by-hand)
- [VeraCrypt volumes](#veracrypt-volumes)
  - [What is not supported](#what-is-not-supported)
- [Create encrypted volumes](#create-encrypted-volumes)
  - [Create a volume yourself](#create-a-volume-yourself)
- [Encrypted folders](#encrypted-folders)
  - [Folders with fscrypt](#folders-with-fscrypt)
  - [Encrypted folders on a Mac](#encrypted-folders-on-a-mac)
- [Mount management with udisks2](#mount-management-with-udisks2)
  - [Prerequisites](#prerequisites)
  - [Describe a drive that is plugged in](#describe-a-drive-that-is-plugged-in)
  - [Check the drives](#check-the-drives)
  - [Create the drives](#create-the-drives)
  - [Fix the labels of a drive](#fix-the-labels-of-a-drive)
  - [Prepare the drives and folders](#prepare-the-drives-and-folders)
  - [Mount-point models: fstab × crypttab](#mount-point-models-fstab--crypttab)
  - [Worked examples](#worked-examples)
  - [exFAT drives](#exfat-drives)
  - [Disk images](#disk-images)
  - [VeraCrypt volumes on Linux](#veracrypt-volumes-on-linux)
  - [Running](#running)
  - [After a run](#after-a-run)
  - [Consequences and gotchas](#consequences-and-gotchas)
- [Mount management on macOS](#mount-management-on-macos)
  - [Create images and volumes](#create-images-and-volumes)
  - [A disk image](#a-disk-image)
  - [An APFS volume](#an-apfs-volume)
  - [VeraCrypt volumes on macOS](#veracrypt-volumes-on-macos)
  - [Set it up](#set-it-up)
  - [What to know](#what-to-know)
<!-- tocstop -->

## Installation

See [Installation instructions](./installation.md)

## Quick Start

1. Create `disks.yaml` and `syncs.yaml` in `~/.config/nbkp` (see
   [Example 1](#example-1-home-nas-backup) and the examples after it below, or
   start from a directory in [config-examples/](config-examples/))

2. Prepare the drives and folders, once you have checked that nbkp shows the
   right ones ([what it does](#prepare-the-drives-and-folders)):

   ```bash
   nbkp init          # only shows what it finds, and what is missing
   nbkp init --all    # gives them an id, and creates what is missing
   ```

   `--all` leaves out what has to be named, such as a volume that only has a
   `path`, and says with which option.

It creates the folders and the snapshot layout too. Only some snapshots need
more, on the host of the volume:

For **btrfs snapshot** destinations, mount the volume with
`user_subvol_rm_allowed`, for pruning to work:

```bash
sudo mount -o remount,user_subvol_rm_allowed /mnt/backups
```

For **ZFS snapshot** destinations, create `staging`, which is a dataset, before
you prepare them:

```bash
sudo zfs create -o mountpoint=/mnt/backups/photos/staging tank/photos-staging
sudo chown <user>:<group> /mnt/backups/photos/staging
sudo zfs allow <user> snapshot,destroy,mount tank/photos-staging
```

`<user>` is the one nbkp runs as, on the host that holds the pool. `zfs allow`
lets it take and delete the snapshots without root, and `mount` is among the
permissions because ZFS deletes no snapshot without it. `destroy` is not limited
to snapshots: it covers the dataset too.

nbkp does not import pools. While a pool is not imported, its sentinels are
missing and its syncs are skipped, as for any absent drive.

3. Verify everything is healthy:

```bash
nbkp preflight check
```

4. Run the backup:

```bash
nbkp run
```

## Commands

See the [CLI Reference](./cli-reference.md) for the full list of commands and
options.

### Scheduled runs

`nbkp run` suits a cron entry or a systemd timer, since inactive syncs are
skipped without failing the run:

```bash
# crontab: every hour
0 * * * * nbkp run -o json >> "$HOME/nbkp-run.log" 2>&1
```

Only one run at a time goes ahead on a machine. A run that starts while another
is still going exits 1 at once, before mounting anything, and the next scheduled
run picks up the work. It prints
`another nbkp command (a run, a mount, a prune, …) is in progress`
(`run-in-progress` under `-o json`).

- **Commands that mount or umount drives, or change what is on them,** take the
  same lock, such as `disks mount`, `snapshots create` and `preflight check`.
  They fail the same way while a run is going, and a run fails while one of them
  is. [The Run Lock](./internals.md#the-run-lock) lists them all.
- **Dry runs and checks that mount no drive** run alongside anything. They mount
  no drive when no mount-managed volume is in scope, or with `--no-mount`.
- **A generated script** shares the same lock where `flock` is installed.

### What needs root

nbkp never runs as root, and never calls `sudo`. What takes root is setup that
you do once, with a script that nbkp writes and you read, then run:

| What | Root | Why |
|---|---|---|
| The script of [`hosts setup-script`](#set-up-a-host-with-a-script) | Yes | It installs packages, and lets the backup user mount the drives |
| The script of [`disks create-script`](#create-the-drives) | Yes | It partitions and formats disks, and creates the directories to mount folders at |
| The script of [`disks fix-script`](#fix-the-labels-of-a-drive) | Yes | It writes to partition tables and LUKS headers |
| The script of [`disks check-script`](#check-the-drives) | Optional | As root it reads the drives themselves. Otherwise, what the system remembers of them |
| [`disks status`, `disks add` and `disks detect`](#describe-a-drive-that-is-plugged-in) | No | They only read what the system knows of each disk |
| [`init`](#prepare-the-drives-and-folders) | No | But only root creates a ZFS dataset, so it leaves that to you |
| `run`, `preflight`, `disks mount` and all the rest | No | polkit lets the backup user mount the drives |

Each script that needs root stops at once without it, before it changes
anything.

## Config

### The config files

- **`disks.yaml` describes your hosts and volumes:** where each one is, and how
  to unlock and mount it. It stands on its own, so the `disks` commands work
  before you write a single sync.
- **`syncs.yaml` says what to back up:** the services, sync endpoints and syncs,
  which refer to the volumes of `disks.yaml` by name.
- **`disks.d/` and `syncs.d/` hold more of each, if you want:** every `.yaml`
  file there adds its entries. Use them to split a long config, or for entries
  that a script generates, so that it never has to edit a file of yours.
- **`nbkp.lock` has the ids of your drives and folders.** The first run
  [writes it](#prepare-the-drives-and-folders). Keep it with the others, and do
  not edit it.

```text
~/.config/nbkp/
  disks.yaml
  disks.d/archive.yaml
  syncs.yaml
  syncs.d/photos.yaml
  nbkp.lock
```

A script that generates such a file should write it under another name first,
such as `photos.yaml.new`, and then rename it: nbkp accepts an empty file, and
would read one that is still being written.

### Config File Location

nbkp looks for `disks.yaml` and `syncs.yaml` in the directory that `--config`
names, then in the XDG and platform config directories. See
[Config File Location](./config-reference.md#config-file-location) for the exact
search order.

### Configuration Reference

See the [Configuration Reference](./config-reference.md) for every field, and
[Domain](./domain.md) for what the entities mean and how they relate.

### Example 1: Home NAS backup

A laptop backs up photos and documents to a NAS, with a USB drive as a second
destination. The NAS can be reached at home and through a public address. The
[NAS tutorial](tutorials/home-nas.md) builds it step by step. See
[config-examples/home-nas-backup/](config-examples/home-nas-backup/).

### Example 2: Multi-hop chained backups

A folder goes through six steps: to a server behind a bastion, across its disks
with several kinds of snapshots, and back. The
[tutorial of the chain](tutorials/multi-hop-chain.md) explains the order of the
steps, and what a failure stops. See
[config-examples/multi-hop-chain/](config-examples/multi-hop-chain/).

### Example 3: Encrypted removable drives

A Linux laptop backs up to external drives, which nbkp unlocks, mounts, and
locks again. The [tutorial of the drives](tutorials/encrypted-drives.md) goes
from a blank drive to getting a photo back. See
[config-examples/encrypted-removable-drives/](config-examples/encrypted-removable-drives/).

For VeraCrypt volumes, on a Mac and on Linux, there is
[another tutorial](tutorials/veracrypt-volumes.md), with
[config-examples/veracrypt-volumes/](config-examples/veracrypt-volumes/).
[Create encrypted volumes](#create-encrypted-volumes) lists the other kinds.

### Example 4: A Raspberry Pi Backup Hub

A multi-volume, multi-snapshot setup, built step by step in the
[Tutorial](tutorials/raspberry-pi-hub.md): a macOS laptop backs up to a
Raspberry Pi hub of LUKS-encrypted btrfs drives that nbkp unlocks and mounts,
with a relay drive that fans the backups out to the hub's other drives.
Encrypted copies go to the cloud too. The tutorial explains each choice along
the way, from labelling the drives to the polkit rule.

Its config is
[config-examples/home-hub/](config-examples/home-hub/).

### Example 5: GitHub, a database and the cloud

A laptop's documents, every GitHub repository of an account and a PostgreSQL
database go to a drive that keeps snapshots, then on to a NAS. The documents go
to the cloud too. The [tutorial](tutorials/services-and-cloud.md) sets up each
account. See [config-examples/backup-graph/](config-examples/backup-graph/).

### Example 6: Photos on a second drive and on MEGA

One folder for each group of people, in one MEGA account or in several, with
snapshots on both drives. The [MEGA tutorial](tutorials/mega.md) builds it step
by step. See [config-examples/photos-to-mega/](config-examples/photos-to-mega/)
for one account, and
[config-examples/photos-to-shared-mega/](config-examples/photos-to-shared-mega/)
for several.

### Example 7: Encrypted documents in the cloud

The documents of a laptop, in the free storage of a provider that cannot read
them. Each has a tutorial that goes from generating the password to getting the
documents back, and starts with the limits of that provider:

| To | With | Keeps | Tutorial | Config |
|---|---|---|---|---|
| Backblaze B2 | restic | older versions | [B2](tutorials/restic-b2.md) | [documents-to-b2/](config-examples/documents-to-b2/) |
| Infomaniak kDrive | rclone `crypt` | one version | [kDrive](tutorials/rclone-crypt-kdrive.md) | [documents-to-kdrive/](config-examples/documents-to-kdrive/) |
| MEGA | restic, through rclone | older versions | [MEGA with restic](tutorials/restic-mega.md) | [documents-to-mega-restic/](config-examples/documents-to-mega-restic/) |
| MEGA | rclone `crypt` and `hasher` | one version | [MEGA with crypt](tutorials/rclone-crypt-mega.md) | [documents-to-mega/](config-examples/documents-to-mega/) |

## `sh` — generate a standalone backup shell script

`nbkp sh` compiles the config into a bash script with every path and option
baked in, for hosts without Python or to review the exact commands before
running them. It handles rsync syncs only
([why](features.md#limitations-of-generated-scripts)), and takes and prunes
their snapshots as `nbkp run` does.

- **Endpoints are resolved once, at generation time.** `--location`,
  `--exclude-location` and `--network` apply then. A sync with a remote volume
  whose SSH endpoints are all at an excluded location is generated as always
  inactive, the way `nbkp run` skips it.
- **Volumes with mount management must be mounted beforehand**
  (`nbkp disks mount`).
- **A volume whose config omits `path` must be mounted before the script is
  generated.** The script cannot discover a mountpoint, so `sh` writes in the
  one each such volume has at that moment. If udisks later mounts the drive
  somewhere else, the script reports that volume's syncs inactive until you
  generate it again.
- **A volume set up with a fixed mountpoint** (an fstab entry plus `path`, see
  [Mount-point models](#mount-point-models-fstab--crypttab)) has no such
  dependency.

```bash
nbkp sh -o backup.sh                    # write an executable script
nbkp sh -o /mnt/usb/backup.sh --relative-dst   # paths relative to the script

./backup.sh                             # run all syncs
./backup.sh --dry-run --progress overall
./backup.sh --strictness ignore-none    # any inactive sync aborts the run
./backup.sh --help                      # the script's options and exit codes
```

The script behaves like `nbkp run`:

- It checks every sync first (sentinels, tools, snapshot layout).
- It only uses the drives and folders that `nbkp.lock` had when it was
  generated. Generate it again when one of them changes, or after a new one got
  its id: `nbkp sh` names the syncs that the script leaves out until then.
- It skips inactive syncs without failing (`--strictness ignore-inactive`, the
  default).
- It aborts on infrastructure errors before syncing anything, under either
  strictness.
- It runs the syncs in dependency order, and cancels syncs downstream of a
  failed or skipped one.
- It logs pruning failures as warnings.
- It opens one SSH connection per host for all its commands, and one more for
  each rsync.
- It takes the lock `nbkp run` holds, so it never runs at the same time as a run
  or another command that mounts drives or modifies destinations. Without
  `flock` (util-linux, missing on stock macOS) it warns and runs unlocked.

Its exit codes are those of `nbkp run`:

| Exit code | When |
|---|---|
| 1 | a sync fails or is cancelled because of a failure, or preflight aborts the run |
| 2 | a usage error (an unknown option or value) |
| 0 | otherwise |

A cancellation caused by an inactive (skipped) upstream sync is no more an error
than that skip, unless `--strictness ignore-none`.

## See the backup graph

`nbkp ordering graph` prints where everything goes, as a tree. For a picture,
make a page and open it in a browser:

```bash
nbkp ordering graph -o html -f backup-graph.html
```

Each card is a volume or the services of one kind. A lock marks a volume that
nbkp unlocks: it does not know about one that you unlock yourself. Each row is a
folder, with the engine of its snapshots and how many it keeps. A clock marks
those [taken in place](#take-in-place-snapshots), and a stack those that a sync
makes.

- **Point at a folder** to see where its data comes from and goes to. Click for
  the details, which also list the other copies of the same data.
- **Play a run** to see the syncs one after the other, in the order nbkp takes
  them. The page does not know how long each one takes.
- **Export it** with SVG, PNG or Print / PDF, or as a video of a whole run with
  Video, which records at the speed chosen next to Play.
- **Table** lists every sync.
- **More than eight services of a kind** are dots. Point at one for its name. A
  hollow one has `enabled: false`.

To make the picture or the video without opening the page:

```bash
nbkp ordering graph -o svg -f backup-graph.svg
nbkp ordering graph -o mp4 -f backup-graph.mp4
```

Both take Chrome, Edge, Brave or Chromium, which nbkp runs without a window, and
are in the light theme. Making a video takes as long as it lasts. `--file` works
with every format, and a video needs it.

The page is one file that works without a network, and cannot send anything. It
holds the names of your volumes, folders, hosts and services, but no path of a
volume, address or secret. Think of that before sharing it.

For another program, `-o json` has the same data, and `-o mermaid` a diagram.

## Take in-place snapshots

nbkp can keep snapshots of a folder on the drive it is on, while the folder
stays as it is. They bring back a file that you deleted by mistake, and give a
backup files that hold still to copy. They do not replace a backup. What each
filesystem can do, and what to know first:
[In-Place Snapshots](features.md#in-place-snapshots).

`nbkp preflight check` says which of your volumes can have them.

### Set them up

1. Add them to the volume, in `disks.yaml`:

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

   This covers every sync endpoint on the volume that has no `snapshots`,
   whether you or a sync write it. To keep the snapshots in a folder of your
   choice, add `directory: backups/snapshots`. To leave a sync endpoint out, set
   `in-place-snapshots: false` on it.

2. For `btrfs` and `zfs`, [prepare the folder](#prepare-a-btrfs-or-zfs-folder).

3. Create the place for them. Until it is there, the syncs that read the folder
   do not run:

   ```bash
   nbkp init --volume photos-drive --dry-run    # shows what is missing
   nbkp init --volume photos-drive              # creates it
   ```

4. Check, then back up. `run` takes the snapshots first:

   ```bash
   nbkp preflight check
   nbkp run
   ```

### Without a backup

A folder needs no sync to have them. Name it as a sync endpoint, in
`syncs.yaml`, then follow the steps above:

```yaml
sync-endpoints:
  photos:
    volume: photos-drive
    subdir: photos
```

`nbkp snapshots create` then takes a snapshot each time you run it, or a timer
does. It deletes the older ones that `retention-rules` does not keep.

### For what a sync brings

A folder that a sync fills, such as mirrors from GitHub, can have either kind of
snapshots:

| | `snapshots` on the sync endpoint | `in-place-snapshots` |
|---|---|---|
| Where a mirror is | `github/latest/project.git` | `github/project.git` |
| Where its versions are | `github/snapshots/` | `.nbkp-snapshots/github/snapshots/` |
| Best when | The folder is only a backup | You also use the folder, or it stands for the original on this drive |

Syncs that copy the folder further read the last complete snapshot with both. To
change from `snapshots` to `in-place-snapshots`, while nbkp does not run:

1. Move the content of `staging/` to where the folder is to be.
2. Move `snapshots/` and `latest` to `<directory>/<subdir>/`, to keep the
   versions you have. With btrfs and ZFS, start afresh instead.
3. Change the config, then run `nbkp init --all`.

### Prepare a btrfs or ZFS folder

**btrfs** takes snapshots of subvolumes only, and of those that belong to you.
The root of a btrfs volume is one: `sudo chown <user>:<group> /mnt/data` is
enough there. To turn a folder into one, while nothing uses it:

```bash
btrfs subvolume create /mnt/data/photos.new
cp -a --reflink=always /mnt/data/photos/. /mnt/data/photos.new/
mv /mnt/data/photos /mnt/data/photos.old
mv /mnt/data/photos.new /mnt/data/photos
```

The files are cloned, so they take no more space. Check that all is there before
you delete `photos.old`. The volume also needs the `user_subvol_rm_allowed`
mount option, as [for a destination](#quick-start).

**ZFS** takes snapshots of datasets. The folder has to be one, and you need the
permissions on it:

```bash
sudo zfs allow <user> snapshot,destroy,mount tank/photos
```

`destroy` lets that user destroy the dataset itself too. When you would rather
not change the folder, set `engine: reflink` on btrfs, with
`suggest-stronger-engine: false` so that `preflight check` does not bring it up
again, and `in-place-snapshots: false` on ZFS.

### Take one before a risky change

```bash
nbkp snapshots create                # every folder that is there
nbkp snapshots create -e photos      # one, by the name of its sync endpoint
nbkp snapshots show                  # what there is
```

With `-e`, the command fails when it cannot take the snapshot, so a script can
stop there. The snapshot counts toward `retention-rules`: later ones remove it
in the end.

### Get a file back

The snapshots of an endpoint are ordinary folders, in
`<directory>/<subdir>/snapshots`. `latest` is the newest. Copy what you need out
of it:

```bash
ls /Volumes/photos/.nbkp-snapshots/photos/snapshots
cp -p /Volumes/photos/.nbkp-snapshots/photos/latest/2024/lake.jpg \
  /Volumes/photos/photos/2024/
```

Copy, never move: a `reflink` snapshot can be written to.

### Stop taking them

Remove `in-place-snapshots` from the config. The syncs then read the folder
again. The snapshots stay on the drive, and nbkp no longer prunes them. Delete
them by hand, `btrfs` ones with `btrfs subvolume delete` and `zfs` ones with
`zfs destroy <dataset>@<name>`. Do the same with the older ones after you change
`directory`.

## Switch to a stronger engine

`preflight check` says when snapshots are taken with a weaker engine than their
filesystem has:

| Filesystem | Now | Better | What it brings |
|---|---|---|---|
| btrfs | `reflink` or `hard-link` | `btrfs` | Instant, read-only. In-place snapshots are then of one moment |
| ZFS, on Linux | `hard-link` | `zfs` | The same |
| XFS with reflinks, APFS | `hard-link` | `reflink` | Editing a file in one snapshot leaves the others as they were |

It never changes the exit code. To keep the engine you have, set
`suggest-stronger-engine: false` beside `engine`.

**Do not only change `engine`** to `btrfs` or `zfs`. Those engines cannot delete
the snapshots of another one, so runs would fail once there is one to prune. Do
this for each sync endpoint, while nbkp does not run, on the machine that has
the volume:

1. Go to the folder that holds `snapshots/` and `latest`. That is the folder of
   the sync endpoint, or `<directory>/<subdir>` for in-place snapshots. Move
   what the old engine made out of the way. Leave out `staging` when there is
   none:

   ```bash
   cd /mnt/backups/photos
   mkdir before-btrfs
   mv snapshots latest staging before-btrfs/
   ```

2. Change `engine` in the config, then let nbkp make what the new one needs. ZFS
   needs [more, as root](#quick-start):

   ```bash
   nbkp init --volume backups
   ```

   For in-place snapshots, the folder itself has to be
   [a subvolume or a dataset](#prepare-a-btrfs-or-zfs-folder) too.

3. For a backup, start from the last version, so that the next sync copies only
   what changed since. On btrfs this takes no more space. On ZFS, leave out
   `--reflink=always`: it takes the space of one copy.

   ```bash
   cp -a --reflink=always before-btrfs/latest/. staging/
   ```

4. Run `nbkp preflight check`, then `nbkp run`.

The older versions stay readable in `before-btrfs/snapshots/`. nbkp neither
lists nor prunes them. Delete `before-btrfs` when you no longer need them.

**From `hard-link` to `reflink`,** nothing has to move, as nbkp prunes both the
same way. Change `engine`, run `nbkp init --all`, and fill `staging/` from
`latest`:

```bash
cp -a --reflink=always latest/. staging/    # on Linux
/bin/cp -cpR latest/. staging/              # on a Mac
```

## Set up credentials

nbkp takes the passwords and tokens it needs from the credential store of your
system: the Keychain on macOS, or the Secret Service on Linux, such as GNOME
Keyring. They are never in the config file, which only names them:

| For | The secret to store | Named by |
|---|---|---|
| An encrypted drive or disk image | Its passphrase | `passphrase-id` of the volume |
| [GitHub](#github), [GitLab](#gitlab), [Forgejo](#forgejo) | A token that lists your repositories | `credential-id` of the service |
| [Git over HTTPS](#git-over-https) | A token that reads the repositories | `credential-id` of the sync |
| [Cloud storage](#cloud-storage-with-rclone) | The password of rclone's own config | `credential-id` of the service |
| [An encrypted copy](#encrypted-copies-with-rclone-crypt) | The same: that config has the password and the salt | `credential-id` of the service |
| [A restic repository](#encrypted-backups-with-restic), or [a Borg one](#encrypted-backups-with-borg-2) | The password that encrypts it | `credential-id` of the service |
| The storage of that repository | Its keys, such as those of a bucket | `credentials` of the service |
| [A database](#databases) | The password of a user that can only read | `credential-id` of the service |
| [A command](#commands-of-your-own) | Whatever the command needs | `credentials` of the sync |

Git over SSH, which forge syncs use too, needs an [SSH key](#ssh-keys) instead.

### Store a secret

1. Install nbkp with its `keyring` extra, and the `keyring` command, which
   [does not come with it](installation.md):

   ```bash
   uv tool install 'nbkp[keyring]'   # [keyring,forge] for forge syncs
   uv tool install keyring
   ```

2. Store each secret under `nbkp` and the id that your config gives it, so
   `credential-id: app-db` is:

   ```bash
   keyring set nbkp app-db   # asks for the secret
   ```

3. Check that nbkp finds them all:

   ```bash
   nbkp credentials keyring-status
   ```

4. Start a first run yourself. The system may ask whether nbkp can read each
   secret, and a scheduled run could not answer. It may ask again after an
   upgrade of nbkp or Python.

To replace a secret, such as a token that expired, run `keyring set` again. To
delete one, run `keyring del nbkp app-db`.

**On a machine without a credential store**, such as a server, choose another
[`credential-provider`](config-reference.md#credentials):

- `command` runs your password manager, with
  `credential-command: ["pass", "show", "nbkp/{id}"]` for example.
- `env` reads an environment variable: `NBKP_PASSPHRASE_APP_DB` for `app-db`.
- `prompt` asks at each run, and at each check, for what the syncs that can run
  need.

**When a sync runs on a remote host**, nbkp sends its secret there only if the
sync has `allow-remote: true`, since whoever controls that host could read it.

### GitHub

The token only has to list your repositories: git reads them with your
[SSH key](#ssh-keys). To create a token that can do nothing else:

1. Open [this form][github-token], which is filled in with the one permission it
   needs, read-only **Metadata**. That gives the names of private repositories,
   not their code.
2. Choose the **Resource owner**: your account, or an organization.
3. Under **Repository access**, choose **All repositories**, or new ones will be
   missed.
4. Generate the token, and store it: `keyring set nbkp github-token`.
5. Run `nbkp run --dry-run`, and look for your private repositories in the list.
   An organization may have to approve the token. Until it does, GitHub lists
   the public ones only, without an error.

[github-token]:
  https://github.com/settings/personal-access-tokens/new?name=nbkp&metadata=read

- **The keyring entry is optional.** Without one, nbkp uses the token that the
  `gh` command would: the one in `GH_TOKEN` or `GITHUB_TOKEN`, or else that of
  the account it is signed in to. `nbkp credentials keyring-status` says which.
  The token of `gh` can usually do much more than list repositories, so prefer
  one of your own for scheduled runs.

- **A token opens the repositories of one owner.** For your account and an
  organization, create two tokens, and use a service and a sync for each.

- **A sync with `protocol: https` needs more**: read-only **Contents** too,
  since git then uses the token to read the code.

- **Avoid classic tokens.** To list private repositories they need the `repo`
  scope, which can also change them.

### GitLab

The token only has to list your projects: git reads them with your
[SSH key](#ssh-keys). Public projects need none: leave out the `credential-id`,
and name the `owners`.

1. Open [this form][gitlab-token], which is filled in with the one scope it
   needs, `read_api`. On a server of your own, it is at the same path.
2. Choose when it expires. GitLab wants a date, a year away at most by default,
   so note when to renew it: preflight says so once it is refused.
3. Generate the token, and store it: `keyring set nbkp gitlab-token`.
4. Run `nbkp run --dry-run`, and look for your private projects in the list.

[gitlab-token]:
https://gitlab.com/-/user_settings/personal_access_tokens?name=nbkp&scopes=read_api

- **The token reads more than names**: `read_api` opens everything that the API
  shows you, such as issues, but changes nothing.
- **A sync with `protocol: https` needs more**: the `read_repository` scope too,
  since git then uses the token to read the code.

### Forgejo

The token only has to list your repositories: git reads them with your
[SSH key](#ssh-keys). Public repositories need none: leave out the
`credential-id`, and name the `owners`.

1. On your server, open **Settings**, then **Applications**. On Codeberg, that
   is [this page](https://codeberg.org/user/settings/applications).
2. Name the token, and give it access to all repositories, public and private.
3. Under the permissions, choose **Read** for **repository** and for **user**,
   and leave the others without access.
4. Generate the token, and store it: `keyring set nbkp forgejo-token`.
5. Run `nbkp run --dry-run`, and look for your private repositories in the list.

- **The token can also read the code**, since Forgejo has one permission for the
  list and the code. It cannot change anything. A sync with `protocol: https`
  needs no more.
- **If SSH is on another port**, as on many servers in a container, give its
  address in the `ssh-url` of the service.

### SSH keys

A key without a passphrase needs no setup. nbkp cannot answer a prompt, so a key
that has one must be in an SSH agent, and each server must be a known host. Sign
in once to accept its key, after comparing it with the one the server publishes:

```bash
ssh -T git@github.com   # must then greet you without asking anything
```

On macOS, the Keychain can hold the passphrase, so that it survives a restart:

1. If the key has no passphrase yet, give it one:

   ```bash
   ssh-keygen -p -f ~/.ssh/id_ed25519
   ```

2. Store the passphrase in the Keychain, with Apple's `ssh-add`:

   ```bash
   /usr/bin/ssh-add --apple-use-keychain ~/.ssh/id_ed25519
   ```

3. Let `ssh` use it, at the end of `~/.ssh/config`:

   ```text
   Host *
     IgnoreUnknown UseKeychain
     UseKeychain yes
     AddKeysToAgent yes
   ```

4. If you back up to a remote host, load the keys into the agent at login, since
   nbkp's own SSH connections read the agent and not the Keychain. Add this to
   `~/.zprofile`, and before `nbkp` in a scheduled job:

   ```bash
   /usr/bin/ssh-add --apple-load-keychain
   ```

**If a server refuses you with `Too many authentication failures`**, the agent
holds many keys, listed by `ssh-add -l`, and most servers hang up after six
wrong ones. Name the right key, with or without a passphrase:

- For a remote host of nbkp, set `key: ~/.ssh/id_ed25519` in its
  [SSH endpoint](config-reference.md#ssh-endpoints): nbkp then offers no other.

- For git, name it under the server's `Host` in `~/.ssh/config`:

  ```text
  Host git.example.com
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
  ```

### Git over HTTPS

A git sync uses the credential helper that git already has, if any. Without one:

1. Create a token that can only read the repositories: **Contents**, read-only,
   for a fine-grained token on GitHub, or the `read_repository` scope on GitLab.
2. Store it: `keyring set nbkp git-example-token`.
3. Name it in the sync: `credential-id: git-example-token`. All the repositories
   of that sync must be on the same server.

### Cloud storage, with rclone

rclone keeps the account's credentials in its own config, and nbkp only the
password that opens it. On the host that holds the sync's endpoint:

1. Set up the remote with `rclone config`, which guides you through each
   provider. If the provider lets you, use a key that opens one bucket or folder
   only.
2. Encrypt rclone's config with `rclone config encryption set`. Before version
   1.69, run `rclone config` and choose `s`.
3. Store the same password for nbkp, on the machine that runs nbkp:
   `keyring set nbkp rclone-config`.

To keep nbkp's remotes apart from yours, give them a file of their own: add
`--config ~/.config/nbkp/rclone.conf` to these `rclone` commands, and
`config-file: ~/.config/nbkp/rclone.conf` to the service.

**When the endpoint is on a remote host**, nbkp can send the file there for each
run, instead of you setting it up on that host:

1. Do the steps above on the machine that runs nbkp, in a file that has only the
   remotes this host needs: `--config ~/.config/nbkp/rclone-nas.conf`.
2. Add `config-file: ~/.config/nbkp/rclone-nas.conf` and
   `send-config-file: true` to the service, and `allow-remote: true` to the
   sync.
3. Run `nbkp preflight check`, which tries the remote from that host.

This does not work with a provider where `rclone config` opens a browser to sign
in, such as Google Drive or Dropbox
([which ones, and why](config-reference.md#which-rclone-configurations-can-be-sent)).
Set those up on the host itself.

The folder that the remote stands for must exist, such as the one that an alias
or a `crypt` remote names. Create it once with `rclone mkdir <remote>:`
([why](config-reference.md#servicesslug--rclone)). Then give the folder of each
sync an id, with `nbkp init --sync <sync>`
([what it asks](#the-folders-on-cloud-storage)).

### Encrypted copies, with rclone crypt

rclone's [`crypt`](https://rclone.org/crypt/) encrypts what it copies to any
other remote, names included. The tutorials for
[kDrive](tutorials/rclone-crypt-kdrive.md) and
[MEGA](tutorials/rclone-crypt-mega.md) set one up step by step. In short, with a
remote `my-drive` that works:

1. Generate a password and a salt, and
   **keep a copy of both outside of this machine**. The files can only be read
   with the two they were encrypted with.

2. Create the folder: `rclone mkdir my-drive:documents`.

3. In `rclone config`, add a remote of type `crypt` with `my-drive:documents` as
   its `remote`, the password as `password`, and the salt as `password2`. They
   are now in rclone's configuration, so
   [encrypt it](#cloud-storage-with-rclone).

4. Give the name of the `crypt` remote to the service, with an empty `path` in
   the sync:

   ```yaml
   services:
     documents-cloud:
       type: rclone
       remote: documents-encrypted # the crypt remote, and not my-drive
       credential-id: rclone-config # the password of rclone's configuration
   syncs:
     documents-to-cloud:
       type: rclone
       source: documents
       destination: documents-cloud
       path: ""
   ```

5. Give the folder its id: `nbkp init --sync <sync>`. With another password
   later on, nbkp no longer finds the id and stops, where rclone would upload
   everything once more.

restic also encrypts, and keeps older versions:
[which one to choose](related-projects.md#rclone-or-restic).

⚠️ **Over a storage that keeps no dates, `crypt` alone is only good for adding
new files.** MEGA through rclone is one. Encrypted files have no checksum to
compare either, so a file that is edited and keeps its size is not uploaded
again. Put a [`hasher`](https://rclone.org/hasher/) remote with `auto_size` on
top, and add `--checksum` to the `options` of the sync, as the
[MEGA tutorial](tutorials/rclone-crypt-mega.md) does. rclone calls `hasher`
experimental. restic has neither the problem nor the need:
[it also goes to MEGA](tutorials/restic-mega.md).

### Encrypted backups, with restic

A restic repository is encrypted with a password that only you have. The
tutorials for [Backblaze B2](tutorials/restic-b2.md) and
[MEGA](tutorials/restic-mega.md) set one up step by step. In short, for one in a
bucket of Backblaze B2, or of any storage with an S3 API:

1. Create a private bucket, and a key that can read and write in it and in no
   other. The name of a bucket is not encrypted.

2. Choose a long password, and **keep a copy of it outside of this machine**,
   such as in a password manager. Without it, nobody can read the backup.

3. Store the three secrets for nbkp:

   ```bash
   keyring set nbkp docs-restic    # the password of the repository
   keyring set nbkp b2-key-id
   keyring set nbkp b2-key
   ```

4. Add the service and the sync:

   ```yaml
   services:
     docs-cloud:
       type: restic
       repository: s3:https://s3.us-west-004.backblazeb2.com/my-bucket/docs
       credential-id: docs-restic
       credentials:
         AWS_ACCESS_KEY_ID: b2-key-id
         AWS_SECRET_ACCESS_KEY: b2-key
   syncs:
     docs-to-cloud:
       type: restic
       source: docs
       destination: docs-cloud
       retention-rules:
         daily: 30
         monthly: 12
   ```

5. Create the repository, once: `nbkp services exec docs-cloud -- restic init`.

6. Run `nbkp preflight check`, which opens it.

The first run records the id of the repository in `nbkp.lock`. nbkp then backs
up to no other one, so an address that leads elsewhere stops the sync. If you
replace the repository, accept the new one with
`nbkp lock --service docs-cloud`.

**With B2, use its S3 API as above**, as restic recommends, rather than an
address that starts with `b2:`. What restic deletes there is only hidden: set
the lifecycle rule of the bucket so that hidden files are deleted after some
days, or they are kept, and paid for, forever. Those days are also how long you
can undo what a stolen key deleted.

**For a storage that restic does not know**, such as Infomaniak kDrive, set up a
remote of rclone, and use `repository: rclone:my-drive:docs`. rclone's usual
configuration then has the account, and its password goes in `credentials`, as
`RCLONE_CONFIG_PASS`. The [MEGA tutorial](tutorials/restic-mega.md) does this.

**For a repository on a volume**, such as a drive, name a sync endpoint of it in
the service, as its `sync-endpoint`, and leave `repository` out. nbkp mounts the
drive, and skips the sync when it is absent. The repository is the directory
`repository` of that endpoint
([example](config-reference.md#a-repository-on-a-volume)). To create the
repository, run `nbkp preflight troubleshoot` with the drive connected. It
prints the commands, which mount the drive first.

### Encrypted backups, with Borg 2

⚠️ **Borg 2 is a beta: do not make this your only backup.** A bug can damage the
repository. The next beta may not read it, and you would then start again from
an empty one. For a backup to rely on,
[use restic](#encrypted-backups-with-restic).

1. Install version 2.0.0b25 or a later one on the host that holds the source. No
   distribution has it. Take the `.tgz` for the system from
   [the release](https://github.com/borgbackup/borg/releases/tag/2.0.0b25): the
   single file works too, but takes seconds to start. For a Debian 13 or Ubuntu
   24.04 server:

   ```bash
   curl -fLO https://github.com/borgbackup/borg/releases/download/2.0.0b25/borg-linux-glibc239-x86_64-gh.tgz
   gh attestation verify borg-linux-glibc239-x86_64-gh.tgz -R borgbackup/borg
   sudo mkdir -p /opt/borg2
   sudo tar -xzf borg-linux-glibc239-x86_64-gh.tgz -C /opt/borg2 --strip-components=1
   sudo ln -s /opt/borg2/borg.exe /usr/local/bin/borg2
   ```

2. Choose a long passphrase, keep a copy of it outside of this machine, and
   store it: `keyring set nbkp docs-borg`.

3. Add the service and the sync. This one keeps its repository on a drive, in
   the directory `repository` of a sync endpoint:

   ```yaml
   services:
     docs-on-drive:
       type: borg
       sync-endpoint: docs-on-usb    # without snapshots
       credential-id: docs-borg
   syncs:
     docs-to-drive:
       type: borg
       program: borg2
       source: docs
       destination: docs-on-drive
       retention-rules:
         daily: 30
         monthly: 12
   ```

   For one that is elsewhere, replace `sync-endpoint` with its address, such as
   `repository: ssh://backup@nas.local//srv/borg/docs`. The server then needs
   Borg 2 too, in the same version, named `borg`. With a single `/` after the
   host, the path starts at the home directory there.

4. With the drive connected, prepare the directory for the repository:
   `nbkp init --sync docs-to-drive`.

5. Create the repository, once: run `nbkp preflight troubleshoot`, which prints
   the command.

6. Run `nbkp preflight check`, which opens the repository.

The first run records the id of the repository in `nbkp.lock`. nbkp then backs
up to no other one. If you replace the repository, accept the new one with
`nbkp lock --service docs-on-drive`.

To look into the repository or restore from it, use `borg2` itself:

```bash
nbkp services exec docs-on-drive -- borg2 repo-list
nbkp services exec docs-on-drive -- borg2 extract aid:1b2725c2 documents/letter.odt
```

`extract` writes below the current directory. Check the repository from time to
time, as nbkp does not: `borg2 check --verify-data`, in the same way.

**Before you install another beta**, read
[its release notes](https://github.com/borgbackup/borg/releases). nbkp takes any
version from 2.0.0b25 on, also one that it was never tested with, and does not
stop you. If it cannot read your repository, give the service a new one and keep
the old one, with the Borg that reads it, for as long as you need it.

**From Borg 1**, create a new repository, and have Borg 2 copy the archives into
it:
[`borg transfer`](https://borgbackup.readthedocs.io/en/master/usage/transfer.html).
nbkp never prunes those, as they lack its tag.

#### A server that refuses to delete

A server that has Borg can let a client add archives and delete none.
[The tutorial](tutorials/borg-server.md) sets it up from start to finish. Create
the repository first, as Borg cannot do it without the right to delete. Then put
this in front of the client's key, in `~/.ssh/authorized_keys` on the server:

```text
command="borg serve --rest --permissions=no-delete",restrict ssh-ed25519 AAAA...
```

Leave `retention-rules` out of the sync, or each run fails when it prunes. Run
`borg prune` and `borg compact` on the server instead, or from a machine you
trust more.

### Databases

Give nbkp a user of its own, which can read everything and change nothing.
SQLite files need none.

**PostgreSQL 14 or later**, on the server:

```bash
sudo -u postgres createuser --pwprompt backup   # asks for a new password
sudo -u postgres psql -c 'GRANT pg_read_all_data TO backup'
```

- If nbkp says `Peer authentication failed`, the server expects a system user
  named `backup`: set `host: localhost` in the service to use the password.
- If your tables have row-level security, the dump fails until you also run
  `ALTER ROLE backup BYPASSRLS`.
- If a database has large objects (`lo_create`), only their owner or a superuser
  can dump them, unless you grant `SELECT` on each.

**MySQL or MariaDB**, in `sudo mysql` or `sudo mariadb` on the server:

```sql
CREATE USER 'backup'@'localhost' IDENTIFIED BY 'a-long-password';
GRANT SELECT, SHOW VIEW, TRIGGER, EVENT ON *.* TO 'backup'@'localhost';
```

- **Grant all four.** Without `TRIGGER`, the dump succeeds and leaves the
  triggers out. `TRIGGER` and `EVENT` also let the user create triggers and
  events: MySQL and MariaDB have no permission that only reads them.
- If the dump runs on another host than the server, put the address of that host
  in place of `localhost`.

Then store the password with `keyring set nbkp app-db`, and run
`nbkp preflight check`, which signs in to the server.

### Commands of your own

A `command` sync gets its secrets as environment variables. Store each one, then
give the name of the variable and the id:

```yaml
credentials:
  DAV_PASSWORD: dav-password # keyring set nbkp dav-password
```

A command that runs on a remote host may need a configuration file that is on
this machine. nbkp sends it a copy for each run, and deletes it afterwards:

```yaml
config-files:
  VDIRSYNCER_CONFIG: ~/.config/vdirsyncer/config # the variable gets the path
allow-remote: true
```

nbkp does not check what is in the file, so send none that holds a secret in
clear
([what to know first](config-reference.md#which-files-a-command-can-be-sent)).

Do not put a secret in `command` itself: it would be in clear in the config
file, and visible to the other users of the host while the command runs.

## Use a service by hand

To look into a backup or restore from it, run the service's own tool with the
setup that nbkp has. `nbkp services env` prints what sets up the terminal, and
`eval` applies it:

```bash
eval "$(nbkp services env my-cloud)"   # in fish: nbkp services env my-cloud | source
rclone lsf my-cloud:
rclone copy my-cloud:documents ~/restored --progress
eval "$(nbkp services env --unset)"    # undo it, or close the terminal
```

From a restic repository:

```bash
nbkp services exec docs-cloud -- restic snapshots
nbkp services exec docs-cloud -- restic restore latest --tag nbkp:docs-to-cloud --target ~/restored
```

⚠️ Only read from the service. What you delete there is deleted from the backup.

To run one command and leave the terminal as it is:

```bash
nbkp services exec my-cloud -- rclone lsf my-cloud:
```

What each kind of service sets:

| Service | Variables | For |
|---|---|---|
| `rclone` | `RCLONE_CONFIG`, `RCLONE_PASSWORD_COMMAND` | `rclone` |
| `restic` | `RESTIC_REPOSITORY`, `RESTIC_PASSWORD`, and those of `credentials` | `restic` |
| `borg` | `BORG_REPO`, `BORG_PASSPHRASE`, and those of `credentials` | `borg` |
| `github` | `GH_HOST`, and `GH_TOKEN` or `GH_ENTERPRISE_TOKEN` | `gh` |
| `gitlab` | `GITLAB_HOST`, `GITLAB_TOKEN` | `glab` |
| `forgejo` | `GITEA_INSTANCE_URL`, `GITEA_TOKEN` | `tea`, the tool of Gitea, which ignores the first without a `credential-id` |
| `postgresql` | `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD` | `psql`, `pg_dump`, `pg_restore` |
| `mysql`, `mariadb` | `MYSQL_PWD` | `mysql`, `mysqldump`, `mariadb`, `mariadb-dump`. nbkp says which options to add for the rest |

- **Only what the config gives is set.** A `github` service without a
  `credential-id` leaves `gh` with its own account, for example.
- **No secret is printed.** rclone asks nbkp for the password each time, so the
  terminal never holds it. The other tools need theirs in a variable, which
  every program started from that terminal can read: prefer `services exec` for
  them.
- **Setting up another service replaces the first.** `--unset` removes the
  variables, and does not bring back values of your own that they replaced.
- **The syntax is that of your login shell.** In another one, add
  `--shell bash`, `zsh` or `fish`.
- **A service that only a remote host uses is refused**, unless it is a forge,
  or a restic or Borg repository that is neither a path nor `rclone:`: the
  rclone configuration is on that host, and the address of a database may mean
  another server here. Run the tool there, over SSH. An rclone service with
  `send-config-file` works here, as its configuration is on this machine.

## VeraCrypt volumes

nbkp opens a [VeraCrypt](https://veracrypt.io) volume on Linux and on macOS, but
not with the same engine.
**The engine depends on the system that holds the volume.** On Linux it is
`udisks`, which mounts every kind of volume there. macOS cannot open these
volumes itself, so there an engine of their own runs VeraCrypt.

| | On a Linux host, local or remote | On the Mac that runs nbkp |
|---|---|---|
| `engine` | `udisks`, with `encryption.type: veracrypt` | `veracrypt` |
| To install | nothing more than for the other drives, but one file to create | VeraCrypt and FUSE-T |
| A volume in a file | yes: `image` | yes: `image` |
| A partition of a drive | yes: `partition-uuid` | no |
| A partition of a disk image | yes: `image` and `partition-uuid` | no |
| Several partitions inside the volume | yes: [`volume-uuid`](#partitions-inside-an-encrypted-volume) | yes: `volume-uuid` |
| The password | `passphrase-id`, in `encryption` | `passphrase-id`, in `mount` |
| The PIM, if any | `pim`, in `encryption` | `pim`, in `mount` |
| How to set it up | [VeraCrypt volumes on Linux](#veracrypt-volumes-on-linux) | [VeraCrypt volumes on macOS](#veracrypt-volumes-on-macos) |

On a Mac that backs up to a Linux server, the volume on the server has
`engine: udisks`.
[config-examples/veracrypt-volumes/](config-examples/veracrypt-volumes/)
has both.

### What is not supported

| Not supported | Where | Why |
|---|---|---|
| A drive encrypted whole, without a partition | Linux | It has no UUID, and nothing tells it from a drive full of random data. Its name, such as `/dev/sdb`, can be another drive's the next time |
| LVM inside a volume | macOS | macOS has no LVM. On Linux, [it is supported](#logical-volumes-lvm) |
| Any drive | macOS | Only root can read a drive there, and nbkp never runs as root |
| The volumes of another Mac | macOS | The engines for macOS only work on the Mac that runs nbkp |
| Argon2id as the hash algorithm | Linux | udisks relies on cryptsetup, and no released version of it knows this algorithm. [Change it to SHA-512](#veracrypt-volumes-on-linux) |
| The build of VeraCrypt for macFUSE | macOS | macFUSE is a kernel extension, which takes a lower security setting. FUSE-T does without |
| Key files | both | nbkp gives a volume one secret, from the credential provider. A key file would be a second one, to keep on the host |
| Hidden volumes | both | Writing to the outer volume can destroy the hidden one, and a config that names a hidden volume gives it away |

Open such a volume yourself before the run, and leave out its `mount` section:
nbkp then backs up to its `path` like to any other directory.

## Create encrypted volumes

nbkp writes the script that creates each of these, from what the config says. It
makes them without encryption too, except for the folders:

| To create | On | `engine` | See |
|---|---|---|---|
| A drive with LUKS or VeraCrypt | Linux | `udisks` | [Create the drives](#create-the-drives) |
| A disk image with LUKS or VeraCrypt | Linux | `udisks` | [Disk images](#disk-images) |
| An encrypted APFS volume on a drive | macOS | `apfs` | [Create images and volumes](#create-images-and-volumes) |
| An encrypted `.dmg` or `.sparsebundle` | macOS | `disk-image` | [Create images and volumes](#create-images-and-volumes) |
| A VeraCrypt volume in a file | macOS | `veracrypt` | [Create images and volumes](#create-images-and-volumes) |
| A folder that gocryptfs encrypts | Linux | `gocryptfs` | [Encrypted folders](#encrypted-folders) |
| A folder that ext4 encrypts | Linux | `fscrypt` | [Folders with fscrypt](#folders-with-fscrypt) |

`disks create-script` writes a script for each host, which creates all that is
new there. [Store each passphrase](#store-a-secret) under the `passphrase-id` of
its volume, for nbkp to unlock it.

**A drive or a folder?** LUKS and VeraCrypt encrypt a whole filesystem, and show
nothing of what is in it. nbkp can take every kind of snapshot there. gocryptfs
and fscrypt encrypt each file by itself, in a folder of a filesystem that you
have already.

### Create a volume yourself

The script is a convenience. nbkp opens any volume of these kinds, whatever
created it: Disk Utility, VeraCrypt, `cryptsetup` or `gocryptfs`, for example.

1. **Create the volume.** To do what the script does, look up its commands in
   [Scripts for drives](./internals.md#scripts-for-drives). Unlike the script,
   these commands do not check first that a disk is blank.

2. **Add it to the config,** as the section in the table above shows. Leave out
   `drive`: that is for a volume to create. For a drive that is plugged in,
   [`disks add`](#describe-a-drive-that-is-plugged-in) does it for you, except
   for one with VeraCrypt.

3. **Store its passphrase,** then check that nbkp opens it:

   ```bash
   keyring set nbkp docs
   nbkp disks mount --volume docs
   nbkp disks umount --volume docs
   ```

What nbkp needs of it:

- **A UUID,** for a volume on a drive, one that shares an image, and any image
  on Linux but a VeraCrypt one. nbkp never finds a drive by its name, such as
  `/dev/sdb`, which can change.
- **A passphrase, and no key file.** With VeraCrypt, some
  [other choices](#what-is-not-supported) do not work either.
- **For an encrypted folder, the user that nbkp connects as.** Create it as that
  user, not as root.

## Encrypted folders

On a Linux host, nbkp opens a folder that
[gocryptfs](https://nuetzlich.net/gocryptfs/) encrypts before a run, and closes
it afterwards. Such a folder needs no drive or partition of its own, and no size
to choose. This example creates one:

1. **Describe the folder** in `disks.yaml`. `encrypted-dir` holds the encrypted
   files, and `path` is where they show decrypted:

   ```yaml
   volumes:
     docs:
       type: remote
       ssh-endpoint: raspberry-pi4-lan
       path: /mnt/docs
       mount:
         engine: gocryptfs
         encrypted-dir: /srv/docs.encrypted
         passphrase-id: docs
   ```

2. **Install gocryptfs** on the host. `nbkp hosts setup` shows how, along with
   the rest that the host needs.

3. **Create the folder** with the script that nbkp writes, which asks for its
   passphrase. It also creates `path`, which takes root:

   ```bash
   nbkp disks create-script --volume docs --copy
   ```

4. **Store the passphrase** for nbkp, then check that it opens:

   ```bash
   keyring set nbkp docs
   nbkp disks mount --volume docs
   nbkp disks umount --volume docs
   ```

[Prepare it](#prepare-the-drives-and-folders) like any other volume.

- **Keep a copy of `gocryptfs.conf`** from the encrypted folder, somewhere else.
  It holds the key, itself encrypted with the passphrase. Without that file, the
  passphrase opens nothing.
- **Only the user nbkp connects as can read `path`,** not even root. Another
  program that needs the files has to run as that user.
- **On Ubuntu, `path` has to be below `/mnt`, `/media` or a home folder.** Its
  AppArmor rules let `fusermount3` mount in few other places, and gocryptfs says
  `Permission denied` there. The encrypted folder can be anywhere.
- **Whoever can read the encrypted folder sees** how many files there are, their
  sizes, dates and folders, but neither their names nor their content.
- **Snapshots are `hard-link` ones.** gocryptfs shows a filesystem of its own,
  without the snapshots of the one below.
- **A folder that holds files already is left alone.** gocryptfs encrypts what
  is written through `path`, so move them there once it is open.
- **When the folder is on a drive that nbkp mounts,** nbkp mounts the drive
  first. Name that volume in `on-volume` if it has no `path`, as for
  [a disk image](#a-disk-image-on-a-drive). To create such a folder, mount the
  drive with `nbkp disks mount`, then write the script.

### Folders with fscrypt

With [fscrypt](https://github.com/google/fscrypt), the filesystem encrypts the
folder itself. There is no second folder, and it is faster than gocryptfs, but
the filesystem has to know how. nbkp creates such folders on ext4, the only one
that it is tested with. The kernel has to know how too, and that of
[WSL2](installation.md#windows-in-wsl2) does not.

The steps are those for gocryptfs, with this in `disks.yaml`. The files are at
`path`, locked or not:

```yaml
volumes:
  docs:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    path: /srv/docs
    mount:
      engine: fscrypt
      passphrase-id: docs
```

`nbkp disks create-script` also writes the settings of fscrypt,
`/etc/fscrypt.conf`, and sets up the filesystem, where they are missing:

- **It turns on the `encrypt` feature of the ext4.** Linux before 4.1 cannot
  mount it anymore, nor GRUB before 2.04 start from it.
- **It lets every user encrypt folders there,** as nbkp is not root. fscrypt
  keeps the keys in `.fscrypt`, at the top of that filesystem. When you set it
  up for root only, the script stops.

What differs from gocryptfs:

- **The keys are in `.fscrypt`,** and not in the folder. Copy that somewhere
  else too: without it, the passphrase opens nothing.
- **While it is unlocked, permissions alone protect it,** as for any folder. It
  belongs to the user nbkp connects as, and root can read it too.
- **Locking it fails while a file in it is open.** What is open stays readable,
  and nbkp reports it. `nbkp disks umount` locks the rest later.
- **Restoring the encrypted files needs the same filesystem.** They cannot be
  copied elsewhere while locked, as those of gocryptfs can.

### Encrypted folders on a Mac

nbkp opens none. fscrypt is for filesystems of Linux. gocryptfs mounts nothing
with FUSE-T, only with macFUSE, and nbkp avoids macFUSE: it is a kernel
extension, which takes a lower security setting and a restart to allow. Use
[an encrypted disk image](#a-disk-image) instead: it grows as it fills up too.

## Mount management with udisks2

nbkp can manage the mount/umount lifecycle of removable drives (encrypted or
not) so that a backup automatically unlocks, mounts, syncs, umounts, and locks
each drive. All of this is driven by
[udisks2](https://www.freedesktop.org/wiki/Software/udisks/) (`udisksctl`),
authorized purely by polkit — there is no `sudo`, no `systemd-cryptsetup`, and
no `systemctl` involved.

This is for Linux hosts, local or remote, which must have udisks2 installed and
running. For a Mac, see [Mount management on macOS](#mount-management-on-macos).

### Prerequisites

Each host needs some setup of its own, once. nbkp works out what from the
config: which packages the volumes and the syncs need, which user connects, and
what that user must be allowed to do. This shows the steps for every Linux host,
to review and copy:

```bash
nbkp hosts setup
```

- **`--host nas` shows one host.** It takes an SSH endpoint of the host, or
  `localhost` for this machine.
- **`--distro debian`, `ubuntu` or `fedora` leaves out the commands of the
  others.** For a distribution that derives from one of these, name that one.
- **`--no-install-apps` leaves out the packages,** for when you install them in
  your own way, and `--no-write-conf` leaves out the configuration.
- **`-o json` prints the polkit rules,** for scripting.

nbkp does not connect to the host for any of this. It takes every remote host
for Linux, as [it supports no other](../README.md#known-limitations). On a NAS
with its own kind of Linux, install what it needs in its own way.

A host where udisks mounts nothing only needs the packages of its syncs, so it
gets only a part of the first step.

> **Without a `syncs.yaml`, only rsync is installed to sync with.** Set the host
> up again once it is written, if its syncs need another tool.

What the steps do:

1. **Install the packages:**
   - udisks2 and polkit, and what some volumes need besides: `udisks2-btrfs` for
     btrfs snapshots, `udisks2-lvm2` for
     [logical volumes](#logical-volumes-lvm), and `python3` for
     [partitions inside an encrypted volume](#partitions-inside-an-encrypted-volume).
     For a btrfs volume without snapshots, install `udisks2-btrfs` yourself, as
     the config does not say what filesystem a volume has.
   - The tools that the syncs of the host run: rsync, git, rclone, restic, the
     clients of the databases, or `btrfs-progs`.
   - nbkp names the programs it knows no package for, for you to install: ZFS,
     which each distribution installs in its own way, and those of
     [your own commands](#commands-of-your-own).
2. **Install the polkit rule.** nbkp runs over SSH or from a cron/timer in an
   *inactive* login session, where udisks would normally demand administrator
   authentication. The rule lets the backup user mount, unlock and lock without
   it. It is the **only** authorization: there is no sudoers file.
   - It is for the user of the SSH endpoint, or for the current user when the
     endpoint names none and for local volumes. `--user HOST=USER` replaces it,
     for each host you name.
   - It allows only what the volumes of the host use: unlocking if one is
     encrypted, fstab entries if one has a `path`, attaching an image if one is
     in an image, and opening logical volumes if one is on LVM.
   - It is not specific to any device, so it covers every volume of the host.
   - It also lets the backup user unmount, lock and detach
     **what another user opened**, on any drive of the host. nbkp only does so
     for a volume of the config, with `umount: always` or `nbkp disks umount`.
     Without these permissions, both would fail on a drive that somebody else
     mounted. If you need neither, remove the actions that end in `-others` from
     the rule.
3. **Let udisks unlock [VeraCrypt volumes](#veracrypt-volumes-on-linux),** if
   the host has any.
4. **Allow the mount option that deleting btrfs snapshots needs,** if a volume
   with such snapshots has no `path`. With a `path`, the option goes in
   [its fstab entry](#mount-point-models-fstab--crypttab).
5. **Start udisks,** now and with the host.

Adding a drive like those the host has needs no new setup. Do it again when the
user changes, when a sync needs a tool that the host lacks, or when you add the
first volume of the host that is encrypted, that has a `path`, or that is a
[disk image](#disk-images), a [logical volume](#logical-volumes-lvm) or a
[VeraCrypt volume](#veracrypt-volumes-on-linux). For
[partitions inside an encrypted volume](#partitions-inside-an-encrypted-volume),
do it again for each such encrypted volume.

#### Set up a host with a script

A script can do all the steps of a host at once, except those that
`--no-install-apps` or `--no-write-conf` leaves out. A host that has not started
yet [needs no script](#set-up-a-raspberry-pi-at-its-first-start).

It has a function for each step, and `main`, at the end, calls them.
**It is safe to run again,** also on a host that is partly set up, or after it
was stopped: it only adds what is missing. Choose how it gets there:

| `nbkp hosts setup-script` | Who can read the script | The host needs |
|---|---|---|
| `--copy` | you | that nbkp can connect to it |
| no option | you | that you can copy a file to it |
| `--clipboard` | you, and the programs on your machine | that you can paste in a terminal there |
| `--upload --encrypt` | whoever has the printed command | `curl` and `openssl` |
| `--upload` | anyone with the address | `curl` |

It takes the options above too.

- **`--copy` copies it over SSH,** and prints the command that runs it:

  ```bash
  nbkp hosts setup-script --host nas --copy
  # ssh -t nas 'sudo sh nbkp-setup.sh'
  ```

  It connects as nbkp does, so as the backup user. If that user may not use
  `sudo`, log in as one that may, and run the file with `sudo sh` from there.

- **Without an option, it is printed,** for you to copy. Read it first:

  ```bash
  nbkp hosts setup-script --host nas > nbkp-setup.sh
  less nbkp-setup.sh
  scp nbkp-setup.sh nas:
  ssh -t nas sudo sh nbkp-setup.sh
  ```

- **`--clipboard` copies it to the clipboard,** for a host that you have a
  terminal on, but that nbkp cannot reach:

  ```bash
  nbkp hosts setup-script --host nas --clipboard
  ```

  Paste it into a file, as the command shows, and not into the shell, which it
  would close. On Linux, this takes a desktop session, and `wl-clipboard`,
  `xclip` or `xsel`.

- **`--upload` prints a command that downloads it,** when copying a file there
  is a hassle:

  ```bash
  nbkp hosts setup-script --host nas --upload
  ```

  This uploads the script to [dpaste.com](https://dpaste.com), and prints the
  command to run on the host. The command checks that what it downloads is what
  nbkp uploaded, then runs it with `sudo`.

  > **The script is public for one day.** Anyone with the address can read it,
  > and it cannot be taken back earlier. It holds the name of the backup user
  > and what that user may do. It names neither the host nor the volumes, and
  > has no passphrase. It holds the UUID of a LUKS container only if there are
  > [partitions inside](#partitions-inside-an-encrypted-volume).

  With `--encrypt`, dpaste.com only gets an encrypted text. The key is in the
  printed command, so keep that command to yourself.

- **Without `--host`,** the terminal shows the script of each host, and `--copy`
  and `--upload` print a command for each. A file and the clipboard need a
  choice, as they can hold the script of one host.

- **The script looks on the host for `apt-get`, then `dnf`,** to install the
  packages. `--distro` chooses for it.

- **It can install [optional tools](#optional-tools) too.**

- **It never removes a package.** When one that it installs conflicts with
  another, such as the MySQL of another vendor, it stops. Install the packages
  yourself, then use `--no-install-apps`.

- **It never replaces the mount options that somebody else configured:** it says
  what to add, and stops.

#### Optional tools

nbkp needs none of these to back up. Both `hosts setup` and `hosts setup-script`
take the options:

| Option | Installs | For |
|---|---|---|
| `--with-drive-tools` | `cryptsetup`, `gdisk`, `btrfs-progs`, `xfsprogs`, `exfatprogs` | [preparing a new drive](tutorials/raspberry-pi-hub.md#b2-create-the-drives): partitioning, encrypting and formatting it, as btrfs or as exFAT to share it with macOS and Windows |
| `--with-console-helpers` | `tmux`, `htop`, `ncdu` | working on the host: keeping a long command alive when SSH disconnects, seeing what runs, finding what fills a drive |

#### Set up a Raspberry Pi at its first start

Ubuntu Server configures itself with [cloud-init](https://cloud-init.io) when a
Raspberry Pi first starts. cloud-init also runs a script of yours, so the Pi can
be ready for nbkp without logging in to it:

1. **Write the card with
   [Raspberry Pi Imager](https://www.raspberrypi.com/software/),** as usual, and
   choose Ubuntu Server. In its settings, give the user of the SSH endpoint in
   your config, allow SSH with your public key, and set up the Wi-Fi if the Pi
   uses it.

2. **Add the setup of nbkp,** before the first start. Put the card back in, and
   write the script to its boot partition, as a file named `vendor-data`:

   ```bash
   nbkp hosts setup-script --host nas --with-drive-tools \
     --with-console-helpers > /Volumes/system-boot/vendor-data
   ```

   The last two options are [optional tools](#optional-tools).

3. **Start the Pi with that card.** It needs the network to install packages,
   which takes a few minutes. This waits for the end, and says whether it
   worked:

   ```bash
   ssh ubuntu@nas cloud-init status --wait --long
   ```

   `ubuntu` is the user of Ubuntu's image. Put in its place the one that you
   gave in Raspberry Pi Imager, if you gave another.

   If it did not, `/var/log/cloud-init-output.log` on the Pi says why. Once that
   is fixed, `nbkp hosts setup-script --copy` does the setup again.

What is left is what is particular to the drives, such as
[encrypting and formatting them](tutorials/raspberry-pi-hub.md#b2-create-the-drives).
With drives that exist already, nothing is:
[the tutorial](tutorials/raspberry-pi-hub.md#part-e--rebuild-the-hub-in-one-go)
rebuilds a hub that way for each new version of Ubuntu.

- **The settings from Raspberry Pi Imager stay as they are.** They are in
  another file, `user-data`. cloud-init reads both.
- **It has no effect on a Pi that already started once,** as cloud-init does
  this only the first time. Use `nbkp hosts setup-script --copy` there.

### Describe a drive that is plugged in

nbkp reads what is plugged into each host, so that you do not have to look for
UUIDs and labels. This machine needs nothing in the config, and another host
only its SSH endpoint in `disks.yaml`:

```bash
nbkp disks status              # the volumes, then the disks that none of them uses
nbkp disks status --host nas   # those of one host

nbkp disks add archive --host nas --disk usb-Example_Portable_2TB_0000000000C3-0:0
nbkp disks add archive --host nas --disk usb-Example_Portable_2TB_0000000000C3-0:0 --write
```

`disks add` prints the volume for you to check. With `--write`, it adds it to
the config in a file of its own, `disks.d/archive.yaml`, and changes no other.
To have it in `disks.yaml` instead, copy what it prints under `volumes` there.
Leave out `--host` when there is only one, this machine included.

- **It describes the drive as it is:** its UUID, whether it is encrypted, its
  filesystem and its labels.
- **For a blank disk, or with `--new`, it describes a drive to create:** it
  chooses a UUID and labels, with LUKS and btrfs unless `--no-encryption` or
  `--filesystem` say otherwise. It erases nothing: that is up to
  [`disks create-script`](#create-the-drives).
- **It does not guess.** It says so when a disk holds several volumes, or
  something it does not know, such as a VeraCrypt volume.

A drive that is plugged into the Mac that runs nbkp is added by the name that
`disks status` shows. That name can change the next time you plug it in, and the
config has the UUID of the volume instead:

```bash
nbkp disks add ssd --host localhost --disk /dev/disk5 --write
```

- **It takes a drive with one APFS volume,** encrypted or not.
- **For a blank disk, or with `--new`, it describes a volume to create,**
  encrypted unless you add `--no-encryption`. macOS chooses its UUID when
  [`disks create-script`](#create-images-and-volumes) creates it.

For a volume of a Linux host that is in the config already, `disks detect` reads
what is left out there: the disk and the labels of a drive with a `device-uuid`,
or the UUID of one that you described by its disk or its labels.

```bash
nbkp disks detect          # shows what it found
nbkp disks detect --write  # adds it to the config
```

With `--write`, it changes the file that defines each volume, `disks.yaml` or
one of `disks.d/`, and says what it added to which. A script that generates such
a file should give the UUID and the labels itself, or it drops them the next
time.

- **exFAT without encryption** gets a `partition-uuid`. When the drive has no
  partitions, it gets [a short `device-uuid`](#exfat-drives) instead.
- **The filesystem of an encrypted drive** only shows while it is unlocked: run
  `nbkp disks mount` first.
- **All of `drive` is optional** for a drive that exists. nbkp finds it by its
  UUID, and `disks check` compares what you give.
- **Until a volume has its UUID,** it counts as not set up, and its syncs are
  skipped.

Neither ever changes a drive.
[How nbkp names a drive](./internals.md#how-nbkp-names-a-drive) says what they
run.

### Check the drives

Describe a drive in the config, and nbkp tells you when the drive is something
else: a wrong label, a drive that was swapped or formatted again, or a clone
that is attached together with its original.

```yaml
volumes:
  seagate8tb:
    type: remote
    ssh-endpoint: nas
    mount:
      engine: udisks
      device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
      encryption:
        type: luks
        passphrase-id: seagate8tb
      drive:
        disk: /dev/disk/by-id/usb-Seagate_Expansion_NAA1234-0:0
        partition-label: seagate8tb
        encryption-label: seagate8tb-luks
        filesystem: btrfs
        filesystem-label: seagate8tb
```

Every field of `drive` is optional, and each one is an extra safety. Before each
backup, and before `nbkp init` writes anything, nbkp checks all that you give,
and always the UUID and whether the drive is encrypted. It writes nothing to a
drive that differs. To check them yourself:

```bash
nbkp disks check                 # every drive and disk image
nbkp disks check -v seagate8tb   # one of them
```

```text
nas:seagate8tb
  ✓ device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
  ✓ disk: /dev/disk/by-id/usb-Seagate_Expansion_NAA1234-0:0
  ✗ partition-label: expected seagate8tb, found backup
  ✓ encryption: luks
  ✓ encryption-label: seagate8tb-luks
  — filesystem: btrfs (not checked: the volume is locked)
  — filesystem-label: seagate8tb (not checked: the volume is locked)
```

- **It changes nothing and needs no sudo.** It never unlocks a drive either. To
  check the filesystem of an encrypted one, run `nbkp disks mount` first.

- **A mismatch exits with code 1.** A drive or a host that is not there does
  not: nothing says that the config is wrong.

- **A disk image is checked while it is attached,** and takes a `drive` too,
  with everything but `disk`.

- **On a Mac,** nbkp checks the UUID of the volume and, when the config names a
  passphrase, that the image or the volume really is encrypted. macOS attaches
  one that isn't without a word.

For a second opinion on the Linux hosts, `nbkp disks check-script` prints a
shell script that makes the same checks with `lsblk` and `blkid`, without nbkp.
It does not look at the drives itself, and takes `--copy` and `--clipboard` too:

```bash
nbkp disks check-script | ssh nas sh
```

With sudo, the script reads the drives themselves rather than what the system
remembers of them.

### Create the drives

`disks create-script` partitions, encrypts and formats the new drives that the
config describes. It never does it itself: it [takes root](#what-needs-root),
and **erases the disks**, so it writes a script for you to read and run.

```bash
nbkp disks create-script              # prints the script, and what it would do
nbkp disks create-script --copy       # copies it to each host, and prints how to run it
nbkp disks create-script --clipboard  # copies it to the clipboard, and prints how to paste it
```

It creates [disk images](#disk-images) and
[encrypted folders](#encrypted-folders) too. On the Mac that runs nbkp, it
creates [images and APFS volumes](#create-images-and-volumes), without `sudo`.

[`disks add --new`](#describe-a-drive-that-is-plugged-in) describes a drive to
create. By hand, it takes the `disk` and the `filesystem` under `drive`, and a
UUID that you choose with `uuidgen | tr A-Z a-z`, as `device-uuid`.
[exFAT without encryption](#exfat-drives) takes another one.

- **It makes the drive that the config describes,** on the `disk` that it names,
  with its UUID, its labels and its filesystem. These are what nbkp
  [checks](#check-the-drives) before each backup from then on.
- **It makes one partition for each volume,** encrypted with LUKS, with
  VeraCrypt or not at all, with btrfs, ext4, xfs or exFAT. Volumes that name the
  same encrypted one share its partition, as
  [logical volumes](#logical-volumes-lvm) or as
  [partitions inside it](#partitions-inside-an-encrypted-volume).
- **The script is safe to run again.** It leaves alone a drive that is there
  already, so you can add one to the config and run it again. A drive that it
  was stopped in the middle of, by you or by a power cut, is started over.
- **It refuses a disk that is not blank,** or in use. To erase one that holds
  something, name all its volumes: `--destroy-data seagate8tb`.
- **The script asks again, for each disk,** and for the passphrase, which nbkp
  never sees.

The host needs the tools of `nbkp hosts setup-script --with-drive-tools` and,
for a VeraCrypt volume,
[VeraCrypt itself](https://veracrypt.io).

#### Several volumes on a disk

Give each volume the same `disk`, and a `size` to all but one, which takes the
rest:

```yaml
volumes:
  photos:
    type: remote
    ssh-endpoint: nas
    mount:
      engine: udisks
      device-uuid: 4c1b3f0e-6f0f-4a53-9a83-0d5a7a5f1c11
      drive:
        disk: /dev/disk/by-id/usb-Seagate_Expansion_NAA1234-0:0
        filesystem: ext4
        size: 500GiB
  documents:
    type: remote
    ssh-endpoint: nas
    mount:
      engine: udisks
      device-uuid: 9d0a6c52-1c39-4b0e-8f5c-5b2f5e0f7a22
      encryption:
        type: luks
        passphrase-id: documents
      drive:
        disk: /dev/disk/by-id/usb-Seagate_Expansion_NAA1234-0:0
        filesystem: btrfs
```

The script makes all the volumes of a disk at once. It does not add one to a
disk that holds others already: create that one yourself, and let `disks check`
check it.

### Fix the labels of a drive

`disks fix-script` gives a drive the labels that the config says it has, with a
script as well. It touches no data, and keeps a copy of each partition table and
LUKS header that it changes:

```bash
nbkp disks fix-script         # prints the script, and what it would change
nbkp disks fix-script --copy  # copies it to each host, and prints how to run it
```

The script is safe to run again: it only changes the labels that differ.

Run it as root, with `sudo`: it writes to the partition table and to the
headers. Mount an encrypted drive first, as the label of its filesystem is
inside. Anything else that differs is not a label: either the config or the
drive is the wrong one, and only you can tell which.

### Prepare the drives and folders

nbkp only uses the drives and folders that you said are the right ones:

- **`nbkp init` gives each one an id,** in a small file, its
  [sentinel](domain.md#sentinels-presence-is-proven). It also creates the
  folders and the snapshot layout that the syncs need.
- **The next run records the ids** in
  [`nbkp.lock`](domain.md#what-nbkp-has-seen-nbkplock), beside the config, with
  what each destination is a copy of. `nbkp lock` does so without a backup. From
  then on, a sync does not run with another drive or folder.

```bash
nbkp init                          # mounts the drives, and only shows what it finds
nbkp init --volume usb             # a drive, and the folders that syncs use on it
nbkp init --sync photos-to-usb     # a sync, with its source and destination
nbkp init --all                    # all that has no id yet
nbkp lock                          # records what is new, as the next run does
```

Run `init` without an option first, and check that each drive and folder is the
right one: a sync deletes what its source does not have. It shows what you can
recognize a drive by:

```text
usb
    on /dev/sdb (Example T7, 2 TB)
    btrfs, encrypted, label usb, UUID 0b4f3a5e-5b1f-4a52-9c0e-0f6a7f0f5c11
    mounted at /mnt/usb, 1.2 TB free of 2 TB
    has the folders documents, photos
```

With `--dry-run`, the other options show what they would do.

- **A drive can get its id before any sync uses it,** and without a
  `syncs.yaml`.
- **It writes only on the right drive.** With a `mount`, the volume has to be
  the drive that the config describes. nbkp looks at all of it first, and writes
  nothing to it when something is not as expected. It checks again right before
  it writes, so a drive that is pulled out meanwhile does not fill the disk
  below it.
- **It never creates a folder to back up,** nor marks an empty one, except where
  another sync is about to fill it.
- **It never changes nor deletes your files,** and never replaces an id. So run
  it again after adding a sync.
- **A drive that is away is skipped.** Run `init` again once it is plugged in.
  The lock keeps what it has of a drive that is away.
- **Keep `nbkp.lock` with the config,** also in its repository.

#### What has to be named

`--all` is for what nbkp can be sure of. It leaves out the rest, and says what
to add:

| What is there | What gives it an id |
|---|---|
| a volume with a `path` only, as nothing says which drive it is | `--volume` |
| the same, on the disk of the system. nbkp cannot tell it from a drive that is not mounted | `--volume laptop --allow-system-disk laptop` |
| a destination that has files already, which the next run may delete | its sync, with `--sync`, or `--allow-existing-files` for all of them |
| a drive or a folder without an id, and the lock has one for it: it is another one, or its sentinel was deleted | its name, with `--volume`, or for a folder also `--sync` |
| a sentinel that nbkp does not understand | the same |

To name a drive says nothing of the files on it. So a destination that has files
needs the name of its sync, or `--allow-existing-files`, also with `--volume`.
`nbkp run --dry-run` shows what a run would delete there, once the folder has
its id.

Once a volume has its id, `--all` is enough for what you add to it.

#### When something conflicts with the lock

`nbkp run` and `nbkp lock` add what is new to the lock, and leave the rest as it
is. When something differs, they say so and exit with code 1. The syncs that use
it do not run, and the others do. A dry run goes on with a warning, to show what
the syncs would do:

| What is there | What to do |
|---|---|
| a drive, a folder or a repository with another id than in the lock | Mount the right drive, or correct the config. If it is meant, `nbkp lock --volume <volume>` or `--sync <sync>` |
| a database, a forge or a read-only cloud folder at another address than in the lock | Correct the config. If it moved and has the same data, `nbkp lock --service <service>`. If it is another one, give it another name |
| a destination that would become the copy of something else | Correct the config. If it is meant, `nbkp lock --sync <sync>` |
| a copy that would go back over what it is a copy of | Correct the config: the two ends of the sync may be swapped. To restore it, `nbkp lock --sync <sync>`. Accept the usual direction in the same way afterwards |
| a drive or a folder without an id | [`nbkp init`](#what-has-to-be-named) |
| another volume or folder of the config, by its id | Correct the config, as two paths may be swapped. If it is a copy of the other one, delete its `.nbkp-*` files. No option accepts it |

For example, to replace a broken drive by a new one, under the same name:

```bash
nbkp init --volume usb     # the lock has an id for it, and the new drive none
nbkp lock --volume usb     # usb is that drive from now on
```

When the drive that was replaced had the originals, its copies would be made to
match the new one. Put the files back on it first, then accept each of the
copies too, with `nbkp lock --sync <sync>`.

#### When you rename or remove something

The lock has nothing that the config does not have. So after you rename or
remove a volume, a sync endpoint or a service, `nbkp run`,
`nbkp preflight check` and `nbkp lock` stop, until you remove what is left over:

```bash
nbkp lock --prune --dry-run    # shows what is not in the config any more
nbkp lock --prune              # removes it, and needs no drive
```

The next run adds the new name. A folder keeps its id when it is renamed in the
config. Renaming a sync changes nothing in the lock.

A database, a forge and a git server hold no id, so a new name or host is a new
source. Accept it for each of its syncs, with `nbkp lock --sync <sync>`.

⚠️ **`nbkp lock --reset` starts from an empty lock,** and is for exceptional
cases, such as a lock that is for another config. It also forgets the drives
that are away, so nbkp does not notice when another one comes back in their
place. `--reset --dry-run` shows what it would forget.

#### The folders on cloud storage

An rclone sync only uses a cloud folder that has an id too, in a `.nbkp-dst` for
one that it writes to, and a `.nbkp-src` for one that it copies from
([why](domain.md#the-folder-of-a-sync-on-a-service)). `nbkp init` gives it, and
without an option, shows what each folder has:

| The folder | What gives it an id |
|---|---|
| is new or empty, and a sync writes to it | `--all`, or `--sync <sync>` |
| has files, and a sync writes to it | `--sync <sync>`, once you know that it is the right one, or `--allow-existing-files` for all of them |
| has files, and is only copied from | `--all`, or `--sync <sync>` |
| is empty or missing, and is only copied from | nothing: correct the `path` |
| has no id, and the lock has one | `--sync <sync>`, once you know that it is the right one |
| has a sentinel that nbkp does not understand | `--sync <sync>` |
| has names that rclone cannot decrypt, as with a wrong password | `--sync <sync>`, once you know that the password is right |
| is also that of another sync, which [cannot share it](domain.md#two-syncs-in-one-folder) | nothing: correct the `path` of one |

`nbkp run --dry-run` shows what the sync would delete there:

```bash
nbkp init                                 # what is in each folder
nbkp run --dry-run -s photos-to-cloud     # what a run would change there
nbkp init --sync photos-to-cloud
```

The lock has each folder under its service and its `path`. After you change a
`path`, `nbkp lock --prune` removes the former one.

**To copy from a folder that you cannot write to,** such as one that somebody
shared with you, add `read-only: true` to the service. nbkp then writes no id
there, and knows the folder by its address. It refuses a config where a sync
writes to that service.

### Mount-point models: fstab × crypttab

For an encrypted volume, two independent and optional system files influence
where and how it is mounted:

- **crypttab** controls the *name* of the unlocked device mapper — but so does
  the LUKS2 header label:
  - With neither, udisks names the unlocked device
    `/dev/mapper/luks-<luks-uuid>`.
  - With a labelled LUKS2 header, it uses the label
    (`/dev/mapper/seagate8tb-luks`).
  - With a crypttab entry (`name UUID=<luks-uuid> none luks,noauto`), it honors
    the custom name.

  nbkp **discovers** the actual name at runtime (via `lsblk`), so both work
  transparently — a crypttab entry is never required.

- **fstab** controls the *mount point*. With an fstab entry mapping the device
  to a fixed path, udisks mounts the volume there. Without one, udisks mounts at
  `/run/media/<user>/<label>`.

This gives four valid combinations:

| crypttab | fstab | unlocked device | mount point | nbkp `path` |
|---|---|---|---|---|
| none | none | `/dev/mapper/luks-<uuid>` | `/run/media/<user>/<label>` (discovered) | omit |
| none | yes | `/dev/mapper/luks-<uuid>` | declared path | set |
| `name=X` | none | `/dev/mapper/X` | `/run/media/<user>/<label>` (discovered) | omit |
| `name=X` | yes | `/dev/mapper/X` | declared path | set |

Set `volume.path` **when and only when** there is an fstab entry mapping the
device to a fixed path. Otherwise omit it and let nbkp discover the `/run/media`
mountpoint.

**Consistency rule:** when both files exist, the fstab device must reference the
mapper's *actual* name. That name is, in order of precedence:

1. the crypttab `name`, if there is one;
2. else the LUKS2 header label, if the header has one;
3. else `luks-<uuid>`.

Check with `lsblk` on an unlocked container rather than assuming.

For unencrypted volumes crypttab is N/A — only the fstab dimension applies.

### Worked examples

**Encrypted, Option A — fixed path via fstab.** Set `path` in the config and add
an fstab entry. No crypttab needed — but the fstab device must match whatever
udisks actually names the mapper (`luks-<uuid>` for an unlabelled LUKS2 header,
the label otherwise):

```yaml
# disks.yaml
volumes:
  seagate8tb:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    path: /mnt/seagate8tb
    mount:
      engine: udisks
      device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
      encryption:
        type: luks
        passphrase-id: seagate8tb
```

```text
# /etc/fstab on the Pi
/dev/mapper/luks-5941f273-f73c-44c5-a3ef-fae7248db1b6  /mnt/seagate8tb  ext4  noauto,nofail,x-udisks-auth  0 0
```

udisks unlocks the container, mounts it at `/mnt/seagate8tb`, and preflight
verifies the fstab entry maps the device to that path (a mismatch yields
`no fstab entry maps the device to the configured path`, or
`fstab-mountpoint-mismatch` in JSON output).

> To keep a friendly device name like `/dev/mapper/seagate8tb`, add an optional
> crypttab entry `seagate8tb UUID=5941f273-... none luks,noauto` and point the
> fstab device at `/dev/mapper/seagate8tb` instead.

**Encrypted, Option B — discovered path via `/run/media`.** Omit `path` (and add
no fstab entry). udisks mounts at `/run/media/<ssh-user>/<label>`, which nbkp
discovers at runtime:

```yaml
# disks.yaml
volumes:
  seagate8tb:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
      encryption:
        type: luks
        passphrase-id: seagate8tb
```

This requires zero system configuration beyond the polkit rule. Sentinels, rsync
paths, and snapshot directories all use the discovered mountpoint for the run.

**Unencrypted volume.** Provide only the filesystem UUID. With an fstab entry,
set `path`; without one, omit it for the discovered mountpoint:

```yaml
volumes:
  usb-plain:
    type: local
    path: /mnt/usb-plain          # backed by an fstab entry; omit for /run/media
    mount:
      engine: udisks
      device-uuid: 8a3b2c1d-1111-2222-3333-444455556666
```

```text
# /etc/fstab (only needed when `path` is set)
UUID=8a3b2c1d-1111-2222-3333-444455556666  /mnt/usb-plain  ext4  noauto,nofail  0 0
```

### exFAT drives

exFAT has a short ID, such as `1234-ABCD`, in place of a full UUID. Without
encryption, give it as `device-uuid`, along with `filesystem: exfat`:

```yaml
# disks.yaml
volumes:
  stick:
    type: local
    mount:
      engine: udisks
      device-uuid: 1234-ABCD
      drive:
        filesystem: exfat
```

`lsblk -o NAME,FSTYPE,UUID,PARTUUID` prints the ID as `UUID`.
[`disks detect` and `disks add`](#describe-a-drive-that-is-plugged-in) find it
too.

- **nbkp refuses a short ID without `filesystem: exfat`.** Every other
  filesystem that it creates has a full UUID, and a short one is then a mistake.
- **A drive can be found by its `partition-uuid` instead,** the `PARTUUID` that
  `lsblk` prints. Two drives are less likely to share it, and it stays the same
  when you format the partition again, so `disks detect` and `disks add` choose
  it when there is one. A drive formatted without a partition table has none,
  and a disk image takes only the short ID.
- **For a new drive or a disk image, choose the ID yourself:** any 8 hexadecimal
  digits that no other drive of the host has.
  [`disks create-script`](#create-the-drives) gives it to the filesystem.
- **An encrypted volume is found by what encrypts it,** whatever filesystem is
  inside. With LUKS, `device-uuid` is the full UUID of the container.

### Disk images

A volume can also be in a file that holds a filesystem, encrypted or not. Give
its path as `image`, and nbkp attaches it before the run and detaches it
afterwards. This example creates an encrypted one:

1. **Describe the image** in `disks.yaml`. Choose its UUID, with
   `uuidgen | tr A-Z a-z`:

   ```yaml
   volumes:
     docs:
       type: remote
       ssh-endpoint: raspberry-pi4-lan
       mount:
         engine: udisks
         image: /srv/images/docs.img
         device-uuid: a1862f30-605e-4e91-b252-64ea7076eb86
         encryption:
           type: luks
           passphrase-id: docs
         drive:
           size: 100GiB
           filesystem: ext4
           filesystem-label: docs
   ```

2. **Create it** with the script of [`disks create-script`](#create-the-drives),
   which asks for the passphrase:

   ```bash
   nbkp disks create-script --volume docs --copy
   ssh -t testuser@raspberry-pi4 'sudo sh nbkp-create-drives.sh'
   ```

3. **Install the polkit rule again,** as in [Prerequisites](#prerequisites). The
   rule for a host without an image does not allow attaching one.

4. **Give it its id.** nbkp mounts it for that, and creates its sentinel. udisks
   names the directory after the `filesystem-label`:

   ```bash
   nbkp init --volume docs
   ```

What changes from one kind of image to another:

| Kind | Under `mount` |
|---|---|
| encrypted with LUKS | as above |
| encrypted with VeraCrypt | `encryption` with `type: veracrypt`, and no `device-uuid` |
| not encrypted | no `encryption`. The filesystem is btrfs, ext4 or xfs |
| [several partitions](#several-partitions) | one volume for each, with the same `image` |
| [LVM](#logical-volumes-lvm), encrypted or not | one volume for each logical volume, with the same `image` |
| [partitions inside an encrypted volume](#partitions-inside-an-encrypted-volume) | one volume for each, with the same `image` |

What to know about the script:

- **Each volume needs a `size`.** An image has no size of its own to take the
  rest of. The file is slightly larger than its volumes when it holds several.
- **It reserves no space:** the image grows as it fills up. If the disk that
  holds it is then full, writing to the volume fails. To reserve all of it now,
  run `fallocate -l <size of the file> <image>` once it is created.
- **The image belongs to the user nbkp runs as** on the host, who has to be able
  to write to it.
- **It never replaces a file.** To start again, delete the image yourself.
- **The folder has to exist,** and the drive it is on has to be mounted.

What to know about images:

- **`image` is an absolute path** on the host of the volume. `~` is refused.
- **Never attach a copy at the same time.** A copy has the same UUID, so nothing
  tells the two apart. nbkp mounts nothing when that UUID is on another device
  than the image, and preflight says so.
- **An image can be [on a drive that nbkp mounts](#a-disk-image-on-a-drive).**
- **An image you attached yourself stays attached,** unless the volume says
  `umount: always`.

#### A disk image on a drive

An image can be on a drive that comes and goes, on Linux and on macOS. While the
drive is not there, the image is not either: nbkp skips the syncs of its volume,
as it does those of the drive.

When nbkp mounts the drive too, it mounts it before the image, and unmounts it
after. So it does for an image inside another image, at any depth. There is
nothing to declare:

```yaml
volumes:
  docs:
    type: local
    mount:
      engine: udisks
      image: /mnt/usb/docs.img
      device-uuid: a1862f30-605e-4e91-b252-64ea7076eb86
  usb:
    type: local
    path: /mnt/usb
    mount:
      engine: udisks
      device-uuid: 8a3b2c1d-1111-2222-3333-444455556666
```

- **The order of the volumes in the config means nothing.** nbkp may mount them
  in any order, or several at once, as long as an image comes after its drive.
- **It tells what an image is on from its path,** when that volume has a `path`.
  Without one, nbkp finds out while mounting: the image waits until its file is
  there.
- **`disks umount --volume usb` first unmounts the images on the drive.**
- **`disks mount --volume docs` mounts that volume alone.** When its image is
  missing, nbkp names what to mount first. With `--mount-deps`, it mounts all
  that the image is on, down to the drive.
- **`on-volume` names what the image is on,** next to `image`: `on-volume: usb`.
  You need it only when that volume has no `path`, for `--mount-deps` and
  `nbkp snapshots create` to know what to mount before anything is.
- **Unmount before you unplug the drive.** If you pulled it out while the image
  was attached, run `nbkp disks umount --volume docs`, which closes what is left
  of it. At the end of a run, nbkp does so itself. Until then it refuses to
  mount the volume, also with the drive plugged in again: what was open cannot
  be relied on. On Linux, it can in rare cases not tell whether a VeraCrypt
  volume is the one of the config: it then prints the commands that close it.
- **An image that is gone from its drive is an error,** when nbkp mounted that
  drive: plugging something in would not help. When something else mounts it,
  nbkp cannot tell the two apart, and only skips the syncs.
  `nbkp preflight troubleshoot` then says which filesystem is mounted there, if
  any.
- **A folder that nbkp may not search is an error,** as nobody can then tell
  whether the image is there.

#### Several partitions

A drive or an image can have several partitions, each encrypted or not. Add one
volume for each, with the UUID of what that partition holds. In an image, they
all name the same `image`:

```yaml
volumes:
  docs:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      image: /srv/images/drive.img
      device-uuid: a1862f30-605e-4e91-b252-64ea7076eb86
      encryption:
        type: luks
        passphrase-id: docs
  photos:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      image: /srv/images/drive.img
      device-uuid: 8a3b2c1d-1111-2222-3333-444455556666
```

To read the UUIDs in an image, attach it, then detach it again:

```bash
udisksctl loop-setup --file /srv/images/drive.img
# Mapped file /srv/images/drive.img as /dev/loop0.
lsblk -o NAME,FSTYPE,LABEL,UUID,PARTUUID /dev/loop0
udisksctl loop-delete -b /dev/loop0
```

- **nbkp attaches the image once,** and detaches it after the last of its
  volumes. It stays attached while something else in it is mounted or unlocked,
  also when you opened that yourself.
- **Encrypt each partition on its own when you can.** nbkp also opens
  [partitions inside an encrypted volume](#partitions-inside-an-encrypted-volume),
  but that takes more setup on the host.

#### Partitions inside an encrypted volume

A LUKS container or a VeraCrypt volume can hold partitions of its own. Add one
volume for each, with the UUID of its filesystem as `volume-uuid`. They all name
the same encrypted volume:

```yaml
volumes:
  docs:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      device-uuid: a1862f30-605e-4e91-b252-64ea7076eb86
      encryption:
        type: luks
        passphrase-id: backups
      volume-uuid: 8a3b2c1d-1111-2222-3333-444455556666
  photos:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      device-uuid: a1862f30-605e-4e91-b252-64ea7076eb86
      encryption:
        type: luks
        passphrase-id: backups
      volume-uuid: 9b4c3d2e-1111-2222-3333-444455556666
```

Run the setup of the host again for each such encrypted volume:
[Prerequisites](#prerequisites). It installs Python if the host has none, and
lets the backup user open this encrypted volume once it is unlocked. The rule
holds the UUID of the LUKS container, so another one needs the setup again.

To read the UUIDs, open the encrypted volume as root:

```bash
sudo cryptsetup open /dev/disk/by-uuid/<luks-uuid> inner
# For a VeraCrypt volume: sudo cryptsetup open --type tcrypt --veracrypt <device> inner
sudo losetup --find --show --partscan \
  --sector-size "$(sudo blockdev --getss /dev/mapper/inner)" /dev/mapper/inner
# /dev/loop0
lsblk -o NAME,FSTYPE,LABEL,UUID /dev/loop0
sudo losetup --detach /dev/loop0
sudo cryptsetup close inner
```

- **nbkp opens the encrypted volume once,** and locks it after the last of its
  volumes. It stays unlocked while another partition in it is mounted.
- **A container with sectors of 4096 bytes needs udisks 2.11 or later** on the
  host. LUKS often uses them on recent drives: `lsblk -o NAME,LOG-SEC` shows the
  size, once unlocked.
- **A partition inside that is encrypted too is not supported.**

#### Logical volumes (LVM)

An encrypted volume or a disk image can hold several volumes when it holds LVM.
Add one volume for each logical volume. They all name the same container:

```yaml
volumes:
  docs:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      device-uuid: a1862f30-605e-4e91-b252-64ea7076eb86
      encryption:
        type: luks
        passphrase-id: backups
      logical-volume: backups/docs
  photos:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      device-uuid: a1862f30-605e-4e91-b252-64ea7076eb86
      encryption:
        type: luks
        passphrase-id: backups
      logical-volume: backups/photos
```

`logical-volume` is `<volume group>/<logical volume>`, as `sudo lvs` prints them
while the container is open. What names the container depends on what it is:

| LVM is in | Give |
|---|---|
| a LUKS container | `device-uuid`, that of the container, and `encryption` |
| a [VeraCrypt volume](#veracrypt-volumes-on-linux) | `image` or `partition-uuid`, and `encryption` |
| a [disk image](#disk-images) without encryption | `image`, and also `partition-uuid` if LVM is on a partition of it |
| a drive without encryption | nothing of this. Leave out `logical-volume`, and give `device-uuid` the UUID of the filesystem |

Run the setup of the host again for the first logical volume:
[Prerequisites](#prerequisites). It installs the LVM module of udisks, and the
new permission, without which nbkp cannot close the container after the backup.

What to know:

- **The rule lets the backup user open and close any logical volume** of the
  host, but not create, resize or delete one.
- **nbkp opens the container once,** and closes it after the last of its
  volumes. It stays open while something else in it is mounted.
- **Closing it closes all its logical volumes,** also those that the config does
  not name.

### VeraCrypt volumes on Linux

udisks also unlocks [VeraCrypt volumes](#veracrypt-volumes), in a file or on a
partition of a drive. VeraCrypt itself does not have to be on the host, except
to create one.

1. **Add the volume to the config.** A volume in a file is named by its path:

   ```yaml
   volumes:
     photos:
       type: remote
       ssh-endpoint: raspberry-pi4-lan
       mount:
         engine: udisks
         image: /srv/images/photos.hc
         encryption:
           type: veracrypt
           passphrase-id: photos
   ```

   A partition is named by its `partition-uuid`, in place of `image`. With the
   drive plugged in, read it on the host:

   ```bash
   lsblk -o NAME,SIZE,FSTYPE,PARTUUID
   # sdb
   # └─sdb1  1.8T         f24013df-0b1c-4f6e-9d2a-7c3e5b8a1d90
   ```

   For a partition [in a disk image](#several-partitions), give both.

2. **Create it,** if you have none yet. Under `drive`, say what it is to be,
   such as `filesystem: ext4`, with `size: 100GiB` for a file, or the `disk` for
   a drive, whose `partition-uuid` you then choose. The script of
   [`disks create-script`](#create-the-drives) makes both, and needs
   [VeraCrypt](https://veracrypt.io) on the host. When you create one with
   VeraCrypt itself, choose SHA-512, its default, as the hash algorithm.

3. **Store the password** under its `passphrase-id`: `keyring set nbkp photos`.

4. **Run the setup of the host again** for the first of these volumes:
   [Prerequisites](#prerequisites). udisks leaves VeraCrypt volumes alone until
   then. Then give it its id as for a [disk image](#disk-images).

What to know:

- **There is no `device-uuid`.** An encrypted VeraCrypt volume looks like random
  data, and has no UUID of its own.
- **If you gave the volume a PIM,** add it as `pim` next to `type`. A wrong one
  gives the same error as a wrong password.
- **Argon2id volumes do not unlock.** That hash algorithm came with VeraCrypt
  1.26.29, and no released version of cryptsetup, which udisks uses, knows it.
  The error is again that of a wrong password. In VeraCrypt,
  *Set Header Key Derivation Algorithm* changes it to SHA-512 and keeps the
  data.
- **A wrong password takes about 10 seconds to fail:** udisks tries every
  algorithm that VeraCrypt has.
- **For a fixed `path`,** the `/etc/fstab` entry must name the filesystem in the
  volume: `UUID=<uuid>`. Read it with `lsblk -o NAME,UUID` while the volume is
  unlocked. The name of the unlocked device can change from one time to the
  next.

### Running

```bash
# Run with automatic mount/umount (default)
nbkp run

# Run without mount management (volumes must be pre-mounted)
nbkp run --no-mount

# Umount and lock every volume when done, also the ones that were already mounted
nbkp run --umount always

# Manually mount/umount specific volumes
nbkp disks mount --volume seagate8tb
nbkp disks umount --volume seagate8tb

# Diagnose mount issues (udisksd down, missing polkit rule, fstab mismatch, …)
nbkp preflight troubleshoot
```

With `-o json`, `disks mount` and `disks umount` print one entry per volume with
its state (`device_present`, `unlocked`, `mounted`). The entry of a volume that
failed also has:

- `failure_reason`: e.g. `unlock-failed`, `not-authorized`, `lock-failed`.
- `detail`: a one-line description.
- `failure`: an object with the facts behind it (the failed `step`, its
  `exit_code` and `message`, a failed probe `command`, …).
- `warning`, for `umount` only: what was left mounted or unlocked.

An entry of `disks mount` whose disk image was to be compacted also has
`compaction`: whether it was, and how much that freed or what stopped it.

In the JSON output of every command, an error, failure or skip reason is a
kebab-case token (`unlock-failed`, `destination-endpoint-inactive`,
`no-snapshots`); the human output words it.

### After a run

nbkp leaves each volume as it found it: it unmounts what it mounted, and locks
what it unlocked. A drive you had already opened stays open. `umount` changes
that for a volume:

```yaml
volumes:
  seagate8tb:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      engine: udisks
      device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
      umount: always # or: restore (the default), never
      encryption:
        type: luks
        passphrase-id: seagate8tb
```

**Set `always` on a drive that nothing else uses,** such as one in a backup
server. With `restore`, a run that is killed leaves the drive unlocked, and the
next one finds it mounted and leaves it so.

### Consequences and gotchas

- **`/run/media` is per-user.** udisks mounts unconfigured volumes under
  `/run/media/<user>/<label>`, where `<user>` is the account running the
  operation — for remote volumes, the **SSH user** on the target host. The same
  drive plugged into a different account lands at a different path.

- **`/run/media` is tmpfs-backed and label-derived.** The mount point is created
  on demand and named after the filesystem **label**; an unlabeled filesystem
  falls back to its UUID. If you need a stable, predictable path, use the fstab
  (Option A) model instead.

- **Generated scripts take the mountpoint of the moment.** `nbkp sh` cannot
  leave a discovered mountpoint for later, so it writes in where the drive is
  mounted when the script is generated. Generate the script again if the label,
  the user or the host changes where udisks mounts it, or use the fstab (Option
  A) model for a script that never needs regenerating.

- **Wrong-drive safety comes from UUID + sentinel.** udisks mounts strictly by
  UUID, so the correct physical device is always selected regardless of where it
  lands. The `.nbkp-vol` sentinel then confirms the mounted content is the
  expected volume. There is no longer any reliance on a pre-configured systemd
  mount unit for this guarantee.

- **An encrypted volume is one device.** A btrfs filesystem spanning several
  devices works unencrypted, with the filesystem UUID they share as
  `device-uuid`. Spread over several LUKS containers, it does not: nbkp unlocks
  only the container `device-uuid` names. Unlock and mount such a volume
  yourself, and leave out its `mount` section.

- **The passphrase is piped without a trailing newline.** udisks
  `--key-file /dev/stdin` reads the raw bytes as the key, so nbkp delivers the
  passphrase exactly (no newline). This is transparent to the credential
  provider configuration.

- **All passphrases are read up front, even for absent drives.** Before probing
  any device, nbkp retrieves every passphrase-id in the config, including drives
  that are not plugged in and volumes `--volume` excluded.
  - Why: OS secret stores re-prompt for approval after the accessing binary
    changes (a Python or nbkp upgrade). Reading them all means one interactive
    run grants approval for every drive, and later runs stay unattended.
  - Failures are warnings, not errors. A missing passphrase only breaks a drive
    that is actually present, and the mount step reports that.
  - The `prompt` provider is not prefetched.
  - Run `nbkp credentials keyring-status` to trigger the approval pass on
    demand, without mounting anything.

  See
  [Why prefetch every passphrase](./internals.md#why-prefetch-every-passphrase).

## Mount management on macOS

On the Mac that runs nbkp, it can mount an APFS volume of a drive, a disk image,
and a VeraCrypt volume in a file. It unlocks them first when they are encrypted.
This needs macOS 26 or later, and no `sudo`. Only VeraCrypt volumes need
something installed. `nbkp preflight check` says what is missing.

`umount`, `--umount`, `--no-mount`, `disks mount` and `disks umount` work as on
Linux: see [Running](#running) and [After a run](#after-a-run).

### Create images and volumes

`disks create-script` creates what the config describes and is not there yet: a
disk image, a VeraCrypt volume, or an APFS volume on a drive. It writes a script
for you to read and run, as yourself and not with `sudo`. This example makes an
encrypted disk image:

1. **Describe it** in `disks.yaml`. What it is to be goes under `drive`:

   ```yaml
   volumes:
     docs:
       type: local
       mount:
         engine: disk-image
         image: ~/Documents/docs.sparsebundle
         passphrase-id: docs
         drive:
           size: 100GiB
   ```

2. **Create it.** The script asks for the passphrase, which nbkp never sees:

   ```bash
   nbkp disks create-script >create.sh
   less create.sh
   sh create.sh
   ```

3. **[Set it up](#set-it-up):** store the passphrase, and give the volume its
   id.

What to give for each kind of volume:

| Kind | Under `mount` |
|---|---|
| a disk image, encrypted | as above. `image` ends in `.sparsebundle` or `.dmg` |
| a disk image, not encrypted | no `passphrase-id`. `image` can also end in `.sparseimage` |
| [several volumes in an image](#several-volumes-in-an-image) | one volume for each, with the same `image`, and a `drive` in each, with a `filesystem` of its own if you want |
| an encrypted volume in an image | `volume-passphrase-id`, with or without `passphrase-id` |
| a [VeraCrypt volume](#veracrypt-volumes-on-macos) | `engine: veracrypt`, `image`, `passphrase-id` and, if you want one, `pim` |
| an [APFS volume](#an-apfs-volume) on a drive | `engine: apfs` and `drive: {}`, with a `passphrase-id` to encrypt it. No `size`: it shares the space of the drive |

- **The filesystem is APFS** unless `drive` has `filesystem: hfs+`, which is Mac
  OS Extended, or `filesystem: exfat`, to use the volume on Linux too. One with
  a `volume-passphrase-id` is always APFS.
- **In an image with several volumes,** those that are APFS share the space of
  all their sizes. Any other gets a partition of its own size. macOS wants more
  than 512 MiB for each APFS volume after the first, so the script makes the
  image larger if their sizes add up to less.
- **The volume gets the name it has in the config.** To choose another, add
  `filesystem-label` to `drive`. For exFAT, it has at most 11 characters.
- **Copy the UUID that the script prints.** It is chosen as the volume is made,
  for an APFS volume on a drive, one that shares an image and an encrypted one
  in an image. Add it as `volume-uuid`, or nbkp does not know which volume to
  mount.
- **For a volume on a drive, the script asks which one,** and lists those that
  are plugged in, as macOS numbers them anew each time. It refuses a disk inside
  the Mac.
  - **A drive that has APFS volumes keeps them.** The new one is added beside
    them.
  - **A blank drive is erased,** after you type the name of the volume. macOS
    cannot tell a blank drive from one that is encrypted whole, with VeraCrypt
    for example, so read what the script shows first.
  - **To erase one that holds something else,** name the volume:
    `nbkp disks create-script --destroy-data backup`.
- **An image grows as it fills up,** except a `.dmg` with `hfs+` and a VeraCrypt
  volume, which take all of their size at once.
- **The script is safe to run again.** It never replaces a file, and starts over
  an image that it was stopped in the middle of.
- **The folder has to exist,** and the drive it is on has to be mounted.

### A disk image

Give the path of the image, a `.dmg` or a `.sparsebundle`. Leave out
`passphrase-id` when it is not encrypted:

```yaml
volumes:
  docs:
    type: local
    mount:
      engine: disk-image
      image: ~/Documents/docs.sparsebundle
      passphrase-id: docs
```

A `.sparseimage` works only without encryption. Convert an encrypted one with
`hdiutil convert old.sparseimage -format UDSB -o new.sparsebundle`, which asks
for the passphrase of the old one. Add `-encryption` to encrypt the new one.

The image can be [on a drive](#a-disk-image-on-a-drive) that comes and goes.

#### Several volumes in an image

An image can hold several volumes: partitions, or the APFS volumes of a
container. Add one nbkp volume for each, all with the same `image`, and each
with its `volume-uuid`:

```yaml
volumes:
  docs:
    type: local
    mount:
      engine: disk-image
      image: ~/Documents/archive.sparsebundle
      passphrase-id: archive
      volume-uuid: 6C1EFAFE-6CA7-4D55-8E35-E606D241EC03
  photos:
    type: local
    mount:
      engine: disk-image
      image: ~/Documents/archive.sparsebundle
      passphrase-id: archive
      volume-uuid: 1653E897-6197-4423-BF49-60F2D8C94A77
      volume-passphrase-id: photos
```

To read the UUIDs, attach the image, then eject it again:

```bash
diskutil image attach --noMount ~/Documents/archive.sparsebundle
diskutil list
diskutil info disk5s1 | grep "Volume UUID"
diskutil eject disk4
```

- **`volume-uuid` is required when there are several.** nbkp never picks one
  itself, and prints the UUIDs it found. It also mounts nothing when the image
  has no volume with that UUID.
- **`passphrase-id` opens the image, and `volume-passphrase-id` the volume in
  it.** The second is for an APFS volume that is encrypted itself, as `photos`
  is here. Give the ones that apply: both, either or neither.
- **nbkp attaches the image once,** and ejects it after the last of its volumes.
  It stays attached while anything else in it is mounted.

#### Space of deleted files

A `.sparsebundle` grows as you add files, and does not shrink when you delete
them. nbkp compacts it each time before it attaches it, which gives the space
back to the drive it is on, most of it at least. That takes about a second for
an image of 8 GB. When something was freed, the `mount` line says how much.

To do it now, eject the image first, then:

```bash
nbkp disks compact --dry-run         # what can be compacted
nbkp disks compact                   # every image of the config
nbkp disks compact --volume docs     # one
```

- **An image that is attached is left alone,** whoever attached it. The command
  then exits 1.
- **A `.sparseimage` is only compacted by the command.** Losing power meanwhile
  can damage one. Have a backup of it first.
- **Nothing is compacted on battery,** for the same reason.
- **A `.dmg` cannot shrink.**
- **In-place snapshots keep the space.** A deleted file stays in the snapshots
  that have it, and takes its space until they are pruned.
- **A failure does not stop a backup.** It is a warning on the `mount` line.

To turn it off for a volume, set `compact: false` in its `mount`. The command
still compacts the image.

### An APFS volume

Give the UUID of the volume, not of its drive or its container. Leave out
`passphrase-id` when it is not encrypted.
[`disks add`](#describe-a-drive-that-is-plugged-in) does it for you. By hand,
with the volume mounted:

```bash
diskutil info /Volumes/backup | grep "Volume UUID"
```

```yaml
volumes:
  backup:
    type: local
    mount:
      engine: apfs
      volume-uuid: 3F1C7A52-9D0B-4E57-8C1A-6B2E4D9F0A11
      passphrase-id: backup
```

A drive with several volumes needs nothing more: add an nbkp volume for each,
with its UUID.

### VeraCrypt volumes on macOS

nbkp opens [these volumes](#veracrypt-volumes) with VeraCrypt itself. Install
the build that uses FUSE-T, which needs no kernel extension:

```bash
brew install macos-fuse-t/homebrew-cask/fuse-t
brew install --cask veracrypt-fuse-t
```

Then give the path of the volume:

```yaml
volumes:
  photos:
    type: local
    mount:
      engine: veracrypt
      image: ~/Documents/photos.hc
      passphrase-id: photos
```

- **If you gave the volume a PIM,** add it as `pim`. A wrong one gives the same
  error as a wrong password.
- **To create one,** see
  [Create images and volumes](#create-images-and-volumes). When you create it
  with VeraCrypt itself, choose a filesystem that macOS can write to, such as
  APFS or Mac OS Extended. To use it on Linux too, choose exFAT.
- **Allow VeraCrypt to access network volumes** when macOS asks. It does so
  once, usually at the first [scheduled run](#scheduled-runs), because FUSE-T
  shows the volume to it as one. Start that first run while you are there.
- **When the volume holds several partitions,** add an nbkp volume for each,
  with its `volume-uuid`, as for [a disk image](#several-volumes-in-an-image).
- **A wrong password takes about 20 seconds to fail:** VeraCrypt tries every
  algorithm it has.

### Set it up

1. **Store the passphrase** of an encrypted volume under its `passphrase-id`:

   ```bash
   keyring set nbkp docs
   ```

2. **Give it its id.** nbkp mounts it for that, and creates its sentinel. macOS
   names the directory after the volume:

   ```bash
   nbkp init --volume docs
   ```

3. **Check the whole config:** `nbkp preflight check`.

### What to know

- **Leave out `path`,** unless other tools need a fixed one. macOS mounts the
  volume at `/Volumes/<name>`, and nbkp finds it there. A `path` outside
  `/Volumes` must be an existing directory.
- **A volume you already use stays open.** nbkp uses it where it is mounted, and
  leaves it so. Only what it opened is closed.
- **nbkp opens no dialog.** A missing or wrong passphrase is an error, which
  stops the run before any sync. Two dialogs come from macOS:
  - The keychain asks once whether nbkp may read each passphrase. Choose
    *Always Allow*. It asks again after an upgrade of nbkp or Python, all at
    once: `nbkp credentials keyring-status` gets it over with.
  - macOS asks for the passphrase of an encrypted drive when you plug it in. You
    can close it: nbkp unlocks the drive when it needs it.
- **An encrypted APFS volume is locked as soon as it is unmounted.** macOS does
  that, also with `umount: restore` when the volume was unlocked before the run.
- **A volume in use cannot be unmounted.** nbkp tries for a few seconds, then
  reports it and exits 1. Close what uses it, then run `nbkp disks umount`.
