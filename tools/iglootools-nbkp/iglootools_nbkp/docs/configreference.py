"""
The generated sections of docs/config-reference.md.

The field tables come from the config models (modeltable.py), and the notes under
them are here.
"""

from typing import get_args

from iglootools.api import render_table
from pydantic import BaseModel

from iglootools_nbkp.docs.modeltable import generate_table
from iglootools_nbkp.docs.validationrules import generate_rules
from nbkp.config.protocol.borg import BorgRetentionConfig, BorgSyncConfig
from nbkp.config.protocol.in_place_snapshots import (
    InPlaceSnapshotSyncConfig,
    VolumeInPlaceSnapshotsConfig,
)
from nbkp.config.protocol.restic import ResticRetentionConfig, ResticSyncConfig
from nbkp.config.protocol.retention import RetentionConfig
from nbkp.config.protocol.routes import EndKind, Unserviced
from nbkp.config.protocol.service import (
    BorgService,
    DatabaseService,
    ForgejoService,
    GithubService,
    GitlabService,
    RcloneService,
    ResticService,
)
from nbkp.config.protocol.ssh_endpoint import SshConnectionOptions, SshEndpoint
from nbkp.config.protocol.sync import (
    CommandSyncConfig,
    DatabaseSyncConfig,
    ForgeSyncConfig,
    GitSyncConfig,
    RcloneSyncConfig,
    RsyncOptions,
    RsyncSyncConfig,
    sync_models,
)
from nbkp.config.protocol.sync_endpoint import (
    InPlaceSnapshotsConfig,
    SnapshotEngine,
    SnapshotsConfig,
    SyncEndpoint,
)
from nbkp.config.protocol.system_files import SYSTEM_FILES
from nbkp.config.protocol.volume import (
    ApfsMountConfig,
    DiskImageMountConfig,
    DriveConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    LuksEncryptionConfig,
    NewImageConfig,
    NewVolumeConfig,
    RemoteVolume,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
)
from nbkp.snapshotengine.engines import describe

_TOP_LEVEL_STRUCTURE = """\
```yaml
# disks.yaml only
credential-provider: <keyring | prompt | env | command>
credential-command: <list of strings>

# disks.yaml, disks.d/*.yaml
ssh-endpoints:
  <slug>: <SshEndpoint>

volumes:
  <slug>: <LocalVolume | RemoteVolume>

# syncs.yaml, syncs.d/*.yaml
services:
  <slug>: <GithubService | GitlabService | ForgejoService | RcloneService
          | ResticService | DatabaseService>

sync-endpoints:
  <slug>: <SyncEndpoint>

syncs:
  <slug>: <RsyncSyncConfig | GitSyncConfig | ForgeSyncConfig | RcloneSyncConfig
          | ResticSyncConfig | DatabaseSyncConfig | CommandSyncConfig>
```

Slugs must be lowercase alphanumeric with hyphens (e.g. `my-nas`, `usb-drive`). Max 50
characters."""

_SSH_ENDPOINT_NOTES = (
    "Fields not explicitly set (`port`, `user`, `key`) are automatically filled from"
    " `~/.ssh/config`."
)

_LOCAL_VOLUME_NOTES = (
    "> **YAML caveat:** Bare `~` is interpreted as `null` by YAML. Always quote it:"
    ' `path: "~"` or `path: "~/subdir"`.'
)

_MOUNT_CONFIG_NOTES = """\
The `mount` section is optional on both local and remote volumes. When present, nbkp
manages the mount/umount lifecycle automatically during `run`, and by default leaves the
volume as it found it. [After a run](usage.md#after-a-run) says when to change `umount`.

`engine` says how the volume is mounted. A local volume must have one. A remote volume
can have `udisks`, its default, `gocryptfs` or `fscrypt`:

| `engine` | Mounts | On |
|---|---|---|
| `udisks` | a drive or a disk image, encrypted with LUKS or VeraCrypt, or not | Linux |
| `apfs` | an APFS volume of a drive, encrypted or not | macOS |
| `disk-image` | a disk image, encrypted or not | macOS |
| `veracrypt` | a VeraCrypt volume in a file | macOS |
| `gocryptfs` | a folder that gocryptfs encrypts, file by file | Linux |
| `fscrypt` | a folder that its filesystem encrypts, with fscrypt | Linux |

On Linux, a VeraCrypt volume has `engine: udisks` and `encryption.type: veracrypt`.
[VeraCrypt volumes](usage.md#veracrypt-volumes) compares the two."""

_UDISKS_NOTES = """\
For encrypted volumes, `device-uuid` is the LUKS container UUID (from `crypttab` or
`blkid`). For unencrypted volumes, it is the filesystem UUID (from `fstab` or
`blkid`). With `image`, it is that of what the image holds: [Disk
images](usage.md#disk-images) says how to read it.

A VeraCrypt volume has no UUID. It takes `image` or `partition-uuid`, and no
`device-uuid`: see [VeraCrypt volumes](usage.md#veracrypt-volumes)."""

_LUKS_ENCRYPTION_NOTES = """\
`type` says how the volume is encrypted, and is required.

The `passphrase-id` is used as a lookup key with the configured `credential-provider`.
Multiple volumes can share the same `passphrase-id` — the passphrase is cached in memory
during a single run."""

_CREDENTIAL_PROVIDER_NOTES = """\
#### Credentials

Top-level config fields for credential retrieval. An id is the `passphrase-id` of an
encrypted volume, the `credential-id` of a service or a git sync,
or a value of the `credentials` of a command sync, or of a restic or Borg service. [Set up
credentials](usage.md#set-up-credentials) says how to store the secrets:

| Field | Type | Default | Description |
|---|---|---|---|
| `credential-provider` | `"keyring"` \\| `"prompt"` \\| `"env"` \\| `"command"` | `"keyring"` | How the passphrases of volumes, and the credentials of syncs, are retrieved |
| `credential-command` | list of strings | `null` | Command template for `command` provider. Must contain `{id}` placeholder (e.g. `["pass", "show", "nbkp/{id}"]`). A leading `~` in the program (the first item) is expanded |

Providers:
- **keyring**: `keyring.get_password("nbkp", passphrase_id)` — uses macOS Keychain or
  Linux SecretService. Requires `uv tool install 'nbkp[keyring]'`.
- **prompt**: interactive hidden input prompt.
- **env**: reads `NBKP_PASSPHRASE_<ID>`: the id uppercased, with every
  character other than a letter or digit replaced by `_` (`nas.disk-1` →
  `NBKP_PASSPHRASE_NAS_DISK_1`). Two ids that map to the same variable
  (`usb-drive` and `usb_drive`) are rejected when the config loads.
- **command**: runs command template with `{id}` replaced by the id. The first
  line of its output, without the line break, is the secret (the `pass` convention:
  later lines hold metadata); spaces are kept."""  # noqa: E501 -- a Markdown table row cannot wrap

