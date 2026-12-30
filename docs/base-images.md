---
title: bulletproofsoftware, base images and vendor-image facts (Task 1.2 / 1.3 evidence)
project: Bulletproof
type: decision record
status: decided 2026-11-08 (later) - Wolfi, under the owner's ruling read strictly (same upstream version only, D1, confirmed by the owner 2026-11-10); libexpat1 re-pinned to the cooled 2.10.0-r0 on 2026-11-16 under D1 (cutoff 2026-11-02; made autonomously, pending the owner's review); Task 1.5 third-party tools recorded; 2026-12-07: python-3.14 re-pinned to the cooled 3.14.10 (cutoff 2026-11-23) and openssl-4.0 to 4.0.4-r0 under the owner's exception ruling of 2026-12-07; 2026-12-18: nodejs-26 re-pinned to 26.15.1-r0 under the owner's exception ruling of 2026-12-18 (v1.0.5); 2026-12-18: Caddy's Go toolchain to 1.26.12 and golang.org/x/net to v0.64.0 under the owner's exceptions of 2026-12-18 (v1.0.5)
date: 2026-11-08
tags: [bulletproof, docker, base-images, wolfi, cooldown, trivy]
repo_path: ~/Code/bulletproof/bulletproofsoftware/docs/base-images.md
---

> [!info] Canonical copy
> This file, `docs/base-images.md`, is the canonical copy. It records the evidence behind the base
> image of every role image (plan Revision 3, "Bases"), behind the third-party tools the role
> images download (`build/third-party.lock`), and behind the "verified:" notes in `compose.yaml`. Task 1.6 measurements go to `docs/measurements.md`, not here.

# Decision

**The role images (init, python-services, workspace, front) use Wolfi, pinned by index digest:**

```
cgr.dev/chainguard/wolfi-base:latest@sha256:d69a74aa929a006d05880a9287fbbf89aa278d55d7239955331f239122824ba6
```

(`latest` is the only tag Chainguard publishes for this image; the digest is what pins it.) The one
Python runtime is installed from `build/wolfi-python.lock` by `build/install_wolfi_python.sh`. The
lock names every apk package in the runtime, base packages included, with the rule that admitted
it. The build fails unless `apk info -v` then lists exactly that set.

This follows the owner's ruling of 2026-11-08 (below): a same-vendor security rebuild skips the
14-day cooldown, still pinned by exact version. The ruling is read strictly (decision D1, below):
only a rebuild of the **same upstream version** as a cooled build qualifies, and
`build/install_wolfi_python.sh` refuses any other security pin. Wolfi passes criteria 1 to 3. On
criterion 4 it carried **2 fixable HIGH** in `libexpat1` until the fixed upstream release cooled on
**2026-11-16**; Task 9.2 blocked publishing until then (nothing is published in Milestone 1). On
2026-11-16 the lock was re-pinned under D1: `libexpat1=2.10.0-r0` is `cooled`, the cutoff is
**2026-11-02**, and the lock has no security exception left ("Re-pin of libexpat1 (2026-11-16)",
below). On 2026-12-07 the lock was re-pinned for the v1.0.3 release scan's three HIGH: the cutoff
is **2026-11-23**, `python-3.14*` is the cooled 3.14.10, and the OpenSSL 4.0 packages are 4.0.4-r0
under a third rule, `exception`, the owner's ruling of 2026-12-07, which admits that one build and
nothing else ("Re-pin of python-3.14 and openssl-4.0 (2026-12-07)", below). On 2026-12-18 the
owner's second exception ruling admitted one more build the same way, `nodejs-26` 26.15.1-r0 in
`build/wolfi-node.lock`, for v1.0.5 ("Re-pin of nodejs-26 (2026-12-18)", below).

# Wolfi accept test, re-run under the ruling (2026-11-08)

