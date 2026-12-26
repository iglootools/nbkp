# Generated Script

What a change to a backup run must do for the script that `nbkp sh` generates.
Read it before changing `nbkp/sh/`, `nbkp/sync/` or the `run` command. How the
script works is in
[internals.md › Shell Script Generation](../internals.md#shell-script-generation).

## Rules

### Mirror a change to `run` or the sync logic in `sh`

A change to the `run` command or to `nbkp/sync/` is mirrored in the script `sh`
generates, or the code says why `sh` drops it.

**Why:** `sh` is the same backup as a standalone script, so an unexplained
difference reads as a bug in one of them.

**Not checked:** judgement.
