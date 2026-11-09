---
title: bulletproofsoftware, base images and vendor-image facts (Task 1.2 / 1.3 evidence)
project: Bulletproof
type: decision record
status: decided 2026-11-08 (Debian fallback); owner ruled 2026-11-08 that same-vendor security rebuilds skip the cooldown, so the base moves to Wolfi in Task 1.5's batch
date: 2026-11-08
tags: [bulletproof, docker, base-images, wolfi, cooldown, trivy]
repo_path: ~/Code/bulletproof/bulletproofsoftware/docs/base-images.md
---

> [!info] Canonical copy
> This file, `docs/base-images.md`, is the canonical copy. It records the evidence behind the base
> image of every role image (plan Revision 3, "Bases") and behind the "verified:" notes in
> `compose.yaml`. Task 1.6 measurements go to `docs/measurements.md`, not here.

# Decision

**The role images use the official Debian base `python:3.14.9-slim-trixie`, pinned by version and
index digest:**

```
docker.io/library/python:3.14.9-slim-trixie@sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8
```

The Node role images (`-node-services`, `-workspace`; not built yet) will use
`docker.io/library/node:26.12.0-trixie-slim@sha256:e556a144463cc8dc53afe8de6d2fa0db5c132fd39ffa232c17641bd40df2bf11`.

Wolfi (`cgr.dev/chainguard/wolfi-base`) was tried first, as Revision 3 prefers. It met three of the
four accept criteria and failed the fourth (the image-risk scan), so the plan's fallback applies.

# Wolfi accept test (2026-11-08)

Cooldown cutoff: published on or before **2026-10-25** (14 days before 2026-11-08).

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Pinned by digest, digest at least 14 days old | **PASS** | Index `sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6` (linux/amd64 + linux/arm64). Its cosign signature is Rekor log entry **3431670292**, `integratedTime` **2026-10-24T01:09:45Z**. The logged hash equals sha256 of the signature payload, the payload names this digest, and the signer is `https://github.com/chainguard-images/images/.github/workflows/release.yaml@refs/heads/main`. |
| 2 | Python 3.14 and Node 26 at exact package versions, cooled | **PASS** | `python-3.14=3.14.8_git20261021-r2` (built 2026-10-23) and `nodejs-26=26.12.1-r2` (built 2026-10-21). apk pulled 12 transitive dependencies at builds newer than the cutoff (some built 2026-11-08), so each was pinned to its newest cooled build. Then all 42 installed packages are cooled on both architectures, checked against both `packages.wolfi.dev/os` and `apk.cgr.dev/chainguard` (the repository the image uses). `python3 --version` gives `Python 3.14.8` and `node --version` gives `v26.12.1`. Note: Wolfi's 3.14 is a git snapshot of the 3.14 branch, not a tagged CPython release. |
| 3 | Both architectures build | **PASS** | `docker buildx build --platform linux/arm64` (native) and `linux/amd64` (emulated) both exit 0; `uname -m` is `x86_64` in the amd64 image. |
| 4 | `trivy image --severity HIGH,CRITICAL --ignore-unfixed` finds nothing fixable | **FAIL** | 4 findings, the same on both architectures: `libexpat1` 2.9.0-r0 (CVE-2026-113351, CVE-2026-115506; fixed in 2.10.0-r0, built 2026-11-02) and `py3-pip-wheel` 26.2.2-r0 (CVE-2026-114613, CVE-2026-111943; fixed in r1/r2, built 2026-10-29). Both are hard dependencies of `python-3.14-base`, and every fixed build is younger than the cutoff. |

For the owner's ruling below: the same cooled digest with the newest dependencies (no cooldown on
packages) scans clean, with **0** fixable HIGH/CRITICAL.

Pinned dependency set used for criterion 2 (both architectures):
`gdbm=1.26-r8 libbz2-1=1.0.8-r27 libexpat1=2.9.0-r0 libnghttp2-14=1.70.0-r6 libstdc++=16.2.0-r1
libuuid=2.42.4-r1 libzstd1=1.5.7-r11 mpdecimal=4.0.1-r5 ncurses=6.6.20261024-r0
ncurses-terminfo-base=6.6.20261024-r0 py3-pip-wheel=26.2.2-r0 xz=5.8.4-r0`.

