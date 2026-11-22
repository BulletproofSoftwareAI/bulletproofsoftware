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

**A navigation to a form page replaces the `bp_csrf` cookie.** (Narrowed for release one, blocker 0: before it, any `GET` did, an image included.)

- File: `home/bphome/app.py`, `form_page`; `home/bphome/csrf.py`.
- The limit: every answer that serves step 1 of setup or the sign-in form sets a new `bp_csrf` cookie, and the form's token is bound to it. Since blocker 0 that answer goes only to a document: a fetch the browser marks as no page (`Sec-Fetch-Dest` other than `document`) is answered 204 with no cookie (the entry below), so an image no longer does it. A cookie belongs to a host name, not to a port, and `SameSite` does not tell ports apart. So a page on another local port that the owner has open can still navigate a window to `/setup` or `/login` (a link, or a window it opens): the browser stores the new cookie, and the form the owner is filling in on the dashboard is then answered 403 "This form expired. Reload the page and try again." once, and what they typed is gone. A setup between its two steps is not touched by this (a `GET` that meets one sets no cookie, also when a stale `bp_csrf` sits beside the one the setup is kept under: the home app looks for the setup under each value the request brings, up to 8 values), and nobody is signed in or out by it.
- Why accepted: the fix that suggests itself is to keep a `bp_csrf` cookie the request already brought and mint one only when none arrives, and that is weaker. The cookie is 32 random bytes with no signature, so "one that verifies" can only mean "one of the right shape", and a signature would not help: anyone can ask the dashboard for a form and gets a real cookie with its token. Another local port can also set a cookie for the host name: its server answers with `Set-Cookie` for the same name and path, with an expiry of its own choosing. A kept cookie would let that port choose, once and for as long as its cookie lives, the value that every later form of the owner, and the owner's setup in progress, is bound to, and it would hold the matching token. Its server could then post "Start again" or five wrong codes for the owner's setup at any later time. Today it can do that only while the owner's browser is talking to it, because it has to read the cookie of the moment (a cookie is sent to every port, as the entry on the session cookie says), and each new form takes the binding back. The origin check stops a browser's cross-origin post either way; the token is the second check, and a new cookie with each form keeps what it is bound to the server's own choice. This is standard cookie behaviour and was not measured in a browser.
- What narrowed it: no cookie on an answer the browser marks as no page (`Sec-Fetch-Dest` other than `document`), which accepts nothing the request brought; done for release one (blocker 0, below). What would close it: a host name of the dashboard's own that no other local service is opened under, as for the session cookie above.

