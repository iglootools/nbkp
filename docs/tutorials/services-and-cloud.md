# Tutorial: documents, GitHub and a database, on a drive, a NAS and the cloud

For someone whose work is in several places: documents on a laptop, repositories
on GitHub, and a PostgreSQL database. You bring them all onto one drive, then
send them on from there to a NAS and, for the documents, to the cloud.

It takes more accounts than the other tutorials. For a first backup, take
[the one with a NAS](home-nas.md).

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Set it up](#set-it-up)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Describe the backup](#2-describe-the-backup)
  - [3. Give nbkp access to GitHub](#3-give-nbkp-access-to-github)
  - [4. Give nbkp access to the database](#4-give-nbkp-access-to-the-database)
  - [5. Connect rclone to the cloud](#5-connect-rclone-to-the-cloud)
  - [6. Look at the whole](#6-look-at-the-whole)
  - [7. Prepare the folders, and check](#7-prepare-the-folders-and-check)
  - [8. Preview, then run](#8-preview-then-run)
  - [9. See what happens when something is missing](#9-see-what-happens-when-something-is-missing)
  - [10. Get something back](#10-get-something-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

| From | To the drive | Then to |
|---|---|---|
| `~/documents` | with its last 30 versions | the NAS and the cloud |
| every GitHub repository of your account | as mirrors, new ones included | the NAS |
| the database `notes` | as a dump | the NAS |

<!-- BEGIN BACKUP GRAPH: backup-graph (config: 3e968e185603bb2e, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of backup-graph](../images/backup-graphs/backup-graph.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/6a159081-7ee3-4dc1-9a68-d2573b319e27>

<!-- END BACKUP GRAPH: backup-graph -->

- **The drive comes first, and the rest reads from it.** GitHub and the database
  are asked once, and the NAS and the cloud get the same version of the
  documents.
- **The drive keeps the versions.** The repositories and the dumps are in
  ordinary folders there, and nbkp takes a snapshot of them after each update.
  If a repository is emptied on GitHub, the one of yesterday is still there.

## Set it up

### 1. Install the tools

Install git, [rclone](https://rclone.org/install/) and PostgreSQL's client
tools, which have `pg_dump`, with your package manager. `pg_dump` has to be at
least as recent as the server. Then nbkp:

```bash
uv tool install 'nbkp[keyring,forge]'
uv tool install keyring
```

[Installation](../installation.md) says how to get uv, and the version of rsync
that nbkp takes.

### 2. Describe the backup

Download the two files of
[config-examples/backup-graph/](../config-examples/backup-graph/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/backup-graph/{disks,syncs}.yaml
```

- **In `disks.yaml`,** change the path of the drive, the path on the NAS and its
  SSH host, which has to accept your key without a password. The snapshots of
  the laptop and of the drive take APFS, XFS or btrfs.
- **In `syncs.yaml`,** change the address of the database and its name, and the
  `path` of `documents-to-cloud`: a bucket and a folder in it.

To leave a part out, delete its service, with the endpoints and the syncs that
use it. The rest still works.

### 3. Give nbkp access to GitHub

git copies the repositories over SSH, with the key that your account has. This
must greet you by name without asking anything:

```bash
ssh -T git@github.com
```

Listing the repositories takes a token, which only has to read.
[How to create one](../usage.md#github). Then store it:

```bash
keyring set nbkp github-token
```

### 4. Give nbkp access to the database

Create a user that can read everything and change nothing, here with the name
that the config has. On the server:

```bash
sudo -u postgres createuser --pwprompt nbkp
sudo -u postgres psql -c 'GRANT pg_read_all_data TO nbkp'
```

Store its password:

```bash
keyring set nbkp notes-db
```

[Databases](../usage.md#databases) has the same for MySQL and MariaDB.

### 5. Connect rclone to the cloud

Add the account under the name `b2`, which the config has, then encrypt rclone's
configuration, as it holds the key of the account:

```bash
rclone config                  # n for a new remote, named b2
rclone config encryption set   # asks for a new password
keyring set nbkp rclone-config # the same password
```

It works the same with any provider that rclone has. What is uploaded is not
encrypted: for that, see
[documents in the cloud](README.md#documents-in-the-cloud-encrypted).

### 6. Look at the whole

```bash
nbkp ordering graph
```

```text
github
└── github-to-drive -> drive-repositories
    └── snapshot-drive-repositories -> drive-repositories-in-place-snapshots (reflink, keep 30 last)
        └── repositories-to-nas -> nas-repositories
laptop-documents
└── snapshot-laptop-documents -> laptop-documents-in-place-snapshots (reflink, keep 10 last)
    └── documents-to-drive -> drive-documents (hard-link, keep 30 last)
        ├── documents-to-nas -> nas-documents
        └── documents-to-cloud -> cloud
notes-db
└── database-to-drive -> drive-databases
    └── snapshot-drive-databases -> drive-databases-in-place-snapshots (reflink, keep 30 last)
        └── databases-to-nas -> nas-databases
```

Nothing in the config says what comes first. nbkp works it out: a sync that
reads from a folder waits for the one that fills it.

### 7. Prepare the folders, and check

nbkp gives each drive and folder an id, in a small marker file, to tell it from
any other drive, and from the empty folder of a drive that is not plugged in.
Plug the drive in, then see what nbkp finds:

```bash
nbkp init
```

The config only has the paths of the volumes, so check that they are the right
ones, and name them:

```bash
nbkp init --volume laptop --allow-system-disk laptop
nbkp init --volume drive --volume nas
nbkp init --all          # the folder in the bucket
nbkp preflight check
```

`--allow-system-disk laptop` confirms that the documents really are on the
computer's own disk. If the folder in the bucket has files already, nbkp first
wants to know that it is the right one
([what it asks](../usage.md#mark-the-folders-on-cloud-storage)).

The first run records the ids beside the config, in `nbkp.lock`. Keep that file
with the config.

The check signs in to GitHub, the database and the cloud, so a wrong password
shows now.

### 8. Preview, then run

⚠️ A sync makes its destination match the source. What is in the folder of the
bucket and not in your documents is deleted there, so read the preview first:

```bash
nbkp run --dry-run
nbkp run
```

### 9. See what happens when something is missing

Away from the NAS, the three syncs that go to it are skipped, and everything
else is backed up:

```text
github
└── ✓ github-to-drive -> drive-repositories
    └── ✓ snapshot-drive-repositories -> drive-repositories-in-place-snapshots (reflink, keep 30 last)
        └── ⚠ repositories-to-nas -> nas-repositories
laptop-documents
└── ✓ snapshot-laptop-documents -> laptop-documents-in-place-snapshots (reflink, keep 10 last)
    └── ✓ documents-to-drive -> drive-documents (hard-link, keep 30 last)
        ├── ⚠ documents-to-nas -> nas-documents
        └── ✓ documents-to-cloud -> cloud
notes-db
└── ✓ database-to-drive -> drive-databases
    └── ✓ snapshot-drive-databases -> drive-databases-in-place-snapshots (reflink, keep 30 last)
        └── ⚠ databases-to-nas -> nas-databases
```

The NAS catches up on a later run. Without the drive, nothing leaves the laptop,
as everything goes through it.

### 10. Get something back

- **A document:** copy it from `documents/latest/` on the drive, or from an
  older version in `documents/snapshots/`.

- **A repository:** each is a mirror that git can clone from. Find it with
  `ls -R repositories`, then run `git clone <its path> restored`.

- **The database:** `pg_restore` reads the dump. Restore into a new database
  first:

  ```bash
  createdb notes-restored
  pg_restore --dbname notes-restored /mnt/drive/databases/notes.dump
  ```

An older version of the repositories or of the dumps is in `.nbkp-snapshots/` on
the drive.

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **See the same kinds of syncs without accounts of your own:**
  [the demo](demo.md) has a database, a git server and cloud storage in Docker.
