# Backup, restore, status and doctor

Plan Task 8.2. The design choices recorded here were made autonomously on 2026-11-18 and are pending Marc's review (`docs/plan.md`, the note under Task 8.2).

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

Compose prints its own lines about the containers it starts before and between the lines shown in this document. The lines shown here are the ones `bp` prints; they are pinned by the offline tests (`tests/unit/test_backup_archive.py`, `tests/unit/test_bp_status.py`). Compose's own lines were not recorded from a real run when this was written.

## How it works

No container of the stack can read every volume, none runs as root, and none can start another. So each volume's owner saves and restores its own data: a one-shot container with that owner's user id, behind the compose profile `tools`, which `docker compose up -d` never starts. Compose chains the one-shots.

What is saved is one table in the init image, `images/init/rootfs/opt/bp/etc/backup-table`: one row per service that keeps data and one row per volume. A service that writes a second volume names that volume's row `<service>-<what>`, for example `bphome-approvals`. `bp` holds no service name of its own. A compose volume or a service without a row fails the offline suite (`tests/unit/test_backup_table.py`).

While a run is open its parts are in `.staging` (backup) or `.restore` (restore) of the same volume: 0640 with group 7020, except the part that holds every secret, which is 0600 in a folder only user 7000 can open.

The archives live in the named volume `backups`. Its root belongs to user 7000 and group 7020 with mode 2770, and every archive is mode 0600, owned by user 7000. Only the one-shots of the `tools` profile mount the volume, and only they carry group 7020. No other service mounts it. That includes `init` and `firststart`: they run as user 7000 on every start, and with the volume mounted they could read every archive. `doctor` makes the bind-mount check of the volume instead.

## What is in an archive

An archive is named `bp-<version>-<UTC time>.tar.zst`, for example `bp-1.4.0-20261118T110640Z.tar.zst`. It is a zstd-compressed tar. Its first member is `manifest.json`; every other member is `parts/<service>/<file>`, and the manifest lists each with its size and SHA-256.

| Row | What is saved | How |
|---|---|---|
| `init` | the `secrets` volume: every secret of the stack | every file and folder, read by user 7000 |
| `postgres` | every database that takes connections | one `pg_dump` in custom format per database, over the internal network, from a one-shot on the pinned Postgres image |
| `qdrant` | every collection | one snapshot per collection through Qdrant's API, fetched and deleted one at a time |
| `event-router` | the `event-router-data` volume: `dlq.sqlite` and `archives/` | files; each SQLite database goes through SQLite's online backup, so a running router is safe. If SQLite cannot open the database read-only and a `-wal`, `-shm` or `-journal` file is beside it, the backup stops and names the file: a read without SQLite's locks could save a torn copy |
| `bphome` | the `bphome-data` volume: the admin record, the Ollama address, the audit log, the sign-in counters | every file and folder, read by user 7108 |
| `workspace` | the `work` volume: your projects | every file and folder, read by user 7400. The restore runs as 7400 with the root's group 7300 and bp's own group 7400, so it gives back both groups that the files in `work` have: the terminal writes as 7400:7400 |
| `metrics-engine` | the `metrics-engine-data` volume: its SQLite store | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7103 |
| `runtime-security` | the `runtime-security-data` volume: its SQLite databases and reports | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7102 |
| `compliance` | the `compliance-data` volume: bpcd's SQLite ledger, its keys and documents | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7104 |
| `memory` | the `memory-data` volume: the proof engine's SQLite database and Ed25519 key pair. memory's memories are in Postgres (database `memory`) and Qdrant, saved by those rows | files; each SQLite database goes through SQLite's online backup, as for `event-router`, read by user 7500 |

The manifest also records the format (`bp-backup/1`), the version that wrote the archive, the time, and every row that was not saved with its reason.

## What is not in an archive, and why

