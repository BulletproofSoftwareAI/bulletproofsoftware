---
title: BPS.ai Dashboard, the single pane of glass (design)
project: Bulletproof
type: design
status: approved by the owner 2026-11-14
date: 2026-11-14
tags: [bulletproof, dashboard, single-pane-of-glass, home-page, design]
repo_path: ~/Code/bulletproof/bulletproofsoftware/docs/dashboard.md (github.com/BulletproofSoftwareAI/bulletproofsoftware)
---

> [!info] Canonical copy
> The canonical copy is `docs/dashboard.md` in the `bulletproofsoftware` repo. It revises [docs/design.md](design.md) and [docs/plan.md](plan.md) wherever they describe the home page. A clickable mockup with sample data is at `~/Code/bulletproof/_handoff/2026-11-14/bps-dashboard-mockup.html`.

# Why this exists

The owner, 2026-11-14: "I want a BulletproofSoftware.ai (BPS.ai) Dashboard that shows current project, memory dashboard, code hardener, documentation portal. It is meant to be the single pane of glass for all BPS.ai." And: "It needs to look awesome too!"

Until today the design described a home page with one light per service and a list of links (`design.md:85-89`, `plan.md` Revision 4, Task 1.7). That is a launcher. The person still has to visit eight separate screens and learn which service does what. This document replaces it.

# Owner rulings (2026-11-14)

| Question | Ruling | Not chosen |
|---|---|---|
| Where it lives | It replaces the installer home page. The stack's page at `/` is the BPS.ai Dashboard. | A standalone app; standalone now and folded in later |
| "Current project" | The live conductor run, read from `conductor-state.json` | A board of all repos; both |
| Scope | Everything, in two levels: six main panels, and the service screens under System | Compliance only; all as equal panels; the original four |
| The build session | Stopped. Task 1.7 as written is not built. | Continue and hold 1.7; build 1.7 |

# What "single pane" means here

1. **One page answers the daily questions.** Where is my project, what needs me, is my code safe, is my evidence current, what did it cost, is anything broken. No click is needed to get those answers.
2. **BPS.ai is one product.** The page speaks in product terms: project, memory, code hardener, compliance, documentation, economics. Internal services (event router, metrics engine, agent gateway, databases) never appear as places to go. They appear as what they produce: the activity feed, the numbers, and a health light.
3. **Nothing opens somewhere else.** A full view (memory's 12 pages, the compliance portal, code hardener's findings) opens inside the same frame, with the same navigation and the same login. There is no second address and no second sign-in.
4. **Actions come to the person.** Governance approvals, compliance sign-offs and conductor decisions that wait on the owner are collected in one list, "Needs you".
5. **It tells the truth.** A panel that cannot reach its source says so, with the time of its last good data and a one-line fix. It never shows old numbers as current.

# Layout

```
+-----------+--------------------------------------------------------------+
| BPS.ai    |  Search everything                         13 of 14 healthy  |
|           +--------------------------------------------------------------+
| Overview  |  CURRENT PROJECT (dark band, the one bold element)           |
| Project   |  name, tier, gate mode, what it is doing now                 |
| Memory    |  milestone track o--O--o--o--o ...                           |
| Code hard.|  gates, in columns: name passed / name waiting               |
| Compliance+------------------------------+-------------------------------+
| Docs      |  Needs you                   |  Activity (whole suite)       |
| Economics +--------------------+---------+-----------+---------------------+
| Approvals |  Memory            |  Code hardener      |  AgentXDR           |
| Terminal  +--------------------+---------------------+---------------------+
| System    |  Compliance        |  Documentation      |  Economics          |
|           +--------------------+---------------------+---------------------+
|           |  System: one light per service, one fix line when amber/red  |
+-----------+--------------------------------------------------------------+
```

# The panels

Every panel is rendered by the home app from data it fetched server-side. The browser never calls a service directly and never holds a service token. "Exists" means found by reading the release source on 2026-11-14; none of these calls has been run inside the stack yet.

