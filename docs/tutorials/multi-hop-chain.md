# Tutorial: one folder passed from place to place

For someone who knows the basics, and wants a backup that feeds the next one:
from a computer to a server behind a bastion, between the disks of that server,
and back. You see how nbkp orders the steps, what each kind of snapshot needs,
and what happens when a step fails.

Few people need all six steps. Take the two or three that fit, and leave the
rest. To try the whole chain without a server, run [the demo](demo.md), which
has the same one.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Set it up](#set-it-up)
  - [1. Install nbkp](#1-install-nbkp)
  - [2. Describe the hosts and the folders](#2-describe-the-hosts-and-the-folders)
  - [3. Let the server delete btrfs snapshots](#3-let-the-server-delete-btrfs-snapshots)
  - [4. Look at the order](#4-look-at-the-order)
  - [5. Prepare the folders](#5-prepare-the-folders)
  - [6. Preview, then run](#6-preview-then-run)
  - [7. See what happens when a step cannot run](#7-see-what-happens-when-a-step-cannot-run)
  - [8. Look at the older versions](#8-look-at-the-older-versions)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

| Step | From | To | Older versions |
|---|---|---|---|
| `step-1` | the computer, `source` | the computer, `stage` | hard links, the last 7 |
| `step-2` | `stage` | the server, over SSH | none |
| `step-3` | the server | its btrfs disk | btrfs snapshots, the last 14 |
| `step-4` | that disk | another folder of it | none |
| `step-5` | that folder | another disk | hard links, the last 5 |
| `step-6` | that disk | the computer, `final` | none |

<!-- BEGIN BACKUP GRAPH: multi-hop-chain (config: 95dcdc9f436f6467, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of multi-hop-chain](../images/backup-graphs/multi-hop-chain.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/643aa861-7ca3-4ad1-a99b-7a0e22e32511>

<!-- END BACKUP GRAPH: multi-hop-chain -->

- **Steps 3 to 5 stay on the server.** nbkp starts them there over SSH, and the
  files do not go through your computer.
- **A step reads the last complete snapshot** of the one before, when it has
  any. It never copies a folder that is half written.

## Set it up

### 1. Install nbkp

```bash
uv tool install nbkp
```

[Installation](../installation.md) says how to get uv, and the version of rsync
that nbkp takes. The server needs rsync too. The bastion needs nothing.

### 2. Describe the hosts and the folders

Download the two files of
[config-examples/multi-hop-chain/](../config-examples/multi-hop-chain/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/multi-hop-chain/{disks,syncs}.yaml
```

`disks.yaml` starts with the two hosts. `proxy-jump` has every connection to the
server go through the bastion:

```yaml
storage:
  host: storage.internal
  port: 2222
  user: nbkp
  key: ~/.ssh/storage_ed25519
  proxy-jump: bastion
```

Put your own hosts, and the path of each volume. Then connect once by hand, so
that SSH knows both hosts, and check that nothing asks for a password:

```bash
ssh -J admin@bastion.example.com -p 2222 -i ~/.ssh/storage_ed25519 nbkp@storage.internal true && echo "ssh ok"
```

`in-place-snapshots` takes APFS, XFS or btrfs. Delete it when `source` is on
ext4.

### 3. Let the server delete btrfs snapshots

Skip this without `step-3`. nbkp keeps the last 14, and deleting one without
root takes a mount option. On the server:

```bash
sudo mount -o remount,user_subvol_rm_allowed /srv/btrfs-pool
```

Add `user_subvol_rm_allowed` to the line of that disk in `/etc/fstab` too, for
the next start. The folders `snapshots` and `bare` have to exist there, and
belong to the user of the config.

### 4. Look at the order

```bash
nbkp ordering graph
```

```text
ep-src
└── snapshot-ep-src -> ep-src-in-place-snapshots (reflink, keep 10 last)
    └── step-1 -> ep-stage-local (hard-link, keep 7 last)
        └── step-2 -> ep-remote-bare
            └── step-3 -> ep-remote-btrfs (btrfs, keep 14 last)
                └── step-4 -> ep-remote-btrfs-bare
                    └── step-5 -> ep-remote-hl (hard-link, keep 5 last)
                        └── step-6 -> ep-dst
```

The names have no part in it. `step-2` comes after `step-1` because it reads
from the folder that `step-1` fills:

```yaml
step-1:
  source: ep-src
  destination: ep-stage-local

step-2:
  source: ep-stage-local
  destination: ep-remote-bare
```

### 5. Prepare the folders

nbkp gives each volume and folder an id, in a small marker file, to tell it from
any other one. See what it finds:

```bash
nbkp init
```

This config only has the paths of its volumes, so nbkp cannot tell which drives
they are on. Check them, then name them:

```bash
nbkp init --volume src-local --volume stage-local --volume dst-local
nbkp init --volume stage-remote-btrfs --volume stage-remote-btrfs-bare
```

What it creates depends on the snapshots of each folder. btrfs has a `staging`
subvolume, which syncs write to and snapshots are taken of:

```text
storage:stage-remote-btrfs (/srv/btrfs-pool/snapshots)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created staging (where syncs write)
  ✓ created snapshots (holds the snapshots)
  ✓ created latest (the latest snapshot, none yet)
  ✓ created .nbkp-src (marks a source)
  ✓ created .nbkp-dst (marks a destination)
```

nbkp refuses a folder on the disk of the system, in case a drive was to be
mounted there:

```text
storage:stage-remote-bare
  ✗ /srv/backups/bare is on the disk of the system. If a drive belongs there, mount it first. …
```

When there is no such drive, say so for each of them:

```bash
nbkp init --volume stage-remote-bare --allow-system-disk stage-remote-bare
nbkp init --volume stage-remote-hl --allow-system-disk stage-remote-hl
```

The first run records the ids beside the config, in `nbkp.lock`, and that each
step is a copy of the one before. When one of them changes, the syncs that use
it stop. Keep that file with the config.

### 6. Preview, then run

A sync makes its destination match the source, so a file that only the
destination has is deleted. Read the preview before the first run:

```bash
nbkp run --dry-run
nbkp run
```

### 7. See what happens when a step cannot run

Here the folder of `step-2` was not marked:

```text
ep-src
└── ✓ snapshot-ep-src -> ep-src-in-place-snapshots (reflink, keep 10 last)
    └── ✓ step-1 -> ep-stage-local (hard-link, keep 7 last)
        └── ⚠ step-2 -> ep-remote-bare
            └── ⚠ step-3 -> ep-remote-btrfs (btrfs, keep 14 last)
                └── ⚠ step-4 -> ep-remote-btrfs-bare
                    └── ⚠ step-5 -> ep-remote-hl (hard-link, keep 5 last)
                        └── ⚠ step-6 -> ep-dst
```

`step-1` is done, and everything after `step-2` is cancelled, as it would copy
what is out of date. That is the price of a chain: to have two copies that do
not depend on each other, give them the same source instead, as
[the NAS tutorial](home-nas.md) does.

`nbkp preflight troubleshoot` says what to do about it.

### 8. Look at the older versions

```bash
nbkp snapshots show
```

After you lower `retention-rules`, see what the next run would delete:

```bash
nbkp snapshots prune --dry-run
```

## Where to go next

- **Use it with real drives:** [a Raspberry Pi backup hub](raspberry-pi-hub.md)
  has a drive that passes what it receives on to the others.
- **Run it on a computer without nbkp:**
  [generate a standalone script](../usage.md#sh--generate-a-standalone-backup-shell-script).
