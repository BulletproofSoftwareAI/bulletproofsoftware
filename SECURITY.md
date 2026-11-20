# Security

`bulletproofsoftware` is under construction and has no release yet. This file records what the stack's sign-in and setup do not protect against, so that nobody has to find it by reading the code. The design is in [docs/design.md](docs/design.md); the test rules of Milestone 3 are in [docs/m3-test-rules.md](docs/m3-test-rules.md).

## Known limitations (Milestone 3)

Each entry says what the limit is, where it lives, why release one accepts it and what would close it. Release one serves plain HTTP on `127.0.0.1:8080` only, for one admin on one machine; several entries follow from that.

### From the early review of Milestone 3

**The Host `front` is accepted on the published listener.** (Review finding 2, not confirmed.)

- File: `images/front/rootfs/etc/caddy/Caddyfile`, the `@badhost` line.
- The limit: Caddy's list of accepted Host names is the stack's defence against DNS rebinding, because the home app's origin check only asks that `Origin` names the same host as `Host` (`home/bphome/csrf.py`). The list holds `localhost`, `127.0.0.1`, `::1` and `front`. `front` is a single-label name. If something on the local network, or a DNS search suffix, answers that name for the browser and points it at `127.0.0.1`, a page served as `http://front:8080` could read `/setup` and post it as its own origin, and so complete setup before the owner does.
- Why accepted: the browser tests and the home app's own front light reach Caddy by the name `front` on the stack's networks, and Caddy has one listener. The attack needs a name service on the user's network that answers `front`, and it only matters until setup is complete.
- What would close it: a second listener that is not published, for Host `front`, with the published listener accepting `localhost`, `127.0.0.1` and `::1` only.

**The Ollama check's refusal of stack addresses depends on a name lookup that may not answer in time.** (Review finding 5, not confirmed.)

- File: `home/bphome/ollama.py`, the stack lookups in `check`.
- The limit: the check refuses an address that belongs to a container of this stack. It learns those addresses by resolving the stack's service names, and waits at most 1 second for each. A name that has not resolved by then adds nothing to the refused set, so a literal address of a stack container can pass while Docker's resolver is slow.
- Why accepted: the check returns only a status and the names of models, and it follows no redirect. The address it asks is chosen only in the setup form, before an admin exists, or through `bphome-admin`, which needs a shell in the container; the Ollama light then asks the stored address again on every collector round.
- What would close it: refusing every address inside the container's own subnets, read from its network interfaces. The Python standard library cannot list them, so this needs a locked package or a helper.

**After a kill between the admin record and the used step, the setup code is accepted once more.** (The remainder of review finding 3.)

- File: `home/bphome/auth.py`, `Auth.finish_enrollment`.
- The limit: setup publishes the admin record and then writes the step of the code that confirmed it. If the home app is killed between the two writes, or the second write fails and the app then restarts, nothing on disk says the code was used. The next process accepts that one code at sign-in, together with the admin's password, until the code's window ends (within 60 seconds of its own 30) or a sign-in records a step. When the write fails and the app keeps running, the app itself refuses the code.
- Why accepted: it needs the admin's password and the code inside about a minute, on the machine the admin is setting up.
- What would close it: the used step inside the admin record, so that one write publishes both. That is a new record format.

### From the full review of Milestone 3

The finding numbers here are the full review's own, not the early review's above.

**Another service opened on the same host name receives the session cookie.** (Full review, finding 2; standard cookie behaviour, not confirmed in a browser. Owner to confirm.)

- File: `home/bphome/sessions.py` (`set_cookie`), `home/bphome/csrf.py` (`set_cookie`).
- The limit: a browser keeps cookies by host name, not by port. When the signed-in admin opens any other service under the dashboard's host name at another port (`http://localhost:<port>` after signing in at `localhost:8080`, or the same with `127.0.0.1`), the browser sends `bp_session` and `bp_csrf` to that service in the request's headers. `HttpOnly` hides a cookie from scripts, not from the server it is sent to, and `SameSite` does not tell ports apart. What an attacker needs: to be, or to have taken over, such a service, or to read its request log. What they gain: the value of `bp_session`, which alone signs in as the admin at `127.0.0.1:8080` until the admin signs out, the session's 12 hours end (`sessions.LIFETIME`) or the home app restarts. The password and the authenticator key are not exposed.
- Why accepted: no cookie attribute limits a cookie to one port, and release one is for one user on their own machine, who chooses what else runs there. The front door itself no longer passes the cookies to the stack's own services (the Caddyfile, `header_up -Cookie`).
- What would close it: a host name of the dashboard's own that no other local service is opened under, accepted by Caddy's Host list. A shorter session, or one that ends when idle, narrows the time and closes nothing.

