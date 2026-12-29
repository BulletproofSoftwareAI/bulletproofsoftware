# Releasing

For the owner. A release is cut from his Mac with one script, `build/release.sh` (his ruling of
2026-11-18: "Build and publish from Mac"). The script does every step of docs/plan.md Tasks 9.1
and 9.2 in order, stops at the first check that fails, and **publishes nothing unless it is told
twice**. `.github/workflows/release.yml` calls the same script and cannot publish.

Release one, v1.0.0, was cut with this script and published on 2026-11-28 (tag `v1.0.0`, commit
`b3fc93e`). Its five images on ghcr.io are public and signed with the key-pair choice below, and the
release carries `cosign.pub`. "Not yet proven", at the end, was written before that run and has
not been updated from it.

## The two commands

First the dry run. It builds, checks everything and prints what it would publish:

```sh
sh build/release.sh --version 1.0.0 --patterns /path/outside/the/repo/patterns all
```

It ends with these lines and exit status 0, and has pushed nothing:

```
==> Publish plan for v1.0.0 (commit <40 hex>)
    would push ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-init:1.0.0  sha256:<64 hex>  (linux/amd64 linux/arm64)
    ... one "would push" line and one "would sign" line per image: init, python-services, node-services, workspace, front
    would create the DRAFT release v1.0.0 on BulletproofSoftwareAI/bulletproofsoftware at <commit>, with the files in <repo>/.build/release/1.0.0/release
==> Dry run: nothing was pushed, signed or uploaded.
    To publish, run this again with: --publish --confirm-publish v1.0.0
```

Then, to publish what the dry run checked, the `publish` step alone with both the flag and the
confirmation that names the version (the build and the checks are not repeated; the step refuses
unless every one of them passed for this commit and these images):

```sh
sh build/release.sh --version 1.0.0 --publish --confirm-publish v1.0.0 publish
```

It ends with:

```
==> Published: the images are pushed and signed, and a DRAFT release v1.0.0 is waiting.
    Open it on GitHub and press 'Publish release'; that creates the tag v1.0.0.
```

`--publish` without `--confirm-publish`, or the other way round, is a dry run. A confirmation
that is not exactly `v<version>` stops the script before it runs anything (exit status 2).

## What you see, step by step

Each step prints one `==>` line, then indented detail. A failure is one line on standard error
starting `release.sh:` and a non-zero exit status; the steps after it do not run.