Cutoff: built on or before **2026-10-25** (14 days before pinning on 2026-11-08). Package build
times come from the `APKINDEX` of `apk.cgr.dev/chainguard` (the repository the image uses), checked
against `packages.wolfi.dev/os` on both architectures. Security fixes come from Wolfi's own
security database, `packages.wolfi.dev/os/security.json`. The exception is applied narrowly: a
package may be younger than the cutoff only when that database names its exact version as the
fix for a CVE, only that build is pinned (not a later rebuild of it), and (D1) it is a rebuild
of the same upstream version as a cooled build. Each security line names that cooled build as
`rebuild_of=<version>@<built>`; the installer refuses the line if the upstream versions (the
version without `-r<N>`) differ, if its build number is not higher, or if it was not built later.
The cutoff is a line of the lock itself (`cutoff=2026-10-25`), so the installer also refuses a
`cooled` pin built after it, a `security` pin built on or before it, and a `rebuild_of` dated
after it. None of the dates is taken on trust: after `apk update` has fetched the APKINDEX and
verified its signature, the installer requires every pin and every `rebuild_of` build to be in
that index with a build time (`t:`) on the recorded UTC date, and stops the build if the index
cannot be read. The cooldown itself is also checked in the build: the cutoff must be at least
14 days (UTC dates) before the build, and every `cooled` pin and `rebuild_of` build must be at
least 14 days old at the build's time by its `t:` (security pins skip the cooldown). `apk add`
then installs from that same cached index (`--cache-max-age 525600`; `--no-cache` would fetch a
new one), and the build fails if the index files changed during the install. A real build logs
`install_wolfi_python: signed APKINDEX: 36 pins and 1 rebuild_of builds listed with the
recorded build dates (cutoff 2026-10-25)` and no `fetch` line from `apk add`.
`tests/build/test_wolfi_python_lock.py` drives the same checks with an index fixture, with
negative controls for each rule (among them a fabricated `rebuild_of` that the index dates
differently) and the old `libexpat1=2.10.0-r0` line. Since the re-pin of 2026-11-16 the lock's
line is `cutoff=2026-11-02` and a real build logs `36 pins and 0 rebuild_of builds listed with the
recorded build dates (cutoff 2026-11-02)`.

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Pinned by digest, digest at least 14 days old | **PASS** | The index served for `sha256:d69a74aa…` hashes to that digest (re-fetched 2026-11-08) and lists linux/amd64 (`sha256:386b3674…`) and linux/arm64 (`sha256:4e354e15…`). The `.sig` tag's bundle names Rekor log index **3431670292**; `rekor.sigstore.dev` returns `integratedTime` **2026-10-24T01:09:45Z** for it. |
| 2 | Python 3.14 and Node 26 at exact package versions | **PASS** | `python-3.14=3.14.8_git20261021-r2` and `nodejs-26=26.12.1-r2`, both cooled. `python3 --version`: `Python 3.14.8`; `node --version`: `v26.12.1` (probe image, both architectures; since the 2026-11-25 re-pin `nodejs-26=26.13.1-r0`, `v26.13.1`: "Re-pin of nodejs-26 (2026-11-25)"; since the 2026-12-18 re-pin `nodejs-26=26.15.1-r0` under the owner's exception, `v26.15.1`: "Re-pin of nodejs-26 (2026-12-18)"; since the 2026-12-07 re-pin
`python-3.14=3.14.10_git20261118-r0`, `Python 3.14.10`: "Re-pin of python-3.14 and openssl-4.0
(2026-12-07)"). Every one of the 42 probe packages is cooled since the 2026-11-16 re-pin (the two former security builds, `libexpat1` and `py3-pip-wheel`, are now cooled too; before it they were the two exceptions); the same set and versions on both architectures. |
| 3 | Both architectures build | **PASS** | init, python-services and front each build for linux/arm64 (native) and linux/amd64 (emulated). `uname -m` gives `aarch64` and `x86_64`, and `python3 --version` gives `Python 3.14.8` in all six. |
| 4 | `trivy image --severity HIGH,CRITICAL --ignore-unfixed` finds nothing fixable | **PASS since the 2026-11-16 re-pin** (0 findings in all four role images on both architectures; "Re-pin of libexpat1 (2026-11-16)"). It was FAIL from 2026-11-08 until then | Under D1: 2 HIGH in `libexpat1` 2.9.0-r0 (CVE-2026-113351, CVE-2026-115506) in every role build; the fix, upstream 2.10.0-r0, cools on 2026-11-16. With `libexpat1=2.10.0-r0` (the first reading of the ruling) the six role builds and both Node probes had 0 findings (trivy 0.69.1, 2026-11-08). Counts per image: "Scan of the Task 1.5 images". |

Negative control: the same Python install with only cooled builds (`libexpat1=2.9.0-r0`,
`py3-pip-wheel=26.2.2-r0`) gives exactly the 4 HIGH of the first run, so the scanner sees this
image type.

**Packages considered under the security-rebuild rule** (every other package is `cooled`; the rule
per package is recorded in `build/wolfi-python.lock`):

| Package | Fixed build | Built | Fixes (Wolfi security database) | Newest cooled | Same upstream version? | Pinned |
|---|---|---|---|---|---|---|
| `py3-pip-wheel` | 26.2.2-r2 | 2026-10-29 | r1: CVE-2026-114613; r2: CVE-2026-111943 | 26.2.2-r0 (2026-10-21) | yes (Wolfi rebuild of 26.2.2) | 26.2.2-r2, `security`; `cooled` since 2026-11-16 (cutoff 2026-11-02) |
| `libexpat1` | 2.10.0-r0 | 2026-11-02 | CVE-2026-113351, CVE-2026-115506 | 2.9.0-r0 (2026-10-06) | **no**: a new upstream minor | 2.9.0-r0, `cooled` (D1); 2.10.0-r0, `cooled`, since 2026-11-16 |

Younger builds that are **not** security fixes stay out; each is pinned to its newest cooled build:
`gdbm` 1.26-r8 (r9 is newer), `libbz2-1` 1.0.8-r27 (r30), `libstdc++` 16.2.0-r1 (r2), `libuuid`
2.42.4-r1 (r2), `libzstd1` 1.5.7-r11 (r13), `mpdecimal` 4.0.1-r5 (r6), `ncurses` and
`ncurses-terminfo-base` 6.6.20261024-r0 (6.6.20261107-r0), `xz` 5.8.4-r0 (r1), and for Node
`libnghttp2-14` 1.70.0-r6 (1.71.0-r0). `libexpat1` 2.9.0-r1 (2026-11-02) and 2.10.0-r1 (2026-11-04)
record no fix. Python itself stays at the cooled 3.14.8 build: the newer 3.14.10 builds fix no HIGH or
CRITICAL finding in the role images. (These were the newest cooled builds under the 2026-10-25
cutoff. The 2026-11-16 re-pin moved only `libexpat1`; under its cutoff, 2026-11-02, newer cooled
builds exist for most of them and were not taken: "Re-pin of libexpat1 (2026-11-16)".)

The Node probe set, for the Node roles to come (`-node-services`, `-workspace`): the Python set
plus `nodejs-26=26.12.1-r2`, `c-ares=1.34.9-r0`, `icu78-data-full=78.3-r4`, `libicu78=78.3-r4`,
`libuv=1.53.0-r0` and `libnghttp2-14=1.70.0-r6`, all cooled. (Since the 2026-11-25 re-pin:
`nodejs-26=26.13.1-r0`, `icu79-data-full=79.1-r2` and `libicu79=79.1-r2` in place of the 26.12.1
and ICU 78 lines, the other three unchanged: "Re-pin of nodejs-26 (2026-11-25)".)
`build/wolfi-node.lock` (Task 2.2) pins exactly these six on top of `build/wolfi-python.lock`, and `install_wolfi_python.sh
wolfi-python.lock wolfi-node.lock` installs both. The Node image, which carries the one Python
too (plan Revision 8, owner's answer 3), waits for memory's release (`docs/plan.md`, Task 2.2, M2).

memory's native addon (Task 2.2, conductor's ruling of 2026-11-17). memory's proof engine opens
SQLite through `better-sqlite3`, a native addon, and the image carries no compiler and no Node
headers (Wolfi ships no `nodejs-26-dev`) to build one. From 13.0.0 the addon publishes no GitHub
release assets: its npm package itself carries Node-API prebuilds (`prebuilds/linux-x64.node`,
`prebuilds/linux-arm64.node`, glibc 2.34 or later, one binary for every Node version) and its
`package.json` names no install script (memory's `package-lock.json` still marks it
`hasInstallScript`), so `npm ci --ignore-scripts` installs a working package. The pin in
`build/third-party.lock` is that package's registry tarball, by URL, size and sha256, one archive
for both architectures (13.2.0, published 2026-11-14). The build refuses a pin whose version is not
the one memory's `package-lock.json` locks, or that is not the registry tarball of that version,
and a `build/` directory inside `node_modules/better-sqlite3` (the loader would prefer a compiled
binding), as a file, a directory or a link. It
fetches the pinned tarball through `build/fetch_verified.py`, unpacks only
`package/prebuilds/linux-<x64|arm64>.node`, requires npm's copy to be byte-identical to it, and
removes every other prebuild (the other architecture's, musl's, macOS's and Windows'), so the one
binding left is the one checked. No script from either archive runs. The builder then opens an
in-memory database with it, and the runtime stage checks that exactly this architecture's
prebuild is left, with no `build/` beside it, root-owned and writable by no one else. Nothing is
fetched at run time. Until 12.x the pin was the GitHub release asset
`better-sqlite3-v<version>-node-v<ABI>-linux-<arm64|x64>.tar.gz` (12.11.1, Node ABI 147). If
memory replaces `better-sqlite3` with Node's own `node:sqlite`, the addon and this pin go away.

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

## Decision D1: libexpat1 stays at the cooled 2.9.0

> [!note] Made autonomously during the owner's flight 2026-11-08; **confirmed by the owner on 2026-11-10**
> (strict reading kept; widening the exception to a new upstream minor was rejected).
> The ruling is read strictly: a "same-vendor security rebuild" is the same upstream version
> rebuilt to fix a CVE. A new upstream release (2.9.0 -> 2.10.0) does not qualify, so
> `libexpat1` is pinned to its newest cooled build, **2.9.0-r0** (built 2026-10-06), and
> `py3-pip-wheel` 26.2.2-r2 stays (the same upstream 26.2.2 as the cooled 26.2.2-r0).
> Consequence: **2 fixable HIGH** (CVE-2026-113351, CVE-2026-115506) in every role image until
> `libexpat1` 2.10.0-r0 cools. It was built 2026-11-02T11:55Z on both architectures (APKINDEX of
> `apk.cgr.dev/chainguard`, re-fetched 2026-11-08), so it cools on **2026-11-16**. Task 9.2 blocks
> publishing until then. On or after 2026-11-16, re-pin `libexpat1=2.10.0-r0` as `cooled`
> (a new pinning date moves the cutoff). To reverse D1 instead, pin `libexpat1=2.10.0-r0` again; the installer then
> refuses it as a security pin, so the reversal also means relaxing `rebuild_of`.

> [!note] Re-pinned on 2026-11-16 under D1: made autonomously, **pending the owner's review**
> The re-pin D1 provides for was done on its first allowed day: `libexpat1=2.10.0-r0 cooled
> built=2026-11-02`, pinning date 2026-11-16, cutoff 2026-11-02. Details, the rules the moved cutoff
> touches and the re-scan: "Re-pin of libexpat1 (2026-11-16)", below. The text above is D1 as
> decided and confirmed, kept as history.

The background, as first written for the owner. The ruling's wording, both in the options put to the owner and in design 3.6, is "a same-version
security rebuild" or "the vendor's own rebuild to fix a CVE". Wolfi fixed the two expat CVEs by
packaging **upstream expat 2.10.0**, not by rebuilding 2.9.0: its `2.9.0-r1` (built the same day)
records no fix. So `libexpat1=2.10.0-r0` is Wolfi's own security build, but a new upstream minor,
not a same-version rebuild. It is pinned here because the option the owner chose stated that "Wolfi
then passes all four criteria (0 findings)", which holds only with this build. If the owner reads
the rule as same upstream version only, `libexpat1` goes back to 2.9.0-r0. Wolfi then has 2 fixable
HIGH (CVE-2026-113351, CVE-2026-115506) until 2.10.0 cools on 2026-11-16, and Task 9.2 blocks
publishing until then. libexpat is a hard dependency of `python-3.14-base`, so it cannot be left
out.

## Note: py3-pip-wheel 26.2.2-r2

Wolfi's security database gives `py3-pip` 26.2.2-r2 the fixes `CVE-2026-111943` and `GO-2026-6809`.
trivy's title for that CVE is a Go `crypto/x509` flaw, and it reports the same CVE against Go's
stdlib in Caddy's 2.11.7 release binary. pip contains no Go, so the r2 entry looks like a mis-attribution by
Wolfi. The narrow rule still admits r2: the database names that exact build as a fix, and it is
the same upstream pip 26.2.2. Pinning r1 instead (which fixes CVE-2026-114613) would bring back
one HIGH whose fix and finding both come from that one entry. Since the re-pin of 2026-11-16
(cutoff 2026-11-02) r2, built 2026-10-29, is simply `cooled` and needs no exception. Either way the wheel file is deleted
from every runtime image; only the apk database entry stays.

# Third-party tools (Task 1.5, 2026-11-08)

Release archives downloaded outside apk follow the same rule as the base packages: published on
or before the cutoff (**2026-10-25**, `cooled`), or a younger same-vendor security rebuild
(`security`, with `fixes`). `build/third-party.lock` pins each one by version and by SHA-256 per
architecture. `build/fetch_verified.py` runs in a builder stage: it downloads only GitHub release
archives over https and the Go project's toolchain archives from `https://dl.google.com/go/`,
refuses an archive whose SHA-256 differs from the lock, and only then extracts it, with tarfile's
`tar` filter and only the listed members. Nothing is piped to a shell. Each SHA-256 was computed
from the downloaded archive and checked against the checksums the project publishes (s6-overlay:
the `.sha256` file next to each archive; Go: `go.dev/dl/?mode=json`).

| Tool | Version | Published | Rule | License | Archive (arch) | SHA-256 |
|---|---|---|---|---|---|---|
| s6-overlay | 3.2.3.2 | 2026-07-16 | cooled | ISC | `s6-overlay-noarch.tar.xz` | `5379750ed30a84bbd2e2dd74847ba6b5bd29cd0b2e3ea2ec58049b57eb2eda12` |
| | | | | | `s6-overlay-x86_64.tar.xz` (amd64) | `e6befcc96a437a3831386ecfc51808c5d3e939dc5fe3c02ae9284599e8aa2408` |
| | | | | | `s6-overlay-aarch64.tar.xz` (arm64) | `b17f17a82e7a515c682a91edaf2ffdabb73f891981b6c1fd712115693a2f8b4c` |
| Go toolchain (builds Caddy; builder stage only) | 1.26.12 | 2026-12-08 | exception (owner, 2026-12-18) | BSD-3-Clause | `go1.26.12.linux-amd64.tar.gz` | `625e6b3f7170876645a980a9c5813c1bba8b3182ba2d06f002b8dcbb599b9f1f` |
| | | | | | `go1.26.12.linux-arm64.tar.gz` | `f9d17b1a3568a74cf5ff519f43de64dd6b90460fb0fc875324b3df8aba991428` |
| IBM Plex Sans (the home app's font) | 1.1.0 | 2024-11-11 | cooled | OFL-1.1 | `plex-sans-1.1.0.tgz` (noarch) | `c3818979c2a2c82927ea3e7c485e389a18de0b7462887dd4f7acc9a525568962` |
| IBM Plex Sans Condensed (figures) | 1.1.0 | 2024-11-11 | cooled | OFL-1.1 | `plex-sans-condensed-1.1.0.tgz` (noarch) | `2ebf09d0b32873692b14d34b6d7665c20c1ab8193d2f7e2fa290b0272a4f8868` |
| ttyd (the terminal's server; Task 4.4) | 1.7.7 | 2024-03-30 | cooled | MIT | `ttyd.x86_64` (amd64; a bare binary, not an archive) | `8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55` |
| | | | | | `ttyd.aarch64` (arm64) | `b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165` |
| xterm.js (the Terminal page's screen; Task 4.4) | 6.0.0 | 2025-12-22 | cooled | MIT | `xterm-6.0.0.tgz` (noarch) | `908e66e04af6c8dc6b00dd3b54de088e2e81e5ed866284fd6c2fb3c2d1c7a3f6` |
| xterm.js fit addon | 0.11.0 | 2025-12-22 | cooled | MIT | `addon-fit-0.11.0.tgz` (noarch) | `26003b4517a132b64e4ff228fd88a5fda3fff5e606c76093f6dcff772e9ecec0` |

The last three tools were pinned on 2026-11-18 for Task 4.4; how each was chosen and what was
measured is under "ttyd (Task 4.4, 2026-11-18)" below.

Go 1.26.10's toolchain module is dated 2026-10-19T22:20:36Z on `proxy.golang.org`, and
`dl.google.com` gives the archive a Last-Modified of 2026-10-20; the later date is recorded.
Since 2026-12-18 the pin is Go 1.26.12, under the owner's exception ("Re-pin of Go and
golang.org/x/net (2026-12-18)", below).

**The home app's fonts** (Task 1.7, plan Revision 6, call 14) come from a third origin, kept
as narrow as the other two: `https://registry.npmjs.org/@ibm/plex-sans/` and
`.../@ibm/plex-sans-condensed/` only, each tarball named by its own package and a version
(`fetch_verified.py`'s URL rule; any other package, scope or host is refused). One tarball
serves every architecture, so these entries list a `noarch` file only; an entry with one
architecture is still refused. Each SHA-256 was computed from the downloaded tarball after
checking it against the sha512 `integrity` value the registry publishes. The front image takes
five WOFF2 files unmodified (Sans 400, 500, 600 and 700; Condensed 600) and the SIL OFL 1.1 of
each package, which it installs under `/usr/share/licenses/ibm-plex-sans*/`. (Since Milestone 3, slice S1 the fonts and their licences ship with the home app in the `-python-services` image.)
Caddy is not a downloaded archive any more: it is built from source (D2, "Caddy built from
source" below). `test_pinned_third_party_versions_are_what_ships` checks that the built images
run Caddy v2.11.7 built with Go 1.26.10 and the fixed modules, and that the
front image carries no Go toolchain. (Until Milestone 3, slice S1 it also checked s6-overlay 3.2.3.2 in
`-front`; no image carries s6-overlay now.)

**event-router's venv** (in `-python-services`) is built in a builder stage from the same Wolfi
digest and locked Python. pip exists only there, from the venv's own `ensurepip`. The component
source is fetched with `build/fetch_components.py` at its `components.lock` commit
(`48202d34f4fb5323149da93492d020b1b6f91ee1`, tag v1.3.0). `build/stage_component.py` exports only
the files in `build/components/event-router.files`. `build/components/event-router.requirements.txt`
pins 24 packages by version and wheel SHA-256 for aarch64 and x86_64, all uploaded on or before
the cutoff, and pip installs them with `--require-hashes --only-binary=:all: --no-deps`. pip is
then uninstalled from the venv. Two of the component's own pins have no wheels for Python 3.14, so
they are overridden, with a review note in `build/components/event-router.overrides`: pydantic
2.10.4 -> 2.14.1 and pyyaml 6.0.2 -> 6.0.3. `build/check_component_pins.py` fails the build if a
component pin moves or an override goes stale.

**governance's venv** (in `-workspace`, Task 4.2) is built the same way, in the workspace image's
builder stage `plugins`, by `build/components/governance.sh` from governance's `requirements.txt` at
its `components.lock` commit (`2b7c623b02ebed549b5714ede9b80f2d494647dd`, tag governance--v0.8.0; its
requirements.txt differs from governance--v0.3.6's, from which the lock was made, in httpx, 0.29.0 since v0.6.2,
and in portalocker, 4.4.2 since v0.3.13, which the stack does not take).
`build/components/governance.requirements.txt` pins the component's own 21 packages (PyYAML,
httpx, numpy, qdrant-client and their dependencies) by version and wheel SHA-256 for aarch64 and
x86_64, those of the component apart from portalocker, kept at 3.2.0 (`governance.overrides`: v0.3.13's 4.4.2 is a
major bump, which needs the owner). Every wheel was uploaded on or before the
cutoff 2026-11-26, the newest (httpx 0.29.0) on that day; `governance.wheels.json` is the record
`build/lock_pypi.py --verify` checks. The final stage copies it to `/opt/bp/governance/venv`, links
`/usr/local/governance-venv` to it (the interpreter governance's hooks look for when no variable
names one), and checks that it imports. The plugin's own files are in the plugin seed
(`/opt/bp/claude-seed`, `build/seed_marketplace.py`), not here.

**s6-overlay as non-root (history).** Milestone 3, slice S1 (2026-11-17) took s6 out of `-front`: it
runs Caddy alone under Docker's own init with one noexec `/tmp`, the home app is the service
`bphome` of `-python-services`, no tmpfs in the stack is exec, and `test_no_tmpfs_is_exec` pins
that (it replaced `test_only_the_s6_run_tmpfs_is_exec`). What follows records how it ran until
then. Since plan Revision 8 this applied to `-front` only (Caddy and the
home app as uid 7200, until Milestone 3's spec check); no service container runs s6, and the
`-python-services` image no longer carries it (see "One container per service" below). `-front`
runs s6-overlay as uid 7200 (it was first measured in `-python-services` as 7100, Task 1.5). s6
keeps all its runtime state in `/run`, so that tmpfs is `uid=7200,gid=7200,mode=0700,exec`.
`exec` is needed because stage0 execs `/run/s6/basedir/bin/init`, and Docker mounts tmpfs
`noexec` by default ("Permission denied"); s6-overlay v3 needs it. The trade-off: a writable and
exec `/run` gives the uid a plain path for running a native binary it writes there. It could
already run one through `memfd_create`, so this removes a hurdle rather than adding an ability.
Only `-front`'s `/run` is exec (0700, owned by 7200); every `/tmp` stays `noexec`, and
`test_only_the_s6_run_tmpfs_is_exec` pins both.
The services are in a user bundle (`/etc/s6-overlay/user-bundles.d/user/contents.d`). s6-overlay
3.2.3 writes the legacy `user` bundle definition into `s6-rc.d` at boot, which fails on the
read-only root.

## Scan of the Task 1.5 images (2026-11-08)

Images built at commit `c80b59f` (D1 and D2 in), each role for linux/arm64 (native) and
linux/amd64 (emulated; front's Caddy is cross-compiled), then `trivy image --scanners vuln
--severity HIGH,CRITICAL --ignore-unfixed` (trivy 0.69.1):

| Role | arm64 | amd64 | Findings |
|---|---|---|---|
| init | 2 HIGH | 2 HIGH | `libexpat1` 2.9.0-r0: CVE-2026-113351, CVE-2026-115506 (D1; the fix cools 2026-11-16) |
| python-services | 2 HIGH | 2 HIGH | the same two `libexpat1`. s6-overlay 3.2.3.2 and the event-router venv add none |
| front | 3 HIGH | 3 HIGH | the same two `libexpat1`, plus `/usr/bin/caddy`: golang.org/x/net 0.60.0, CVE-2026-78661 (D2; x/net 0.62.0 cools 2026-11-10; closed 2026-11-14, below) |

`uname -m` gives `aarch64` and `x86_64`, and `python3 --version` gives `Python 3.14.8` in all six.
In the amd64 front image `caddy build-info` reports `go1.26.10` and `GOARCH=amd64`. Before D1 and
D2 (commit `1e0e5a7`) the counts were 0, 0 and 7 (all 7 in Caddy's release binary).

**Re-scan of front, 2026-11-14** (x/net 0.62.0 in `build/caddy/go.mod`). The front image was
rebuilt for linux/arm64 (native, `docker compose --env-file dev.env build`) and linux/amd64
(emulated; `docker buildx build --platform linux/amd64 --build-context bpbuild=build --load`, tag
`:amd64-check`; Caddy cross-compiled) and scanned with the same command (trivy 0.69.1, DB of
2026-11-13), run uncached (`--cache-backend memory`):

| Role | arm64 | amd64 | Findings |
|---|---|---|---|
| front, before (x/net 0.60.0) | 3 HIGH | 3 HIGH | the two `libexpat1`, plus `/usr/bin/caddy`: golang.org/x/net 0.60.0, CVE-2026-78661 |
| front, after (x/net 0.62.0) | 2 HIGH | 2 HIGH | the two `libexpat1` only (D1); `/usr/bin/caddy` (162 Go packages) has none |

`caddy build-info` reports `go1.26.10`, Caddy v2.11.7, x/net v0.62.0 and go-jose v4.1.6 in both,
with `GOARCH=amd64` in the amd64 image. A first run that used trivy's on-disk cache reported 0 for
the amd64 image, without the `libexpat1` pair, although `libexpat1` 2.9.0-r0 is installed there;
the uncached run gives 2, so the counts above are the uncached ones. So from 2026-11-16, with
`libexpat1` re-pinned, every role is expected to scan clean; the re-scan is in "Re-pin of
libexpat1 (2026-11-16)", below.

## Re-pin of libexpat1 (2026-11-16)

Done under D1 on the first day it allows, autonomously (no owner available that day), and
**pending the owner's review**.

**The index, re-fetched 2026-11-16.** `apk update` in the pinned base
(`docker run --rm --platform linux/arm64|linux/amd64` of the digest above; apk verifies the
index's signature against `wolfi-keys`) fetched `https://apk.cgr.dev/chainguard/aarch64/APKINDEX.tar.gz`
and `.../x86_64/APKINDEX.tar.gz`. Both list `libexpat1` `V:2.10.0-r0` with `t:1793620546`, that
is **2026-11-02T11:55:46Z**, and the same dependencies as 2.9.0-r0 (`so:libc.so.6`, and on
aarch64 `so:ld-linux-aarch64.so.1`). Every other pin of the lock is listed with its recorded date
on both architectures.

**The new lock line** is `libexpat1=2.10.0-r0 cooled built=2026-11-02`, with the pinning date
2026-11-16 and so the cutoff **2026-11-02** (`cutoff=2026-11-02`). What the moved cutoff does to
the other lines, by the rules the installer and `tests/build/test_wolfi_python_lock.py` enforce:
- `py3-pip-wheel=26.2.2-r2` (built 2026-10-29) is on or before the new cutoff. The installer
  refuses a `security` pin built on or before the cutoff ("pin it as cooled"), and the test's rule
  check reports it ("is cooled; it needs no exception"), so the line becomes
  `py3-pip-wheel=26.2.2-r2 cooled built=2026-10-29`, without `fixes` or `rebuild_of`. Same version,
  same build; the lock has no `security` line left.
- Every other `cooled` pin was built on or before 2026-10-25, so it stays cooled; none changes.
- The build-time cooldown: the cutoff passes from 2026-11-16 (14 dates), but `libexpat1`
  2.10.0-r0 is the youngest cooled pin, so an image build is refused until it is 14 days old by its
  `t:`, at **2026-11-16T11:55:46Z** (`test_real_lock_builds_only_once_libexpat1_is_14_days_old`).

**Newer cooled builds available under the new cutoff and not taken** (the re-pin moves
`libexpat1` only; the same on both architectures): `apk-tools` 2.14.12-r0, `ca-certificates-bundle`
20261020-r0, `gdbm` 1.26-r9, `glibc-2.44`, `glibc-2.44-locale-posix`, `ld-linux-2.44` and
`libcrypt1-2.44` 2.44-r13, `libbrotlicommon1`, `libbrotlidec1` and `libbrotlienc1` 1.2.1-r3,
`libbz2-1` 1.0.8-r29, `libgcc` and `libstdc++` 16.2.0-r2, `libuuid` 2.42.4-r2, `libxcrypt`
4.5.2-r7, `libzstd1` 1.5.7-r13, `mpdecimal` 4.0.1-r6, `ncurses` and `ncurses-terminfo-base`
6.6.20261031-r0, `openssl-provider-legacy-allowed` 4.1.0-r0, `python-3.14`, `python-3.14-base` and
`python-3.14-runtime` 3.14.10_git20261028-r0, `wolfi-baselayout` 20230201-r31 and `zlib`
1.3.2.1_rc20260921-r1.

**Re-scan.** Before the re-pin, the images built at `341f893` for linux/arm64 and linux/amd64
and scanned with the criterion 4 command (trivy 0.69.1, DB of 2026-11-16, `--cache-backend memory`)
gave **2 HIGH** each in init, python-services, workspace and front: `libexpat1` 2.9.0-r0,
CVE-2026-113351 and CVE-2026-115506, fixed in 2.10.0-r0.

After the re-pin, the role images were built from the re-pinned lock at `f612b25` between
2026-11-16T11:56Z and 12:05Z, as soon as the installer's own cooldown check allowed it
(2026-11-16T11:55:46Z, above), for linux/arm64 and linux/amd64. The same command reports
**0 findings in all eight builds**: init, python-services, workspace and front on both
architectures; trivy's summary line for each target reads 0, and no CVE is listed.

## Re-pin of nodejs-26 (2026-11-25)

**Why.** The 1.0.0 release dry run on `ad2f6b4` stopped at its image-risk step: trivy reported
**CVE-2026-123863 (HIGH)** in `nodejs-26` 26.12.1-r2 in the `-node-services` image, fixed in
26.13.1-r0. Wolfi's security database (`packages.wolfi.dev/os/security.json`, read 2026-11-25)
records 26.13.1-r0 as the fix for CVE-2026-123863 and GHSA-cwc7-c9hg-jq89. The owner chose to bump
it before the release.

**The pin.** 26.13.1-r0 is a new upstream release, not a rebuild of a cooled 26.12.1 build, so D1
admits it only as `cooled`. Both architectures' signed APKINDEX (`apk.cgr.dev/chainguard`,
fetched 2026-11-25) list it with `t:` **2026-11-11T21:46:55Z**. Pinned on 2026-11-25, the cutoff
is **2026-11-11** (`cutoff=2026-11-11` in `build/wolfi-node.lock`; the Python lock keeps
2026-11-02). It is the youngest pin, so the installer refuses an image build before
**2026-11-25T21:46:55Z** (`test_real_node_lock_builds_only_once_nodejs_26_is_14_days_old`
checks the second before it and the second itself). 26.13.0-r0/r1 are older, but the fix is only in 26.13.1.
26.13.1-r1 (built 2026-11-13T00:55:59Z) is younger than the cutoff, and the security database
records no fix in it, so r0 is the pin.

**The closure.** `apk add nodejs-26=26.13.1-r0` in a throwaway container of the pinned base, with
`build/wolfi-python.lock` installed first, on linux/arm64 and linux/amd64, adds the same six
packages on both. Node 26.13 links ICU 79 (`so:libicui18n.so.79`, `so:libicuuc.so.79`), so
`icu78-data-full` and `libicu78` 78.3-r4 became `icu79-data-full` and `libicu79` **79.1-r2**
(built 2026-11-09T20:39:23Z, the newest build on or before the cutoff). apk on its own would take
`c-ares` 1.34.9-r1 (2026-11-18), `libuv` 1.53.0-r1 (2026-11-17) and `libnghttp2-14` 1.71.0-r2
(2026-11-23), all younger than the cutoff and with no fix recorded in the security database, so
those three keep their cooled pins (`c-ares=1.34.9-r0`, `libuv=1.53.0-r0`,
`libnghttp2-14=1.70.0-r6`). With both locks pinned, the container lists 42 packages, `node
--version` prints `v26.13.1`, and `apk add --simulate` of `build/wolfi-npm.lock` still adds only
`node-gyp` 13.1.0-r1 and `npm-12` 12.2.1-r1. Node's ABI stays 147 within Node 26, so memory's
`better-sqlite3` addon (`build/third-party.lock`, node-v147) is unchanged. (From better-sqlite3
13.0.0 the binding is a Node-API prebuild, independent of the ABI; see above.)

## Re-pin of python-3.14 and openssl-4.0 (2026-12-07)

**Why.** The v1.0.3 release dry run's image scan (`trivy rootfs`, every role image's exported
filesystem) reported three HIGH, all fixable:
- `openssl-4.0-libcrypto` and `openssl-4.0-libssl` 4.0.3-r8 (every role) and the `openssl-4.0`
  CLI 4.0.3-r8 (the workspace): **CVE-2026-107494** and **CVE-2026-124709**, fixed in 4.0.4-r0.
- `python-3.14`, `python-3.14-base` and `python-3.14-runtime` 3.14.8_git20261021-r2 (every role):
  **CVE-2026-115791**, fixed in 3.14.10_git20261111-r0.

Wolfi's security database (`packages.wolfi.dev/os/security.json`, read 2026-12-07) records
`openssl-4.0` 4.0.4-r0 as the fix for CVE-2026-107494 and CVE-2026-124709, and `python-3.14`
3.14.10_git20261111-r0 as the fix for CVE-2026-115791.

**python-3.14: cooled.** Pinned on 2026-12-07, the cutoff is **2026-11-23**. The newest build on or
before it is **3.14.10_git20261118-r0**, `t:` 1794970294, **2026-11-18T02:51:34Z** (the next,
3.14.10_git20261125-r0, is after the cutoff). It carries the fix (it is later than
3.14.10_git20261111-r0), and its dependencies are exactly 3.14.8's (the same `so:` list and
`py3-pip-wheel`, unversioned), so no other package moves with it. It is now the lock's youngest
cooled pin, 14 days old from 2026-12-02T02:51:34Z; the cutoff itself binds later, so the installer
refuses a build before **2026-12-07T00:00:00Z** (`test_real_lock_builds_only_from_2026_12_07`).

**openssl-4.0: the owner's exception.** 4.0.4-r0 (`t:` 1796158902, **2026-12-01T21:01:42Z**) is a
new upstream release, so D1 does not admit it as `security`, and it is younger than the cutoff, so
it is not `cooled`. The owner ruled on 2026-12-07 ("Exception for both, ship now"): a cooldown
exception scoped to exactly two security fixes, Wolfi `openssl-4.0` 4.0.4-r0 and npm `cross-spawn`
7.1.1 (that half comes with a later memory release, not with these locks). Nothing else may
be admitted under it. The locks record it as a third rule:

```
openssl-4.0-libcrypto=4.0.4-r0 exception built=2026-12-01 fixes=CVE-2026-107494,CVE-2026-124709 ruling=2026-12-07
```

`build/install_wolfi_python.sh` (`check_exception`) and the tests' rule check accept `exception`
only with `ruling=2026-12-07` and `fixes=CVE-2026-107494,CVE-2026-124709`, only for
`openssl-4.0`, `openssl-4.0-libcrypto` and `openssl-4.0-libssl`, and only at **4.0.4-r0**, built
after the cutoff (on or before it the line must be `cooled`). Any other package (even
`openssl-provider-legacy-allowed` or `openssl-4.0-dev`), any other version (4.0.4-r1, 4.0.5-r0),
another ruling, a missing ruling, a `rebuild_of` in its place, or other fixes is refused before
`apk` runs (`test_the_exception_refuses_anything_wider`). Like a security pin, an exception pin
skips the 14-day cooldown at build time; its build date is still checked against the signed index.
At a later re-pin whose cutoff is on or after 2026-12-01 the installer refuses the line ("pin it as
cooled"), so the exception ends by itself. `build/wolfi-python.lock` carries the two library
lines, `build/wolfi-workspace.lock` the same two and the `openssl-4.0` CLI (the same build; the
workspace test `test_the_terminal_tools_are_pinned_cooled_with_their_reasons` allows `exception`
for it alone). 4.0.4-r0 depends on what 4.0.3-r8 did (`openssl-provider-legacy-allowed`,
unversioned, stays 4.0.3-r1).

**The index.** Every version and build time above is the same in the aarch64 and x86_64 APKINDEX
of `packages.wolfi.dev/os` (fetched 2026-12-07); the image builds check them against the signed
index of `apk.cgr.dev/chainguard`. `build/wolfi-node.lock`, `build/wolfi-npm.lock` and
`build/wolfi-weasyprint.lock` pin none of these packages, and no package they pin depends on a
version of them (only on `so:libcrypto.so.4` and `so:libssl.so.4`), so they do not change.

**Build and re-scan (2026-12-07, linux/arm64).** `docker buildx bake --file compose.yaml --set
'*.platform=linux/arm64'` of `init` and of `project-state` (the workspace image), against the real
signed index, logged `install_wolfi_python: signed APKINDEX: 36 pins and 0 rebuild_of builds listed
with the recorded build dates (cutoff 2026-11-23)` and `36 packages installed as locked; Python
3.14.10` for init, and `57 pins ...` and `57 packages installed as locked; Python 3.14.10` for the
workspace, whose tool check printed `OpenSSL 4.0.4 1 Dec 2026 (Library: OpenSSL 4.0.4 1 Dec 2026)`.
`trivy rootfs --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed` (trivy 0.69.1) of each
image's exported filesystem reports **0** for every target. The same command on the v1.0.3 dry
run's arm64 init export reports the 7 findings above (CVE-2026-107494 and CVE-2026-124709 in the
two OpenSSL libraries, CVE-2026-115791 in the three Python packages). The other role images
(python-services, node-services, front) were not rebuilt in this re-pin.

**Newer cooled builds available under the new cutoff and not taken** (the re-pin moves only the
six packages above; the same on both architectures), among them `apk-tools` 2.14.13-r1, `busybox`
1.38.0-r4, `ca-certificates-bundle` 20261020-r1, the four `glibc-2.44` packages 2.44-r24,
`libexpat1` 2.10.0-r1, `libffi` 3.8.1-r0, `ncurses` 6.6.20261121-r0,
`openssl-provider-legacy-allowed` 4.1.0-r1, `py3-pip-wheel` 26.2.2-r3, `sqlite-libs` 3.54.1-r1,
`zlib` 1.4-r0, and in the workspace's tools `curl` and `libcurl-openssl4` 8.23.0-r4, `git`
2.56.1-r1 and `krb5-libs` 1.22.3-r0.

## Re-pin of nodejs-26 (2026-12-18)

**Why.** `trivy image --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed` (trivy 0.69.1)
of the published v1.0.4 `-node-services` image
(`ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-node-services@sha256:56b68edd…`) reports five
fixable HIGH, all in `nodejs-26` 26.13.1-r0: **CVE-2026-143941**, **CVE-2026-143942**,
**CVE-2026-143943** and **CVE-2026-143948** (fixed in 26.15.0-r0) and **CVE-2026-143945** (fixed in
26.15.1-r0; arbitrary code execution via malformed JSON). Wolfi's security database
(`packages.wolfi.dev/os/security.json`, read 2026-12-18) records 26.15.0-r0 as the fix for the
first four (among others) and 26.15.1-r0 for CVE-2026-143945 and GHSA-x786-6gw9-p85p.

**The owner's exception.** 26.15.1-r0 (`t:` 1797521840, **2026-12-17T15:37:20Z**) is a new upstream
release, so D1 does not admit it as `security`, and it clears the 14-day cooldown only on
2026-12-31, so it is not `cooled`. The owner ruled on 2026-12-18 ("Exception now, v1.0.5
(Recommended)"; not chosen: two releases, 26.15.0-r0 on 2026-12-23 and 26.15.1-r0 on 2026-12-31,
or one release on 2026-12-31), in the form of the 2026-12-07 exception:

```
nodejs-26=26.15.1-r0 exception built=2026-12-17 fixes=CVE-2026-143941,CVE-2026-143942,CVE-2026-143943,CVE-2026-143945,CVE-2026-143948 ruling=2026-12-18
```

`build/install_wolfi_python.sh` (`check_exception`) and the tests' rule check now know two rulings.
An `exception` line needs both its `fixes=` and its `ruling=`; `ruling=2026-12-18` admits only
`nodejs-26`, only at **26.15.1-r0**, and only with exactly those five fixes, built after the cutoff.
A missing ruling or fixes, another ruling (or `ruling=owner-2026-12-18`), the OpenSSL ruling for
Node or the Node ruling for OpenSSL, other or reordered fixes, another Node build (26.15.0-r1,
26.15.1-r1), a young dependency such as `libicu79` 79.1-r3 under the Node ruling, or the same pin as
`cooled` or `security` is refused before `apk` runs
(`test_the_node_exception_refuses_anything_wider`,
`test_rule_check_admits_the_node_exception_and_nothing_wider`). Like the OpenSSL pins, it skips the
14-day cooldown at build time and its build date is still checked against the signed index; at a
re-pin whose cutoff is on or after 2026-12-17 the installer refuses the line ("pin it as cooled").

**The cutoff.** Pinned on 2026-12-18, the Node lock's cutoff is **2026-12-04**, so the installer
refuses a build of it before **2026-12-18T00:00:00Z**
(`test_real_node_lock_builds_from_2026_12_18_under_the_exception`).

**The closure.** `apk add nodejs-26=26.15.1-r0` in throwaway containers of the pinned base, with
`build/wolfi-python.lock` installed first, on linux/amd64 and linux/arm64, adds the same six
packages as 26.13.1-r0 did. 26.15.1-r0 depends only on unversioned `so:` names, the same as
26.13.1-r0 (ICU 79 included), so no dependency needs the exception: `c-ares=1.34.9-r0`,
`icu79-data-full` and `libicu79` 79.1-r2, `libnghttp2-14=1.70.0-r6` and `libuv=1.53.0-r0` keep their
cooled pins, and `apk add --simulate` with all six pinned resolves to exactly them on both
architectures (42 packages). apk on its own would take `c-ares` 1.34.9-r1 (2026-11-18), `libuv`
1.53.0-r1 (2026-11-17) and `libnghttp2-14` 1.71.0-r2 (2026-11-23), cooled under the new cutoff but
not needed, and `icu79-data-full`/`libicu79` 79.1-r3 (2026-12-08), younger than the cutoff. Every
version and `t:` above is the same in the aarch64 and x86_64 APKINDEX of `apk.cgr.dev/chainguard`
(fetched 2026-12-18). `build/wolfi-npm.lock` (`node-gyp` and `npm-12`, which depend on `nodejs`,
unversioned) does not change.

**Build and re-scan (2026-12-18, linux/amd64).** `docker buildx bake --file compose.yaml --set
'*.platform=linux/amd64' memory` against the real signed index logged `install_wolfi_python: signed
APKINDEX: 42 pins and 0 rebuild_of builds listed with the recorded build dates (cutoff 2026-11-23,
2026-12-04)` and `42 packages installed as locked; Python 3.14.10, node v26.15.1` (and 44 with
`build/wolfi-npm.lock` in the builder stage). In the image, `node --version` prints `v26.15.1`.
`trivy image --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed` reports **0** for every
target; the same command on the v1.0.4 image lists the five CVEs above. Node's
`usr/include/node/v8-internal.h` is the same file (SHA-256 `73db93ba…`) as in 26.13.1-r0, so its
`build/gitleaks-allow.lock` line stands.

## Re-pin of Go and golang.org/x/net (2026-12-18)

**Why.** The v1.0.5 dry run's risk step (`sh build/release.sh --version 1.0.5 ... risk`) stopped on
the front image, and `trivy image --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed` of
the published v1.0.4 front image reports the same seven fixable HIGH in Caddy's build:
**CVE-2026-97044**, **CVE-2026-97047**, **CVE-2026-97048**, **CVE-2026-97049** and
**CVE-2026-97053** in the standard library of go1.26.10 (fixed in 1.26.12), and CVE-2026-97044 and
CVE-2026-97047 in `golang.org/x/net` v0.62.0 (fixed in v0.64.0). The owner ruled on 2026-12-18:
"Fix the problem!!!!", that is, fix it now, with an owner exception where the cooldown blocks.

**Go 1.26.12: the owner's exception.** Its toolchain module is dated 2026-12-04T21:51:27Z on
`proxy.golang.org`, but `dl.google.com` gives both linux archives a Last-Modified of 2026-12-08
(16:45:08Z and 16:47:09Z), and this lock records the later date, so it is cooled only from
2026-12-23 (and even by the proxy date a pin of 2026-12-18 would be one date short). It is pinned as
`rule = "exception"` with `ruling = "owner-2026-12-18"` and the five `fixes`.
`build/fetch_verified.py` now knows that rule: it needs both `ruling` and `fixes`, and admits only
`go` at 1.26.12 with exactly that ruling and those fixes in that order; any other entry or version,
ruling, fixes list, a missing field, or a ruling on a non-exception pin is refused
(`test_the_go_exception_refuses_anything_wider`). It skips the cooldown only: the other date rules
still hold. The SHA-256 values are go.dev's (`/dl/?mode=json&include=all`), checked against both
downloads on 2026-12-18: amd64 `625e6b3f…` (67114759 bytes), arm64 `f9d17b1a…` (64002990 bytes).
`go.mod`'s `go` line is `1.26.12`; the Dockerfile checks `go version` and the binary's build info for
go1.26.12.

**x/net v0.64.0: the owner's exception.** Published 2026-12-08T21:49:24Z, it is cooled only from
2026-12-22 (since 2026-12-30 the record has no exception line: decision D2, below). `build/check_go_published.py` now accepts, in the form of `check_npm_cooldown.py`'s
exceptions, one exception line right after the record's cutoff line that must equal its
`EXCEPTIONS` entry character for character:

```
exception=golang.org/x/net v0.64.0 ruling=owner-2026-12-18 fixes=CVE-2026-97044,CVE-2026-97047
```

An excepted module skips the 14-day check at build time; the module proxy's `.info` must still date
it exactly as recorded. A line without its ruling or its fixes, another ruling, other or reordered
fixes, another version, a doubled line, a line for a module not younger than the cutoff, and a
young module without its line are each refused (`tests/build/test_check_go_published.py`).
`check_go_cooldown.py` never writes the line; it is added by hand after the record run reports
the module as younger than the cutoff.

**The closure.** `go get golang.org/x/net@v0.64.0` and `go mod tidy` under the pinned go1.26.12
(`GOTOOLCHAIN=local`, checksum database on) moved only x/net's own requirements:
`golang.org/x/crypto` v0.58.0 to **v0.60.0** (2026-12-04T22:11:39Z), `x/sync` v0.24.0 to v0.25.0
(2026-10-15), `x/sys` v0.49.0 to v0.50.0 (2026-11-06), `x/term` v0.47.0 to v0.48.0 (2026-11-09) and
`x/text` v0.43.0 to v0.44.0 (2026-11-09). All five are cooled under the new cutoff, **2026-12-04**
(14 days before pinning), so none needs an exception; x/crypto v0.60.0 is 14 days old from
2026-12-18T22:11:39Z, and the build's per-module check refuses it before then. `go mod verify`
passed; `modules.published` was re-recorded with `check_go_cooldown.py go.mod 2026-12-04`, which
reported only x/net as younger.

**Build and re-scan (2026-12-18, linux/amd64 and linux/arm64).** `sh build/release.sh --version
1.0.5 components build export risk` on commit `b4add79b` built every role image for both platforms;
both front builds logged `check_go_published: caddy: 160 compiled modules, all in
modules.published, dated by the module proxy as recorded and at least 14 days before this build;
except under the owner's exception: golang.org/x/net v0.64.0 ruling=owner-2026-12-18
fixes=CVE-2026-97044,CVE-2026-97047`, and `caddy build-info` reports `go1.26.12` and x/net
v0.64.0. The risk step printed `operating system wolfi: 0 fixable HIGH or CRITICAL finding(s)` for
all ten images (five roles, two platforms) and `risk: passed`. `trivy image` of the front and
node-services images reports 0 on both platforms; the same command on the v1.0.4 front image lists
the seven findings above.

## Re-pin of glibc-2.44 (2026-12-19)

**Why.** The hosted `release.yml` run 50497320514 on tag v1.0.5 stopped at image-risk on its first
image, `init (amd64)`: trivy's database of 2026-12-19 reports **CVE-2026-136270** (HIGH) in
`glibc-2.44`, `glibc-2.44-locale-posix`, `ld-linux-2.44` and `libcrypt1-2.44` at 2.44-r9, fixed in
2.44-r34. The risk step stops at the first failing image, but every role image installs these four
pins: `build/wolfi-python.lock` in init, python-services, node-services and front, and
`build/wolfi-workspace.lock` (which carries the same lines) in workspace.

**The rule that admits it: security (D1), not an exception.** 2.44-r34 (`t:` of
**2026-12-13T22:35:01Z** for all four packages, the same in the aarch64 and x86_64 APKINDEX of
`apk.cgr.dev/chainguard`, fetched 2026-12-19 through `apk update` in the pinned base) is 6 days old
and would be cooled only on 2026-12-27. It is Wolfi's rebuild of the **same upstream 2.44** as the
cooled 2.44-r9 (`t:` 2026-10-21T20:00:37Z), with the same dependencies on both architectures (the
glibc-2.44 package depends on `ld-linux-2.44` at its own build, `glibc-2.44-locale-posix`, `libgcc`,
`wolfi-baselayout` and the `merged-*` names; `libcrypt1-2.44` adds `libxcrypt`, unversioned).
Wolfi's security database (`packages.wolfi.dev/os/security.json`, read 2026-12-19) records
`glibc-2.44` 2.44-r34 as the fix for CVE-2026-136270 and CVE-2026-146838. This is exactly the
`security` rule of the owner's 2026-11-08 ruling, read strictly as D1: a same-upstream Wolfi
rebuild of a cooled build, recorded as the fix for the listed CVEs. So the installer admits it as
it stands, with no new ruling and no change to `check_exception`:

```
glibc-2.44=2.44-r34 security built=2026-12-13 fixes=CVE-2026-136270,CVE-2026-146838 rebuild_of=2.44-r9@2026-10-21
```

The same form for the three other packages, in both locks. The cutoff (2026-11-23) and every other
pin are unchanged. Like every `security` pin, the four skip the 14-day build-time cooldown; their
`rebuild_of` build (2.44-r9) must still be cooled and 14 days old, and both builds' dates are checked
against the signed index at build time. At a re-pin whose cutoff is on or after 2026-12-13 the
installer refuses the lines ("pin it as cooled").

**Build and re-scan (2026-12-19, linux/amd64 and linux/arm64).** `sh build/release.sh --version
0.1219.1 components build export risk` on commit `cb32662a` (a throwaway version, so the local
1.0.5 tags were not touched) built every role image for both platforms. Every install logged
`signed APKINDEX: <n> pins and 4 rebuild_of builds listed with the recorded build dates`, and each
exported filesystem's `usr/lib/apk/db/installed` lists the four packages at 2.44-r34. The risk step
printed `operating system wolfi: 0 fixable HIGH or CRITICAL finding(s)` for all ten images (five
roles, two platforms) and `risk: passed`.

## Decision D2: Caddy built from source

> [!note] Made autonomously during the owner's flight 2026-11-08; **confirmed by the owner on 2026-11-10**
> (keep the source build and move to x/net 0.62.0 once it cools; Caddy 2.11.9 and the 2.11.7
> release binary were rejected).
> Caddy's release binaries carry fixable HIGH findings in their Go modules, and no Caddy release
> is both cooled and clean, so the front image builds the cooled Caddy 2.11.7 from source with
> cooled, fixed inputs (the first of the three options below). Result: **1 fixable HIGH** left in
> Caddy (golang.org/x/net 0.60.0, CVE-2026-78661, fixed in 0.62.0), until x/net 0.62.0
> (published 2026-10-27T19:00:16Z) cooled on **2026-11-10**. On 2026-11-14 `build/caddy/go.mod`
> moved to x/net 0.62.0 and `build/check_go_cooldown.py` was re-run (cutoff 2026-10-31): Caddy
> now has **0 fixable HIGH** on both architectures.

The release binary of Caddy 2.11.7 has **7 fixable HIGH**, the same on both architectures, all
from Go modules compiled into it:

| Module | In the 2.11.7 release | Fixed in | CVE | In the source build |
|---|---|---|---|---|
| Go stdlib | 1.26.8 | 1.26.9 | CVE-2026-78667, CVE-2026-78669, CVE-2026-97031 | 1.26.10: fixed |
| Go stdlib | 1.26.8 | 1.26.10 | CVE-2026-111943 | 1.26.10: fixed |
| golang.org/x/net | 0.59.0 | 0.60.0 | CVE-2026-78669 | 0.62.0: fixed |
| golang.org/x/net | 0.59.0 | 0.62.0 | CVE-2026-78661 | 0.62.0: fixed (0.60.0 until 2026-11-14) |
| github.com/go-jose/go-jose/v4 | 4.1.5 | 4.1.6 | CVE-2026-116587 | 4.1.6: fixed |

Caddy's later releases, 2.11.8 (2026-11-04) and 2.11.9 (2026-11-05), are patch releases with
bug and security fixes, small additions and breaking changes (per their release notes). They are
not same-version security rebuilds. Neither is cooled, and 2.11.9 still has 1 fixable HIGH
(golang.org/x/net 0.60.0, CVE-2026-78661). Wolfi's own `caddy` package stops at 2.11.4. The
options put to the owner, recommended first: (1) build the cooled 2.11.7 from source with fixed,
cooled inputs, which D2 takes; (2) take 2.11.9 under a wider reading of the ruling; (3) keep the
2.11.7 release binary and let Task 9.2 block publishing until a cooled Caddy scans clean.

**How the source build works** (`images/front/Dockerfile`, builder stage):
- `build/caddy/main.go` is Caddy's own `cmd/caddy` program (the command plus the standard
  modules). `build/caddy/go.mod` requires `github.com/caddyserver/caddy/v2 v2.11.7`, raised
  only where the fixes are: `golang.org/x/net v0.62.0` and `github.com/go-jose/go-jose/v4 v4.1.6`
  (and, since 2026-11-21, `github.com/go-chi/chi/v5 v5.4.0` and otel v1.47.0, since
  2026-11-23 `github.com/klauspost/compress v1.20.2`, and since 2026-11-29
  `go.opentelemetry.io/otel/sdk/log v1.47.0`, below).
  x/net 0.62.0's own `go.mod` requires x/crypto v0.58.0, x/sys v0.49.0, x/term v0.47.0 and
  x/text v0.43.0, and x/text v0.43.0 requires x/sync v0.24.0, so those five moved with it
  (published 2026-09-23 to 2026-10-09) and nothing else did.
  It has no `replace` or `toolchain` line, and its `go` line is the locked toolchain, `1.26.10`.
  `go.mod` and `go.sum` were first generated with that toolchain. The 2026-11-14 x/net bump was
  made with `go get` and `go mod tidy` under Go 1.27.0 with `GOTOOLCHAIN=local` (the `go` line
  stayed `1.26.10`, and no `toolchain` line was added); the 1.26.10 build accepts the result
  read-only, and `go mod verify` passed.
  On 2026-11-21 three Dependabot alerts were fixed the same way (`go get`, then `go mod tidy`,
  under the locked Go 1.26.10 with `GOTOOLCHAIN=local`): `github.com/go-chi/chi/v5` v5.3.2 to
  v5.4.0 (GHSA-j6qf-3m9c-vwj3), and `go.opentelemetry.io/otel/sdk` and `otel/trace` v1.46.0 to
  v1.47.0 (GHSA-q7gw-24fr-5p69). The otel ones' own `go.mod` files move `otel`, `otel/metric`
  and `otel/sdk/metric` to v1.47.0 and `otel/log` from v0.22.0 to v1.47.0 (`otel` v1.47.0 requires
  it), and nothing else moved in `go.mod`. Left open: `go-jose/v3` v3.0.5 (no fixed v3 release;
  only `go.step.sm/crypto`'s `jose` package imports it, and the release that moves it to v4,
  v0.92.0, does not compile with `smallstep/certificates` v0.30.2, its newest) and
  `otel/sdk/log` v0.22.0 (the fix is v1.47.0, a v0 to v1 move); SECURITY.md, "Known
  limitations (Go modules of the front image's Caddy)".
  On 2026-11-29 `go.opentelemetry.io/otel/sdk/log` moved from v0.22.0 to v1.47.0
  (GHSA-q7gw-24fr-5p69, Dependabot alert 6; published 2026-10-02T08:10:46Z, so inside the
  cutoff). It is the v0 to v1 move outside the patch-or-minor rule, so it is merged only on
  the owner's ruling. Made the same way (`go get`, then `go mod tidy`, under the locked Go
  1.26.10 with `GOTOOLCHAIN=local`; `go mod verify` passed and the build compiled): only the
  `sdk/log` lines of `go.mod` and `go.sum` changed, and `modules.published` was re-run with
  the same cutoff. `go-jose/v3` v3.0.5 is still open.
  On 2026-11-23 the Code Hardener scan of main 158194e gave grype HIGH CVE-2026-116591 in
  `github.com/klauspost/compress` v1.20.1 (indirect). It moved to v1.20.2, the fixed release
  (published 2026-10-12), the same way (`go get`, then `go mod tidy`, under Go 1.27.0 with
  `GOTOOLCHAIN=local`; the `go` line stayed `1.26.10` and `go mod verify` passed), and nothing
  else moved. v1.20.4 (2026-11-09) was still inside the cooldown.
  On 2026-12-30 the seven OTLP exporters with open Dependabot alerts (11 to 29:
  GHSA-49pp-h3pg-v763, GHSA-fjhj-hvgg-j937, GHSA-g3pw-h497-xqr9) moved together with the
  other otel modules (`go get`, then `go mod tidy`, under Go 1.26.12, checksum database on;
  `go mod verify` passed): the trace and metric exporters v1.46.0 to v1.48.0, the two log
  exporters v0.22.0 to v0.24.0, and `otel`, `log`, `metric`, `sdk`, `sdk/log`, `sdk/metric` and
  `trace` v1.47.0 to v1.48.0 (all 2026-12-03). They bring `cenkalti/backoff/v7` v7.0.3 (in
  place of v5), `proto/slim/otlp` v1.11.1, `auto/sdk` v1.2.2, `grpc-gateway/v2` v2.34.0,
  grpc v1.85.0, `yaml/v3` v3.0.6 and newer `x/exp` and `genproto` commits. The log exporters are
  still v0, as upstream publishes them. The record was run again with the cutoff 2026-12-16:
  165 modules, 161 of them in the binary, none younger, so x/net v0.64.0 no longer needs its
  exception line. The shipped Caddyfile sets no `tracing`, so none of these exporters runs.
- Every module the build can compile (164, every `require` of the tidy `go.mod`; the binary
  compiles 160 of them) was published on or
  before the cutoff, per `proxy.golang.org`. `build/check_go_cooldown.py` writes the record,
  `build/caddy/modules.published`, whose first line is the cutoff (`cutoff=2026-10-31`, 14 days
  before re-pinning on 2026-11-14, kept on 2026-11-21 and 2026-11-29). The newest are x/net v0.62.0
  (2026-10-27T19:00:16Z), go-jose v4.1.6 (2026-10-14T22:46:21Z) and chi v5.4.0
  (2026-10-12T11:22:20Z).
  `tests/build/test_caddy_build.py` fails if the record and `go.mod` differ or a date is past
  the cutoff.
- The Go toolchain comes through `fetch_verified.py` (`build/third-party.lock`, SHA-256 per arch).
  Modules come from `proxy.golang.org` and must match `go.sum`: `go mod verify`, and
  `-mod=readonly` on the build. The checksum database stays on (`GOSUMDB=sum.golang.org`), and
  `GONOSUMDB`, `GOPRIVATE`, `GONOPROXY` and `GOINSECURE` are cleared, then checked to be empty.
  `GOTOOLCHAIN=local` stops Go from switching toolchains, and `GOWORK=off` (checked in `go env`)
  stops a `go.work` file from changing the build; none may be committed in `build/caddy`.
- Reproducible flags: `-trimpath`, `-buildvcs=false`, `-ldflags='-s -w -buildid='`,
  `CGO_ENABLED=0`. The builder runs on the build machine's platform and cross-compiles for the
  target, so an amd64 image is not compiled under emulation.
- The build fails unless `go version -m` reports go1.26.12, Caddy v2.11.7, x/net v0.64.0 (go1.26.10
  and v0.62.0 until the 2026-12-18 re-pin),
  go-jose v4.1.6, `-trimpath=true`, `CGO_ENABLED=0` and the target `GOARCH`, and unless
  `build/check_go_published.py` passes: every `dep` line (path and version) is a module
  `modules.published` records, with no `=>` replacement; the record's cutoff is at least 14 days
  before the build; and for every compiled module the `.info` that `proxy.golang.org` served this
  build (in the module cache) names the version, dates it exactly as recorded, and dates it at
  least 14 days before the build. A real build logs `check_go_published: caddy: 160 compiled
  modules, all in modules.published, dated by the module proxy as recorded and at least 14 days
  before this build`. The resulting
  `caddy version` is `v2.11.7 h1:yj0Y4fYZGPkSvibBJ1sTWE33xC0fxztVyXEW5iIdUT4=`, the same module
  hash as the release.
- The runtime stage copies only the binary and two licences (Caddy's Apache-2.0, and Go's, whose
  standard library is compiled in). Its build fails if `go`, `/usr/local/go` or a module cache is
  present, and `caddy validate` runs there on the target architecture.

# Claude Code (Task 4.1, Milestone 4 slice S1, 2026-11-17)

Claude Code is not in any image. The `claude-install` one-shot downloads it at first start (slice
S3). What it may download is pinned in `components.lock` as `[tools.claude-code]` and checked by
`build/check_tools_lock.py`. `build/fetch_components.py` runs the same check whenever it reads
the lock.

| Tool | Version | Published | Pinned | Rule | License | Binary (arch) | Size | SHA-256 |
|---|---|---|---|---|---|---|---|---|
| Claude Code | 2.1.317 | 2026-11-02 | 2026-11-17 | cooled | LicenseRef-Anthropic-Proprietary | `linux-x64/claude` (amd64) | 331362672 | `eb224419e344575faa4a1f39b290b649425a10cd5ee2ef1d003480cd9ae57eb0` |
| | | | | | | `linux-arm64/claude` (arm64) | 331212056 | `563a0d60ad0c223d9415768210997acb0f7134ea51dc3c238e88bc2e18ddeefa` |

**Origin.** The only accepted URL is
`https://downloads.claude.ai/claude-code-releases/<version>/<platform>/claude`, with platform
`linux-x64` or `linux-arm64`. These are the glibc builds that Wolfi needs; `-musl`, `darwin` and
`win32` are refused. The validator holds the origin as a constant and compares each URL whole,
so another host, port, scheme, user-info, query, path or version is refused. The source is that
version's `manifest.json` on the same origin. No Anthropic script is used (open call N3,
option a).

**Checksum source.** Anthropic publishes `<origin><version>/manifest.json`, with
`platforms.<platform>.checksum` (SHA-256) and `size`, and a detached signature
`manifest.json.sig` made with the release key `https://downloads.claude.ai/keys/claude-code.asc`.
That key's fingerprint is `31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE`
(code.claude.com/docs/en/setup, "Binary integrity and code signing"). The manifest, its signature
and the key are committed byte for byte under `build/claude-code/`. `.gitattributes` turns off
end-of-line conversion for them. On 2026-11-17:
- the signature verified with that key (VALIDSIG of the same fingerprint);
- both binaries were downloaded and hashed, and their SHA-256 and size equal the manifest's;
- `file` reports a glibc ELF for each: `/lib64/ld-linux-x86-64.so.2` and
  `/lib/ld-linux-aarch64.so.1`;
- nothing was executed.

The validator refuses a lock whose version, checksum, size or binary name differs from the
committed manifest, or whose `published` is before the manifest's `buildDate`.
`tests/unit/test_tools_lock.py` verifies the committed signature offline with `gpgv` and checks
that a one-byte change fails.

**Publication date.** No Anthropic page documents one (`m4-s0` facts, claim 7). `published` is
therefore the latest of four records, all on 2026-11-02:

| Record | Time |
|---|---|
| npm registry, `@anthropic-ai/claude-code` `time["2.1.317"]` | 2026-11-02T23:57:53Z |
| `Last-Modified` of `manifest.json` on downloads.claude.ai | 2026-11-02T23:50:01Z |
| the signature's creation time | 2026-11-02T22:42:14Z |
| the manifest's `buildDate` (undocumented field) | 2026-11-02T22:39:48Z |

Pinned 2026-11-17 under the lock's 15-date rule (`fetch_verified.check_dates`), so the version is
at least 14 full days old at every build. 2.1.318 is dated 2026-11-03 by all four records, too
young on 2026-11-17. On that day npm's `stable` tag was 2.1.311 and `latest` was 2.1.326. The
`security` exception is refused for this tool: it covers a base image's or OS package's own
vendor (`docs/plan.md`, "Cooldown").

**For S3.** The binaries are about 316 MiB, above `fetch_verified.MAX_BYTES` (256 MiB). The
installer's size cap is therefore the lock's `size` for the architecture, and
`check_tools_lock.MAX_BYTES` (512 MiB) bounds any pin.

## The install (Task 4.1, slice S3, 2026-11-18)

**The image's copy of the pin.** `images/workspace/rootfs/opt/bp/etc/claude-code.lock` (root
0644 in the image) holds the version and each architecture's url, sha256 and size, written by
`build/check_tools_lock.py --image-lock`; `tests/unit/test_claude_install.py` keeps it
byte-equal to that output, so it cannot drift from `components.lock`. The image build runs the
installer's own reader on it for its `TARGETARCH`.

**The installer.** `/opt/bp/libexec/bp-claude-install` (standard library only), run by the
`claude-install` one-shot as uid 7401 on network `install`. Its destination is a constant:
one CONNECT tunnel through `egress:8180` to `downloads.claude.ai:443`, TLS checked against the
image's CA bundle `/etc/ssl/certs/ca-certificates.crt` and that host name only; the lock's URL
must equal the constant origin's path for its version and platform. It re-executes itself with
a fixed environment first, so no variable reaches Python, OpenSSL or the resolver. Anything but
a 200 (a redirect included) fails; the body is streamed into a 0600 temporary file, capped at the
lock's size, and its sha256 checked before the file is made 0750 and renamed into
`/opt/claude-code/versions/<version>/claude`; `current` is then swapped to it. A later start
that finds the version in place makes no request. It never executes the binary. Anthropic's
detached manifest signature is not checked at install time (the installer has no OpenPGP code
and the manifest is not downloaded): the sha256 it checks is the one in the lock, which S1
copied from the manifest whose signature it verified.

**The workspace image's apk lock.** `build/wolfi-workspace.lock`, installed by the same
`build/install_wolfi_python.sh`. In this slice it pins exactly `build/wolfi-python.lock`'s 36
packages (same cutoff, versions and dates; `tests/build/test_wolfi_workspace_lock.py` keeps every
one of them in it), so the workspace keeps the stack's one Python and glibc 2.44. Task 4.4 adds
the terminal's tools to it. A build on arm64 on 2026-11-18 installed the 36 packages as locked.

**What the binary needs (read, not run).** The ELF headers of both 2.1.317 binaries (read on
2026-11-18 from the files S1 downloaded, with the reader in `tests/container/test_workspace_claude_install.py`)
name the libraries `libc.so.6`, `libdl.so.2`, `libm.so.6`, `libpthread.so.0`, `librt.so.1` and the
loader, and glibc symbol versions up to `GLIBC_2.17`. The arm64 image has the loader
`/lib/ld-linux-aarch64.so.1` and each library (`/lib` is a link to `usr/lib`). That the binary
starts on Wolfi's glibc 2.44 is **not verified**: nothing ran it. The live container tests
(`test_claude_code_version_matches_lock`, `test_claude_code_glibc_need_is_met_by_the_image`)
settle it on each architecture the suite runs on.

# ttyd (Task 4.4, 2026-11-18)

The browser terminal's server, and the other pinned pieces the terminal needs. Everything here
was measured on 2026-11-18 in throwaway containers of the pinned Wolfi base (linux/arm64), with
the release binary and a standard-library Python client; nothing was taken from ttyd's
documentation without running it. Slice S9 starts ttyd; this slice only ships it.

**No tmux since the owner's ruling W2 (2026-11-21).** The measurements below were made with the
design's command, `tmux new -A -s main`, and are kept as measured. The run script now gives ttyd
`/opt/bp/libexec/bp-login-shell`, which ended in `/bin/bash -l` itself until the owner's ruling 46
(2026-12-24) and since then starts it through `bp-terminal-session`, which keeps that one login bash
when a socket closes and joins the next page to it (its docstring says how; tests/unit/test_terminal_session.py),
with the same constant argv and environment otherwise. bp-login-shell exists because ttyd
1.7.7 ignores SIGPIPE (libwebsockets 4.3, `lws_plat_context_early_init`) and execs its command
without resetting it (`src/pty.c`) (both **read in the source**). **Inferred** from that: without
it every program in the terminal starts with SIGPIPE ignored, unlike after a normal login. **Inferred**: tmux reset its
panes' signals, so this came with tmux's removal. bp-login-shell sets SIGPIPE and SIGXFSZ back
to their defaults before the exec. **Measured** (2026-11-22, the workspace image, busybox
`yes`, 3 of 3 each): with SIGPIPE at its default, `yes | head -c 1` ends with yes killed by
SIGPIPE (status 141); with SIGPIPE ignored, yes gets EPIPE, prints "Broken pipe" and exits 1,
also for `head -c 5000000`; it does not hang. The container test
(tests/container/test_terminal.py, `test_terminal_programs_start_with_sigpipe_at_its_default`)
asserts status 141 in the terminal, with a control that shows 141 and 1 (the control was run
by hand in the image; the test passed at 05327e3 on 2026-11-22: "1 passed, 10 deselected in 579.23s (0:09:39)"). **Open**: the W2
trial's first run (2026-11-21, every engine) saw `yes | head -c 5000000` print every byte and
the shell never reach the next command. yes ends either way (killed by SIGPIPE, or exits 1 on
EPIPE), measured outside the terminal (no pty, ttyd or WebSocket behind it), so the SIGPIPE
setting is **inferred** not to be the cause; the cause is unknown, and it did not recur in
trial runs 2 and 3 (2026-11-22, both at 958a972, with bp-login-shell) or in run 6 (2026-11-22, at 05327e3). SIGXFSZ is reset because Python's start-up ignores it; no
test checks it. What that changes, inferred from the measurements below and asserted by
tests/container/test_terminal.py and test_terminal_tools.py (both passed at 05327e3 in the W2
trial's run 5, 2026-11-22, which ran them in one pytest with the trial, the checkout holding the
two untracked trial files, `dirty=2`), and true until ruling 46 for the session: each
client gets its own shell instead of sharing one session, the shell ends when its socket closes
(a reload starts a new one), the shell's `TERM` is ttyd's `xterm-256color`, the window title is
ttyd's name for the new command, and `stty size` reports every row (no tmux status line).

**The pin.** Wolfi packages no ttyd (`apk add --simulate ttyd` on the pinned base: "ttyd (no such
package)"), so spec M4's open call N12 falls to option (b): the project's own static release
binaries, `ttyd.x86_64` and `ttyd.aarch64` of release 1.7.7
(`https://github.com/tsl0922/ttyd/releases/download/1.7.7/`; published 2024-03-30T03:18:34Z by
GitHub's release record; MIT; still the project's latest release). Each SHA-256 in
`build/third-party.lock` was computed from the downloaded file and equals that file's line in the
release's `SHA256SUMS`. Both are statically linked ELF files (`file`), about 1.3 MB.
`build/fetch_verified.py` accepts this one non-archive file and no other: the URL must be
`https://github.com/tsl0922/ttyd/releases/download/<N.N.N>/ttyd.<x86_64|aarch64>`, the entry must
list both architectures with each one's own machine and no archive, the bytes are verified
before anything is written, and the file is written as `DEST/ttyd`, mode 0755, never unpacked
or run. The workspace image's builder stage `ttyd` fetches it for `TARGETARCH`; the final stage
copies it to `/opt/bp/libexec/ttyd` (root 0755) and fails the build unless `ttyd --version`
reports 1.7.7. `docker buildx build --target ttyd` for linux/arm64 and linux/amd64 wrote the
binaries with the locked SHA-256.

**Not shipped: a licence text.** The release has no licence asset, and the static binary carries
libwebsockets 4.3.3, libuv, json-c, MbedTLS 2.28.5 and zlib 1.3.1 (named by its start-up log and
its strings). The image has no `/usr/share/licenses/ttyd`. Open, for the owner.

**It starts on Wolfi as a non-root uid with a read-only root.** `docker run --read-only --user
7400:7400 --cap-drop ALL --security-opt no-new-privileges --network none` with no tmpfs:
`ttyd --version` prints `ttyd version 1.7.7-40e79c7`, and
`ttyd -i 127.0.0.1 -p 7681 -b /terminal -W -O -m 2 sh` logs `Listening on port: 7681`. It
writes no file.

**The options, as measured** (`ttyd [options] <command> [<arguments...>]`). The line measured
is the design's: `ttyd -i 127.0.0.1 -p 7681 -b /terminal -W -O -m 2 -w /work tmux new -A -s main`.

| Option | Measured |
|---|---|
| `-i 127.0.0.1` (`--interface`) | An address works (the help says "network interface"). `netstat -ltn` shows one listener, `127.0.0.1:7681`; a connection to the container's other address is refused. |
| `-p 7681` (`--port`) | The port; 7681 is also the default. |
| `-b /terminal` (`--base-path`) | The page is `/terminal/`, the token `/terminal/token`, the socket `/terminal/ws` (its log prints all three). |
| `-W` (`--writable`) | Without it the client's input frames are dropped (a command sent never ran). |
| `-O` (`--check-origin`) | See "The origin check". Without it a foreign `Origin` gets 101. |
| `-m 2` (`--max-clients`) | A third concurrent socket is closed with no response. With tmux the two clients shared the one session (`new -A`): one's input showed on the other. Between the rulings W2 and 46 each had its own shell; since 46 the newer one takes the session and the older is closed. |
| `-w /work` (`--cwd`) | `pwd` in the session prints `/work`. |
| `-P <seconds>` (`--ping-interval`) | Default 5: WebSocket pings arrived 4.7 s and 9.7 s after the last traffic; with `-P 2`, every 2 s. The client answered each with a pong; what an unanswered ping leads to was not measured. |
| `-T` (`--terminal-type`) | Default `xterm-256color`: ttyd sets `TERM` for its child. Inside tmux `TERM` was `tmux-256color`; without it (W2) the shell has `xterm-256color`. Both terminfo entries are in `ncurses-terminfo-base`, already pinned. |

Every process is the caller's uid (ttyd, the tmux client and server, the shell: 7400 in the
measurement). ttyd starts the command once per client, when that client's first message
arrives, and sends it SIGHUP when the client leaves; the tmux server and its session stayed.
Between the rulings W2 and 46 the command was the shell, so the shell ended; since 46 the command is
`bp-terminal-session`'s client, which ends, and the shell stays.

