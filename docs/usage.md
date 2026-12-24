# Usage

For users setting up and running backups who want worked examples by task:
installing, a first config, scheduled runs and the common commands. Look up
every command in the [CLI Reference](cli-reference.md) and every config field in
the [Configuration Reference](config-reference.md); learn the whole setup end to
end in the [Tutorial](tutorial.md).

<!-- toc -->
**On this page**

- [Installation](#installation)
- [Quick Start](#quick-start)
- [Commands](#commands)
  - [Scheduled runs](#scheduled-runs)
- [Config](#config)
  - [Config File Location](#config-file-location)
  - [Configuration Reference](#configuration-reference)
  - [Example 1: Home NAS backup](#example-1-home-nas-backup)
  - [`sh` — generate a standalone backup shell script](#sh--generate-a-standalone-backup-shell-script)
  - [Example 2: Multi-hop chained backups](#example-2-multi-hop-chained-backups)
  - [Example 3: Encrypted removable drives with mount management](#example-3-encrypted-removable-drives-with-mount-management)
  - [Example 4: A Raspberry Pi Backup Hub](#example-4-a-raspberry-pi-backup-hub)
  - [Example 5: A backup graph with GitHub, a database and the cloud](#example-5-a-backup-graph-with-github-a-database-and-the-cloud)
- [Mount management with udisks2](#mount-management-with-udisks2)
  - [Prerequisites](#prerequisites)
  - [Mount-point models: fstab × crypttab](#mount-point-models-fstab--crypttab)
  - [Worked examples](#worked-examples)
  - [Running](#running)
  - [Consequences and gotchas](#consequences-and-gotchas)
<!-- tocstop -->

## Installation

See [Installation instructions](./installation.md)

## Quick Start

1. Create a config file at `~/.config/nbkp/config.yaml` (see
   [Example 1](#example-1-home-nas-backup) and the examples after it below, or
   start from a file in [config-examples/](config-examples/))
2. Create sentinel files on each volume:

For regular destinations (without snapshots):

```bash
# On each volume root (source and destination)
touch /mnt/data/.nbkp-vol
touch /mnt/backups/.nbkp-vol

# On source subdirectories
touch /mnt/data/photos/.nbkp-src

# On destination subdirectories (or volume root if no subdir)
mkdir -p /mnt/backups/photos
touch /mnt/backups/photos/.nbkp-dst
```

For **btrfs snapshot** destinations, create the staging subvolume and snapshots
directory:

```bash
sudo btrfs subvolume create /mnt/backups/photos/staging
sudo mkdir /mnt/backups/photos/snapshots
sudo chown <user>:<group> /mnt/backups/photos/staging /mnt/backups/photos/snapshots
```

The btrfs volume must also be mounted with `user_subvol_rm_allowed` for pruning
to work:

```bash
sudo mount -o remount,user_subvol_rm_allowed /mnt/backups
```

For **hard-link snapshot** destinations, create the snapshots directory:

```bash
mkdir -p /mnt/backups/photos/snapshots
```

3. Verify everything is healthy:

```bash
nbkp preflight check
```

4. Run the backup:

```bash
nbkp run
```

## Commands

See the [CLI Reference](./cli-reference.md) for the full list of commands and
options.

### Scheduled runs

`nbkp run` suits a cron entry or a systemd timer, since inactive syncs are
skipped without failing the run:

```bash
# crontab: every hour
0 * * * * nbkp run -o json >> "$HOME/nbkp-run.log" 2>&1
```

Only one run at a time goes ahead on a machine. A run that starts while another
is still going exits 1 at once, before mounting anything, and the next scheduled
run picks up the work. It prints
`another nbkp command (a run, a mount, a prune, …) is in progress`
(`run-in-progress` under `-o json`).

- **Commands that mount or umount drives or delete snapshots** take the same
  lock: `disks mount` and `umount`, `snapshots show` and `prune`,
  `preflight check` and `troubleshoot`. They fail the same way while a run is
  going, and a run fails while one of them is.
- **Dry runs and checks that mount no drive** run alongside anything. They mount
  no drive when no mount-managed volume is in scope, or with `--no-mount`.
- **A generated script** shares the same lock where `flock` is installed.

See [The Run Lock](./internals.md#the-run-lock).

## Config

### Config File Location

nbkp looks for `config.yaml` in `--config`, then the XDG and platform config
directories. See
[Config File Location](./config-reference.md#config-file-location) for the exact
search order.

### Configuration Reference

See the [Configuration Reference](./config-reference.md) for every field, and
[Domain](./domain.md) for what the entities mean and how they relate.

### Example 1: Home NAS backup

A laptop backing up photos and documents to a Linux-powered NAS, with a USB
drive as a secondary destination. The NAS is accessible both on the home LAN and
remotely via a public hostname.

See
[config-examples/home-nas-backup.yaml](config-examples/home-nas-backup.yaml).

Usage:

```bash
# At home
nbkp run --location home
nbkp run --network private

# On the road — include travel endpoints
nbkp run --location travel
nbkp run --network public

# On the road — exclude home endpoints
nbkp run --exclude-location home

# Only backup photos (an unknown sync name is an error, exit code 2)
nbkp run --sync photos-to-nas

# Preview what would happen: rsync --dry-run for each active sync, and the
# rsync and snapshot commands a real run would execute
nbkp run --dry-run

# Generate a portable script for the USB drive
nbkp sh -o /mnt/usb-backup/backup.sh --relative-dst
```

### `sh` — generate a standalone backup shell script

`nbkp sh` compiles the config into a bash script with every path and option
baked in, for hosts without Python or to review the exact commands before
running them.

- **Endpoints are resolved once, at generation time.** `--location`,
  `--exclude-location` and `--network` apply then. A sync with a remote volume
  whose SSH endpoints are all at an excluded location is generated as always
  inactive, the way `nbkp run` skips it.
- **Volumes with mount management must be mounted beforehand**
  (`nbkp disks mount`).
- **A volume whose config omits `path` must be mounted before the script is
  generated.** The script cannot discover a mountpoint, so `sh` writes in the
  one each such volume has at that moment. If udisks later mounts the drive
  somewhere else, the script reports that volume's syncs inactive until you
  generate it again.
- **A volume set up with a fixed mountpoint** (an fstab entry plus `path`, see
  [Mount-point models](#mount-point-models-fstab--crypttab)) has no such
  dependency.

```bash
nbkp sh -o backup.sh                    # write an executable script
nbkp sh -o /mnt/usb/backup.sh --relative-dst   # paths relative to the script

./backup.sh                             # run all syncs
./backup.sh --dry-run --progress overall
./backup.sh --strictness ignore-none    # any inactive sync aborts the run
./backup.sh --help                      # the script's options and exit codes
```

The script behaves like `nbkp run`:

- It checks every sync first (sentinels, tools, snapshot layout).
- It skips inactive syncs without failing (`--strictness ignore-inactive`, the
  default).
- It aborts on infrastructure errors before syncing anything, under either
  strictness.
- It runs the syncs in dependency order, and cancels syncs downstream of a
  failed or skipped one.
- It logs pruning failures as warnings.
- It takes the lock `nbkp run` holds, so it never runs at the same time as a run
  or another command that mounts drives or modifies destinations. Without
  `flock` (util-linux, missing on stock macOS) it warns and runs unlocked.

Its exit codes are those of `nbkp run`:

| Exit code | When |
|---|---|
| 1 | a sync fails or is cancelled because of a failure, or preflight aborts the run |
| 2 | a usage error (an unknown option or value) |
| 0 | otherwise |

A cancellation caused by an inactive (skipped) upstream sync is no more an error
than that skip, unless `--strictness ignore-none`.

### Example 2: Multi-hop chained backups

A more complex setup with a bastion host, chained syncs across local and remote
volumes, mixed snapshot modes (btrfs and hard-link), and strict connection
options. Data flows through a 6-step pipeline: local source, through a bastion
to a remote server, across different snapshot backends, and back to a local
destination.

See
[config-examples/multi-hop-chain.yaml](config-examples/multi-hop-chain.yaml).

The syncs form a chain: `step-1 → step-2 → step-3 → step-4 → step-5 → step-6`.
nbkp detects these dependencies automatically and runs them in order. If any
step fails, all downstream steps are cancelled.

Usage:

```bash
# Run the full chain
nbkp run

# Dry-run with per-file progress
nbkp run --dry-run --progress per-file

# Prune old snapshots manually
nbkp snapshots prune --sync step-1 --sync step-3

# Diagnose issues
nbkp preflight troubleshoot

# Generate standalone script
nbkp sh -o backup.sh
```

### Example 3: Encrypted removable drives with mount management

A laptop backing up to two LUKS-encrypted external drives and one unencrypted
USB drive. nbkp automatically unlocks, mounts, syncs, umounts, and locks the
drives via udisks2.

See
[config-examples/encrypted-removable-drives.yaml](config-examples/encrypted-removable-drives.yaml).

System setup (one-time, on the target host):

```bash
# 1. Install udisks2 (+ udisks2-btrfs for btrfs volumes) and ensure udisksd runs
sudo apt install udisks2 udisks2-btrfs   # Debian/Ubuntu

# 2. Store passphrases in keyring (uv tool install keyring — the `nbkp[keyring]`
#    extra does not put the keyring CLI on PATH; see installation.md)
keyring set nbkp seagate8tb
keyring set nbkp backup-drives

# 3. (Optional) Configure fstab for volumes with a fixed declared path.
#    No crypttab is required — udisks names the unlocked device luks-<uuid>,
#    or after the LUKS2 header label if the header carries one.
# /etc/fstab:
#   /dev/mapper/luks-5941f273-f73c-44c5-a3ef-fae7248db1b6 /mnt/seagate8tb btrfs noauto,nofail,x-udisks-auth 0 0
#   /dev/mapper/luks-ad5542e5-5365-4951-a1f2-fe81c4d6fe43 /mnt/iomega1tb  ext4  noauto,nofail,x-udisks-auth 0 0
#   UUID=8a3b2c1d-...                                     /mnt/usb-plain  ext4  noauto,nofail              0 0
# Volumes whose config omits `path` need no fstab entry — udisks mounts them
# at /run/media/<user>/<label> and nbkp discovers the path at runtime.

# 4. Generate and install the polkit authorization rule
nbkp disks setup-auth -c config.yaml > 50-nbkp.rules
# Review the file, then install it:
sudo install -m 0644 50-nbkp.rules /etc/polkit-1/rules.d/50-nbkp.rules

# 5. Create sentinel files
touch /mnt/seagate8tb/.nbkp-vol /mnt/iomega1tb/.nbkp-vol /mnt/usb-plain/.nbkp-vol
```

See [Mount management with udisks2](#mount-management-with-udisks2) below for
the full reference on fstab/crypttab combinations and mount-point resolution.

Usage:

```bash
# Run with automatic mount/umount (default)
nbkp run

# Run without mount management (volumes must be pre-mounted)
nbkp run --no-mount --no-umount

# Manually mount/umount specific volumes
nbkp disks mount --volume seagate8tb
nbkp disks umount --volume seagate8tb

# Diagnose mount issues
nbkp preflight troubleshoot
```

With `-o json`, `disks mount` and `disks umount` print one entry per volume with
its state (`device_present`, `luks_unlocked`, `mounted`). The entry of a volume
that failed also has:

- `failure_reason`: e.g. `unlock-failed`, `not-authorized`, `lock-failed`.
- `detail`: a one-line description.
- `failure`: an object with the facts behind it (the failed `step`, its
  `exit_code` and `message`, a failed probe `command`, …).
- `warning`, for `umount` only: what was left mounted or unlocked.

In the JSON output of every command, an error, failure or skip reason is a
kebab-case token (`unlock-failed`, `destination-endpoint-inactive`,
`no-snapshots`); the human output words it.

### Example 4: A Raspberry Pi Backup Hub

A real-world multi-volume, multi-snapshot setup, built step by step in the
[Tutorial](tutorial.md): a macOS laptop backs up to a Raspberry Pi hub of
LUKS-encrypted btrfs drives that nbkp unlocks and mounts, with a relay drive
that fans the backups out to the hub's other drives. The tutorial explains each
choice along the way, from labelling the drives to the polkit rule.

The tutorial mirrors a real config,
[config-examples/personal-setup.yaml](config-examples/personal-setup.yaml).

### Example 5: A backup graph with GitHub, a database and the cloud

A laptop's documents, every GitHub repository of an account and a PostgreSQL
database go to a removable drive that keeps snapshots, then on to a NAS. The
documents go from the drive to the cloud too.

See [config-examples/backup-graph.yaml](config-examples/backup-graph.yaml).

Set it up, once the drive and the NAS have their
[sentinels](#quick-start):

```bash
# 1. On the laptop, install git, rclone and PostgreSQL's client tools with your
#    package manager. Then nbkp with its extras, and the keyring command
uv tool install 'nbkp[keyring,github]'
uv tool install keyring

# 2. The cloud account, in rclone's own config, which rclone then encrypts
rclone config
rclone config encryption set

# 3. The SSH key that your GitHub account has: this must sign you in without a
#    prompt, so load a key that has a passphrase in an SSH agent first
ssh -T git@github.com

# 4. The secrets, each asked for: a GitHub token that may only list your
#    repositories, the database password, and the password you gave to rclone
keyring set nbkp github-token
keyring set nbkp notes-db
keyring set nbkp rclone-config

# 5. Check that everything is there
nbkp preflight check
```

The configuration reference says
[how to create that GitHub token](config-reference.md#servicesslug--github).

Usage:

```bash
# Show the graph
nbkp ordering graph

# Preview the repositories, dumps and files a run would copy
nbkp run --dry-run

# Back up whatever is within reach
nbkp run
```

Away from the NAS, the drive and the cloud are backed up, and the NAS catches up
on a later run. When GitHub does not answer, only the repositories wait.

## Mount management with udisks2

nbkp can manage the mount/umount lifecycle of removable drives (encrypted or
not) so that a backup automatically unlocks, mounts, syncs, umounts, and locks
each drive. All of this is driven by
[udisks2](https://www.freedesktop.org/wiki/Software/udisks/) (`udisksctl`),
authorized purely by polkit — there is no `sudo`, no `systemd-cryptsetup`, and
no `systemctl` involved.

This is a Linux-only feature. The target host (local or remote) must have
udisks2 installed and running.

### Prerequisites

1. **Install udisks2** (and `udisks2-btrfs` if any mount-managed volume holds a
   btrfs filesystem):

   ```bash
   sudo apt install udisks2 udisks2-btrfs        # Debian/Ubuntu
   # or: sudo dnf install udisks2 udisks2-btrfs  # Fedora
   ```

2. **Ensure the udisks daemon is running:**

   ```bash
   systemctl enable --now udisks2.service
   udisksctl status   # should list block devices
   ```

3. **Install the polkit rule.** nbkp runs over SSH or from a cron/timer in an
   *inactive* login session, where udisks would normally demand administrator
   authentication. A polkit rule grants the backup user the udisks actions
   unconditionally so the unattended path works. Generate and install it with:

   ```bash
   nbkp disks setup-auth -c config.yaml > 50-nbkp.rules
   # Review the file, then install it:
   sudo install -m 0644 50-nbkp.rules /etc/polkit-1/rules.d/50-nbkp.rules
   ```

   `--user` is the user nbkp runs as on the host (the SSH user for remote
   volumes); it defaults to the user running `setup-auth`, so pass `-u <user>`
   when generating the rule on another machine. `-o json` emits the rule text
   and install path for scripting.

   The rule is the **only** authorization artifact — no sudoers file is
   generated. It grants the backup user the udisks actions
   (`filesystem-mount[-system]`, `filesystem-fstab`,
   `encrypted-unlock[-system]`, `encrypted-lock-others`, etc.).

   The rule is not specific to any device, so one rule covers every
   mount-managed volume. Adding a drive needs no new rule; only a change of
   `--user` does. The config is read only to check that some volume declares a
   `mount` section.

### Mount-point models: fstab × crypttab

For an encrypted volume, two independent and optional system files influence
where and how it is mounted:

- **crypttab** controls the *name* of the unlocked device mapper — but so does
  the LUKS2 header label:
  - With neither, udisks names the unlocked device
    `/dev/mapper/luks-<luks-uuid>`.
  - With a labelled LUKS2 header, it uses the label
    (`/dev/mapper/seagate8tb-luks`).
  - With a crypttab entry (`name UUID=<luks-uuid> none luks,noauto`), it honors
    the custom name.

  nbkp **discovers** the actual name at runtime (via `lsblk`), so both work
  transparently — a crypttab entry is never required.

- **fstab** controls the *mount point*. With an fstab entry mapping the device
  to a fixed path, udisks mounts the volume there. Without one, udisks mounts at
  `/run/media/<user>/<label>`.

This gives four valid combinations:

| crypttab | fstab | unlocked device | mount point | nbkp `path` |
|---|---|---|---|---|
| none | none | `/dev/mapper/luks-<uuid>` | `/run/media/<user>/<label>` (discovered) | omit |
| none | yes | `/dev/mapper/luks-<uuid>` | declared path | set |
| `name=X` | none | `/dev/mapper/X` | `/run/media/<user>/<label>` (discovered) | omit |
| `name=X` | yes | `/dev/mapper/X` | declared path | set |

Set `volume.path` **when and only when** there is an fstab entry mapping the
device to a fixed path. Otherwise omit it and let nbkp discover the `/run/media`
mountpoint.

**Consistency rule:** when both files exist, the fstab device must reference the
mapper's *actual* name. That name is, in order of precedence:

1. the crypttab `name`, if there is one;
2. else the LUKS2 header label, if the header has one;
3. else `luks-<uuid>`.

Check with `lsblk` on an unlocked container rather than assuming.

For unencrypted volumes crypttab is N/A — only the fstab dimension applies.

### Worked examples

**Encrypted, Option A — fixed path via fstab.** Set `path` in the config and add
an fstab entry. No crypttab needed — but the fstab device must match whatever
udisks actually names the mapper (`luks-<uuid>` for an unlabelled LUKS2 header,
the label otherwise):

```yaml
# config.yaml
volumes:
  seagate8tb:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    path: /mnt/seagate8tb
    mount:
      device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
      encryption:
        type: luks
        passphrase-id: seagate8tb
```

```text
# /etc/fstab on the Pi
/dev/mapper/luks-5941f273-f73c-44c5-a3ef-fae7248db1b6  /mnt/seagate8tb  ext4  noauto,nofail,x-udisks-auth  0 0
```

udisks unlocks the container, mounts it at `/mnt/seagate8tb`, and preflight
verifies the fstab entry maps the device to that path (a mismatch yields
`no fstab entry maps the device to the configured path`, or
`fstab-mountpoint-mismatch` in JSON output).

> To keep a friendly device name like `/dev/mapper/seagate8tb`, add an optional
> crypttab entry `seagate8tb UUID=5941f273-... none luks,noauto` and point the
> fstab device at `/dev/mapper/seagate8tb` instead.

**Encrypted, Option B — discovered path via `/run/media`.** Omit `path` (and add
no fstab entry). udisks mounts at `/run/media/<ssh-user>/<label>`, which nbkp
discovers at runtime:

```yaml
# config.yaml
volumes:
  seagate8tb:
    type: remote
    ssh-endpoint: raspberry-pi4-lan
    mount:
      device-uuid: 5941f273-f73c-44c5-a3ef-fae7248db1b6
      encryption:
        type: luks
        passphrase-id: seagate8tb
```

This requires zero system configuration beyond the polkit rule. Sentinels, rsync
paths, and snapshot directories all use the discovered mountpoint for the run.

**Unencrypted volume.** Provide only the filesystem UUID. With an fstab entry,
set `path`; without one, omit it for the discovered mountpoint:

```yaml
volumes:
  usb-plain:
    type: local
    path: /mnt/usb-plain          # backed by an fstab entry; omit for /run/media
    mount:
      device-uuid: 8a3b2c1d-1111-2222-3333-444455556666
```

```text
# /etc/fstab (only needed when `path` is set)
UUID=8a3b2c1d-1111-2222-3333-444455556666  /mnt/usb-plain  ext4  noauto,nofail  0 0
```

### Running

```bash
# Run with automatic mount/umount (default)
nbkp run

# Run without mount management (volumes must be pre-mounted)
nbkp run --no-mount --no-umount

# Manually mount/umount specific volumes
nbkp disks mount --volume seagate8tb
nbkp disks umount --volume seagate8tb

# Diagnose mount issues (udisksd down, missing polkit rule, fstab mismatch, …)
nbkp preflight troubleshoot
```

### Consequences and gotchas

- **`/run/media` is per-user.** udisks mounts unconfigured volumes under
  `/run/media/<user>/<label>`, where `<user>` is the account running the
  operation — for remote volumes, the **SSH user** on the target host. The same
  drive plugged into a different account lands at a different path.

- **`/run/media` is tmpfs-backed and label-derived.** The mount point is created
  on demand and named after the filesystem **label**; an unlabeled filesystem
  falls back to its UUID. If you need a stable, predictable path, use the fstab
  (Option A) model instead.

- **Generated scripts take the mountpoint of the moment.** `nbkp sh` cannot
  leave a discovered mountpoint for later, so it writes in where the drive is
  mounted when the script is generated. Generate the script again if the label,
  the user or the host changes where udisks mounts it, or use the fstab (Option
  A) model for a script that never needs regenerating.

- **Wrong-drive safety comes from UUID + sentinel.** udisks mounts strictly by
  UUID, so the correct physical device is always selected regardless of where it
  lands. The `.nbkp-vol` sentinel then confirms the mounted content is the
  expected volume. There is no longer any reliance on a pre-configured systemd
  mount unit for this guarantee.

- **The passphrase is piped without a trailing newline.** udisks
  `--key-file /dev/stdin` reads the raw bytes as the key, so nbkp delivers the
  passphrase exactly (no newline). This is transparent to the credential
  provider configuration.

- **All passphrases are read up front, even for absent drives.** Before probing
  any device, nbkp retrieves every passphrase-id in the config, including drives
  that are not plugged in and volumes `--volume` excluded.
  - Why: OS secret stores re-prompt for approval after the accessing binary
    changes (a Python or nbkp upgrade). Reading them all means one interactive
    run grants approval for every drive, and later runs stay unattended.
  - Failures are warnings, not errors. A missing passphrase only breaks a drive
    that is actually present, and the mount step reports that.
  - The `prompt` provider is not prefetched.
  - Run `nbkp credentials keyring-status` to trigger the approval pass on
    demand, without mounting anything.

  See
  [Why prefetch every passphrase](./internals.md#why-prefetch-every-passphrase).