| Panel | Shows | Source that exists today | Gap to close |
|---|---|---|---|
| Current project | Project, tier, gate mode, phase, current step, steps done, gate results, open decisions, blocked and failed tasks, time of last update | `conductor-state.json` in the project root (`conductor-kernel/hooks/scripts/lib/state-utils.sh:5-9`, schema `schemas/workflow-state.schema.json`) | No HTTP feed exists. New: the project-state exporter (below). |
| Needs you | Pending governance approvals, compliance gates awaiting a decision, conductor `open_decisions` | Compliance `GET /v1/projects/{project}/gates/{gate_id}` (`server/app.py:453`); conductor state | Governance web approver is plan Task 5.1 (not built). |
| Activity | One feed of the records this app reads (see "Activity" below) | the sign-in audit log, approvals, the project history, memory, Code Hardener | event-router's events (`GET /events`) and compliance's evidence are not read; the feed says so. |
| Memory | Totals, tier split, today's additions, recent decisions, conflicts, search | `GET /api/stats`, `/api/decisions`, `/api/recent`, `POST /api/search` (`packages/dashboard/app/main.py:637,1326,925,965`) | Cookie login only. New: a read token or trusted header (plan Task 3.4). |
| Code hardener | Quality score and its verdict, projects, scans this month, open findings by severity, the scans (project, status, time, open findings), one scan with its findings, one finding, and a form that starts a scan | `GET /health` and `GET /api/v1/dashboard/summary` (`backend/src/routes/dashboard.routes.ts:16`, `getDashboardSummary` in `backend/src/controllers/dashboard.controller.ts`, v0.2.2) on the timer; `GET /api/v1/projects`, `/scans`, `/scans/<id>`, `/scans/<id>/findings`, `/findings/<id>` and `POST /api/v1/scans` while a page is made; all at `http://codehardener:4000`, `Authorization: ApiKey` with the dashboard's own key | None: live since the owner's ruling of 2026-11-30 (below). |
| AgentXDR | Version, overall status, mode, and each check's name, status and detail (no alerts) | `GET /health` (health/v1, `src/agentxdr/server.py`, v0.4.4) at `http://agentxdr:8701`, no credential, on the stack's internal `xdr` network | Alerts need a reader token (C5.3, below). |
| Compliance | Controls with current evidence, gates, generated documents, evidence-log checkpoint | `GET /v1/projects/{project}/status`, `/controls`, `/v1/checkpoints/latest` (`server/app.py:395,413,362`) | A cross-project summary route. |
| Documentation | Recently changed documents, counts per project, search | HTML only (`docs-portal/app.py:472-531`), token `X-Docs-Token` | New: a JSON list route and a search route. |
| Economics | Recorded tokens and their API-equivalent value, by day and by agent | metrics-engine `GET /api/cost-events` | agent-economics, the tool that sends the events, is not started by this release. |
| System | One light per service with a fix line, and a "First start" light (plan Revision 8, step A); event flow, metrics and runtime security detail inside | Each service's health check; the first-start markers on the `state` volume (`/state/firststart/<name>.done`, read-only in `-bphome`, the home app's container since Milestone 3, slice S1); `GET /api/dashboard` (metrics-engine `main.py:334`), `GET /api/security/dashboard` (runtime-security `main.py:648`) | None beyond plan Task 3.5. |

The metrics engine (plan Task 2.5) is the System view's panel "Task outcomes, last 7 days": tasks finished, completed, first pass, median time to result and recovered after a failure, from metrics-engine `GET /api/outcomes?period=7d` (`app/main.py:270`, not `/api/dashboard`, which writes a forecast row on every read), fetched every 10 s with the lights and never shown live when older than 30 s. Gaps: (1) metrics-engine has one bearer token for reads and writes, so the home app holds a copy of the full token until the component adds a read-only token; (2) its own screen (`GET /`) loads Chart.js from cdn.jsdelivr.net, so Caddy answers 404 at `/api/metrics-engine/` until the component serves that script itself; (3) cost per outcome and the predictions are not shown: a value figure belongs to Economics; (4) a metrics engine that serves its numbers but cannot pull from event-router is reported green with the degraded text until plan Task 3.5, and the panel names it beside its figures. Since plan Revision 8 metrics-engine runs in its own container: the home app reads the panel from its gateway relay (`metrics-engine:8180`) and its light from its gateway's health listener (`metrics-engine:8099`), which answers with that gateway's one verdict: the child runs and has settled, its own check passes, and the relay reaches it (`GET /health` through `:8180` answers 200 holding `15-outcome-measurement`, its `data/probe`). metrics-engine pulls the routing log from event-router's own container through that container's gateway (`http://event-router:8180`), which lets metrics-engine through, with init's copy of event-router's token in its own secrets directory. The component would read that copy itself, with a plain file read; its launcher replaces that read with one through the stack's one secret reader (`/opt/bp/lib/secret`) at every sync, so a copy with a wrong mode, type or link is refused and the pull fails with the reader's reason in the service log. That copy is event-router's one token, which can also submit events: a read-only router token is a change for the event-router repo, not built here.

Economics (`home/bphome/economics.py`) shows an API-equivalent value, never a bill: people may run on a subscription, where no token is paid for. It adds up the newest 200 cost events of metrics-engine (`GET /api/cost-events?limit=200`, with the token the outcomes panel uses), fetched every 10 s with the lights and never shown live when older than 30 s. Each event carries its tokens and its value; the value is worked out by the tool that sent it, from its own price list, and the page only adds. A figure that no event carries is "Not measured", never zero, and each total says how many events it comes from. Without events the page says "Not connected". That is the normal state of this release: agent-economics is the only sender of such events and is not started. Two more parts: the figures in the current run's `conductor-state.json` (`token_budget` or `cost_tracking`), named as an estimate because the run's agents write them, and Conductor's own count, which is kept outside `/work` where this app cannot read it, so the page gives the command that prints it.

