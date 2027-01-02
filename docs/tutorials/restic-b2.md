# Tutorial: backing up documents to Backblaze B2, encrypted with restic

For someone who wants a copy of their documents away from home that nobody else
can read, at no cost. You go from a password that you generate to a backup in a
Backblaze B2 bucket, then get the documents back from it.

[restic](https://restic.net/) encrypts and uploads, and keeps older versions.
nbkp runs it, and gives it the password. B2's first 10 GB are free. restic
compresses, and stores what several versions share only once, so that is often
enough for 10 GB of documents.

The commands are for a Mac. What differs on Linux is said along the way.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Know the limits](#know-the-limits)
- [Set it up](#set-it-up)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Create the bucket and its key](#2-create-the-bucket-and-its-key)
  - [3. Generate the encryption password](#3-generate-the-encryption-password)
  - [4. Give the secrets to nbkp](#4-give-the-secrets-to-nbkp)
  - [5. Describe the backup](#5-describe-the-backup)
  - [6. Mark your documents](#6-mark-your-documents)
  - [7. Create the repository](#7-create-the-repository)
  - [8. Preview, then run](#8-preview-then-run)
  - [9. Look at what Backblaze sees](#9-look-at-what-backblaze-sees)
  - [10. Get your documents back](#10-get-your-documents-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

```text
~/Documents ──► restic, which encrypts ──► a bucket of Backblaze B2
                                           └── a snapshot for each of the last
                                               7 days, 4 weeks and 12 months
```

Three secrets make it work. Each one is in your password manager, and nbkp has a
copy in your system's keyring:

| Secret | Comes from | Name in the keyring |
|---|---|---|
| The encryption password | you generate it | `documents-restic` |
| The `keyID` of the bucket's key | Backblaze | `b2-key-id` |
| The `applicationKey` of that key | Backblaze | `b2-key` |

There is no salt to make up: restic generates its own, and keeps it in the
repository.

<!-- BEGIN BACKUP GRAPH: documents-to-b2 (config: 0d10b25a9c2f3fde, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of documents-to-b2](../images/backup-graphs/documents-to-b2.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/487bca4e-e697-44a4-bf87-00b9e4a6e617>

<!-- END BACKUP GRAPH: documents-to-b2 -->

## Know the limits

| | What to expect |
|---|---|
| Edited files | always backed up: restic compares dates and sizes with what it stored last |
| Older versions | kept as `retention-rules` says. What happened between two runs is lost |
| Free storage | 10 GB, older versions included. Past that, uploads fail until you add a payment method |
| Deleted data | still takes space for the 30 days that step 2 sets |
| Reading a document | only with restic and your password. Backblaze's website cannot open it |
| A lost password | nobody can read the backup, ever |
| A thief of your computer's secrets | can read the backup and delete it. B2 keeps what was deleted for those 30 days |

## Set it up

### 1. Install the tools

```bash
brew install uv restic
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

On Linux, install restic with your package manager, and uv as
[its documentation](https://docs.astral.sh/uv/getting-started/installation/)
says. The rest is the same.

### 2. Create the bucket and its key

Create an account on [Backblaze](https://www.backblaze.com/cloud-storage), then:

1. Under **Buckets**, choose **Create a Bucket**. Make it **Private**. Its name
   is not encrypted, so let it say nothing about you.

2. Note the **Endpoint** of the bucket, such as
   `s3.us-west-004.backblazeb2.com`.

3. Under **Lifecycle Settings** of the bucket, choose to
   **keep prior versions for this number of days**, and enter 30. By default, B2
   keeps forever what restic deletes, and it fills your 10 GB. Those 30 days are
   also the time you have to undo what someone with your key deleted.

4. Under **Application Keys**, choose **Add a New Application Key**. Allow
   access to this bucket only, to read and write.

5. Put the `keyID` and the `applicationKey` in your password manager. Backblaze
   shows the second one only once.

### 3. Generate the encryption password

Let your password manager generate one, or:

```bash
openssl rand -base64 32
```

```text
q0YzT3xkq8m1VbqfV6m0w1C0sO3l8yQmZpXn2r5uJ7E=
```

Save it in your password manager, and keep a second copy that survives the loss
of this computer, such as on paper.

⚠️ **Without this password, nobody can read the backup.** Backblaze cannot help.

### 4. Give the secrets to nbkp

Each command asks for a secret. Paste it:

```bash
keyring set nbkp documents-restic   # the password of step 3
keyring set nbkp b2-key-id          # the keyID
keyring set nbkp b2-key             # the applicationKey
```

### 5. Describe the backup

Download the two files of
[config-examples/documents-to-b2/](../config-examples/documents-to-b2/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/documents-to-b2/{disks,syncs}.yaml
```

`disks.yaml` says where your documents are: the `Documents` folder of your home
folder.

In `syncs.yaml`, put your endpoint and the name of your bucket in `repository`.
Leave `repository-id` as it is until step 7. The other lines name the secrets,
and never hold them:

```yaml
b2-documents:
  type: restic
  repository: s3:https://s3.us-west-004.backblazeb2.com/my-bucket/documents
  repository-id: "90af9a3fe7" # yours comes in step 7
  credential-id: documents-restic # restic gets it as RESTIC_PASSWORD
  credentials:
    AWS_ACCESS_KEY_ID: b2-key-id
    AWS_SECRET_ACCESS_KEY: b2-key
```

The names start with `AWS` because restic reaches B2 through its S3 API, which
Amazon invented. You need no account there.

Check that nbkp finds the three secrets:

```bash
nbkp credentials keyring-status
```

### 6. Mark your documents

nbkp reads a folder only once a small marker file says that it is the right one.
So it never takes an empty folder for your documents, and then empties the copy:

```bash
nbkp init --volume laptop --allow-system-disk laptop
```

```text
laptop (/Users/robin)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created Documents/.nbkp-src (marks a source)
```

`--allow-system-disk` confirms that the files really are on the computer's own
disk, and not on a drive that you forgot to plug in.

The first run records the ids beside the config, in `nbkp.lock`. Keep that file
with the config.

### 7. Create the repository

A repository is what restic calls the place that holds your backups. Create it
once:

```bash
nbkp services exec b2-documents -- restic init
```

```text
created restic repository 90af9a3fe7 at …

Please note that knowledge of your password is required to access
the repository. Losing your password means that your data is
irrecoverably lost.
```

nbkp gave restic the password from your keyring, so restic did not ask for it.
**Write the id it printed**, here `90af9a3fe7`, in the service in `syncs.yaml`:

```yaml
  repository-id: "90af9a3fe7"
```

nbkp compares it with the repository at the address before each backup. So if
the address ever leads to another repository, the sync stops and says so,
instead of starting a second history there. Keep the quotes: some ids look like
numbers.

Then check everything, without copying anything:

```bash
nbkp preflight check
```

### 8. Preview, then run

```bash
nbkp run --dry-run --progress overall   # says how much it would upload
nbkp run
```

```text
documents
└── ✓ documents-to-b2 -> b2-documents
```

The first run uploads everything. The next ones upload what changed.

On a Mac, the system may ask whether your terminal can read the Documents
folder, and whether nbkp can read its secrets. Allow both.

### 9. Look at what Backblaze sees

Your side of it:

```bash
nbkp services exec b2-documents -- restic snapshots
nbkp services exec b2-documents -- restic ls latest
```

```text
/letter.txt
/taxes
/taxes/2026.txt
```

Backblaze's side is on its website, under **Browse Files**: folders called
`data`, `index`, `keys` and `snapshots`, with files whose names are long
numbers. It sees how much you store and when you back up, and neither a name nor
a word of your documents. The
[reference](../config-reference.md#what-the-storage-can-see) has the full list.

### 10. Get your documents back

Try this now, while you do not need it. It writes to a new folder:

```bash
nbkp services exec b2-documents -- restic restore latest --target ~/restored
diff -r ~/Documents ~/restored
```

`diff` names only the files that nbkp leaves out, such as `.nbkp-src` and
`.DS_Store`. Delete `~/restored` afterwards: it is not encrypted.

To get one folder as it was a while ago, take the ID of a snapshot from
`restic snapshots`:

```bash
nbkp services exec b2-documents -- restic restore 74e3539c --include /taxes --target ~/restored
```

**On a new computer**, do steps 1, 4, 5 and 6 with the same secrets, and skip
step 7: the repository exists. Then restore as above.

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **Stay under 10 GB:** `restic stats --mode raw-data` tells the size, run as
  the commands above. To store less, lower `retention-rules`, or
  [exclude folders](../config-reference.md#syncsslug--restic-sync).
- **Use another storage**, or share a repository between computers:
  [encrypted backups with restic](../usage.md#encrypted-backups-with-restic).
- **Keep a second copy with another provider:**
  [on kDrive](rclone-crypt-kdrive.md) or [on MEGA](restic-mega.md).