**What can make it serve something else.** Options, never to be passed: `-I <file>` serves that
file as the page (measured: `GET /` returned the other file); `-a` lets the client append
arguments to the command through `?arg=` on the socket URL (measured: with `-a`,
`/ws?arg=-c&arg=<command>` ran the command; without it the same URL changed nothing); `-c`
(basic credentials, in argv), `-H`, `-u`, `-g`, `-S`, `-t`, `-B`. Environment: six option-like
variables (`TTYD_INDEX`, `TTYD_PORT`, `TTYD_CREDENTIAL`, `TTYD_BASE_PATH`, `LWS_INDEX`, `PORT`)
changed nothing, and the binary's strings name only `TERM=` and `TTYD_USER=`, which it sets for
its child. That no variable at all reaches libwebsockets or libuv is **not verified**; S9 should
start it with a constant argv and a fixed environment.

**The shell tmux starts.** tmux runs `$SHELL`, else the user's passwd shell. bp's passwd shell
is `/sbin/nologin` (`images/workspace/Dockerfile`). Measured with `SHELL` unset: the session
opens but nothing typed is executed. With `SHELL=/bin/bash` the session is a login bash
(`$0` is `-bash`). S9's run script must set `SHELL` to a constant (or ship a tmux
`default-shell`). Since W2 ttyd starts `/bin/bash -l` through bp-login-shell, which does not depend on `SHELL`;
the run script still sets `SHELL=/bin/bash`, a constant, for the programs in the shell that
read it.

