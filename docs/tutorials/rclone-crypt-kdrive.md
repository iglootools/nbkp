# Tutorial: copying documents to kDrive, encrypted with rclone crypt

For someone who wants a copy of their documents away from home that nobody else
can read, at no cost. You go from a password and a salt that you generate to an
encrypted folder on Infomaniak's kDrive, then get the documents back from it.

[rclone](https://rclone.org/) copies to kDrive, and its `crypt` remote encrypts
on the way. nbkp runs it, and gives it the password of its configuration. The
free plan of my kSuite has 15 GB of kDrive.

This is a mirror, with one version of each file. If you would rather have a
history of your documents, follow
[the same tutorial with restic](restic-b2.md).

The commands are for a Mac. What differs on Linux is said along the way.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Know the limits](#know-the-limits)
- [Set it up](#set-it-up)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Generate the password and the salt](#2-generate-the-password-and-the-salt)
  - [3. Encrypt rclone's configuration](#3-encrypt-rclones-configuration)
  - [4. Connect rclone to kDrive](#4-connect-rclone-to-kdrive)
  - [5. Add the encryption, with the password and the salt](#5-add-the-encryption-with-the-password-and-the-salt)
  - [6. Describe the backup](#6-describe-the-backup)
  - [7. Mark your documents](#7-mark-your-documents)
  - [8. Preview, then run](#8-preview-then-run)
  - [9. Look at what kDrive sees](#9-look-at-what-kdrive-sees)
  - [10. Get your documents back](#10-get-your-documents-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

```text
~/Documents ──► documents-encrypted ──► my-drive ──► kDrive, folder documents
                a crypt remote, which   a kdrive     └── names and contents
                has the password        remote           that say nothing
                and the salt
```

You generate three values, and each has its place:

| Value | Where it ends up | If you lose it |
|---|---|---|
| The encryption password | in rclone's configuration, as `password` | nobody can read the copy |
| The salt | in rclone's configuration, as `password2` | nobody can read the copy |
| The password of rclone's configuration | in your system's keyring, as `rclone-config` | write the configuration again |

rclone makes the encryption key from the password and the salt together. The
salt makes the key yours alone, even if someone else has the same password.

<!-- BEGIN BACKUP GRAPH: documents-to-kdrive (config: 2f92e447d60cfe4e, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of documents-to-kdrive](../images/backup-graphs/documents-to-kdrive.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/f34502d9-06e6-42ec-8c66-a4ee1aa0efe7>

<!-- END BACKUP GRAPH: documents-to-kdrive -->

## Know the limits

| | What to expect |
|---|---|
| Edited files | copied: kDrive keeps the date of each file, and rclone compares date and size. A file that changes and keeps both is missed, which takes a program that puts the old date back |
| Older versions | none that you can count on. kDrive's free plan keeps former versions and deleted files for 30 days, under encrypted names that are hard to search |
| A file you damage or delete | is damaged or deleted on kDrive at the next run |
| Free storage | 15 GB, its trash included |
| Many small files | slow: each one is a separate upload |
| Reading a document | only with rclone, your password and your salt. kDrive's website and apps cannot open it |
| A lost password or salt | nobody can read the copy, ever |
| The sign-in | is with your account, so rclone can reach the whole drive, and not only this folder |

Because kDrive keeps dates, this needs no remembered checksums, unlike
[the same setup on MEGA](rclone-crypt-mega.md).

## Set it up

### 1. Install the tools

```bash
brew install uv rclone
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

On Linux, install rclone 1.76 or later with your package manager, and uv as
[its documentation](https://docs.astral.sh/uv/getting-started/installation/)
says. The rest is the same.

### 2. Generate the password and the salt

Let your password manager generate two long passwords, or:

```bash
openssl rand -base64 32   # the password
openssl rand -base64 32   # the salt
```

```text
Jm0xw7b0v3G3cXw1b3M2m2w5mY8kq1F0uT9aRr4nLzI=
h7pQe2VvKx0cN6sD1yBf8uWq3tZr5jLm9oAaXgTiEUk=
```

Save both in one entry of your password manager: the first as its password, and
the second in a field named `salt`. Keep a second copy that survives the loss of
this computer, such as on paper.

⚠️ **Without both, nobody can read the copy, and you cannot change them later**:
files that are already on kDrive need the ones they were encrypted with.

### 3. Encrypt rclone's configuration

rclone keeps the password and the salt in its configuration, only made hard to
read at a glance. Give nbkp a configuration of its own, and encrypt it before it
holds anything. It asks for a new password, the third value:

```bash
mkdir -p ~/.config/nbkp
export RCLONE_CONFIG=~/.config/nbkp/rclone.conf
rclone config encryption set
keyring set nbkp rclone-config   # the same password, for nbkp
```

Run the first two lines again in each new terminal where you use `rclone` by
hand.

### 4. Connect rclone to kDrive

Create a free account on
[my kSuite](https://www.infomaniak.com/en/ksuite/myksuite), and open kDrive. The
number after `/drive/` in the address of the page is the ID of your drive:

```text
https://ksuite.infomaniak.com/…/kdrive/app/drive/1234567/files/…
```

Add it as `my-drive`. A browser opens, where you sign in and allow rclone:

```bash
rclone config create my-drive kdrive drive_id=1234567
rclone mkdir my-drive:documents
rclone lsf my-drive:
```

```text
documents/
```

### 5. Add the encryption, with the password and the salt

`documents-encrypted` is a second remote, on top of a folder of the first one.
What you copy to it arrives encrypted in `my-drive:documents`:

```bash
rclone config
```

| rclone asks | Answer |
|---|---|
| `e/n/d/r/c/s/q>` | `n`, for a new remote |
| `name>` | `documents-encrypted` |
| `Storage>` | `crypt` |
| `remote>` | `my-drive:documents` |
| `filename_encryption>` | Enter, for `standard` |
| `directory_name_encryption>` | Enter, for `true` |
| `Option password.` | `y`, then paste **the password**, twice |
| `Option password2.` | `y`, then paste **the salt**, twice |
| `Edit advanced config?` | `n` |
| `Keep this "documents-encrypted" remote?` | `y` |

Then `q`. The result is:

```bash
rclone config show documents-encrypted
```

```text
[documents-encrypted]
type = crypt
remote = my-drive:documents
password = 3rR1xq…
password2 = Zk81mV…
```

The last two are your password and your salt in rclone's own notation, so they
do not look like what you pasted. Anyone can turn them back, which is why step 3
encrypts the file.

### 6. Describe the backup

Download the two files of
[config-examples/documents-to-kdrive/](../config-examples/documents-to-kdrive/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/documents-to-kdrive/{disks,syncs}.yaml
```

`disks.yaml` says where your documents are: the `Documents` folder of your home
folder.

`syncs.yaml` names the remote that encrypts, and where its configuration is:

```yaml
kdrive-documents:
  type: rclone
  remote: documents-encrypted # and not my-drive, which would not encrypt
  config-file: ~/.config/nbkp/rclone.conf
  credential-id: rclone-config # the keyring has the password of that file
```

The password and the salt are not in nbkp's configuration, nor in its keyring.
Check that nbkp finds the one secret it needs:

```bash
nbkp credentials keyring-status
```

### 7. Mark your documents

nbkp reads a folder only once a small marker file says that it is the right one.
So it never takes an empty folder for your documents, and then empties the copy:

```bash
nbkp init --volume laptop --allow-system-disk laptop
nbkp init --all    # the folder in the cloud
```

```text
laptop (/Users/robin)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created Documents/.nbkp-src (marks a source)
Cloud folders
✓ documents-to-kdrive: marked documents-encrypted:
```

`--allow-system-disk` confirms that the files really are on the computer's own
disk, and not on a drive that you forgot to plug in.

The first run records the ids beside the config, in `nbkp.lock`. Keep that file
with the config.

The marker on kDrive says which sync the folder belongs to. nbkp also stops when
it cannot find it, as with a wrong password: rclone would then take the folder
for an empty one, and upload everything once more.

### 8. Preview, then run

⚠️ A sync makes the folder on kDrive match yours. What you deleted from your
documents is deleted there too, and goes to the trash of kDrive.

```bash
nbkp preflight check
nbkp run --dry-run --progress overall
nbkp run
```

```text
documents
└── ✓ documents-to-kdrive -> kdrive-documents
```

The first run can take hours with thousands of small files. If you stop it, the
next run goes on with the files that are missing.

On a Mac, the system may ask whether your terminal can read the Documents
folder, and whether nbkp can read its secrets. Allow both.

### 9. Look at what kDrive sees

Through the remote that encrypts, and through the one below it:

```bash
nbkp services exec kdrive-documents -- rclone lsf -R documents-encrypted:
nbkp services exec kdrive-documents -- rclone lsf -R my-drive:documents
```

```text
.nbkp-dst
letter.txt
taxes/
taxes/2026.txt
```

```text
8k4elvf415cukvd3bcsbcu3r08/
jkm6jc7cnn16rk9q8nigsuu88k
uknnii13lp17vqo2nqiqtsif1k
8k4elvf415cukvd3bcsbcu3r08/2er51cgi21ttgmd5skhbslbu20
```

The second list is also what kDrive's website shows. Infomaniak sees how many
files and folders you have, their sizes and dates, and neither a name nor a word
of your documents. That also means that kDrive's website cannot open them: only
rclone can, with your password and your salt.

kDrive keeps a checksum of what it received. So rclone can also check that every
file is intact, without downloading it:

```bash
nbkp services exec kdrive-documents -- \
  rclone cryptcheck ~/Documents documents-encrypted: --one-way --exclude '.nbkp-*' --exclude .DS_Store
```

It says `0 differences found`.

Of files over 20 MiB, it only compares the size, and says how many
`hashes could not be checked`. rclone uploads those in pieces, and kDrive gives
no checksum for them. To compare their contents too, download them:

```bash
nbkp services exec kdrive-documents -- \
  rclone check ~/Documents documents-encrypted: --one-way --download --min-size 20M --exclude '.nbkp-*'
```

### 10. Get your documents back

Try this now, while you do not need it. It writes to a new folder:

```bash
nbkp services exec kdrive-documents -- rclone copy documents-encrypted: ~/restored
diff -r ~/Documents ~/restored
```

`diff` names only the files that nbkp makes or leaves out, such as `.nbkp-src`,
`.nbkp-dst` and `.DS_Store`. Delete `~/restored` afterwards: it is not
encrypted.

**On a new computer**, do steps 1 and 3 to 7 again, with the same password and
the same salt in step 5. The password of step 3 can be a new one. Then restore
as above, **before you run nbkp**: with an empty `Documents` folder, a run would
empty the copy too.

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **Use another provider**, or a server that runs the copy:
  [encrypted copies with rclone](../usage.md#encrypted-copies-with-rclone-crypt).
- **Keep a history of your documents**, which a mirror does not have:
  [on Backblaze B2](restic-b2.md), with restic.