_SYNC_ENDPOINT_NOTES = """\
Each (volume, subdir) pair must be unique across all sync endpoints.

`snapshots` turns snapshots on. When the endpoint is a **destination**, each successful
sync takes one. When it is a **source**, the sync reads from the `latest/` directory
instead of the endpoint's own directory."""

_SNAPSHOT_NOTES = """\
Each engine has its own requirements: see [Snapshots](features.md#snapshots).

##### Which syncs can write into snapshots

| Sync `type` | {staging} | `hard-link` |
|---|---|---|
| `rsync` | yes | yes |
| `git`, `forge` | yes | yes |
| `database` | yes | yes, but each snapshot takes the space of full dumps |
| `rclone` | yes | no |
| `command` | yes | no |

Hard-link snapshots share the files that did not change, so a tool that edits a file
in place would change the older snapshots too. nbkp refuses a configuration where that
could happen
([why](internals.md#why-some-engines-cannot-write-into-hard-link-snapshots)).

To keep hard-link snapshots of what an `rclone` or `command` sync brings, let it write
to an endpoint without snapshots, and add an rsync sync from there. That takes one more
full copy:

```yaml
sync-endpoints:
  drive-files:
    volume: drive
    subdir: drive-files
  drive-files-history:
    volume: drive
    subdir: drive-files-history
    snapshots:
      engine: hard-link

syncs:
  drive-import:
    type: rclone
    source: my-drive
    destination: drive-files
    path: ""
  drive-history:
    source: drive-files
    destination: drive-files-history
```"""

_RETENTION_NOTES = """\
The `retention-rules` of `in-place-snapshots` is the same. It needs at least one rule:

```yaml
sync-endpoints:
  photos:
    volume: nas
    subdir: photos
    snapshots:
      engine: btrfs
      retention-rules:
        within: 2d
        last: 10
        weekly: 8
        monthly: 12
        yearly: all
```

- **Each rule keeps the last snapshot of its periods.** That of today or of this month
  is replaced at each run, until the day or the month is over.
- **Until a rule has as many as it says, it also keeps the oldest one.** So `yearly: 5`
  reaches back to the first snapshot for the first years.
- **A snapshot is kept when any rule keeps it,** and deleted otherwise
  [after each run](internals.md#snapshot-lifecycle). The latest one is always kept.
- **`all` has no end:** `yearly: all` keeps one snapshot of each year forever.
- **`within` counts from the latest snapshot,** not from now, so a drive that was away
  for a month keeps the last days that it has.
- **There are never more than the sum of the rules,** unless `within` or `all` is one
  of them, and mostly fewer, as one snapshot can count for several rules.
- **Only periods that have a snapshot count.** `monthly: 12` keeps 12 snapshots even
  when the drive was away for half of the year.
- **Periods are in UTC,** as the names of the snapshots are."""

_IN_PLACE_SNAPSHOTS_NOTES = """\
nbkp keeps snapshots of the folders of this volume, which stay as they are. The syncs
that read a folder then read its last snapshot. Look up what each engine needs in
[In-Place Snapshots](features.md#in-place-snapshots), and follow
[the steps](usage.md#take-in-place-snapshots) to set them up:

```yaml
volumes:
  photos-drive:
    type: local
    path: /Volumes/photos
    in-place-snapshots:
      engine: reflink
      retention-rules:
        last: 10
```

- **It applies to every sync endpoint of the volume that has no `snapshots`,** whether a
  sync writes it, reads it, or neither. After a sync that writes the folder, and before
  those that read it, nbkp takes a snapshot.
- **A `database` sync still reads the original**, as SQLite's own tool copies a database
  that is in use safely, and a snapshot of its files may not. A folder that only such
  syncs read gets snapshots only when its own endpoint asks for them.
- **An endpoint can have [settings of its
  own](#sync-endpointsslugin-place-snapshots)**, or none.
- **The snapshots of an endpoint are in `<directory>/<subdir>`**, with the same
  `snapshots/` and `latest` as a destination. No sync endpoint can be there, above it
  or below it.
- **The snapshots of a whole volume are in `directory` itself**, whose name must start
  with `.nbkp-`. Every sync leaves out what does.
- **Moving `directory` leaves the older snapshots where they are.** nbkp no longer
  prunes them.
- **Each folder adds two names to what nbkp shows**: the sync `snapshot-<endpoint>`,
  which takes the snapshot, and the endpoint `<endpoint>-in-place-snapshots`, which
  holds them. No entry of yours can have these."""

_ENDPOINT_IN_PLACE_SNAPSHOTS_NOTES = """\
Replaces the [settings of the volume](#volumesslugin-place-snapshots) for this endpoint,
except `directory`. `in-place-snapshots: false` takes none:

```yaml
sync-endpoints:
  movies:
    volume: photos-drive
    subdir: movies
    in-place-snapshots: false
```

It is refused on an endpoint that has `snapshots`."""

_SYNC_CONFIG_NOTES = (
    "Each destination endpoint can only be used by one sync (no two syncs may share"
    " the same destination)."
)

_GIT_SYNC_NOTES = """\
A git sync has `type: git`, and keeps a mirror of each repository: a bare repository
with all of its branches, tags and other refs, and their whole history.

```yaml
syncs:
  forge:
    type: git
    repositories:
      - https://git.example.com/me/notes.git
      - https://git.example.com/me/recipes.git
    credential-id: git-example-token
    destination: git-mirrors
  projects:
    type: git
    source: laptop-projects
    exclude: [vendor, "*-archive", work/old]
    destination: project-mirrors
```

- **Mirrors are filed by server and path**, such as
  `git.example.com/me/notes.git`. Those of a `source` keep their place below it:
  `work/app` becomes `work/app.git`. To restore one, `git clone` it.
- **Repositories on a volume are given as a `source`.** A path or a `file://` address in
  `repositories` is refused, so that the config shows which volume the sync depends
  on. nbkp then mounts it, skips the sync while it is absent, and runs the syncs that
  write there first.
- **A `source` gives what is committed.** Changes that are not, and all stashes but the
  last, are left out: use an rsync sync if they matter. It finds the working copies, and
  the bare repositories whose name ends in `.git`. Linked worktrees and submodules are
  not looked for.
- **`exclude` leaves out folders below the `source`**, with every repository in them:
  - `vendor` is any folder of that name, at any depth, and `/vendor` only the one at
    the top. A pattern with a slash in it, such as `work/old`, is the path from the
    `source`.
  - `*` stands for any characters, `?` for one, and `[ab]` for one of those. Upper and
    lower case differ.
  - A mirror made before you excluded its repository is kept, as if it were gone.
- **A mirror follows its repository**, deleted branches and rewritten history included.
  Use a destination with snapshots to keep what was there before.
- **The mirror of a repository that is gone is kept**, and the run says so: delete it
  yourself once you do not want it.
- **One repository that fails does not stop the others**, but the sync then fails.
- **It is skipped when none of its servers answers**, like a sync whose drive is absent.
  When only some do, it runs and fails: use a sync for each server that comes and goes.
- **Signing in is up to git** and your setup: an SSH key, a credential helper, or none.
  Where there is none, `credential-id` names a password or a token that nbkp retrieves
  and gives to that server only, over HTTPS ([how to set it
  up](usage.md#git-over-https)). It is never written to the mirror. nbkp never lets
  git ask, so a key with a passphrase needs an [SSH agent](usage.md#ssh-keys).
- **It runs on the host that holds the endpoints**, which needs `git`. That host talks
  to the servers itself, with its own SSH keys. A credential is only sent there with
  `allow-remote: true`.
- **Files in Git LFS are fetched too**, those of every commit, into the mirror. Cloning
  it brings them back.
  - The host needs `git-lfs` for that, but only when a repository uses it. Without it,
    the rest is mirrored, and the run warns.
  - A run also warns about files that the server no longer has.
  - They can be large, and some forges limit how much you download. `lfs: false` leaves
    them out.
- `nbkp sh` does not support git syncs yet."""

