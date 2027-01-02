# Preflight Conventions

What preflight must check, and what a change to its checks, or to the config
schema they validate, must update. Read it before running a command, or using an
option, that nbkp did not use on a host before, and before adding a preflight
error or warning kind, or a config field a check validates.

<!-- toc -->
**On this page**

- [Check all that a run needs of a host](#check-all-that-a-run-needs-of-a-host)
- [Update every place a preflight error reaches](#update-every-place-a-preflight-error-reaches)
<!-- tocstop -->

## Check all that a run needs of a host

Whatever part of nbkp needs something of a host, preflight checks it before the
run starts. That holds for a new engine, and as much for a new command, or a new
option of one, in code that exists:

- **Every program,** also one that only a shell script runs. The basic tools of
  a Unix system, listed in `tests/every_host.py`, are taken for granted.
- **The oldest version that has every option nbkp uses.** Find it by running an
  old one, or in the tool's changelog, and compare it with the one on the host.
  When every supported system ships a newer one, say so in the pull request
  instead.
- **What a package only recommends,** such as `polkitd` for Debian's udisks2, is
  named in the fix that preflight prints.
- **Services, permissions and filesystem features** the program depends on, such
  as a running `udisksd` or `zfs allow`.
- **A probe that looks for a file** knows where each documented system puts it.
  Run it in a container of each one, with and without the package.
- **No failure reads as inactive** unless something is only absent or out of
  reach. An inactive sync is skipped, and the run still succeeds.

**Why:** what preflight does not know of fails in the middle of a backup, or
skips it without a word. A missing `udevadm` made nbkp skip the backups of a
local drive without an error, and an old git could sign in with the user's own
password.

**Checked by:** `test-unit`, for the programs of the udisks engine outside its
scripts, of the snapshot engines, and of the scripts of the sync engines.
**Not checked:** judgement.

## Update every place a preflight error reaches

A new `SshEndpointErrorKind`, `SshEndpointWarningKind`, `VolumeErrorKind`,
`SourceEndpointErrorKind`, `DestinationEndpointErrorKind`,
`DestinationEndpointWarningKind` or `SyncErrorKind` member, or a config schema
change a check validates, updates **all** of the following.

**Why:** the fix printers end in a catch-all `case _`, so a member without its
own case renders an empty or generic fix and nothing else fails.

**Checked by:** `test-unit`. **Not checked:** judgement.

- **Troubleshoot output** (`nbkp/preflight/output/remediation/`): add a `case`
  in the per-layer fix printer, with actionable remediation text. Fix printers
  are pure rendering: a fix that needs a probed or generated fact (like the
  discovered cleartext mapper) gets it from `RemediationFacts`, gathered up
  front in `nbkp/preflight/troubleshoot.py`.
- **Seed / demo test data** (`nbkp/preflight/testkit/troubleshoot/`): add a
  `Scenario` with the new error's config entries and statuses to the module for
  its area, and list it in `SCENARIOS`, so `nbkp-demo output` renders it.
  `tests/preflight/test_testkit_coverage.py` fails until every member is
  covered.
- **Inactive-errors sets** (`INACTIVE_*_ERRORS`, defined next to each error enum
  in `nbkp/preflight/status/`: `ssh.py`, `volume.py`, `endpoint.py`, `sync.py`):
  add a new error that is a non-fatal skip, like the missing sentinel of a
  volume, to its layer's set.
- **Errors that stop only the syncs that have them** (`OWN_NEEDS_*`, next to
  these sets): add a new error that says nothing of the rest of the setup, like
  another drive in the place of one.
- **The demo CLI** (`nbkp/demo/`): generate new test data that reflects the
  change.
- **The CLI**: support the new functionality in the commands, and update their
  formatting in the package's `output.py` if necessary.