**Before setup is complete, step 1 of setup tells any local client whether a private address answers.** (Full review, finding 4. Owner to confirm.)

- File: `home/bphome/app.py`, `setup_password`; `home/bphome/ollama.py`, the sentences of `check`.
- The limit: until an admin exists, any client that reaches `127.0.0.1:8080` can ask `GET /setup` for a form and post step 1 with a password that passes and an address of its choice, as often as it likes: nothing counts or slows these posts, and a refused one writes no audit line. The answer is one of the check's fixed sentences, and they differ: "refused the connection", "did not answer ... within 5 seconds", "answered HTTP n", or step 2 when the address is an Ollama. Loopback, link-local, reserved and stack addresses are refused before any connection; private addresses are allowed, because the user's Ollama is usually on one. What an attacker needs: to be a process on the machine, or a page in a browser on it only if it can also meet the form's origin check, which a page on another origin cannot. What they gain: whether a host and port on the machine's private networks accepts connections and what HTTP status it answers to `GET /api/tags`, as seen from the `bphome` container, at one address per post and up to 5 seconds each. No byte of an answer is shown. It ends when setup is complete: every post to `/setup` is then answered 303 before the form is read.
- Why accepted: a process on the machine can usually connect to the same addresses itself, the window is the time before the owner completes setup, and the sentences are what tells the owner why their own address was refused. This sits under "Setup is first come, first served" and the outbound request below.
- What would close it: counting step 1 posts as failed sign-ins are counted (`home/bphome/ratelimit.py`), or the setup token named under "first come, first served".

**Whether the Ollama check refuses every address of this stack's containers is not confirmed.** (Full review, finding 6, not confirmed by the review or since.)

- File: `home/bphome/ollama.py`, `_checked_addresses`.
- The limit: the check learns the stack's addresses by resolving each compose service name and the container's own host name (`socket.gethostname()`). `bphome` is on three networks (`edge`, `internal`, `work`) and `front` on two, so each has an address on each. If Docker's resolver, or the container's `/etc/hosts`, gives fewer addresses for a name than the container has, an address of `bphome` or `front` on another network is not in the refused set and a literal address of that kind passes the check. This is separate from the lookup that does not answer in time, above. What an attacker needs: to choose the address the check asks, which is the setup form before an admin exists or `bphome-admin` afterwards. What they gain, as far as the review found: nothing. The listeners that could be reached that way are Caddy, which answers 421 to the Host the check sends, and a gateway relay, whose allow list refuses `bphome`; and the check shows only a status and the names of models.
- What would settle it: in a running stack, compare for `bphome` and `front` the addresses that `docker inspect` lists under each network with what `socket.getaddrinfo` returns inside the `bphome` container for that service's name and for `socket.gethostname()`. The sets are equal, or the difference is the gap.
- What would close it: the same as for the lookup above, refusing every address inside the container's own subnets, read from its network interfaces (for example `/proc/net/fib_trie`). The code is unchanged until the measurement is made.

### From the audit of the sign-in code