_GITHUB_SERVICE_NOTES = """\
```yaml
services:
  my-github:
    type: github
    credential-id: github-token
```

The token only has to list the repositories, unless a sync has `protocol: https`.
[How to create it](usage.md#github), for an account or an organization.

The token comes from the first of these that has one:

1. the `credential-provider`, under `credential-id`
2. the environment variables that the `gh` command reads: `GH_TOKEN` then `GITHUB_TOKEN`
   for github.com, or `GH_ENTERPRISE_TOKEN` then `GITHUB_ENTERPRISE_TOKEN` for a GitHub
   Enterprise Server
3. `gh auth token`, so the account that `gh` is signed in to on the orchestrator

When none has one, a service with a `credential-id` blocks its syncs. A service
without one sees public repositories only, and may make 60 requests an hour."""

_GITLAB_SERVICE_NOTES = """\
```yaml
services:
  my-gitlab:
    type: gitlab
    credential-id: gitlab-token
```

The token only has to list the projects, unless a sync has `protocol: https`.
[How to create it](usage.md#gitlab).

- **It is optional.** Without a `credential-id`, nbkp reads public projects only, and
  each sync names its `owners`.
- **nbkp does not look for a token elsewhere**, such as in the setup of `glab`.
- **The server must be at the root of its host**: an address with a path is refused."""

_FORGEJO_SERVICE_NOTES = """\
```yaml
services:
  codeberg:
    type: forgejo
    url: https://codeberg.org
    credential-id: codeberg-token
```

[How to create the token](usage.md#forgejo).

- **It is optional.** Without a `credential-id`, nbkp reads public repositories only,
  and each sync names its `owners`.
- **nbkp does not look for a token elsewhere**, such as in the setup of `tea`.
- **The server must be at the root of its host**: an address with a path is refused.
- **The address starts with `https://`**, or the token would travel in clear. Only a
  server on the same computer may have `http://localhost` or `http://127.0.0.1`.
- **Gitea is not supported.** Forgejo started as a copy of it, and the two still have
  much of their API in common, but nbkp is not tested with Gitea."""

_FORGE_SYNC_NOTES = """\
A forge sync has `type: forge`. A forge is a server that hosts git repositories, such as
GitHub, GitLab or Forgejo. Its `source` is a service, whose `type` says which. The sync
mirrors every repository of an account, so a new one needs no change in the
configuration:

```yaml
syncs:
  github-repos:
    type: forge
    source: my-github
    destination: github-mirrors
    owners: [iglootools]
    exclude: ["*-archive"]
```

- **It needs the `forge` extra**: `uv tool install 'nbkp[forge]'`.
- **This machine asks the forge for the list, and the host that holds the destination
  runs `git`.** So a remote host needs `git` and `ssh`, and `git-lfs` if a repository
  uses it.
- **git signs in with that host's SSH key**, which your account on the forge must have.
  nbkp cannot answer a prompt, so:
  - A key that has a passphrase must be in an SSH agent. For a remote destination, that
    can be the agent of this machine, with `forward-agent` on the SSH endpoint.
  - The forge must be a known host: run `ssh -T git@github.com` once, for GitHub.
  - A server of your own may take SSH on another port or host. Its service then needs an
    `ssh-url`.
  - Preflight checks both. An organization that uses single sign-on must have authorized
    the key too.
- **`protocol: https` uses the token instead**, for a host without a key, or for public
  repositories without any sign-in.
- **What it mirrors is what the token can see.** A user in `owners` other than the
  token's own gives public repositories only. Without a token, so does every owner.
- **On GitLab, an owner can be a group**, written `group/subgroup` when it is inside
  another. Its subgroups are mirrored with it, but not the projects that other groups
  share with it. Without a token, GitLab does not say which projects of a user are
  forks, so a sync with `forks: false` then fails.
- **Mirrors work as those of a [git sync](#syncsslug--git-sync)**: they follow their
  repository, and are kept once it is gone. A renamed repository gets a new mirror, and
  the old one is kept.
- **They are filed under `github.com/<owner>/<name>.git`**, or under `<name>.git` with
  `layout: flat`. That one takes a single owner, since two may have repositories of the
  same name. The subgroups of a GitLab group stay, as `<subgroup>/<name>.git`.
- **Changing the layout clones everything again**, and the old mirrors are kept beside
  the new ones. To avoid that, first move the mirrors in `staging/`, or in the endpoint
  itself when it has no snapshots.
- **The token stays on this machine**, unless `protocol` is `https`: a remote
  destination then needs `allow-remote: true`. Without it, a sync whose service has no
  `credential-id` leaves the token of the environment unused.
- **When the forge does not answer, the sync is skipped**, like one whose drive is
  absent. When it refuses the token, such as one that expired, that is an error.
- **Wikis are mirrored too**, each beside its repository, as `<name>.wiki.git`.
  - Most forges do not say whether a wiki has a page, so each repository whose wiki is
    turned on takes one more connection. `wikis: false` avoids that.
  - A wiki that the sync may not read looks like one that does not exist. The output of
    the run names the repositories without one.
  - The wiki of a GitLab group is not mirrored, nor that of a project whose repository
    is turned off.
- **Issues, pull request discussions and releases are not mirrored.** The
  [LFS files](#syncsslug--git-sync) of a repository are.
- **On a remote host, about a thousand repositories fit in one sync.** For more, split
  the owners into several syncs.
- `nbkp sh` does not support forge syncs yet."""