| Step | The line it prints | What it does | Blocks |
|---|---|---|---|
| preflight | `==> Preflight for v1.0.0 at commit ...` | Clean working tree; HEAD is a commit of `origin/main`; the version is `X.Y.Z`; no tag `v1.0.0` on another commit; `CHANGELOG.md` has one section for the version, with a real date (`## 1.0.0 - YYYY-MM-DD`) and text in it (a comment alone does not count, and a code block or a comment must end), when the manifest step is in the run; every tool at its minimum version; Docker uses the containerd image store. | yes |
| components | `==> Staging the component sources at their components.lock commits` | `build/stage_component.py` for each component that is built from source. | yes |
| build | `==> Building the role images for linux/amd64 linux/arm64 (nothing is pushed)` | One `docker buildx bake` over `compose.yaml`: init, python-services, node-services, workspace, front (the roles of `build/check_images_lock.py`, each built by the one compose service whose build context is `images/<role>`), both platforms, loaded into the local image store, with no provenance or SBOM attestation (`--provenance=false --sbom=false`), so the pushed index holds only the image manifests the scans read. Prints each image's digest. | yes |
| export | `==> Exporting each image's filesystem, per platform` | Ten filesystems under `.build/release/<version>/rootfs/`. | yes |
| risk | `==> image-risk: no fixable HIGH or CRITICAL (trivy)` | `trivy rootfs --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed` on each; also fails when trivy detected no operating system. | yes |
| gitleaks | `==> gitleaks over each exported filesystem` | `gitleaks dir --redact` on each. A finding passes only when `build/gitleaks-allow.lock` names it by role, rule, path and line and the file still has the pinned SHA-256; an entry that matched nothing stops the run too. | yes |
| placeholders | `==> Placeholder scan: no placeholders.txt value outside that file` | Every value of `images/init/rootfs/opt/bp/etc/placeholders.txt`, several greps at once; the list's own installed copy is allowed only when it is byte-for-byte the list. A hit passes only when `build/placeholder-allow.lock` names it by role, platform (or any), mode, the exact patterns it matched and path, the file still has the pinned SHA-256 (a `.pyc` without its source-mtime field) and the list and the pattern files built from it are the ones the lock was read against (checked before any scan); an entry that matched nothing stops the run too. A grep stopped by a signal is named. The lock was read with the Mac's BSD grep; any bump of a pinned package or binary it names stops the run until those hits are read again. | yes |
| personal | `==> Personal-data scan (patterns from outside this repository)` | Your patterns against file contents and path names. Prints counts only, never a pattern or a match. | yes |
| sbom | `==> SBOM per image and platform (syft, SPDX)` | Ten SPDX files, each named `bulletproofsoftware-<role>` with paths relative to the image (`--source-name`, `--base-path`), never after the folder it was scanned in; fails on one with no package, and on one that leaves out an npm package that is in the image. | yes |
| licences | `==> Licence inventory from the SBOMs` | Writes `licences.md`; the first table is everything not known to be permissive, for you to read. It lists, it does not judge: a non-permissive licence does not stop the run. | on an empty SBOM |
| tests | `==> Container suite and smoke test, on this release's images` | `tests/container` (all but the `signin` tests, which docs/release-checklist.md row 4.1 covers by hand) on this machine's architecture, then the smoke test (start, setup, lights green) on the other architecture under emulation. Before either runs, each vendor image of `compose.yaml` (pgvector, qdrant, valkey, bulletproof-markdown-for-agents, each pinned by digest) is fetched for both architectures: the tests do not pull the stack's images, and an image held for one architecture does not run as the other. Two tests pull what they set up beside the stack themselves, so they need the network: `tests/container/test_codehardener.py` (Code Hardener's images, about 12 GB the first time) and `tests/container/test_agentxdr_containment.py` (AgentXDR's and the authorization broker's). The Playwright image of `tests/container/test_browser.py` is fetched by neither: pull it once by the digest named there before the first release from a machine (the Release workflow does it in a step of its own). | yes |
| guard | `==> Release guard: the login tests exist, ran and passed` | `test_login_requires_totp` and `test_all_paths_redirect_to_setup_before_complete` exist, ran in that suite and passed (plan Revision 4). | yes |
| manifest | `==> Release files: images.lock, compose.yaml and its checksum, SBOMs, notes` | Writes `.build/release/<version>/release/`: `images.lock` (digests only, checked by `build/check_images_lock.py`), `compose.yaml`, `compose.yaml.sha256`, the SBOMs, `licences.md`, `notes.md` (the release page: the version's section of `CHANGELOG.md` as "What changed", then the install steps), `SHA256SUMS`. Then it reads every one of those files and stops if one holds a path of this machine (the checkout, the work folder, your home folder) or a match of your personal-data patterns; it prints only the file's name. | yes |
| publish | `==> Publish plan ...` or `==> Publishing v1.0.0 ...` | Last. Dry run by default. With both switches: stop if GitHub already has a release `v1.0.0` (a draft an earlier run left half-made included; delete it there first), then push the five images by version tag, read each digest back from the registry and compare it with `images.lock`, sign each image by digest, verify each signature, create a **draft** GitHub release with the release files. | yes |

Any step can be run alone by name, for example `sh build/release.sh --version 1.0.0 --patterns
<file> placeholders`. Running a step alone never weakens the publish step: each check that passes
leaves a record bound to the commit, the version and the digests of the images just built, a new
build voids all of them, and `publish` refuses unless every record is present and the release
files are unchanged since the manifest step: the manifest record holds the checksum of
`SHA256SUMS`, `SHA256SUMS` must still list exactly the files in the folder with their checksums,
`compose.yaml` must be the commit's own, and only the files `SHA256SUMS` lists are uploaded.
Before the tests and before the push every tag `<image>:<version>` is pointed back at the
checked image by its digest, and each push checks its tag again just before it starts.

**Run one release at a time**, and build nothing of the same version while it runs. Between
that last check and the push itself another build of the same version can still move a tag, and
then an unchecked image goes to ghcr.io under the version tag. The registry check after the
pushes catches it and stops before anything is signed, but the tag is already on ghcr.io: the
script says which tags it pushed, and they must be deleted ("If a run fails after it pushed",
below). Pushing under a tag only the run uses and then making the version tag from the checked
digest (`docker buildx imagetools create`) would close this; the first release does not do it
(SECURITY.md, "Known limitations").

**The work folder is trusted because only you can change it.** The build record and the pass
records under `.build/release/<version>/` (or `--work`) are plain checksums: whoever can write
there could point the record at another image in the local store and recompute every pass, and
the publish step would then push and sign that image. So the script refuses, before any step,
a work folder that is a link or is reached through one (its `pwd -P` path must be the path you
gave), that has a folder above it others can write without the sticky bit (there another user
could rename it away and put their own in its place; a sticky folder such as Linux's `/tmp`
is accepted, but on macOS `/tmp` is a link to `/private/tmp`, so name `/private/tmp`), or that, with its folders and files two levels down, belongs to another user, gives
write permission to the group or to others, or carries an access control list. The folders it
makes itself are private. Your user account, and anything running as you, are trusted.

On a Mac the full suite runs natively on arm64 and only the smoke test runs on amd64, emulated.
The plan asks for the full suite on amd64 (Task 9.1); that is not met from this machine and
`notes.md` says which ran where. On an amd64 runner the same script does what the plan says.

## Before the first release

You set these up yourself. The script reads what is there and stops with one sentence when
something is missing; it never creates or asks for any of it.

1. **Tools**, at or above: Docker 29.0.0 with buildx 0.38.1, trivy 0.69.1, gitleaks 8.30.1,
   syft 1.0.0, cosign 2.0.0, gh 2.103.3, Python 3.11. On 2026-11-18 this Mac had no syft and no
   cosign; preflight says so by name.
2. **Docker's image store**: Docker Desktop, Settings, General, "Use containerd for pulling and
   storing images" switched on. A two-platform image cannot be kept without it.
3. **A registry login.** Create a classic GitHub key (GitHub, Settings, Developer settings,
   Personal access tokens, Tokens (classic)) with the `write:packages` scope, then run
   `docker login ghcr.io` yourself and paste the key when it asks for the password. GitHub's
   container registry accepts only classic keys; a fine-grained key does not work. The script
   checks only that Docker's config names a stored login for ghcr.io, never its content.
4. **A GitHub CLI login**: `gh auth login`, for the draft release.
5. **The component repos.** They are public since 2026-11-28, so the build reads them with no
   key, as a development build does (`BP_GIT_TOKEN` stays optional).
6. **The personal-data patterns**, in a file outside this repository: one extended regular
   expression per line, blank lines and `#` lines ignored. Pass it with `--patterns FILE` or name
   it in the environment variable BP_SCRUB_PATTERNS. There is no default path, and a file inside
   the repository is refused. It must be private (`chmod 600`; its group may read it, no one else
   may read it, only you may change it, and it has no access control list) and named by its real
   path (no link, no `.` or `..` folder in it); the
   same holds for the signing key files of the key-pair choice below. A relative path, for these
   files and for `--work`, is read from the folder you start the script in, and a leading `./` is
   dropped first.
7. **A Python with the test requirements** for the container suite. If `python3` is not that
   Python, name it in BP_RELEASE_PYTHON.
8. **The signing choice**, next section.

## Signing: owner decides

The plan says "cosign signing" and not how. Until you choose, the publish step stops, before the
first push, with: `release.sh: Signing is not configured: ...`. Both choices sign each image by
digest and verify the signature before the release is drafted.

- **Key pair.** You create the pair once with cosign and keep the private key and its password.
  Set BP_COSIGN_MODE to `key`, BP_COSIGN_KEY to the private key's file (or a key-service
  address such as `awskms://...`), and BP_COSIGN_PUBLIC_KEY to the public key's file. cosign asks
  for the key's password on the terminal. The public key is attached to the release as
  `cosign.pub`, and a user verifies with `cosign verify --key cosign.pub <image>@<digest>`.
  For: no outside service decides who you are. Against: a key to keep safe and, one day, replace.
  With a key service, its access must come from that service's own configuration files: the
  script removes credential variables from the environment, the service's included.
- **Keyless.** No key to keep: cosign opens a browser, you sign in, and a short-lived certificate
  signs the image. Set BP_COSIGN_MODE to `keyless`, BP_COSIGN_IDENTITY to the identity the
  certificate will carry and BP_COSIGN_ISSUER to its issuer. A user verifies with
  `cosign verify --certificate-identity <identity> --certificate-oidc-issuer <issuer>
  <image>@<digest>`. For: nothing to store or lose. Against: **your identity is published.**
  The certificate carries the identity you signed in with (your e-mail address, for a personal
  sign-in), and both the certificate and the signing event go to public, permanent logs
  (Sigstore's Rekor transparency log and Fulcio's certificate log) that anyone can search.
  The repository is public since 2026-11-28, so a name in that entry reveals nothing more.

With either choice cosign writes to the public transparency log by default; the script passes no
option that changes that.

## After the script

1. Do not press "Publish release" yet if `notes.md` says the container suite ran on arm64 only.
   From this Mac, amd64, the platform of most servers, got only the emulated smoke test; run the
   `tests/container` suite (all but the `signin` tests) once on an amd64 machine against the images just pushed, named
   by their digests, first.

   The workflow `amd64 suite` (`.github/workflows/amd64-suite.yml`) does this on a
   GitHub-hosted amd64 runner. It needs no secret: the component repos and the ghcr.io images
   are public, so it clones and pulls anonymously. Two repository secrets are used when they
   are set: BP_COMPONENT_READ_TOKEN (the component read token `measure.yml` uses) and
   BP_PACKAGES_READ_TOKEN, a key of `bulletproofsoftware-ai` with only `read:packages`. Start it
   from the command line with the draft's `images.lock` (the Actions page's input box keeps one
   line only):

   ```sh
   gh workflow run amd64-suite.yml --repo BulletproofSoftwareAI/bulletproofsoftware \
     -f images=release -f images_lock="$(cat images.lock)"
   ```

   It takes the version and the commit from the lock's first line, checks that the commit is on
   main and that the lock names every image by digest, stages the components (one test builds
   each role with them, for arm64 too), and then runs the commands below, natively. Only then
   does it register the arm64 emulator and run that one build test, so qemu cannot hide an
   image or a binary that is not amd64. Its
   summary shows the suite's last line. With `-f images=build` instead (and no lock) it builds
   the images on the runner from main and runs the same suite, which finds amd64-only failures
   before anything is pushed.

   By hand, on a machine of your own (Linux amd64 with Docker and Compose, the test
   requirements installed; the images are public, so no `docker login` is needed),
   in a checkout of the release's commit (the `Commit:` line of `notes.md`), with the draft's
   `images.lock` copied into the checkout's top folder:

   ```sh
   set -a; . ./images.lock; set +a
   export BP_BUSYBOX_IMAGE="$BP_INIT_IMAGE"
   export BP_VERSION=<version>
   docker compose --env-file images.lock pull
   python -m pytest -q -m "container and not signin" tests/container -p no:cacheprovider
   ```

   The first line exports the five image variables, each `ghcr.io/...@sha256:<digest>`, which
   the container tests use instead of the `:dev` images. The second names the release's init
   image for the BusyBox scripts test, which otherwise looks for the `:dev` init image and fails
   on a machine that has none. The third names the release's version: replace `<version>` with
   the version you are checking, without the `v` (for example `1.0.0`): the upgrade tests compare the data's recorded version with it,
   and without it they expect `dev.env`'s `0.0.0-dev`. The fourth fetches the images and the
   stores. The `signin` tests are left out, as in the script's own run: they need Claude Code
   signed in inside the test stack, which no automated run has, and
   `docs/release-checklist.md` row 4.1 covers them by hand. Read the run's last
   line: it must say how many passed and have no `failed` and no `error` in it. Its other words
   change with what ran (`skipped`, `warnings` and the time may or may not be there), so look for
   those two words rather than for a set form. On arm64 the suite took about 1 h 17 min; on amd64
   its time is not measured. With any `failed` or `error`, do not publish: follow "If a run fails
   after it pushed". None of this has been run yet against pushed images.
