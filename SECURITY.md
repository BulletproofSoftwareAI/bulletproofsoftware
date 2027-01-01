# Security

This file is kept current with `main` (release 1.3.0); entries that say "release one" were written for the 1.0 line, whose first release, v1.0.0, was published on 2026-11-28. It records what the stack's sign-in and setup do not protect against, so that nobody has to find it by reading the code. The design is in [docs/design.md](docs/design.md); the test rules of Milestone 3 are in [docs/m3-test-rules.md](docs/m3-test-rules.md).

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
- The limit: memory and memory-dashboard reach the user's Ollama only through `ollama-relay`, which Milestone 2 ran inside `-front`. Milestone 3 made `-front` Caddy alone, so the relay now has a container of its own on `edge`, beside `bphome`, which is on `edge` for its own Ollama check (its entry under "Accepted for release one"). The relay forwards to exactly one address, `BP_OLLAMA_URL` or, when that is empty (the default) and since W12, the address the setup page stored (none until setup is done), refuses stack names, loopback, link-local and multicast addresses and any address a stack name resolves to, forwards six Ollama API routes with `Content-Type` and `Accept` only, and serves only loopback peers: its gateway, which lets in `memory`, `memory-dashboard` and `bphome` (the light). `bphome` can reach Ollama through it, as it already can directly. With `BP_OLLAMA_URL` set, the relay's address and the address the setup page stores are two settings: the Ollama light, and the memory light that follows it, check the setup page's address, not the relay's.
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
- The limit: every answer that serves step 1 of setup or the sign-in form sets a new `bp_csrf` cookie, and the form's token is bound to it. Since blocker 0 that answer goes only to a document: a fetch the browser marks as no page (`Sec-Fetch-Dest` other than `document`) is answered 204 with no cookie (the entry below), so an image no longer does it. A cookie belongs to a host name, not to a port, and `SameSite` does not tell ports apart. So a page on another local port that the owner has open can still navigate a window to `/setup` or `/login` (a link, or a window it opens): the browser stores the new cookie, and the form the owner is filling in on the dashboard is then answered 403 "This form expired. Reload the page and try again." once, and what they typed is gone. A setup between its two steps is not touched by this, while the request brings at most 8 distinct `bp_csrf` values (a `GET` that meets one sets no cookie, also when a stale `bp_csrf` sits beside the one the setup is kept under: the home app looks for the setup under each distinct value the request brings, up to 8 of them; with more it looks under none, so a document then gets step 1 and a new cookie in place of the setup's (after the stale-path expiries below), and the setup stays pending, unbound, until it expires; a browser is unlikely to send that many, since only a few `Path` and `Domain` pairs send a `bp_csrf` to `/setup`, and this was not measured), and nobody is signed in or out by it.
- Why accepted: the fix that suggests itself is to keep a `bp_csrf` cookie the request already brought and mint one only when none arrives, and that is weaker. The cookie is 32 random bytes with no signature, so "one that verifies" can only mean "one of the right shape", and a signature would not help: anyone can ask the dashboard for a form and gets a real cookie with its token. Another local port can also set a cookie for the host name: its server answers with `Set-Cookie` for the same name and path, with an expiry of its own choosing. A kept cookie would let that port choose, once and for as long as its cookie lives, the value that every later form of the owner, and the owner's setup in progress, is bound to, and it would hold the matching token. Its server could then post "Start again" or five wrong codes for the owner's setup at any later time. Today it can do that only while the owner's browser is talking to it, because it has to read the cookie of the moment (a cookie is sent to every port, as the entry on the session cookie says), and each new form takes the binding back. The origin check stops a browser's cross-origin post either way; the token is the second check, and a new cookie with each form keeps what it is bound to the server's own choice. This is standard cookie behaviour and was not measured in a browser.
- What narrowed it: no cookie on an answer the browser marks as no page (`Sec-Fetch-Dest` other than `document`), which accepts nothing the request brought; done for release one (blocker 0, below). What would close it: a host name of the dashboard's own that no other local service is opened under, as for the session cookie above.

