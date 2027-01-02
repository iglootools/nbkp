# Tutorials

For someone who wants to learn nbkp by setting up a backup from start to finish.
Each tutorial goes through a config of [config-examples/](../config-examples/),
and ends with a backup that runs. For one task rather than a whole setup, go to
[usage.md](../usage.md).

## To see what nbkp can do

- [demo.md](demo.md) — learn what nbkp does with most kinds of syncs, drives and
  snapshots, on a backup server in Docker that one command starts, with or
  without special rights

## A first backup

- [home-nas.md](home-nas.md) — learn to back up a laptop to a NAS and a USB
  drive, at home and on the road
- [encrypted-drives.md](encrypted-drives.md) — learn to back up a Linux laptop
  to external drives, which nbkp unlocks for the run
- [veracrypt-volumes.md](veracrypt-volumes.md) — learn to back up a VeraCrypt
  volume of a Mac to others on a Linux server
- [borg-server.md](borg-server.md) — learn to back up a laptop to a server that
  refuses to delete anything, with Borg 2, a beta

## Several places that feed each other

- [services-and-cloud.md](services-and-cloud.md) — learn to bring documents,
  GitHub repositories and a database onto one drive, and send them on to a NAS
  and the cloud
- [multi-hop-chain.md](multi-hop-chain.md) — learn to chain backups through a
  server behind a bastion, and what happens when a step fails

## A job to run once

- [restic-borg-migration.md](restic-borg-migration.md) — learn to move a backup
  from restic to Borg 2 or back, through a folder with snapshots

## A whole household

- [raspberry-pi-hub.md](raspberry-pi-hub.md) — learn to back up a laptop, its
  USB drives and your GitHub repositories to encrypted drives on a Raspberry Pi,
  and to the cloud

## Photos

- [mega.md](mega.md) — learn to copy photos to a second drive and to MEGA, in
  one account or in folders that several accounts share

## Documents in the cloud, encrypted

Each starts with the limits of its provider, and ends with getting the documents
back:

- [restic-b2.md](restic-b2.md) — learn to keep older versions on Backblaze B2,
  with restic
- [restic-mega.md](restic-mega.md) — learn to keep older versions in a free MEGA
  account, with restic
- [rclone-crypt-kdrive.md](rclone-crypt-kdrive.md) — learn to keep one copy on
  Infomaniak's kDrive, with rclone `crypt`
- [rclone-crypt-mega.md](rclone-crypt-mega.md) — learn to keep one copy in a
  free MEGA account, with rclone `crypt`