| Not saved | Why |
|---|---|
| `valkey-data` | Nothing built so far keeps data in Valkey that a restore needs. Which service will is not settled. Needs Marc. |
| `state` (the first-start markers) | First start runs again on the restored stores and its steps are safe to repeat. |
| `postgres-data`, `qdrant-data` as raw folders | The dumps and snapshots cover them. A raw copy under a running store is not consistent. |
| `a2a-gateway`, `front` | They keep nothing on disk. |
| `docs-portal` | It keeps no state. It reads the documents in `work`, which the `workspace` row saves. |
| `project-state` | It keeps nothing on disk. It reads `work`, which the `workspace` row saves. |
| `memory-setup` | A one-shot with no volume. It makes memory's schema and collections again on every start, and they are in the `postgres` and `qdrant` rows. |
| `memory-dashboard` | It writes no file. It reads memory's stores, which the `postgres` and `qdrant` rows save. |
| `ollama-relay` | It holds no secret and keeps no state. The Ollama address is in the file you give to `--env-file`. |
| `egress` | It keeps nothing on disk. Its allow-list is in the image. |
| `claude-code` (the installed Claude Code) | `claude-install` downloads the pinned release again, from the image's lock, when it finds the volume empty. |
| `claude-config` (Claude Code's own directory, `/data/claude`, row `workspace-claude`) | The terminal writes its settings and plugins again on every start (`bp-claude-seed`, `bp-claude-plugins`), and you sign in again after a restore. Lost by a restore: Claude Code's sign-in, its history and its per-project memory. Whether an archive should carry the sign-in and Claude Code's history is not settled. Needs Marc. |
| `workspace-home` (bp's home, `/home/bp`, row `workspace-home`) | What the shell and its tools make there. Your projects are in `work`, which the `workspace` row saves. Lost by a restore: `~/.gitconfig`, SSH keys made in the terminal, git credential helpers and the shell's history. After a restore, sign in to Claude Code again and make your git and SSH settings in `/home/bp` again. |
| `approval-requests` (the governance hook's requests, row `workspace-approvals`) | A request is the hook's question while it waits, and no hook waits on one after a restore. |
| `approval-decisions` (the governance decisions, row `bphome-approvals`) | A decision answers a request that the workspace's governance hook waits on, and no hook waits on one after a restore. Each decision's line is in the home app's audit log, which the `bphome` row saves. |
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
bp backup: saved: init (secrets), postgres (postgres-data), qdrant (qdrant-data), event-router (event-router-data), bphome (bphome-data), workspace (work), metrics-engine (metrics-engine-data), runtime-security (runtime-security-data), compliance (compliance-data), memory (memory-data)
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

To restore onto the machine that made the backup, first copy the archive out (above). Then remove the install's volumes. This deletes every volume, the `backups` volume and its archives included:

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
   bp restore: restored: init (secrets), event-router (event-router-data), bphome (bphome-data), workspace (work), metrics-engine (metrics-engine-data), runtime-security (runtime-security-data), compliance (compliance-data), memory (memory-data)
   bp restore: fresh, and loaded next: postgres (postgres-data), qdrant (qdrant-data)
   bp restore: next: docker compose --env-file images.lock --profile tools run --rm restore-stores
   ```

3. Load the stores. Compose starts `init`, Postgres, Qdrant and first start for this, then the dumps and snapshots go in.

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
| `... does not have the SHA-256 its manifest states`, `holds a symbolic link`, `an absolute name`, `'.' or '..' component`, `more members than its manifest lists`, `names no creation time in the form 2026-11-18T11:06:40Z` | The archive is damaged or was not made by `bp backup`. Nothing was unpacked. The manifest's version and time are printed only in the forms `bp backup` writes, so an archive cannot put text of its own on your terminal. |
| `restore-stores-postgres: the database app is not fresh (it holds 3 tables, views, indexes or sequences) ... nothing was loaded` | Step 2 found data in a store. |

A restore that was killed is run again with the same command, step 1 or step 2, whichever was running. Rows that were finished are skipped (their one-shot's log says so); a volume that was half written by this same archive is emptied and written again. In step 2, a database that was being loaded when the run was killed is removed and loaded again, and a Qdrant collection that was being loaded is loaded again; both were empty or absent when the restore began, so only what this restore put there is replaced. A database or collection that a restore of another archive was loading is refused.

## See every light: `bp status`

```sh
docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status
```

It prints the home page's lights, one per line, in the page's order, as `<name>: <colour> (<reason>)`:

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
  not checked: the other containers' pids limits (a container reads only its own; compose.yaml sets none on any service)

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
| Claude Code (the terminal, `workspace`) | `claude-config` (`/data/claude`; its row `workspace-claude` is `none` until this is decided) | which files are the sign-in and session cookies and stay out of the archive, and whether Claude Code's history is saved. Needs Marc. |
| Valkey | `valkey-data` | whether any service keeps data there that a restore needs. Needs Marc. |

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