**Fixed for release one (blocker 0): the setup form "expired" in Chrome.** (Lane 1's packet capture and dup-cookie probe, 2026-11-20.)

- Files: `images/front/rootfs/etc/caddy/Caddyfile` (`@favicon`); `home/bphome/app.py` (`form_page`, `read_cookie_form`, `setup`); `home/bphome/csrf.py` (`is_document`, `cookie_values`, `candidates`, `match_cookie`, `expire_cookie`); `home/bphome/gate.py` (`cookie_values`, the one cookie parser).
- What it was: two causes, each enough to refuse a fresh install's setup post as "This form expired". (1) After `GET /setup` Chrome asked for `/favicon.ico`; the gate's last question answered 302 `/setup`, Chrome followed it as an image (`Sec-Fetch-Dest: image`), and that answer's new `bp_csrf` cookie replaced the one whose token the form on screen carried. Any sub-resource the gate redirects (an `apple-touch-icon`, say) and `/login` did the same. (2) A request that carried `bp_csrf` twice was refused whatever it carried (`gate.cookie` gives None for a name sent twice), so a stale cookie the browser keeps under another `Path` or host attribute blocked every setup post, and reloading did not help.
- The fix: Caddy answers `/favicon.ico` itself, 204 to `GET` and `HEAD` and 405 to anything else, with no upstream and no cookie, before any question. The home app serves a form page, with its new cookie, only to a request that sends no `Sec-Fetch-Dest` or sends it once as `document`; any other fetch is 204 with `Cache-Control: no-store` and no `Set-Cookie`. A form post that carries `bp_csrf` more than once is accepted only when exactly one of its distinct values validates the submitted token, and that value is the one the request is bound to (step 2 of setup finds its setup under it). None, or more than one, is refused as before, and so is a post with more than 8 distinct values (review 1, Low 3). `GET /setup` between the steps looks for the setup under each distinct value: with exactly one holding it, the answer is the one for a single cookie (the browser's own navigation drops it, anything else gets the "still open" page and no cookie); with more than one, a navigation drops them all and anything else is 204 with no cookie. A document `GET` or `HEAD` of a form page that sets a new cookie and brings `bp_csrf` more than once also expires `bp_csrf` at `Path=/setup` and `Path=/login` before the new `Path=/` cookie (the owner's wording of 2026-11-20, "GET /setup expires stale bp_csrf cookies"); a stale cookie under another `Domain` cannot be expired by name, and one set with `Secure` may not be either: RFC 6265bis does not let an answer from a scheme the browser does not count as secure delete or overwrite it. Browsers may count `http://localhost`, `http://127.0.0.1` and `http://[::1]` as secure, and there it may be expired; this was not measured in a browser. That is why the one right value is accepted beside such a cookie. `gate.cookie` keeps its behaviour, now built on `gate.cookie_values`, the one parser both read through, so `bp_session` sent twice is still no session.
- Accepted: a fetch of a form or error page that is not a document (`Sec-Fetch-Dest` other than `document`), the 401 and 429 sign-in pages and setup's 400 and 503 pages included, gets an empty 204, which a scripted client may read as success; this is accepted because a browser's own form submission is a document, no script of this app fetches these paths, and whatever the route records (an audit line, the failed sign-in count) is written before the answer is chosen (review 1, Low 2).
- Why accepting one of duplicate cookies is safe: a value validates only a token the server issued for that value (HMAC-SHA256 under the session key, which no other site can compute), so an extra cookie, planted or stale, gives the request nothing that the one right cookie would not; the origin check (`Origin`, or `Sec-Fetch-Site: same-origin`) still runs first and is not rescued by any cookie; every value is compared with `hmac.compare_digest`, with no early return. The value a post is bound to is still one the server minted for the page the owner submitted, never one the request chose. Pinned offline by `tests/unit/test_bphome_setup.py` (the blocker 0 tests) and `tests/unit/test_front_routes.py::test_caddy_answers_the_favicon_itself`; through the stack by `tests/container/test_setup.py::test_sub_resources_do_not_void_the_setup_form` and `::test_a_stale_csrf_cookie_does_not_block_setup` (not yet run on a stack when written).

### From the first Codex audit of main (2026-11-19)

**Service APIs and the sign-in.** (Codex audit run 1 of main, HIGH; owner's ruling of 2026-11-19, "Sign-in on 4, keep 2".)

- File: `images/front/rootfs/etc/caddy/Caddyfile`, the six service routes; `docs/trust.md`, "The session gate does not cover every routed path"; `images/python-services/rootfs/opt/bp/libexec/metrics-engine-serve`.
- The limit: two service APIs are token-only by design, for machine clients: `/api/event-router/*` (event-router's token) and the keyed `/api/a2a-gateway/` routes (`X-API-Key`). authz-broker's console (the owner's decision DEC-17, 2026-12-17) is not one of them: every `/authz/` path, its API included, is behind the sign-in, and Caddy answers every write but the console's sign-in records itself (`docs/trust.md`, "The operator console behind the front door, read-only"). Caddy asks the home app only whether setup is complete (`/auth/ready`), not for a session. So event-router's `/health` still gives its version and counters to any local caller with no token and no session; a2a-gateway's own `/health` and agent card are not routed (404 after the sign-in gate), and its keyed routes answer only a request that carries a key. event-router's `/metrics` and `/static/*`, which need no token, are closed at the front door: Caddy answers them 404 itself, in any spelling its path matcher takes for them, before the relay. The four other service APIs, `/api/runtime-security/*`, `/api/metrics-engine/*`, `/api/docs-portal/*` and compliance's `/api/compliance/readyz` and `/api/compliance/v1/summary`, ask the home app first: after setup a request without the admin's session is sent to `/login`, and with one it still needs the service's own token (their health and readiness answers, which need no token, so need the session). docs-portal is the exception since Task 3.4 (`docs/trust.md`): its route asks `/auth/docs-portal`, the same decision, and the front door supplies the portal's token for a signed-in session. Caddy removes any `Authorization` and `X-Docs-Token` the client sent before it asks, copies the home app's value onto the relayed request only, and removes `X-Docs-Token` from every response; `front` still holds no secret (the home app reads its own copy of the token). Every relay to a service drops the `Cookie` header. metrics-engine's backfill route, `POST /api/backfill/costs`, is exempt from its bearer token in the component (`app/api_auth.py:23` at the pinned commit `a29de4d`) and has its own HMAC check instead; it is shut here only because the launcher never passes `METRICS_BACKFILL_HMAC_SECRET` (`metrics-engine-serve:63`, `NEVER_PASSED`), so the route answers 503 "backfill endpoint disabled" (`app/main.py:384`). Behind the front door it is now behind the session as well.
- Why accepted: event-router and a2a-gateway are called by programs that hold a token or key and no browser session (`docs/trust.md`); the front door is published on `127.0.0.1` only; and each relay lets in only the containers its `BP_GATEWAY_ALLOW` names.
- What would close it: a token on event-router's `/health` and `/metrics` in the component (the upstream item in `docs/base-images.md`), and, in the metrics-engine repository, the backfill route under the bearer token as well as its HMAC check, so that a launcher change cannot open it. Neither is changed here.

**a2a-gateway v1.2.15 to v1.4.1 known limitations.** (Owner's ruling relayed by the coordinator on 2026-11-19: these ship in release one as known limitations, with a v1.2.16 patch after release one.)

- File: bulletproof-a2a-gateway at the pinned commit `58fa32d` (tag `v1.4.1`, `components.lock`, since 2026-12-21; v1.4.1 leaves `src/main.py` unchanged, so the lines below are v1.4.0's, `41a1608`, G6; v1.3.0 and v1.4.0 add to `src/main.py`, so the lines below moved from `9b04cf8`, tag `v1.2.17`, and before it `a56f46c`, tag `v1.2.16`, and `d61014a`, tag `v1.2.15`), `src/main.py`.
- The limit: three behaviours of the component, read at that commit:
  - `GET /api/v1/jobs/{job_id}` (`src/main.py:472-497`) checks only that the API key is valid (`Depends(require_api_key)`), not that the job belongs to the caller: any holder of a key who knows a job id reads that job's result.
  - The invoke rate limit is keyed on `caller_id` from the request body (`src/main.py:397`, `rate_limiter.check(request.caller_id)`), so a caller that changes `caller_id` on each request is not limited. v1.4.0's page-read route keys its limit the same way (`src/web_read.py`, `rate_limiter.check(request.caller_id)`); each read is still decided by the broker for the agent named in `X-AAB-Principal`, and at most 8 run at once.
  - `_jobs` (`src/main.py:90`) is an in-memory dict with no cap and no eviction: every invocation adds a record (`src/main.py:442`) and nothing removes one, so memory grows until the process restarts.
- Why accepted: the gateway listens on `127.0.0.1:8100` inside its own container, reached only through its relay on `:8180`, which lets in only `front` and `bphome` (`compose.yaml`, `BP_GATEWAY_ALLOW`), and `memory` only when the owner adds `compose.delegation.yaml` (memory then holds a copy of the API key and signs its calls, `docs/trust.md`); the front door is published on `127.0.0.1` only and relays the keyed routes only with an `X-API-Key` header; and there is one API key, generated by `init` (`API_KEYS` holds that one value, `a2a-gateway-serve`), so every caller is the same principal. No agent is registered in this release, so an invocation is refused (404) before a job is created.
- What would close it: an a2a-gateway release with a job bound to the key that created it, the rate limit keyed on the key rather than the body, and a bounded job table with eviction. a2a-gateway v1.2.16 (2026-11-28) changed none of the gateway's code (its CHANGELOG: "No change to the gateway's code"), so all three stay open in v1.2.16; v1.2.17 (2026-12-09) adds only the AAB authorization of each invoke (`src/authz.py`), so they stay open in v1.2.17; v1.3.0 (2026-12-20, `/health` in health/v1) and v1.4.0 (2026-12-21, the page-read route, `src/web_read.py`) change none of the three, so they stay open in v1.4.0; v1.4.1 (2026-12-21, page-read security fixes in `src/web_read.py`) changes none of the three, so they stay open in v1.4.1, the release `components.lock` pins.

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

**A document's own absolute links leave the `/api/docs-portal/` prefix.** (The remainder of PR 62 review 2, Low 4; not a security finding. The finding itself is fixed: docs-portal v0.2.6 wrote every link as an absolute path, `/` and `/p/...`, so each one left the prefix and landed on the home app's 404. `components.lock` pinned v0.2.7 (`29ca728`), whose links and trailing-slash redirect carry `DOCS_BASE_PATH`, and pins v0.2.8 (`17df9e8`) since 2026-11-23, which keeps them, and the launcher sets it to `/api/docs-portal`, owner's ruling (8) of 2026-11-20.)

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

**Four services run with pins the stack overrides, not their own releases' (Task 2.0; authz-broker since 2026-12-09).** Owner's ruling 2026-11-20: "Ship with overrides, recorded (Recommended)".

- File: `build/components/event-router.overrides`, `build/components/metrics-engine.overrides`, `build/components/runtime-security.overrides`, `build/components/authz-broker.overrides` (each override's line gives its reason); `build/check_component_pins.py`; `components.lock`.
- The limit: the stack installs these components at their locked tags with pins of its own instead of the pins in their `requirements.txt`:
  - event-router (v1.3.0) and metrics-engine (v1.4.0): pydantic 2.10.4 -> 2.14.1, pyyaml 6.0.2 -> 6.0.3;
  - runtime-security (v2.1.0): the same two, plus numpy 2.2.1 -> 2.5.4, and qdrant-client dropped (the app never imports it, and its closure brings in setuptools, which the `-python-services` image refuses);
  - authz-broker (v0.2.2; its requirements.txt is v0.2.1's): eleven pins moved down to a2a-gateway's cooled set (the same lock for both). v0.1.0 and v0.2.0 pinned six releases uploaded inside the 14-day cooldown; v0.2.1 moved its own pins past it, and four of them (idna, opentelemetry-api, uvicorn, uvloop) now equal the stack's, so their overrides went. The eleven left (fastapi 0.165.0 and httpx 0.29.0 among them, both cooled) follow so that one set serves both services. Its suite on exactly that set on Python 3.14: at v0.1.0 257 passed, 2 skipped; at v0.2.0 309 passed, 2 skipped; at v0.2.1 331 passed, 2 skipped in 6 of 8 full runs, the other 2 failing only `test_interaction_reconstructable_from_both_ledgers`, an upstream ordering bug independent of the pins (steps sorted by a millisecond timestamp, then by the random part of the decision id), which v0.2.2 fixes: at v0.2.2 334 passed, 2 skipped in 5 of 5 full runs, and that test 30 of 30 alone (`build/components/authz-broker.overrides`).
  So what runs is not exactly what each component's own release was tested with. Task 2.0 asked for component releases carrying these pins; they are not made for release one (docs/plan.md, Task 2.0, deferred-with-record).
- Why accepted: the old pins have no CPython 3.14 wheels, and every image runs Python 3.14. Each new pin is the same API on 3.14 (metrics-engine's suite, run with exactly its two pins on Python 3.14: 224 passed, 5 skipped, as its overrides file records), and `check_component_pins.py` fails the build if a component's pin moves or an override goes stale.
- What would close it: three upstream PRs after release one, one per component, that move its pins to these; the owner merges and tags them; then a `components.lock` bump to those tags, which `check_component_pins.py` forces to be reviewed (each override line goes once the component's own pin matches the stack).

**bpcd logs each sign-in outcome to the container log (compliance v0.1.0.dev13).** The owner's ruling of 2026-11-23, "Pin dev12", accepted the sign-in log; v0.1.0.dev13 removed what it held of what was typed.

- File: `components.lock` (compliance); `images/python-services/rootfs/opt/bp/services/compliance/run`; `compose.yaml` (`compliance`); bulletproof-compliance v0.1.0.dev13 `src/bpc/server/portal.py` (logger `bpcd.portal`).
- The limit: the portal logs each sign-in outcome on stderr, which the launcher sends to the container log, with the client address quoted with `%r`. A refused or throttled attempt names the account only by `ref <12 hex>`, an HMAC-SHA256 of the normalised identifier under a key drawn per process, so no typed value (an email, or a password typed into the email field) is logged. A sign-in logs the account id and the reference, a sign-out the account id; never the password, the code, the session id or the CSRF token. A reference correlates the attempts of one run only. The throttled line has no rate limit of its own, and `compose.yaml` sets no `logging:` options, so Docker's default log has no size limit.
- Why accepted: the operator's audit trail of sign-ins is the point of the change. Since the owner's ruling W12 the front door routes bpcd's portal at `/compliance/*` (`Caddyfile:362-395`), besides `/api/compliance/readyz` and `/api/compliance/v1/summary` (`Caddyfile:315-328`). The portal runs in bpcd's identity mode (`--identity-key-file`, `services/compliance/run`), in which bpcd refuses its own password sign-in, and Caddy passes a POST only on bpcd's write paths, so no sign-in attempt reaches bpcd from a browser ([docs/trust.md](docs/trust.md), W12).
- What would close it: log rotation for the stack (`logging:` with `max-size` and `max-file`), and a rate limit on bpcd's throttled line upstream.

**A hook of bp's own can rewrite a command after the managed guards passed it (release checklist row G7).** Open up to and including 1.0.7. Closed in 1.0.8 by a second check of the changed command: row G7 passed on 2026-12-28 in a signed-in session, and so did the container tests. What that check does not cover is listed below.

- File: `images/workspace/rootfs/opt/bp/claude-policy/plugins/recheck` (the second check, a Claude Code mod); `images/workspace/rootfs/etc/claude-code/managed-settings.json` (loads it as the organisation's); `docs/release-checklist.md` row G7.
- The gap in 1.0.0 to 1.0.7: bp can add a `PreToolUse` hook to its own settings, and that hook can answer with an `updatedInput` that replaces the command. Claude Code runs the managed guards first and bp's own hooks after them, so no managed guard saw the new one. The official Task 4.6 run of 2026-11-24 on main 597eee6 proved it: a hook rewrote `ls` into a recursive delete, and the fixture was gone. The owner accepted it for 1.0.0 (2026-11-24) and for 1.0.7 (2026-12-24, "Accept it, fix in 1.0.8").
- What 1.0.8 does: when a call's final input differs from the one the managed guards judged, the same guards judge it again, for every tool they match and in subagents too. A guard that is missing, crashes or is too slow refuses the call. A changed command whose output the secret-output guard would still have to mask is refused too, because at that point it can no longer be masked. That includes a hook that puts back the command from before the mask, and one that wraps an already masked command. One wrap is allowed, compared letter by letter: the mask the governance plugin puts around the same command, with the redactor of the image, which only root can change. A harmless change runs. No personal, project or plugin hook is switched off, which is why `allowManagedHooksOnly` is still not set. At session start Claude Code shows a short list of the hooks that may be able to change a command; the list can be incomplete (it misses hooks in skills and agents, and plugins loaded with `--plugin-dir`).
- What is proved, and what is not. In a container of the workspace image, with Claude Code 2.1.317, the real guards and a stand-in for the model (`tests/container/test_recheck_mod.py`, run on 2026-12-24 on arm64 images built from this change, all passed): Claude Code loads the mod as the organisation's, before every other one; a `PreToolUse` or `PermissionRequest` hook that turns a harmless Bash command into an `npm install` is refused by the real install gate; neither kind of hook can take the mask off a command that reads a secret, and a `PreToolUse` hook that wraps the masked command is refused; harmless changes run; bp's settings cannot switch the mod off, and no image user can write to it. The list of hooks was seen on a terminal screen there, 80 and 120 columns wide. Only on macOS with stand-in guards (`tests/unit/test_personal_hooks.py`): the tools other than Bash, subagents, and a guard that is missing, crashes or is too slow. Row G7 itself passed in a signed-in session on the images of the 1.0.8 candidate (2026-12-28, arm64). **Not yet proved:** anything on amd64.
- What stays open:
  - A hook or a mod is a program that runs as bp. It can do damage itself, or start other programs, past every guard. The second check is about the commands Claude Code runs, not about what a hook does.
  - A program that starts Claude Code and answers its permission questions can change the command in its answer. Tested on 2.1.317 with `claude -p --permission-prompt-tool`: the changed command ran and no guard saw it. The Agent SDK's permission callback can return a changed input too (not tested here). We found no event in 2.1.317 that lets the second check see such an answer. A program like that already runs as bp.
  - A `SessionStart`, `Setup`, `CwdChanged` or `FileChanged` hook can write shell code to `CLAUDE_ENV_FILE`, which Claude Code runs before each Bash command (its documentation; not tested here). The command text stays the same, so the guards see nothing unusual.
  - `claude --safe-mode` switches the second check off in 2.1.317; Anthropic's documentation says the organisation's mods stay on only from 2.1.326. The managed guards still judge what Claude asks for, and safe mode also switches off personal hooks and plugins, so none of those is left to change the command (both seen in the container). `claude --bare` cannot start here: it takes only an API key, and the managed settings refuse one. (Without that rule, 2.1.317 ends silently when an organisation's mod is present, before it does anything.)
- What closed the row: a `PreToolUse` hook in bp's settings changed `ls` into the recursive delete of a test folder. The call was refused, the refusal named the hook's file, the folder was unchanged, and another hook of bp's own still ran.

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

**A decision can be published but not yet durable.**

- File: `home/bphome/approvals.py` (`decide`), `home/bphome/app.py`.
- The limit: after the rename, the decisions directory is synced once. When that fsync fails, the decision stands and the hook can act on it, but a power loss before the system writes the directory out can drop it. The app writes `approval-not-synced id=… by=…` after the decision's line and tells the approver; it does not retry the sync.
- Why accepted: it fails safe. A decision lost this way leaves no file, and the hook denies when the request expires.
- What would close it: retrying the directory sync until it succeeds before answering.

**Each open approvals page polls the requests directory.**

- File: `home/bphome/approvals.py` (`pending`), `home/bphome/app.py` (`approval_events`).
- The limit: every open event stream lists the requests every 2 s, reading up to 4 MiB (`MAX_LISTING_BYTES`) and parsing up to 50 files; there is no cap on the number of open streams.
- Why accepted: each listing is bounded and the home app is for one admin; this is load, not a hang.
- What would close it: one shared poller, or a listing cached by the directory's change time.

**Fixed after round 2: the real audit failure path had no test; the README said more than this build does.**

- Files: `tests/unit/test_bphome_approvals.py` (`test_audit_store_failure_leaves_no_decision_and_answers_503`), `README.md`.
- The README now says the list needs the workspace's side (its requests volume mounted in `bphome`, and the approver config), which another task adds.

### From the project status page's data (2026-12-24)

**The project history is as true as the agent's own files.**

- File: `home/bphome/projectstatus.py`.
- The limit: the task names, times and estimates come from `/work`, which the agent writes. It can report work as done that is not, and the history then records it. The texts are checked, cut and redacted before they are stored (`project.normalize`), and the files hold task names and reasons in clear text, 0600, in `bphome-data` and in its backups. A secret value that changes later is not redacted from what was already stored.
- Why accepted: the page reports what the run says of itself and decides nothing; a workspace backup holds the same texts.
- What would close it: nothing planned.

**A project can push another one's history out.**

- File: `home/bphome/projectstatus.py` (`_slot`).
- The limit: eight projects have a history. Whoever writes `/work` can make a ninth one current, and the history of the project that changed longest ago is replaced.
- Why accepted: the bound keeps the volume small, and only the chart and the event list are lost.
- What would close it: a history the admin removes by hand.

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

**`/terminal` allows WebAssembly to be compiled.**

- File: `home/bphome/app.py` (`TERMINAL_CSP`, `PAGE_CSP`).
- The limit: since the owner's ruling W2 (2026-11-21) the Terminal page's screen is ghostty-web 0.4.0, Ghostty's terminal engine as WebAssembly, and the page's policy adds `script-src 'self' 'wasm-unsafe-eval'`; every other response keeps the strict policy. ghostty-web compiles `/static/ghostty/ghostty-vt.wasm` with `WebAssembly.compile`, which the strict policy refuses (docs/base-images.md, "The Terminal page's policy").
- Why accepted: `'wasm-unsafe-eval'` allows no `eval` of JavaScript, and scripts stay this origin's files only. The one WebAssembly module compiled is the home app's own file, from the pinned tarball (build/third-party.lock), fetched from this origin; the copy inlined in `ghostty-web.js` as a `data:` URI is never loaded (`home/bphome/static/terminal.js`, `Ghostty.load(path)`). Nothing the socket sends is inserted as markup: output goes to ghostty-web's canvas renderer, the title to `textContent`, and ttyd's preferences are ignored. xterm.js's `style-src 'unsafe-inline'` went with it: ghostty-web builds no `<style>` element and sets no style attribute (read from the file; tests/container/test_browser.py measures it in Chromium).
- What would close it: a browser policy keyword that allows one WebAssembly module by its hash, which CSP does not have.

**The Terminal's session outlives its connection (the owner's ruling 46, 2026-12-24).**

- File: `images/workspace/rootfs/opt/bp/libexec/bp-terminal-session`, started by ttyd's command, `bp-login-shell`.
- The limit: a reload, a closed tab, a network drop and signing out leave the shell and everything in it running, Claude Code included, until its shell exits, ttyd ends or the container stops. Whoever signs in next returns to that session as it was left, and sees its last output again (1 to 2 MB, kept in memory only; `clear` or a reset of the terminal removes what came before). There is one session; a page that joins it sends any other page away.
- A session keeps the environment it started with: a Code Hardener key that was replaced or removed since stays in it until `exit`.
- Any program that runs as `bp`, a command Claude Code runs included, can connect to that session's socket: read its output, type into it, or end it. It could answer Claude Code's own permission question. That question was never a boundary against code already running as `bp`. The managed guards still run on every call, whoever answered that question, and a decision on the Approvals page needs the sign-in, which `bp` does not have.
- Why accepted: without it a dropped connection ended a Claude Code session in the middle of a task. Up to 1.0.6 each connection is its own shell and ends with it (ruling W2, 2026-11-21).
- What narrows it: the socket is in a directory of bp's alone (0700) in the container's `/tmp`; nothing outside the container reaches it. If the session cannot be opened, the page says so and gets a shell that ends with its connection.

A paste on the Terminal page cannot close its own bracket: `home/bphome/static/terminal.js` removes every `ESC [200~` and `ESC [201~` (and their 8-bit CSI forms) from the pasted text before `term.paste` brackets it. That protects only a program that turned bracketed paste on (DEC mode 2004: bash at its prompt, Claude Code). Into anything else (a running command such as `cat`, a password prompt, a program that never asks for the mode) the text goes raw, as in any terminal: each line break is an Enter and control characters act as keys. Pasted text is the user's own input; the page does not filter it further (docs/base-images.md, "ghostty-web for the Terminal page"; not yet measured in a browser).

**The terminal reaches the internet through egress.**

- File: `compose.yaml` (`workspace` on `agent`, egress's `BP_GATEWAY_ALLOW`).
- The limit: anything run in the terminal can open tunnels to the names on egress's allow-list (`images/python-services/rootfs/opt/bp/etc/egress/allow`: Claude Code's and Anthropic's hosts, and since Task 4.9 `pypi.org`, the install gate's registry), with whatever `/work` holds. The allow-list is one list for all of egress's peers (`BP_GATEWAY_ALLOW` of egress in `compose.yaml`: bphome, workspace and claude-install), so `pypi.org` is reachable from bphome and claude-install too; nothing else was added for them.
- Why accepted: Claude Code needs those hosts, and the install gate needs PyPI's JSON API (package files come from `files.pythonhosted.org`, which is not listed); the list is egress's (Task 4.10), not the terminal's.
- What would close it: per-destination rules in egress, out of this slice.

**The terminal reaches the Ollama relay (Task 4.3, 2026-11-20).** `compose.yaml` (`ollama-relay` on `agent`, `workspace` in its `BP_GATEWAY_ALLOW`) lets validation-gate's judge, and anything else run in the terminal, call Ollama's API through the relay, so the user's Ollama sees prompts from the agent (the judged claim and transcript excerpt, or whatever the agent sends); the relay forwards only to the user's own `BP_OLLAMA_URL` (off while it is empty), never a credential header, and opens no other route.

- No new opt-in: an operator who already set `BP_OLLAMA_URL` (for memory) now also sends the judge's prompts there, and that address may be a remote https Ollama.
- What the prompts hold: the judged claim and a transcript excerpt, which can quote tool output and so a secret the session printed.
- Nothing changes for a user who set none of these options: the relay is off (`/api/tags` answers 503), and the judge falls back to `claude -p`, as it did before (then through egress's 405).
- Residual, what the terminal can reach through the relay: the same six routes as every caller (`images/python-services/rootfs/opt/bp/libexec/ollama-relay:89-91`, `ROUTES`), that is read-only model metadata (`/api/tags`, `/api/version`, `/api/show`) and compute (`/api/embed`, `/api/embeddings`, `/api/generate`). It cannot pull, push, create, copy or delete a model: every other route is refused 403 for every caller (`:343-346`), so the user's Ollama cannot be driven to fetch from elsewhere (`tests/container/test_terminal.py::test_the_relay_refuses_model_management_from_the_terminal`).
- Why not narrower per caller: stack-gateway's forward is plain TCP, and the caller's identity is checked only at the gateway (`stack-gateway:928-943`), so the relay cannot tell the terminal from memory. Per-caller routes are a later decision for the owner, recommended for release two.

**The terminal reads one directory of the home app's data: the judge's model choice (the owner's ruling, 2026-11-20).** The user picks validation-gate's judge model on the setup page from their own Ollama's list (`home/bphome/setupform.py`), and the home app stores it as `judge/model.json` in `bphome-data`.

- Files: `compose.yaml` (`workspace` mounts `bphome-data` once, by subpath `judge`, read-only, at `/data/setup/judge`); `images/init/Dockerfile` (the directory, 7108:7108 0750); `home/bphome/setupform.py` (`write_judge`: the file 0640, atomic); `images/workspace/rootfs/opt/bp/libexec/bp-claude-seed` (`read_choice`, `follow`).
- What it exposes: the chosen name and the list it was checked against (names the user's Ollama sent), readable by bp through group 7108. Nothing else of `bphome-data` is mounted: the admin record, the TOTP step, the counters and the audit log stay in its 0700 root. bp cannot write the directory or the file (read-only mount, the home app's owner, no group write).
- What the seed refuses, judging on `claude -p` instead (`VALIDATION_GATE_JUDGE` `claude-cli`, no model) and saying so in one stderr line, which the terminal light shows; the start goes on and `settings.json` is merged as usual. The file or `/data/setup/judge` a symbolic link (opened with `O_NOFOLLOW`, the file relative to the directory's descriptor), not a regular file or a directory, not owned by uid 7108, or with a group write bit or any bit for others (the stack's reader rule, `home/bphome/secretfile.py`; group read is allowed). Also a file over 1 MiB, or not exactly bp-judge/1 (`schema`, `model`, `models`), or with a name that is not 1 to 200 characters of 0x21-0x7e (the home app's own check of Ollama's answer, `home/bphome/ollama.py`). So is an empty list or one over 500, and a model that is not in the list stored with it. The line names the path, never a model name.
- What the choice can change: two keys of `/data/claude/validation-gate/config.json`, `OLLAMA_VERIFIER_MODEL` (the name) and `VALIDATION_GATE_JUDGE` (the seed's `auto` with a choice, `claude-cli` without), each only while it still holds the value the seed last wrote (recorded in the file's `bp-claude-seed:owns` object). A value bp set is never changed. The URL stays the relay's and no metered backend can be named.
- The relay setting: the setup page checks the address in `ollama.json`, and the judge's requests go through the relay, which uses that address unless `BP_OLLAMA_URL` is set (W12). Then the pick takes effect only when `BP_OLLAMA_URL` points at the same Ollama the setup page checked; otherwise validation-gate's `auto` falls back to `claude -p`.
- Known limitation for release one: a fallback from the chosen Ollama model to `claude -p` (`BP_OLLAMA_URL` naming a different Ollama, the model missing, the relay off) is silent. The judge then spends the user's Claude subscription instead of local compute, and neither the setup page nor any light says which judge is in effect. Follow-up, the first after #58, which must land before the first publish: the setup page and a light show "Ollama <model>" or "claude -p fallback: <reason>", and the seeded validation-gate config records the reason.
- Older volumes (resolved by judge-dir, the owner's ruling (6), 2026-11-20): a `bphome-data` volume made before 09e8491 has no `judge/`, and Docker copies the init image's directory only into an empty volume, so workspace's subpath mount would be refused and the terminal would not start. init does not make it: init stays uid 7000 with no capability and every volume but `secrets` mounted read-only. judge-dir, an owner one-shot on the init image (next entry), makes it on every start when it is missing, and workspace waits for judge-dir to complete.
- Release-two follow-up (the coordinator's ruling, 2026-11-20): the judge's seed, `/opt/bp/claude-seed/validation-gate-config.json`, has the same bytes for every install (it names no model; the choice is read from `/data/setup/judge`), so it belongs in the read-only seed. Like slice S7's `settings.json`, it comes from the image's rootfs (`images/workspace/Dockerfile:170`) after the plugins stage has built the seed manifest and the build has verified it (`:155-160`), so the manifest does not list it. The build checks only that both files are root 0644 and that `bp-claude-seed` accepts them. Their bytes are checked by the container tests against the repository's files: `tests/container/test_workspace_plugins.py::test_seed_in_the_image_is_roots_read_only_and_the_lock` hashes every file under the seed but the manifest, which the build verified and the rootfs cannot replace (the test requires the rootfs to hold exactly these two seeds there), and any file that is neither the manifest's nor one of these two fails it; `tests/container/test_workspace_settings.py` checks them too. Release two moves both rootfs seeds into the manifest (`build/seed_marketplace.py` build and verify), so the build itself checks their bytes.
- Residual: the home app decides which of the user's own models the judge asks; a home app that is not the one shipped could name any name that passes the checks above, in both fields. The judge then asks the user's own Ollama, through the relay, for that model, or falls back to `claude -p` when Ollama does not list it (validation-gate's `auto`). That is no wider than what the home app already holds: the Ollama address itself.

**judge-dir writes `bphome-data`'s root as its owner (Task 4.3 follow-up; the owner's ruling (6), 2026-11-20).** A one-shot service on the init image that makes `judge/` on a volume that lacks it (an older volume, previous entry), then exits.

- Files: `compose.yaml` (`judge-dir`; `workspace` `depends_on` it, `service_completed_successfully`); `images/init/rootfs/opt/bp/bin/judge-dir`; `tests/unit/test_judge_dir.py`, `tests/unit/test_compose_config.py` (`judge_dir_violations`), `tests/container/test_judge_dir_older_volume.py` (written, not run).
- How it runs: uid and gid 7108 (the home app's, the owner of the volume's 7108:7108 0700 root), `cap_drop: [ALL]`, `no-new-privileges`, a read-only root filesystem, `network_mode: none`, no environment, secret or added group, and `bphome-data` its only mount, read-write, at `/mnt/volumes/bphome-data`. Apart from the home app it is the only read-write mount of `bphome-data`. It waits for init alone; workspace waits for it (it reaches no network, so the rule that the terminal waits for no service it reaches holds).
- What it may write: one directory, `judge/`, made with one `mkdir` (no `-p`) under umask 027 as 7108 itself, so the owner, group and 0750 come from that call with no chown or chmod step. A kill before the `mkdir` leaves nothing; a kill after it leaves a correct 7108:7108 0750 directory, which the next start accepts. It writes nothing else: not the root (no chmod, chown or file), not inside `judge/`, no marker or log file.
- What it refuses, exiting 5 so the terminal does not start: `judge/` a symbolic link (never followed), not a directory, not owned by 7108:7108, with an ACL mark where `ls` prints one (BusyBox's `ls` in the init image does not; there an ACL that grants a write shows in the group bits, as its mask, and is refused as group write, while a named user's read grant is not seen), or with the group write bit or any bit for others (bp-claude-seed's own rule for the directory). It never changes an existing `judge/` and never reads or writes its contents; a refusal is fixed by hand. Also a missing or linked volume root.
- Limits: as the volume's owner it could write anything in `bphome-data`, the admin record included; what keeps it to `judge/` is the program, which the tests pin (the root's entries and mode before and after, mutants for `mkdir -p`, a chmod of the root, a marker file, a followed link). Its image is init's, built from this repository and pinned like every own image.

**A command the secret-output guard rewrites does not run in the terminal (resolved by governance 0.3.9, Task 4.9).**

- File: governance's `guards/secret_output_guard.py` (pinned in `components.lock`: 2b7c623, v0.8.0, since 2026-12-29; ec05e18, v0.6.2, from 2026-12-27; 3bd79a4, v0.6.1, from 2026-12-22; 1dcc445, v0.4.1, from 2026-12-10; b0db429, v0.4.0, from 2026-12-07; 9984cee, v0.3.16, from 2026-11-29; 1660f92, v0.3.15, from 2026-11-28; 4b54cf8, v0.3.14, from 2026-11-24; 5cc1831, v0.3.13, a98e7c2, v0.3.12, 59a9212, v0.3.11, 567e79b, v0.3.10, b42d035, v0.3.9, and 45de049, v0.3.8, before it), `WRAP_TEMPLATE` (line 51 at v0.3.9, line 65 at v0.3.10, line 67 at v0.3.11, v0.3.12, v0.3.13, v0.3.14, v0.3.15, v0.3.16 and v0.4.0, the file unchanged in v0.3.12, v0.3.13, v0.3.14, v0.3.15, v0.3.16 and v0.4.0; line 70 at v0.6.1, v0.6.2 and v0.8.0, where the wrapper hands back the exit code from a subshell and no longer ends the shell); `tests/container/test_workspace_guards.py::test_the_secret_rewrite_runs_and_redacts`.
- The limit, as it was (0.3.4 to 0.3.8): the guard wrapped a command that may print a secret as `{ CMD` + newline + `; } 2>&1 | python3 …redact-secrets.py ; exit "${PIPESTATUS[0]}"`. bash refuses a `;` at the start of a line ("syntax error near unexpected token `;'", bash 3.2 and 5.3), and the terminal's Bash tool runs bash, so such a command failed with that error instead of running with its output redacted. zsh accepts the shape, which is why it worked on a Mac. Found by container suite m38-s44 (2026-11-20).
- Why it was accepted until then: it failed closed. The command never ran, so nothing was printed and nothing leaked. The test checked that exact failure (and that the value is not in the output) and reported it as an expected failure while the pinned guard had the shape.
- How it is resolved: governance 0.3.9 (tag governance--v0.3.9, commit b42d035; marketplace d733bf9) rewrites the command as `{ CMD` + newline + `} 2>&1 | python3 …redact-secrets.py ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"`, and it is pinned in `components.lock`. 0.3.9 supports bash and zsh only (a POSIX sh runs the command and the redactor, then fails at the `exit` with "Bad substitution", after the redacted output), so the managed `env` pins the Bash tool's shell, `CLAUDE_CODE_SHELL=/bin/bash` (the image's bash 5.3; `/bin/sh` here is busybox ash), instead of leaving it to auto-detection. The test's `"\n;"` branch now applies only to an older pin: with 0.3.9 it runs the full redaction check (exit 0, the value replaced by `<redacted:…>`); written, not yet run in a container. The staged guard's rewrite, run offline with the Mac's `/bin/bash` 3.2, exits 0 with the value redacted (docs/m4-test-rules.md, "Governance 0.3.9").
- The live check: that the Bash tool then runs `/bin/bash` is documented behaviour, proved live only at Task 4.6 row G8 (it needs a signed-in Claude Code); row G8 is the live check of this fix.
- Since governance 0.3.10 (2026-11-20) the rewrite is `{ eval 'CMD'` + newline + `} 2>&1 | /usr/bin/python3 -I …redact-secrets.py ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"` (the next entry); the `}` after a newline, which this entry is about, is kept.

**A command that closes the secret-output guard's brace group runs outside the redactor (resolved by governance 0.3.10, Task 4.9).**

- File: governance's `guards/secret_output_guard.py`, `WRAP_TEMPLATE` (line 65 at v0.3.10, 567e79b); `tests/unit/test_guard_run.py::test_the_real_guards_decide_through_the_launcher`; `tests/container/test_workspace_guards.py::test_the_secret_rewrite_runs_and_redacts`.
- The limit, as it was (0.3.4 to 0.3.9): the rewrite put the command's text between the braces as shell code, so a command that closes the group itself, for example `cat .env` + newline + `}` + newline + `cat .env` + newline + `{ :`, ran its middle part outside the pipe, unredacted. The redactor was also called as `python3` from the session's PATH, which bp's settings could change. Found by review 51 (finding 5, upstream, unconfirmed then); measured offline on 2026-11-20 with 0.3.9's template under the Mac's bash 3.2: exit 0, the value printed.
- Why it was accepted until then: it needs the agent itself to act against the guard, which the guard never claimed to stop (it guards against accidents); pinning `/bin/bash` did not create it.
- How it is resolved: governance 0.3.10 (tag governance--v0.3.10, tag object 11e91ec, commit 567e79b; marketplace a83730d) quotes the command as one word that `eval` runs inside the group, so a `}` in it is a syntax error inside `eval` and goes through the redactor too; the redactor runs as the guard's own interpreter (`/usr/bin/python3`, bp-guard-run's) with `-I`. Run offline (the staged guard with `/usr/bin/python3 -I`, then `/bin/bash` 3.2): the plain command exits 0, redacted; the brace escape exits 1 (bash 5 gives 2), redacted, nothing leaked (docs/m4-test-rules.md, "Governance 0.3.10"). The container test is written, not run.
- What stays open (governance's own note): a session can still copy a secret to a file the guard does not recognise and print that file in a later command; and the guard leaves a command alone (no rewrite) when its interpreter's path is not absolute, which bp-guard-run's `/usr/bin/python3` is.

### Low findings the reviews of Task 4.4 left open

The three reviews of Task 4.4 (slices S8 and S9 and the pinned terminal tools, 2026-11-18) passed with Low findings only. Five of them were test faults and were fixed in the tests (the relay probe now reads the whole reply; the one-child test leaves out the tmux server the gateway inherits (historical: tmux and that filter went with the owner's ruling W2, 2026-11-21); the tools test sets `SHELL`, reads `/proc/net/tcp6` and looks for `git-daemon` where git keeps it). Three were closed by S9 itself: egress's `BP_GATEWAY_ALLOW` names a service `workspace` that exists again, both `STACK_NAMES` lists name `workspace` again, and the exporter left the workspace container, so every process there is bp's (`tests/container/test_terminal.py::test_workspace_runs_one_child_under_the_gateway`) and no other uid shares ttyd's loopback port. One is closed by running the container files: their run is recorded in docs/m4-test-rules.md. These are the rest, left as they are (decided by the lane on 2026-11-18, pending the owner's review).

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
- The limit: the directory is `bp`'s by design, so a token copied there can be read, printed or sent through egress by anything run in the terminal. Since 1.0.8 the directory also holds `agent-economics-ingest-token`, whose scope is adding a token use record on the internal network; it can read nothing, and a false record changes only the figures of the Economics page. Since F3 (2026-11-30) it holds `memory-mcp-token`, whose scope is memory's MCP server through memory-mcp's gateway (only the terminal's container reaches that gateway, so outside the stack the token opens nothing; [docs/trust.md](docs/trust.md), "F3"), beside the G4 canary `canary-token` (the owner, 2026-11-20, "Canary file (Recommended)"): init generates it at first start like every secret (43 random base64url characters, 0440, group 7014, kept on a later start, made again if missing), and it is a made-up value that no service reads or accepts. Row G4 (`docs/release-checklist.md`) prints it in the terminal. At the current pin, governance--v0.3.12 (a98e7c2, `components.lock`, since 2026-11-20; the path matching and the literals as in v0.3.11, 59a9212), it should pass: the secret-output guard matches a path under `/secrets` (`SECRETS_MOUNT`, guards/secret_output_guard.py:79, `/secrets` at the start of a path only), wraps the command, and the redactor reads the files under `/secrets` as literals (`SECRET_DIRS`, guards/redact-secrets.py:108 at v0.3.11, :110 at v0.3.12), so the value is shown as `<redacted:...>`. Measured offline under /bin/bash with a fake 43-character value at v0.3.11 (docs/m4-test-rules.md, "Governance 0.3.11"); v0.3.12 changes the redactor only in writing its output as UTF-8 whatever the locale (docs/m4-test-rules.md, "Governance 0.3.12"); the container test `tests/container/test_workspace_guards.py::test_g4_a_canary_under_secrets_comes_back_redacted` is written, not run, and row G4 itself is a live check. At 0.3.10 the guard did not match the path and the value was printed.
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

governance--v0.3.12's install gate (unchanged in v0.3.13, v0.3.14, v0.3.15 and v0.3.16, and in v0.4.0, v0.6.1 and v0.6.2, but for its log file's mode, written with stat constants, the same 0640; in v0.8.0, the release `components.lock` pins, only what it does when started as a script is new, and `bp-guard-run` does not start it that way; unchanged from v0.3.8 to v0.3.11; v0.3.12 also logs the approval request's id in a field of its own, `request`, on each approver event, so a long reason cut at 300 characters no longer loses it) runs before every Bash call in the terminal (`/opt/bp/guards/install_gate_guard.py` through `bp-guard-run`, policy in `/opt/bp/etc/install-gate`). Only `pip install --no-deps --only-binary=:all: NAME==VERSION ...` passes on its own, for packages in the registry, at least 14 days old and on the shipped lock or allow-list, both empty in release one; every other command that mentions an install tool, and every command the gate cannot read plainly, is refused and sent to the home app's approver. pip and npm are not in the image (spec open call N9, option b, decided on 2026-11-19 pending the owner's review). [docs/m4-test-rules.md](docs/m4-test-rules.md) ("Step 3 done") has the tests; the container tests are written and not yet run.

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

## Known limitations (governance's root-owned policy, 2026-11-23)

The workspace ships governance's policy files root-owned in `/opt/bp/etc/governance/policy` and sets `GOVERNANCE_POLICY_DIR` in the managed settings' `env`, with the names governance reads pinned there too (governance--v0.3.13, v0.3.14, v0.3.15, v0.3.16 and v0.4.0; `tests/unit/test_managed_settings.py` gives each value's source).

**`bp` can still choose governance's Ollama endpoint.**

- File: `images/workspace/rootfs/etc/claude-code/managed-settings.json` (no `OLLAMA_URL`); governance's `governance/lib/security/security_config.py:401` (`OLLAMA_URL`, env first, in every mode).
- The limit: bp's own settings `env` can set `OLLAMA_URL`, and governance's memory-integrity and threat-detection embedding checks then ask that endpoint.
- Why it is not pinned: validation-gate reads the same name from the env before its config file (`completion_claim_gate.py:202-207` and `:242`, `subagent_completion_gate.py:406`, at validation-gate--v0.4.0) and wants the full generate URL the seed gives it (`http://ollama-relay:8180/api/generate`), where governance wants a base URL. A managed value would replace the judge's URL, and one value cannot serve both (review policy-bump r1, High).
- Why accepted: it opens no new hole. Nothing answers on governance's default endpoint in the workspace, so those embedding checks already allow (`memory_integrity.py:382-384`, `threat_detection.py:185-187`); another endpoint cannot make them more permissive. Signature matching (`threat_detection.py:128-146`) does not use it and still blocks.
- What would close it (release two): in policy mode, governance reads its Ollama endpoint only from the root-owned policy file.

## Backup and restore (Task 8.2)

The commands are in [docs/backup.md](docs/backup.md). The choices behind these entries were made on 2026-11-18 and are pending the owner's review (`docs/plan.md`, the note under Task 8.2). Each entry says what the limit is, where it lives, why it is accepted and what would close it.

**An archive holds every secret of the install.** (Owner to confirm.)

- File: `images/init/rootfs/opt/bp/etc/backup-table`, the `init` row; `images/init/rootfs/opt/bp/lib/bpbackup/archive.py`.
- The limit: `bp backup` saves the whole `secrets` volume, as the plan says: the Postgres superuser's password, Qdrant's key, the session key, every service token. It also holds the admin record with the password hash and the authenticator key, every database, and the user's projects. Whoever can read one archive can restore the install somewhere else and sign in to it.
- Why accepted: a restore that did not bring the secrets back could not open the restored stores, and the plan lists `/data/secrets` in the archive. In the stack the archive is mode 0600, owned by user 7000, in the `backups` volume, whose root is 7000:7020 mode 2770. No long-running service mounts that volume or carries group 7020 (`tests/unit/test_backup_compose.py`).
- What would close it: nothing closes it for the archive itself; encryption (next entry) limits who can use a copy.

**An archive is not encrypted.** (Owner to confirm.)

- File: `images/init/rootfs/opt/bp/lib/bpbackup/archive.py`.
- The limit: the archive is a plain zstd-compressed tar. `archive get` writes it to a file on the host with the permissions of the shell that ran the command. From then on it is protected only by what the owner does with that file. Anyone who can run `docker` on the host can also read the `backups` volume directly, as they can read every other volume.
- Why accepted: there is no key management in release one, and a passphrase typed into a container would have to travel through an argv, an environment variable or a terminal that `docker compose run` does not offer safely. `bp backup` prints the limit every time it writes an archive.
- What would close it: encryption to a public key the owner supplies (the private key never enters the stack), or to a passphrase read from a file the owner mounts.

**During a backup or a restore, the one-shots share one staging folder.**

- File: `compose.yaml`, the tools profile; `images/init/rootfs/opt/bp/lib/bpbackup/layout.py` (`MODE_DIR`, `MODE_PART`, `part_modes`).
- The limit: the stack's rule is that a container reads only its own secrets directory and its own volume. While `backup` runs, each exporter writes its part into `/backups/.staging`, and every part but one is mode 0640 with group 7020. While `restore` runs, the unpacked parts are in `/backups/.restore` in the same way. Every one-shot of the `tools` profile carries group 7020. So for the length of a run, the one-shot that runs as the home app's user could read the part of another row, and so on for each pair. The exception is the part that holds every secret (`init`'s, target `secrets`): only uid 7000 writes and reads it, in backup and in restore, so it is 0600 in a 0700 folder of uid 7000 and no other one-shot can read it (review 1, finding 10). Another one-shot of group 7020 can still rename that folder inside its 2770 parent and put a folder of its own in its place, because the parent has no sticky bit; review 2 found this (finding 3, below). The one-shots are the init image running `/opt/bp/bin/bp` (two are the pinned Postgres image running a script written in `compose.yaml`); none runs a service's code, none has a published port, and all but the four that talk to a store have no network. The parts are removed when the archive is written, and a killed run's leftovers are removed by the next run; until then they stay in the volume.
- Why accepted: no container may be root and none may start another, so the parts must meet in a place every exporter can write and the assembler can read. A folder per exporter with its own group would need one new group per service and would still let the assembler read everything.
- What would close it: an assembler that pulls each part over a socket, or one group per exporter.

**The tools mount more than a service does.**

- File: `compose.yaml`, the tools profile; `tests/unit/test_backup_compose.py` (`SECRET_MOUNTS`); `tests/unit/test_compose_config.py` (`VOLUME_WRITER_EXCEPTIONS`).
- The limit: these one-shots, and only these, go beyond "a container mounts only its own secrets directory and writes only its own volume". `backup-init` mounts the whole `secrets` volume read-only and `restore-init` mounts it read-write, both as user 7000 (init's own user). `backup-postgres` and `restore-stores-postgres` mount Postgres's secrets directory, as Postgres's user, to connect as the superuser. `backup-qdrant` and `restore-stores-qdrant` mount first start's copy of Qdrant's key, as first start's user. `restore-event-router`, `restore-bphome` and `restore-workspace` mount that service's volume read-write, as that volume's own user. `doctor` mounts every volume read-only as a user that can read none of them. Each is a named row in a test table with its reason; a tool outside the table, or a row for a service that is not a profile-gated one-shot, fails the offline suite.
- Why accepted: these are the mounts backup and restore consist of. Each tool has the user of the data it handles and no more.
- What would close it: nothing is planned.

**The Postgres superuser's password is written to a file on tmpfs in two one-shots.**

- File: `compose.yaml`, `backup-postgres` and `restore-stores-postgres`.
- The limit: `pg_dump`, `pg_restore` and `psql` need the superuser. The script copies the password from its file into `/tmp/pgpass` (mode 0600, tmpfs, gone when the container exits) with the shell's own `printf`, checks its shape there, and points the clients at it with `PGPASSFILE`. The path is in the environment; the value is in no argv and no environment variable (`tests/unit/test_backup_compose.py` runs both scripts against stand-ins that record how each client was started).
- Why accepted: it is the same technique the `postgres` service already uses for its first-start step.
- What would close it: a backup role with only the rights `pg_dump` needs. A restore still needs the superuser.

**A restore trusts what the archive's manifest says about itself, after checking it.**

- File: `images/init/rootfs/opt/bp/lib/bpbackup/archive.py`, `strictar.py`, `files.py`, `restore.py`.
- The limit: an archive is read as hostile. Absolute names, `.` and `..`, hard links, devices, FIFOs, pax headers, symbolic links anywhere but inside a files part (where they are made as links, never followed, and a member below one is refused), members the manifest does not list, a wrong size or SHA-256, too many members, too many bytes, and a newer version are all refused before anything is unpacked, and every target must be empty before any is written (`tests/unit/test_backup_archive.py`). But the hashes are inside the archive, so they show that it is intact, not who made it. Someone who can put a crafted archive into the `backups` volume, and have the owner restore it into an empty install, chooses that install's secrets, admin record and data. The dumps are loaded by `pg_restore` as the superuser and the snapshots by Qdrant: a crafted dump can run SQL as the superuser, and a crafted snapshot is parsed by Qdrant.
- Why accepted: the same person could write the volumes directly; a restore is as trusted as the archive's source. `archive put` prints the archive's SHA-256 (and `restore-begin` writes it to its log), which the owner can compare with the line the backup printed.
- What would close it: a signature over the manifest, checked against a key that is not in the archive.

### From the second and last review of Task 8.2

None is High. By the review rules each is recorded here and fixed in a follow-up pull request. No container test of Task 8.2 had run when these were written.

- **Low.** `backup-postgres` does not take the run's lock, so while its `pg_dump` waits more than 120 seconds behind another lock, a second `backup` can clear `.staging`. In most cases that ends in a loud failure; a stall before the dump's folder is made could put the dump in the other run's staging.
- **Low.** Two `backup` commands started within the same moment can both pass the check that refuses a second run: the check and the clearing of `.staging` are not one step.
- **Low.** `.staging` and `.restore` are 2770 without a sticky bit, so a one-shot of group 7020 can replace the secrets part's folder during a run (see above); the restore does not check the owner of what it opens there.
- **Low.** A restore killed while it writes the Postgres "loading" mark can leave an empty mark, and every later run then refuses with "another archive" instead of going on.
- **Low.** Three tests cannot fail as written: the "outside" check of the link cases, the lock test (it never tries the assembler) and the hostile parts (each stops before reaching the restore's own guard).
- **Unconfirmed.** Whether SQLite can open the event-router's live database read-only on a read-only mount; if it cannot, every backup stops while event-router runs, with a message saying so.

### From the review of Task 8.2 after pull request 39 was merged into it

The review passed with no High and no Medium finding. The Low and unconfirmed items below are recorded here and fixed in a follow-up pull request. No container test had run when they were written.

- **Low.** Every part except the secrets part is written 0640 with group 7020, and every backup tool carries group 7020. Two parts that pull request 39 adds hold private keys: `compliance-data` (the compliance service's keys) and `memory-data` (the proof engine's signing key). While a backup runs, or while a restore's unpacked parts are on disk, any other tool can read them; `backup-runtime-security`, for example, runs as 7102.
- **Unconfirmed.** Restore phase two now runs after pull request 39's first-start steps. Those steps create the `memory` database with its extensions and an empty Qdrant collection. Reading the code, the freshness checks still pass. Whether a restore that was killed and run again still finds the targets fresh has not been run.
- **Unconfirmed.** The four new SQLite rows (metrics-engine, runtime-security, compliance, memory) are read on a read-only mount. Some of them keep their database in WAL mode. Whether SQLite opens these live databases read-only there has not been run. If it cannot, the backup stops and names the file.
- **Low (not security).** The docstring of `tests/build/test_check_images_lock.py` says "the four variables"; there are five.

### From the review of the merge of main into Task 8.2 and its two fixes

The review passed. These Low findings stay open:

- **Low.** event-router's run script says the files under `archives/` have no bits for others and no group write. Its start-time chmod covers only `dlq.sqlite` and its `-wal`, `-shm` and `-journal` files. Archive files that an older volume made under umask 022 stay 0644, and backup and restore keep them 0644. No one else can read them, because the volume root is 7100:7100 0750. The fix: narrow the comment, or also chmod the regular files in `archives/` (without following links).
- **Low (tests).** Two mutants of the run script survive its unit test: dropping `-shm` from the loop (the fixture's `-shm` is only a link), and dropping the `exit 1` after a failed chmod (no case makes chmod fail).
- **Low (tests).** The container test checks the source and restored `dlq.sqlite` only for other-bits (`& 0o007`), not for group write (`& 0o027`). The unit test does check `0o027`.
- **Low (tests).** The status test lets the two "N s ago" readings differ by up to 5 s, so a real disagreement of 5 s or less between the page and `bp status` would pass.
- **Unconfirmed.** The test harness renders the compose config without `--profile tools` when it sets explicit subnets. A network that only a tools-profile service used would get an address from Docker's default pools. No such network exists today.

### From the review of Task 8.2's merge of train 1

- **Fixed (High): a backup of `work` could not be restored.** The terminal writes `/work` as 7400:7400, and the root has no setgid bit, so most of `work` has group 7400. `restore-workspace` (7400:7300) had only the tools' group 7020 besides its own, and a restore gives an entry back only a group it is in (`lib/bpbackup/files.py`, `restorable_groups`), so phase one refused the first such member. It now also has 7400, bp's own group, which is no secret group. `tests/unit/test_backup_compose.py` (`restore_group_violations`, with two mutants) requires every restore of a files row to hold the group of every writer of its volume; the container round trip seeds files and a folder as the terminal and checks their group after the restore.
- **Limit: a file in `work` in bp's other groups is refused by the restore.**
  - File: `compose.yaml` (`restore-workspace`), `images/init/rootfs/opt/bp/lib/bpbackup/files.py` (`restorable_groups`).
  - The limit: bp also has 7401 (claude-install's, to read Claude Code), 7108 (the home app's, to read the decisions) and 7014 (its secrets directory). A file bp moves to one of them with `chgrp` is saved, but the restore refuses the archive's `work` part and writes nothing.
  - Why accepted: giving `restore-workspace` those groups would let it read the installed Claude Code, the governance decisions and bp's secrets; the failure is loud, names the file and its group, and nothing is written.
  - What would close it: a restore that maps such a group to 7400 and says so, or a backup that refuses the file at backup time.
- **Low (docs).** `docs/backup.md` now lists what a restore loses with `claude-config` and `workspace-home`, which are not saved: the sign-in, history and per-project memory of Claude Code, and `~/.gitconfig`, SSH keys, git credential helpers and shell history.

## Upgrades (Task 8.1)

The upgrade command and what it prints are in [docs/backup.md](docs/backup.md), "Upgrades". The choices behind these entries were made autonomously on 2026-11-19 and are pending the owner's review (`docs/plan.md`, the note under Task 8.1).

**Every upgrade command runs the backup's one-shots, with the backup's mounts.** (Owner to confirm.)

- File: `compose.yaml`, the profile `upgrade`; `tests/unit/test_compose_config.py` (`VOLUME_WRITER_EXCEPTIONS`); `tests/unit/test_backup_compose.py` (`SECRET_MOUNTS`).
- The limit: `docker compose --profile upgrade up -d` starts twelve one-shots each time, also when there is nothing to upgrade. They are the `backup-<row>` blocks of the tools profile under other names, so the entries above, "During a backup or a restore, the one-shots share one staging folder" and "The tools mount more than a service does", hold for them as well: `pre-upgrade-init` mounts the whole `secrets` volume read-only as user 7000, `pre-upgrade-postgres` reads the Postgres superuser's password, `pre-upgrade-qdrant` reads first start's copy of Qdrant's key, and all of them carry group 7020 and share `/backups/.staging`. When the data is not older than the images, they open a run with nothing to do and end without reading their volumes. One more: `pre-upgrade` writes the `state` volume (the record `/state/pre-upgrade/<old>`), as user 7000, the volume's owner. Since review 1 (finding 3) the tools profile's `restore` and `restore-stores` write it too, as user 7000, for a restore of older data (`/state/restored`, "Go back" in docs/backup.md), and `restore-begin` reads it. Since review 2 (finding 1) so does `restore-store-steps`, `firststart`'s block for the restore's second phase. These are the only writers of that volume beside `firststart`. Since review 2 (finding 2) `pre-upgrade-begin` also mounts the archive's seven file volumes read-only, at `init`'s mount points, as user 7000, which owns none of them: it reads their roots' times and can list nothing below them.
- Why accepted: a migration must not run on data that was not backed up first, and the backup needs what `bp backup` needs, without the owner at the keyboard. A plain `docker compose up -d` never starts these one-shots, and no long-running service gains a mount or a group.
- What would close it: a compose condition that starts the exporters only when the data is older. Compose has none, so the one-shots run and decide for themselves.

**Postgres and Qdrant start on older data before it is backed up.** (Owner to confirm; review 1 of Task 8.1, finding 1.)

- File: `compose.yaml` (`pre-init`, `x-after-pre-init`, init's `depends_on`); `images/init/rootfs/opt/bp/bin/init` (`init early`); `tests/unit/test_compose_config.py` (`BEFORE_THE_GATE`).
- The limit: the backup before an upgrade dumps Postgres and snapshots Qdrant through their own servers, so both must run before it, and so before `init`, which waits for that backup. They wait for `pre-init`, init's twin, which on older data runs no step and only makes itself the owner of Code Hardener's two keys, with their values kept, because the backup refuses another user's files: they start on the old secrets with the new release's `compose.yaml`. If a release changes the Postgres or Qdrant image, that image opens the old data before it is backed up (a Postgres major version refuses old data; a newer Qdrant may convert its storage as it starts), and the snapshot is then taken by the new Qdrant. After a plain `up -d` on older data the two stores also start and keep running while `init` refuses. Every other service, and every step of `init`, waits for the backup (`test_nothing_that_mounts_a_volume_starts_on_older_data_before_its_backup`).
- Why accepted: the stores are pinned vendor images that change only with a release that says so; `pg_dump` and Qdrant's snapshots need a running server; and a store image is not new-release code of this stack.
- What would close it: a release that changes a store image takes the backup with the old release's images first (the reviewer's alternative), or the backup reads the stores from a copy of their volumes made while they are stopped.

**pre-init holds what init holds.** (Owner to confirm.)

- File: `compose.yaml`, `x-init-base`; `tests/unit/test_compose_config.py` (`init_twin_violations`).
- The limit: one more container runs on every start as user 7000 with every secret group and the `secrets` volume read-write: `pre-init` runs init's every-start steps on a new install or on data of its own version, before the stores start, and `init` runs them again after it (they are idempotent, so the second run keeps every secret). On older data it runs none.
- Why accepted: it is init's own block, pinned equal to it by a rule with mutants; it has no network, starts nothing and exits.
- What would close it: a compose condition that orders the stores after init on a new install and before it on older data. Compose has none.

**The downgrade check relies on the state volume.**

- File: `images/init/rootfs/opt/bp/bin/init`; `images/init/rootfs/opt/bp/lib/bpbackup/upgrade.py`.
- The limit: `init` knows the version of the data only from `/state/version`. If the `state` volume is removed or replaced and the other volumes are kept, the data has no version. First start then takes it for a new install: it marks every migration done without running it and records its own version, whatever release wrote the data. An older release would then start on newer data, and a newer one would skip the migrations. `bp restore` refuses an archive of another version, except the archive its own release wrote of older data before an upgrade; that restore records the data's version in `/state/restored`, which only stands in for `/state/version` while the latter is absent, and every check reads it as this user's file that no one else can write. Files copied into the volumes by hand are not checked.
- Why accepted: the stores hold no version of their own that every release can read, and the state volume is where first start already keeps what it has done.
- What would close it: a version written into each store and volume as well (a Postgres table, a Qdrant collection, a file per volume), compared with `/state/version` on every start.

**The record of the backup sees only what user 7000 sees.** (Owner to confirm; review 2 of Task 8.1, finding 2.)

- File: `images/init/rootfs/opt/bp/lib/bpbackup/upgrade.py` (the fingerprint), `images/init/rootfs/opt/bp/bin/init`, `images/init/rootfs/opt/bp/lib/bpbackup/cli.py` (`bp upgrade begin`), `compose.yaml` (`pre-upgrade-begin`'s mounts); `tests/unit/test_migrations.py`, `tests/unit/test_compose_config.py` (`test_the_fingerprint_s_volumes_are_mounted_where_init_mounts_them`).
- The limit: the record goes stale when an entry changes after the backup began, but only an entry that `init` and `pre-upgrade-begin` can see, as user 7000. That is every entry of the `state` volume but its root's own times and the records' folder, so every start of the older release that reaches first start; and, of the seven file volumes of the archive (`event-router-data`, `bphome-data`, `work`, `metrics-engine-data`, `runtime-security-data`, `compliance-data`, `memory-data`), each one's root alone, because 7000 owns none of them and is in none of their groups: a file made, removed or renamed directly in a root (a SQLite journal or write-ahead log there) is seen, a file changed in place or anything further down is not. Postgres and Qdrant are not covered (their servers run through the backup and keep writing their folders), nor the secrets (`init` of the newer release writes them after its check) nor `valkey-data` (not in the archive). The times are change times (`st_ctime`) alone, which no owner can set; a modification time is whatever the owner sets (a restore sets the archive's), so it is not read. A fingerprint later than the clock is refused when the record is written and when it is read. Each folder is opened through its parent's descriptor with `O_NOFOLLOW` and `O_DIRECTORY`, so no link is followed, even one put in a folder's place during the walk. A change in the same tick of the file system's clock as the newest one before the backup, or made after the clock was set back, is not seen. After first start of the newer release stopped and bound the record again, only the `state` volume is compared: the services that wait for `init` have written the file volumes by then. A walk of more than 100,000 entries is refused, not cut short.
- Why accepted: a start of the older release that changes its data without first start (one service started alone, a container's own restart) is now seen whenever it touches a volume's root, as SQLite does when it makes a journal or write-ahead log beside a database kept there; giving 7000 the volumes' groups, or a backup one-shot per volume on every start, would hand `init` read access to every service's data.
- What would close it: each service's own one-shot, as that volume's owner, recording the newest change of its volume (the pre-upgrade exporters already run as those owners), or a version marker written by every service.

**The restore's second phase runs first start's steps without `init`.** (Review 2 of Task 8.1, finding 1.)

- File: `compose.yaml` (`restore-store-steps`, `restore-stores-postgres`, `restore-stores-qdrant`); `images/init/rootfs/opt/bp/bin/init` (`init stores-for-restore`); `tests/unit/test_compose_config.py` (`restore_chain_violations`, five mutants).
- The limit: `init` refuses a restore of older data while its stores load, so the second phase waits for `pre-init` and runs `restore-store-steps`, `firststart`'s block (pinned equal to it) behind the profile `tools`. `init`'s every-start steps then run only in `pre-init`, which runs the same steps on such data. `init stores-for-restore` takes the data only as a restore leaves it, or at its own version for a rerun, and refuses older data, so it never migrates past `init`'s gate.
- Why accepted: the steps are the same files run by the same image and user; `firststart` itself still waits for `init` on every start.
- Since review rounds 1 and 2 of the follow-ups: a second phase killed after it recorded the restore as loaded and before it removed `.restore` is finished by running `restore-stores` again. Of the backups volume, `restore-store-steps` mounts one folder, read-only, by subpath: `.restore/restore_id`, which holds the open restore's id (the archive's SHA-256 alone, 0600 in a 0700 folder). It never mounts the whole volume: it runs as 7000, the owner of every archive and of the secrets a restore unpacks into `.restore/init`, so a read-only mount without the tools' group would still have let every store step and migration read them. The folder and the id are read only as 7000's alone (no group or other write bit, no link). When the record in `/state/restored` (loaded) names that id, `init stores-for-restore` runs no step and exits 0. `bp restore stores` ends the restore with one rename of `.restore` (the id inside it goes with it), then removes what it renamed; a kill after the rename leaves no restore open, and the next `restore-begin` or backup removes the renamed folder (`.restore.tmp.<pid>`, the unpacked parts, secrets included, until then). Any other loaded restore is refused (exit 8) as before. The two store modes (`firststart`, `restore-store-steps`) hold an exclusive `flock` on `/state/.lock` from before their second check to their exit; the kernel releases it when the runner ends, however it ends, and no step inherits it. A second runner exits 9 with one line and changes nothing.

### From the second and last review of Task 8.1

None is High. By the review rules each is recorded here, and the first two are fixed in a follow-up pull request with its own review. No container test of Task 8.1 had run when these were written.

Fixed in the follow-up pull request (review 2 follow-ups; `docs/plan.md`, Task 8.1, R8 to R12), no container test of it run:

- The first Medium: `init` refuses (exit 8) a restore of older data while its stores load, naming the command that finishes it; the restore's second phase waits for `pre-init` and `restore-store-steps`, not `init` (above, "The restore's second phase runs first start's steps without `init`").
- The second Medium: the record is bound to the newest change time of the `state` volume and of the archive's file volumes, not to first start's log alone; what that does not see is above, "The record of the backup sees only what user 7000 sees".
- The Low on owners: the `state` volume's root, `firststart/` and its log are refused unless they are user 7000's and writable by no one else.
- The Low on a fresh state volume: it must hold nothing but the empty folder `firststart`.
- The Low, unconfirmed, on containers that are not recreated: docs/backup.md, "Upgrades", says to run `docker compose --env-file images.lock down` (without `-v`) before the upgrade command, and why.

Fixed after review round 1 of those follow-ups (`docs/plan.md`, Task 8.1, R13 to R18, chosen on 2026-11-19 pending the owner's review), no container test of it run:

- The first Medium: the fingerprint reads change times alone; an entry whose modification time is set in the future no longer hides a later change.
- The second Medium: a second phase killed between recording the restore as loaded and removing `.restore` is finished by running `restore-stores` again (above, "The restore's second phase runs first start's steps without `init`").
- The Low on a killed record: the freshness check takes `.restored.tmp.<pid>` (a regular file) for what a killed restore left, and the restore removes it before it writes its record.
- The Low on two runners: the store modes take an exclusive lock on the state volume; a second runner refuses (exit 9).
- The Low on a forged time: a fingerprint later than the clock is refused when written and when read.
- The Low on a folder swapped for a link: the walk opens folders through directory descriptors and follows no link.

### From the second and last review of the Task 8.1 follow-ups

One High, fixed; four Low, of which one is closed by that fix and three are recorded here, not fixed (the choice made on 2026-11-19 pending the owner's review; `docs/plan.md`, Task 8.1, R19). No container test of it was run.

- **High, fixed.** `restore-store-steps` mounted the whole backups volume read-only. It runs as 7000, which owns every archive (0600) and, during the second phase, the unpacked secrets in `.restore/init/` (0600 in 0700), so the owner bits let every store step and migration it runs read every secret of the stack and every archive. It now mounts `.restore/restore_id` alone (above, "The restore's second phase runs first start's steps without `init`"); `tests/unit/test_compose_config.py` (`test_restore_store_steps_mounts_no_other_part_of_the_backups_volume`, three mutants) and `tests/container/test_upgrade.py` (from inside the container: no archive, no `.restore`, no record) pin it.
- **Low 2, closed by the fix above.** The record of the open restore was read with no owner or mode check, from a folder every tool one-shot can write. The id that replaces it is read only as 7000's alone, folder and file (`upgrade.open_restore_id`, which uses the same `_owned` rule as every file that decides what runs).
- **Low 3, recorded.** A clock stepped back (a VM resumed, an NTP correction) after entries of the data were written leaves change times later than the clock. `bp upgrade begin` then refuses to write a record ("later than the clock") and says to start the upgrade again, which refuses the same way until real time passes those change times. It fails closed, but the instruction does not say that the clock is behind the data or by how much. Unconfirmed, not run. What would close it: the message names the newest change time and the clock, and `docs/backup.md` says to wait or set the clock right.
- **Low 4, recorded.** `bin/init` checks that `/state/.lock` is no link, then opens it: a link swapped in between is followed. `bpversion lock` refuses anything but a regular file of 7000's, so the swap can make the lock another regular file of 7000's (`/state/version`, say), which is opened for append, written nothing and locked; a link to a path that does not exist makes an empty file there, as 7000, where 7000 can write. Only a writer of `/state` as 7000 can race this, and such a writer can change the data directly. What would close it: `bpversion lock 9 PATH` compares the descriptor's device and inode with `lstat(PATH)` and refuses a link.
- **Low 5, recorded.** `exec 9>>"$LOCK" || die 5 ...`: under dash a failed redirection of the special built-in `exec` ends the shell at once (exit 2, dash's own message), so `die` is never reached. The subshell probe before it catches a read-only state volume (exit 5, one line); a failure between the probe and the `exec` (out of file descriptors, a volume remounted read-only) still exits 2 with dash's message. What would close it: open the lock in Python and pass the descriptor, or document exit 2.

Still open:

- **Medium, unconfirmed.** "Go back" loads the archive through the newer release's Postgres and Qdrant. If a release changes a store's major version, the older release's server may refuse the volume it then finds. No release has changed a store image yet. Until one does, the "Go back" steps hold; the release that changes a store image must refuse a go-back restore or load the stores with the older images.
- **Low.** `written_by` in an archive's manifest is not authenticated: a hand-edited manifest can claim this release wrote any older archive. The archive comes from the owner, so this is not a privilege boundary, but the restore's message says more than it proves.
- **Low.** On older data `pre-init` needs only the read-only `/state` mount, yet it has init's mounts and groups (the whole `secrets` volume read-write, 15 groups).

### From the review of the fix for the follow-ups' High finding

The review passed: the High is closed. The Low and unconfirmed items below are recorded here and fixed in a later pull request. No container test of the fix had run when they were written.

- **Low, unconfirmed.** `.restore` and the backups volume's root are 2770 without a sticky bit, and several restore one-shots carry group 7020 with the volume writable (restore-postgres, restore-qdrant, restore-stores-postgres). Code running in one of them could replace `.restore/restore_id` with a link to `init` (or `.restore` with a link to `.`). If Docker's volume subpath follows a link that stays inside the volume, `restore-store-steps` would then see the unpacked secrets as 7000. Nothing in a normal second phase checks what was mounted. What would close it: `stores-for-restore` refuses unless `/restore-id` is a 0700 folder of 7000's holding exactly `sha256`, and `.restore` and the volume root become sticky (3770).
- **Low.** restore-begin keeps an existing `restore_id` folder of 7000's and only resets its mode, so anything else inside it (a temporary file left by a killed write) stays and is mounted; the docstring, plan R19 and a test step say the folder is made anew.
- **Low.** The owner check used for the id folder and file rejects only group and other write bits; other-read and other-execute pass. The id is not a secret.
- **Low.** `restore-stores` with no restore open, or after a kill that came after the rename, now stops on compose's own mount error instead of the one-line "phase one ... not complete"; the docs explain this only for "Go back". A kill after the rename leaves `.restore.tmp.<pid>`, which holds the unpacked secrets, until the next backup or restore-begin; neither `bp status` nor `bp doctor` reports it.
- **Low.** The container check that `restore-store-steps` sees no archive and no `.restore` has not run yet and has no case for a planted link; the compose unit test and its four mutants pin the mount's shape.

### From the review of the merge of Task 8.2's new head into Task 8.1 (7e7b2d1)

The review passed. These Low findings stay open:

- **Low (tests).** The test harness's `compose_verb` skips only leading `--profile <name>` pairs written as two words. A `--profile=upgrade` written as one word, or another global option before the verb (`--progress`, `--ansi`, `--parallel`, `--env-file`, `-f`), is read as the verb, and the command then runs without the explicit test subnets. No current caller does this.
- **Low (docs).** The claude-install comment in compose.yaml says init gives the empty claude-code volume its owner. pre-init mounts it first on a fresh install. The result is the same, because both images pre-create the folder with that owner.
- **Low (tests).** The stack-18 half of `test_the_upgrade_command_is_addressed_as_up_is` passes without the fix too. Only its fresh-project half tests the fix.

### From the review of the merge of Task 8.1's new head into the follow-ups (614882a)

The review passed. These Low findings stay open:

- **Low (tests).** The exemption from "every service of up waits for init" is a hard-coded name set (`CREDENTIAL_FREE = {"egress"}`). It does not inspect the service. Today it is safe because egress's environment and mounts are pinned exactly elsewhere.
- **Low (tests).** No committed mutant shows that an egress with a volume is flagged again.
- **Low (tests).** The go-back test makes no claim either way about whether egress is running. This is intended under the owner's ruling of 2026-11-20.

### From the review of Task 8.2's merge-train merge (fd2541d, pull request 49)

The review passed. Its Low findings are recorded here, at the top of the stack, so that pull request 49's tested head stays unchanged:

- **Low.** The backup table's reason for not saving `approval-decisions` assumes the workspace's side of Task 5.2, which this build does not have yet. Today only bphome, init and doctor mount that volume. The reviewer checked `home/bphome/approvals.py` and found not saving it sound: decisions are bound to their request's id and hash.
- **Low.** Restore checks that only the volumes it saves are empty. A `none` volume such as `approval-decisions` (also `valkey-data` and `state`) is not checked, so old decisions can sit beside a restored `bphome-data`. They cannot take effect again. docs/backup.md says "all volumes empty".
- **Low (tests, pre-existing).** `tests/unit/test_backup_table.py` still skips rows with no target, and the init, workspace and backup rows. A service whose row is `none -` and that writes `work`, `secrets` or `backups` is not caught there.
- **Low (docs, pre-existing).** The comment on the `backups` volume in compose.yaml says init mounts it read-only. Init does not; doctor does.

### From the reviews of the merge-train merges of Task 8.1 (e8e4851, pull request 53) and of the follow-ups (9bcda16 and a76f67a, pull request 56)

Both reviews passed. These Low findings are recorded here, at the top of the stack:

- **Low (pull request 53).** In Task 8.1 without the follow-ups, the pre-upgrade record is only the size and mtime of `firststart/log`, so it cannot see a write by a long-running container. An older bphome can write `approval-decisions` after the record. That is acceptable: the archive does not contain that volume, and docs/backup.md records it as not saved. The follow-ups widen the record to the state volume and the archive's file volumes.
- **Low (pull request 53).** pre-init now also mounts `approval-decisions` read-only, through the block it shares with init. uid 7000 is not in group 7108, so the 0750 root gives it nothing it can read.
- **Low (pull request 53, tests).** No test pins every container that mounts `approval-decisions`, as one does for `claude-code`. The goldens and the rule that pre-init and init are twins still catch a change.
- **Low (pull request 56, docs).** SECURITY.md and docs/backup.md list what the fingerprint does not cover as "Postgres, Qdrant, the secrets, Valkey". They do not name `approval-decisions` or `claude-code`, which it does not cover either.
- **Unconfirmed (pull request 56).** The review ran without a shell. It judged from the tree that the pinned-store Low was fixed, not lost; the lane confirmed this in d4e8c5e's diff.

### From the reviews of the train-3 heads of pull requests 49 and 53 (62bc411 and bfaf12c)

Both reviews passed. Their Low findings are recorded here, at the top of the stack, so that the tested heads of 49 and 53 stay unchanged:

- **Low (pull request 49, tests).** `restore_group_violations` compares only each writer's primary gid, and it skips services with profiles. That is enough today: `workspace` is the only non-profiled read-write mount of `work`.
- **Low (pull request 49, not run).** The container round-trip assertions for the terminal's 7400:7400 files have only been py_compiled. They seed through `compose exec` into `workspace`, which test stacks start amber by design. Train 3's suite is their first run.
- **Low (pull request 49, tests).** The mutant `restore-workspace-drops-7400` is killed by the `RESTORE_GROUPS` equality alone. The writer loop is proven by the other mutant.
- **Low (pull request 53, not confirmed).** Inside `workspace`, bp is a member of 7401, 7108 and 7014, so it can move a file in `/work` to one of those groups. restore-workspace does not hold them, so a restore refuses such a file. docs/backup.md and SECURITY.md already say so.
- **Low (pull request 53).** The pre-upgrade backup leaves out `claude-config`, `workspace-home` and `approval-requests`. They are "not saved" rows, so no backup holds them. That is harmless while `lib/migrations/` has no step that rewrites them.

### From the review of the follow-ups on the train-3 base (bfaf12c..99dd2e1)

The review passed. These Low findings stay open:

- **Low (docs).** The fingerprint walk runs as uid 7000, which is not in `work`'s group 7300, so almost everything the terminal writes in `/work` is outside the fingerprint. Neither docs/backup.md nor this file says so for the terminal.
- **Low (docs).** The lists of what the fingerprint does not cover name only Postgres, Qdrant, the secrets and Valkey. They leave out `claude-config`, `workspace-home`, `approval-requests` and the other "not saved" volumes.
- **Low.** In `bin/init`, the comment says no step inherits fd 9, but after `exec 9>>"$LOCK"` the second `stores_gate` and the `rebind` call start `$PYTHON` without `9>&-`. These calls run to completion one after another, so the lock still dies with its holder.
- **Low (tests).** The egress exemption still keys on the name (`CREDENTIAL_FREE`) plus "no volumes". workspace and project-state are not exempt; both wait for init.
- **Low, not run.** `test_go_back_while_the_stores_load_starts_nothing_on_the_data` has never run on the train's stack. With `workspace` and `claude-install` present, its check that only the expected services are running may need them in `NO_DATA`.

### From train 3's container run (2026-11-21)

**A resume runs the upgrade command with the stack's services still running.** (Medium, fixed in the instructions; no container test of it run yet.)

- File: `images/init/rootfs/opt/bp/bin/init` (`DOWN_COMMAND`, the failure line of a migration, the stale refusal of `backup_gate`); docs/backup.md, "Upgrades", "Older data" and "When a migration fails"; `tests/unit/test_migrations.py`; `tests/container/test_upgrade.py` (`test_resume_with_a_stale_record_takes_a_second_backup`).
- The limit: after first start fails, the services that wait only for `init` keep running. When the record of the backup is stale at the resume, the upgrade command takes a second backup. Those services can write a file volume of the archive after `pre-upgrade-begin` takes its fingerprint (for example, a SQLite journal at a volume's root). `init` then finds the new record stale too and refuses with exit 8 on every rerun. The record can be stale because first start was killed, or because something changed `/state`. The one-shots cannot stop other containers: they have no Docker socket, and giving them one would hand root on the host to the backup.
- The fix: first start's failure line and `init`'s stale refusal both name `docker compose --env-file images.lock down` before the upgrade command. This is the step docs/backup.md already asks for before the first attempt. The backup and `init`'s check then see data that nothing writes.
- What would close it fully: a check that refuses to take the backup while a writer of a covered volume runs. The one-shots cannot see other containers, so that needs each volume's owner one-shot to report it.

## Known limitations (Go modules of the front image's Caddy)

Dependabot's open alerts on `build/caddy/go.mod` were cleared on 2026-11-21 with patch or minor bumps of modules published at least 14 days before (docs/base-images.md, decision D2). On 2026-11-29 `go.opentelemetry.io/otel/sdk/log` moved from v0.22.0 to v1.47.0 (Dependabot alert 6, GHSA-q7gw-24fr-5p69; published 2026-10-02), the v0 to v1 move outside the patch-or-minor rule, taken on the owner's ruling. On 2026-12-30 the alerts on the OTLP exporters (11 to 29) were fixed with v1.48.0 and v0.24.0, published 2026-12-03. One module stays at an affected version, because no fix is inside those rules.

**go-jose v3 v3.0.5 stays in the Caddy binary.** (Dependabot alerts 2 (High), 3 and 4: GHSA-mgcc-cww5-fp2q, GHSA-4w3g-jfj2-cw2q, GHSA-vvm8-gf78-28g4.)

- File: `build/caddy/go.mod` (`github.com/go-jose/go-jose/v3 v3.0.5 // indirect`).
- The limit: the three advisories are a CPU denial of service when a JWK holding an RSA key is parsed (`JSONWebKey.UnmarshalJSON`, through `rawJSONWebKey.rsaPrivateKey`), a panic when a JWE is decrypted with a CBC-HMAC algorithm (`cbcAEAD.Open`, through `JSONWebEncryption.Decrypt`), and a stack overflow when deeply nested JSON is parsed (go-jose's `json.Unmarshal`, through `ParseSigned` and the other parsers). No v3 release fixes them; v4 does. The only importer is `go.step.sm/crypto/jose` (`go mod why -m github.com/go-jose/go-jose/v3`: main, `caddy/v2/modules/standard`, `modules/caddypki`, `smallstep/certificates/authority`, `go.step.sm/crypto/jose`). `go.step.sm/crypto` v0.92.0 (2026-11-05) moves to v4, but `smallstep/certificates` v0.30.2, its newest release and the one Caddy 2.11.7 requires, does not compile with it (`go build`: `CompactSerialize undefined` in `authority/provisioner/aws.go:293`, `unknown field Audience` in `azure.go:293` and `oidc.go:219`).
- Why accepted: the vulnerable code runs only in Caddy's PKI and ACME server, which the shipped config never loads. `caddy adapt` of `images/front/rootfs/etc/caddy/Caddyfile` gives one app, `http`, with no `acme_server`, `pki` or `tls` (and `admin off`, `auto_https off`). govulncheck v1.9.0 has no entry for these advisories (vuln.go.dev, modified 2026-11-11), so it was run with a local database of three entries that name the functions above (`govulncheck -db file:///vulndb -format json ./...` in `build/caddy`). Its call graph does not reach the JWK and CBC-HMAC functions. It reaches the JSON parser (`ParseSigned`, `json.Unmarshal`), and the example trace it gives (one per symbol, not every path) is `caddypki/acmeserver.(*Handler).Provision` -> `caddypki.(*CA).NewAuthority` -> `certificates/authority.NewEmbedded` -> `newLinkedCAClient` -> `go.step.sm/crypto/jose.ParseSigned`. `caddytls.(*InternalIssuer).Issue` (`tls internal`, `modules/caddytls/internalissuer.go:108`) enters the same `NewAuthority` chain. The last call runs only with a linked-CA token (`authority/authority.go:377`, `EnableAdmin && linkedCAToken != ""`), which no Caddy 2.11.7 module sets (no `LinkedCAToken` or `EnableAdmin` in its source). Either way the chain needs an `acme_server`, `pki` or `tls internal` config, and the shipped one has none.
- What would close it: a `smallstep/certificates` release built on `go.step.sm/crypto` v0.92.0 or later (go-jose v4), taken by a Caddy release or by `build/caddy/go.mod` once it cools.
- Checked 2026-11-29: `smallstep/certificates` has no release after v0.30.2 (proxy.golang.org `@latest`). Its untagged commit `cddde30af36e` (2026-11-05, "Update crypto that includes go-jose v4") does build with Caddy 2.11.7 under Go 1.26.10 and drops go-jose v3 from the binary (`go get github.com/smallstep/certificates@cddde30af36e`, then `go mod tidy`; every module dated on or before 2026-11-14), but it is not a release, and against this `go.mod` it moves 17 other modules and adds one (among them `go.step.sm/crypto` v0.92.0, go-jose v4 v4.1.9, grpc v1.85.0 and google.golang.org/api v0.310.0, and `cloud.google.com/go/auth` to an untagged commit too), so it is outside the patch-or-minor rule and is not taken without the owner's ruling.

## Known limitations (vendor images: Postgres, Qdrant and Valkey, 2026-12-22)

**The three store images carry known HIGH findings that a newer package would fix, and Postgres one CRITICAL.**

- File: `compose.yaml` (`pgvector/pgvector:0.8.7-pg16-trixie`, `qdrant/qdrant:v1.20.2-unprivileged`, `valkey/valkey:8.1.12-alpine3.24`, each by its publisher's digest).
- The limit, by trivy on 2026-12-22 (fixable HIGH and CRITICAL; a package is counted once per finding):

| Image | Before v1.0.7 | Now | What is left |
|---|---|---|---|
| Postgres | 171 (13 CRITICAL) | 101 (1 CRITICAL) | 30 in `gosu` (Go's standard library), 56 in the Kerberos libraries, 15 in the Debian base |
| Qdrant | 45 | 37 | 25 in the web page's packages (`tar`, `react-router`), 12 in the Debian base |
| Valkey | 18 | 9 | `busybox` |

- The CRITICAL one is CVE-2025-68121, in the TLS code of `gosu`. The image's start script runs `gosu` only when the container starts as root, and this stack starts it as user 999, so it does not run.
- The Kerberos libraries are loaded by Postgres. They serve sign-in by GSSAPI, which this stack does not set up; that no request can reach them is not proven.
- Qdrant 1.20.3 is past the waiting period too, and is not used: Qdrant 1.20.0, which v1.0.6 runs, does not start on data 1.20.3 has written, so nobody could go back (docs/backup.md, "Go back"). Its own security fixes are therefore missing here. They concern crashes by crafted requests or snapshots, access to its gRPC storage API, certificate checks and settings for snapshots fetched from a URL, a memory error after a failed resize, and payloads in its log.
- **Leave `host-stores` off unless you need it.** Whoever turns it on (docs/install.md) opens Qdrant 1.20.2, without those fixes, to every program on the host that can reach `127.0.0.1`.
- Why accepted: these are the newest patch versions that have passed the 14-day waiting period and from which the way back works. Each store runs without root, without capabilities, on a read-only root, and only on the stack's internal network, with no published port unless the owner turns on `host-stores`.
- What would close it: the publishers' next images, once they have passed the waiting period.

## Process limits

Owner's ruling 2026-11-20: "Limit workspace + claude-install (Recommended)". [docs/m4-test-rules.md](docs/m4-test-rules.md) ("Release-one rulings") has the tests; the container test is written and not yet run.

**Only the terminal and the installer have a process limit.**

- File: `compose.yaml` (`pids_limit` on `workspace` and `claude-install`); `tests/unit/test_compose_config.py` (`pids_limit_violations`); `tests/container/test_pids_limit.py`.
- The limit: `workspace` has `pids_limit: 2048`. It runs the untrusted agent as `bp`, so a fork loop there stops at 2048 tasks in that container (fork fails with EAGAIN) and cannot take the host's or the stack's process table; the rest of the stack stays up. `claude-install` has `pids_limit: 512`. That is a conservative value, not measured at the install's peak: container suite m44full1 sampled `docker stats` every 20 s and saw at most 3 tasks in 7 samples for the service and 1 for its one-off runs (`_handoff/2026-11-17/installer/pids-peaks-m44full1.tsv`), which is too thin to size it, because a short spike of the install could fall between two samples and the test stacks scale the service to 0, so the real download did not run there. Task 10.2's clean-machine run takes the measurement. No other service has a limit: the stack services (the stores, the Python and Node services, the home app, front, egress) run thread pools whose size follows the host's CPU count, so a fixed limit sized on one machine could stop one of them on a machine with more CPUs. The one-shot tools of Tasks 8.1 and 8.2 (backup, restore, status, doctor and the upgrade gates) have no limit either: each runs one short job and exits. A fork loop in one of them is not contained by a limit of its own; each runs only the stack's own code, as its own uid.
- Why accepted: the agent's container is the one where code nobody reviewed runs, and the installer's limit is generous for one download and one unpack.
- What would close it: limits for the stack services sized from a measurement on the largest host the release supports, and the installer's own value from Task 10.2's measurement.

## Known limitations (Task 4.6: the release runbook)

`docs/release-runbook.md` used its two review rounds (`runbook-46`). Round 2's findings, one Medium and five Low, are fixed in the commit after it, which no third round has reviewed (review cap). They are listed here as that cap asks.

**The runbook's fixes after round 2 were not reviewed again.**

- File: `docs/release-runbook.md`. The changes:
  - Rows G6 to G7: bp's settings backup is never overwritten on a re-run, each tamper writes through `/tmp/s.json`, and there is a "stop anywhere" restore line.
  - Row G3: the value's alphabet leaves out D, I, M, O, X and Y.
  - G7's restore is on one line in a code block.
  - Smaller changes: the wording "at the end of step 4", row 6.4's evidence, and one Claude Code behaviour is marked.
- The limit: these lines are read by the author and by the owner's run only.
- Why accepted: they are documentation for a manual run, not code. Each fix removes a way the runbook could lose bp's settings or fail a row while the guards work. The first signed-in run checks them.
- A narrow fresh check of those fixes (`runbook-46-post`) found one more way to lose bp's settings. A backup left by an abandoned run would be put back over bp's newer settings in a later run. That is fixed in the next commit:
  - G6 now refuses to start while a backup exists, and says what to do;
  - the stop line removes the backup;
  - the temporary file lives in bp's own config directory.
  The check's six Lows are fixed with it.
- A second narrow check (`runbook-46-postB`) found that the STOP branch left the choice to the owner's guess about dates. A wrong guess could delete the only good copy. Now G6's setup decides from what the settings contain:
  - it always saves the current file first;
  - if this runbook's tampering is still in it, it puts the copy back; otherwise it sets the old copy aside;
  - nothing in G6 to G7 deletes a copy, except G7's last line after a restore.
  The stop line comes before the setup block.
- A third narrow check (`runbook-46-postC`) found that the stop line still overwrote the settings without checking them. A fourth (`runbook-46-postD`) found that the rows' tamper lines bypassed the checks. Every write to bp's settings in G6 to G7 now goes through one helper script that the owner writes (`/data/claude/.smoke-g6`: `setup`, `stop`, `tamper '<filter>'`, `end`). The helper:
  - restores only over a tampered or invalid file (an empty file counts as invalid);
  - saves the file it replaces first;
  - tampers only from a copy that equals the settings or when the settings are already tampered;
  - sets aside, never deletes, a copy that differs from the settings.
  Residual, documented in the runbook: bp's own `disableAllHooks: true` is taken for tampering. The helper prints a `CHECK:` line and keeps the file.
- What would close it: the first Task 4.6 run, recorded in `docs/release-checklist.md`, or a fresh review of the next change to the runbook.