_RCLONE_SERVICE_NOTES = """\
```yaml
services:
  my-drive:
    type: rclone
    remote: drive
    credential-id: rclone-config
```

**rclone keeps the account's credentials, and nbkp only the password that opens them.**
[How to set up both](usage.md#cloud-storage-with-rclone).

A `credential-id` makes nbkp insist that the configuration is encrypted. Without one,
nbkp takes rclone's configuration as it is. Then its secrets may be in clear text.

**nbkp can have an rclone configuration of its own,** apart from the one you use by
hand: set `config-file`. `~` is the home directory of the user that the sync runs as, on
the host that runs it. It is used even when `RCLONE_CONFIG` names another one.

##### Which rclone configurations can be sent

A sync of a remote volume runs rclone on that host. `send-config-file: true` has nbkp
send `config-file` there, instead of you setting it up on that host and copying it again
after each change:

```yaml
services:
  my-bucket:
    type: rclone
    remote: b2
    config-file: ~/.config/nbkp/rclone-nas.conf
    send-config-file: true
    credential-id: rclone-nas-config
```

The host gets a copy for each rclone command, which is deleted when the command ends,
also when the run is interrupted. If the host crashes meanwhile, a copy can stay behind
in its directory for temporary files, still encrypted. A sync of a local volume uses the
file where it is.

nbkp refuses to send:

| What | Why |
|---|---|
| A file that is not encrypted | Its secrets would be on that host in clear |
| A file with a remote that renews its sign-in | See below |
| Any file, for a sync without `allow-remote: true` | Its password goes along |

**Remotes that renew their sign-in cannot be sent.** rclone saves the new sign-in in its
configuration, so here it would be lost with the copy. Some providers accept the old one
only once, and the remote would stop working. This concerns:

- every remote with a `token`: Google Drive, OneDrive, Dropbox, Box, pCloud and the
  others where `rclone config` opens a browser
- Proton Drive, iCloud Drive, Internxt and PikPak

Remotes that use a key or a password can be sent, such as B2, S3, SFTP, WebDAV and MEGA,
or Google Drive with a service account. For the others, set up rclone on the host, and
leave `send-config-file` out. One such remote is enough to refuse the file, even if the
sync uses another one.

**The host can open every remote of the file**, since it gets the whole file and its
password. Give each host a file of its own, with only the remotes its syncs use.
Addresses in it are those the host sees: `localhost` is that host.

[A command sync](#which-files-a-command-can-be-sent) can send files too. No other sync
can. For a database, `~/.pgpass` and `~/.my.cnf` hold
passwords in clear: use `credential-id`. For git, set up keys and credential helpers on
the host.

##### What an rclone remote needs

**It must not lead to a folder of the host that runs the sync**, be it a remote of type
`local`, or an alias, `crypt` or `union` of a path. That would hide
from the config which volume the sync depends on.
`nbkp preflight check` and each run read rclone's configuration, and refuse such a
remote. Make the folder a sync endpoint instead, and the sync an rsync one.

**The folder of the remote itself must exist,** such as `Photos` for an alias of
`drive:Photos`. When it does not, the sync fails before anything runs: the folder may
have been renamed or moved, and an export would then fill a new one. Create the folder
of a new remote with `rclone mkdir <remote>:`. `nbkp init`
creates that of the `path` of an export.

**The folder of each sync needs an id,** in a `.nbkp-dst` for an export and a
`.nbkp-src` for an import. Without it, or with another id than `nbkp.lock` has, the
sync fails before anything runs. Two exports can have the same folder when
[no file passes the filters of both](domain.md#two-syncs-in-one-folder).
`nbkp init` gives the id, and
[asks first when an export would delete files](usage.md#the-folders-on-cloud-storage).
A service that is `read-only` needs none: `nbkp.lock` has the address of its folders.

**A remote may be on the WebDAV server of [MEGAcmd](https://github.com/meganz/MEGAcmd),**
which reaches MEGA. nbkp recognizes it by its answers. When MEGAcmd does not answer, or
MEGA cannot be reached, the sync is skipped, like one whose drive is absent.

**MEGAcmd can run anywhere that the host of the sync can reach:** on that host, in a
container or on another machine. It is yours to run: nbkp never starts, stops or calls
it, and only reaches its WebDAV server, through rclone. See
[how to run it as a service](service-examples/megacmd/README.md). When it is not on that
host, nbkp learns whether it reaches MEGA by creating and deleting an empty folder,
`.nbkp-health-check`, in the remote. Dry runs and `preflight check` do that too."""

_RCLONE_SYNC_NOTES = """\
An rclone sync has `type: rclone`. With a service as its `destination`, it
copies a sync endpoint there. With a service as its `source`, it copies the service's
files into a sync endpoint:

```yaml
syncs:
  photos-offsite:
    type: rclone
    source: photos
    destination: my-bucket
    path: my-bucket-name/photos
    filters: ["- *.tmp"]
    options: ["--bwlimit=2M"]
  drive-copy:
    type: rclone
    source: my-drive
    destination: drive-files
    path: ""
```

- **One side is made to match the other, deletions included**, with `rclone sync`. Give
  an export a folder of its own: whatever else is in there is deleted.
- **An export can start from a part of its source**: with `source-subdir: photos/2024`,
  the service gets `<album>/...` and not `photos/2024/<album>/...`. Several exports can
  each copy a part of one endpoint this way. When that directory is missing,
  the sync fails and deletes nothing.
- **An export keeps no older versions.** Turn on versioning at the provider, or keep
  what a run replaces or deletes with
  `options: ["--backup-dir=my-remote:my-bucket-name/replaced"]`.
- **An export reads the latest snapshot** of a source that has snapshots.
- **An import of an emptied folder deletes what was imported before.** One with a wrong
  `path` does not run, as the folder there has no id, or another one.
- **An import cannot go into an endpoint with hard-link snapshots**: see
  [what to do instead](#which-syncs-can-write-into-snapshots).
- **It runs on the host that holds the endpoint**, with that host's rclone and rclone
  configuration, or [a copy of the one
  here](#which-rclone-configurations-can-be-sent). The password reaches a remote host
  only with `allow-remote: true`.
- **When the service does not answer, the sync is skipped**, like one whose drive is
  absent. When rclone cannot open its configuration, or the service refuses, that is an
  error.
- **Symlinks are kept** as small files that end in `.rclonelink`, and are symlinks again
  after an import. `--copy-links` and `--skip-links` change that.
- **Owners, permissions and empty directories are not copied** by default. See rclone's
  `--metadata` and `--create-empty-src-dirs`.
- `nbkp sh` does not support rclone syncs yet."""

