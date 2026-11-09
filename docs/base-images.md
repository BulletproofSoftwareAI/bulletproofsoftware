---
title: bulletproofsoftware, base images and vendor-image facts (Task 1.2 / 1.3 evidence)
project: Bulletproof
type: decision record
status: decided 2026-11-08 (later) - Wolfi, re-accepted under the owner's ruling that same-vendor security rebuilds skip the cooldown; one owner item (libexpat1 2.10.0)
date: 2026-11-08
tags: [bulletproof, docker, base-images, wolfi, cooldown, trivy]
repo_path: ~/Code/bulletproof/bulletproofsoftware/docs/base-images.md
---

> [!info] Canonical copy
> This file, `docs/base-images.md`, is the canonical copy. It records the evidence behind the base
> image of every role image (plan Revision 3, "Bases") and behind the "verified:" notes in
> `compose.yaml`. Task 1.6 measurements go to `docs/measurements.md`, not here.

# Decision

**The role images (init, python-services, front) use Wolfi, pinned by index digest:**

```
cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6
```

(`latest` is the only tag Chainguard publishes for this image; the digest is what pins it.) The one
Python runtime is installed from `build/wolfi-python.lock` by `build/install_wolfi_python.sh`. The
lock names every apk package in the runtime, base packages included, with the rule that admitted
it. The build fails unless `apk info -v` then lists exactly that set.

This follows the owner's ruling of 2026-11-08 (below): a same-vendor security rebuild skips the
14-day cooldown, still pinned by exact version. Under it, Wolfi passes all four accept criteria
of plan Revision 3. One package needs the owner's confirmation that the ruling covers it:
`libexpat1` 2.10.0 (see "Owner item").

# Wolfi accept test, re-run under the ruling (2026-11-08)

Cutoff: built on or before **2026-10-25** (14 days before pinning on 2026-11-08). Package build
times come from the `APKINDEX` of `apk.cgr.dev/chainguard` (the repository the image uses), checked
against `packages.wolfi.dev/os` on both architectures. Security fixes come from Wolfi's own
security database, `packages.wolfi.dev/os/security.json`. The exception is applied narrowly: a
package may be younger than the cutoff only when that database names its exact version as the
fix for a CVE, and only that build is pinned (not a later rebuild of it).

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Pinned by digest, digest at least 14 days old | **PASS** | The index served for `sha256:d69a74aa…` hashes to that digest (re-fetched 2026-11-08) and lists linux/amd64 (`sha256:386b3674…`) and linux/arm64 (`sha256:4e354e15…`). The `.sig` tag's bundle names Rekor log index **3431670292**; `rekor.sigstore.dev` returns `integratedTime` **2026-10-24T01:09:45Z** for it. |
| 2 | Python 3.14 and Node 26 at exact package versions | **PASS** | `python-3.14=3.14.8_git20261021-r2` and `nodejs-26=26.12.1-r2`, both cooled. `python3 --version`: `Python 3.14.8`; `node --version`: `v26.12.1` (probe image, both architectures). Every one of the 42 probe packages is cooled, except the two security builds below; the same set and versions on both architectures. |
| 3 | Both architectures build | **PASS** | init, python-services and front each build for linux/arm64 (native) and linux/amd64 (emulated). `uname -m` gives `aarch64` and `x86_64`, and `python3 --version` gives `Python 3.14.8` in all six. |
| 4 | `trivy image --severity HIGH,CRITICAL --ignore-unfixed` finds nothing fixable | **PASS** | 0 findings in each of the six role builds and in both Node probes (trivy 0.69.1, 2026-11-08). |

Negative control: the same Python install with only cooled builds (`libexpat1=2.9.0-r0`,
`py3-pip-wheel=26.2.2-r0`) gives exactly the 4 HIGH of the first run, so the scanner sees this
image type.

**Packages admitted by the security-rebuild rule** (every other package is `cooled`; the rule per
package is recorded in `build/wolfi-python.lock`):

| Package | Pinned | Built | Fixes (Wolfi security database) | Newest cooled | Same upstream version? |
|---|---|---|---|---|---|
| `py3-pip-wheel` | 26.2.2-r2 | 2026-10-29 | r1: CVE-2026-114613; r2: CVE-2026-111943 | 26.2.2-r0 | yes (Wolfi rebuild of 26.2.2) |
| `libexpat1` | 2.10.0-r0 | 2026-11-02 | CVE-2026-113351, CVE-2026-115506 | 2.9.0-r0 | **no**: a new upstream minor, see "Owner item" |

