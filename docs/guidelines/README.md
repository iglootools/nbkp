# Project-Specific Guidelines

What every change to nbkp must respect beyond the shared
[iglootools guidelines](https://github.com/iglootools/common/blob/main/guidelines/README.md):
where the conventions for particular areas live, where nbkp departs from the
shared rules, and the rules it adds. Read it before any change; it overrides the
shared guidelines as
[applying-the-guidelines.md › Precedence](https://github.com/iglootools/common/blob/main/guidelines/applying-the-guidelines.md#precedence)
describes.

<!-- toc -->
**On this page**

- [Area conventions](#area-conventions)
- [Exceptions](#exceptions)
  - [Keep the SSH timeout keys in plain seconds](#keep-the-ssh-timeout-keys-in-plain-seconds)
  - [Keep the btrfs test image's Python on the dockerfile manager](#keep-the-btrfs-test-images-python-on-the-dockerfile-manager)
- [Rules](#rules)
  - [Wrap text nbkp did not author in `rich.text.Text`](#wrap-text-nbkp-did-not-author-in-richtexttext)
  - [Mirror a change to `run` or the sync logic in `sh`](#mirror-a-change-to-run-or-the-sync-logic-in-sh)
<!-- tocstop -->

## Area conventions

Read the linked document in full before changing files under these paths.

| Paths | Conventions |
|-------|-------------|
| `nbkp/cli/`, `nbkp/*/cli/`, `nbkp/cliwiring/`, `nbkp/theme/` — and adding a command or option anywhere | [cli.md](cli.md) — the rules nbkp adds to the shared CLI rules, the helper modules, and the exceptions |
| `nbkp/mountengine/` — and adding a mount engine, or changing the commands one runs | [mount-engines.md](mount-engines.md) — what keeps a run from waiting for somebody, and every place, test and document a new engine updates |
| `nbkp/snapshotengine/` — and adding a snapshot engine, or changing what one needs of a host | [snapshot-engines.md](snapshot-engines.md) — what makes snapshots usable by nbkp, and every place, test and document a new engine updates |
| `nbkp/syncengine/` — and adding a sync engine, or changing what one needs of a host | [sync-engines.md](sync-engines.md) — what a tool may do to a destination, and every place, test and document a new engine updates |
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
`tests/_runtimes/shared/local_volumes_container/Dockerfile` copies `mise.toml`'s
`[tools] python` pin, but Renovate tracks it through its dockerfile manager. The
image's uv pin follows the rule.

**Why:** the regex manager the rule calls for cannot refresh a digest, and the
base image is pinned by digest so that a repointed tag cannot change what the
btrfs tests run on. Docker Hub dates its tags, so the 14-day hold still applies;
the two copies become eligible a few days apart, and the btrfs suite does not
need the same Python patch release as local development.

**Retires when:** Renovate can update a digest-pinned image through the
datasource of its `mise.toml` twin.

## Rules

### Wrap text nbkp did not author in `rich.text.Text`

Print text nbkp did not author (an exception message, a command's stderr, a
generated command line, a config path) as `rich.text.Text`, or `Text.assemble`
when part of the line is styled: the `Text` form of
[python.md › Print through Rich, escaping interpolated text exactly once](https://github.com/iglootools/common/blob/main/guidelines/coding/python.md#print-through-rich-escaping-interpolated-text-exactly-once),
not `rich.markup.escape`.

**Why:** most values nbkp prints also feed its JSON output, which must be
markup-free, and `str(text)` yields the plain content for it.

**Not checked:** judgement.

### Mirror a change to `run` or the sync logic in `sh`

A change to the `run` command or to `nbkp/sync/` is mirrored in the script `sh`
generates, or the code says why `sh` drops it.

**Why:** `sh` is the same backup as a standalone script, so an unexplained
difference reads as a bug in one of them.

**Not checked:** judgement.

- A new external tool the sync runs (`stat`, `findmnt`) gets a preflight check,
  as
  [cli.md › Provide preflight checks](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#provide-preflight-checks-and-troubleshooting-commands)
  describes.