_RESTIC_SERVICE_NOTES = """\
```yaml
services:
  docs-cloud:
    type: restic
    repository: s3:https://s3.us-west-004.backblazeb2.com/my-bucket/docs
    credential-id: docs-restic
    credentials:
      AWS_ACCESS_KEY_ID: b2-key-id
      AWS_SECRET_ACCESS_KEY: b2-key
```

[How to set one up](usage.md#encrypted-backups-with-restic), which includes creating it
with `restic init`. nbkp does not create a missing repository: the address may be wrong.

**A run backs up to no other repository than before.** `nbkp.lock` has the id of the
repository, and `nbkp lock --sync` accepts another one.

- **Every storage of restic works**: `s3:`, `sftp:`, `rest:`, `azure:`, `gs:` and the
  others, each with [the variables it reads](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html).
  `rclone:<remote>:<path>` reaches any other storage, with the rclone and the
  configuration of the host that runs the sync.
- **For a repository on a volume, give `sync-endpoint`** and no `repository`
  ([example](#a-repository-on-a-volume)). A path in `repository` is refused, so
  that the config shows which volume the backup depends on.
- **A password in the address is refused.** For a REST server, use
  `RESTIC_REST_USERNAME` and `RESTIC_REST_PASSWORD`.
- **Several syncs can share a repository**, also of several machines. Data they have in
  common is stored once. Each only deletes its own snapshots, which restic finds by the
  slugs of the sync and of the volume: two machines must not have both in common.

##### A repository on a volume

The service names a sync endpoint, and the repository is the directory `repository`
there. So nbkp mounts the drive for the backup, and skips the sync when it is absent:

```yaml
volumes:
  usb-drive:
    type: local
    path: /mnt/usb-drive
sync-endpoints:
  docs:
    volume: laptop
    subdir: Documents
  docs-on-usb:
    volume: usb-drive
    subdir: docs-history
services:
  docs-on-drive:
    type: restic
    sync-endpoint: docs-on-usb   # so it is in /mnt/usb-drive/docs-history/repository
    credential-id: docs-restic
syncs:
  docs-to-drive:
    type: restic
    source: docs
    destination: docs-on-drive
```

- **The endpoint is for this repository alone.** Several syncs can back up to it, and no
  other sync writes there. One can read it, such as to copy the repository to a second
  drive, and then waits for all those backups.
- **It has no `snapshots`**, as the repository has its own history. The
  `in-place-snapshots` of its volume leave it out too.

##### What the storage can see

restic encrypts the content of files, their names, their folders and every other detail
of a snapshot, with the password of the repository. Whoever can read the storage only
sees:

- how many files the repository has, their sizes, and when each was written
- the name of the user and of the machine that ran `restic init`, and when, in the file
  below `keys/`. `restic key add --user <name> --host <name>` adds a key with other names,
  and `restic key remove` removes the first
- the address itself: the names of the bucket and of the folder"""  # noqa: E501 -- a link cannot wrap

_BORG_SERVICE_NOTES = """\
⚠️ **Borg 2 is a beta: do not make it your only backup.** The next beta may not read the
repository. [restic](#servicesslug--restic) is the one to rely on.

```yaml
services:
  docs-borg:
    type: borg
    repository: ssh://backup@nas.local//srv/borg/docs
    credential-id: docs-borg
```

[How to set one up](usage.md#encrypted-backups-with-borg-2), which includes creating it
with `borg repo-create`. nbkp does not create a missing repository: the address may be
wrong. The first run records the id of the repository in `nbkp.lock`, and nbkp then
backs up to no other one.

- **Every storage of Borg 2 works**: a volume, `ssh://` to a server that has Borg 2
  too, `sftp://`, `s3:`, `b2:`, `http://`, and `rclone:<remote>:<path>`. nbkp's tests
  back up to a volume, `ssh://`, `s3:` and `rclone:`.
- **After a host, `//` starts an absolute path**, and `/` one in the home directory.
- **For a repository on a volume, give `sync-endpoint`** and no `repository`, as
  [for restic](#a-repository-on-a-volume). A path in `repository` is refused.
- **A password or key in the address is refused.** For a bucket, use `credentials`:
  `{AWS_ACCESS_KEY_ID: my-key-id, AWS_SECRET_ACCESS_KEY: my-key}`.
- **Several syncs can share a repository**, also of several machines. Each only deletes
  its own archives, which have its slug for a name, the tag `nbkp`, and the slug of the
  volume for a host: two machines must not have both slugs in common.
- **A repository that moved opens without a question**, as the path of a drive can
  change."""

_BORG_RETENTION_NOTES = """\
Borg applies these rules, and not nbkp: each is the `--keep-*` option with its name of
[`borg prune`](https://borgbackup.readthedocs.io/en/master/usage/prune.html), and `last`
is `--keep`. Only the archives that this sync made count. At least one rule is needed:

- **The rules apply one after the other,** in the order of the table. A period from
  which one rule kept an archive does not count for the next ones, so the numbers add
  up: `{last: 3, daily: 7}` keeps 10 archives when there is one a day, the 3 newest and
  then one for each of the 7 days before.
- **Each rule keeps the last archive of its periods,** and only periods that have one
  count.
- **Until a rule has as many as it says, it also keeps the oldest one.**
- **No rule can follow one that is `all`,** as it would add nothing: `{daily: all,
  monthly: 12}` is an error.
- **Periods are in the time zone of the host** that runs the sync, also for archives
  made in another one.
- **There is no `within`.** Borg counts such a time from now, and not from the latest
  archive. After a long break, it would delete them all.
- **There is no `quarterly`.**"""

_BORG_SYNC_NOTES = """\
⚠️ **Borg 2 is a beta: do not make it your only backup.** nbkp says so at each check and
each run, and [why it is an experiment](related-projects.md#restic-or-borg-2).

A Borg sync has `type: borg`. It adds an archive of an endpoint to an encrypted Borg 2
repository:

```yaml
syncs:
  docs-to-borg:
    type: borg
    program: borg2
    source: docs
    destination: docs-borg
    exclude: ["*.tmp", "pp:cache"]
    retention-rules:
      daily: 30
      monthly: 12
```

- **It takes Borg 2.0.0b25 or later**, and is refused with an older one. nbkp is tested
  with that one, and a later beta may differ. Borg 1 is not supported.
- **Patterns are Borg's.** They start from what is backed up. `*.tmp` leaves these files
  out anywhere, `pp:cache` the directory `cache` at the top, `sh:**/cache` every one.
- **Without `retention-rules`, every archive is kept.** The
  [rules](#syncsslugretention-rules--borg) are Borg's own.
- **A backup that could not read some files fails**, and deletes no older archive.
- **An empty source is backed up like any other**, which restic refuses to do. Its
  [sentinel](features.md#volume-safety) is what tells that it is the right source.
- **It runs on the host that holds the source**, with that host's Borg. The passphrase
  reaches a remote host only with `allow-remote: true`.
- **When the storage does not answer, the sync is skipped.** A wrong passphrase, or a
  missing repository, is an error.
- **nbkp does not verify the repository**, nor restore from it: see
  [Encrypted backups, with Borg 2](usage.md#encrypted-backups-with-borg-2).
- `nbkp sh` does not support Borg syncs yet."""

