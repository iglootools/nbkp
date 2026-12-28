# Generated Scripts

What a change to a script that nbkp generates must respect: the one of
`nbkp sh`, those of the commands that end in `-script`, and the ones that nbkp
runs on a host itself. Read it before adding or changing such a script, and
before changing `nbkp/sh/`, `nbkp/sync/` or the `run` command. How the script of
`sh` works is in
[internals.md › Shell Script Generation](../internals.md#shell-script-generation).

## Rules

### Write a script as a template

A script is a Jinja template, `<name>.sh.j2`, in the `templates/` folder of the
package that generates it. [nbkp/shelltemplate.py](../../nbkp/shelltemplate.py)
renders it. No script is put together from strings in Python.

- **The template holds the shell code,** with its conditions and its loops, so
  that it reads like the script it becomes.
- **Python holds the decisions:** which package, which size, which device. It
  hands over values, or a function that returns the options of one command.
- **A comment for whoever runs the script** is a shell comment. One for whoever
  changes the template is a Jinja comment, `<# … #>`.
- **What two scripts share** is a template of its own, for `<% include %>`.
- **A template does not start with `#!`,** but with a Jinja comment:
  `lint-shell` takes a file that does for a shell script.

**Why:** a script is code that somebody reads before running it as root. In
Python it is spread over functions, with its quotes, braces and backslashes
escaped, and nobody sees the whole.

**Not checked:** judgement.

**Exceptions:**

- **A command that nbkp runs on a host,** such as `sh -c` with a few lines to
  probe something, stays next to the Python code that reads its output. It
  becomes a template once it has functions, or shares code with another.
- **The commands of a sync in the script of `sh`** are lists of arguments that
  `run` uses too, so Python formats those.

### Quote each value where the template uses it

A value from the config or from a host goes through the `quote` filter:
`${{ volume.name | quote }}`. A value that is shell code already, such as
`"$partition"` or options that Python put together, does not. The Python code
that makes it quotes what is in it.

**Why:** the renderer cannot tell shell code from a name, so it quotes nothing
by itself. A name with a space or a `$` would then change what the script does.

A missing value is an error when the script is rendered. A missing filter is
not.

**Not checked:** judgement.

### Make a script safe to run again

A script for a person to run can be run again, also on a host where it was
stopped halfway. Its header and the `--help` of its command say so.

- **It leaves alone what is done already,** and says what it did.
- **It writes a file under another name first,** then renames it.
- **It starts from `main`, on its last line,** when it changes something, so
  that a download that was cut short does nothing.

**Why:** the one who runs it has no other way to finish what was interrupted.

**Not checked:** judgement. The integration tests of a script run it twice.

### Mirror a change to `run` or the sync logic in `sh`

A change to the `run` command or to `nbkp/sync/` is mirrored in the script `sh`
generates, or the code says why `sh` drops it.

**Why:** `sh` is the same backup as a standalone script, so an unexplained
difference reads as a bug in one of them.

**Not checked:** judgement.