**Fixed for release one (blocker 0): the setup form "expired" in Chrome.** (Lane 1's packet capture and dup-cookie probe, 2026-11-20.)

- Files: `images/front/rootfs/etc/caddy/Caddyfile` (`@favicon`); `home/bphome/app.py` (`form_page`, `read_cookie_form`, `setup`); `home/bphome/csrf.py` (`is_document`, `cookie_values`, `candidates`, `match_cookie`, `expire_cookie`); `home/bphome/gate.py` (`cookie_values`, the one cookie parser).
- What it was: two causes, each enough to refuse a fresh install's setup post as "This form expired". (1) After `GET /setup` Chrome asked for `/favicon.ico`; the gate's last question answered 302 `/setup`, Chrome followed it as an image (`Sec-Fetch-Dest: image`), and that answer's new `bp_csrf` cookie replaced the one whose token the form on screen carried. Any sub-resource the gate redirects (an `apple-touch-icon`, say) and `/login` did the same. (2) A request that carried `bp_csrf` twice was refused whatever it carried (`gate.cookie` gives None for a name sent twice), so a stale cookie the browser keeps under another `Path` or host attribute blocked every setup post, and reloading did not help.
- The fix: Caddy answers `/favicon.ico` itself, 204 to `GET` and `HEAD` and 405 to anything else, with no upstream and no cookie, before any question. The home app serves a form page, with its new cookie, only to a request that sends no `Sec-Fetch-Dest` or sends it once as `document`; any other fetch is 204 with `Cache-Control: no-store` and no `Set-Cookie`. A form post that carries `bp_csrf` more than once is accepted only when exactly one of its distinct values validates the submitted token, and that value is the one the request is bound to (step 2 of setup finds its setup under it). None, or more than one, is refused as before, and so is a post with more than 8 distinct values (review 1, Low 3). `GET /setup` between the steps looks for the setup under each distinct value: with exactly one holding it, the answer is the one for a single cookie (the browser's own navigation drops it, anything else gets the "still open" page and no cookie); with more than one, a navigation drops them all and anything else is 204 with no cookie. A document `GET` of a form page that sets a new cookie and brings `bp_csrf` more than once also expires `bp_csrf` at `Path=/setup` and `Path=/login` before the new `Path=/` cookie (Marc's wording of 2026-11-20, "GET /setup expires stale bp_csrf cookies"); a stale cookie under another `Domain`, or one set with `Secure`, cannot be expired by name from a plain-HTTP answer, which is why the one right value is accepted beside it. `gate.cookie` keeps its behaviour, now built on `gate.cookie_values`, the one parser both read through, so `bp_session` sent twice is still no session.
- Accepted: a fetch of a form or error page that is not a document (`Sec-Fetch-Dest` other than `document`), the 401 and 429 sign-in pages and setup's 400 and 503 pages included, gets an empty 204, which a scripted client may read as success; this is accepted because a browser's own form submission is a document, no script of this app fetches these paths, and whatever the route records (an audit line, the failed sign-in count) is written before the answer is chosen (review 1, Low 2).
- Why accepting one of duplicate cookies is safe: a value validates only a token the server issued for that value (HMAC-SHA256 under the session key, which no other site can compute), so an extra cookie, planted or stale, gives the request nothing that the one right cookie would not; the origin check (`Origin`, or `Sec-Fetch-Site: same-origin`) still runs first and is not rescued by any cookie; every value is compared with `hmac.compare_digest`, with no early return. The value a post is bound to is still one the server minted for the page the owner submitted, never one the request chose. Pinned offline by `tests/unit/test_bphome_setup.py` (the blocker 0 tests) and `tests/unit/test_front_routes.py::test_caddy_answers_the_favicon_itself`; through the stack by `tests/container/test_setup.py::test_sub_resources_do_not_void_the_setup_form` and `::test_a_stale_csrf_cookie_does_not_block_setup` (not yet run on a stack when written).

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

**Three services run with pins the stack overrides, not their own releases' (Task 2.0).** Owner's ruling 2026-11-20: "Ship with overrides, recorded (Recommended)".

- File: `build/components/event-router.overrides`, `build/components/metrics-engine.overrides`, `build/components/runtime-security.overrides` (each override's line gives its reason); `build/check_component_pins.py`; `components.lock`.
- The limit: the stack installs these components at their locked tags with pins of its own instead of the pins in their `requirements.txt`:
  - event-router (v1.1.3) and metrics-engine (v1.3.0): pydantic 2.10.4 -> 2.14.1, pyyaml 6.0.2 -> 6.0.3;
  - runtime-security (v2.0.9): the same two, plus numpy 2.2.1 -> 2.5.4, and qdrant-client dropped (the app never imports it, and its closure brings in setuptools, which the `-python-services` image refuses).
  So what runs is not exactly what each component's own release was tested with. Task 2.0 asked for component releases carrying these pins; they are not made for release one (docs/plan.md, Task 2.0, deferred-with-record).
- Why accepted: the old pins have no CPython 3.14 wheels, and every image runs Python 3.14. Each new pin is the same API on 3.14 (metrics-engine's suite, run with exactly its two pins on Python 3.14: 224 passed, 5 skipped, as its overrides file records), and `check_component_pins.py` fails the build if a component's pin moves or an override goes stale.
- What would close it: three upstream PRs after release one, one per component, that move its pins to these; the owner merges and tags them; then a `components.lock` bump to those tags, which `check_component_pins.py` forces to be reviewed (each override line goes once the component's own pin matches the stack).

### From the review of the governance approvals (Task 5.2)

Two review rounds (fresh Claude stage of `review-any.sh`, 2026-11-18): round 1 found one Medium and seven Low, all fixed; round 2 found no High, one Medium and five Low. The round-2 Medium and two Lows were fixed after the round, with tests (marked "fixed"); the others are accepted here.

**Fixed after round 2: a deeply nested request file took the overview down.**

- File: `home/bphome/approvals.py`, `_parse`.
- The limit was: a request file nested deeply enough makes `json.loads` raise `RecursionError`, which escaped every listing, so `/`, `/approvals` and `/approvals/events` would answer 500 while the file was there. Measured 2026-11-18: Python 3.11 raises it for 64 KiB of `[`; Python 3.14, the image's, raises `JSONDecodeError` for that and `RecursionError` only for about 300,000 levels, beyond the 64 KiB cap, so the shipped build was not reachable. The error is now caught and the file skipped like any unreadable request (`test_deeply_nested_request_is_skipped_not_raised` injects the error).

**A decision is not replaced only because the app checks first.**

- File: `home/bphome/approvals.py`, `decide` (`os.rename`).
- The limit: the rename would replace an existing decision; "never replaced" rests on the existence check under an in-process lock, with one uvicorn worker.
- Why accepted: the home app runs one worker and is the decisions directory's only writer.
- What would close it: publishing with `os.link` (fails if the decision exists) and unlinking the temporary name.

**The audit log can show a decision that was not made.**

- File: `home/bphome/app.py` (`decide`), `home/bphome/approvals.py`.
- The limit: the decision's line is written before the decision is published. If bphome is killed between the two, or the rename fails and the `approval-not-saved` line cannot be written either, `audit.log` holds `approval-approve` or `approval-deny` for a decision that does not exist. (The accepted stdout case, a line that reached the container's log while the file append failed, is the same kind.)
- Why accepted: it fails safe: with no decision file the hook denies when the request expires. The opposite order would let a decision take effect with no line at all.
- What would close it: a second line after publishing ("published"), so that a decision line without it reads as not made.

**Each open approvals page polls the requests directory.**

- File: `home/bphome/approvals.py` (`pending`), `home/bphome/app.py` (`approval_events`).
- The limit: every open event stream lists the requests every 2 s, reading up to 4 MiB (`MAX_LISTING_BYTES`) and parsing up to 50 files; there is no cap on the number of open streams.
- Why accepted: each listing is bounded and the home app is for one admin; this is load, not a hang.
- What would close it: one shared poller, or a listing cached by the directory's change time.

**Fixed after round 2: the real audit failure path had no test; the README said more than this build does.**

- Files: `tests/unit/test_bphome_approvals.py` (`test_audit_store_failure_leaves_no_decision_and_answers_503`), `README.md`.
- The README now says the list needs the workspace's side (its requests volume mounted in `bphome`, and the approver config), which another task adds.

## Known limitations (release pipeline, Milestone 9)

From the second and last independent review of `build/release.sh` (pull request 46, 2026-11-18). Seven of its nine findings were fixed in the follow-up pull request (branch `task/9-release-followups`): `.` and `..` in the patterns and key paths, `.gitleaksignore` at a scan root, the release lookup (now a listing of every release, drafts included, that stops on any error), the work folder's owner and mode, the assertion that could not fail, the owner's steps after the script, and the attestation manifests (the images are built with `--provenance=false --sbom=false`). The other two were fixed in part and remain below; nothing has been published with this script, and each must be accepted by the owner before the first release.

- **Some short placeholder forms still pass the placeholder scan, by choice** (`build/release.sh`, the short-placeholder rules). Caught now: a password in a URL, a `.pgpass` line, `requirepass`, `Bearer` and `Basic` values, `--password VALUE`, and an indented value on its own line. Still passing: a short placeholder (`admin`, `password`, `memory`, `changeme`) as the value of a key that does not look like a secret (`x = changeme`, `user: admin`), inside a list, as a positional argument, or after a keyword not named; the full list is decision 6 of `docs/release.md`. Why: the rules that would catch those (any value after `=` or `:`, any quoted word) also match this repo's own home app (`type="password"`, `ACCOUNT = "admin"`), so no release could pass. The long placeholders are caught anywhere.
- **A second build of the same version during the push can still push an unchecked image.** Each tag is checked again right before its push, but not atomically with it, because `docker push` takes a tag, not a digest. The race is detected before anything is signed: the registry check after the pushes compares each pushed tag's digest with the checked one and stops, and the script names every tag it pushed and says to delete it (`docs/release.md`, "If a run fails after it pushed"). It could be closed: push each image under a tag only this run uses, check that tag's digest in the registry, then make the version tag from the checked digest with `docker buildx imagetools create`, which takes a digest. That is not done in the first release; until it is, run one release at a time.

From the last review of the follow-up pull request (#48, 2026-11-18), six Low findings, none fixed here; each is for a later pull request or for the owner to accept before the first release:

- **Low.** The work folder's link check only runs once the folder exists: on a first run a `--work` path through a link (or under a folder others can write, reached through a link) passes. On macOS `/tmp` is a link, so `--work /tmp/w` passes the first run and is refused the next. Use the default work folder.
- **Low.** Relative paths are resolved from the shell's linked path (`$PWD`), so from a folder reached through a link a relative `--patterns` or key path is refused.
- **Low.** A few stops after the first push do not go through the message that lists the pushed tags (a `SHA256SUMS` name check, a failing `mkdir` or `cp`), and a signature that fails part of the way for the first role says "Nothing was signed" although a signature may exist. After any failure after a push, check the registry for tags and signatures yourself.
- **Low, unconfirmed.** `gh release create --repo OWNER/REPO` uses gh's default host, which `GH_CONFIG_DIR` (not cleared) can choose; the draft could go to another server. The guide's "never lets the environment send gh to another server" is too strong.
- **Low, unconfirmed.** The rule "secret keyword, space, value" is case-insensitive and runs over every exported file, so prose or a vendored file could block a release (it fails closed). Measure it on real exports before the first release.
- **Low.** The access-control-list checks read the exit status of `awk`, not of `ls` or `find`, so a failing listing reads as "no list".

### From the review of the fifth role image (node-services), 2026-11-19

The review passed with no High and no Medium finding. These Low findings are recorded here and fixed in a follow-up pull request.

- **Low.** The pass records are not bound to the role list. The list is read on every run from `build/check_images_lock.py` and `compose.yaml` in the working tree, and only `preflight` and `publish` check that the tree is clean. Between them, an uncommitted edit can change which roles a step sees. `publish` still rebuilds `images.lock` from the list and compares it byte for byte, so a changed list is refused there.
- **Low.** `release_lib.py roles` does not refuse two variables that name the same role, or a variable that is not shaped `BP_*_IMAGE`. A duplicate would build malformed arguments; the manifest step most likely stops it.
- **Low.** The compose parser in `release_lib.py` does not see a quoted `context:`, the short `build: images/x`, a nested context, a quoted service key, or a commented `services:` line. For a role this fails safe (no builder found, refused). For an image that is not a role, the check that refuses it is skipped.
- **Low.** Loading `check_images_lock.py` writes `build/__pycache__/*.pyc`. The file is ignored by git, so the tree stays clean, but it sits in the build context that two Dockerfiles bind-mount into their build steps.
- **Low (tests).** No test covers a role built by two services, and none runs `release.sh` against a bad `compose.yaml` to show the run stops before its first step.

### From the review of the runner fixes of the release pipeline (7f7ecdc..9896f05)

The review passed. These Low findings stay open:

- **Low (tests).** On macOS, test_a_work_folder_reached_through_a_linked_parent_is_refused still passes without the new link check, because the later `pwd -P` check prints the same reason. Only Linux tells them apart. No test covers what only the new check does: a link above a work folder that does not exist yet, and a dangling link above it.
- **Low, pre-existing, unconfirmed.** `check_work` runs once, before `mkdir -p` creates the missing folders, and it checks the folders above only for write access by others without the sticky bit, never for who owns them. Another local user who creates a sticky folder (1777) before your first run owns it, and can rename your work folder away between steps. On macOS they can also put a link there in advance, which `mkdir -p` follows.
- **Low (tests).** The module's umask fixture covers its module fixtures. A session-scoped fixture added later would run under the runner's umask.
- Fixed in the docs: docs/release.md said that `/tmp` is accepted. On macOS `/tmp` is a link, so it is refused, and the docs now say to name `/private/tmp`.

### From the review of the release pipeline's merge-train merge (19c2ab6)

The review passed. These items stay open:

- **Low (docs).** The "From the review of the governance approvals (Task 5.2)" subsection sits under the Milestone 3 known limitations. Pull request 47 put it there; the merge kept its place.
- **Low (docs).** The docstring at `tests/container/compose_harness.py` says "the four own-image variables", but there are five. The loop does go over every variable, so all five are overridden.
- **Unconfirmed.** The review ran without a shell, so it checked the merged tree rather than each clean merge.


### From the review of the release pipeline's merge of train/1 (5c7abde)

The review passed. These Low findings stay open:

- **Low.** Train/1 (Task 4.4) adds a vendored static binary to the workspace image, `/opt/bp/libexec/ttyd` 1.7.7. It has libwebsockets, MbedTLS, libuv, json-c and zlib built in. It has no package record and no Go or Rust build info, so release.sh's trivy `rootfs` and syft `dir:` scans most likely do not see those libraries. The risk step would then pass the workspace image without judging them. This is not confirmed by a run.
- **Low (docs).** The Task 5.2 subsection still sits under the Milestone 3 heading.

## Known limitations (Milestone 4: the terminal, slice S9)

The terminal runs Claude Code as `bp` in `bulletproofsoftware-workspace`, and the agent there is treated as untrusted (docs/design.md). These are what the terminal's slice leaves open; [docs/m4-test-rules.md](docs/m4-test-rules.md) ("Slice S9") has the tests.

**The Terminal light is the terminal's own report.**

- File: `images/workspace/rootfs/opt/bp/services/workspace/data/check`, `run`; `home/bphome/lights.py` (`workspace`).
- The limit: the gateway runs the check as the container's user, `bp`, who is also the terminal's user. Whatever runs in the terminal can change what the check reads (the start record in `/tmp/bp-workspace`, the sign-in file) or stop ttyd, so it can make the light say green, amber or red.
- Why accepted: the light tells the owner what is wrong; it controls nothing. No gate, approval or decision reads it, and `/healthz` only counts it.
- What would close it: a check run by a second uid that `bp` cannot signal or write for (a second container, or a gateway that drops to another uid for its check).

**The agent can try the admin's password from inside the stack, with a sign-in limit of its own.**

- File: `compose.yaml` (`workspace` and `front` on `agent`); `images/front/rootfs/etc/caddy/Caddyfile` (`X-Bp-Client-Ip {remote_host}`); `home/bphome/ratelimit.py`.
- The limit: the workspace container reaches `front:8080` like any client, without a session (`tests/container/test_terminal.py::test_workspace_reaches_front_only_as_an_unauthenticated_client`). Caddy names its container address as the client, so its failed sign-ins lock that address and not the owner's: five guesses every 15 minutes, against a password and a TOTP code.
- Why accepted: front must be on `agent` to relay the terminal's socket, the TOTP code is needed besides the password, and the lock still bounds guessing.
- What would close it: a listener of Caddy's on `agent` that serves `/terminal/ws`'s relay only, or a front container for the terminal alone.

**`/terminal` allows inline styles.**

- File: `home/bphome/app.py` (`TERMINAL_CSP`, `PAGE_CSP`).
- The limit: the Terminal page's policy adds `style-src 'self' 'unsafe-inline'`; every other response keeps the strict policy. xterm.js 6.0.0 styles the screen with a `<style>` element and style attributes it builds itself; Chromium 156 refused all 17 under the strict policy and the text was not visible (docs/base-images.md, "The Terminal page's policy").
- Why accepted: scripts stay `'self'` only. Nothing the socket sends is inserted as markup: output goes to xterm.js's renderer, the title to `textContent`, and ttyd's preferences are ignored (`home/bphome/static/terminal.js`). xterm.js builds its colours from numbers it parsed, not from the socket's text.
- What would close it: an xterm.js release that styles through the CSS object model only, or style hashes for a fixed set of rules.

**The terminal reaches the internet through egress.**

- File: `compose.yaml` (`workspace` on `agent`, egress's `BP_GATEWAY_ALLOW`).
- The limit: anything run in the terminal can open tunnels to the names on egress's allow-list (`images/python-services/rootfs/opt/bp/etc/egress/allow`: Claude Code's and Anthropic's hosts, and since Task 4.9 `pypi.org`, the install gate's registry), with whatever `/work` holds. The allow-list is one list for all of egress's peers (`BP_GATEWAY_ALLOW` of egress in `compose.yaml`: bphome, workspace and claude-install), so `pypi.org` is reachable from bphome and claude-install too; nothing else was added for them.
- Why accepted: Claude Code needs those hosts, and the install gate needs PyPI's JSON API (package files come from `files.pythonhosted.org`, which is not listed); the list is egress's (Task 4.10), not the terminal's.
- What would close it: per-destination rules in egress, out of this slice.

**A command the secret-output guard rewrites does not run in the terminal (resolved by governance 0.3.9, Task 4.9).**

- File: governance's `guards/secret_output_guard.py` (pinned in `components.lock`: b42d035, v0.3.9; 45de049, v0.3.8, until 2026-11-20), `WRAP_TEMPLATE`, line 51; `tests/container/test_workspace_guards.py::test_the_secret_rewrite_runs_and_redacts`.
- The limit, as it was (0.3.4 to 0.3.8): the guard wrapped a command that may print a secret as `{ CMD` + newline + `; } 2>&1 | python3 …redact-secrets.py ; exit "${PIPESTATUS[0]}"`. bash refuses a `;` at the start of a line ("syntax error near unexpected token `;'", bash 3.2 and 5.3), and the terminal's Bash tool runs bash, so such a command failed with that error instead of running with its output redacted. zsh accepts the shape, which is why it worked on a Mac. Found by container suite m38-s44 (2026-11-20).
- Why it was accepted until then: it failed closed. The command never ran, so nothing was printed and nothing leaked. The test checked that exact failure (and that the value is not in the output) and reported it as an expected failure while the pinned guard had the shape.
- How it is resolved: governance 0.3.9 (tag governance--v0.3.9, commit b42d035; marketplace d733bf9) rewrites the command as `{ CMD` + newline + `} 2>&1 | python3 …redact-secrets.py ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"`, and it is pinned in `components.lock`. 0.3.9 supports bash and zsh only (a POSIX sh runs the command and the redactor, then fails at the `exit` with "Bad substitution", after the redacted output), so the managed `env` pins the Bash tool's shell, `CLAUDE_CODE_SHELL=/bin/bash` (the image's bash 5.3; `/bin/sh` here is busybox ash), instead of leaving it to auto-detection. The test's `"\n;"` branch now applies only to an older pin: with 0.3.9 it runs the full redaction check (exit 0, the value replaced by `<redacted:…>`); written, not yet run in a container. The staged guard's rewrite, run offline with the Mac's `/bin/bash` 3.2, exits 0 with the value redacted (docs/m4-test-rules.md, "Governance 0.3.9").
- The live check: that the Bash tool then runs `/bin/bash` is documented behaviour, proved live only at Task 4.6 row G8 (it needs a signed-in Claude Code); row G8 is the live check of this fix.

### Low findings the reviews of Task 4.4 left open

The three reviews of Task 4.4 (slices S8 and S9 and the pinned terminal tools, 2026-11-18) passed with Low findings only. Five of them were test faults and were fixed in the tests (the relay probe now reads the whole reply; the one-child test leaves out the tmux server the gateway inherits; the tools test sets `SHELL`, reads `/proc/net/tcp6` and looks for `git-daemon` where git keeps it). Three were closed by S9 itself: egress's `BP_GATEWAY_ALLOW` names a service `workspace` that exists again, both `STACK_NAMES` lists name `workspace` again, and the exporter left the workspace container, so every process there is bp's (`tests/container/test_terminal.py::test_workspace_runs_one_child_under_the_gateway`) and no other uid shares ttyd's loopback port. One is closed by running the container files: their run is recorded in docs/m4-test-rules.md. These are the rest, left as they are (decided by the lane on 2026-11-18, pending the owner's review).

- **A terminal nobody signed in to keeps `/healthz` at 503.** `home/bphome/lights.py` counts the Terminal light, which stays amber "not signed in" until `/login` in the terminal, so `/healthz` answers 503 and Docker calls `workspace` unhealthy for an owner who never uses the terminal. Recorded in docs/m4-test-rules.md ("12 lights, 11 in /healthz"). What would close it: leaving "not signed in" out of `/healthz`, as the Ollama light is.
- **A Claude Code installed while the terminal runs is not checked.** `images/workspace/rootfs/opt/bp/services/workspace/data/check` and `run`: when the start finds no Claude Code, the terminal starts and the light says "not installed"; a later `docker compose up claude-install` gives bp a binary the start never hashed (the installer checks its own SHA-256). What would close it: the periodic check turning red ("restart workspace") when the start recorded "absent" and `current` now exists.
- **No terminal without a download.** `compose.yaml`: `workspace` waits for `claude-install` to complete, so on a host whose download fails the terminal does not start and `docker compose up -d` may exit non-zero (not measured). It is the specification's order. What would close it: starting the terminal amber, "not installed".
- **The check reads its state files without checking their owner and mode.** `data/check`, `read_small`: only the state directory is checked (bp's, 0700, not a link); bp and root alone can write in it. What would close it: an owner and mode check after each open.
- **A token mismatch between bphome and the exporter shows on the band only.** `home/bphome/project.py` (`BAND_ENTRY`): the Project state light stays green and `/healthz` 200 while the band says "Refused" (a default S8 changed, recorded in docs/m4-test-rules.md, "Two entries"). What would close it: counting `project-band` when it is red with the token fix.
- **The build checks most service files with `-x` alone.** `images/workspace/Dockerfile`: only project-state's `run` is checked as a regular file that is no link; a `data/check` that is a link to an executable would pass the build. Every such file comes from this repository.
- **A stopped exporter's name may reach the host's resolver.** `home/bphome/project.py` (`EXPORTER`): bphome is also on `edge`, so while project-state is down the bare name might be answered by the host's resolver, and the band's bearer token sent there (not measured; the same class as the store probes, older than S8). What would close it: checking that the address is in network `work` before the header is sent.
- **`BP_CHECK_REQUEST_TIMEOUT` accepts any float.** `images/workspace/rootfs/opt/bp/services/project-state/data/check`: `nan`, `inf`, 0 or a negative value make the check fail closed with a traceback instead of its one-line reason. Compose sets no value.
- **The build-time fetcher leaves a partial file on a write error.** `build/fetch_verified.py`, `write_binary`: an `OSError` while writing is not a `FetchError`, and `dest.mkdir` follows a link. Build time only, in a throwaway layer.
- **ttyd ships without its licence texts.** docs/base-images.md, "Not shipped: a licence text": the ttyd binary and the libraries built into it (libwebsockets 4.3.3, libuv, json-c, MbedTLS 2.28.5, zlib) carry no licence or notice file, and no CVE review of those libraries is recorded; MbedTLS 2.28 is past its end of support (ttyd runs without TLS). For the owner before a release.

## Known limitations (Milestone 4: bp least privilege, slice S10)

`bp` runs the terminal and so everything the agent starts. Task 4.5 gives it exactly its own group 7400, 7401 (read the installed Claude Code), 7108 (read the governance decisions) and 7014 (its secrets directory). [docs/m4-test-rules.md](docs/m4-test-rules.md) ("Slice S10") has the tests; the container tests are written and not yet run.

**Whatever is in `/secrets/workspace` is the agent's to read and to print.**

- File: `compose.yaml` (`workspace`, `/secrets/workspace`); `images/init/rootfs/opt/bp/etc/secret-dirs`, `shared-secrets`.
- The limit: the directory is `bp`'s by design, so a token copied there can be read, printed or sent through egress by anything run in the terminal. In release one the directory holds no token, only the G4 canary `canary-token` (the owner, 2026-11-20, "Canary file (Recommended)"): init generates it at first start like every secret (43 random base64url characters, 0440, group 7014, kept on a later start, made again if missing), and it is a made-up value that no service reads or accepts. Row G4 (`docs/release-checklist.md`) prints it in the terminal: once governance 0.3.11 or later is pinned, its value is shown as `<redacted:...>`; at the current pin (governance--v0.3.9, `components.lock`) the secret-output guard does not match the path, so the value is printed and the row fails.
- Why accepted: a token there is the agent's own, scoped to what the agent may do; nothing else is copied there.
- What would close it: each token's scope test (`tests/container/test_workspace_privilege.py`, `test_workspace_tokens_are_scoped`), required with the row that adds it, keeps the damage to that scope; a guard rule for the path would stop the printing.

**The home app reads files `bp` writes.**

- File: `compose.yaml` (`bphome`, `group_add` 7400, `approval-requests` read-only); `home/bphome/approvals.py`.
- The limit: through group 7400 the home app reads every request the agent writes, so their content is untrusted input to the home app (lane 5's parser bounds sizes, counts and nesting; SECURITY.md, Task 5.2). Group 7400 reaches nothing else in bphome's container (`test_bp_cannot_read_other_service_secrets` sweeps it).
- Why accepted: the admin has to see the requests to decide them; read-only, and the decision is written by the home app alone.
- What would close it: nothing planned beyond the parser's limits.

**`bp` can fill the requests volume.**

- File: `compose.yaml` (`approval-requests`, read-write in `workspace`).
- The limit: no quota: the agent can write requests until the Docker disk is full, and every open approvals page lists the directory (bounded per listing, Task 5.2).
- Why accepted: the same agent can already fill `/work`; one user per install.
- What would close it: a size-limited volume or a quota per volume.

**init's healthcheck reads past an ACL marker.** (Review 45-s10-c1, Low, unconfirmed.)

- File: `images/init/rootfs/opt/bp/bin/healthcheck` (the secret directories' check, and the older file check at line 77, which uses the same pattern).
- The limit: the mode is compared after the trailing `+` (an ACL) is cut off, so a directory with an ACL that grants other users access would pass as `drwxr-x---`; the directory's owner is not compared either.
- Why accepted: only init writes the secrets volume, and nothing in the stack sets ACLs.
- What would close it: failing on a trailing `+` and comparing the owner with 7000, in both checks.

## Known limitations (Milestone 4: the install gate, Task 4.9)

governance--v0.3.9's install gate (unchanged since v0.3.8) runs before every Bash call in the terminal (`/opt/bp/guards/install_gate_guard.py` through `bp-guard-run`, policy in `/opt/bp/etc/install-gate`). Only `pip install --no-deps --only-binary=:all: NAME==VERSION ...` passes on its own, for packages in the registry, at least 14 days old and on the shipped lock or allow-list, both empty in release one; every other command that mentions an install tool, and every command the gate cannot read plainly, is refused and sent to the home app's approver. pip and npm are not in the image (spec open call N9, option b, decided on 2026-11-19 pending the owner's review). [docs/m4-test-rules.md](docs/m4-test-rules.md) ("Step 3 done") has the tests; the container tests are written and not yet run.

**An approval passes the identical command for up to eight minutes.**

- File: governance's `guards/install_gate_guard.py` (`ask_approver`), `/usr/local/governance-lib/governance-approver.env`.
- The limit: once the owner approves a request in the home app, the same command bytes from the same directory in the same session pass, as often as they are run, until the request expires (at most 480 s). The files the command reads (a requirements file, `package.json`) may change in that time; the approver's summary says so.
- Why accepted: the approval names the exact command, and the gate has 20 s, which is too short for a person.
- What would close it: a one-use approval, in governance.

**The gate reads the command text, not the session.**

- File: governance's `guards/install_gate_guard.py` (its docstring, "LIMITS").
- The limit: exported variables, `pip.conf` and `.npmrc` can name another index, and an install hidden in a script file or an alias is not seen. A command that names no install tool and reads plainly gets no decision.
- Why accepted: egress is the boundary: the workspace reaches `pypi.org` (lookups) and no package download host (`files.pythonhosted.org` and `registry.npmjs.org` are not listed), and the image ships no installer.
- What would close it: nothing in the gate; the egress list is what holds.

**The gate's log is `bp`'s file.**

- File: `images/workspace/rootfs/opt/bp/etc/install-gate/config` (`LOG=/data/claude/governance/logs/install-gate.log`).
- The limit: the registry misses and approver outcomes are written by the terminal's own account, which can edit or delete them.
- Why accepted: the gate runs as `bp`, so any file it can append to, `bp` can change; the approval requests in `/data/approvals/requests` are `bp`'s too.
- What would close it: shipping the log to a store `bp` cannot write.

## Process limits

Owner's ruling 2026-11-20: "Limit workspace + claude-install (Recommended)". [docs/m4-test-rules.md](docs/m4-test-rules.md) ("Release-one rulings") has the tests; the container test is written and not yet run.

**Only the terminal and the installer have a process limit.**

- File: `compose.yaml` (`pids_limit` on `workspace` and `claude-install`); `tests/unit/test_compose_config.py` (`pids_limit_violations`); `tests/container/test_pids_limit.py`.
- The limit: `workspace` has `pids_limit: 2048`. It runs the untrusted agent as `bp`, so a fork loop there stops at 2048 tasks in that container (fork fails with EAGAIN) and cannot take the host's or the stack's process table; the rest of the stack stays up. `claude-install` has `pids_limit: 512`. That is a conservative value, not measured at the install's peak: container suite m44full1 sampled `docker stats` every 20 s and saw at most 3 tasks in 7 samples for the service and 1 for its one-off runs (`_handoff/2026-11-17/installer/pids-peaks-m44full1.tsv`), which is too thin to size it, because a short spike of the install could fall between two samples and the test stacks scale the service to 0, so the real download did not run there. Task 10.2's clean-machine run takes the measurement. No other service has a limit: the stack services (the stores, the Python and Node services, the home app, front, egress) run thread pools whose size follows the host's CPU count, so a fixed limit sized on one machine could stop one of them on a machine with more CPUs. A fork loop in one of them is not contained by a limit of its own; each runs only the stack's own code, as its own uid.
- Why accepted: the agent's container is the one where code nobody reviewed runs, and the installer's limit is generous for one download and one unpack.
- What would close it: limits for the stack services sized from a measurement on the largest host the release supports, and the installer's own value from Task 10.2's measurement.