2. Open the draft release on GitHub, read `notes.md` and `licences.md`, press "Publish release".
   That creates the tag `v<version>`; the script never creates or pushes a tag.
3. On GitHub, Packages: confirm each of the five packages is public. They are public since
   v1.0.0 (2026-11-28); GitHub makes a package private on its first publish, so a new package
   must be made public by hand.
4. Task 9.1's check, by hand, once: `docker pull` with no login for ghcr.io (after
   `docker logout ghcr.io`, or with `DOCKER_CONFIG` naming an empty folder).

## If a run fails after it pushed

The script stops at the first problem. Before the first push nothing has left this Mac: fix the
cause and run it again. After a push, every stop (a later push, the registry check, a
signature, its verification, the draft) ends with one line naming every tag it pushed
(`already pushed: ghcr.io/...-init:1.0.0 ...`), every image it signed (`Already signed: ...`),
and whether a draft release may exist. Those must go before the next attempt, because the next
run would push the same version again over them, and a user could pull them meanwhile.

- **Delete each pushed tag.** The images go to `ghcr.io/bulletproofsoftware-ai/`, the
  namespace of the GitHub **user** account `bulletproofsoftware-ai` (not of the organisation
  `BulletproofSoftwareAI`, which holds the repository; which of the two should own the packages
  is yours to decide, and changing it changes `REGISTRY` in `build/release.sh` and every image
  name). So the packages are on that user's page, `github.com/bulletproofsoftware-ai?tab=packages`:
  signed in as that user, open the package (for example `bulletproofsoftware-init`), find the
  version tagged `1.0.0` and delete that version.
  The same with the GitHub CLI, signed in as that user with a key that has the `read:packages`
  and `delete:packages` scopes: list the versions with
  `gh api --paginate /user/packages/container/bulletproofsoftware-init/versions`, take the `id` of
  the one whose `metadata.container.tags` holds `1.0.0`, and send a DELETE request for
  `/user/packages/container/bulletproofsoftware-init/versions/<id>` with `gh api --method`.
  (From another account, the paths are `/users/bulletproofsoftware-ai/packages/container/bulletproofsoftware-<role>/versions`
  and `/users/bulletproofsoftware-ai/packages/container/bulletproofsoftware-<role>/versions/<id>`, and that account
  needs admin rights on the package.) These four endpoints and the two scopes are as GitHub's
  REST reference for packages states them (read 2026-11-18); neither way has been tried yet,
  and the menu names on GitHub's page are not checked. Deleting the tagged version leaves the
  per-platform manifests behind as untagged versions; they can be deleted the same way or left.
