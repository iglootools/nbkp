# Tutorial: backing up a laptop to a Raspberry Pi backup hub and to the cloud

This walks through building a real, multi-drive backup setup from scratch:

- a **macOS laptop** that orchestrates everything (runs `nbkp`, holds the SSH
  keys and the LUKS passphrases),
- the **backup hub** — a **Raspberry Pi** (Ubuntu) hosting several
  **LUKS-encrypted btrfs** drives that nbkp unlocks, mounts, writes to, and
  locks again automatically,
- a couple of **local USB SSDs** on the laptop as well,
- **btrfs snapshots** on the hub's drives and **reflink snapshots** on the local
  SSDs for point-in-time recovery,
- a mirror of your **GitHub repositories**, on an SSD and then on the hub,
- **encrypted copies in the cloud**, on kDrive, Backblaze B2 and MEGA, and
  photos shared through several MEGA accounts,
- **chained backups**, where a drive that *receives* a backup then serves as the
  *source* for further backups to other drives — the hub's `hub-relay` **relay**
  drive fans data out to the hub's remaining drives, all on the hub itself (no
  laptop round-trip).

It builds [config-examples/home-hub/](../config-examples/home-hub/), the config
of an invented household. Its names, addresses and accounts are made up: put
your own in their place. The full reference material lives in
[domain.md](../domain.md) (the domain model),
[config-reference.md](../config-reference.md) (every config field),
[internals.md](../internals.md) (runtime behavior), and [usage.md](../usage.md)
(commands and the udisks mount-management reference) — this tutorial links to
the relevant sections rather than repeating them.

