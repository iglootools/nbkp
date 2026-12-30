# Project-Specific Guidelines

What every change to nbkp must respect beyond the shared
[iglootools guidelines](https://github.com/iglootools/common/blob/main/guidelines/README.md):
which document holds the rules and the exceptions of each part of the system.
Read it before any change, then the documents of the parts you change. They
override the shared guidelines as
[applying-the-guidelines.md › Precedence](https://github.com/iglootools/common/blob/main/guidelines/applying-the-guidelines.md#precedence)
describes.

## Area conventions

Read the linked document in full before changing files under these paths.

| Paths | Conventions |
|-------|-------------|
| `nbkp/cli/`, `nbkp/*/cli/`, `nbkp/cliwiring/`, `nbkp/theme/` — and adding a command or option anywhere | [cli.md](cli.md) — the rules nbkp adds to the shared CLI rules, how to print text nbkp did not author, the helper modules, and the exceptions |
| `nbkp/config/` | [config.md](config.md) — how the keys of the config file depart from the shared naming |
| `nbkp/preflight/` — and any change that runs a command, or uses an option, that nbkp did not use on a host before | [nbkp/preflight/guidelines.md](../../nbkp/preflight/guidelines.md) — what preflight checks, and every place a new error updates |
| `nbkp/mountengine/` — and adding a mount engine, or changing the commands one runs | [mount-engines.md](mount-engines.md) — what keeps a run from waiting for somebody, and every place, test and document a new engine updates |
| `nbkp/snapshotengine/` — and adding a snapshot engine, or changing what one needs of a host | [snapshot-engines.md](snapshot-engines.md) — what makes snapshots usable by nbkp, and every place, test and document a new engine updates |
| `nbkp/syncengine/` — and adding a sync engine, or changing what one needs of a host | [sync-engines.md](sync-engines.md) — what a tool may do to a destination, and every place, test and document a new engine updates |
| `nbkp/sh/`, `nbkp/sync/` — and changing what `run` does | [generated-script.md](generated-script.md) — keeping the script `sh` generates the same backup as `run` |
| `nbkp/shelltemplate.py`, `nbkp/**/templates/` — and adding or changing a script that nbkp generates | [generated-script.md](generated-script.md) — why a script is a template, what Python does for it, quoting, and running it again |
| `tests/`, `nbkp/*/testkit/` — and before review of a change to a drive's mounting, its scripts, a snapshot engine or a test runtime | [testing.md](testing.md) — the test suites, [which weekly tests to run on the branch](testing.md#run-the-weekly-tests-on-a-branch-that-can-break-them), what unit tests may call, the deciders, fakes and resources to test with, the exceptions, the patches, the known gaps and the manual checks |

A rule about one part of the system goes in the document of that part, not here.