**A reset is not atomic with a sign-in that is in flight.** (The remainder of the audit's one finding; the finding itself is fixed.)

- File: `home/bphome/totp.py`, `commit`; `home/bphome/app.py`, `POST /login`; `home/bphome/admin.py`, `reset`.
- The limit: a sign-in is accepted for the admin record it verified and only while that record is the current one: the record is read again under the lock that writes the used step, and once more before the session is issued. `bphome-admin reset` is another process, and no lock of the app holds it back. When it removes the record after that locked read, for an attempt with the removed admin's right password and code, the removed admin's step can be written to `totp-last-step` after the reset removed that file. No session comes of it: the route's own look finds no admin, or another one, and the attempt is then a failed sign-in in every respect: the one answer, the line `login-failed reason=credentials` and one counted failure. `login-ok` is written, and the address's failed count cleared, only where the session is issued, straight after that look. What is left for the audit log is a reset that lands between that look and the line: it is then `login-ok` for a session of the removed admin, which opens nothing, because every request compares a session's admin with the current record. The step that was left is replaced by the next setup's own step. Only if that write fails as well (`StepNotRecorded`, above) does it stay, and then the new admin's codes up to that step are refused, which ends within about a minute.
- Why accepted: it needs the removed admin's password and code at the moment the owner resets, and gives no session that opens anything.
- What would close it: a lock both processes take (a lock file in the data directory held by the reset and by the step's write), or the admin id inside the step file, which is a new file format.

### From the merge of Milestone 2 and Milestone 3

**A second container reaches the network outside the stack: the Ollama relay.** (Decision made autonomously on 2026-11-18, pending the owner's review. Owner to confirm.)

- File: `images/python-services/rootfs/opt/bp/libexec/ollama-relay`; `compose.yaml`, the `ollama-relay` block; `docs/design.md`, "The Ollama relay after Milestone 3".
- The limit: memory and memory-dashboard reach the user's Ollama only through `ollama-relay`, which Milestone 2 ran inside `-front`. Milestone 3 made `-front` Caddy alone, so the relay now has a container of its own on `edge`, beside `bphome`, which is on `edge` for its own Ollama check (its entry under "Accepted for release one"). The relay forwards to exactly one address, `BP_OLLAMA_URL` (empty and off by default), refuses stack names, loopback, link-local and multicast addresses and any address a stack name resolves to, forwards six Ollama API routes with `Content-Type` and `Accept` only, and serves only loopback peers: its gateway, which lets in `memory`, `memory-dashboard` and `bphome` (the light). `bphome` can reach Ollama through it, as it already can directly. The relay's address and the address the setup page stores are two settings: the Ollama light, and the memory light that follows it, check the setup page's address, not the relay's.
- Why accepted: the relay held these limits inside `-front`; its own container holds them with no secret, no volume and its own uid, so a fault in it reaches less than it did. Moving it into `-bphome` would have meant a second listener there, or letting memory reach the home app's gateway (the design note says why both were refused).
- What would close it: one Ollama setting, read by one outbound container: the relay forwarding to the address setup stores, and the home app's check going through it, so that `bphome` leaves `edge`.

### From the Low findings the reviews left open

Two findings were looked at again and left as they are, each for the reason given.

**A setup that loses to another process has already replaced `ollama.json`.**

- File: `home/bphome/app.py`, `setup_code`; `home/bphome/setupform.py`, `write_ollama`.
- The limit: step 2 of setup writes `ollama.json` and then publishes the admin record, whose link is what completes setup. Inside the one process the app runs as, a setup that loses a race never reaches that write: the state is looked at again under the step's lock, nothing is awaited from there to the link, and the winner drops every other setup in progress (`tests/unit/test_bphome_setup.py::test_the_browser_that_loses_the_race_leaves_the_winner_s_ollama_address`). Only a record that something outside the process publishes between that look and the link, two statements apart, makes the link refuse (`AlreadySetUp`) after `ollama.json` was written. The stored Ollama address is then the losing setup's, and the admin is the other one's. What an attacker needs: to write `admin.json` into the data volume at that moment, which already makes them the admin. What they gain beyond that: nothing; the address passed the same check, and the owner sets it again with `bphome-admin ollama-url`.
- Why accepted: the order is the specification's (Milestone 3, 2.5: "write `ollama.json`, then `finish_enrollment` (the `link` is the commit)"), and it is what makes a setup killed at any point start again cleanly: before the link nothing on disk names an admin, and an admin that exists has a stored address. Writing the address after the record would leave an admin without one when the app is killed in between. Putting the old file back when the link refuses is not sound either: the losing setup cannot tell whether the file it read before its own write was the winner's.
- What would close it: the address inside the admin record, so that one link publishes both. That is a new record format.

**Any `GET` of a form page replaces the `bp_csrf` cookie.**

- File: `home/bphome/app.py`, `form_page`; `home/bphome/csrf.py`.
- The limit: every answer that serves step 1 of setup or the sign-in form sets a new `bp_csrf` cookie, and the form's token is bound to it. A cookie belongs to a host name, not to a port, and `SameSite` does not tell ports apart. So a page on another local port that the owner has open can ask `/setup` or `/login` in the background (an image is enough): the browser stores the new cookie, and the form the owner is filling in on the dashboard is then answered 403 "This form expired. Reload the page and try again." once, and what they typed is gone. A setup between its two steps is not touched by this (a `GET` that meets one sets no cookie), and nobody is signed in or out by it.
- Why accepted: the fix that suggests itself is to keep a `bp_csrf` cookie the request already brought and mint one only when none arrives, and that is weaker. The cookie is 32 random bytes with no signature, so "one that verifies" can only mean "one of the right shape", and a signature would not help: anyone can ask the dashboard for a form and gets a real cookie with its token. Another local port can also set a cookie for the host name: its server answers with `Set-Cookie` for the same name and path, with an expiry of its own choosing. A kept cookie would let that port choose, once and for as long as its cookie lives, the value that every later form of the owner, and the owner's setup in progress, is bound to, and it would hold the matching token. Its server could then post "Start again" or five wrong codes for the owner's setup at any later time. Today it can do that only while the owner's browser is talking to it, because it has to read the cookie of the moment (a cookie is sent to every port, as the entry on the session cookie says), and each new form takes the binding back. The origin check stops a browser's cross-origin post either way; the token is the second check, and a new cookie with each form keeps what it is bound to the server's own choice. This is standard cookie behaviour and was not measured in a browser.
- What would narrow it: not setting a cookie on an answer the browser marks as no page (`Sec-Fetch-Dest` other than `document`), which accepts nothing the request brought. A page on another port can still navigate itself or a window to the form, so this would stop the silent case only. What would close it: a host name of the dashboard's own that no other local service is opened under, as for the session cookie above.

### From the first Codex audit of main (2026-11-19)

**Service APIs and the sign-in.** (Codex audit run 1 of main, HIGH; owner's ruling of 2026-11-19, "Sign-in on 4, keep 2".)

- File: `images/front/rootfs/etc/caddy/Caddyfile`, the six service routes; `docs/trust.md`, "The session gate does not cover every routed path"; `images/python-services/rootfs/opt/bp/libexec/metrics-engine-serve`.
- The limit: two service APIs are token-only by design, for machine clients: `/api/event-router/*` (event-router's token) and the keyed `/api/a2a-gateway/` routes (`X-API-Key`). Caddy asks the home app only whether setup is complete (`/auth/ready`), not for a session. So event-router's `/health` still gives its version and counters to any local caller with no token and no session; a2a-gateway's own `/health` and agent card are not routed (404 after the sign-in gate), and its keyed routes answer only a request that carries a key. event-router's `/metrics` and `/static/*`, which need no token, are closed at the front door: Caddy answers them 404 itself, in any spelling its path matcher takes for them, before the relay. The four other service APIs, `/api/runtime-security/*`, `/api/metrics-engine/*`, `/api/docs-portal/*` and compliance's `/api/compliance/readyz` and `/api/compliance/v1/summary`, ask the home app first: after setup a request without the admin's session is sent to `/login`, and with one it still needs the service's own token (their health and readiness answers, which need no token, so need the session). docs-portal is the exception since Task 3.4 (`docs/trust.md`): its route asks `/auth/docs-portal`, the same decision, and the front door supplies the portal's token for a signed-in session. Caddy removes any `Authorization` and `X-Docs-Token` the client sent before it asks, copies the home app's value onto the relayed request only, and removes `X-Docs-Token` from every response; `front` still holds no secret (the home app reads its own copy of the token). Every relay to a service drops the `Cookie` header. metrics-engine's backfill route, `POST /api/backfill/costs`, is exempt from its bearer token in the component (`app/api_auth.py:23` at the pinned commit `a29de4d`) and has its own HMAC check instead; it is shut here only because the launcher never passes `METRICS_BACKFILL_HMAC_SECRET` (`metrics-engine-serve:63`, `NEVER_PASSED`), so the route answers 503 "backfill endpoint disabled" (`app/main.py:384`). Behind the front door it is now behind the session as well.
- Why accepted: event-router and a2a-gateway are called by programs that hold a token or key and no browser session (`docs/trust.md`); the front door is published on `127.0.0.1` only; and each relay lets in only the containers its `BP_GATEWAY_ALLOW` names.
- What would close it: a token on event-router's `/health` and `/metrics` in the component (the upstream item in `docs/base-images.md`), and, in the metrics-engine repository, the backfill route under the bearer token as well as its HMAC check, so that a launcher change cannot open it. Neither is changed here.

**a2a-gateway v1.2.15 known limitations.** (Owner's ruling relayed by the coordinator on 2026-11-19: these ship in release one as known limitations, with a v1.2.16 patch after release one.)

- File: bulletproof-a2a-gateway at the pinned commit `d61014a` (tag `v1.2.15`, `components.lock`), `src/main.py`.
- The limit: three behaviours of the component, read at that commit:
  - `GET /api/v1/jobs/{job_id}` (`src/main.py:428-454`) checks only that the API key is valid (`Depends(require_api_key)`), not that the job belongs to the caller: any holder of a key who knows a job id reads that job's result.
  - The invoke rate limit is keyed on `caller_id` from the request body (`src/main.py:361-362`, `rate_limiter.check(request.caller_id)`), so a caller that changes `caller_id` on each request is not limited.
  - `_jobs` (`src/main.py:84`) is an in-memory dict with no cap and no eviction: every invocation adds a record (`src/main.py:399`) and nothing removes one, so memory grows until the process restarts.
- Why accepted: the gateway listens on `127.0.0.1:8100` inside its own container, reached only through its relay on `:8180`, which lets in only `front` and `bphome` (`compose.yaml`, `BP_GATEWAY_ALLOW`); the front door is published on `127.0.0.1` only and relays the keyed routes only with an `X-API-Key` header; and there is one API key, generated by `init` (`API_KEYS` holds that one value, `a2a-gateway-serve`), so every caller is the same principal. No agent is registered in this release, so an invocation is refused (404) before a job is created.
- What would close it: a2a-gateway v1.2.16: a job bound to the key that created it, the rate limit keyed on the key rather than the body, and a bounded job table with eviction.

### From the review of Task 3.4 (pull request 62, 2026-11-20)

**docs-portal's token and Caddy's debug log.** (Review 1, Low 2.)

- File: `images/front/rootfs/etc/caddy/Caddyfile`, the docs-portal route; `docs/trust.md`, "docs-portal: how the front door supplies the token".
- The limit: Caddy redacts `Authorization`, `Cookie`, `Proxy-Authorization` and `Set-Cookie` in its logs, but not `X-Docs-Token`. At debug level, `reverse_proxy` and `forward_auth` log the headers of each request and response they relay, so they would write docs-portal's token to front's log twice per request.
- Why accepted: the shipped Caddyfile has no `debug` and no `log` directive (`tests/unit/test_front_routes.py` pins "no log"), so no access log is written. Caddy's default logger still writes an `http.log.error` entry for a 5xx answer (for example a 502 while docs-portal is down), and that entry carries the request's headers. The PR 62 security review believes it is a copy of the request taken before the handlers run, which would hold only the client's own headers and never the injected token. That is not confirmed in Caddy's source, and no container test checks it yet.
- What would close it: never turn on Caddy's debug logging in a running stack. Whoever adds a `log` or `debug` option must also redact `X-Docs-Token` in it and change the "no log" test with it. A container check that stops docs-portal, sends a signed-in request, and asserts the token is not in `front`'s log would settle the 5xx case (PR 62 security review, Low 3).

**One stderr line per failed `/auth/docs-portal` answer.** (Review 1, Low 3.)

- File: `home/bphome/app.py`, `auth_docs_portal`.
- The limit: while bphome's copy of the token is unreadable or malformed, each request a signed-in session sends to `/api/docs-portal/*` prints one stderr line. Nothing limits how often.
- Why accepted: only a request with the admin's session reaches that line, the line holds no secret and no path, and the condition is a broken install, which the docs-portal light already shows.
- What would close it: print the line once per change of state.

**Two source-text checks in the trust tests.** (Review 1, Low 4.)

- File: `tests/unit/test_front_door_trust.py`, the check that `serve()` passes the token reader and the check that no `print` formats the token.
- The limit: both read source text, so a change of formatting or a variable name breaks them, and a leak written as `print(token)` gets past the regex.
- Why accepted: the behaviour tests next to them carry the weight. They check the 204, the 503s and that no page or header carries the value.
- What would close it: a behaviour test that captures bphome's stderr after a 204 and after a 503 and asserts the example value is in neither.

**The response strip of `X-Docs-Token` is pinned by text only.** (PR 62 security review, Low 2.)

- File: `images/front/rootfs/etc/caddy/Caddyfile` (`header -X-Docs-Token`, the site's second statement); `tests/unit/test_front_door_trust.py`; `tests/container/test_docs_portal.py`.
- The limit: in the running stack nothing puts `X-Docs-Token` on a response a client sees. bphome sends it only on the forward_auth 204, and docs-portal never sends it. So the container tests' `no_docs_header` checks would still pass without the strip, and only the offline text mutants pin the line.
- Why accepted: the line is a site-wide deletion, and the text mutants catch it being removed, moved or narrowed. The lane's run of the pinned Caddy 2.11.7 against a stand-in portal that echoes the header (outside the repository) showed Caddy dropping it.
- What would close it: a repository test that runs the pinned Caddy against a stand-in upstream answering with `X-Docs-Token`.

**`serve()`'s token reader is pinned by a source match.** (PR 62 security review, Low 5; the same class as review 1's Low 4 above.)

- File: `tests/unit/test_front_door_trust.py`; `home/bphome/app.py` (`serve()`).
- The limit: the test builds its own reader rather than calling the one `serve()` passes, so `serve()`'s wiring is pinned only by a string match. The reader's refusal of a group-writable file or a symlink is asserted by the secret reader's own tests, not here.
- Why accepted: the reader is the stack's one secret reader (`home/bphome/secretfile.py`), used the same way for bphome's other copies.
- What would close it: call `serve()` with a patched `uvicorn.run`, take the `create_app` arguments it passes, and assert that its reader refuses 0460 and a symlink.

**The forged-header test's spellings of header names.** (PR 62 review 2, Lows 1 and 2.)

- File: `tests/container/test_docs_portal.py::test_docs_portal_rejects_forged_header_from_outside`.
- The limit: the cases with lower-case and upper-case header names go through `fetch`, which uses urllib. urllib stores each name as `Name.capitalize()`, so they reach the wire as `X-docs-token` and `Authorization`, not as written. The test also sends no duplicate or folded `X-Docs-Token` or `Authorization` line: the harness's header dict cannot carry duplicates.
- Why accepted: Go puts every header name in one standard spelling, and Caddy's `request_header -` deletes every copy of a name. The lane's run of the pinned Caddy 2.11.7 sent lower-case, upper-case and duplicate names with `http.client`. With a session the portal saw only the front door's value; without one the request never reached it.
- What would close it: send those cases with `stack.raw(..., session=True)`, which uses http.client and sends names as written, and build one request by hand that carries a duplicate `X-Docs-Token` and a duplicate `Authorization`.

**A document's own absolute links leave the `/api/docs-portal/` prefix.** (The remainder of PR 62 review 2, Low 4; not a security finding. The finding itself is fixed: docs-portal v0.2.6 wrote every link as an absolute path, `/` and `/p/...`, so each one left the prefix and landed on the home app's 404. `components.lock` now pins v0.2.7 (`29ca728`), whose links and trailing-slash redirect carry `DOCS_BASE_PATH`, and the launcher sets it to `/api/docs-portal`, owner's ruling (8) of 2026-11-20.)

- File: `images/python-services/rootfs/opt/bp/libexec/docs-portal-serve` (`BASE_PATH`); bulletproof-docs-portal v0.2.7 `app.py:73-133` (the base path, from configuration only, never from a request) and `app.py:421-432` (`_safe_url`, which keeps a document's relative and absolute-path links as written).
- The limit: the base path goes in front of every URL the portal writes: the header link, the crumbs, the project list, the document links, the PDF, raw and ZIP buttons and the redirect's `Location` (`tests/container/test_docs_portal.py::test_docs_portal_reachable_after_home_login_without_second_login` follows them). A link inside a document is the document's own. One written with an absolute path, such as `[x](/p/other)` in Markdown, is rendered as written, so it leaves the prefix and opens the home app's page of that path, or its 404. A relative link (`other.md`) stays under the prefix.
- Why accepted: the path is the document author's choice and stays on this site with the same session. It carries no token. It is not limited to a click: the same sanitiser keeps an absolute-path `src`, and the page policy allows `img-src 'self'`, so a document under /work can make a signed-in browser send a GET with its session to any path of the front door when the page is opened (PR 67 review 1, Low 1; v0.2.6 behaved the same). Such a request is a GET. The home app takes a form only as a POST behind its CSRF check. docs-portal's own route is the exception to "each service needs its own token": the front door adds the portal's token to every signed-in request there (`docs/trust.md`), so a document can make the browser fetch another portal page, but that route answers only GET and HEAD (405 otherwise) and the portal changes no state. runtime-security and metrics-engine still need their own token on every path but their health; that rests on the Caddyfile's comments about those components, not on a check in this repository (PR 67 review 2, Lows 1 and 2). The portal refuses scheme-relative (`//host`) links, and every scheme but http, https and mailto.
- What would close it: docs-portal writing a document's absolute-path links under the base path as well. That is a change for its repository.

### Accepted for release one

**Cookies carry no `Secure` attribute.**

- File: `home/bphome/sessions.py` (`COOKIE_SECURE`), `home/bphome/csrf.py`.
- The limit: `bp_session` and `bp_csrf` are `HttpOnly; SameSite=Strict; Path=/` without `Secure`.
- Why accepted: release one serves plain HTTP on `127.0.0.1` only, and `Secure` is for cookies that travel over HTTPS. Remote access over TLS is out of the release.
- What would close it: HTTPS at the front door. `COOKIE_SECURE` is a constant in code, never a setting, and whoever adds TLS changes it and its test together.

**Every client on the host shares one failed sign-in limit.**

- File: `home/bphome/ratelimit.py`.
- The limit: five failed sign-ins in 15 minutes lock the client's address. Docker presents every client of the published port from one address, so the limit is one per install: any local process can lock the admin out for up to 15 minutes by failing five times.
- Why accepted: the count cannot be told apart by client behind the published port, and a shared limit still bounds guessing. The lock ends by itself when the oldest of the five failures is 15 minutes old.
- What would close it: a front door that sees the real peer address (host networking, or a listener outside Docker).

**Sessions end when the home app restarts.**

- File: `home/bphome/sessions.py`.
- The limit: the session table is in memory only. A restart of the `bphome` container, or of the app inside it, signs everyone out.
- Why accepted: it is chosen: there is no file of live sessions to steal, and a signed cookie alone opens nothing.
- What would close it: nothing is planned; a stored table would trade this for a file of live credentials.

**Setup is first come, first served for a process on the same machine.** (Owner to confirm.)

- File: `home/bphome/app.py`, the `/setup` routes.
- The limit: until an admin exists, whoever reaches `127.0.0.1:8080` first and completes the form becomes the admin. Any process or user on the same machine can do that before the owner does. The owner would notice (their own setup is sent to `/login`, and the password they chose does not sign in), and `bphome-admin reset` reopens setup.
- Why accepted: release one is for one user on their own machine, and the port is published on loopback only.
- What would close it: a setup token that `init` generates and the owner reads from the container, asked for by the form.

**The home app makes one kind of outbound request: to the configured Ollama address.** (Owner to confirm.)

- File: `home/bphome/ollama.py`; `home/bphome/health.py`, `ollama_source`; `home/bphome/collector.py`, `INTERVAL_S`; `compose.yaml`, `bphome` on the `edge` network.
- The limit: to check the Ollama address, the `bphome` container is on `edge`, the stack's only network with a way out, and sends one `GET <address>/api/tags` on three occasions: when step 1 of setup is posted, for the address typed there; when `bphome-admin ollama-url` runs, for the address it is given; and, since the Ollama light (Task 3.5), on every collector round for the address that is stored, about every 10 seconds (`INTERVAL_S`) for as long as the container runs. The stored address is written only by step 2 of setup, with a right code, and by `bphome-admin ollama-url`; without one the light sends nothing. Each time it is the same check: it refuses reserved and stack addresses, follows no redirect and reads at most 1 MiB in 5 seconds. Nothing else in the home app opens an outbound connection, but the network would allow it.
- Why accepted: setup must refuse an Ollama that does not answer, the light must say when the Ollama the stack depends on stops answering, and the check has to run from inside the stack to see what the stack will see.
- What would close it: an egress rule that lets `bphome` reach only the configured address, or a separate checker container that alone is on `edge`.