_RESTIC_RETENTION_NOTES = """\
restic applies these rules, and not nbkp: each is the `--keep-*` option with its name of
[`restic forget`](https://restic.readthedocs.io/en/stable/060_forget.html). Only the
snapshots that this sync made count. At least one rule is needed:

- **A snapshot is kept when any rule keeps it.** `{last: 3, daily: 7}` keeps 7 snapshots
  when there is one a day, as the 3 newest count as days too.
- **Each rule keeps the last snapshot of its periods,** and only periods that have one
  count.
- **Until a rule has as many as it says, it also keeps the oldest one.**
- **`within` counts from the latest snapshot,** not from now. It does not take weeks:
  give `14d` for two.
- **Periods are in the time zone of the host** that made the snapshot.
- **There is no `quarterly`.**"""

_RESTIC_SYNC_NOTES = """\
A restic sync has `type: restic`. It adds a snapshot of an endpoint to an encrypted
restic repository:

```yaml
syncs:
  docs-to-cloud:
    type: restic
    source: docs
    destination: docs-cloud
    exclude: ["*.tmp", "/cache"]
    retention-rules:
      within: 7d
      daily: 30
      monthly: 12
```

- **Without `retention-rules`, every snapshot is kept.** With them, restic deletes the
  other snapshots of this sync after each backup, and the data that no snapshot needs.
  The [rules](#syncsslugretention-rules--restic) are restic's own, and differ a little
  from those of a sync endpoint.
- **It reads the latest snapshot** of a source that has snapshots.
- **A backup that could not read some files fails.** What it could read is kept in a
  snapshot, and no older one is deleted.
- **A source that is empty fails**, and changes nothing.
- **It runs on the host that holds the source**, with that host's restic. The password
  and the keys reach a remote host only with `allow-remote: true`.
- **When the storage does not answer, the sync is skipped**, like one whose drive is
  absent. A wrong password or key, or a missing repository, is an error.
- **To restore**, use restic: see
  [Use a service by hand](usage.md#use-a-service-by-hand).
- **nbkp does not verify the repository.** Run `restic check --read-data-subset=5%` from
  time to time, in the same way.
- `nbkp sh` does not support restic syncs yet."""

_DATABASE_SERVICE_NOTES = """\
```yaml
services:
  app-db:
    type: postgresql
    user: nbkp
    credential-id: app-db
```

[How to create a user that can only read](usage.md#databases), and store its password.
nbkp hands the password to the tools in the environment of their processes, and writes
it to no file. MySQL's and MariaDB's tools prefer a password in `~/.my.cnf` on that
host, if there is one. Settings nbkp has no field for, such as TLS, go into the tools'
own configuration files."""

_DATABASE_SYNC_NOTES = """\
A database sync has `type: database`. It dumps the databases of a server, or SQLite
files, each into a file of its own:

```yaml
syncs:
  app-dump:
    type: database
    source: app-db
    destination: db-dumps
  home-assistant:
    type: database
    source: home-assistant
    databases: [home-assistant_v2.db]
    destination: ha-dumps
```

| Database | Tools the host needs | Restore with |
|---|---|---|
| PostgreSQL | `pg_dump`, `pg_dumpall`, `psql`, `pg_isready` | `pg_restore --create` |
| MySQL | `mysqldump`, `mysql` | `mysql` |
| MariaDB | `mariadb-dump`, `mariadb` | `mariadb` |
| SQLite | `sqlite3` | a copy |

- **Each dump is named after its database**: `<name>.dump` for PostgreSQL, `<name>.sql`
  for MySQL and MariaDB, and the path of the original file for SQLite. PostgreSQL's
  roles are in `roles.sql`: restore them first, with `psql`.
- **The tools run on the host that holds the destination.** The password reaches a
  remote host only with `allow-remote: true`.
- **A dump is consistent, while the database stays in use.** For MySQL and MariaDB that
  is true of InnoDB tables only, and nbkp warns when there are MyISAM or Aria ones.
- **A dump that fails leaves the last good one**, and does not stop the others. The sync
  then fails.
- **A database that is gone keeps its last dump**, except in hard-link snapshots, which
  hold only what their run dumped.
- **PostgreSQL's roles are dumped with the hashes of their passwords**, which takes a
  superuser or a user with `pg_read_all_data`. Set `roles: false` where the user may not
  read them, as with most hosted servers.
- **`pg_dump` must be at least as recent as the server.**
- **MySQL and MariaDB accounts are not dumped**, nor any other of the server's own
  databases.
- **When the server does not answer, the sync is skipped**, like one whose drive is
  absent. When it refuses the password, that is an error.
- **Dumps can be read by their owner only** (`0600`), since they hold all the data.
- `nbkp sh` does not support database syncs yet."""

_COMMAND_SYNC_NOTES = """\
A command sync has `type: command`, and runs a program of yours where nbkp has no
engine for the job:

```yaml
syncs:
  photos-to-archive:
    type: command
    source: photos
    destination: archive
    command: [archiver, create, --into, "{destination}", "{source}"]
    dry-run-args: [--dry-run]
  calendar:
    type: command
    destination: calendar
    command: [vdirsyncer, sync]
    available-when: [nc, -z, dav.example.com, "443"]
    credentials:
      DAV_PASSWORD: dav-password
```

- **It runs on the host that holds the endpoints**, over SSH when that is a remote
  one, so both endpoints must be on the same host. A sync may have only a source, for
  a command that sends data elsewhere, or only a destination, for one that fetches it.
- **No shell runs it**: a pipe, a `*` or a `$VARIABLE` means nothing. For those, make
  the command `[sh, -c, "…"]`.
- **`{source}`** becomes `latest/` when the source has snapshots, and
  **`{destination}`** becomes `staging/` when it has snapshots. A
  destination with hard-link snapshots is refused: see
  [what to do instead](#which-syncs-can-write-into-snapshots).
- **It succeeds when it exits with 0.** It must leave the `.nbkp-src` and `.nbkp-dst`
  files alone: the sync fails when one is gone afterwards.
- **`available-when` says whether it can run now**, as sentinels do for a drive. It
  runs before the syncs, on the same host and with the same placeholders, and when it
  fails the sync is skipped, along with those that depend on it. Dry runs and
  `preflight check` run it too, so it must change nothing. Test only that the service
  answers: one that refuses a password is a problem to report, not to skip.
- **Do not put a password in `command`.** It would be stored in clear in the
  configuration file, and visible to the other users of the host while the command runs.
  Use `credentials`.
- **`credentials` gives the command secrets as environment variables.** [How to
  store them](usage.md#store-a-secret). Only that command gets them, and they are
  replaced by `***` if the command prints them. A program that
  wants a file or an argument can be wrapped, still without showing the secret, in
  `[sh, -c, "…"]`.
- **A secret does not leave this machine** unless the sync has `allow-remote: true`:
  on a remote host, whoever controls the host could read it. Prefer a token that can
  only read what is backed up. `available-when` never gets the secrets.
- **`config-files` gives the command files of the machine that runs nbkp**, each by its
  path in an environment variable. For a local volume, that is the file itself. A remote
  host gets [a copy](#which-files-a-command-can-be-sent). When a file is missing,
  the sync is not run, and the others are. `available-when` does not get them.
- `nbkp sh` does not support command syncs yet, and refuses a configuration that has
  an enabled one.

##### Which files a command can be sent

```yaml
syncs:
  calendar:
    type: command
    destination: nas-calendar
    command: [vdirsyncer, sync]
    config-files:
      VDIRSYNCER_CONFIG: ~/.config/vdirsyncer/config
    credentials:
      DAV_PASSWORD: dav-password
    allow-remote: true
```

Send only a file that holds no secret, or that is encrypted, such as rclone's own
configuration. **nbkp cannot tell, and does not check.** Keep the secrets in
`credentials`, and have the file take them from there if the tool can: here, with
`password.fetch = ["command", "printenv", "DAV_PASSWORD"]`. A program that wants the
path as an argument can be wrapped: `[sh, -c, 'exec tool --config "$CONF"']`.

- **The copy is deleted when the command ends**, also when the run is interrupted. If
  the host crashes meanwhile, it stays behind in the directory for temporary files,
  where only your user and root can read it.
- **What the command writes to the copy is lost.** Do not send a file that the tool
  changes, such as one where it saves a renewed sign-in.
- **Only text files can be sent**, and paths in them are those of the remote host. A
  file that one includes is not sent along.
- **The sync needs `allow-remote: true`**, as for a credential."""

