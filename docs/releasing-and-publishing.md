# Releasing and Publishing

For maintainers cutting a release: how the version is derived, which workflows
tag, release and publish to PyPI, and how PyPI is configured. The workflows and
the checks a release relies on are in
[Continuous Integration](continuous-integration.md).

The build uses the
[uv-dynamic-versioning](https://github.com/ninoseki/uv-dynamic-versioning)
hatchling plugin to automatically set the version based on git tags. It is
powered by the same [dunamai](https://github.com/mtkennerly/dunamai) library as
the `poetry-dynamic-versioning` plugin used before the move to uv, so version
strings are unchanged: a tagged commit builds as `0.2.1`, and an untagged one as
`0.2.1.post5.dev0+4de5b15`.

Because the version comes from git rather than from `pyproject.toml`, a build
that cannot see the repository history has no version to report.
`[tool.uv-dynamic-versioning] fallback-version` makes that case produce `0.0.0`
instead of failing — which is required, since Renovate builds the project
without git context — so a build from a shallow checkout or an exported archive
succeeds while producing a mis-versioned artifact.
`iglootools repo python build` therefore inspects the metadata of the wheel it
built and fails on `0.0.0`, because PyPI does not allow a version to be
re-uploaded once taken. That is also why the publish workflows check out with
`fetch-depth: 0` and `fetch-tags: true`.

Three workflows release: `release.yml`, started by hand, tags the next version
from the conventional commits and creates the GitHub release; `publish.yml` and
`demo.yml` run when it completes, to upload the package to PyPI and to record
the demo. What each one runs is in
[Continuous Integration](continuous-integration.md#workflows).

<!-- toc -->
**On this page**

- [Release Process](#release-process)
  - [Why the demo is uploaded by hand](#why-the-demo-is-uploaded-by-hand)
- [The image of the demo](#the-image-of-the-demo)
- [PyPI Config](#pypi-config)
<!-- tocstop -->

## Release Process

- Trigger the `release` workflow: `gh workflow run release.yml`. The `release`,
  `publish`, `publish-demo-image` and `demo` workflows take care of the rest —
  tag, GitHub release, PyPI upload, image of the demo, demo recording; see
  [Continuous Integration](continuous-integration.md#workflows) for what each
  one runs.
- When the release went through but the publish did not, re-run it for the
  release's tag: `gh workflow run publish.yml -f tag=<tag>`, or
  `publish-demo-image.yml` for the image.
- When this is a major release, manually:
  - include additional demo scenarios in `demo/demo.sh` (before triggering the
    release, so the recording shows them)
  - once the release is out, run `iglootools repo demo publish`: it uploads the
    cast CI recorded of it to asciinema.org, and points the README's asciicast
    embed at it through a pull request it merges once green. It is
    [a fallback](#why-the-demo-is-uploaded-by-hand)

### Why the demo is uploaded by hand

The `demo` workflow should upload the recording itself. It does not because
GitHub-hosted runners cannot connect to asciinema.org: the connection times out,
while the same address answers from elsewhere.
[#129](https://github.com/iglootools/nbkp/pull/129) has the investigation, which
ruled out DNS and authentication. Each attempt failed the workflow after a
release that had otherwise succeeded, so the upload was turned off.

To check whether this still holds, run this in a step of a temporary workflow,
since it always succeeds from a developer's machine:

```bash
curl -sS -m 20 -o /dev/null -w '%{http_code}\n' https://asciinema.org
```

Once it prints `200`:

1. Add the upload to the `reusable-demo.yml` workflow of
   [iglootools/common](https://github.com/iglootools/common).
2. Remove the manual step from the release process, and this section.

## The image of the demo

`publish-demo-image.yml` publishes `ghcr.io/iglootools/nbkp-demo`, which
[compose.yaml](../demo/compose.yaml) runs, for amd64 and arm64. `latest` follows
the latest release. It logs in with the workflow's own token, so there is no
secret to keep.

The image has to be public, or only people with access to it can run the demo.
GitHub creates an image private and has no API to change that, so it was made
public by hand, once. `public-images` in [pyproject.toml](../pyproject.toml)
lists it, and this fails if it ever stops being public, with the links to the
settings to change:

```bash
uv run --no-sync iglootools repo github-settings apply -n
```

To try a change to the image, build it from your clone with
[docker-bake.hcl](../docker-bake.hcl), and run either demo:

```bash
uv run --no-sync iglootools repo python build
docker buildx bake
demo/image/smoke-test.sh   # both demos, without a shell
docker compose -f demo/compose.yaml run --rm demo
```

Your build takes the name of the published image. To go back to that one, run
`docker compose -f demo/compose.yaml pull`.

## PyPI Config

[PyPI](https://pypi.org/) and [Test PyPI](https://test.pypi.org/) have been
configured to allow the `nbkp` project to be published using OpenID Connect
(OIDC) authentication. Each index trusts a different workflow file — the one
that uploads to it:

| Field | PyPI | Test PyPI |
|---|---|---|
| Owner | `iglootools` | `iglootools` |
| Repository name | `nbkp` | `nbkp` |
| Workflow name | `publish.yml` | `publish-test.yml` |
| Environment name | `pypi` | `testpypi` |

A mismatch in any field is only reported when an upload is attempted, as an
`invalid-publisher` error. Rehearse the publish path on Test PyPI with
`gh workflow run publish-test.yml --ref main` after changing the workflows, the
build backend, or these settings.

Check
[Publishing to PyPI with a Trusted Publisher](https://docs.pypi.org/trusted-publishers/)
for more details on OIDC authentication.