**HTTP answers** (target line, `Host: 127.0.0.1:7681`):

| Request | Answer |
|---|---|
| `GET /terminal` | `302`, `Location: /terminal/`; header `Server: ttyd/1.7.7-40e79c7 (libwebsockets/4.3.3-unknown)` |
| `GET /terminal/` | `200`, `text/html`, 729 693 bytes, one self-contained page; the marker only it holds: `<title>ttyd - Terminal</title>` |
| `GET /terminal/token` | `200`, `application/json;charset=utf-8`, body `{"token": ""}` (also for POST, HEAD, PUT, OPTIONS) |
| `GET /terminal/ws` without an Upgrade | `404`, a 173-byte HTML error page |
| `GET /`, `/token`, `/ws`, `/terminalx`, `/terminal/nothing`, `/terminal/index.html`, `/terminal/../etc/passwd`, `/terminal/%2e%2e/etc/passwd` | `404` |

It serves its page, the token and the socket, and nothing else: no file from disk.

**The origin check (`-O`).** ttyd compares the `Origin` header's host and port with the `Host`
header, ignoring case. The scheme is not compared, and a port of 80 or 443 (written or implied)
is dropped before comparing.

| `Host` | `Origin` | Upgrade |
|---|---|---|
| `127.0.0.1:7681` | `http://127.0.0.1:7681`, `https://127.0.0.1:7681` | 101 |
| `dash.example:8080` | `http://dash.example:8080`, `http://DASH.example:8080` | 101 |
| `dash.example` | `http://dash.example`, `http://dash.example:80`, `https://dash.example:443` | 101 |
| `dash.example:80` | `http://dash.example` | refused |
| `127.0.0.1:7681` | `http://evil.example`, `http://127.0.0.1:9999`, `null`, no `Origin` header | refused |
| `dash.example:8080` | `http://evil.example/dash.example:8080` | refused |
| `dash.example:8080` | `http://dash.example:8080.evil.example` | **101** (the port is read as a number and the rest dropped) |

