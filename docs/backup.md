# Backup, restore, upgrades, status and doctor

Plan Task 8.2, and Task 8.1 for upgrades. The design choices recorded here were made autonomously on 2026-11-18 (Task 8.2) and on 2026-11-19 (Task 8.1) and are pending the owner's review (`docs/plan.md`, the notes under Tasks 8.1 and 8.2).

Every command below is one `docker compose` command, run in the folder that holds `compose.yaml`. A release names its images with `--env-file images.lock`; a development checkout uses `--env-file dev.env` instead. The examples use `images.lock`.

| To do this | Run this |
|---|---|
| Back up | `docker compose --env-file images.lock --profile tools run --rm backup` |
| List the archives | `docker compose --env-file images.lock --profile tools run --rm -T archive list` |
| Copy an archive out | `docker compose --env-file images.lock --profile tools run --rm -T archive get <archive> > <archive>` |
| Copy an archive in | `docker compose --env-file images.lock --profile tools run --rm -T archive put <archive> < <archive>` |
| Restore, step 1 | `BP_RESTORE_FILE=<archive> docker compose --env-file images.lock --profile tools run --rm restore` |
| Restore, step 2 | `docker compose --env-file images.lock --profile tools run --rm restore-stores` |
| See every light | `docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status` |
| Check the install | `docker compose --env-file images.lock --profile tools run --rm doctor` |
| Upgrade (after `pull`) | `docker compose --env-file images.lock --profile upgrade up -d` |

Compose prints its own lines about the containers it starts before and between the lines shown in this document. The lines shown here are the ones `bp` prints; they are pinned by the offline tests (`tests/unit/test_backup_archive.py`, `tests/unit/test_bp_status.py`). Compose's own lines were not recorded from a real run when this was written.

## How it works

No container of the stack can read every volume, none runs as root, and none can start another. So each volume's owner saves and restores its own data: a one-shot container with that owner's user id, behind the compose profile `tools`, which `docker compose up -d` never starts. Compose chains the one-shots.

What is saved is one table in the init image, `images/init/rootfs/opt/bp/etc/backup-table`: one row per service that keeps data and one row per volume. A service that writes a second volume names that volume's row `<service>-<what>`, for example `bphome-approvals`. `bp` holds no service name of its own. A compose volume or a service without a row fails the offline suite (`tests/unit/test_backup_table.py`).

While a run is open its parts are in `.staging` (backup) or `.restore` (restore) of the same volume: 0640 with group 7020, except the part that holds every secret, which is 0600 in a folder only user 7000 can open.

The archives live in the named volume `backups`. Its root belongs to user 7000 and group 7020 with mode 2770, and every archive is mode 0600, owned by user 7000. Only the one-shots of the `tools` profile, and those of the `upgrade` profile (the backup before an upgrade, below), mount the volume, and only they carry group 7020. No other service mounts it. That includes `init` and `firststart`: they run as user 7000 on every start, and with the volume mounted they could read every archive. `doctor` makes the bind-mount check of the volume instead.

## What is in an archive

An archive is named `bp-<version>-<UTC time>.tar.zst`, for example `bp-1.4.0-20261118T110640Z.tar.zst`. It is a zstd-compressed tar. Its first member is `manifest.json`; every other member is `parts/<service>/<file>`, and the manifest lists each with its size and SHA-256.

| Row | What is saved | How |
|---|---|---|
| `init` | the `secrets` volume: every secret of the stack | every file and folder, read by user 7000 |
| `postgres` | every database that takes connections | one `pg_dump` in custom format per database, over the internal network, from a one-shot on the pinned Postgres image |
| `qdrant` | every collection | one snapshot per collection through Qdrant's API, fetched and deleted one at a time |
| `event-router` | the `event-router-data` volume: `dlq.sqlite` and `archives/` | files; each SQLite database goes through SQLite's online backup, so a running router is safe. If SQLite cannot open the database read-only and a `-wal`, `-shm` or `-journal` file is beside it, the backup stops and names the file: a read without SQLite's locks could save a torn copy |
| `bphome` | the `bphome-data` volume: the admin record, the Ollama address, the audit log, the sign-in counters, the history of up to eight projects (`project-history-0.json` to `-7.json`) | every file and folder, read by user 7108 |
| `workspace` | the `work` volume: your projects | every file and folder, read by user 7400. The restore runs as 7400 with the root's group 7300 and bp's own group 7400, so it gives back both groups that the files in `work` have: the terminal writes as 7400:7400 |
| `metrics-engine` | the `metrics-engine-data` volume: its SQLite store | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7103 |
| `runtime-security` | the `runtime-security-data` volume: its SQLite databases and reports | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7102 |
| `authz-broker` | the `authz-broker-data` volume: the signed, hash-chained decision ledger (`ledger.db`), the live policy and the public node id. Its node key's seed is a secret, in the `init` row; the ledger only verifies against that seed's key, so the two are restored together | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7111 |
| `compliance` | the `compliance-data` volume: bpcd's SQLite ledger, its keys and documents | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7104 |
| `memory` | the `memory-data` volume: the proof engine's SQLite database and Ed25519 key pair. memory's memories are in Postgres (database `memory`) and Qdrant, saved by those rows | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7500 |

The manifest also records the format (`bp-backup/1`), the version of the data (`version`), the version that wrote the archive (`written_by`: the same, except in the archive the upgrade command makes, "Upgrades" below), the time, and every row that was not saved with its reason.

## What is not in an archive, and why

