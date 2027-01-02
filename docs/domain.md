# Domain

The ideas nbkp is built on: what problem it models, the entities in a config and
how they relate, and the rules that decide whether, in what order, and with what
outcome each backup runs. Read this to reason about a setup — or about a change
to the code — at the level of *volumes and syncs* rather than YAML fields or
shell commands.

For every config field, see the
[Configuration Reference](./config-reference.md). For how the rules below are
carried out at runtime, see [Internals](./internals.md). For how the code is
organized, see [Architecture](./architecture.md).

<!-- toc -->
**On this page**

- [The Problem Space](#the-problem-space)
- [The Model at a Glance](#the-model-at-a-glance)
- [Entities](#entities)
  - [SSH Endpoint](#ssh-endpoint)
  - [Volume](#volume)
  - [Sync Endpoint](#sync-endpoint)
  - [Service](#service)
  - [Sync](#sync)
- [The Backup Graph](#the-backup-graph)
- [Availability](#availability)
  - [Sentinels: Presence Is Proven](#sentinels-presence-is-proven)
  - [Network Context: Choosing a Route](#network-context-choosing-a-route)
  - [Mount-managed Volumes](#mount-managed-volumes)
- [Encryption](#encryption)
- [Snapshots](#snapshots)
  - [In-Place Snapshots](#in-place-snapshots)
- [A Run](#a-run)
  - [Inactive vs Broken](#inactive-vs-broken)
  - [Sync Outcomes](#sync-outcomes)
- [Beyond `run`](#beyond-run)
- [Glossary](#glossary)
  - [Abbreviations in the code](#abbreviations-in-the-code)
<!-- tocstop -->

## The Problem Space

nbkp backs up data in setups where **nothing is always available**: a laptop
that moves between networks, removable drives that are plugged in some days and
not others, a home server reachable on the LAN at home and only through a public
hostname on the road, a service that answers only when there is a network. A
backup runs *when its pieces happen to be present*, and is skipped — safely and
quietly — when they are not.

Three consequences shape the whole domain:

- **Presence must be proven, not assumed.** A missing drive's mountpoint is just
  an empty directory; writing a backup there would fill the wrong disk and leave
  the real one stale. nbkp therefore treats every location as absent until
  marker files prove otherwise (see [Sentinels](#sentinels-presence-is-proven)).
- **"Skipped" is a normal outcome, not a failure.** A drive that is not plugged
  in is the expected state most of the time. The domain distinguishes *inactive*
  (not ready, try again later) from *broken* (needs fixing) — see
  [Inactive vs Broken](#inactive-vs-broken).
- **One machine is in charge.** A single **orchestrator** — typically the laptop
  — runs nbkp, holds the SSH keys and drive passphrases, and initiates every
  transfer. Servers only need the standard tools their syncs use (`rsync`,
  optionally `btrfs`, `udisks2`, `git` and so on). nbkp stores no credentials on
  them. Data can still flow server-side (see [Direction](#direction)), but
  control always starts at the orchestrator. Why multi-server topologies are out
  of scope: [README → Non-Goals](../README.md#non-goals).

Backups are **plain files**, written by the tool made for each kind of data:
rsync for files, git for repositories, rclone for cloud storage, a database's
own tools for its dumps. nbkp has no storage format of its own to decode. The
one exception is a restic or Borg repository, which only that tool reads, as its
content is encrypted.

## The Model at a Glance

A config declares five kinds of entities, each defined once under a slug and
referenced by slug elsewhere. It is two YAML files, one for the disks and the
hosts, one for the syncs, and each can be split into several
([Configuration Reference](./config-reference.md)):

```mermaid
graph LR
    sync["Sync<br/><i>one-way transfer</i>"]
    se["Sync endpoint<br/><i>(volume, subdir)<br/>+ snapshot mode</i>"]
    vol["Volume<br/><i>local or remote<br/>filesystem location</i>"]
    svc["Service<br/><i>data outside<br/>the volumes</i>"]
    ssh["SSH endpoint<br/><i>how to reach a host</i>"]

    sync -- "source (0..1)" --> se
    sync -- "destination (0..1)" --> se
    sync -- "service (0..1)" --> svc
    se -- "volume (1)" --> vol
    vol -- "remote only: 1..n candidates" --> ssh
    ssh -- "extends / proxy-jump" --> ssh
```

Reading the arrows bottom-up: an **SSH endpoint** says how to reach a host; a
**volume** is a filesystem location, local or on a host reached through SSH
endpoints; a **sync endpoint** is a specific directory inside a volume, with an
optional snapshot policy; a **service** holds data outside the volumes, such as
a GitHub account; a **sync** copies from one sync endpoint to another, or
between one and a service.

The layering exists so that each fact is stated once. A host's connection
details are shared by all its volumes; a drive is declared once however many
directories on it are backed up; a directory's snapshot policy is attached to
the directory itself rather than repeated in every sync that touches it.

## Entities

### SSH Endpoint

*How the orchestrator reaches a remote host*: hostname, port, user, key,
connection options, and optionally a chain of bastion hosts (`proxy-jump`).
Endpoints can `extends` one another to share settings — e.g. a `nas-wan`
endpoint that is `nas-lan` with a different hostname. Unset fields fall back to
`~/.ssh/config`, so a config can stay minimal for hosts already set up there.

An endpoint describes a *route*, not a machine. The same server typically has
several — one per network context — each tagged with a **location** (`home`,
`travel`, …). That tag is what makes
[network context](#network-context-choosing-a-route) work.

### Volume

*A named filesystem location* — the unit whose presence is checked.

- A **local volume** is a path on the orchestrator.
- A **remote volume** is a path on a host, with one primary SSH endpoint and
  optionally several candidate endpoints to choose from at runtime.

A volume typically corresponds to a drive or a well-known data root
(`/mnt/usb-backup`, `~/`, `/srv/data` on the NAS). It carries no role: whether
it acts as a source or a destination is decided entirely by the syncs that
reference it, so the same drive can hold originals that get backed up *and*
receive backups of other data (a **dual-role** volume).

A volume can also be **mount-managed**: it declares which drive or disk image
holds it (and, when that is encrypted, a passphrase id), and nbkp unlocks and
mounts it before a run and unmounts and locks it afterwards. See
[Mount-managed Volumes](#mount-managed-volumes).

### Sync Endpoint

*A specific directory inside a volume*: a `(volume, subdir)` pair plus an
optional **snapshot mode** (`btrfs`, `zfs`, `reflink` or `hard-link`).

Sync endpoints are the nodes of the backup graph. Two invariants keep that graph
unambiguous:

- **One endpoint per location.** No two sync endpoints may point at the same
  `(volume, subdir)`, nor may one be nested inside another on the same volume.
  Otherwise two endpoints could disagree about the snapshot layout of one
  directory, and nbkp could not tell that a sync writing into one feeds a sync
  reading from the other. The check works only within a volume: two volumes
  whose paths overlap are not detected, so keep volumes disjoint.

- **Snapshot mode belongs to the location.** It describes how the directory is
  laid out on disk, so it is configured on the endpoint. Its meaning depends on
  the role:
  - As a destination, it means "take a snapshot after each successful sync".
  - As a source, it means "read from the latest snapshot, not from the live
    directory".

  A folder that people or programs work in has no snapshot mode. It can have
  [in-place snapshots](#in-place-snapshots) instead.

### Service

*Something outside nbkp's volumes that holds data*: a GitHub account, a remote
of rclone's configuration, a restic or Borg repository, a database server. It
states the address and the credential once, however many syncs use them.

Preflight asks the service whether the sync can use it: one that does not answer
makes its syncs inactive, and one that refuses access is broken (see
[Inactive vs Broken](#inactive-vs-broken)). The service itself has no sentinel,
but [the folders that rclone syncs use](#the-folder-of-a-sync-on-a-service) have
one, and [the lock](#what-nbkp-has-seen-nbkplock) has an id for the others.

A service may be reached through a **gateway**, a program that stands between
the sync's tool and the storage, such as MEGAcmd. It can run on the host of the
sync or on another one. A server that holds the data itself is not one.

### Sync

*A one-way transfer* from a source to a destination, done by the sync's
**engine**, which its `type` names. Each end is a sync endpoint, or a
[service](#service) for the types that can use one. The name alone says which,
as no service has the name of a sync endpoint.

- `rsync`, the default, has its own flags and filter rules (which files to
  include or exclude).
- `command` runs a command of the user's, for what rsync cannot do. It may have
  only one end: a source, when it sends the data somewhere nbkp does not manage,
  or a destination, when it fetches the data from there.
- `git` mirrors git repositories into its destination, from the repositories
  below its source, or from a list of URLs, which then replaces the source.
- `forge` mirrors every repository of a [forge](#glossary)'s accounts into its
  destination. Its source is a service, whose `type` says which forge it is,
  such as `github`, `gitlab` or `forgejo`.
- `rclone` copies a sync endpoint to cloud storage, or cloud storage to a sync
  endpoint. The cloud storage is a service.
- `restic` backs up its source to an encrypted restic repository, which keeps
  the older versions. Its destination is a service, the repository. When the
  repository is on a volume, the service says in which sync endpoint, and that
  one is the destination in every rule below.
- `borg` does the same as `restic` with Borg 2, which is a beta.
- `database` dumps databases into its destination. Its source is a service, the
  server, or a sync endpoint with SQLite files.

What each can do is in [Features](./features.md#sync-engines). Which ways each
goes is in the
[config reference](./config-reference.md#what-each-type-of-sync-copies).

A sync can be disabled without being deleted: it then never runs, and never
fails a run, whatever the [strictness](#inactive-vs-broken).

**One writer per destination.** Each sync endpoint is the destination of at most
one sync. With rsync, a destination is a mirror of exactly one source
(`rsync --delete`), so two writers would keep erasing each other's data. A
service can be the destination of several syncs: each writes to a `path` of its
own, or adds its own snapshots to a repository. So several syncs can also back
up to one repository that is in a sync endpoint, and what reads that endpoint
waits for all of them.

#### Direction

Each side of a sync is local or remote, giving four combinations:

| Source → Destination | Data path |
|---|---|
| local → local | on the orchestrator |
| local → remote | orchestrator → host over SSH |
| remote → local | host → orchestrator over SSH |
| remote → remote, **same host** | entirely on the host; the orchestrator only drives it |

Remote → remote across *different* hosts is rejected. The orchestrator's
credentials describe how *it* reaches each host, not how hosts reach each other.
Two syncs through a local volume achieve the same result.

A command runs on one host, so both endpoints of a command sync must be there.
So it is for a git sync and for a dump of SQLite files. A sync with a service
has one sync endpoint, and runs on its host.

"Same host" is checked on routes, since an endpoint is a route rather than a
machine. Both volumes must offer the same SSH endpoints in the same order. That
way, runtime selection cannot send each side down a different one.

## The Backup Graph

Syncs connect endpoints into a directed graph. An endpoint is what a sync reads
from or writes to, on a volume or on a service. When the destination endpoint of
sync A is the source endpoint of sync B, B depends on A: A is **upstream**, B is
**downstream**. This is how **chained** backups are expressed — e.g. laptop →
server drive (A), then server drive → second server drive (B). A drive that
receives data and then fans it out to others is called a **relay** in the
[tutorial](tutorials/raspberry-pi-hub.md#the-topology-were-building).

The syncs of one graph can use different engines: GitHub → drive with git, then
drive → server with rsync and drive → cloud with rclone.

Dependencies are derived from the shared endpoint; they are never declared:

- **On a volume,** it is the same entry of `sync-endpoints`.
- **On a cloud service,** it is the same folder: the same `path` of the same
  remote. A folder inside the other one counts too, as what one sync writes is
  then part of what the other reads. Other folders of the service make no
  dependency.
- **Databases, git servers and forges** are only read, and encrypted
  repositories on a service only written, so they make none.

Syncs that depend on each other in a loop are an error of the config, as each
would overwrite what the other one copied.

Two rules follow:

- **Execution order** — syncs run in topological order, so an upstream sync
  always finishes before its downstream syncs start.
- **Failure propagation** — if a sync fails, is skipped because it is inactive,
  or is disabled, every sync downstream of it (directly or transitively) is
  **cancelled** rather than run on stale or partial data. Syncs with no
  dependency on it continue normally.

For example, with chain `A → B → C` and an unrelated sync `D`: if A fails, B and
C are cancelled and D still runs.

`nbkp ordering graph` renders the graph of a given config.

## Availability

### Sentinels: Presence Is Proven

Every location involved in a sync must carry a marker file. `nbkp init` creates
it, once a person said that the location is the right one:

| Sentinel | Where | Proves |
|---|---|---|
| `.nbkp-vol` | Volume root | The volume is mounted and is the expected one |
| `.nbkp-src` | Source endpoint directory | This directory is meant to be backed up |
| `.nbkp-dst` | Destination endpoint directory | This directory is meant to receive a backup |

Each sentinel holds the **id** of its location, a random UUID that no other one
has. It says nothing else, and never changes.

A sync is **active** only when all four sentinels it needs are present
(`.nbkp-vol` on both volumes, `.nbkp-src` on the source, `.nbkp-dst` on the
destination), with the ids that [the lock](#what-nbkp-has-seen-nbkplock) has,
and, for remote volumes, the host is reachable. Without a volume or its host, it
is **inactive** and skipped. When the drive is there, a folder without its
sentinel or a wrong id is an error, which stops the syncs that use it. Sentinels
are hidden from and protected against rsync, so a sync never copies or deletes
them.

The split between volume and endpoint sentinels separates two questions:
*is the drive there?* (`.nbkp-vol`) and
*did someone intend this directory to take part in a backup, in this role?*
(`.nbkp-src` / `.nbkp-dst`). A dual-role directory — a relay — carries both
endpoint sentinels.

#### What nbkp Has Seen: nbkp.lock

`nbkp.lock` is beside the config. It has the id of each volume and sync
endpoint, by its name in the config, and for each destination the ids of what it
is a copy of:

```yaml
version: 1
volumes:
  usb:
    id: 3b0c8f4e-6a57-4d0e-9a3f-1f2d5c7b8e90
sync-endpoints:
  photos:
    id: 7f3a1b2c-5d4e-4f60-9a8b-0c1d2e3f4a5b
  photos-on-usb:
    id: 9d1e2f3a-4b5c-4d6e-8f70-8192a3b4c5d6
    sources:
      - 7f3a1b2c-5d4e-4f60-9a8b-0c1d2e3f4a5b # photos
```

An id alone only says that two locations differ. With the one that a name had,
nbkp knows which of them is the right one: another drive at a known path is not
new, it is wrong. And a destination that gets another source would lose the
backup that it holds.

- **What is new is added,** by the next run or by `nbkp lock`, as nothing says
  that it is wrong: its id was given on purpose.
- **What differs is a conflict.** The syncs that use it do not run, and the lock
  keeps what it has, until a person
  [accepts the change by its name](usage.md#when-something-conflicts-with-the-lock).
- **A copy does not go back to what it is a copy of** without such a word, also
  through other locations. That is what a restore does, and what a sync with its
  two ends swapped does by mistake.
- **The lock has nothing that the config does not have.** After a rename,
  nothing runs until `nbkp lock --prune` removes what is left over.

Only nbkp writes the file. Keep it with the config, also in its repository: a
new computer then knows the drives too. Without it, nothing can be compared, and
the next one is filled with the locations as they are.
[How nbkp tells drives and folders apart](internals.md#how-nbkp-tells-drives-and-folders-apart)
has all the cases.

#### The Folder of a Sync on a Service

An rclone sync makes one side match the other, and deletes the rest. So a folder
on a service needs a sentinel with an id too, as one on a drive does:
`.nbkp-dst` in the folder that an export writes to, and `.nbkp-src` in the one
that an import reads.

Nothing else tells a wrong folder from the right one. On a drive, a path is
checked against the drive that is plugged in. On a service, a path with a typo
is a new folder, and that of another sync is a folder like any other. An import
from a folder that does not exist would even empty its destination, as some
storage shows such a folder as an empty one.

The folder has no name of its own in the config. So the lock has it under its
service and its path:

```yaml
services:
  my-cloud:
    backup/photos:
      id: 2c4e6a80-1b3d-4f5a-9c7e-8d0f2a4b6c8e
      sources:
        - 7f3a1b2c-5d4e-4f60-9a8b-0c1d2e3f4a5b # photos
```

| The folder | The sync |
|---|---|
| has the id of the lock, or one that is new to it | runs |
| has another id | is **broken**: it is another folder |
| has none, or does not exist | is **broken**: it is the wrong folder, or something deleted its sentinel |
| would become the copy of something else | is **broken** |
| is also that of another export | runs if they [can share the folder](#two-syncs-in-one-folder). Both are **broken** if not |

It is broken, and not inactive, because the service did answer: nothing will
change by waiting. The other syncs still run. A run never creates the sentinel,
only `init` does.

Renaming a sync changes nothing. With another `path`, the folder is another
entry of the lock: `nbkp lock --prune` removes the former one. The sentinel does
not say what the sync copies: wrong filters in the right folder go unnoticed.

##### Two Syncs in One Folder

Two syncs can write to one folder when each leaves the files of the other alone.
One might copy the photos, say, and the other the notes beside them, through
another remote:

```yaml
photos-to-cloud:
  filters: ["- *.md"]
  options: ["--ignore-case"]
notes-to-cloud:
  filters: ["+ *.md", "- *"]
  options: ["--ignore-case"]
```

rclone neither writes nor deletes what the filters leave out. So nbkp compares
the filters of the two, and lets them share the folder only when it can prove
that **no file passes both**. Case counts, as much storage takes `a.MD` and
`a.md` for the same file: without `--ignore-case`, the first sync would write
one, and the second the other.

| nbkp | The two syncs |
|---|---|
| proves that no file passes both | share the folder |
| finds a file that does | are **broken**, and the error names such a file |
| cannot tell | are **broken**, unless the config says that they can share |

It cannot tell with filters that it does not read, such as regular expressions.
You may know better, and then say so in either sync:

```yaml
photos-to-cloud:
  unsafe-share-folder-with: [notes-to-cloud]
```

It is then **up to you that they never write the same file**. nbkp still warns
at each run when it finds one that both would write.

nbkp only knows the syncs of its own config. It does not notice that another
computer writes to the folder, so give each computer a folder of its own.

The proof is about the filters, and not about what is in the folder. It supposes
that:

- a file has the same name through both remotes, which is not so when only one
  of them encrypts names
- no name has a line break in it
- the other computers that write there have the same filters for these syncs

Two syncs cannot have folders inside one another on the same remote, whatever
their filters. The config is refused.

##### What Needs No Such Sentinel

A restic or Borg repository needs no such file, as each one has an id of its
own. The lock has that id under the name of the service, with the sources that
the repository has backups of. A sync whose repository has another id is
**broken**, until a person accepts it. One that is new to the lock is added: a
backup only adds to it, and it did open with the password.

A repository on a volume is in the folder of a sync endpoint, which has a
sentinel and the sources as any destination does. The lock has both ids.

**A source that only has an address** cannot hold a sentinel: a database server,
a forge, a git server, or a folder on a service that is `read-only`. nbkp makes
up an id for it, and the lock has it next to the address:

```yaml
services:
  shop-db:
    id: 4b6d8f02-3c5e-4a7b-8d9f-0e1a2b3c4d5f
    address: db.example.com:5432
git-servers:
  git.example.com:
    id: 6e8fa0b2-5d7c-4b9e-a1f3-2c4d6e8fa0b2
```

With another address in the config, the syncs of the service are **broken**. The
source may have moved, or the address may be a mistake, and only you can tell.
`nbkp lock --service shop-db` says that it moved: it keeps its id, and the
backups are still of it. A git server has no name in the config, so another one
is another source.

Such an id names an address, and does not prove what answers there. Another
database behind the same address goes unnoticed.

**What a command fetches** is unknown to nbkp. All commands without a source
share one id, `commands` in the lock. So a destination that a command filled is
not taken over by a sync of another kind, or the other way round. Two commands
that swap their destinations go unnoticed.

A command sync may also depend on something no sentinel can mark, such as a
server it downloads from. Its `available-when` command answers for that: when it
fails, the sync is inactive, as when a drive is absent. A git sync is inactive
when none of its servers answers, and a forge, rclone, restic, Borg or database
sync when its service does not. A service that answers and refuses the
credential is **broken**, not inactive: an expired token would otherwise go
unnoticed for months.

### Network Context: Choosing a Route

A remote volume may list several candidate SSH endpoints. At each run, nbkp
picks one:

1. It discards endpoints whose hostname does not resolve.
2. It narrows the rest by the operator's hints:
   - the current **location** (`--location home`, `--exclude-location travel`)
   - the **network type** (`--network private` for LAN, `public` for WAN)

Hints are soft. A filter that would leave a volume with no candidate is ignored
for that volume rather than failing the run. A location no endpoint in the
config declares, on the other hand, is rejected as a typo before anything runs.

The one hard filter: when *every* candidate endpoint of a volume is in an
excluded location, the volume is skipped outright, with no SSH attempt, and its
syncs become inactive. This turns "I know the NAS is unreachable from here" into
a fast, quiet skip instead of a connection timeout. The full selection
algorithm: [Endpoint Filtering](./internals.md#endpoint-filtering).

### Mount-managed Volumes

Removable and encrypted drives are often not mounted when a backup should run,
and should not stay mounted (or unlocked) afterwards. A mount-managed volume
brings that lifecycle into the run:

```text
prefetch passphrases → unlock → mount → … syncs … → unmount → lock
```

- **An engine does the work.** Each way of mounting is an engine, which the
  volume names: `udisks` for the drives and disk images of a Linux host, `apfs`
  for an APFS volume and `disk-image` for a disk image, both on the Mac that
  runs nbkp. Each takes encrypted volumes and others. `veracrypt` is for a
  VeraCrypt volume in a file on that Mac: on Linux, `udisks` opens those.
  `gocryptfs` and `fscrypt` are for a folder of a Linux host, which the first
  encrypts file by file, and the second has its filesystem encrypt.
- **Identity is the UUID of the device,** so the right drive is used wherever it
  ends up mounted. A disk image is found by its path, and must also hold the
  UUID that the volume names. On macOS, that UUID is only needed when the image
  holds several volumes. A VeraCrypt volume has no UUID: its partition's stands
  for it, or its path alone. An encrypted folder is found by its path. The
  `.nbkp-vol` sentinel then confirms the content.
- **Volumes can share a drive or an image.** Each names its own UUID. The image
  is attached once, and detached when nothing in it is in use anymore. LVM
  volumes in one encrypted volume name the same one, and each its logical
  volume. So do partitions in one, each with the UUID of its filesystem.
- **The mountpoint can be fixed or discovered.** Either the volume declares a
  `path`, or the path is omitted and nbkp discovers wherever the system mounted
  it.
- **Passphrases stay with the orchestrator.** An encrypted volume names a
  `passphrase-id`. The passphrase is fetched from a **credential provider** on
  the orchestrator: the OS keyring by default, or an environment variable, an
  external command such as `pass`, or an interactive prompt. It is sent to the
  host only for the unlock. Servers store none.
- **A volume is left as it was found.** After a run, also a failed or
  interrupted one, nbkp unmounts what it mounted and locks what it unlocked. A
  drive that was already open stays open, unless the volume says
  `umount: always`.

On Linux hosts, drives and images go through udisks2, authorized by one polkit
rule on each, and folders through gocryptfs or fscrypt, which need no
permission. On macOS it goes through `diskutil`, which needs no authorization.
Mechanics, authorization, and the reasons behind each choice:
[Volume Mount Management](./internals.md#volume-mount-management).

## Encryption

nbkp implements no encryption of its own. Confidentiality comes from the layers
underneath it, and nbkp only automates their routine parts:

- **In transit: SSH.** Every transfer to or from a remote volume runs over SSH;
  local-to-local syncs never leave the machine.
- **At rest: the layer that holds the volume,** a drive, a disk image or a
  folder. A backup is a plain directory tree, encrypted at rest only if the
  volume holding it is. A LUKS container, a VeraCrypt volume, an encrypted APFS
  volume or macOS disk image, and a gocryptfs or fscrypt folder all work: nbkp
  sees a mounted path and its sentinels, nothing more. A volume on an
  unencrypted drive holds its backups in clear.
- **Automation is optional.** nbkp can unlock a
  [mount-managed volume](#mount-managed-volumes) before a run and lock it after:
  LUKS and VeraCrypt drives and disk images, and gocryptfs and fscrypt folders
  on Linux, encrypted APFS volumes, encrypted disk images and VeraCrypt files on
  macOS. It does so with a passphrase kept on the orchestrator. Without it,
  encrypted volumes still work: unlock and mount them yourself, as for any other
  volume. These are always unlocked outside nbkp:
  - other at-rest schemes
  - volumes for scripts generated by `nbkp sh`, which leave out mount management
- **The host that holds the drive sees cleartext.** Unlocking happens on the
  machine the drive is attached to, and rsync reads and writes files there
  unencrypted. While a volume is unlocked, that host — and anyone with root on
  it — can read it. Encryption at rest protects a drive that is **locked**:
  unplugged, stolen, or lost, or simply between runs, since nbkp locks again
  every mount-managed volume that it unlocked for the run. With
  `umount: always`, it also locks one that was already unlocked.

The consequence is a trust boundary: every host holding backups must be trusted
with their content. Tools such as restic, Borg or Kopia instead encrypt on the
client and can write to storage they do not trust, at the cost of a repository
format that only they can read. nbkp keeps backups as plain, browsable
directories and leaves confidentiality at rest to the disk.

## Snapshots

A plain sync keeps one copy: the destination mirrors the source as of the last
run, so a deletion or corruption at the source propagates on the next run. A
**snapshot-enabled** destination instead keeps a history of point-in-time
copies, each a complete browsable directory tree:

```text
{destination}/
  latest       → snapshots/<newest complete timestamp>
  snapshots/
    2026-03-06T14:30:00.000Z/
    2026-03-05T10:00:00.000Z/
```

Four interchangeable engines trade portability against efficiency:

| | **btrfs** | **zfs** | **reflink** | **hard-link** |
|---|---|---|---|---|
| Filesystem | btrfs only | zfs only | xfs, btrfs, and apfs on a local macOS volume | any with hard links (ext4, xfs, btrfs, … — not FAT/exFAT) |
| Mechanism | rsync into a `staging` subvolume, then an atomic read-only copy-on-write snapshot | rsync into a `staging` dataset, then an atomic read-only snapshot of it | rsync into a `staging` directory, then a copy of it whose files share their data with the originals (`cp --reflink`) | rsync into a new directory, hard-linking unchanged files to the previous snapshot (`--link-dest`) |
| Cost of an unchanged file | shared blocks | shared blocks | shared blocks, and an inode | a hard link (one inode, no data) |

Concepts common to all:

- **`latest`** points to the newest *complete* snapshot and moves only after a
  sync succeeds. A failed sync never changes what `latest` designates. Before
  the first success it points to `/dev/null`, and a hard-link or reflink sync
  then treats every snapshot directory as the leftover of a failed run and
  deletes it.
- **Snapshots as sources** — a downstream sync reading from a snapshot-enabled
  endpoint reads `latest`, so it always sees a consistent, completed backup,
  never one half-written. Within a run, [failure propagation](#the-backup-graph)
  already cancels it when the upstream sync fails. Snapshots also protect it
  when it runs without that sync, as with `run --sync`, and leave a complete
  copy to restore from meanwhile.
- **Retention** — `retention-rules` says which snapshots stay: the last ones,
  and one for each week, month or other period. The others are pruned after each
  run. The snapshot `latest` points to is never pruned.

Mechanics, orphan cleanup, and on-disk details:
[Snapshot Lifecycle](./internals.md#snapshot-lifecycle).

### In-Place Snapshots

The snapshots above are of a backup, whose folder holds nothing but its
versions. An **in-place snapshot** is of a folder that stays what it is: one
that people work in, or that a sync keeps up to date. Its snapshots are
elsewhere on the same volume.

- **It is a node of the graph.** The config asks for it on a volume or a sync
  endpoint, and nbkp adds a sync, `snapshot-<endpoint>`, that reads the folder.
  The order of the syncs, what a failure cancels, retention and `latest` then
  follow the rules above.
- **Who writes the folder makes no difference.** For an original, that is
  nobody, and the snapshot comes first. For a folder that a sync fills, such as
  mirrors from GitHub, it comes right after that sync. In both cases, it comes
  before the syncs that copy the folder further.
- **All the syncs of a run read the same snapshot,** so two backups of one
  folder are the same, even when it changed between them.
- **It needs no backup.** A sync endpoint that no sync uses can have them too:
  `snapshots create` and `run` take them.
- **It is not a backup.** It is on the same drive as the folder, and shares its
  data. It brings back a file deleted by mistake, not a drive that failed.
- **It copies nothing at first,** which only btrfs, ZFS and reflinks can do.
  With hard links, an edit in the folder would reach the snapshot too.
- **How exact it is depends on the engine.** A btrfs or ZFS snapshot is of one
  moment. A reflink one is made file after file, so what changes meanwhile can
  be half in it.

**Which kind for a folder that a sync writes?** `snapshots` when it is only a
backup. `in-place-snapshots` when the folder is also used as it is, for instance
to clone from a mirror, or stands for an original that is elsewhere.

## A Run

`nbkp run` takes a config through these steps:

1. **Prefetch credentials** — every passphrase the config declares, so OS
   approval prompts all happen up front.
2. **Mount** — unlock and mount the mount-managed volumes whose drives are
   present.
3. **Preflight** — probe every volume, endpoint, and sync: sentinels and their
   ids, reachability, tool versions, filesystem capabilities, snapshot layout.
   Each sync ends up active, inactive, or broken. What is new is added to
   [`nbkp.lock`](#what-nbkp-has-seen-nbkplock).
4. **Sync** — run active syncs in dependency order, taking in-place snapshots
   before the folders are read, and snapshotting and pruning snapshot-enabled
   destinations.
5. **Unmount** — unmount and lock every mount-managed volume, even if an earlier
   step failed.

`preflight check` performs steps 1–3 and 5 without syncing, and records nothing;
`preflight troubleshoot` does the same and explains how to fix each problem.
`--dry-run` previews step 4.

### Inactive vs Broken

Preflight findings fall into two categories, mirroring the problem space:

- **Inactive** — the situation is expected and transient: a drive is not plugged
  in, so that its `.nbkp-vol` is missing, or a host is unreachable or excluded
  by location. The sync is not ready *now*.
- **Infrastructure** (broken) — something is misconfigured and will not fix
  itself: a tool missing or too old, wrong filesystem for the snapshot mode,
  broken `latest` symlink, missing mount authorization, another drive in the
  place of one.

**Strictness** decides what each category does to the run:

- **`ignore-inactive`** (the default): inactive syncs are skipped silently and
  infrastructure problems are fatal. A missing rsync or a wrong drive still lets
  the syncs that do not need it run first. It fits sources and destinations that
  come and go, where a drive not plugged in is the normal state.
- **`ignore-none`**: inactivity is fatal too. It fits runs a script or a timer
  schedules expecting every drive to be there, where a missing one should be
  reported, not skipped.

No mode runs a sync with infrastructure errors: it would write to a destination
preflight could not vouch for. See
[Why these two modes](./internals.md#strictness).

A disabled sync is fatal under none of them: nobody asked for it to run. The
exit-code matrix: [Strictness](./internals.md#strictness).

### Sync Outcomes

Each sync ends a run in one of four states:

| Outcome | Meaning |
|---|---|
| **success** | the engine completed (and the snapshot, if any, was taken) |
| **failed** | the sync ran and its engine or a snapshot step failed |
| **skipped** | inactive at preflight, or disabled; never started |
| **cancelled** | an upstream sync failed, was skipped or is disabled |

A cancellation is as serious as its cause:

| Cancelled behind | The cancellation |
|---|---|
| a skipped (inactive) sync | is an expected non-run; it does not fail the run under the default strictness |
| a disabled sync | never fails the run, as the disabled sync does not |
| a failed sync | is part of that failure |

Best-effort steps never change the outcome. When one fails, the sync's result
carries a warning instead. They are:

- pruning
- removing a half-written snapshot directory
- looking for orphans when `latest` is absent

Removing an orphan is not best-effort. When it fails, the sync fails
(`orphan-cleanup`) before making a new snapshot, since moving `latest` past the
orphan would make the incomplete snapshot pass for a complete one.

## Beyond `run`

The same model drives the other commands, each acting on part of it:

- `config show`: the model
- `ordering graph`: the backup graph
- `preflight`: availability
- `hosts setup` / `setup-script`: what each host needs before nbkp can use it
- `disks check` / `check-script`: whether each drive is what the config says
- `disks create-script` / `detect` / `fix-script`: the drives themselves, made,
  found and labelled as the config says
- `disks status` / `add`: the disks that are plugged in, and the description of
  one as a volume
- `disks compact`: disk images, made smaller once files in them are deleted
- `credentials keyring-status`: the passphrases and credentials, and whether the
  keyring has them
- `init`: an id for each drive and folder, in its sentinel, and the snapshot
  layout that the syncs need, also on cloud storage
- `lock`: which drives and folders the names of the config had, and what each
  destination is a copy of
- `disks mount` / `umount`: the mount lifecycle
- `snapshots create`: in-place snapshots, without a backup
- `snapshots show` / `prune`: snapshot history
- `sh`: compiles a config of rsync syncs into a standalone bash script
  performing the same syncs, ordering, snapshots and failure propagation without
  Python. It leaves out mount management, whose credential providers need
  Python.

See the [CLI Reference](./cli-reference.md).

## Glossary

| Term | Definition |
|---|---|
| **Active / inactive** | Whether a sync's sentinels and hosts are all present and reachable |
| **Backup graph** | The sync endpoints and the syncs that connect them |
| **Bastion** | A host that SSH connections to another host go through (`proxy-jump`) |
| **Credential provider** | Where the passphrases of volumes and the credentials of syncs come from (keyring, env, command, prompt) |
| **Dual-role volume** | A volume holding both sources and destinations |
| **Encryption** | Left to the tools nbkp runs: SSH in transit, restic or rclone's `crypt` for the cloud, the drive, disk image or folder at rest (LUKS, VeraCrypt, gocryptfs, fscrypt, APFS or a macOS disk image); nbkp only automates the unlock and lock |
| **Engine** | What moves a sync's data: rsync, git, rclone, restic, Borg, a database's tools, or a command of the user's |
| **Forge** | A server that hosts git repositories for its accounts, such as GitHub, GitLab or Forgejo |
| **Gateway** | A program that stands between a sync's tool and the storage of a service, such as MEGAcmd |
| **In-place snapshot** | A snapshot of a folder that stays as it is, elsewhere on its volume. Syncs read it instead of the folder |
| **`latest`** | Symlink to the newest complete snapshot (`/dev/null` before the first) |
| **Location** | A network-context tag on an SSH endpoint (`home`, `travel`, …) |
| **Mount-managed volume** | A volume nbkp unlocks/mounts before a run and unmounts/locks after |
| **Orchestrator** | The machine running nbkp; holds SSH keys and passphrases, initiates every sync |
| **Orphan** | A snapshot newer than `latest`, which a run that failed left incomplete. The next run removes it |
| **Passphrase id** | The name that a credential provider knows the passphrase of a volume by |
| **Pruning** | Deleting the snapshots that `retention-rules` does not keep |
| **Relay** | A destination that also serves as the source of further syncs |
| **Sentinel** | A marker file (`.nbkp-vol`, `.nbkp-src`, `.nbkp-dst`) proving presence and intent |
| **Service** | Something outside the volumes that holds data: a GitHub account, a remote of rclone, a restic or Borg repository, a database server |
| **Snapshot** | A complete, point-in-time copy of a destination, kept under `snapshots/` |
| **SSH endpoint** | One route to a remote host, optionally tagged with a location |
| **Staging** | The directory `staging/` of a destination, which a sync writes into before a snapshot of it is taken. Hard-link snapshots do without |
| **Strictness** | Policy deciding whether inactive and infrastructure findings abort a run |
| **Sync** | A one-way transfer between two sync endpoints, or between one and the outside; an edge of the backup graph |
| **Sync endpoint** | A `(volume, subdir)` pair with an optional snapshot mode; a node of the backup graph |
| **Upstream / downstream** | Sync A is upstream of B when A's destination is B's source |
| **Volume** | A named local or remote filesystem location, usually a drive or data root |

### Abbreviations in the code

| Abbreviation | Term |
|---|---|
| `cfg` | the loaded config |
| `dst` | the destination endpoint of a sync |
| `ep`, `eps` | an endpoint, SSH or sync as the type says |
| `src` | the source endpoint of a sync |
| `vol` | a volume |
