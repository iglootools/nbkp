# Test Runtimes

Two questions decide what a test run covers:

1. **Which runtime** do the tests run against? The same tests run on each. You
   choose, with `--test-runtime`.
2. **Which tests** run there? All those whose needs the runtime provides. The
   tests and the runtimes declare both, and nothing else decides.

<!-- toc -->
**On this page**

- [What runs where](#what-runs-where)
- [Axis 1: the runtime](#axis-1-the-runtime)
  - [Testcontainers and the Docker SDK](#testcontainers-and-the-docker-sdk)
- [Axis 2: the scope](#axis-2-the-scope)
- [Workarounds](#workarounds)
- [How the runtimes scale](#how-the-runtimes-scale)
- [Adding a runtime](#adding-a-runtime)
  - [Candidates](#candidates)
<!-- tocstop -->

## What runs where

CI runs every test that a runtime can run on each pull request, and a merge
waits for all of them.

A test that does not run on a runtime is skipped there, and the skip names what
is missing: `docker-systemd does not provide: ZFS where nbkp runs`.

**Local volumes** are on the system nbkp itself runs on, and a Mac has neither
btrfs nor ZFS. So the tests of `tests/integration_fs/` that need one run on the
storage host, in the VM or in
[a container of their own](guidelines/testing.md#the-local-btrfs-container), and
the others where pytest was started
([how](guidelines/testing.md#local-volumes)).

## Axis 1: the runtime

The integration and end-to-end tests back up to a storage host with real btrfs,
LUKS and udisks, behind a bastion, and reach both over SSH. A runtime is what
serves as those hosts.

```sh
mise run preflight                                    # docker-systemd, the default
mise run preflight --test-runtime docker-nosystemd
mise run test-e2e --test-runtime machine              # one suite
```

| | `docker-systemd` (default) | `docker-nosystemd` | `machine` |
|---|---|---|---|
| The hosts are | containers that boot systemd | containers whose entrypoint starts each daemon | machines with a kernel of their own: VMs on a developer's machine, the runner itself in CI |
| Use it | every day: the most a container can check | to learn whether a failure comes from systemd or its udev | to work on ZFS, or to learn whether a failure is nbkp's or a container's |
| Needs | Docker | Docker | on a Mac, nothing installed: mise fetches Lima. In CI, nothing |
| System | Debian 13 | Debian 13 | Ubuntu 26.04, as `ubuntu-latest` |
| Services and udev | the distribution's, but `/dev` is shared | [worked around](#workarounds) | the distribution's |
| Set up by | `provision-storage-host.sh` | `entrypoint.sh`, `setup-luks.sh` | `provision-storage-host.sh` |
| Started with | [the Docker SDK](#testcontainers-and-the-docker-sdk) | [testcontainers](#testcontainers-and-the-docker-sdk) | Lima, or already running in CI |
| Shared with | `nbkp demo seed --docker`, which starts the same containers | | |
| Workers | one per core, up to 8 | the same | one per VM, one in CI |
| Volumes | new for each run | new for each run | kept between runs |
| Its files, in [tests/_runtimes/](../tests/_runtimes/) | `docker_systemd/`, which runs [the demo's containers](../nbkp/remote/testkit/) | `docker_nosystemd/` | `machine/` |

**To reproduce a CI failure**, run its suite with the runtime its job names:
`integration-remote (machine)` is
`mise run test-integration-remote --test-runtime machine`.

**The Docker engine is not a runtime.** The `docker` command's current context
decides whether Docker Desktop, Colima or another engine runs the containers
([how to switch](setup-development-environment.md)).

**The first `machine` run starts four VMs**, in a minute or two, and leaves them
running for the next one, which sets them up again when their scripts changed.
`mise run start-test-machines 8` starts eight.
`limactl stop nbkp-test-machine-0` stops the first, and
`limactl delete --force nbkp-test-machine-0` removes it.

### Testcontainers and the Docker SDK

The tests start containers in two ways, on purpose:

- **`docker-systemd` uses the Docker SDK**, through
  [the demo's code](../nbkp/remote/testkit/docker.py). `nbkp demo` is an
  application that ships in the package, not a test suite, so it must not depend
  on testcontainers, a development dependency. Sharing its code means that the
  tests cover the demo's containers.
- **`docker-nosystemd` uses testcontainers**, since only the tests start its
  containers. testcontainers also removes the containers of a run that was
  killed.
- **[The local btrfs container](guidelines/testing.md#the-local-btrfs-container)
  uses the Docker SDK**: it runs one command and waits for its exit code.

So a killed run of `docker-systemd` leaves its containers behind.
`docker ps --filter name=nbkp-test-` lists them.

## Axis 2: the scope

A test says what it needs beyond the computer it runs on, and never names a
runtime:

```python
@pytest.mark.needs(Capability.LOCAL_ZFS)
def test_a_snapshot_is_taken() -> None: ...
```

A test that uses the storage host's fixtures needs `STORAGE_HOST` without saying
so. Each runtime says what it provides in its `RUNTIME`, and
[capabilities.py](../tests/_runtimes/capabilities.py) decides from both.

- **What a runtime provides is a promise.** A test that needs it runs, and fails
  if it is not there after all. Do not skip inside a test when something is
  missing: the coverage would shrink without a word.
- **A test that no runtime can run is an error**, reported when the tests are
  collected.

**To add a capability**, add a member to `Capability` with a value that says
what is needed, then name it in `provides` of each `RUNTIME` that has it.

The snapshot engines nbkp
[leaves out](internals.md#which-snapshots-nbkp-leaves-out) can be tried on a VM
too, with Ubuntu's `linux-modules-extra` package. On Ubuntu 24.04, by hand, a
normal user could take and delete bcachefs snapshots, but not NILFS2 ones. The
module for LVM thin volumes is there, but was not tried. Docker Desktop's kernel
has none of the three.

## Workarounds

What `docker-nosystemd` works around, and what the other two showed about it.
The kernel is what containers cannot escape: what `docker-systemd` still needs
is about devices, and what it does not is about the missing systemd.

| Workaround | Where | On `docker-systemd` | On `machine` |
|---|---|---|---|
| Run privileged, with the host's `/dev` | `docker_nosystemd/` | **needed**: without it, an unlocked device has no node | not needed |
| Bind-mount the host's `/run/udev` | `docker_nosystemd/` | not needed: it runs its own udev | not needed |
| Start dbus, udevd, polkitd and udisksd by hand, in order | `entrypoint.sh` | not needed | not needed |
| Create 256 loop device nodes | `entrypoint.sh` | not needed, but [the native btrfs container](guidelines/testing.md#the-local-btrfs-container) beside it does | not needed |
| Detach the loops of removed containers at startup | `entrypoint.sh` | not needed | not needed |
| Detach the container's own loops at the end | `docker_nosystemd/`, `detach-drives.sh` | **needed** | not needed |
| Format the unlocked device through a node of its own | `setup-luks.sh`, `provision-storage-host.sh` | **needed** | not needed, but the script is shared |
| Trigger udev for the container's own loops | `entrypoint.sh`, `setup-luks.sh` | not needed | not needed |
| Create the `by-uuid` links by hand | `setup-luks.sh` | not needed | not needed |
| `DM_DISABLE_UDEV=1` | `setup-luks.sh` | not needed | not needed |
| Wait for udisks to know a device | `wait-for-udisks.sh` | not needed | not needed |
| A LUKS mapper name per worker | `docker_nosystemd/` | **needed** | not needed: a kernel per worker |
| Add `users` to the fstab entries | `setup-luks.sh` | not needed so far, though its Debian 13 has [the bug](guidelines/testing.md#udisks-first-mount-attempt). nbkp retries when it strikes | not needed so far |
| Copy the polkit rule | `setup-luks.sh` | not needed: nbkp generates it | the same |
| Build the image under a file lock | `docker_images.py` | **needed**, to load it from the CI cache once | not needed: no image |
| Give testcontainers the socket's path in the VM | `docker_nosystemd/` | not needed: no testcontainers | the same |

`docker-systemd` needs two of its own:

- **Mask every unit that changes the kernel**, which is the host's, in
  [its Dockerfile](../nbkp/remote/testkit/dockerbuild/Dockerfile). Unmasked,
  `systemd-binfmt` erased what Docker Desktop runs images of other architectures
  with, until it was restarted.
- **Give each container a `/dev/shm` of its own.** When a user logs out, logind
  deletes the user's shared memory. In the shared `/dev`, that was also the
  other containers' PostgreSQL's.

`machine` needs a few precautions, all in
[provision-storage-host.sh](../nbkp/remote/testkit/dockerbuild/provision-storage-host.sh)
or in
[vms.py](../tests/_runtimes/machine/vms.py):

- **Install `polkitd` before `udisks2`.** Installed together on Ubuntu 24.04,
  udisks2 started before polkitd could, and refused every request until it
  restarted.
- **Wait for udev after attaching a disk image, before formatting it.**
  Otherwise the new filesystem sometimes gets no `by-uuid` link.
- **Turn off the AppArmor profile of MariaDB.** Ubuntu 26.04 confines the server
  to its package's directories, and the tests start one of their own elsewhere.
- **Reach the VMs over TCP, not vsock**, which Lima picks for Ubuntu 26.04.
  systemd then starts an sshd for each connection, and some connections were
  dropped.
- **Replace a VM that does not start in 3 minutes.** Of several that start at
  once on a Mac, one sometimes never boots.

## How the runtimes scale

Measured on 2026-12-25, in seconds, on a Mac with 12 cores (8 of them fast) and
on CI runners with 4. The integration suite, once the images are built. Before
the tests reused SSH connections, and the VM times leave out the native btrfs
tests:

| Workers | `docker-nosystemd`, Mac | `docker-nosystemd`, CI | `docker-systemd`, Mac | `docker-systemd`, CI | `machine`, a VM each, Mac |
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

## Adding a runtime

[tests/_runtimes/](../tests/_runtimes/) has a package for each runtime, and
beside them:

| | |
|---|---|
| `__init__.py` | the names of the runtimes, `Runtime`, what each consists of, and `StorageHosts`, what the fixtures ask of one |
| `capabilities.py` | the rule that decides which tests run |
| `selected.py` | finds the selected one: the only module that knows them all |
| `shared/` | what several use |

To add one, add its name to `RuntimeKind`. What is still missing then fails:

| To do | What fails until it is done |
|---|---|
| Write a package with `RUNTIME`, a `Runtime` with every field, whose hosts implement `StorageHosts` | `lint-types` |
| Return it in `selected.py` | `lint-types` |
| Name it in the matrix of `preflight.yml` and in [pyproject.toml](../pyproject.toml), where iglootools reads the names it accepts | `test-unit` |
| Set up the user and the volumes the tests expect | `test-integration-remote`, in `test_storage_host.py` first |

**Keep its workarounds in its own package**, never in the shared fixtures or the
tests, so that each runtime can change or go without the others.

### Candidates

Neither is implemented. Podman was tried on 2026-12-25 with a probe that creates
a LUKS volume, then unlocks, mounts, unmounts and locks it with udisks.

| Candidate | What the probe showed | What it would add |
|---|---|---|
| Podman, `--systemd=always` | As root, the same as `docker-systemd`. Rootless, `losetup` is refused. | No Docker daemon, and no flags to set for systemd. Nothing more for storage. |
| Talos Kubernetes | Not tried. The storage host would be a privileged pod, since [Talos has no systemd, shell or SSH](https://docs.siderolabs.com/talos/v1.14/learn-more/philosophy). | Worth it only if nbkp is to run in a cluster, or back one up. |

Images that come with systemd, such as `jrei/systemd-debian` and
`geerlingguy/docker-debian12-ansible`, were left out: they add little to the
lines in [our own](../nbkp/remote/testkit/dockerbuild/Dockerfile), and would be
one more image to trust with a privileged container.
