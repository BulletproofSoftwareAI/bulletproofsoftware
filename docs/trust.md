# Trust between the front door and each service's own login (plan Task 3.4)

Written 2026-11-17, on branch `task/3.5-lights` (base `2906b8a`). This is a record, not a
build: no trust between the front door and a service is built on this branch, because none of
the three services is in the stack yet. Line numbers are those of this branch at that commit.

Plan Task 3.4 gives three options per service, in this order:

1. use the service's existing trusted-proxy or header option, accepting only from the front door;
2. otherwise add one in the service's own repo (released and locked);
3. otherwise have setup set the service's own login to the admin credentials, and let the home
   page sign the user in.

## Per service

| Service | In the stack on this branch | A login of its own | Option |
|---|---|---|---|
| bpcd portal (component `compliance`) | No. `components.lock:35-41` locks it for `python-services` and `workspace`; `compose.yaml` has no service for it, `images/python-services/rootfs/opt/bp/services/` holds only `a2a-gateway`, `bphome`, `event-router`, and `build/components/` has no script for it. Plan Task 2.3 is not built. | Not read in the compliance repo. `docs/design.md:254` says it has a password and TOTP; `docs/plan.md:635` says a trusted-front-door login may have to be added there. | To decide when the service lands (Task 2.3). Reason: the choice between 1 and 2 depends on whether the locked release has a trusted-header option, which is a fact of the compliance repo at the commit that gets locked then; if it has none, option 3 also decides whether setup shows a second QR code (`docs/plan.md:752`). |
| memory dashboard (component `memory`) | No. `components.lock:101-107` locks it (dashboard in `python-services`); no compose service, no service directory, no build script. Plan Task 2.2 is not built on this branch. | Not read in the memory repo. `docs/dashboard.md:67` says "Cookie login only" and that a read token or trusted header would be new; `docs/design.md:254` says a password hash. | To decide when the service lands (Task 2.2). Reason: by those two documents it has no trusted-header option today, so it is option 2 (a change in the memory repo, released and locked) or option 3; which one is a decision about that repo's next release. |
| docs-portal (component `docs-portal`) | No. `components.lock:64-69` locks it for `python-services`; no compose service, no service directory, no build script. Plan Task 2.10 is not built on this branch. | Not read in the docs-portal repo. `docs/design.md:254` says a token; `docs/plan.md:681` says `DOCS_PORTAL_TOKEN` is generated. | To decide when the service lands (Task 2.10). Reason: a generated token that the front door could add on the way in would be a fourth shape (the front door holds the service's credential), which the plan's three options do not name; that needs the owner's call once the service's real login is read. |

The economics and codehardener dashboards are release two (plan Revision 9, `docs/plan.md:763`)
and are not in the stack either.

No service with a login of its own is in the stack and routed on this branch. The paths
`/memory`, `/compliance` and `/docs` are answered by the home app itself, with "Not installed in
this build" (`home/bphome/app.py:124-134`, `ABSENT`), not by those services.

## What already holds today

These are the parts of the trust that do not depend on a service, each with where it is and the
test that pins it.

- **No client can send a header that only Caddy sets.** `request_header -X-Bp-*` is the first
  statement of the one `route` block, before any matcher or upstream
  (`images/front/rootfs/etc/caddy/Caddyfile:85`). Caddy then sets `X-Bp-Client-Ip` itself on every
  request it sends to the home app (`Caddyfile:107`, `:120`, `:128`, `:138`, `:148`, `:157`).
  Pinned offline by `tests/unit/test_front_routes.py::test_every_request_goes_through_the_gate_in_order`
  and `::test_caddy_sends_exactly_the_home_routes_to_bphome`. A trust header for a service
  must take a name under `X-Bp-`, so that this one statement covers it.
- **`/auth/*` is not routable from outside.** `@auth path /auth/*` answers 404 in Caddy
  (`Caddyfile:98-99`); the home app answers `/auth/check` and `/auth/ready` only as Caddy's
  `forward_auth` sub-requests. Container test `tests/container/test_gate.py::test_auth_paths_not_routable`
  (not run in this lane).
- **The home app's pages are behind the session gate.** Everything that is not matched earlier
  goes through `forward_auth ... uri /auth/check` (`Caddyfile:146-149`), which answers 302 `/setup`
  until setup is complete and 302 `/login` without a session (`home/bphome/gate.py:126-136`). The
  home app applies the same rule itself on the exact path, whatever Caddy matched
  (`gate.py:159-185`, `GateMiddleware`), so the gate does not rest on Caddy alone.
- **Only the front door reaches a service.** Every upstream is a container's stack-gateway relay
  on `:8180`, which lets in only the names of its `BP_GATEWAY_ALLOW` (`compose.yaml:348`, `:365`,
  `:384`): for `bphome` that is `front` alone. "Accepting only from 127.0.0.1" in the plan's option
  1 was written for one container; since plan Revision 8 it reads "accepting only from `front`",
  and the relay's allow list is where that is enforced.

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

- **The session gate does not cover every routed path.** These are routed without a session:
  `/healthz` and `/static/*` (`Caddyfile:144-152`), `/setup`, `/login`, `/logout`
  (`Caddyfile:154-165`; the home app checks each post itself), `/healthz/front` (Caddy's own
  answer), and the two token-only service APIs: `/api/event-router/*` (`Caddyfile:167-179`) and
  the keyed `/api/a2a-gateway/` routes (`Caddyfile:181-193`). The two token-only APIs ask
  `/auth/ready` (setup is complete), not `/auth/check`, and then rely on the service's own token
  or `X-API-Key`. That is by design for machine clients. Caddy answers event-router's two
  token-free routes, `/metrics` and `/static/*`, with its own 404 (`Caddyfile:173-174`); its
  `/health` and a2a-gateway's keyed routes are still reached without a session (`SECURITY.md`,
  "Service APIs and the sign-in"). The four other service APIs are signed-in ones (owner's
  ruling of 2026-11-19): `/api/runtime-security/*` (`Caddyfile:195-205`),
  `/api/metrics-engine/*` (`Caddyfile:207-219`), `/api/docs-portal/*` (`Caddyfile:221-231`) and
  compliance's `/api/compliance/readyz` and `/api/compliance/v1/summary` (`Caddyfile:233-246`)
  ask `/auth/check`, so a request needs the admin's session (302 `/login` without one) and then
  the service's own token. A new service must ask `/auth/check`, as these four do, or be routed
  under the final `forward_auth /auth/check` block, not copied from the two token-only blocks,
  if the home login is to be what protects it.
- **No trust header exists yet.** Caddy sets no header that says who is signed in; `/auth/check`
  answers 204 with no identity. The first service that takes option 1 or 2 adds that header
  (`copy_headers` of the `forward_auth` block) and its two tests,
  `test_<svc>_reachable_after_home_login_without_second_login` and
  `test_<svc>_rejects_forged_header_from_outside`.

- **The terminal's container is a client of the front door.** `workspace` and `front` share the
  `agent` network, so the agent in the terminal can open `front:8080` without a session and try
  the sign-in form, under a failed sign-in limit of its own address (SECURITY.md). It holds no
  session, no cookie and no secret of the home app.

## Not read

The compliance, memory and docs-portal repositories were not read for this record. Every
statement above about a service's own login is quoted from this repository's documents and is
marked so.
