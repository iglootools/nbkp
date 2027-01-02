# Tutorial: a laptop, a NAS and a USB drive

For someone with a laptop and a NAS, or any Linux machine at home that is always
on. You back up your photos and documents to it, and the documents to a USB
drive too. It works from home and on the road, and whatever is not there is
skipped until the next run.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Set it up](#set-it-up)
  - [1. Install nbkp](#1-install-nbkp)
  - [2. Reach the NAS over SSH](#2-reach-the-nas-over-ssh)
  - [3. Describe the backup](#3-describe-the-backup)
  - [4. Prepare the folders](#4-prepare-the-folders)
  - [5. Preview, then run](#5-preview-then-run)
  - [6. See what happens when something is missing](#6-see-what-happens-when-something-is-missing)
  - [7. Run it on the road](#7-run-it-on-the-road)
  - [8. Get a file back](#8-get-a-file-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

| From the laptop | To | Older versions |
|---|---|---|
| `~/photos` | the NAS | the last 30, one a month for a year, one a year for 5 years |
| `~/documents` | the NAS | none |
| `~/documents` | the USB drive | the last 10 |

The laptop also keeps snapshots of both folders, which bring back a file that
you deleted by mistake. They are on the same disk, so they are no backup.

<!-- BEGIN BACKUP GRAPH: home-nas-backup (config: ad39beb92276cc63, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of home-nas-backup](../images/backup-graphs/home-nas-backup.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/0bd8bf90-f449-4f74-b33c-d63f489a78b0>

<!-- END BACKUP GRAPH: home-nas-backup -->

## Set it up

### 1. Install nbkp

```bash
uv tool install nbkp
```

[Installation](../installation.md) says how to get uv, and the version of rsync
that nbkp takes. The NAS needs rsync too. Most have it, and some want it turned
on in their settings.

### 2. Reach the NAS over SSH

nbkp uses SSH as you do. Name the NAS in `~/.ssh/config`:

```text
Host nas
  HostName 192.168.1.20
  User robin
```

Then have it accept your key, and check that it asks for no password:

```bash
ssh-copy-id nas
ssh nas true && echo "ssh ok"
```

### 3. Describe the backup

Download the two files of
[config-examples/home-nas-backup/](../config-examples/home-nas-backup/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/home-nas-backup/{disks,syncs}.yaml
```

`disks.yaml` says where things are. Change these:

- **The path of each volume:** `/volume1/backups` on the NAS, which has to
  exist, and `/mnt/usb-backup` for the USB drive. On a Mac, that one is
  `/Volumes/` and the name of the drive.
- **The public name of the NAS,** under `nas-public`. Delete that endpoint, and
  its line under `ssh-endpoints`, when you cannot reach the NAS from outside.
- **`in-place-snapshots`**, which takes APFS, XFS or btrfs. Delete it on a
  laptop with ext4, as most with Ubuntu or Debian have: the backups then work
  the same, without the snapshots on the laptop.

`syncs.yaml` says what goes where. Change `subdir` if your folders have other
names. The photos leave out what nobody needs to keep:

```yaml
photos-to-nas:
  source: laptop-photos
  destination: nas-photos
  filters:
    - exclude: "*.tmp"
    - exclude: ".thumbs/"
```

Look at the whole:

```bash
nbkp ordering graph
```

```text
laptop-documents
└── snapshot-laptop-documents -> laptop-documents-in-place-snapshots (reflink, keep 10 last)
    ├── documents-to-nas -> nas-documents
    └── documents-to-usb -> usb-documents (hard-link, keep 10 last)
laptop-photos
└── snapshot-laptop-photos -> laptop-photos-in-place-snapshots (reflink, keep 10 last)
    └── photos-to-nas -> nas-photos (hard-link, keep 30 last, 12 monthly, 5 yearly)
```

### 4. Prepare the folders

nbkp gives each drive and folder an id, in a small marker file, to tell it from
any other drive, and from the empty folder of a drive that is not plugged in.
Plug the USB drive in, then see what nbkp finds:

```bash
nbkp init
```

This config only has the paths of the volumes, so nbkp cannot tell which drives
they are on. Check that each one is the right one, and name it:

```bash
nbkp init --volume laptop --allow-system-disk laptop
nbkp init --volume usb-drive --volume nas-backups
```

```text
laptop (/Users/robin)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created photos/.nbkp-src (marks a source)
  ✓ created documents/.nbkp-src (marks a source)
  …
nas:nas-backups (/volume1/backups)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created photos (folder)
  ✓ created photos/snapshots (holds the snapshots)
  …
```

`--allow-system-disk laptop` confirms that these files really are on the
computer's own disk. If nbkp says that another volume is on the disk of the
system, check first that its drive is mounted. When that is where the backups
belong, such as on a server with one disk, name it with another
`--allow-system-disk`.

The first run records the ids beside the config, in `nbkp.lock`. Keep that file
with the config.

If a folder of the backups has files already, nbkp leaves it out, as the next
run may delete them. When it is the right one, add `--sync` and the name of its
sync.

### 5. Preview, then run

A sync makes its destination match the source: what you deleted from
`~/documents` goes from the NAS too. Read the preview before the first run:

```bash
nbkp run --dry-run
nbkp run
```

```text
laptop-documents
└── ✓ snapshot-laptop-documents -> laptop-documents-in-place-snapshots (reflink, keep 10 last)
    ├── ✓ documents-to-nas -> nas-documents
    └── ✓ documents-to-usb -> usb-documents (hard-link, keep 10 last)
laptop-photos
└── ✓ snapshot-laptop-photos -> laptop-photos-in-place-snapshots (reflink, keep 10 last)
    └── ✓ photos-to-nas -> nas-photos (hard-link, keep 30 last, 12 monthly, 5 yearly)
```

### 6. See what happens when something is missing

Turn off the Wi-Fi, and run again. The NAS is skipped, and the USB drive is
still backed up:

```text
laptop-documents
└── ✓ snapshot-laptop-documents -> laptop-documents-in-place-snapshots (reflink, keep 10 last)
    ├── ⚠ documents-to-nas -> nas-documents
    └── ✓ documents-to-usb -> usb-documents (hard-link, keep 10 last)
laptop-photos
└── ✓ snapshot-laptop-photos -> laptop-photos-in-place-snapshots (reflink, keep 10 last)
    └── ⚠ photos-to-nas -> nas-photos (hard-link, keep 30 last, 12 monthly, 5 yearly)
```

That is not an error: the NAS catches up on the next run. Unplug the USB drive
instead, and it is the other way around.

### 7. Run it on the road

The NAS has two addresses in the config, one at `location: home` and one at
`location: travel`. Say where you are:

```bash
nbkp run --location travel          # the public address
nbkp run --exclude-location home    # never the one of the home network
```

### 8. Get a file back

Each snapshot is a plain folder, named after the time it was taken. `latest` is
the last one:

```bash
ssh nas ls /volume1/backups/photos/snapshots
scp nas:/volume1/backups/photos/latest/beach.jpg ~/Downloads/
```

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **Back up one thing only:** `nbkp run --sync photos-to-nas`.
- **Back up to the USB drive from a computer without nbkp,** with a script on
  the drive:
  [generate a standalone script](../usage.md#sh--generate-a-standalone-backup-shell-script).
- **Encrypt the USB drive:** [encrypted drives](encrypted-drives.md).
- **Keep a copy away from home:**
  [documents in the cloud](README.md#documents-in-the-cloud-encrypted).
