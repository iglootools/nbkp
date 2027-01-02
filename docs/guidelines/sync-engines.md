# Sync Engines

What adding a sync engine must respect and update: the code, the tests and the
documents. Read it before adding one, a new `type` of sync, or before changing
what an existing one needs of a host. How the existing ones work is in
[internals.md](../internals.md), a section each.

<!-- toc -->
**On this page**

- [Before writing it](#before-writing-it)
  - [Check whether a command sync is enough](#check-whether-a-command-sync-is-enough)
  - [Decide what the tool may do to the destination](#decide-what-the-tool-may-do-to-the-destination)
  - [Leave what a source holds to the user](#leave-what-a-source-holds-to-the-user)
  - [Reach data on a volume through a sync endpoint only](#reach-data-on-a-volume-through-a-sync-endpoint-only)
- [Code](#code)
  - [Have each engine say what it copies from and to](#have-each-engine-say-what-it-copies-from-and-to)
  - [Update every place a sync engine reaches](#update-every-place-a-sync-engine-reaches)
- [Tests](#tests)
  - [Test an engine against the real tool, locally and over SSH](#test-an-engine-against-the-real-tool-locally-and-over-ssh)
  - [Install the tool where the tests run](#install-the-tool-where-the-tests-run)
- [Documents](#documents)
  - [Document an engine where users look for it](#document-an-engine-where-users-look-for-it)
<!-- tocstop -->

## Before writing it

### Check whether a command sync is enough

A [command sync](../internals.md#command-syncs) already runs any program, with
credentials, an availability check and snapshots. Write an engine when nbkp can
do what a command cannot: check the service and say what is wrong, preview a
run, or write into hard-link snapshots.

**Why:** each engine is one more tool whose versions, errors and options nbkp
has to follow.

**Not checked:** judgement.

### Decide what the tool may do to the destination

| Question | What follows |
|---|---|
| Can it edit in place a file that a previous run wrote? | Then [no hard-link destination](../internals.md#why-some-engines-cannot-write-into-hard-link-snapshots): refuse it in the config, in `nbkp/config/protocol/config.py`, and add the row to that table |
| Can it delete the [sentinels](../domain.md#sentinels-presence-is-proven)? | Then exclude them, and run it through `_step_keeping_sentinels`, in `nbkp/sync/modes/transfer.py` |
| Does it delete what its source lacks? | Then refuse two syncs into one place. On a service, also [give the folder an id](../domain.md#the-folder-of-a-sync-on-a-service) |
| Does it need a secret? | Then pass it as one of the `secrets` of `run_on_host`, in `nbkp/syncengine/host.py`, which masks it in the output. Never as an argument, which other users of the host can read |
| Does it need a configuration file of this machine? | Then pass it as one of the `files` of `run_on_host`, which deletes the copy afterwards. Refuse one that holds secrets in clear, and one that the tool changes, since the change is lost |

**Why:** each of these loses backups or leaks a secret without an error.

**Not checked:** judgement.

### Leave what a source holds to the user

Do not refuse a source because it is empty, or because of its files. Its
[sentinel](../domain.md#sentinels-presence-is-proven) tells that it is the right
one. When the tool itself reports an error or an incomplete backup, fail the
sync, and delete no older backup.

**Why:** an empty folder can be what the user wants, and a wrong one can have
files. So the files prove nothing, and each engine would guess in its own way.
Looking for mistakes in backups is not for a sync to do.

**Not checked:** judgement.

### Reach data on a volume through a sync endpoint only

When the address of a service can also be a path on the host that runs the sync,
as that of a restic repository can, refuse the path in the config, in each form
the tool takes: `/mnt/usb/docs`, `docs`, `local:/mnt/usb/docs`,
`file:///mnt/usb/docs`. Have the service name a `sync-endpoint` instead, have
`Config.source_slug` or `Config.destination_slug` return it, and say so in the
error. `RepositoryService` in `nbkp/config/protocol/service.py` does this, and
so does `parse_git_url` in `nbkp/config/protocol/git.py`.

**Why:** the config describes the whole backup graph, and a path hides a part of
it. A sync endpoint says which volume a sync depends on, so a reader sees it,
and nbkp mounts the volume, checks its sentinels, skips the sync while it is
absent, and runs what reads the folder after what writes it.

nbkp could compare each path with those of the volumes, and add the dependencies
that it finds. We refuse the path instead, because explicit is less error-prone
than implicit. With a wrong path, or a volume that moved, such a dependency
would disappear without a word. The name of an endpoint that does not exist is a
config error.

Where only the tool can tell that an address is a path, as for a remote of
rclone that is an alias of a folder, have the check of the service find out, and
answer `ServiceState.LOCAL_FOLDER`. `check.sh` in `nbkp/syncengine/rclone/` does
this, and `check_service` in `nbkp/syncengine/engines.py` asks it for a
repository that is reached with rclone.

**Not checked:** judgement.

## Code

### Have each engine say what it copies from and to

List the ways an engine goes in the `routes` of its config model: each is a kind
of source and a kind of destination, a sync endpoint or a service by its `type`.
When it uses only a part of a service, or has sources without a name in the
config, override `end_on` or `unnamed_sources` too. Test for what the engine
says, never for which engine it is, in the config, the order of the syncs and
the lock.

**Why:** an engine can learn a new way, such as restoring what it backs up. When
other code knows that a service is only a destination, it refuses the new way,
or orders and protects it wrongly without an error.

**Checked by:** `test-unit`, for a model without `routes` and a service that no
engine uses. That no other code knows it is judgement.

### Update every place a sync engine reaches

Start with the first row, then run `iglootools repo checks lint types`: it fails
in every place marked so below. It says nothing about the others, and the unit
tests pass without any of them.

| What | Where | When it is forgotten |
|---|---|---|
| The sync's config model with its `routes`, in the `SyncConfig` union | a module in `nbkp/config/protocol/`, and `sync.py` | |
| The service it talks to, if any | `nbkp/config/protocol/service.py` | |
| Running the tool | a package in `nbkp/syncengine/` | |
| The programs, their oldest versions, the extra and the service check it needs | `nbkp/syncengine/engines.py` | `lint-types`, but **silent** for `required_extra` |
| The packages that bring these programs | `nbkp/preflight/packages.py` | **silent**: `hosts setup` leaves installing them to the user |
| Running it in a sync, and its `SyncFailureKind` | `nbkp/sync/modes/transfer.py`, `nbkp/sync/results.py` | `lint-types` |
| What a dry run shows | `nbkp/sync/plan.py` | `lint-types` for the command line. **Silent** for the summary and the credentials |
| How to fix a service that refuses or does not answer | `nbkp/preflight/output/remediation/sync.py` | **silent**: the fix is missing or generic |
| Its line in `config show` | `nbkp/config/output.py` | `lint-types` |
| Its section of the config reference | `tools/iglootools-nbkp/iglootools_nbkp/docs/configreference.py` | **silent** |
| The generated script | `nbkp/sh/script.py` | refused: the script supports rsync syncs only |

**Why:** the places marked silent are those a user meets when something is
wrong, so nobody notices until then.

**Checked by:** `lint-types`, less the rows marked silent.

A new forge is less work, since it is not a new `type` of sync: a service in
`nbkp/config/protocol/service.py`, a package beside `github/` in
`nbkp/syncengine/forge/`, and its documents.

- **Run the tool on the host that holds the endpoint**, through the same
  functions for a local and a remote one. A script that ships with nbkp is sent
  with `script_command`, and holds nothing a login shell would change.
- **Tell a service that refuses from one that does not answer.** The first is an
  error to fix. The second skips the sync, as an absent drive does.
- **Read a source with snapshots from `latest`**, and write a destination with
  them where `dest_suffix` says (`nbkp/syncengine/paths.py`).
- **Have a dry run change nothing**, on the destination or in the service.
- **Name every program it runs** in its `required_programs`, also those that
  only its scripts run, and the oldest version it can use in `minimum_versions`,
  both in `nbkp/syncengine/engines.py`. Preflight
  [checks all it needs of a host](../../nbkp/preflight/guidelines.md#check-all-that-a-run-needs-of-a-host).
  `test-unit` compares the scripts with `required_programs`.
- **Each new preflight error** follows
  [its own checklist](../../nbkp/preflight/guidelines.md).

## Tests

### Test an engine against the real tool, locally and over SSH

| Level | Where | What |
|---|---|---|
| Unit | `tests/config/test_<engine>_sync.py` | what the config accepts and refuses |
| Unit | `tests/syncengine/<engine>/` | logic that needs no tool, such as parsing |
| Local volume | `tests/integration_fs/test_<engine>_sync.py` | the real tool, against a service the test starts or a directory: each direction, a source with snapshots, a dry run, a service that refuses, one that does not answer |
| Remote volume | `tests/integration_remote/test_<engine>_sync.py` | what differs there: the tool's version, the secret on its way, a server on that host |

The end-to-end tests test how syncs combine, in the graph of `nbkp demo seed`.
Add the engine there when it brings a kind of source or destination that
[graph.py](../../nbkp/demo/graph.py) does not have.

**Why:** what breaks is the tool: its options, its exit codes, how it takes a
secret. A fake of it tests what we believe about it.

**Not checked:** judgement.

- **Never reach a real service from a test.** Start one, or point the tool to a
  directory.
- **Assert that the secret is not in the output.**

### Install the tool where the tests run

1. For the local tests, pin it in `mise.toml`.
2. For the storage host, add its package to
   `nbkp/remote/testkit/dockerbuild/provision-storage-host.sh` and to the
   `Dockerfile` beside it, and to the `Dockerfile` of `docker-nosystemd`. For a
   tool that Debian does not package, write a script beside them that installs a
   pinned release and checks its checksum, as `install-borg.sh` does, and run it
   in both files and in `nbkp/remote/testkit/machine.py`.
3. When it cannot run on one of the
   [test runtimes](../test-runtimes.md#axis-2-the-scope), add a capability
   rather than a skip.

**Why:** each runtime sets up its hosts in its own way, and a test that finds no
tool fails there only.

**Checked by:** `test-integration-fs`, `test-integration-remote`.

## Documents

### Document an engine where users look for it

| Document | What to add |
|---|---|
| [features.md › Sync Engines](../features.md#sync-engines) | what it backs up |
| [related-projects.md](../related-projects.md#what-nbkp-adds-to-your-tools) | the tool it runs, why that one, and what nbkp adds to it |
| [installation.md](../installation.md) | the program it needs, and its minimum version |
| [domain.md](../domain.md) | the kind of service, when it is a new one |
| [internals.md](../internals.md) | a section: what it does, and why it does what is not obvious |
| [internals.md › External Commands Reference](../internals.md#external-commands-reference) | every command it runs, those of preflight included |
| [architecture.md](../architecture.md) | its package, under `syncengine/` |
| `README.md` | the tool, where it lists the others |

`iglootools repo checks gen` updates the config reference.

**Why:** an engine is one `type` in a config file. Someone who does not read
about it does not know it exists.

**Not checked:** judgement.
