# AGENTS.md

nbkp (Nomad Backup) is a backup CLI for sources and destinations that are not
always available: laptops, removable drives, home servers, GitHub, databases,
cloud storage. It runs rsync, git, rclone and other tools as one backup graph.
Python, uv, Typer; mise installs the tools.

## Commands

- `uv run --no-sync iglootools repo checks preflight --quick`: every lint and
  the unit tests, before each commit.
- `uv run --no-sync iglootools repo checks preflight`: every lint, and the tests
  of a pull request that Docker can run, before review and after a change it
  might break. CI runs the others weekly, and
  [some changes need them before review](docs/guidelines/testing.md#run-the-weekly-tests-on-a-branch-that-can-break-them).
- `uv run --no-sync iglootools repo checks fmt` after editing any file.
- `mise deps install` in a new clone or worktree, before any of them.
- `uv run --no-sync iglootools --help` lists the shared commands for the jobs
  every iglootools project has, such as merging a pull request once green or
  adopting a release of common;
  [iglootools-usage.md](https://github.com/iglootools/common/blob/main/guidelines/iglootools-usage.md)
  says what each does.
- An agent has no mise-activated shell, so run `uv run --no-sync <tool>` for a
  tool in the project's environment, and `mise exec -- <tool>` for one mise
  installs
  ([why](https://github.com/iglootools/common/blob/main/guidelines/project-setup/python-tooling.md#invoke-tools-through-uv-run---no-sync-tool-in-mise-tasks-not-bare)).
- `uv run --no-sync iglootools repo checks gen` regenerates every generated file
  and section: the CLI reference, the config tables, the Module Overview, the
  task reference, the tables of contents and the iglootools tasks in mise.toml.

## Guidelines

The shared iglootools guidelines govern every change. Claude Code loads them
through the `iglootools` plugin. Other agents: read `coding/general.md`,
`coding/python.md` and `coding/git.md` before any change, and the guideline
whose trigger matches the files you are changing, using
[iglootools/common's index](https://github.com/iglootools/common/blob/main/guidelines/README.md).
Read [docs/guidelines/README.md](docs/guidelines/README.md) before any change
too: it says which of nbkp's guidelines files holds the rules and the exceptions
of each part of the system.

## Where things are

[CONTRIBUTING.md](CONTRIBUTING.md) indexes every document, from setup to the
domain and the architecture. Read a document when the task reaches it, not up
front.
