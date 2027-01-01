# Trust between the front door and each service's own login (plan Task 3.4)

First written 2026-11-17 as a record. Refreshed 2026-11-20, last on branch
`task/3.4-followups` (stacked on pull request 67). **Task 3.4 is done for release one.** All
three release-one services are in compose: compliance's bpcd, the memory dashboard and
docs-portal.

- **docs-portal has front-door trust:** option 1, built (pull request 62; its links under the
  prefix, docs-portal v0.2.7, pull request 67).
- **Superseded by W12 (2026-11-23, next section): both are routed now.** As first written:
  **bpcd's portal and the memory dashboard are not routed** in release one, by the owner's
  ruling of 2026-11-20 (below), so release one has no second sign-in to remove for either.
- **The memory dashboard's trusted-header mode is on since W12**
  (`images/python-services/rootfs/opt/bp/libexec/memory-dashboard-serve` sets
  `DASHBOARD_TRUSTED_HEADER_FILE`). When this was first written the mode was locked and off,
  with memory pinned at v1.1.22 (pull request 64). The sections "Per service" and after it
  that say so, or that call the portal and the dashboard not routed, are that record; for both,
  the W12 section holds.

Line numbers are those of this branch.

## W12 (2026-11-23): the three full views inside the frame

The owner's ruling W12, "Hold, make 4 pages real", routes the portal and the dashboard after
all. It supersedes Q2 below for both, and moves docs-portal's route from `/api/docs-portal/*`
to `/docs/*`. W12c, "One shared secret": compliance's step-up uses the dashboard's TOTP. Each
UI sends `frame-ancestors 'self'` and `X-Frame-Options: SAMEORIGIN` (memory v1.1.25, compliance
v0.1.0.dev14, docs-portal v0.2.9), so only this origin may frame it. The Caddyfile's step 7 has
every statement. `tests/unit/test_front_routes.py` pins them, and `tests/container/test_frames.py`
runs them; that file also holds the TRUST HEADER GATE's forged-header test (part 1).