A refused upgrade gets **no HTTP response**: ttyd closes the connection with zero bytes (the
same for a wrong path, an unknown subprotocol and a client over `-m`). The last row is not an
origin a browser can send, but it shows `-O` is a second check, not the first: Caddy's exact
comparison of `Origin` with the request's scheme and host stays the rule (the lane's design).

**The socket path is matched as a prefix.** With `-b /terminal`, an upgrade is accepted on
`/terminal/ws` and also on `/`, `/t`, `/terminal`, `/terminal/`, `/terminal/w` and
`/terminal/ws?x=1`; `/ws`, `/terminal/wsx`, `/terminal/ws/` and `/terminal/other` are refused.
So the route in front decides the path: Caddy must relay `/terminal/ws` exactly.

**The WebSocket protocol** (driven for real; `tests/container/test_terminal_tools.py` repeats
the core of it against the built image):

- Subprotocol `tty` (`Sec-WebSocket-Protocol: tty`, echoed in the 101). With no subprotocol the
  upgrade still gets 101 but no terminal ever starts; another name is refused.
- After the 101 the server sends nothing and starts no process until the client's first
  message: a JSON object, `{"AuthToken": "", "columns": 100, "rows": 30}`. With no `-c`
  option the token is not checked: an empty one, a wrong one and none at all were each accepted,
  and the client never needs `/terminal/token`. `{}` alone starts an 80 by 24 terminal. (With
  `-c`, `/token` answers 401 and an upgrade without the credentials is refused.)
- Server to client, binary frames, the first byte is the type: `1` the window title (text:
  `tmux new -A -s main (<hostname>)` with tmux), `2` preferences (JSON, `{ }` when no `-t` is given), `0`
  terminal output (raw bytes). They arrive in that order after the first message.
