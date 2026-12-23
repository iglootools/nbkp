# Testing Conventions

How nbkp is tested: which suite each test goes in, what the tests are built
from, the patches they make, and what no automated test covers. Read it before
changing `tests/` or any `nbkp/*/testkit/`, or adding a parameter a test needs
to control. The shared rules are
[testing.md](https://github.com/iglootools/common/blob/main/guidelines/coding/testing.md),
among them
[Build serialized test data from the models](https://github.com/iglootools/common/blob/main/guidelines/coding/testing.md#build-serialized-test-data-from-the-models)
and choosing a backend such as the keyring's through the library's own API
(`keyring.set_keyring`). How to run each suite is in
[building-and-testing.md](../building-and-testing.md).

<!-- toc -->
**On this page**

- [Suites](#suites)
  - [Parallel test execution](#parallel-test-execution)
  - [The local btrfs container](#the-local-btrfs-container)
- [Building blocks](#building-blocks)
- [Rules](#rules)
  - [Keep real rsync, ssh and btrfs out of the unit tests](#keep-real-rsync-ssh-and-btrfs-out-of-the-unit-tests)
- [Patches](#patches)
- [Known gaps](#known-gaps)
- [Manual testing](#manual-testing)
<!-- tocstop -->

## Suites

Automated tests are organized into 4 categories based on what they test and what
infrastructure they require:

1. **Unit tests** (`tests/`, `tests/sync/`, `tests/remote/`, `tests/disks/`, …)
   — Run every external call (rsync, SSH, host commands) against fakes rather
   than patches; see [Building blocks](#building-blocks). Test logic and command
   building. No external dependencies.

2. **E2E (Docker)** (`tests/e2e_docker/`) — Full pipeline tests against Docker
   containers. The chain sync test exercises a 6-hop pipeline covering all four
   sync direction combinations (local→local, local→remote, remote→remote,
   remote→local), both snapshot modes (hard-link and btrfs), bastion/proxy-jump,
   LUKS-encrypted volumes, filter exclusion, topological ordering, and failure
   propagation. The shell script test generates and executes the equivalent
   standalone bash script.

3. **Integration (Docker)** (`tests/integration_docker/`) — Component-level
   tests against real infrastructure in Docker. Tests individual module
   functions (preflight observations, btrfs snapshot operations, hard-link
   snapshots, mount lifecycle, SSH connectivity, subdir endpoint mapping) via
   SSH. Includes the local btrfs tests (`test_btrfs_local.py`), which run
   natively on Linux with btrfs-progs and otherwise re-run themselves inside a
   privileged Docker container.

4. **Integration (filesystem)** (`tests/integration_fs/`) — Component-level
   tests using real local filesystem operations (local-to-local syncs with real
   rsync, hard-link snapshots, symlinks, inode verification, shell script
   generation). Runs on any OS that supports hard links.

The Docker-based test suites use
[testcontainers](https://testcontainers-python.readthedocs.io/) and
automatically:

- Generate an ephemeral SSH key pair
- Build and start a Docker container with SSH, rsync, and a btrfs filesystem
- Run the tests
- Tear down the container on completion

Without a running Docker daemon, the Docker tests fail rather than skip. The
first test to need a container errors with `DockerError` (`unavailable`).

- **Why fail:** the Docker suites run through their own mise tasks, where a skip
  would let a run that tested nothing pass.
- **The unit suite never touches Docker:** the daemon is probed only when a
  Docker test first needs it.
- **The local btrfs tests follow the same rule** when btrfs is missing locally
  and they would run in Docker.

### Parallel test execution

Tests run under [pytest-xdist](https://pytest-xdist.readthedocs.io/), with
per-suite worker counts chosen for what each suite can safely parallelize. Each
suite, with its worker count, is a `[tool.iglootools.test.suites]` table in
[pyproject.toml](../../pyproject.toml):

| Suite | mise task | Workers | Why |
|---|---|---|---|
| Unit | `test-unit` | `-n auto` | Fully isolated (`tmp_path`, injected fakes); no external state. |
| Filesystem integration | `test-integration-fs` | `-n auto` | Each test isolates real-rsync work under a unique `tmp_path`. |
| Docker integration | `test-integration-docker` | `-n auto` | One privileged container per worker; testkit isolates shared kernel resources — see below. |
| Local btrfs (privileged) | part of `test-integration-docker` | serial | `test_btrfs_local.py` re-runs itself in a single privileged container when btrfs is missing locally; real btrfs ops share one loopback mount. |
| End-to-end | `test-e2e-docker` | `-n 3` | One worker per test, each with its own multi-container topology (UUID-named network); halves the suite. Raise the count with the number of tests. |

**How Docker integration parallelizes safely:** session-scoped container
fixtures are instantiated **once per xdist worker**, so each worker spins up its
own privileged container. All those containers share the host VM kernel's
**loop-device pool** and **device-mapper namespace**. Naively concurrent
containers contend on them: loop-device exhaustion, device-mapper name
collisions, and a global `losetup -D` that would detach siblings' devices. The
testkit ([`entrypoint.sh`](../../nbkp/remote/testkit/dockerbuild/entrypoint.sh),
[`setup-luks.sh`](../../nbkp/remote/testkit/dockerbuild/setup-luks.sh), and the
`luks_mapper_name` fixture) keeps them independent:

- **Per-worker-unique LUKS mapper names.** Each worker's container gets a unique
  `/dev/mapper/<name>` (passed via env, persisted to a file because `sudo`/SSH
  strip the environment, and read by `setup-luks.sh`). Avoids "device already
  exists" collisions on the shared dm namespace. It is only the transient name
  under which `setup-luks.sh` opens the container to create its btrfs
  filesystem: nbkp opens it again through udisks, as `luks-<uuid>`.
- **Pre-created loop-node pool.** The VM pre-populates only `/dev/loop0..14` and
  there is no udev in the container to create more, so a pool of nodes is
  `mknod`-ed at startup. Without it, once the shared pool is busy `losetup`
  allocates a higher number whose `/dev` node does not exist
  (`device node is lost`). Opening a node creates the kernel device for its
  minor, so `losetup --find` can then allocate freely. The pool holds 256 nodes,
  well above any realistic concurrency, so loops leaked by killed runs cannot
  exhaust it before the stale-loop cleanup reclaims them.
- **No loop-device leaks.** Loops do not accumulate across runs.
  - File-backed btrfs is mounted with `mount -o loop`, which sets the loop's
    autoclear flag, so it is freed when the container stops. An explicit
    `losetup` would not set it, and would leak one loop per run until the shared
    pool ran out.
  - The encrypted-volume LUKS image needs an explicit `losetup` (for a stable
    `/dev/disk/by-uuid` entry), which is *not* autoclear. The `docker_container`
    fixture detaches it on teardown. It matches the loop by backing-file inode,
    so concurrent siblings are untouched.
- **One image build per run.** The image fixture is session-scoped too, and
  concurrent builds of the same tag race inside the Docker daemon
  (`already exists, but accessing it also failed`). The first worker builds
  under a file lock in the run's shared basetemp directory, and the rest wait
  and reuse the image. That directory is new on every run, so each run still
  rebuilds.
- **Device links can briefly vanish.** Each container runs its own
  `systemd-udevd` on the shared `/dev`. With several workers, more than one udev
  daemon handles every lock and unlock, and `/dev/disk/by-uuid` links can be
  missing for a moment. nbkp itself waits for this, because a real drive that
  has just been plugged in or locked has the same window: `settle_udev` before
  looking for a device, and `run_udisks` retrying while udisks has no object for
  it.
- **Shared `/dev` and `/run/udev`.** Each container bind-mounts the host's
  `/dev` and `/run/udev`. udisks mounts a device only once udev has probed its
  filesystem (the `ID_FS_TYPE` property). With a private `/dev`, the container's
  udevd sees another devtmpfs than the one the kernel creates dm-crypt devices
  on. After btrfs or loop activity it then sometimes never probes a freshly
  unlocked device, and udisks refuses to mount it
  (`is not a mountable filesystem`). These two are the minimal set:
  `--network host` and a shared `/run/dbus` also work, but break the
  multi-container bastion topology with port and bus conflicts.
- **Each container triggers udev for its own loop device only.** Every udevd
  receives every kernel event, so the other containers' devices need no trigger.
  A global `udevadm trigger` queued an event for every device on the VM in every
  udevd, each carrying the device's disk sequence at that moment. A udevd that
  reached one after another container had reattached that loop minor probed the
  new device under the old sequence, found nothing, and removed its
  `/dev/disk/by-uuid` link: an intermittent `DEVICE_NOT_PRESENT` in the LUKS
  tests.
- **No device-mapper udev sync in `setup-luks.sh`** (`DM_DISABLE_UDEV=1`).
  cryptsetup waits on a udev cookie after open and close, so udev can create or
  remove the `/dev/mapper` node. Against the shared udevd that wait can
  deadlock, and hang `cryptsetup close`. The script creates the node it formats
  by hand (`mknod`), so it needs no sync. The udisks daemon manages its own
  devices and is not affected.
- **No destructive global cleanup.** Startup never runs a blanket `losetup -D`
  (it would yank live siblings' devices); it only detaches loops whose backing
  file is `(deleted)`, as a best-effort reap of orphans from killed runs. A
  removed container's overlay filesystem is gone, so its loop's backing file
  shows as deleted, while live siblings back existing files. For the same reason
  `setup-luks.sh` closes only its own worker's mapper, never every `luks-*` one.

Within a worker, the autouse `cleanup_remote` fixture scrubs shared remote paths
between tests, keeping them independent.

Keep xdist's default `load` scheduling. `--dist worksteal` moves queued tests
between workers, which makes `TestLuksLifecycle` fail (`device not plugged in`):
the containers share the host's `/dev` and udev, so LUKS lifecycle tests on
different workers interfere with each other.

### The local btrfs container

Where btrfs is missing locally, `test_btrfs_local.py` runs again inside a
privileged container built from
[`Dockerfile.btrfs-local-test`](../../nbkp/remote/testkit/dockerbuild/Dockerfile.btrfs-local-test),
with the host checkout bind-mounted read-write at `/app`. The test builds it
with the `docker build` command rather than the Docker SDK, whose legacy builder
sets no `TARGETARCH` and rejects `ADD --checksum`, which the image's uv stages
need. Every write uv makes is kept off that checkout:

- **`UV_PROJECT_ENVIRONMENT=/tmp/venv`**: the container's venv never replaces
  the host's `.venv`, which on macOS holds macOS binaries.
- **`UV_FROZEN=1`, and `uv sync --frozen` in the entrypoint**: `uv sync` would
  otherwise lock again, and rewrite the host's `uv.lock` from inside Linux.
- **`UV_CACHE_DIR` and `UV_LINK_MODE`**: the cache, and the files uv installs
  from it, stay on the container's filesystem.
- **`UV_PYTHON` and `UV_PYTHON_DOWNLOADS`**: uv uses the image's interpreter,
  never a downloaded one.
- **`UV_NO_SYNC=1`**: the entrypoint's `uv sync` is the only sync, so `uv run`
  cannot sync again and install the packages it skips.
- **An anonymous volume over `/app/.venv`** hides the host's venv and its
  `__pycache__` from the container's imports. It is a second line of defence:
  were `UV_PROJECT_ENVIRONMENT` dropped, the damage would stay in a venv removed
  with the container.

The variables are set in the image, so they travel with it. The test runs
`uv run --frozen pytest` directly rather than a mise task: the image has no
mise, so neither `python.uv_venv_auto` nor `[deps.uv]` exists there. Keep it
that way rather than matching the host-side tasks.

## Building blocks

Test without patching, with the first that fits, in the order
[testing.md › Control what a test needs with a decider, a fake or a cheap real resource](https://github.com/iglootools/common/blob/main/guidelines/coding/testing.md#control-what-a-test-needs-with-a-decider-a-fake-or-a-cheap-real-resource)
sets. nbkp's are:

- **Deciders**: the preflight `*Status.from_diagnostics` interpretation, and the
  CLI deciders over `PreflightResult` / `SyncResult` / mount results.
- **Fakes**, in `tests/fakes.py`: `FakeCommandRunner` for any
  `run: VolumeCommandRunner`, `FakeRsync`, and for CLI tests a fake `Runtime`
  passed as `CliRunner.invoke(..., obj=fake_runtime(...))`. Smaller seams follow
  the same shape: `environ`, `which`, `run_process`, `has_docker`. `completed()`
  builds a real `CompletedProcess`.
- **Real local resources**: a Python child process, a file under `tmp_path`, the
  in-process SSH server of `tests/remote/test_host_key_verification.py`.
- **`chdir`** (`tests/conftest.py`): changes the working directory until the end
  of the test, so relative config paths are predictable.

**Why:** each of them makes a test state what it depends on and run it in memory
or under `tmp_path`, while a patch ties the test to how the code imports what it
calls, so a refactor that changes no behaviour breaks it.

## Rules

### Keep real rsync, ssh and btrfs out of the unit tests

Unit tests run every external call against fakes; the Docker-enabled integration
tests cover the real interactions.

**Why:** the unit suite then runs anywhere, with no external dependencies, and
fast enough for every commit.

**Not checked:** not written yet.

## Patches

Tests patch only in the cases
[testing.md › Patch only in the three documented cases](https://github.com/iglootools/common/blob/main/guidelines/coding/testing.md#patch-only-in-the-three-documented-cases-and-list-each-one)
allows, enforced as
[python-tooling.md › Enforce the patching rule](https://github.com/iglootools/common/blob/main/guidelines/project-setup/python-tooling.md#enforce-the-patching-rule)
sets up. Each patch nbkp has:

| File | What it replaces | Category | Why | Retires when |
|---|---|---|---|---|
| `tests/remote/test_ssh.py` | Fabric's `Connection` class (`patch`, `MagicMock` connections) | (a) | `run_remote_command` is the wrapper under test: argument mapping, hop closing, connection reuse and retry. A real connection needs an SSH server that authenticates and runs commands. | the in-process SSH server gains public-key auth and an exec channel, or `run_remote_command` takes a connection factory |
| `tests/remote/test_docker_testkit.py` | `docker.from_env` (`patch`, `MagicMock` client) | (a) | Checks the port binding handed to the Docker SDK, and how a failed network cleanup is reported, without a Docker daemon. | the container starters take the client as a parameter |
| `tests/snapshots/test_common.py` | `Path.symlink_to` raising | (b) | The failure must strike after nothing has been removed and before the new `latest` exists. A read-only directory would also block the removal, so it could not catch an update that deletes `latest` before creating the new link, which this test does. | `update_latest_symlink` takes the link-creating operation as a parameter |
| `tests/credentials/test_credentials.py` | `sys.modules["keyring"] = None` | (b) | The test environment installs every extra, so the missing `keyring` package can only be simulated. | the keyring backend is loaded through a parameter that the test can give a failing loader |
| `tests/conftest.py` | `nbkp.remote.resolution.default_ssh_config_path` | (c) | Endpoint resolution falls back to `~/.ssh/config` when no SSH config is passed, so every test would otherwise read the developer's. | every caller passes its SSH config explicitly |
| `tests/remote/test_host_key_verification.py` | `HOME` | (c) | Paramiko reads `~/.ssh/known_hosts` from the home directory, below any seam of nbkp's. | the connection setup takes the `known_hosts` path as a parameter instead of letting Paramiko read the home directory |

## Known gaps

The following functionality is covered by unit tests but intentionally excluded
from Docker/integration testing, with reasoning:

- **Credential providers** (keyring, prompt, env, command) — Keyring requires
  OS-level secret store setup (macOS Keychain, GNOME Keyring) unavailable in
  Docker. Prompt is interactive. Env and command providers are trivial wrappers.
  The passphrase delivery path is exercised end-to-end through LUKS mount tests,
  which pipe a real passphrase via stdin.
- **SSH agent authentication** — Requires managing an `ssh-agent` process in the
  test environment. All integration tests use explicit key files. The
  `allow_agent=False` parameter is validated via unit tests.
- **Paramiko-specific timeouts** (`banner_timeout`, `auth_timeout`,
  `channel_timeout`) — Would require a deliberately slow or broken SSH server.
  Correct flag generation is unit-tested.
- **`disabled_algorithms`** — Would require a server configured to require
  specific algorithms. Correct option mapping is unit-tested.
- **SSH `compress` / `server_alive_interval` behavior** — Verifying actual
  compression or keepalive behavior over the wire is impractical. Correct flag
  generation is unit-tested.
- **Per-hop connection options** — Multi-hop proxy tests use identical options
  on all hops. Per-hop option variation is covered by unit tests (each hop
  generates options independently).
- **Sync ordering** — Pure graph logic with no external commands. Topological
  sort and cycle detection are thoroughly unit-tested. Ordering is implicitly
  validated by the e2e chain sync test which asserts step execution order.
- **udisks' first attempt as the caller** — The test image's fstab entries add
  `users` to the `noauto,nofail,x-udisks-auth` entry nbkp recommends.
  - **Why:** without `user` or `users`, udisks first mounts and unmounts as the
    caller, and falls back to root once libmount refuses. libblockdev 3.3
    (Debian 13) closes that refused attempt's pipe twice, which can abort
    udisksd mid-call. The test then fails with "NoReply: Message recipient
    disconnected", a failure the containers' load makes more likely.
  - **Not recommended to users:** `users` lets any local account mount and
    unmount the volume, and implies `noexec,nosuid,nodev`.
  - **Coverage:** the redo of a step whose udisksd exited is unit-tested in
    `tests/disks/test_mounting.py`; see [Retries](../internals.md#retries) for
    the cause.
- **Shell script generation internals** — The `integration_fs` test suite
  already generates and executes a full backup script against real filesystems,
  validating the end-to-end sh path.

## Manual testing

`nbkp demo` (or `nbkp-demo`) provides helpers for manual testing and QA. The
`seed --docker` command requires the `docker` extra:
`uv tool install 'nbkp[docker]'`. In dev, run it from the project environment:
`uv run --no-sync nbkp demo seed` (or `uv run --no-sync nbkp demo output`).

In addition to the automated tests, the `nbkp demo seed --docker` command can be
used for manual testing and debugging. It generates:

1. a similar environment as the one used in the Docker-enabled tests
2. a set of pre-configured test data.

`mise run demo-record` is a great way to iterate quickly on test scenarios: it
runs the `demo seed` command as well as a few test scenarios exercising
different features of the tool. It needs Docker, plus `pv` for the simulated
typing; `mise install` provides `pv`, from conda-forge, on Linux and macOS.
`mise run demo-preflight` checks these dependencies and says how to fix what is
missing; `demo-record` runs it first.

The demo uses the same real udisks path as production: the Docker harness runs
`dbus-daemon`, `polkitd`, and `udisksd`, installs the generated `50-nbkp.rules`
polkit rule, and connects as the non-root backup user, so the demo exercises the
actual `udisksctl unlock/mount/unmount/lock` lifecycle and the polkit grant —
not a bypassed simplified setup.