- **When the run got further**, as far as the signatures or the draft, or when the amd64 run
  above failed after it: also
  - delete the **draft release** on GitHub (Releases, the draft `v1.0.0`, its delete button);
    it has made no tag, so no git tag needs deleting;
  - delete the **signatures**: cosign stores each one in the same package, as a version tagged
    `sha256-<digest>.sig`; delete those versions the same way as the image versions. Their
    entries in Sigstore's public Rekor log cannot be deleted; they only say that this digest was
    signed, and with the image gone they point at nothing. With keyless signing your identity
    stays in that log ("Signing", above).
- Then fix the cause and run the script again from the dry run. The same version number can be
  used again once the draft and every tag of it are gone, since nothing was public; if a user
  may have pulled one of the pushed tags meanwhile, take the next version instead.

## What the script never does

- It never publishes without both `--publish` and `--confirm-publish v<version>`.
- It never creates a key, never runs a login command, never creates or pushes a tag, and never
  pushes a `latest` tag.
- It never prints a credential. Credentials found in its environment are removed before the
  first tool starts; three are handed on, each to one tool: BP_GIT_TOKEN to the component fetch,
  the cosign password variable to `cosign sign`, GH_TOKEN to `gh`.
- It never lets the environment send `gh` to another server: GH_HOST is removed, and the login
  check and the release lookup name `--hostname github.com`.
