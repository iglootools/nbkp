# Mount Engines

What adding a mount engine must respect and update: the code, the tests and the
documents. Read it before adding one, or before changing the commands an
existing one runs. How the existing ones work is in
[internals.md › Volume Mount Management](../internals.md#volume-mount-management).

<!-- toc -->
**On this page**

- [Rules](#rules)
  - [Never wait for somebody](#never-wait-for-somebody)
  - [Keep what is particular to a system in its engine](#keep-what-is-particular-to-a-system-in-its-engine)
  - [Record what was found before changing it](#record-what-was-found-before-changing-it)
  - [Mount without root](#mount-without-root)
- [Code](#code)
  - [Update every place a mount engine reaches](#update-every-place-a-mount-engine-reaches)
  - [Have preflight check all that an engine needs of its host](#have-preflight-check-all-that-an-engine-needs-of-its-host)
- [Tests](#tests)
  - [Test an engine on a real volume](#test-an-engine-on-a-real-volume)
- [Documents](#documents)
  - [Document an engine where users choose one](#document-an-engine-where-users-choose-one)
<!-- tocstop -->

## Rules

### Never wait for somebody

No command of an engine may ask a question, in a terminal or in a dialog:

- **Give the passphrase on stdin,** with the option that makes the command read
  it there, and never as an argument, which other users can see.
- **Read the state of a volume without opening it.** Try the command by hand on
  a locked volume first: some that only read ask for the passphrase.
- **Bound every command on macOS in time,** by running it through the `RunFn` an
  engine is given.
- **Do not try a passphrase again** once it was refused.

**Why:** nbkp runs unattended. A dialog blocks the run until somebody is back,
and `diskutil image info` opened one on a user's screen while this was written.

**Checked by:** `test-unit`, that the engines on macOS give every command a time
limit and stdin. **Not checked:** judgement.

### Keep what is particular to a system in its engine

Outside `nbkp/mountengine/<engine>/`, no code asks which system a host runs. It
asks the engine, or decides by engine with a `match` that names every one.

**Why:** an engine can then be removed by deleting its package and following
`lint-types`, and what a system needs is explained in one place.

**Checked by:** `lint-boundaries`, that engines do not import each other.
**Not checked:** judgement.

### Record what was found before changing it

Call `on_found` with the state of the volume before the first command that
changes it.

**Why:** it is what tells nbkp
[what to undo](../internals.md#leaving-volumes-as-they-were-found), also when
the run is interrupted in the middle of an unlock.

**Not checked:** judgement.

### Mount without root

The engine works as a normal user. When a host needs a permission, preflight
reports it with the command that grants it.

**Why:** nbkp never runs as root.

**Not checked:** judgement.

## Code

### Update every place a mount engine reaches

Add a `MountConfig` model with its `engine` to `nbkp/config/protocol/volume.py`,
then run `mise run lint-types`: it fails in each place that has to know the
engine. The main ones:

| What | Where |
|---|---|
| Unlocking, mounting, unmounting, locking and reading the state | a `MountEngine`, in the engine's package in `nbkp/mountengine/` |
| Which package serves which name, and how to probe its tools | `nbkp/mountengine/engines.py` |
| Its line in `config show` | `nbkp/config/output.py` |
| The tools a host must have | `nbkp/preflight/status/ssh.py` |
| How to fix what preflight found | `nbkp/preflight/output/remediation/` |
| Its table in the config reference | `build-scripts/configdocs.py` |

Add its package to the import contract of the engines, in `pyproject.toml`. Each
new preflight error follows
[its own checklist](../../nbkp/preflight/guidelines.md).

**Why:** an engine that preflight does not know fails in the middle of a backup
instead of before it.

**Checked by:** `lint-types`, less the import contract and the config reference.

### Have preflight check all that an engine needs of its host

Check each of these when you add an engine, and again when an existing one runs
a new command or a new option of one:

- **Every program it runs,** also inside a `sh` script, is probed by its
  `probe_mount_tools` and has an `SshEndpointErrorKind`.
- **The oldest version that has every option it uses** is compared with the one
  on the host, unless every supported system ships a newer one. Then say so in
  the pull request.
- **Packages its own package only recommends,** such as `polkitd` for Debian's
  udisks2, are named in the fix that preflight prints.
- **A probe that looks for a file** knows where each documented system puts it.
  Run it in a container of each one, with and without the package.
- **No failure reads as inactive** unless the drive is only absent. A
  `MountFailureKind` that `_mount_lifecycle_failure_error` does not map becomes
  "not mounted", and the syncs are skipped without a failure.

**Why:** a missing `udevadm` made nbkp skip the backups of a local drive without
an error, and Fedora users were told that a package they had was missing.

**Checked by:** `test-unit`, that preflight looks for every program the udisks
engine runs, except inside scripts. **Not checked:** judgement.

## Tests

### Test an engine on a real volume

| Level | Where | What |
|---|---|---|
| Unit | `tests/mountengine/<engine>/` | the commands it runs, and what it does when one fails |
| Unit | `tests/preflight/` | each new error |
| Real volume | `tests/integration_remote/` for Linux, `tests/integration_fs/macos/` for macOS | the whole lifecycle, a wrong passphrase, and a volume that was already open |

**Why:** what these tools do is not all documented. That macOS locks an APFS
volume itself once unmounted came out of such a test.

**Not checked:** judgement.

## Documents

### Document an engine where users choose one

| Document | What to add |
|---|---|
| [features.md](../features.md#mount-management) | its row in the table of engines, and its support level |
| [domain.md](../domain.md#mount-managed-volumes) | what it mounts |
| [usage.md](../usage.md) | how to set up a volume, and its surprises |
| [internals.md](../internals.md#volume-mount-management) | its row, the commands it runs, and what is not obvious about it |
| `README.md` | what nbkp can unlock |

`mise run gen` updates the config reference.

**Why:** the user picks an engine by what holds the volume, and has to find its
UUID or its path first.

**Checked by:** `test-unit`, that each document but `README.md` names the
engine. **Not checked:** judgement.
