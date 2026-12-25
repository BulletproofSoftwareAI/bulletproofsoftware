---
title: bulletproofsoftware, the all-in-one container (design)
project: Bulletproof
type: design
status: draft
date: 2026-11-07
tags: [bulletproof, docker, all-in-one, installer, design]
repo_path: ~/Code/bulletproof/bulletproofsoftware/docs/design.md (github.com/BulletproofSoftwareAI/bulletproofsoftware)
---

> [!info] Canonical copy
> The canonical copy is this file, `docs/design.md`. The build plan is [docs/plan.md](plan.md).

> [!important] Revision 5 (2026-11-30): Code Hardener installs beside the stack and connects itself (F2)
> The owner, 2026-11-30, chose "Own stack, auto-joined": Code Hardener 0.2.2 runs as its own compose project from its published release, installed by `codehardener/codehardener-setup.sh`. The setup pairs it with this stack: a scoped key for the terminal's conductor and a key for the home app that reads and, since 1.0.8, may also change scans (`scans:write`: the dashboard starts them), its backend on the agent network as `codehardener`, and `/work` read-only to its backend and scanner through the work group 7300. The Code hardener view shows Code Hardener's own data, no longer a preview. Where Revision 4 below says Code Hardener waits for release two or shows sample data, this revision wins; plan Milestone 7 (the in-stack companion container) stays in release two.

> [!important] Revision 4 (2026-11-17): release one is the core; Code Hardener and the scheduler wait (plan Revision 9)
> The owner, 2026-11-17: "lets hold back on codehardener at the moment, prioritize development efforts that will allow us to release core components faster" and "I want the dashboard, memory, conductors, orchestrator, etc...". Then: "Core, scheduler deferred too". This reverses Revision 3's "Code hardener in release one". Plan Revision 9 holds the detail, the remaining task count and the open calls; where it and this section differ from anything below, they win.
> - **Not in release one (release two):** Code Hardener (its stack, plan Milestone 7, and its workflows); the built-in scheduler (plan Milestone 6), so memory ships with no scheduled maintenance and nothing imports or runs workflows; markdown-for-agents and its `-browser` image; agent-economics; the settings page; the update banner. The release flow and the weekly security rebuild (plan Task 8.3) stay in release one.
> - **What the user sees instead:** the Code hardener and Economics views, like the PRD and Design views, are previews with fictional sample data, labelled "Preview · sample data", until the tools ship (since 1.0.8 Code hardener and Economics show real data or say "Not connected", and only PRD and Design are previews; the owner's ruling W24; from the owner's ruling W12, 2026-11-23, they said "Release two", and before that "Not installed in this build"). markdown-for-agents and the scheduler do not appear at all. There is no settings page, so the Ollama address is entered on the setup page and the optional outside integrations stay off. There is no "Version X available" line. The README states that memory has no scheduled maintenance (owed by plan Task 2.2).
> - **What is in, in priority order:** memory in the stack; the dashboard with login and lights; Claude Code inside with the conductor, orchestrator, governance, validation-gate and context-guard plugins; then compliance, the other services (event-router's bridges, metrics-engine, a2a-gateway, runtime-security, process-knowledge-mcp and docs-portal, crash reporting), the web approver, upgrades and backup, the release pipeline and acceptance.
> - **New in the workspace for release one** (program plan rows W2-11, W2-13, W2-15 and W2-17; plan Tasks 4.7 to 4.10). These are planned, not built: managed settings that let only the shipped marketplace and MCP servers load; governance's destructive-action, credential-write and secret-output guards armed on install, each failure mode closed or accepted in writing; an install gate, a pre-execution hook on package installs (the package exists, is older than the 14-day cooldown, and is locked or allow-listed; registry misses are logged; an install that cannot be verified is refused); and an egress allow-list for the workspace container (default deny; the list pinned and out of the agent's reach). The CI runner's allow-list and the kernel-sandbox decision are not part of this repo's release one.
> - **Lines below that this revision supersedes,** each marked in place: the containers table (`-scheduler`, `-agent-economics`, `-markdown-for-agents`, stack `codehardener`); the bases' runtime move for economics; "What carries over unchanged" (the scheduler); the first five minutes, step 3; Intent Engineering objective 2 and the Trade-offs' Q4 and Q1 lines; the Goals' codehardener; the owner's codehardener decision; the component table's n8n, economics, markdown-for-agents and codehardener rows; the shared Postgres databases and the Valkey check for economics; the path table and the one-login list; markdown-for-agents' Ollama model; First start steps 3 and 4; the resource drivers; the codehardener section; Definition of done check 7; "Valkey compatibility for economics"; the `/work` exception for codehardener; the trust section's workflow and settings-page lines; Q1, Q3 and Q4 (with its recommended answer's light) in the open questions. Q4's "ship without it" describes release one again, now by the owner's priority ruling rather than codehardener's gate.

> [!important] Revision 3 (2026-11-14): the home page is the BPS.ai Dashboard, and code hardener is in release one
> The owner, 2026-11-14: "I want a BulletproofSoftware.ai (BPS.ai) Dashboard... the single pane of glass for all BPS.ai." Everything below that describes the home page as lights and links is replaced by [docs/dashboard.md](dashboard.md). The owner also ruled "Code hardener in release one", which reverses Q4: every line below that says version 1 ships without codehardener no longer holds. (Revision 4: Code Hardener is out of release one again; those lines describe release one once more.)

# Revision 2 (2026-11-07, later): two compose stacks, not one container

> [!important] This section supersedes everything below that says "one container" or "one image"
> The owner rejected the Ubuntu all-in-one image as a maintenance and security burden. Then, on hearing the alternative: "That is what I meant by container... I am good with the proposal so long as they are prepended with bulletproofsoftware and codehardener". By "container" he meant a compose stack.

**Shape**
- **Stack `bulletproofsoftware`:** one `compose.yaml`, project name `bulletproofsoftware`. Docker Desktop shows it as one row.
- **Install:** download `compose.yaml` and the release's `images.lock`, run `docker compose --env-file images.lock up -d`, then open `http://localhost:8080`.
- **Upgrade:** download the new release's `compose.yaml` and `images.lock`, then `docker compose --env-file images.lock pull && docker compose --env-file images.lock up -d`.
- **Own images are named by digest.** `images.lock` sets `BP_INIT_IMAGE`, `BP_PYTHON_SERVICES_IMAGE`, `BP_WORKSPACE_IMAGE` (Task 1.8) and `BP_FRONT_IMAGE` to `name@sha256:...` references, written by the release build from the digests the registry returned and checked by `build/check_images_lock.py`. `compose.yaml` has no default reference: without the file (or `--env-file dev.env`, which names the locally built `:dev` images for a local build) compose stops with an error, so an install never follows a tag that can be re-pointed.

