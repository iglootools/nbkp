# Architecture

For contributors navigating the codebase: what nbkp is built with, the external
tools it orchestrates, how its modules depend on each other, and where new code
goes.

For the domain model, see [Domain](./domain.md); for every config field, see the
[Configuration Reference](./config-reference.md). For runtime behavior and
design decisions, see [Internals](./internals.md).

<!-- toc -->
**On this page**

- [Stack](#stack)
- [Building Blocks](#building-blocks)
  - [Data transfer](#data-transfer)
  - [Mount management](#mount-management)
  - [Snapshots](#snapshots)
  - [Discovery & safety](#discovery--safety)
  - [Credentials](#credentials)
- [Module Overview](#module-overview)
  - [Layering](#layering)
  - [Package Map](#package-map)
- [Where New Code Goes](#where-new-code-goes)
<!-- tocstop -->

## Stack

nbkp is a Python package with a command line, and no server or daemon:

- **Typer** declares the commands, and **Rich** prints for people.
- **pydantic** validates the config and describes its fields.
- **Fabric** and **Paramiko** run commands on remote hosts, over SSH.
- **Jinja** renders the scripts that nbkp generates.

[pyproject.toml](../pyproject.toml) lists the rest, each with its reason.

## Building Blocks

nbkp is a thin orchestrator over proven, standard tools — no custom storage
format, transfer protocol, or encryption. It composes the following and defers
to each for the hard parts:

### Data transfer

- **rsync** — does the actual file copy (incremental, delete-aware, filter
  rules), locally and over SSH. Files land as plain directories, so restoring is
  just a copy. Flag defaults and the `--hard-links` rationale:
  [Rsync Defaults](./internals.md#rsync-defaults); exact invocations:
  [Rsync synchronization](./internals.md#rsync-synchronization).
- **SSH** — transport and remote control. rsync runs over the OpenSSH `ssh`
  client (`-e ssh`, proxy-jump chains), while preflight checks, snapshot
  operations, and the mount lifecycle run remote commands via Fabric/Paramiko.
  The best reachable endpoint is chosen per run:
  [Endpoint Filtering](./internals.md#endpoint-filtering); SSH option mapping:
  [SSH transport](./internals.md#ssh-transport).
- **git** — mirrors repositories, those of a list or of a directory:
  [Git Syncs](./internals.md#git-syncs).
- **PyGithub** and **requests** — list the repositories of an account on GitHub,
  and on the other forges, which git then mirrors:
  [Forge Syncs](./internals.md#forge-syncs).
- **rclone** — copies to and from cloud storage:
  [rclone syncs](./internals.md#rclone-syncs).
- **restic** — backs up to an encrypted, deduplicated repository:
  [restic syncs](./internals.md#restic-syncs).
- **Borg 2** — does the same, and is a beta:
  [Borg syncs](./internals.md#borg-syncs).
- **Database dump tools** (`pg_dump`, `mysqldump`, `mariadb-dump`, `sqlite3`) —
  each database's own, so a dump is restored without nbkp:
  [Database syncs](./internals.md#database-syncs).

### Mount management

- **udisks2** (`udisksctl`) — the unlock → mount → umount → lock lifecycle of
  removable and encrypted drives, on Linux hosts, local and remote alike. No
  `sudo` and no `systemctl` in the mount path:
  [Volume Mount Management](./internals.md#volume-mount-management),
  [Why udisks2](./internals.md#why-udisks2).
- **polkit** — the *only* authorization mechanism for udisks. A single generated
  rule (`50-nbkp.rules`) lets the backup user unlock/mount/lock without a
  password — required because nbkp runs over SSH or from a timer in an inactive
  session: [Why polkit-only](./internals.md#why-polkit-only).
- **`diskutil`** — the same lifecycle for APFS volumes and disk images,
  encrypted or not, on the Mac that runs nbkp. It needs neither `sudo` nor
  setup: [Mounting on macOS](./internals.md#mounting-on-macos).
- **D-Bus** (`jeepney`, `systemd-stdio-bridge`) — the one call to udisks that
  `udisksctl` cannot make, unlocking a VeraCrypt volume:
  [VeraCrypt on Linux](./internals.md#veracrypt-on-linux).
- **VeraCrypt** — opens and closes VeraCrypt volumes in files on the Mac that
  runs nbkp, as macOS cannot. On Linux udisks does it, without VeraCrypt:
  [Mounting on macOS](./internals.md#mounting-on-macos).
- **gocryptfs** — encryption at rest for a folder of a Linux host. The operator
  creates it once, and nbkp opens and closes it, through FUSE and without a
  permission: [Encrypted folders](./internals.md#encrypted-folders).
- **fscrypt** — the same with the encryption that ext4 has of its own. It needs
  neither FUSE nor a permission to unlock a folder, and root once to set up the
  filesystem.
- **LUKS / dm-crypt** (`cryptsetup`) — encryption at rest for drives and disk
  images on Linux, one of the kinds that nbkp unlocks. nbkp has no encryption of
  its own ([Encryption](./domain.md#encryption)). The operator only uses
  `cryptsetup` once, to create the LUKS volume. At runtime nbkp never calls it
  directly: udisks unlocks/locks the container and nbkp discovers the cleartext
  device:
  [Volume Mount Management → Encrypted volumes](./internals.md#volume-mount-management),
  [Why no `dm-crypt` kernel module check](./internals.md#why-no-dm-crypt-kernel-module-check).

### Snapshots

- **btrfs** (`btrfs-progs`) — copy-on-write, space-efficient point-in-time
  snapshots: rsync writes to a `staging` subvolume, then a read-only snapshot is
  taken. Pruning needs the `user_subvol_rm_allowed` mount option:
  [Snapshot Lifecycle](./internals.md#snapshot-lifecycle),
  [Btrfs snapshot operations](./internals.md#btrfs-snapshot-operations).
- **ZFS** (`zfs`) — copy-on-write snapshots of the dataset mounted at `staging`,
  taken by a normal user that `zfs allow` gave the permissions to:
  [Snapshot Lifecycle](./internals.md#snapshot-lifecycle),
  [ZFS snapshot operations](./internals.md#zfs-snapshot-operations).
- **Reflinks** (`cp --reflink`, or `cp -c` on macOS) — copy-on-write without a
  snapshot feature in the filesystem, for XFS and APFS: rsync writes to a
  `staging` directory, then its files are cloned into a new one:
  [Snapshot Lifecycle](./internals.md#snapshot-lifecycle),
  [Reflink snapshot operations](./internals.md#reflink-snapshot-operations).
- **Hard links** — the filesystem-agnostic alternative to them: rsync
  `--link-dest` references the previous snapshot so unchanged files are shared.
  Works on any filesystem with hard-link support:
  [Snapshot Lifecycle](./internals.md#snapshot-lifecycle),
  [Hard-link snapshot operations](./internals.md#hard-link-snapshot-operations).

### Discovery & safety

- **Sentinel files** (`.nbkp-vol` / `.nbkp-src` / `.nbkp-dst`) — nbkp's own
  guard, not an external tool: a sync runs only when all its sentinels are
  present with the ids of `nbkp.lock`, so an unmounted or wrong drive is never
  written to: [Sentinels](./domain.md#sentinels-presence-is-proven).
- **util-linux / coreutils** (`findmnt`, `lsblk`, `stat`, `test`, …) — the small
  probes behind preflight and mount discovery: `findmnt` (where a device is
  mounted + live mount options), `lsblk` (the unlocked cleartext device), `stat`
  (filesystem detection). Their availability is itself checked:
  [Pre-flight Checks](./internals.md#pre-flight-checks); the full command list
  is in the
  [External Commands Reference](./internals.md#external-commands-reference).

### Credentials

- **keyring** (OS secret stores: macOS Keychain, Linux SecretService, …) — the
  default source for the passphrases of volumes and the credentials of syncs.
  They stay on the operator's machine. A passphrase is delivered to the server
  only transiently at unlock time, never stored server-side, and a sync's
  credential only when the sync allows it:
  [Why keyring as the default credential provider](./internals.md#why-keyring-as-the-default-credential-provider).

<!-- rumdl-disable -->
<!-- BEGIN MODULE OVERVIEW (auto-generated by: iglootools repo docs depgraph — do not edit manually) -->
## Module Overview

Dependencies between top-level modules (auto-generated via `iglootools repo docs depgraph`):
```mermaid
graph TD
    backup["backup/"]
    chaos["chaos/"]
    cli["cli/"]
    clipboard["clipboard"]
    cliwiring["cliwiring/"]
    config["config/"]
    credentials["credentials/"]
    demo["demo/"]
    disks["disks/"]
    fsprotocol["fsprotocol"]
    hostengine["hostengine/"]
    hosts["hosts/"]
    identity["identity/"]
    kebab["kebab"]
    lockfile["lockfile"]
    mountengine["mountengine/"]
    ordering["ordering/"]
    paste["paste"]
    policy["policy"]
    preflight["preflight/"]
    remote["remote/"]
    runlock["runlock"]
    sentinel["sentinel"]
    services["services/"]
    sh["sh/"]
    shelltemplate["shelltemplate"]
    snapshotengine["snapshotengine/"]
    sync["sync/"]
    syncengine["syncengine/"]
    theme["theme/"]
    yamledit["yamledit"]

    backup --> cliwiring
    backup --> config
    backup --> disks
    backup --> fsprotocol
    backup --> identity
    backup --> lockfile
    backup --> ordering
    backup --> policy
    backup --> preflight
    backup --> remote
    backup --> runlock
    backup --> snapshotengine
    backup --> sync
    backup --> theme
    chaos --> backup
    chaos --> cliwiring
    chaos --> config
    chaos --> credentials
    chaos --> disks
    chaos --> identity
    chaos --> kebab
    chaos --> lockfile
    chaos --> policy
    chaos --> preflight
    chaos --> remote
    chaos --> runlock
    chaos --> sync
    chaos --> theme
    cli --> backup
    cli --> chaos
    cli --> cliwiring
    cli --> config
    cli --> credentials
    cli --> demo
    cli --> disks
    cli --> hosts
    cli --> identity
    cli --> ordering
    cli --> preflight
    cli --> remote
    cli --> services
    cli --> sh
    cliwiring --> clipboard
    cliwiring --> config
    cliwiring --> credentials
    cliwiring --> disks
    cliwiring --> identity
    cliwiring --> kebab
    cliwiring --> lockfile
    cliwiring --> ordering
    cliwiring --> paste
    cliwiring --> policy
    cliwiring --> preflight
    cliwiring --> remote
    cliwiring --> runlock
    cliwiring --> sync
    cliwiring --> syncengine
    cliwiring --> theme
    config --> cliwiring
    config --> kebab
    credentials --> cliwiring
    credentials --> config
    credentials --> policy
    credentials --> theme
    demo --> backup
    demo --> cliwiring
    demo --> config
    demo --> credentials
    demo --> disks
    demo --> identity
    demo --> kebab
    demo --> lockfile
    demo --> ordering
    demo --> policy
    demo --> preflight
    demo --> remote
    demo --> sync
    demo --> theme
    disks --> cliwiring
    disks --> config
    disks --> credentials
    disks --> kebab
    disks --> mountengine
    disks --> policy
    disks --> remote
    disks --> runlock
    disks --> theme
    disks --> yamledit
    hosts --> cliwiring
    hosts --> config
    hosts --> mountengine
    hosts --> paste
    hosts --> preflight
    identity --> cliwiring
    identity --> config
    identity --> credentials
    identity --> disks
    identity --> fsprotocol
    identity --> lockfile
    identity --> mountengine
    identity --> policy
    identity --> remote
    identity --> sentinel
    identity --> shelltemplate
    identity --> snapshotengine
    identity --> syncengine
    identity --> theme
    lockfile --> config
    lockfile --> kebab
    mountengine --> config
    mountengine --> credentials
    mountengine --> fsprotocol
    mountengine --> remote
    mountengine --> shelltemplate
    ordering --> cliwiring
    ordering --> config
    ordering --> policy
    ordering --> remote
    ordering --> theme
    preflight --> cliwiring
    preflight --> config
    preflight --> credentials
    preflight --> disks
    preflight --> fsprotocol
    preflight --> hostengine
    preflight --> hosts
    preflight --> identity
    preflight --> lockfile
    preflight --> mountengine
    preflight --> policy
    preflight --> remote
    preflight --> snapshotengine
    preflight --> syncengine
    preflight --> theme
    remote --> config
    remote --> fsprotocol
    remote --> kebab
    runlock --> config
    runlock --> kebab
    services --> cliwiring
    services --> config
    services --> credentials
    sh --> cliwiring
    sh --> config
    sh --> disks
    sh --> fsprotocol
    sh --> hostengine
    sh --> identity
    sh --> lockfile
    sh --> ordering
    sh --> remote
    sh --> runlock
    sh --> sentinel
    sh --> shelltemplate
    sh --> snapshotengine
    sh --> sync
    sh --> syncengine
    snapshotengine --> config
    snapshotengine --> fsprotocol
    snapshotengine --> kebab
    snapshotengine --> remote
    sync --> config
    sync --> credentials
    sync --> fsprotocol
    sync --> kebab
    sync --> lockfile
    sync --> ordering
    sync --> policy
    sync --> preflight
    sync --> remote
    sync --> sentinel
    sync --> snapshotengine
    sync --> syncengine
    sync --> theme
    syncengine --> config
    syncengine --> credentials
    syncengine --> fsprotocol
    syncengine --> remote
    syncengine --> sentinel
    theme --> policy
```
<!-- END MODULE OVERVIEW -->
<!-- rumdl-enable -->

### Layering

Each domain module (`disks/`, `preflight/`, `backup/`, …) keeps three parts side
by side: its core logic, its presentation (`output.py` / `output/`), and its
Typer sub-app (`cli/`). The rules below keep them decoupled.

`iglootools repo checks lint boundaries` (part of `iglootools repo checks lint`)
enforces the rules through the
[import-linter](https://import-linter.readthedocs.io/) contracts in
`pyproject.toml` (`[tool.importlinter]`). The generated graph above only *shows*
dependencies. The contracts are what reject a new import that breaks a rule:

- **`nbkp` never imports `iglootools_nbkp`,** the package of
  [our own commands](building-and-testing.md#commands-of-our-own), which users
  do not have. In that package, only the `cli.py` modules import `rich` or
  `typer`, and the package of one command group imports no other group's.

- **No module imports another module's `cli/` package.** Wiring that several
  sub-apps need lives in `cliwiring/` instead:
  - the options they share (`options.py`);
  - loading the config (`load_config_or_exit`);
  - resolving endpoints;
  - the managed mount lifecycle and its progress bars;
  - reporting the errors every command can meet (an invalid config, an unknown
    name, a held run lock) and exiting with their code;
  - preflight checks with progress;
  - the `Runtime` holding the host I/O a command performs.

  Only `cli/` sub-apps and the root `cli/` app import `cliwiring/`. Only the
  root `cli/` app imports the sub-apps. Nothing in nbkp imports the root app:
  the `nbkp` entry point is its only caller.

- **Decisions live in core, display in `output` modules.** Importing a core
  package (`nbkp.disks`, `nbkp.preflight`, `nbkp.sync`, …) loads neither Rich
  nor Typer. Presentation is imported explicitly from `output` modules.
  - **Core modules import neither `theme/` nor `rich` / `typer`.** Those that
    judge findings (`sync/`, `backup/`, `preflight/`, `disks/`) import `policy`,
    which holds `Strictness`, `Severity` and `classify_severity`, which decides
    whether a finding is fatal.
  - **`theme/`** holds the visual vocabulary those modules share: severity
    symbols and styles, and the dry-run labels.
  - **`output` modules** may import Rich and `theme/`, but not Typer,
    `cliwiring/` or any `cli/` package.
  - **Core code never imports an `output` module,** its own included. The "Only
    presentation code imports output modules" contract lists what may.
  - **A core module never imports its own `cli/` package.** The "Only the root
    app imports a CLI sub-app" contract enforces this. The forbidden contract
    skips that edge, because source and target overlap.
  - **The `prompt` credential provider** gets its terminal prompt injected as a
    `Runtime` port. The real one is in `cliwiring/credentials.py`.

  The two-way edges between `cliwiring/` and the modules in the graph above are
  between a module's `cli/` subpackage and `cliwiring/`, never with the module's
  core. The sub-apps sit above `cliwiring/`, the module cores below it.

  `tests/test_core_imports.py` asserts the outcome as well. It imports every
  core module, testkits and `demo/seed.py` included, in a fresh interpreter, and
  checks that neither Rich nor Typer loaded.

- **`config/` is the base layer.** Its core (models, loader) imports nothing
  else from nbkp. These live outside it:
  - **Endpoint selection** lives in `remote/`: the `EndpointFilter` /
    `ResolvedEndpoint` models (`remote/endpoints.py`) and the algorithm
    (`remote/resolution.py`). Config's display code takes the selected endpoints
    through a structural protocol rather than importing them.
  - **Transport primitives** (`run_on_volume`, `check_command_available`) are in
    `remote/dispatch.py`.
  - **Host probes** (sentinels, directories, symlinks) are in
    `remote/probes.py`, beside the transport primitives. Preflight builds its
    checks on them, and `snapshotengine/` uses the same reads to list an
    endpoint's `snapshots/` and read a symlink. Each caller wraps them with its
    own error policy.

- **Core packages are ordered.** What runs a backup sits above what checks it,
  then the disks and the engines, then the transport, with `config/` at the
  base. The order itself is the `layers` list of the "Core packages are layered"
  contract in [pyproject.toml](../pyproject.toml).

  A package imports only the packages below it, and siblings (`|` in the
  contract) do not import each other, so no import cycle can form between core
  packages. The ordering covers each package's core, its `output` code and its
  testkit; `cli/` subpackages sit above all of it (they are constrained by the
  rules above instead). A new core package needs a place in this order.

- **A package is either an interface or a toolkit.**
  - **Interface packages** (`config/`, `disks/`, `preflight/`) are imported
    through the package: their `__init__` re-exports what other packages use,
    and their other submodules are implementation details that no other package
    imports directly. Only their `output`, `cli/` and testkit packages are
    imported by path. A contract holds this for each of them.
  - **Toolkit packages** (`remote/`, `mountengine/`, `snapshotengine/`,
    `syncengine/`, `cliwiring/`) are sets of independent modules, imported by
    module: a caller wants `remote.endpoints` or `snapshotengine.common`, not
    the whole package. Their `__init__` re-exports nothing.
  - The single-module leaves (`policy`, `fsprotocol`, `runlock`) and the
    remaining packages are imported by whatever they expose.

- **`theme/` is a presentation leaf.** It imports nothing from nbkp but
  `policy`, and not Typer, since every `output` module imports it.

- **Test and demo fixtures (`testkit`) follow the same rules as core code.**
  They build scenarios for the tests. They also ship in the wheel for
  `nbkp demo`, which imports them at runtime.
  - **They sit in their package's layer and import neither Rich nor Typer.** A
    Docker failure is a `DockerError` the demo CLI renders.
  - **No runtime code imports them.** Some need an optional extra, such as
    `docker`, so the import would fail on a plain install. The "Only the demo
    and other testkits import a testkit" contract lists what may.

### Package Map

Where each concern lives, ordered by the layers above, from the base up:

| Layer | Packages | Contents |
|---|---|---|
| Base | `config/` | Config models (`config/protocol/`: one module per entity, plus `errors.py` for validation codes) and the YAML `loader.py` |
| Shared leaves | `policy.py`, `fsprotocol.py`, `lockfile.py`, `sentinel.py`, `runlock.py`, `hostengine/`, `clipboard.py`, `paste.py`, `yamledit.py`, `shelltemplate.py` | `policy`: strictness and severity classification. `fsprotocol`: sentinel names, directory layout, snapshot types. `lockfile`: `nbkp.lock`, which has the ids of the drives and folders, and what each destination is a copy of. `sentinel`: what the sentinels of volumes and endpoints hold. `runlock`: where the run lock lives and how it is held, shared by every command that mounts drives or modifies destinations and by the script `sh` generates. `hostengine`: what is particular to one kind of host that holds volumes, one engine each; only WSL2 has one (`wsl.py`). The host finds its own engine, so the rest never knows which it is. `clipboard`, `paste`: put a script on the clipboard, or upload it for another host to download. `yamledit`: edit a config file that a person wrote, keeping its comments. `shelltemplate`: render the scripts that nbkp generates |
| Naming | `kebab.py` | How an enum member is written outside the code. Every layer may import it |
| Transport | `remote/` | Endpoint models and selection (`endpoints.py`, `resolution.py`), SSH argument building (`ssh.py`), Fabric/Paramiko (`fabricssh.py`) and per-command connection reuse (`pool.py`), transport primitives (`dispatch.py`) |
| Domain cores | `credentials/`, `ordering/`, `mountengine/`, `disks/`, `hosts/`, `services/`, `snapshotengine/`, `syncengine/`, `identity/`, `preflight/`, `sync/`, `backup/`, `sh/` (from the base up) | The behavior of each command, described below |
| CLI wiring | `cliwiring/` | Wiring shared by sub-apps, described below |
| Demo and faults | `demo/`, `chaos/` | The fixtures and commands of `nbkp demo`, and those of `nbkp chaos`, which breaks a drive of its own on purpose and checks that nbkp copes. They sit on top: nothing but the root app imports them |
| Presentation | `theme/` | Severity display, dry-run labels |
| Root app | `cli/` | The top-level Typer app (`app.py`), which mounts every sub-app |

CLI wiring (`cliwiring/`), shared by sub-apps:

- shared command-line options;
- the `--output` formats and JSON printing (`output_format.py`);
- the step progress bar (`progress.py`);
- the `Invocation` that echoes the current flags in suggested follow-up commands
  (`invocation.py`). Preflight's reports take it through the `SuggestedCommands`
  protocol in `preflight/output/commands.py`;
- config loading and credential prompting;
- the mount lifecycle and its progress bars;
- holding the run lock, or exiting when another command holds it (`lock.py`);
- reporting the errors every command can meet, worded in `output.py`, and
  exiting with their code (`errors.py`);
- preflight with progress;
- the `Runtime` ports (`runtime.py`), which the root callback installs and tests
  replace: host commands, local tools, rsync, clock, credential sources, and the
  environment, home and platform directories the config search reads.

Domain cores:

- **`credentials/`** — credential providers (keyring, env, command, prompt), for
  the passphrases of volumes and the credentials of syncs, and the per-run
  cache.

- **`services/`** — using a service by hand: the environment variables that give
  its tool the setup nbkp has (`environment.py`), and the lines that set them in
  each shell (`shell.py`).

- **`mountengine/`** — the engines that unlock, mount, unmount and lock a
  volume, one package per way of doing it (`udisks/`, `apfs/`, `diskimage/`,
  `veracrypt/`, `gocryptfs/`, `fscrypt/`). Engines do not import each other:
  what they share sits beside them. That is the interface each one implements
  (`engine.py`), the results and failure kinds (`results.py`), the probed state
  (`capabilities.py`, `observation.py`), what to undo after a run (`restore.py`)
  and the errors (`errors.py`). `engines.py` sits above them and picks the
  engine of a volume's `mount` config. The modules that only hold data never
  import an engine, a rule an import-linter contract holds.

  `udisks/` builds the `udisksctl` commands (`commands.py`), reads the device
  state (`detection.py`), runs the steps and their retries (`lifecycle.py`),
  checks the host's setup (`checks.py`), attaches disk images (`image.py`),
  unlocks VeraCrypt volumes over D-Bus (`veracrypt.py`) and generates the polkit
  rule (`auth.py`). It also compares a drive with its description in the config
  (`drive.py`), and generates a script that does the same without nbkp
  (`drive_script.py`).

  `apfs/`, `diskimage/` and `veracrypt/` only say how to find, unlock and lock
  their kind of volume on macOS. `macos.py`, beside them, does the rest for all
  three. VeraCrypt volumes on Linux are the work of `udisks/`.

  `gocryptfs/` and `fscrypt/` only say how to find, open and close their
  folders. `folders.py`, beside them, does the rest for any tool that encrypts a
  folder.

- **`hosts/`** — setting up a host. `mountengine/udisks/` works out the steps
  and the script.

- **`disks/`** — mounting the volumes of a config, whichever engine each one
  uses:
  - which volumes a command acts on (`selection.py`), and mounting and
    unmounting them in order (`mounting.py`);
  - whether each drive is what the config says (`check.py`);
  - their status (`status.py`), and how serious each problem is (`severity.py`);
  - dry-run planning (`plan.py`);
  - the mount session (`session.py`). It runs a command's whole mount session:
    run lock, passphrase prefetch, mount, the command's work, umount. Below it
    is the same minus the lock, for callers that bring their own passphrases.

  `check`, `troubleshoot` and `snapshots prune` reach the mount session through
  `cliwiring/mount.py` (`managed_mount_or_exit`), which adds the progress bars
  and the error reports.

- **`preflight/`** — the two-layer check system described in
  [Preflight Conditional Probing](./internals.md#preflight-conditional-probing):
  - observation (`volume_checks.py`, `endpoint_checks.py`, `ssh_checks.py`,
    `snapshot_checks.py`), walked layer by layer by `checks.py`. Which SSH
    endpoints it probes, and through which volume, is decided in
    `endpoint_scope.py`, and what each host needs in `needs.py`. Neither
    contacts a host. `packages.py` names the packages that bring it, for
    `hosts setup`;
  - interpretation (`status/`, one module per layer);
  - `troubleshoot.py` collects the issues `troubleshoot` explains. It probes
    hosts to gather the facts their fixes need (cleartext devices, newest
    snapshots, polkit rules). The issues and facts themselves are plain data in
    `issues.py`;
  - `suggestions.py` finds what could be protected better, and is not: folders
    without snapshots, and snapshots taken by a weaker engine than the
    filesystem has;
  - `output/` renders `check` and `troubleshoot`, including remediation text,
    without I/O: it reads `issues.py`, never `troubleshoot.py`. The remediation
    is one module per layer, as `status/` is (`remediation/ssh.py`, `volume.py`,
    `endpoint.py`, `sync.py`), with what they share in `remediation/common.py`.
    It also holds the sentence each problem kind is shown as (`messages.py`).

- **`snapshotengine/`** — the engines that take snapshots of a destination, or
  of a [source](./internals.md#how-each-engine-works), one package per mechanism
  (`btrfs/`, `hardlink/`, `reflink/`, `zfs/`). Engines do not import each other:
  what they share sits beside them. That is listing snapshots, moving `latest`
  and pruning (`common.py`), choosing which snapshots to keep (`retention.py`),
  deleting a snapshot that is an ordinary directory and cleaning up the
  half-written ones (`directories.py`), and their errors (`errors.py`).
  `engines.py` sits above them and picks the engine of a snapshot mode. It has
  no CLI of its own: the `snapshots` commands are in `backup/`.

- **`syncengine/`** — the engines that move a sync's data, one package per tool
  so that each one's dependencies stay apart. Engines do not import each other,
  `forge/` aside: what they share sits beside them. That is running a command,
  streaming its output, stopping it and handing it secrets (`process.py`), which
  its output is cleared of (`masking.py`), doing so on a volume's host
  (`host.py`), reading a configuration file to send there (`configfile.py`),
  asking a question there with a time limit (`bounded.py`), and where an engine
  reads a source that has snapshots (`paths.py`). `engines.py` sits above them
  and answers what preflight asks of any sync: the programs it needs, and
  whether its service answers (`service.py`).
  - `rsync/` builds the rsync command and runs it (`command.py`), and checks
    that a host's rsync is recent enough (`health.py`).
  - `command/` builds and runs the command of a command sync (`command.py`), and
    its `available-when` (`availability.py`).
  - `git/` mirrors git repositories (`mirror.py`), with code that takes any list
    of them (`repositories.py`). A shell script does it on the volumes' host
    (`mirror.sh`), and another asks servers whether they answer
    (`reachable.sh`). `script.py`, beside the engines, sends such a script to
    the host.
  - `forge/` lists the repositories of a forge's accounts and mirrors them
    (`mirroring.py`). It is the one engine that builds on another, `git/`. What
    differs between forges is a package for each, behind the protocol of
    `engine.py`, and `engines.py` picks one. `github/` is the only package that
    imports PyGithub, in `api.py`. The others read the API through `rest.py`.
  - `rclone/` copies to or from cloud storage (`engine.py`), also with scripts:
    one for the copy (`transfer.sh`), and one that asks whether the service can
    be used (`check.sh`, from `check.py`). `sentinel.py` says which sync a
    folder belongs to. `mega.py` asks whether MEGA can be reached.
  - `restic/` backs up to an encrypted repository (`engine.py`), also with
    scripts: one backs up, then deletes old snapshots (`backup.sh`), and one
    asks whether the repository opens (`check.sh`).
  - `borg/` does the same with Borg 2 (`engine.py`, `backup.sh`, `check.sh`).
    What it shares with `restic/` is in `repository.py`.
  - `database/` dumps databases with their own tools (`engine.py`), with a
    script for the dumps (`dump.sh`), and one that asks whether the server lets
    nbkp in (`check.sh`).

  `preflight/`, `sync/` and `sh/` build on it.

- **`sync/`** — each sync's plan of steps (`plan.py`, whose commands
  `run --dry-run` previews), orchestration and results (`orchestration.py`,
  `results.py`), and in `modes/` how a plan is carried out: step by step, or
  only each step's read-only preview on a dry run (`steps.py`), with the sync's
  engine (`transfer.py`), the steps of the engines that snapshot `staging/`
  (`staging.py`), those of hard-link snapshots (`hardlink.py`), and the cleanup
  of half-written snapshots (`orphans.py`).

- **`ordering/`** — the backup graph and its topological order (`graph.py`), its
  drawings (`output.py`), its picture and video (`browser.py`), and the page of
  `ordering graph -o html` (`page/`,
  [how it works](./internals.md#the-page-of-the-backup-graph)).

- **`backup/`** — the commands that act on backups once preflight has run:
  - `pipeline.py` (`run_backup`) runs the `nbkp run` pipeline start to end: run
    lock, passphrase prefetch, mount, preflight, syncs, umount. It is followed
    through a `RunObserver`. The same module holds the preflight-then-syncs half
    (`check_and_run`) and how results are judged.
  - `snapshots_show.py` and `snapshots_prune.py` implement `snapshots show` and
    `snapshots prune` on the snapshot operations. `snapshots_disposition.py`
    decides, from preflight and the strictness, which syncs they read, skip or
    report as errors; `snapshots_models.py` holds their results.
  - `output/` holds the presentation: `pipeline.py` (the results panel, the
    abort message and `run -o json`) and `snapshots.py` (the show and prune
    tables). `demo output` renders both.
  - `cli/` holds the `run` command and the `snapshots` command group.
    `execution.py` runs the pipeline with the live display, for `run` and
    `snapshots create`.

- **`sh/`** — standalone script generation: per-sync facts (`spec.py`),
  preflight and sync steps (`preflight.py`, `steps.py`), shell quoting
  (`quoting.py`), the `backup.sh.j2` template, the mountpoints of volumes
  without a path (`mountpoints.py`), and the messages `nbkp sh` prints
  (`output.py`).

Outside the runtime layers, `demo/` implements `nbkp demo`:

- `seed.py` holds the seeding workflow. Like a core module, it imports neither
  Rich nor Typer.
- `graph.py` holds the config of what it adds to the chain of rsync syncs (git,
  drives, S3, a database, restic, Borg and a command), and `hosts.py` starts the
  servers, and makes the drives and the repositories for it, with the scripts of
  `services/`. The [end-to-end tests](../tests/e2e/test_graph.py) run the same
  graph.
- With `--no-privileged`, both leave out what has to be mounted. With
  `--ssh-key`, `seed.py` starts no container: those of
  [compose.yaml](../demo/compose.yaml) already run, with the image of
  `demo/image/`.
- `cli/` holds its Typer sub-app and the `nbkp-demo` entry point. The entry
  point lives there so that importing `nbkp.demo.seed` does not load Typer.

The testkits supply test scenarios: `remote/testkit/` for Docker and SSH
fixtures, `sync/testkit/` for seeding and result helpers, `config/testkit.py`,
and `preflight/testkit/`.

## Where New Code Goes

| Addition | Goes in | Follow |
|---|---|---|
| A command | `<command>_cmd.py` in the `cli/` of the package it is about, which the root app in `nbkp/cli/app.py` mounts | [cli.md](./guidelines/cli.md) |
| A config field | the model of its entity, in `nbkp/config/protocol/` | [config.md](./guidelines/config.md) |
| A rule that a config must respect | a validator beside the model, or in `config.py` when it spans several, with a kind in `errors.py` | [Error Codes](./config-reference.md#error-codes), which documents each |
| A preflight check | `nbkp/preflight/` | [nbkp/preflight/guidelines.md](../nbkp/preflight/guidelines.md) |
| A mount engine | a package in `nbkp/mountengine/` | [mount-engines.md](./guidelines/mount-engines.md) |
| A snapshot engine | `nbkp/snapshotengine/` | [snapshot-engines.md](./guidelines/snapshot-engines.md) |
| A sync engine | a package in `nbkp/syncengine/` | [sync-engines.md](./guidelines/sync-engines.md) |
| A script that nbkp generates | a template in the `templates/` of its package | [generated-script.md](./guidelines/generated-script.md) |
| A core package | a layer of its own in the `layers` contract | [Layering](#layering) |
