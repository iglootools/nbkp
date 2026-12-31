# Snapshot Engines

What adding a snapshot engine must respect and update: the code, the tests and
the documents. Read it before adding one, or before changing what an existing
one needs of a host. How the existing ones work is in
[internals.md › Snapshot Lifecycle](../internals.md#snapshot-lifecycle).

<!-- toc -->
**On this page**

- [Before writing it](#before-writing-it)
  - [Check that a normal user can take the snapshots](#check-that-a-normal-user-can-take-the-snapshots)
- [Code](#code)
  - [Update every place a snapshot engine reaches](#update-every-place-a-snapshot-engine-reaches)
- [Tests](#tests)
  - [Test an engine locally, over SSH and in the generated script](#test-an-engine-locally-over-ssh-and-in-the-generated-script)
  - [Give the test runtimes its filesystem](#give-the-test-runtimes-its-filesystem)
- [Documents](#documents)
  - [Document an engine where users choose one](#document-an-engine-where-users-choose-one)
<!-- tocstop -->

## Before writing it

### Check that a normal user can take the snapshots

Try these by hand first, on the filesystem the engine is for:

- A normal user can take a snapshot, and delete it. Root may prepare the
  destination once, as `zfs allow` does, but not act in each run.
- The snapshot can be read without mounting it, also after a reboot. `latest`
  points into it.
- It covers the destination only, not the whole volume.
- `staging/` can be edited in place without changing the snapshot.

Then record the choice in the
[decision record](../architecture-decision-record.md). When the answer is no,
add the row to
[the snapshots nbkp leaves out](../internals.md#which-snapshots-nbkp-leaves-out)
instead.

**Why:** nbkp never runs as root, and these four are what ruled out the others.
NILFS2 and LVM fail the first two.

**Not checked:** judgement.

## Code

### Update every place a snapshot engine reaches

Add the engine's name to `SnapshotEngine`, in
`nbkp/config/protocol/sync_endpoint.py`, then run
`iglootools repo checks lint types`: it fails in each place that has to know the
engine. The main ones:

| What | Where |
|---|---|
| Whether it has a `staging/` | `SyncEndpoint`, in the same file |
| What the engine says about itself: how it takes and deletes a snapshot, the programs it runs, its line in a script's header | an `EngineDescription`, in the engine's package in `nbkp/snapshotengine/` |
| Which package serves which name | `nbkp/snapshotengine/engines.py` |
| The steps a dry run shows | `nbkp/sync/plan.py` |
| The steps of the generated script, and its preflight | `nbkp/sh/steps.py`, `nbkp/sh/preflight.py` |
| When `staging/` is checked, and what makes a destination invalid | `nbkp/preflight/endpoint_checks.py`, `nbkp/preflight/status/endpoint.py` |
| The tools a host must have | `nbkp/preflight/status/ssh.py` |
| How to create what is missing | `nbkp/preflight/output/remediation/endpoint.py` |
| Whether it can take [in-place snapshots](../internals.md#in-place-snapshots): only when an edit of the folder leaves the snapshot as it was | `InPlaceSnapshotEngine`, beside `SnapshotEngine`, then `nbkp/preflight/suggestions.py` and `nbkp/preflight/output/remediation/in_place_snapshots.py` |
| Which filesystem it is the best engine of, so that weaker ones are pointed to it | `supported_in_place_engines`, in `nbkp/preflight/suggestions.py`, and the table of [Switch to a stronger engine](../usage.md#switch-to-a-stronger-engine) |
| Creating a destination for the tests and the demo | `nbkp/sync/testkit/seed.py` |

These stay **silent**:

- A question about the filesystem that preflight does not ask yet, in
  `nbkp/preflight/snapshot_checks.py`.
- The list of preflight checks in the header of the script, in
  `nbkp/sh/templates/backup.sh.j2`.
- The packages that bring its programs, in `nbkp/preflight/packages.py`. Without
  them, `hosts setup` leaves installing them to the user.
- Formatting a new drive with its filesystem, for `disks create-script`, in
  `FORMATS` of `nbkp/mountengine/udisks/drive_layout.py`.
- A mount option that the snapshots need, for a drive that nbkp mounts, in
  `nbkp/mountengine/udisks/host_setup.py`, as `user_subvol_rm_allowed` is for
  btrfs.

**Why:** an engine that nbkp runs and the script or preflight does not know
fails on the user's machine, in the middle of a backup.

**Checked by:** `lint-types`, less the silent ones.

- **Decide by engine with a `match` that names every engine,** rather than with
  `== "zfs"` or a `case _`: those are what `lint-types` cannot see.
- **Run every command through `run_on_volume`**, and build its arguments in a
  function of their own (`build_create_snapshot_args`). Local volumes, remote
  ones, the dry run and the script then share one command.
- **Never call `sudo`.** Preflight reports the missing permission, with the
  command that grants it.
- **Leave a snapshot that is in use alone.** Pruning then records a warning, and
  the next run tries again.
- **Name every program it runs** in its `programs`, and have preflight
  [check all it needs of a host](../../nbkp/preflight/guidelines.md#check-all-that-a-run-needs-of-a-host),
  permissions and versions included. The generated script checks `programs`, and
  `run` what `nbkp/preflight/status/ssh.py` says. `test-unit` compares the two.
- **Each new preflight error** follows
  [its own checklist](../../nbkp/preflight/guidelines.md).

## Tests

### Test an engine locally, over SSH and in the generated script

| Level | Where | What |
|---|---|---|
| Unit | `tests/snapshotengine/<engine>/` | the commands it builds, and what it does when one fails |
| Unit | `tests/preflight/`, `tests/sync/test_plan.py`, `tests/sh/test_sh.py` | each new error, the steps of a dry run, the lines of the script |
| Local volume | `tests/integration_fs/test_every_engine.py` | whole backups by nbkp and by the script, which every engine must pass. Give the engine a volume in `_volume_for` |
| Local volume | `tests/integration_fs/test_every_in_place_engine.py` | the same for the in-place snapshots, when the engine can take them |
| Local volume | `tests/integration_fs/<engine>/` | what only this engine does |
| Remote volume | `tests/integration_remote/` | the same through SSH, and each wrong setup preflight must refuse |
| Remote volume | `tests/integration_remote/test_in_place_snapshots.py` | the in-place snapshots through SSH, when the engine can take them |
| Remote volume | `test_destination_full.py`, `test_drive_pulled_out.py` | a volume that fills up, and a drive that goes away. Every engine runs both: say on which filesystem, and how it fails |

The end-to-end tests need nothing: they test how syncs combine. Some runtimes
are only tested weekly, so
[run those tests on the branch](testing.md#run-the-weekly-tests-on-a-branch-that-can-break-them).

**Why:** the local and the remote runs do not build their commands the same way.
For a while, nothing ran the ZFS engine over SSH, and nobody noticed.

**Checked by:** `lint-types`, for the three files that test every engine.

### Give the test runtimes its filesystem

1. Create a volume in
   `nbkp/remote/testkit/dockerbuild/provision-storage-host.sh`, which sets up
   both `docker-systemd` and `machine`.
2. Create it for `docker-nosystemd` too, in its `entrypoint.sh`.
3. When the local tests need it, create it in
   [the container they run in](testing.md#the-local-volumes-container).
4. When the kernel of Docker Desktop does not have the filesystem, leave the
   containers alone. Add a [capability](../test-runtimes.md#axis-2-the-scope)
   that only the `RUNTIME` of `machine` provides, one for the remote tests and
   one for the local ones, as `REMOTE_ZFS` and `LOCAL_ZFS`.
5. Check in [the matrix](../test-runtimes.md#the-matrix) that at least one
   runtime runs the new tests.

**Why:** a test that needs a filesystem no runtime has would never run. pytest
fails only when a test needs a capability that no runtime provides.

**Not checked:** judgement.

## Documents

### Document an engine where users choose one

| Document | What to add |
|---|---|
| [domain.md › Snapshots](../domain.md#snapshots) | its column in the table of engines |
| [features.md](../features.md) | what it does for the user, and on which filesystems |
| [installation.md](../installation.md) | the programs it needs on the host |
| [usage.md](../usage.md) | how to set up a destination, with the commands that take root |
| [internals.md](../internals.md#which-engine-for-which-filesystem) | which filesystem it is for, how it works, and what is not obvious about it |
| [internals.md › External Commands Reference](../internals.md#external-commands-reference) | every command it runs, those of preflight included |
| [architecture.md](../architecture.md) | its package, under `snapshotengine/` |
| `README.md` | the list of engines |

`iglootools repo checks gen` updates the config reference.

**Why:** the user picks an engine by its filesystem, and often has to prepare
the destination as root before the first run.

**Checked by:** `test-unit`, that each document but `installation.md` names the
engine. **Not checked:** judgement.