How the age was proven. `cgr.dev` lists cosign `.sig` tags for historical digests: 5,411 tags, of
which 2,203 are signatures and 778 are multi-arch indexes. The script read each signature bundle's
Rekor `integratedTime`, then fetched the newest index on or before the cutoff from
`rekor.sigstore.dev/api/v1/log/entries?logIndex=…` and checked it independently. A digest whose
age cannot be proven this way fails criterion 1.

# The Debian fallback

| Image | Tag last pushed (Docker Hub API) | Index digest |
|---|---|---|
| `library/python:3.14.9-slim-trixie` | 2026-10-24T08:08:12Z (config created 2026-10-21) | `sha256:35caba83af2f…` (full value above) |
| `library/node:26.12.0-trixie-slim` | 2026-10-21T05:42:38Z | `sha256:e556a144463c…` (full value above) |

Both digests match `_handoff/2026-11-08/base-candidates.tsv`, rechecked on 2026-11-08. Both indexes
carry linux/amd64 and linux/arm64. `python3 --version` gives `Python 3.14.9`.

**The fallback does not pass criterion 4 either.** `trivy image --severity HIGH,CRITICAL
--ignore-unfixed` on the published python-slim index finds 9 fixable HIGH on each architecture.

| Package (where) | Installed | Fixed | Fixed version first published | In the role images |
|---|---|---|---|---|
| `apt`, `libapt-pkg7.0` (CVE-2026-109518) | 3.0.3 | 3.0.4 | 2026-11-04 (snapshot.debian.org, debian-security) | present |
| `zlib1g` (CVE-2026-76844, CVE-2026-85091) | 1:1.3.dfsg+really1.3.1-1+b1 | …-1+deb13u1 | 2026-11-07 (snapshot.debian.org, debian-security) | present |
| `msgpack`, `urllib3`, `setuptools`, vendored in pip (5 findings) | pip 26.2.2 | newer pip | n/a | **removed** |