- It never prints a personal-data pattern or the text it matched.
- It never lets the environment, the checkout or an image configure a scanner: every
  `TRIVY_*`, `GITLEAKS_*` and `SYFT_*` variable is removed; trivy, gitleaks and syft run in an
  empty folder with an empty ignore file (trivy), no `gitleaks:allow` comments honoured and no
  ignore file (gitleaks), an empty home folder and no update check (syft); an image that holds a
  `.gitleaks.toml` or a `.gitleaksignore` at its root (a file or a link) stops the run.
- It never writes into the tracked tree: everything goes under `.build/release/<version>/`.

## Decided by the builder, owner to confirm

The plan is silent or contradicts itself on these; each choice is the one that publishes least.

1. **Image names**: one image per role, `bulletproofsoftware-<role>` (Revision 2 and
   `build/check_images_lock.py`), not Task 9.1's single `bulletproofsoftware` image.
2. **No `:latest`.** Task 9.1 names it; the design says an install never follows a tag. Only the
   version tag is pushed, and installs use the digests in `images.lock`.
3. **A draft release, not a tag.** The script stops at a draft; publishing it, which creates the
   tag, stays your act.
4. **`release.yml` verifies, it does not publish.** It fires on a tag `v*` as Task 9.1 says, so
   it runs after you publish a draft; it has no way to push. It runs GitHub-hosted (free for
   this public repository), installs trivy, gitleaks, syft and cosign at exact versions checked
   by SHA-256, and registers the arm64 emulator from a pinned image. To re-check a tag with the
   workflow as it is now (a re-run of a tag's run uses that tag's own workflow file), start it
   by hand: `gh workflow run release.yml --repo BulletproofSoftwareAI/bulletproofsoftware -f
   ref=v1.0.0`; `ref` must be a tag `vX.Y.Z` whose commit is on main.
