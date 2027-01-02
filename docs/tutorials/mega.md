# Tutorial: backing up photos to a drive and to MEGA

For someone with photos on a drive who wants copies on a second drive and on
MEGA. You learn how nbkp ties snapshots, rclone and MEGA together, from an empty
config to a run that copes with whatever is missing that day.

MEGA's website can show and share these photos. For documents that even someone
in your MEGA account should not read, follow
[the tutorial that encrypts them](restic-mega.md).

It has two scenarios. Do the first one, and go on to the second only if you need
it:

1. **[The easy one](#the-easy-scenario-one-mega-account):** the photos go to
   folders of one MEGA account, which rclone reaches by itself.
2. **[The harder one](#the-harder-scenario-folders-shared-by-other-accounts):**
   each folder belongs to another MEGA account that shares it with yours. This
   is what you get with one free account for each group, or for each year.
   rclone cannot read all of these files by itself, so MEGAcmd, MEGA's own
   program, stands in between.

The folders here are `family`, `friends` and `colleagues`. Years work the same
way: replace them with `2024`, `2025` and `2026`.

The commands are for a Mac, with APFS drives. What differs on Linux is said
along the way.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [The easy scenario: one MEGA account](#the-easy-scenario-one-mega-account)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Connect rclone to MEGA](#2-connect-rclone-to-mega)
  - [3. Describe the backup](#3-describe-the-backup)
  - [4. Prepare the drives and the folders](#4-prepare-the-drives-and-the-folders)
  - [5. Preview, then run](#5-preview-then-run)
  - [6. See what happens when something is missing](#6-see-what-happens-when-something-is-missing)
- [The harder scenario: folders shared by other accounts](#the-harder-scenario-folders-shared-by-other-accounts)
  - [7. Sign in with MEGAcmd](#7-sign-in-with-megacmd)
  - [8. Serve the folders](#8-serve-the-folders)
  - [9. Start MEGAcmd on demand](#9-start-megacmd-on-demand)
  - [10. Point the syncs at the new services](#10-point-the-syncs-at-the-new-services)
  - [11. See what happens when a folder moves](#11-see-what-happens-when-a-folder-moves)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

```text
/Volumes/photos/photos                       MEGA
├── family      ──┐                       ┌──► family       shared with the family
├── friends     ──┼──► a snapshot, on ────┼──► friends      shared with friends
└── colleagues  ──┘    the same drive     └──► colleagues   shared with colleagues
                             │
                             └──► /Volumes/backup/photos, with 30 snapshots
```

- **The snapshot on the photo drive** holds still while it is copied, and brings
  back a photo you deleted by mistake.
- **The second drive** survives the loss of the first, and keeps older versions.
- **MEGA** is away from home, and lets each group see its own photos.

<!-- BEGIN BACKUP GRAPH: photos-to-mega (config: b9b3703b6462530c, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of photos-to-mega](../images/backup-graphs/photos-to-mega.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/d34090bb-2873-4195-8008-f4625e41e838>

<!-- END BACKUP GRAPH: photos-to-mega -->

## The easy scenario: one MEGA account

### 1. Install the tools

```bash
brew install uv rclone rsync
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

nbkp decides what runs and when. rclone copies to MEGA, rsync copies to the
second drive, and the keyring stores the one password that nbkp needs.

### 2. Connect rclone to MEGA

In MEGA's app or website, create the folders `family`, `friends` and
`colleagues`.

rclone keeps the password of your MEGA account in its configuration file, only
made hard to read at a glance. So give nbkp a file of its own, and encrypt it:

1. Make the `rclone` commands of this terminal use a file apart from your usual
   one. Run the second line again in each new terminal:

   ```bash
   mkdir -p ~/.config/nbkp
   export RCLONE_CONFIG=~/.config/nbkp/rclone.conf
   ```

2. Encrypt it before it holds anything, with a new password. A password manager
   can make one up:

   ```bash
   rclone config encryption set
   ```

3. Give that password to nbkp, through the keyring. Your MEGA password stays
   with rclone:

   ```bash
   keyring set nbkp rclone-config
   ```

4. Add the account, under the name `mega`:

   ```bash
   rclone config        # n for a new remote, named mega, of type mega
   rclone lsf mega:     # lists the three folders
   ```

rclone asks for the file's password each time you use it by hand. nbkp does not,
and once the next step has described the service, it can
[set up a terminal](../usage.md#use-a-service-by-hand) so that rclone does not
either.

The separate file and its encryption are optional: nbkp also works with rclone's
usual file, encrypted or not. Without encryption, whoever gets a copy of the
file gets your MEGA account.

- **An account with two-factor authentication does not work here,** as rclone
  needs a new code each time it signs in. MEGAcmd signs in once: see the harder
  scenario.
- **MEGA blocks an account that signs in too often.** rclone does so for each
  command, and nbkp runs a few for each sync. Three folders are fine. For
  dozens, use MEGAcmd too.

### 3. Describe the backup

Download the two files of
[config-examples/photos-to-mega/](../config-examples/photos-to-mega/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/photos-to-mega/{disks,syncs}.yaml
```

`disks.yaml` has the two drives. Put your own paths there. The photo drive has
`in-place-snapshots`, which take a snapshot before each backup:

```yaml
photos-drive:
  type: local
  path: /Volumes/photos
  in-place-snapshots:
    engine: reflink # APFS on a Mac. On Linux, btrfs or zfs
    retention-rules:
      last: 10
```

`syncs.yaml` starts with the MEGA account, and where to find it:

```yaml
mega:
  type: rclone
  remote: mega
  config-file: ~/.config/nbkp/rclone.conf
  credential-id: rclone-config # the name of the password in the keyring
```

If you left out a part of step 2, delete its line: `config-file` for the
separate file, `credential-id` for the encryption. With `credential-id`, nbkp
refuses a file that is not encrypted.

Then there is one sync for the second drive, and one for each group. All read
the same folder, and each takes its part of it:

```yaml
family-to-mega:
  type: rclone
  source: photos
  source-subdir: family
  destination: mega
  path: family
```

Look at the whole:

```bash
nbkp ordering graph
```

```text
photos
└── snapshot-photos -> photos-in-place-snapshots (reflink, max: 10)
    ├── photos-to-backup-drive -> photos-backup (reflink, max: 30)
    ├── family-to-mega -> mega
    ├── friends-to-mega -> mega
    └── colleagues-to-mega -> mega
```

nbkp added `snapshot-photos` by itself. The four copies read that one snapshot,
so they all hold the same photos, even if you edit some during the upload.

### 4. Prepare the drives and the folders

nbkp writes only where a small marker file says that it may. So a drive that is
not plugged in is never mistaken for an empty one, nor a folder on MEGA for
another one. See what nbkp finds:

```bash
nbkp init
```

The config only has the paths of the two drives, so check that they are the
right ones, and name them. `--all` then gives the folders on MEGA an id:

```bash
nbkp init --volume photos-drive --volume backup-drive
nbkp init --all
```

```text
photos-drive (/Volumes/photos)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created photos/.nbkp-src (marks a source)
  ✓ created .nbkp-snapshots/photos (folder)
  …
Cloud folders
✓ family-to-mega: gave mega:family an id
✓ friends-to-mega: gave mega:friends an id
✓ colleagues-to-mega: gave mega:colleagues an id
```

The first run records the ids beside the config, in `nbkp.lock`. Keep that file
with the config.

If a folder on MEGA has photos already, nbkp leaves it to you, as it would
delete those that your folder does not have. Once you have read
[the preview](#5-preview-then-run), mark it with
`nbkp init --sync family-to-mega`.

### 5. Preview, then run

⚠️ A sync makes the MEGA folder match yours. A file that is only on MEGA is
deleted there, so read the preview first:

```bash
nbkp run --dry-run --progress overall
nbkp run
```

```text
photos
└── ✓ snapshot-photos -> photos-in-place-snapshots (reflink, max: 10)
    ├── ✓ photos-to-backup-drive -> photos-backup (reflink, max: 30)
    ├── ✓ family-to-mega -> mega
    ├── ✓ friends-to-mega -> mega
    └── ✓ colleagues-to-mega -> mega
```

Then share each folder with its people, in MEGA's app.

### 6. See what happens when something is missing

Unplug the second drive, and run again:

```text
photos
└── ✓ snapshot-photos -> photos-in-place-snapshots (reflink, max: 10)
    ├── ⚠ photos-to-backup-drive -> photos-backup (reflink, max: 30)
    ├── ✓ family-to-mega -> mega
    ├── ✓ friends-to-mega -> mega
    └── ✓ colleagues-to-mega -> mega
```

MEGA is up to date, and the drive catches up on a later run. Without internet it
is the other way around. Neither is an error, so `nbkp run` can be
[scheduled](../usage.md#scheduled-runs).

To get back a photo that you deleted, copy it from the last snapshot:

```bash
cp -p /Volumes/photos/.nbkp-snapshots/photos/latest/family/lake.jpg \
  /Volumes/photos/photos/family/
```

## The harder scenario: folders shared by other accounts

Here each group has a MEGA account of its own, which shares its folder with your
main account, with full access. You stay signed in to the main one only.

rclone's own MEGA support does not show all of the files in such folders. It
cannot decrypt those that another account uploaded, and leaves them out
**without an error**. MEGAcmd reads them all, and serves them to rclone over
WebDAV, a protocol for files over HTTP:

```text
nbkp ──► rclone ──► port 4443 ──► MEGAcmd ──► MEGA
```

The drives, the snapshots and the sync to the second drive stay as they are.

<!-- BEGIN BACKUP GRAPH: photos-to-shared-mega (config: 8239eacbb90001ee, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of photos-to-shared-mega](../images/backup-graphs/photos-to-shared-mega.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/85b4b0b7-9570-4020-8dfe-ea45167bebb7>

<!-- END BACKUP GRAPH: photos-to-shared-mega -->

### 7. Sign in with MEGAcmd

```bash
brew install --cask megacmd
export PATH="/Applications/MEGAcmd.app/Contents/MacOS:$PATH"
MEGAcmdShell
```

On Linux, install the package of [MEGAcmd](https://mega.io/cmd), and run
`mega-cmd`. Sign in to your main account, which asks for the password and, if
you have one, the two-factor code:

```text
MEGA CMD> login you@example.com
MEGA CMD> mount
MEGA CMD> exit
```

`mount` lists an `INSHARE on //from/…` line for each folder shared with you.

### 8. Serve the folders

Give each folder to WebDAV, with the path that `mount` printed:

```bash
mega-webdav --port=4444 '//from/family@example.com:photos'
```

It prints an address such as `http://127.0.0.1:4444/AbCdEfGh/photos`. Add it to
rclone, **with port 4443 in place of 4444**. The next step says why:

```bash
rclone config create mega-family webdav vendor=other \
  url=http://127.0.0.1:4443/AbCdEfGh/photos
```

In a new terminal, set `RCLONE_CONFIG` first, as in
[step 2](#2-connect-rclone-to-mega). The file is worth encrypting here too: the
address is all that a program on this computer needs to change the files.

Do the same for the other two folders, then stop MEGAcmd. It remembers what it
serves until you sign out:

```bash
mega-quit
```

Whoever can connect to that port of your computer and knows the address can read
and change the files. MEGAcmd only accepts connections from the computer itself,
unless you start it with `--public`.

### 9. Start MEGAcmd on demand

nbkp starts no service. Your system does that better: it listens on port 4443,
starts MEGAcmd on port 4444 at the first connection, and stops it ten minutes
after the last one. All of it runs as your user, without root.

**On a Mac**, with launchd:

```bash
B=https://raw.githubusercontent.com/iglootools/nbkp/main/docs/service-examples/megacmd/macos/on-demand
mkdir -p ~/.local/bin ~/Library/LaunchAgents
curl -fsSL -o ~/.local/bin/on-demand-server.py $B/on-demand-server.py
curl -fsSL --remote-name --output-dir ~/Library/LaunchAgents $B/org.iglootools.megacmd.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.iglootools.megacmd.plist
```

launchd cannot pass connections on to a program that does not know launchd.
[on-demand-server.py](../service-examples/megacmd/macos/on-demand/on-demand-server.py)
does that part. It needs Apple's command line tools (`xcode-select --install`).

The file also lets MEGAcmd open 4096 files at once. launchd allows 256 by
default, and MEGAcmd uses about 140 with nothing to do. A few syncs together
then reach the limit, and their uploads slow down to nothing. If you wrote your
own file, add its `SoftResourceLimits`.

**On Linux**, with systemd, which has a program for it:

```bash
B=https://raw.githubusercontent.com/iglootools/nbkp/main/docs/service-examples/megacmd/linux/on-demand
mkdir -p ~/.config/systemd/user
curl -fsSL --remote-name-all --output-dir ~/.config/systemd/user \
  $B/{megacmd.service,megacmd-proxy.service,megacmd-proxy.socket}
systemctl --user daemon-reload
systemctl --user enable --now megacmd-proxy.socket
loginctl enable-linger   # also while you are not signed in, as for a backup over SSH
```

Check it. The first command takes a few seconds, as it starts MEGAcmd, and the
second does not:

```bash
rclone lsf mega-family:
rclone lsf mega-family:
```

To keep MEGAcmd running all the time instead, use the files in
[service-examples/megacmd/](../service-examples/megacmd/) under `always`, and
serve the folders on port 4443. It then takes about 30 MB of memory.

### 10. Point the syncs at the new services

In `syncs.yaml`, replace the service `mega` with one for each folder:

```yaml
services:
  mega-family:
    type: rclone
    remote: mega-family
    config-file: ~/.config/nbkp/rclone.conf
    credential-id: rclone-config
```

Point each sync at its own service. The folder is now the whole remote, so its
`path` is empty:

```yaml
family-to-mega:
  type: rclone
  source: photos
  source-subdir: family
  destination: mega-family
  path: ""
```

The whole config is in
[config-examples/photos-to-shared-mega/](../config-examples/photos-to-shared-mega/).

MEGAcmd lists its folders from memory when MEGA is out of reach. nbkp recognizes
it and asks further, so such a sync is skipped, as in
[step 6](#6-see-what-happens-when-something-is-missing).

MEGAcmd gives rclone neither checksums nor dates, so a photo that changes and
keeps its size is not uploaded again.

These are other folders than before, so they need a marker too.
`--allow-existing-files` is for those that have photos already. Read the preview
with care first: unlike in the easy scenario, what is deleted through MEGAcmd
does not go to MEGA's rubbish bin.

```bash
nbkp run --dry-run --progress overall
nbkp init --all --allow-existing-files
nbkp run
```

### 11. See what happens when a folder moves

Rename the folder of `friends` on MEGA, then run nbkp. Only that sync fails, and
nbkp says what to do:

```bash
nbkp preflight troubleshoot
```

```text
Sync 'friends-to-mega':
  the service it talks to refuses access
    …
    The folder that the remote mega-friends stands for does not exist. If it was
    renamed, moved or deleted, put it back, or correct its address in rclone's
    configuration, where the sync runs:
    rclone config --config ~/.config/nbkp/rclone.conf
    …
```

Nothing was uploaded or deleted. Give the folder its old name back, or see its
new address, then give that to rclone. Keep port 4443 in it, as in
[step 8](#8-serve-the-folders):

```bash
mega-webdav
rclone config update mega-friends url=http://127.0.0.1:4443/GhIjKlMn/new-name
```

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **Add a server that is only there when you are home:** the
  [Raspberry Pi tutorial](raspberry-pi-hub.md).
- **Run MEGAcmd on another machine**, and what nbkp can tell about it then:
  [the reference of rclone services](../config-reference.md#servicesslug--rclone).
- **More about snapshots:** [what they are for](../features.md#snapshots).
