# Tutorial: backing up documents to a free MEGA account, encrypted with restic

For someone who wants a copy of their documents away from home that nobody else
can read, in a free MEGA account. You go from a password that you generate to a
backup on MEGA, then get the documents back from it.

[restic](https://restic.net/) encrypts, and keeps older versions. It does not
know MEGA, so it goes through [rclone](https://rclone.org/), which does. nbkp
runs them, and gives them their passwords.

For photos that you want to open and share on MEGA, follow
[the other MEGA tutorial](mega.md), which does not encrypt them.

The commands are for a Mac. What differs on Linux is said along the way.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Know the limits](#know-the-limits)
- [Set it up](#set-it-up)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Create the MEGA account](#2-create-the-mega-account)
  - [3. Generate the encryption password](#3-generate-the-encryption-password)
  - [4. Connect rclone to MEGA](#4-connect-rclone-to-mega)
  - [5. Describe the backup](#5-describe-the-backup)
  - [6. Mark your documents](#6-mark-your-documents)
  - [7. Create the repository](#7-create-the-repository)
  - [8. Preview, then run](#8-preview-then-run)
  - [9. Look at what MEGA sees](#9-look-at-what-mega-sees)
  - [10. Get your documents back](#10-get-your-documents-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

```text
~/Documents ──► restic, which encrypts ──► rclone ──► MEGA, folder documents
                                                      └── a snapshot for each of
                                                          the last 7 days,
                                                          4 weeks and 12 months
```

**MEGA encrypts too**, with a key that comes from your MEGA password. Here,
restic encrypts first, with a password that MEGA never has. So someone who gets
into your MEGA account still cannot read your documents.

**Why restic, and not rclone alone:** through rclone, MEGA gives neither the
date nor a checksum of a file. A document that changes and keeps its size would
look the same, and its new version would never be uploaded. restic compares with
its own record of each file, and does not have to ask MEGA. rclone's `crypt` can
be made to work too, with [one more remote](rclone-crypt-mega.md), but keeps no
older versions.

| Secret | Comes from | Where it ends up |
|---|---|---|
| The encryption password | you generate it | in your keyring, as `documents-restic` |
| The password of the MEGA account | MEGA | in rclone's configuration |
| The password of rclone's configuration | you generate it | in your keyring, as `rclone-config` |

There is no salt to make up: restic generates its own, and keeps it in the
repository.

<!-- BEGIN BACKUP GRAPH: documents-to-mega-restic (config: 3145863ee43f611f, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of documents-to-mega-restic](../images/backup-graphs/documents-to-mega-restic.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/8ffd821b-dffc-45c6-a6d4-0f729a5e706f>

<!-- END BACKUP GRAPH: documents-to-mega-restic -->

## Know the limits

| | What to expect |
|---|---|
| Edited files | backed up: restic compares dates and sizes with what it stored last |
| Older versions | kept as `retention-rules` says. What happened between two runs is lost |
| Free storage | older versions count, and so does MEGA's rubbish bin, where what restic deletes goes. `rclone cleanup mega:` empties it |
| Sign-ins | rclone signs in several times for each run, and MEGA blocks accounts that do so too often. Run it once a day at most |
| Two-factor authentication | does not work with rclone here |
| An account nobody uses | can be closed by MEGA. Sign in now and then |
| Support for MEGA | comes from rclone, and not from MEGA or restic. Check the repository now and then, as at the end of step 9 |
| Reading a document | only with restic, rclone and your password. MEGA's website and apps cannot open it |
| A lost password | nobody can read the backup, ever |

## Set it up

### 1. Install the tools

```bash
brew install uv rclone restic
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

On Linux, install rclone and restic with your package manager, and uv as
[its documentation](https://docs.astral.sh/uv/getting-started/installation/)
says. The rest is the same.

### 2. Create the MEGA account

Create a free account on [MEGA](https://mega.io), with a password from your
password manager, and sign in once in a browser. rclone cannot sign in to an
account that never did. Look at how much storage you have, as MEGA changes it
from time to time.

Leave two-factor authentication off for this account: rclone would need a new
code each time it signs in. That is why an account for the backup alone is
better than your own.

### 3. Generate the encryption password

Let your password manager generate one, or:

```bash
openssl rand -base64 32
```

```text
q0YzT3xkq8m1VbqfV6m0w1C0sO3l8yQmZpXn2r5uJ7E=
```

Save it in your password manager, and keep a second copy that survives the loss
of this computer, such as on paper. Then give it to nbkp:

```bash
keyring set nbkp documents-restic
```

⚠️ **Without this password, nobody can read the backup.** MEGA cannot help.

### 4. Connect rclone to MEGA

rclone keeps the password of the account in its configuration, so encrypt that
first. It asks for a new password:

```bash
rclone config encryption set
keyring set nbkp rclone-config   # the same password, for nbkp
```

If you already use rclone with an encrypted configuration, store its password
with the second command alone.

Then add the account:

```bash
rclone config
```

| rclone asks | Answer |
|---|---|
| `e/n/d/r/c/s/q>` | `n`, for a new remote |
| `name>` | `mega` |
| `Storage>` | `mega` |
| `user>` | the address of the account |
| `Option pass.` | `y`, then paste the password of the account, twice |
| `Option 2fa.` | Enter |
| `Edit advanced config?` | `n` |
| `Keep this "mega" remote?` | `y` |

Then `q`, and check that it signs in:

```bash
rclone about mega:
```

It prints how much storage the account has, and how much is free.

### 5. Describe the backup

Download the two files of
[config-examples/documents-to-mega-restic/](../config-examples/documents-to-mega-restic/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/documents-to-mega-restic/{disks,syncs}.yaml
```

`disks.yaml` says where your documents are: the `Documents` folder of your home
folder.

`syncs.yaml` needs no change until step 7. It names the secrets, and never holds
them:

```yaml
mega-documents:
  type: restic
  repository: rclone:mega:documents # the folder documents of the remote mega
  repository-id: "90af9a3fe7" # yours comes in step 7
  credential-id: documents-restic # the password of step 3
  credentials:
    RCLONE_CONFIG_PASS: rclone-config # the password of step 4
```

Check that nbkp finds both secrets:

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
nbkp services exec mega-documents -- restic init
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
└── ✓ documents-to-mega -> mega-documents
```

The first run uploads everything. The next ones upload what changed.

On a Mac, the system may ask whether your terminal can read the Documents
folder, and whether nbkp can read its secrets. Allow both.

### 9. Look at what MEGA sees

Your side of it:

```bash
nbkp services exec mega-documents -- restic snapshots
nbkp services exec mega-documents -- restic ls latest
```

```text
/letter.txt
/taxes
/taxes/2026.txt
```

On MEGA's website, the folder `documents` has folders called `data`, `index`,
`keys` and `snapshots`, with files whose names are long numbers. Do not move or
delete any of them: each holds a part of many documents.

Check that the repository is complete, and that a part of what it holds can be
read. The second command downloads that part:

```bash
nbkp services exec mega-documents -- restic check
nbkp services exec mega-documents -- restic check --read-data-subset=5%
```

```text
no errors were found
```

### 10. Get your documents back

Try this now, while you do not need it. It writes to a new folder:

```bash
nbkp services exec mega-documents -- restic restore latest --target ~/restored
diff -r ~/Documents ~/restored
```

`diff` names only the files that nbkp leaves out, such as `.nbkp-src` and
`.DS_Store`. Delete `~/restored` afterwards: it is not encrypted.

To get one folder as it was a while ago, take the ID of a snapshot from
`restic snapshots`:

```bash
nbkp services exec mega-documents -- restic restore 74e3539c --include /taxes --target ~/restored
```

**On a new computer**, do steps 1 and 3 to 6 with the same secrets, without
generating the one of step 3 again, and skip step 7: the repository exists. Then
restore as above.

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **Keep fewer versions, or leave folders out:**
  [the reference of restic syncs](../config-reference.md#syncsslug--restic-sync).
- **Keep a second copy with another provider:** [on Backblaze B2](restic-b2.md)
  or [on kDrive](rclone-crypt-kdrive.md).
