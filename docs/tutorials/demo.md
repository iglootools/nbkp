# Tutorial: everything at once, with the demo

For someone who wants to see what nbkp can do before giving it their own files.
One command starts a backup server in Docker, with drives, a database, a git
server, cloud storage, and restic and Borg repositories of its own. You back up
to it, plug in a drive that was missing, and remove it all at the end.

**To see it live on your computer now**, with nothing to install but Docker, run
it [with Docker Compose](#see-it-live-with-docker-compose).

Nobody would want this config. It has most kinds of syncs, volumes and
snapshots, chained together to show how they meet. nbkp's own tests back up the
same one.

<!-- toc -->
**On this page**

- [See it live with Docker Compose](#see-it-live-with-docker-compose)
- [What you will have](#what-you-will-have)
- [Run it](#run-it)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Start the demo](#2-start-the-demo)
  - [3. Read the config](#3-read-the-config)
  - [4. Check before you run](#4-check-before-you-run)
  - [5. Run the backup](#5-run-the-backup)
  - [6. Plug the missing drive in](#6-plug-the-missing-drive-in)
  - [7. Ask what is wrong](#7-ask-what-is-wrong)
  - [8. Look at the older versions](#8-look-at-the-older-versions)
- [Remove it all](#remove-it-all)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## See it live with Docker Compose

[compose.yaml](../../demo/compose.yaml) starts the whole setup from a ready-made
image,
[ghcr.io/iglootools/nbkp-demo](https://github.com/iglootools/nbkp/pkgs/container/nbkp-demo),
for Intel, AMD and ARM computers, Apple silicon included. There are two demos to
pick from. Both have a server behind a bastion, rsync, git, a Forgejo account,
S3, a PostgreSQL database, restic, Borg 2, a command, hard-link snapshots, and a
drive that is missing.

| | `demo` | `demo-privileged` |
|---|---|---|
| Needs | Docker | Docker, and a container with `privileged`: it is as powerful as root on the machine that runs Docker |
| The drives are | folders | disks, which nbkp mounts for the run |
| An encrypted (LUKS) volume | | yes: nbkp unlocks it, then locks it again |
| btrfs and reflink snapshots | | yes |

Either one starts with one command, and installs nothing on your computer:

```bash
# Without special rights
docker compose -f https://github.com/iglootools/nbkp.git#main:demo run --rm demo

# Everything
docker compose -f https://github.com/iglootools/nbkp.git#main:demo run --rm demo-privileged
```

The first time, this downloads an image of about 500 MB. You then see what nbkp
prints as it seeds the demo and backs it up. At the end you are in a shell with
nbkp, and the config is in `"$CFG"`. Type `exit` to leave, and run the same
command to come back. To remove it all:

```bash
docker compose -p nbkp-demo-compose down --volumes
```

The rest of this page goes through the privileged demo step by step, with nbkp
installed on your computer. In the shell of `demo-privileged`, start at
[step 3](#3-read-the-config), with three differences:

- `"$CFG"` stands for `/tmp/nbkp-demo`
- `ssh backup-server` stands for `docker exec nbkp-demo`, and
  `ssh backup-server sudo` in [step 6](#6-plug-the-missing-drive-in)
- the password of restic or Borg goes after the server:
  `ssh backup-server RESTIC_PASSWORD=test-passphrase restic …`

## What you will have

```text
your computer                     the backup server, behind a bastion
─────────────                     ───────────────────────────────────
src-local-bare
  └─► stage-local-hl-snapshots ─► bare ─► encrypted btrfs ─► btrfs ─► hl ─┬─► a drive
                                                                          ├─► a missing drive
dst-local-bare ◄──────────────────────────────────────────────────────────┼── (back to you)
                                                                          ├─► a wrong drive
                                                                          ├─► S3
                                                                          ├─► restic
                                                                          └─► Borg 2
                                  two git repositories ─► a mirror ─► the drive
                                  a Forgejo account    ─► a mirror ─► the drive
                                  a PostgreSQL database ─► a dump  ─► S3, restic and Borg 2
                                  a command            ─► a list   ─► the drive
```

| Part | What it shows |
|---|---|
| The bastion | a server that SSH only reaches [through another](../config-reference.md#ssh-endpoints) |
| `step-1` to `step-6` | one folder that crosses every kind of volume: local and remote, with and without snapshots |
| The encrypted btrfs volume | a [LUKS](https://en.wikipedia.org/wiki/Linux_Unified_Key_Setup) disk that nbkp unlocks and mounts for the run, then locks again |
| `engine: hard-link`, `btrfs`, `reflink` | the three ways to keep older versions |
| `in-place-snapshots` | older versions of a folder that is not itself a destination with snapshots |
| `mirror-repositories`, `mirror-forge` | git repositories, listed by hand or found in an account |
| `dump-database` | a PostgreSQL dump |
| `upload-files-to-s3`, `upload-databases-to-s3` | the latest snapshot, copied to cloud storage with rclone |
| `back-up-files-to-restic`, `back-up-databases-to-restic` | the same snapshots, in an encrypted [restic](https://restic.net) repository. It is on the same server to keep the demo small: yours belongs [somewhere else](restic-b2.md) |
| `back-up-files-to-borg`, `back-up-databases-to-borg` | the same again, in a repository of [Borg 2](https://www.borgbackup.org), a beta: nbkp prints a warning at each run. [On a server of its own](borg-server.md), it can refuse to delete |
| `list-packages`, `copy-packages-to-drive` | [a command of your own](../config-reference.md#syncsslug--command-sync), for what nbkp has no sync for: here, it lists the packages installed on the server. Its result is then backed up like any other folder |
| `drive-plugged-in`, `drive-missing`, `drive-wrong` | a drive that is there, one that is not, and another disk where a third belongs |

<!-- BEGIN BACKUP GRAPH: demo (config: f8520c6e325a7345, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of demo](../images/backup-graphs/demo.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/055101ea-8a62-4aff-8a5e-aa77a2d56c04>

<!-- END BACKUP GRAPH: demo -->

**What it does not have:**

- GitHub, GitLab, MySQL and MariaDB, which work like the Forgejo and the
  PostgreSQL here
- ZFS snapshots
- [VeraCrypt volumes](veracrypt-volumes.md), disk images, encrypted folders and
  the volumes of a Mac

## Run it

### 1. Install the tools

You need [Docker](https://docs.docker.com/get-started/get-docker/), running, and
[rsync](../installation.md) on your computer. Everything else is in the
containers.

```bash
uv tool install 'nbkp[forge,docker]'
```

`forge` is what lists the repositories of an account, and `docker` is what
starts the containers.

### 2. Start the demo

```bash
nbkp demo seed --privileged --base-dir /tmp/nbkp-demo --credential-provider env
```

The first time, this builds the images of the two containers, which takes a few
minutes. With `--no-privileged`, it starts the other demo of
[the two](#see-it-live-with-docker-compose), and without either it asks which
one you want. It then writes a config and a few files in `/tmp/nbkp-demo`, and
prints the commands to try. The next steps are the main ones.

`--credential-provider env` has nbkp read the four passwords from the
environment instead of your keyring. They are not secret:

```bash
export NBKP_PASSPHRASE_TEST_LUKS=test-passphrase
export NBKP_PASSPHRASE_DEMO_DATABASE=test-passphrase
export NBKP_PASSPHRASE_DEMO_RESTIC=test-passphrase
export NBKP_PASSPHRASE_DEMO_BORG=test-passphrase
```

### 3. Read the config

It is in two files, which nbkp reads as one:

- [disks.yaml](../config-examples/demo/disks.yaml) says where things are: the
  servers and the volumes
- [syncs.yaml](../config-examples/demo/syncs.yaml) says what to back up, from
  where and to where

Yours has other ports and disk UUIDs, which change each time.

`step-1` to `step-6` each start where the one before ends. Nothing in the config
gives their order: nbkp works it out.

```bash
nbkp ordering graph -c /tmp/nbkp-demo
```

```text
command.list-packages
└── list-packages -> ep-packages
    └── snapshot-ep-packages -> ep-packages-in-place-snapshots (btrfs, keep 5 last)
        └── copy-packages-to-drive -> ep-drive-packages
database-server
└── dump-database -> ep-databases
    └── snapshot-ep-databases -> ep-databases-in-place-snapshots (reflink, keep 5 last)
        ├── upload-databases-to-s3 -> s3
        ├── back-up-databases-to-restic -> ep-restic
        └── back-up-databases-to-borg -> ep-borg
ep-src-local-bare
└── snapshot-ep-src-local-bare -> ep-src-local-bare-in-place-snapshots (reflink, keep 5 last)
    └── step-1 -> ep-stage-local-hl (hard-link, keep 5 last)
        └── step-2 -> ep-stage-remote-bare
            └── step-3 -> ep-stage-remote-btrfs (btrfs, keep 5 last)
                └── step-4 -> ep-stage-remote-btrfs-bare
                    └── snapshot-ep-stage-remote-btrfs-bare ->
                        ep-stage-remote-btrfs-bare-in-place-snapshots (btrfs, keep 5 last)
                        └── step-5 -> ep-stage-remote-hl (hard-link, keep 5 last)
                            ├── step-6 -> ep-dst-local-bare
                            ├── copy-to-drive-plugged-in -> ep-drive-plugged-in
                            ├── copy-to-drive-missing -> ep-drive-missing
                            ├── copy-to-drive-wrong -> ep-drive-wrong
                            ├── upload-files-to-s3 -> s3
                            ├── back-up-files-to-restic -> ep-restic
                            └── back-up-files-to-borg -> ep-borg
forge
└── mirror-forge -> ep-forge
    └── snapshot-ep-forge -> ep-forge-in-place-snapshots (btrfs, keep 5 last)
        └── copy-forge-to-drive -> ep-drive-forge
git.mirror-repositories
└── mirror-repositories -> ep-repositories
    └── snapshot-ep-repositories -> ep-repositories-in-place-snapshots (btrfs, keep 5 last)
        └── copy-repositories-to-drive -> ep-drive-repositories
```

The syncs named `snapshot-…` are not in the config. nbkp adds one for each
volume that has `in-place-snapshots`, and the syncs after it read the snapshot:
what they copy does not change under them.

### 4. Check before you run

```bash
nbkp preflight check -c /tmp/nbkp-demo
```

It first mounts the drives:

```text
✓ mount via-bastion:stage-remote-btrfs-snapshots
✓ mount via-bastion:drive-plugged-in
⚠ mount via-bastion:drive-missing (device not plugged in (UUID: e58b4c07-1f3a-4d69-9c2e-7b60d8f1a335))
```

Then it checks every server, volume and sync. Two volumes are not ready:

```text
⚠ check vol:drive-missing (device not plugged in)
⚠ check vol:drive-wrong (.nbkp-vol volume sentinel not found)
```

Those are warnings, not errors, since a drive that is away is normal. They
differ:

- **`drive-missing`** has a `mount` section with the UUID of its disk, and no
  disk has that UUID.
- **`drive-wrong`** only has a path. A disk is mounted there, but without the
  small file `.nbkp-vol`, which marks the volumes that are yours to write to. It
  is how nbkp tells your backup drive from any other disk, or from an empty
  folder where a drive should be.

### 5. Run the backup

```bash
nbkp run -c /tmp/nbkp-demo
```

It ends with the same tree, and what became of each sync. This is the long
branch:

```text
ep-src-local-bare
└── ✓ snapshot-ep-src-local-bare -> ep-src-local-bare-in-place-snapshots (reflink, keep 5 last)
    └── ✓ step-1 -> ep-stage-local-hl (hard-link, keep 5 last)
        └── ✓ step-2 -> ep-stage-remote-bare
            └── ✓ step-3 -> ep-stage-remote-btrfs (btrfs, keep 5 last)
                └── ✓ step-4 -> ep-stage-remote-btrfs-bare
                    └── ✓ snapshot-ep-stage-remote-btrfs-bare ->
                        ep-stage-remote-btrfs-bare-in-place-snapshots (btrfs, keep 5 last)
                        └── ✓ step-5 -> ep-stage-remote-hl (hard-link, keep 5 last)
                            ├── ✓ step-6 -> ep-dst-local-bare
                            ├── ✓ copy-to-drive-plugged-in -> ep-drive-plugged-in
                            ├── ⚠ copy-to-drive-missing -> ep-drive-missing
                            ├── ⚠ copy-to-drive-wrong -> ep-drive-wrong
                            ├── ✓ upload-files-to-s3 -> s3
                            ├── ✓ back-up-files-to-restic -> ep-restic
                            └── ✓ back-up-files-to-borg -> ep-borg
```

The two drives were skipped, everything else was backed up, and the run
succeeded. Nothing was written to the wrong disk:

```bash
docker exec nbkp-demo ls -A /media/testuser/backup-drive
```

```text
lost+found
```

The files went to the server and came back, so the first and the last folder
hold the same ones. The exception is `excluded/`, which the `filters` of the
syncs leave out:

```bash
ls /tmp/nbkp-demo/src-local-bare /tmp/nbkp-demo/dst-local-bare
```

```text
/tmp/nbkp-demo/dst-local-bare:
document.pdf   large-file.bin photo.jpg      sample.txt

/tmp/nbkp-demo/src-local-bare:
document.pdf   excluded       large-file.bin photo.jpg      sample.txt
```

The encrypted disk is locked again, so the server shows an empty folder in its
place:

```bash
docker exec nbkp-demo ls -A /srv/btrfs-encrypted-backups
```

restic has a snapshot from each of its two syncs. They are in a format of its
own, so you read and restore them with restic, with the password of the
repository:

```bash
docker exec -e RESTIC_PASSWORD=test-passphrase nbkp-demo \
  restic -r /srv/xfs-backups/services/restic/repository snapshots --compact
```

```text
ID        Time                 Host                       Tags                              Size
-----------------------------------------------------------------------------------------------------
c027d141  2027-01-01 21:57:05  stage-remote-services-xfs  nbkp:back-up-databases-to-restic  3.268 KiB
0ecbf615  2027-01-01 21:57:09  stage-remote-hl-snapshots  nbkp:back-up-files-to-restic      60 B
-----------------------------------------------------------------------------------------------------
2 snapshots
```

So does Borg, which calls them archives:

```bash
docker exec -e BORG_PASSPHRASE=test-passphrase nbkp-demo \
  borg -r /srv/xfs-backups/services/borg/repository repo-list
```

```text
9564491e  Sat, 2027-01-02 02:27:22 +0000  back-up-databases-to-borg  nbkp        testuser    stage-remote-services-xfs
2377423a  Sat, 2027-01-02 02:27:28 +0000  back-up-files-to-borg  nbkp        testuser    stage-remote-hl-snapshots
```

The command wrote its list, which the drive has a copy of:

```bash
docker exec nbkp-demo head -n 3 /srv/btrfs-backups/services/packages/packages.txt
```

```text
adduser     3.152
apt         3.0.4
base-files  13.8+deb13u8
```

### 6. Plug the missing drive in

```bash
docker exec nbkp-demo /throwaway-disk.sh attach drive-missing
nbkp run -c /tmp/nbkp-demo --sync copy-to-drive-missing
```

```text
┏━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━┓
┃ Name                  ┃ Status ┃ Details ┃
┡━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━┩
│ copy-to-drive-missing │ OK     │         │
└───────────────────────┴────────┴─────────┘
```

`--sync` runs that one only. A plain `nbkp run` does too, along with the rest.

### 7. Ask what is wrong

`drive-wrong` is still skipped. nbkp says how to fix what it finds:

```bash
nbkp preflight troubleshoot -c /tmp/nbkp-demo
```

```text
Volume 'drive-wrong':
  .nbkp-vol volume sentinel not found
    If /media/testuser/backup-drive is the right folder, and on the right drive,
    have nbkp give it its id and create what is missing:
      nbkp init --volume drive-wrong -c /tmp/nbkp-demo
```

Only do that for a disk that you recognize: it makes the disk a backup drive.

### 8. Look at the older versions

Change a file, back up again, and list the snapshots:

```bash
echo "a second version" > /tmp/nbkp-demo/src-local-bare/sample.txt
nbkp run -c /tmp/nbkp-demo
nbkp snapshots show -c /tmp/nbkp-demo
```

Every sync with snapshots now has two. They are plain folders, whatever the
engine, so you get a file back by copying it:

```bash
cat /tmp/nbkp-demo/stage-local-hl-snapshots/snapshots/*/sample.txt
```

```text
Sample data for backup testing
a second version
```

Each sync keeps the last 5 versions. The next run deletes the oldest one.

## Remove it all

```bash
docker exec nbkp-demo bash /detach-drives.sh
docker rm -f nbkp-demo nbkp-demo-bastion
docker network rm nbkp-demo-net
rm -rf /tmp/nbkp-demo
uv tool uninstall nbkp   # unless you keep it
```

Detach the drives first: their disks are in Docker's virtual machine, and would
stay there.

## Where to go next

- **Back up your own files:** [the other tutorials](README.md) each build a
  config that someone would want.
- **See a config as a picture**, and its run as a video:
  [See the backup graph](../usage.md#see-the-backup-graph).
- **Break a drive** to see what nbkp does:
  [`nbkp chaos`](../cli-reference.md#nbkp-chaos).
