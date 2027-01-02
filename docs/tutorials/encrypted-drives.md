# Tutorial: encrypted drives that you plug in

For someone with a Linux laptop and a few external drives. You plug in whichever
drive is at hand and start one command: it unlocks the drive, backs up your
photos, and locks it again.

It is for drives that are plugged into a Linux machine. On a Mac, nbkp does the
same with other kinds of volumes:
[mount management on macOS](../usage.md#mount-management-on-macos).

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Set it up](#set-it-up)
  - [1. Install nbkp](#1-install-nbkp)
  - [2. Start from the example](#2-start-from-the-example)
  - [3. Describe the drives](#3-describe-the-drives)
  - [4. Store the passphrases](#4-store-the-passphrases)
  - [5. Let nbkp mount the drives](#5-let-nbkp-mount-the-drives)
  - [6. Create the new drives](#6-create-the-new-drives)
  - [7. Prepare the drives](#7-prepare-the-drives)
  - [8. Preview, then run](#8-preview-then-run)
  - [9. Get a photo back](#9-get-a-photo-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

| Drive | Encrypted | What it keeps |
|---|---|---|
| `seagate8tb` | with LUKS, and a passphrase of its own | the last 30 versions |
| `iomega1tb` | with LUKS, and a passphrase that several drives can share | the latest version |
| `usb-plain` | no | the latest version |

The laptop also keeps its last 10 snapshots of the photos.

<!-- BEGIN BACKUP GRAPH: encrypted-removable-drives (config: fd2de6c3d205776d, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of encrypted-removable-drives](../images/backup-graphs/encrypted-removable-drives.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/2db1b426-aa3b-4682-b401-14a6d811d71c>

<!-- END BACKUP GRAPH: encrypted-removable-drives -->

Whoever finds an encrypted drive sees only random data. Whoever loses its
passphrase does too, so keep a copy of it in a password manager.

## Set it up

### 1. Install nbkp

```bash
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

[Installation](../installation.md) says how to get uv. The keyring holds the
passphrases of the drives.

### 2. Start from the example

Download the two files of
[config-examples/encrypted-removable-drives/](../config-examples/encrypted-removable-drives/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/encrypted-removable-drives/{disks,syncs}.yaml
```

In `disks.yaml`, delete `seagate8tb`, `iomega1tb` and `usb-plain`: the next step
describes your own drives in their place. Delete `in-place-snapshots` too if the
laptop has ext4, as most with Ubuntu or Debian do. It takes XFS or btrfs.

### 3. Describe the drives

Plug them in, and list them:

```bash
nbkp disks status
```

```text
Disks that no volume of the config uses:
localhost
  nvme-Example_SSD_1TB_0000000000D4 (/dev/nvme0n1, 1 TB)
    the system of this host
  usb-Example_Desktop_8TB_0000000000A1-0:0 (/dev/sda, 8 TB, Desktop)
    /dev/sda1: exfat, label Desktop, partition Basic data partition
```

Add each one, by the name that the list gives its disk. For one to
**erase and encrypt**, add `--new`. Nothing is erased yet:

```bash
nbkp disks add seagate8tb --disk usb-Example_Desktop_8TB_0000000000A1-0:0 --new --filesystem ext4 --write
```

For one to **keep as it is**, encrypted with LUKS already or not at all, leave
`--new` out:

```bash
nbkp disks add usb-plain --disk usb-Example_Stick_256GB_0000000000E5-0:0 --write
```

Each goes in a file of its own, such as `disks.d/seagate8tb.yaml`, with the UUID
that nbkp finds it by, whichever port it is plugged into:

```yaml
mount:
  engine: udisks
  device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
  encryption:
    type: luks
    passphrase-id: seagate8tb
```

`passphrase-id` is the name of the passphrase in the keyring. To share one
between several drives, as `iomega1tb` does in the example, give them the same
name, such as `backup-drives`.

If you have other drives than these three, give them the names you like, and
change `sync-endpoints` and `syncs` in `syncs.yaml` to match. There is one of
each for a drive.

### 4. Store the passphrases

One for each `passphrase-id`:

```bash
keyring set nbkp seagate8tb
keyring set nbkp backup-drives
nbkp credentials keyring-status   # one line each, found or missing
```

### 5. Let nbkp mount the drives

nbkp never runs as root: udisks mounts the drives for it, as it does for your
desktop. A script, which you read first, installs udisks and allows your user to
mount without a password:

```bash
nbkp hosts setup-script --with-drive-tools > nbkp-setup.sh
less nbkp-setup.sh
sudo sh nbkp-setup.sh
```

### 6. Create the new drives

⚠️ **This erases them.** Skip it when you added no drive with `--new`.

```bash
nbkp disks create-script > create-drives.sh   # says what it would do
less create-drives.sh
sudo sh create-drives.sh
```

The script shows what is on each disk, and goes on only once you type the name
of the drive. It then asks for the passphrase, which is to be the one of step 4.
It refuses a disk that holds something, unless you name it:
`nbkp disks create-script --destroy-data seagate8tb`.

### 7. Prepare the drives

nbkp gives each drive and folder an id, in a small marker file, and then tells
it from any other one:

```bash
nbkp init                                              # only shows what it finds
nbkp init --volume laptop --allow-system-disk laptop   # the photos
nbkp init --all                                        # the drives
```

- **The laptop is named,** as the config only has its path.
  `--allow-system-disk laptop` confirms that the photos really are on the
  computer's own disk.
- **The drives are not,** as the config has their UUIDs. nbkp writes nothing to
  a drive that is another one.
- **The first run records the ids** beside the config, in `nbkp.lock`. Keep that
  file with the config. From then on, nbkp does not write to another drive.
- **A drive that was not plugged in** gets its id when you run the last command
  again.

### 8. Preview, then run

A sync makes the drive match the laptop: a photo that you deleted goes from the
drive too, except from its older versions. Read the preview before the first
run:

```bash
nbkp run --dry-run
nbkp run
```

Now unplug a drive and run again:

```text
laptop-photos
└── ✓ snapshot-laptop-photos -> laptop-photos-in-place-snapshots (reflink, keep 10 last)
    ├── ✓ photos-to-seagate -> seagate-photos (hard-link, keep 30 last)
    ├── ⚠ photos-to-iomega -> iomega-photos
    └── ✓ photos-to-usb -> usb-photos
```

The missing drive is skipped, and catches up the next time it is there. That is
not an error.

After the run, each drive is as it was before. Those that nbkp unlocked are
locked again, so you can unplug them. One that you had opened yourself stays
open, unless you run `nbkp run --umount always`.

### 9. Get a photo back

Unlock the drive, and copy from the last version, or from any other in
`snapshots/`:

```bash
nbkp disks mount --volume seagate8tb
nbkp disks status      # says which are mounted
ls /run/media/$USER/*/photos/latest/
nbkp disks umount --volume seagate8tb
```

You do not need nbkp for it: the file manager of your desktop asks for the
passphrase when you plug the drive in. On some systems, the drives are under
`/media/$USER` instead.

## Where to go next

- **Find out what is wrong with a drive:** `nbkp preflight troubleshoot` says
  what to do. `nbkp disks check` compares each drive with the config.
- **Mount the drives at a fixed path,** for other programs:
  [fstab and crypttab](../usage.md#mount-point-models-fstab--crypttab).
- **Open the drives on Windows or a Mac too:**
  [VeraCrypt volumes](veracrypt-volumes.md).
- **Plug the drives into a server** instead of the laptop:
  [a Raspberry Pi backup hub](raspberry-pi-hub.md).
