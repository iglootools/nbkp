# Tutorial: moving a backup from restic to Borg 2, or back

For someone with a backup in one format who wants it in the other. Neither tool
reads the repositories of the other, so the files go through a folder in
between, and nbkp checks each step and runs them in order.

It is also another way to see nbkp: **a graph can be a job that you run once**,
and throw away.

⚠️ **Borg 2 is a beta. Do not delete a restic repository because a Borg 2 one
has taken its place.** A bug can damage the new one, and the next beta may not
read it.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Know the limits](#know-the-limits)
- [Set it up](#set-it-up)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Describe the migration](#2-describe-the-migration)
  - [3. Give the passwords to nbkp](#3-give-the-passwords-to-nbkp)
  - [4. Mark the folders](#4-mark-the-folders)
  - [5. Create the new repository](#5-create-the-new-repository)
  - [6. Run it, and compare](#6-run-it-and-compare)
  - [7. Bring older versions too](#7-bring-older-versions-too)
  - [8. Clean up](#8-clean-up)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

```text
old drive                    laptop                             new drive
─────────                    ──────                             ─────────
restic repository ─ restore ► plain files ─ snapshot ─ back up ► Borg 2 repository
Borg 2 repository ─ restore ► plain files ─ snapshot ─ back up ► restic repository
```

| Step | What nbkp uses | Why |
|---|---|---|
| Restore | a [command sync](../config-reference.md#syncsslug--command-sync), which runs `restic restore` or `borg extract` | nbkp backs up to repositories, and has no sync that reads one. It can run any command |
| Stage | a folder with [`reflink` snapshots](../features.md#snapshots) | the snapshot is taken only if the whole restore succeeded, and nothing changes in it while it is backed up |
| Back up | a [Borg](../config-reference.md#syncsslug--borg-sync) or [restic](../config-reference.md#syncsslug--restic-sync) sync | the same as for any folder |

If a restore fails, the sync after it does not run, and the new repository gets
no incomplete backup. If a drive is not there, its half waits.

<!-- BEGIN BACKUP GRAPH: restic-borg-migration (config: 2c3e8ae1ce3e4a87, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of restic-borg-migration](../images/backup-graphs/restic-borg-migration.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/847ec0a3-7c47-42b0-84dd-831a88e6e1b0>

<!-- END BACKUP GRAPH: restic-borg-migration -->

## Know the limits

| | What to expect |
|---|---|
| Versions | each run moves one version: the latest, unless you [name another](#7-bring-older-versions-too) |
| Dates | a version gets the date of its move, and not its own. The files keep theirs |
| Room | the stage holds a full copy of your files, not encrypted |
| The owner of the files | becomes you, unless you run it as root |
| The old repository | is only read, apart from the locks of its tool. Keep it for as long as you may need its history |

## Set it up

The commands are for a Mac. On Linux, only the paths of the drives differ.

### 1. Install the tools

```bash
brew install uv restic
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

Install Borg 2 as `borg`, as
[the other Borg tutorial](borg-server.md#1-install-the-tools) says.

### 2. Describe the migration

Download the two files of
[config-examples/restic-borg-migration/](../config-examples/restic-borg-migration/)
to a folder of their own. The job is then apart from your usual backup, with an
`nbkp.lock` of its own, and easy to delete:

```bash
mkdir -p ~/nbkp-migration
curl -fsSL --remote-name-all --output-dir ~/nbkp-migration \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/restic-borg-migration/{disks,syncs}.yaml
```

**Delete the half that you do not need** from `syncs.yaml`: two syncs, one
service and three sync endpoints. Then:

- In `disks.yaml`, give the paths of your drives. The stage is in your home
  folder, in `migration`.
- In `syncs.yaml`, say where the old repository is. The example looks for the
  folder `repository` in the folder `restic` of the old drive, which is where
  nbkp puts one. For one that is in `/Volumes/old-backups/my-restic` itself,
  remove the `subdir` of `old-restic`, and write `{source}/my-restic`.

The stage needs a filesystem with reflinks, btrfs or ZFS snapshots: APFS, XFS
and btrfs have the first. On ext4, put the stage on another drive. nbkp refuses
hard links there, as a restore may change a file in place, and the older
snapshots with it.

**For an old repository in the cloud**, leave `source` out of the restore, put
the address in `--repo`, and the keys of the storage in `credentials`.

### 3. Give the passwords to nbkp

Those of the old repository, and of the new one. Use a new password for the new
one, and save it in your password manager:

```bash
keyring set nbkp old-restic   # or old-borg
keyring set nbkp new-borg     # or new-restic
```

### 4. Mark the folders

By itself, `nbkp init -c ~/nbkp-migration` only shows what it finds. This config
has the paths of the volumes and not which drives they are, so check that both
drives are the right ones, and name them:

```bash
nbkp init -c ~/nbkp-migration --volume old-drive --volume new-drive \
  --volume laptop --allow-system-disk laptop
```

```text
old-drive (/Volumes/old-backups)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created restic/.nbkp-src (marks a source)
laptop (/Users/robin)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created migration/from-restic (folder)
  …
new-drive (/Volumes/new-backups)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created borg (folder)
  ✓ created borg/.nbkp-dst (marks a destination)
```

### 5. Create the new repository

```bash
nbkp preflight troubleshoot -c ~/nbkp-migration
```

It finds no repository on the new drive, and prints the command that creates
one. Run it, and check:

```bash
nbkp preflight check -c ~/nbkp-migration
nbkp ordering graph -c ~/nbkp-migration
```

```text
old-borg
└── restore-from-borg -> from-borg (reflink)
    └── borg-to-restic -> new-restic-folder
old-restic
└── restore-from-restic -> from-restic (reflink)
    └── restic-to-borg -> new-borg-folder
```

### 6. Run it, and compare

```bash
nbkp run -c ~/nbkp-migration
```

```text
old-borg
└── ✓ restore-from-borg -> from-borg (reflink)
    └── ✓ borg-to-restic -> new-restic-folder
old-restic
└── ✓ restore-from-restic -> from-restic (reflink)
    └── ✓ restic-to-borg -> new-borg-folder
```

A migration is done once the new repository gives the files back. Restore them
from it, and compare them with the stage:

```bash
mkdir ~/from-new && cd ~/from-new

# From the new Borg repository
nbkp services exec new-borg -c ~/nbkp-migration -- \
  borg --repo /Volumes/new-backups/borg/repository extract restic-to-borg
diff -r ~/migration/from-restic/latest/ ~/from-new

# Or from the new restic repository
nbkp services exec new-restic -c ~/nbkp-migration -- \
  restic --repo /Volumes/new-backups/restic/repository restore latest --target ~/from-new
diff -r ~/migration/from-borg/latest/ ~/from-new
```

`diff` prints nothing when they are the same, or names the
[system files](../config-reference.md#system-files) that nbkp leaves out. If you
changed nothing since the last backup, compare with your own folder too.

### 7. Bring older versions too

List what the old repository has:

```bash
restic --repo /Volumes/old-backups/restic/repository snapshots
borg --repo /Volumes/old-backups/borg/repository repo-list
```

In `syncs.yaml`, write the ID of a version in place of `latest` for restic, or
of `$(borg repo-list …)` for Borg, and run again. Each run empties the stage,
restores that version, takes a snapshot of it, and adds it to the new
repository.

**Go from the oldest to the newest**, as the new repository sorts them by the
date of their move. Do it for the few versions that matter. For a whole history,
keep the old repository instead: it has the real dates.

### 8. Clean up

Delete the stage, which is not encrypted, and the config:

```bash
rm -rf ~/migration ~/from-new ~/nbkp-migration
keyring del nbkp old-restic   # or old-borg
```

Keep the password in your password manager for as long as you keep the old
repository. Then point your usual backup to the new one: move the service, its
sync endpoint and the password of the new repository to your usual config. Its
next run records the repository in the `nbkp.lock` there. If you took the old
service out of that config, run this before:

```bash
nbkp lock --prune
```

**Did you put the migration in your usual config instead?** Its `nbkp.lock` then
has the new repository as a copy of the stage, and your usual sync stops, as it
backs up another folder. Accept it once, by the name of that sync:

```bash
nbkp lock --sync back-up-documents
```

## Where to go next

- **Other one-off jobs** work the same way: a command that fetches or converts,
  a stage with snapshots, and the syncs that need its result. The command can
  export an account that you are about to close, or unpack an old archive.
- **Why not copy directly:** two restic repositories have `restic copy`, and two
  Borg ones `borg transfer`, which also takes Borg 1 repositories and keeps the
  dates. Use these within one tool.
- **Choose between the two:**
  [restic or Borg 2](../related-projects.md#restic-or-borg-2).