| Not saved | Why |
|---|---|
| `valkey-data` | Nothing built so far keeps data in Valkey that a restore needs. Which service will is not settled. Needs the owner. |
| `state` (the first-start markers, the data's version) | First start runs again on the restored stores and its steps are safe to repeat. It then records the image's version as the data's (Task 8.1), so a restore takes only an archive of its own version, or the archive its own release wrote of older data before an upgrade, whose version the restore records itself (below, "Go back"). |
| `postgres-data`, `qdrant-data` as raw folders | The dumps and snapshots cover them. A raw copy under a running store is not consistent. |
| `a2a-gateway`, `front` | They keep nothing on disk. |
| `docs-portal` | It keeps no state. It reads the documents in `work`, which the `workspace` row saves. |
| `project-state` | It keeps nothing on disk. It reads `work`, which the `workspace` row saves. |
| `memory-setup` | A one-shot with no volume. It makes memory's schema and collections again on every start, and they are in the `postgres` and `qdrant` rows. |
| `agent-economics`, `economics-setup` | They have no volume. Their records are the database `economics`, in the `postgres` row; the figures the Economics page shows are metrics-engine's, in its row. |
| `memory-dashboard` | It writes no file. It reads memory's stores, which the `postgres` and `qdrant` rows save. |
| `pre-init` | `init`'s twin (Task 8.1): it writes the same secrets, which the `init` row saves. |
| `ollama-relay` | It holds no secret and keeps no state. The Ollama address is in the file you give to `--env-file`. |
| `egress` | It keeps nothing on disk. Its allow-list is in the image. |
| `markdown-for-agents` | It keeps nothing on disk: no volume, its cache is in memory and its settings are in `compose.yaml`. |
| `claude-code` (the installed Claude Code) | `claude-install` downloads the pinned release again, from the image's lock, when it finds the volume empty. |
| `claude-config` (Claude Code's own directory, `/data/claude`, row `workspace-claude`) | The terminal writes its settings and plugins again on every start (`bp-claude-seed`, `bp-claude-plugins`), and you sign in again after a restore. Lost by a restore: Claude Code's sign-in, its history, its per-project memory, and governance's audit trail (`governance/audit.db`: since governance 0.5.0 prompts, tool inputs and results, with secrets masked by pattern; nothing removes old entries). Whether an archive should carry the sign-in and Claude Code's history is not settled. Needs the owner. |
| `workspace-home` (bp's home, `/home/bp`, row `workspace-home`) | What the shell and its tools make there. Your projects are in `work`, which the `workspace` row saves. Lost by a restore: `~/.gitconfig`, SSH keys made in the terminal, git credential helpers and the shell's history. After a restore, sign in to Claude Code again and make your git and SSH settings in `/home/bp` again. |
| `approval-requests` (the governance hook's requests, row `workspace-approvals`) | A request is the hook's question while it waits, and no hook waits on one after a restore. |
| `approval-decisions` (the governance decisions, row `bphome-approvals`) | A decision answers a request that the workspace's governance hook waits on, and no hook waits on one after a restore. Each decision's line is in the home app's audit log, which the `bphome` row saves. The volume also carries the approved PRDs and designs to the Terminal: the documents, images and approvals are in `bphome-data`, which that row saves, and the home app writes the approved ones here again when it starts. |
| `backups` | An archive never holds another archive. |
| A SQLite database's `-wal`, `-shm` and `-journal` files | SQLite's backup already read what they hold. |
| Postgres roles | `pg_dump` saves a database, not the server's roles. The roles the stack uses are made again from the restored secrets when Postgres initialises and when first start runs. A role that anything else created is not restored. |
| Anything under `/home/bp` | Not read by any command here. |

Three limits to know:

- **A file of `work` in another group of bp's is refused by the restore.** bp also has the groups 7401 (to read the installed Claude Code), 7108 (to read the governance decisions) and 7014 (its secrets directory). A file in `work` that bp moved to one of them (`chgrp`) is saved, but `restore` refuses it and restores nothing: it gives a file back only a group it is in, and `restore-workspace` has only 7300, 7400 and the tools' 7020. It is not given those three groups because each would let it read what that group guards. Give such a file back group 7400 (`chgrp 7400 <file>` in the terminal) before you back up.
- **A special file stops the backup.** If a saved volume holds a device, a FIFO or a socket, `backup` fails, names what it met, and writes no archive. So does a file that does not belong to the volume's own user. A restore never runs as root, so it could not put either back as it was.
- **The archive is not encrypted.** See `SECURITY.md`, "Backup and restore".
- **Restore goes only into fresh volumes.** It never merges into, or overwrites, an install that holds data.

Symbolic links are saved as links (review 1, finding 9; this reverses decision 4). Project folders in `work` often hold them, for example `node_modules/.bin`. The archive keeps the link's name and its target, never what it points at, and `restore` makes the same link again. A link whose target is absolute, or leaves the volume (`../../etc`), is stored as it is and never followed: the backup does not go through it, so nothing outside the volume is read, and the restore makes the link and writes nothing through it. A member of an archive below a link is refused before any volume is written. A file with several hard links comes back as separate files, one under each name; an archive that holds a hard link, a device or a FIFO is refused.

## Back up

```sh
docker compose --env-file images.lock --profile tools run --rm backup
```

The stack keeps running. Postgres and Qdrant must be healthy. The command ends with these lines (the name, the sizes and the hash are yours):

```
bp backup: wrote bp-1.4.0-20261118T110640Z.tar.zst (48211 bytes) to the backups volume
bp backup: sha256 6f1c...e2a9
bp backup: saved: init (secrets), postgres (postgres-data), qdrant (qdrant-data), event-router (event-router-data), bphome (bphome-data), workspace (work), metrics-engine (metrics-engine-data), runtime-security (runtime-security-data), authz-broker (authz-broker-data), compliance (compliance-data), memory (memory-data)
bp backup: not saved: valkey (valkey-data): nothing built so far keeps data in Valkey that a restore needs; which service will is not settled (docs/backup.md)
bp backup: not saved: bphome-approvals (approval-decisions): a decision answers a request the workspace's governance hook waits on, and no hook waits on one after a restore; each decision's line is in bphome's audit log, which the bphome row saves
bp backup: not saved: workspace-claude (claude-config): Claude Code's own directory, the sign-in included: the terminal writes its settings and plugins again on every start (bp-claude-seed, bp-claude-plugins) and you sign in again after a restore; whether an archive should carry the sign-in and Claude Code's history is not settled (docs/backup.md)
bp backup: not saved: workspace-home (workspace-home): bp's home: what the shell and its tools make there; your projects are in /work, which the workspace row saves
bp backup: not saved: workspace-approvals (approval-requests): a request is the governance hook's question while it waits, and no hook waits on one after a restore
bp backup: not saved: firststart (state): first start runs again on the restored stores and its steps are safe to repeat; the archive's manifest records the version
bp backup: not saved: claude-install (claude-code): the installed Claude Code: claude-install downloads the pinned release again, from the image's lock, when it finds the volume empty
bp backup: not saved: backup (backups): the archives live here
bp backup: the archive holds every secret of this install and is not encrypted; it is in the backups volume, which no service mounts. A copy taken out of the volume is yours to protect
```

If a one-shot fails, compose names it and no archive is written. Read that one-shot's own lines:

```sh
docker compose --env-file images.lock --profile tools logs backup-workspace
```

For a FIFO in `work` the line there is, for example:

```
bp export: cannot save /mnt/volumes/work: myproject/.cache/pipe is not a regular file, a folder or a symbolic link
```

A backup that was killed leaves a folder `.staging` and perhaps an unfinished file in the volume. The next backup removes them and says so, once nothing in `.staging` has been written for 120 seconds and no one-shot of the old run is at work:

```
bp backup: removed what an earlier, unfinished backup left: .staging
```

Until then the old run is taken to be still running, and a second backup is refused before it changes anything, so the parts of two runs are never mixed in one archive. Compose names `backup-begin` as the one-shot that failed; its log (`docker compose --env-file images.lock --profile tools logs backup-begin`) says:

```
bp backup: another backup is running: its parts were written 12 s ago. Wait for it to end; a run that was killed is cleared by the next backup once nothing of it was written for 120 s
```

A Postgres database that accepts no connections (`datallowconn` is false) cannot be dumped. The backup stops and says how many there are, rather than leave them out without a word; let each accept connections or drop it, then back up again. Template databases are not saved.

An archive is never overwritten.

## Copy an archive out, and back in

The archive is inside a Docker volume. To keep a copy elsewhere, write it to a file on the host. `-T` is needed: without it Docker would treat the archive as terminal text.

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive list
```

```
bp-1.4.0-20261118T110640Z.tar.zst  48211 bytes  2026-11-18T11:06:41Z
```

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive get bp-1.4.0-20261118T110640Z.tar.zst > bp-1.4.0-20261118T110640Z.tar.zst
```

```
bp archive: sent bp-1.4.0-20261118T110640Z.tar.zst (48211 bytes)
```

To put a file into the volume of this or another install:

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive put bp-1.4.0-20261118T110640Z.tar.zst < bp-1.4.0-20261118T110640Z.tar.zst
```

```
bp archive: stored bp-1.4.0-20261118T110640Z.tar.zst (48211 bytes) in the backups volume
bp archive: sha256 6f1c...e2a9
```

Compare that hash with the `sha256` line the backup printed. `put` never replaces an archive of the same name. An archive is named by its file name alone: letters, digits, `.`, `_`, `+` and `-`, ending in `.tar.zst`.

The copy on the host holds every secret of the install. Protect it as you would the install.

## Restore

Restore works on an install whose volumes are all empty: a new machine, or this one after its volumes were removed. Every target is checked first. If one holds anything, nothing is written anywhere.

**Restore only an archive you made yourself.** Use one that `backup` wrote on an install of yours and that has not been out of your hands since. Its SHA-256 shows that the archive is whole, not who made it. Whoever made the archive chooses everything the restored install holds: its secrets, its admin account, its data. It can also do more than that. The Postgres dumps are loaded as the database superuser, so a crafted dump runs SQL as the database superuser. Through that it can start a program in the Postgres container, as that container's user. Qdrant parses the snapshots. Compare the `sha256` line `restore` prints with the one your backup printed (`SECURITY.md`, "Backup and restore").

To restore onto the machine that made the backup, first copy the archive out (above). With Code Hardener installed, take it down first ([install.md](install.md), section 4), or Docker keeps the `work` volume it uses. Then remove the install's volumes. This deletes every volume, the `backups` volume and its archives included:

```sh
docker compose --env-file images.lock --profile tools down -v
```

Then:

1. Put the archive into the new `backups` volume (`archive put`, above).

2. Restore the files. Do not start the stack first: the stores read their passwords the first time they start, so the secrets must be back before that.

   ```sh
   BP_RESTORE_FILE=bp-1.4.0-20261118T110640Z.tar.zst docker compose --env-file images.lock --profile tools run --rm restore
   ```

   ```
   bp restore: bp-1.4.0-20261118T110640Z.tar.zst (version 1.4.0, written 2026-11-18T11:06:40Z)
   bp restore: sha256 6f1c...e2a9
   bp restore: restored: init (secrets), event-router (event-router-data), bphome (bphome-data), workspace (work), metrics-engine (metrics-engine-data), runtime-security (runtime-security-data), authz-broker (authz-broker-data), compliance (compliance-data), memory (memory-data)
   bp restore: fresh, and loaded next: postgres (postgres-data), qdrant (qdrant-data)
   bp restore: next: docker compose --env-file images.lock --profile tools run --rm restore-stores
   ```

3. Load the stores. Compose starts `pre-init`, Postgres, Qdrant and `restore-store-steps` for this, then the dumps and snapshots go in. `restore-store-steps` is first start's block for a restore: it runs the store steps, and it waits for `pre-init`, not for `init` (`init` refuses a restore of older data until its stores are loaded: "Go back", below).

   ```sh
   docker compose --env-file images.lock --profile tools run --rm restore-stores
   ```

   ```
   bp restore: loaded: postgres (postgres-data), qdrant (qdrant-data)
   bp restore: the restore of bp-1.4.0-20261118T110640Z.tar.zst is complete; start the stack: docker compose --env-file images.lock up -d
   ```

4. Start the stack.

   ```sh
   docker compose --env-file images.lock up -d
   ```

   Sign in with the password and authenticator of the install that made the backup.

### When restore refuses

Compose names the one-shot that stopped; its reason is in its log, for example `docker compose --env-file images.lock --profile tools logs restore-bphome`.

| Line in the log | Meaning |
|---|---|
| `the volume bphome-data is not fresh: it holds 2 entries (admin.json, audit.log). Restore only goes into fresh volumes; nothing was changed` | The install has data. No volume was written. |
| `nothing was written to secrets: the restore was refused for bphome (docker compose --env-file images.lock --profile tools logs restore-bphome)` | Another target was not fresh, so this one was left alone too. |
| `the archive gives myproject/notes.txt the group 7500; this restore is not in that group and cannot give it` | A file in the archive has a group the row's one-shot is not in, for example a file in `work` whose group is not 7300. It is found before any volume is written, and nothing was written. |
| `... was written by version 1.4.1, which is newer than this image (1.4.0)` | An archive from a newer release is never restored into an older one. |
| `... was written by version 1.3.0, which is older than this image (1.4.0); restore it with version 1.3.0, then upgrade` | Task 8.1: a restore does not migrate. Restore with the release that wrote the archive (its `compose.yaml` and `images.lock`), then upgrade ("Upgrades", below). |
| `... holds the data of version 1.3.0 and was written by version 1.4.0 before an upgrade; only version 1.4.0 restores it` | The archive of an upgrade is restored by the release whose backup table wrote it ("Go back", below). |
| `the state volume holds the version of other data ...`, `the state volume records a restore of another archive ...`, `the state volume is not fresh: it holds 1 entries besides the empty folder firststart (pre-upgrade) ...` | An archive of older data goes only into a fresh `state` volume as well: one that holds nothing but the empty folder `firststart`, which the init image makes. Nothing was written. |
| `... does not have the SHA-256 its manifest states`, `holds a symbolic link`, `an absolute name`, `'.' or '..' component`, `more members than its manifest lists`, `names no creation time in the form 2026-11-18T11:06:40Z` | The archive is damaged or was not made by `bp backup`. Nothing was unpacked. The manifest's version and time are printed only in the forms `bp backup` writes, so an archive cannot put text of its own on your terminal. |
| `restore-stores-postgres: the database app is not fresh (it holds 3 tables, views, indexes or sequences) ... nothing was loaded` | Step 2 found data in a store. |

A restore that was killed is run again with the same command, step 1 or step 2, whichever was running. Rows that were finished are skipped (their one-shot's log says so); a volume that was half written by this same archive is emptied and written again. In step 2, a database that was being loaded when the run was killed is removed and loaded again, and a Qdrant collection that was being loaded is loaded again; both were empty or absent when the restore began, so only what this restore put there is replaced. A database or collection that a restore of another archive was loading is refused.

## Upgrades

Plan Task 8.1. The choices were made autonomously on 2026-11-19 and are pending the owner's review (`docs/plan.md`, the note under Task 8.1).

Each image knows its version (`/opt/bp/etc/version`, from the build argument `BP_VERSION`), and the data knows its own: `/state/version` in the `state` volume. First start writes it only after every store step and every migration has succeeded. On every start, `pre-init` and `init` compare the two before any of their steps. Versions compare as semantic versions: by number, and a pre-release such as `1.4.0-rc.1` comes before `1.4.0`.

To upgrade, first stop the running release with its own files still in the folder. Keep the volumes: no `-v`.

```sh
docker compose --env-file images.lock down
```

Compose recreates only the containers whose image or settings changed. A container that is the same in both releases, Postgres for example, would keep running and writing through the backup that the upgrade takes first, and the backup would then miss what it wrote. Then put the new release's `compose.yaml` and `images.lock` in the folder, and:

```sh
docker compose --env-file images.lock pull
docker compose --env-file images.lock --profile upgrade up -d
```

The profile `upgrade` adds the one-shots that back the data up before the new release touches it. They run before `init`, which waits for them. You can use this command for every start. When there is nothing to upgrade, they end at once and save nothing. They still open a run in the `backups` volume (`.staging/run` and a `skip` mark, which the last one removes), and they clear what a killed backup left there. While a `bp backup` is running they refuse to open the run, so the command fails then: run it again when the backup has ended.

What starts in which order: `pre-init` first (on older data it runs none of its steps), then Postgres and Qdrant, then the backup one-shots, then `init`, then first start, then everything else. Postgres and Qdrant must be running for the backup to read them, so they are the only services that start on older data before it is backed up (`SECURITY.md`, "Upgrades").

| The data is | What happens | What you see |
|---|---|---|
| new (a new install, or just restored) | The stack starts. First start records the image's version and marks every migration done without running it: the data was made by this version. | `docker compose --env-file images.lock logs firststart` ends with `init: version 1.4.0 recorded (a new install or a restore: 0 migrations marked done without running)`. |
| the version of the images | The stack starts. Nothing is backed up and nothing is migrated. | Nothing new. |
| older, and you ran the upgrade command | A backup, `pre-upgrade-<old>.tar.zst` in the `backups` volume, and its record. Then `init`'s steps, the store steps, the migrations and the new version. Then everything starts. | The lines under "Older data", below. |
| older, and you ran a plain `up -d` | `init` refuses before any of its steps. Nothing of the stack's own changes its data, and nothing but `pre-init`, Postgres and Qdrant starts. | Compose reports that `init` failed. Its log names both versions and the upgrade command. |
| newer than the images (a downgrade) | `pre-init` refuses. Nothing is changed, and nothing else starts, because every service waits for `pre-init`, the stores directly and the rest through `init`. | Compose reports that `pre-init` failed. Its log names both versions and what to do. |
| a restore of older data ("Go back", below) | `init` refuses, as for older data, while the restore loads its stores and after. | Its log names the command that finishes the restore, or, once it is finished, the version to start instead. |

Compose's own lines for a failed one-shot were not recorded from a real run when this was written. The lines below are the ones `init` and `bp` print; they are pinned by `tests/unit/test_migrations.py` and `tests/container/test_upgrade.py`.

### Older data

`docker compose --env-file images.lock --profile upgrade logs pre-upgrade` (the backup; the size and hash are yours):

```
bp upgrade: wrote pre-upgrade-1.3.0.tar.zst (48211 bytes) to the backups volume: the data of version 1.3.0, before the upgrade to 1.4.0
bp upgrade: sha256 6f1c...e2a9
bp upgrade: saved: init (secrets), postgres (postgres-data), qdrant (qdrant-data), event-router (event-router-data), bphome (bphome-data), workspace (work), metrics-engine (metrics-engine-data), runtime-security (runtime-security-data), authz-broker (authz-broker-data), compliance (compliance-data), memory (memory-data)
bp upgrade: the archive holds every secret of this install and is not encrypted; it is in the backups volume, which no service mounts. A copy taken out of the volume is yours to protect
```

`docker compose --env-file images.lock logs firststart` then ends:

```
init: first start of the stores complete (4 steps: 0 run, 4 skipped)
init: upgrading the data from version 1.3.0 to 1.4.0; its backup is pre-upgrade-1.3.0.tar.zst in the backups volume
init: migrations complete (0 migrations: 0 run, 0 skipped)
init: version 1.4.0 recorded (upgraded from 1.3.0)
```

The archive holds the data of version 1.3.0, saved by release 1.4.0's one-shots with 1.4.0's backup table. Its manifest says both: `version` 1.3.0, the data, and `written_by` 1.4.0. Only release 1.4.0 restores it ("Go back", below). If `pre-upgrade-1.3.0.tar.zst` is in the volume already, the new one is named `pre-upgrade-1.3.0-<UTC time>.tar.zst`. An archive is never overwritten. Copy it out with `archive get` (above) if you want to keep it outside the stack.

The record, `/state/pre-upgrade/1.3.0`, names the archive, its SHA-256, and when the data last changed before the backup began: `state=<ns> volumes=<ns>`, the newest change time of any entry of the `state` volume and of the file volumes of the archive (`event-router-data`, `bphome-data`, `work`, `metrics-engine-data`, `runtime-security-data`, `compliance-data`, `memory-data`). If anything there changes after that, the record no longer matches the data. `init` and first start then refuse (exit 8). `init`'s line names `docker compose --env-file images.lock down`, then the upgrade command, so that nothing writes the data while the new backup is taken and checked. The upgrade command then makes a new backup of the data as it is now:

```
bp upgrade: the backup pre-upgrade-1.3.0.tar.zst no longer matches the data (a start since then changed it); it is kept, and a new one is made
```

What this sees, and what it does not (`SECURITY.md`, "Upgrades"):

- The `state` volume, every entry. First start of every release writes its log and its markers there, so a start of version 1.3.0 that reaches first start is always seen.
- The file volumes as user 7000 sees them, the user `init` and `pre-upgrade-begin` run as. 7000 owns none of them, so that is each volume's own folder: it changes when a file is made, removed or renamed directly in it. A SQLite database kept there does that when its journal or write-ahead log is made or removed, as when a service opens it after it was closed. A file changed in place, or anything further down, is not seen.
- Not Postgres, Qdrant, the secrets or Valkey. The two stores run through the backup, which reads them through their servers. `init` of the new release writes the secrets after its check. Valkey's volume is not in the archive.
- Change times only (`st_ctime`), which the file system sets and no owner can. A file's modification time is whatever its owner or a restore sets, so it is not read. A record whose time is later than the clock is refused. No link is followed: each folder is opened through the one that holds it.

After a plain `up -d` on older data, the log of `pre-init` says that it ran no step, and the log of `init` is one line:

```
init: the data of this install is version 1.3.0 and this image is 1.4.0: it needs an upgrade, and no backup of it was made for one; nothing was changed. Upgrade with: docker compose --env-file images.lock --profile upgrade up -d (it backs the data up into the backups volume first; docs/backup.md, "Upgrades"). If that was the command, its backup failed: docker compose --env-file images.lock --profile upgrade logs pre-upgrade
```

"Nothing was changed" is about `init`: it ran none of its steps. Postgres and Qdrant were started, as for the backup. First start checks the record again itself, whatever compose started before it. When the backup itself failed, the reason is in the log the line names, or in the log of the `pre-upgrade-<row>` one-shot that compose reports.

### When a migration fails

First start stops at the first migration that fails. The data keeps its old version, the backup stays in the `backups` volume, and the services that wait for first start do not start. The last line of `docker compose --env-file images.lock logs firststart` is, for example:

```
init: 20-memory-index.sh failed with exit code 3; first start stopped; the data stays at version 1.3.0 and its backup pre-upgrade-1.3.0.tar.zst is kept in the backups volume. Once the cause is fixed, stop the stack, keeping its volumes (docker compose --env-file images.lock down), and run docker compose --env-file images.lock --profile upgrade up -d again to resume, or go back to version 1.3.0 with that backup (docs/backup.md, "Go back")
```

You have two ways on:

- **Resume.** Stop the stack first, keeping the volumes (`docker compose --env-file images.lock down`, no `-v`), as before the first attempt, then run the upgrade command again. The services that wait only for `init` started in the first attempt and keep running after first start stops. If the upgrade has to take a second backup (below), they would write the file volumes during that backup and after it, before `init` checks the record. The record would then be stale, and `init` would refuse with exit 8 on every rerun, naming the same two commands. Usually the data is not backed up a second time: the backup of the data before its first migration is the one already made. When first start stops, it binds the record to the `state` volume as it is then, so its own lines and markers do not count as a start of version 1.3.0. The file volumes are no longer compared from then on: the services that wait for `init` have started on them already. `pre-upgrade-begin` says so: `bp upgrade: nothing to back up before this start: the data of version 1.3.0 was backed up for this upgrade already, as pre-upgrade-1.3.0.tar.zst, and has not changed since`. Migrations that finished are skipped. The one that failed runs again from the start. If first start was killed outright (`docker kill`, a crash), it could not do that. The upgrade command then makes a second backup, `pre-upgrade-1.3.0-<UTC time>.tar.zst`, of the half-migrated data. The first archive is still the data before any migration: go back with that one.
- **Go back**, below.

### Go back

Going back to the old release means restoring the backup made before the upgrade into fresh volumes. The archive is restored with the NEW release, the one whose backup table wrote it. Only then is the old release started. So the new release's Postgres and Qdrant write the restored volumes, and the old release's must be able to read them: a new store image is taken only when they can. `bp restore` takes an archive of older data only when its `written_by` is its own version; every other archive of another version is still refused.

1. Copy the archive out (`archive get`, above). Keep the old release's `compose.yaml` and `images.lock` at hand.
2. With the new release's files in the folder, remove the volumes (`down -v`, under "Restore") and put the archive back (`archive put`).
3. Restore it, as under "Restore", steps 2 and 3. The `state` volume must be fresh too. The restore records the data's version there, in `/state/restored` (the count and the time are yours):

   ```
   bp restore: accepted pre-upgrade-1.3.0.tar.zst: the data of version 1.3.0, written by version 1.4.0 before an upgrade at 2026-11-18T11:06:40Z, 14 part files, every SHA-256 as its manifest states
   bp restore: recorded in the state volume: the data of version 1.3.0, restored
   ```

   Do not start the stack between the two steps. If you do, `init` refuses, and nothing that waits for it starts; only `pre-init`, Postgres and Qdrant run. Its log (`docker compose --env-file images.lock logs init`) is one line:

   ```
   init: the data of this install is a restore of the data of version 1.3.0 (docs/backup.md, "Go back") whose stores are not loaded yet, and this image is 1.4.0; nothing was changed and nothing else starts. Finish the restore with: docker compose --env-file images.lock --profile tools run --rm restore-stores
   ```

   While the stores are loaded, `restore-store-steps` runs first start's store steps. It marks no migration and records no version. Step 3 then ends:

   ```
   bp restore: the restore of pre-upgrade-1.3.0.tar.zst is complete: the data of version 1.3.0, which this image (1.4.0) does not start. Put the compose.yaml and images.lock of version 1.3.0 in this folder, then: docker compose --env-file images.lock up -d
   ```

   If step 3 was killed after it recorded the restore as loaded and before it ended, run step 3 again. `restore-store-steps` then sees that the restore still open in the `backups` volume is the one recorded as loaded (of that volume it mounts only the folder `.restore/restore_id`, which holds the archive's SHA-256), runs no step, and its log is one line; step 3 then ends as above:

   ```
   init: the restore of the data of version 1.3.0 has loaded its stores; no step runs, and restore-stores finishes it
   ```

   If instead compose says that it cannot mount `.restore/restore_id` (the path does not exist), the restore had ended before the kill: go on with step 4. The next backup or restore removes the folder `.restore.tmp.<number>` the kill left in the `backups` volume.

4. Put the old release's `compose.yaml` and `images.lock` in the folder, then `docker compose --env-file images.lock up -d`. Release 1.3.0 takes the data as a restore of its own: it records its version and marks its own migrations done.

From then on, release 1.4.0 refuses to start on this data (`init`, exit 8) until version 1.3.0 has started on it. Upgrade again from there.

### Newer data

When the data was written by a newer release than the images (you started an older release on it), the log of `pre-init` (`docker compose --env-file images.lock logs pre-init`) is one line:

```
init: the data of this install was written by version 1.4.0, which is newer than this image (1.3.0); nothing was changed and nothing else starts. Start it with version 1.4.0 or later, or restore into fresh volumes a backup that version 1.3.0 wrote (docs/backup.md, "Upgrades")
```

A version file that does not hold a version (`x.y.z` or `x.y.z-tag`) is refused the same way, with nothing changed, for example: `init: the data's version file /mnt/volumes/state/version does not hold a version (x.y.z or x.y.z-tag); first start did not write it; nothing was changed`. So is a version file, a record or a folder of records that belongs to another user than 7000 or that others can write.

### Migrations

This release ships none; the set is empty. The rules a migration follows are in `images/init/rootfs/opt/bp/lib/migrations/README`. In short:

- A migration is `NN-<name>.sh` in that folder. First start runs them only for older data, after the store steps and the backup, in the order of their names.
- The order is component by component, in the order of `components.lock`, the stack's own first. Each file names its component on one line, `# component: <name>`; `tests/unit/test_migrations.py` checks it.
- The store steps' rules apply. Each migration runs once and is then marked done in `/state/migrations/<name>.done`. First start and `restore-store-steps` hold a lock on the `state` volume, `/state/.lock`, while they run; a second one refuses (exit 9) with `init: another first start is running on this state volume (it holds /state/.lock); nothing was changed. Run this again once it has ended`. The lock is released when the one that holds it ends, even when it is killed. The first one that fails stops first start. A migration that was killed runs again in full, so it must be safe to repeat.
- A new install or a restore marks every migration done without running it (`baseline` in `/state/migrations/log`).
- A migration runs as first start's user with first start's mounts. It can change Postgres and Qdrant, but not another service's volume.

Do not remove the `state` volume on its own. The version check relies on it (`SECURITY.md`, "Upgrades").

## See every light: `bp status`

```sh
docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status
```

It prints the lights of the Services page, one per line, always in the same order (the page puts what needs a look first), as `<name>: <colour> (<reason>)`:

```
first-start: green (complete: 2 of 2 store steps done)
postgres: green (ok: bp_health logged in and ran SELECT 1)
qdrant: red (GET /collections answered 500)
ollama: amber (not set yet: no Ollama address is stored)
```

The command runs in the home app's container and uses the page's own table, sources and view (`home/bphome/status.py`). It has no list and no check of its own, so a light added to the page appears here without a change. It runs one round of checks, then prints.

Exit code 0 means every light is green. 1 means one is not. 2 means the lights could not be read.

## Check the install: `bp doctor`

```sh
docker compose --env-file images.lock --profile tools run --rm doctor
```

```
bp doctor (version 1.4.0)

Volumes (a host folder instead of a named volume corrupts SQLite databases):
  volume-check: /secrets is a named volume
  volume-check: /mnt/volumes/postgres-data is a named volume
  ...

Memory:
  Docker offers 15.6 GiB of memory; the design needs 8 GB of Docker memory
  this container's memory limit: none set
  not checked: the other containers' memory limits (a container reads only its own; compose.yaml sets none on any service)

Process limit:
  this container's pids limit: none set
  not checked: the other containers' pids limits (a container reads only its own; compose.yaml sets pids_limit only on workspace, 2048, and claude-install, 512)

Ollama:
  not checked: doctor has no network. The Ollama check is the ollama line of:
    docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status
```

A line that begins `WARNING` needs your attention: a volume that is a host folder, or less Docker memory than the design needs. Doctor warns below 7.2 GiB, because a Docker set to 8 GB reports a little less than 8 GiB. A check that cannot be made from one container says `not checked` and why. Doctor's user can read none of the volumes it mounts; it reads only the mount table.

Exit code 0 means no warning. 1 means a warning. 2 means a check could not be run.

## Services still to add

Each of these gets a row in `backup-table`, and, when it brings a volume, a `backup-<service>` and a `restore-<service>` one-shot in `compose.yaml` (a few lines each from the `x-bp-tool` anchor), a named row in `VOLUME_WRITER_EXCEPTIONS` and a `pull_policy: never` line in `compose.test.yaml`. Until the row exists the offline suite fails, so a service cannot merge unsaved by accident.

| Service | Volume | Still to decide |
|---|---|---|
| Claude Code (the terminal, `workspace`) | `claude-config` (`/data/claude`; its row `workspace-claude` is `none` until this is decided) | which files are the sign-in and session cookies and stay out of the archive, and whether Claude Code's history is saved. Needs the owner. |
| Valkey | `valkey-data` | whether any service keeps data there that a restore needs. Needs the owner. |

A new secret group must also be added to `restore-init`'s `group_add` in `compose.yaml`; `tests/unit/test_backup_compose.py` fails until it is.

## Test rules that changed

Each rule changed because Task 8.2 changed what it describes. None was relaxed for the services `docker compose up` starts.

| File | Rule | Change | Why |
|---|---|---|---|
| `tests/unit/test_compose_config.py` | one writer per volume (`test_volume_owners_match_each_writer`, new rule `writers`) | The rule is unchanged. `VOLUME_WRITER_EXCEPTIONS` names each tool one-shot that writes a volume, with the volume and the reason. A row is valid only for a service behind the `tools` profile with `restart: "no"`; a row nothing uses fails. Three mutants pin it. | Restore must write a service's volume, as that volume's own user. Every tool writes `backups`. |
| same | `volume_writer_violations`: `work` had no long-running writer (`NO_SERVICE_WRITER`) | `work`'s one writer is the terminal, `workspace`, as the owner's uid; its group is the exporter's (`WRITER_UID_ONLY`). `NO_SERVICE_WRITER` keeps `backups` alone. The mutant `backups-written-by-a-service` anchors on front's networks with `agent` | Milestone 4, slice S9 (train 1): bp writes `/work`, and front joined `agent` |
| `tests/unit/test_bp_status.py` | the one source that fills no light is the outcomes panel's | the band's entry (`project.BAND_ENTRY`) is the second | Milestone 4, slice S8 (train 1): the band's summary is its own source |
| same | `VOLUMES`, `volume-owners` modes | `backups` added; its mode `2770` is the one four-digit mode, and it has no writer among the services `up` starts | the archives' volume; the setgid bit gives every part the tools' group |
| same | `test_dev_env_names_exactly_the_three_local_dev_images` | `dev.env` also sets `BP_VERSION=0.0.0-dev` | decision 10: one version, one build argument |
| `tests/unit/test_backup_table.py` | a service's row is the one volume it writes | a service that writes two volumes has a second row, `<service>-<what>`, named in `SECOND_VOLUME_ROWS`; the volumes a service writes must be exactly its rows' targets | Task 5.2 (pull request 47): `bphome` also writes `approval-decisions`. Milestone 4 (train 1): the terminal, `workspace`, writes `work`, `claude-config`, `workspace-home` and `approval-requests` (rows `workspace`, `workspace-claude`, `workspace-home`, `workspace-approvals`), so `workspace` is no longer left out of the check |
| `tests/unit/test_compose_golden.py` | "exactly these services" | the 29 tool services are named in `TOOL_SERVICES` and pinned in full; all are profiled, and no other profiled service is allowed | the tools exist |
| same | mutant `build-args` | adds a second build argument instead of a first `args:` key | every own image now has the one argument `BP_VERSION` |
| `tests/build/test_check_images_lock.py` | `BP_INIT_IMAGE` is read twice | read three times: the third is the `x-bp-tool-base` anchor, which has no `build:` | the tools run the init image |
| `tests/container/compose_harness.py` | `parse_dev_env` accepted image lines only | it accepts one `BP_VERSION` line; `compose_env` always sets `BP_VERSION` | a build without the version fails |
| same | `stack_problems` reported every container that is not in the model | exited containers of named tool services are not a problem of the stack; one that still runs is. `down` names the `tools` profile after a stack ran a tool | a run of a tool leaves the exited one-shots it depended on |
| `tests/unit/test_bphome_ollama.py` | `STACK_NAMES` (the names an Ollama address may not be) is every service of `compose.yaml` | every service except the one-shots of the `tools` profile | they listen on no port, and only four join the internal network, for the length of one run; adding 21 names would add 21 lookups to every check |
| `tests/unit/test_compose_config.py` | `test_init_mounts_every_volume_and_only_secrets_writable`: init mounts every volume | every volume but `backups`; `test_volume_owners_match_each_writer` compares `volume-owners` with the tools profile's model, the one that has `backups` | review finding 3: init runs as 7000, the owner of every archive, on every start; `doctor` checks the volume at `/backups` |
| `tests/container/test_images.py` | every `volume-owners` row's mount point is `/secrets` or `/mnt/volumes/<volume>` | `backups`'s is `/backups` | the same: the volume's only mount point is the tools' |
| `tests/unit/test_backup_compose.py` (new) | hardening, secret mounts and secret groups are stated for the services `up` starts | the same rules are applied to the tools; `SECRET_MOUNTS` names the seven tools that mount secrets and how | `backup-init` and `restore-init` handle the whole `secrets` volume; the Postgres and Qdrant one-shots read the one credential they need; `doctor` mounts it read-only and can read none of it |

Task 8.1 changed these rules, each because it changed what the rule describes. None was relaxed for the services `docker compose up` starts.

| File | Rule | Change | Why |
|---|---|---|---|
| `tests/unit/test_compose_config.py` | one writer per volume: an exception row is valid only behind the `tools` profile | behind the `tools` or the `upgrade` profile, still only for a one-shot; twelve rows for the `pre-upgrade` one-shots, among them `pre-upgrade` writing `state` (the record of its backup); a mutant pins the profile check | the backup before an upgrade is the backup's exporters, under the upgrade command's profile |
| same | `DEPENDS`: what each service waits for | `firststart` also waits for `pre-upgrade`, as an optional dependency (`required: false`) | without the profile the service does not exist, and a required dependency on it would make a plain `up` an invalid project |
| same | the state volume's mounts | `pre-upgrade-begin` reads `/state` read-only; `pre-upgrade` writes it, both as user 7000, the volume's owner | the data's version, and the record first start needs before it migrates |
| `tests/unit/test_compose_golden.py` | the profiled services are exactly `TOOL_SERVICES` | `TOOL_SERVICES` and `UPGRADE_SERVICES`, each with its one profile | the profile `upgrade` exists |
| `tests/unit/test_backup_compose.py` | the rules for the tools | apply to the `upgrade` profile's one-shots too; `SECRET_MOUNTS` names `pre-upgrade-init`, `-postgres` and `-qdrant`, with the same mounts as their `backup-` blocks | they are those blocks |
| `tests/unit/test_backup_table.py` | the tools are exactly the table's | `pre-upgrade-<row>` is pinned to its `backup-<row>` block: only the name, the profile and its first dependency differ | one exporter per row, whoever starts it |
| `tests/unit/test_init_scripts.py` | the last line of `init stores` is the store steps' summary | on a new install, the line that records the version follows it; the test environment names the image's version file (`BP_VERSION_FILE`) | first start now writes the version |
| same | no interpreter: a check cannot be bounded (exit 6) | the missing supervisor is tested with `BP_RUN_BOUNDED`; with no interpreter at all, the version check, which comes first, stops `init stores` with exit 7 | the version is compared before anything else |
| `tests/unit/test_backup_archive.py` | an archive of a newer version is refused | so is one of an older version | a restore does not migrate |
| `tests/container/compose_harness.py` | `down` and `wait_healthy` count the `tools` profile in after a tool ran | the `upgrade` profile too, after `Stack.upgrade()` | the upgrade command leaves its exited one-shots |
| `tests/unit/test_bphome_ollama.py` | `STACK_NAMES` is every service except the `tools` profile's one-shots | except the `upgrade` profile's too | they listen on no port, as the tools do |
| `tests/unit/test_resolver_variables.py` | init runs its steps without the resolver variables | the test names the image's version file and the interpreter; `lib/bpversion` and `bpbackup/upgrade.py` are classified | init compares the versions before any step |

Review 1 of Task 8.1 changed these, each because it changed what the rule describes. None was relaxed for the services `docker compose up` starts.

| File | Rule | Change | Why |
|---|---|---|---|
| `tests/unit/test_compose_config.py` | `SERVICES`, `ONE_SHOT`, init's mounts, groups, network and uid | `pre-init` is named beside `init` in each (`INIT_TWINS`); a new rule `init-twin` pins it to init's block (only the build, the name, the argument `early` and the dependencies differ), with two mutants | finding 1: the stores wait for `pre-init`, so that `init` can wait for the backup |
| same | one writer per volume | `pre-init` counts as `init`, not as a second writer of `secrets` | it is init's block |
| same | `DEPENDS` | `init` waits for `pre-init` and, optionally, `pre-upgrade`; Postgres and Qdrant wait for `pre-init`; `pre-upgrade-begin` for `pre-init`, not `init` | finding 1: nothing of the new release runs on older data before its backup |
| same | the state volume's mounts; `VOLUME_WRITER_EXCEPTIONS` | `restore-begin` reads `/state`; `restore` and `restore-stores` write it, as user 7000 | finding 3: a restore of older data records its version |
| same (new) | `test_nothing_that_mounts_a_volume_starts_on_older_data_before_its_backup` | every service of `up`, with and without the profile, that mounts a volume waits for `init`, except `BEFORE_THE_GATE` (`pre-init`, `init`, Postgres, Qdrant) and the profile's one-shots | finding 1 |
| `tests/unit/test_backup_table.py`, `tests/unit/test_compose_golden.py`, `tests/unit/test_backup_compose.py` | the services and their rows | `pre-init` added, a `none` row; `init` waits for `pre-upgrade` as `firststart` does | the same |
| `tests/unit/test_migrations.py` | init runs its steps on older data | it runs none without a current record (exit 8); `pre-init` runs none and exits 0 | finding 1 |
| same | the record's form | `<archive> <sha256> log=<size>:<mtime_ns>`; the version tool's `evidence` prints `current`, `stale` or `none` | finding 2 |
| same | restore takes only its own version | and the archive of an upgrade that its own table wrote | finding 3 |
| `tests/container/test_upgrade.py` | the downgrade compares seven volumes, without times | all 18 (with main's `claude-code`, pull request 47's `approval-decisions` and train 1's `claude-config`, `workspace-home` and `approval-requests`), every entry's `st_mtime_ns` too; the plain `up` on older data compares all 18 but the two stores that start | finding 8 |
| `tests/container/test_first_start.py`, `tests/container/test_backup.py` | `init` alone mounts every volume | so does `pre-init`: removed with it, checked with it | finding 1 |

Review 2 of Task 8.1 changed these, each because it changed what the rule describes. None was relaxed for the services `docker compose up` starts.

| File | Rule | Change | Why |
|---|---|---|---|
| `tests/unit/test_compose_config.py` | `VOLUME_WRITER_EXCEPTIONS`, the state volume's mounts | `restore-store-steps` writes `/state`, as user 7000, as `firststart` does | finding 1: the restore's second phase waits for it instead of `firststart` |
| same (new) | `test_the_restore_s_second_phase_does_not_wait_for_init_and_the_services_do` | the restore's second phase reaches `pre-init`, the stores and `restore-store-steps`, never `init`; `restore-store-steps` is `firststart`'s block; every service of `up` that mounts a volume, `firststart` included, still waits for `init`; five mutants | finding 1 |
| same (new) | `test_the_fingerprint_s_volumes_are_mounted_where_init_mounts_them` | `pre-upgrade-begin` mounts the archive's file volumes read-only where `init` does, as the same user | finding 2: both take the record's fingerprint from the same view |
| `tests/unit/test_backup_compose.py` | every tool carries 7020 and mounts `/backups` | `restore-store-steps` does neither; `SECRET_MOUNTS` names its `/secrets/firststart` | it is `firststart`'s block and reads no archive |
| `tests/unit/test_backup_table.py`, `tests/unit/test_compose_golden.py` | the tools; `restore-stores-<row>` waits for `firststart` | `restore-store-steps` added; `restore-stores-<row>` waits for it | finding 1 |
| `tests/unit/test_migrations.py` | the record's form | `<archive> <sha256> state=<ns> volumes=<ns or ->`; a change after the record, in the state volume or a file volume, makes it stale; a killed migration's own writes make it stale too | finding 2 |
| same | init on a restore of older data that is loading | init refuses, exit 8; `pre-init` and `init stores-for-restore` run | finding 1 |
| same | a fresh state volume for "Go back" | holds nothing but the empty folder `firststart` | finding 5 |
| `tests/container/test_upgrade.py` | the record's form | as above; new test: a plain `up` between the two steps of "Go back" starts nothing on the data, and the second step finishes | findings 1 and 2 |
| `tests/unit/test_init_scripts.py` | the arguments `init` refuses | its usage line names `stores-for-restore` too | finding 1: the mode of `restore-store-steps` |
| `tests/build/test_check_images_lock.py`, `tests/unit/test_bphome_ollama.py` | the service lines they find in `compose.yaml` | `firststart`'s line may carry its anchor, `&firststart` | finding 1: `restore-store-steps` merges `firststart`'s block |

Review round 1 of the Task 8.1 follow-ups changed these, each because it changed what the rule describes. None was relaxed.

| File | Rule | Change | Why |
|---|---|---|---|
| `tests/unit/test_migrations.py` | a change "after the record" | made for real once the clock has moved (`later()` sets a file's mode or owner to itself until its change time is later than the clock), not by setting a future modification time, which the fingerprint no longer reads | finding 1 |
| same (new) | `test_a_time_set_by_the_owner_hides_no_change` | an entry stamped in 2100 leaves the record below 2100, and a change in a volume's root after it makes the record stale | finding 1 |
| same (new) | `test_a_restore_killed_after_it_recorded_the_stores_loaded_finishes_on_a_rerun` | killed between recording the restore as loaded and removing `.restore`, `init stores-for-restore` exits 0 with no step and `restore-stores` again finishes it; another archive's record, or no restore open, is refused (exit 8) | finding 2 |
| same (new) | `test_a_half_written_record_of_the_restore_is_no_other_data` | a regular file `.restored.tmp.<digits>` counts as fresh and is removed by the restore; other names and a folder do not | finding 3 |
| same (new) | `test_one_runner_of_the_store_modes_at_a_time`, `test_a_killed_runner_leaves_no_lock_held` | a held lock: exit 9, one line, nothing changed; a link as the lock: exit 5; a runner killed while its step runs leaves the lock free | finding 4 |
| same | the dot-names in the state volume | `.lock` (an empty regular file, 0600) is the one allowed | finding 4 |
| same (new) | `test_a_fingerprint_later_than_the_clock_is_refused` | `state=99999999999999999999` refused when written and when read, by the version tool too (exit 7) | finding 5 |
| same (new) | `test_a_folder_swapped_for_a_link_during_the_walk_is_refused`; `test_the_fingerprint_follows_no_link_and_lists_only_what_it_can` | links to folders in a volume, deep in one and in the state volume are not followed; a folder made a link during the walk is refused; the folder that cannot be listed is write and search only, so a test reaches into it | finding 6 |
| `tests/unit/test_compose_config.py` | `restore_chain_violations` | `restore-store-steps` mounts `firststart`'s volumes plus, of the backups volume, `.restore/restore_id` alone, read-only, by subpath (round 2); new mutants `store-steps-write-the-id`, `store-steps-mount-the-backups`, `store-steps-mount-all-of-restore`, `store-steps-mount-a-second-part` | finding 2; round 2, the High finding |
| `tests/unit/test_backup_compose.py` | `restore-store-steps` mounts no `/backups` | it mounts `.restore/restore_id` of the backups volume at `/restore-id`, read-only, still with no 7020 | finding 2: it reads which restore is open; round 2: nothing else of the volume |
| `tests/container/test_upgrade.py` | "Go back" between the two steps | from inside `restore-store-steps`: the id folder holds the open restore's sha256 alone and refuses a write; no archive, no `.restore`, no record is visible | finding 2; round 2 |
| `tests/unit/test_migrations.py` (new, round 2) | `test_restore_begin_writes_the_open_restore_s_id_alone`, `test_the_open_restore_s_id_is_read_only_as_this_user_s_alone`, `test_a_second_phase_killed_at_its_end_is_safe_at_each_point`, `test_a_close_killed_after_its_rename_is_cleared_by_the_next_begin` | every run of restore-begin writes the id; it is read only as 7000's alone; killed before the rename that ends the restore, a rerun finishes it; killed after it, nothing is open and the renamed folder is removed by the next begin or backup | round 2, the High finding and Low 2 |
| `tests/unit/test_compose_config.py` (new, round 2) | `test_restore_store_steps_mounts_no_other_part_of_the_backups_volume` | the whole volume, a second part, all of `.restore` or a writable mount are each refused | round 2, the High finding |
| `tests/unit/test_backup_archive.py` | the folders of `.restore` are 2770, the secrets part's 0700 | the open restore's id folder, `restore_id`, is 0700 with its file 0600 too | round 2, the High finding |
