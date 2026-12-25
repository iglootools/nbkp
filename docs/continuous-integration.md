# Continuous Integration

The workflows that run on nbkp, and the GitHub settings they and its merges
depend on.

<!-- toc -->
**On this page**

- [Workflows](#workflows)
- [GitHub Config](#github-config)
<!-- tocstop -->

## Workflows

Each workflow in `.github/workflows/` says what it does in its header, and runs
a `ci-*` task or a shared workflow from
[iglootools/common](https://github.com/iglootools/common). Every one but
`renovate-mise-lock` can also be run by hand with
`gh workflow run <file> --ref <branch>`.

| Workflow | Runs on | What it runs |
|---|---|---|
| `preflight.yml` | every pull request, pushes to `main`, every tag | job `preflight-quick`: `mise run ci-preflight-quick` (every lint and the unit and filesystem tests, after installing graphviz); job `test-docker`: `mise run ci-test-docker`; job `test-e2e`: `mise run ci-test-e2e`; job `test-zfs`: `mise run ci-test-zfs` (the ZFS tests, which `mise run preflight` leaves out, after installing the ZFS tools); job `build`: `mise run ci-build` (build, then `build-verify`); job `preflight`: passes only when the other five have |
| `test-systemd.yml` | every pull request, pushes to `main` | `mise run ci-test-systemd-integration` and `mise run ci-test-systemd-e2e`: the integration, end-to-end and ZFS tests with the runner as their systemd host, and `mise run ci-test-docker-systemd`: the first two in containers that boot systemd ([Test runtimes](guidelines/testing.md#test-runtimes)). An experiment: no merge waits for it |
| `check-links.yml` | weekly, Monday 18:00 UTC | the shared link checker over the documentation; it files an issue with what it finds |
| `uv-dependency-submission.yml` | pushes to `main` that change `uv.lock`, and weekly | submits `uv.lock` to GitHub's dependency graph, which does not parse it, so Dependabot alerts see the Python dependencies |
| `renovate-mise-lock.yml` | pushes to `renovate/**` branches | the shared lock regenerator, which regenerates `mise.lock` and `uv.lock` on a Renovate branch and pushes them |
| `release.yml` | by hand | the shared release workflow, which tags the next version from the conventional commits and creates the GitHub release |
| `publish.yml` | `release.yml` completing, a pushed `v*` tag | job `pypi-publish`: `mise run ci-build` on the release tag, then uploads the package to PyPI |
| `publish-test.yml` | by hand | job `pypi-publish`: `mise run ci-build` with a `.dev` version derived from the latest tag, then uploads the package to Test PyPI |
| `demo.yml` | `release.yml` completing, a pushed `v*` tag | the shared demo workflow, which runs `mise run ci-demo-record` on the release tag and keeps the cast as a workflow artifact |

How a release is cut with `release.yml`, `publish.yml` and `demo.yml` is in
[Releasing and Publishing](releasing-and-publishing.md#release-process).

The `main` ruleset requires the `preflight` job to pass before a pull request
merges ([GitHub Config](#github-config)); since it waits on the other five jobs,
they all gate the merge.

## GitHub Config

The settings every iglootools repository shares, explained in
[repository.md](https://github.com/iglootools/common/blob/main/guidelines/project-setup/repository.md#apply-the-shared-github-settings-with-iglootools):

```text
uv run --no-sync iglootools repo github-settings -n   # what differs
uv run --no-sync iglootools repo github-settings      # set it
```

The project's own:

- **Set the `ASCIINEMA_INSTALL_ID` Actions secret.** It ties uploads to the
  project's asciinema.org account.
  - **No workflow uses it today.** The `demo` workflow calls the shared
    `reusable-demo.yml` from
    [iglootools/common](https://github.com/iglootools/common). It records the
    demo and keeps the cast as an artifact, but never publishes it, because
    GitHub-hosted runners cannot reach asciinema.org.
  - **Uploads go through `mise run demo-upload-latest`** from a developer's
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
  `iglootools repo github-settings -n` checks that its apps are installed.
