# Tutorial: a server that cannot lose your backup, with Borg 2

For someone with a laptop and a Linux server at home, who wants a backup that
survives the theft of the laptop, or malware on it. The laptop can add to the
backup, and the server refuses to let it delete anything.

⚠️ **Borg 2 is a beta. Do not make this your only backup.** A bug can damage the
repository, and the next beta may not read it. Keep another backup of the same
documents, made with another tool, such as
[restic on Backblaze B2](restic-b2.md).

[Borg 2](https://www.borgbackup.org/) encrypts, and keeps older versions. nbkp
runs it, and gives it the passphrase.

The commands are for a Mac with an Apple chip, and a server with Debian 13 or
Ubuntu 24.04. What differs elsewhere is said along the way.

<!-- toc -->
**On this page**

- [What you will have](#what-you-will-have)
- [Know the limits](#know-the-limits)
- [Set it up](#set-it-up)
  - [1. Install the tools](#1-install-the-tools)
  - [2. Create a key for the backup alone](#2-create-a-key-for-the-backup-alone)
  - [3. Give it an account on the server](#3-give-it-an-account-on-the-server)
  - [4. Name the server](#4-name-the-server)
  - [5. Generate the passphrase](#5-generate-the-passphrase)
  - [6. Describe the backup](#6-describe-the-backup)
  - [7. Create the repository, then close the door](#7-create-the-repository-then-close-the-door)
  - [8. Preview, then run](#8-preview-then-run)
  - [9. Try to destroy it](#9-try-to-destroy-it)
  - [10. Delete the old versions, on the server](#10-delete-the-old-versions-on-the-server)
  - [11. Get your documents back](#11-get-your-documents-back)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## What you will have

```text
~/Documents ──► Borg 2, which encrypts ──► SSH, with a key ──► your server
                                           that only adds      └── an archive
                                                                   for each run
```

**Why Borg for this:** Borg is on the server too, and looks at each request. An
SSH key can then be limited to one command, `borg serve`, which accepts new
archives and deletes none. With restic, that takes a server program of its own,
which has to be running and reachable.

| Secret | Comes from | Where it ends up |
|---|---|---|
| The passphrase of the backup | you generate it | in your keyring, as `documents-borg` |
| The SSH key of the backup | `ssh-keygen` | in `~/.ssh/borg-backup` |

<!-- BEGIN BACKUP GRAPH: documents-to-borg-server (config: 859af3f7b7b593dc, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of documents-to-borg-server](../images/backup-graphs/documents-to-borg-server.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/51efb0f8-ffed-48d5-8593-7910004c14bd>

<!-- END BACKUP GRAPH: documents-to-borg-server -->

## Know the limits

| | What to expect |
|---|---|
| A thief of your laptop | can read the backup, as the laptop has the passphrase, and add to it. They cannot delete from it |
| Your own account on the server | must not be open to the laptop without a password, or the thief uses that one |
| Old versions | the laptop cannot delete them either. You do it on the server, as in step 10 |
| A fire, or a burglary | can take the laptop and the server. Keep a copy elsewhere |
| Another version of Borg 2 | nbkp takes 2.0.0b25 and later. Read [its release notes](https://github.com/borgbackup/borg/releases) before you install one, as it may not read your repository |
| A lost passphrase | nobody can read the backup, ever |

## Set it up

### 1. Install the tools

On the laptop:

```bash
brew install uv
uv tool install 'nbkp[keyring]'
uv tool install keyring
```

Homebrew has Borg 1 only, so get Borg 2 from its own releases:

```bash
curl -fLO https://github.com/borgbackup/borg/releases/download/2.0.0b25/borg-macos-15-arm64-gh.tgz
gh attestation verify borg-macos-15-arm64-gh.tgz -R borgbackup/borg
mkdir -p ~/.local/borg2 ~/.local/bin
tar -xzf borg-macos-15-arm64-gh.tgz -C ~/.local/borg2 --strip-components=1
ln -s ~/.local/borg2/borg.exe ~/.local/bin/borg
```

The second line needs [GitHub's `gh`](https://cli.github.com), and checks that
the file comes from Borg's project. For a Mac with an Intel chip, take
`borg-macos-15-x86_64-gh.tgz`, and for a Linux laptop the file of the server,
below.

If you use Borg 1 too, name the last link `borg2`, add `program: borg2` to the
sync in step 6, and write `borg2` for `borg` in the commands of this page.

On the server, the same file for Linux. Check it in the same way, on the laptop
if the server has no `gh`:

```bash
curl -fLO https://github.com/borgbackup/borg/releases/download/2.0.0b25/borg-linux-glibc239-x86_64-gh.tgz
sudo mkdir -p /opt/borg2
sudo tar -xzf borg-linux-glibc239-x86_64-gh.tgz -C /opt/borg2 --strip-components=1
sudo ln -s /opt/borg2/borg.exe /usr/local/bin/borg
```

Both should answer with a version of Borg 2:

```bash
borg --version
```

### 2. Create a key for the backup alone

On the laptop:

```bash
ssh-keygen -t ed25519 -N '' -C laptop-borg -f ~/.ssh/borg-backup
cat ~/.ssh/borg-backup.pub
```

It has no passphrase, so that a scheduled run works. What it can do is limited
on the server instead.

### 3. Give it an account on the server

On the server, create an account that has nothing else, and its folder:

```bash
sudo useradd --create-home --shell /bin/sh borg-backup
sudo install -d -m 700 -o borg-backup -g borg-backup /srv/borg /home/borg-backup/.ssh
sudoedit /home/borg-backup/.ssh/authorized_keys
```

Put this in the file, on one line, with the key that step 2 printed in place of
`ssh-ed25519 AAAA…`:

```text
command="borg serve --rest --restrict-to-path /srv/borg",restrict ssh-ed25519 AAAA… laptop-borg
```

Whatever the laptop asks for with that key, the server runs this command. It
still accepts deletions, as Borg cannot create a repository without them. Step 7
closes that.

### 4. Name the server

On the laptop, in `~/.ssh/config`, with the address of your server:

```text
Host borg-server
    HostName server.local
    User borg-backup
    IdentityFile ~/.ssh/borg-backup
    IdentitiesOnly yes
```

`IdentitiesOnly` keeps SSH from offering your usual key, which could open more.
Connect once, to accept the key of the server:

```bash
ssh borg-server
```

There is no shell: Borg answers with an error, and the connection closes.

### 5. Generate the passphrase

Let your password manager generate one, or:

```bash
openssl rand -base64 32
```

Save it in your password manager, and keep a second copy that survives the loss
of this computer, such as on paper. Then give it to nbkp:

```bash
keyring set nbkp documents-borg
```

⚠️ **Without this passphrase, nobody can read the backup.**

### 6. Describe the backup

Download the two files of
[config-examples/documents-to-borg-server/](../config-examples/documents-to-borg-server/):

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/documents-to-borg-server/{disks,syncs}.yaml
```

`disks.yaml` says where your documents are: the `Documents` folder of your home
folder. `syncs.yaml` needs no change:

```yaml
borg-server:
  type: borg
  repository: ssh://borg-server//srv/borg/documents
  credential-id: documents-borg
```

Then mark the folder, so that nbkp never takes an empty one for your documents:

```bash
nbkp init --volume laptop --allow-system-disk laptop
```

```text
laptop (/Users/robin)
  ✓ created .nbkp-vol (marks the volume)
  ✓ created Documents/.nbkp-src (marks a source)
```

The first run records the ids beside the config, in `nbkp.lock`. Keep that file
with the config. It records the id of the repository too. So if the address ever
leads to another one, the sync stops and says so, instead of starting a second
history there.

### 7. Create the repository, then close the door

Create the repository, once:

```bash
nbkp services exec borg-server -- borg repo-create --encryption aes256-ocb
```

Now have the server refuse to delete. In
`/home/borg-backup/.ssh/authorized_keys` there, add `--permissions=no-delete`:

```text
command="borg serve --rest --permissions=no-delete --restrict-to-path /srv/borg",restrict ssh-ed25519 AAAA… laptop-borg
```

Back on the laptop, check everything, without copying anything:

```bash
nbkp preflight check
```

It warns that Borg 2 is a beta, and does so at each run.

### 8. Preview, then run

```bash
nbkp run --dry-run --progress overall
nbkp run
```

```text
documents
└── ✓ documents-to-server -> borg-server
```

The first run sends everything. The next ones send what changed. Look at what
the server has:

```bash
nbkp services exec borg-server -- borg repo-list
```

```text
71b57e78  Fri, 2027-01-01 21:29:09 -0500  documents-to-server  nbkp        robin  laptop
1d957be7  Fri, 2027-01-01 21:29:17 -0500  documents-to-server  nbkp        robin  laptop
```

### 9. Try to destroy it

Do what a thief would, with an archive of your own list:

```bash
nbkp services exec borg-server -- borg delete aid:1d957be7
```

```text
PermissionDenied: archives/1d957be7… -> archives/1d957be7….del
```

`borg repo-list` still shows it. If yours is gone, go back to step 7: the server
does not refuse yet.

### 10. Delete the old versions, on the server

nbkp does not do it here, as the laptop may not: there are no `retention-rules`
in `syncs.yaml`. Now and then, sign in to the server with your own account, and
look at the list first. Someone with your laptop could add many archives, for
the rules below to delete the good ones:

```bash
sudo -iu borg-backup
export BORG_REPO=/srv/borg/documents
borg repo-list
borg prune --dry-run --list --group-by "" --keep-daily 7 --keep-weekly 4 --keep-monthly 12
borg prune --list --group-by "" --keep-daily 7 --keep-weekly 4 --keep-monthly 12
borg compact
```

Borg asks for the passphrase of step 5. Do not store it on the server, which
could then read your documents. `compact` is what frees the space.

### 11. Get your documents back

Try this now, while you do not need it. Borg writes to the folder you are in:

```bash
mkdir ~/restored && cd ~/restored
nbkp services exec borg-server -- borg extract aid:1d957be7
diff -r ~/Documents ~/restored
```

`diff` names only the files that nbkp leaves out, such as `.nbkp-src` and
`.DS_Store`. Delete `~/restored` afterwards: it is not encrypted.

For one folder, name it: `borg extract aid:1d957be7 taxes`.

**On a new computer**, do steps 1, 2, 4, 5 and 6 with the same passphrase, and
add its new key on the server as in step 7. The repository exists. Then restore
as above, and remove the old key from the server.

## Where to go next

- **Run it by itself:** [scheduled runs](../usage.md#scheduled-runs).
- **Check the repository**, as nbkp does not: `borg check --verify-data`, run on
  the server as in step 10.
- **Use another storage**, such as a drive or a bucket:
  [encrypted backups with Borg 2](../usage.md#encrypted-backups-with-borg-2).
- **Move to restic, or from it:**
  [a migration between the two](restic-borg-migration.md).
- **Compare the two:**
  [restic or Borg 2](../related-projects.md#restic-or-borg-2).
