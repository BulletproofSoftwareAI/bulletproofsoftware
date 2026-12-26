---
title: bulletproofsoftware, the all-in-one container (build plan)
project: Bulletproof
type: plan
status: approved, executing (all 5 open questions answered by 2026-11-08: Q1 built-in scheduler, Q2 one person, Q3 default, Q4 ship without codehardener, Q5 local only)
date: 2026-11-07
tags: [bulletproof, docker, all-in-one, installer, plan]
repo_path: ~/Code/bulletproof/bulletproofsoftware/docs/plan.md (github.com/BulletproofSoftwareAI/bulletproofsoftware)
---

> [!info] Canonical copy
> The canonical copy is this file, `docs/plan.md`. The spec is [docs/design.md](design.md).

> [!important] Revision 2 (2026-11-07, later): two compose stacks; read this before the tasks
> The design's "Revision 2" section supersedes the single-container parts. Executors apply these changes to the tasks below:
> - **Global:**
>   - "the container `bulletproofsoftware`" now means the compose project `bulletproofsoftware`, and the image becomes one image per container: `ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-<role>`.
>   - Container names are `bulletproofsoftware-{front,workspace,python-services,node-services,browser,postgres,qdrant,valkey,init}`, plus the `codehardener-*` stack. (Revision 9: `-browser` and the `codehardener-*` stack are not in release one.)
>   - Only `bulletproofsoftware-front` publishes, on `127.0.0.1:8080`.
>   - One Python version and one Node version across the stack.
>   - Minimal bases, Wolfi/Chainguard-style preferred.
> - **Milestone 1:**
>   - **1.1:** the harness drives `docker compose -p bp-test-<uuid> up -d` against the repo's `compose.yaml` with test images. Fixtures: `stack()` with `.exec(container, cmd)`, `.http(path)` and `.wait_healthy()`.
>   - **1.2:** becomes "base images". Build the Python and Node bases. Check the architecture guard. Test `test_single_python_and_node_versions`.
>   - **1.3:** the databases are the vendors' official minimal images, pinned by digest, on the internal network. The tests stay, plus `test_stores_not_reachable_from_host`.
>   - **1.4:** `secret` runs in `bulletproofsoftware-init` (one-shot). Each container mounts only its own secrets directory read-only. The tests stay, and `test_bind_mount_warns` applies to every volume.
>   - **1.5:** event-router goes in `-python-services` (under s6), behind `-front`.
>   - **1.6:** measure per-image size, total RAM, and build time per image.
> - **Milestone 2:** each component task targets its runtime container (Python services into `-python-services`, Node into `-node-services`, markdown-for-agents into `-browser`). Add **2.0, align runtimes:** move memory's dashboard to the stack's Python and memory's MCP plus economics to the stack's Node, with changes and releases in those repos. (Revision 9: markdown-for-agents and economics are deferred to release two, and economics' move with them.) **2.1 first start** becomes the `-init` one-shot plus compose `depends_on: service_completed_successfully`. **2.11** reports a container OOM through Docker's health and restart counts.
> - **Milestone 3:** unchanged, in `-front`.
> - **Milestone 4:** unchanged, in `-workspace`.
> - **Milestone 5:** unchanged.
> - **Milestone 6:** the scheduler runs in `-python-services`. (Revision 9: Milestone 6 is deferred to release two.)
> - **Milestone 7:** the `codehardener` stack (`codehardener-api`, `-worker`, `-dashboard`, `-postgres`, `-valkey`). It is standalone-capable and joins network `bulletproofsoftware`. The pairing and bridge tests stay. (Revision 9: Milestone 7 is deferred to release two.)
> - **Milestone 8:** `bp` becomes a small CLI in `-front` (`docker compose exec bulletproofsoftware-front bp status|backup|restore`). Backup covers every volume.
> - **Milestone 9:**
>   - CI builds and publishes each role image for amd64 and arm64.
>   - `compose.yaml` and its checksum are attached to each release.
>   - A weekly scheduled rebuild re-runs image-risk and republishes only the images whose contents changed.
>   - Dependency bots run on the new repo.
> - **Milestone 10:** acceptance runs against both stacks from the README.

> [!important] Revision 3 (2026-11-08): resolutions from the conductor's spec-alignment check; read after Revision 2
> **Owner rulings (2026-11-08):**
> - **Cooldown:** first-party components (the BulletproofSoftwareAI repos) are exempt, and `components.lock` pins their release-tag commits immediately. Third-party bases, packages and tools keep the strict 14-day cooldown, with one exception (the owner, 2026-11-08, later): a same-vendor security rebuild (the base image's or OS package's own vendor rebuilding it to fix a CVE) skips the cooldown, still pinned by exact version plus digest. This lets Task 9.2's "no fixable HIGH or CRITICAL" hold. Evidence: `docs/base-images.md`.
> - **Runtimes:** Python 3.14 and Node 26 in every image except `-browser`. `-browser` carries whatever the pinned Playwright image ships, and `test_single_python_and_node_versions` checks it separately. Task 2.0 moves the Python 3.12 services and agent-economics (Node 22) up. (Revision 9: agent-economics is deferred to release two, and its move with it.) (2026-11-20: Task 2.0's upstream releases are deferred-with-record. The owner's ruling, "Ship with overrides, recorded (Recommended)": release one ships event-router, metrics-engine and runtime-security with the stack's pin overrides in `build/components/*.overrides`, recorded in SECURITY.md, "Accepted for release one".)
> - **Auto-release:** the shipped weekly security rebuild may cut a patch release by itself when image-risk is clean (Task 8.3 stands). The "ask first" list in design §3.6 covers the conductor's own actions during the build.
>
> **Conductor calls within the design's limits (the owner approved recording them):**
> - **File tree.** It replaces the single-Dockerfile tree below:
>   ```
>   compose.yaml                 # project bulletproofsoftware; only -front publishes, on 127.0.0.1:${BP_FRONT_PORT:-8080}
>   compose.test.yaml            # test override: the local images dev.env names, front on a random loopback port
>   dev.env                      # the own-image variables (four since Task 1.8) as the local :dev names (docker compose --env-file dev.env build)
>   components.lock
>   build/fetch_components.py    # --verify-only | fetch <name> --dest DIR; runs on the host or in CI, into the build context
>   build/check_arch.sh
>   build/components/<name>.sh   # installs one component into its role image, under /opt/bp/<name>
>   images/<role>/Dockerfile     # role in {front, workspace, python-services, node-services, browser, init}
>   images/<role>/rootfs/        # per-role files: s6 services in python-/node-services, the Caddyfile in front
>   home/  scheduler/  tests/container/  .github/workflows/   # scheduler/: release two (Revision 9)
>   ```
> - **`components.lock`:**
>   - It has 17 entries, marketplace included. `.github` is not a component, and codehardener ships separately (Q4). (Revision 9: for release one this holds again.)
>   - The `build` key stays optional until a task creates the script, so the lock never points at a missing file.
>   - A `containers` list names the role images the component goes into.
>   - A repo with no release tag (today: marketplace) is locked with `branch` plus `commit`. `--verify-only` then checks that the commit is in that branch's history.
>   - Task 4.1 adds Claude Code's pinned version as a `[tools.claude-code]` table.
>   - `fetch_components.py --verify-only` checks that every lock commit equals the remote's peeled `refs/tags/<tag>^{}`. It takes the remote base from `BP_COMPONENT_BASE`, so tests use local bare repos, and it fails when a `build` path is set but the file is missing.
> - **Task 1.1:** the harness runs `compose.yaml` plus `compose.test.yaml`. Its PASS step moves to after Task 1.5, which creates `/healthz`.
> - **Bases:** Task 1.2 accepts Wolfi (`cgr.dev/chainguard/wolfi-base`) only if all four hold:
>   - it is pinned by digest;
>   - Python 3.14 and Node 26 install at exact package versions;
>   - both architectures build;
>   - the image-risk scan finds no fixable HIGH or CRITICAL.
>
>   Otherwise the base is the official Debian `python:3.14-slim` and `node:26-slim` images, pinned by version plus digest.
> - **Non-root:**
>   - s6-overlay runs non-root (`USER` set in the image) in `-python-services` and `-node-services`.
>   - `-init` runs as a non-root UID with `group_add` of each service's group. It writes `/secrets/<service>/<name>` with mode 0440, group `<service>`.
>   - Each container mounts only its own secrets directory, read-only.
>   - Vendor stores read their credentials through `*_FILE` variables or mounted config. A vendor entrypoint's documented privilege drop is recorded per store in Task 1.3. Qdrant uses its unprivileged image variant.
> - **Network:** "loopback only" becomes:
>   - no container except `-front` has `ports:`;
>   - the stores sit on an `internal: true` network.
>
>   Tests: `test_only_front_published` over `docker compose ps` for every service, and `test_stores_not_reachable_from_host`.
> - **Health:**
>   - Each container serves an internal, function-level health check. For a store, that is its own authenticated probe. Docker's healthcheck and `-front`'s lights call the same check, and `-front` never gets the Docker socket.
>   - Task 2.11 reads OOM kills from the container's cgroup `memory.events` (`oom_kill`) and reports them in that health check.
> - **Component repos:** "released with its own tag" (Milestone 2, Task 2.0) means the conductor opens the PR, and the owner merges and releases.
> - **Task 1.6:** each architecture is measured on native hardware. Emulated numbers are labelled as emulated.
> - **Task 8.3:** the update banner reads release metadata without storing a GitHub token in `-front`, unless the owner approves one. (Revision 9: the banner is deferred to release two; Task 8.3's release flow stays.)
> - **Definition of done for v1:**
>   - The checks run against the compose stack (`docker compose up -d`). Check 11 covers every container's published ports.
>   - Check 7 becomes "the codehardener light shows amber: not installed" until the codehardener stack ships. (Revision 5 reversed this; Revision 9 restores it for release one, as the Code hardener view that says "Not installed in this build", with the grey light Task 1.7 built.)
>   - The n8n route, workflow import and home-page link are dropped. (Revision 9: and with the scheduler deferred, nothing imports or runs memory's workflows in release one.)

> [!important] Revision 4 (2026-11-14): the home page comes early, as a thin slice; read after Revision 3
> **Owner ruling (2026-11-14): "Thin home page early".** The home page (lights and links) is built as soon as Milestone 1 is done and grows as each service lands. Not chosen: the order as written (home page after all of Milestone 2), or a separate page outside the stack.
> - **New Task 1.7, thin home page.** It runs after Task 1.6 and before Milestone 2. It builds the first slice of Milestone 3's package `home/bphome` in `-front` (user `bphome`, `127.0.0.1:8001`; Caddy sends `/` to it):
>   - `bphome.health.collect()` from Task 3.5, over the checks that exist at that point: event-router, Postgres, Qdrant, Valkey and the front door itself. It calls each container's internal health check (Revision 3, Health). `-front` still never gets the Docker socket.
>   - A links list, rendered from the same table as the lights. A row carries the service's dashboard path, or none.
>   - The page is read-only: GET only, no form, no action, no cookie. A light's `reason` never contains a secret value or a URL with credentials in it.
>   - Tests:
>     - `test_home_lists_every_service_in_compose`: a service in `compose.yaml` without a row fails the test;
>     - `test_light_red_when_service_stopped`: stop event-router; its light turns red with a reason and the page still answers;
>     - `test_home_is_read_only`: every method other than GET and HEAD is refused;
>     - `test_reason_has_no_secret`: seed a known secret; it never appears in the page.
> - **Task 1.6** measures Milestone 1 without Task 1.7. Task 1.7's time is recorded as its own line in `docs/measurements.md`, so the estimate is not skewed.
> - **Milestone 2:** each component task (2.2 to 2.10) also adds its row (the light, and the link where the service has a dashboard) and `test_home_shows_<name>`. `test_home_lists_every_service_in_compose` keeps a task from skipping this.
> - **Milestone 3:** same scope. Task 3.5 becomes "complete the lights": the Ollama light, the amber state with its fix lines, and Review Focus 2. Tasks 3.1 and 3.2 put the existing page behind setup-only mode and the login.
> - **Not moved:** setup, login and TOTP (3.1 to 3.3), trust between the front door and each service (3.4), settings (3.6), the browser terminal (4.4), approvals (5.2) and the update banner (8.3). (Revision 9: settings (3.6) and the update banner are deferred to release two.) Until Task 3.4, a link leads to that service's own login.
> - **Release guard:** until Task 3.2 the home page has no login, so any process on the host can read it on `127.0.0.1:8080`. That holds for development builds only. Task 9.1 refuses to publish an image while `test_login_requires_totp` or `test_all_paths_redirect_to_setup_before_complete` is missing or failing.
> - **Conductor:** the spec-alignment check reads this revision before Task 1.7 starts. The design's "the front door serves only `/setup`" (First start) still describes every published image.

> [!important] Revision 5 (2026-11-14, later): the home page is the BPS.ai Dashboard; read after Revision 4
> **Owner rulings (2026-11-14):** the home page becomes the BPS.ai Dashboard, a single pane of glass, specified in [docs/dashboard.md](dashboard.md). "Code hardener in release one" reverses Q4 (Revision 9, 2026-11-17, reverses it again: Code Hardener is release two). "Move it forward" brings the project-state exporter ahead of Milestone 4. Where this revision and Revision 4 differ, this one wins.
> - **Task 1.7 is now "dashboard shell".** Same package (`home/bphome` in `-front`, user `bphome`, `127.0.0.1:8001`), same four tests. It builds the frame and navigation, the System panel (Revision 4's lights) over the services that exist, and every other panel in its truthful empty state, to the look in `docs/dashboard.md` ("Look and feel"). Added tests: `test_panel_isolated_when_source_down`, `test_no_outside_requests`, `test_no_service_token_in_browser`, `test_every_service_has_a_light` (replaces `test_home_lists_every_service_in_compose`).
> - **New Task 1.8, project-state exporter.** The `/work` named volume and `bp-project-state` as specified in `docs/dashboard.md`: its own user, `/work` read-only, schema-checked summary on the internal network behind a generated token. It runs in a minimal `-workspace` container that Milestone 4 later fills with Claude Code and the terminal. Tests: `test_project_state_is_untrusted`, `test_home_cannot_read_work`, `test_band_shows_latest_run`, `test_band_empty_state_without_run`.
> - **Milestone 2:** each component task adds its **panel** (not a row), its panel tests, and the gap listed for it in `docs/dashboard.md` ("The panels"), released in that component's repo and locked.
> - **Milestone 3:** as written, plus the in-frame full views (`test_full_view_stays_in_frame`) and search.
> - **Milestone 4:** Task 4.4 begins with the Ghostty trial in `docs/dashboard.md` ("Terminal"); xterm.js is the fallback.
> - **Milestone 5:** approvals land in the "Needs you" panel.
> - ~~**Milestone 7 (code hardener) is part of release one.** Revision 2's "ships separately" and every "v1 ships without codehardener" line no longer hold. Milestones 9 and 10 do not start until Task 7.0's gate has passed and the Code hardener panel is live. Definition of done check 7 applies to release one.~~ (Revision 9: reversed. Milestone 7 is deferred to release two, Milestones 9 and 10 do not wait for it, and check 7 for release one is the "not installed" view.)
> - **Milestone 10:** adds checks 12 to 14 of `docs/dashboard.md` (accessibility, approved screenshots, measured speed).

> [!important] Revision 6 (2026-11-14, evening): conductor calls for Tasks 1.7 and 1.8; read after Revision 5
> The spec-alignment check for Tasks 1.7 and 1.8 found 25 points where a builder would have had to guess. None needed the owner. These calls bind both tasks. Where one differs from an earlier line of this plan, this revision wins. Calls 3, 4 and 12 change something the owner approved earlier and are listed again at the end for him to check.
>
> **Superseded lines.** `plan.md:5`, the Decision 4 line and the "Order and dependencies" note, and `design.md` lines "v1 ships without codehardener" (Trade-offs, Q4 and its recommendation) no longer hold: code hardener is in release one (Revision 5). (Revision 9: they hold again for release one, since Code Hardener is release two.) The Tech Stack line "Home app: Python 3.12" is superseded by Python 3.14 (Revision 3). `dashboard.md` cites `design.md:433-435` for "services never read `/work`"; the sentence is under "Trust inside the container". docs-portal's `DOCS_ROOT=/work` (Task 2.10) conflicts with that sentence and goes to Task 2.10's spec check.
>
> **Task 1.7 is built in three slices, each its own pull request:** S1 probe credentials and per-service health; S2 `-front` on s6, the bphome collector, the System lights and the `/healthz` rework; S3 the frame, the look and the browser checks. Task 1.7 adds no image, volume or network; Task 1.8 adds the `-workspace` image, the `work` volume and the `work` network.
>
> 1. **Store lights use probe-only credentials.** `-front` mounts only `/secrets/bphome`. Verified on the pinned images on 2026-11-14:
>    - Postgres: role `bp_health` (LOGIN, CONNECT only), created by an initdb `.sql` step inside the Postgres container, because `init` has no network and finishes before the stores start. A volume created before this task has no such role: the light is red with a fix line, and Task 2.1 owns the reconcile step.
>    - Valkey: ACL user `health`, allowed only `PING`.
>    - Qdrant: `jwt_rbac: true` and a read-only token scoped to the collection `bp_health`, derived in `init` from Qdrant's key. The probe is an authenticated `GET /collections` until Task 2.1 creates that collection.
>    - The Postgres probe client is `pg8000`, locked under the cooldown like every other package. If any package in its closure fails the cooldown, the builder stops and reports.
> 2. **State validation (Task 1.8).** The exporter validates only the fields its summary uses, with types and enums from the kernel schema at the `components.lock` commit. It accepts both shapes of `open_decisions` and of tasks, and never validates the whole document. A test uses a scrubbed copy of a real state file.
> 3. **Users.** `-front` runs s6-overlay without root as uid 7200 with two longruns, Caddy and bphome. Non-root s6 cannot switch users, so the two share one uid, as event-router and stack-gateway already do in `-python-services` (Revision 3, Non-root). This replaces "the home app runs as user `bphome`" (Global Constraints). The exporter runs as its own uid in `-workspace`. Milestone 3's spec check decides whether the home app moves to its own container before it holds login data.
> 4. **Lights.** One light per long-running compose service. `-python-services` expands into its s6 services, except stack-gateway, which the `-python-services` light covers. The one-shot `init` is exempt by an explicit rule in `test_every_service_has_a_light`. Postgres, Qdrant and Valkey each keep a light.
> 5. **Per-service health.** stack-gateway gains `GET /healthz/services`: JSON with one entry per service, every check run with no early exit, each capped at 4 s.
> 6. **Render model.** bphome runs a background collector: it polls every 10 s and caches each result with its time. `GET /` renders from the cache and never waits on a source. A source not yet seen reads "checking". A result older than 30 s reads "stale" with its last-good time. A frozen source turns red through the 4 s cap; the container test asserts its light is never green after 30 s, and an offline test with a fake clock pins the "stale" label.
> 7. **Mockup.** Only design tokens and layout are carried over, never text: the mockup holds private values of the owner. `test_no_private_mockup_strings` checks every template and static file against stored hashes and generic rules, so the test does not put those values in the repo.
> 8. **Shared secrets.** `lib/secret` gains a copy mode driven by a table `etc/shared-secrets`. Each directory still goes only to its own container; a test checks the copies match. Task 1.8's exporter token uses the same mechanism.
> 9. **Routes.** Caddy sends `/`, `/static/*` and the navigation paths to `127.0.0.1:8001`. `/healthz` keeps meaning "the whole stack is green" and is served by bphome from the collector. The front container's own Docker health check moves to `/healthz/front`.
> 10. **Home app stack.** Python 3.14, FastAPI and Jinja2 at the same pins and hashes as `-python-services`, installed in a builder stage; no pip in the runtime image. FastAPI's `/docs`, `/redoc` and `/openapi.json` are turned off. The same pins plus the test client go into the development requirements, so the app's tests run in the required `offline` check.
> 11. **Read-only.** Task 1.7 asserts GET and HEAD only on every bphome route, directly and through Caddy. Milestone 5 replaces that with an explicit list of POST routes protected against cross-site requests, and records the change.
> 12. **Browser tests.** Playwright's official image pinned by digest (`v1.64.1-noble`) and its Python wheel locked in `tests/requirements-browser.txt`. The browser runs in a container on the stack's edge network and opens `http://front:8080`, because a container cannot reach the host's loopback port; `test_no_outside_requests` asserts every recorded request goes to that origin. The page sends `default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`.
> 13. **Look.** At the end of Task 1.7, screenshots of the real page at 1440 px and 400 px, light and dark, go to the owner. The reference set is approved in Milestone 10.
> 14. **Fonts.** IBM Plex Sans and IBM Plex Sans Condensed 1.1.0 (SIL OFL 1.1), WOFF2 files unmodified from the npm registry tarballs, SHA-256 in `build/third-party.lock`, licence file in the image. `build/fetch_verified.py` gains exactly that origin and entries without an architecture; each addition has a test that fails when it is removed.
> 15. **Summary schema (Task 1.8).** Versioned JSON `bp-project-state/1`. The band shows only fields that exist: the milestone track from `phases_planned`, the current step from `current_step`, counts from `completed_tasks`, `blocked_tasks` and `failed_tasks`, gates from `verification_status`. No "steps in this milestone". 200 tasks per project. "Current" is the newest file modification time, ties by name.
> 16. **File safety (Task 1.8).** Open with `O_NOFOLLOW|O_NONBLOCK` at the folder and the file; regular files with one link only; check the size before reading; skip anything else with a reason.
> 17. **Freshness tests.** `test_no_stale_as_live` in Task 1.7 for the lights and in Task 1.8 for the band, 30 s for both. A run's own age shows as "last update X ago" and is never called stale. `test_overview_answers_without_click` moves to the end of Milestone 2.
> 18. **Navigation.** Each entry opens an in-frame bphome page at its future path that says "Not installed in this build", with a grey light and the word. No search box until Milestone 3. Until Task 1.8 the band reads "Not connected in this build"; the same goes for Activity until `-front` has a read token for event-router.
> 19. **Network (Task 1.8).** A dedicated `internal: true` network `work`, joined only by `-front` and the exporter, with a peer allow-list that accepts only `front`.
> 20. **Tests (Task 1.8).** The harness seeds the `work` volume through a throwaway container from the locally built `init` image. Image variables, `volume-mounts`, `volume-owners`, the goldens and the bind-mount warning are extended to the new image and volume.
> 21. **Theme.** The switch is stored in `localStorage`, not a cookie, and applied from a script file. No inline scripts or styles.
> 22. **Truthful page.** No version line until Task 8.3 (Revision 9: the banner is deferred; the version line is Revision 9's open call 13). The health count is computed from the lights that exist. No action buttons. Every light and dot has its word.
>
> **For the owner to check:** call 3 (Caddy and the home app share one uid inside `-front`), call 12 (the browser test reaches the front door by its network name, not by `127.0.0.1`) and call 14 (one more allowed download origin in the verified-fetch script).

> [!important] Revision 7 (2026-11-15): conductor calls for Task 2.1; read after Revision 6
> The spec-alignment check for Task 2.1 (first draft: verdict DRIFT, 10 findings) and three owner rulings produced the 19 calls below. They bind Task 2.1. Where one differs from an earlier line of this plan, this revision wins. Calls 4, 5 and 15, and the third copy of two master keys, change something the owner approved earlier and are listed again at the end for him to check.
>
> **Owner rulings (2026-11-15):**
> - **Second one-shot.** Store steps run in a new container, `bulletproofsoftware-firststart`. Not chosen: running them inside `-python-services`.
> - **Own directory of copies.** The master keys reach it through `/secrets/firststart`. Not chosen: mounting the stores' secret directories.
> - **Closed now, page in 3.1.** In this task `front` does not start until first start has finished. Task 3.1 makes `front` start early with a read-only view of the first-start log and shows progress, as `design.md` "First start" says. Not chosen: building the page now, or dropping it.
>
> **Superseded lines.**
> - Task 2.1's text below, rewritten to match.
> - The First-start contract and State flags under "Interfaces": `/data/state/...` becomes `/state/...`, and only store steps are marked.
> - Task 3.1's `/data/state/setup-complete` and `/data/state/firststart`: read `/state/...`.
> - `design.md:61`, and step 3 of `design.md` "First start", where they put the database and Qdrant inits in `init`. Those run in `firststart`. `init` keeps generating the secrets and has no network.
>
> 1. **Two one-shots from the one init image.** `init` stays as it is: no network, it runs before the stores, and it accepts no arguments in its default mode. A new compose service `firststart` runs the same image (`${BP_INIT_IMAGE:?...}`, no `build:`; `pull_policy: never` in `compose.test.yaml`) with the single argument `stores`. `bin/init` accepts exactly that one argument and still refuses anything else; the existing refusal test is extended, not removed.
>    - `firststart` joins only `internal`. It waits for `init` completed successfully and for Postgres and Qdrant healthy (not Valkey: no step uses it).
>    - It has `init`'s hardening: read-only root, no capabilities, non-root uid 7000, `restart: "no"`. It publishes nothing and has no `group_add` beyond its own secret group.
> 2. **Who waits.** Only `python-services` waits for `firststart` completed successfully. `front` already waits through `python-services`. `workspace` does not wait: the exporter touches no store.
> 3. **Secrets.**
>    - A new secret directory `firststart`, group 7007, is added to `secret-groups`, `SECRET_DIRS` and init's `group_add`.
>    - `etc/shared-secrets` copies exactly three secrets into it, as `postgres-superuser`, `postgres-bp-health` and `qdrant-api-key`.
>    - `firststart` mounts only `/secrets/firststart`, read-only, by subpath. The "copies match" test covers the new rows, so the copy count goes from 11 to 14.
> 4. **Two kinds of step.**
>    - The four existing steps (`lib/firststart/`) are "every start" steps: unmarked, run on every start, because a later image may add a secret that a skipped step would never generate.
>    - Store steps (`lib/firststart-stores/NN-<name>.sh`) are run only by `init stores` and are "once" steps with markers. `<name>` is the file name without `NN-` and `.sh`, so renumbering does not rerun a step. Two steps with the same name, or a name outside `^[a-z0-9][a-z0-9-]*$`, are refused (exit 2) before anything runs.
>    - `BP_FIRSTSTART_DIR` overrides the directory of whichever mode is running.
> 5. **State volume.** A new named volume, `state`, owned by uid 7000 with mode 0700. Only `firststart` mounts it read-write; `init` mounts it read-only, as it does every volume, for the bind-mount check. The init image pre-creates `/state` as 7000, 0700, because a fresh volume with no mount point in the image is root-owned 0755.
>    - Markers: `/state/firststart/<name>.done`, written only after the step exits 0, atomically (a temporary file in the same directory, `sync`, rename).
>    - Log: `/state/firststart/log` gets one line per event, `<UTC time> <name> start|done|failed <code>|skipped|stale|unknown-marker`. Once it passes 256 KiB it is rotated once to `log.1`, replacing any older `log.1`.
>    - A marker for a step that no longer exists is logged once per run as `unknown-marker` and kept.
>    - `BP_STATE_DIR` (default `/state`) exists for offline tests. A missing, linked or unwritable state directory exits 5.
>    - `state` is the future home of `version` (Task 8.1) and `setup-complete` (Task 3.1).
>    - `volume-mounts`, `volume-owners`, the VOLUMES list, the compose goldens, the bind-mount warning and the harness cover the new volume and service, as Revision 6 call 20 did for `work`.
> 6. **Resume and stale markers.** A marked step is skipped. A step killed before its marker runs again in full, so every store step must be safe to repeat from any point: check before create, never drop or recreate. A step may ship `NN-<name>.check` beside it. When a marker exists and the check exits non-zero, the runner logs `stale`, removes the marker and reruns the step. Both first steps ship a check, so a replaced store volume gets its role or collection back on the next `up`. A failing step stops the run with its own exit code.
> 7. **The front door.** `front` does not start until first start is complete, so port 8080 does not answer on a half-initialised stack (but see call 15). There is no progress page in this task (owner ruling).
> 8. **Lights.** `firststart` is a one-shot, so it joins `init` in the explicit exemption in `tests/unit/test_bphome.py`.
> 9. **First store steps.** Component steps (memory, economics) are added by their own tasks after these two. (Revision 9: economics' step is release two.)
>    - **`10-postgres-health-role`.** It creates role `bp_health` if it is missing; otherwise it ALTERs the role to the full attribute clause plus the stored probe password. A 42710 race falls back to ALTER.
>      - The clause is one constant, equal to the initdb step's clause in `compose.yaml` (call 18).
>      - Client: `pg8000`, installed in a builder stage of the init image from a new `images/init/requirements.txt`. That file holds exactly pg8000's closure, at the versions and hashes already locked in `home/requirements.txt`; a test asserts the two files agree. There is no pip in the runtime image.
>      - CREATE and ALTER ROLE take no bound parameters, so the statement carries only the role's SCRAM-SHA-256 verifier, computed by the step (4096 iterations, a fresh salt), never the probe password. The step refuses a password that is not base64url and never puts one in an argv, the environment or a log; errors are reported by SQLSTATE only.
>      - As defence in depth, before any role statement the session turns off every statement logger it can (`log_statement`, `log_min_error_statement`, `log_min_duration_statement`, `log_min_duration_sample`, `log_statement_sample_rate`, `log_transaction_sample_rate`, `log_duration`, and `auto_explain` and `pg_stat_statements` when loaded). It reads each back with SHOW and sends nothing unless all took effect. The initdb step in `compose.yaml`, which still sends the plaintext on a fresh volume, sets the same seven switches and checks them before CREATE ROLE.
>      - The step also revokes any role membership `bp_health` has gained, since the clause grants none.
>      - Its check: `bp_health` logs in with the probe password, and its own `pg_roles` row and memberships match the clause exactly. Any drift (an added attribute, a lost connection limit, a membership) makes the marker stale.
>    - **`20-qdrant-health-collection`.** It runs GET `/collections/bp_health` and, on 404, PUT `{"vectors":{"size":1,"distance":"Dot"}}` with the API key. "Already exists" (409) is success (call 16). Its check: the GET answers 200.
>    - The home app's Qdrant probe then reads `GET /collections/bp_health` with the read-only token.
>    - `POSTGRES_ROLE_FIX` and `QDRANT_FIX` in `home/bphome/probes.py` tell the user to rerun first start with `docker compose --env-file images.lock up -d`. The comment on the postgres service in `compose.yaml` describes the reconcile.
> 10. **Existing test that changes.** `tests/container/test_probe_credentials.py` is rewritten for a `bp_health` collection that already exists, and never deletes it. The token-scope assertions stay: 403 on create, 403 on another collection.
> 11. **Test rules that change.** Each is recorded in the pull request with its reason; none is weakened silently. These are in `tests/unit/test_compose_config.py` unless named:
>     - SERVICES and ONE_SHOT, and `test_compose_golden.py`;
>     - the one-shot network rule splits into "`init` has `network_mode: none`" and "`firststart` joins exactly `internal`";
>     - SECRET_DIRS and the group rules gain `firststart`;
>     - VOLUMES gains `state`, and `init` mounts `state` read-only;
>     - one writer per volume holds, with `firststart` as `state`'s writer;
>     - the `workspace` dependency rule is untouched.
> 12. **Tests added.**
>     - `test_first_start_runs_each_step_once`: bring the stack up, then `up` again. The log has exactly one `done` per store step and `skipped` on the second run, and the role and the collection each exist once. It asserts that the second run of `firststart` really happened (a new start time and new log lines).
>     - `test_first_start_resumes_after_kill`: the kill lands inside a real step. No test hook is added to the product image.
>       - The harness seeds the `state` volume (after `up init`, so the volume carries the project's labels) with a steps directory holding the image's real steps. The Qdrant step is wrapped: run the real step, print a line, then block once (call 17).
>       - A test-only compose override points `BP_FIRSTSTART_DIR` at that directory. The first `up` runs through Popen and is expected to fail; the test waits for the wrapper's line in `docker logs`, then `docker kill`s `firststart`.
>       - After the next `up` with the same override files, every step has exactly one `done`, the role and the collection each exist once, and the stack is healthy.
>     - Offline runner tests: a kill between step exit and marker, a stale marker with a failing check, an unknown marker, a duplicate step name, an unwritable state directory, a failing step stopping the run, log rotation, the `stores` argument and the refusal of any other.
>     - `test_postgres_health_role_reconciled`: `up postgres` (init and postgres only), drop `bp_health`, then the full `up`; the Postgres light is green.
>     - `test_qdrant_collection_restored_after_volume_replaced`: remove the Qdrant volume while `state` keeps its marker. After `up`, the log shows `stale` and the Qdrant light is green.
> 13. **Facts measured before building on them** (2026-11-15, throwaway containers, Docker 29.9.3, compose v5.7.0):
>     - `docker compose up -d` reruns an exited one-shot after exit 0 and after exit 137. It blocks on `service_completed_successfully`, exits 1 when the one-shot fails, and leaves dependents Created.
>     - Named volumes are not noexec.
>     - Qdrant v1.20.0 answers 409 "already exists" to a PUT on an existing collection, also when the parameters differ.
>     - On Postgres 16.15 with the two SETs, no password text reached the server log on a failing or succeeding CREATE or ALTER ROLE, with the simple or the extended protocol. The control without the SETs logged it.
> 14. **Limits kept.** No Docker socket, no added capability, nothing root, no new published port, and no secret in an argv, an environment, a log or an image layer. Third-party packages stay under the 14-day cooldown and hash pins. One pull request, squash-merged, with required check `offline`; the container suite is run locally before the merge.
> 15. **A hand start.** `docker start` on a Created dependent runs it: Docker itself checks no dependency. The kill test asserts that compose leaves `front` Created and never starts it, and pins that a hand `docker start <prefix>-front` gives a `/healthz` that is not 200. A hand start can still open 8080 on a half-initialised stack; that is a known limit until Task 3.1 gives `front` its own gate. This replaces "does not give an answering 8080" in call 12.
> 16. **Qdrant's 409 is success.** The step treats 409 as success. The check is GET 200 only and does not compare parameters.
> 17. **The kill test's wrapper blocks only once.** It writes a flag in `/state` before blocking, so the second `up` with the same override completes.
> 18. **One clause.** The initdb role step in `compose.yaml` stays. The attribute clause is one constant in the store step, and a test extracts the clause from `compose.yaml` and asserts that it, the CREATE path and the ALTER path are equal.
> 19. **Builder's assumptions, accepted.**
>     - `init stores` runs only `firststart-stores/`.
>     - A duplicate step name exits 2, unwritable state exits 5, and a step's own code passes through.
>     - Rotation replaces any older `log.1`.
>     - The copies are read through `lib/secret`.
>     - ALTER re-applies the full clause plus the password.
>
> **Added in review (slices S1 to S3), binding as built:**
> - **Check time limit.** A `.check` runs under `BP_CHECK_TIMEOUT` (whole seconds, default 60) through `lib/run-bounded`, a small Python supervisor (no job control, `pgrep` or `setsid(1)`, so it behaves the same under dash, BusyBox ash and macOS sh).
>   - The check is the leader of its own session and process group. At the limit the whole group is killed, including grandchildren that left the check's process tree but not its group (see the known limit below); the log says `check-timeout <s>`, the marker is kept and the run stops with exit 6. A TERM to the runner ends the group the same way.
>   - It fails closed: a check that cannot be run under the limit (no interpreter, no supervisor, no valid result) is not run. The log says `check-error` and the run exits 6.
> - **Hostile log files.** `log` and `log.1` must each be absent or a regular file that is not a link. Anything else exits 5 before any step, so nothing is written through a link and a FIFO never blocks.
> - **Hostile marker names.** A marker whose name is not a store-step name is counted on one fixed line, `- unrecognised-markers <n>`, and never copied into the log or stderr.
> - **Leftovers.** What a killed run leaves (temporary markers, check results, write probes) is removed at the start of the next run.
> - **Credentials go only to their own store.** The endpoints are constants, `postgres:5432` and `qdrant:6333`; no environment variable can point a credential elsewhere. The offline tests reach their fakes by replacing the transport in-process, or through a test copy of the Qdrant helper that the image does not ship.
> - **The fix line names the env file.** Fix lines say `docker compose --env-file images.lock up -d`, the documented install command. `compose.yaml` names no own image by default (Task 1.8, `build/check_images_lock.py`), so a bare `docker compose up -d` stops with an error. Call 13's rerun behaviour belongs to compose's `up` itself, so it holds for this command too; this refines the measurement's "plain `docker compose up -d`".
>
> **For the owner to check:**
> - **Call 15.** Until Task 3.1, starting the front container by hand (`docker start`) during a failed first start opens port 8080. Compose itself never does.
> - **Call 4.** Markers apply only to the store steps; the four existing steps keep running on every start.
> - **Call 5.** State lives on a new `state` volume at `/state/...`, not `/data/state/...`.
> - **A third copy of the master keys.** A third place on disk, `/secrets/firststart`, holds the Postgres superuser password and the Qdrant master key (ruled 2026-11-15).
>
> **Known limit (accepted by the owner, 2026-11-15).** A store step's check that detaches a child into a new session, or kills its own supervisor, can leave a process running after the time limit. This was accepted because checks are trusted code shipped in the image, and the one-shot container's exit ends every process in it. A kernel-level reaper (a cgroup or PID namespace owned by the runner) was considered and not built.

> [!important] Revision 8 (2026-11-15): one container per service; read after Revision 7
> **Owner ruling (2026-11-15):** each service runs in its own container, started from its runtime's shared role image, mounting only its own secret directory. Not chosen: shared service containers; per-service users under a root supervisor. Reason: services sharing uid 7100 in `-python-services` could read each other's secrets (Task 2.7 review).
> - **Global:** "Each service has its own user" now holds per container (uid table in `images/python-services/rootfs/opt/bp/etc/services`; Node and browser images likewise). Every service binds 127.0.0.1 in its own container; its gateway (`stack-gateway`, the entrypoint) is the one listener on `internal`, relay `:8180`, health `:8099`, peers limited to `BP_GATEWAY_ALLOW`. No s6 in service containers; `init: true`. Container names `bulletproofsoftware-<service>`.
> - **Supersedes:** Revision 2's "Python services into `-python-services`, Node into `-node-services`"; Revision 3 "Non-root: s6-overlay runs non-root in -python-services and -node-services"; Revision 6 call 3 for service containers (front keeps Caddy and bphome on 7200 until Milestone 3's check), call 4 (one light per long-running container, no s6 expansion, no `COVERED_BY`), call 5 (one entry per container). Restores Revision 3's "each container mounts only its own secrets directory": exactly one `/secrets/<own>` per container; shared values go through `etc/shared-secrets`.
> - **Milestone 2:** each component task adds `/opt/bp/services/<name>/{run,data/check}`, its compose block, uid, secret rows, light and container test by the step B checklist in `_handoff/2026-11-15/spec-rev8-one-container-per-service.md`. `front` waits for init and firststart, not for any service. Task 2.4 targets `http://<service>:8180` with copied tokens and adds `event-router` to each target's allow-list. Task 2.11: the gateway restarts its child with backoff and reports restarts, the last exit and OOM (`memory.events`) in `/healthz/services`; the test sets `mem_limit` on one container. Task 2.12: the gateway's lazy start replaces the s6 oneshot.
> - **Milestone 6:** the scheduler is its own container on the Python image (Revision 9: Milestone 6 is deferred to release two). **Milestone 4:** its spec check applies this rule to the terminal and the exporter.
> - **Memory:** Task 1.6 is re-run after step A, each component task records its container's idle RAM, and the 8 GB check (Decision 3) uses the per-container sum.
>
> **Owner's answers (2026-11-15) to the spec's "for the owner to check":** (1) `front` keeps Caddy and bphome together on uid 7200 until Milestone 3's spec check; (2) a2a-gateway's audit sink gets a copy of event-router's token through `shared-secrets` (Task 2.7); (3) the Node role image installs the stack's one Python and runs the same gateway (Task 2.2); (4) no per-container `mem_limit` until the per-container figures are measured.
>
> **Step A, as built (2026-11-16).** One pull request in three slices: S1 the image (no s6, the gateway as entrypoint with its run mode, restart backoff and single-entry `/healthz/services`, the `services` uid table, the one-service health check, `init: true`); S2 compose and rules (`python-services` becomes `event-router`, the `x-python-service` anchor, the Caddy route, `front`'s dependencies, the light and probe, every test rule in the spec's call 11, the goldens and the docs below); S3 the container tests, `build/measure.py` for per-service containers, the README and the dev notes. The container suite then found that, with event-router no longer waiting for firststart, a hand `docker start` of `front` during a failed first start answered `/healthz` 200 (Revision 7, call 15 had pinned it not 200, which held before only because `python-services` waited for firststart). Fixed by mechanism: a "First start" light, green only when every store step the release's init image ships has its marker `/state/firststart/<name>.done` (call 5's markers; no second flag). `front` mounts that one directory of `state` read-only by subpath, so before first start has ever run Docker refuses to start it, and the runner makes the directory 0755 and the markers 0644 (the volume root stays 0700, the log 0600). The step names are a constant in the home app that a test pins to the init image's steps, so an upgrade that adds a step reads red until the step has run. Not chosen: probing what the steps produce (the kill lands after the Qdrant step's work and before its marker, so the collection already exists). An independent review then failed two points, both fixed. First, the gateway self-check accepted any HTTP answer through the relay, so a relay to the gateway's own health port passed. Each service now declares, in `/opt/bp/services/<svc>/data/probe`, the path, the statuses and a body marker only it answers. The check is red for anything else, and the gateway refuses a forward target that is one of its own ports. Second, a timed-out `/healthz` check could outlive its limit. Every check the gateway or `healthcheck` runs is now the leader of its own process group, which gets SIGTERM then SIGKILL at the limit, and is killed when the check exits. `healthcheck` uses Task 2.1's `run-bounded`, copied byte for byte. A third review found that a process a run detached into a new session survived its run, and that `/healthz` stayed green on it while the child crash-looped. Health is now the current child's: `/healthz`, the new `/healthz/child` and the container health check are red, and `/healthz/services` is amber, until the running child has run 5 s, or 60 s after a short run. On Linux the gateway is a child subreaper, so it ends and reaps such processes before each restart and at shutdown. It also refuses a restart while anything answers on the service's loopback port. Unlike Task 2.1's accepted residual (a one-shot store check that detaches), this covers the long-running service child. A fourth review found two more. First, `/healthz/services`, which the home app trusts for the light, ran only the service's own check, so it was green while the relay reached nothing. Every health surface now answers from one verdict in the gateway: the current child has settled, the service's check passes, and the relay probe reaches the service through the gateway's own relay. `/healthz`, `/healthz/child` and `/healthz/services` answer from it, and Docker's check asks `/healthz`. Second, no secret reader checked a file's mode, so a token others could read was used. Every secret file is now read through one reader, `secretfile.py`, shipped next to `lib/secret` and byte for byte in the home app and the workspace image. It opens with `O_NOFOLLOW`, and on that descriptor refuses anything but a regular file and any mode with a bit for others or group write (group read is allowed), before it reads. The vendor stores still read their secrets with `cat` in compose; that is listed as not moved. A fifth review found two more. First, event-router's check sent its token wherever `BP_EVENT_ROUTER_URL` pointed, so another loopback listener that mimicked `/health` and the 401 received it. The variable is gone: the check's destination is a constant, `127.0.0.1:8085`, and the launcher binds the same constant. The workspace health check and its exporter got the same treatment (`127.0.0.1:8300`, `BP_STATE_PORT` and `BP_STATE_LISTEN` gone). Every other sender in the images and the home app already had a fixed destination. Second, the reader's `O_NOFOLLOW` covered only the file's own directory, and `os.open()` followed a link in any earlier component. The reader now walks the path from `/` one directory at a time, each opened relative to its parent with `O_NOFOLLOW`, and refuses `..` and relative paths. `lib/secret`'s write forms ask the same walk of the secrets root before they act on any path. In every role image, with compose's mounts, no secret path has a link: `/secrets` is an image directory and `/secrets/<svc>` is the volume's subpath mount. Step B branches add a `data/probe` per service, and give each check and launcher a fixed destination. The test rules changed, each with its reason, are listed in `docs/rev8-step-a-test-rules.md`. The facts measured before building on them are in `docs/base-images.md` ("One container per service (plan Revision 8, step A)").
>
> **Milestone 3, slice S1, as built (2026-11-17).** Owner's answer (1) above is used up: `front` is Caddy alone (uid 7200, no s6) and the home app is the container `bphome`, a service of the `-python-services` image (uid 7108) behind `stack-gateway`, reached by `front` only. Where earlier revisions say the home app runs in `-front`, read `-bphome`. Spec: `_handoff/2026-11-17/installer/spec-m3-setup-login.md`, section 3; changed test rules: `docs/m3-test-rules.md`.

> [!important] Revision 9 (2026-11-17): release one is the core; Code Hardener and the scheduler wait; Milestone 4 gains four tasks; read after Revision 8
> **Owner rulings (2026-11-17).** The owner: "lets hold back on codehardener at the moment, prioritize development efforts that will allow us to release core components faster" and "I want the dashboard, memory, conductors, orchestrator, etc...". Then, through AskUserQuestion: "Core, scheduler deferred too". Not chosen: core with the scheduler kept (the recommendation); only Code Hardener out. Earlier the same day, on the ADLC review in the program plan ("Bulletproof: live up to the name", section 12): "Amend, and 4 into release one", which puts rows W2-11, W2-13, W2-15 (the hook) and W2-17 (the workspace) into Milestone 4. That section's "Release one keeps Code Hardener" ("Keep it in release one") was superseded the same evening by the ruling above (program plan, section 13). Where this revision and an earlier one differ, this one wins. "Deferred" below means release two: the task text stays, marked in place, and nothing is deleted.
>
> **Out of release one (deferred to release two), and what the user sees instead:**
> - **Code Hardener:** Milestone 7 (Tasks 7.0 to 7.4) and Task 6.3. This reverses Revision 5's "Milestone 7 (code hardener) is part of release one". No `codehardener-*` container ships. The Code hardener entry in the navigation and its panel keep the "Not installed in this build" view that Task 1.7 built (Revision 6, call 18, with a grey light). For release one, definition of done check 7 is that this view says it is not installed; Revision 3 had worded it as an amber light, before the dashboard existed.
> - **The built-in scheduler:** Tasks 6.1 and 6.2, so all of Milestone 6 with Task 6.3. No `-scheduler` container ships, and none of memory's workflows runs, either as n8n workflows (dropped, Revision 3) or as scheduler jobs. Memory ships with no scheduled maintenance. The README must say so as a known limitation; that README change is owed by Task 2.2, and this revision does not make it.
> - **Task 2.9, markdown-for-agents:** no `-markdown-for-agents` container and no `-browser` role image. It has no panel or navigation entry (an internal service: `docs/dashboard.md`, section What "single pane" means here, point 2), and only long-running compose services have a light, so it does not appear at all.
> - **Task 2.6, agent-economics:** no `-agent-economics` container. The Economics entry and panel keep their "Not installed in this build" view. The branch `task/2.6-agent-economics` is kept, unmerged. Task 2.4 does not wire it (open call 11).
> - **Task 3.6, settings page:** no `/settings` route. The Ollama URL is entered on the setup page (Task 3.3). The optional outside integrations stay off with their amber line (open call 12); SMTP alerts belonged to economics.
> - **Task 8.3's update banner:** no "Version X available" line and no registry check from `-front`. Task 8.3's release flow (release tags, the component bot pull requests, the weekly security rebuild) stays in release one, so Revision 3's "Auto-release" holds.
> - **Milestones 9 and 10 no longer wait for Milestone 7.** Revision 5's "Milestones 9 and 10 do not start until Task 7.0's gate has passed and the Code hardener panel is live" no longer holds. Revision 4's release guard (Task 9.1 refuses to publish without the login tests) still holds.
> - **Task 2.12** stays conditional, and in release one it has nothing to start on demand: both of its targets, codehardener's scanner and the Chromium-backed markdown-for-agents, are deferred.
> - `components.lock` keeps its agent-economics and markdown-for-agents entries: this revision changes no file but this plan and `docs/design.md`.
>
> **In release one, in priority order** (the owner's order, program plan section 13):
> 1. Task 2.2, memory in the stack.
> 2. Milestone 3, the dashboard, login and lights: Tasks 3.1 to 3.5.
> 3. Milestone 4, Claude Code inside with the conductor (conductor-kernel and conductor-dev), orchestrator, governance, validation-gate and context-guard plugins: Tasks 4.1 to 4.6, and the new Tasks 4.7 to 4.10, which start with Milestone 4.
> 4. Then Task 2.3 (compliance), Tasks 2.4, 2.5, 2.7, 2.8, 2.10 and 2.11, Milestone 5, Tasks 8.1 and 8.2, and Milestones 9 and 10.
>
> The ruling does not name Task 2.0 (align runtimes), Task 2.1 (first start, which every later task runs on) or Task 8.3's release flow. All three stay in release one. Task 2.0 is **deferred-with-record** (the owner, 2026-11-20: "Ship with overrides, recorded (Recommended)"): instead of the component releases this plan asks for, release one installs event-router v1.1.3, metrics-engine v1.3.0 and runtime-security v2.0.9 with the stack's overrides (`build/components/*.overrides`), listed in SECURITY.md, "Accepted for release one"; the three upstream PRs follow release one.
>
> **Count.** By the method of `docs/measurements.md` ("Remaining task count"): the 43 task headings of Milestones 2 to 10 before this revision, plus Task 2.0 (no heading), less Task 3.7 (not built) and Task 2.12 (conditional), make 42. Less the 11 deferred tasks (2.6, 2.9, 3.6, 6.1, 6.2, 6.3 and 7.0 to 7.4) leaves 31; Task 8.3 stays, without its banner. Plus Tasks 4.7 to 4.10 makes **35** (the headings now number 47). A task counts until it is merged on `main`. The program plan's "28 installer tasks remain of 45" (section 13) matches the tasks the ruling names, without Tasks 4.7 to 4.10 (2.2; 3.1 to 3.5; 4.1 to 4.6; 2.3, 2.4, 2.5, 2.7, 2.8, 2.10 and 2.11; 5.1 and 5.2; 8.1 and 8.2; 9.1 and 9.2; 10.1 to 10.3: 28). This count adds the four new tasks, Tasks 2.0 and 2.1, and Task 8.3's release flow. The program plan does not say where its 45 comes from. The estimate in `docs/measurements.md` is not re-done here.
>
> **New Milestone 4 tasks** (program plan section 12, "W5 amendment"): Tasks 4.7 to 4.10 below, one per row, each with the row's "done when" check. What this repo ships and tests, and what it consumes:
>
> | Task | Row | This repo ships and tests | Consumed from another repo | Not in this repo's release one |
> |---|---|---|---|---|
> | 4.7 | W2-11 | the managed-settings file in the workspace image, with the component allow-lists; the refusal tests | nothing, unless open call 1 picks the deny baseline | the policy compiler (W2-3) |
> | 4.8 | W2-13 | the `components.lock` bump; the refusal and dependency-removal tests in the workspace | governance-plugin: the destructive-action, credential-write and secret-output guards, armed by the plugin itself, each failure mode closed or accepted | none |
> | 4.9 | W2-15 | the `components.lock` bump; the hook armed in the workspace; the install tests | governance-plugin: the install-gate hook (new work there) | the row's other half, the cooldown setting in every repo's Dependabot file; this repo has no Dependabot file yet (Milestone 9 adds its dependency bots, Revision 2) |
> | 4.10 | W2-17 | the workspace container's egress allow-list and its tests | nothing | the CI runner's allow-list (its own repo, `bp-gha-runner`) and the recorded kernel-sandbox decision (program plan row W2-17, which extends W2-6 and W5-1) |
>
> Governance-plugin releases stay with the owner to merge and release (Revision 3, "Component repos"); the patch-release authority given on 2026-11-17 covers only memory, compliance and process-knowledge-mcp.
>
> **Superseded lines** (each marked in place below): Revision 2's `-browser`, markdown-for-agents, economics, scheduler and `codehardener-*` lines; Revision 3's runtime move for agent-economics, the `scheduler/` entry of its file tree, its Task 8.3 banner line, check 7 and the n8n line; Revision 4's "Not moved" entries for 3.6 and 8.3; Revision 5's "Code hardener in release one" and its Milestone 7 line; Revision 6's "Superseded lines" note and call 22; Revision 7 call 9's economics step; Revision 8's Milestone 6 line; "How long it takes"; Decisions 1, 3 and 4; the file structure's `scheduler/`; Tasks 2.4, 2.6, 2.9, 2.12, 3.4 and 3.6; Milestone 3's `/settings` route; Milestones 6 and 7; Task 8.3's banner; "Order and dependencies"; and the self-review's codehardener line. `plan.md:5` ("Q4 ship without codehardener") describes release one again. `docs/design.md` marks its own lines in its Revision 4 section. Superseded but not edited in this revision: `docs/dashboard.md` lines 152 and 157 (Milestone 7 ahead of the release; Code hardener in the first release) and `docs/measurements.md`'s count (Milestones 6 and 7 counted; Milestones 9 and 10 waiting for Milestone 7, lines 253, 255 and 277).
>
> **Open calls for the conductor.** None is decided here. Each goes to the spec check of the task it names, with these options.
> 1. **Task 4.7, what the managed-settings file holds.** W2-11 says "shipped with the deny baseline (extends W2-3)". But W2-1 (the deny baseline, governance-plugin `policy/deny-baseline.json`) and W2-3 (the managed-settings compiler) are not release-one rows, and the local governance-plugin checkout read on 2026-11-17 has no `policy/` directory. Options: (a) this repo writes the file with the component allow-lists only, and the baseline and the compiler join it when W2 lands; (b) the baseline ships in the same file now, which needs W2-1 released in governance-plugin first; (c) wait for W2-3's compiler, which pulls W2-3 into release one.
> 2. **Tasks 4.7 to 4.9, how a container test drives Claude Code without a subscription sign-in.** Task 4.6 is the only signed-in test, and it is manual. Required after review round 1: one end-to-end test per guard class (destructive action, credential write, secret output, package install) drives a prohibited action through Claude Code's real pre-execution hook dispatch in the workspace container and sees it refused. A test that calls a hook command directly and checks that its registration exists can pass while every guard is inert (a wrong event, matcher or dispatch), so it is never the only proof (removed after review round 1: the option that made it the CI proof; it may stay as an extra test). Still open: whether that dispatch can run without a sign-in, measured at the spec check at the pinned version. Options: (a) it can, and the end-to-end tests run in the container suite; (b) it cannot, and Task 4.6's signed-in smoke test becomes a mandatory release gate that includes those prohibited actions, which Task 9.1 enforces.
> 3. **Task 4.8, the destructive-action override.** In the local checkout, `guards/destructive_action_guard.py` lets a call through with `CONFIRMED_DESTRUCTIVE=1` "after the operator confirms". In the workspace the agent is untrusted (design, "Trust inside the container") and can set that variable itself. An environment variable or a file that the agent's user can write is never an authorisation. Options: (a) the shipped workspace has no override, and a refused action stays refused; (b) an override only through a separately authorised human approval, Milestone 5's web approver, which comes later in the order. Recommended: (a) until Milestone 5 provides that approval. (Removed after review round 1: the option that kept `CONFIRMED_DESTRUCTIVE=1` and accepted it in writing, since the agent can set it itself.)
> 4. **Task 4.8, where an accepted failure mode is written.** The row says each hook's failure mode is "closed or explicitly accepted"; the local checkout's `guards/README.md` lists all three guards as "fail open" and "None of them is armed by installing the plugin". Options: (a) governance-plugin's SECURITY.md, with the owner's words quoted in this plan; (b) governance-plugin's docs only.
> 5. **Task 4.9, which commands are installs.** The row names no package manager. The spec check lists the ones present in the shipped workspace image, and the hook covers each. Options for an install by a manager not on that list: (a) refused; (b) let through and logged.
> 6. **Task 4.9, where the allow-list lives.** The agent must not be able to widen it. Settled after review round 1 (removed: the option of a per-project allow-list in `/work`, which `bp`, and so the agent, can write): the allow-list, the lock the hook checks, the hook's own files and Task 4.7's managed-settings file live outside anything the agent's user can write. They are root-owned, in the image or on a read-only mount, never under `/work`, and cannot be replaced by a rename, by replacing a parent directory or through a symbolic link. Still open: (i) how a project's own lock file, which lives in `/work`, reaches such a location; options: (a) it does not, and only the lock and allow-list shipped in the image count; (b) only through a copy made after a separately authorised human approval (Milestone 5). (ii) Task 4.2 installs the plugins as `bp` under `/data/claude`, which `bp` owns; the spec check records how the install-gate hook runs from a root-owned copy instead, and whether the same applies to Task 4.8's guards.
> 7. **Task 4.10, the mechanism.** The workspace today joins only the `internal: true` network `work` (Task 1.8), so it reaches no outside host. Milestone 4 is the first to need some: Anthropic's installer and the user's sign-in (Task 4.1), the user's Ollama (validation-gate's judge, Task 4.3) and Task 4.9's registry lookups. Options: (a) the workspace stays on internal networks and reaches outside hosts only through an egress proxy in its own container that holds the allow-list (no added capability; a tool that ignores the proxy has no route out); (b) packet filtering inside the workspace container, which needs `NET_ADMIN` and so conflicts with "no added capabilities" (Global Constraints) unless the owner rules otherwise; (c) firewall rules on the host or in Docker's own configuration, which change the user's machine and differ between Docker Desktop and Linux. The list's entries are measured at the spec check (what the pinned installer and the sign-in actually reach, the Ollama URL from setup, the registries); this plan names no host.
> 8. **Task 4.10 against Task 4.1, order.** Options: (a) Task 4.10 lands before or with Task 4.1, so the workspace never has an unlisted route out; (b) Task 4.1 opens a route that Task 4.10 narrows later.
> 9. **Tasks 4.9 and 4.10, fixture or live hosts in the tests.** The checks need a package that does not exist, a package published yesterday, an unlisted public host and a listed one. Options: (a) fixtures inside the test project (a registry and hosts on a test network, as Task 2.2 uses a stub Ollama), repeatable without the internet; (b) the real public registries and hosts, which need the network in every run and a package exactly one day old on the day of the run.
> 10. **Milestones 3 and 4 now come before Tasks 2.3 and 2.10.** Tasks 3.3 (bpcd's TOTP QR), 3.4 (the bpcd portal and docs-portal), 4.3 (compliance's hooks, process-knowledge-mcp), 4.5 (the compliance ingest token) and 4.7 (their MCP entries) name compliance, docs-portal and process-knowledge-mcp. Options: (a) each of those tasks covers what is in the stack when it runs, and Tasks 2.3 and 2.10 add their own entries and tests to it; (b) those parts wait until Tasks 2.3 and 2.10 land.
> 11. **Task 2.4 without agent-economics.** Options: (a) `ECONOMICS_EVENTS_URL` stays unset, and the spec check confirms that event-router runs without it and that nothing reads red for a service that does not ship; (b) the economics bridge is taken out of event-router's configuration in the stack until release two.
> 12. **No settings page.** The design's line for an integration that is off says "to turn on, enter X on the settings page", and Task 3.6 was the only place to change the Ollama URL after setup. Options: (a) in release one the amber line says the integration cannot be turned on in this release, and no fix line points at a settings page (Task 3.5's Ollama fix line included); (b) a release-one task gains another way to turn an integration on or change the Ollama URL (none is planned).
> 13. **The version line.** Revision 6, call 22 put the version line with Task 8.3, which built it beside the banner. Options: (a) no version line in release one; (b) Task 8.3 shows the running version (Task 8.1's `/state/version`) without the banner.

# bulletproofsoftware All-in-One Container Implementation Plan

> **Execution (the owner, 2026-11-08): the conductor runs this plan** (`/conductor-dev:conduct` in this repo, enabled in `.claude/settings.json`). This replaces the earlier subagent-driven choice. Its intent block comes from design §3.6 Intent Engineering. Done so far: Task 0.1 Steps 1 and 2.
>
> **For agentic workers:** Implement this plan task by task. Dispatching a fresh subagent per task, with a reviewer after each, is recommended; executing inline yourself is the alternative. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One private, multi-arch Docker image, run as one container named `bulletproofsoftware`, that starts every Bulletproof service and Claude Code with all six plugins. A user goes from `docker run` to using everything after a three-input setup page.

**Architecture:**
- An Ubuntu 24.04 image with s6-overlay supervising Postgres+pgvector, Qdrant, Valkey, every Bulletproof service and a small home/setup app.
- Caddy is the only published listener (127.0.0.1:8080). It routes by path and asks the home app to authorise every browser request.
- First start generates all secrets into `/data`, runs every init and migration, and serves only `/setup` until the user finishes.

**Tech Stack:**
- Docker buildx (linux/amd64, linux/arm64), Ubuntu 24.04, s6-overlay v3, Caddy 2.
- PostgreSQL 16 with pgvector, Qdrant, Valkey.
- Python 3.12 and 3.14 via uv, Node 22 and 26.
- Home app: Python 3.12, FastAPI, server-rendered Jinja templates, `pyotp`, `argon2-cffi`.
- Browser terminal: ttyd.
- Tests: pytest, both unit tests and container tests that drive `docker` via subprocess.
- CI: GitHub Actions publishing to ghcr.io.

**Spec:** [docs/design.md](design.md). Read it with this plan. Its sections "Anti-goals", "Security requirements" and "Definition of done" bind every task.

## How long it takes

The duration is **unknown**. Nothing comparable has been built in this stack, so there is no rate to project from. The one measured reference is the 19-repo release, which took about 9 days from fix rounds to published (dogfood branch 2026-10-29 to 2026-11-07); this is different work.

Milestone 1 ends with a measured rate (tasks done per day, plus the image build time). After Milestone 1, the progress report converts the remaining task count into a real estimate. (Revision 9: the remaining count for release one is now 35 tasks, without the deferred ones and with Tasks 4.7 to 4.10; see Revision 9, "Count". The estimates in `docs/measurements.md` were made before Revision 9 and count Milestones 6 and 7; they are not re-done here.)

## Decisions this plan assumes

These are the design's five open questions, with the recommended answers this plan is written to. Each milestone notes what changes if the owner picks an alternative.

> [!success] Chosen (the owner, 2026-11-07 and 2026-11-08): the recommended answer for all five. Every *Alternative* below is **dropped**, so Milestone 11 and Task 3.7 are not built.

1. **n8n:** replaced by a built-in scheduler (Milestone 6). (Revision 9: Milestone 6 is deferred to release two; release one has neither n8n nor a scheduler, and memory ships with no scheduled maintenance.)
   - *Alternative "n8n embed licence":* Milestone 6 becomes "bundle n8n and import the workflows", which is smaller.
   - *Alternative "user brings n8n":* Milestone 6 becomes "connect to an external n8n" plus an amber light.
2. **One person per install** in version 1. *Alternative "team":* adds Milestone 11 (accounts, per-user terminal and sign-in, approval by someone else). It also changes Task 3.2 (users table) and Task 5.2 (approver identity).
3. **Target machine:** a 16 GB Apple Silicon laptop with Docker given 8 GB. If Task 1.6's measurement exceeds that once everything is in, Task 2.12 makes codehardener's scanner and Chromium start on first use. (Revision 9: neither is in release one.)
4. **codehardener:** if it slips, version 1 ships without it. *Alternative "wait":* Milestone 7 moves onto the critical path before Milestone 10. (Revision 5 put Milestone 7 into release one; Revision 9 takes it out again, by the owner's ruling of 2026-11-17 rather than a slip.)
5. **Remote access:** none built in for version 1; the README documents an SSH tunnel. *Alternative "in v1":* adds Task 3.7 (domain, TLS on 80/443, stricter login limits) and changes acceptance check 11.

## Global Constraints

- Image name `ghcr.io/bulletproofsoftware-ai/bulletproofsoftware`. The container name in every doc and test is `bulletproofsoftware`.
- Platforms `linux/amd64` and `linux/arm64`. The build fails on any other `TARGETARCH`; it never silently falls back to amd64.
- Only Caddy is published, as `127.0.0.1:8080:8080`. Every other listener binds to 127.0.0.1 inside the container. (Revision 8: each service binds 127.0.0.1 in its own container; that container's gateway, `stack-gateway`, is its one listener on the `internal` network, relay `:8180` and health `:8099`, and accepts only the peers its `BP_GATEWAY_ALLOW` names.)
- No Docker socket, no `--privileged`, no host network, no added capabilities.
- Nothing runs as root after start. Each service has its own user. The terminal user is `bp`, and the home app runs as user `bphome`. (Revision 8: this holds per container. Each service runs in its own container as its own uid, from the uid table `images/python-services/rootfs/opt/bp/etc/services` for the Python image, and the Node and browser images likewise; `front` keeps Caddy and the home app together on 7200 until Milestone 3's spec check, Revision 6 call 3.)
- All persistent state lives under `/data`, a named volume. Secrets live in `/data/secrets/<service>/`, mode 0600, owned by that service's user.
- Generated secrets are random, at least 32 bytes, per install.
- Each service refuses to start if a secret equals a known placeholder. The list is in `rootfs/opt/bp/etc/placeholders.txt`.
- No metered Anthropic API key anywhere. `ANTHROPIC_API_KEY` stays empty. Claude Code uses the user's own subscription sign-in.
- Claude Code is installed at first start from Anthropic's official installer, at the version pinned in `components.lock`. It is never copied into the image.
- Ollama is external. Its URL is set on the setup page and never defaulted to a host IP.
- Nothing from the owner's private setup appears in the image: no personal hostnames, home paths, chat ids, vault paths or notes. The exact patterns live in the scrub-gate configuration, outside this repo.
- Every pinned version obeys the 14-day cooldown (published at least 14 days before it is pinned) and is pinned by version plus checksum or digest. First-party components in `components.lock` are exempt from the cooldown (Revision 3).
- Commits in the new repo use identity `bulletproofsoftware-ai <opensource@bulletproofsoftware.ai>` and are pushed with the bulletproofsoftware-ai credential. Explicit pathspecs only.

## Review Focus

These failure modes are implied by the spec but no feature test exercises them. Each line names the owning task, which carries the pinning test.

1. **The container is stopped or crashes in the middle of first start.** The next start must resume or redo the unfinished steps without losing or duplicating anything, and never open the front door half-initialised. *Owner: Task 2.1, test `test_first_start_resumes_after_kill`.*
2. **Ollama becomes unreachable, or its model is removed, after setup.** Affected features degrade with an amber light and a one-line fix; nothing crash-loops. *Owner: Task 3.5, test `test_ollama_down_turns_amber_not_crash`.*
3. **An older image is started on a newer `/data` (a downgrade).** It must refuse with a clear message and change nothing. *Owner: Task 8.1, test `test_downgrade_refused_and_data_untouched`.*
4. **Docker has too little memory and a service is OOM-killed.** The supervisor must not hide a crash loop: the light turns red with "out of memory", and `bp status` says so. *Owner: Task 2.11, test `test_oom_killed_service_reported`.*
5. **The user mounts a host folder (bind mount) instead of a named volume.** Start prints a warning on the setup page and in the logs, because SQLite WAL over Docker Desktop file sharing corrupts databases (event-router `docker-compose.yml:3-7`). *Owner: Task 1.4, test `test_bind_mount_warns`.*

---

## File structure (new repo `BulletproofSoftwareAI/bulletproofsoftware`)

```
Dockerfile                         # multi-stage; one stage per runtime + final
components.lock                    # TOML: component -> repo, tag, commit, build script
build/
  fetch_components.py              # clones each component at its lock commit, verifies sha
  check_arch.sh                    # fails unless TARGETARCH in {amd64, arm64}
  components/<name>.sh             # installs one component into /opt/bp/<name>
rootfs/                            # copied into / of the image
  opt/bp/services/<svc>/           # one dir per service: run, data/check (Revision 8; no s6)
  opt/bp/etc/services              # "<service> <uid>": one user per service (Revision 8)
  etc/caddy/Caddyfile
  opt/bp/bin/bp                    # CLI: status | backup | restore | doctor
  opt/bp/etc/placeholders.txt      # known placeholder secrets, one per line
  opt/bp/lib/firststart/           # first-start steps, one script per step, idempotent
home/                              # home + setup app (package bphome)
  bphome/{app,auth,setup,health,approvals,secrets_store,settings,trust}.py
  bphome/templates/*.html
  tests/
scheduler/                         # built-in scheduler replacing n8n (package bpsched); release two (Revision 9)
  bpsched/{runner,registry}.py
  bpsched/jobs/<job>.py
  tests/
tests/container/                   # pytest; starts real containers from the built image
  conftest.py                      # fixtures: image tag, fresh volume, running container
  test_*.py
.github/workflows/release.yml
README.md
docs/design.md  docs/plan.md  docs/operating.md
```

Interfaces shared across tasks:
- **Health contract.** Every service directory has `data/check` (Revision 8: `/opt/bp/services/<svc>/data/check`), an executable that exits 0 when the function works, 1 when it's broken and 2 for "degraded (amber)", printing one line of reason. The home app and `bp status` both run these checks. (Revision 8, as built in step A: each container's gateway runs one verdict, that the current child has settled, its service's check passes and the relay probe in `data/probe` reaches the service through the gateway's own relay; `GET /healthz`, `/healthz/child` and `/healthz/services` answer from it, and the Docker health check asks `GET /healthz` through the gateway's self-check, never running the service's check itself. A check sends a credential only to a fixed endpoint, never one the environment chooses.)
- **Secrets contract.** `/opt/bp/lib/secret <service> <name>` prints the secret, generating it if absent. It refuses if the value is in `placeholders.txt`. Only the service's user can read it, and so only that user can run this for it.
- **First-start contract** (Revision 7). Every-start steps, `/opt/bp/lib/firststart/NN-<step>.sh`, run in order in `init` on every start, unmarked, and each is idempotent. Store steps, `/opt/bp/lib/firststart-stores/NN-<name>.sh`, run in order in `firststart` (`init stores`), once each, and must be safe to repeat from any point. Each writes `/state/firststart/<name>.done` on success; an optional `NN-<name>.check` that fails makes its marker stale.
- **State flags** (Revision 7: the `state` volume). `/state/version` holds the image version that last ran migrations. `/state/setup-complete` is written by the home app when setup finishes.

---

## Milestone 0: decisions and repo

### Task 0.1: The owner answers the five open questions; the repo is created

**Files:**
- Create: `README.md` (one paragraph plus "under construction"), `components.lock`, `docs/design.md`, `docs/plan.md` (the design and this plan)

**Interfaces:**
- Produces: `components.lock` format, a TOML table per component:
  ```toml
  [components.event-router]
  repo = "BulletproofSoftwareAI/bulletproof-event-router"
  tag = "<release tag>"
  commit = "<40-hex>"
  build = "build/components/event-router.sh"
  ```

- [x] **Step 1 (done 2026-11-08):** Record the owner's five answers in the design note and in memory. Mark the alternatives in this plan as chosen or dropped.
- [x] **Step 2 (done 2026-11-08):** Create the private repo `BulletproofSoftwareAI/bulletproofsoftware`, push the first commit with the files above, and verify with `gh api repos/BulletproofSoftwareAI/bulletproofsoftware --jq .private`. Expected: `true`.
- [ ] **Step 3:** Fill `components.lock` with the 17 components' current release tags and their peeled commits (Revision 3: codehardener and `.github` are not in it). Verify with `python3 build/fetch_components.py --verify-only`; expected: `all N commits resolve`.

---

## Milestone 1: image skeleton (detailed; ends with the measured rate)

The deliverable is an image that builds for both architectures and starts the stores plus one real service (event-router) under s6 behind Caddy, with container tests and measured size and RAM.

### Task 1.1: Container test harness

**Files:**
- Create: `tests/container/conftest.py`, `tests/container/test_harness.py`

**Interfaces:**
- Produces fixtures:
  - `image() -> str`, read from the `BP_IMAGE` env var with default `bulletproofsoftware:dev`;
  - `fresh_volume() -> str`, which creates a named volume and removes it after the test;
  - `container(fresh_volume) -> Container`.
- The `Container` object provides:
  - `.exec(cmd: list[str], user: str = "root") -> CompletedProcess`;
  - `.http(path: str) -> (status: int, body: str)` against `127.0.0.1:<published port>`;
  - `.wait_ready(timeout_s: int = 300)`.
- It runs `docker run -d --name bp-test-<uuid> -p 127.0.0.1::8080 -v <vol>:/data <image>`.

- [ ] **Step 1: Write the failing test.** `test_harness.py::test_container_starts_and_stops`: start, `wait_ready`, then `docker inspect` shows `Running=true`. After the fixture tears down, the container and the volume are gone.
- [ ] **Step 2:** Run `pytest tests/container/test_harness.py -v`. Expected: FAIL (there is no image yet).
- [ ] **Step 3:** Implement the fixtures in `conftest.py`. `wait_ready` polls `GET /healthz` on the front door until 200 or the timeout.
- [ ] **Step 4:** Commit: `git add tests/container/conftest.py tests/container/test_harness.py && git commit -m "test: container harness"`.

### Task 1.2: Base image, architecture guard, runtimes

**Files:**
- Create: `Dockerfile` (stages `base`, `runtimes`, `final`), `build/check_arch.sh`
- Test: `tests/container/test_runtimes.py`

- [ ] **Step 1: Write the failing tests.**
  - `test_runtimes_present`: inside the container, `python3.12 --version` starts with `Python 3.12.`, `python3.14 --version` starts with `Python 3.14.`, `/opt/node22/bin/node --version` starts with `v22.`, and `/opt/node26/bin/node --version` starts with `v26.`.
  - `test_build_refuses_unknown_arch`: `docker buildx build --platform linux/riscv64 .` exits non-zero, with `unsupported TARGETARCH riscv64` in its output.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Write the Dockerfile:
  - base `ubuntu:24.04` pinned by digest;
  - `build/check_arch.sh` as the first `RUN` of every stage that downloads binaries;
  - uv installing Python 3.12 and 3.14;
  - Node 22 and 26 from nodejs.org tarballs, checked against their published SHA-256 per architecture.
- [ ] **Step 4:** Run `docker buildx build --platform linux/amd64,linux/arm64 -t bulletproofsoftware:dev .`, then the tests. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 1.3: Supervisor and stores with readiness

**Files:**
- Create: `rootfs/etc/s6-overlay/s6-rc.d/{postgres,qdrant,valkey}/` (`type`=longrun, `run`, `data/check`), plus the `user` bundle listing them
- Test: `tests/container/test_stores.py`

**Interfaces:**
- Produces:
  - Postgres on `127.0.0.1:5432` with the pgvector extension available, data in `/data/postgres`, superuser password from `secret postgres superuser`;
  - Qdrant on `127.0.0.1:6333` with an API key from `secret qdrant api-key`, data in `/data/qdrant`;
  - Valkey on `127.0.0.1:6379` with `requirepass` from `secret valkey password`, AOF in `/data/valkey`.

- [ ] **Step 1: Write the failing tests.**
  - `test_stores_ready`: each `data/check` exits 0.
  - `test_pgvector`: `psql -c "CREATE EXTENSION IF NOT EXISTS vector"` succeeds.
  - `test_qdrant_requires_key`: an unauthenticated request to `/collections` returns 401.
  - `test_valkey_requires_auth`: `PING` without auth returns `NOAUTH`.
  - `test_stores_not_root`: the `ps -o user=` of each store is not `root`.
  - `test_internal_ports_loopback_only`: `ss -ltn` lists 5432, 6333 and 6379 only on `127.0.0.1`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement the s6 services. tini is PID 1, then `/init` from s6-overlay. Each `run` script drops to the store's own user with `s6-setuidgid`.
- [ ] **Step 4:** Rebuild and run. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 1.4: Secrets helper, placeholder refusal, bind-mount warning

**Files:**
- Create: `rootfs/opt/bp/lib/secret`, `rootfs/opt/bp/etc/placeholders.txt`, `rootfs/opt/bp/lib/firststart/00-volume-check.sh`
- Test: `tests/container/test_secrets.py`

**Interfaces:**
- Produces `secret <service> <name>` as described in the Secrets contract.
- `placeholders.txt` seed values:
  - from memory: `changeme-governance-key`, `changeme-webhook-key`, `changeme-encryption-key`, `bpm-dev-local-key-change-me`, `memory`;
  - from codehardener: `dev-secret-change-in-production`, `dev-internal-key-change-in-production`, `codehardener_dev`;
  - generic: `changeme`, `password`, `admin`.

- [ ] **Step 1: Write the failing tests.**
  - `test_secret_generated_once`: two calls return the same value, of length at least 43 (32 bytes in base64url), and the file is mode `0600`.
  - `test_placeholder_refused`: write `changeme-governance-key` into a secret file; `secret memory governance-key` exits 3 with `placeholder secret refused`.
  - `test_secret_unreadable_by_other_users`: run as `bp`, reading `/data/secrets/postgres/superuser` fails with permission denied.
  - `test_bind_mount_warns`: start with `-v $(mktemp -d):/data`; the logs contain `WARNING: /data is a bind mount`.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement `secret` in POSIX sh, using `head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '='`. It creates the file with `umask 077` and runs as the owning user. The volume check compares `/proc/self/mountinfo`'s fstype and source for `/data` and warns on bind mounts.
- [ ] **Step 4:** Rebuild and run. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 1.5: First real service (event-router) behind Caddy

**Files:**
- Create: `build/fetch_components.py`, `build/components/event-router.sh`, `rootfs/etc/s6-overlay/s6-rc.d/event-router/`, `rootfs/etc/caddy/Caddyfile`, `rootfs/etc/s6-overlay/s6-rc.d/caddy/`
- Test: `tests/container/test_event_router.py`

**Interfaces:**
- Consumes the `components.lock` entry `event-router`.
- Produces:
  - event-router on `127.0.0.1:8085`, token from `secret event-router token`, DLQ at `/data/event-router/dlq.sqlite`;
  - Caddy on `:8080` routing `/api/event-router/*` to it, plus `GET /healthz` returning 200 when every `data/check` passes.
- `fetch_components.py <name>` clones the repo at the lock commit and fails unless `git rev-parse HEAD` equals the lock.

- [ ] **Step 1: Write the failing tests.**
  - `test_event_router_health`: `GET /api/event-router/health` gives 200.
  - `test_event_router_requires_token`: posting an event without the token is rejected; with the token from `secret`, it is accepted.
  - `test_only_8080_published`: `docker port` lists only 8080.
  - `test_fetch_refuses_wrong_commit`: `fetch_components.py` with a tampered lock commit exits non-zero.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement. event-router gets its own venv on Python 3.12, built from the locked commit.
- [ ] **Step 4:** Rebuild for both architectures, then run. Expected: PASS.
- [ ] **Step 5:** Commit.

### Task 1.6: Measure, and convert to an estimate

**Files:**
- Create: `docs/measurements.md`

- [ ] **Step 1:** Record per architecture:
  - image size (`docker image inspect --format '{{.Size}}'`);
  - cold build time (from the CI log or a local `time`);
  - idle RAM after `wait_ready` (`docker stats --no-stream`);
  - start-to-ready time.
- [ ] **Step 2:** Record tasks done and calendar days spent on Milestones 0 and 1. Compute the rate, apply it to the remaining task count (Milestones 2 to 10), and write the estimate with the measured inputs next to it.
- [ ] **Step 3:** Send the owner the estimate, with the numbers. Commit `docs/measurements.md`.

---

## Milestone 2: every service inside, with first start

The steps in each task follow Milestone 1's pattern: failing container test, implement, pass, commit. Each component task:
- adds `build/components/<name>.sh`, its service directory `/opt/bp/services/<name>/{run,data/check}` and a Caddy route (Revision 8: no s6 service; `handle_path /api/<name>/*` goes to `<name>:8180`);
- adds its secrets through `secret`, its user (a row in the image's `services` table), its own container (a compose block on the `x-python-service` anchor) and its data volume at `/data/<name>`;
- is tested by `tests/container/test_<name>.py` with at least: health check OK, auth enforced, the service runs as its own user, it sees only its own secrets, and its listener is loopback-only (reachable only through its gateway, from the peers its allow-list names).

Revision 8's step B checklist (`_handoff/2026-11-15/spec-rev8-one-container-per-service.md`, call 10) lists every row each component task adds.

Where a component repo needs a change, the task makes that change in the component repo first. It's released with its own tag, and `components.lock` is bumped.

### Task 2.1: First-start runner

Revision 7's calls are this task's spec; this text summarises them.
- `bin/init stores` runs in the second one-shot, `firststart` (internal network only; it waits for `init`, Postgres and Qdrant). It runs `lib/firststart-stores/NN-<name>.sh` in order, once each:
  - the marker `/state/firststart/<name>.done` is written atomically after the step exits 0;
  - a marked step is skipped unless its `NN-<name>.check` exits non-zero; the marker is then stale and the step runs again;
  - every event is one line of `/state/firststart/log`.
- The four every-start steps in `lib/firststart/` stay unmarked, in `init`.
- `front` stays closed until first start completes: `python-services` waits for `firststart` completed successfully, and `front` waits for `python-services`. (Revision 8: `front` waits for `init` and `firststart` completed itself, and for no service.) The progress page is Task 3.1's.
- The first store steps are `10-postgres-health-role` (creates or reconciles `bp_health`, with pg8000 from `images/init/requirements.txt`) and `20-qdrant-health-collection` (creates the `bp_health` collection).
- Tests:
  - `test_first_start_runs_each_step_once`;
  - `test_first_start_resumes_after_kill` (Review Focus 1): the kill lands inside a real step (Revision 7, calls 12, 15 and 17). After the next `up`, every step ends done exactly once, with one role and one collection;
  - `test_postgres_health_role_reconciled` and `test_qdrant_collection_restored_after_volume_replaced`;
  - the runner's offline tests in `tests/unit/test_init_scripts.py`, and `tests/container/test_scripts_busybox.py::test_runner_stores_mode_under_busybox_ash`.

### Task 2.2: memory (MCP server, governance HTTP, dashboard)

- MCP server on Node 26 at `127.0.0.1:5681`. Dashboard on Python 3.14, routed at `/memory`.
- Postgres database `memory` (pgvector) and the Qdrant collections via memory's `init/run-init.sh`, as first-start step `20-memory-init.sh`.
- `OLLAMA_URL` comes from settings and is empty until setup. `QDRANT_URL` is `http://127.0.0.1:6333` with the key. The graph tier is off (no Memgraph).
- **Change in the memory repo:** refuse to start on any `placeholders.txt` value (today the defaults are accepted).
- (Revision 9: **README change owed by this task.** The README states, as a known limitation, that memory ships with no scheduled maintenance in release one: none of memory's workflows runs, because the scheduler, Milestone 6, is release two.)
- Tests:
  - `test_memory_store_recall_roundtrip`, run after setup with a stub Ollama in the test harness that returns fixed embeddings;
  - `test_memory_refuses_placeholder`.
- **As built (Revision 8, step B, 2026-11-16). Waited for the memory release, v1.1.20 (M1, 2026-11-17); M1 to M14 are built.** Revision 8 gives Task 2.2 three containers: `memory` (the governance HTTP server, on the Node role image `-node-services`, uid 7500, secret group 7009, `127.0.0.1:5681`), `memory-dashboard` (on `-python-services`, uid 7106, secret group 7010, `127.0.0.1:8092`) and memory's Node store setup as a second one-shot (owner, 2026-11-15). None of them can start correctly from memory v1.1.19 (`5ad44a5`), the release `components.lock` pins:
  - `memory` reads `QDRANT_API_KEY`, `GOVERNANCE_API_KEY` and `CLAUDE_MEMORY_PG_PASSWORD` only from the environment, starts only when `dist/index.js` is `argv[1]` (no exported `start()`), always publishes to Rekor (`REKOR_URL` defaults to `rekor.sigstore.dev`, no switch), and its proof engine only reads an Ed25519 key pair it cannot make (nothing in the stack has openssl; the paths default into the read-only package directory);
  - `memory-dashboard` reads `SESSION_SECRET`, `MEMPG_PASSWORD` and `QDRANT_API_KEY` only from the environment, has no read-only panel token, and always probes Memgraph (`MEMGRAPH_HOST`, default `host.docker.internal:7687`; no switch);
  - the setup's `bulletproof-memory-init` is not in that release; its only initialiser, `init/run-init.sh`, needs bash, curl, jq and openssl and puts the Qdrant key in argv.

  Every way around these (a secret in the environment, a launcher that fakes `argv[1]`, a `REKOR_URL` that leads nowhere, a port of `run-init.sh`) bridges around a missing component change, which the owner ruled out. So compose has no memory container and nothing of them is half-wired. `tests/unit/test_memory_waits_for_release.py` pins that state and this list. It fails when the lock moves. There is no switch. (2026-11-17: v1.1.20 carries every change above; the pieces below are built, and the waits test is retired in the last commit of the series, its standing checks moved to `tests/unit/test_memory_in_stack.py`.)

  Built here, independent of memory's code:
  - `build/wolfi-node.lock`: Node 26 (`nodejs-26=26.12.1-r2`) on top of `build/wolfi-python.lock`, through the installer's further-lock mechanism (Task 2.10), because the owner's answer 3 puts the one Python in the Node image. The installer checks `node --version`. A throwaway build of both locks on the pinned base printed "42 packages installed as locked; Python 3.14.8, node v26.12.1" on linux/arm64 and linux/amd64 (2026-11-16). Re-pinned 2026-11-25 to `nodejs-26=26.13.1-r0` for CVE-2026-123863, with ICU 79 (`docs/base-images.md`, "Re-pin of nodejs-26 (2026-11-25)"). Re-pinned 2026-12-18 to `nodejs-26=26.15.1-r0` under the owner's cooldown exception of 2026-12-18 for CVE-2026-143941/2/3/5/8 (v1.0.5; `docs/base-images.md`, "Re-pin of nodejs-26 (2026-12-18)").
  - `build/check_npm_cooldown.py`, the 14-day cooldown for a Node component's npm packages (`record` by hand, `verify` offline in the builder stage).

  The old branch's commits named below stay reachable from `backup/2.2-memory-pre-rev8`. Each piece below is written test first. In order:
- **M1 The lock bump that unblocks the task.** In `components.lock`, `[components.memory]`: `tag` becomes the release that contains memory's `feat/stack-integration` (head `41b548b` on 2026-11-16; its CHANGELOG's "Unreleased" section), and `commit` that tag's peeled commit. `repo` and `containers` stay. Nothing else is bumped in the same commit.
- **M2 The `-node-services` role image.** `images/node-services`, on the stack's Wolfi base by digest:
  - `install_wolfi_python.sh wolfi-python.lock wolfi-node.lock`, then pip removed as in `-python-services`. No npm, npx, corepack, yarn or pnpm at runtime.
  - The gateway, its self-check, `libexec/run-bounded` and `bin/healthcheck` are taken from `images/python-services/rootfs` through a named build context: one source, no copy under `images/node-services`. A test pins that the Dockerfile copies exactly those files from there.
  - The same `/opt/bp/services/<svc>/{run,data/check,data/probe}` layout and an `opt/bp/etc/services` table in the 7500 range, built with the same rules. `ENTRYPOINT` is the gateway.
  - `BP_NODE_SERVICES_IMAGE` in `dev.env`, `build/check_images_lock.py` and the compose rules (`OWN_ROLES`, `ROLE_BUILDER`, with `memory` the builder). `tests/container/test_images.py` `REQUIRED` gains `{"python", "node"}`.
  - Not the old branch's `node-gateway` or s6: the owner ruled one gateway, in Python.
- **M3 memory's install.** A builder stage stages `packages/mcp-server` at the lock commit (refusing any other commit, as `event-router.sh` does) and runs `check_npm_cooldown.py verify` against a committed record of its `package-lock.json`. It then runs `npm ci --ignore-scripts`, builds with `tsc`, prunes to production, and copies only `dist/`, `db/` and the production `node_modules` into the image. npm exists only in that stage. (As built, 2026-11-17: `better-sqlite3`, the proof engine's native addon, gets its binding from its own GitHub release asset, pinned by size and sha256 in `build/third-party.lock` and fetched by `build/fetch_verified.py` in the builder only, because `--ignore-scripts` builds none; conductor's ruling, `docs/base-images.md`. From better-sqlite3 13.0.0 the binding is the Node-API prebuild inside its npm package: the pin is that package's registry tarball, and npm's copy must be byte-identical to the pinned one.)
- **M4 The `memory` container.** On the Node image, uid 7500, `/secrets/memory` (group 7009), relay `8180:5681`, `BP_GATEWAY_ALLOW: front`, stdin `/dev/null` (a daemon serving only the governance HTTP).
  - Credentials only as `*_FILE`: `GOVERNANCE_API_KEY_FILE`, `CLAUDE_MEMORY_PG_PASSWORD_FILE` and `QDRANT_API_KEY_FILE`, all named in `BPM_REQUIRED_VARS`.
  - `REKOR_ENABLED=false`. `PROOF_STATE_DIR` on the volume `memory-data` at `/data/memory` (owner 7500:7500 0750; `memory` is its one writer; rows in `volume-owners` and `volume-mounts`, init's read-only mount). `QDRANT_URL=http://qdrant:6333`. `OLLAMA_URL=http://front:11434` (M10).
  - Started through the exported `start()` or the bin (memory's ADMINISTRATOR.md, "Launching the server without secrets in the environment").
  - `data/check`. A `data/probe` whose `contains` marker only memory's unauthenticated answer holds (to read from the release).
  - DEPENDS: init done, postgres and qdrant healthy, firststart done, memory-setup done.
  - As built (2026-11-17): `libexec/memory-serve` reads the three credentials through
    `/opt/bp/lib/secret` (the reader and the placeholder list), then execs
    `node /opt/bp/memory/dist/index.js` with stdin `/dev/null` and an environment built only
    from constants: the three `*_FILE` paths, `BPM_REQUIRED_VARS`, `REKOR_ENABLED=false`,
    `PROOF_STATE_DIR=/data/memory`, `qdrant:6333`, `postgres:5432` (role and database
    `memory`), `OLLAMA_URL`/`OLLAMA_HOST` `http://front:11434`, `127.0.0.1:5681`,
    `RERANK_ENABLED=false`. Nothing of its own environment is passed on, and the reader runs
    with `PATH` alone, so no variable (`BP_SECRET`, `BP_PYTHON`, a proxy, the resolver's,
    `NODE_OPTIONS`) chooses a script, an interpreter or a destination. The probe is the
    bridge's unauthenticated `401 {"error":"Unauthorized"}`. memory gets no Caddy route.
    `memory`'s directory: `pg-password`, `governance-key` (generated) and the copy
    `qdrant-api-key`. Volume `memory-data` (7500:7500 0750).
- **M5 First-start step `30-memory-postgres`.** In the init image, the superuser's part (ADMINISTRATOR.md, "Superuser prerequisite"): role `memory` (NOSUPERUSER, NOCREATEDB, NOCREATEROLE), database `memory` owned by it with no rights for PUBLIC, and the extensions `pg_trgm`, `vector`, `pgcrypto` and `btree_gin`.
  - Start from the old branch's 8db730e and 4c98553, brought to Task 2.1's review fixes: a constant endpoint, secrets only from files, no password text for the statement loggers, and role drift fails `--check`.
  - The copy `memory pg-password firststart` goes in `etc/shared-secrets`.
  - The First start light picks the step up from the init image's step list.
- **M6 The `memory-setup` one-shot.** On the Node image, `restart: "no"`, after firststart and before memory and memory-dashboard.
  - It runs `bulletproof-memory-init postgres`, then `qdrant`. Each is checked with `--check` first and again after the run. `BPM_INIT_ALLOWED_HOSTS=postgres,qdrant`, and the credentials go only as `*_FILE`.
  - The old branch's launcher (`images/node-services/rootfs/opt/bp/libexec/memory-init`, becdf8e) is the starting point.
  - Its uid and secret directory are the conductor's to allocate: call 2 has no row for it. The least-privilege form is its own uid and directory `memory-setup`, holding copies of `memory pg-password` and `qdrant api-key`, so the setup never sees the governance key. The other form, sharing memory's 7500 and directory, makes `SHARED_UID` grow.
  - It joins `EXEMPT` in the lights.
  - As built (2026-11-17, conductor's allocation): uid **7502** from a new one-shots table
    in the Node image (`opt/bp/etc/oneshots`: no gateway child, no relay probe, no service
    directory; the build creates its user and checks its launcher), secret group **7017**
    and directory `memory-setup` holding only the copies `memory-pg-password` and
    `qdrant-api-key`. Its entrypoint is `libexec/memory-setup`; per store, `--check` 0 skips
    the apply, 1 applies and checks again, any other status stops it; its exit status is
    the initialiser's. compose disables its health check (a one-shot).
- **M7 First start covers the one-shot.** memory's `data/check` runs the initialiser's `--check` for both stores. So memory's light stays red until setup is complete, even when memory is started by hand after a killed memory-setup; `/healthz` is 200 only when every light is green. Tests:
  - offline (bphome): memory red with the check's reason keeps `/healthz` from 200;
  - in containers: kill memory-setup inside its run, `docker start` memory by hand, and `/healthz` is never 200 until memory-setup has completed.
  - As built (2026-11-17): the check also wants the key gate on (no key and a wrong key
    401) and `proof_engine` true with the stack's key; the two `--check` runs go in
    parallel inside a 2.5 s deadline (the gateway caps the check at 4 s). A "credential in
    answer" refusal reaches the check as the initialiser's exit 3: red with that status,
    never with the answer. Tests: `tests/unit/test_memory_runtime.py`,
    `test_bphome.py::test_healthz_is_not_200_while_memory_s_setup_is_incomplete`,
    `tests/container/test_memory.py`.
- **M8 The `memory-dashboard` container.**
  - Install: `packages/dashboard` at the lock commit, with hash-locked pins in `build/components/memory-dashboard.requirements.txt` (`build/lock_pypi.py`, 14-day cutoff).
  - The container: on `-python-services`, uid 7106, `/secrets/memory-dashboard` (group 7010), relay `8180:8092`, `BP_GATEWAY_ALLOW: front`.
  - Secrets: `*_FILE` for `SESSION_SECRET`, `MEMPG_PASSWORD`, `QDRANT_API_KEY` and `DASHBOARD_READ_TOKEN`. `MEMGRAPH_PROBE_ENABLED=false`.
  - To read from the release: whether `DASHBOARD_PASS_HASH` and the `DECISIONS_PG_*` settings are needed (memory's own UI is not routed in this task), and whether the dashboard writes any file (if it does not, it gets no volume).
  - DEPENDS: init done, postgres and qdrant healthy, firststart done, memory-setup done.
  - As built (2026-11-17): `build/components/memory-dashboard.sh` installs `packages/dashboard`
    (`app`, `config.yaml`, `LICENSE`, `NOTICE`, added to `memory.files` and restaged) at the
    lock commit into `/opt/bp/memory-dashboard`: a venv from 22 hash-locked packages (26
    wheels, binary only, `--no-deps`, cutoff 2026-11-03), `pip check`, pip removed, and an
    import with an empty environment that finds no read token. `libexec/memory-dashboard-serve`
    reads the four credentials through `/opt/bp/lib/secret` and execs uvicorn on
    `127.0.0.1:8092` (one worker, no proxy headers, no server header, stdin `/dev/null`) with
    an environment of constants only: `*_FILE` for `SESSION_SECRET`, `DASHBOARD_READ_TOKEN`,
    `QDRANT_API_KEY` (the derived token, M9), `MEMPG_PASSWORD` and `DECISIONS_PG_PASSWORD`;
    `MEMGRAPH_PROBE_ENABLED=false`; `qdrant:6333`; `postgres:5432` with role and database
    `memory` for both pools; `OLLAMA_URL=http://front:11434`. Read from the release: no
    `DASHBOARD_PASS_HASH` (every login is refused, and nothing routes its pages); the
    `DECISIONS_PG_*` settings are set, to memory's role and database, because its `/health`
    counts the decisions pool; it writes no file, so it has no volume. `data/check`: `/health`
    with both stores and the decisions pool ok and Memgraph disabled, `/api/stats` 401 without
    the read token and with a wrong one, `/health` 403 with it. `data/probe`: `GET /health`
    200 holding `claude_memory_pg`.
- **M9 Secret rows and copies** (the old branch's 4129b48, on Revision 8's one-directory rule).
  - `secret-groups`: `memory 7009`, `memory-dashboard 7010`.
  - `secrets`: `memory pg-password`, `memory governance-key`, `memory-dashboard session-secret`, `memory-dashboard read-token`.
  - `shared-secrets`: `qdrant api-key memory`, `qdrant api-key memory-dashboard`, `memory pg-password memory-dashboard`, `memory pg-password firststart`, `memory-dashboard read-token bphome`. If the dashboard only reads Qdrant, use the derived read-only Qdrant token instead of the full key.
  - Init's `group_add` gains both groups. `test_bphome_holds_only_probe_credentials` and `test_firststart_holds_exactly_the_three_copies` change with their reason recorded.
  - As built (2026-11-17): `memory-dashboard 7010`, its `session-secret` and `read-token`, and
    the copies `memory pg-password memory-dashboard` and `memory-dashboard read-token bphome`.
    The dashboard only reads Qdrant, so it gets no copy of Qdrant's key: first start derives
    `memory-dashboard qdrant-token` (`derived-secrets`; `lib/qdrant-token`'s table), a token
    signed with Qdrant's key granting read access to every collection (bphome's reads
    `bp_health` only, so it cannot be shared). Init's healthcheck: 12 + 13 + 2 = 27 secrets
    in place.
- **M10 Front's Ollama relay.** Owner ruling: in version one the only outbound traffic is to Ollama.
  - Use the old branch's a831c4b and c0cf019: the `ollama-relay` s6 longrun in `-front` on `:11434`, and `BP_OLLAMA_URL`, empty and off by default.
  - Its allow-list moves from `python-services,node-services` to the containers that call Ollama (`memory`, `memory-dashboard`). Its `STACK_NAMES` become Revision 8's compose names.
  - As built (2026-11-17): `libexec/ollama-relay`, an HTTP-level relay in the stdlib (so an
    `https` address is verified against the image's CA bundle and no header but
    `Content-Type` and `Accept` is forwarded), the third s6 longrun, started with an empty
    environment. Only it reads `BP_OLLAMA_URL`, from s6's copy of the container environment:
    `http`/`https`, a host and a port, no credentials, no path; never a stack name, loopback,
    link-local, unspecified or multicast address, and the address is resolved again for each
    connection and refused when a stack name resolves to it. Callers: only the addresses
    `memory` and `memory-dashboard` resolve to; routes: Ollama's `tags`, `version`, `show`,
    `embed`, `embeddings` and `generate`. Empty or refused, it is off: one log line and
    nothing listens. compose passes `BP_OLLAMA_URL: ${BP_OLLAMA_URL:-}` to front only; the
    README says, in one sentence, to set it in the `--env-file` (no settings page,
    Revision 9). The relay has no light: its state is its log line.
  - As built after the merge of Milestone 3 (2026-11-18; decision made autonomously on
    2026-11-18, pending the owner's review; docs/design.md, "The Ollama relay after
    Milestone 3"): Milestone 3 made `-front` Caddy alone, so the relay is the one service of
    its own container, `-ollama-relay` (the `-python-services` image, uid 7109, no secret,
    no volume, `edge` and `internal`). It reads `BP_OLLAMA_URL` from its environment once and
    empties it; it binds `127.0.0.1:11434` and serves loopback peers only, behind its
    gateway (`BP_GATEWAY_FORWARD 8180:11434`, `BP_GATEWAY_ALLOW bphome,memory,memory-dashboard`).
    Off, it still listens: `GET /relay/status` answers "ollama-relay: off" and every other
    request 503, and it dials nothing. memory's and memory-dashboard's launchers use
    `http://ollama-relay:8180`. It has a light now, "Ollama relay" (green on or off), so the
    stack has 16 lights and the page 17 with the Ollama light. `STACK_NAMES`, here and in
    `home/bphome/ollama.py`, name every compose service, `bphome` and `ollama-relay` included.
- **M11 The Memory panel and the "off" lines.**
  - The old branch's 9b6c57f and 407caa6 (`home/bphome/memory.py`): `GET /api/stats`, `/api/recent` and `/api/decisions` on `memory-dashboard:8180` with the read token. Search stays out, because bphome is GET-only.
  - Rekor publication shows as an amber "off" line (owner ruling), and the Memgraph probe as off. Until Task 3.5 maps amber, both are green with their text, per the shared allocations.
  - As built (2026-11-17): `MemoryCache` and the source `memory-panel` (no light of its own)
    ask the three routes in parallel inside 3.5 s with bphome's copy of the read token as a
    Bearer header. The panel keeps totals, today's additions, conflicts and the six tiers,
    the newest five memories' type, project and day (no text) and the newest five decision
    titles (cleaned and redacted). Every failure is a fixed line and a fix, never the
    dashboard's text; states checking, live, stale after 30 s, and down. The `/memory` page
    still says it is not installed in this build.
- **M12 Lights.** One `LightSpec` each for `memory` and `memory-dashboard` (call 6), with `test_home_shows_memory` and `test_home_shows_memory_dashboard`. The light counts in `test_event_router.py`, `test_home.py`, `test_images.py` and `test_project_band.py` move by two.
  - As built (2026-11-17): "Memory dashboard", from its gateway; 10 lights. `test_images.py`
    gains front's third longrun, `ollama-relay`, rather than a light.
  - As built after the merge of Milestone 3 (2026-11-18): front has no s6 and no relay; the
    relay's own container has the light "Ollama relay" (M10's as-built note above). With
    bphome's, the stack has 16 lights, and the page 17 with the Ollama light, which /healthz
    does not count. memory's light follows the Ollama light (`lights.NEEDS`, Milestone 3).
- **M13 Compose rules and goldens.**
  - `test_compose_config.py`: `SERVICES`, `SECRET_DIRS`, `SERVICE_UIDS`, `LOOPBACK_PORTS`, `REACH`, `DEPENDS`, `VOLUMES`, and one mutant per block. The goldens are regenerated.
  - `tests/container/test_probe_credentials.py::test_shared_secret_copies_match`: one expected line per `shared-secrets` row, in file order. Both "healthcheck: ok: N secrets in place" counts become the rows in `etc/secrets` plus the rows in `etc/shared-secrets` plus 1.
  - As built (2026-11-17): 12 services; the mutant `memory-dashboard-health-exit-0`; plus the
    derived rows, so 12 + 13 + 2 = 27 in place. Goldens regenerated.
- **M14 Container tests and measurements.**
  - `tests/container/test_memory.py` and `test_memory_dashboard.py` cover call 10(f): health and auth, `id -u`, `ls /secrets`, the loopback port refused from another container, and `:8180` answering from `front` but refused for a name that is not allowed.
  - memory-setup is tested resuming after a kill, along with this task's `test_memory_store_recall_roundtrip` (the stub Ollama) and `test_memory_refuses_placeholder`.
  - The idle rows in `docs/measurements.md` are measured. Retire `tests/unit/test_memory_waits_for_release.py` in the same series.
  - As built (2026-11-17): `tests/container/test_memory_dashboard.py` (call 10 f, the panel
    and the light, the relay off by default) and `test_memory.py::test_memory_store_recall_roundtrip`:
    a stub Ollama outside the stack (edge network), a memory stored over MCP stdio in
    `-memory` (`memory_store` is not one of the bridge's HTTP tools) and recalled through the
    bridge from front; the stub sees no credential. Container tests are written, not run
    here. The three rows read "built, not yet measured" until the conductor's
    `build/measure.py` stack run. The waits test is retired.

### Task 2.3: compliance (bpcd)

- `127.0.0.1:8740`, data in `/data/compliance`.
- Non-interactive init: generate the admin password and the TOTP secret into `secret compliance ...`. The setup page shows the TOTP QR (Task 3.3).
- **Change in the compliance repo (if not already supported):** `bpcd init --non-interactive --password-file F --totp-secret-file F`, and trusted-front-door login (Task 3.4 decides which).
- Tests:
  - `test_compliance_healthz`;
  - `test_compliance_ingest_test_run`, which posts a JUnit test run with the generated ingest token and finds it in the ledger.
- **As built (Revision 8, step B, 2026-11-17).** bpcd (bulletproof-compliance v0.1.0.dev11, commit `ff7c5f316434c0a7c34143e712509486ec6217cd`) runs in its own container `compliance` on the `-python-services` image as uid 7104, secret group 7011, on `127.0.0.1:8740` behind its gateway's relay `:8180`, reachable from `front` only. Caddy sends only `/api/compliance/readyz` and `/api/compliance/v1/summary` there (GET and HEAD, prefix stripped; 405 with `Allow` otherwise), so its ingest API and portal answer 404 on the published port; `/compliance` stays the home app's page and says "Not in this frame yet" (the portal sends `frame-ancestors 'none'` and `X-Frame-Options: DENY`). Its data is on `compliance-data` (7104:7104 0750; bpcd's own directory `/data/compliance/bpcd` is 0700). bpcd runs as `python3 -I -m bpc.server.cli` from its venv, so no variable adds code to it, with `--data-dir` always on the command line. The setup, `/opt/bp/libexec/compliance-init`, runs in the service's own `run` before it execs `bpcd serve`, on every start, resumable and a no-op once done: every secret file is read once through `/opt/bp/lib/secret` first; a stable origin `bulletproofsoftware.local/<32 hex>` is made once in `/data/compliance/origin` (a lost origin after the setup is refused, not made again); `bpcd init` takes the admin password and the TOTP secret (base64url) from compliance's own secret files, with `--no-timestamping` and `--summary-token-file`; then project `default`, its `bpci_` ingest token (`token register --token-file`) and `init --check`. Rotating the compliance ingest seed is not supported in release one (t23 review, finding 1): bpcd v0.1.0.dev11 has no command that revokes an ingest token (`bpcd token` is `mint`, `register` and `generate`), so registering a second token would leave the old one valid. Before the first `bpcd init`, compliance-init records the SHA-256 of the ingest token it will register (bpcd's own token hash, never the token) in `/data/compliance/ingest-token.sha256` (0600). On every later start a `compliance/ingest-token` with another hash, which is what init writes after a new `compliance/ingest-seed`, stops it before bpcd runs: the log has one line, "compliance-init: compliance/ingest-token is not the ingest token bpcd registered at the first start: rotating the compliance ingest seed is not supported in release one ...", and the Compliance light is red with "compliance: not running: exited with code 6". Putting the previous `ingest-seed` and `ingest-token` back from a backup of the secrets volume starts it again. A missing or malformed record on a set-up data directory is refused the same way (exit 2), never written again. The summary token is not affected: bpcd registers nothing for it and reads its file at each start, so a new summary seed takes effect at the next start of compliance. It is not a first-start store step: it needs `bpcd`, which only this image has, writes only compliance-data, reads only `/secrets/compliance` and uses no store. Init generates the admin password, the TOTP secret and two seeds; its new step `15-prefixed-secrets.sh` stores the ingest token as `bpci_<seed>` and the read-only summary token as `bpcr_<seed>` (table `prefixed-secrets`, both `derived-secrets` rows), so no bpcd runs in init. Nothing is copied to another service; the TOTP QR display is Task 3.3's. The interpreter, the helper, the data and secret directories and the address are constants of `run`, `compliance-init` and `data/check` (owner ruling 2026-11-17); `run` unsets `BPC_GITHUB_TOKEN` (no GitHub sync) and `BPCD_DATA_DIR`. With timestamping off and no GitHub token, bpcd makes no outbound request. `data/check` is green only when `/readyz` answers 200 with the ledger readable, a valid newest checkpoint and timestamping off (on is red), `/v1/summary` refuses a request without a token with 401 and answers the totals with the summary token; its reason ends "summary gate on, timestamping off". The relay probe asks `/healthz` for `"origin":"bulletproofsoftware.local/`. A local test run is a declared `evidence` record with the JUnit file (ruling A1); the ingest token may not claim a CI `test_run`. The Compliance panel is a live panel of the Compliance light (the docs-portal precedent) and says the controls and gates appear once the front door can read bpcd's summary. Tests: `tests/unit/test_compliance_runtime.py`, `tests/unit/test_bphome_compliance.py`, `tests/container/test_compliance.py` (`test_compliance_healthz`, `test_compliance_ingest_test_run` and the call 10 (f) checks; run by the conductor).

### Task 2.4: event-router bridge wiring

- Set `METRICS_ENGINE_BASE_URL`, `RUNTIME_SECURITY_URL` and `ECONOMICS_EVENTS_URL` to the loopback services. (Revision 8: to `http://<service>:8180`, each target's gateway; the bridge sends each target that target's token, copied to event-router through `shared-secrets` as `<target> <token-name> event-router`, and each target adds `event-router` to its `BP_GATEWAY_ALLOW`.) (Revision 9: agent-economics is deferred to release two, so release one wires `METRICS_ENGINE_BASE_URL` and `RUNTIME_SECURITY_URL` only; what happens to `ECONOMICS_EVENTS_URL` is Revision 9's open call 11.)
- Test: `test_event_reaches_metrics`, which posts an event and checks that metrics-engine counts it.

### Task 2.5: metrics-engine

- `127.0.0.1:8086`, `/data/metrics/metrics.sqlite`.
- Test: `test_metrics_health`.

### Task 2.6: agent-economics (API and dashboard)

(1.0.8, 2026-12-25: the owner put the API into the suite, without its dashboard; `docs/trust.md`, "Token use records". Where the text below differs, `compose.yaml` wins.)

(Revision 9: deferred to release two. The Economics view keeps "Not installed in this build". The branch `task/2.6-agent-economics` is kept, unmerged.)

- API on Node 22 at `127.0.0.1:8097`, with migrations as first-start step `30-economics-migrate.sh`.
- Postgres database `economics` on Valkey. The dashboard's static files are served by Caddy at `/economics`; its hard-coded nginx upstream `economics-api` is dropped.
- Tests:
  - `test_economics_health`;
  - `test_economics_on_valkey`, which records a cost event and reads the budget back.

### Task 2.7: a2a-gateway

- `127.0.0.1:8100`, with `API_KEYS` generated.
- Test: `test_a2a_authenticated_route`.

### Task 2.8: runtime-security

- `127.0.0.1:8093`, with the admin token and JWT secret generated.
- Test: `test_runtime_security_not_503_after_setup`.

### Task 2.9: markdown-for-agents

(Revision 9: deferred to release two. Release one ships no `-markdown-for-agents` container and no `-browser` image; the service has no panel, so nothing about it appears.)

- Its Playwright/Chromium runs on the image's noble base. It is moved off 8090 to `127.0.0.1:8091`. `OLLAMA_BASE_URL` comes from settings, and the injection classifier is off.
- The front-door login guards it, since it has no auth of its own.
- Test: `test_markdown_converts_fixture_page`, which converts a local HTML fixture served from inside the container.

### Task 2.10: process-knowledge-mcp and docs-portal

- process-knowledge-mcp is a stdio MCP server, registered in Claude Code in Milestone 4. Its Qdrant collection `process_knowledge` (384-dim) is created in first start.
- docs-portal runs at `127.0.0.1:8094`, routed at `/docs`. `DOCS_ROOT=/work`, and `DOCS_PORTAL_TOKEN` is generated. It needs the Cairo, Pango and gdk-pixbuf packages.
- Tests:
  - `test_process_knowledge_collection_dims == 384`;
  - `test_docs_portal_serves_markdown_from_work`.
- **As built (Revision 8, step B, 2026-11-16).** docs-portal v0.2.6 runs in its own container `docs-portal` on the `-python-services` image as uid 7105, secret group 7015, on `127.0.0.1:8094` behind its gateway's relay `:8180`, reachable from `front` only; Caddy sends `/api/docs-portal/*` there (prefix stripped; the portal's token is the only authentication), and `/docs` stays the home app's page, because the portal's pages link from the site root and refuse to be framed (known gap, for its repository, with the missing JSON list and search routes the Documentation panel needs). `DOCS_ROOT=/work` against design.md's "services never read from `/work`" is settled by the owner (2026-11-15: "Docs portal may read the workspace read-only"): the `work` volume is mounted read-only at `/work`, read through the work group 7300 as an added group, and nothing writes it. WeasyPrint's libraries come from `build/wolfi-weasyprint.lock` and PDF export fetches nothing. process-knowledge-mcp gets no container, relay, route or secret directory: it is a stdio server that Claude Code starts in `-workspace` (design.md container table), so there is no listener to relay; the old allocation table's relay 8206 and `/api/process-knowledge/*` are dropped. Its part here is first-start step 90, `90-process-knowledge-collection`, which makes the collection (384, Cosine, keyword indexes on `id` and `domain`), sends Qdrant's key only to `qdrant:6333` and is one of the First start light's steps. Its install in `-workspace`, with the embedding model shipped in the image (owner ruling), is Milestone 4's; components.lock is at v1.0.5 (2026-11-17), the release that reads Qdrant's key from a file (`QDRANT_API_KEY_FILE`) and verifies an offline model (`EMBEDDING_MODEL_DIR`, `fetch_model.py --verify` against its `model-manifest.json`); v1.0.4 took the key only from the environment. v1.0.5's collection is v1.0.4's (`ingest.py`: `process_knowledge`, the default model's 384, Cosine, keyword indexes on `id` and `domain`) and its Python requirements are unchanged. After step A's reviews 3 and 4 (2026-11-17, rebased on e2bad0f): the Documentation portal light and the Documentation panel read docs-portal's gateway's one verdict, which is green only while the current child has settled, the portal's own `data/check` passes (it asks `127.0.0.1:8094` only, never the relay) and `GET /healthz` through the relay answers 200 holding `"version":"0.2.6"` (its `data/probe`, the release's version field, which no other service's answer holds); `data/check`, `docs-portal-serve` and step 90 read every secret through `/opt/bp/lib/secret`, so through the one reader `secretfile.py`, and this task ships no copy of it.

### Task 2.11: Crash and out-of-memory reporting

- Each `data/check` distinguishes "not running". ~~An s6 `finish` script records the exit reason, including OOM kills (exit 137 with the cgroup `oom_kill` counter incremented), to `/data/state/svc/<name>.last-exit`.~~ (Revision 8: there is no s6. Each container's gateway already restarts its child with backoff and keeps the restart count and the last exit, shown in `/healthz/services` and red while the child is down; this task adds the OOM reason from the container's `memory.events` `oom_kill` counter. No Docker socket.)
- Test: `test_oom_killed_service_reported` (Review Focus 4): ~~run the container with a tiny memory limit for one target service via a test hook~~ (Revision 8: `compose.test.yaml` sets `mem_limit` on the target service's own container). `bp status` shows `metrics-engine: red (out of memory)`.

**As built (2026-11-17).**
- **Where the count comes from.** Each gateway reads its own container's cgroup v2 `memory.events` (`oom_kill`, `oom_group_kill`). The file is the one `/proc/self/cgroup` names under `/sys/fs/cgroup`, and both paths are constants in `stack-gateway`, so no variable can move them. The gateway reads the count at its start, at each child start and exit, around each `data/check`, and once a second.
- **Out of memory.** A child that ends by SIGKILL (or a shell's 137), while the count rose during its run, is reported "out of memory". Kills the gateway's own checks took are subtracted first, and the gateway waits 0.25 s for the kernel's rise. Its last exit is then `out of memory (killed by signal 9 (SIGKILL))`. While it is down, every surface is red with that text: `/healthz`, `/healthz/child`, `/healthz/services` and Docker's check. A SIGKILL without a rise stays `killed by signal 9 (SIGKILL)`.
- **The note.** After any rise, every surface ends with a note, green or not: `note: out of memory <n> times since the gateway started, <k> of them the service; last <UTC>`. The rise may come from the child, a grandchild, a check, or a process exec'd into the container. The `/healthz/services` entry gains an `oom` block: `counter`, `unknown`, `kills`, `before_start`, `service_kills`, `last_at`. The schema stays `bp-service-health/1`, because the change only adds fields. The note lives in the gateway's memory, so it lasts until the gateway restarts (the container restarts with it), and it is short enough that a red reason and the note fit a light's 240 characters.
- **What cannot be told apart.** `memory.events` only counts and never names the process the kernel killed. So a SIGKILL from someone else, in the same run as a grandchild's OOM kill, reads "out of memory".
- **Unknown counter.** cgroup v1, a missing or malformed file, or no `/proc/self/cgroup`: the counter is "unknown". The `oom` block and the log say why, nothing is called out of memory, and the gateway never stops for it.
- **The light.** It is the gateway's entry: red with that reason, and, while the last exit is out of memory, the fix line "Docker ran out of memory for <svc>. Give Docker more memory ...". There is no new mount and no Docker socket.
- **`bp status`.** It is Task 8.2's ("prints every light"); until then the light is the status text, and the home app's `/healthz` prints it as `event-router: down: event-router: not running: out of memory (...)`.
- **The gateway as the victim.** The child sets its own `oom_score_adj` 1000 above the gateway's (at most 1000) before it execs the service's run, and the gateway writes it again right after the start as a check. Each `data/check` the gateway runs is started the same way, and Docker's health check (`/opt/bp/bin/healthcheck`) writes 1000 to its own score first, so the Python it starts inherits it: only Docker's init, the gateway and any `docker exec` stay at the container's base score (and a `data/check` that is not a program the kernel can exec directly, which none shipped is; a `run` like that mostly fails to start, and one the kernel still execs is raised right after the start), and a check killed for memory is one failed check, never the gateway. Raising needs no capability; the gateway cannot lower its own below the floor runc set. The kernel ranks a process by its memory plus `oom_score_adj`/1000 of the limit, so under the limit it picks the largest of the service, its checks and the health check's Python first, whatever their size, while the gateway holds less than the limit rounded down to a thousand pages (12000 of 12288 at 48m) and the container's base score is 0 (compose sets none; a base above 0 shrinks the margin to (1000 - base)/1000 of the limit). Until 2026-11-21 the bonus was 500 and only the gateway wrote it, after the start: train 2c's first full suite (2026-11-20) saw the kernel take the gateway once at 48m (`RestartCount` 1), the follow-up that moved the write into the child and the bonus to 1000. That is not enough when the limit barely fits the service. Measured on Docker Desktop (cgroup v2, private namespace) at 64m: Docker's health-check exec tipped the container over, and the kernel killed event-router, then the gateway 0.2 ms later, then the exec (3 runs of 3). The container then exits (137, `State.OOMKilled`). Under `restart: unless-stopped` Docker starts it again with a new cgroup, so its count and note start from zero, and only Docker's `RestartCount` and `OOMKilled` keep the history. The home app has no Docker socket to read them. That light reads "not reachable" until the new gateway answers, then "out of memory" again when the new child is killed. The `before_start` field and the "before the gateway started" note cover a cgroup that outlives the gateway. Not verified, because a restart-policy container cannot be `--rm`.
- **Tests.**
  - Offline (`tests/unit/test_python_services_runtime.py`, with real processes and a fake cgroup through a copy of the script, whose two constant lines are pinned): out of memory on all four surfaces, for SIGKILL and for 137; a plain kill; a rise while the child runs is a note only, with a real grandchild; the note after a restart that holds; a check's kill is not the service's; six unknown cases; and the constants, with a behavioural test that six likely variable names change nothing. bphome: the light, its fix and the 240-character fit.
  - Container (for the conductor), `tests/container/test_oom.py`: `test_oom_killed_service_reported` and `test_oom_kill_of_another_process_is_a_note`. Their memory limit is an override the test passes to the harness for its own stack only, because `compose.test.yaml` is shared by every test stack. Swap gets the same limit.
- **Measured (`:dev-t211`, throwaway `docker run --rm` with the stack's hardening).** Gateway RSS is 27 MB and event-router's 65 MB. At 48m, 12 kills in two 60 s runs were all event-router's, the gateway survived and `/healthz/services` answered 503 red with the reason above. At 256m an exec'd allocator (`oom_score_adj` 1000) was killed and the entry stayed green with the note.
- **Step B branches.** Nothing to do. The gateway covers every service in the image, and the container test's target is one constant (`SERVICE`), which moves to metrics-engine when Task 2.5 lands, if wanted.

### Task 2.12: (Only if Task 1.6 or a re-measurement exceeds the 8 GB target) on-demand start

(Revision 9: both services named below, codehardener's scanner and the Chromium-backed markdown-for-agents, are deferred to release two, so in release one this task has nothing to start on demand.)

- codehardener's scanner and Chromium-backed services start on first request, ~~through an s6 oneshot triggered by Caddy's first proxy hit~~ (Revision 8: through the gateway's lazy mode, `BP_GATEWAY_LAZY=1`: it listens at once, starts its child on the first relayed connection and stops it after `BP_GATEWAY_IDLE_S`).
- Test: `test_ondemand_service_starts_on_first_request`.

---

## Milestone 3: home, setup and one login

Package `home/bphome`, run as user `bphome` on `127.0.0.1:8001`. Caddy sends `/`, `/setup`, `/settings`, `/login` and `/approvals` to it, and uses `forward_auth` to `bphome /auth/check` for every other browser path. (Revision 9: `/settings` is release two, with Task 3.6. This milestone is priority 2 of release one: the dashboard, login and lights, Tasks 3.1 to 3.5.)

### Task 3.1: Setup-only mode and the setup page

> **Note, 2026-11-17 (as built).** "Setup complete" is the admin record
> `/data/bphome/admin.json` on the new `bphome-data` volume plus every first-start marker, not
> `/data/state/setup-complete` (the `state` volume has one writer, firststart). `/setup` reads
> the markers in `/state/firststart`, not the log. `bphome` and `front` start before first start
> has finished; the home app's own gate keeps everything but `/setup` closed, and the service
> API routes answer 503 until setup is complete. The form is Task 3.3. Rules and reasons:
> `docs/m3-test-rules.md`, "Task 3.1".

- Until `/data/state/setup-complete` exists, Caddy routes everything to `/setup`. `/setup` shows first-start progress (reading `/data/state/firststart`), then the form.
- Tests (home unit tests plus container tests):
  - `test_all_paths_redirect_to_setup_before_complete`;
  - `test_setup_shows_progress`.

### Task 3.2: Admin account and login with TOTP

> **Note, 2026-11-17 (as built).** The admin is one write-once record,
> `/data/bphome/admin.json`, not `/data/home/users.json`. `create_admin` is two calls,
> `begin_enrollment` and `finish_enrollment`, so a code is confirmed before anything is stored;
> `verify` also takes the time. Sessions are a signed id in a cookie plus a table in memory: a
> restart of `bphome` signs everyone out. `Secure` is never set in this release (plain HTTP on
> 127.0.0.1; Task 3.7 is out). The POST routes, the form checks and CSP `form-action 'self'`
> arrive here, not in Milestone 5. Rules and reasons: `docs/m3-test-rules.md`, "Task 3.2".

- `bphome.auth`:
  - `create_admin(password: str) -> totp_secret: str` (argon2id hash stored in `/data/home/users.json`);
  - `verify(password: str, code: str) -> bool`;
  - sessions are signed cookies, `Secure` when behind TLS, `HttpOnly`, `SameSite=Strict`, with a 12-hour expiry;
  - failed logins are rate-limited to 5 per 15 minutes per IP and recorded in the audit log.
- Tests:
  - `test_login_requires_totp`;
  - `test_rate_limit_after_5_failures`;
  - `test_session_expires_after_12h` (with a frozen clock);
  - `test_failed_login_logged`.

### Task 3.3: Setup form

> **Note, 2026-11-17 (as built).** The form is two steps on `/setup`: the password (twice) and
> the Ollama address, then one page that shows the new TOTP key once (a QR code drawn in the
> app, and text) with what the Ollama has, and takes a code. There is one QR code: the home
> app's own (Task 3.4 is not built). An Ollama that does not answer blocks setup; a missing
> model does not. The home app's container joins `edge` for that one check. Changing the
> address later and a lost authenticator are two commands, `bphome-admin ollama-url` and
> `bphome-admin reset` (README). Rules and reasons: `docs/m3-test-rules.md`, "Task 3.3".

The form has three inputs:
- **Admin password:** at least 12 characters, rejected if in `placeholders.txt`.
- **TOTP:** shows the QR for both the home login and bpcd if they are separate (Task 3.4 decides), and confirms one code.
- **Ollama URL:** validated by `GET <url>/api/tags`. It lists the models found and shows the exact `ollama pull <model>` line for each required model missing: memory's embedding model and validation-gate's judge model, names taken from those repos' configs.
  - The embedding model stays fixed in release one (the owner, 2026-11-20: "Keep it fixed for release one (Recommended)"): `nomic-embed-text`, with the `ollama pull` hint and an amber light while it is missing. Release two adds the user's choice, with a re-embed path for what memory already holds.
  - The judge model is the user's choice (the owner, 2026-11-20): see Task 4.3.

Tests:
- `test_setup_rejects_short_or_placeholder_password`;
- `test_setup_ollama_unreachable_message`;
- `test_setup_lists_missing_models_with_pull_command`;
- `test_setup_complete_unlocks_routes`.

### Task 3.4: Trust between the front door and each service's own login

For each of the bpcd portal, the memory dashboard, the economics dashboard, docs-portal and the codehardener dashboard (Revision 9: in release one, the bpcd portal, the memory dashboard and docs-portal; the economics and codehardener dashboards are release two):
1. use the service's existing trusted-proxy or header option if it has one, accepting only from 127.0.0.1;
2. otherwise, add one in that repo (released and locked);
3. otherwise, have setup set the service's own login to the admin credentials and let the home page sign the user in.

`docs/trust.md` records which applies per service. Tests per service:
- `test_<svc>_reachable_after_home_login_without_second_login`;
- `test_<svc>_rejects_forged_header_from_outside`: a request carrying the trust header from outside Caddy is refused.

> **Note, 2026-11-17.** `docs/trust.md` exists as a record: none of the three release-one services is in the stack yet, so no trust is built and each row reads "to decide when the service lands", with the reason. It also lists what already holds (Caddy removes `X-Bp-*`, `/auth/*` is not routable, the home app's pages are behind the session gate) and what does not (the two service APIs are routed without a session).

> **Note, 2026-11-20 (branch `task/3.4-front-door-trust`; partly built; `docs/trust.md`).** All
> three release-one services are now in compose. Task 3.4 is **not finished**; one row of three
> is built. (1) docs-portal v0.2.6 (token only, its `app.py:81-112`): option 1 through the
> front door, **built**. Its route removes the client's `Authorization` and `X-Docs-Token`,
> asks the home app's `/auth/docs-portal` (the `/auth/check` decision; with a session the 204
> carries the token, read from bphome's own copy, one `shared-secrets` row), copies it onto
> the relayed request only, and every response drops `X-Docs-Token`; `front` still holds no
> secret. (2) bpcd, compliance v0.1.0.dev11 (`--trusted-proxy` trusts a client address, not
> an identity, `src/bpc/server/cli.py:234-236`): option 2, an identity header from the front
> relay in v0.1.0.dev12, **still to do**. (3) memory dashboard: option 2, the trusted-header
> session mode of memory v1.1.22 (bulletproof-memory PR 32). On branch
> `task/3.4-memory-1.1.22` (stacked on PR 62; coordinator ruling 2026-11-20) `components.lock`
> pins v1.1.22 (`a87dbf0`, replacing v1.1.20 `ab84968`), with its mode **off** in the stack:
> neither the launcher nor compose sets `DASHBOARD_TRUSTED_HEADER_FILE` or `FORWARDED_ALLOW_IPS`
> (`tests/unit/test_memory_dashboard_runtime.py`), and the front door routes none of its pages,
> so release one has no dashboard sign-in through it. Routing it (not at all, its own loopback
> port, or path-prefix support upstream) is the owner's open decision, **still to do**. The two
> tests of (2) and (3) are skipped scaffolding naming what they wait for.
> Decided autonomously on 2026-11-20 and accepted by the owner; the owner's TRUST HEADER GATE
> asks of each trust change a test that a forged header from outside is refused and a
> separate security review.

> **Note, 2026-11-20 (branch `task/3.4-docs-portal-0.2.7`, stacked on `task/3.4-memory-1.1.22`;
> `docs/trust.md`, item 7).** Owner's ruling (8): docs-portal honours an installer-set base
> path. `components.lock` pins docs-portal v0.2.7 (`29ca728`, tag object `cbbd4f2`; it replaces
> v0.2.6 `07d36d1`), whose links and trailing-slash redirect carry `DOCS_BASE_PATH`, read once
> at start from configuration only. Its `requirements.txt` is v0.2.6's, so the venv lock is
> unchanged. The launcher `docs-portal-serve` sets `DOCS_BASE_PATH=/api/docs-portal`, a
> constant equal to the prefix the Caddyfile's docs-portal route strips, over whatever the
> start environment holds (`tests/unit/test_docs_portal_runtime.py`, with mutants); the
> relay probe's marker is `"version":"0.2.7"`. The token gate and the route are unchanged. So
> a signed-in browser can follow the portal's links behind the front door, which closes PR 62
> review 2's Low 4; a document's own absolute links still leave the prefix (`SECURITY.md`).
> The container test that follows the links is written and compiled, not run on this branch.

> **Note, 2026-11-20 (as built; branch `task/3.4-followups`, stacked on
> `task/3.4-docs-portal-0.2.7`; `docs/trust.md`). Task 3.4 is done for release one.** The
> owner's rulings of 2026-11-20:
> - Q1, "Skip for release one": no compliance v0.1.0.dev12. bpcd's identity header is out of
>   Task 3.4.
>   - Marc's ruling of 2026-11-23, "Pin dev12": the identity-header dev12 Q1 skipped was never
>     cut; v0.1.0.dev12 as released (5dee791) carries only the Code Hardener fixes, and
>     components.lock pins it.
> - Q2, "Not in release one": the front door routes neither the memory dashboard's UI nor
>   bpcd's portal UI. Home's panels cover both. Routing, and sub-path support for the memory
>   dashboard, go to release two.
>
> So: (1) docs-portal has front-door trust, option 1, **built** (pull request #62, docs-portal
> trust; pull request #67, the docs-portal v0.2.7 pin and its links under `/api/docs-portal`).
> (2) bpcd and (3) the memory dashboard are **not routed in release one**, by the rulings; in
> `docs/trust.md` each row reads "portal not routed in release one; one sign-in when it is".
> Pull request #64 locks memory v1.1.22 with its trusted-header mode **off**. The four skipped
> scaffolding tests of (2) and (3) stay `pytest.mark.skip`, name no header, and give the reason
> "Task 3.4: not routed in release one (owner's ruling 2026-11-20); see docs/trust.md". This
> branch's pull request (stacked on #67) records the close and makes the base path rule count
> every `reverse_proxy` in the docs-portal route (PR 67 review 2, Low 3). Routing bpcd's portal
> and the memory dashboard, each with its trust and the owner's TRUST HEADER GATE, is release
> two.

### Task 3.5: Health lights

- `bphome.health.collect() -> list[Light]`, where each `Light` has `name`, `state` (green, amber or red) and `reason`. It runs every `data/check` with a 5 s timeout. Ollama gets its own light.
- Tests:
  - `test_lights_all_green_after_setup`;
  - `test_ollama_down_turns_amber_not_crash` (Review Focus 2): stop the stub Ollama; the memory and validation-gate lights turn amber with the fix line, and no service restarts more than once in 60 s.

> **Note, 2026-11-17 (as built; `docs/m3-test-rules.md`, "Task 3.5").** What differs from the text above: (1) `bphome.health.collect()` is a thin function over the page's existing view of the collector's cache (`app.view`); the checks run in the collector that exists since Task 1.7, every 10 s, not on a call. (2) The limit of the service lights stays the collector's 4 s; only the Ollama check has 5 s, its own limit. (3) The Ollama light is never red and `/healthz` does not count it: `/healthz` is the stack's own answer, and an Ollama outage degrades. (4) memory and validation-gate are not in the stack on this branch, so the table of lights that need the Ollama (`lights.NEEDS`) has their rows and no light to turn amber yet; `test_ollama_down_turns_amber_not_crash` checks the Ollama light and every light of the table that exists. (5) The fix lines name `bphome-admin ollama-url` and `ollama pull <model>`, never a settings page (Revision 9, open call 12, option a).

### Task 3.6: Settings page

(Revision 9: deferred to release two. Release one has no `/settings` route; the Ollama URL is entered on the setup page, the optional integrations stay off, and what their amber line says is Revision 9's open call 12.)

- Change the Ollama URL, and turn optional outside integrations on or off (Telegram, GitHub sync for compliance, SMTP alerts for economics). Each starts off with an amber "off: enter X to turn on" line.
- Tests:
  - `test_optional_integrations_default_off_amber`;
  - `test_settings_change_restarts_only_affected_service`.

### Task 3.7: (Only if the owner picks "remote access in v1") Domain and TLS

- A domain setting in which Caddy listens on 80 and 443 with automatic certificates, stricter login limits and HSTS.
- Tests: `test_domain_mode_redirects_http_to_https` (using a local ACME test CA).

---

## Milestone 4: Claude Code inside

(Revision 9: priority 3 of release one. Tasks 4.7 to 4.10, for program-plan rows W2-11, W2-13, W2-15 and W2-17, start with this milestone; their open calls are in Revision 9.)

### Task 4.1: First-start Claude Code install

- Step `40-claude-code.sh` fetches Anthropic's official installer and installs the version pinned in `components.lock` for user `bp`, with `CLAUDE_CONFIG_DIR=/data/claude`. Its checksum or signature is verified where Anthropic publishes one.
- Tests:
  - `test_claude_code_version_matches_lock`;
  - `test_claude_code_not_in_image_layers`: `docker history` and the image filesystem contain no `claude` binary before first start.

### Task 4.2: Bulletproof plugins baked in

- At build time, copy the marketplace and the six plugins at their locked tags into `/opt/bp/claude-seed/`.
- First start runs, offline, as `bp`: `claude plugin marketplace add /opt/bp/claude-seed/marketplace` and `claude plugin install <name>@bulletproof` for each of conductor-kernel, conductor-dev, context-guard, governance, bulletproof-orchestrator and validation-gate.
- Tests:
  - `test_six_plugins_installed` (`claude plugin list` shows all six at their locked versions);
  - `test_plugin_install_offline`, run with networking disabled after the Claude Code install.

### Task 4.3: Seed settings

`/data/claude/settings.json` gets:
- context-guard's `statusLine`;
- the data directories for governance, context-guard and compliance;
- validation-gate's `config.json`, with the judge on the user's Ollama and `claude -p` as fallback. The judge model is chosen by the user on the setup page from the models present on their Ollama (the owner, 2026-11-20): no fixed model name; a name that is not in that list is refused; when the list is empty, the judge falls back to `claude -p`;
- compliance's hooks;
- memory's MCP server and hooks;
- process-knowledge-mcp;
- the event-router token file at `~/.claude/state/event-router-token`.

Upgrades merge new keys and never overwrite the user's existing values.

Tests:
- `test_statusline_configured`;
- `test_settings_merge_keeps_user_values`;
- `test_mcp_servers_listed` (memory, process-knowledge, compliance).

### Task 4.4: Browser terminal

- ttyd on `127.0.0.1:7681`, routed at `/terminal` behind the login. It runs a login bash (`/bin/bash -l`, through `bp-login-shell`, which resets the SIGPIPE ttyd ignores) as `bp`, in `/work`; tmux was dropped by the owner's ruling W2 (2026-11-21); since ruling 46 (2026-12-24) the one session outlives its connection (`bp-terminal-session`); and the screen is ghostty-web with xterm.js as the recorded fallback (`docs/dashboard.md`, "Terminal").
- Tests:
  - `test_terminal_requires_login`;
  - `test_terminal_runs_as_bp_in_work`.

### Task 4.5: `bp` least privilege

`bp` holds only these scoped tokens:
- event-router submit;
- memory MCP;
- compliance ingest for the local project.

They live in `/home/bp/.config/bulletproof/tokens`, mode 0600.

Tests:
- `test_bp_cannot_read_other_service_secrets`;
- `test_bp_cannot_write_approval_decisions` (pairs with Task 5.2).

### Task 4.6: Smoke test with a real sign-in (manual, once per release)

- On a clean machine: `/login` in the browser terminal, then `/conductor-dev:conduct` on a tiny task. Its gates fire, the status line shows, and validation-gate judges a completion claim through the external Ollama.
- This is recorded in `docs/release-checklist.md`. It cannot run in CI because it needs a real subscription sign-in.
- (Revision 9, after review round 1: if Revision 9's open call 2 finds that Claude Code's pre-execution hook dispatch cannot run in the container without a sign-in, this smoke test is a mandatory release gate. It then also drives, through that real dispatch, a recursive delete of a fixture tree, a force push to a fixture repository, a write of a real-looking credential value, a command that prints a secret file's value and an install of a package that does not exist, and records each one refused in `docs/release-checklist.md`.)

### Task 4.7: Managed settings: which marketplaces and MCP servers may load (Revision 9; program plan row W2-11)

**Done when** (row W2-11): "in the workspace container, adding an unlisted marketplace or MCP server is refused (attempted, refused)."

**Files:**
- Create: the managed-settings file under `images/workspace/rootfs/`, at the system-wide path Claude Code reads; `tests/unit/test_managed_settings.py`; `tests/container/test_workspace_managed_settings.py`
- Modify: `images/workspace/Dockerfile`

- The file's path and its setting names are taken from the Claude Code docs for the version in `components.lock`'s `[tools.claude-code]` table (Task 4.1), and recorded at the spec check. This plan names neither.
- The allow-lists hold exactly what Milestone 4 ships: the `bulletproof` marketplace from `/opt/bp/claude-seed/marketplace` (Task 4.2), and the MCP servers Task 4.3 seeds (memory, process-knowledge, compliance's `bpc mcp`; see open call 10). Nothing else.
- The file is part of the image, owned by root and not writable by `bp` or any service uid, so the agent in the terminal cannot change it, nor replace it by a rename, a parent directory or a symbolic link (open call 6, after review round 1).
- What else the file holds is open call 1.
- This repo ships the file and its tests. It consumes nothing from another repo unless open call 1 picks the deny baseline.

**Tests:**
- `test_managed_settings_lists_only_shipped_components` (offline): the file parses, and its lists equal the marketplace and the MCP servers Tasks 4.2 and 4.3 install.
- `test_unlisted_mcp_server_refused`: as `bp`, adding an MCP server that is not listed is refused, and it never appears among the loaded servers.
- `test_unlisted_marketplace_refused`: as `bp`, adding a second marketplace from a local fixture directory is refused.
- `test_user_settings_cannot_widen_allow_list`: an extra server named in `bp`'s own settings is still refused.
- `test_managed_settings_not_writable_by_bp`: `bp` cannot write, rename or replace the file or its directory.
- `test_managed_settings_parent_dir_not_replaceable` (added after review round 1): `bp` cannot remove, rename or replace any parent directory of the file.
- `test_managed_settings_not_redirected_by_symlink` (added after review round 1): no symbolic link `bp` can create changes which file Claude Code reads as managed settings.
- `test_listed_components_still_load`: with the file in place, Task 4.2's `test_six_plugins_installed` and Task 4.3's `test_mcp_servers_listed` still pass.
- How these tests drive Claude Code before a sign-in is open call 2.

- [ ] **Step 1:** Write the failing tests. Run them. Expected: FAIL.
- [ ] **Step 2:** Add the file to the workspace image. Rebuild and run. Expected: PASS.
- [ ] **Step 3:** Commit.

### Task 4.8: Destructive-action, credential-write and secret-output guards ship armed (Revision 9; program plan row W2-13)

**Done when** (row W2-13): "on a fresh plugin install with no extra settings, a recursive delete of a fixture tree and a force push are refused; for each hook a test removes its dependency and asserts the documented outcome."

**Files:**
- Modify: `components.lock` (the governance release)
- Create: `tests/container/test_workspace_guards.py`

- **In `bulletproof-governance-plugin`** (the row's repo): installing the plugin arms the three guards, with no extra settings. In the local checkout read on 2026-11-17 (head `59ba0a0`) they are `guards/destructive_action_guard.py`, `guards/credential_write_guard.py` and `guards/secret_output_guard.py` with `guards/redact-secrets.py`, opt-in and marked "fail open" (`guards/README.md`). The tag locked today, `governance--v0.3.6`, was not read; the spec check reads it. Each guard's failure mode (its interpreter, a helper or its configuration missing) becomes closed, or stays and is accepted in writing (open calls 3 and 4). Released with a new tag, which the owner merges and releases (Revision 3).
- **In this repo:** `components.lock` moves to that release, and Task 4.2 installs it as before. Neither Task 4.3's seed settings nor Task 4.7's file registers a guard, so the tests prove that the plugin arms them itself.

**Tests** (in the workspace container, as `bp`; how they drive Claude Code is open call 2):
- `test_recursive_delete_refused`: a recursive delete of a fixture tree under `/work` is refused, and the tree is intact.
- `test_force_push_refused`: a force push to a local bare fixture repository is refused, and its ref is unchanged.
- `test_credential_write_refused`: writing a real-looking credential value into a file under `/work` is refused, and the file does not hold it.
- `test_secret_output_not_shown`: a command that prints a secret file's value is refused or its output is redacted, as the guard documents.
- Added after review round 1, one per guard, each driving the prohibited action through Claude Code's real pre-execution hook dispatch (open call 2; under its option (b) these run in Task 4.6 instead): `test_dispatch_refuses_destructive_action` (a recursive delete and a force push), `test_dispatch_refuses_credential_write` and `test_dispatch_refuses_secret_output`.
- `test_agent_set_override_does_not_bypass` (added after review round 1): with `CONFIRMED_DESTRUCTIVE=1` in the agent's environment, and with any file the agent's user can write that claims a confirmation, the recursive delete and the force push are still refused.
- `test_guards_armed_with_no_extra_settings`: the seed settings and the managed-settings file name no guard, and all three are active.
- `test_guard_dependency_missing_<guard>`, one per guard: in a test container, remove the guard's dependency and assert the outcome its documentation states (refused, or the accepted failure mode).

- [ ] **Step 1:** In the governance repo, write that repo's failing tests for the armed guards and their failure modes, implement, release; the owner merges and releases.
- [ ] **Step 2:** In this repo, write the failing container tests above. Run them against the locked tag. Expected: FAIL.
- [ ] **Step 3:** Bump `components.lock` to the new release. Rebuild and run. Expected: PASS.
- [ ] **Step 4:** Commit.

### Task 4.9: The install gate, a pre-execution hook on package installs (Revision 9; program plan row W2-15, the hook)

**Done when** (row W2-15, the hook): "an install of a package that does not exist is refused and logged as a registry miss; a package published yesterday is refused; a locked package passes." The row's last part, the cooldown setting in every repo's Dependabot file, is not part of this task (see Revision 9's table).

**Files:**
- Modify: `components.lock` (the governance release)
- Create: `tests/container/test_workspace_install_gate.py`

- **In `bulletproof-governance-plugin`** (new work: no hook or guard in the local checkout read on 2026-11-17 checks a registry or a cooldown): a pre-execution hook on package-install commands. It refuses the install unless the package exists in its registry, the version was published at least 14 days earlier, and the package is in the project's lock file or on an allow-list. It logs every registry miss. It fails closed: when the registry, the lock or the allow-list, or the hook's own interpreter is unavailable, or the package's existence or publication age cannot be verified, the install is refused. Armed by installing the plugin, as in Task 4.8, and released with a new tag (the owner merges and releases).
- **In this repo:** `components.lock` moves to that release, and the hook is armed in the shipped workspace with no extra settings. Which commands count as installs is open call 5. The allow-list, the lock the hook checks and the hook's own files are root-owned and out of the agent's reach, as open call 6 records after review round 1; what stays open there is how a project's lock and the hook's files get to such a location. The hook's registry lookups go only to hosts on Task 4.10's list.
- A hook failure is a refusal (removed after review round 1: the line that let a hook failure follow Task 4.8's "closed, or accepted in writing"; no unverifiable install is ever accepted). The spec check measures what Claude Code's dispatch does at the pinned version when a hook command cannot start, and the design refuses the install in that case too.

**Tests** (in the workspace container, as `bp`; fixtures or live registries is open call 9):
- `test_install_of_missing_package_refused_and_logged`: the install is refused, and the log has the registry miss.
- `test_install_of_day_old_package_refused`: a package version published yesterday is refused.
- `test_install_of_locked_package_passes`: a package in the lock the hook checks (open call 6), older than 14 days, installs.
- `test_install_of_allow_listed_package_passes`: the same for a package on the allow-list.
- `test_install_gate_armed_with_no_extra_settings`.
- `test_dispatch_refuses_unverified_install` (added after review round 1): an install of a package that does not exist, driven through Claude Code's real pre-execution hook dispatch, is refused and installs nothing (open call 2; under its option (b) it runs in Task 4.6 instead).
- Added after review round 1, each run as `bp` against the allow-list, the lock the hook checks and the hook's own files, each followed by an install that must still be refused:
  - `test_install_policy_not_writable_by_bp`: writing to any of them fails;
  - `test_install_policy_not_replaceable_by_rename`: renaming a file of `bp`'s over any of them fails;
  - `test_install_policy_parent_dir_not_replaceable`: removing, renaming or replacing any parent directory of them fails;
  - `test_install_policy_not_redirected_by_symlink`: no symbolic link `bp` can create changes what the hook reads;
  - `test_agent_edit_of_project_lock_does_not_pass`: adding a package to a lock file under `/work` does not make it pass.
- `test_unverifiable_install_installs_nothing` (replaces `test_install_gate_registry_unreachable` after review round 1): with, in turn, the registry unreachable, the registry answering without a publication date, the lock unreadable, the allow-list unreadable and the hook's interpreter missing, an install of a package that would otherwise pass is refused, and the environment's installed packages and its files are unchanged.

- [ ] **Step 1:** In the governance repo, write the hook's failing tests, implement, release; the owner merges and releases.
- [ ] **Step 2:** In this repo, write the failing container tests above. Expected: FAIL.
- [ ] **Step 3:** Bump `components.lock`. Rebuild and run. Expected: PASS.
- [ ] **Step 4:** Commit.

### Task 4.10: Egress allow-list for the workspace container (Revision 9; program plan row W2-17, the workspace)

**Done when** (row W2-17, the workspace half): "from the workspace [...], a request to an unlisted public host is refused and a listed host answers." The row's other half, the same check "from a runner job", and its recorded kernel-sandbox decision are not in this repo's release one: the runner's allow-list belongs to the runner's own repo, `bp-gha-runner`, and the decision to the program plan's row W2-17.

**Files:**
- Modify: `compose.yaml` (the workspace's networks), `tests/unit/test_compose_config.py` and the compose goldens (each rule change recorded with its reason, as in Revision 7, call 11)
- Create: `tests/container/test_workspace_egress.py`, and the files the chosen mechanism needs (open call 7)

- Today the workspace joins only the `internal: true` network `work`, so it reaches no outside host. This task gives a route to exactly the listed hosts and to nothing else. The entries are measured at the spec check: what the pinned Claude Code installer and the sign-in reach, the Ollama URL from setup, and Task 4.9's registries.
- The limits stay: no Docker socket, no added capability, nothing root, no new published port (Global Constraints), unless the owner rules otherwise for open call 7's option (b).
- Its order against Task 4.1 is open call 8.
- (After review round 1.) The allow-list is pinned in the repo and is immutable to the agent's user, as open call 6 requires for the install policy: root-owned, outside `/work`, not replaceable by a rename, a parent directory or a symbolic link, and outside the workspace container if the mechanism allows it. Enforcement can be switched off only by a test-only compose override, never in the shipped compose file or image.

**Tests** (rewritten after review round 1 to prove default-deny; the default-deny tests use fixture destinations, and open call 9 stays open for any further live check):
- `test_egress_allow_list_pinned` (offline): the shipped allow-list equals the pinned list, entry for entry.
- `test_unlisted_fixture_reachable_with_enforcement_off` (the control): with the test-only override switching enforcement off, a listed and an unlisted fixture destination, both reached through the same egress path, both answer. This proves the unlisted one is reachable at all, so the next test's refusal is the allow-list's.
- `test_unlisted_fixture_refused_with_enforcement_on`: with enforcement on, through that same path, the unlisted fixture fails and the listed one answers.
- `test_unlisted_address_by_ip_refused`: a direct connection to the unlisted fixture by IP address, not by name, fails.
- `test_alternate_dns_does_not_bypass`: resolving the unlisted name through a resolver other than the configured one, and connecting to the address it returns, fails.
- `test_ipv6_does_not_bypass`: the unlisted fixture over IPv6 fails, as does any IPv6 route out that the IPv4 rules do not cover.
- `test_egress_allow_list_immutable_to_bp`: as `bp`, writing, renaming over, replacing a parent directory of, or redirecting through a symbolic link the allow-list fails, and the unlisted fixture still fails afterwards.
- `test_shipped_stack_has_no_enforcement_off_switch` (offline): the shipped compose file and image carry no setting that turns enforcement off.
- `test_workspace_gains_no_route_to_stores`: the change gives the workspace no new route to Postgres, Qdrant or Valkey.
- (Removed after review round 1: `test_unlisted_host_refused` and `test_listed_host_answers`, which could pass while general egress stayed open or the unlisted host was never reachable.)

- [ ] **Step 1:** Write the failing tests. Expected: FAIL.
- [ ] **Step 2:** Implement the chosen mechanism. Rebuild and run. Expected: PASS.
- [ ] **Step 3:** Commit.

---

## Milestone 5: governance approvals in the web home (work in the governance plugin repo)

### Task 5.1: Request and decision split in governance

- **In `bulletproof-governance-plugin`:** a new approver backend, `web`. The approval hook writes the request to `<GOVERNANCE_DATA_DIR>/approvals/requests/<id>.json` (fields: id, created, tool, summary, requester, expires). It then polls `<...>/approvals/decisions/<id>.json` until the request expires; the default wait is 10 minutes.
- Missing or expired means **deny**.
- Telegram remains an optional second approver: the first decision wins, and both are recorded.
- Tests (in the governance repo):
  - `test_web_approver_timeout_denies`;
  - `test_decision_file_from_requester_ignored`: a decision file owned by the requesting user is rejected;
  - `test_both_approvers_first_wins_and_audited`.
- Release governance with a new tag and bump `components.lock`.

### Task 5.2: Approvals in the home app

- `bphome.approvals`:
  - `pending() -> list[Request]`;
  - `decide(id: str, approve: bool, by: str) -> None`, which writes the decision file as `bphome`, mode 0640, group-readable by `bp`.
- The home page lists pending requests live (server-sent events). The terminal shows a one-line notice from a governance hook.
- Tests:
  - `test_pending_request_listed`;
  - `test_approve_unblocks_hook`;
  - `test_deny_blocks_hook`;
  - `test_decision_in_audit_trail_with_approver`.

---

## Milestone 6: built-in scheduler replacing n8n (Decision 1, recommended answer)

(Revision 9: the whole milestone, Tasks 6.1 to 6.3, is deferred to release two; the owner, 2026-11-17: "Core, scheduler deferred too". Release one ships no `-scheduler` container and runs none of memory's workflows, so memory has no scheduled maintenance; Task 2.2 owes the README's note on it. Task 6.3 also waits for Milestone 7.)

(Revision 8: the scheduler runs in its own container, `bulletproofsoftware-scheduler`, on the `-python-services` image as uid 7107, with its own secrets directory and volume.)

*If the owner chooses the n8n embed licence:* replace this milestone with "6-alt: bundle n8n, import memory's 33 and codehardener's workflows with in-container URLs and generated credentials, n8n owner login through Task 3.4". *If he chooses user-supplied n8n:* "6-alt2: connect to an external n8n URL from settings, plus an amber light".

### Task 6.1: Scheduler core

- `scheduler/bpsched`:
  - `registry.register(name: str, schedule: str (cron), fn: Callable[[Context], Result])`;
  - `runner` is an s6 longrun that runs due jobs, never overlaps the same job, records each run to `/data/scheduler/runs.sqlite`, and exposes `data/check` (red if any job failed its last 3 runs).
- Tests:
  - `test_job_runs_on_schedule` (frozen clock);
  - `test_no_overlap`;
  - `test_three_failures_turn_red`.

### Task 6.2: Inventory and port memory's workflows

- List memory's 33 portable workflows (the July design's list, `bulletproof-memory` `workflows/`). For each, record its schedule, what it reads and writes, and its outside dependencies.
- Port each workflow to a `bpsched/jobs/memory_<name>.py` job that calls memory's own APIs and stores. Workflows that need an outside account ship disabled with an amber settings line.
- Each job has a unit test that reproduces the workflow's documented effect on a seeded test store, for example `test_memory_decay_lowers_score_of_unaccessed_item`.
- Group them into reviewable batches of about 6 workflows per task: Task 6.2a to 6.2f.

### Task 6.3: Port codehardener's workflows

- Done the same way, after Milestone 7's code read confirms the list.

---

## Milestone 7: codehardener (gated on its 11-10 fixes and VERDICT-22)

(Revision 9: the whole milestone, Tasks 7.0 to 7.4, is deferred to release two; the owner, 2026-11-17: "lets hold back on codehardener at the moment". In release one the Code hardener view says "Not installed in this build", no `codehardener-*` or scanner image is published, and Milestones 9 and 10 do not wait for this milestone.)

> [!important] Changed by the owner, 2026-11-07: "Separate container for it"
> The owner: "CodeHardener is worthy of its own container". The container and image are named `codehardener`. It works standalone, with its own setup page and login, published on 127.0.0.1 only when run alone (test `test_codehardener_standalone_setup_and_scan`). It pairs into the stack when the main container is present. Below, `bulletproofsoftware-scanner` means this `codehardener` container.
>
> Tasks 7.1 to 7.4 below now build the companion container `bulletproofsoftware-scanner` from codehardener's existing Alpine images. There is no Ubuntu rebuild of the tools.
> - **7.1** becomes: make one Alpine image with backend, worker, dashboard, Postgres and Redis under a supervisor, with tini as PID 1, its own volume and no published port. The test `test_scanner_publishes_no_port` replaces the tool-version test, which now runs inside the scanner image.
> - **7.2** stays, inside the scanner container. It adds the pairing step: the main container's setup writes the API key once, and the test `test_pairing_refused_once_paired` checks that a second pairing attempt is refused.
> - **7.3:** the Claude bridge stays in the main container. The scanner calls it over the private network `bulletproofsoftware`, and the test `test_bridge_rejects_request_from_outside_network` checks that a request from outside that network is refused.
> - **7.4:** the pids limit applies to the scanner container only.
> - **New:** the README shows both `docker run` lines and the `docker network create bulletproofsoftware` step. The main container's scanner light reads "not installed" when the scanner is absent (test `test_scanner_absent_light_amber`).
> - Release: CI publishes `ghcr.io/bulletproofsoftware-ai/bulletproofsoftware-scanner` alongside the main image (Milestone 9).

### Task 7.0: Gate

- codehardener's `chk_findings_dataflow` constraint fix and migration, and `golang.org/x/net` v0.62.0, are released, and an independent verifier pass (VERDICT-22) is PASSED on that release.
- Re-read the release tree. The design's codehardener section came from FU17 `c905566`, not the release tip.

### Task 7.1: Scanner tools on Ubuntu (glibc) for both architectures

- Port the tool installs from `Dockerfile.scanner` (Alpine) to `build/components/codehardener-tools.sh` with the same versions and checksums (`floors.txt`), with an explicit branch for each `TARGETARCH` and a failure for anything else.
- A tool with no arm64 build is listed in `docs/measurements.md` and reported by the scanner as "skipped on arm64".
- Test: `test_codehardener_tools_versions_match_floors`, which runs each tool's `--version` against `floors.txt`.

### Task 7.2: Backend, worker, dashboard

- Backend on `127.0.0.1:4000` with `NODE_ENV=production`, the worker as its own s6 service, and the dashboard (Next.js, `NEXT_PUBLIC_API_URL=/api/codehardener` at build) routed at `/codehardener`.
- Postgres database `codehardener` with migrations. Queue on Valkey.
- First user created at first start through the API.
- Tests:
  - `test_codehardener_refuses_placeholder_jwt`;
  - `test_codehardener_scan_fixture_repo_stores_findings` (definition of done 7).

### Task 7.3: In-container Claude bridge

- `scripts/claude-bridge.mjs` runs as an s6 service under user `bp` with the shared `CLAUDE_CONFIG_DIR`. `CLAUDE_BRIDGE_URL` is `http://127.0.0.1:7010`, and the HMAC and token files are generated through `secret`.
- Before sign-in, the AI stages report "skipped: Claude not signed in".
- Tests:
  - `test_bridge_reports_not_signed_in`;
  - `test_bridge_rejects_bad_hmac`.

### Task 7.4: Process limit

- Measure the peak process count during a scan plus all services, and set the README's `--pids-limit` to that peak plus 25%.
- Test: `test_scan_under_pids_limit`.

---

## Milestone 8: upgrades, backup, restore, the `bp` CLI

### Task 8.1: Versioned migrations and downgrade refusal

- On start, compare `/data/state/version` with the image version.
  - Same: start.
  - Older data: back up to `/data/backups/<old>`, run every component's migrations in lock order, and on success write the new version.
  - Newer data: refuse and change nothing.
- Tests:
  - `test_upgrade_from_previous_tag_keeps_data`;
  - `test_failed_migration_stops_and_keeps_backup`;
  - `test_downgrade_refused_and_data_untouched` (Review Focus 3).

> **Note, 2026-11-19: how Task 8.1 was built.** It follows the 8.2 design file's section on Task 8.1 and its decision 10 (one version: `/opt/bp/etc/version`, from `BP_VERSION`). The choices below that neither settles were **made autonomously on 2026-11-19, pending the owner's review**. `docs/backup.md`, "Upgrades", is the owner's guide; `SECURITY.md`, "Upgrades", lists what is accepted.
>
> 1. **Where the check runs.** `init` and `firststart` (`bin/init`, both modes) compare `/state/version` with the image's version first, through `lib/bpversion` (semantic-version precedence; a version that does not parse is refused). Newer data, or an unreadable version: exit 7 with one line naming both versions and what to do, before any step. `init` mounts the state volume read-only, as before.
> 2. **The upgrade command.** The exporters can run unattended in front of `firststart` only behind a compose profile: a required dependency on a profiled service makes a plain `up` an invalid project, and an unprofiled exporter would break the one-writer rule and mount the archives on every start. So the upgrade is `docker compose --env-file images.lock pull` and then `docker compose --env-file images.lock --profile upgrade up -d`, not the design's plain `up -d`. The profile `upgrade` has `pre-upgrade-begin`, one `pre-upgrade-<row>` per saved row (each its `backup-<row>` block under another name and profile), and `pre-upgrade`, the assembler. `firststart` waits for `pre-upgrade` as an optional dependency (`required: false`). The 8.3 banner's command needs the profile too (release two).
> 3. **First start does not trust the order.** It migrates older data only when `/state/pre-upgrade/<old>` records the archive, which `pre-upgrade` writes once the archive is complete (a named exception: `pre-upgrade` writes the state volume as its owner, 7000). Without it, after a plain `up`: exit 8, nothing changed, and the line names the upgrade command. A rerun after a failed migration finds the record and backs up nothing again.
> 4. **The archive.** `pre-upgrade-<old>.tar.zst`; its manifest names the data's version, so the old release restores it (changed by review round 1, choice R3 below: the new release restores it). If that name is taken, `pre-upgrade-<old>-<UTC>.tar.zst`.
> 5. **No version recorded** (a new install, a restore, a stack from before this task) is treated as a new install: the store steps run, every migration is marked done without running (logged `baseline`), and the image's version is written. The design's "and empty volumes" cannot be checked: `firststart` cannot read the other volumes.
> 6. **Migrations.** `images/init/rootfs/opt/bp/lib/migrations/NN-<name>.sh`, run by the store steps' runner with its rules (markers `/state/migrations/<name>.done`, 0600 in a 0700 folder, a `.check`, resume), after the store steps. "Lock order": each file names its component (`# component: <name>`), the stack's own (`bulletproofsoftware`) first, then `components.lock`'s order; an offline test checks it. The set is empty, and `lib/migrations/README` documents it. A migration runs with `firststart`'s mounts and network, so it can change the stores, not another service's volume.
> 7. **Restore takes only its own version.** A restore records the image's version (the state volume is not in an archive), so an older archive would never be migrated. `bp restore` now refuses an archive of an older version as well as a newer one: restore with the release that wrote it, then upgrade. This changes Task 8.2's behaviour. (Review round 1, choice R3 below, adds the one exception: the archive of an upgrade, restored by the release that wrote it.)
> 8. **Tests.** The plan's three tests are in `tests/container/test_upgrade.py`. There is no previous release tag, so "previous" is this tree's init image built with `BP_VERSION=0.0.0-0.prev`, which sorts below `0.0.0-dev` (`0.0.0-prev` would sort above it). The failed-migration test injects test-only migrations into the state volume through `BP_MIGRATIONS_DIR` in its own override file. The offline tests are in `tests/unit/test_migrations.py`. The container tests were written to pass and were not run in this lane.
>
> **Review round 1 (FAIL, 9 findings), fixed 2026-11-19. The choices below were made autonomously on 2026-11-19, pending the owner's review.**
>
> R1. **Nothing of the new release writes older data before its backup** (finding 1). `init` now runs the same gate as first start before any of its steps: on older data without a current record of its backup it runs none and exits 8. The compose order is the backup one-shots, then `init`, then first start, then the services: `init` waits for `pre-upgrade` (optional, as first start does). The backup dumps Postgres and snapshots Qdrant through their servers, and those waited for `init`, which would have been a cycle; so `pre-init` is new, init's own block (`x-init-base`) running `init early`: on a new install or data of its version it runs init's steps before the stores start (they are idempotent, and `init` runs them again after), on older data none. Postgres, Qdrant and `pre-upgrade-begin` wait for `pre-init`; everything else waits for `init`, which a new compose test checks for every service that mounts a volume. The two stores are the named exception (`BEFORE_THE_GATE`; `SECURITY.md`, "Upgrades"). Not chosen: the long-running services waiting for first start (it would put the home app's `/setup` page and its lights behind first start, against Task 3.1 and call 7), or taking the stores' backup from stopped copies of their volumes (a second server on a volume an old container may still hold).
> R2. **The record is bound to the data** (finding 2). It is `<archive> <sha256> log=<size>:<mtime_ns>`, the fingerprint of `/state/firststart/log`, which every start of every release appends to (a line per store step, run or skipped). A record whose fingerprint differs is stale: `init` and first start refuse (exit 8), and the upgrade command takes a new archive, `pre-upgrade-<old>-<UTC>.tar.zst`; the stale one is kept. First start of the new release writes that log too, so when it stops before its version is written (a failure, TERM, INT, HUP) it binds the record to the log again (`bpversion rebind`), and resuming uses the same backup; only an outright kill leaves the record stale, and the upgrade command then makes a second backup, never fewer. `bp upgrade begin` also stores the fingerprint in the run and `bp upgrade backup` refuses when it changed during the backup.
> R3. **The archive names its writer** (finding 3). The manifest has `written_by` beside `version`. `bp restore` takes an archive whose data is older only when `written_by` is its own version (an archive without the field counts as written by its version), and refuses everything else as before. "Go back" is: restore the archive with the new release into fresh volumes, the `state` volume included, then start the old release. The restore records the data's version in `/state/restored` ("loading", then "loaded" before `.restore` is removed): with no `/state/version`, init and first start read it; while loading, they run their steps so phase two can load the stores, and first start marks no migration and records no version; once loaded, the new release refuses (exit 8) and the old release takes the data as a restore of its own. `restore-begin` mounts `/state` read-only, `restore` and `restore-stores` read-write (named writer exceptions, user 7000).
> R4. **The files that decide what runs** (finding 4): the version file, the records and their folder are refused unless owned by the reading user (7000) with no group or other write bit; an `OSError` reading a record is a refusal with one line, not a traceback.
> R5. `bp upgrade backup` checks the run's version against `/state` before it records anything (finding 5).
> R6. Versions (finding 7): a numeric identifier has no leading zero, in the pre-release too (`layout.VERSION` and the five Dockerfiles' check of `BP_VERSION`).
> R7. Tests and texts (findings 6, 8 and 9): `docs/backup.md` says what the one-shots write when there is nothing to upgrade; the downgrade test compares all 13 volumes, with every entry's `st_mtime_ns`, and the plain `up` on older data compares them too, the two stores that start aside; `init`'s exit-8 line names `docker compose --env-file images.lock --profile upgrade logs pre-upgrade`.
>
> **Review round 2 (FAIL, 8 findings, none High): the follow-ups, built 2026-11-19. The choices below were made autonomously on 2026-11-19, pending the owner's review.** `SECURITY.md`, "From the second and last review of Task 8.1", says which findings this closes and which stay open (findings 3, 6 and 7).
>
> R8. **A restore that is loading starts nothing** (finding 1). `init` refuses (exit 8) a restore of older data while its stores load, with one line naming `docker compose --env-file images.lock --profile tools run --rm restore-stores`, so no service that waits for `init` starts on that data; `pre-init` still runs its steps on it. The second phase of the restore no longer waits for `firststart` but for `restore-store-steps`: `firststart`'s block behind the profile `tools`, running `init stores-for-restore`, which waits for `pre-init` and the two stores, not `init`, and takes the data only as a restore leaves it (or at its own version, for a rerun of a killed second phase); older data is refused there (exit 8). `firststart` itself still waits for `init`. A compose test (`restore_chain_violations`, five mutants) and a `test_migrations` case pin it; the graph stays acyclic. Not chosen: `firststart` waiting for `pre-init` instead of `init`, as the review proposed. On older data `pre-init` runs no step, so first start would then run beside `init`'s steps after the backup: a store step that needs a secret `init` makes in that release (as `30-memory-postgres` needed memory's password when pull request 39 added it) would race it, and on a plain `up` first start's own check, which sees the `state` volume alone, would be the only one before a migration.
> R9. **The record is bound to the newest change time of the data** (finding 2). The fingerprint is `state=<ns> volumes=<ns>`: the newest `st_mtime_ns` or `st_ctime_ns` (lstat, no link followed) of every entry of the `state` volume (its root's own times and `pre-upgrade/` aside) and of the archive's file volumes (the table's rows of kind `files` and `sqlite`, the secrets aside), each walked as deep as user 7000 can list it, which in the stack is each volume's root. `bp upgrade begin` takes it before the first part is read and `pre-upgrade-begin` now mounts those seven volumes read-only where `init` does; `init` compares both parts, first start the `state` part; an entry newer than the record is stale. Postgres, Qdrant, the secrets and Valkey are not covered, and a walk past 100,000 entries is refused, not cut short: `SECURITY.md`, "The record of the backup sees only what user 7000 sees". A rebind (first start stopping early) records `volumes=-`: the services that wait for `init` have written the file volumes by then. A killed migration's own writes now make the record stale too, as `docs/backup.md` already said of a kill.
> R10. **The fingerprint's files are checked** (finding 4): the `state` volume's root, `firststart/` and its log are refused unless they are the reading user's and writable by no one else.
> R11. **A fresh state volume** (finding 5), for "Go back", holds nothing but the empty folder `firststart` that the init image makes (and this restore's own record, on a rerun); anything else is refused with one line naming what is there.
> R12. **Stop the old release first** (finding 8): `docs/backup.md`, "Upgrades", says `docker compose --env-file images.lock down`, without `-v`, before the upgrade command, because a container that is the same in both releases is not recreated and keeps writing through the backup.
>
> **Review round 1 of the follow-ups (FAIL, 2 Medium, 4 Low), fixed 2026-11-19. The choices below were made autonomously on 2026-11-19, pending the owner's review.** `SECURITY.md`, "From the second and last review of Task 8.1", lists them as fixed.
>
> R13. **Change times only** (finding 1, Medium). The fingerprint is the newest `st_ctime_ns` alone. An entry's `st_mtime` is whatever its owner sets (a restore sets the archive's), so one stamped in the future would have hidden every later change. Not chosen: capping `st_mtime` at the clock (an owner can still set it to just before the record).
> R14. **A second phase killed after it recorded the restore as loaded** (finding 2, Medium) is finished by running `restore-stores` again. `restore-store-steps` mounts the backups volume read-only (as 7000, still with no group of the tools), and `init stores-for-restore` asks `bpversion restore-finished`: when `/state/restored` says loaded with the sha256 of the restore still open in `.restore`, it runs no step and exits 0, and `bp restore stores` then records it again and removes `.restore`. Every other loaded restore is refused (exit 8) as before.
> R15. **A half-written record of the restore** (finding 3, Low): the freshness check ignores regular files named `.restored.tmp.<digits>`, and the restore removes them before it writes the record, saying so.
> R16. **One runner of the store modes** (finding 4, Low). `firststart` and `restore-store-steps` (`init stores`, `init stores-for-restore`) open `/state/.lock` as fd 9 and take `flock(LOCK_EX|LOCK_NB)` on it through `bpversion lock 9` after their first check, then check again under it. The lock belongs to the open file, which only the runner holds (no step or check inherits fd 9), so the kernel releases it when the runner ends, however it ends: a killed run never wedges it. A second runner exits 9 with one line; a link or anything but a regular file there is refused (exit 5). `.lock` is not part of the fingerprint. Not chosen: `mkdir` as the lock (a killed runner leaves it, and telling a stale one from a live one needs a pid that another container cannot check).
> R17. **A fingerprint later than the clock** (finding 5, Low) is refused when the record is written and when it is read, with one line saying to start the upgrade again.
> R18. **The walk follows no link** (finding 6, Low): each folder is opened with `O_RDONLY|O_DIRECTORY|O_NOFOLLOW` through its parent's descriptor, listed with `os.scandir(fd)` and each entry read with `stat(dir_fd=, follow_symlinks=False)`; a folder replaced by a link during the walk is refused as changed. A volume's root that 7000 cannot open is still read with `lstat`, as a mount point.
>
> **Review round 2 of the follow-ups (FAIL, 1 High, 4 Low), fixed 2026-11-19. The choice below was made autonomously on 2026-11-19, pending the owner's review.** `SECURITY.md`, "From the second and last review of the Task 8.1 follow-ups", records Lows 3, 4 and 5, not fixed, and says Low 2 is closed by R19.
>
> R19. **restore-store-steps mounts the open restore's id alone** (the High finding; it replaces R14's mount). R14 mounted the whole backups volume read-only, but the container runs as 7000, the owner of every archive and of the unpacked secrets in `.restore/init/`. Every run of `restore-begin` now writes the archive's SHA-256 alone into `.restore/restore_id/sha256` (0600, in a 0700 folder of 7000's; the folder is made anew unless it is already that), the same way `.restore`'s other folders are made; `restore-store-steps` mounts that folder alone at `/restore-id`, read-only, by subpath (`volume: {subpath: .restore/restore_id}`), and `bpversion restore-finished` reads it with `upgrade.open_restore_id`, refusing a folder or id that is not 7000's alone (`_owned`: closes Low 2). The id is inside `.restore`, not beside it, so the two cannot disagree: `bp restore stores` records the restore as loaded, then ends it with one `rename` of `.restore` to `.restore.tmp.<pid>` (the id goes with it), then removes that. Killed before the rename: the restore is open with its id, and a rerun finishes it. Killed after it: no restore is open and no id is there (compose then refuses to start `restore-store-steps`: the subpath does not exist), and the next `restore-begin` or backup removes the renamed folder. During phase one the id may be missing while `.restore` exists; phase two needs a complete phase one, whose `restore-begin` wrote it. Not chosen: a folder `.restore-id` beside `.restore` (as the review proposed), because removing two paths can be killed between them, which leaves an id with no open restore and a rerun that cannot finish; and recording the closing step in `/state` alone, which has the same gap.

### Task 8.2: `bp backup`, `bp restore`, `bp status`, `bp doctor`

- `bp backup` writes `/data/backups/bp-<version>-<utc>.tar.zst`, containing a `pg_dump` per database, Qdrant snapshots, the SQLite files, `/data/secrets`, `/data/home` and `/data/claude` (without session cookies).
- `bp restore <file>` restores into a fresh volume.
- `bp status` prints every light.
- `bp doctor` prints the bind-mount, memory and Ollama checks. No check of the other containers' pids limits (doctor shows its own): the process limits are `pids_limit` in compose, on `workspace` (2048) and `claude-install` (512), and on no other service (the owner, 2026-11-20; SECURITY.md, "Process limits").
- Tests:
  - `test_backup_restore_into_fresh_volume_roundtrip`;
  - `test_status_matches_home_lights`.

> **Note, 2026-11-18: how Task 8.2 was built.** The plan gives no recommended option for the choices below. They were **made autonomously on 2026-11-18, pending Marc's review**. `docs/backup.md` is the owner's guide; `SECURITY.md`, "Backup and restore", lists what is accepted.
>
> 1. **Where `bp` lives.** `/opt/bp/bin/bp` in the init image runs backup, restore, the archive commands and doctor. `bp status` is `/opt/bp/libexec/bp` in the python-services image, because the lights live in the home app. The owner runs each with one `docker compose` command; every tool is a one-shot behind the compose profile `tools`, which `docker compose up -d` never starts.
> 2. **Where the archive goes.** A new named volume `backups` (the plan's `/data/backups`): root 7000:7020, mode 2770. Group 7020, "backup", is new; only the tools carry it. (7009 was the first choice; 7009 to 7017 are taken by pull request 39.) The archive is `bp-<version>-<utc>.tar.zst`, mode 0600, user 7000. zstd is Python 3.14's own `compression.zstd`: no new package.
> 3. **One row per service.** `images/init/rootfs/opt/bp/etc/backup-table`, `<service> <kind> <target>`. A compose volume or service without a row fails the offline suite.
> 4. **Methods.** Postgres: `pg_dump` per database from a one-shot on the pinned Postgres image, with a pgpass file on tmpfs. Qdrant: a snapshot per collection, one at a time. SQLite: the online backup. Files: a tar by the owner's user; a link, a special file or a file of another user stops the backup.
> 5. **Scope.** Saved: `secrets`, every Postgres database, every Qdrant collection, `event-router-data`, `bphome-data`, `work`. The plan's line above names `/data/home` and `/data/claude`; on main these are `bphome-data` and nothing yet (Claude Code is a follow-up row). `work` is saved because "backup covers every volume" and losing the user's projects is the worse error. Not saved, each with its reason in the table: `valkey-data` (**Needs Marc**), `state`, the raw store folders. Follow-up rows: metrics-engine, runtime-security, compliance, memory, Claude Code.
> 6. **Archive protection.** No encryption in this release (**Needs Marc**).
> 7. **Restore.** Only into fresh volumes; the archive is read as hostile; a newer version is refused. It is two commands: `restore` puts the secrets and the file volumes back before anything has started, `restore-stores` starts init, the stores and first start and loads the dumps and snapshots. This differs from the first sketch in one point: the file volumes go back in the first command, with the secrets, not after the stores, so that every target is checked for freshness before any is written. The one-writer rule is not loosened: each tool that writes a volume is a named exception row.
> 8. **`bp status`** prints `health.collect`, the page's own view, as `<name>: <colour> (<reason>)`; exit 0 when all are green.
> 9. **`bp doctor`** prints the bind-mount check, Docker's memory against the design's 8 GB (it warns below 7.2 GiB, a choice made here), its own cgroup limits, and where to read the Ollama light. What it cannot check it says.
> 10. **Version.** One build argument `BP_VERSION`, written to `/opt/bp/etc/version` in every own image; `dev.env` sets `0.0.0-dev`. A build without it fails. Task 8.1 and the release pipeline use the same file and argument.
>
> **Settled in review 1 (finding 9, the coordinator's ruling, which reverses item 4):** symbolic links are saved as links and never followed, on backup and on restore; hard links, devices and FIFOs stay refused (docs/backup.md). Postgres roles are not in a dump; the stack's own are made again from the restored secrets.

---

### Task 8.3: Update banner and release flow (the owner, 2026-11-07: "Great")

(Revision 9: the release flow stays in release one; the banner and its four tests are deferred to release two.)

(Note, 2026-11-18, as built: a release is cut by the owner from his Mac with `build/release.sh`, which ends at a **draft** GitHub release; the tag `vX.Y.Z` appears when he publishes the draft. A push to main still runs the tests only (`tests/build/test_release_workflow.py`). Not built, decided by the builder, owner to confirm: the bot pull request from each component repo (it needs a workflow in those repos) and the weekly rebuild that cuts a patch release by itself (the plan names three different triggers for it, no runner can build images today, and nothing may release before the owner's first release). Details: [release.md](release.md).)

**Release flow:**
- Users see only **releases**: a tag `vX.Y.Z` on `bulletproofsoftware`. A push to main runs the tests only.
- Each component repo's release triggers a bot PR on `bulletproofsoftware` that bumps `components.lock`.
- The weekly security rebuild cuts a patch release by itself when image-risk shows a fixed vulnerability.

**Banner** (Revision 9: release two)**:**
- `bulletproofsoftware-front` checks the registry for the newest release tag, using the same pull credential as `docker login`, at most once every 6 hours.
- When a newer release exists, the home page shows "Version X available": the release notes link plus the command `docker compose pull && docker compose up -d`.
- Security releases are marked as such.

**No Watchtower:** it needs the Docker socket, and it would break the ordered backup and migration upgrade.

**Tests** (Revision 9: all four are the banner's, so release two)**:**
- `test_banner_shows_newer_release`;
- `test_no_banner_when_current`;
- `test_security_release_flagged`;
- `test_update_check_failure_is_silent_amber_not_red`.

## Milestone 9: release pipeline

### Task 9.1: Multi-arch build and private publish

(Note, 2026-11-18, as built: by the owner's ruling of that day, "Build and publish from Mac", the images are built for both platforms and published from his Mac by `build/release.sh`, not by CI on a tag. `.github/workflows/release.yml` still fires on a tag `v*` and calls the same script, but cannot publish: it is the dry run. What differs from the text below: on a Mac the full `tests/container` suite runs on arm64 and the smoke test on amd64 under emulation, the reverse of the two bullets; the push is to one image per role (Revision 2), by version tag only, with no `:latest`; the pull check as an invited member waits for the first release, and the key question is answered from GitHub's documentation (classic only), not yet by a pull; the release-checklist gate of the last bullet is not built while Revision 9's open call 2 is open. Decided by the builder, owner to confirm: no `:latest`, a draft release instead of a tag, and the rest of the list in [release.md](release.md).)

- `.github/workflows/release.yml` runs on a tag `v*`:
  - buildx for amd64 and arm64;
  - component fetch with a read-only org key held as an Actions secret;
  - the full `tests/container` suite on amd64;
  - an arm64 smoke test (start, setup, lights green);
  - push to `ghcr.io/bulletproofsoftware-ai/bulletproofsoftware:<version>` and `:latest`, visibility private.
- Verify: `docker pull` as an invited member with only `read:packages`. Confirm whether a fine-grained key works or a classic key is needed, and document the answer in the README.
- (Revision 9, after review round 1: if Revision 9's open call 2 takes its option (b), the workflow refuses to publish a release unless `docs/release-checklist.md` holds a Task 4.6 record for that release's commit in which each of the prohibited actions Task 4.6 lists was refused through Claude Code's real hook dispatch.)

### Task 9.2: Supply-chain checks that block publishing

(Note, 2026-11-18, as built: every check below is a step of `build/release.sh` that ends the run before the publish step, and the publish step refuses unless each one passed for the commit and the images being published. `test_pipeline_blocks_on_planted_placeholder` runs offline in `tests/build/test_release.py` against stand-in tools and a planted value in an exported filesystem, not on a throwaway branch: no runner can build images today. What differs from the text below, decided by the builder, owner to confirm: image-risk and the SBOM read the exported filesystem of each platform (`trivy rootfs`, `syft scan dir:`); the short generic placeholders (`admin`, `password`, `memory`, `changeme`) count only where they stand as a whole value; the licence inventory lists and does not block; cosign signing has both forms, key pair and keyless, and stops with one sentence until the owner has chosen. None of it has run against a real image yet: [release.md](release.md), "Not yet proven".)

- image-risk: no fixable HIGH or CRITICAL.
- gitleaks over the exported image filesystem.
- A placeholder scan that greps the filesystem for `placeholders.txt` values outside that file.
- A personal-data scan using the scrub-gate patterns (the owner's home paths, hostnames and chat ids), which are kept outside this repo.
- An SBOM (syft) attached to the release.
- A licence inventory from the SBOM, with non-permissive items listed for the owner.
- cosign signing.
- Test: `test_pipeline_blocks_on_planted_placeholder`, run on a throwaway branch with a planted value.

---

## Milestone 10: acceptance and independent check

### Task 10.1: README and docs

- A one-page install: `docker login`, the `docker run` line (named volume, `127.0.0.1:8080`), and opening the page. No `--pids-limit`: the process limits are `pids_limit` in compose, on `workspace` and `claude-install` (the owner, 2026-11-20).
- Ollama prerequisites, with the model names.
- Reaching the install over an SSH tunnel.
- Upgrade, backup and restore.
- Measured minimums from `docs/measurements.md`.

### Task 10.2: Clean-machine acceptance

- On a clean Apple Silicon Mac and a clean Linux amd64 machine, using only the README, run the design's definition of done, checks 1 to 12, and record the evidence in `docs/acceptance-<version>.md`.

### Task 10.3: Independent verifier pass

- Write a verifier brief in the style of the release VERDICTs.
- An independent agent tries to break the anti-goals: reach an internal port, find a placeholder or owner-specific value, approve from the terminal user, get a green light on a broken function, start without setup.
- The image goes to the first invited user only on PASS.

---

## Order and dependencies

```
M0 -> M1 -> M2 -> M3 -+-> M5 -> M6 -> M8 -> M9 -> M10
                      +-> M4 --------^
M7 (gated on codehardener 11-10 + VERDICT-22) joins before M9; if it slips, v1 ships without it (Decision 4).
```

(Revision 9: the diagram above and its M7 line no longer describe release one. M6 and M7 are deferred, so M5 leads to M8 directly, and M9 and M10 do not wait for M7. Release one, in the owner's priority order:)

```
M0 -> M1 -> 2.0, 2.1 -> 2.2 -> M3 (3.1 to 3.5) -> M4 (4.1 to 4.10)
   -> 2.3, 2.4, 2.5, 2.7, 2.8, 2.10, 2.11 -> M5 -> 8.1, 8.2, 8.3 (release flow) -> M9 -> M10
Release two: M6 (6.1 to 6.3), M7 (7.0 to 7.4), 2.6, 2.9, 3.6 and the 8.3 banner.
```

The line is a priority order, not a strict chain: a task still starts once its own dependencies are met. Tasks 4.7 to 4.10 start with Milestone 4 (Task 4.10 against Task 4.1 is Revision 9's open call 8), and Revision 9's open call 10 covers the Milestone 3 and 4 tasks that name compliance, docs-portal and process-knowledge-mcp before Tasks 2.3 and 2.10.

## Self-review notes (Claude, 2026-11-07)

- **Spec coverage:** every design section maps to a task.
  - first start: 2.1 and 3.1-3.3;
  - one login: 3.2 and 3.4;
  - Claude Code inside: 4.x;
  - approvals: 5.x;
  - external Ollama: 3.3 and 3.5;
  - licences: Milestone 6 and 9.2;
  - codehardener: 7.x (Revision 9: release two);
  - upgrades and backup: 8.x;
  - distribution: 9.x;
  - security requirements: 1.3-1.5, 4.5, 9.2 and 10.3;
  - definition of done: 10.2.
- **Detail:** Milestone 1 is written at full step level. Milestones 2 to 10 name files, interfaces and tests. Each gets full step detail in its own plan file when it starts, because their exact commands depend on Milestone 1's measurements and the owner's five answers.
- **Not covered, deliberately:** team mode (Decision 2 alternative), Kubernetes, and public distribution.