**Containers in `bulletproofsoftware`: one per service, each runtime with one role image so each patch cycle is shared** (plan Revision 8, 2026-11-15: each service runs in its own container, started from its runtime's role image, as its own uid, mounting only its own secrets directory)

| Container | Contains |
|---|---|
| `bulletproofsoftware-front` | Caddy alone (Milestone 3, slice S1, 2026-11-17; before that, Caddy and the home app under s6). The **only** published port, `127.0.0.1:8080`. |
| `bulletproofsoftware-bphome` | The home/setup app: the service `bphome` of the `-python-services` image, uid 7108, behind its gateway, which relays for `front` only. It publishes no port. |
| `bulletproofsoftware-ollama-relay` | memory's and memory-dashboard's relay to the user's Ollama (Task 2.2, M10): the service `ollama-relay` of the `-python-services` image, uid 7109, behind its gateway, which relays for `memory`, `memory-dashboard` and `bphome` (its light) only. No secret, no volume; on `edge` (its way out) and `internal`. It reads `BP_OLLAMA_URL` alone and is off when it is empty. (Decision made autonomously on 2026-11-18, pending the owner's review: see "The Ollama relay after Milestone 3" below.) |
| `bulletproofsoftware-workspace` | Claude Code (installed at first start), the browser terminal, the seven plugins, and the stdio MCP servers they launch: memory MCP, process-knowledge, `bpc mcp`. |
| `bulletproofsoftware-project-state` | The project-state exporter (plan Task 1.8): the service `project-state` of the `-workspace` image, uid 7300, behind its gateway, which relays for `bphome` only. It mounts `/work` read-only and publishes no port. (Milestone 4, slice S8, 2026-11-18: until then the exporter was the one process of the container named `-workspace`; that name is the terminal's from slice S9 on.) |
| `bulletproofsoftware-event-router`, `-a2a-gateway`, `-runtime-security`, `-authz-broker` (since v1.0.4), `-metrics-engine`, `-compliance` (`bpcd`), `-docs-portal`, `-memory-dashboard`, and `-scheduler` (Milestone 6) | One container per Python service, every one started from the one image `bulletproofsoftware-python-services` (one Python version, each service in its own venv). Each runs as its own uid (the image's `opt/bp/etc/services` table, 7100 up) with its gateway, `stack-gateway`, as entrypoint; no supervisor. (Revision 4: `-scheduler` is release two.) |
| `bulletproofsoftware-memory` (governance HTTP) and `-agent-economics` | One container per Node service, both from the one image `bulletproofsoftware-node-services` (one Node version), uids 7500 and 7501, with the same gateway. (Revision 4 put `-agent-economics` in release two; the owner put it into 1.0.8 on 2026-12-25, as uid 7503, with its migrations in the one-shot `-economics-setup`, uid 7504.) |
| `bulletproofsoftware-markdown-for-agents` | markdown-for-agents with Playwright/Chromium, on the image `bulletproofsoftware-browser` (uid 7600). Kept apart because it is the heaviest and riskiest piece. Its base is whatever Playwright officially supports, isolated here. (Revision 4: release two; release one ships no `-browser` image.) |
| `bulletproofsoftware-init`, `bulletproofsoftware-firststart` | The two one-shots, both from the init image (uid 7000): secrets, then the store steps. |
| `bulletproofsoftware-postgres`, `bulletproofsoftware-qdrant`, `bulletproofsoftware-valkey` | The vendors' official minimal images, pinned by digest and patched by their vendors. |

**Stack `codehardener`** is its own product and its own compose project. Its containers are `codehardener-api`, `codehardener-worker`, `codehardener-dashboard`, `codehardener-postgres` and `codehardener-valkey` (store images *my call*). It is built from codehardener's existing Alpine images, so the tools don't need rebuilding. It works standalone, with its own setup page and login on `127.0.0.1` when alone. When both stacks run, it joins the shared private network `bulletproofsoftware` and appears in the Bulletproof home page behind the one login. (Revision 4: the `codehardener` stack is release two. In release one its view says "Not installed in this build".)

**Bases (the owner's maintenance and security concern)**
- Minimal, continuously patched bases instead of a general distro. The preferred choice is Wolfi/Chainguard-style images for Python and Node, verified in Milestone 1. Exactly **one** Python version and **one** Node version across the stack: **Python 3.14 and Node 26** (the owner, 2026-11-08). The Python 3.12 services and economics (Node 22) move up first (Revision 4: economics, and its move, are release two); `-browser` is exempt and carries what its pinned Playwright image ships. Plan Revision 3 records the rest of the 2026-11-08 resolutions.
- Patching is automatic: dependency bots, a scheduled weekly rebuild of every image, and a release only when the image-risk check is clean. A CVE fix rebuilds only the containers that carry the affected component.

**What carries over unchanged from below:**
- the setup page and its three inputs;
- generated secrets and placeholder refusal;
- one login;
- the governance web approver;
- Claude Code inside (now in `-workspace`);
- external Ollama;
- the built-in scheduler instead of n8n (Revision 4: release two; release one has neither, and memory ships with no scheduled maintenance);
- one person per install;
- local-only v1;
- the private ghcr images (one per container, plus the `compose.yaml` as a release asset);
- the anti-goals: only `-front` publishes a port, no Docker socket, no privileged, no root after start;
- the definition of done, run against the stack.

**What changes in the mechanics:**
- **Supervisor:** ~~s6 now runs only inside `-python-services` and `-node-services`.~~ (Plan Revision 8.) No service container runs s6: each runs one service, started and restarted with backoff by its gateway, the entrypoint, with Docker's own init (`init: true`) as PID 1. ~~Only `-front` keeps s6, for Caddy and the home app, until Milestone 3's spec check.~~ (Milestone 3, slice S1, 2026-11-17.) No container runs s6: `-front` runs Caddy alone under Docker's own init, and the home app is the service `bphome` of the `-python-services` image, in its own container. Compose starts the containers in order with `depends_on` plus health checks, and restarts a container (`restart: unless-stopped`) only when its gateway fails.
- **First start:** a one-shot container, `bulletproofsoftware-init`, generates the secrets and runs every database and Qdrant init, then exits. The other containers wait for it with `depends_on: condition: service_completed_successfully`.
- **Secrets:** each container mounts only its own secrets directory, read-only: exactly one `/secrets/<own>` per container (plan Revision 8). A value two containers need is copied into the second one's directory by `init` (`etc/shared-secrets`), its source staying in the owner's own directory.
- **Networks:** containers talk on an internal compose network. Only `-front` joins a published port. (Plan Revision 8: no new network. Every service binds 127.0.0.1 in its own container, so no other container reaches its port; its gateway is the container's one listener on `internal` and relays only for the peers its `BP_GATEWAY_ALLOW` names, `front` for every service, `bphome` (the home app, for its light) for every service but itself, plus the callers the design names.)
- **Health:** each container has a Docker health check that exercises its function, and the home page's lights read those checks. (Plan Revision 8: one light per long-running container. The home app reads each service container's gateway, `GET /healthz/services` on `:8099`, which runs the service's own check and, while the service is down, reports its restart count and last exit; it never touches the Docker socket. One more light, "First start", is not a container: it is green only when every store step the release's init image ships has its marker, `/state/firststart/<name>.done`, which `-bphome`, the home app's container, reads through a read-only mount of that one directory of the `state` volume. So `/healthz` is never 200 while first start is unfinished, even when `-bphome` and `-front` are started by hand, and an upgrade that adds a step reads red until the step has run.)

# Why this exists

The owner, 2026-11-07: "I want this to be a comprehensive solution that is easy installation should result in a single docker container named bulletproofsoftware. Someone should be able to install and start using all functionality from all repos with very little effort."

Today, nobody can. There are 18 repos plus codehardener, each with its own install guide:
- seven services, each with its own Dockerfile;
- seven Claude Code plugins;
- four separate compose files.

Nothing publishes images, nothing wires the services together, and five first-run steps are manual: compliance's TOTP init, memory's database init, the n8n workflow import, dashboard password hashes and the DRM-canary credential. Memory also ships `changeme-*` keys that nothing rejects. An invited team trying "Bulletproof" today would give up before seeing it work.

# Who it is for, and the first five minutes

The audience is invited teams and customers: people the owner adds to the BulletproofSoftwareAI organization, trying the whole stack on their own laptop or server (the owner's choice: "Invited teams/customers").

1. **Get the image.** The person runs `docker login ghcr.io` once with a GitHub key, then runs one `docker run` command, copied from the README, that names the container `bulletproofsoftware` and mounts one data volume.
2. **Set it up.** They open `http://localhost:8080`. A one-time setup page asks for three things:
   - an admin password;
   - a scan of the authenticator QR code (TOTP);
   - the address of their Ollama.

   Everything else (every service key, database password and token) is generated by the container and kept in the data volume.
3. **See it running.** The home page shows a green or red light per service and links to every dashboard: memory, compliance portal, agent economics, docs portal, codehardener and n8n. (Revision 4: in release one the agent economics and codehardener views say "Not installed in this build", and n8n is gone, plan Revision 3.)
4. **Start working.** The home page has a browser terminal running Claude Code with all seven Bulletproof plugins installed and connected to the services. The person signs in once with their own Claude subscription and starts work, for example `/conductor-dev:conduct`.
5. **Approve risky actions.** When governance pauses an action for approval, it appears on the home page and in the terminal, and they approve or deny it there.

After that, one login covers the home page and every dashboard.

# 3.6 Intent Engineering

Drafted by Claude on 2026-11-08 from this note's Goals, Anti-goals, Security requirements, Definition of done, Revision 2 and the owner's decisions. It feeds the conductor's `conductor-state.json.intent` block. Where it differs from older single-container text below, Revision 2 wins.

**Objectives (priority order)**
1. Security first: no default or shared secret survives first start. Only the front door is reachable, on 127.0.0.1:8080. No container gets the Docker socket, `--privileged`, host networking or added capabilities. Nothing runs as root after start.
2. Every function of the Bulletproof repos works wired together in the `bulletproofsoftware` compose stack, proven by function-level health checks and the 12 Definition of done checks. codehardener ships as its own stack later (Q4). (Revision 3 reversed this sentence; Revision 4 restores it. Release one also leaves out the scheduler, markdown-for-agents and agent-economics.)
3. An invited user goes from the README to working, using `docker compose up -d` plus a three-input setup page (admin password, TOTP, Ollama address).
4. Easy to keep patched: one image per role, minimal pinned bases, weekly security rebuilds, and safe upgrades (backup, migrations, downgrade refusal).
5. Runs on linux/amd64 and linux/arm64, within 8 GB of Docker memory on a 16 GB Apple Silicon laptop.

**Trade-offs (what wins when two goals conflict)**
- Security over convenience: if a feature needs a weaker default, it ships off, or it doesn't ship.
- Patchability over fewer containers: separate role images, never one fat image.
- Truthful health over a clean dashboard: a red or amber light with a one-line fix beats a green light that isn't true.
- Shipping v1 over waiting: v1 ships without codehardener (Q4), team mode (Q2) or remote access (Q5). (Revision 3 reversed the codehardener part; Revision 4 restores it.)
- Tested code over bundled tools: the built-in scheduler replaces n8n (Q1). (Revision 4: the scheduler is release two; release one bundles neither.)
- Real measurements over estimates: durations come from measured rates (Task 1.6), never guesses.

**Delegation boundaries**
- *The conductor may do these without asking:* create branches, commits and pull requests in `BulletproofSoftwareAI/bulletproofsoftware`; merge to its `main` once every gate passes; open pull requests on component repos for the work the plan assigns them (Task 2.0 runtime alignment, Milestone 5 governance); and pin any dependency that meets the 14-day cooldown or its exceptions in 3.6.
- *It must ask the owner first:* before cutting a release or tag, publishing images to ghcr.io, merging or releasing in any component repo, inviting any user or changing repo visibility or access, changing anything on the owner's machines or servers or in his global Claude configuration, pinning a version younger than 14 days, spending money, or departing from this design or the plan.
- *Report:* to the owner at each milestone, with measured numbers.
- *Scope of "ask first":* it governs the conductor's own actions during the build. The shipped CI's weekly security rebuild may cut a patch release by itself when the image-risk check is clean (the owner, 2026-11-07, reconfirmed 2026-11-08).

**Hard limits (never crossed, even if the owner's later wording seems to allow it)**
- No placeholder, default or shared secret in any image or past first start. Each service refuses known placeholders.
- No published port except the front door, and only on 127.0.0.1 by default.
- No Docker socket, `--privileged`, host network or added capabilities in any container.
- No metered Anthropic API key anywhere. `ANTHROPIC_API_KEY` stays empty, and Claude Code uses the user's own subscription sign-in.
- Claude Code is never copied into an image; it installs at first start from Anthropic's official installer.
- Nothing from the owner's private setup ships: personal hostnames, home paths, chat ids, vault paths, notes or personal agent configuration. The exact patterns live in the scrub-gate configuration, outside this repo.
- No public distribution: the repos and images stay private and invitation-only.
- Every pinned base image and tool is pinned by version plus digest or checksum and respects the 14-day cooldown. First-party components (the BulletproofSoftwareAI repos in `components.lock`) are exempt from the cooldown (the owner, 2026-11-08); third-party bases, packages and tools are not, except a same-vendor security rebuild (the vendor's own rebuild to fix a CVE), which skips the cooldown and is still pinned by exact version plus digest (the owner, 2026-11-08, later). The owner's ruling of 2026-12-07 admits exactly two more third-party packages younger than 14 days, and nothing else: npm `cross-spawn` 7.1.1 in memory's server (since v1.1.30; v1.1.31 keeps it) (fixes CVE-2026-137197 HIGH, CVE-2026-137198 HIGH and CVE-2026-137199 CRITICAL), admitted only by name, version and integrity in `build/check_npm_cooldown.py` (`EXCEPTIONS`) together with the matching exception line in `build/components/memory.npm-cooldown`; and Wolfi `openssl-4.0` 4.0.4-r0.

**Prohibited behaviors**
- Stubs, placeholders or "TODO later" code. Every task ships complete, working code with its tests.
- A health check that tests only a port, or reports green without exercising the function.
- Skipping, weakening or deleting a test, gate or hook to make a run pass. That includes `--no-verify`, a `SKIP` counted as a pass, or a mutant that survives without a recorded reason.
- Claiming "done" without the command output that proves it.
- Pushing with the owner's personal GitHub credential. Commits use `bulletproofsoftware-ai <opensource@bulletproofsoftware.ai>` with explicit pathspecs (never `git add .`), and nobody force-pushes `main`.
- Copying the owner's private files, paths or config into the repo or an image.

# Goals

- One image, one container named `bulletproofsoftware`, and one data volume. "Literally one container", in the style of GitLab Omnibus (the owner).
- Every function of the 18 repos plus codehardener works inside it, wired together, with no manual configuration beyond the setup page. (Revision 4: release one leaves out codehardener, the scheduler, markdown-for-agents and agent-economics.)
- First run takes three inputs: admin password, TOTP scan and Ollama address.
- Upgrades: pull the newer image and restart. Data and settings survive, and migrations run automatically.
- It runs on Intel/AMD and Apple Silicon: linux/amd64 and linux/arm64 (the owner).
- It's private: the image is published to GitHub's container registry under BulletproofSoftwareAI and visible only to invited members (the owner: "Prebuilt private image").

# Non-goals

- Kubernetes, Helm, multiple nodes, or scaling individual services. It scales as one unit.
- Bundling Ollama or any model. Ollama is external (the owner: "Use an external Ollama").
- A hosted or SaaS version, or Windows containers.
- Public distribution. The repos and the image stay invitation-only.
- Hardened mode for governance. It needs macOS root-owned paths (`docs/HARDENED-MODE.md:25,44`).
- The owner's private overlay. Personal hosts, chat ids, vault paths, notes and personal agent configuration never ship.

# Anti-goals (it fails even if it "works")

- **Any placeholder or shared secret ships in the image or survives first start.** It's a security product, so a default credential is a failure.
- **Any internal service port is reachable from outside the container.** Only the front door is published, and by default only on 127.0.0.1.
- **The container needs the Docker socket, `--privileged`, or host networking.**
- **A service silently does nothing because something isn't configured,** for example the governance gate inert without Telegram, the validation gate blocking every completion with no judge, or context-guard silent without its status line. Every such state shows red on the home page with a one-line fix.
- **The home page shows a green light for a service that isn't actually doing its job.** Health checks must exercise the function, not just the port.
- **Anything from the owner's machines appears in the image:** paths, hostnames, keys or personal config.

# Decisions made by the owner (2026-11-07)

| Topic | Decision |
|---|---|
| Audience | Invited teams and customers on their own laptop or server |
| Shape | Literally one container (all services and databases inside, under a supervisor, one data volume) |
| Claude Code plugins | Claude Code installed inside, with all seven plugins pre-installed and wired; the user signs in with their own subscription |
| AI models | External Ollama; none in the image |
| Front door | Web home page plus a browser terminal |
| Distribution | Prebuilt private image, built by CI per release, on ghcr.io under BulletproofSoftwareAI |
| First start | Setup page; the container generates all keys; one login for everything |
| Governance approvals | Approve or deny in the web home (and terminal); Telegram optional (new work in the governance plugin) |
| codehardener | Included, after its 11-10 fixes (Revision 4: release two) |
| Platforms | linux/amd64 and linux/arm64 |

# What goes in

Facts come from the 2026-11-07 read of all 18 repos' main branches. Runtime behaviour is not yet tested.

| Component | Kind | Runtime | Port (inside) | Store |
|---|---|---|---|---|
| memory MCP server | MCP (stdio) + governance HTTP | Node 26 | 5681 | Qdrant, Postgres (pgvector), Memgraph (optional) |
| memory dashboard | web | Python 3.14 | 8092 | reads memory stores |
| memory operations | 33 scheduled n8n workflows (Revision 4: none runs in release one; memory ships with no scheduled maintenance) | n8n | 5678 | n8n's Postgres DB |
| compliance `bpcd` + `bpc` + plugin | server, CLI, MCP, 3 hooks | Python 3.12 | 8740 | SQLite + keys in its data dir |
| event-router | service | Python 3.12 | 8085 | SQLite DLQ, YAML config |
| metrics-engine | service | Python 3.12 | 8086 | SQLite |
| agent-economics API (since 1.0.8, without its own dashboard; Revision 4: release two) | service + nginx static | Node 22 | 8097 (+ static) | Postgres, Redis |
| a2a-gateway | service | Python 3.12 | 8100 | none |
| runtime-security | service | Python 3.12 | 8093 | SQLite |
| authz-broker (AAB; added 2026-12-09, for v1.0.4: a2a-gateway's policy decision point) | service | Python 3.14 | 8440 | SQLite (signed, hash-chained decision ledger) + its policy file |
| markdown-for-agents (Revision 4: release two) | service | Python + Playwright/Chromium (Ubuntu noble) | 8090 → **remapped** | in-memory |
| process-knowledge-mcp | MCP (stdio) | Python 3.12 | none | Qdrant collection `process_knowledge` (384-dim) |
| docs-portal | web | Python (FastAPI, WeasyPrint) | 8090 → **remapped** | serves files from `DOCS_ROOT` |
| conductor-kernel, conductor-dev, context-guard, governance, orchestrator, validation-gate | Claude Code plugins | bash, jq, python3 (governance: PyYAML, httpx, numpy, qdrant-client) | n/a | governance audit DB, plugin state dirs |
| marketplace | plugin catalog (`bulletproof`) | n/a | n/a | pins the seven plugins to tags (bulletproof-compliance as a `git-subdir` source of compliance's `plugin/` directory, at compliance's own release tag) |
| codehardener (Revision 4: release two) | code-assurance platform | see the codehardener section | 7002 (API) | its own Postgres DB (and queue) |
| `.github` | org metadata | nothing to ship | | |

# Architecture

## One image, many services

- **Base:** Ubuntu 24.04 (noble), because markdown-for-agents' Playwright and Chromium need noble.
- **Supervisor:** s6-overlay (*builder's choice; supervisord is the alternative*). It starts the stores first, waits for each to report ready, then the services. It restarts anything that dies and stops everything cleanly on `docker stop`.
- **Runtimes:** side by side under `/opt`:
  - Python 3.12 and 3.14, managed by uv, with one virtualenv per service;
  - Node 22 and 26;
  - Chromium from Playwright.
- **Users:** each service runs as its own unprivileged user, and nothing runs as root after start.
- **Ports:** every internal port binds to 127.0.0.1 inside the container.
- **Data stores (one of each, shared):**
  - PostgreSQL 16 with pgvector, holding the databases memory, economics, n8n and codehardener, each with its own role (Revision 4: of these four, release one has memory's only);
  - Qdrant;
  - Valkey, the BSD-licensed Redis fork, to avoid Redis' current licence (*my call; the builder confirms economics works on it*) (Revision 4: with economics in release two, that check moves with it);
  - no Memgraph in version 1; memory's optional graph tier is off (see Licences);
  - SQLite files for the Python services.
- **Volume:** everything persistent lives under `/data`, a named volume. The event-router notes that SQLite WAL over a Docker Desktop bind mount corrupted its database (`docker-compose.yml:3-7`), so the README tells users to use a named volume, never a bind mount.

## The front door

- **Proxy:** Caddy is the only listener the container publishes, on port 8080.
  - The README's `docker run` publishes it as `127.0.0.1:8080:8080`, so by default only the user's own machine can reach it.
  - Version 1 has no built-in remote access (open question 5, recommended answer). On a server, the README shows how to reach it through an SSH tunnel. Version 1.1 adds a domain setting: Caddy gets a TLS certificate automatically and listens on 80 and 443, with stricter login limits.
- **Path routing:** one site, so the port clash between docs-portal and markdown-for-agents disappears:

  | Path | Goes to |
  |---|---|
  | `/` | home page |
  | `/setup` | first-start page |
  | `/terminal` | browser terminal |
  | `/memory` | memory dashboard |
  | `/compliance` | bpcd portal |
  | `/economics` | economics dashboard (Revision 4: release two; release one shows a labelled preview with sample data, the owner's ruling W24) |
  | `/docs` | docs-portal |
  | `/codehardener` | codehardener dashboard (Revision 4: release two; release one shows a labelled preview with sample data, the owner's ruling W24) |
  | `/n8n` | n8n (dropped, plan Revision 3) |
  | `/api/<service>/` | that service's API, for tools and the plugins |

- **One login:** the home app owns the login (admin password plus TOTP) and the session.
  - Caddy asks the home app (`forward_auth`) before passing any browser request through.
  - Services with their own logins need to trust the front door's identity instead of asking again. Today that covers the bpcd portal's password and TOTP, the memory dashboard's password hash, the economics dashboard's JWT, docs-portal's token, codehardener's users and n8n's owner account (Revision 4: in release one, the bpcd portal, the memory dashboard and docs-portal; economics and codehardener are release two, and n8n was dropped in plan Revision 3). Each needs a small change, or a setting it already has, to accept a trusted header from Caddy on 127.0.0.1. The builder lists, per service, which of the two applies. Where a service can't do either, the setup page sets that service's own login to the admin password, and the home page signs the user in to it.
  - API tokens between services stay. The container generates them, and they never pass through the browser.

## Claude Code inside

- **Install:** Claude Code is installed at build time at a pinned version.
- **Plugins:** the seven plugins are installed at build time from the `bulletproof` marketplace at the pinned tags, with `claude plugin marketplace add` then `claude plugin install <name>@bulletproof`, as documented in the marketplace README (`README.md:24-29`).
- **Config location:** `CLAUDE_CONFIG_DIR` points into `/data/claude`, so the user's sign-in, plugin state and governance audit trail survive restarts and upgrades. The image ships a seed config that first start copies in. Upgrades merge plugin updates and never overwrite the user's own settings.
- **Shipped settings:**
  - context-guard's `statusLine` (it does nothing without it: `docs/INSTALL.md:45-60`);
  - the data directories for governance, context-guard and compliance;
  - validation-gate's judge, set to the user's external Ollama with a named model, and `claude -p` (the user's subscription) when no model is available;
  - the compliance plugin's hooks;
  - memory's MCP server and hooks;
  - process-knowledge-mcp;
  - the event-router token file the hooks read (`~/.claude/state/event-router-token`).
- **Terminal:** the browser terminal (ttyd or equivalent, *builder's choice*) runs a shell as an unprivileged user `bp`, starting in `/work` (a tmux session until the owner's ruling W2, 2026-11-21, removed tmux; since ruling 46, 2026-12-24, one session that outlives the page's connection, kept by `bp-terminal-session`). `/work` is a directory on the volume where users clone their own projects.
  - As built (Milestone 4, slice S9): ttyd 1.7.7 in the `workspace` container, under stack-gateway, on its loopback only, started by `services/workspace/run` with a constant argv and environment after the Claude Code version check, the seed settings and the plugin install. The page, its script and its screen (ghostty-web since the owner's ruling W2; xterm.js before, now the recorded fallback) are the home app's own (`/terminal`); Caddy relays one path to the container, the socket `/terminal/ws`, after the login gate and an exact Origin check, without the browser's cookies. No page or file the browser runs comes from the container the agent controls (this departs from spec M4's open call N11, option a; docs/m4-test-rules.md). Projects go into `/work` by `tar` through `docker compose exec -T -u 7400 workspace` (README, "The terminal").
- **Sign-in:** the user signs in with `/login` in the terminal, using their own Claude subscription. The image holds no Anthropic credential of any kind and never uses an API key.

## External Ollama

The setup page asks for the Ollama URL and checks it is reachable. It then checks the models that need it:
- memory's embedding model;
- validation-gate's judge model;
- markdown-for-agents' injection classifier, which is off by default (Revision 4: release two).

For a missing model, it prints the exact `ollama pull <model>` line. The home page shows Ollama as its own light.

Memory's polarity labelling falls back to regex without local Ollama model files, and that is fine.

**The Ollama relay after Milestone 3** (decision made autonomously on 2026-11-18, pending the owner's review)

Milestone 2 put memory's and memory-dashboard's only way to Ollama, `ollama-relay`, in `-front` as a third s6 longrun beside Caddy and the home app. Milestone 3 (slice S1) made `-front` Caddy alone, with no s6, and gave the home app its own container, `-bphome`, which reaches the user's Ollama itself: `bphome` joins `edge` (compose.yaml, the `bphome` block, with `extra_hosts: host.docker.internal`) and `home/bphome/ollama.py` `check` sends one `GET /api/tags` to the address typed at setup or stored in `ollama.json` (`health.py`, `ollama_source`, every collector round). The three ways the merge could keep the relay, in the order the merge brief prefers them:

- (a) One outbound door, the relay's limits put on main's path: refused. Main's path to Ollama is the home app's own process in `-bphome`, not anything of `-front`. Putting the relay there means a second listener in `-bphome` (its gateway is its only listener, and `test_bphome_runs_under_its_gateway_as_7108` pins its three sockets), or `memory` and `memory-dashboard` in `bphome`'s `BP_GATEWAY_ALLOW` (stack-gateway has one allow list for its one forward, so they could reach the home app's pages and `/auth/*` too, against main's rule that `bphome` answers `front` alone), or a second child of `bphome`'s gateway (against one service per container). Caddy has no Ollama path at all, and `-front` must stay Caddy with one listener.
- (b) The relay as its own supervised program where main puts outbound: refused for the same reason. Main puts outbound in `-bphome`, whose gateway supervises exactly one child, and no container runs a supervisor any more.
- (c) A small container of its own under stack-gateway: chosen. `-ollama-relay` is the `-python-services` image's service `ollama-relay` (uid 7109; 7107 stays the scheduler's), mounts no secret and no volume, is on `edge` and `internal`, and its gateway lets in `memory`, `memory-dashboard` and `bphome` (for its light). The relay binds its own loopback and serves loopback peers only, so its route list, header allow-list, body limits and upstream rules hold for every request the gateway relays. `memory` and `memory-dashboard` reach it as `http://ollama-relay:8180`.

What this leaves: two containers now reach `edge` for Ollama (`-bphome`, main's setup check and light, and `-ollama-relay`), and two settings name the Ollama (`BP_OLLAMA_URL` for the relay; the setup page's address in `bphome-data` for the light). The memory light follows the Ollama light (`lights.NEEDS`), which checks the setup page's address, not the relay's. One setting, read by one outbound container, would close both; it needs the relay to read the address setup stores, which only the home app may read today.

## Governance approvals in the web home (new work)

Today the governance approval gate's only approver is Telegram, and the gate stays off without a bot token (`config/governance.env.example:28-31`).

New work adds a web approver to the governance plugin:
- a pending request is written to an approvals queue in governance's data directory;
- the home page lists pending requests, live;
- the terminal shows a one-line notice with the request id;
- approve or deny on the home page (behind the login) writes the decision, and the waiting hook continues.

Rules:
- A request nobody answers times out to **deny**: it fails closed.
- Telegram stays an optional second approver for people who want phone alerts.
- Every request and decision lands in the governance audit trail with who approved it.

## First start

The container detects an empty `/data` and, before opening the front door:
1. creates the stores;
2. generates every service secret (random, at least 32 bytes) into `/data/secrets/<service>`, mode 0600 and owned by that service's user;
3. runs every service's init and migrations, among them memory's `init/run-init.sh` (Qdrant collections and the signing keypair), economics' migrations, bpcd's init (non-interactive, with the TOTP secret generated, and its QR shown on the setup page) and codehardener's migrations and first user (Revision 4: release one runs neither economics' migrations nor codehardener's steps);
4. ~~imports and activates memory's 33 n8n workflows with their credentials pointing at the in-container stores.~~ (Revision 4: nothing imports workflows in release one. n8n was dropped in plan Revision 3, and the scheduler that would run memory's jobs is release two, so memory ships with no scheduled maintenance.)

While that runs, the front door serves only `/setup`, which shows progress. After the user completes setup, the container records it, enables every route and the home page turns green.

- **Placeholder refusal:** each service refuses to start if any secret it reads equals a known placeholder (`changeme-*`, `bpm-dev-local-key-change-me`, `memory`, codehardener's six refused placeholders, and the n8n and DefectDojo defaults). Where a service doesn't check today, memory among them, the container's start script checks for it, and the fix also goes into that repo.

## Upgrades, backup, restore

- **Versioning:** each image tag is one release of the whole stack. A manifest in the repo, `components.lock`, pins every component to a tag and commit.
- **Upgrade:** on start with an older `/data`, the container first takes a backup (`pg_dump` of every database, plus Qdrant snapshots and the SQLite files) into `/data/backups/<old-version>`. Then it runs migrations in a fixed order. If any migration fails, it stops, shows the error on the setup page and leaves the backup in place.
- **Commands:** `docker exec bulletproofsoftware bp backup` writes one archive, `bp restore <archive>` restores it, and `bp status` prints every light as text.

## Distribution and CI

- **Repo:** the new repo `BulletproofSoftwareAI/bulletproofsoftware` holds the Dockerfile, supervisor definitions, home and setup app, `components.lock`, the CI workflow, the README and the docs.
- **Build:** on a release tag, CI builds linux/amd64 and linux/arm64 with buildx. It fetches the private component repos with a read-only key held as an Actions secret.
- **Publish:** the image goes to `ghcr.io/bulletproofsoftware-ai/bulletproofsoftware` as a private package, readable by organization members. The registry lowercases names.
- **Checks before publishing:** the image-risk check (no fixable HIGH or CRITICAL), gitleaks over the image filesystem, an SBOM attached to the release, and a full in-CI smoke test: start, run setup with a test password, all lights green.
- **Signing:** the image is signed with cosign (*builder's choice; recommended*). The digests in `images.lock` fix which images run; a signature is what proves who built them, so verifying it before `up` stays a release-time item until signing is in CI.
- **User login:** users run `docker login ghcr.io` with a GitHub key that can read packages. The README gives the exact key settings. The builder confirms whether a fine-grained key works for ghcr or a classic key with `read:packages` is required.

## Resource needs

Unknown until step 1 of the build plan runs. (Since plan Revision 8 RAM is measured per container: `docs/measurements.md`, "Per-service containers", and the 8 GB check sums those figures.)

The size drivers are Chromium, two Node runtimes, two Python runtimes, Postgres, Qdrant, n8n and codehardener's scanner tools. (Revision 4: markdown-for-agents' Chromium, n8n and the scanner tools are not in release one.)

Once step 1 runs, the README states measured minimums for image size, RAM at idle and RAM during a scan.

# codehardener

(Revision 4, 2026-11-17: this whole section is release two. In release one Code Hardener is not installed, its view says "Not installed in this build", and none of its containers ships.)

> [!important] The owner, 2026-11-07: "Separate container for it"
> The owner, again: "CodeHardener is worthy of its own container". It is a product in its own right. It runs **standalone**, with its own one-time setup and login when the main container is absent, and **joins** the Bulletproof stack automatically when both run. The container and image are named `codehardener` (*my call, following the owner's wording*; everywhere below and in the plan, `bulletproofsoftware-scanner` means this container).
>
> codehardener does **not** go into the main image, which avoids reinstalling its Alpine-built tools on Ubuntu. It ships as its own container, `codehardener`, built from codehardener's existing Alpine images and turned into a single container of its own: backend, worker, dashboard and its own Postgres and Redis, under a supervisor, with its own data volume.
>
> **How the two connect:**
> - The README's install runs both containers on one private Docker network named `bulletproofsoftware`. The scanner publishes **no** port.
> - The main container finds the scanner at `http://bulletproofsoftware-scanner:4000`. Its home page shows the scanner light and serves the scanner's dashboard at `/codehardener` behind the one login.
> - The scanner's API key is generated by the main container at setup and handed over through a one-time pairing step: the main container writes it to the scanner over the private network, and the scanner accepts it only while unpaired.
> - The scanner's AI stages use the main container's in-container Claude bridge, over the private network, with an HMAC-signed request.
>
> **What changes:**
> - Without the scanner the stack still works, and its light shows "not installed: run the scanner container".
> - The anti-goals ("one published port, no socket, no privileged") apply to both containers.
>
> The rest of this section describes what the scanner container contains. The codehardener notes below on the Ubuntu rebuild and pids limits now apply only inside the scanner container: no Ubuntu port needed, and its own pids limit.

This section comes from the codehardener review of 2026-11-07.

That review read a release-era copy (FU17 `c905566`), 2 to 3 follow-ups behind the verified tip `765b38b`. The local `~/Code/bulletproof/bulletproof-codehardener` checkout sits on old `main`, not on `release/2026-11` (`3df4bb3`). The builder re-reads the release tree after the 11-10 fixes.

**It fits one container.**
- The backend only queues scans (BullMQ on Redis).
- The scanner worker (`worker.ts`, the scanner image's command) runs every tool as a local program (`execFile`).
- The Docker-based isolation (`runInContainer`, `container-isolation.ts:254`) is not used on the default path.
- So no Docker socket is needed.
- Only `docker-compose.extended.yml` mounts the socket and uses `privileged: true`, for DefectDojo and the extra tool containers. **The extended profile does not ship** (*my call*; it breaks the "no socket, no privileged" anti-goal).

**What it brings:**
- the backend API (port 4000 inside) and a Next.js dashboard (port 3000 inside);
- the scanner worker;
- its own Postgres database and migrations (`postgres/init.sql` plus `postgres/migrations/`);
- Redis, served by the shared Valkey;
- its own n8n workflows, imported into the same n8n as memory's;
- about 27 to 70 open-source tools (its docs disagree);
- Chromium;
- OpenJDK 17, Ruby, PHP and Python;
- a large vulnerability database baked in at build time (about 1.9 GB, plus about 104 MB for trivy).

**The biggest single build risk.** codehardener's scanner image is Alpine (musl). This image is Ubuntu (glibc). Every scanner tool has to be installed again for glibc and for both architectures, with the same pinned versions and checksums (`floors.txt`), and the scanner's own tests must pass on the new base.

The scanner Dockerfile already switches on `TARGETARCH`, but **an unknown architecture falls back to amd64 silently**. The image build must refuse that instead.

**Its AI stages.** Today they call `claude -p` on the host through a bridge: `CLAUDE_BRIDGE_URL`, default `http://host.docker.internal:7010`, started by `scripts/claude-bridge.mjs` and installed as a launchd agent. Inside this container, the bridge runs as a service under the same user `bp` and Claude sign-in as the browser terminal. So codehardener's AI stages use the user's own Claude subscription, and until the user has signed in they report "skipped: Claude not signed in" (*my call; see the open questions*). `ANTHROPIC_API_KEY` stays empty, as codehardener's compose already requires.

**Production mode.**
- `NODE_ENV=production`, so codehardener's own placeholder refusal applies: it exits on the default `JWT_SECRET` and `INTERNAL_API_KEY` (`env.ts:248-268`). The dev-header login (`X-User-Id`) is off.
- The secrets it needs (`INTERNAL_API_KEY`, `JWT_SECRET`, `DB_PASSWORD`, `N8N_API_KEY` and the n8n password) are generated at first start, like every other secret.
- The `LOCAL_CODE_DIR` host mount goes away. Scans read from `/work` or clone a URL.
- The dashboard's `NEXT_PUBLIC_API_URL` is fixed at build time to `/api/codehardener`.

**Process limits.** codehardener's scanner wants tini as PID 1 and a process limit of about 2,400. In one container the limit covers every service together. The README's `docker run` sets `--pids-limit` to the measured total plus headroom, and `--init` is not needed because the image's PID 1 is tini. (As built, the owner's ruling of 2026-11-20: release one sets no `--pids-limit`. The stack's compose gives `pids_limit` to the terminal, `workspace` (2048), and to the installer, `claude-install` (512), and to no other service; SECURITY.md, "Process limits".)

**Gate.** codehardener goes in only after its two held defects are fixed:
- the `chk_findings_dataflow` constraint and migration;
- `golang.org/x/net` v0.62.0, eligible on 2026-11-10.

It also needs an independent verifier pass (VERDICT-22) on that release. The image's first release can ship without codehardener only if the owner says so. (Revision 4: the owner said so on 2026-11-17.)

# Licences of bundled third-party software

This section was checked 2026-11-07 from each project's licence file. It is a reading, not legal advice.

- **n8n (Sustainable Use License): this blocks the design as written.** Its limitations say, verbatim: "You may use or modify the software only for your own internal business purposes or for non-commercial or personal use." and "You may distribute the software or provide it to others only if you do so free of charge for non-commercial purposes." (`n8n-io/n8n/LICENSE.md`). Shipping n8n inside an image handed to customers is a commercial distribution, so it needs n8n's commercial (embed) licence or a design without bundled n8n. Both memory (33 workflows) and codehardener (its workflows) depend on n8n. **This is open question 1 for the owner.**
- **Memgraph (Business Source License 1.1 and the Memgraph Enterprise License, per file):** the grant for embedding is unclear, and arm64 Docker support is unconfirmed. Memory treats Memgraph as optional. **Memgraph is left out of version 1, and memory's graph tier is off** (*my call*).
- **Redis:** replaced by Valkey (BSD) (*my call*, see Architecture).
- **The rest** (PostgreSQL, Qdrant (Apache-2.0), Caddy (Apache-2.0), Playwright/Chromium, the language runtimes and codehardener's open-source scanner tools): the builder produces a licence inventory from the SBOM. Anything that isn't permissive or weak-copyleft gets listed for the owner before the first invited user receives the image.

# Security requirements

- **Users:** nothing runs as root after start, and each service runs as its own user, in its own container (plan Revision 8: one uid per service container; since Milestone 3, slice S1, `front` is Caddy alone as uid 7200 and the home app is `bphome`, uid 7108).
- **No host access:** no Docker socket, no `--privileged`, no host network, and no added capabilities beyond what the stores need.
- **Network exposure:** only Caddy is published, by default on 127.0.0.1, and every internal port binds to loopback. (Plan Revision 8: each service's loopback is its own container's; the one listener on the internal network is that container's gateway, which accepts only the peers its allow-list names.)
- **Secrets:** generated per install, mode 0600, never in the image, never in environment variables visible to other services' users, and never on the home page.
- **Logins:** one admin login with TOTP. Sessions expire. Failed logins are rate-limited and recorded.
- **Image checks:** image-risk and gitleaks block publishing. The SBOM is published. Every base image and tool is pinned by digest or version and respects the 14-day cooldown (with the exceptions in 3.6).
- **Audit trail:** the governance audit trail and compliance evidence stay on, and the home page shows their health.
- **Independent check:** an independent verifier pass on the finished image, as for the release (VERDICT style), before the first invited user gets it.

# Definition of done (checks that run)

On a clean Apple Silicon Mac and a clean Linux amd64 machine, using only the README:
1. `docker run` starts, and setup completes with the three inputs.
2. Every light on the home page turns green, with function-level health checks.
3. Memory: a store then recall round-trip returns the stored item.
4. In the browser terminal, after `/login`, `/conductor-dev:conduct` runs a small task and its gates fire.
5. A test run is ingested into compliance and shows `ci_verified` or the local equivalent on the compliance portal.
6. A governance approval is raised, approved on the home page, and raised again and denied there. Both appear in the audit trail.
7. A codehardener scan of a fixture repo completes, with findings stored. (Revision 4: for release one, the Code hardener view says "Not installed in this build"; the scan check is release two.)
8. The context-guard status line shows in the terminal, and validation-gate judges a completion claim through the external Ollama.
9. Upgrading from the previous image tag keeps all data; backup then restore into a fresh volume reproduces it.
10. No secret is a placeholder: a check script reads every service's live config and compares it with the placeholder list.
11. No port other than 8080 is reachable from outside the container (scan from the host).
12. The independent verifier passes.

# Left to the builder

- Supervisor (s6-overlay or supervisord).
- Browser terminal component.
- Home app stack (keep it small, with server-rendered pages).
- Exact path layout.
- How each service trusts the front door.
- Image layering for size.
- Valkey compatibility for economics (Revision 4: release two).
- cosign.
- The exact `docker run` line.

# Trust inside the container (from the builder check; my calls)

**The Claude agent in the terminal is treated as untrusted.** A prompt-injected agent must not be able to approve its own actions or read other services' secrets. So:
- Claude Code, its hooks and the plugins run as user `bp`. `bp` can write approval **requests** but cannot write **decisions**. Decisions are written only by the home app, which runs as its own user, after a logged-in human clicks approve or deny. (Task 4.5, as built: the requests are the `approval-requests` volume, `bp`'s, 7400:7400 0750, at `/data/approvals/requests`, which the home app mounts read-only and reads through group 7400; the decisions are the `approval-decisions` volume, the home app's, 7108:7108 0750, which the workspace mounts **read-only** and `bp` reads through group 7108. Governance's hook counts a decision only from a directory and a file `bp` cannot write. The hook's backend is the image's root-owned `/usr/local/governance-lib/governance-approver.env`, never a variable. `tests/container/test_workspace_privilege.py`, `test_bp_cannot_write_approval_decisions`.)
- `bp` gets only the tokens its plugins need (event-router submit, memory MCP, compliance ingest), each scoped as narrowly as the service allows. It cannot read `/data/secrets` for any other service. (Task 4.5, as built, spec M4 open call N13 option a: the tokens live in `/secrets/workspace`, the workspace container's one secret mount, read-only, group 7014, not in a 0600 copy under `/home/bp/.config/bulletproof/tokens` as plan Task 4.5 first said. In release one the directory holds **no token**, only the G4 canary `canary-token` that init generates at first start (the owner, 2026-11-20: a made-up value, no credential, for Task 4.6 row G4): compliance's ingest token waits for Task 2.3 (#32), memory's agent token for a memory release (open call N5), and there is no event-router token (open call N7, option a). Each token arrives with its scope test. `bp`'s groups are exactly 7400, 7401 (read the installed Claude Code), 7108 (read the decisions) and 7014; no other service's secrets directory exists in its container, and the stores neither resolve nor connect from it: `test_bp_cannot_read_other_service_secrets`.)
- `/work` belongs to `bp`. Services never read from it, except codehardener, which scans a copy taken at scan time. (Owner ruling 2026-11-15, Task 2.10: docs-portal also reads it, read-only, as its `DOCS_ROOT`, through the work group; it never writes there.) (Revision 4: codehardener is release two, so in release one docs-portal's read-only access is the only exception.)
- Services no longer share a uid: each runs in its own container as its own user and mounts only its own secrets directory, so one compromised service cannot read another's secrets (plan Revision 8).

**Workflows and features that need things which don't ship.** Some of memory's workflows (and possibly codehardener's) depend on Telegram, the owner's personal notes or hosts, or outside credentials (Revision 4: no workflow runs in release one; the workflow part applies when the scheduler lands in release two):
- Anything tied to the owner's private setup is not shipped, as the July design already decided: no workflows for personal notes or personal servers.
- Anything that needs an outside account the user may or may not have (Telegram alerts, GitHub sync, SMTP) ships **off**, with an amber light on the home page and a one-line "to turn on, enter X on the settings page". Nothing ships silently inert. (Revision 4: the settings page, plan Task 3.6, is release two; what the amber line says in release one is plan Revision 9's open call 12.)

**Claude Code itself is not redistributed in the image.** The image ships an installer that fetches the pinned Claude Code version from Anthropic's official source at first start. The seven Bulletproof plugins, which are ours, are baked in. This keeps Anthropic's software out of what we redistribute. First start already needs the internet, for the Claude sign-in and the user's Ollama.

# Open questions for the owner

Each has my recommended answer. The plan is written to the recommendations, and notes which steps change if he picks otherwise.

> [!success] Answered by the owner, 2026-11-07
> - Q1: "Built-in scheduler (Recommended)". (Revision 4: built in release two; release one has no scheduler.)
> - Q2: "One person per install (Recommended)".
> - Q5: "Local only in v1 (Recommended)".
> - Q4: "Ship without it (Recommended)" (the owner, 2026-11-08). Version 1 of the bulletproofsoftware stack doesn't wait for the codehardener stack, which ships separately once VERDICT-22 passes. (Revision 3 reversed this; Revision 4 restores it for release one, by the owner's priority ruling of 2026-11-17: Code Hardener ships in release two.)
> - Q3 (size target) keeps the recommended default unless the owner changes it.

1. **n8n can't be bundled for customers under its licence. What replaces it?**
   - **Recommended:** a built-in scheduler. Port memory's 33 workflows and codehardener's workflows into small Python jobs run by the container's own scheduler. This makes the licence question go away, removes a large component with its own login, and turns the workflows into tested code. The cost: porting each workflow is real work, and it's the largest single item in the plan.
   - Alternative: buy n8n's commercial (embed) licence and keep the workflows as they are. Price unknown; ask n8n.
   - Alternative: the user brings their own n8n, like Ollama. Cheapest for us, worst first-run experience.
2. **One person per install, or a team sharing one install?**
   - **Recommended:** one person per install for version 1, with each team member running their own. One login, one terminal and one Claude sign-in. Approvals are by that person, recorded with their name.
   - Team mode (several accounts, per-user terminals and sign-ins, approval by someone other than the requester) becomes version 2.
3. **Size and memory target.**
   - **Recommended:** it must run on a 16 GB Apple Silicon laptop with Docker given 8 GB. If step 1 measures more than that with everything on, codehardener's scanner and Chromium start only when first used, rather than at boot. (Revision 4: neither is in release one.)
4. **If codehardener's fixes or its independent check slip, does version 1 wait?**
   - **Recommended:** no. Version 1 ships without codehardener (its light shows "coming in the next release"). (Revision 4: as built in plan Task 1.7, the view says "Not installed in this build".) codehardener lands in the next image release once VERDICT-22 passes. The image is designed with it from day one either way.
5. **Is reaching the install from other machines part of version 1?**
   - **Recommended:** not built in. Version 1 listens on 127.0.0.1 only, and the README documents reaching it on a server through an SSH tunnel. Built-in domain plus TLS (ports 80 and 443, certificates, harder login limits) comes in version 1.1.

# Calls I made (Claude), for the owner to check

- Ubuntu 24.04 base and one shared instance per store.
- Valkey instead of Redis.
- One front door on 8080, published on 127.0.0.1 by default; TLS only when the user sets a domain.
- Path routing instead of one port per service.
- `/data` named volume, with a warning against bind mounts.
- Generated secrets in `/data/secrets`, and placeholder refusal enforced by the container even where a service doesn't check.
- Approval requests time out to deny.
- No demo data; a blank install shows what to do first.
- Hardened mode off.
- `/work` on the volume for user projects.
- Memgraph left out of version 1; memory's graph tier off.
- codehardener's extended profile (DefectDojo, Docker socket, privileged) does not ship.
- codehardener's AI stages use the user's own Claude sign-in through an in-container bridge.
- The terminal agent is treated as untrusted: decisions are written only by the home app's user, and `bp` holds narrowly scoped tokens.
- Claude Code is installed from Anthropic's source at first start, not redistributed in the image.
- Features that need an outside account ship off, with an amber light and a one-line fix.
