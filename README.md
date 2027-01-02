# bulletproofsoftware

> **This page describes release 1.3.0.** [Releases](https://github.com/BulletproofSoftwareAI/bulletproofsoftware/releases) has every published version and its notes; the first, v1.0.0, was published on 2026-11-28. The stack's own five images on ghcr.io are public and signed with cosign (each release carries `cosign.pub`), and [docs/install.md](docs/install.md) installs a release with no registry sign-in. From this checkout, `docker compose --env-file dev.env build` and then `docker compose --env-file dev.env up -d` build and start the whole stack (Development, below).

![bulletproofsoftware 1.1.0: the way from your browser through the front door to the dashboard, the services and the stores, and what each dashboard page is for](docs/media/infographic.png)

> 📺 **Media:** a slide deck and a briefing document for release 1.1.0 live in [`media/`](media/). The explainer video there was made for an earlier release and shows the older dashboard.

`bulletproofsoftware` installs the whole Bulletproof Software toolset from one `compose.yaml`. That covers the memory, compliance, governance, event-router, metrics, a2a-gateway, authz-broker (agent authorization), runtime-security and docs services, plus Claude Code with the Bulletproof plugins. The services run as a private Docker Compose stack whose containers are named `bulletproofsoftware-*`, and only the front door is published, on `127.0.0.1:8080`. A three-input setup page takes a user from `docker compose up -d` to using everything. Code Hardener runs as its own stack beside this one: `sh codehardener-setup.sh`, from the release, installs it and connects it (`sh bulletproof-install.sh --add codehardener` runs it for you, and runs it again when the dashboard no longer sees Code Hardener), so the terminal's conductor and the Code hardener page use it (docs/install.md, section 4). The design is in [docs/design.md](docs/design.md) and the build plan in [docs/plan.md](docs/plan.md). `components.lock` pins the exact release and commit of every component that goes into the images.

## What it looks like

Release 1.1.0 with test data. The Overview has one row for each tool: what it is for, its light and one figure.

![The Overview page: one row each for Conductor, Memory, Documentation, Approvals, Compliance, Agent authorization, AgentXDR, Code hardener, Economics and the stack](docs/media/dashboard-overview.png)

The Project page follows the current conductor run: its milestones, tasks and gates, and what waits for you.

![The Project page of a sample project: milestones, gates, percent complete and what waits for the admin](docs/media/dashboard-project.png)

Approvals holds the actions an agent may not take alone.

![The Approvals page: an agent wants to send an email, with the buttons Approve and Deny](docs/media/dashboard-approvals.png)

## What works today

- One front door, on `127.0.0.1:8080` (`BP_FRONT_PORT` moves it): a setup page, then sign-in with a password and TOTP, for one admin.
- Off by default, the profile `host-stores` publishes Postgres and Qdrant on `127.0.0.1` too, for moving an existing memory system in or for jobs on this computer; both still ask for their credentials ([docs/install.md](docs/install.md#reaching-the-stores-from-this-computer-optional)).
- The home app's pages: Overview (one row for each tool: what it is for, its light and one figure), Memory (read from memory's dashboard with a read-only token), Project (the current conductor run: its milestones, step, task counts, gates and open decisions), PRD (write, import, compare, approve and archive product requirements documents, and the commands that start the Conductor from the approved version), Design (the same for a written design with its reference images, and which of the PRD's requirements it names; [docs/design/design-tool.md](docs/design/design-tool.md)), Services (a light per service), Activity, Terminal (Claude Code in the browser) and Approvals.
- Memory, Compliance and Documentation open each component's own pages inside the frame, behind the one sign-in: memory's dashboard (read-only) at `/memory/`, compliance's portal at `/compliance/` (step-up codes come from the same authenticator entry as the sign-in) and the docs portal at `/docs/` ([docs/trust.md](docs/trust.md), "W12").
- Claude Code in the `workspace` container, with the Bulletproof plugins from the stack's own marketplace. governance runs in its root-owned policy mode (`GOVERNANCE_POLICY_DIR` in managed settings).
- Memory in Claude Code: the terminal's Claude Code has memory's MCP server, `bulletproof-memory`, with nothing to add. `claude mcp list` in the Terminal shows `bulletproof-memory: /opt/bp/libexec/bp-memory-mcp  - ✔ Connected`, and Claude Code gets memory's tools (`memory_store`, `memory_recall` and the rest). It reaches memory only through the `memory-mcp` container's gateway, with a token the stack generates ([docs/trust.md](docs/trust.md), "F3"). It is the only MCP server the managed settings allow.
- Documents a conductor run writes in a project under `/work` (its `docs/` folder: the compliance overview, the adversarial review, the hardening report, the retrospective) show in the docs portal at `/docs/` with nothing to set up: the portal reads `/work` itself.
- Each of these services runs in its own container: memory (server, setup, dashboard and `memory-mcp`, its MCP server for the terminal), compliance's bpcd (its portal under `/compliance/`, and of its API only `/api/compliance/readyz` and `/api/compliance/v1/summary`), docs-portal (under `/docs/`, with the token added by the front door), event-router, metrics-engine, a2a-gateway, authz-broker (the agent authorization control plane: every a2a-gateway invoke waits on its signed decision; its operator console, read-only, under `/authz/console/` behind the sign-in, and writes stay on `authz-broker-admin`, docs/trust.md), runtime-security and agent-economics (it prices the token use of the terminal and has no page of its own: the Economics page shows it), with Postgres, Qdrant and Valkey. First start makes process-knowledge's Qdrant collection.
- Token use on the Economics page: while Claude Code works in the dashboard's Terminal, the `workspace` container reports the token counts Claude Code writes to its own session records to agent-economics, every five minutes. Only numbers, the model's name and hashed ids are sent, no text, file name or project name. Dollar figures are an estimate, the API-equivalent value of the tokens, not a bill ([docs/trust.md](docs/trust.md), "Token use records").
- markdown-for-agents runs from its own release image as the converter of a2a-gateway's page-read route (`POST /api/v1/web/read`, each read decided by authz-broker), on internal networks shared only with a2a-gateway and, for its light, the home app; the System light "Page converter" is green only while its health reports status ok, injection detection on, the envelope on and no trusted host (each page read checks the envelope itself). It has no route out in this release, so a read of an outside page fails ([docs/components.md](docs/components.md)).

## Coming

- Release two: the scheduler, so memory's scheduled maintenance runs only from release two.

To install a release: [docs/install.md](docs/install.md). To install only some of the tools, use `sh bulletproof-install.sh` from the release. It shows a checklist of every Bulletproof tool, and you can install any one of them, a few, or all; scripts use `--tools a,b,c` or `--profile recommended|all` (docs/install.md, "Pick your tools"). It covers the release files and their checks (checksums and image signatures), Ollama, an SSH tunnel for a server, upgrade, backup and restore, and the measured minimums.

## Known limitations

- This release has no scheduler, so memory ships with no scheduled maintenance: none of memory's own scheduled workflows (consolidation, decay, backups and the rest, which its standalone stack runs in n8n) runs in this stack.
- Memory, its dashboard and the terminal's judge reach Ollama at the address setup stores (or a later `bphome-admin ollama-url`); the Ollama relay picks a change up within a few seconds. `BP_OLLAMA_URL=http://HOST:PORT` in the environment file you pass with `--env-file` overrides it (for a release, set it in the shell instead, so that `images.lock` stays as released: [docs/install.md](docs/install.md#your-own-settings)). With neither, the relay relays nothing and memory has no embeddings. `/system`'s Ollama relay light says which address it uses: "on (setup)" or "on (BP_OLLAMA_URL)".
- On a Linux host, `host.docker.internal` (the address setup suggests) is the Docker host's gateway address. An Ollama listening on `127.0.0.1` only is not reachable from the stack there: start it on an address the containers can reach (for example `OLLAMA_HOST=0.0.0.0`, behind your firewall) and give setup that address.
- Open the stack at `http://localhost:<port>` only. The full views inside the frame check that a form comes from the address the browser used, and the stack documents no other name for itself.

## Development

Build the own images from this checkout under their local `:dev` names, then start the stack:

```sh
docker compose --env-file dev.env build
docker compose --env-file dev.env up -d --remove-orphans
```

The stack needs eight free networks from Docker's default address pools (edge, internal, work, install, agent, xdr, web and web-health). If Docker has no free range left, `up` stops with `failed to create network bulletproofsoftware_<name>: Error response from daemon: all predefined address pools have been fully subnetted`.

Each service runs in its own container, named after it (plan Revision 8). event-router, which used to run inside `bulletproofsoftware-python-services`, now runs in `bulletproofsoftware-event-router`, from the same `python-services` image. A development stack started before that change still has the old `python-services` container, which compose no longer knows. `--remove-orphans` removes it; it is needed once. Release v1.0.0 (2026-11-28) already ships this layout, so an installed release is not affected; only a development stack started before the change is. Since Milestone 3, slice S1 (2026-11-17) the front door is two containers: `bulletproofsoftware-front` runs Caddy alone and `bulletproofsoftware-bphome` runs the home app, from the `python-services` image; the output below was recorded before that and has no `bphome` lines. Since Milestone 4, slice S8 (2026-11-18) the project-state exporter runs in `bulletproofsoftware-project-state`, from the `workspace` image; its container was `bulletproofsoftware-workspace` until then, which is the name the recorded output below still shows, and a development stack started before that slice needs `--remove-orphans` once more to remove it. Until the old container is removed, every `up -d` warns (after a `time=` field):

```
level=warning msg="Found orphan containers (bulletproofsoftware-python-services) for this project. If you removed or renamed this service in your compose file, you can run this command with the --remove-orphans flag to clean it up."
```

On a running stack, `docker compose --env-file dev.env up -d` prints a line or more per container. The long-running ones are already running. The one-shots `init` and `firststart` run again: they check the secrets and the first-start steps, and skip steps that are already done.

```
 Container bulletproofsoftware-workspace Running
 Container bulletproofsoftware-qdrant Running
 Container bulletproofsoftware-valkey Running
 Container bulletproofsoftware-event-router Running
 Container bulletproofsoftware-front Running
 Container bulletproofsoftware-postgres Running
 Container bulletproofsoftware-init Starting
 Container bulletproofsoftware-init Started
 Container bulletproofsoftware-init Waiting
 Container bulletproofsoftware-init Exited
 Container bulletproofsoftware-postgres Waiting
 Container bulletproofsoftware-qdrant Waiting
 Container bulletproofsoftware-postgres Healthy
 Container bulletproofsoftware-qdrant Healthy
 Container bulletproofsoftware-firststart Starting
 Container bulletproofsoftware-firststart Started
 Container bulletproofsoftware-firststart Waiting
 Container bulletproofsoftware-firststart Exited
```

This output comes from `tests/container/test_event_router.py::test_up_prints_one_line_per_container_and_names_the_orphan` (Docker Compose 5.7.0, Engine 29.9.3, 2026-11-16), with the test's project name replaced by `bulletproofsoftware`. Compose's order differs from run to run.

### What you see at first start

`http://localhost:8080` answers as soon as the home app is up, before the databases are ready. Until setup is complete every address there sends the browser to `/setup`. While first start runs, that page is headed "Setting up BPS.ai", lists each first-start step with "Done" or "Waiting" and the Postgres and Qdrant lights, and reloads itself every 5 seconds. If nothing changes for 5 minutes, run `docker compose logs firststart`. When every step is done the page is headed "Set up BPS.ai" and shows the setup form (next section); the dashboard stays closed until the form is finished. `/healthz` answers throughout, with one line: how many services are healthy and the names of those that are not. The service API routes under `/api/` answer 503 "setup is not complete" until then.

### Setting up

Setup is one form in two steps. You need an authenticator app on your phone and an Ollama that this computer can reach.

1. Enter an admin password twice (at least 12 characters; a known default password is refused) and the address your Ollama answers on, for example `http://host.docker.internal:11434` for an Ollama on this computer. Press "Continue". The home app asks that address for its model list. If it does not answer, the page says why ("Ollama did not answer at ... within 5 seconds.", "... refused the connection.", "... answered HTTP 404, not Ollama's model list.") and setup does not go on: fix the address or start Ollama, and try again. On Linux, an Ollama on this computer that listens only on 127.0.0.1 cannot be reached from a container: make it listen on all interfaces (Ollama's `OLLAMA_HOST` setting). Addresses of this stack's own containers, loopback addresses and link-local addresses are refused.
2. The next page shows a QR code and, under it, the same key as text. Scan the code with your authenticator app (or type the key). The page also lists the models your Ollama has and, for each model this release needs and your Ollama lacks, the line to run on the machine that runs Ollama, `ollama pull <model>`. A missing model does not stop setup. Under "Judge model", choose the model of your Ollama that validation-gate's judge uses to check Claude's claims that work is done. The list holds your Ollama's own models and nothing else, and nothing is chosen for you; choose "None: the judge uses claude -p" to judge on your own Claude login instead. If your Ollama has no models, the page says so and the judge uses `claude -p`. The judge reaches Ollama through the stack's Ollama relay, which uses the address you enter here unless `BP_OLLAMA_URL` is set, which overrides it: then the pick takes effect only when `BP_OLLAMA_URL` points at the same Ollama this page checked. Otherwise validation-gate falls back to `claude -p`, and nothing on this page says so. Enter the 6-digit code your app shows and press "Finish setup". You are signed in and the dashboard opens.

The QR code and the key are shown once. If you reload the page or come back to it, it says "Setup was interrupted." and "Start again" gives you a new key; nothing was saved. The same happens after 10 minutes or 5 wrong codes ("Setup timed out. Start again."). The address is stored in `ollama.json` on the `bphome-data` volume, and the judge model you chose in `judge/model.json` there (with the list it was chosen from; nothing when you chose none). The terminal reads that file, read-only, each time a terminal session starts (each time you open the Terminal page), so a judge you choose takes effect in your next session with no restart, and sets validation-gate's `OLLAMA_VERIFIER_MODEL` in `/data/claude/validation-gate/config.json`, or `VALIDATION_GATE_JUDGE` `claude-cli` with no choice. A value you set in that file yourself is never changed.

### Signing in

Once setup is complete, every page asks for a session: without one the browser is sent to `/login`. The form asks for the admin password and the 6-digit code from your authenticator app. A wrong password, a wrong code or both give the same sentence, "That password or code is not right." After 5 failed sign-ins inside 15 minutes the page answers "Too many failed sign-ins. Try again in N minutes." for every attempt, right or wrong, until the oldest of the five is 15 minutes old. Every program on this computer reaches the front door from the same address, so this is one limit for the whole install. A session lasts 12 hours. "Sign out", at the foot of the navigation, ends it at once.

Each sign-in, failed sign-in and sign-out leaves one line in `docker compose logs bphome` and in `audit.log` on the `bphome-data` volume: the time, what happened and the client address. No line holds a password or a code.

Governance approvals: when the governance plugin in the workspace asks for approval before an outward-facing action (an email, a published page), the request appears in the home page's "Needs you" panel within a few seconds, and on the Approvals page with Approve and Deny. (The governance hook in `workspace` writes each request to the `approval-requests` volume, which `bphome` mounts read-only; the root-owned approver config, `/usr/local/governance-lib/governance-approver.env`, points the hook there.) A request that nobody answers is denied when it expires. Each decision leaves a line in the same audit log, `approval-approve` or `approval-deny`, with the request id and the admin who decided (`id=… by=…`).

What a restart does: `docker compose restart bphome` (or `down` and `up` without `-v`) signs everyone out; the admin, the Ollama address, the failed sign-in count and the audit log stay. A setup that was between its two steps is forgotten: start it again. `docker compose down -v` removes everything, and setup starts again (with Code Hardener installed, take it down first: [docs/install.md](docs/install.md), section 4).

### The Ollama light

The System panel has one light that is not a part of the stack: "Ollama", your own Ollama at the address setup stored. Every 10 seconds the home app asks that address for its model list, with the same check and the same rules as the setup form. The light is "Healthy" when Ollama answers and has every model this release needs. Otherwise it is "Degraded" (amber), with one line that says what to do. It is never "Down": without Ollama the features that need a model stop working, and nothing else does. No container restarts, the other lights keep their state, and `/healthz` does not count this light.

An amber Ollama light means one of these:

- Ollama does not answer at the stored address ("Ollama did not answer at ... within 5 seconds.", "... refused the connection.", "... answered HTTP 404, not Ollama's model list."). Ollama must be running: start it on the machine that runs it. If its address changed, store the new one with `bphome-admin ollama-url` (next section).
- Ollama answers and lacks a model this release needs. The line names each missing model with its command, `ollama pull <model>`: run it on the machine that runs Ollama.
- "not set yet: no Ollama address is stored", or "the stored Ollama address cannot be read": store the address with `bphome-admin ollama-url`.
- "... is not an address setup may use.": the stored address is one the setup form refuses (a loopback or link-local address, or one of this stack's own containers). It is not asked. Store another with `bphome-admin ollama-url`.

The light turns "Healthy" again within about 10 seconds of the fix, without a restart. When a service that needs Ollama is part of the stack, its light is amber with the same line for as long as the Ollama light is, unless that service is down itself, which stays "Down" with its own reason.

### A tool that is not installed

Each Bulletproof tool installs on its own, so the dashboard may run beside only some of them. The light of a tool that is not installed is grey and reads "Not installed", with one line: "Not installed — add it with `bulletproof-install.sh --add <tool>`". So does that tool's own page (Memory, Code hardener, AgentXDR, Compliance, Documentation) and the Services page's task outcomes. It is never "Down" or "Degraded": `/healthz` and the bar's count leave it out, `bp status` does not fail on it, and no other light turns amber because of it.

The dashboard decides from what the install set up, not from a list of its own. Code Hardener is installed when its pairing has written the dashboard's read key. AgentXDR, which runs beside the stack as its own compose project, is installed only while `BP_TOOLS_JOINED` names its id, `agentxdr`, and `BP_TOOLS_NOT_INSTALLED` does not (the picker joins it to the stack, so the dashboard can read its health, only while the dashboard is installed, and then writes `BP_TOOLS_JOINED=agentxdr` into `tools.env`: docs/install.md). `BP_TOOLS_JOINED` is empty unless set, so a list of your own, such as the one below, leaves AgentXDR "Not installed". A tool whose containers this stack runs (event-router, a2a-gateway, authz-broker, runtime-security, metrics-engine, compliance, docs-portal, memory) is installed unless its id is in `BP_TOOLS_NOT_INSTALLED`, which compose passes to the dashboard. Keep it in a file of its own beside `images.lock` (never edit `images.lock`: its checksum is checked), for example `tools.env` holding the line `BP_TOOLS_NOT_INSTALLED=memory,event-router`, and name both files on every compose command: `docker compose --env-file images.lock --env-file tools.env up -d`. A command run without it starts the dashboard with the list unset, which names `agentxdr` alone: only the picker joins AgentXDR to the stack, and every tool the stack runs counts as installed. An empty line, `BP_TOOLS_NOT_INSTALLED=`, names none. An id the dashboard shows no light for is ignored, so a typo can never hide a tool that is down. The setting changes nothing but the lights and panels: it chooses no address and sends no credential anywhere. A tool that is installed and does not answer is "Down", as before. The lights of the dashboard's own containers (first start, the stores, the outbound proxy, project state, the dashboard, the front door and the terminal) belong to no tool: they are always installed.

### The terminal

"Terminal" in the navigation opens a terminal in the browser tab: a bash shell, as the user `bp`, in `/work`, inside the `bulletproofsoftware-workspace` container, where Claude Code is installed. Its screen is Ghostty's terminal engine (ghostty-web), and its page is the home app's own and needs the same sign-in; only the terminal's byte stream comes from the workspace container. If the tab loses its connection, the page says "The terminal is not connected." with a Reconnect button. What runs in the shell keeps running, a Claude Code session included: Reconnect, a reload or a later visit returns to it and shows its last output again (about the last megabyte). There is one session, so opening the page in a second tab moves it there. Type `exit` to end it; a restart of the container, an update of the stack or a crash of the terminal's server ends it too. If a program in it hangs, press Ctrl-C, or Ctrl-Z and then `kill %1`; the last way out is `docker compose restart workspace`, which ends the session, so keep work that must survive that in files under `/work`.

The System panel's "Terminal" light is "Degraded" until Claude Code is signed in, with the line "Claude Code is not signed in: open the terminal and run /login". Run `claude`, then `/login`, and sign in with your own Claude subscription; the light turns "Healthy" within about 10 seconds. The sign-in stays on the `claude-config` volume across restarts. The light is "Down" when the terminal does not start, with the reason: the Claude Code the volume holds is not the release this image pins (run `docker compose --env-file images.lock up -d claude-install`, then `docker compose --env-file images.lock restart workspace`), or the container runs as another user. A failure to merge the seed settings or to install the Bulletproof plugins is "Degraded" with that program's own line, and the terminal still opens so you can see and fix it.

To put a project into `/work`, stream it in with tar (nothing on your machine is mounted into the stack). From the folder that holds the project:

```
tar -c myproject | docker compose --env-file images.lock exec -T -u 7400 workspace tar -x -C /work
```

`-u 7400` writes the files as `bp`, the terminal's user, who owns `/work`. `git clone` in the terminal does not work in this release: the workspace container reaches the internet only through `bulletproofsoftware-egress`, whose allow-list holds Claude Code's and Anthropic's own hosts, `pypi.org` for the install gate's lookups (Task 4.9), and no git host.

Since Milestone 4, slice S9 (2026-11-18) `bulletproofsoftware-workspace` is the terminal again. A development stack started between slices S8 and S9 has no such container, and `up -d` creates it; one started before slice S8 still has the exporter's old `workspace` container, and `up -d` replaces it with the terminal.

### Changing the Ollama address, and a lost authenticator

There is no settings page in this release. Two commands run in the home app's container; both read what they need from standard input, never from the command line. Use the same `--env-file` as for `up` (`images.lock` for a release, `dev.env` for a local build).

To change the Ollama address, put the address on standard input:

```
echo http://host.docker.internal:11434 | docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bphome-admin ollama-url
```

It runs the setup form's check and prints what the form shows: "Ollama at <address>: N models found.", the model names, the `ollama pull` line for each missing model, and last the audit line it wrote. An address that does not answer prints the form's sentence and "bphome-admin: nothing was changed".

If you lose your authenticator or the admin password, or the setup page says "The admin record cannot be read. Run the reset command in the README.", reset the admin:

```
echo reset | docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bphome-admin reset
```

It prints its audit line and "bphome-admin: removed admin.json, totp-last-step, login-failures.json. Every session has ended. Open /setup to set up again." From that moment every address sends the browser to `/setup`, and you set up again with a new password and a new key. The Ollama address and the audit log stay. Any input but the one word `reset` removes nothing. Whoever can run `docker compose exec` on this computer can run this: that is the same person who can remove the volumes.

Do not add `-u`: the command refuses to run as another user than the home app's own, because the app could not read what it wrote.

`docker compose up -d` no longer waits for `firststart`: it returns once the front door is up, while first start may still be running. `docker compose ps -a` shows `firststart` as exited with code 0 when it is done. The sample output above was recorded on 2026-11-16, before this change: its two last lines (`firststart Waiting`, `Exited`) come from that wait and have not been recorded again.

The offline tests run with `python -m pytest -m "not container"`. The container tests (`-m container`) start their own `bp-test-*` stacks from the `:dev` images.

## Backup, restore, status and doctor

Four commands (plan Task 8.2). [docs/backup.md](docs/backup.md) has each one in full: what is in an archive, what is not and why, every line you see, and what a refusal means. A development checkout uses `--env-file dev.env` in place of `--env-file images.lock`.

Back up the running stack. The archive, `bp-<version>-<UTC time>.tar.zst`, goes into the `backups` volume:

```sh
docker compose --env-file images.lock --profile tools run --rm backup
```

```
bp backup: wrote bp-1.4.0-20261118T110640Z.tar.zst (48211 bytes) to the backups volume
```

The archive holds every secret of the install and is not encrypted ([SECURITY.md](SECURITY.md), "Backup and restore"). Symbolic links are saved as links and never followed; a project folder that holds a FIFO, a device or a socket stops the backup, and the command names it.

Copy an archive out of the volume, or into the volume of another install:

```sh
docker compose --env-file images.lock --profile tools run --rm -T archive get bp-1.4.0-20261118T110640Z.tar.zst > bp-1.4.0-20261118T110640Z.tar.zst
docker compose --env-file images.lock --profile tools run --rm -T archive put bp-1.4.0-20261118T110640Z.tar.zst < bp-1.4.0-20261118T110640Z.tar.zst
```

Restore into an install whose volumes are empty, in two commands, then start the stack. A volume that holds anything is refused and nothing is changed:

```sh
BP_RESTORE_FILE=bp-1.4.0-20261118T110640Z.tar.zst docker compose --env-file images.lock --profile tools run --rm restore
docker compose --env-file images.lock --profile tools run --rm restore-stores
docker compose --env-file images.lock up -d
```

The last line of the second command is:

```
bp restore: the restore of bp-1.4.0-20261118T110640Z.tar.zst is complete; start the stack: docker compose --env-file images.lock up -d
```

Print every light of the home page, one per line as `<name>: <colour> (<reason>)`:

```sh
docker compose --env-file images.lock exec -T bphome /opt/bp/libexec/bp status
```

```
postgres: green (ok: bp_health logged in and ran SELECT 1)
```

Check the volumes, the memory Docker offers and this container's limits:

```sh
docker compose --env-file images.lock --profile tools run --rm doctor
```

## License

Apache-2.0 © 2026 bulletproofsoftware-ai. See [LICENSE](LICENSE). The images also contain third-party software under its own licences; each release lists it in `licences.md`.
