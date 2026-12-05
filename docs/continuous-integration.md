# Continuous Integration

The workflows that run on nbkp, and the GitHub settings they and its merges
depend on.

<!-- toc -->
**On this page**

- [Workflows](#workflows)
- [GitHub Config](#github-config)
- [Renovate](#renovate)
<!-- tocstop -->

## Workflows

Each workflow in `.github/workflows/` says what it does in its header, and runs
a `ci-*` task or a shared workflow from
[iglootools/common](https://github.com/iglootools/common). Every one but
`renovate-mise-lock` can also be run by hand with
`gh workflow run <file> --ref <branch>`.

| Workflow | Runs on | What it runs |
|---|---|---|
| `preflight.yml` | every pull request, pushes to `main`, every tag | job `preflight-quick`: `mise run ci-preflight-quick` (every lint and the unit and filesystem tests, after installing graphviz); job `test-docker`: `mise run ci-test-docker`; job `test-e2e`: `mise run ci-test-e2e`; job `build`: `mise run ci-build` (build, then `build-verify`); job `preflight`: passes only when the other four have |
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
merges ([GitHub Config](#github-config)); since it waits on the other four jobs,
they all gate the merge.

## GitHub Config

- **Protect `main` and the release tags with rulesets.** Configured as the
  shared
  [repository conventions](https://github.com/iglootools/common/blob/main/guidelines/project-setup/repository.md#protect-the-default-branch-and-release-tags)
  describe: `main` cannot be deleted or force-pushed, changes go through a pull
  request merged with a merge commit, and the `preflight` check must pass first;
  `v*` tags cannot be deleted or moved, so a published version keeps pointing at
  the commit it was built from.

  ```bash
  gh api --method POST repos/iglootools/nbkp/rulesets --input - <<'JSON'
  {
    "name": "main",
    "target": "branch",
    "enforcement": "active",
    "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
    "rules": [
      { "type": "deletion" },
      { "type": "non_fast_forward" },
      { "type": "pull_request", "parameters": {
          "required_approving_review_count": 0,
          "dismiss_stale_reviews_on_push": false,
          "require_code_owner_review": false,
          "require_last_push_approval": false,
          "required_review_thread_resolution": false,
          "allowed_merge_methods": ["merge"] } },
      { "type": "required_status_checks", "parameters": {
          "strict_required_status_checks_policy": false,
          "do_not_enforce_on_create": false,
          "required_status_checks": [{ "context": "preflight", "integration_id": 15368 }] } }
    ]
  }
  JSON

  gh api --method POST repos/iglootools/nbkp/rulesets --input - <<'JSON'
  {
    "name": "release tags",
    "target": "tag",
    "enforcement": "active",
    "conditions": { "ref_name": { "include": ["refs/tags/v*"], "exclude": [] } },
    "rules": [{ "type": "deletion" }, { "type": "update" }]
  }
  JSON
  ```

  To change an existing ruleset, `PUT` the same payload to
  `repos/iglootools/nbkp/rulesets/<id>` (ids from
  `gh api repos/iglootools/nbkp/rulesets`). Verify what GitHub actually enforces
  — an `active` ruleset with an empty `include` list protects nothing and looks
  enabled all the same:

  ```bash
  gh api repos/iglootools/nbkp/rules/branches/main -q '[.[].type]'
  # expect: ["deletion","non_fast_forward","pull_request","required_status_checks"]
  ```

  `preflight` must keep running on every pull request (no `paths` filter on
  `preflight.yml`), or a pull request it skips can never be merged.

- **Keep the dependency graph on.** Dependabot security updates (below) read it
  to find vulnerable dependencies. GitHub enables it on every public repository
  and offers no switch to turn it off there, so there is nothing to apply while
  the repository stays public; on a private one, enable it under Settings >
  Advanced Security. Verify that GitHub can export it:

    ```bash
    gh api repos/iglootools/nbkp/dependency-graph/sbom -q '.sbom.name'
    # expect: com.github.iglootools/nbkp   (a 404 means the graph is off)
    ```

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

- **Enable Dependabot security updates.** These are *repository settings*, and
  [.github/dependabot.yml](../.github/dependabot.yml) cannot switch them on.
  That file only shapes the resulting PRs and restricts Dependabot to the
  security half (`open-pull-requests-limit: 0`), because Renovate owns routine
  version updates and delays them 14 days. A repo with the file committed and
  these settings off looks configured while watching nothing:

    ```bash
    gh api -X PUT repos/iglootools/nbkp/vulnerability-alerts
    gh api -X PUT repos/iglootools/nbkp/automated-security-fixes
    ```

  Both are required, and they are separate switches: `vulnerability-alerts` is
  what notices a vulnerable dependency, `automated-security-fixes` is what opens
  the fix PR. Alerts alone give a Security tab entry and no PR — the easy state
  to land in by accident, since alerts are the more discoverable of the two.

  Each `PUT` returns `204 No Content` and prints nothing, so verify rather than
  assume:

    ```bash
    gh api repos/iglootools/nbkp/vulnerability-alerts -i | head -1   # expect HTTP/2.0 204
    gh api repos/iglootools/nbkp/automated-security-fixes            # expect "enabled": true
    ```

  A `404` from the first is the disabled state, not a missing endpoint. Undo
  with the same two URLs and `-X DELETE`. Needs admin on the repository; the
  dependency graph is a prerequisite and is on by default for public
  repositories.

## Renovate

- Added the [iglootools](https://github.com/iglootools) org to
  [developer.mend.io](https://developer.mend.io/)