- Client to server, the first byte is the type, as a binary or a text frame: `0` input (raw
  bytes), `1` resize, followed by JSON `{"columns": 91, "rows": 27}` (`stty size` then printed
  `26 91`: tmux keeps one row for its status line; without tmux, `27 91`, asserted by tests/container/test_terminal_tools.py, which passed at 05327e3 in the W2 trial's run 5), `2`
  pause, `3` resume. An unknown type is
  ignored. Input sent before the first JSON message closes the connection.
- Pause did nothing observable in 1.7.7: after `2`, a 4 000 000-byte flood arrived whole within
  4 s, as it did with no pause. A client must not rely on it for flow control.
- With `{"columns": 100, "rows": 30}` and input
  `printf ... $(id -u) $(pwd) "$(stty size)"`, the output was `uid=7400 pwd=/work size=29 100`.

## The terminal's apk packages

`build/wolfi-workspace.lock` gains bash, tmux, git and jq and what they need: 21 packages, 57 in
all, under the unchanged cutoff 2026-11-02 and with no existing pin changed (tmux and libevent
left on 2026-11-21, below; the table lists what is pinned now). For each package
the pin is the newest build dated on or before the cutoff in the signed aarch64 APKINDEX (`apk
update` in a container of the pinned base, then the index's `t:` build times read with a small
script; Wolfi's index holds every build). The x86_64 APKINDEX gives the same versions and the
same build dates for all 21. The whole lock then installed with `build/install_wolfi_python.sh`
(which checks every pin's date against the signed index and the installed set against the lock)
on linux/arm64 and, in the `ttyd` stage build, on linux/amd64. As uid 7400: `git init`, a
commit and a local `git clone` worked, `jq` parsed, tmux started a session, and bash ran. No
`security` pin was used and the cutoff did not move.

| Package | Version | Built | Why |
|---|---|---|---|
| bash | 5.3-r14 | 2026-10-09 | the terminal's shell |
| git | 2.56.0-r3 | 2026-10-19 | local repositories (2.56.1 was built 2026-11-11) |
| jq | 1.8.2-r3 | 2026-10-09 | JSON tool (1.8.2-r4 was built 2026-11-11) |
| oniguruma | 6.9.10-r7 | 2026-10-26 | jq |
| libpcre2-8-0 | 10.49-r2 | 2026-11-02 | git |
| libcurl-openssl4 | 8.23.0-r3 | 2026-10-31 | git |
| krb5-libs, krb5-conf | 1.22.2-r5, 1.0-r10 | 2026-10-04 | libcurl |
| keyutils-libs, libcom_err, libverto | 1.6.3-r41, 1.47.4-r5, 0.3.2-r11 | 2026-10-09, 2026-10-26, 2026-10-26 | krb5-libs |
| libidn2, libpsl, libunistring | 2.3.8-r12, 0.23.3-r4, 1.5-r0 | 2026-10-26, 2026-10-26, 2026-10-17 | libcurl |
| libnghttp2-14, nghttp3, ngtcp2 | 1.71.0-r0, 1.19.0-r0, 1.26.0-r0 | 2026-11-02 | libcurl |
| libldap-2.7 | 2.7.2-r0 | 2026-10-22 | libcurl |
| cyrus-sasl-mit-libs | 2.1.28-r5 | 2026-10-01 | libldap |
| curl | 8.23.0-r3 | 2026-10-31 | the conductor's hardening step, `codehardener-curl.sh` (added 2026-11-30, below; 8.23.0-r4 was built 2026-11-19) |
| openssl-4.0 | 4.0.3-r8 | 2026-10-19 | the openssl CLI, for the conductor's `openssl rand -hex 16` nonce (added 2026-11-30, below) |

**git and libcurl.** Wolfi's `git` package itself links `libcurl.so.4` (every build in the index
does), so the transport libraries come with it although the workspace reaches no git host in
release one; there is no smaller git package. Two providers were chosen instead of apk's
defaults, so the image keeps one OpenSSL and one Kerberos: `libldap-2.7` links the OpenSSL 4
already pinned, where the default `libldap-2.6` would add OpenSSL 3.6; `cyrus-sasl-mit-libs` uses
the `krb5-libs` libcurl already needs, where the default Heimdal build would add `heimdal-libs`
and `lmdb`. Left out: git's optional subpackages `git-daemon`, `git-email`, `git-svn`, `git-p4`,
`git-completion` and `git-doc`, and any ssh client. The helper programs for those transports
that live in the `git` package itself (`git-remote-http`, `git-http-fetch`, `git-svn` and
others under `/usr/libexec/git-core`) are in the image and unused.

`libnghttp2-14` (built 2026-11-02T21:21:35Z) is now the workspace lock's youngest cooled pin:
`install_wolfi_python.sh` refuses a workspace build before 2026-11-16T21:21:35Z.

**tmux removed (the owner's ruling W2, 2026-11-21).** tmux 3.8-r0 and libevent 2.1.13-r3 left the
lock: 19 packages beyond the runtime, 55 in all. In the signed APKINDEX of both architectures
(packages.wolfi.dev, read 2026-11-21), tmux's dependencies at the pinned versions are glibc,
ld-linux, ncurses and libevent, and no other package of the lock depends on tmux or libevent;
ncurses belongs to the Python runtime and stays. The image's tool check now asks for bash, git
and jq. **Not run:** an install of the 55 with `install_wolfi_python.sh` and an image build
(no container was used for this change).

**curl and the openssl CLI added (2026-11-30).** conductor-dev 1.2.12's hardening step runs
`scripts/codehardener-curl.sh`, which needs `curl`, and its `commands/conduct.md` makes a nonce
with `openssl rand -hex 16`, which needs the `openssl` CLI; the image had neither. Two packages,
21 beyond the runtime, 57 in all, under the unchanged cutoff 2026-11-02 and with no existing pin
changed: `curl` 8.23.0-r3 and `openssl-4.0` 4.0.3-r8, each the newest build dated on or before
the cutoff in the signed aarch64 APKINDEX (read 2026-11-30 in a container of the pinned base); the
x86_64 APKINDEX gives the same versions and build dates. Neither adds a dependency, and the image
keeps one OpenSSL and one libcurl: `curl` 8.23.0-r3 is the same build as the pinned
`libcurl-openssl4` and depends only on `libcurl-abi=8.23.0`, `libcurl.so.4`, `libz.so.1` and
glibc; `openssl-4.0` is the same build as the pinned OpenSSL 4.0 libraries, provides
`cmd:openssl` and depends only on `libcrypto.so.4`, `libssl.so.4` and glibc. Wolfi's package
named `openssl` is the OpenSSL 3.6 CLI (it links `libcrypto.so.3` and pulls `libcrypto3`), so it
is left out. Given the whole lock, apk installed exactly these 57 packages on linux/arm64 and
linux/amd64, and an image build on linux/arm64 that day installed them with
`install_wolfi_python.sh` ("57 packages installed as locked"). The image's tool check now
asks for bash, git, jq, curl and openssl; it printed `curl 8.23.0-DEV ... libcurl/8.23.0-DEV
OpenSSL/4.0.3` and `OpenSSL 4.0.3 29 Sep 2026`. **Not run:** an image build on linux/amd64.

## xterm.js for the Terminal page

**Since the owner's ruling W2 (2026-11-21) xterm.js is the recorded fallback, not the screen**
(the screen is ghostty-web, the next section). Its two lock entries and the build step below are
unchanged, so `/static/xterm/` is still in the image, served and unused: switching back changes
no build step. To switch back:

1. `home/bphome/templates/terminal.html`: the head as at commit 5017b80, the stylesheet
   `/static/xterm/xterm.css` and the deferred classic scripts `/static/xterm/xterm.js`,
   `/static/xterm/addon-fit.js` and `/static/terminal.js`.
2. `home/bphome/static/terminal.js`: the xterm.js script as at 5017b80
   (`git show 5017b80:home/bphome/static/terminal.js`), which uses `window.Terminal`,
   `window.FitAddon.FitAddon` and `onBinary`.
3. `home/bphome/app.py`: `TERMINAL_CSP` back to `default-src 'self'; style-src 'self'
   'unsafe-inline'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'` (no
   `wasm-unsafe-eval`), and SECURITY.md's entry for `/terminal` back to the inline styles.
4. The tests that pin those three: `tests/unit/test_workspace_terminal.py`,
   `test_bphome.py`, `test_bphome_look.py`, `tests/container/test_terminal.py` and
   `test_browser.py`.

The workspace side does not change: xterm.js speaks the same ttyd protocol to the same shell.
tmux left with the same ruling; bringing it back is its own change (the lock lines and the tool
check in `images/workspace/Dockerfile`, and the command in `services/workspace/run`). Reverting
the commit that made the switch undoes both at once.

The browser never gets a page from the workspace container, so the Terminal page's screen is
the home app's own static files, not ttyd's page (the lane's design, departing from spec open
call N11 a). `@xterm/xterm` 6.0.0 and `@xterm/addon-fit` 0.11.0 (MIT) are each the newest version
that is not a pre-release (the registry's `latest`; newer ones are `6.1.0-beta.*` and
`0.12.0-beta.*`), published together on 2025-12-22 (the registry's `time`: 13:50:12Z and
13:50:25Z). Each tarball's sha512 equals the registry's `integrity` value; the lock records its
SHA-256. `fetch_verified.py` accepts these two packages of the `@xterm` scope the way it accepts
the two IBM Plex packages, and no other.

The `-python-services` builder stage extracts three members, unmodified, into the home app's
static folder, and each package's `LICENSE` to `/usr/share/licenses/xterm/` and
`/usr/share/licenses/xterm-addon-fit/`:

| Member | In the image | Served at | SHA-256 |
|---|---|---|---|
| `package/lib/xterm.js` (488 663 bytes) | `/opt/bp/bphome/app/bphome/static/xterm/xterm.js` | `/static/xterm/xterm.js` | `14903579ff54664cd72f8e8699e6961a6272c21863ec1c3b118cdc8af5d4a972` |
| `package/css/xterm.css` | `.../static/xterm/xterm.css` | `/static/xterm/xterm.css` | `854a7c0fb70e8b1a083c16797ab827299fb18744f5ad34f227b48337e33293c6` |
| `package/lib/addon-fit.js` | `.../static/xterm/addon-fit.js` | `/static/xterm/addon-fit.js` | `ba3ea256ce0620a0992a197d6c9baea64823fc93d8da07a9e366ca9943c18527` |

They are root's, 0644, in a 0755 folder, under `/opt/bp`, so the image's "nothing a service's
user can write" check covers them, and the home app's gate and static mount serve them like
the fonts. Read from the files, not run in a browser: both are UMD builds that set globals
(`Terminal`; `FitAddon.FitAddon`); each ends with a `sourceMappingURL` comment for a `.map` file
that is not shipped (a browser's developer tools would get a 404); `xterm.css` has no `url()`
and no `@import`. **Not verified:** that xterm.js 6.0.0 runs under the home app's content
security policy. `xterm.js` creates `<style>` elements from script in four places, which
`default-src 'self'` (`home/bphome/app.py`) blocks; S9 must measure this in a browser before it
relies on the page.

## ghostty-web for the Terminal page

The Terminal page's screen since the owner's ruling W2 (docs/dashboard.md, "Terminal"):
`ghostty-web` 0.4.0, coder's build (github.com/coder/ghostty-web) of Ghostty's terminal engine,
libghostty-vt, as WebAssembly with an xterm.js-like API. MIT: the tarball's `LICENSE` is
"Copyright (c) 2025 Coder" and the MIT text, and the build copies it to
`/usr/share/licenses/ghostty-web/LICENSE` after checking that line. 0.4.0 is the registry's
`latest` on 2026-11-21 (`next` is `0.4.0-next.25.g835eb27`), published
2025-12-09T03:11:18.721Z (the registry's `time`), so it passes the 14-day cooldown. The tarball
(`https://registry.npmjs.org/ghostty-web/-/ghostty-web-0.4.0.tgz`, 645 565 bytes) was downloaded on
2026-11-21; its sha512 equals the registry's `dist.integrity`
(`sha512-0puDBik2qapbD/QQBW9o5ZHfXnZBqZWx/ctBiVtKZ6ZLds4NYb+wZuw1cRLXZk9zYovIQ908z3rvFhexAvc5Hg==`)
and `build/third-party.lock` records its SHA-256. `fetch_verified.py` accepts this unscoped
package of the registry by its own name (and, since 2026-12-19, `better-sqlite3` the same way). Nothing in the tarball was run: its files were read.

The `-python-services` builder stage extracts four members, unmodified, and copies three to the
home app's static folder (`/opt/bp/bphome/app/bphome/static/ghostty/`, root 0644 in a root 0755
folder); the build stops unless the folder holds exactly these three, each non-empty, and the
WebAssembly file starts with `\0asm`:

| Member | Served at | Bytes | SHA-256 |
|---|---|---|---|
| `package/dist/ghostty-web.js` (the ES module build) | `/static/ghostty/ghostty-web.js` | 681 918 | `078b3fe37e4ef469d3f3d7772ee263070f8613e5a6f5ff305c85778907f45e72` |
| `package/dist/ghostty-vt.wasm` | `/static/ghostty/ghostty-vt.wasm` | 423 045 | `d6f0326f1874ad2ce9f289e3a4a0c5f3507d4cb38d8747e4b287def470a0c60a` |
| `package/dist/__vite-browser-external-2447137e.js` | `/static/ghostty/__vite-browser-external-2447137e.js` | 41 | `f8c456031e5001c0cda4837cd9ee3a33d79beeba120ec633ec9d990632fb2aa6` |
| `package/LICENSE` | (not served) | 1 062 | `5eccd0eeca906db6d661b64dd05e1d4a4b2e49d37d43bbcfd2c8cce4d7832920` |

Not taken: the CommonJS build (`ghostty-web.umd.cjs`), the type declarations (`index.d.ts`), the
second copy of the WebAssembly at the package's root (the same bytes), `README.md` and
`package.json`. The third file is an empty object (`const e = {}; export { e as default };`):
`Ghostty.loadFromPath` imports it by its relative name to look for a Node `readFile`, finds none
and falls back to `fetch`; without the file the page would log a 404.

**How the page loads it** (read from `dist/index.d.ts` and `dist/ghostty-web.js`).
`home/bphome/templates/terminal.html` has one script, `<script type="module"
src="/static/terminal.js">`, which imports `/static/ghostty/ghostty-web.js` (a dynamic
`import()`, so that a module that does not load is caught), takes `FitAddon`, `Ghostty` and
`Terminal` from it, then calls `await Ghostty.load("/static/ghostty/ghostty-vt.wasm")` and passes
the result as the terminal's `ghostty` option. If any of that fails, the console gets one fixed
line, "terminal: the screen engine did not start", and the closed line says "The terminal screen
could not start. Reload the page to try again." with no Reconnect button; the error's own text
is neither logged nor shown. It does not call `init()`: in 0.4.0
`init()` takes no path and calls `Ghostty.load()` with none, which tries the WebAssembly inlined
in `ghostty-web.js` as a `data:` URI first (coder/ghostty-web issue #188). With a path,
`Ghostty.load` goes straight to `loadFromPath`, which fetches it from this origin and compiles
it with `WebAssembly.compile`. The inlined copy stays in the file, unused. `ghostty-web.js` names
no URL outside the package (no `http://` or `https://` string) and has no source-map comment.

**What terminal.js keeps.** `cursorBlink: true`, the fit addon on every resize of the screen,
`onData` and `onResize` to the socket, `write`, `focus`, `cols` and `rows`, all with the same
names in 0.4.0's `index.d.ts`. **No `onBinary`:** ghostty-web 0.4.0 has no such event. xterm.js
used it for mouse reports in the X10 encoding; every place ghostty-web 0.4.0 sends input (keys,
paste, the wheel as arrow keys on the alternate screen, the engine's answers to queries) is a
string through `onData`, and it encodes no mouse report, so `onBinary` needs no shim.

**Paste is shimmed.** 0.4.0's input handler listens for `paste` on the element given to `open()`
(`dist/ghostty-web.js` line 819) and its handler, `handlePaste` (line 963), sends the clipboard's
text raw through `onData`, with no bracketed-paste markers; only the public `Terminal.paste()`
wraps the text in `ESC [200~` and `ESC [201~` when the program set DEC mode 2004 (line 2408;
`dist/index.d.ts` line 1560). Which of the two a paste reached depended on focus. The hidden
textarea is inside that element (line 2332). A click on the canvas focuses it, but the
selection manager's mousedown then focuses the screen element again, so a paste after a click
lands on the element too (measured in the W2 trial, 2026-11-21; the note above `PASTES` in
tests/container/browser_probe.py has the lines). Only a paste that reaches the textarea, which a
touch focuses, goes through the textarea's own listener (line 2368): it calls `preventDefault()` and
`stopPropagation()` and then `paste()`, so that paste was bracketed, with no markers removed. But `term.focus()`, which terminal.js calls when the screen
opens, focuses the element itself (line 2446), and a paste there went to `handlePaste` raw: into
bash or Claude Code a multi-line paste ran line by line. Neither path removed markers from the
text. Both listeners are added without options, so in the bubble phase (lines 819 and 2368).
Ctrl/Cmd+V is left to the browser, which fires `paste` (line 857); there is no clipboard read in
the key handler. A drop does not reach the program: the element cancels `beforeinput` (line 2329)
and nothing listens for `input` or `drop`. terminal.js adds one `paste` listener on
`#terminal-screen` in the capture phase right after `term.open(screen)`: it calls
`preventDefault()` and `stopImmediatePropagation()`, so neither of ghostty-web's listeners sees
the event, and sends the text/plain through `term.paste()` after removing every `ESC [200~` and
`ESC [201~` (and their 8-bit CSI forms, U+009B), repeated until none is left (so the text cannot end the bracket early and be read as
typed keys), and turning CR LF and LF into CR, as xterm.js does. tests/unit/test_workspace_terminal.py
(`test_a_paste_goes_through_term_paste_with_its_markers_stripped`) checks the listener, the
`term.paste()` call, the removal and the newline mapping in the file.
tests/container/test_browser.py (`check_paste`) is the measurement: in Chromium, at the shell's
prompt with mode 2004 on, it runs a raw read with a 4 s deadline (python3 select and os.read,
which leave the terminal's settings alone; bash's `read -N` turns CR into LF) and pastes three
times: `one`, `two`, `three` on three lines with the screen element focused before any click (the
raw path before the shim), the same text after a click on the canvas (the focus is still on the
screen element), and, with the hidden textarea focused, a text that holds `ESC [201~` split around
another. The first two files must each hold exactly `ESC [200~one CR two CR three ESC [201~`, and
the third `ESC [200~xy ESC [201~`, its markers stripped. Measured: the test passed in Playwright
Chromium at 05327e3 (the W2 trial's run 5, 2026-11-22), and the trial's paste checks passed in
Playwright Chromium and the Playwright Firefox and WebKit builds (run 6). Real Firefox and Safari
are still to be checked by hand.

**Typing ends a selection.** 0.4.0 clears a selection when the left button goes down on the
screen, on a click outside it, and when the font changes (this page never changes it), but not
when the user types, so a marked text stayed marked, over whatever came to stand there, while the
user typed on. terminal.js calls `term.clearSelection()` in `onData` when
`hasSelection()` says there is one. The engine's own answers to a program's queries go through
`onData` too, during `term.write`; a flag set around `term.write` leaves them out, so a program's
output does not take away what the user is about to copy (the mouse button's release has already
copied it). A key that sends nothing, such as Shift, keeps the selection.
In a full-screen program the wheel ends it too: there 0.4.0 sends the wheel as arrow keys, and the
program moves the text away from under the mark. Elsewhere the wheel only scrolls and the
selection stays. A key pressed while the mouse drags outside the window ends that drag, and the
automatic scrolling with it (its timer stops at its next tick). Measured on 2026-12-25 in Google
Chrome with the page's own script, the real engine and a stand-in for the socket;
tests/unit/test_workspace_terminal.py runs the script for keys, the wheel, pastes and answers with
a stand-in for the engine.

**The screen follows its box.** `.terminal .screen` has a flex basis of `0px`. `flex:1` means a
basis of 0%, and in a panel that has only a minimum height a percentage counts as the content's
height, so the canvas held the box at its tallest: after a narrow, tall window and back the
screen was 1076 px high instead of 680. `FitAddon.fit()` also ignores every call within 50 ms of
its last resize, so while a window's edge was dragged the last size could be lost (110 columns
where 73 fit); `refit()` asks once more 100 ms after the last change.
tests/container/test_browser.py (`check_use`) measures both. Measured on 2026-12-25 in Google
Chrome with the page's own files and a stand-in for the socket: it failed before the change and
passes after it. **Not verified yet:** the same step in the built images.

**Reconnect resets the screen.** The session's last output comes again to each page (ruling 46), so the
old copy must go first, and the screen may still hold what the last program set (the alternate screen, a hidden cursor, mouse tracking,
bracketed paste, keyboard modes). Before a reconnect, terminal.js writes RIS (`ESC c`) with
`term.write`, which hands the bytes to the same engine (`write` and `writeInternal`,
`dist/ghostty-web.js` lines 2381 and 2388, then `ghostty_terminal_write`, line 145). 0.4.0 does
have `Terminal.reset()` (`dist/index.d.ts` line 1579, `dist/ghostty-web.js` line 2438), but it is
not used: it frees the engine and makes a new one (lines 2439 to 2441) while the selection
manager keeps the engine it was given at `open()` (line 1727, `this.wasmTerm = g`), so a
selection or a copy after a reset would read the freed one. **Not verified:** that the 0.4.0
WebAssembly's parser carries out RIS in full (upstream Ghostty's stream handler maps `ESC c` to
a full reset; this build's compiled code was not read). The trial checks it: close the socket while Claude Code's
full-screen interface runs, then Reconnect.

**Styles.** `ghostty-web.js` creates no `<style>` element, calls `setAttribute` only for
`aria-label`, `aria-multiline`, `autocapitalize`, `autocorrect`, `contenteditable`, `role`,
`spellcheck` and `tabindex`, never sets `cssText`, and writes styles only as `element.style`
properties, which `style-src` does not govern. So the page's policy drops xterm.js's
`'unsafe-inline'` (next section). This was read from the file;
tests/container/test_browser.py is the measurement: on `/terminal` it fails on any policy
violation or console error, and it also fails if the browser did not fetch
`/static/ghostty/ghostty-web.js` and `/static/ghostty/ghostty-vt.wasm`, if no canvas with a box
appears inside `#terminal-screen`, or if the closed line is showing (the engine failed, or the
socket closed with no shell). A canvas with a box proves the engine started, not what it drew:
the trial looks at the screen itself. Measured on 2026-11-22: test_browser.py passed in Playwright Chromium at
05327e3 (the W2 trial's run 5). The trial's load checks (TERMINAL_CSP, no policy violation, no
console error, a canvas with a box) were true in Playwright Chromium and the Playwright Firefox and
WebKit builds (run 6; docs/dashboard.md, "Terminal"). Real Safari and real Firefox are still to be
checked by hand.

# bpcd's venv (Task 2.3, 2026-11-17)

compliance's venv: `build/components/compliance.requirements.txt`, 47 packages (the
component's dependencies, its `server` extra and its build-system requires), resolved with
`uv pip compile --python-version 3.14 --python-platform {aarch64,x86_64}-manylinux_2_28
--exclude-newer 2026-11-01T00:00:00Z --only-binary :all:` for both architectures (identical)
and hashed by `build/lock_pypi.py --cutoff 2026-10-31`. Re-checked on 2026-11-17 for
v0.1.0.dev11, whose `pyproject.toml` declares the same requirements as v0.1.0.dev10: uv 0.9.26
gave the same 47 versions on both architectures and `lock_pypi.py` the same pins and hashes.
The component declares ranges, not pins, so `build/check_component_ranges.py` replaces
`check_component_pins.py` for it (11 declared requirements met). The component is built and
installed as a real distribution (`--no-build-isolation --no-deps --no-index`), so documents
record its version; then setuptools, wheel and pip are removed from the venv.

bpcd refuses to serve without a PDF renderer (WeasyPrint, which loads Pango from the OS). The
image already carries those libraries for docs-portal (`build/wolfi-weasyprint.lock`), so this
task adds no apk lock. The runtime stage renders a page with bpcd's own `bpc.docs.pdf` (its
deny-all fetcher, so nothing is fetched) and seals and validates it with `bpc.docs.seal`; the
build fails otherwise. The image was not built by Task 2.3's builder (the conductor runs the one
image build and container suite); its build line, scan and the compliance row of
`docs/measurements.md` come from that run.

**bpc's venv** (in `-workspace`) is the same component at the same commit, built by the same script
with a fifth argument, `client`, in the workspace image's builder stage `plugins`:
`build/components/compliance-client.requirements.txt`, 6 packages (cryptography with cffi and
pycparser, and setuptools, wheel and packaging for the build, removed afterwards). Every entry is copied from
`compliance.requirements.txt`; `tests/build/test_compliance_build.py` fails when one differs. The
build also checks the staged source against the digest in the plugin's `bpc.lock`, so the image
installs exactly what the plugin's launcher would fetch. The final stage copies it to
`/opt/bp/compliance/venv`, links `/usr/local/bin/bpc` to it and runs `bpc dossier --help`
(v0.4.0 has no `--version`; the build script checks the installed version against the tag). The
script removes `bpcd` from this venv: it cannot start without the server's packages.

A newer compliance release needs these changes together:

- the tag and the commit in `components.lock` and `build/components/claude-seed.json`, and the commit
  in both Dockerfiles (`COMPLIANCE_COMMIT`);
- the marketplace catalogue that lists the new plugin release: marketplace's own pin in the lock, and
  its copy under `tests/unit/fixtures/claude-seed/`, named after that commit (`UPSTREAM` in
  `tests/unit/test_seed_marketplace.py`);
- the constants of the tests: `TAG`, `COMMIT` and `DECLARED` in
  `tests/build/test_compliance_build.py`, and the plugin's version in
  `tests/unit/test_seed_marketplace.py`;
- both lock files, `compliance.requirements.txt` and `compliance-client.requirements.txt`, if the
  release moves or adds a dependency. Stage the component first
  (`python3 build/stage_component.py compliance`): `tests/build/test_compliance_build.py` then
  compares the client's file with the release's `deploy/constraints.txt` and declared ranges, and
  skips that comparison when nothing is staged;
- `build/placeholder-allow.lock` when cryptography moves: its lines for `_serialization.py` hold the
  file's SHA-256, one line for each venv that has cryptography;
- the version in the table of `docs/components.md` and in the head of
  `images/python-services/rootfs/opt/bp/services/compliance/run`.

# Known upstream items (event-router, Task 2.0)

Found while wiring event-router v1.1.2 (commit `cde22489bbe70ec0f39c7068902a6b4434dae097`) behind
the front door. They are the component's behaviour, so they go to its repository in Task 2.0
together with the pydantic and pyyaml overrides.
- **`/metrics` is public.** `app/main.py:849` lists it in `_PUBLIC_PATHS` with `/health`, so the
  token check skips it. Through the front door it answered without a token at
  `http://127.0.0.1:8080/api/event-router/metrics`. Since the owner's ruling of 2026-11-19 (Codex
  audit run 1 of main) the front door closes it: Caddy answers `/api/event-router/metrics` and
  `/api/event-router/static/*` with its own 404, in any spelling its path matcher takes for them
  and with or without the token, before the relay (`images/front/rootfs/etc/caddy/Caddyfile`,
  `@router_closed`; `tests/container/test_gate.py::test_four_service_apis_need_the_sign_in`).
  The component still serves `/metrics` without a token to whoever reaches its relay, which only
  `front`, `bphome`, `a2a-gateway`, `metrics-engine` and (since v1.0.8) `agent-economics` may
  (`BP_GATEWAY_ALLOW`); the upstream fix is unchanged.
- **The websocket accepts the token in the query string.** `app/main.py:1177` falls back to
  `?token=` on `/ws` when no header carries it. uvicorn's access log records the path with its
  query string (`uvicorn/protocols/websockets/websockets_impl.py:273`, `'%s - "WebSocket %s"
  [accepted]'` with `get_path_with_query_string`), so a client that uses `?token=` writes the
  token into the `-python-services` log. Caddy has no `log` directive here, so the front door logs nothing.
  Upstream fix: header only, or redact the query in the access log.

By design, not an upstream item: **`/healthz` answers its failure reasons without a token**
(since Task 1.7 the home app serves it: a summary line, then one line per light that is not
healthy, for example `event-router: down: event-router: GET /health failed:
ConnectionRefusedError`). It names the failing check and the error, never a secret: every reason
is cleaned of each value under `/secrets/bphome` (raw and URL-encoded), of URL credentials and of
control characters before it is stored (`home/bphome/sanitize.py`), and the front door is
published on 127.0.0.1 only.

# One container per service (plan Revision 8, step A, 2026-11-16)

The `-python-services` image no longer carries s6-overlay. Every container of the image runs one
service: compose sets `BP_SERVICE` to the compose service name, and `stack-gateway`, the
entrypoint, starts `/opt/bp/services/<svc>/run` as its one child, restarts it with backoff and is
the container's only listener (relay `:8180`, health `:8099`). Each service has its own uid from
`/opt/bp/etc/services`; the image creates every user from that table. compose gives each
container `init: true`, so Docker's own init is PID 1, and a single noexec `/tmp` tmpfs.

**Facts measured before building on them** (spec call 12; Docker Engine 29.9.3 and Compose
v5.7.0 on arm64, throwaway containers only; image
`ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-python-services:dev-stepa` built from this
branch, and the existing `:dev` image where the fact does not depend on the new image):

| # | Fact | Command | Result |
|---|---|---|---|
| R8-1 | `init: true` works with a read-only root, no capabilities and a non-root user; PID 1 is Docker's init | `docker run --rm --init --read-only --cap-drop ALL --security-opt no-new-privileges:true --user 7100:7100 --tmpfs /tmp --network none --entrypoint /bin/sh IMAGE -c 'cat /proc/1/comm ...'` | `pid1=docker-init cmdline=/sbin/docker-init -- /bin/sh -c ...`, `/proc/1/exe` is `/usr/bin/docker-init`; exit 0. **True.** |
| R8-2 | docker-init reaps orphans; without it the orphan stays a zombie | the same flags with `--entrypoint /usr/bin/python3 ... -I -c` (a child forks a grandchild that exits once its parent is gone, then count `State: Z`), once with `--init`, once without | `pid1: docker-init zombies: 0`; control without `--init`: `pid1: python3 zombies: 1`. **True.** |
| R8-3 | the health check process sees the container's `BP_SERVICE` | `docker run --rm -d ... -e BP_SERVICE=event-router --health-cmd 'printf "BP_SERVICE=%s\n" "$BP_SERVICE"; test "$BP_SERVICE" = event-router' --health-interval 1s IMAGE` (a container that exits by itself after 8 s), then `docker inspect -f '{{json .State.Health}}'` | `"Status":"healthy"`, each `Output` `BP_SERVICE=event-router`. Also with the new image (R8-6): `docker exec CID /opt/bp/bin/healthcheck`, with no `-e`, answered `healthcheck: ok: event-router stack-gateway`. **True.** |
| R8-4 | compose accepts the anchor merges of call 10(b): `<<: *hardening` inside the `x-python-service` anchor, `<<: *health` inside its healthcheck, and `depends_on: {<<: *after-init, ...}` as a flow mapping | `docker compose -f SCRATCH/compose.yaml config --format json` on a scratch project with exactly that block | the service resolves `read_only: true`, `cap_drop: [ALL]`, `restart: unless-stopped`, `init: true`, `tmpfs: [/tmp]`, `networks: {internal}`, the full healthcheck, and `depends_on` = init and firststart completed plus metrics-engine healthy. **True.** `compose.yaml` uses the same shapes (`tests/unit/golden/` pins the result). |
| R8-5 | the gateway refuses a service the image does not ship, before it listens | `docker run --rm --init --read-only --cap-drop ALL ... IMAGE` with no `BP_SERVICE`; again with `-e BP_SERVICE=a2a-gateway` | `stack-gateway: BP_SERVICE is not set`, exit 2; `stack-gateway: this image ships no service a2a-gateway (no executable /opt/bp/services/a2a-gateway/run)`, exit 2. **True.** |
| R8-6 | one container runs the gateway and event-router as compose would, as 7100 only, with event-router on loopback only | `docker run --rm -d --init --read-only --cap-drop ALL --user 7100:7100 --network none --tmpfs /tmp --tmpfs /secrets/event-router:uid=7100,... --tmpfs /data/event-router:uid=7100,... -e BP_SERVICE=event-router -e BP_GATEWAY_FORWARD=8180:8085 -e BP_GATEWAY_ALLOW=front --entrypoint /bin/sh IMAGE -c '<generate a throwaway token> && exec timeout -s TERM 100 /opt/bp/libexec/stack-gateway'` (it stops itself; `--rm` removes it) | process tree `1 docker-init`, `8 stack-gateway` (parent 1), `22 event-router-serve` (parent 8), every process uid 7100; listening `0100007F:1F95` (127.0.0.1:8085), `00000000:1FF4` (:8180) and `00000000:1FA3` (:8099) only; `/healthz/services` 200 with one entry `event-router` green, `restarts: 0`, `last_exit: null`. **True.** |
| R8-7 | a killed child is reported and restarted; the gateway forwards SIGTERM | in the R8-6 container: `kill -9` of event-router-serve, then `GET /healthz/services` | at once: 503, `event-router: not running: killed by signal 9 (SIGKILL); restarted 0 times; next start in 1 s`; healthy again 2 s later with `restarts: 1`, `last_exit: killed by signal 9 (SIGKILL)`. Gateway log: `event-router killed by signal 9 (SIGKILL); restart 1 in 1 s`, `started event-router (pid 136)`, and at the end `stopping: SIGTERM; stopping event-router`; the container exited and was removed (0 left). **True.** |
| R8-8 | idle RAM of one event-router container (gateway, event-router, docker-init) | in the R8-6 container: `docker stats --no-stream --format '{{.MemUsage}}'`, five readings 3 s apart | 70.91, 69.71, 69.71, 69.71, 69.71 MiB: median 69.7 MiB, max 70.9 MiB (arm64, native). Not the stack figure: `/data/event-router` was a tmpfs here (its SQLite counts as memory) and there was no network; `build/measure.py` gives the stack's per-container figures. The Task 1.6 `-python-services` container (s6, event-router and the gateway) was 65.8 MiB on arm64. |

| R8-9 | a read-only volume subpath mount: created with the subpath missing, refused at start, then readable by another uid inside a 0700 root | a named throwaway volume `bp-stepa-fact-subpath` (label `bp-stepa-fact=subpath`); `docker create --mount type=volume,src=VOL,dst=/m,readonly,volume-subpath=firststart alpine:3`, `docker start -a` it; then, as root in a throwaway container, `mkdir -m 0755 firststart`, a 0644 file, `chmod 0700` the volume root; `docker start -a` again; then `docker run --rm --read-only --user 7200:7200 --mount ...,dst=/state/firststart,readonly,volume-subpath=firststart` reading the file and touching another | create exit 0; first start: `cannot access path .../_data/firststart: ... no such file or directory`, exit 1; after the directory exists, start exit 0. As 7200 the file reads (`hi`) and `touch` fails with `Read-only file system`, while the root above it is 0700 root. (An anonymous volume refuses a subpath at create: `must not set Subpath when using anonymous volumes`.) **True.** This is front's mount of the first-start markers (compose.yaml, `front`). |
| R8-10 | after the review fixes: the relay must reach the service, the gateway refuses a relay to itself, and a check tree that ignores SIGTERM is ended | `:dev-stepa` rebuilt from the review fix (`docker buildx build ... -t ...:dev-stepa images/python-services`), in throwaway `docker run --rm --init --read-only --cap-drop ALL --user 7100:7100 --network none` containers as in R8-6 with `BP_GATEWAY_FORWARD` set to 8180:8085, 8180:8086 and 8180:8099; then the body of `tests/container/test_images.py::test_python_services_healthcheck_ends_a_check_tree_that_ignores_sigterm` | 8180:8085: `healthcheck: ok: event-router stack-gateway`, and `/healthz` answers 200 the same. 8180:8086: `healthcheck: stack-gateway: stack-gateway: the relay on 127.0.0.1:8180 gave no HTTP answer to GET /health: RemoteDisconnected (is the service running?)` while event-router's own check answers `event-router: ok: ...`. 8180:8099: exit 2, `stack-gateway: BP_GATEWAY_FORWARD 8180:8099 targets the gateway's own health listener (:8099); it must be the service's loopback port`. The test body passed: a check and its descendant, both ignoring SIGTERM, are gone 1 s after `healthcheck: alpha: check timed out after 1s`. 0 containers left. **True.** |
| R8-11 | the gateway can be a child subreaper under the stack's hardening, and ends what a run detached; a crash loop is unhealthy | `:dev-stepa` rebuilt from 04e013e. Throwaway `docker run --rm --pull never --init --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --user 7100:7100 --tmpfs /tmp`, entrypoint `/bin/sh`, starting `/opt/bp/libexec/stack-gateway` with a bind-mounted service `alpha` (`BP_GATEWAY_FORWARD=8180:8085`, `BP_GATEWAY_STOP_GRACE=1`). Its run starts a loopback server with `subprocess.Popen(..., start_new_session=True)` that ignores SIGTERM and answers event-router's probe, then exits 1. A `/proc` listing was taken after the run exited, 3 s later, and after the gateway's SIGTERM. Second run: the same service with `exec`'d server, `healthcheck` at 2 s and 6 s. Then the body of `tests/container/test_images.py::test_python_services_gateway_ends_what_a_failed_run_detached` and three earlier bodies, against `:dev-stepa` | `gateway pid 8, CapEff 0000000000000000, uid 7100`; `stack-gateway: child subreaper: on: ...` (prctl works with no capability). After the run exited: `13 ppid=8 S (python3) /usr/bin/python3 -I /rc/detached_server.py` (re-parented to the gateway, not to docker-init, pid 1). 3 s later only `1 (docker-init)`, `7 (sh)` and `8 (stack-gateway)`; the log shows `alpha exited with code 1; restart 1 in 1 s` and `started alpha (pid 36)`. `healthcheck rc=1` meanwhile. After SIGTERM: `gateway rc=0`, and only docker-init and sh are left. Healthy service: `healthcheck: stack-gateway: stack-gateway: the gateway does not count alpha healthy: alpha: starting: up 2 s of the 5 s it must run before it counts healthy` (rc 1) at 2 s, then `healthcheck: ok: alpha stack-gateway` (rc 0) at 6 s. All four bodies passed. 0 containers left. **True.** |
| R8-12 | after review 4: every health surface is one verdict, and every secret is read under the mode rule on its descriptor | `:dev-stepa` of all four role images rebuilt from 14a46af. Throwaway `docker run --rm --pull never --init --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true --user 7100:7100` with tmpfs `/tmp`, `/data`, `/secrets`: the real event-router started by the gateway, its token written 0440 with Python's `secrets`, `BP_GATEWAY_FORWARD` 8180:8085 and then 8180:8086, each surface asked, then the token chmod-ed 0444, 0660, 0640. A reader script in the init (7000) and python-services (7100) images; the workspace health check with `/etc/hostname`; front's `SecretStore` | 8180:8085, token 0440: `/healthz` 200 "stack-gateway: ok: event-router: event-router: ok: version 1.1.3, token enforced, ...; relay :8180 reaches event-router (GET /health: HTTP 200, taxonomy_loaded)", `/healthz/child` 200, `/healthz/services` green, healthcheck rc 0. 8180:8086: all four red with "stack-gateway: the relay on 127.0.0.1:8180 gave no HTTP answer to GET /health: RemoteDisconnected" while event-router's own check passed. Token 0444: all four red, "secret event-router/token can be read or written by others (mode 0444); refused"; 0660: "can be written by its group (mode 0660)"; 0640: green again. The reader: 0400, 0440, 0600, 0640 read; 0444, 0404, 0460, 0660, 0620 exit 5; a directory link, a file link and a FIFO refused; a directory with search but no read still read (O_PATH). Workspace: "cannot read the token at /etc/hostname: can be read or written by others (mode 0644); refused". Front: 0444 and 0660 refused, 0440 and 0640 read. 0 containers left. **True.** |
| R8-13 | after review 5: secret paths as compose mounts them contain no link (so the reader walks from `/`); a credential goes only to its fixed endpoint; a link above a secret is refused in the images | `:dev-stepa` of all four role images rebuilt from e6b4777. A throwaway named volume `bp-stepa-r5-secrets` filled by the init image (7000, every secret group, `--network none`) with `secret --generate` and `--copy`. Throwaway `docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges:true --tmpfs /tmp` per role with compose's mounts: init the volume at `/secrets`; event-router (`--init`, 7100, group 7004), workspace (7300, 7006), front (7200, 7005, `/run` tmpfs) each its subpath read-only at `/secrets/<svc>`; a script `lstat`s every component and reads `/proc/self/mountinfo`. In the event-router container the gateway started with `BP_EVENT_ROUTER_URL`, `_HOST`, `_PORT` at a mimic on 127.0.0.1:9999; then `BP_SECRETS_DIR=/tmp/link/secrets` with `/tmp/link -> /`. In the workspace container the health check with `BP_STATE_PORT=9998` (a mimic), before and after the exporter started with the old variables | Every component is a directory or the file, never a link: init `/secrets` (mount point, the volume's root), `/secrets/event-router`, the file; the services `/secrets` (an image directory), `/secrets/<svc>` (mount point, root `.../_data/<svc>`), the file; front `/run` a tmpfs mount point. Event-router: all four surfaces green ("event-router: ok: version 1.1.3, token enforced, ..."), the check under the same variables rc 0, the mimic 0 requests; under the linked root the check rc 1 "the token is not usable: secret: the path of secret event-router/token has a symbolic link or a non-directory at /tmp/link; refused", the reader exit 5 there and 0 on `/secrets/event-router/token`. Workspace: rc 1 "GET /v1/summary failed: ConnectionRefusedError" with no exporter, then "serving the summary of /work on 0.0.0.0:8300" and rc 0, the mimic 0 requests. Front's `SecretStore` refuses `/tmp/link/secrets/bphome`. 0 containers left; the volume `bp-stepa-r5-secrets` is left (no `docker volume rm` here). **True.** |

Not established by hand, because they need a compose stack: what `docker compose up -d` prints
per container and for the orphaned `python-services` container, and that a peer whose compose
name is not in `BP_GATEWAY_ALLOW` is closed with one "refused" line. Container tests pin them for
the run before the merge: `tests/container/test_event_router.py::test_up_prints_one_line_per_container_and_names_the_orphan`
and `::test_gateway_refuses_a_container_not_in_its_allow_list`.

Seen in R8-6, and harmless: BusyBox's `timeout`, which the health check uses, leaves a watcher
process that outlives the check by up to a second and is re-parented to PID 1; docker-init reaps
it. Without an init it would linger as a zombie, as R8-2 shows for any orphan.

# Backlog

- `build/wolfi-python.lock` pins each package by name and version, and apk checks every package
  against the signed `APKINDEX` (wolfi-keys). It does not record a per-`.apk` digest, so the
  pin's content is only as fixed as the index that serves it. Adding the index's `C:` checksum
  per package and architecture would pin the content itself.

## The terminal route (Task 4.4, slice S9, 2026-11-18)

Measured on the front image's Caddy (`v2.11.7`, the binary copied out of `front:lane4`) in a
throwaway `bp-lane4-probe-*` container of the `-workspace:lane4` image (`--network none`,
`--read-only`, `--user 7400:7400`), with two loopback stand-ins for the upstreams: a recorder for `bphome:8180` that answers
`/auth/check` 204 for one session cookie and 302 `/login` otherwise, and real ttyd 1.7.7
(`-i 127.0.0.1 -p 7681 -b /terminal -W -O -m 2 -w /tmp/work sh`) for `workspace:8180`. The route
measured is the committed one (`images/front/rootfs/etc/caddy/Caddyfile`, `route @terminal_ws`),
line for line, with the upstream names replaced by the stand-ins' loopback ports; `caddy validate` of the committed file says "Valid
configuration".

Caddy facts the route rests on:

- `forward_auth` works on an upgrade request: the sub-request reaches the recorder (it saw
  `Connection` and `Upgrade`), and after its 204 Caddy goes on to the 101.
- The `header` matcher takes placeholders: `not header Origin http://{http.request.hostport}`.
  Its value is compared case-sensitively; two values on one line are "malformed header
  matcher: expected field", and repeated lines for one field are OR'd.
- The `path` matcher ignores case and merges slashes. `{http.request.uri.path}` is decoded
  (`%77s` reads `ws`) and keeps `//`, `/./`, `x/../` and case. `rewrite * /terminal/ws` keeps the
  query (none can reach it: the expression refuses one).
- `header_up -Cookie` and `header_up -Authorization` remove them from the relayed upgrade (seen
  at the recorder). `header_down -Set-Cookie` does **not** remove `Set-Cookie` from a 101;
  `header -Set-Cookie` in the route does.

Answers of the route (with a session unless said):

| Request | Answer |
|---|---|
| upgrade, same origin (also Firefox's `Connection: keep-alive, Upgrade`, and `upgrade` in lower case) | 101, `Sec-WebSocket-Protocol: tty`; ttyd's title, preferences `{ }` and output frames follow; a resize to 91x27 took |
| no session | 302 `/login` |
| `Origin` foreign, `https://` of the same host, a port suffix (`:8080.evil.example`), another port, `null`, missing, upper-case host, with a path | 403 |
| no upgrade | 404 |
| HEAD or POST | 405 `Allow: GET` (POST without a session: 302) |
| `?x=1`, `/TERMINAL/WS`, `//terminal/ws`, `/terminal//ws`, `/terminal/./ws`, `/terminal/x/../ws`, `/terminal/ws/`, `/terminal/`, `/terminal/token`, `/terminal/index.html` | 404 |
| `/terminal/ws?` and `/terminal/%77s` | pass; ttyd gets `/terminal/ws` (the rewrite) |
| `/terminal` | the home app's page |
| a Host that is not the stack's | 421 |

The relayed request carried no `Cookie` and no `Authorization`, and a `Set-Cookie` the stand-in
added to its 101 did not reach the client.

**Compose and a dependency scaled to 0.** `workspace` waits for `claude-install` to complete,
and test stacks scale `claude-install` to 0. Measured with Docker Compose v5.7.0 and a throwaway
project (`bp-lane4-probe-scale0`: service `second` waits with `service_completed_successfully`
for `first`, `scale: 0`, both `network_mode: none`): `up` created and ran `second` at once and
exited 0; `down -v` left nothing.

## The Terminal page's policy (Task 4.4, slice S9, 2026-11-18)

**Since the owner's ruling W2 (2026-11-21)** the policy of `/terminal` is

    default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; frame-ancestors 'self'; base-uri 'none'; form-action 'self'

where it was `default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self';
base-uri 'none'; form-action 'self'`. `'wasm-unsafe-eval'` lets ghostty-web compile its
WebAssembly (`WebAssembly.compile`); it allows no `eval` of JavaScript, and scripts are still this
origin's files only. The WebAssembly file and the two modules come from this origin, which
`default-src 'self'` already admits for the fetch and `script-src 'self'` for the imports.
`style-src 'unsafe-inline'` is gone: ghostty-web sets no inline style the policy governs
("ghostty-web for the Terminal page"). Measured on 2026-11-22: no policy violation in test_browser.py
(Playwright Chromium, the W2 trial's run 5) or in the trial's load checks (all three Playwright
engines, run 6); real Safari and real Firefox are still to be checked by hand. The table below is
slice S9's measurement with xterm.js, kept as measured, and is what the fallback needs.

Measured in Playwright 1.64.1's headless Chromium 156 against the home app itself (FastAPI's
TestClient behind a loopback server, a signed-in session, the three xterm files of
`build/third-party.lock` in `/static/xterm/`) and a stand-in for `/terminal/ws` that speaks
ttyd's protocol: it sends a title holding `<b>`, preferences holding an `<img onerror>`, and
output with a red SGR, a 24-bit green and a `<script>` text.

| Policy | Violations | Screen |
|---|---|---|
| the app's CSP (`default-src 'self'; ...`) | 17: 10 `style-src-elem`, 7 `style-src-attr`, all from xterm.js | no colours; the text is not visible (screenshot) |
| CSP with `style-src 'self' 'unsafe-inline'` | 0 | red `rgb(204, 0, 0)`, the 24-bit green `rgb(0, 200, 0)` |

Under both, the same-origin `ws://` socket was allowed by `default-src 'self'` (no
`connect-src` needed), the title stayed text (no child element), the preferences were not
applied (no `<img>` in the page), the `<script>` text was printed, no request left the origin,
and at 400 px nothing scrolled sideways. After the stand-in closed the socket, the page showed
"The terminal is not connected." with Reconnect disabled, enabled 5 s later; a click opened one
new socket. So `/terminal`, and only it, has the second policy (`home/bphome/app.py`,
`TERMINAL_CSP`).

## Gemini review of Task 1.5 round 2 (2026-11-09): three LOW findings, fixed

The Gemini review of `68a1291..f2710ef` gave PASS_WITH_FINDINGS, with three LOW findings and no
others. Each one was checked against the code and parked here; on 2026-11-10 the owner chose to
fix all three. The findings as parked, then the fixes:

1. **`names_version()` accepts a pre-release suffix** (`build/fetch_verified.py`). The lookahead
   `(?![0-9]|\.[0-9])` rejects `1.2.30` and `1.2.3.1` but accepts `v1.2.3-rc1`, `_alpha` and
   `+build4` for a pinned `1.2.3`. It also matches the version anywhere in the URL, such as a
   release tag whose file names another version. Mitigated: every downloaded file must match the
   `URL` allowlist and its pinned sha256, so a different artifact cannot be substituted; the gap
   is in what the URL *claims*. `entry["source"]` is only checked with `startswith("https://")`
   plus `names_version`, and is never fetched.
2. **The APKINDEX is fetched twice** (`build/install_wolfi_python.sh`). `apk update` fetches
   and verifies the index that the build dates are checked against. The script then deletes it,
   and `apk add --no-cache` fetches the index again, so the install does not use the exact
   index that was date-checked. Mitigated: the signature check on both fetches, plus the
   `apk info -v` check that the installed set equals the pins.
3. **Two cooldown dates are checked only by `tests/build`, not inside `docker build`.**
   `install_wolfi_python.sh` does not check that the lock's `cutoff=` is at least 14 days old
   (`tests/build/test_wolfi_python_lock.py` does). The front Dockerfile's module check reads
   only the path and version columns of `build/caddy/modules.published`, not the publish date.
   A build run without the offline suite would not catch an uncooled date.

The review also noted that `test_real_lock_passes_the_installer` builds its fake APKINDEX from the
lock's own dates. That test proves the installer's logic, not the dates; the dates are proved
only by an image build against the live signed index.

**The fixes** (each with failing tests first, and each new check shown to be needed by removing it
and watching its test fail):
1. `names_version()` refuses a version followed by a pre-release or build tag at *any* place it
   appears (`-rc1`, `.rc.1`, `_alpha`, `.beta2`, `~pre1`, `-dev`, `-canary.4`, `-next.1`,
   `-unstable`, `b1`, `-a1`, `+build4`, any case), and every dotted number in the URL's last two
   path segments must be the version, so `v1.2.3/t-1.2.4.tar.gz` is refused. Architecture words
   (`-amd64`, `_arm64`, `.darwin`) still pass. This fails closed: a future archive whose name
   carries an OS or libc version (`-ubuntu-22.04`) is refused until the rule is widened for it.
2. `install_wolfi_python.sh` keeps a byte copy of the checked index, runs `apk add
   --cache-max-age 525600` (apk-tools 2.14.10 then uses its cache; `--no-cache` fetches a new
   index, which a probe showed as a `fetch …/APKINDEX.tar.gz` line), and fails if the index
   files changed during the install.
3. The cooldown runs in the build: `install_wolfi_python.sh` (cutoff 14 days before the build,
   and every cooled and `rebuild_of` build 14 days old by its `t:`); `fetch_verified.py`, for
   `build/third-party.lock` (dates well formed, published not after pinned, pinned not in the
   future, and a `cooled` entry published 14 full days before it was pinned, which with dates
   only means 15 dates), the same gap; and `build/check_go_published.py` for Caddy's modules,
   against the proxy's own `.info` (its `dep` and `=>` lines must be in `go version -m`'s exact
   tab format, or the build fails).

The Gemini review of the fixes (`72fa775..928a244`) gave PASS_WITH_FINDINGS (three LOW: the
pre-release words above, the date-only cooldown of `third-party.lock`, space-separated build-info
lines). Two targeted re-reviews of the remediation followed; the second gave PASS with no findings.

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

## markdown-for-agents' release image (G6, 2026-12-21)

The stack runs `ghcr.io/bulletproofsoftwareai/bulletproof-markdown-for-agents:1.2.1`, pinned by
digest in `compose.yaml` (an OCI index for linux/amd64 and linux/arm64), as it is released: the
lock's `browser` role, with no image built here. Checked against that digest;
`test_markdown_for_agents_runs_hardened_with_the_envelope_on` keeps the facts pinned on the stack.

| # | Fact | Command | Result |
|---|---|---|---|
| 12 | it runs as its own user, 1002:1002, and its Python is `/opt/venv/bin/python` (the health check uses that Python's standard library, as the stack's own checks do, rather than the image's curl) | `docker run --rm --entrypoint sh IMAGE -c 'id; grep ^mfa: /etc/passwd /etc/group; ls -l /opt/venv/bin/python'` | `uid=1002(mfa) gid=1002(mfa)`, `mfa:x:1002:1002::/home/mfa:/bin/bash`. **True.** |
| 13 | with the stack's settings it starts on a read-only root with no capability and a tmpfs `/tmp` owned by 1002, and `/health` reports the envelope on and no trusted host | `docker run --read-only --cap-drop ALL --security-opt no-new-privileges:true --user 1002:1002 --tmpfs /tmp -e INJECTION_ENVELOPE=on -e INJECTION_TRUSTED_HOSTS= -e DOC_CONVERSION=off -e PLAYWRIGHT_ENABLED=false IMAGE`, then `GET /health` on :8090 | 200, `"status": "ok"`, `"envelope": "on"`, `"trusted_hosts": []`, `"documents": "off"`, `"playwright": "disabled"`. **True.** |
| 14 | the compose health check fails on a converter that reports the envelope off (or injection detection off, a trusted host, or a status other than ok) | the health check's command in that container, then again with `INJECTION_ENVELOPE=off` | exit 0 `markdown-for-agents: ok: envelope on, no trusted host`; with the envelope off, exit 1 `markdown-for-agents: not ok, or detection or the envelope off, or a trusted host`. **True.** |

## Probe-only credentials (Task 1.7, 2026-11-14)

Plan Revision 6, call 1. Each fact was checked against the same pinned images, first by hand
(`docker run --rm` of a single store on the default bridge with dummy passwords), then on the stack
(compose up) by `test_probe_credentials_are_least_privilege`, which keeps it pinned.

| # | Fact | Command | Result |
|---|---|---|---|
| 9 | qdrant `jwt_rbac: true` honours a token signed with the API key and scoped to one collection, read only | `docker run --rm --entrypoint /bin/sh IMAGE -c` with `jwt_rbac: true` in the config, then requests over `/dev/tcp` | Scoped token: `GET /collections` 200 (only the collections it may read, `[]` while none exists); `GET /collections/bp_health` 404 absent, 200 present; another collection 403 "Access to collection … is required"; points write 403 "Write access … is required"; create, delete and `/cluster` 403 "Global access is required"; `/telemetry` 200 without the other collection. A wrong signature 403 `InvalidSignature`, an `exp` in the past `ExpiredSignature`. The API key keeps full access. **True.** |
| 10 | valkey accepts an ACL user that may only PING, next to `requirepass` | `docker run --rm --entrypoint /bin/sh IMAGE -c` with `user health on >PW resetkeys resetchannels -@all +ping` in the config | `PING` PONG; `GET`, `CONFIG GET`, `ACL WHOAMI`, `INFO` NOPERM; a wrong password WRONGPASS; the default user still answers with `requirepass`. **True.** |
| 11 | the postgres entrypoint runs an initdb step from a tmpfs as 999, and the role it creates can log in and do nothing else | `docker run --rm --entrypoint /bin/sh IMAGE -c` with tmpfs `/docker-entrypoint-initdb.d` (999, 0700), then `psql -h 127.0.0.1 -U bp_health` | "CREATE ROLE", "PostgreSQL init process complete"; `SELECT 1` 1; `CREATE TABLE` "permission denied for schema public"; `pg_authid` "permission denied"; a wrong password "password authentication failed". A `.sh` step is *sourced* by the entrypoint, so the stack uses a `.sql` step. **True.** |

The pg8000 closure the home app will use to probe Postgres (Revision 6, call 1) passes the cooldown
as of 2026-11-14 (cutoff 2026-10-31): `uv pip compile --python-version 3.14` resolves `pg8000==1.31.6`
to asn1crypto 1.5.1, pg8000 1.31.6, python-dateutil 3.0.0, scramp 1.5.0, six 1.17.0 and tzdata
2026.6 on both architectures, and `build/lock_pypi.py --cutoff 2026-10-31` locks all six (exit 0;
newest upload tzdata 2026-10-28). It is locked in the task that adds the home app.

## The gate (Task 3.1, 2026-11-17)

Milestone 3 spec 2.2 and its facts F1, F2, F3 and F5. Caddy v2.11.7 (the `-front` image), Docker
29.9.3, each in one throwaway container with no network (`docker run --rm --network none
--read-only`): Caddy on a candidate Caddyfile with a recording upstream on loopback, raw HTTP
requests so the path and Host arrive as written. The container tests named keep each fact pinned
on the stack (`tests/container/test_gate.py`, `test_first_start.py`).

| # | Fact | Command | Result |
|---|---|---|---|
| G1 | verified: `forward_auth` sends the client's `Cookie`; its sub-request is always a GET and carries `X-Forwarded-Uri`, `X-Forwarded-Method` and the original query string; a non-2xx answer reaches the client with its `Location` unchanged | GET, HEAD and POST for `/system`, with and without a cookie, against an upstream that answers `/auth/check` with 204 or 302 | With 204 the request goes on to its route. With 302 the client gets `302` and the upstream's `Location`; the upstream saw only `GET /auth/check` (a POST included). So the home app must not decide from `X-Forwarded-*`: a client can send its own. Pinned by `test_all_paths_redirect_to_setup_before_complete`. |
| G2 | verified: `request_header -X-Bp-*` removes a client's copies before `header_up X-Bp-Client-Ip {remote_host}` sets the header | a request carrying `X-Bp-Client-Ip: 9.9.9.9` and `X-Bp-Other: forged` | The upstream saw `X-Bp-Client-Ip` once, the peer address, and no `X-Bp-Other`, on relayed requests and on the `forward_auth` question (`header_up` is accepted inside `forward_auth`: the image build's `caddy validate` passes). |
| G3 | verified: Caddy's `path` matcher ignores case and merges slashes | `/SETUP`, `/Static/x.css`, `//system`, `/%2Fsystem`, `/static/../system`, `/setup/../system` | `/SETUP` and `/Static/x.css` match an open-path matcher and reach the upstream in their own spelling; `//system` matches `/system` (which spelling Caddy relays was not observed: the recording upstream, Python's `http.server`, merges a doubled leading slash itself); `/%2Fsystem` and `/static/../system` match no open path. So the exemptions Caddy grants are not exact, and the home app applies the gate itself on the exact path (`home/bphome/gate.py`). Pinned by `test_home_enforces_the_gate_without_caddy`. |
| G4 | verified: `@badhost not host localhost 127.0.0.1 ::1 front` with `respond @badhost 421` | Host `localhost:8080`, `127.0.0.1:8080`, `[::1]:8080`, `front:8080`, `LOCALHOST:8080`; then `127.0.0.1.:8080`, `localhost.:8080`, `rebind.example`, `localhost.evil.example`, and HTTP/1.0 with no Host | The first five pass, in any case and with any port. The others, a trailing dot and a missing Host included, get `421 misdirected request`. Pinned by `test_unknown_host_refused`. |
| G5 | verified: `request_body { max_size 8KB }` answers 413, after relaying part of the body | POST with a 9 KiB and a 7 KiB body | 9 KiB: `413`, and the upstream had already received the request with about 8000 bytes. 7 KiB: relayed whole. An upstream must not act on a body it did not read to the end (this matters once the home app takes POST, Task 3.2). The shipped Caddyfile sets this limit inside `handle @forms` only (`/setup`, `/login`, `/logout`); the service API routes have no limit at the front door, as before Milestone 3 (`test_the_body_limit_covers_the_form_paths_only`, `test_api_bodies_have_no_front_door_limit`). The measurement was taken with the statement at the top of the `route` block. |
| G6 | verified: a fresh volume mounted read-only at a path that holds a directory in the image gets that directory | `docker run --rm --network none --read-only --mount type=volume,target=/mnt/volumes/state,readonly --entrypoint /bin/sh <init image> -c 'stat -c "%n %u %g %a" /mnt/volumes/state /mnt/volumes/state/firststart; grep " /mnt/volumes/state " /proc/self/mountinfo; touch /mnt/volumes/state/x'` on the image built from this tree | `/mnt/volumes/state 7000 7000 700`, `/mnt/volumes/state/firststart 7000 7000 755`, the mount is a Docker volume, `ro`, and `touch` fails with "Read-only file system". So init's first mount of an empty `state` volume leaves the marker directory in it, and `bphome`'s read-only subpath mount (R8-9) works before first start has ever run. Pinned by `test_home_starts_before_first_start_completes`. |
| G7 | verified: the shipped Caddyfile, statement by statement | the built `-front` image's own `/etc/caddy/Caddyfile` with the three upstream names replaced by loopback ports and a fake home app that answers `/auth/check` and `/auth/ready` as before and after setup; 37 requests in each state | Before setup: `/`, `/system`, unknown paths, `//system`, `/SYSTEM`, `/%2Fsystem`, `/static/../system`, `/healthz/home` and the rest of `/api/a2a-gateway/` get `302 /setup`; `/api/event-router/*` and the keyed a2a routes get `503 setup is not complete` with nothing relayed, with or without a key; `/setup`, `/healthz`, `/static/*` are relayed (405 for a write method, from Caddy); `/auth/*` is 404 in every spelling; `/healthz/front` is Caddy's own 200; a foreign Host is 421 on every path. After setup: the pages are relayed, the API routes reach their gateway with the prefix stripped (401 without `X-API-Key`), unknown paths are 404. The forged `X-Bp-*` headers never reach an upstream. |

G1 to G5 were measured before the Caddyfile was written, on a candidate; G7 repeats them on the
file as shipped.

Not measured: since the review of Milestone 3 (its finding 1) the two relays to a service's own
gateway (`event-router:8180`, `a2a-gateway:8180`) carry `header_up -Cookie`, so that neither
service is sent `bp_session` or `bp_csrf`. G7 was measured before that line existed. It is pinned
offline only (`tests/unit/test_front_routes.py::test_no_service_is_sent_the_browser_s_cookie`);
no container test observes the headers an upstream receives, and the image build's
`caddy validate` has not been run on the changed file.