_RSYNC_OPTIONS_NOTES = """\
Default rsync flags (when `default-options-override` is not set):

```
-a --delete --delete-excluded --partial-dir=.rsync-partial --safe-links
```

The sentinel filters `--filter=H .nbkp-*` and `--filter=P .nbkp-*` follow them
in every sync, with or without `default-options-override`: they keep rsync from
copying the source's sentinels or deleting the destination's."""


def _system_files_section() -> str:
    """Return the section that lists every system file the presets leave out."""

    def names(patterns: tuple[str, ...]) -> str:
        return ", ".join(f"`{pattern}`" for pattern in patterns)

    table = render_table(
        ("Preset", "Left out everywhere", "Left out at the root of a volume"),
        (
            (f"`{preset}`", names(files.anywhere), names(files.at_root))
            for preset, files in SYSTEM_FILES.items()
        ),
    )
    return _blocks(_SYSTEM_FILES_INTRO, table, _SYSTEM_FILES_NOTES)


_SYSTEM_FILES_INTRO = """\
#### System files

Rsync, rclone, restic and Borg syncs leave out what macOS, Linux and Windows keep on a
drive for themselves. Every preset applies by default, as a drive may have been in any
computer. `system-filters` chooses which do:

```yaml
system-filters: [macos]   # only what macOS makes
system-filters: []        # copy everything
```

A name that ends in `/` is a directory."""

_SYSTEM_FILES_NOTES = """\
- **The root of a volume** is that of a sync endpoint without `subdir`. Deeper, a folder
  with one of those names is yours, and is copied.
- **At a destination**, rsync leaves alone what is at the root of the volume, and
  deletes what is left out everywhere, so that an older backup is cleaned up. rclone
  deletes neither.
- **They come before `filters`**, and the first rule that matches wins. So a rule of
  yours cannot bring back one of these: take its preset out of `system-filters`.
- **`reflink` in-place snapshots of a whole volume** have none of what is at its root,
  whatever `system-filters` says.
- **Two kinds of files are copied**, although such lists often have them. The `._*`
  files that macOS makes on some drives hold tags and other data of your files.
  Temporary files of applications, such as `*.tmp` or `*~`, may hold work that is
  nowhere else. Leave them out with `filters` if you do not need them."""

_FILTERS_SECTION = """\
#### Filters

Filters can be specified as structured rules or raw rsync filter strings, mixed freely:

```yaml
filters:
  # Structured include/exclude rules
  - include: "*.jpg"          # becomes "+ *.jpg"
  - exclude: "*.tmp"          # becomes "- *.tmp"

  # Merge: read rules from an external file (applied globally)
  - merge: /etc/nbkp/extra-rules.txt
  - merge: ~/my-rules.txt    # tilde is expanded

  # Dir-merge: per-directory filter files (rsync discovers them as it walks the tree)
  - dir-merge: .rsync-filter

  # Dir-merge with exclude-self: equivalent to rsync's -FF
  # (use per-directory filters, but don't transfer the filter files themselves)
  - dir-merge:
      path: .rsync-filter
      exclude-self: true

  # Raw rsync filter strings (for advanced modifiers like ,e or ,n)
  - "H .git"                  # hide .git from transfer
  - "- __pycache__/"          # exclude __pycache__
  - "dir-merge,e /.rsync-filter"  # dir-merge, minus the filter file itself
```

**`merge`** reads a file of filter rules once and applies them at the point where they
appear in the list. Tilde (`~`) is expanded in merge paths.

`filter-file` is similar, but is always appended after all inline filters, while
`merge` respects its position in the list.

Neither is accepted on a remote-to-remote sync, whose rsync runs on the server. Write
those rules inline, or use `dir-merge`.

**`dir-merge`** tells rsync to look for the named file in each directory as it walks the
source tree. Rules from each file apply only to that directory and its subdirectories.
The `exclude-self` option appends a `- <filename>` rule to prevent the filter files from
being transferred (equivalent to rsync's `-FF` flag). Dir-merge paths are not
tilde-expanded (they are relative filenames resolved by rsync per-directory).

Each structured rule is a mapping with exactly one key: `{include: "*.jpg", exclude:
"*"}` is rejected rather than read as one of its rules. Write two list items instead.

Filters are applied in order as `--filter=RULE` arguments, and the first rule that
matches a file wins. nbkp's own come first: those for its sentinels, then those for
[system files](#system-files). Yours are added to them, the inline ones before those of
`filter-file`.

A rule that clears the ones before it, `!` or `clear`, is rejected: it would also clear
those that keep rsync from deleting the `.nbkp-*` files, and later syncs would be
skipped. nbkp does not look inside the files that `filter-file` and `merge` name, so do
not write one there. In a `dir-merge` file it does no harm."""


def _blocks(*parts: str) -> str:
    """Join Markdown blocks with a blank line between each."""
    return "\n\n".join(parts)


def _table_section(heading: str, model: type[BaseModel], *notes: str) -> str:
    return _blocks(f"#### {heading}", generate_table(model), *notes)


def _ssh_endpoints_section() -> str:
    return _blocks(
        _table_section(
            "`ssh-endpoints.<slug>` — SSH Endpoint",
            SshEndpoint,
            _SSH_ENDPOINT_NOTES,
        ),
        "---",
        _table_section(
            "`connection-options` — SSH Connection Options",
            SshConnectionOptions,
        ),
    )