Activity (`home/bphome/activity.py`) is a panel on the Overview (the newest 7 lines) and a section of the System view (the newest 50). It invents and stores nothing: each line is a record another part of this app already holds, with that record's own time. The sources are the sign-in audit log, the approvals that wait, the project history, the newest memories and decisions (type, project and a decision's title, never a memory's text), Code Hardener's newest scans, and from the audit log the scans asked for on the dashboard. A browser's address and the ids in the audit log are not shown. The same line several times in a row is one line with a count. A source that is stale, down or not installed adds no line and is named under "Not in this feed" with what to do, as are event-router and compliance, which this app does not read.

The System view shows a version beside each light that is live. A service of this suite reports the release its image was built as (`release` in its gateway's `/healthz/services`, from `/opt/bp/etc/version`), Postgres names its version at sign-in, and AgentXDR in its health answer. The others say "Version not measured"; `docker compose images` lists what runs.

Code hardener (the owner's ruling, 2026-11-30: "Own stack, auto-joined") is live: its view (`/codehardener`) and its Overview panel show Code Hardener's own data, and the "Preview · sample data" label and the sample figures are gone from both. Code Hardener runs as its own compose project beside BPS.ai, and its API answers the home app on the `agent` network at `http://codehardener:4000` (a constant, no setting). Its pairing step writes the dashboard's own API key (projects, scans, findings, reports and dashboard, each read, and `scans:write`, which starts a scan and also allows cancelling one and running one again, neither of which the dashboard does; every write outside scans is 403) to `/secrets/bphome/codehardener-read-key`, which the home app reads through the stack's one secret reader (`SecretStore`) at every check and never logs or renders. Every 10 s, with the lights, the home app asks two things at once, each cut off after 3 s, over a plain socket that reads no proxy setting: `GET /health`, without the key, and `GET /api/v1/dashboard/summary`, with `Authorization: ApiKey <key>`. It keeps the summary in memory only (nothing is written to disk) and the light, the Overview panel and the view's summary render from that copy (`home/bphome/codehardener.py`); scans and findings are asked for while the page is made ("Scans and findings", below). The view and the panel show one of three states:

- **Not installed** (the key file is not there: Code Hardener's pairing writes it), in grey: "Not installed — add it with `bulletproof-install.sh --add codehardener`". Nothing is asked. It is never amber or red.
- **Not reachable** or **Refused** (the key is there, and the key cannot be read, `/health` or the summary does not answer 200, does not answer within 3 s, or answers in the wrong shape): the request and its HTTP status or the kind of error (for example `connection refused`), never a trace or the answer's text; the time of the last good summary; and a fix line. A summary that holds one of the home app's own credentials is dropped whole.
- **Live**: the quality score out of 1000 with Code Hardener's verdict ("not assessed", never a number, when the verdict is `unknown`), the projects, the scans this month, the open findings (with the informational ones), and the open findings by severity (critical, high, medium, low). Every string from Code Hardener is cleaned, redacted of the home app's credentials, cut to 40 characters and escaped.

**Scans and findings.** While Code Hardener answers, the view is also where you work with it (`home/bphome/codehardener_scans.py`):

- **Start a scan.** Choose one of the projects Code Hardener lists and one of the scan kinds its API takes, then "Start scan". The dashboard does not create projects: the conductor registers a folder under `/work` when its hardening step first runs, and the view says so when the list is empty. The form posts to `/codehardener/scan`, which needs the session and the form's CSRF token, takes only a project id and a kind from the list, and allows six starts in ten minutes. A line in the audit log comes first (`codehardener-scan-start`, with the project's id and the administrator's): no line, no scan. When Code Hardener refuses, or its answer does not arrive, a second line and the page say so; an answer that did not arrive never reads as "not started", because the scan may be running.
- **Follow it.** A scan's page shows the step it is in (waiting, running, result) and for how long. Code Hardener reports no percentage, so none is shown. While it is open and visible, the page refreshes itself every ten seconds until the scan is over and its findings are read. It asks less and less often (down to every two minutes) while Code Hardener has had too many requests, answers with an error or does not answer, and also when the scan's own answer is too large to read, because the page cannot tell then whether the scan is over. After a refresh that failed the page says "Not refreshed since", the time and the reason, for example a refused key. It stops asking for findings that are refused or too large. A page that could not be opened at all says why and does not refresh itself. A scan that waits more than ten minutes or runs more than two hours gets a line on what to check. Without JavaScript, "Refresh now" does the same. A finished scan shows its score, its findings and what each tool did. Without a tool that finished there is no score ("not scored"); when some tools failed, the page says that the score covers only those that finished. When no tool finished, or Code Hardener gives no count, the findings read "not measured", never 0; the summary, the Overview and Activity follow the same rule, and a scan that did not complete has no count there. A failed one says what went wrong and what to do, with Code Hardener's own message under it: `clone_failed`, for example, means that it could not read the project's folder.
- **Read a finding.** A scan's findings are listed 25 to a page, with a filter by severity. The list shows open ones; "Open and closed" adds the fixed, ignored and deferred ones; the numbers on the severities count the open ones either way. Opening one shows its description, file and line, evidence, suggested fix and status, as Code Hardener gives them. The dashboard does not change a finding.
- **Very large results.** Code Hardener sends each tool's evidence with every scan. The view lists ten scans to a page and reads answers of up to 8 MiB. A larger one reads "too large to show", never "Not reachable", and a scan too large to show still has its findings listed. A page of the list that is too large as a whole is read two scans at a time; a scan too large on its own is counted under the list. All parts together get ten seconds. When the time runs out, or a part gets no answer, an error or "too many requests", the page shows the scans it has read, and says under the list how many are missing and why. When it could read none, it says that the list cannot be read and why; a refused key always reads as a refused key.

Everything Code Hardener returns is treated as untrusted, because a finding quotes the scanned code: control and direction characters are removed, the home app's credentials are redacted, long text is cut, and the rest is escaped. An address in a finding is text, not a link. The key stays in the home app's process. When Code Hardener is not installed or does not answer, the view says which and how to start it. A key made before the dashboard could start scans still reads: starting a scan then says that the key may only read, and `sh codehardener-setup.sh`, run again in the install folder, replaces it.

As every panel, a summary older than 30 s is never shown as live: the view says "Stale". The System view has a "Code hardener" light from the same check: green when `/health` answers and the key reads the summary, grey "Not installed" while there is no key file, red when the key is there and either call fails. Like the Ollama light it is outside the stack: `/healthz` does not count it, though `bp status` lists it and, as for any light that is not green, exits 1 while it is red (a light that is not installed is no failure: see "A tool that is not installed" in the README).

AgentXDR (C5.3, 2026-12-19) has a light and a small Overview panel beside Code hardener's, and no view of its own. AgentXDR is a standalone tool: the picker installs it as its own compose project (`sh bulletproof-install.sh --add agentxdr`) and, while the dashboard is installed, writes `agentxdr.bps.yaml` beside it as `compose.override.yaml`. That joins AgentXDR to the stack's `xdr` network as `agentxdr`: an internal network (no way out) that holds the home app alone, never the terminal, which is untrusted and on `agent`. The home app asks `GET /health` at `http://agentxdr:8701` (a constant, no setting), with no credential, every 10 s with the other lights, cut off after 3 s. AgentXDR answers its health/v1 document there, open to anyone: its version, an overall status, its mode (shadow or enforce) and one check per part (among them the ledger, the judge, the two feeds, containment and the alert webhook), each ok, degraded, down or off (not configured); HTTP 200 while ok or degraded, 503 when down. The light and the panel:

- **Not installed** (grey), when `BP_TOOLS_NOT_INSTALLED` names `agentxdr`: the installer writes that into `tools.env` while AgentXDR is not installed, and a stack started without the installer (no `tools.env`) names it by default, because only the installer joins AgentXDR to the stack; and whenever `BP_TOOLS_JOINED`, empty unless set, does not name `agentxdr`: the installer writes `BP_TOOLS_JOINED=agentxdr` into `tools.env` once it has joined AgentXDR to the stack, so a list of tools left out kept from before, which never named AgentXDR, leaves it grey. The panel shows "Not installed — add it with `bulletproof-install.sh --add agentxdr`". Nothing is asked. It is never amber or red.
- **Healthy** (green), when the status is ok.
- **Degraded** (amber), when the status is degraded: the line names the checks that are degraded, and the fix line points at AgentXDR's console and its log.
- **Down** (red), when the status is down (the line names the checks that are down), and when AgentXDR answers another HTTP status, does not answer within 3 s, cannot be reached, answers something that is not the health/v1 document (another contract is named), or answers with one of the home app's own credentials (the answer is dropped whole). The line gives the request and the status or the kind of error, never a trace or the answer's text, with the time of the last good answer and a fix line.
- **Live**, on the panel: the version, the overall status, the mode, and one row per check with its name, its status as a dot and a word, and its detail. Only those fields are kept. Every string is cleaned, redacted of the home app's credentials, cut (40 characters for a name, the version and the mode; 160 for a detail; at most 12 checks) and escaped.

As every panel, an answer older than 30 s is never shown as live. AgentXDR's alerts are not shown: `/v1/alerts` needs a reader token, which the home app does not hold. The light is outside the stack, like Code hardener's: `/healthz` does not count it, and `bp status` lists it and exits 1 while it is red.

The agent gateway (a2a-gateway, plan Task 2.7) has no panel: it is the System light "Agent gateway", filled from its own container's gateway (`a2a-gateway:8099`, plan Revision 8) with that gateway's one verdict: the child runs and has settled, its own check passes (health, the API key enforced, discovery and the agent card agreeing), and the relay reaches it (`GET /health` through `:8180` answers 200 holding `agent_count`, its `data/probe`). Gap: it lists no agent in this build. Every agent it can expose runs on an agent runtime, Claude Code, which lives in `-workspace` from Milestone 4 and is not reachable from the service containers; how the gateway reaches it is a Milestone 4 design call. Its audit events (`external.agent_invoked`, `agent_completed`, `agent_failed`) go to event-router's own container (`http://event-router:8180/events`, whose gateway allows a2a-gateway) with init's copy of event-router's token, which the Activity feed does not read yet.

The egress proxy (plan Task 4.10) has no panel either: it is the System light "Outbound proxy", filled from its own container's gateway (`egress:8099`; the gateway lets bphome, the home app, through for this) with the same one verdict: the proxy runs and has settled, its own check passes (the image's allow-list parses, a GET is refused with the proxy's fixed body, an unlisted name and a listed name on port 80 are refused, all without a request leaving the container), and the relay reaches it (`GET /` through `:8180` answers the fixed 405 refusal, its `data/probe`). The names it lets through are the image's `/opt/bp/etc/egress/allow`; which names it refused is in `docker compose logs egress`, not on the page.

Runtime security (plan Task 2.8) is the System light "Runtime security", filled from its own container's gateway (`runtime-security:8099/healthz/services`, plan Revision 8) with that gateway's one verdict: the child runs and has settled, its own check passes (it reads `GET /api/security/dashboard` with the admin token inside `-runtime-security`), and the relay reaches it (`GET /health` through `:8180` answers 200 holding `guardian_agent`, its `data/probe`). Its line carries the live figures (active agent sessions, threats in the last 24 h with the critical count, quarantined memory writes, the guardian's autonomy, audit forwarding on or off). Gap: the detail view (the lists behind those figures) needs a read-only token in runtime-security, because its only credential is the admin token, which provisions and revokes agent credentials and does not go to `-front`. That token is a change in the runtime-security repo.

The page converter (markdown-for-agents, G6) has no panel: it is the System light "Page converter", part of the a2a-gateway tool (grey "Not installed" with it). markdown-for-agents runs the component's own release image, with no gateway, so the home app asks it directly: `GET /health` at `http://markdown-for-agents:8090` (a constant), with no credential, over the internal network `web-health`, which holds the home app and the converter alone (never `web`, a2a-gateway's network to it). It is green only when the answer is 200 with `"status": "ok"`, `"injection": "on"`, `"envelope": "on"` and `"trusted_hosts": []`, the same test as the container's Docker health check; otherwise red, naming what failed (an HTTP error, a status but ok, injection detection off, the envelope off, a trusted host, or an answer that is no health document), and red with "not reachable" when it does not answer. The answer's own text is never shown.

Agent authorization (the AAB release, 2026-12-09, for v1.0.4) is the System light "Agent authorization", filled from the broker's own container's gateway (`authz-broker:8099`; the gateway lets bphome through for this, and a2a-gateway for decisions) with the same one verdict: the child runs and has settled, its own check passes, and the relay reaches it (`GET /health` through `:8180` answers 200 holding `"service":"aab"`, its `data/probe`). The check, inside `-authz-broker`, asks the broker itself: the node id `GET /health` reports is the one published for a2a-gateway (`/data/authz-broker/public/node-id`), the decision API refuses a request without a token (401) and refuses the pep token outside its role (403), and with the operator token the decision ledger verifies, every signature and the whole hash chain. Its line carries the version, the policy version and the ledger's record count. Since the owner's decision DEC-17, option (a) (2026-12-17), the overview also has an "Agent authorization" panel: a live panel like Documentation and Compliance (`LIVE_PANELS` in `home/bphome/app.py`), showing that light in full, with a line saying the console is read-only and that enrolling an agent and applying a grant stay on `authz-broker-admin`. Its Open link is `/authz/console/`, the broker's own console through the front door (behind the same sign-in as every page; it refuses to be framed, so it opens on its own, not inside the dashboard). Sign in there with the broker's read-only console token (role auditor alone), which `docker compose exec -T authz-broker /opt/bp/lib/secret authz-broker console-token` prints; the console keeps it in that tab's memory only. The operator token is never typed into a browser. The console is read-only: enrolling and applying a grant answer 403 with the `aab` command to run, and the other writes are refused at the front door (docs/trust.md, "The operator console behind the front door, read-only"). The home app holds no broker token and reads nothing from the broker but its light. The panels row under Code hardener and Compliance is now Documentation, Agent authorization and Economics, a third of the width each.

## The project-state exporter (new)

The design treats the Claude agent as untrusted, and says services never read `/work` (`design.md:433-435`). The conductor writes its state there. So the home app does not mount `/work`.

- A small read-only process, `bp-project-state`, runs as its own user (uid 7300) in its own container, `project-state`, started from the `-workspace` image. It has `/work` read-only. Since Milestone 4, slice S8 (2026-11-18) it runs under that container's gateway like every service: it listens on `127.0.0.1:8300` inside the container, the gateway relays `project-state:8180` to it for `bphome` only, and the band asks that relay with the token. Its System light, "Project state", is filled from the gateway's health (`project-state:8099`) with the same one verdict as the other service lights: the exporter runs and has settled, its own check passes (it reads its token and gets a summary of `/work` on loopback), and the relay reaches it (`GET /v1/summary` without a token through `:8180` answers the exporter's own 401, its `data/probe`). Before that slice the container was named `workspace`, the exporter kept an allow list of its own, and the light "Workspace" was the band's request.
- It finds each `conductor-state.json` one level under `/work`, validates it against the kernel schema, and serves a fixed, small summary on the internal network behind a generated token.
- It accepts both shapes of `open_decisions` (strings per the schema, objects in practice) and both task shapes.
- Limits: files over 2 MB are skipped; every string is cut to 300 characters; at most 20 projects and 200 tasks are returned.
- For the project status page it also sends the current project's tasks with their areas, estimates and times, its decisions, releases and phases, and reads the optional plan file `project-plan.json` beside the state file: at most 1000 tasks and 240 KiB. The format and its limits are in `docs/project-status-data.md`.
- The home app compares each summary with the last one and keeps what changed in its own volume: one total per day (400 at most) and the last 200 events of each of up to eight projects (`home/bphome/projectstatus.py`). The page shows the days and events from there; it never shows an old summary as live.
- The band and the page count the tasks with one function (`task_counts` in `home/bphome/project.py`), so their numbers agree. The band says "Live" only when the run's last update is at most a day old, else "Last update 38 days ago".
- The Project page (`/project`, `home/bphome/projectpage.py`, `templates/project.html`) shows below the band: completion and the likely finish, what waits for whom, blockers, the progress and forecast chart, completion by area, a timeline, decisions, recent events and releases. It only shows; decisions are answered in the terminal. The charts are SVG drawn by the server. Each has a table of the same numbers, except the bar of tasks by state, whose legend has them. So the page needs no script and no change to the Content-Security-Policy; `static/project.js` only adds the arrow keys to the chart and takes "Show all" away where nothing is cut. When data is old, missing or incomplete the page says so and leaves out the numbers that would no longer be true. It does not predict time spent waiting for decisions, and says that beside the date.
- The "current" project is the one updated most recently. A switcher lists the others.
- The home app treats every field as text written by an untrusted agent: escaped on output, never rendered as markup, never turned into a link, never used to build a request.

## Full views inside the frame

Each product's own UI is served under its path (`/memory`, `/compliance`, `/codehardener`, `/docs`, `/economics`) and shown inside the dashboard frame, same origin, so the navigation rail stays. Each UI must work under a path prefix and send `frame-ancestors 'self'`. The three one-page service screens open the same way from System. `docs/trust.md` records, per service, how it accepts the dashboard's login.

## Terminal

The owner, 2026-11-14: "Can you embed the Ghostty library that was just OSS'd as the terminal?" Yes, as the screen half of the terminal.

- `libghostty-vt` 1.0 (2026-11-06, MIT, no copyleft in its dependency tree) is Ghostty's terminal emulation engine as a C library. It builds to WebAssembly under 1 MB. It does not draw and does not run a shell.
- In the browser it is used through `ghostty-web` (github.com/coder/ghostty-web, MIT per its forks' READMEs), a WebAssembly build with an xterm.js-compatible API. It is a third-party project, not Ghostty's own.
- The stack still needs the other half: a small server in `-workspace` that runs the shell as `bp` (a tmux session until the owner's ruling W2, below) and carries it over a WebSocket through the front door, behind the login. That part is unchanged from `design.md` ("Terminal").
- Plan Task 4.4 starts with a short trial: Claude Code's full-screen interface, paste, resize, copy, Unicode and a long session in Chrome, Safari and Firefox. Because the API matches xterm.js, xterm.js is the fallback with no change to the server.
- As built in Milestone 4, slice S9 (2026-11-18): xterm.js 6.0.0 and its fit addon, the fallback, served by the home app from `/static/xterm/`; the Ghostty trial had not been run then (its result is below), and the server side does not depend on which screen is used. The Terminal page's policy adds `style-src 'unsafe-inline'` for xterm.js alone (measured: docs/base-images.md, "The Terminal page's policy"); its light, "Terminal", is amber until Claude Code is signed in.
- To check before pinning: which `ghostty-web` build to take (coder's carries a patch to Ghostty's source; a fork tracks the unpatched official library), its licence file, browser support, and the 14-day cooldown on the pinned version. The WebAssembly file is self-hosted and needs `wasm-unsafe-eval` in the page's content security policy for the terminal view only.
- The owner's ruling W2: if the trial passes, the terminal screen moves from xterm.js 6.0.0 to `ghostty-web`, tmux is removed, and xterm.js stays only as the recorded fallback. The switch was committed on the trial branch (`lane4/ghostty-trial`) and merged only after the trial passed: pull request #74, merged on main through train 5 (PR #85, 6def9ca) on 2026-11-22. The README and SECURITY.md lines that describe it are now main's behaviour, not yet released.
- The owner's ruling 46 (2026-12-24): the terminal's session outlives its connection, because a dropped connection ended whatever ran in it, a Claude Code session included. `ghostty-web` stays, and tmux does not come back: it redraws, and in a trial on that day most output that came fast never reached the page's scrollback (`seq 1 200` left 31 lines). `bp-terminal-session` keeps one login bash and passes its bytes unchanged. A reload, Reconnect or a later sign-in returns to it with its last output, a second tab takes it over, and `exit` or a container restart ends it.
- As built for the trial (Task 4.4, 2026-11-21): coder's `ghostty-web` 0.4.0 (MIT, its `LICENSE` shipped; published 2025-12-09, so cooled), pinned in `build/third-party.lock` by the tarball's SHA-256 and served by the home app from `/static/ghostty/`. `terminal.js` loads the WebAssembly from `/static/ghostty/ghostty-vt.wasm` with `Ghostty.load(path)`, never the copy inlined in the script; nothing loads from a CDN. The page's policy is `script-src 'self' 'wasm-unsafe-eval'` and no longer allows inline styles. In the trial ttyd ran a login bash itself, with no tmux: each connection had its own shell (until ruling 46, above). Details: docs/base-images.md, "ghostty-web for the Terminal page" and "The Terminal page's policy". The trial's result is the next item.
- Trial result (the owner's ruling W2), PASSED on 2026-11-22 (run 6). It ran commit 05327e3 plus the trial harness, which is not in the repository: `test_ghostty_trial.py` and `trial_probe.py` ran as untracked copies (the checkout showed `dirty=2`). Its pytest result: "1 passed, 1 skipped in 2284.34s (0:38:04)". The skip is the conditional test, because the trial's own check ran Claude Code. In each engine all 26 asserted checks were true and the browser's container exited 0: Playwright Chromium 156.0.8078.4 (677.4 s), the Playwright Firefox build 157.0 (677.7 s) and the Playwright WebKit build 27.2 (712.3 s). The 26 are:
  - load: HTTP 200, TERMINAL_CSP, no policy violation, no console error, a canvas with a box, the closed line hidden;
  - Unicode bytes typed into `cat`, and text pasted into `cat` arriving byte for byte;
  - é and ü, each by a key press, an input-method commit and a paste;
  - Reconnect: the socket broke without a reload, a typed command reached the new shell, and the screen was the plain one;
  - the long session: no closed line and no socket closed, connected for TRIAL_LONG_S (600 s; measured 607.7 s, 606.5 s and 639.3 s), and a typed command arrived at the end;
  - the paste into Claude Code's full-screen interface: still running, this run's fresh marker, writeText worked, exactly one ESC[200~ ... ESC[201~ pair, all three lines inside it, and the line breaks as CR.

  Claude Code 2.1.317 ran signed out. The stack checks were true. The Claude Code install downloaded from `downloads.claude.ai`, and after that egress was narrowed to allow only `api.anthropic.com` and `platform.claude.com`, a trial-only list. Before and after the engines there was no credential variable in any of the 17 services and no credentials file or `oauthAccount` in the workspace container.
- Recorded in the trial but not asserted: resize and copy.
  - Copy on select worked in Playwright Chromium, by double-click and by drag. In the Playwright Firefox build the drag copied the marker but the double-click copied `A`. In the Playwright WebKit build the double-click and the drag both copied `A`, and the paste-back did not match.
  - Resize: the columns followed the window width (114, 86, 154 and 114 at 1280x800, 800x600, 1600x1000 and 1280x800 again). The rows did not shrink with the height (35, 35, 48 and 48: they grew at 1600x1000 but stayed 35 at 800x600 and 48 back at 1280x800), the same in all three engines; the cause is unknown.
- The terminal's container tests ran in one pytest with the trial at the same commit plus the untracked harness (run 5, `dirty=2`): `test_terminal.py`, `test_terminal_tools.py` and `test_browser.py`, the one that drives the page in Playwright Chromium. All 20 of their tests passed (the progress line `Fs....................`: the trial's two tests first). Result: "1 failed, 20 passed, 1 skipped in 580.09s (0:09:40)". The 1 failure was the trial test, whose pinned Playwright image was missing in that run; run 6 is its rerun.
- **Still open:**
  - a check by hand in real Safari and real Firefox (the Playwright Firefox and WebKit builds are not those browsers);
  - copy in the Firefox and WebKit builds, and the rows on resize (above).
- Switching back to xterm.js 6.0.0, the fallback: its files are still built into the image at `/static/xterm/` (unused), so the switch changes no build step. Restore the xterm.js versions of `home/bphome/templates/terminal.html` and `home/bphome/static/terminal.js` (as at commit 5017b80) and set `TERMINAL_CSP` in `home/bphome/app.py` back to `style-src 'self' 'unsafe-inline'` with no `wasm-unsafe-eval`, with the tests that pin the three. The server side does not change: xterm.js works with the shell ttyd runs. Bringing tmux back is a separate change (docs/base-images.md, "ghostty-web for the Terminal page").

# Look and feel

The standard is that a customer opens it and wants it. The mockup is the reference.

- **Brand:** BulletproofSoftware.ai in camelCase, the shield with code brackets, light ground `#f8fafc`, blue `#3b82f6`, ink `#0f1b2d`. Light is the default; dark follows the system setting and a switch.
- **One bold element:** the current-project band, dark navy, with the milestone track. Everything around it stays quiet.
- **Colour means state.** Green, amber and red are used only for health and results, always with a word beside them.
- **Type:** one family for text and a condensed cut for figures, self-hosted in the image. Nothing loads from the internet (no CDN, no web fonts, no analytics).
- **Words:** product names, plain verbs, sentence case. A button says what it does. An empty panel says what to do first.
- **Motion:** one live pulse on the current step, and transitions that answer a click. Reduced-motion is respected.
- **Works at phone width, by keyboard, and with a screen reader.**
- **Speed:** the page shell renders before any service answers; each panel fills in by itself.

The build uses the `design-stack` skill for the real page, and the mockup's tokens as the starting point.

# 3.6 Intent Engineering (additions to `design.md` 3.6)

**Objectives:** (1) one page answers the daily questions without a click; (2) every BPS.ai UI is reachable inside one frame behind one login; (3) it looks like a finished product; (4) it never shows a state that is not true.

**Trade-offs:** truth over polish (a red panel with a fix line beats a pretty stale number); security over convenience (server-side reads, scoped read tokens, nothing in the browser); one frame over fastest delivery (services get path-prefix and trust changes rather than new tabs).

**Hard limits:** the browser never receives a service token or secret; the home app never mounts `/work` or the Docker socket; text from the agent is never rendered as markup; the only state-changing actions on the page are approve, deny and sign, each behind the login, protected against cross-site requests, and recorded in the audit trail with who did it; no request leaves the stack to load the page.

**Prohibited:** a panel that shows sample or cached data as live; a link that opens a service on a different address; a light that tests only a port.

# Definition of done (checks that run)

1. `test_overview_answers_without_click`: with every service seeded, the page at `/` contains the project step, pending approvals, memory total, finding counts, control coverage and the month's value.
2. `test_panel_isolated_when_source_down`: stop each source in turn; its panel shows "not reachable", the last-good time and a fix line; the page still answers in under 2 s; the other panels are unchanged.
3. `test_no_stale_as_live`: freeze a source; after its freshness limit the panel is marked stale.
4. `test_project_state_is_untrusted`: a state file containing markup, a 5 MB string and a `javascript:` link renders as inert text; the oversized file is skipped.
5. `test_home_cannot_read_work`: neither the home app's container (`-bphome`) nor `-front` has a `/work` mount.
6. `test_no_service_token_in_browser`: seed known tokens; none appears in any response body, header or cookie.
7. `test_full_view_stays_in_frame`: opening each product keeps the rail and the address stays under `:8080`; no second login.
8. `test_forged_trust_header_refused`: per service, from outside the front door.
9. `test_approve_and_deny_recorded`: both decisions unblock or block the hook and appear in the audit trail with the approver; a request without the anti-forgery token is refused.
10. `test_no_outside_requests`: load every page with the network recorded; zero requests leave the stack.
11. `test_every_service_has_a_light`: a service in `compose.yaml` without a light fails. The one-shots have none; first start has its own light, green only when every store step of the release is marked done (`test_first_start_light_reads_the_store_step_markers`), so `/healthz` is not 200 on a half-initialised stack.
12. Accessibility: axe reports no serious or critical issue on every page, light and dark.
13. Looks: screenshot comparison of the overview at 1440 px and 400 px, light and dark, against approved references; the owner approves the references once.
14. Speed: shell under 300 ms and all panels under 2 s on the reference laptop, measured.

# Changes to the plan

- **Task 1.7 is replaced** by "dashboard shell": the frame, the navigation, the System panel over the services that exist, and every other panel in its truthful empty state. The four Task 1.7 tests stay.
- **Milestone 2:** each component task adds its panel (not a row) and its panel tests, plus the gap from the table above, released in that component's repo and locked.
- **Milestone 3:** login, setup and trust as planned; adds the in-frame full views and search.
- **Dashboard shell task:** also builds the project-state exporter and the `/work` volume (moved forward from Milestone 4). With no conductor run present the band shows "No project yet. Open the terminal and run `/conductor-dev:conduct`."
- **Milestone 5:** approvals land in "Needs you".
- **Milestone 7 (code hardener) moves ahead of the release:** Milestones 9 and 10 do not start until its gate (Task 7.0) has passed and its panel is live.
- Work in component repos (memory, docs-portal, compliance, agent-economics, codehardener, conductor) goes through each repo's own session and pull request.

# Decided by the owner after the first draft (2026-11-14)

1. **Code hardener is in the first release.** "Code hardener in release one". This reverses Q4 of 2026-11-08 ("Ship without it"). The code hardener stack ships with release one, so its panel is live from day one, and the release waits for code hardener's fixes and its independent check. Not chosen: the panel ships reading "Not connected yet" and connects in a later release.
2. **The current-project band goes live early.** "Move it forward". The project-state exporter and the `/work` volume are built with the dashboard shell. Not chosen: leave them in Milestone 4.

# Calls I made (Claude), for the owner to check

- "Needs you" and "Activity" are added to the six panels, because a single pane has to carry actions and history, not only status.
- Terminal and Approvals stay in the navigation as their own full views.
- The terminal's screen is Ghostty's engine through `ghostty-web`, with xterm.js as the fallback. The Task 4.4 trial passed on 2026-11-22 in the three Playwright engines ("Terminal", above); real Safari and real Firefox are still to be checked by hand.
- The agent gateway, scheduler and databases appear only as System lights.
- Full views are framed same-origin rather than rebuilt inside the home app.
- Server-rendered pages with a small amount of script; no front-end framework and no build step.
- Search covers memory, findings, documents and compliance records, and arrives with Milestone 3.
