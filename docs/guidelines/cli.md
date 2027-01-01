# CLI Conventions

What nbkp's commands and options must respect beyond the shared
[cli.md](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md)
rules, and the exceptions to them. Read it before changing `nbkp/cli/`, any
`nbkp/*/cli/`, `nbkp/cliwiring/` or `nbkp/theme/`, and before adding a command
or an option anywhere. The Typer layout and names are
[python.md › Naming](https://github.com/iglootools/common/blob/main/guidelines/coding/python.md#naming)'s.

<!-- toc -->
**On this page**

- [Options](#options)
  - [Give every command JSON output](#give-every-command-json-output)
  - [End the name of a command that writes a script in `-script`](#end-the-name-of-a-command-that-writes-a-script-in--script)
  - [Accept a config file on every command](#accept-a-config-file-on-every-command)
  - [Label a dry run through `nbkp/theme/dryrun.py`](#label-a-dry-run-through-nbkpthemedryrunpy)
  - [Keep a shared option in the options module of the widest app that shares it](#keep-a-shared-option-in-the-options-module-of-the-widest-app-that-shares-it)
- [Output](#output)
  - [Wrap text nbkp did not author in `rich.text.Text`](#wrap-text-nbkp-did-not-author-in-richtexttext)
- [Commands that are exceptions](#commands-that-are-exceptions)
  - [Exception — `demo` and `chaos` take neither `--output` nor `--config`](#exception--demo-and-chaos-take-neither---output-nor---config)
<!-- tocstop -->

## Options

### Give every command JSON output

Every command takes the `-o/--output human|json` that
[cli.md › Select the output format with `-o/--output`, and write a file with `-f/--file`](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#select-the-output-format-with--o--output-and-write-a-file-with--f--file)
describes, not only the commands that print a report.

**Why:** a script parses any command's result without scraping the human report.

**Not checked:** not written yet.

#### Exception — `sh` writes its script with `-o/--output-file`

Overrides
[cli.md › Select the output format with `-o/--output`, and write a file with `-f/--file`](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#select-the-output-format-with--o--output-and-write-a-file-with--f--file):
`sh` has no JSON mode, and its `-o` is `--output-file`, where to write the
script, rather than the format selector or `-f/--file`.

**Why:** its output is a bash script, not a report. Renaming the flag would
break existing invocations and cron entries.

**Retires when:** nbkp's next major release moves the script path to
`-f/--file`, leaving `-o/--output` to select a format if `sh` gains a structured
report (such as the list of generated syncs).

#### Exception — the commands that hand their output to another program

`credentials get`, `services env` and `services exec` have no `-o/--output`.

**Why:** their output already has the one form that its reader takes: a secret
for a tool, lines for a shell to evaluate, or the output of the command that
`exec` runs.

**Retires when:** a script needs the variables of a service as data, which would
give `services env` a `json` format.

#### Exception — `credentials get` prints a secret

Overrides
[security.md › Keep secrets out of logs, output and history](https://github.com/iglootools/common/blob/main/guidelines/cross-cutting-concerns/security.md#keep-secrets-out-of-logs-output-and-history):
`credentials get` writes a secret to standard output.

**Why:** rclone takes the password of its configuration from the output of a
command, which keeps it out of the terminal's environment. The command refuses
to print to a terminal, and no other command prints a secret.

**Retires when:** never: tools read a secret from a command in this way only.

### End the name of a command that writes a script in `-script`

A command whose result is a script that nbkp does not run, mostly as it takes
root, has a name that ends in `-script`. It prints the script, and its options
say where else to put it: `--copy`, `--clipboard`, or for a host that nbkp may
not reach, `--upload`. `emit_scripts` in `nbkp/cliwiring/scripts.py` does this.

The script is safe to run again, also after it was stopped, and the help of the
command says so.

`sh` keeps its name: its script does what `run` does, and is no part of a setup.

**Why:** the name says that running the command changes nothing yet. A script
can be stopped by a full disk or a lost connection, and running it again is what
anybody then tries first.

**Not checked:** not written yet.

### Accept a config file on every command

Every command takes `--config`.

**Why:** a user keeps more than one configuration, and a test points a command
at its own.

**Not checked:** not written yet.

### Label a dry run through `nbkp/theme/dryrun.py`

Every command that changes data or runs long takes the `--dry-run`/`-n` that
[cli.md › Offer `--dry-run` on every command that changes data or runs long](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#offer---dry-run-on-every-command-that-changes-data-or-runs-long)
describes, and prints its `[dry-run]` label through `dry_run_labeled` and
`dry_run_table_title` in `nbkp/theme/dryrun.py`. They build the label as
`rich.text.Text`, as
[Wrap text nbkp did not author in `rich.text.Text`](#wrap-text-nbkp-did-not-author-in-richtexttext)
explains.

**Why:** `Text` keeps the label apart from the user text beside it, which Rich
would otherwise parse as markup.

**Not checked:** not written yet.

- `snapshots prune` shows the shared form of a dry run whose JSON is a list.

#### Exception — the label in the script `sh` generates

Overrides
[cli.md › Offer `--dry-run` on every command that changes data or runs long](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#offer---dry-run-on-every-command-that-changes-data-or-runs-long):
the generated script's log lines in a dry run start with `[nbkp] [dry-run]`, not
with the label.

**Why:** the `[nbkp]` prefix tells the script's lines apart from rsync's on the
same stderr, and a log filter or cron mail rule may match on it.

**Retires when:** the script drops its `[nbkp]` prefix.

### Keep a shared option in the options module of the widest app that shares it

An option several commands share, as
[cli.md › Declare an option several commands share once](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#declare-an-option-several-commands-share-once-with-the-same-flags-everywhere)
asks, is in `cliwiring/options.py`, or in the sub-app's `cli/options.py` when
only that sub-app shares it.

**Why:** an option only one sub-app uses then stays inside it.

**Not checked:** judgement.

#### Exception — options whose help is per command

Overrides
[cli.md › Declare an option several commands share once, with the same flags everywhere](https://github.com/iglootools/common/blob/main/guidelines/coding/cli.md#declare-an-option-several-commands-share-once-with-the-same-flags-everywhere):
`--strictness` in `run` (`preflight check` and `preflight troubleshoot` share
one `STRICTNESS_OPTION`, and `snapshots show` and `snapshots prune` another),
and the long-only `--dry-run` of `disks mount` and `disks umount` and the one of
`demo seed`, are written inline in each command rather than as a shared
`<NAME>_OPTION` constant.

**Why:** each help text says what that command does at each strictness level, or
what a dry run skips there, and one constant would carry one wording for all of
them.

**Retires when:** for a flag, once its commands behave alike; for every flag, if
Typer lets a shared option take per-command help.

## Output

### Wrap text nbkp did not author in `rich.text.Text`

Print text nbkp did not author (an exception message, a command's stderr, a
generated command line, a config path) as `rich.text.Text`, or `Text.assemble`
when part of the line is styled: the `Text` form of
[python.md › Print through Rich, escaping interpolated text exactly once](https://github.com/iglootools/common/blob/main/guidelines/coding/python.md#print-through-rich-escaping-interpolated-text-exactly-once),
not `rich.markup.escape`.

**Why:** most values nbkp prints also feed its JSON output, which must be
markup-free, and `str(text)` yields the plain content for it.

**Not checked:** judgement.

## Commands that are exceptions

### Exception — `demo` and `chaos` take neither `--output` nor `--config`

Overrides [Give every command JSON output](#give-every-command-json-output) and
[Accept a config file on every command](#accept-a-config-file-on-every-command):
`demo seed`, `demo output` and every `chaos` command take neither option.

**Why:** they are manual-QA helpers, not backup commands. `seed` *writes* a
config (to `<base-dir>`) rather than reading one, and `output` renders the human
formatters with built-in fake data. `seed`'s report is for the person running
the demo: the one scripted caller, `demo/demo.sh`, already knows where the
config lands, because it passes `--base-dir`. `chaos` makes its own drives and
config, always in the same place, so that it can never reach a real one, and its
tests call the faults themselves.

**Retires when:** a script or workflow has to read what `seed` created, by
giving `seed` `--output json` (the base directory, config path and container
ports); or `demo` leaves the user-facing `nbkp` app for a development-only entry
point, where these rules no longer apply.
