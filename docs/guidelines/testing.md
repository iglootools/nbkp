# Testing Conventions

How nbkp is tested: which suite each test goes in, what the tests are built
from, the patches they make, and what no automated test covers. Read it before
changing `tests/` or any `nbkp/*/testkit/`, or adding a parameter a test needs
to control. The shared rules are in
[testing.md](https://github.com/iglootools/common/blob/main/guidelines/coding/testing.md),
and how to run each suite is in
[building-and-testing.md](../building-and-testing.md).

<!-- toc -->
**On this page**

- [Suites](#suites)
  - [What runs when](#what-runs-when)
  - [Test runtimes](#test-runtimes)
  - [Local volumes](#local-volumes)
  - [Forges](#forges)
  - [The graph of the demo](#the-graph-of-the-demo)
  - [macOS](#macos)
  - [Parallel test execution](#parallel-test-execution)
  - [The local volumes container](#the-local-volumes-container)
  - [ZFS](#zfs)
- [Building blocks](#building-blocks)
- [Rules](#rules)
  - [Keep real rsync, ssh and btrfs out of the unit tests](#keep-real-rsync-ssh-and-btrfs-out-of-the-unit-tests)
  - [Do not leave a feature out because one runtime cannot test it](#do-not-leave-a-feature-out-because-one-runtime-cannot-test-it)
  - [Wait in nbkp, not in the test](#wait-in-nbkp-not-in-the-test)
  - [Run the weekly tests on a branch that can break them](#run-the-weekly-tests-on-a-branch-that-can-break-them)
  - [Leave a test to the weekly run only when others would notice](#leave-a-test-to-the-weekly-run-only-when-others-would-notice)
  - [Keep each CI job within its time budget](#keep-each-ci-job-within-its-time-budget)
  - [Keep the btrfs test image's Python on the dockerfile manager](#keep-the-btrfs-test-images-python-on-the-dockerfile-manager)
- [Patches](#patches)
- [Known gaps](#known-gaps)
  - [udisks' first mount attempt](#udisks-first-mount-attempt)
- [Manual testing](#manual-testing)
<!-- tocstop -->

## Suites

| Suite | Check | Paths | Holds | Needs |
|---|---|---|---|---|
| Unit | `test-unit` | `tests/`, less the suites below | logic and command building | nothing |
| Filesystem integration | `test-integration-fs` | `tests/integration_fs/` | nbkp with volumes on its own system: real rsync, every snapshot engine, the generated shell script | a filesystem with hard links, and [btrfs or ZFS](#local-volumes) for some |
| Integration | `test-integration-remote` | `tests/integration_remote/` | one module at a time against real SSH, btrfs and LUKS | a [test runtime](#test-runtimes): Docker by default |
| End-to-end | `test-e2e` | `tests/e2e/` | a chain of syncs across every direction, snapshot mode, bastion and encrypted volume, run by nbkp and by the generated shell script; and that chain in [one graph](#the-graph-of-the-demo) with git repositories, a database, S3 and drives | the same |
| Raspberry Pi | none: `mise run raspberry-pi-cloudinit` | `tests/raspberry_pi_cloudinit/` | the first start of Ubuntu Server for Raspberry Pi with the script of `hosts setup-script` | Linux on arm64, and `sudo` |

`iglootools repo checks preflight` runs every suite but the Raspberry Pi one, on
one [test runtime](../test-runtimes.md), less the
[weekly tests](#what-runs-when).
[Its matrix](../test-runtimes.md#the-matrix) says which tests can run on which.

Without Docker, the Docker runtimes fail rather than skip: a skip would let a
run that tested nothing pass.

### What runs when

A merge waits for what is likely to break and is tested nowhere else. The rest
runs each week, on `main`:

| Tests | Each pull request | Weekly |
|---|---|---|
| Unit, and filesystem integration on Linux | all | |
| Integration and end-to-end on `docker-systemd` | all but those marked `weekly` | all, in `test-weekly.yml` |
| Integration on `machine` | what `docker-systemd` cannot run, such as ZFS, LVM and VeraCrypt | all, in `test-weekly.yml` |
| End-to-end on `machine` | none: `docker-systemd` runs the same | all but [the graph](#the-graph-of-the-demo), in `test-weekly.yml` |
| Integration and end-to-end on `docker-nosystemd` | none: `docker-systemd` runs the same | all, in `test-weekly.yml` |
| Every suite on `wsl2` | none | all, in `test-wsl2.yml` |
| Filesystem integration on macOS | none | all, in `test-macos.yml` |
| Raspberry Pi | on those that change the setup of a host, [without holding the merge](../continuous-integration.md#the-first-start-of-a-raspberry-pi) | all, in `test-raspberry-pi-cloudinit.yml` |

The tests marked `weekly` are those of
[test_chaos.py](../../tests/integration_remote/test_chaos.py), most of the
places where
[test_drive_scripts.py](../../tests/integration_remote/test_drive_scripts.py)
stops a script, and all but one of
[test_borg_sync.py](../../tests/integration_remote/test_borg_sync.py).

Two options of pytest select them, which `PYTEST_ADDOPTS` passes on:

- **`--weekly`** runs the tests marked `weekly` too. They are left out
  otherwise, also when named.
- **`--not-on docker-systemd`** leaves out what that runtime can run.

```sh
PYTEST_ADDOPTS=--weekly uv run --no-sync iglootools repo checks test integration-remote
uv run --no-sync pytest --weekly tests/integration_remote/test_chaos.py
```

[Some changes](#run-the-weekly-tests-on-a-branch-that-can-break-them) need the
weekly tests before they merge.

### Test runtimes

`--test-runtime` selects what the integration and end-to-end tests run against:
containers with systemd (the default), containers without, a machine, or a WSL2
distribution. `wsl2` needs Windows and
[cannot run on a Mac](../test-runtimes.md#wsl2).
[test-runtimes.md](../test-runtimes.md) says when to use which, what runs on
each and how to add one.

### Local volumes

The tests of `tests/integration_fs/` run on the computer pytest is started on,
less those that need a filesystem few computers have. These say so, with
`@pytest.mark.needs(Capability.LOCAL_BTRFS)`, and run on the storage host of the
test runtime, whatever the developer's system is:
[test_local_volumes.py](../../tests/integration_remote/test_local_volumes.py),
in the integration suite, starts another pytest there with `--beside-volumes`.
Each of the two leaves out the tests of the other.
[capabilities.py](../../tests/_runtime/capabilities.py) holds the rule, and what
each runtime provides.

### Forges

The tests of [forge syncs](../internals.md#forge-syncs) read from a real server
only where one starts quickly:

| Forge | What the tests read from |
|---|---|
| GitHub, GitLab | [forge_server.py](../../tests/forge_server.py), which gives the answers that a test lists. Check a change to these engines by hand too, against github.com or gitlab.com |
| Forgejo | a real server, the one of [the demo](#the-graph-of-the-demo), which runs on the storage host of the Docker runtimes |

### The graph of the demo

`nbkp demo seed --docker` and [test_graph.py](../../tests/e2e/test_graph.py)
back up the same graph: [graph.py](../../nbkp/demo/graph.py) is its config, and
[hosts.py](../../nbkp/demo/hosts.py) starts what it needs, all in the storage
container:

| Option of `demo seed` | What it adds |
|---|---|
| `--git` | a git server with two repositories, which are mirrored. btrfs takes in-place snapshots of the mirrors, and the drive gets the latest |
| `--forge` | a [Forgejo](https://forgejo.org) server, where nbkp lists the repositories of a user. git mirrors them over SSH, beside those of `--git`, and the drive gets them too |
| `--drives` | a drive that is plugged in, one that is missing, and a wrong one where a third belongs. nbkp must skip the last two, and write nothing to the wrong one |
| `--s3` | an S3 server ([Versity S3 Gateway](https://github.com/versity/versitygw)), which rclone uploads to |
| `--database` | a PostgreSQL server, whose database is dumped. Reflinks take in-place snapshots of the dumps, and the S3 server gets the latest |
| `--restic` | a [restic](https://restic.net) repository on the storage host, which gets the files of the chain and the dumps |
| `--borg` | a [Borg 2](https://www.borgbackup.org) repository there too, which gets the same |
| `--command` | a command sync, which lists the packages of the storage host. btrfs takes in-place snapshots of the list, and the drive gets the latest |

With `--no-privileged`, `demo seed` leaves out what has to be mounted, which a
container without special rights cannot do: the btrfs volumes of the chain go,
hard links make every snapshot, and folders stand for the drives. The end-to-end
tests run the privileged graph, and
[smoke-test.sh](../../demo/image/smoke-test.sh) runs both, in the containers of
[compose.yaml](../../demo/compose.yaml).

`demo seed` builds and starts its containers with the Docker SDK, as the package
has to work without the repository. [docker-bake.hcl](../../docker-bake.hcl) and
compose.yaml do the same for the published image.
[test_compose.py](../../tests/demo/test_compose.py) fails when one changes
without the other, and when the Dockerfile that they share uses something that
only BuildKit can read, which the SDK does not use.

[The tutorial](../tutorials/demo.md) goes through the privileged graph. Its
config, in `docs/config-examples/demo/`, is generated from the code of the demo.
[test_demo_tutorial.py](../../tests/iglootools_nbkp/docs/test_demo_tutorial.py)
checks what its text quotes: the graph, the commands and their options, and the
names of the syncs, volumes, files and containers. It does not check the
messages of nbkp that the tutorial shows.

Each is on by default, for the demo and for the test, since the whole graph
takes the test about half a minute. The S3 server and Forgejo come with the two
Docker images, so the test runs on those runtimes only.

To add a part, give it a member of `GraphPart`, its own syncs, and a sync with
another part where they meet.

#### Why the S3 server is Versity S3 Gateway

The graph needs a server for one bucket that is thrown away: small enough for
the test image, quick to start, and ready without setup. Two servers written in
Rust were compared with it in January 2027, in the same container. All three
took rclone's uploads and a deletion. The times and the memory are of one run
each:

| | Versity S3 Gateway | [RustFS](https://github.com/rustfs/rustfs) 1.1.0 | [Garage](https://garagehq.deuxfleurs.fr/) 2.6.0 |
|---|---|---|---|
| Binary | 69 MB | 753 MB | 67 MB |
| Ready after | 0.15 s | 0.42 s | 0.38 s |
| Memory | 46 MB | 195 MB | 33 MB |
| Setup | two environment variables | two environment variables | a config file, a cluster layout, and an imported key |

- **Not RustFS:** its binary is 11 times the size, in an image that every CI run
  loads. It also logged errors of its disk scanner, although the syncs worked.
- **Not Garage:** it is as small, but its setup is for a cluster that lasts, and
  the graph would have to keep it working.

What would reopen it: Versity S3 Gateway is no longer maintained, or a test
needs a part of S3 that it lacks. Garage is then the first to try.

### macOS

The tests of [macos/](../../tests/integration_fs/macos/) unlock and mount real
disk images and APFS volumes, and only run on a Mac.
[test-macos.yml](../../.github/workflows/test-macos.yml) runs them each week,
not on pull requests, so run `iglootools repo checks test integration-fs` on a
Mac before changing an engine for macOS.

- **Create every image the test uses**
  [with nbkp](mount-engines.md#create-the-volumes-of-the-tests-with-nbkp), in
  its own temporary directory, and eject it even when the test fails. Never name
  a volume of the developer.
- **Install VeraCrypt for its tests,** as
  [Usage](../usage.md#veracrypt-volumes-on-macos) says. They are skipped without
  it.
- **When VeraCrypt says "The operation did not finish in time",** wait a few
  minutes, or add `bonjour=false` to
  `/Library/Application Support/fuse-t/cfg/fuse-t.ini`, as the workflow does.
  FUSE-T otherwise mounts through a Bonjour name, which macOS may stop finding
  when many volumes are opened in a row.
- **Never run a command that can open a dialog,**
  [as in nbkp itself](mount-engines.md#never-wait-for-somebody): the test would
  wait for an answer, on the developer's screen.

### Parallel test execution

This section is about the Docker runtimes, mostly `docker-nosystemd`.

The end-to-end suite runs with 4 workers at most, one per test. Raise the count
in [its conftest](../../tests/e2e/conftest.py) when adding a test.

[The integration suite's conftest](../../tests/integration_remote/conftest.py)
sets what makes it finish sooner:

- **As many workers as the computer takes**, computed from its cores and
  Docker's ([how](../test-runtimes.md#how-many-workers)).
- **The tests marked `slow` start first**, and tests are handed out one at a
  time. Otherwise a worker ends on several slow ones while the others are done.
  Mark a test that takes seconds longer than most.

**Reuse SSH connections.** The `reuse_connections` fixture opens a
`connection_scope()` around every test that uses the storage container, as every
CLI command does. A test that connects for each remote command spends most of
its time connecting. The two changes together took the integration suite from 22
s to 15 s.

In CI, the images the Docker runtimes build are cached. `NBKP_TEST_IMAGES` names
the directory [the tests](../../tests/_runtime/shared/docker_images.py) load
them from.

In the integration suite, each worker starts its own privileged container. They
share the kernel, so each sees the disks of all the others.

**Each container ignores the devices that are not its own.** Its udev does not
read, name or watch them, nor show them in udisks:
[the udev rule](../../nbkp/remote/testkit/dockerbuild/56-own-devices.rules) asks
[own-device.sh](../../nbkp/remote/testkit/dockerbuild/own-device.sh) whose a
device is. The container's own are those of the disk images with its hostname in
their path, so put it there for every image that is attached. Without it, udev
gives the disk no name, and the test fails right away.

A test does the same: it asks about its own image or device, and never lists
those of the host, which come and go with other tests.

When a test fails because of another container, extend the rule rather than work
around it in the test. What the rule cannot separate is what the kernel has one
of. So a change to [the runtimes](../../tests/_runtime/) or its fixtures must
follow these too:

- **Give each worker its own LUKS mapper name**, and close only that one. The
  name goes through a file, because `sudo` and SSH drop the environment.
- **Create the loop device nodes at startup.** Nothing in the container creates
  them on demand, and `losetup` fails with `device node is lost` without one.
  The 256 nodes leave room for loops that killed runs leaked.
- **Free every loop device.** `mount -o loop` frees its own when the container
  stops. The images of the volumes nbkp mounts itself need an explicit
  `losetup`, so the runtime detaches every `/srv/*.img`.
- **Never run `losetup -D`**, which detaches the other containers' devices.
  Startup detaches only the loops whose backing file is `(deleted)`, left by
  removed containers. With containerd's image store, the default of new
  installs, they are not shown as deleted, and stay until
  [`iglootools repo project clean --computer`](../building-and-testing.md#clean-up-after-development).
- **Bind-mount the host's `/dev`, and nothing else of its state.** With a
  private `/dev`, udisks sometimes refuses to mount an unlocked device
  (`is not a mountable filesystem`). With a shared `/run/udev`, the containers'
  udev daemons write to one database, and a new partition sometimes gets no
  link. With a shared network or `/run/dbus`, the bastion tests' containers
  conflict.
- **Build the image under the file lock.** Concurrent builds of one tag fail in
  the Docker daemon.

Device links can still vanish for a moment, as they do when a real drive is
plugged in. nbkp waits for them itself (`settle_udev`, `run_udisks`), so a test
does not have to.

The container holds one filesystem per snapshot engine: a btrfs one, an XFS one,
and an XFS one formatted without reflinks, which preflight must refuse. They are
loop-mounted images, created at startup.

Within a worker, the `cleanup_remote` fixture clears the shared remote paths
between tests.

`integration_fs/reflink/` takes local reflink snapshots on the filesystem of
`tmp_path`, APFS on a Mac, and on the storage host's XFS volume. The first is
skipped where that filesystem has no reflinks, such as ext4, so on a pull
request CI does not test the command nbkp clones files with on macOS. Only the
[weekly macOS run](../continuous-integration.md#the-macos-tests) does.

### The local volumes container

The [local tests](#local-volumes) expect a btrfs volume at `/srv/btrfs-backups`
or at `NBKP_BTRFS_MOUNT`, and an XFS one at `/srv/xfs-backups`. On the Docker
runtimes,
[test_local_volumes.py](../../tests/integration_remote/test_local_volumes.py)
runs them, one at a time, in a privileged container built from
[its own Dockerfile](../../tests/_runtime/shared/local_volumes_container/Dockerfile).
The host checkout is mounted read-write at `/app`, so uv must write nothing to
it:

- **`UV_PROJECT_ENVIRONMENT`** keeps the container's venv from replacing the
  host's `.venv`. An anonymous volume over `/app/.venv` also protects it, and
  hides it from the container's imports.
- **`UV_FROZEN`** keeps `uv sync` from rewriting the host's `uv.lock`.
- **`UV_NO_SYNC`** keeps `uv run` from syncing again and installing the packages
  the entrypoint skips.
- **`UV_CACHE_DIR` and `UV_LINK_MODE`** keep the cache, and the files installed
  from it, in the container.
- **`UV_PYTHON` and `UV_PYTHON_DOWNLOADS`** make uv use the image's Python.
- **`-p no:cacheprovider` and `PYTHONDONTWRITEBYTECODE`** keep pytest and Python
  from writing `.pytest_cache` and `__pycache__`, which root would then own.

Two choices look wrong but are deliberate:

- **The test calls the `docker build` command, not the Docker SDK**, whose
  legacy builder supports neither `TARGETARCH` nor `ADD --checksum`.
- **The container runs `uv run --frozen pytest`, not a mise task**: the image
  has no mise.

### ZFS

ZFS needs its module in the kernel, which neither macOS nor Docker Desktop has.
So **the default `iglootools repo checks preflight` does not test a change to
the ZFS engine or to its preflight checks**: run the integration suite on the
`machine` [runtime](../test-runtimes.md), or wait for CI. The tests create a
pool in a file, as root through `sudo`, and destroy it at the end. nbkp itself
runs as a normal user there, with the permissions
[usage.md](../usage.md#quick-start) tells users to give.

## Building blocks

- **Deciders**: the preflight `*Status.from_diagnostics` interpretation, and the
  CLI deciders over `PreflightResult`, `SyncResult` and mount results.
- **Fakes**, in `tests/fakes.py`: `FakeCommandRunner` for any
  `run: VolumeCommandRunner`, `FakeRsync`, and `fake_runtime(...)`, passed to
  CLI tests as `CliRunner.invoke(..., obj=...)`. `completed()` builds a real
  `CompletedProcess`. Smaller seams are parameters too: `environ`, `which`,
  `run_process`, `has_docker`.
- **Real local resources**: a Python child process, a file under `tmp_path`, the
  in-process SSH server of `tests/remote/test_host_key_verification.py`.
- **`chdir`**, in `tests/conftest.py`: changes the working directory until the
  end of the test.

## Rules

### Keep real rsync, ssh and btrfs out of the unit tests

Unit tests run every external call against fakes; the integration suites cover
the real interactions.

**Why:** the unit suite then runs anywhere, and fast enough for every commit.

**Not checked:** not written yet.

### Do not leave a feature out because one runtime cannot test it

A feature needs one [runtime](../test-runtimes.md) that can test it, in CI, not
all of them. Have the test declare
[what it needs](../test-runtimes.md#axis-2-the-scope), never skip it by hand.
When no runtime provides that, add one beside the others.

**Why:** a container shares its host's kernel and udev, so what Docker supports
says little about what nbkp's users can run.

**Not checked:** judgement.

### Wait in nbkp, not in the test

When a test only passes with a `sleep`, a loop or `udevadm settle`, find out
what it waits for before adding it:

- **Something that nbkp or its script changed:** nbkp has to wait, before it
  says that it is done. The test then checks once, without waiting.
- **A state that nbkp reads too:** the wait goes in the mount engine, with
  [`read_until`](../../nbkp/mountengine/readings.py), `settle_udev` or
  `find_attached_image`, and the test calls the engine.
- **Something that the test did itself,** outside nbkp: the wait stays in the
  fixture that did it. Use what nbkp has where you can, as
  [by_hand.py](../../tests/_storage_fixtures/by_hand.py) does.
- **Another time for a name:** pass the time in.

Add what nbkp waits for to [Retries](../internals.md#retries).

**Why:** users have the same drives and the same udev. A test on macOS polled
because an attached image was sometimes not listed. nbkp did not, and could
eject an image that the user had open.

**Not checked:** judgement.

### Run the weekly tests on a branch that can break them

Before asking for review of a change to one of these, run the workflow on its
branch, with `gh workflow run <workflow> --ref <branch>`, and link the run in
the pull request:

| A change to | Workflow | For |
|---|---|---|
| `nbkp/mountengine/udisks/`, `nbkp/disks/`, or how a run mounts, unmounts or gives up on a drive | `test-weekly.yml` | the chaos tests: each fault, on each layout of a drive |
| `nbkp/chaos/` | `test-weekly.yml` | the same tests, which are its own |
| the script of `disks create-script` | `test-weekly.yml` | each place where it can be stopped |
| `nbkp/remote/testkit/dockerbuild/`, `tests/_runtime/`, `tests/_storage_fixtures/` | `test-weekly.yml` | the runtimes that no pull request runs whole |
| `nbkp/snapshotengine/`, or a command that nbkp runs on a host | `test-weekly.yml` | hosts without systemd, and with a kernel of their own |
| `nbkp/syncengine/borg/` | `test-weekly.yml` | Borg on another host, and with a bucket |
| `nbkp/mountengine/macos.py`, or what nbkp does on macOS | [`test-macos.yml`](../continuous-integration.md#the-macos-tests) | the only tests on macOS |
| `tests/_runtime/wsl2/`, or what nbkp does in WSL2 | [`test-wsl2.yml`](../continuous-integration.md#the-wsl2-tests) | the only tests in WSL2 |

**Why:** no check of the pull request says that these tests did not run. The
weekly run finds the break days later, among the other changes of that week.

**Not checked:** process.

- **While working, run the ones that matter** on this computer, such as
  `uv run --no-sync pytest --weekly tests/integration_remote/test_chaos.py`.
  Docker has two of the seven layouts, and
  [`--test-runtime machine`](../test-runtimes.md) all of them.
- **A failed weekly run is a bug on `main`**: fix it before other work, or the
  next one hides behind it.

### Leave a test to the weekly run only when others would notice

A new test runs on each pull request. Mark it `weekly` when it is slow and one
of these holds:

- it varies a case that a pull request still tests, such as another place to
  stop the same script;
- it combines parts that each have their own tests, as the chaos tests do.

**Why:** a test left to the weekly run no longer keeps a bug out of `main`.

**Not checked:** judgement.

- **Make it faster first.** A test that waits for something that never comes can
  be given a shorter wait, as `mount_impatiently` in
  [waits.py](../../tests/_storage_fixtures/waits.py) does. A passphrase of a
  test can be hashed cheaply: LUKS and fscrypt otherwise take seconds, on
  purpose.
- **Keep one case of each kind on pull requests**, and mark the others.
- **Add what it covers** to
  [the table above](#run-the-weekly-tests-on-a-branch-that-can-break-them).

### Keep each CI job within its time budget

A pull request waits 6 minutes for CI at most. To keep it so, each job of
[preflight.yml](../../.github/workflows/preflight.yml) that runs tests has a
budget in seconds, which it passes to pytest as `--time-budget`. Tests that take
longer fail the job, and the slowest are listed. Then, in this order:

1. Run the job again if every test is slower than usual: the runner was.
2. Make the slow tests faster.
3. [Leave some to the weekly run](#leave-a-test-to-the-weekly-run-only-when-others-would-notice).
4. Raise the budget, and say why in the commit, as long as a pull request still
   waits 6 minutes at most.

**Why:** in four days of December 2026, CI went from 2 to 11 minutes, one
reasonable test at a time, and nothing said so.

**Checked by:** the `--time-budget` of each job.

- **A budget is about half as much again as the tests take**, since runners
  differ. It starts once the runtime is set up, so a slow download does not
  count, nor does building a Docker image whose files changed.
- **The 6 minutes include the setup**, about 90 seconds on `machine`, so no
  budget there goes over 270 seconds.

### Keep the btrfs test image's Python on the dockerfile manager

Overrides
[dependency-automation.md › Give every copy of a pin the same datasource](https://github.com/iglootools/common/blob/main/guidelines/project-setup/dependency-automation.md#give-every-copy-of-a-pin-the-same-datasource):
the Python base image of
`tests/_runtime/shared/local_volumes_container/Dockerfile` copies `mise.toml`'s
`[tools] python` pin, but Renovate tracks it through its dockerfile manager. The
image's uv pin follows the rule.

**Why:** the regex manager the rule calls for cannot refresh a digest, and the
base image is pinned by digest so that a repointed tag cannot change what the
btrfs tests run on. Docker Hub dates its tags, so the 14-day hold still applies;
the two copies become eligible a few days apart, and the btrfs suite does not
need the same Python patch release as local development.

**Retires when:** Renovate can update a digest-pinned image through the
datasource of its `mise.toml` twin.

## Patches

The categories are those of
[testing.md › Patch only in the three documented cases](https://github.com/iglootools/common/blob/main/guidelines/coding/testing.md#patch-only-in-the-three-documented-cases-and-list-each-one).

| File | What it replaces | Category | Why | Retires when |
|---|---|---|---|---|
| `tests/remote/test_ssh.py` | Fabric's `Connection` class (`patch`, `MagicMock` connections) | (a) | `run_remote_command` is the wrapper under test: argument mapping, hop closing, connection reuse and retry. A real connection needs an SSH server that authenticates and runs commands. | the in-process SSH server gains public-key auth and an exec channel, or `run_remote_command` takes a connection factory |
| `tests/remote/test_docker_testkit.py` | `docker.from_env` (`patch`, `MagicMock` client) | (a) | Checks the port binding handed to the Docker SDK, and how a failed network cleanup is reported, without a Docker daemon. | the container starters take the client as a parameter |
| `tests/snapshotengine/test_common.py` | `Path.symlink_to` raising | (b) | The failure must strike after nothing has been removed and before the new `latest` exists. A read-only directory would also block the removal, so it could not catch an update that deletes `latest` before creating the new link, which this test does. | `update_latest_symlink` takes the link-creating operation as a parameter |
| `tests/credentials/test_credentials.py` | `sys.modules["keyring"] = None` | (b) | The test environment installs every extra, so the missing `keyring` package can only be simulated. | the keyring backend is loaded through a parameter that the test can give a failing loader |
| `tests/conftest.py` | `nbkp.remote.resolution.default_ssh_config_path` | (c) | Endpoint resolution falls back to `~/.ssh/config` when no SSH config is passed, so every test would otherwise read the developer's. | every caller passes its SSH config explicitly |
| `tests/remote/test_host_key_verification.py` | `HOME` | (c) | Paramiko reads `~/.ssh/known_hosts` from the home directory, below any seam of nbkp's. | the connection setup takes the `known_hosts` path as a parameter instead of letting Paramiko read the home directory |

## Known gaps

The integration and end-to-end suites leave these out on purpose:

| Not covered | Why | Covered instead by |
|---|---|---|
| Credential providers (keyring, prompt, env, command) | Docker has no OS secret store, a prompt is interactive, and the other two are trivial | unit tests; the LUKS mount tests pipe a real passphrase through stdin |
| Paramiko timeouts (`banner_timeout`, `auth_timeout`, `channel_timeout`) | they need a slow or broken SSH server | unit tests of the options |
| `disabled_algorithms` | it needs a server that requires specific algorithms | unit tests of the options |
| SSH `compress` | its effect on the wire is impractical to observe | unit tests of the options |
| Different connection options per hop | the proxy tests use the same options on every hop | unit tests |
| Sync ordering | it is graph logic, with no external command | unit tests; the end-to-end chain checks the order of its steps |
| Shell script generation internals | the filesystem suite already generates and runs a full script | that suite |
| The `apfs` engine on a physical drive | no runner has one to erase | the macOS tests, on an APFS volume of a disk image |
| udisks' first mount attempt as the caller | it can crash udisksd ([below](#udisks-first-mount-attempt)) | unit tests of the retry, in `tests/disks/test_mounting.py` |

### udisks' first mount attempt

The test image's fstab entries add `users` to the `noauto,nofail,x-udisks-auth`
nbkp recommends. Without it, udisks first tries to mount as the caller, is
refused, and falls back to root. In libblockdev 3.3 (Debian 13), that refusal
can crash udisksd, and the test fails with
`NoReply: Message recipient disconnected`. nbkp retries when this happens, as
[Retries](../internals.md#retries) describes.

Do not recommend `users` to nbkp's users: it lets any local account mount and
unmount the volume, and implies `noexec,nosuid,nodev`.

## Manual testing

- **To try a change by hand**, run
  `uv run --no-sync nbkp demo seed --docker --privileged`. It creates the
  environment the Docker suites use, with test data.
- **To see how nbkp takes a broken drive**, make one with
  `uv run --no-sync nbkp chaos start`, break it with `nbkp chaos unplug` or
  another fault, and run any command of nbkp on the config that it names.
  `nbkp chaos run` goes through every fault by itself. A layout that takes a VM
  needs Lima, which mise installs on a Mac:
  `mise exec -- uv run --no-sync nbkp chaos start --on vm --layout luks-lvm`.
- **To add a fault**, add it to `nbkp/chaos/faults.py` and give it a command.
  `test_chaos.py` then causes it on every layout that the test runtime can have.
  An unusual layout is not a fault: it is valid, and has to work. It goes in
  `nbkp/chaos/layouts.py`.
- **To check the page of `ordering graph -o html`** after a change to
  `nbkp/ordering/page/`, make it from `docs/config-examples/backup-graph` and
  open it in a browser. The tests check the data in it, not `graph.js`. Try a
  long config too, both themes, a replay to its end, each export, and two
  volumes that copy to each other. Then look at the picture of `-o svg` and
  watch the video of `-o mp4 -f`, whose tests have a program in place of the
  browser. The tutorials still show the graphs of before:
  [make them again](../building-and-testing.md#the-backup-graphs-of-the-tutorials).
- **To check the output's formatting**, run `uv run --no-sync nbkp demo output`.
- **To run the main scenarios in one go**, run `iglootools repo demo record`. It
  goes through the same udisks and polkit setup as production.