Younger builds that are **not** security fixes stay out; each is pinned to its newest cooled build:
`gdbm` 1.26-r8 (r9 is newer), `libbz2-1` 1.0.8-r27 (r30), `libstdc++` 16.2.0-r1 (r2), `libuuid`
2.42.4-r1 (r2), `libzstd1` 1.5.7-r11 (r13), `mpdecimal` 4.0.1-r5 (r6), `ncurses` and
`ncurses-terminfo-base` 6.6.20261024-r0 (6.6.20261107-r0), `xz` 5.8.4-r0 (r1), and for Node
`libnghttp2-14` 1.70.0-r6 (1.71.0-r0). `libexpat1` 2.10.0-r1 (2026-11-04) records no fix, so r0 is
pinned. Python itself stays at the cooled 3.14.8 build: the newer 3.14.10 builds fix no HIGH or
CRITICAL finding in the role images.

The Node probe set, for the Node roles to come (`-node-services`, `-workspace`): the Python set
plus `nodejs-26=26.12.1-r2`, `c-ares=1.34.9-r0`, `icu78-data-full=78.3-r4`, `libicu78=78.3-r4`,
`libuv=1.53.0-r0` and `libnghttp2-14=1.70.0-r6`, all cooled.

How Wolfi's Python differs from the Debian base, and what the images do about it:
- The interpreter is `/usr/bin/python3` (3.14.8, a git snapshot of the 3.14 branch, not a tagged
  CPython release). There is no system pip. `ensurepip` and its wheel
  (`/usr/share/python-wheels`, from `py3-pip-wheel`) are removed in every runtime stage, and the
  build fails if any of them survives. The apk database still lists `py3-pip-wheel`, at the fixed
  build, so the scan stays truthful about it.
- Users are made with BusyBox `addgroup`/`adduser`. The init scripts were already tested under
  BusyBox sh (`tests/container/test_scripts_busybox.py`).
- The base index carries only amd64 and arm64, so a riscv64 build stops at `FROM`.
  `test_build_refuses_unknown_arch` also forces `TARGETARCH=riscv64` on arm64 to prove that
  `check_arch.sh` still runs first and stops the build.

## Owner item: libexpat1 2.10.0

The ruling's wording, both in the options put to the owner and in design 3.6, is "a same-version
security rebuild" or "the vendor's own rebuild to fix a CVE". Wolfi fixed the two expat CVEs by
packaging **upstream expat 2.10.0**, not by rebuilding 2.9.0: its `2.9.0-r1` (built the same day)
records no fix. So `libexpat1=2.10.0-r0` is Wolfi's own security build, but a new upstream minor,
not a same-version rebuild. It is pinned here because the option the owner chose stated that "Wolfi
then passes all four criteria (0 findings)", which holds only with this build. If the owner reads
the rule as same upstream version only, `libexpat1` goes back to 2.9.0-r0. Wolfi then has 2 fixable
HIGH (CVE-2026-113351, CVE-2026-115506) until 2.10.0 cools on 2026-11-16, and Task 9.2 blocks
publishing until then. libexpat is a hard dependency of `python-3.14-base`, so it cannot be left
out.

# History: the first accept test and the Debian fallback

Kept as the evidence behind the owner's ruling. The role images no longer use Debian.

## First run (2026-11-08, strict cooldown)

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

## The Debian fallback (used until the re-run; superseded)

| Image | Tag last pushed (Docker Hub API) | Index digest |
|---|---|---|
| `library/python:3.14.9-slim-trixie` | 2026-10-24T08:08:12Z (config created 2026-10-21) | `sha256:35caba83af2fe6da9a5d922f9b0156f21d1246a48278c58a08bd253303ba42e8` |
| `library/node:26.12.0-trixie-slim` | 2026-10-21T05:42:38Z | `sha256:e556a144463cc8dc53afe8de6d2fa0db5c132fd39ffa232c17641bd40df2bf11` |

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

## Owner ruling (2026-11-08): option 1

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
