# Tutorial: copying documents to MEGA, encrypted with rclone crypt

For someone who wants a copy of their documents in a free MEGA account,
encrypted with a password that MEGA never has. You go from a password and a salt
that you generate to an encrypted folder on MEGA, then get the documents back
from it.

⚠️ **MEGA with rclone alone is only good for adding new files**, not for files
that can be modified. MEGA gives rclone neither the date nor a checksum of a
file, so rclone can only compare sizes. Change `Total: 1500` to `Total: 1700` in
a file, and its size stays the same: rclone takes it for unchanged, and MEGA
keeps the old version, without an error. This tutorial adds a third remote,
`hasher`, which remembers the checksums. Do not leave it out.

**For most people, [restic is the better choice for MEGA](restic-mega.md)**: it
needs no checksums to remember, and keeps older versions. Follow this one if you
want a mirror, with each document as a file of its own that rclone can read.

For photos that you want to open and share on MEGA, follow
[the other MEGA tutorial](mega.md), which does not encrypt them.

The commands are for a Mac. What differs on Linux is said along the way.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Know the limits](#know-the-limits)
- [Set it up](#set-it-up)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Generate the password and the salt](#2-generate-the-password-and-the-salt)
  - [3. Encrypt rclone's configuration](#3-encrypt-rclones-configuration)
  - [4. Connect rclone to MEGA](#4-connect-rclone-to-mega)
  - [5. Add the encryption, with the password and the salt](#5-add-the-encryption-with-the-password-and-the-salt)
  - [6. Add the checksums](#6-add-the-checksums)
  - [7. Describe the backup](#7-describe-the-backup)
  - [8. Mark your documents](#8-mark-your-documents)
  - [9. Preview, then run](#9-preview-then-run)
  - [10. Look at what MEGA sees](#10-look-at-what-mega-sees)
  - [11. Get your documents back](#11-get-your-documents-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

```text
~/Documents
    │
    ▼
documents-checked      a hasher remote: remembers the checksum of each file
    │
    ▼
documents-encrypted    a crypt remote: has the password and the salt
    │
    ▼
mega                   your account: gets names and contents that say nothing
```

MEGA encrypts too, with a key that comes from your MEGA password. Here, rclone
encrypts first, so someone who gets into your MEGA account still cannot read
your documents.

You need four values, and each has its place:

| Value | Where it ends up | If you lose it |
|---|---|---|
| The encryption password | in rclone's configuration, as `password` | nobody can read the copy |
| The salt | in rclone's configuration, as `password2` | nobody can read the copy |
| The password of the MEGA account | in rclone's configuration | recover it with MEGA |
| The password of rclone's configuration | in your system's keyring, as `rclone-config` | write the configuration again |

rclone makes the encryption key from the password and the salt together. The
salt makes the key yours alone, even if someone else has the same password.

<!-- BEGIN BACKUP GRAPH: documents-to-mega (config: f0e644d0785d8b75, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of documents-to-mega](../images/backup-graphs/documents-to-mega.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/5bcc1a79-4134-418d-9788-a172ea028a16>

<!-- END BACKUP GRAPH: documents-to-mega -->

## Know the limits

MEGA is the provider with the most of them here. If you can choose, kDrive and
B2 are simpler.

| | What to expect |
|---|---|
| Edited files | copied only thanks to the checksums that `hasher` remembers. rclone calls it experimental |
| Files over 1 GB | the same, until the checksums are lost. Then an edit that keeps the size is missed |
| Lost checksums, or a new computer | the next run downloads every file once |
| Dates | lost: a restored file has the date of its upload |
| Older versions | none that you can count on. MEGA moves deleted files to its rubbish bin, under encrypted names |
| A file you damage or delete | is damaged or deleted on MEGA at the next run |
| Free storage | the rubbish bin counts too. `rclone cleanup mega:` empties it |
| Sign-ins | rclone signs in several times for each run, and MEGA blocks accounts that do so too often. Run it once a day at most |
| Two-factor authentication | does not work with rclone here |
| An account nobody uses | can be closed by MEGA. Sign in now and then |
| Reading a document | only with rclone, your password and your salt. MEGA's website and apps cannot open it |
| A lost password or salt | nobody can read the copy, ever |

## Set it up

### 1. Install the tools

```bash
brew install uv rclone
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

On Linux, install rclone with your package manager, and uv as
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
files that are already on MEGA need the ones they were encrypted with.

### 3. Encrypt rclone's configuration

rclone keeps the passwords and the salt in its configuration, only made hard to
read at a glance. Give nbkp a configuration of its own, and encrypt it before it
holds anything. It asks for a new password, the last value:

```bash
mkdir -p ~/.config/nbkp
export RCLONE_CONFIG=~/.config/nbkp/rclone.conf
rclone config encryption set
keyring set nbkp rclone-config   # the same password, for nbkp
```

Run the first two lines again in each new terminal where you use `rclone` by
hand.

### 4. Connect rclone to MEGA

Create a free account on [MEGA](https://mega.io), and sign in once in a browser:
rclone cannot sign in to an account that never did. Leave two-factor
authentication off, as rclone would need a new code each time it signs in. An
account for this copy alone is better than your own for that reason.

Then add it:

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

Then `q`. Create the folder, and see how much storage the account has:

```bash
rclone mkdir mega:documents
rclone about mega:
```

### 5. Add the encryption, with the password and the salt

`documents-encrypted` is a second remote, on top of a folder of the first one.
What you copy to it arrives encrypted in `mega:documents`:

```bash
rclone config
```

| rclone asks | Answer |
|---|---|
| `e/n/d/r/c/s/q>` | `n`, for a new remote |
| `name>` | `documents-encrypted` |
| `Storage>` | `crypt` |
| `remote>` | `mega:documents` |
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
remote = mega:documents
password = 3rR1xq…
password2 = Zk81mV…
```

The last two are your password and your salt in rclone's own notation, so they
do not look like what you pasted. Anyone can turn them back, which is why step 3
encrypts the file.

### 6. Add the checksums

`documents-checked` is a third remote, on top of the second. It holds no secret,
so one command is enough:

```bash
rclone config create documents-checked hasher \
  remote=documents-encrypted: hashes=sha256 auto_size=1G
```

```text
[documents-checked]
type = hasher
remote = documents-encrypted:
hashes = sha256
auto_size = 1G
```

When rclone uploads a file, it stores its checksum on this computer, and
compares with that on the next runs. With `auto_size`, it downloads a file whose
checksum it does not know, up to 1 GB, and computes it. So if the checksums are
lost, the next run downloads everything once, and misses no change.

### 7. Describe the backup

Download the two files of
[config-examples/documents-to-mega/](../config-examples/documents-to-mega/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/documents-to-mega/{disks,syncs}.yaml
```

`disks.yaml` says where your documents are: the `Documents` folder of your home
folder. `syncs.yaml` names the last of the three remotes, and where their
configuration is:

```yaml
mega-documents:
  type: rclone
  remote: documents-checked # which leads to the other two
  config-file: ~/.config/nbkp/rclone.conf
  credential-id: rclone-config # the keyring has the password of that file
```

The sync has `--checksum`. Without it, rclone would not use the checksums:

```yaml
documents-to-mega:
  type: rclone
  source: documents
  destination: mega-documents
  path: ""
  options:
    - --checksum
```

The password and the salt are not in nbkp's configuration, nor in its keyring.
Check that nbkp finds the one secret it needs:

```bash
nbkp credentials keyring-status
```

### 8. Mark your documents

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
✓ documents-to-mega: marked documents-encrypted:
```

`--allow-system-disk` confirms that the files really are on the computer's own
disk, and not on a drive that you forgot to plug in.

The first run records the ids beside the config, in `nbkp.lock`. Keep that file
with the config.

The marker on MEGA says which sync the folder belongs to. nbkp also stops when
it cannot find it, as with a wrong password: rclone would then take the folder
for an empty one, and upload everything once more.

### 9. Preview, then run

⚠️ A sync makes the folder on MEGA match yours. What you deleted from your
documents is deleted there too, and goes to the rubbish bin of MEGA.

```bash
nbkp preflight check
nbkp run --dry-run --progress overall
nbkp run
```

```text
documents
└── ✓ documents-to-mega -> mega-documents
```

The first run can take hours with thousands of small files. If you stop it, the
next run goes on with the files that are missing.

On a Mac, the system may ask whether your terminal can read the Documents
folder, and whether nbkp can read its secrets. Allow both.

To see the checksums at work, change a character of a text file without changing
its length, run again, and read what MEGA has:

```bash
nbkp run
nbkp services exec mega-documents -- rclone cat documents-encrypted:letter.txt
```

### 10. Look at what MEGA sees

Through the remote that encrypts, and through the one below it:

```bash
nbkp services exec mega-documents -- rclone lsf -R documents-encrypted:
nbkp services exec mega-documents -- rclone lsf -R mega:documents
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

The second list is also what MEGA's website shows. So it cannot open your
documents: only rclone can, with your password and your salt.

### 11. Get your documents back

Try this now, while you do not need it. It writes to a new folder:

```bash
nbkp services exec mega-documents -- rclone copy documents-encrypted: ~/restored
diff -r ~/Documents ~/restored
```

`diff` names only the files that nbkp makes or leaves out, such as `.nbkp-src`,
`.nbkp-dst` and `.DS_Store`. Delete `~/restored` afterwards: it is not
encrypted.

**On a new computer**, do steps 1 and 3 to 8 again, with the same password and
the same salt in step 5. The password of step 3 can be a new one. Then restore
as above, **before you run nbkp**: with an empty `Documents` folder, a run would
empty the copy too.

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **Keep older versions**, which a mirror does not have, with restic:
  [on MEGA](restic-mega.md) or [on Backblaze B2](restic-b2.md).
- **Use another provider:**
  [encrypted copies with rclone](../usage.md#encrypted-copies-with-rclone-crypt).
