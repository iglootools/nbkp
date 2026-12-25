# Test Runtimes

The integration and end-to-end tests back up to a storage host with real btrfs,
LUKS and udisks, behind a bastion, and reach both over SSH. A test runtime is
what serves as those hosts. `--test-runtime` selects it, and the same tests run
on each:

```sh
mise run preflight                                    # docker-systemd, the default
mise run preflight --test-runtime docker-nosystemd
mise run test-e2e --test-runtime docker-nosystemd     # one suite
```

CI runs both suites on every runtime for each pull request, and a merge waits
for all of them.

<!-- toc -->
**On this page**

- [The runtimes](#the-runtimes)
  - [Testcontainers and the Docker SDK](#testcontainers-and-the-docker-sdk)
- [Workarounds](#workarounds)
- [Adding a runtime](#adding-a-runtime)
  - [Candidates](#candidates)
<!-- tocstop -->

## The runtimes

| | `docker-systemd` (default) | `docker-nosystemd` |
|---|---|---|
| The hosts are | containers that boot systemd | containers whose entrypoint starts each daemon |
| Use it | every day: the most a container can check | to learn whether a failure comes from systemd or its udev |
| System | Debian 13 | Debian 13 |
| Services and udev | the distribution's, but `/dev` is shared | [worked around](#workarounds) |
| Set up by | `provision-storage-host.sh` | `entrypoint.sh`, `setup-luks.sh` |
| Started with | [the Docker SDK](#testcontainers-and-the-docker-sdk) | [testcontainers](#testcontainers-and-the-docker-sdk) |
| Shared with | `nbkp demo seed --docker`, which starts the same containers | |
| Its files, in [tests/_runtimes/](../tests/_runtimes/) | `docker_systemd/`, which runs [the demo's containers](../nbkp/remote/testkit/) | `docker_nosystemd/` |

**To reproduce a CI failure**, run its suite with the runtime its job names:
`integration-remote (docker-nosystemd)` is
`mise run test-integration-remote --test-runtime docker-nosystemd`.

**The Docker engine is not a runtime.** The `docker` command's current context
decides whether Docker Desktop, Colima or another engine runs the containers
([how to switch](setup-development-environment.md)).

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

## Workarounds

What `docker-nosystemd` works around, and what `docker-systemd` showed about it.
The kernel is what containers cannot escape: what `docker-systemd` still needs
is about devices, and what it does not is about the missing systemd.

| Workaround | Where | On `docker-systemd` |
|---|---|---|
| Run privileged, with the host's `/dev` | `docker_nosystemd/` | **needed**: without it, an unlocked device has no node |
| Bind-mount the host's `/run/udev` | `docker_nosystemd/` | not needed: it runs its own udev |
| Start dbus, udevd, polkitd and udisksd by hand, in order | `entrypoint.sh` | not needed |
| Create 256 loop device nodes | `entrypoint.sh` | not needed, but [the native btrfs container](guidelines/testing.md#the-local-btrfs-container) beside it does |
| Detach the loops of removed containers at startup | `entrypoint.sh` | not needed |
| Detach the container's own loops at the end | `docker_nosystemd/`, `detach-drives.sh` | **needed** |
| Format the unlocked device through a node of its own | `setup-luks.sh`, `provision-storage-host.sh` | **needed** |
| Trigger udev for the container's own loops | `entrypoint.sh`, `setup-luks.sh` | not needed |
| Create the `by-uuid` links by hand | `setup-luks.sh` | not needed |
| `DM_DISABLE_UDEV=1` | `setup-luks.sh` | not needed |
| Wait for udisks to know a device | `wait-for-udisks.sh` | not needed |
| A LUKS mapper name per worker | `docker_nosystemd/` | **needed** |
| Add `users` to the fstab entries | `setup-luks.sh` | not needed so far, though its Debian 13 has [the bug](guidelines/testing.md#udisks-first-mount-attempt). nbkp retries when it strikes |
| Copy the polkit rule | `setup-luks.sh` | not needed: nbkp generates it |
| Build the image under a file lock | `docker_images.py` | **needed**, to load it from the CI cache once |
| Give testcontainers the socket's path in the VM | `docker_nosystemd/` | not needed: no testcontainers |

`docker-systemd` needs two of its own:

- **Mask every unit that changes the kernel**, which is the host's, in
  [its Dockerfile](../nbkp/remote/testkit/dockerbuild/Dockerfile). Unmasked,
  `systemd-binfmt` erased what Docker Desktop runs images of other architectures
  with, until it was restarted.
- **Give each container a `/dev/shm` of its own.** When a user logs out, logind
  deletes the user's shared memory. In the shared `/dev`, that was also the
  other containers' PostgreSQL's.

## Adding a runtime

[tests/_runtimes/](../tests/_runtimes/) has a package for each runtime, and
beside them:

| | |
|---|---|
| `__init__.py` | the names of the runtimes, `Runtime`, what each consists of, and `StorageHosts`, what the fixtures ask of one |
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
