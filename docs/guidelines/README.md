# Project-Specific Guidelines

What every change to nbkp must respect beyond the shared
[iglootools guidelines](https://github.com/iglootools/common/blob/main/guidelines/README.md):
where the conventions for particular areas live, where nbkp departs from the
shared rules, the rules it adds, and which documents each kind of change
updates. Read it before any change; it overrides the shared guidelines as
[applying-the-guidelines.md › Precedence](https://github.com/iglootools/common/blob/main/guidelines/applying-the-guidelines.md#precedence)
describes.

<!-- toc -->
**On this page**

- [Area conventions](#area-conventions)
- [Exceptions](#exceptions)
  - [Keep the SSH timeout keys in plain seconds](#keep-the-ssh-timeout-keys-in-plain-seconds)
  - [Keep the btrfs test image's Python on the dockerfile manager](#keep-the-btrfs-test-images-python-on-the-dockerfile-manager)
  - [Pin the btrfs test image's uv by tag, held through mise.toml's datasource](#pin-the-btrfs-test-images-uv-by-tag-held-through-misetomls-datasource)
- [Rules](#rules)
  - [Wrap text nbkp did not author in `rich.text.Text`](#wrap-text-nbkp-did-not-author-in-richtexttext)
  - [Mirror a change to `run` or the sync logic in `sh`](#mirror-a-change-to-run-or-the-sync-logic-in-sh)
- [Documentation](#documentation)
<!-- tocstop -->

## Area conventions

Read the linked document in full before changing files under these paths.

| Paths | Conventions |
|-------|-------------|
| `nbkp/cli/`, `nbkp/*/cli/`, `nbkp/cliwiring/`, `nbkp/theme/` — and adding a command or option anywhere | [cli.md](cli.md) — the rules nbkp adds to the shared CLI rules, the helper modules, and the exceptions |
| `tests/`, `nbkp/*/testkit/` | [testing.md](testing.md) — the test suites, what unit tests may call, the deciders, fakes and resources to test with, the patches, the known gaps and the manual checks |

[nbkp/preflight/guidelines.md](../../nbkp/preflight/guidelines.md) holds the
checklist for adding a preflight error, or a config field a check validates.

## Exceptions

### Keep the SSH timeout keys in plain seconds

Overrides
[general.md › Name from the domain's vocabulary, then the surface's conventions](https://github.com/iglootools/common/blob/main/guidelines/coding/general.md#name-from-the-domains-vocabulary-then-the-surfaces-conventions):
`connect-timeout`, `server-alive-interval`, `banner-timeout`, `auth-timeout` and
`channel-timeout` are numbers of seconds, with no unit in the name and no
duration type.

**Why:** they are configuration keys users have written, and they mirror the
OpenSSH and Paramiko option names they map to; the unit is in each field's
description and the config reference.

**Retires when:** a major release accepts durations with a unit (`10s`), keeping
a bare number as seconds.

### Keep the btrfs test image's Python on the dockerfile manager

Overrides
[dependency-automation.md › Give every copy of a pin the same datasource](https://github.com/iglootools/common/blob/main/guidelines/project-setup/dependency-automation.md#give-every-copy-of-a-pin-the-same-datasource):
the Python base image of
`nbkp/remote/testkit/dockerbuild/Dockerfile.btrfs-local-test` copies
`mise.toml`'s `[tools] python` pin, but Renovate tracks it through its
dockerfile manager. The image's uv pin follows the rule.

**Why:** the regex manager the rule calls for cannot refresh a digest, and the
base image is pinned by digest so that a repointed tag cannot change what the
btrfs tests run on. Docker Hub dates its tags, so the 14-day hold still applies;
the two copies only become eligible a few days apart, and the btrfs suite does
not need the same Python patch release as local development.

**Retires when:** Renovate can update a digest-pinned image through the
datasource of its `mise.toml` twin.

### Pin the btrfs test image's uv by tag, held through mise.toml's datasource

Overrides
[containers.md › Pin every image by digest, with its tag in front](https://github.com/iglootools/common/blob/main/guidelines/project-setup/containers.md#pin-every-image-by-digest-with-its-tag-in-front):
`nbkp/remote/testkit/dockerbuild/Dockerfile.btrfs-local-test` copies uv from
`ghcr.io/astral-sh/uv:<version>` by tag alone, with an `image-digest` ignore
comment.

**Why:** the copy follows `mise.toml`'s uv pin through Renovate's regex manager,
which waits out the 14-day hold but cannot refresh a digest, so a digest would
go stale on the next bump and keep pulling the old uv. Moved to the dockerfile
manager, which can, it would skip the hold instead: ghcr.io tags carry no
release date. Only the btrfs test suite runs this image.

**Retires when:** Renovate can refresh a digest through a regex manager, or
dates ghcr.io tags, or the image installs uv from a release it checks against a
checksum.

## Rules

### Wrap text nbkp did not author in `rich.text.Text`

Print text nbkp did not author (an exception message, a command's stderr, a
generated command line, a config path) as `rich.text.Text`, or `Text.assemble`
when part of the line is styled: the `Text` form of
[python.md › Print through Rich, escaping interpolated text exactly once](https://github.com/iglootools/common/blob/main/guidelines/coding/python.md#print-through-rich-escaping-interpolated-text-exactly-once),
not `rich.markup.escape`.

**Why:** most values nbkp prints also feed its JSON output, which must be
markup-free, and `str(text)` yields the plain content for it.

### Mirror a change to `run` or the sync logic in `sh`

A change to the `run` command or to `nbkp/sync/` is mirrored in the script `sh`
generates, or the code says why `sh` drops it.

**Why:** `sh` is the same backup as a standalone script, and a difference nobody
wrote down reads as a bug in one of them.

- A new external tool the sync runs (`stat`, `findmnt`) gets a preflight check,
  as
  [cli.md › Provide preflight checks](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#provide-preflight-checks-and-troubleshooting-commands)
  describes.

## Documentation

| A change to | Updates |
|---|---|
| a command or option | `docs/cli-reference.md` (`mise run clidocs`), `features.md`, `usage.md`, and [cli.md](cli.md) when it adds or retires an exception |
| a config field or the config schema | `docs/config-reference.md` (`mise run configdocs`, then what `build-scripts/configdocs.py` cannot derive from the models), `features.md`, `usage.md` |
| an entity, an invariant, or a rule about ordering, availability or snapshots | `domain.md` |
| a module or the layering | `architecture.md` and the import-linter contracts, as [python.md › Module Boundaries](https://github.com/iglootools/common/blob/main/guidelines/coding/python.md#module-boundaries) describes; `mise run depgraph` |
| a workflow job | its `ci-*` task, as [mise.md › Give each workflow job one `ci-*` task](https://github.com/iglootools/common/blob/main/guidelines/project-setup/mise.md#give-each-workflow-job-one-ci--task) describes |
| a patch in a test | the Patches table in [testing.md](testing.md#patches) |