The role images remove pip: `site-packages/pip`, its dist-info, `ensurepip` with its bundled pip
wheel, and the `pip*` entry points. That happens in the runtime stage, and the build fails if any
of them survives. A role that installs Python packages (Task 1.5 on: event-router's venv) does it
in a builder stage FROM the same base digest, which keeps pip, and copies only the finished venv.
After the removal, **4 fixable HIGH** remain in each of the six builds on 2026-11-08 (init,
python-services and front, each for linux/arm64 native and linux/amd64 emulated). They are the
apt, libapt-pkg7.0 and two zlib1g findings, all inherited from the base; our layers add none.
Before the removal, the six builds carried the base's 9.

node-slim has 10 fixable HIGH (apt, zlib1g, undici, brace-expansion).

So under a strict 14-day cooldown on security fixes, **neither base can be free of fixable HIGH
today**. Wolfi's fixes are 6 to 10 days old; Debian's are 1 to 4 days old.

# Owner ruling (2026-11-08): option 1

The owner chose option 1: a same-vendor security rebuild skips the cooldown, pinned by exact
version plus digest (recorded in plan Revision 3 and design 3.6). Under that rule Wolfi passes all
four criteria, so per plan Revision 3 the base moves back to Wolfi; Task 1.5's batch re-runs the
accept test and makes the switch.

The question as put to the owner: the hard limit (design 3.6) said every third-party package keeps
the 14-day cooldown, and Task 9.2 blocks publishing on any fixable HIGH/CRITICAL. Those two rules
could not both hold for any base on 2026-11-08. Options, recommended first:
1. **Security fixes skip the cooldown** when they are a same-version security rebuild from the same
   vendor, pinned by exact version plus digest. Wolfi then passes all four criteria (0 findings),
   and the base can switch back to Wolfi.
2. Keep the strict cooldown and let Task 9.2 accept HIGH findings whose fix is younger than 14
   days, listed in the release notes, with Debian as the base.
3. Keep both rules and do not publish until a cooled base scans clean. This blocks releases for an
   unknown time.

Nothing is published in Milestone 1, so local builds are not blocked.

# Vendor store images: the "verified:" facts in compose.yaml

Each fact was checked on 2026-11-08 against the image pinned in `compose.yaml`. The named
container test keeps it pinned.

| # | Fact | Command | Result |
|---|---|---|---|
| 1 | postgres runs as 999:999 and its entrypoint needs no root | `docker run --rm --entrypoint sh IMAGE -c 'grep ^postgres: /etc/passwd /etc/group; grep -n "id -u\|gosu\|chown" /usr/local/bin/docker-entrypoint.sh'` | `postgres:x:999:999`. Chown happens only under `if [ "$user" = '0' ]` (lines 37-58); gosu only when `id -u` is 0 (lines 341-343). **True.** |
| 2 | PGDATA is the volume root, and initdb works there as 999 on a fresh volume | `docker image inspect` (Env `PGDATA=/var/lib/postgresql/data`, `Volumes` the same path); compose up of init + postgres | "PostgreSQL init process complete"; PGDATA `999 999 700`, `PG_VERSION` 16. **True.** |
| 3 | qdrant's unprivileged image runs as 1000:1000 | `docker image inspect` (User `"1000:1000"`); `docker run IMAGE id` | `uid=1000(qdrant) gid=1000(qdrant)`. **True.** |
| 4 | qdrant has /bin/sh, /qdrant/qdrant and `--config-path` | `docker run --rm --entrypoint sh IMAGE -c 'ls -la /bin/sh /qdrant; /qdrant/qdrant --help'` | `/bin/sh -> dash`, `/qdrant/qdrant`, `--config-path <PATH>`. **True.** |
| 5 | qdrant writes only `/run/qdrant`, `/qdrant/snapshots` and `/tmp` | compose up of init + qdrant, then `docker restart` | **False as written.** (a) A plain tmpfs takes its owner and mode from the mount point. `/qdrant/snapshots` arrived as `0 0 755`, so qdrant panicked creating `/qdrant/snapshots/tmp` and restart-looped. `/run/qdrant` is absent from the image: it was writable on the first start, but after a restart `cannot create /run/qdrant/config.yaml: Permission denied`, 11 restarts. **Fixed** by giving both tmpfs mounts `uid=1000,gid=1000,mode=0700`. It now starts and restarts healthy (`test_stores_survive_restart`). (b) qdrant also writes `.qdrant-initialized` in its working directory `/qdrant`. On the read-only root this fails with a WARN and qdrant runs normally. |
| 6 | qdrant has bash, for the `/dev/tcp` health check | `docker run --rm --entrypoint sh IMAGE -c 'command -v bash'` | `/usr/bin/bash`. **True.** |
| 7 | valkey runs as 999:1000 | `docker run --rm --entrypoint sh IMAGE -c 'grep ^valkey: /etc/passwd'` | `valkey:x:999:1000`. **True.** |
| 8 | valkey-cli reads the password from `REDISCLI_AUTH` | `docker run --rm --entrypoint sh IMAGE -c 'ls -la /usr/local/bin; valkey-cli --version'`; compose up of init + valkey | `valkey-cli 8.1.10`. The health check answers PONG; without the variable it answers NOAUTH. **True.** |

Found by the store tests, outside the eight facts: **postgres accepted any password on loopback.**
initdb's default is `trust`, and its `pg_hba.conf` lists `host all all 127.0.0.1/32 trust` before the
entrypoint's `host all all all scram-sha-256`. So the health check, documented as an authenticated
SCRAM query, passed with any password (`PGPASSWORD=wrong-password psql -h 127.0.0.1` returned 1).
Fixed with `POSTGRES_INITDB_ARGS: --auth=scram-sha-256`. The entrypoint exports `PGPASSWORD` for
its own init-time psql (`docker-entrypoint.sh` line 359). It is pinned by
`test_postgres_initdb_on_fresh_volume` and the offline rule
`test_postgres_initdb_uses_scram_for_every_connection`.

Docker behaviour the init design relies on, checked the same day: an empty named volume takes the
image mount point's owner and mode on its first mount, through a **read-only** mount too (probe
image with `/mnt/v` at `999:999 0700`: the volume root became `999 999 700`). That is why `-init`
pre-creates each mount point per `volume-owners`.
