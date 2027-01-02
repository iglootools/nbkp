# Tutorial: VeraCrypt volumes, on a Mac and a Linux server

For someone who keeps their photos in a [VeraCrypt](https://veracrypt.io)
volume, which Windows, macOS and Linux can all open. You back up one on a Mac to
two others on a Linux server. nbkp opens each one for the run, and closes it
afterwards.

If only Linux is to read the drives, [LUKS](encrypted-drives.md) is simpler: a
VeraCrypt volume has no name or UUID that tells it from random data.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Set it up](#set-it-up)
  - [1. Install the tools on the Mac](#1-install-the-tools-on-the-mac)
  - [2. Reach the server over SSH](#2-reach-the-server-over-ssh)
  - [3. Describe the volumes](#3-describe-the-volumes)
  - [4. Store the passwords](#4-store-the-passwords)
  - [5. Set up the server](#5-set-up-the-server)
  - [6. Create the volumes that do not exist](#6-create-the-volumes-that-do-not-exist)
  - [7. Put the photos in, and prepare the volumes](#7-put-the-photos-in-and-prepare-the-volumes)
  - [8. Preview, then run](#8-preview-then-run)
  - [9. Get the photos back](#9-get-the-photos-back)
- [If a volume does not open](#if-a-volume-does-not-open)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

| Volume | Where | What it is |
|---|---|---|
| `mac-photos` | the Mac | a file, `~/Documents/photos.hc` |
| `server-photos` | the server | a file, `/srv/images/photos.hc` |
| `server-drive` | the server | a partition of a drive, which was created with a PIM |

<!-- BEGIN BACKUP GRAPH: veracrypt-volumes (config: 584402839b5d5029, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of veracrypt-volumes](../images/backup-graphs/veracrypt-volumes.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/19c70ea4-19b5-454b-8963-61a0bc20912e>

<!-- END BACKUP GRAPH: veracrypt-volumes -->

The server copies from its first volume to its second by itself, so the photos
leave the Mac once.

**Know the limits first.** nbkp opens no hidden volume, no key file, and on a
Mac no drive, only files:
[what is not supported](../usage.md#what-is-not-supported).

## Set it up

### 1. Install the tools on the Mac

```bash
brew install uv rsync
uv tool install 'nbkp[keyring]'
uv tool install keyring
brew install macos-fuse-t/homebrew-cask/fuse-t
brew install --cask veracrypt-fuse-t
```

This VeraCrypt uses FUSE-T, which takes no kernel extension. nbkp does not work
with the build for macFUSE.

### 2. Reach the server over SSH

Have the server accept your key, and check that it asks for no password:

```bash
ssh-copy-id nbkp@server.example.com
ssh nbkp@server.example.com true && echo "ssh ok"
```

### 3. Describe the volumes

Download the two files of
[config-examples/veracrypt-volumes/](../config-examples/veracrypt-volumes/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/veracrypt-volumes/{disks,syncs}.yaml
```

In `disks.yaml`, give the server its address and user, and each file its path.
The engine follows the system, not the volume: `veracrypt` on the Mac, where
nbkp runs VeraCrypt, and `udisks` on Linux.

**A partition** is known by its `partition-uuid`. With the drive plugged in,
read it on the server:

```bash
lsblk -o NAME,SIZE,PARTUUID
```

Delete `pim` unless you chose one when you created the volume. If you have no
such drive, delete `server-drive`, with the endpoint and the sync that use it in
`syncs.yaml`.

**For a volume that does not exist yet,** say what it is to be, under `mount`.
Skip this for those that you have:

```yaml
mac-photos:
  type: local
  mount:
    engine: veracrypt
    image: ~/Documents/photos.hc
    passphrase-id: mac-photos
    drive:
      size: 100GiB        # taken at once
      filesystem: exfat   # to open it on Windows and Linux too
```

The one on the server takes the same `drive`, with `filesystem: ext4`.

### 4. Store the passwords

```bash
keyring set nbkp mac-photos
keyring set nbkp server-photos
keyring set nbkp server-drive
nbkp credentials keyring-status   # one line each, found or missing
```

### 5. Set up the server

The server needs udisks, the right to use it without a password, and a file that
has udisks open VeraCrypt volumes. nbkp writes the script that does it. Read it
first:

```bash
nbkp hosts setup --host server               # shows the steps
nbkp hosts setup-script --host server --copy # copies the script, and prints how to run it
```

Only creating a volume takes VeraCrypt itself on the server. Opening one does
not.

### 6. Create the volumes that do not exist

```bash
nbkp disks create-script --volume mac-photos > create.sh
less create.sh
sh create.sh
```

```text
mac-photos
  ✓ would create the image /Users/robin/Documents/photos.hc, then:
    encrypt it with VeraCrypt
    format it as exFAT, named mac-photos
```

The script asks for the password, which is to be the one of step 4. For the
server, create the folder of the file first, then copy the script there:

```bash
nbkp disks create-script --volume server-photos --copy
```

### 7. Put the photos in, and prepare the volumes

```bash
nbkp disks mount --volume mac-photos
cp -R ~/Pictures/export/ /Volumes/mac-photos/
nbkp init          # only shows what it finds
nbkp init --all    # gives each volume its id
nbkp lock          # records the ids beside the config, in nbkp.lock
```

`nbkp init` marks each volume with a small file. nbkp only writes where it finds
one, so it never fills the folder below a volume that is not open. Each file has
an id, and `nbkp lock` says so when another volume is in its place.

### 8. Preview, then run

A sync makes the destination match the source: a photo that you deleted on the
Mac goes from the server too. Read the preview before the first run:

```bash
nbkp run --dry-run
nbkp run
```

```text
mac-photos
└── ✓ photos-to-server -> server-photos
    └── ✓ photos-to-drive -> server-drive-photos
```

macOS may ask once to let VeraCrypt access network volumes, since FUSE-T shows
the volume as one. Allow it. Be there for the first run that you schedule, as
that one can ask too.

After the run, the volumes that nbkp opened are closed again. One that you had
open stays so.

### 9. Get the photos back

Each volume is an ordinary one: open it with VeraCrypt, on any system that can
read its filesystem. Or have nbkp open the one on the server:

```bash
nbkp disks mount --volume server-photos
```

## If a volume does not open

- **A wrong PIM gives the same error as a wrong password,** and so does a volume
  that uses Argon2id. On Linux,
  [change it to SHA-512](../usage.md#veracrypt-volumes-on-linux).
- **Anything else:** `nbkp preflight troubleshoot` says what to do.

## Where to go next

- **Keep older versions:** add `snapshots` to an endpoint of the server, as
  [the NAS tutorial](home-nas.md) has. `hard-link` works on ext4.
- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