| Route | The identity, and where it comes from | Writes, and the control on them |
|---|---|---|
| `/memory/*` → memory-dashboard | `X-Bp-User: admin`, from the home app's `/auth/identity` answer (`home/bphome/identity.py`), copied by Caddy after it removed every client's `X-Bp-*`. The dashboard's trusted-header mode honours it only from a loopback peer. Every relayed request arrives from 127.0.0.1, so its gateway's allow list is the trust boundary: front and bphome only. The header's name is in a root-owned file of the image; `DASHBOARD_USER=admin`; uvicorn runs with `--no-proxy-headers` and no forwarders (`tests/unit/test_memory_dashboard_runtime.py`, 11 mutants). | `DASHBOARD_READ_ONLY=true`: PUT, PATCH and DELETE are refused by the dashboard. Caddy passes GET and HEAD, and POST on `/memory/api/search` alone, with `Origin` exactly `http://<Host>` and a body of at most 64 KB. No Cookie goes up, and any Set-Cookie is dropped. |
| `/compliance/*` → bpcd | `X-Bp-Identity: v1.<exp>.<subject>.<HMAC-SHA256>`, from `/auth/compliance`: 60 s, subject `admin@localhost`, keyed with compliance's identity key (init's, copied to bphome alone). bpcd's identity mode (`--identity-key-file`, `--identity-user`) verifies it on every request and refuses its own password sign-in. `/compliance/v1*`, `/readyz` and `/healthz` are 404 on this route. For the figures on its Compliance page the home app also holds a copy of bpcd's summary token, which opens `GET /v1/summary` and writes nothing. | **The compliance row's control (the coordinator's conditions, 2026-11-23).** A POST passes only on bpcd's own write paths (one `path_regexp`), and only with `Origin` exactly `http://<the request's Host>`. Caddy answers 403 when Origin is missing, `null`, another port, another scheme or a lookalike host: an exact comparison, with no prefix or suffix match. Caddy then removes Origin, so bpcd's own comparison (which passes a request without one) never meets a port it was not told. bpcd's CSRF token is still required on every form. Every `human_mfa` record still needs a fresh TOTP code, checked against the home app's TOTP secret (`--step-up-totp-secret-file`, the step-up volume, 0440, group 7018). The Cookie is cut to `bpc_session` alone. |
| `/docs/*` → docs-portal | No identity: docs-portal's own token, `X-Docs-Token`, from `/auth/docs-portal` (option 1, Task 3.4, unchanged; only the prefix moved). | None: GET and HEAD only. |

The exact `/memory`, `/compliance` and `/docs` stay the home app's pages, which frame these
routes.

### W12: one origin

The three routes are on the home app's own origin (`http://localhost:<port>`), framed or
opened in their own tab. The frame (`home/bphome/templates/frame.html`) has no sandbox
attribute, because none could contain them: a same-origin page with scripts can reach its
parent and lift its own sandbox (Chrome warns that such a frame "can escape its sandboxing").
So a script that runs in
one of these pages runs with the home app's authority: its same-origin requests carry
`bp_session`, it can read the CSRF token of `/approvals` and post a decision, and it can open
`/terminal/ws`, whose Origin check (`http://<Host>`) a same-origin script passes. Before W12
the home app rendered every dashboard value itself, escaped, and no component's script ran
on this origin (docs-portal's pages, under `/api/docs-portal/`, were already here).

What this rests on: each component escapes what it renders. The memory dashboard shows
memories that agents wrote, which is untrusted text; bpcd's portal shows documents and
records entered through it. No cross-site scripting flaw is known in either (review W12 r1,
finding 1, did not find one), and none is tested here.

The alternative is a second origin: the three routes on a port of their own, so a component's
script is cross-origin to the home app (it cannot read `/approvals`' token, and
`/terminal/ws` refuses its Origin) while the one sign-in still works (cookies are not
port-scoped). It needs each component's `frame-ancestors` to name the home app's origin
instead of `'self'`, a second published port, and the home app framing an absolute address.
**The owner's ruling of 2026-11-23, "Accept for now": the one-origin risk is accepted for this
release; the second origin is release two's.**

Two more consequences, recorded by the TRUST HEADER GATE's security review (2026-11-23):

- `X-Bp-Identity` is a bearer value for its 60 s: it is bound to compliance's audience, the
  subject and the expiry, not to the request's method or path. Whoever could watch one relayed
  request inside the stack (front, or compliance's gateway) could replay it until it expires.
  The front door never returns it to a client, and no service logs it.
- W12c ("One shared secret") puts the admin's TOTP key in compliance's reach (the step-up copy,
  readable by uid 7104 through group 7018). Whoever takes over bpcd also holds the home app's
  second factor. The owner accepted both containers holding it with the ruling.

The owner's rulings of 2026-11-20 (relayed by the coordinating session):

- Q1, "Skip for release one": no compliance v0.1.0.dev12. bpcd's identity header is out of
  Task 3.4.
  - The owner's ruling of 2026-11-23, "Pin dev12": the identity-header dev12 Q1 skipped was never
    cut; v0.1.0.dev12 as released (5dee791) carries only the Code Hardener fixes, and
    components.lock pins it.
- Q2, "Not in release one": the front door routes neither the memory dashboard's UI nor
  bpcd's portal UI. Home's panels cover both. Routing, and sub-path support for the memory
  dashboard, go to release two.

The choice for docs-portal was made autonomously on 2026-11-20, ruled by the coordinating
session, and accepted by the owner. The owner's rule TRUST HEADER GATE applies to every trust
change: (1) a test that a forged header sent from outside the stack is refused, and (2) a
separate security review. docs-portal carries (1)
(`tests/container/test_docs_portal.py::test_docs_portal_rejects_forged_header_from_outside`);
the lane runs (2). When bpcd's portal or the memory dashboard is routed, in release two, that
change needs both.

Plan Task 3.4 gives three options per service, in this order:

1. use the service's existing trusted-proxy or header option, accepting only from the front door;
2. otherwise add one in the service's own repo (released and locked);
3. otherwise have setup set the service's own login to the admin credentials, and let the home
   page sign the user in.

## Per service

| Service (component, locked release) | Its own login today, with the evidence | Option | Built? |
|---|---|---|---|
| docs-portal (`docs-portal`, v0.2.7) | One shared token, sent as `Authorization: Bearer` or `X-Docs-Token`; a bearer header is read first; every path but `/healthz` is refused without it (its `app.py:211-242` at the locked commit `29ca728`; the same gate as v0.2.6's `app.py:81-112` at `07d36d1`). | **1, through the front door.** The token is docs-portal's existing header option; only the front door path ever holds it (below). v0.2.7 changes no part of the gate; it adds the base path the launcher sets, `DOCS_BASE_PATH=/api/docs-portal` (below). | **Yes** (pull request 62; its base path, pull request 67). |
| bpcd portal (`compliance`, v0.1.0.dev11) | Its only proxy option is `--trusted-proxy IP`, which takes the client *address* from `X-Forwarded-For` on that proxy's connections; it trusts an address, not an identity (`src/bpc/server/cli.py:234-236` at the locked commit `ff7c5f3`). | **None in release one.** Owner's rulings Q1 and Q2, 2026-11-20: no compliance v0.1.0.dev12, so bpcd's identity header is out of Task 3.4, and the front door does not route bpcd's portal UI; home's panels cover it. When the portal is routed (release two), the plan's option 2: an identity header from the front relay, added in a compliance release, then locked here. | **No: portal not routed in release one; one sign-in when it is** (owner's ruling Q2, 2026-11-20). bpcd's two routed API paths ask `/auth/check` and then need bpcd's own token (below). Skipped scaffolding: `tests/container/test_compliance.py::test_compliance_reachable_after_home_login_without_second_login` and `::test_compliance_rejects_forged_header_from_outside`. |
| memory dashboard (`memory`, v1.1.22) | Cookie login, and a trusted-header sign-in that is off unless `DASHBOARD_TRUSTED_HEADER_FILE` names its file: one auth middleware over every path but `/health`, `/login`, `/logout` (`packages/dashboard/app/main.py:601-695` at the locked commit `a87dbf0`; the mode's rules in `packages/dashboard/app/trusted_header.py`). In the stack the mode is off: neither the launcher nor compose sets `DASHBOARD_TRUSTED_HEADER_FILE` or `FORWARDED_ALLOW_IPS`, and uvicorn runs with `--no-proxy-headers` (`tests/unit/test_memory_dashboard_runtime.py::test_the_trusted_header_mode_stays_off_in_the_launcher_and_compose`). The front door routes none of its pages in release one (`compose.yaml:573`, `BP_GATEWAY_ALLOW: "bphome"`). | **None in release one.** Owner's ruling Q2, 2026-11-20: the front door does not route the dashboard's UI; home's Memory panel covers it. When it is routed (release two, with sub-path support for the dashboard), the plan's option 2: the trusted-header mode of memory v1.1.22, already locked, with the front door's sign-in the only one. | **No: portal not routed in release one; one sign-in when it is** (owner's ruling Q2, 2026-11-20). Locked, mode off: `components.lock` pins v1.1.22 (`a87dbf0`, coordinator ruling 2026-11-20). The header's name is chosen when the dashboard is routed. Skipped scaffolding: `tests/container/test_memory_dashboard.py::test_memory_dashboard_reachable_after_home_login_without_second_login` and `::test_memory_dashboard_rejects_forged_header_from_outside`. |

The scaffolding tests are `pytest.mark.skip`, not xfail. Since the owner's ruling, both
reasons are "Task 3.4: not routed in release one (owner's ruling 2026-11-20); see
docs/trust.md". Neither names a header: each name is the component release's own, chosen when
that service is routed.

The memory dashboard's trusted-header mode, as v1.1.22 has it and the locked v1.1.23 keeps it
(`trusted_header.py` unchanged; checked at `a87dbf0`:
`packages/dashboard/app/trusted_header.py`, `main.py:80-92`, `:262-283`, `:618-619`):
- it is on only when `DASHBOARD_TRUSTED_HEADER_FILE` names a root-owned file that holds the
  header's name;
- the header is honoured only from a loopback peer, and only for `DASHBOARD_USER`, which
  must be set explicitly;
- in that mode password login and cookies are refused;
- with the mode on, `FORWARDED_ALLOW_IPS` in the environment refuses the start, and uvicorn
  must run with `--no-proxy-headers` (the release's own image does, `packages/dashboard/Dockerfile:36`);
- a non-empty `DASHBOARD_TRUSTED_HEADER` in the environment refuses the start even with the
  mode off: the header's name is read only from the file (`trusted_header.py:194-197`, checked
  before the file setting);
- in the stack the mode is off (coordinator ruling, 2026-11-20): the launcher
  (`images/python-services/rootfs/opt/bp/libexec/memory-dashboard-serve`) hands the dashboard an
  environment of constants without its setting, and already runs uvicorn with
  `--no-proxy-headers`, so 1.1.22 starts as 1.1.20 did, with cookie login only and no login
  possible (no `DASHBOARD_PASS_HASH`).

The codehardener dashboard is release two (plan Revision 9) and is not in the stack.
agent-economics' own dashboard is not included either: the home app's Economics page shows the
figures.

### Session and gate records

`bp-agent-record` runs in the workspace container beside the terminal. Every 30 seconds it reads
what context-guard and governance recorded, and replaces one file with a summary for the
dashboard: `agent-record.json`, on the `approval-requests` volume, which the dashboard already
mounts read-only. No service, port, token, mount or right was added for it.

- **What it holds:** for the newest 12 sessions a hashed id, the project folder's name under
  `/work`, the model, how full the context is, how far it is from compaction, the warning level
  and when a state was saved; the newest warnings and compactions; the gates' verdicts of the last
  24 hours as counts, for at most 12 gates, and how many gates were left out; and the newest 40
  refusals and 20 verdicts that allowed, each with the gate, the tool or package, the time, a reason, and whether a person was asked (from the web approver's
  log beside the requests).
- **What it leaves out:** a tool's input, a prompt, what a session saved, a session's real id and
  the approval gate's reason, which can quote what was to be sent. The other gates' reasons can
  quote a command or what a tool was given, so their text is not kept either: a known kind of
  reason is said in a fixed sentence, with its numbers, and any other one as "not repeated here".
- **What it proves:** nothing. The plugins' records and this file belong to the terminal's user,
  who can change them. The dashboard treats the file as untrusted text and decides nothing by it.
- **Backups:** the volume is not in a backup. The file is written again within 30 seconds.

### Token use records (1.0.8)

`bp-usage-report` runs in the workspace container beside the terminal. Every five minutes it
reads the token counts in Claude Code's session records (`/data/claude/projects`) and sends new
use to `agent-economics:8180`.

- **What is sent:** an id, a hashed session id, `main` or `subagent`, the model's id, and three
  counts (input with cache writes, output, cache reads). No text, path, file name or project name
  is sent, logged or kept in its state file.
- **What its token opens:** `agent-economics-ingest-token` allows one request, `POST /usage`, with
  exactly those fields. It cannot read records, set budgets or reach the component's own API,
  which listens on loopback only and takes a key that never leaves its container.
- **Database rights:** the service's role reads, adds and changes rows. It cannot delete rows or
  change the structure of its tables. A second role owns the tables; only the one-shot
  `economics-setup` has its password.
- **One record, one row:** the record's id is in the row, and a unique index refuses a second
  row with it, so a repeated record is not counted twice, whatever failed or restarted in
  between. The error that remains is the other one, a record that is missing on the Economics
  page. If event-router is down when a record arrives, the record stays in the database but never
  reaches the page, also not after event-router is back: agent-economics sends each event once.
  An event that event-router refuses or does not answer in time can be lost to the page as well.
  The same happens to a record when Valkey or the service fails just after its row was written.
- **What is left out:** the reporter remembers the newest 20,000 messages with their figures and
  of older ones only that they were there, so a copied session is not counted again. A new
  message can be mistaken for an old one and left out. Measured: 0 of 1,000,000 new messages with
  300,000 older ones, 0.001% with 1 million, 0.05% with 2 million and 4.8% with 5 million.
  A record that the service can never take (no known price, a model id over 50
  characters) is skipped and counted: the "Terminal" light and the Economics page say how many,
  also while the light is amber. They cannot while the terminal starts or is down.
- **When it stops:** the reporter starts itself again a minute after it ends. If it has not
  reported for 15 minutes, or could not record for as long, the "Terminal" light is amber and the
  Economics page says that new use is not being recorded. Time the computer sleeps does not count.
- **What the figures are worth:** Claude Code's user can write the session records and read the
  token, so a program in the terminal can add false counts. The figures are for information; no
  gate or limit reads them. The value is an estimate from the component's price list, not a bill.

## docs-portal: how the front door supplies the token

The token is generated by init in docs-portal's own directory (`images/init/rootfs/opt/bp/etc/secrets`,
`docs-portal token`; group 7015). docs-portal stays its owner and checks it; its launcher reads
it through `/opt/bp/lib/secret` and hands it to the app in memory, never in an argv or the
environment (`images/python-services/rootfs/opt/bp/libexec/docs-portal-serve`).

1. **Stripping.** The one route that relays to docs-portal removes the client's
   `Authorization` and `X-Docs-Token` before anything else, before the `forward_auth` question
   and before the relay (`images/front/rootfs/etc/caddy/Caddyfile`, route `@docs_portal`). No
   other route relays to docs-portal. Then the route asks the question (W12: the gate first, so
   a signed-out client learns nothing, Task 3.2), and only after it answers 404 for any path but
   the portal's pages and health (`/docs/`, `/docs/p/*`, `/docs/healthz`) and 405 for any
   method but GET and HEAD. The portal's `/docs`, `/redoc` and `/openapi.json` load a
   CDN script, which must not run on this origin. The portal has no other method, and the
   session cookie, now the route's only credential, must not send it work from a page on
   another local port (`SameSite=Strict` still sends it there; PR 62 review 1, Low 1).
2. **The question.** That route asks the home app `/auth/docs-portal`, not `/auth/check`
   (`Caddyfile:284-288`). The home app answers it with exactly `/auth/check`'s decision, from
   its own state and the `bp_session` cookie only: 302 `/setup` before setup, 302 `/login`
   without a session (`home/bphome/app.py:1038`, `auth_docs_portal`; `home/bphome/gate.py:61-62`).
   Only with a session is the answer 204, and only that 204 carries the token, in
   `X-Docs-Token`. The route has its own question so that the home app knows which route asks
   without reading a forwarded header (the gate never reads `X-Forwarded-*`).
3. **Where the token lives.** The home app reads init's copy in its own secrets directory,
   `/secrets/bphome/docs-portal-token`: one row of `shared-secrets`
   (`images/init/rootfs/opt/bp/etc/shared-secrets:51`), group 7005, the subpath bphome already
   mounts read-only. It reads the file through the stack's one secret reader at every question
   (`app.py:1125`), so a rotated value is picked up without a restart. A copy that cannot be read,
   or is not one header value, keeps the route closed with 503 (`app.py:367`, `header_value`).
   bphome is not given docs-portal's group or directory.
4. **Upstream only.** `copy_headers X-Docs-Token` puts the 204's value on the request Caddy
   relays to docs-portal (`Caddyfile:287`). In the stand-in run on Caddy 2.11.7, a client
   copy of a `copy_headers` field was replaced, not kept (observed, not checked in Caddy's
   source). The explicit strip in (1) does not rely on that.
   The relay drops the `Cookie` header as before.
5. **Never to a browser.** `header -X-Docs-Token` is the site's second statement
   (`Caddyfile:174`), right after the `X-Bp-*` strip: Caddy defers a header deletion to the
   response, so it covers every answer, Caddy's own, the home app's and docs-portal's. The
   token is never in the Caddyfile's text, in a compose variable, in an argv or in a log line.
6. **front still holds no secret.** No secret group, no secrets mount, no volume
   (`compose.yaml:830-832`). The token passes through Caddy's memory for each relayed request,
   as the session cookie already does; it is never at rest in front.
7. **Links under the prefix (docs-portal v0.2.7).** Caddy strips `/api/docs-portal` before the
   relay (`Caddyfile:289`), so the portal must write that prefix into its own links. Owner's
   ruling (8) of 2026-11-20: `components.lock` pinned v0.2.7 (`29ca728`, replacing v0.2.6
   `07d36d1`; v0.2.8, `17df9e8`, since 2026-11-23, keeps it), which puts `DOCS_BASE_PATH` in front of every link and of the trailing-slash
   redirect's `Location` (its `app.py:73-133`, `:179-200`, `:595-680`). The value comes from
   configuration only, read once at start, never from a request header. The launcher sets it
   to `BASE_PATH = "/api/docs-portal"`, a constant (`docs-portal-serve:50`), before the app is
   imported (`docs-portal-serve:82`). It is set over whatever the start environment holds and
   never read from it; compose and the run script do not name it.
   `tests/unit/test_docs_portal_runtime.py::test_the_launcher_hands_the_app_the_caddyfile_s_prefix_as_a_constant`
   pins the value, that it equals the route's `uri strip_prefix`, and that four hostile start
   values change nothing the app sees. `::test_the_base_path_rule_fails_on_each_mutant` holds 11
   mutants. A link a document writes itself with an absolute path still leaves the prefix
   (`SECURITY.md`, "A document's own absolute links leave the `/api/docs-portal/` prefix").

Why this design: bphome already reads its credentials through its own secrets subpath and
already holds copies made the same way (metrics-engine's API token, memory-dashboard's read
token), so the copy keeps the own-subpath rule and the compose rules without a new mount. The
fallback in the brief, a read-only secret-file mount on front, would have ended front's
no-secret rule and was not needed.

What this means for a signed-in browser: `/api/docs-portal/...` answers with no second login
and no credential of its own, and the portal's links and redirects stay under the prefix. A
client-sent `X-Docs-Token` or bearer header, the real token or a guess, never reaches the
portal: without a session the route is the gate's 302 `/login`; with one the portal checks
the front door's value only. A call to docs-portal's relay from
another stack container without the token is the portal's own 401.

Tests:
- offline: `tests/unit/test_front_door_trust.py` (the Caddyfile rule with mutants: the strip
  before the question on every docs route, `copy_headers` there and nowhere else, the header
  never in a response; the home app's answer; the compose and secret wiring);
  `tests/unit/test_front_routes.py` (the statement list); `tests/unit/test_compose_config.py`
  and `tests/unit/test_init_scripts.py` (the tables); `tests/unit/test_docs_portal_runtime.py`
  (the base path, item 7, with mutants);
- container (not run in this lane): `tests/container/test_docs_portal.py::test_docs_portal_reachable_after_home_login_without_second_login`
  (since v0.2.7 it also follows the index's link to a project and that page's link to a
  document, checks that every link starting with `/` is under `/api/docs-portal/`, and that the
  trailing-slash redirect is a 307 to a path under the prefix),
  `::test_docs_portal_rejects_forged_header_from_outside`,
  `::test_docs_portal_refuses_a_stack_container_without_the_token`.

`caddy validate` passes on the changed file with Caddy 2.11.7 built from `build/caddy`, and
the same binary, run against stand-ins for the home app and docs-portal, relayed the front
door's value only, with and without forged headers, and sent `X-Docs-Token` in no answer
(a scratch check, not a test of this repository). The container tests above are the
repository's own proof.

## F3 (2026-11-30): memory's MCP server for the terminal

The terminal's Claude Code uses memory through one path, built the way the stack already
connects services:

| Piece | What it is | Control |
|---|---|---|
| `memory-mcp` container | -node-services, uid 7501, group 7016, networks `internal` and `agent`. Its launcher (`/opt/bp/libexec/memory-mcp-serve`) listens on 127.0.0.1:5682 and, per connection, starts memory's own stdio MCP server with the connection as its stdin and stdout. | The gateway relay :8180 is its only listener; `BP_GATEWAY_ALLOW: "bphome,workspace"` (bphome for the light). memory v3.1.0 has no network MCP transport, hence the launcher. `BP_MEMORY_ACCESS` (this container only) says what a session may do: `agent`, the default, is read and store; `admin` is every grant. The launcher always hands it to memory as `BPM_ACCESS_DEFAULT`, logs which one is in force, and does not start with any other value. |
| `memory-mcp token` | Generated by init in memory-mcp's directory; shared-secrets copies it to `/secrets/workspace/memory-mcp-token` (bp's scoped token, plan Task 4.5 "memory MCP"). | Read through `/opt/bp/lib/secret` at every connection and compared in constant time; any other first line gets one fixed 401 and the connection is closed. |
| Store credentials | memory-mcp holds copies of memory's Postgres password, Qdrant's key and, since memory v3.3.0, memory's audit key (the key of the fingerprints in its audit log), handed to memory only as `*_FILE`. | Never in the terminal. memory's governance key is not copied here, so memory starts no governance bridge in this container; the proof engine's state stays memory's alone (sessions here run without it). |
| `bp-memory-mcp` | The terminal's stdio command (-workspace image, root's): reads bp's token, connects to `memory-mcp:8180`, sends the preface, pipes stdio. | The one entry of the managed `allowedMcpServers` (`serverCommand`), with `allowManagedMcpServersOnly` still true; `bp-claude-mcp` registers it at user scope as `bulletproof-memory` when the terminal starts. |

What changed in the allow-lists: memory-mcp's gateway is new (bphome, workspace); ollama-relay's
gains `memory-mcp` (memory's embeddings); the managed `allowedMcpServers` gains the one command.
memory's own gateway still lets in bphome alone, and no other memory container joins `agent`.

What it means: the agent in the terminal, which holds bp's token, can call three of memory's 81
MCP tools: `memory_recall`, `memory_store` and `memory_forget`, the ones the conductor, the
kernel and governance call. memory-mcp-serve enforces that, not Claude Code: it parses each
JSON-RPC message from the terminal, lets through only initialize, ping, tools/list, tools/call
and notifications, refuses a tools/call for any other tool and a `memory_forget` delete of more
than 5 listed ids (the count governance's destructive-action guard lets through unconfirmed),
and lists only the three tools. It has to be there, not in the managed settings: bp can read its
token and connect to `memory-mcp:8180` from a script, past Claude Code's permission checks
(security review of PR #132, 2026-11-30: one `memory_organize` prune call deleted every unpinned
long-term memory, and nothing gated it). What stays possible: `memory_recall` returns any of the
user's memories, and `memory_store` can add to them. With `supersedes` it can also retire up to
10 memories per call: they stay stored, but recall no longer returns them unless it is asked for
superseded ones. `agent` allows that inside projects, and not in `global`. Deleting needs the operator's
`BP_MEMORY_ACCESS=admin`: with `agent`, the default, memory itself refuses `memory_forget`'s
delete, and the relay adds the setting's name to that answer. With `admin` the terminal can delete
memories 5 at a time. `memory_forget` stays in the list with `agent`, because its search is a read
and still works. The terminal cannot change the setting: it is in memory-mcp's environment. The
terminal holds no store credential and not memory's governance key, and has no route to Postgres, Qdrant or memory's governance bridge. Both ends
send an empty line after 60 s of quiet, and each drops the other's, so the gateway's 300 s idle
limit does not end a session. Not reviewed here: whether
any of memory's 81 tools reads a file of its own host, which in memory-mcp would include the copies
of the two store credentials and of the audit key (a search of v1.1.29's server source found none, and v1.1.30's src/ is
byte-identical to it: the modules that
read files by path, polarity-*, are not imported by the server; v1.1.31 adds one more, the AAB
signer's key file `AAB_AGENT_KEY_FILE`, read only when that variable is set, which the stack
does not set; v3.1.0 adds two policy files, read only when `BPM_ACCESS_POLICY` or
`BPM_GUARD_POLICY` names one, which the stack does not do, the journal's anchor file
(`MEMORY_JOURNAL_ANCHOR_FILE`), the authorization broker's token file
(`AAB_PEP_TOKEN_FILE`), used only with `BPM_AUTHZ=broker`, which the stack does not set, and the
session files under `/sessions` when `compose.sessions.yaml` mounts them. The proof engine
reads its own key pair, in v1.1.31 as in v3.1.0); that needs the TRUST HEADER
GATE's separate security review. Tests:
`tests/unit/test_memory_mcp.py` and `tests/unit/test_managed_settings.py::test_mcp_servers_listed`
offline; `tests/container/test_workspace_memory_mcp.py` through the stack.

## The AAB release (2026-12-09, for v1.0.4): agent authorization

bulletproof-authz-broker (AAB) v0.5.0 (v0.1.0 at the release's start; v0.2.0 on 2026-12-10 adds
the operator console, v0.2.1 the same day makes ledger reads take the ledger's lock, and
v0.2.2 orders a reconstructed cross-node trail parents first; v0.5.0 on 2026-12-20 serves its
console read-only behind the suite's sign-in at /authz, G4) is the stack's agent authorization control plane, and
a2a-gateway (v1.2.17 at the release, v1.4.0 since G6, v1.4.1 since 2026-12-21) its policy enforcement point:

| Piece | What it is | Control |
|---|---|---|
| `authz-broker` container | -python-services, uid 7111, group 7022, network `internal` only. Its launcher (`/opt/bp/libexec/authz-broker-serve`) runs the broker on 127.0.0.1:8440 with its node key, built in memory from init's `node-seed`, and its token list (SHA-256 of each token only). | The gateway relay :8180 is its only listener; `BP_GATEWAY_ALLOW: "front,bphome,a2a-gateway"`: a2a-gateway for decisions, bphome for the light, and (since DEC-17, below) front for the read-only console route. `AAB_ADMIN_WRITES: "0"` in compose, and the launcher refuses to start with any other value and sets `0` when there is none. No outbound traffic: the launcher clears the credential backend (`VAULT_*`, `AAB_VAULT_*`), dev credentials and the SIEM forwarder (`AAB_SIEM_*`). |
| `authz-broker pep-token` | Role `pep` only. shared-secrets copies it to `/secrets/a2a-gateway/authz-broker-pep-token`. | It can ask for decisions and report outages; it cannot read the ledger, change the policy or approve anything (the broker's data/check proves the 403 on every run). |
| `authz-broker operator-token` | Roles operator, approver and auditor: one owner per stack. Copied nowhere. | Read in the broker's container by its data/check and by `authz-broker-admin` (`docker compose exec -T authz-broker /opt/bp/libexec/authz-broker-admin <aab command>`), which send it to 127.0.0.1:8440 alone. The commands that make keys or tokens, or open the ledger with a key file, are refused there. Never typed into a browser. |
| `authz-broker console-token` | Role auditor alone: the read-only token for the console behind the front door (DEC-17). Copied nowhere. | The owner prints it (`docker compose exec -T authz-broker /opt/bp/lib/secret authz-broker console-token`) and types it into `/authz/console/`, which keeps it in that tab's memory and sends it, under the suite's sign-in, to the broker alone: Caddy removes it from its question to the home app and keeps no access log. The broker refuses it on every write. |
| The node id | The node key's public did:key, written by the launcher to `public/node-id` on `authz-broker-data` at every start. | a2a-gateway mounts only that directory, read-only, and pins it as `AAB_NODE_ID`, so it verifies each decision's Ed25519 signature without holding the seed (a gateway holding the seed could forge decisions and the ledger would no longer prove who decided). |
| a2a-gateway | v1.4.1 with `AAB_URL=http://authz-broker:8180`, `AAB_NODE_ID`, `AAB_PEP_TOKEN`, `AAB_REQUIRED=1` and `AAB_WEB_CONVERTER_URL=http://markdown-for-agents:8090`, all set by `a2a-gateway-serve` over whatever the start environment held (it clears `AAB_WEB_ALLOWED_PORTS`, `AAB_WEB_MAX_BYTES`, `AAB_WEB_TIMEOUT_S` and `AAB_OUTAGE_JOURNAL`, so their defaults hold). | Every invoke, REST and MCP, blocks on `POST /v1/decide`; a deny, an escalation, an unreachable broker or a decision that fails verification refuses it (fail closed). `AAB_REQUIRED=1` refuses every invoke if `AAB_URL` were ever empty. Each page read (`POST /api/v1/web/read`, below) is decided the same way. |
| `markdown-for-agents` container (G6) | The component's own release image, `bulletproof-markdown-for-agents:1.2.1` by digest, as its user 1002:1002, read-only root, no capability, networks `web` (`internal: true`, shared with a2a-gateway alone) and `web-health` (`internal: true`, shared with bphome alone, for its light; never `web`, so the home app gains no path to a2a-gateway past its relay). Environment: the injection envelope on, no trusted host, document conversion, the browser and the classifier off; no secret, no volume, no port. | Its health check fails unless its `/health` reports the envelope on and no trusted host. Nothing routes to it from the front door, and only a2a-gateway and bphome can resolve it. It has no route out in this release, so a read of an outside page fails (502). The System light "Page converter" reads its `/health` with no credential and is green only while it reports status ok, injection detection on, the envelope on and no trusted host. On `web-health` the home app can reach the converter's whole API (`/md` too), not only `/health`; with no route out, and the converter's SSRF guard refusing private addresses, that fetches nothing, and before the converter is given a route out that reach needs narrowing (a probe-only relay or an allow list). |

Why `AAB_REQUIRED=1` is safe to ship: the stack registers no agent and nothing in it invokes
one by default (memory may once the owner allows it, below), so the gateway's answers do not change
today (an invoke of an unknown agent is refused before authorization; SECURITY.md); the setting
binds every agent added later. The starter
policy (`build/components/authz-broker.policy.yaml`, `policy_version: "bp-1"`) enrolls no agent
class, so until the owner enrolls one (`authz-broker-admin enroll`, then `reload`) every decision
is a deny.

Memory's agent-to-agent calls (plan task G5). Memory can hand a task to another agent through
a2a-gateway. This is **off by default**, and the owner switches it on with the override file
`compose.delegation.yaml` and one entry in authz-broker's policy
([install.md](install.md#memory-hands-tasks-to-other-agents-optional) has the steps). It needs
memory 3.4.0 or later (the stack has 3.6.0). **No agent can be registered in this release**: the gateway's registry is a file of its
image and lists none, and the gateway's container has no agent runtime. So with everything switched
on, a delegation still finds no agent. `tests/container/test_memory_delegation.py` drives the whole way
with an agent that exists only in that test.

While it is off:

- init makes two files in `/secrets/memory-delegation`, in every install: `agent-seed`, the seed of
  memory's Ed25519 agent key, and `a2a-gateway-api-key`, a copy of the gateway's API key. No
  long-running service mounts that directory. init, pre-init and the restore, which write all secrets,
  have its group, and a backup holds both files, as it does every other secret.
- a2a-gateway's relay refuses memory's connections. memory gets no setting, key or address for
  delegation, and its bridge answers a call of `a2a_protocol` with 400, "Unsupported tool".

While it is on:

- memory mounts that directory, read-only. `memory-serve` writes the key file from the seed at every
  start, readable by memory's user alone, on the container's `/tmp`. memory signs each task it hands on with it,
  as class `memory`. Its reads of the gateway's agent list and of a job's state carry the API key alone.
- a2a-gateway's relay admits memory. memory holds the same API key as every caller of the front door's
  keyed routes: with it memory can also read a job's result by its id and reach the page-read route
  (SECURITY.md, a2a-gateway's known limitations). The key alone starts nothing: an invoke of a
  registered agent or a page read without a signature is refused (401), and one the policy does not grant
  is refused (403). An invoke of an agent that is not registered gets 404 before its signature is looked at.
- memory's bridge takes `a2a_protocol` with two operations, `delegate` and `poll`, from a caller with
  the `admin` grant. In the stack that is whoever holds memory's governance key. Only memory's own
  container has it, and memory's relay admits only bphome, which does not have it. The terminal's Claude
  Code cannot delegate: memory-mcp gets neither the directory nor the tool.
- Every caller with that key can read every stored task's result. Task texts and results are kept in
  memory's collection `a2a_tasks`; deleting a memory does not delete them there.

The starter policy enrolls no class, and init does not edit the owner's policy, so the broker denies
memory until the owner enrolls it. `enroll-memory` adds class `memory` in `mode: enforce` with one right,
to invoke an agent through a2a-gateway (`a2a.invoke:invoke`, data up to `internal`, reach `internal`).
It refuses a key bound to another class and never changes an entry that exists.

When a file is missing or damaged:

- Missing: init makes it at the next `up` (the seed anew, the API key as a copy).
- Damaged (empty, more than one line, a known placeholder): init never replaces it. As for every other
  secret, `up` stops: init or, before it, pre-init exits 3, its log (`docker compose logs pre-init init`)
  names the file, and no service that waits for init is started. Remove the file, then run `up` again:
  `docker compose --env-file images.lock run --rm --no-deps --entrypoint rm init -f
  /secrets/memory-delegation/agent-seed` (or `/secrets/memory-delegation/a2a-gateway-api-key`). The API
  key is copied again, unchanged. A new seed is a new key: enroll the new one and drop the old one (below).
- memory itself does not stop for these two: it starts with delegation off and logs one line, `memory
  starts without delegation to other agents: ...`. That covers a restart of memory alone, without init, and
  a seed that init accepts and memory-serve does not (one cut short, for example: init checks no secret's
  length, so it keeps that seed; remove it as above).

To change memory's key later, `authz-broker-admin enroll memory --identity did:key:...` adds the new key and
leaves the old one bound. The broker's command line (0.5.0) has no command that removes a key: delete the
old one from the `identities` of class `memory` in `/data/authz-broker/policy.yaml` (volume
`authz-broker-data`), then `reload`. A container made by `docker compose run memory` holds the same secrets,
but not the service's name on the network, so a2a-gateway's relay refuses it.

Page reads (G6, a2a-gateway v1.4.0; v1.4.1 pinned since 2026-12-21): `POST /api/v1/web/read` takes the stack's API key, the
calling agent's `X-AAB-Principal` and a URL. It is not on the front door: a2a-gateway's relay
admits front and bphome (and memory with `compose.delegation.yaml`), and Caddy routes nothing to it. The route hands the URL to the broker's
web adapter (aab.pep.web), which asks for `web.read:get` with reach `web:<host>` (a deny is 403
`refused: policy`, with the decision id), refuses a URL whose host is not a public address,
fetches the page through markdown-for-agents and refuses a body that is not inside one intact,
nonced `<untrusted-web-content>` envelope (502 `refused: content`); it returns the envelope
alone (below), and its `content_sha256` is the hash of the converter's whole answer (the value
the broker's `web.read` observation records), not of the returned `content`. The starter policy's
`web.converter_url` names the same converter as the launcher's constant
(`tests/unit/test_a2a_gateway_runtime.py` keeps the two equal); it grants no agent `web.read`.
`tests/container/test_web_read.py` proves the three answers through the stack, finds each
decision id in the broker's ledger as the allow or deny it answered, and proves the two 1.4.1
fixes below.
A host grant is enforced only for a class in `mode: enforce`. A class `aab enroll` creates is in
observe mode, and the web adapter asks for no mode of its own, so that class's reads are allowed
and recorded with the decision they would have had (`would_be`); a failed identity check is still
a deny. Fixed in a2a-gateway 1.4.1: the converter's frontmatter (the page's own title and
description, each cut to 120 characters and an ellipsis, labelled `frontmatter_source:
"page-claimed"`, and `untrusted: true` when its scan annotates the page) comes before the
envelope, outside it, and 1.4.0 returned it with the content; 1.4.1 drops it, so nothing the
page chose reaches the agent outside the envelope (`flagged` still carries `untrusted: true`).
Fixed in 1.4.1: 1.4.0 sent the whole URL, query and any credentials included, to the broker as
the decision's resource, and refused a URL with credentials only after that decision was
recorded; 1.4.1 refuses a URL with credentials (or one that is not http(s), has no host, or has
a malformed or out-of-range port) before the broker is asked (403 `refused: address`, no
decision id; the converter's port allowlist is still checked after the decision), and the
broker records `scheme://host[:port]/path` with the query as `?[redacted]` and no fragment (the
path as sent). A request-bound principal proof binds that recorded form too, so it does not
tell apart two queries on one path. The container test counts no broker decision for the
refused URL and finds neither a password nor a query token in the ledger record, any file of
the broker's data, or the gateway's or the broker's log. The converter still receives the whole URL
(it fetches it, query included), but since markdown-for-agents 1.2.1 its logs never record the
query string or credentials: every line, its access line included, shows
`scheme://host[:port]/path` with the query as `?[redacted]`, and it refuses a URL with
credentials itself (400) before fetching. The same container test finds the query token of
the page it read (which the converter fetched) nowhere in the converter's log, and finds its
access line with `?[redacted]`.

### The operator console behind the front door, read-only (the owner's decision DEC-17, option (a), 2026-12-17; reworked after the G4 security review)

The operator console (`/console/` on the broker) was not routed until this decision. Option (a), chosen by the owner: a read-only console behind the front door; writes stay on the CLI. A security review of the first cut found its API reads token-only (behind `/auth/ready`, not the sign-in), the owner's all-roles operator token typed into the browser, and the broker's admin-writes switch covering two writes of eight. The rework puts every path behind the sign-in, gives the browser a read-only token, and refuses every write at the door. It needs the broker's console to take a base path and same-origin cookies (bulletproof-authz-broker, `AAB_CONSOLE_BASE_PATH` and `AAB_CONSOLE_CREDENTIALS`, after v0.4.x; see docs/components.md for the pin). What the stack does (the Caddyfile, block 6; `authz-broker-serve`; init's secrets):

| Path on the front door | Gate | What passes |
|---|---|---|
| Every path under `/authz` (`/authz/console/` and its files, `/authz/health`, `/authz/v1/...`) | `forward_auth` to the home app's `/auth/check`, the question every signed-in page asks: 302 `/setup` before setup, then 302 `/login` without a session, whatever token the request carries. Neither the `Authorization` header nor anything else of the broker's goes to that question, nor the request's query (`X-Forwarded-Uri` is removed too). | `GET` on exactly the console's files and the read paths it calls (`/health`, `/v1/whoami`, `/v1/policy`, `/v1/stats`, `/v1/spend`, `/v1/freezes`, `/v1/peps`, `/v1/tokens`, `/v1/ledger/verify`, `/v1/feed`, `/v1/replay`, `/v1/federation/quarantine`, and one segment of id under `/v1/records/`); any other `GET` is Caddy's 404 (the ledger export, the feed stream and escalations are not offered: `authz-broker-admin` refuses `export` too; the console token cannot read escalations), a query longer than 2048 bytes is 414 (past 10,000 parameters Caddy reads no `limit` at all; request headers past Caddy's own limit are its 431 before any route), and a `limit` in the query that is not a number up to 1000 is 400: the console asks for 1000 records at most, and the 16 connections below are shared. `POST` only to exactly `/v1/console/signin` and `/v1/console/signout` (the broker's signed record of who used the console), with one `Origin`, exactly the scheme the request arrived on and its own host and port, and no `Sec-Fetch-Site` but `same-origin` (400, with the reason as `detail`, which the console shows; it takes any 403 at sign-in for a machine token), and at most 8 KB (413). The broker checks the same again (bulletproof-authz-broker `cross_site_refusal`). Behind a TLS proxy the browser's `https://` Origin is refused, as the home app's own form check refuses it (`home/bphome/csrf.py`); the suite trusts no `X-Forwarded-Proto`. Open the stack's own `http://` address there instead. Every other method or write is Caddy's own 403 `{"detail": "the console behind the front door is read-only", "cli": "docker compose exec -T authz-broker /opt/bp/libexec/authz-broker-admin <aab command>"}`, so it never reaches the broker, whatever the token. A `GET` of the bare `/authz`, `/authz/` or `/authz/console` is 308 `/authz/console/`. The page, its files and `/authz/health` reach the broker without `Authorization`. The prefix is stripped; no Cookie goes to the broker; its `Set-Cookie` is dropped; every answer is `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`; at most 16 connections to the broker's relay at once, with a 5 s dial and 30 s header timeout. The broker's own CSP holds (`default-src 'self'`, `frame-ancestors 'none'`): the console opens on its own, not in the home app's frame. |

Nothing at the site's root reaches the broker any more: `/health` and `/v1/...` are the site's last question and then the home app's 404, and that last question passes no `Authorization` header on to the home app either.

How the console's calls carry the sign-in: `authz-broker-serve` sets `AAB_CONSOLE_BASE_PATH=/authz` (the console sends every call under it) and `AAB_CONSOLE_CREDENTIALS=same-origin` (its requests carry this origin's cookies, so `/auth/check` sees `bp_session`), and clears `AAB_CONSOLE_DIR`, `AAB_CONSOLE_ORIGINS`, `AAB_CONSOLE_IDLE_MINUTES` (so idle sign-out stays at the broker's 15 minutes) and `AAB_AGENTXDR_*` (no hold check calls out of the stack), whatever the start environment holds; uvicorn keeps no access log. The broker never reads a cookie: every call still needs its bearer token, which no other site can make a browser attach, so the cookie adds the sign-in as a gate and grants nothing at the broker (bulletproof-authz-broker docs/OPERATIONS.md, "Console behind a front door").

The browser's token: init mints `authz-broker console-token`, role `auditor` alone, and the launcher lists it as `console`. The owner prints it (`docker compose exec -T authz-broker /opt/bp/lib/secret authz-broker console-token`) and types it into the console, which keeps it in that tab's memory only. The broker refuses it on every write, with admin writes on or off (bulletproof-authz-broker `tests/test_console_front_door.py`). The operator token (operator, approver and auditor) is never typed into a browser: it stays in the broker's container, for `authz-broker-admin` and the service's check.

Why writes cannot be turned on through the front door: Caddy answers every write but the two console records itself; compose pins `AAB_ADMIN_WRITES: "0"` (`tests/unit/test_compose_config.py::test_authz_broker_admin_writes_are_pinned_off`) and the launcher refuses any other value and sets `0` when there is none (`tests/unit/test_authz_broker_runtime.py`); and the browser's token has no role that writes. The broker's own switch covers enroll, apply-grant and the tokens reload; freeze, unfreeze, instance release, token revoke, policy reload, approve, reject and peer discovery stay role-gated on purpose, because `aab` (so `authz-broker-admin`) makes those calls over the API (bulletproof-authz-broker docs/OPERATIONS.md, "Which writes AAB_ADMIN_WRITES covers"). The owner changes the policy with `docker compose exec -T authz-broker /opt/bp/libexec/authz-broker-admin` (`enroll`, `propose --apply`, `reload`, ...). `tests/container/test_authz_broker.py` proves the route through a running stack: `test_console_through_the_front_door_needs_the_sign_in`, `test_console_reads_through_the_front_door_need_the_sign_in_and_the_console_token` and `test_console_writes_through_the_front_door_answer_403_with_the_cli`; `test_console_is_served_inside_and_admin_writes_are_off` checks the broker itself.

memory v3.1.0's MCP server can sign its calls to an AAB-governed gateway
(`AAB_AGENT_KEY_FILE`, `AAB_AGENT_CLASS`). The stack sets neither: memory has no gateway to
call here (neither `A2A_GATEWAY_URL` nor `A2A_GATEWAY_API_KEY` is set,
`tests/unit/test_memory_in_stack.py`), so the signer stays off.
It is turned on in the release that gives the suite its first agent (the owner's ruling of
2026-12-22): until then the gateway lists no agent and the terminal is offered no tool that calls
one, so a key and a way to the gateway would serve nothing.

## What already holds

- **No client can send a header that only Caddy sets.** `request_header -X-Bp-*` is the first
  statement of the one `route` block (`Caddyfile:173`). Caddy then sets `X-Bp-Client-Ip`
  itself on every request it sends to the home app. The trust headers of bpcd's portal and the
  memory dashboard, routed since W12, are `X-Bp-*` names, so the same statement removes them.
- **`/auth/*` is not routable from outside.** `@auth path /auth/*` answers 404 in Caddy
  (`Caddyfile:195`); the home app answers `/auth/check`, `/auth/ready` and `/auth/docs-portal`
  only as Caddy's `forward_auth` sub-requests. Container test
  `tests/container/test_gate.py::test_auth_paths_not_routable`.
- **The home app's pages are behind the session gate**, which it also applies itself on the
  exact path (`gate.py:177`, `GateMiddleware`), so the gate does not rest on Caddy alone.
- **Only the front door reaches a service.** Every upstream is a container's stack-gateway
  relay on `:8180`, which lets in only the names of its `BP_GATEWAY_ALLOW`. "Accepting only from
  127.0.0.1" in the plan's option 1 reads "accepting only from `front`" since plan Revision 8.
- **The terminal's one route (M4 slice S9, 2026-11-18).** `route @terminal_ws` relays exactly
  `/terminal/ws` to `workspace:8180`, after `forward_auth ... uri /auth/check` (the session gate),
  GET only, an upgrade, and `Origin` equal to `http://` and the request's own host and port; the
  relay removes `Cookie` and `Authorization`, and the route removes `Set-Cookie` from the answer.
  No page, script or static file comes from the workspace container: `/terminal` and `/static/*`
  are the home app's. Pinned offline by
  `tests/unit/test_front_routes.py::test_no_route_relays_a_page_or_a_static_file_from_workspace`
  and `::test_no_service_is_sent_the_browser_s_cookie` (every relay to a container other than
  bphome drops `Cookie`); through the stack by `tests/container/test_terminal.py` (not run in S9).

## What does not hold, and must not be assumed

- **Superseded by W12 (above): both are routed, each behind the session gate.** As first
  written: **bpcd's portal and the memory dashboard are not routed in release one, by the owner's
  ruling (Q2, 2026-11-20), so neither has front-door trust.** bpcd's two routed paths ask
  `/auth/check` and then need bpcd's own token; its portal is not routed. The memory dashboard
  is not routed at all. Home's panels cover both; each link leads to that service's own login
  or to the home app's "Not in this frame yet" page. Routing them, and with it their trust,
  is release two.
- **The session gate does not cover every routed path.** Routed without a session: `/healthz`
  and `/static/*`, `/setup`, `/login`, `/logout`, `/approvals/decide`,
  `/codehardener/scan`, `/prd/save`, `/prd/approve`, `/design/save`, `/design/images` and
  `/design/decide` (the home app checks each post itself, and asks for the session on sign-out,
  on a decision, Task 5.2, on starting a scan, on saving or deciding on a PRD or a design, and
  on adding images to a design),
  `/healthz/front` and `/favicon.ico` (Caddy's own answers, with no upstream: 204 for the
  favicon, so a browser's request for it never meets the gate and is never sent to a form
  page; release-one blocker 0, `SECURITY.md`), and the two token-only service APIs, `/api/event-router/*` and the keyed
  `/api/a2a-gateway/` routes, which ask `/auth/ready` and rely on the service's own token or
  `X-API-Key` (by design, for machine clients; `SECURITY.md`, "Service APIs and the sign-in").
  `/api/runtime-security/*`, `/api/metrics-engine/*` and compliance's two paths ask
  `/auth/check` and then need the service's own token; `/docs/*` asks
  `/auth/docs-portal` and needs nothing more. A new service route must ask `/auth/check`, as
  runtime-security, metrics-engine and compliance do, or be routed under the final
  `forward_auth /auth/check` block. It must not be copied from the two token-only blocks if
  the home sign-in is to be what protects it, nor from the docs-portal block, which hands
  docs-portal's token to its upstream. Since the G4 security review the broker's console is
  not a token-only route: every `/authz` path, its API included, asks `/auth/check` ("The
  operator console behind the front door, read-only", above).
- **Superseded by W12 (above): `X-Bp-User` and `X-Bp-Identity` exist, on the memory and
  compliance routes only.** As first written: **No identity header exists in release one.** `/auth/check` answers 204 with no identity, and
  docs-portal's token says only "the front door sent this", not who is signed in. Memory
  v1.1.22's trusted header stays off, and compliance v0.1.0.dev12 is skipped (owner's ruling
  Q1, 2026-11-20); the first identity header comes when a portal is routed, in release two.
  The owner's ruling of 2026-11-23, "Pin dev12": the identity-header dev12 Q1 skipped was never
  cut; v0.1.0.dev12 as released (5dee791) carries only the Code Hardener fixes, and
  components.lock pins it.
- **The terminal's container is a client of the front door.** `workspace` and `front` share the
  `agent` network, so the agent in the terminal can open `front:8080` without a session and try
  the sign-in form, under a failed sign-in limit of its own address (SECURITY.md). It holds no
  session, no cookie and no secret of the home app.