def _volumes_section() -> str:
    return _blocks(
        _table_section(
            "`volumes.<slug>` — Local Volume",
            LocalVolume,
            _LOCAL_VOLUME_NOTES,
        ),
        _table_section("`volumes.<slug>` — Remote Volume", RemoteVolume),
        "---",
        _table_section(
            "`volumes.<slug>.in-place-snapshots`",
            VolumeInPlaceSnapshotsConfig,
            _IN_PLACE_SNAPSHOTS_NOTES,
        ),
        "---",
        _blocks("#### `mount` — Mount Config", _MOUNT_CONFIG_NOTES),
        _table_section(
            "`mount` with `engine: udisks`",
            UdisksMountConfig,
            _UDISKS_NOTES,
        ),
        _table_section("`drive` — Drive Description", DriveConfig),
        _table_section("`mount` with `engine: apfs`", ApfsMountConfig),
        _table_section("`drive` with `engine: apfs`", NewVolumeConfig),
        _table_section("`mount` with `engine: disk-image`", DiskImageMountConfig),
        _table_section("`mount` with `engine: veracrypt`", VeraCryptMountConfig),
        _table_section(
            "`drive` with `engine: disk-image` or `veracrypt`",
            NewImageConfig,
        ),
        _table_section("`mount` with `engine: gocryptfs`", GocryptfsMountConfig),
        _table_section("`mount` with `engine: fscrypt`", FscryptMountConfig),
        _table_section(
            "`encryption` — LUKS Encryption Config",
            LuksEncryptionConfig,
            _LUKS_ENCRYPTION_NOTES,
        ),
        _table_section(
            "`encryption` — VeraCrypt Encryption Config",
            VeraCryptEncryptionConfig,
        ),
        "---",
        _CREDENTIAL_PROVIDER_NOTES,
    )


def _sync_endpoints_section() -> str:
    return _blocks(
        _table_section(
            "`sync-endpoints.<slug>` — Sync Endpoint",
            SyncEndpoint,
            _SYNC_ENDPOINT_NOTES,
        ),
        "---",
        _table_section(
            "`sync-endpoints.<slug>.snapshots`",
            SnapshotsConfig,
            _SNAPSHOT_NOTES.replace("{staging}", _staging_engines()),
        ),
        "---",
        _table_section(
            "`sync-endpoints.<slug>.snapshots.retention-rules`",
            RetentionConfig,
            _RETENTION_NOTES,
        ),
        "---",
        _table_section(
            "`sync-endpoints.<slug>.in-place-snapshots`",
            InPlaceSnapshotsConfig,
            _ENDPOINT_IN_PLACE_SNAPSHOTS_NOTES,
        ),
    )


def _staging_engines() -> str:
    """Return the snapshot engines that a sync writes into ``staging/`` for."""
    return ", ".join(
        f"`{engine}`"
        for engine in get_args(SnapshotEngine)
        if describe(engine).create_snapshot is not None
    )


def _services_section() -> str:
    return _blocks(
        _table_section(
            "`services.<slug>` — GitHub",
            GithubService,
            _GITHUB_SERVICE_NOTES,
        ),
        "---",
        _table_section(
            "`services.<slug>` — GitLab",
            GitlabService,
            _GITLAB_SERVICE_NOTES,
        ),
        "---",
        _table_section(
            "`services.<slug>` — Forgejo",
            ForgejoService,
            _FORGEJO_SERVICE_NOTES,
        ),
        "---",
        _table_section(
            "`services.<slug>` — rclone",
            RcloneService,
            _RCLONE_SERVICE_NOTES,
        ),
        "---",
        _table_section(
            "`services.<slug>` — restic",
            ResticService,
            _RESTIC_SERVICE_NOTES,
        ),
        "---",
        _table_section(
            "`services.<slug>` — Borg 2",
            BorgService,
            _BORG_SERVICE_NOTES,
        ),
        "---",
        _table_section(
            "`services.<slug>` — Database Server",
            DatabaseService,
            _DATABASE_SERVICE_NOTES,
        ),
    )


def _routes_section() -> str:
    """Return the section that says what each type of sync copies, from its model."""
    return _blocks(
        "#### What Each Type of Sync Copies",
        "`source` and `destination` are each the slug of a sync endpoint, or of a"
        " service whose `type` is one of those that the sync reads or writes:",
        render_table(
            ("`type` of the sync", "`source`", "`destination`"),
            [
                (
                    f"`{model.model_fields['type'].default}`",
                    _end_kinds(route.sources),
                    _end_kinds(route.destinations),
                )
                for model in sync_models()
                if model is not InPlaceSnapshotSyncConfig
                for route in model.routes
            ],
        ),
    )


def _end_kinds(kinds: tuple[EndKind, ...]) -> str:
    services = [f"`{kind}`" for kind in kinds if kind not in {*Unserviced}]
    return " or ".join(
        [
            *(["a sync endpoint"] if Unserviced.SYNC_ENDPOINT in kinds else []),
            *([f"a service: {', '.join(services)}"] if services else []),
            *(["none"] if Unserviced.NOTHING in kinds else []),
        ],
    )


def _syncs_section() -> str:
    return _blocks(
        _routes_section(),
        "---",
        _table_section(
            "`syncs.<slug>` — Rsync Sync",
            RsyncSyncConfig,
            _SYNC_CONFIG_NOTES,
        ),
        "---",
        _table_section(
            "`rsync-options` — Rsync Options",
            RsyncOptions,
            _RSYNC_OPTIONS_NOTES,
        ),
        "---",
        _FILTERS_SECTION,
        _system_files_section(),
        "---",
        _table_section(
            "`syncs.<slug>` — Git Sync",
            GitSyncConfig,
            _GIT_SYNC_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>` — Forge Sync",
            ForgeSyncConfig,
            _FORGE_SYNC_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>` — rclone Sync",
            RcloneSyncConfig,
            _RCLONE_SYNC_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>` — restic Sync",
            ResticSyncConfig,
            _RESTIC_SYNC_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>.retention-rules` — restic",
            ResticRetentionConfig,
            _RESTIC_RETENTION_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>` — Borg Sync",
            BorgSyncConfig,
            _BORG_SYNC_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>.retention-rules` — Borg",
            BorgRetentionConfig,
            _BORG_RETENTION_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>` — Database Sync",
            DatabaseSyncConfig,
            _DATABASE_SYNC_NOTES,
        ),
        "---",
        _table_section(
            "`syncs.<slug>` — Command Sync",
            CommandSyncConfig,
            _COMMAND_SYNC_NOTES,
        ),
    )


def render_sections() -> dict[str, str]:
    """Return the Markdown of each generated section, by the name in its markers."""
    return {
        "CONFIGREF:TOP_LEVEL": _TOP_LEVEL_STRUCTURE,
        "CONFIGREF:SSH_ENDPOINTS": _ssh_endpoints_section(),
        "CONFIGREF:VOLUMES": _volumes_section(),
        "CONFIGREF:SYNC_ENDPOINTS": _sync_endpoints_section(),
        "CONFIGREF:SERVICES": _services_section(),
        "CONFIGREF:SYNCS": _syncs_section(),
        "CONFIGREF:VALIDATION_RULES": generate_rules(),
    }
