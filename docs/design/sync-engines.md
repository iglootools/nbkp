# Sync Engines: Design Proposal

For whoever decides how nbkp backs up GitHub, git repositories, databases and
cloud storage. It proposes that a sync can use an engine other than rsync, says
what that changes in nbkp, and ends with the order of the work. Nothing here is
implemented.

It builds on the vocabulary of [Domain](../domain.md) and the runtime described
in [Internals](../internals.md). If the design is accepted, its content moves
into those documents and an architecture decision record, and this file goes.

<!-- toc -->
**On this page**

- [Proposal in short](#proposal-in-short)
- [Why engines rather than hooks](#why-engines-rather-than-hooks)
- [Model](#model)
  - [Service](#service)
  - [Engine rules](#engine-rules)
  - [Snapshots](#snapshots)
- [What an engine provides](#what-an-engine-provides)
  - [Running on a remote host](#running-on-a-remote-host)
  - [Where the code goes](#where-the-code-goes)
- [Engines](#engines)
  - [`github` and `git`](#github-and-git)
  - [`rclone`](#rclone)
  - [`database`](#database)
  - [`command`](#command)
- [Secrets](#secrets)
  - [Secrets on remote hosts](#secrets-on-remote-hosts)
- [Plan](#plan)
<!-- tocstop -->

## Proposal in short

1. A sync gets a `type`: the **engine** that moves the data. `rsync` is the
   default, so existing configs keep working.
2. An engine can work between two sync endpoints, as rsync does, or between one
   sync endpoint and an outside **service**: an *import* writes the endpoint, an
   *export* reads it.
3. Built-in engines: `rsync`, `github`, `git`, `rclone`, `database`, and
   `command` for whatever has no engine.
4. Each engine brings its config, health checks, availability check, commands
   and generated tool config. It runs on a remote volume when the transfer comes
   down to commands **and** preflight finds those commands on that host. An
   engine that moves the data in Python is limited to local volumes.
5. A tool that stores credentials securely keeps doing so: nbkp stores only the
   password that opens its store. Other secrets come from the credential
   provider, the OS keyring by default, and reach a tool in the least exposed
   way it accepts.

```yaml
services:
  github-sami:
    type: github
    credential-id: github-token
  backblaze:
    type: rclone
    remote: b2                          # set up with `rclone config`
    credential-id: rclone-config        # the password of rclone's config file
  app-db:
    type: postgresql
    host: localhost
    user: app
    credential-id: app-db

syncs:
  github-repos:                 # import, straight into a snapshot destination
    type: github
    service: github-sami
    owners: [iglootools]
    exclude: ["*-archive"]
    destination: github-mirrors
  photos-offsite:               # export
    type: rclone
    source: photos-backup
    service: backblaze
    path: my-bucket/photos
  app-dump:
    type: database
    service: app-db
    databases: [app]
    destination: db-dumps
```

## Why engines rather than hooks

The first version of this proposal ran hooks before and after an endpoint's
syncs. Every hook considered moves data from one place to another, which is what
a sync already is. As syncs, they get existing rules instead of new ones:

| Question | Answer with engines |
|---|---|
| Can a hook write an endpoint that a sync also writes? | No: a sync endpoint has one writer, whatever the engine |
| When does it run, if several syncs share the endpoint? | Once, in dependency order |
| What if it fails? | Its downstream syncs are cancelled |
| What if GitHub is out of reach? | The sync is inactive, like one whose drive is unplugged |
| Can a laptop copy to the cloud with no drive plugged in? | Yes, it is a sync of its own |
| Can it be selected, disabled, reported? | Yes, as any sync |

An export has no downstream, so its failure cancels nothing. Exports run after
every other sync, so that a slow upload does not hold up a local copy.

**One consequence to know:** when GitHub is unreachable, syncs reading the
mirrors are cancelled too, although the mirrors are still good. That is today's
rule for any inactive upstream.

## Model

### Service

*Something outside nbkp's volumes that holds data*: a GitHub account, a cloud
bucket, a database server. It is a section of its own for the reason volumes
are: the address and credential are stated once, however many syncs use them.

### Engine rules

| Engine | Source | Destination | Runs on remote volumes |
|---|---|---|---|
| `rsync` | endpoint | endpoint | yes |
| `github` | service | endpoint | yes, if [allowed](#secrets-on-remote-hosts) |
| `git` | list of URLs, or an endpoint holding repositories | endpoint | yes; both endpoints on the same host |
| `rclone` | endpoint or service | the other one | yes, if allowed |
| `database` | service, or an SQLite file in an endpoint | endpoint | yes, if allowed |
| `command` | endpoint, optional | endpoint, optional; at least one of the two | yes |

Sentinels work as today for each endpoint a sync has. A sync with one endpoint
needs only that endpoint's sentinel and its volume's.

### Snapshots

- **btrfs destinations work with every engine.** `staging/` persists between
  runs, so an import is incremental, and a snapshot is taken only on success. A
  failed import never becomes `latest`.
- **Hard-link destinations work with every engine except `rclone` imports and
  `command`** ([why](#why-hard-link-destinations-exclude-two-engines)). Those
  two import into a btrfs or plain endpoint.
- **Exports read `latest`**, resolved to the real directory, because rclone
  ignores symlinks by default.

#### Why hard-link destinations exclude two engines

In a hard-link snapshot, an unchanged file is not copied: the new snapshot and
the old ones share one file on disk. That is safe only if a tool that changes
the file **replaces** it. A tool that edits it **in place** changes every older
snapshot too, silently.

| Engine | Why it is safe, or not |
|---|---|
| `rsync` | writes a new file, then renames it over the old name |
| `database` | writes a whole new dump each time and shares nothing |
| `git`, `github` | the new snapshot starts as a local mirror clone of the previous one. Git hard-links its object files, never edits their content, and copies the rest. A trial with a force-push, a deleted branch and a `git gc` left the older mirror unchanged |
| `rclone` import | replaces changed files, but can update the modification time of an unchanged one in place, which would alter older snapshots |
| `command` | nbkp cannot know what the command does |

To keep hard-link snapshots of an `rclone` or `command` import, import into a
plain endpoint, then rsync that into the hard-link one. It costs one more full
copy of the data. btrfs has no such limit, since its snapshots are read-only.

## What an engine provides

| Part | Purpose |
|---|---|
| Config model | validates its fields when the config is loaded |
| Health checks | the tool exists on the host that runs it, at a sufficient version |
| Availability check | the service answers |
| Discovery | read-only listing whose result the plan needs, such as an account's repositories |
| Plan | the steps, as commands naming the credentials they need |
| Result reading | exit codes and statistics, turned into nbkp's outcomes |

Discovery is separate because `github` cannot know what to clone before listing.
It is read-only, so `run --dry-run` runs it and shows the real plan. It always
runs on the orchestrator, so it can use Python even when the transfer runs
elsewhere.

An availability check has to tell two failures apart, or a dead token would be
skipped quietly for months under the default strictness:

- **No answer** (no network, DNS failure, timeout): *inactive*, expected.
- **Refused** (expired token, wrong password, missing bucket): *broken*, always
  reported and fatal.

### Running on a remote host

Two conditions, checked at different times:

1. **The engine can transfer through commands.** This is known from the code, so
   a config that puts another engine on a remote volume is rejected when loaded.
2. **The host has what those commands need.** Only a probe can tell, so
   preflight checks, in this order and stopping at the first failure:

| Check, run on the host | When it fails |
|---|---|
| The host answers and the sentinels are there | inactive, as today |
| Each tool is on the `PATH`, at a sufficient version | broken, with the install command in `preflight troubleshoot` |
| The service answers from that host | inactive, or broken when it refuses access |

A missing tool is a health failure, not unavailability: it will not fix itself,
and treating it as inactive would skip the sync silently. A missing rsync is
already handled this way. It blocks only the syncs that need the tool: the
others run, and the run fails at the end (#472). nbkp does not fall back to
running the engine on the orchestrator, which would send the data and the secret
down another path than the config describes.

Remote commands stream their output and can be stopped after `timeout`. Ending
`ssh` does not end the command it started, which could then keep a drive busy at
unmount. A trial confirmed it for rsync, and settled the way to stop one: the
command runs under a small `sh` wrapper that ends it when its standard input
ends. nbkp closes that input and waits for `ssh` to confirm. An engine running a
pipeline still has to make sure that all of its processes stop.

### Where the code goes

Each engine is a package of its own under `nbkp/syncengine/`:

```text
nbkp/syncengine/
  process.py     running a command, streaming its output, stopping it
  paths.py       where an engine reads a source that has snapshots
  rsync/  command/  git/  github/  rclone/  database/
```

import-linter contracts keep the packages ready to be split into separate
distributions, so that decision can wait until their real dependencies show:

- **Engines do not import each other**, except `github`, which mirrors with
  `git`. What several engines need goes beside them, in `syncengine/`.
- **An engine's third-party package is imported by that engine alone**, such as
  PyGithub by `syncengine.github`, and comes with an optional extra of the same
  name. Only `github` needs one. The others drive command-line tools.
- **`syncengine/` sits below `preflight/` and `sync/`**, which run an engine's
  checks and its transfer. An engine knows neither of them.

**What still ties them together** is the config. Engines are a closed set there,
like the two volume types, so that validation and the generated config reference
keep working. Each engine's models get a module of their own in
`config/protocol/`. Shipping an engine separately would also need a way for the
config to find its models, which is the part to design if it comes to that.

`nbkp sh` cannot read the keyring, which is why it already leaves out mounts. It
refuses a config with a sync it cannot compile and names it, unless told to
leave such syncs out. At first it compiles `rsync`, and `command` without
credentials.

## Engines

### `github` and `git`

`git` takes a list of URLs, or finds the repositories below a source endpoint
and mirrors each. The second form leaves out uncommitted work and stashes: rsync
the directory if those matter.

`github` has two parts:

1. **Listing runs on the orchestrator, in Python**, with
   [PyGithub](https://github.com/PyGithub/PyGithub). It reads an account's
   repositories page by page and applies the filters. `gh` is not needed
   anywhere, and the token used for listing stays on the orchestrator.
2. **Mirroring uses `git`** on the host that holds the volume, with the same
   code as the `git` engine. A remote host needs only `git`. It needs the token
   for private repositories alone, and then `allow-remote: true`.

PyGithub comes with an optional extra, `nbkp[github]`, as `keyring` does. When
it is missing, preflight reports the sync as broken and gives the install
command. It retries failed requests 10 times by default, so nbkp sets a low
limit for the availability check: being offline must be found quickly.

- **A repository missing from the listing is kept and reported, never deleted.**
  A token that lost a scope sees fewer repositories. Deleting the others would
  spread the loss to every backup.
- **A mirror overwrites its refs,** so a force-push upstream discards history.
  The documentation recommends a btrfs destination.
- Wikis and LFS files are options. Issues and pull request discussions are out
  of scope.

### `rclone`

- **rclone keeps the credentials.** It has a config file that it can encrypt as
  a whole, and `rclone config` already guides the user through each provider,
  OAuth sign-ins included. A service names a remote in that file. nbkp stores
  only the file's password in the keyring, and passes it in
  `RCLONE_CONFIG_PASS`.
- **Nothing about a provider goes into nbkp's config**: no backend, account or
  key. Rebuilding those would repeat rclone's work, and could not support Google
  Drive, Dropbox or OneDrive, whose refreshed tokens rclone writes back to its
  file.
- **Preflight runs `rclone config encryption check`,** which fails on a file
  that is not encrypted or that the password does not open. The fix it shows is
  `rclone config encryption set`. It also reports a remote the file does not
  have. rclone never prompts (`--ask-password=false`), so a missing password
  fails at once.
- **On a remote host,** rclone uses that host's own config file.
- It always excludes `.nbkp-*`. `rclone sync` deletes what the other side lacks,
  so an import would otherwise delete `.nbkp-dst`, and the next run would
  **skip the sync silently**.

### `database`

nbkp runs each database's own dump tool:

| Service type | Tool | Notes |
|---|---|---|
| `postgresql` | `pg_dump -Fc` for each database, `pg_dumpall --globals-only` for roles | `pg_dump` refuses a server newer than itself, so a health check compares the versions |
| `mysql` | `mysqldump --single-transaction` | consistent for InnoDB tables only; others are reported as a warning |
| `mariadb` | `mariadb-dump --single-transaction` | the same; MariaDB is dropping the `mysqldump` name |
| SQLite, a file in a source endpoint | `sqlite3 .backup` | no service or credential |

The dump is written under a temporary name and renamed on success, so a failure
never replaces a good dump. MongoDB, Redis and others can be added the same way;
until then, `command` covers them.

#### Why not a tool that covers every database

- **[GoBackup](https://github.com/gobackup/gobackup)** is the closest: one
  binary, one-shot runs, actively maintained, about ten databases. Read at
  commit `62b7486`, it puts the MySQL and MariaDB passwords on the command line,
  which this design rules out, and does not ask `mysqldump` for a consistent
  dump unless told to. It still needs `pg_dump` and `mysqldump` installed. It
  would save nbkp one command line per database, and add a tool to install.
- **Databasus** and **Portabase** are servers with a web interface. Portabase's
  agent cannot run without its server.
- **Onedump** covers MySQL and PostgreSQL only.

GoBackup remains a good choice behind the `command` engine for a database nbkp
does not support.

### `command`

The fallback. nbkp cannot know what the command needs, so the config says:

```yaml
  calendar:
    type: command
    destination: calendar
    command: ["vdirsyncer", "sync"]
    requires: [git]                              # besides vdirsyncer itself
    available-when: ["nc", "-z", "dav.example.com", "443"]
    credentials: { DAV_PASSWORD: dav-password }  # variable: credential-id
```

Commands are argument lists run without a shell, and `{source}` and
`{destination}` are replaced by paths. nbkp checks the sentinels again
afterwards, and fails the sync when one is gone.

A dry run shows the command and does not run it, since nbkp cannot tell what it
would change. A tool that can preview its own work says how in `dry-run-args`,
which the dry run appends to the command and runs.

## Secrets

**nbkp does not repeat what a tool already does well.** It adds what is missing:
ease of use, or security.

- **The tool encrypts its credentials** (`rclone`): they stay there, and nbkp
  stores only the password that opens them.
- **The tool reads a secure store by itself** (`git`, with a credential helper
  such as the macOS keychain's, or an SSH agent): nothing to configure in nbkp.
  A `credential-id` is for those who have no such helper.
- **The tool keeps passwords in clear text** (`~/.pgpass`, `~/.my.cnf`): nbkp
  stores the secret and hands it over for one command. MySQL's `.mylogin.cnf` is
  in this group, since it only obscures the password.

For the secrets nbkp stores, engines use the credential provider LUKS
passphrases use: keyring, environment, command or prompt. All but prompted ones
are fetched before the run starts, for the reason
[passphrases are](../internals.md#why-prefetch-every-passphrase).

nbkp hands a secret to a tool in the first way the tool supports:

1. **Standard input.**
2. **An environment variable of that one process.** The same user and root can
   read it while the process runs.
3. **A temporary file**, when the tool offers nothing safer. PostgreSQL's
   documentation advises against `PGPASSWORD` and for a password file.

| Tool | How |
|---|---|
| PyGithub | in memory, in nbkp's own process |
| `git` | a credential helper set for that command, reading an environment variable; never in the URL, which git saves in the clone |
| `rclone` | `RCLONE_CONFIG_PASS`, the password of its config file |
| `pg_dump` | temporary file through `PGPASSFILE` |
| `mysqldump`, `mariadb-dump` | temporary file through `--defaults-extra-file` |

**Never on a command line**, which other users can see. Plans, dry runs and logs
show the credential's id, and known secret values are masked in captured output.

**Temporary files:**

- Created with mode `0600` in a new `0700` directory, under `$XDG_RUNTIME_DIR`
  where there is one, since it is normally kept in memory. Elsewhere, such as on
  macOS, the user's own temporary directory.
- Deleted as soon as the command ends, whether or not it succeeded.
- A killed nbkp cannot clean up, so each run first deletes what an earlier one
  left. The run lock guarantees that no other run is using it.
- Not overwritten before deletion: on SSDs and copy-on-write filesystems that
  does not erase the data. Disk encryption is the protection there.

### Secrets on remote hosts

A LUKS passphrase is already sent to the host for the unlock. A GitHub token or
a cloud key is worse to lose: it gives access to things that are not on that
host.

So **a service's secret is never sent to a remote host** unless the service says
`allow-remote: true`. Without it, a config with a sync that would need the
secret on a remote host is rejected when loaded. The import then goes to a local
volume, and rsync carries it to the server. The documentation recommends
read-only tokens limited to what is backed up.

## Plan

`source` and `destination` are assumed in about 25 modules, so the change starts
with a refactoring:

1. Move rsync into `syncengine/rsync/`, with no change in behaviour (#469).
2. Stop a remote command when a run is interrupted, for rsync first (#470).
3. Free results and errors from rsync, and let a missing tool block only the
   syncs that need it (#472). Then allow syncs with one endpoint, and add
   `command`, the smallest engine that exercises the whole path (#473).
4. Skip a sync whose service does not answer (#475), and hand credentials to
   engines (#476).
5. Add `git` and `github`, `rclone`, and `database`, in any order. `services`
   comes with the first of them that needs it.
6. Reframe the user-facing documentation, starting with the README and its
   feature list. nbkp stops being an rsync tool and becomes one that runs
   several tools as a single graph of dependent steps (a DAG), each when its
   drives and services are there. That changes the vision, so the framing
   deserves its own round of drafts rather than being settled along the way.
   Until then, each engine's pull request documents only its own use.

Each step is one pull request or a short stack, and nbkp can be released after
any of them.
