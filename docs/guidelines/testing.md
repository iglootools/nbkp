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
  - [Test runtimes](#test-runtimes)
  - [Parallel test execution](#parallel-test-execution)
  - [The local btrfs container](#the-local-btrfs-container)
  - [ZFS](#zfs)
- [Building blocks](#building-blocks)
- [Rules](#rules)
  - [Keep real rsync, ssh and btrfs out of the unit tests](#keep-real-rsync-ssh-and-btrfs-out-of-the-unit-tests)
  - [Do not leave a feature out because one runtime cannot test it](#do-not-leave-a-feature-out-because-one-runtime-cannot-test-it)
- [Patches](#patches)
- [Known gaps](#known-gaps)
  - [udisks' first mount attempt](#udisks-first-mount-attempt)
- [Manual testing](#manual-testing)
<!-- tocstop -->

## Suites

| Suite | Task | Paths | Holds | Needs |
|---|---|---|---|---|
| Unit | `test-unit` | `tests/`, less the suites below | logic and command building | nothing |
| Filesystem integration | `test-integration-fs` | `tests/integration_fs/` | local syncs with real rsync, hard links, symlinks, the generated shell script | a filesystem with hard links |
| Docker integration | `test-integration-docker` | `tests/integration_docker/` | one module at a time against real SSH, btrfs and LUKS | Docker |
| End-to-end | `test-e2e-docker` | `tests/e2e_docker/` | a chain of syncs across every direction, snapshot mode, bastion and encrypted volume, run by nbkp and by the generated shell script | Docker |
| ZFS integration | `zfs-tests` | `tests/integration_zfs/` | runs of nbkp and of the generated shell script on a ZFS pool it creates | Linux with ZFS, `sudo` without a password |

`mise run preflight` runs every suite but the ZFS one, which runs
[in CI only](#zfs).

Without Docker, the Docker suites fail rather than skip: a skip would let a run
that tested nothing pass.

### Test runtimes

The integration and end-to-end tests need a storage host with real btrfs, LUKS
and udisks, and a bastion in front of it. They reach both over SSH, and a
runtime in [tests/_runtimes/](../../tests/_runtimes/) provides them.
`pytest --runtime` selects it:

| | `docker` (default) | `docker-systemd` | `systemd` |
|---|---|---|---|
| Storage host | a privileged container per worker | the same | a VM per worker, started by `mise run systemd-vm <count>`. In CI, the runner itself |
| Run with | `mise run preflight`, in CI on every pull request | `mise run docker-systemd-tests`, and in CI by `test-systemd.yml` | `mise run systemd-tests`, and in CI by `test-systemd.yml`, on two runners |
| Kernel, `/dev` | shared by the containers | the same | its own |
| systemd | none: the entrypoint starts the daemons | the distribution's | the distribution's |
| Set up by | `entrypoint.sh`, `setup-luks.sh` | `provision-systemd.sh` | the same |
| Volumes | created by each container | the same | kept between runs |
| Workers | several | several | one per VM |
| Also runs | | | the native btrfs tests and the [ZFS suite](#zfs), in the VM |

A new runtime is a module of its own that implements `StorageRuntime`.
**Keep a runtime's workarounds in its own files**, never in the shared fixtures
or the tests, so that each can change or go without the others.

#### What works where

Update this table with every change to a runtime, or to what the tests need of
one. "Tested" means that a suite runs it there.

|  | Docker Desktop, on a Mac | Docker on Colima, on a Mac | Docker, in CI | docker-systemd, on a Mac | docker-systemd, in CI | systemd VM, on a Mac | The runner itself, in CI |
| --- | --- | --- | --- | --- | --- | --- | --- |
| SSH, bastion, rsync, databases | tested | tested | tested | tested | tested | tested | tested |
| btrfs, XFS reflink and hard-link snapshots | tested | tested | tested | tested | tested | tested | tested |
| btrfs with nbkp on the same machine | tested, in [a container of its own](#the-local-btrfs-container) | tested, in a container of its own | tested, in a container of its own | tested, in a container of its own | tested, in a container of its own | tested | tested |
| LUKS, udisks and polkit | tested, with workarounds | tested, with workarounds | tested, with workarounds | tested | tested | tested | tested |
| Services and udev as the distribution sets them up | no | no | no | tested, but `/dev` is shared | tested, but `/dev` is shared | tested | tested |
| ZFS snapshots | no: not in the kernel | not tried | not tried | no: not in the kernel | not tried | tested, less `snapdir=disabled` | tested |
| Parallel workers | yes | yes | yes | yes | yes | yes, a VM each | no: one set of volumes, so the suites are split over two runners |

The engines nbkp [leaves out](../internals.md#which-snapshots-nbkp-leaves-out)
can be tried on the systemd VM too, with Ubuntu's `linux-modules-extra` package.
There, by hand, a normal user could take and delete bcachefs snapshots, but not
NILFS2 ones. The module for LVM thin volumes is there, but was not tried. Docker
Desktop's kernel has none of the three.

#### Workarounds

What the Docker runtime works around, and what the other two showed about it.
The kernel is what containers cannot escape: what `docker-systemd` still needs
is about devices, and what it does not is about the missing systemd.

| Workaround | Where | On `docker-systemd` | On `systemd` |
|---|---|---|---|
| Run privileged, with the host's `/dev` | `storage_container_spec` | **needed**: without it, an unlocked device has no node | not needed |
| Bind-mount the host's `/run/udev` | `storage_container_spec` | not needed: it runs its own udev | not needed |
| Start dbus, udevd, polkitd and udisksd by hand, in order | `entrypoint.sh` | not needed | not needed |
| Create 256 loop device nodes | `entrypoint.sh` | not needed, but [the native btrfs container](#the-local-btrfs-container) beside it does | not needed |
| Detach the loops of removed containers at startup | `entrypoint.sh` | not needed | not needed |
| Detach the container's own loops at the end | `_runtimes/docker.py` | **needed** | not needed |
| Format the unlocked device through a node of its own | `setup-luks.sh`, `provision-systemd.sh` | **needed** | not needed, but the script is shared |
| Trigger udev for the container's own loops | `entrypoint.sh`, `setup-luks.sh` | not needed | not needed |
| Create the `by-uuid` links by hand | `setup-luks.sh` | not needed | not needed |
| `DM_DISABLE_UDEV=1` | `setup-luks.sh` | not needed | not needed |
| Wait for udisks to know a device | `wait-for-udisks.sh` | not needed | not needed |
| A LUKS mapper name per worker | `_runtimes/docker.py` | **needed** | not needed: a kernel per worker |
| Add `users` to the fstab entries | `setup-luks.sh` | not needed so far, though its Debian 13 has [the bug](#udisks-first-mount-attempt). nbkp retries when it strikes | not needed: Ubuntu 24.04 does not have the bug |
| Copy the polkit rule | `setup-luks.sh` | not needed: nbkp generates it | the same |
| Build the image under a file lock | `_runtimes/docker.py` | not needed so far: it builds with the `docker` command | not needed: no image |
| Give testcontainers the socket's path in the VM | `_runtimes/docker.py` | not needed: no testcontainers | the same |

`docker-systemd` needs two of its own:

- **Mask every unit that changes the kernel**, which is the host's, in
  [its Dockerfile](../../tests/_runtimes/docker-systemd/Dockerfile). Unmasked,
  `systemd-binfmt` erased what Docker Desktop runs images of other architectures
  with, until it was restarted.
- **Give each container a `/dev/shm` of its own.** When a user logs out, logind
  deletes the user's shared memory. In the shared `/dev`, that was also the
  other containers' PostgreSQL's.

Provisioning the systemd VM took two precautions of its own, both in
[provision-systemd.sh](../../tests/_runtimes/provision-systemd.sh), and running
it in CI a third:

- **Install `polkitd` before `udisks2`.** Installed together on Ubuntu 24.04,
  udisks2 starts before polkitd can, and refuses every request until it
  restarts.
- **Wait for udev after attaching a disk image, before formatting it.**
  Otherwise the new filesystem sometimes gets no `by-uuid` link.
- **Use Ubuntu 24.04 in CI.** On the runner of Ubuntu 26.04, MariaDB does not
  start in the directory the tests give it.

#### How the runtimes scale

Measured on 2026-12-25, in seconds, on a Mac with 12 cores (8 of them fast) and
on CI runners with 4. The integration suite, once the images are built. The VM
times leave out the native btrfs tests, which `systemd-tests` runs apart:

| Workers | `docker`, Mac | `docker`, CI | `docker-systemd`, Mac | `docker-systemd`, CI | `systemd`, a VM each, Mac |
|---|---|---|---|---|---|
| 1 | | | | | 94 |
| 2 | 55 | | 54 | | 50 |
| 4 | 37 | 45 | 40 | 54 | 29 |
| 6 | 26 | 50 | | 55 | 24 |
| 8 | 22 | 62 | 37 | 79 | 21 |
| 12 | 29 | 86 | 47 | 87 | |

VMs in CI, with the end-to-end tests too, before the runner took their place:

| VMs | Creating them | Tests | Both |
|---|---|---|---|
| 1 | 102 | 330 | 432 |
| 2 | 124 | 155 | **279** |
| 4 | 177 | 125 | 302 |
| 6 | 247 | 119 | 366 |

- **Run a container runtime with a worker per core, up to 8.** Past that,
  starting more containers costs more than they save.
- **Create up to 8 VMs on a Mac**, where they take about a minute to create and
  stay for the next run.
- **Create none in CI**, where the runner is a VM with systemd already. Those
  above ran inside it, with QEMU. Provisioning the runner itself takes about 50
  s, and the integration suite then runs in 136 s with one worker, reusing SSH
  connections.
- **Hand out the tests one at a time, the longest first**, with
  `--maxschedchunk 1` and the end-to-end suite in front. By default pytest-xdist
  gives a worker several tests in a row, and the three end-to-end ones then wait
  for each other. On 8 VMs this took both suites from 58 s to 34 s.

#### Runtimes on the short list

Neither is implemented. Podman was tried on 2026-12-25 with a probe that creates
a LUKS volume, then unlocks, mounts, unmounts and locks it with udisks.

| Candidate | What the probe showed | What it would add |
|---|---|---|
| Podman, `--systemd=always` | As root, the same as `docker-systemd`. Rootless, `losetup` is refused. | No Docker daemon, and no flags to set for systemd. Nothing more for storage. |
| Talos Kubernetes | Not tried. The storage host would be a privileged pod, since [Talos has no systemd, shell or SSH](https://docs.siderolabs.com/talos/v1.14/learn-more/philosophy). | Worth it only if nbkp is to run in a cluster, or back one up. |

Images that come with systemd, such as `jrei/systemd-debian` and
`geerlingguy/docker-debian12-ansible`, were left out: they add little to the
lines in [our own](../../tests/_runtimes/docker-systemd/Dockerfile), and would
be one more image to trust with a privileged container.

### Parallel test execution

This section is about the `docker` runtime.

The end-to-end suite runs with 3 workers, one per test, because each test starts
several containers. Raise the count in [pyproject.toml](../../pyproject.toml)
when adding a test.

[The integration suite's conftest](../../tests/integration_docker/conftest.py)
sets what makes it finish sooner:

- **A worker per core, up to 8.** On a Mac with 12 cores, 12 workers took 29 s
  and 8 took 22 s. On a CI runner, with 4 cores, 4 workers took 45 s, 8 took 62
  s and 12 took 86 s. So measure on both before changing the count, and do not
  set a fixed one.
- **The tests marked `slow` start first**, and tests are handed out one at a
  time. Otherwise a worker ends on several slow ones while the others are done.
  Mark a test that takes seconds longer than most.

**Reuse SSH connections.** The `reuse_connections` fixture opens a
`connection_scope()` around every test that uses the storage container, as every
CLI command does. A test that connects for each remote command spends most of
its time connecting. The two changes together took the integration suite from 22
s to 15 s.

In CI, the images the Docker suites build are cached. `NBKP_TEST_IMAGES` names
the directory [the tests](../../tests/docker_images.py) load them from.

In the Docker integration suite, each worker starts its own privileged
container. The containers share the host kernel's loop devices, device-mapper
names, `/dev` and udev, so a change to
[the testkit](../../nbkp/remote/testkit/dockerbuild/) or its fixtures must keep
them from disturbing each other:

- **Give each worker its own LUKS mapper name**, and close only that one. The
  name goes through a file, because `sudo` and SSH drop the environment.
- **Create the loop device nodes at startup.** Nothing in the container creates
  them on demand, and `losetup` fails with `device node is lost` without one.
  The 256 nodes leave room for loops that killed runs leaked.
- **Free every loop device.** `mount -o loop` frees its own when the container
  stops. The images of the volumes nbkp mounts itself need an explicit
  `losetup`, so the `docker_container` fixture detaches every `/srv/*.img`.
- **Never run `losetup -D`**, which detaches the other containers' devices.
  Startup detaches only the loops whose backing file is `(deleted)`, left by
  removed containers.
- **Trigger udev only for the container's own devices.** A global
  `udevadm trigger` makes other containers' `/dev/disk/by-uuid` links vanish,
  and the LUKS tests then fail now and then with `DEVICE_NOT_PRESENT`.
- **Bind-mount the host's `/dev` and `/run/udev`.** With a private `/dev`,
  udisks sometimes refuses to mount an unlocked device
  (`is not a mountable filesystem`). Do not share the network or `/run/dbus`
  too: the bastion tests' containers would then conflict.
- **Keep `DM_DISABLE_UDEV=1` in `setup-luks.sh`.** Waiting for the shared udev
  can hang `cryptsetup close`.
- **Build the image under the file lock.** Concurrent builds of one tag fail in
  the Docker daemon.
- **Keep xdist's default `load` scheduling.** `--dist worksteal` makes
  `TestLuksLifecycle` fail with `device not plugged in`.

Device links can still vanish for a moment, as they do when a real drive is
plugged in. nbkp waits for them itself (`settle_udev`, `run_udisks`), so a test
does not have to.

The container holds one filesystem per snapshot engine: a btrfs one, an XFS one,
and an XFS one formatted without reflinks, which preflight must refuse. They are
loop-mounted images, created at startup.

Within a worker, the `cleanup_remote` fixture clears the shared remote paths
between tests.

`integration_fs/test_reflink.py` takes local reflink snapshots on the filesystem
of `tmp_path`: APFS on a Mac. It is skipped where that filesystem has no
reflinks, such as ext4, since the Docker suite covers XFS.

### The local btrfs container

`test_btrfs_local.py` runs directly on a machine with a btrfs volume at
`/srv/btrfs-backups` (`NBKP_BTRFS_MOUNT`). Elsewhere, as in CI, it runs itself
again, serially, in a privileged container built from
[`Dockerfile.btrfs-local-test`](../../nbkp/remote/testkit/dockerbuild/Dockerfile.btrfs-local-test).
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

The ZFS suite needs a kernel with the ZFS module, which neither macOS nor Docker
Desktop has. So `mise run preflight` leaves it out, and the `test-zfs` job of
`preflight.yml` runs it on GitHub's Ubuntu runner, whose kernel has it. **A
change to the ZFS engine or to its preflight checks is not tested by
`mise run preflight`**: wait for that job, or run the suite on the VM of the
[systemd runtime](#test-runtimes) with `mise run systemd-tests`. That VM's ZFS
2.2 has no `snapdir=disabled`, so one case is skipped there.

To run it by hand on a Linux host with ZFS, use `mise run zfs-tests`. It creates
a pool in a file, as root through `sudo`, and destroys it at the end. nbkp
itself runs as a normal user there, with the permissions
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

A feature needs one [runtime](#test-runtimes) that can test it, in CI, not all
of them. Where a runtime cannot run a test, skip it there with a reason that
names what is missing, and record it in [What works where](#what-works-where).
When no runtime can, add one beside the others.

**Why:** a container shares its host's kernel and udev, so what Docker supports
says little about what nbkp's users can run.

**Not checked:** judgement.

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

- **To try a change by hand**, run `uv run --no-sync nbkp demo seed --docker`.
  It creates the environment the Docker suites use, with test data.
- **To check the output's formatting**, run `uv run --no-sync nbkp demo output`.
- **To run the main scenarios in one go**, run `mise run demo-record`. It goes
  through the same udisks and polkit setup as production.