5. **No personal-data patterns on GitHub**: by the owner's ruling of 2026-11-28 ("Keep it off
   GitHub", kept on 2026-12-18) the patterns stay on his Mac, so `release.yml` runs every step
   but `personal`, `manifest` (its release files are scanned with the patterns) and `publish`.
   Those three run on the Mac, where `publish` refuses to run until `personal` has passed.
6. **Placeholder matching**: a value of 12 characters or more is searched for anywhere. The
   short generic ones (`admin`, `password`, `memory`, `changeme`) count where they stand as a
   value: a whole line, indented or not; the value of a key that looks like a secret
   (containing pass, pw, secret, token, key, auth or cred, in any case), quoted, or unquoted
   and followed by a space, `;`, `#`, `&` or the end of the line; the whole text of an XML
   element with such a name; the password of a URL (`://user:VALUE@`); the last field of a line
   with four or more colons (a `.pgpass` line); the word after `Bearer` or `Basic` (in that case) as the scheme of an `Authorization` header; the word after `requirepass`,
   `SECRET_KEY` or a `--flag` with a secret-like name, separated by spaces; and the
   word after one of the whole words `password`, `passwd`, `pass`, `pwd`, `secret`, `token`,
   `auth`, `masterauth` or `requirepass` (any case), separated by spaces.
   That catches `{"password": "changeme",`, `{"pw":"admin"}`, `pass: changeme  # default`,
   `<password>changeme</password>`, `--password=admin --x`, `--password changeme`,
   `postgresql://bp:changeme@db:5432/bp`, `db:5432:*:bp:changeme`, `requirepass changeme`,
   `Authorization: Bearer memory`, an indented `  changeme`, SQL's
   `ALTER ROLE bp PASSWORD 'changeme'`, the `.netrc` form `password changeme` and valkey's
   `masterauth changeme`. The space-separated form needs one of those whole words, not any
   secret-like stem, because init's own secrets table has the line `valkey password`. They do not count as any quoted
   word, or after any `=` or `:`: this repo's own home app, which ships in an image, holds
   `type="password"`, `ACCOUNT = "admin"` and `password=password` (a variable), and those
   rules would stop every release. A test runs the scan over the repo's own `home/` and
   `images/` and must find nothing.
   **Still not caught**, by that choice: a short placeholder as the value of a key that does
   not look like a secret (`x = changeme`, `user: admin`, `DB_USER=admin`, `mode = admin`);
   inside a JSON or YAML list (`["changeme"]`, `- changeme`); as a positional argument
   (`createuser bp changeme`); after a header or keyword not named above (`X-Api-Key: memory`
   is caught by its key, `Digest changeme` is not); after a space-separated key that is not one
   of the whole words above (`api_key changeme`, `credential admin`); and any placeholder,
   long or short, in a binary file (one with a NUL byte), which the scan skips (`grep -I`, the
   owner's ruling of 2026-11-28: GNU grep reads a NUL byte as a line end and matched strings
   inside libc.so.6 and other binaries that the Mac's grep did not). The long placeholders are
   caught anywhere else.
7. **image-risk scans the exported filesystem** (`trivy rootfs`), not `trivy image`, so each
   platform is scanned for certain and the scan needs no daemon.
8. **The licence inventory lists, it does not block.**
9. **No automatic patch release.** Task 8.3's weekly rebuild is not built: the plan gives three
   different triggers for it, nothing may release before your first release, and no runner can
   build images today.
10. **No component bot pull request.** It needs a workflow in each component repo.
11. **No release-checklist gate** (Task 9.1's last bullet): it depends on Revision 9's open
    call 2, which is not decided.
12. **No Dependabot file** (Revision 2's "dependency bots"): adding one starts pull requests on
    merge, so it is left for you to ask for.
13. **Versions are `X.Y.Z` only**; no pre-release suffix.

## Known limits

Found by the first independent review (2026-11-18) and left as they are; each is a gap, not a
way to publish by accident.

- **What the scans read.** Every scan reads the regular files of `docker export` and, for
  personal data, the path names. The image configuration (environment, labels, build history)
  and where a symbolic link points are not scanned for placeholders, personal data or secrets.
- **The credential strip is a list.** Variables whose names contain TOKEN, PASSWORD, SECRET,
  CREDENTIAL, PRIVATE_KEY, API_KEY or AUTH_CONFIG are removed; others still reach docker,
  trivy, syft and pytest, for example `GIT_CONFIG_VALUE_<n>` (which can carry an
  authorization header), names ending in `_PAT` or `_PASS`, and URLs with a user and password
  in them. Start the script from a shell that holds no such variable.
- **Repository secrets reach any tag.** In `release.yml` both secrets are repository-wide:
  anyone with write access can push a tag `v*` on a commit whose `release.yml` was edited, and
  that run can read them (the file as written cannot publish). Recommended for the owner: move
  both secrets into a GitHub `environment: release` with required reviewers, and add a tag
  ruleset that limits who may create `v*` tags. Not done in this change.
- **`docker login` through a credential helper.** The publish step checks for a stored login
  under `auths` in Docker's config only; a login kept only under `credHelpers` makes it refuse.
  That fails closed.

## Not yet proven

Everything above was tested offline, with stand-ins for docker, trivy, gitleaks, syft, cosign
and gh (`tests/build/test_release.py`, `tests/build/test_release_workflow.py`). No image was
built and no registry was reached. Open until the first real run:

- that `docker buildx bake --file compose.yaml` builds all five images for both platforms on
  this Mac (only `--print` was run), how long the emulated amd64 half takes, and whether the
  workspace image builds under emulation at all;
- that the metadata file's `containerimage.digest` is the manifest-list digest, that
  `docker create --platform ... <name>@<digest>` finds it in the local store, that
  `docker export` plus `tar` unpacks cleanly as a normal user, and that `docker push` sends
  both platforms;
- that the registry serves the same digest the build recorded (the script checks, and stops
  before signing if not);
- that, in the containerd image store, `docker tag <name>@<digest> <name>:<version>` re-points a
  tag at a multi-platform image and `docker image inspect --format '{{.Id}}'` prints that
  image's index digest, the one the build recorded; if `.Id` is something else, the tests and
  publish steps stop (they never push an unchecked image);
- whether Docker Desktop writes an `auths` entry for ghcr.io on `docker login`, and the exact
  `DriverStatus` text it prints for the containerd store (preflight looks for
  `io.containerd.snapshotter`);
- that `SYFT_CHECK_FOR_APP_UPDATE=false` turns syft's update check off (the review named it;
  syft's command reference read on 2026-11-18 does not mention it);
- how many false positives the placeholder rules give on later images. On the 1.0.0 dry-run
  exports of main 9958cb9 (2026-11-26) they gave 145 hits in 73 files, all read and none a
  secret (third-party code, docs and tests that assign or name a variable called password,
  three upstream binaries' strings, and five comments or test inputs of this project's own
  detectors); they are pinned in `build/placeholder-allow.lock`, and any new hit stops the run
  and names the file;
- what the four scans say about the real images: trivy's operating-system detection on an
  exported filesystem, gitleaks findings in vendored packages, placeholder words in real files,
  your patterns' format (one regular expression per line is assumed);
- whether `syft scan dir:` lists installed packages as fully as a scan of the image (answered
  2026-12-28 on the 1.0.8 rehearsal's five arm64 images: all but the npm packages, which the sbom
  step now asks for and checks);
- syft's real output (answered 2026-12-28 with syft 1.57.2 on the 1.0.8 rehearsal's ten exports:
  with `--source-name`, `--source-version` and `--base-path` no local path is in the SPDX
  documents; the manifest step's scan of the release files for local paths stays the check that
  stops a release);
- the exact output of `syft --version` and `cosign version`, and every cosign and
  `gh release create --draft` call against the real services (answered: v1.0.8 was signed and
  drafted on 2026-12-28 with syft 1.57.2 and cosign v3.1.4);
- the draft lookup: that `gh api --paginate repos/<repo>/releases --jq '.[].tag_name'` lists
  unpublished drafts, with the tag name they will get, for the owner's key, so that a draft an
  earlier run left behind stops the next run. It has only run against a stand-in;
- the tests step's vendor-image fetch inside a real run. The 1.0.0 dry run of 2026-11-27 (main
  2828eea, before the fetch existed) passed the native arm64 suite (392 passed) and failed the
  emulated amd64 smoke test: qdrant's digest was in the local store for arm64 only. With the
  three vendor images then fetched by hand for linux/amd64, the same smoke test, run as the
  step runs it, passed on that run's images. The script's own fetch has run only against a
  stand-in;
- `release.yml` on a real runner, end to end. Its first hosted run (the v1.0.0 tag, run
  46144773025) stopped at preflight because the runner had no trivy; the workflow now installs
  trivy, gitleaks, syft and cosign itself. The re-check of v1.0.0 with it (run 46154177310)
  passed preflight, the two-platform build (19 minutes), export, trivy and gitleaks, and stopped
  at the placeholder scan: GNU grep reads a NUL byte in a binary file as a line end, so the
  whole-line patterns for `memory` and `password` match strings inside `libc.so.6`,
  `libpython3.14.so`, `pydantic_core` and other binaries (118 hits in all 10 images), which the
  Mac's grep does not match and the allow list does not hold. GNU grep with `-a` does not match
  them either. Until the script's scans give the same result on Linux, no hosted run can pass that step.
  The v1.0.2, v1.0.3 and v1.0.4 runs passed the placeholder scan and stopped at the
  personal-data step, which needed patterns that by the owner's ruling are not on GitHub; since
  2026-12-18 the workflow leaves that step out (item 5).
- `amd64-suite.yml` on a real runner with `images=release`: that `gh workflow run -f` keeps the
  lock's line breaks, and that the anonymous clone and pull work without its two optional
  secrets; and, in both modes, that the hosted runner lets
  the pinned `tonistiigi/binfmt` register the arm64 emulator. Its lock step and its pins are
  tested offline
  (`tests/build/test_amd64_suite_workflow.py`).