> **Assumptions.** A Raspberry Pi running **Ubuntu 26.04** with networking up
> and SSH reachable from the laptop, the drives physically attached, and `sudo`
> on the Pi. On the laptop: macOS with [Homebrew](https://brew.sh/). Everything
> destructive (LUKS format, mkfs) is clearly marked.

---

<!-- toc -->
**On this page**

- [How nbkp thinks (60-second primer)](#how-nbkp-thinks-60-second-primer)
- [The topology we're building](#the-topology-were-building)
- [Part A — Describe the hub, on the laptop](#part-a--describe-the-hub-on-the-laptop)
  - [A1. Install nbkp](#a1-install-nbkp)
  - [A2. SSH access to the Pi](#a2-ssh-access-to-the-pi)
  - [A3. Describe the hub and its drives](#a3-describe-the-hub-and-its-drives)
  - [A4. Store the LUKS passphrases in the Keychain](#a4-store-the-luks-passphrases-in-the-keychain)
- [Part B — Set up the hub](#part-b--set-up-the-hub)
  - [B1. Set up the Pi](#b1-set-up-the-pi)
  - [B2. Create the drives](#b2-create-the-drives)
  - [B3. Check the drives](#b3-check-the-drives)
- [Part C — Describe the backups](#part-c--describe-the-backups)
  - [C1. Write the syncs](#c1-write-the-syncs)
  - [C2. Update the setup of the Pi](#c2-update-the-setup-of-the-pi)
  - [C3. Connect the clouds](#c3-connect-the-clouds)
  - [C4. Prepare the volumes](#c4-prepare-the-volumes)
- [Part D — Verify and run](#part-d--verify-and-run)
- [Part E — Rebuild the hub in one go](#part-e--rebuild-the-hub-in-one-go)
  - [E1. Write the card](#e1-write-the-card)
  - [E2. Start the Pi](#e2-start-the-pi)
  - [E3. Check it and run](#e3-check-it-and-run)
- [Where to go next](#where-to-go-next)
<!-- tocstop -->

## How nbkp thinks (60-second primer)

Four building blocks, each defined once: the first two in `disks.yaml`, the
others in `syncs.yaml`. Full detail in [domain.md](../domain.md).

- **SSH endpoint** — how the laptop reaches a remote host (the backup hub). You
  can give one host several endpoints with `location` tags (e.g. `home` LAN vs
  `travel` WAN); nbkp picks the reachable one at runtime.
- **Volume** — a named filesystem location: a `local` path on the laptop, or a
  `remote` path on the hub reached via an SSH endpoint. A volume may declare a
  `mount` block so nbkp manages its unlock/mount lifecycle.
- **Sync endpoint** — a `(volume, subdir)` pair, optionally with snapshots
  enabled.
- **Sync** — a one-way copy from a source endpoint to a destination endpoint,
  made with rsync here. Other tools can make it too: see
  [Sync Engines](../features.md#sync-engines).

Two more concepts you'll meet below:

- **Sentinels** — tiny marker files (`.nbkp-vol`, `.nbkp-src`, `.nbkp-dst`) that
  prove a volume is really mounted and a path is really the one you meant. A
  sync only runs when all of its sentinels are present, so an unmounted drive is
  *skipped*, never silently created. See
  [Sentinels](../domain.md#sentinels-presence-is-proven).
- **Snapshots** — point-in-time copies. **btrfs** snapshots (on the hub's btrfs
  drives) are copy-on-write and cheap; **reflink** snapshots (on the local SSDs)
  suit a Mac's APFS drives, and XFS. This setup uses neither **hard-link**
  snapshots, which work on almost any filesystem, nor **zfs** ones. See
  [Snapshots](../domain.md#snapshots).
- **In-place snapshots** — older versions of a folder that you work in, on its
  own drive, to undo a mistake without the backup. Here, the originals and the
  GitHub mirrors have them. See
  [In-Place Snapshots](../features.md#in-place-snapshots).

---

## The topology we're building

```text
ORIGINALS — where the only copy of something lives
   laptop      laptop-home (~), laptop-documents (/Volumes/documents)
   work-ssd    projects, music, courses   ┐ local USB SSDs
   photo-ssd   photos                     ┘
   GitHub      the repositories of a user and an organization

──── ① LOCAL BACKUPS ─── laptop, GitHub → USB SSD ─── reflink snapshots ─────
   documents    →  work-ssd, photo-ssd
   home-config  →  work-ssd, photo-ssd   (~/.config/{git,mise,nbkp})
   github       →  work-ssd
   ⇒ the SSDs are DUAL-ROLE: they hold originals *and* receive these backups
   ⇒ what they hold of originals and mirrors has in-place snapshots, in their
     backups/snapshots

──── ② REMOTE BACKUPS ─── laptop + SSDs ─ssh─► the relay ─── btrfs snapshots ─
   laptop documents, home               ┐
   work-ssd projects, music, courses    ├─►  hub-relay      ← "the relay"
   work-ssd github mirrors              │
   photo-ssd photos                     ┘

──── ③ RELAY FAN-OUT ─── hub → hub, never through the laptop ────────────────
   hub-relay │ documents, photos                 →  hub-archive, hub-portable
             │ home, projects, music, courses    →  hub-archive

──── ④ CLOUD ─── laptop + SSDs → providers ──────────────────────────────────
   documents          →  kDrive          encrypted by rclone, one version
   documents          →  Backblaze B2    encrypted by restic, older versions
   projects           →  MEGA            encrypted by restic, older versions
   photos/family      →  MEGA  ┐
   photos/friends     →  MEGA  ├ folders that three other accounts share
   photos/colleagues  →  MEGA  ┘

   ② and ③ both live on the backup hub — a Raspberry Pi holding 3 ×
   LUKS-encrypted btrfs drives, reachable on the home LAN or over the WAN.
```

Every arrow above is a `sync` in
[config-examples/home-hub/](../config-examples/home-hub/) — 28 of them across 28
sync endpoints. nbkp adds one for each folder with in-place snapshots. The steps
below start from its two files rather than have you retype them.

<!-- BEGIN BACKUP GRAPH: home-hub (config: 7617b28107b54f86, by: iglootools-nbkp tutorial-graphs update) -->

![The backup graph of home-hub](../images/backup-graphs/home-hub.svg)

The same graph during a run:

<https://github.com/user-attachments/assets/93d738fe-d0e5-474c-8dd2-8c3c40259b37>

<!-- END BACKUP GRAPH: home-hub -->

Two things make this more than a star of independent copies:

- **③ chains off ②.** A fan-out sync only runs once the matching collect sync
  has succeeded, because a destination endpoint of one
  (`hub-relay/backups/documents`) is the *source* of the next. nbkp derives that
  ordering itself and cancels the downstream copies when an upstream one fails.
  Being *remote→remote on the same host* is what keeps the data off the laptop
  in step ③.
- **Dual-role volumes need no special declaration.** The SSDs are the *source*
  of some syncs (their own originals, in ②) and the *destination* of others (the
  laptop's documents and `~/.config`, in ①). The GitHub mirrors are both at
  once. A volume is whatever the syncs referencing it make it.

Not every drive gets everything, as ③ shows: the GitHub mirrors stay on the
relay, and `hub-portable`, which is small enough to keep elsewhere, takes only
the documents and the photos. A drive gets what has a sync to it, and a sync's
filters can narrow that down further.

---

## Part A — Describe the hub, on the laptop

nbkp runs on the laptop, and so does almost all of this tutorial. You first
write down what the hub and its drives are to be, in the config. The later steps
set them up from it, and check them against it.

### A1. Install nbkp

The `keyring` extra pulls in the macOS Keychain backend for passphrases, and the
`forge` extra lists your repositories:

```bash
brew install uv
uv tool install 'nbkp[keyring,forge]'
nbkp --version
```

Full options (other extras, shell completion):
[installation.md](../installation.md).

### A2. SSH access to the Pi

nbkp uses your normal SSH setup. Install a key and confirm a passwordless login:

```bash
ssh-copy-id ubuntu@192.168.1.50
ssh ubuntu@192.168.1.50 true && echo "ssh ok"
```

The config declares two endpoints for the same Pi — one tagged `home` (LAN IP)
and one `travel` (public hostname) — so the same config works from either
network. nbkp fills in port/user/key from `~/.ssh/config` when not set
explicitly. See [Endpoint Filtering](../internals.md#endpoint-filtering).

### A3. Describe the hub and its drives

Start from the two files of
[config-examples/home-hub/](../config-examples/home-hub/), the config that this
walkthrough mirrors:

```bash
mkdir -p ~/.config/nbkp
curl -fsSL --remote-name-all --output-dir ~/.config/nbkp \
  https://raw.githubusercontent.com/iglootools/nbkp/main/docs/config-examples/home-hub/{disks,syncs}.yaml
```

Leave `syncs.yaml` for [Part C](#part-c--describe-the-backups): the `disks`
commands never read it. In `disks.yaml`, give the SSH endpoints the address of
your Pi, and remove the volumes of the hub, which are the drives of this
walkthrough. Then let nbkp describe yours. It asks the Pi over SSH, and needs
nothing installed there yet:

```bash
nbkp disks status --host home-hub-lan
```

```text
No volumes found.

Disks that no volume of the config uses:
home-hub-lan
  mmc-SD32G_0x1234 (/dev/mmcblk0, 31.9 GB)
    the system of this host
  usb-Example_Desktop_8TB_0000000000A1-0:0 (/dev/sda, 8 TB, Desktop)
    /dev/sda1: exfat, label Desktop, partition Basic data partition
```

Give each drive a name, with what the list calls its disk:

```bash
nbkp disks add hub-relay --host home-hub-lan \
  --disk usb-Example_Desktop_8TB_0000000000A1-0:0 --new
```

It prints the volume for you to check. Once you run it with `--write`, it adds
the volume to the config, in `disks.d/hub-relay.yaml`:

```yaml
hub-relay:
  type: remote
  ssh-endpoint: home-hub-lan
  mount:
    engine: udisks
    device-uuid: 0b6f5c1e-4a52-4f0d-9c37-2d1e8a7b6f10
    encryption:
      type: luks
      passphrase-id: hub-relay
    drive:
      disk: /dev/disk/by-id/usb-Example_Desktop_8TB_0000000000A1-0:0
      partition-label: hub-relay-part
      encryption-label: hub-relay-luks
      filesystem: btrfs
      filesystem-label: hub-relay-btrfs
```

- **`--new` is for a drive to erase and create,** which
  [B2](#b2-create-the-drives) does. nbkp then chooses the UUID and the labels.
  Nothing is erased here.
- **Without `--new`, nbkp describes the drive as it is.** Use that for one that
  you encrypted already. What is inside only shows once it is unlocked: after
  [B3](#b3-check-the-drives), `nbkp disks detect --write` adds it.
- **`umount: always`** is worth adding under `mount` for a drive that only nbkp
  uses, as in the example: it is then locked after each run, whoever opened it.

**What needs `drive`** depends on whether the drive exists already:

- **To create the drive,** as in this tutorial, `disks create-script` makes it
  from what you give here: it erases that `disk`, and creates the partition, the
  encryption and the filesystem with the UUID and the labels of this file. It
  needs the `disk` and the `filesystem`. The labels are optional.
- **For a drive that exists,** leave all of `drive` out if you like. nbkp finds
  the drive by its `device-uuid`, whichever port it is plugged into, and that is
  all that `disks mount`, `nbkp init` and `run` need, with `encryption` for an
  encrypted drive.

**Keep `drive`, labels included, as an extra safety.** Before each backup, and
before `nbkp init` writes anything, nbkp compares the drive with all that you
give there. When something differs, such as after a drive was swapped, cloned or
formatted again, it writes nothing to that drive and says what differs.

**The labels also help you:** `lsblk` then says which drive is which, without
unlocking anything. The filesystem label is also the mountpoint: udisks mounts
this drive at `/run/media/ubuntu/hub-relay-btrfs`.
[How nbkp names a drive](../internals.md#how-nbkp-names-a-drive) says why it
prefers that name of the disk, why each label is different, and which commands
it runs to find all this.

### A4. Store the LUKS passphrases in the Keychain

nbkp's default credential provider is `keyring`. The `nbkp[keyring]` extra from
A1 gives *nbkp* access to the Keychain, but it does not put the
**`keyring` command** on your PATH. Only the entry points of the package you
installed are exposed, not its dependencies'. Install the CLI as its own app:

```bash
uv tool install keyring
keyring --version
```

Then store one entry per `passphrase-id` in your config (the service name is
always `nbkp`):

```bash
keyring set nbkp hub-relay        # prompts; stored encrypted in the macOS Keychain
keyring set nbkp hub-archive
keyring set nbkp hub-portable
```

The two GitHub syncs need a token each, which only has to list repositories:
[how to create them](../usage.md#github). To try the setup first, leave them
out: nbkp then uses the account that `gh` is signed in to.

```bash
keyring set nbkp github-robin
keyring set nbkp github-acme
```

Both apps read the same macOS Keychain, so it doesn't matter that they live in
separate tool environments. Check that nbkp can retrieve every one of them:

```bash
nbkp credentials keyring-status     # one row per passphrase-id, found or missing
```

Passphrases never live in the config. Other providers (`prompt`, `env`,
`command`) are described in
[config-reference.md](../config-reference.md#credentials).

---

## Part B — Set up the hub

### B1. Set up the Pi

nbkp works out from the config what the Pi needs. Look at the steps, then let a
script do them:

```bash
nbkp hosts setup --with-drive-tools --with-console-helpers
nbkp hosts setup-script --with-drive-tools --with-console-helpers --copy
```

The first only shows the steps. With `--copy`, the second writes the script to a
file on the Pi, over SSH, and prints the command that runs it there, which asks
for your password. Without it, it prints the script, and `--clipboard` puts it
on the clipboard of the laptop instead. The script is safe to run again. The two
`--with` options add
[the tools that B2 takes, and `tmux`](../usage.md#optional-tools).

> **Starting with a new card?** nbkp can do all of this the first time the Pi
> starts, as [Part E](#part-e--rebuild-the-hub-in-one-go) does once the config
> is complete.

It is done once, not per drive, and does three things:

- **It installs udisks,** which unlocks, mounts and locks the drives. nbkp talks
  to udisks, so there is no sudo in its path.
- **It lets the backup user mount,** with a polkit rule. nbkp connects over SSH,
  and udisks would otherwise ask an administrator for a password. It is the only
  authorization that nbkp takes:
  [Why polkit-only](../internals.md#why-polkit-only).
- **It allows deleting btrfs snapshots,** as nbkp prunes the old ones. That
  takes the mount option `user_subvol_rm_allowed`, for every btrfs filesystem
  that udisks mounts there. On a host with several users, you can
  [give it to some drives only](../internals.md#volume-mount-management), with a
  section of `/etc/udisks2/mount_options.conf` for each: see `man udisks2.conf`.

There is no crypttab and no fstab to maintain: nbkp discovers where udisks
mounts each drive.

> **Advanced — fixed `/mnt/<drive>` paths via crypttab + fstab.** If you'd
> rather pin each drive to a stable path (for other tools, or to avoid
> `mount_options.conf`), set up `/etc/crypttab` (friendly mapper names) and
> `/etc/fstab` (carrying `user_subvol_rm_allowed`), and set `path:` on each
> volume. nbkp supports this fully, but it's more moving parts. The
> crypttab/fstab correctness is **on you**. nbkp's help for it is limited: it
> flags a `path` that no fstab entry maps, and little else. The worked examples
> live in
> [usage.md → Mount management](../usage.md#mount-management-with-udisks2).

### B2. Create the drives

> ⚠️ **This erases the disks.** nbkp leaves alone a drive that has the
> `device-uuid` of the config, and refuses a disk that is not blank. For drives
> that are already encrypted, skip to [B3](#b3-check-the-drives).

This tutorial uses LUKS.
[Create encrypted volumes](../usage.md#create-encrypted-volumes) lists the other
kinds that nbkp creates, on Linux and on a Mac.

As in B1, a script does it. Look at it first, then copy it to the Pi:

```bash
nbkp disks create-script         # prints the script, and what it would create
nbkp disks create-script --copy  # writes it to the Pi, and prints how to run it
```

Run the command that it prints. For each new drive, the script shows what is on
the disk, and goes on only once you type the name of the drive. It asks for the
passphrase, which is to be the one that you stored in
[A4](#a4-store-the-luks-passphrases-in-the-keychain), then makes one partition,
a LUKS2 container and a btrfs filesystem that belongs to the backup user, with
the UUID and the labels of the config. If it is stopped halfway, run it again:
it starts that drive over, and leaves alone those that are done.

A disk that comes with a filesystem on it is not blank. To erase it anyway, name
its volume: `nbkp disks create-script --destroy-data hub-relay --copy`.

> **Why a partition, and not LUKS directly on the disk?** nbkp works with both.
> But Windows and macOS take a disk without a partition table for a blank one,
> and offer to initialize it: one click away from overwriting the LUKS header.

### B3. Check the drives

Back **on the laptop**, unlock and mount the drives, and compare them with the
config:

```bash
nbkp disks mount
nbkp disks check
```

```text
home-hub-lan:hub-relay
  ✓ device-uuid: 0b6f5c1e-4a52-4f0d-9c37-2d1e8a7b6f10
  ✓ disk: /dev/disk/by-id/usb-Example_Desktop_8TB_0000000000A1-0:0
  ✓ partition-label: hub-relay-part
  ✓ encryption: luks
  ✓ encryption-label: hub-relay-luks
  ✓ filesystem: btrfs
  ✓ filesystem-label: hub-relay-btrfs
```

This proves the whole path: SSH, the polkit rule, the passphrases and the
drives. It changes nothing, so run it again whenever you doubt a drive:
[Check the drives](../usage.md#check-the-drives).

A wrong label is corrected without touching the data, with a script as in B1:

```bash
nbkp disks fix-script         # prints the script, and what it would change
nbkp disks fix-script --copy  # writes it to the Pi, and prints how to run it
```

> **Coming from a setup with crypttab and fstab?** Keep the drives as they are:
>
> 1. Do B1, then correct the labels as above.
> 2. Unmount and lock each drive, and remove its line from `/etc/fstab`. udisks
>    otherwise keeps using it. Its line in `/etc/crypttab` is harmless.
> 3. Leave `path` out of the volume in the config. The `device-uuid` stays the
>    same.

---

## Part C — Describe the backups

### C1. Write the syncs

`syncs.yaml` has every sync endpoint of this setup, and the relay fan-out. Adapt
it:

| Change | To |
|---|---|
| the volumes of `disks.yaml` with a `path` | where your laptop's own volumes actually live |
| drive names, `subdir`s, and syncs | your own drives and categories — delete the ones you don't have |

Check it parses and says what you meant before going further:

```bash
nbkp config show                    # the config as nbkp understands it
nbkp ordering graph                 # what is backed up where, and in which order
```

- **The cleartext device is discovered, not declared.** udisks names it after
  the LUKS2 header label, or `luks-<container-uuid>` for an unlabelled header,
  or a crypttab name if you added one. nbkp finds whichever at runtime, so the
  config needs only the LUKS container UUID and the passphrase id. See
  [Volume Mount Management](../internals.md#volume-mount-management).
- **No `path`.** Omitting it selects the discovered `/run/media/<user>/<label>`
  model used throughout this tutorial. Set `path` only if you went the
  fixed-path (fstab) route in B1's advanced note — see the
  [fstab × crypttab matrix](../usage.md#mount-point-models-fstab--crypttab).
- **Snapshots are per-endpoint.** btrfs on the hub's drives, reflink on the
  local SSDs. Add `retention-rules` to prune automatically. In-place ones are
  set on a volume, for all of its folders that have no `snapshots`.
- **Filters** trim what each sync copies — `dir-merge: .rsync-filter` reads
  per-directory rule files; you can also inline `+`/`-` rules. See
  [Filters](../config-reference.md#filters).
- **Chained syncs sort themselves.** When one sync's destination is another's
  source (the `hub-relay` relay), nbkp orders them automatically and cancels
  downstream syncs if an upstream one fails. See
  [The Backup Graph](../domain.md#the-backup-graph).

### C2. Update the setup of the Pi

**Do this each time you change `syncs.yaml`,** as a sync can need a program that
the Pi lacks, such as git, rclone or the client of a database. In B1, nbkp only
knew the drives. The script is the same one, and only does what is missing:

```bash
nbkp hosts setup-script --copy
```

`nbkp preflight check` names any program that is still missing.

### C3. Connect the clouds

Each cloud sync takes an account, and secrets that only you have. The laptop
makes these copies, so nothing of this goes on the Pi. Install the two tools:

```bash
brew install rclone restic
```

Then follow the setup of each tutorial, up to where it describes the backup:
this config already has that part.

| Service | Tutorial | What differs here |
|---|---|---|
| `kdrive-documents` | [kDrive, with rclone crypt](rclone-crypt-kdrive.md) | nothing |
| `b2-documents` | [Backblaze B2, with restic](restic-b2.md) | nothing |
| `mega-projects` | [MEGA, with restic](restic-mega.md) | the remote is `mega-backup`, and the password `projects-restic` |
| `mega-family`, `mega-friends`, `mega-colleagues` | [the harder MEGA scenario](mega.md#the-harder-scenario-folders-shared-by-other-accounts) | nothing |

All of the remotes are in one rclone configuration, with one password. Create
the two restic repositories:

```bash
nbkp services exec b2-documents -- restic init
nbkp services exec mega-projects -- restic init
nbkp credentials keyring-status   # one row per secret, found or missing
```

`restic init` prints the id of the repository it creates. Write each one in
`syncs.yaml`, as the `repository-id` of its service: nbkp backs up to no other
repository.

To start without the clouds, delete their services and their syncs from
`syncs.yaml`, and add them back one at a time.

### C4. Prepare the volumes

nbkp only reads and writes where a marker file, a **sentinel**, says that it
may. That way, it never fills the disk of the Pi because a drive was not
mounted:

| Sentinel | Where | Meaning |
|---|---|---|
| `.nbkp-vol` | the root of each volume | the drive is mounted here |
| `.nbkp-src` | each path read *from* | this source is ready |
| `.nbkp-dst` | each path written *to*, also by rclone in the cloud | this destination is ready |

A destination with snapshots also needs a `staging`, a `snapshots` directory and
a `latest` link: [Snapshot Lifecycle](../internals.md#snapshot-lifecycle).

nbkp creates all of it, on the hub and on the laptop:

```bash
nbkp init         # mounts the drives, and only shows what it finds
nbkp init --all   # the drives of the hub, as the config has their UUIDs
```

The config only has the paths of the volumes of the laptop, so check that they
are the right ones, and name them:

```bash
nbkp init --volume laptop-documents --volume work-ssd --volume photo-ssd
nbkp init --volume laptop-home --allow-system-disk laptop-home
```

- **Each sentinel has an id,** so nbkp tells a drive from any other. The first
  run records the ids beside the config, in `nbkp.lock`. Keep that file with the
  config. When another drive is in the place of one, the syncs that use it
  [stop](../usage.md#when-something-conflicts-with-the-lock).
- **It first makes sure that each volume is the right drive,** and writes
  nothing where a drive should be mounted and is not. `--allow-system-disk` is
  for a volume that is meant to be on the disk of the system.
- **It never creates a folder to back up,** nor marks an empty one: you would
  otherwise back up nothing without knowing.
- **It asks before it gives an id to a cloud folder that has files,** as a sync
  deletes what its source does not have
  ([what to add](../usage.md#the-folders-on-cloud-storage)).
- **Run both again after adding a sync.** They only add what is missing.

---

## Part D — Verify and run

```bash
# 1. Diagnose anything not ready — prints step-by-step fixes for each problem
#    (missing sentinel, udisksd down, missing polkit rule, fstab mismatch, …)
nbkp preflight troubleshoot

# 2. When clean, run. nbkp unlocks + mounts each drive, syncs, then umounts + locks.
nbkp run
```

`nbkp run` is the everyday command. Useful variants (full list in the
[CLI reference](../cli-reference.md)):

```bash
nbkp run --location home            # prefer the home-LAN endpoint
nbkp run --exclude-location home    # on the road: skip anything only reachable at home
nbkp run --no-mount                 # volumes are already mounted; skip mount management
nbkp disks mount   --volume hub-relay  # mount one drive by hand
nbkp disks umount  --volume hub-relay
```

Inactive syncs (a drive that isn't plugged in, a hub that's unreachable) are
**skipped**, not errors — that's the nomadic design. Tighten that with
`--strictness` when you expect everything to be present; see
[Strictness](../internals.md#strictness).

---

## Part E — Rebuild the hub in one go

The two files now describe the whole hub, so nbkp can set up a Pi from nothing.
Do this for each new version of Ubuntu, or when a card or a Pi fails: rather
than upgrade the Pi, write a new card that sets itself up at its first start.

**The drives stay as they are.** The backups, the encryption and the sentinels
are on them, and the passphrases are on the laptop. So Part B's drives and Part
C are not to be done again.

### E1. Write the card

Use another card than the current one, if you can: you then only have to put the
old one back if something goes wrong. If you reuse it, first copy
`/var/backups/nbkp` from the Pi, when it is there: `disks fix-script` keeps the
LUKS headers and partition tables from before its changes in it.

Write Ubuntu Server to it with
[Raspberry Pi Imager](https://www.raspberrypi.com/software/). In its settings,
keep the user of `disks.yaml`, `ubuntu` here, and allow SSH with your public
key. There is no image to build: nbkp only adds a file. Put the card back in the
laptop, and write the setup script to its boot partition, as `vendor-data`:

```bash
nbkp hosts setup-script --host home-hub-lan \
  --with-drive-tools --with-console-helpers \
  > /Volumes/system-boot/vendor-data
```

This is the script of B1 and C2, with all that the drives and the syncs of your
config need by now.

### E2. Start the Pi

Put the card in the Pi and start it. It has a new SSH host key, so forget the
old one, for each address of the Pi. Then wait for the setup to end:

```bash
ssh-keygen -R 192.168.1.50
ssh-keygen -R hub.example.com
ssh ubuntu@192.168.1.50 cloud-init status --wait --long
```

The last command asks you to accept the new key, and says whether the setup
worked. Accept the key once for the other address too, from outside.
[Set up a Raspberry Pi at its first start](../usage.md#set-up-a-raspberry-pi-at-its-first-start)
says where to look if it did not.

### E3. Check it and run

```bash
nbkp preflight check  # the programs, the drives and the sentinels
nbkp run
```

The first is what proves the new hub: it mounts each drive, compares it with the
config, and looks for all that the syncs need.

- **What you set up on the Pi by hand is not in the config,** such as a fixed
  address, a firewall or the credentials of other programs. Keep a note of it,
  and do it again.
- **Do it once before you need it.** You then know that nothing is missing from
  that note.

---

## Where to go next

- [usage.md](../usage.md) — every command, more examples, and the full udisks
  mount-management reference
- [domain.md](../domain.md) — the domain model behind the config
- [config-reference.md](../config-reference.md) — the complete configuration
  reference (every field)
- [internals.md](../internals.md) — what nbkp does at runtime and why; the
  external commands it invokes
- [features.md](../features.md) — the full feature list
- [mega.md](mega.md) — photos on a second drive and on MEGA
- [Example 7](../usage.md#example-7-encrypted-documents-in-the-cloud) —
  documents in the cloud, encrypted, with a tutorial for each provider
- [Documents, GitHub and a database](services-and-cloud.md)
  — add GitHub, a database and cloud storage to a setup like this one
