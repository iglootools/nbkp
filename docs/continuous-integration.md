# Continuous Integration

The workflows that run on nbkp, and the GitHub settings they and its merges
depend on.

<!-- toc -->
**On this page**

- [Workflows](#workflows)
  - [The macOS tests](#the-macos-tests)
  - [The WSL2 tests](#the-wsl2-tests)
  - [The first start of a Raspberry Pi](#the-first-start-of-a-raspberry-pi)
- [GitHub Config](#github-config)
<!-- tocstop -->

## Workflows

Each workflow in `.github/workflows/` says what it does in its header, and runs
a command of `iglootools` or a shared workflow from
[iglootools/common](https://github.com/iglootools/common). Every one but
`renovate-mise-lock` can also be run by hand with
`gh workflow run <file> --ref <branch>`.

| Workflow | Runs on | What it runs |
|---|---|---|
| `preflight.yml` | every pull request, pushes to `main`, every tag | job `preflight-quick`: `iglootools repo checks preflight --quick` (every lint and the unit tests, after installing graphviz), then `iglootools repo checks test integration-fs`; job `test`: `iglootools repo checks test <suite>`, for each suite on `docker-systemd`, and for what only the `machine` [test runtime](test-runtimes.md) can run, split between [three jobs](test-runtimes.md#how-many-workers); job `build`: `iglootools repo python build`, which verifies the version of the wheel; job `preflight`: passes only when all the others have |
| `test-weekly.yml` | weekly, Monday 06:00 UTC | job `test`: `iglootools repo checks test <suite>`, every test of each suite on each Linux [test runtime](test-runtimes.md), which [no merge waits on](guidelines/testing.md#what-runs-when) |
| `test-macos.yml` | weekly, Tuesday 06:00 UTC | job `test-integration-fs`: `iglootools repo checks test integration-fs`, the filesystem tests on macOS, which [no merge waits on](#the-macos-tests) |
| `retry-scheduled-workflows.yml` | every 3 hours | the shared retry workflow, which runs the weekly `test-macos.yml` again if [it got no Mac](#the-macos-tests) |
| `test-wsl2.yml` | weekly, Wednesday 06:00 UTC | job `test-wsl2`: `iglootools repo checks test --test-runtime wsl2`, every test suite in a WSL2 distribution on Windows, which [no merge waits on](#the-wsl2-tests) |
| `test-raspberry-pi-cloudinit.yml` | weekly, Thursday 06:00 UTC, and pull requests that change the setup of a host | job `raspberry-pi-cloudinit`: `tests/raspberry_pi_cloudinit/ubuntu-raspberry-pi.sh`, the first start of a Raspberry Pi with Ubuntu, which [no merge waits on](#the-first-start-of-a-raspberry-pi) |
| `test-demo-image.yml` | weekly, Friday 06:00 UTC, and pull requests that change the demo | job `smoke-test`: `docker buildx bake`, then `demo/image/smoke-test.sh`, which runs both demos of `demo/compose.yaml`, on amd64 and arm64 |
| `check-links.yml` | weekly, Monday 18:00 UTC | the shared link checker over the documentation; it files an issue with what it finds |
| `uv-dependency-submission.yml` | pushes to `main` that change `uv.lock`, and weekly | submits `uv.lock` to GitHub's dependency graph, which does not parse it, so Dependabot alerts see the Python dependencies |
| `renovate-mise-lock.yml` | pushes to `renovate/**` branches | the shared lock regenerator, which regenerates `mise.lock` and `uv.lock` on a Renovate branch and pushes them |
| `release.yml` | by hand | the shared release workflow, which tags the next version from the conventional commits and creates the GitHub release |
| `publish.yml` | `release.yml` completing, a pushed `v*` tag | job `pypi-publish`: `iglootools repo python build` on the release tag, then uploads the package to PyPI |
| `publish-demo-image.yml` | `release.yml` completing, a pushed `v*` tag | job `build`: builds the [image of the demo](releasing-and-publishing.md#the-image-of-the-demo) on the release tag, on amd64 and arm64, runs both demos with it, then uploads it; job `publish`: gives both the tag of the release, and `latest` |
| `publish-test.yml` | by hand | job `pypi-publish`: `iglootools repo python build` with a `.dev` version derived from the latest tag, then uploads the package to Test PyPI |
| `demo.yml` | `release.yml` completing, a pushed `v*` tag | the shared demo workflow, which runs `iglootools repo demo record` on the release tag and keeps the cast as a workflow artifact |

How a release is cut with `release.yml`, `publish.yml`, `publish-demo-image.yml`
and `demo.yml` is in
[Releasing and Publishing](releasing-and-publishing.md#release-process).

The `main` ruleset requires the `preflight` job to pass before a pull request
merges ([GitHub Config](#github-config)); since it waits on every other job,
they all gate the merge. When to run the weekly tests before one is in
[testing.md](guidelines/testing.md#run-the-weekly-tests-on-a-branch-that-can-break-them).

### The macOS tests

`test-macos.yml` is the only workflow that runs on macOS, and it does not gate
merges: it runs weekly, so a change that breaks nbkp on macOS can reach `main`
and be found days later.

**Why:** GitHub is often short of Macs with Apple silicon. A job that gets none
waits 15 minutes, then fails without having started, and a pull request would
fail with it.

- **The weekly run uses Apple silicon,** as most Macs do. When it gets none,
  `retry-scheduled-workflows.yml` starts it again every 3 hours, for 3 days.
- **A run started by hand uses an Intel Mac,** with the same version of macOS.
  Those are there within minutes.
- **Read a failed run before looking for a bug.** "The job was not acquired by
  Runner" means no runner was free, and needs nothing from you unless it lasts 3
  days.
- **A run started by hand on `main` replaces the weekly one** when both are for
  the same commit and the weekly one is not over.
- **Run it on a branch that changes what nbkp does on macOS**, such as how it
  clones files: `gh workflow run test-macos.yml --ref <branch>`. On a Mac,
  `iglootools repo checks test integration-fs` runs the same tests, and
  `iglootools repo checks preflight` includes them.

### The WSL2 tests

`test-wsl2.yml` runs every suite on the [`wsl2` runtime](test-runtimes.md#wsl2)
each week and never on a pull request.

**Why:** almost everything nbkp does in WSL2, it does as on any Linux, which
each pull request already tests. What is left rarely breaks, and must not hold
up a merge.

These runs are **the only test of nbkp in WSL2**: the maintainer does not use
it. Run them on a branch that touches
[the `wsl2` runtime](../tests/_runtime/wsl2/) or what it shares with `machine`:
`gh workflow run test-wsl2.yml --ref <branch>`.

### The first start of a Raspberry Pi

`test-raspberry-pi-cloudinit.yml` starts the image of Ubuntu Server that
Raspberry Pi Imager writes to a card, with the script of
`nbkp hosts setup-script` on its boot partition. It then runs
`nbkp preflight check` against that host, over SSH, which must miss nothing but
the drive. It also checks that the backup user may do no more than mount a
drive, and that the script can be run again.

**Why:** Ubuntu, its cloud-init and its packages change without a change to
nbkp. The unit tests only know what the script says, not whether it works there.

- **It starts in a container of systemd,** as the kernel of a Raspberry Pi
  starts on nothing else. So neither that kernel nor a real drive is tested.
- **It runs on Linux with an arm64 processor.** On a Mac, run
  `tests/raspberry_pi_cloudinit/ubuntu-raspberry-pi.sh` in a VM.

## GitHub Config

The settings every iglootools repository shares, explained in
[repository.md](https://github.com/iglootools/common/blob/main/guidelines/project-setup/repository.md#apply-the-shared-github-settings-with-iglootools):

```text
uv run --no-sync iglootools repo github-settings apply -n   # what differs
uv run --no-sync iglootools repo github-settings apply      # set it
```

The project's own:

- **Set the `ASCIINEMA_INSTALL_ID` Actions secret.** It ties uploads to the
  project's asciinema.org account.
  - **No workflow uses it today.** The `demo` workflow calls the shared
    `reusable-demo.yml` from
    [iglootools/common](https://github.com/iglootools/common). It records the
    demo and keeps the cast as an artifact, but never publishes it:
    [why, and how to check whether that can change](releasing-and-publishing.md#why-the-demo-is-uploaded-by-hand).
  - **Uploads go through `iglootools repo demo publish`** from a developer's
    machine instead.
  - **The secret stays set** so uploads from a workflow can be re-enabled.

  Run `asciinema auth` and open the link it prints to tie the local install id
  to the account, then store it:

    ```bash
    gh secret set ASCIINEMA_INSTALL_ID -R iglootools/nbkp < ~/.local/state/asciinema/install-id
    gh secret list -R iglootools/nbkp   # expect a line starting with ASCIINEMA_INSTALL_ID
    ```

  A secret's value cannot be read back, only its name and update date, so
  `gh secret list` is as far as verification goes.

- **The `pypi` and `testpypi` environments**, which the publish workflows run in
  and the PyPI trusted publishers name, are release configuration: they are
  recorded, with the publisher settings that must match them, in
  [Releasing and Publishing › PyPI Config](releasing-and-publishing.md#pypi-config).

- **Renovate reaches the repository** through the iglootools organization's
  account on [developer.mend.io](https://developer.mend.io/);
  `iglootools repo github-settings apply -n` checks that its apps are installed.
