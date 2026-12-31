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
  - [Create the volumes of the tests with nbkp](#create-the-volumes-of-the-tests-with-nbkp)
  - [Install the tool where the tests run](#install-the-tool-where-the-tests-run)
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
then run `iglootools repo checks lint types`: it fails in each place that has to
know the engine. The main ones:

| What | Where |
|---|---|
| Unlocking, mounting, unmounting, locking and reading the state | a `MountEngine`, in the engine's package in `nbkp/mountengine/` |
| Which package serves which name, and how to probe its tools | `nbkp/mountengine/engines.py` |
| Creating its volumes, for `disks create-script` | `nbkp/disks/create.py`, or a `create_….py` beside it, what it says it would do in `nbkp/disks/output/`, and [the script's template](generated-script.md) |
| Listing the drives of a host, for an engine that mounts drives | a `drive.py` in its package, and `nbkp/mountengine/engines.py` |
| Its line in `config show` | `nbkp/config/output.py` |
| The tools a host must have | `nbkp/preflight/status/ssh.py` |
| How to fix what preflight found | `nbkp/preflight/output/remediation/` |
| Its table in the config reference | `tools/iglootools-nbkp/iglootools_nbkp/docs/configreference.py` |

Two things stay **silent**: the packages that bring its programs, in
`nbkp/preflight/packages.py`, without which `hosts setup` leaves installing them
to the user, and the package of the engine itself in the import contract of the
engines, in `pyproject.toml`. Each new preflight error follows
[its own checklist](../../nbkp/preflight/guidelines.md).

**Why:** an engine that preflight does not know fails in the middle of a backup
instead of before it.

**Checked by:** `lint-types`, less the two silent ones and the config reference.

- **Every kind of volume it mounts, `disks create-script` creates.** When it
  cannot, it says why, and [usage.md](../usage.md) says what to do instead.

### Have preflight check all that an engine needs of its host

Follow
[Check all that a run needs of a host](../../nbkp/preflight/guidelines.md#check-all-that-a-run-needs-of-a-host)
when you add an engine, and again when an existing one runs a new command or a
new option of one:

- **Its programs** are probed by its `probe_mount_tools`, and each has an
  `SshEndpointErrorKind`.
- **Its failures** are mapped by `_mount_lifecycle_failure_error`. A
  `MountFailureKind` it leaves out becomes "not mounted", and the syncs are
  skipped without a failure.

**Why:** the type checker only sees that preflight knows the engine, not what
the engine runs.

**Checked by:** `test-unit`, that preflight looks for every program the udisks
engine runs, except inside scripts. **Not checked:** judgement.

## Tests

### Test an engine on a real volume

| Level | Where | What |
|---|---|---|
| Unit | `tests/mountengine/<engine>/` | the commands it runs, and what it does when one fails |
| Unit | `tests/preflight/` | each new error |
| Real volume | `tests/integration_remote/` for Linux, `tests/integration_fs/macos/` for macOS | the whole lifecycle, a wrong passphrase, and a volume that was already open |

Most faults of a drive are only tested weekly, so
[run those tests on the branch](testing.md#run-the-weekly-tests-on-a-branch-that-can-break-them).

**Why:** what these tools do is not all documented. That macOS locks an APFS
volume itself once unmounted came out of such a test.

**Not checked:** judgement.

### Create the volumes of the tests with nbkp

A test creates its volumes with the script of `disks create-script`, through
[encrypted_folders.py](../../tests/integration_remote/encrypted_folders.py) for
folders and [creation.py](../../tests/integration_fs/macos/creation.py) on
macOS. Test the script itself too: every kind that it creates, running it a
second time, and stopping it halfway.

**Why:** the test then also shows that what nbkp creates, nbkp can mount.

**Not checked:** judgement.

**Exceptions:** a volume that nbkp does not create, but that users can have,
such as an image with an EFI partition, or a blank disk that stands in for a
drive. A comment says which it is.

### Install the tool where the tests run

Follow
[the steps for a sync engine](sync-engines.md#install-the-tool-where-the-tests-run),
less `mise.toml`. For macOS, install it in
[test-macos.yml](../../.github/workflows/test-macos.yml). Check in
[the matrix](../test-runtimes.md#the-matrix) that a runtime runs the new tests,
and run them once on Ubuntu, with
[`--test-runtime machine`](../test-runtimes.md).

**Why:** the containers have no AppArmor. Ubuntu's refused to mount gocryptfs in
`/srv`, where every test on Docker passed.

**Not checked:** judgement.

## Documents

### Document an engine where users choose one

| Document | What to add |
|---|---|
| [features.md](../features.md#mount-management) | its row in the table of engines, and its support level |
| [domain.md](../domain.md#mount-managed-volumes) | what it mounts |
| [usage.md](../usage.md) | how to set up a volume, and its surprises |
| [usage.md › Create encrypted volumes](../usage.md#create-encrypted-volumes) | a row for each kind of volume that nbkp creates, with a link to the steps |
| [internals.md](../internals.md#volume-mount-management) | its row, and what is not obvious about it |
| [internals.md › External Commands Reference](../internals.md#external-commands-reference) | every command it runs, those of preflight, and those of the script, under [Scripts for drives](../internals.md#scripts-for-drives) |
| [architecture.md](../architecture.md) | its package, under `mountengine/` |
| `README.md` | what nbkp can unlock |

When it does not work on a system where users would expect it, such as gocryptfs
on macOS, [usage.md](../usage.md) says so, why, and what to use there.

`iglootools repo checks gen` updates the config reference.

**Why:** the user picks an engine by what holds the volume, and has to find its
UUID or its path first.

**Checked by:** `test-unit`, that `domain.md`, `features.md`, `usage.md` and
`internals.md` name the engine, and that the reference has the programs of the
scripts. **Not checked:** judgement.
