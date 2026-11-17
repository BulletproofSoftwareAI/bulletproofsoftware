# Milestone 3: test rules that changed, and why

For the pull requests of Milestone 3 (setup and one login). Each rule below changed because the
slice changed what it describes; none is relaxed silently. The binding spec is
`_handoff/2026-11-17/installer/spec-m3-setup-login.md`. File
`tests/unit/test_compose_config.py` unless named.

## Slice S1 (Task 3.0): the front door is two containers

`front` runs Caddy alone (uid 7200, no s6, no Python app, no secret, no volume). The home app is
`bphome`, a service of the `-python-services` image under `stack-gateway` (uid 7108), reached by
`front` only, through its relay on `bphome:8180`.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `SERVICES` (also `test_compose_golden.py`) | no `bphome` | `bphome` added | Spec section 3: the home app gets its own container. |
| `SECRET_DIRS` | `"front": "bphome"` | `"bphome": "bphome"`; `front` has no row | The probe credentials follow the home app. Caddy reads no secret, so `front` mounts none. |
| `test_stores_only_on_internal_network` | `front` on `edge`, `internal`, `work` | `front` on `edge`, `internal`; `bphome` on `internal`, `work` | Only the home app asks the exporter. The published container leaves the `work` network; `bphome` is not on `edge` in this slice (S2..S6 decide that). |
| `test_work_network_joins_only_front_and_workspace` | `front` and `workspace` | renamed `test_work_network_joins_only_bphome_and_workspace`; `bphome` and `workspace` | As above. The set is the same size. |
| `test_only_the_s6_run_tmpfs_is_exec` | only `front`'s `/run` (uid 7200, 0700) was exec | renamed `test_no_tmpfs_is_exec`; no tmpfs in the stack is exec, `front` has `tmpfs: [/tmp]` and `init: true` like every service container | No s6 is left, so the one exec exception is gone. Stricter. |
| `SERVICE_UIDS`, `LOOPBACK_PORTS` | event-router, a2a-gateway | plus `bphome`: 7108, 8001 | `bphome` is a service container and falls under every per-service rule (user, group 7005 for its secrets, `BP_SERVICE`, `BP_GATEWAY_FORWARD: "8180:8001"`). |
| `REACH` | `event-router: [front, a2a-gateway]`, `a2a-gateway: [front]` | `event-router: [front, bphome, a2a-gateway]`, `a2a-gateway: [front, bphome]`, `bphome: [front]` | The lights are read from the home app's container now, so each gateway must also answer `bphome`; `front` stays because Caddy proxies `/api/*`. `bphome` answers `front` alone. |
| `SERVICE_NETWORKS` (new table used by `test_one_service_per_container`) | every service container on `internal` only | `bphome` on `internal` and `work`; the others unchanged | The home app is the exporter's one caller. |
| `test_one_service_per_container` | a service container mounts its secret directory and its own data volume | `bphome` may also mount `state`, checked in full by `test_bphome_mounts_only_the_first_start_markers_read_only` | The first-start markers moved with the home app. No other container gets the allowance. |
| `DEPENDS` | `front: {init: completed, firststart: completed}` | `bphome: {init: completed, firststart: completed}`; `front: {init: completed, bphome: healthy}` | The spec's S1 compose block. The front door still opens only after first start, now through `bphome`'s wait. firststart's waiters are `{bphome}`. |
| `test_front_mounts_only_the_first_start_markers_read_only` | `front` mounted `state` by subpath `firststart`, read-only | renamed `test_bphome_mounts_only_the_first_start_markers_read_only`; the same mount on `bphome`, and `front` has no `volumes` key | The reader of the markers is the home app. |
| `test_state_volume_has_one_writer_and_the_init_image_owns_it` | the marker directory's reader was `front` | the reader is `bphome` | As above. |
| Mutants `front-health-missing`, `front-health-cmd-true` | anchored on the old healthcheck comment (`collector is running.`) | anchored on `container's own job. /healthz stays the whole stack's answer.`; new `bphome-health-exit-0`; `front-state-*` mutants renamed `bphome-state-*` and applied to `bphome`'s block | The comment text changed with the block; each long-running block keeps its own mutant. `FRONT_TEST` in `test_compose_golden.py` moved the same way. |
| The goldens (`tests/unit/golden/compose-commands*.json`) | `front` with the exec `/run`, the secrets and state mounts, three networks | `front`: `init: true`, `tmpfs: [/tmp]`, two networks, no volumes; new `bphome` block; allow lists; `workspace` `BP_STATE_ALLOW: bphome` | Regenerated with `regen.py --i-reviewed-the-diff` in the commit of the compose change, after a key-by-key reading of the diff: no key changed outside `front`, `bphome`, the two allow lists, `workspace`'s environment and event-router's build contexts. |
| `tests/unit/test_bphome.py` light counts | 8 lights | 9: `bphome` ("Dashboard") before `front` | One light per long-running container (plan Revision 8, call 6). |
| `tests/unit/test_bphome.py::test_healthz_is_the_whole_stack_and_healthz_front_is_the_front` and the two `test_healthz_front_fails_*` | the app answered `/healthz/front` with the collector's state | renamed `..._healthz_home_is_the_home_app`, `test_healthz_home_fails_*`; the app answers `/healthz/home` (`bphome: ok: ...`, `bphome: the collector stopped`) and `/healthz/front` is 404 in the app | `/healthz/front` is Caddy's own answer now; the home app's check has its own route, which Caddy does not route. |
| `tests/unit/test_bphome.py` probe sources | `front`'s light read the app's own state; every gateway read on `<svc>:8099` | `probes.SELF == "bphome"` reads its own gateway on `127.0.0.1:8099`; `front`'s light reads `front:8080/healthz/front` (`probes.FRONT_HEALTH`) | A container cannot be sure of resolving its own name through the allow list, and loopback is always allowed; `front` has no gateway, so its light asks Caddy. |
| `tests/unit/test_front_routes.py` | `@home` held the app's routes and `/healthz/front`, proxied to `127.0.0.1:8001` | `@home` is exactly `app.FRONT_ROUTES` plus `/static/*`, proxied to `bphome:8180`; no `127.0.0.1` or `:8001` left in the Caddyfile | The route follows the container. `app.ROUTES` stays the list of everything the app serves (it now includes `/healthz/home`); `FRONT_ROUTES` is the part Caddy sends. |
| `tests/unit/test_bphome_look.py` `DOCKERFILE` | `images/front/Dockerfile` | `images/python-services/Dockerfile` | The fonts are built into the image that carries the home app. Same assertions. |
| `tests/unit/test_python_services_runtime.py` services table | two rows | plus `bphome 7108` | The image creates every user from the table. |
| `tests/unit/test_bphome_band.py::test_the_band_carries_no_token` | its paths included `/healthz/front` | `/healthz/home` | The route's new name. |
| `tests/container/test_home.py::test_front_runs_caddy_and_bphome_under_s6_as_7200` | s6 as PID 1, two longruns, one uid | `test_front_runs_caddy_alone_as_7200` (docker-init, one caddy, uid 7200, one listener `:8080`, no s6 path, app, secret or state) and `test_bphome_runs_under_its_gateway_as_7108` (docker-init, stack-gateway, the app; group 7005; listeners 8001 on loopback, 8180, 8099; the gateway restarts a killed app) | The split itself. |
| `tests/container/test_home.py` lights and direct requests | 8 lights; direct requests to `127.0.0.1:8001` ran in `front` | 9 lights; they run in `bphome`; `/healthz/front` is `front: ok: caddy answers` | As the offline rules. |
| `tests/container/test_first_start.py::test_first_start_resumes_after_kill` | `front` left Created; a hand start of `front` never gives `/healthz` 200 | `bphome` and `front` left Created; a hand start of both never gives 200, with the first-start reason | Same assertion, both containers of the front door. |
| `tests/container/test_first_start.py::test_front_cannot_start_before_first_start_has_run` | Docker refuses to start `front` (missing subpath) | renamed `test_bphome_cannot_start_before_first_start_has_run`: Docker refuses `bphome`; `front`, started by hand, answers 502 for `/healthz` and `/` and 200 for `/healthz/front` | The subpath mount moved. A hand-started `front` now opens 8080 before first start; nothing behind it answers the home routes. See "Limit" below. |
| `tests/container/test_images.py` | `front` entrypoint `/init`, the s6 bundle listing, s6-overlay's version, fonts under `/opt/bp/home` in `front` | `front` entrypoint is Caddy's command line; nothing of s6 or the home app is found in `front`; the run script, launcher, venv, app and fonts are in `python-services` | The image contents moved. The s6-overlay version check is gone because no image ships it. |
| `tests/container/test_event_router.py`, `test_a2a_gateway.py` refusal lines | `(allowed: front, a2a-gateway and loopback)`, `(allowed: front and loopback)` | `(allowed: front, bphome, a2a-gateway and loopback)`, `(allowed: front, bphome and loopback)` | `REACH` above. |
| `tests/container/test_event_router.py::test_healthz_services_reports_the_one_service_from_front` | asked from `front` | renamed `..._to_the_home_app`; asked from `bphome`; `LIGHTS = 9` | The reader is the home app's container. |
| `tests/container/test_probe_credentials.py` | probes and the `/secrets` listing ran in `front`, groups `7200 7005` | they run in `bphome`, groups `7108 7005`; `front` has no `/secrets` and only group 7200 | `SECRET_DIRS` above. |
| `tests/container/test_project_band.py::test_the_exporter_answers_front_only` | `front` got 200 with the token; event-router could not resolve the name | renamed `test_the_exporter_answers_bphome_only`; `bphome` gets 200; event-router and `front` cannot resolve the name; `test_home_cannot_read_work` covers `bphome` too | The `work` network's members. |

### Added

- `test_the_exporter_allows_only_bphome`: `workspace`'s environment is exactly
  `BP_STATE_ALLOW: bphome`.
- `tests/unit/test_front_home_split.py`: `test_front_image_is_caddy_alone`,
  `test_front_health_check_needs_no_home_app`, `test_bphome_service_files`,
  `test_bphome_is_built_into_the_python_services_image`,
  `test_bphome_check_green_only_while_the_home_app_answers`,
  `test_bphome_check_and_app_have_one_fixed_endpoint` (step A review 5's rule: the check has one
  constant `ENDPOINT`, and the tests reach a fake through a copy with that line replaced),
  `test_bphome_relay_probe_asks_the_home_app_s_own_line`.
- `tests/unit/test_front_routes.py::test_caddy_answers_healthz_front_itself`: GET and HEAD get
  200 from Caddy with no upstream, any other method 405, and the route is not in `@home`.
- `tests/unit/test_bphome.py::test_home_shows_bphome`: the "Dashboard" light, its fix line, and
  the stale-page fix line names `bphome`.
- `tests/container/test_home.py::test_bphome_reachable_only_through_front`: event-router,
  a2a-gateway and workspace get no answer from `bphome:8180`; `bphome:8001` is refused for
  everyone, `front` included; `/healthz/home` is 404 through the front door.

### Seen failing before the code

Commit f396f65 holds the offline tests alone: 45 failed against the unchanged code. The
implementation and the goldens are in cff4fcd. The container tests (351bef4) were edited and
parsed; they need a running stack and were not run in this lane.

### Limit

Before S1 a hand `docker start` of `front` on a stack whose first start never ran was refused
by Docker (the missing subpath). Now it starts: Caddy opens 8080, answers `/healthz/front`, and
relays `/api/event-router/*` and the a2a-gateway routes to services that check their own key.
The home routes answer 502 and `/healthz` is never 200, which
`test_bphome_cannot_start_before_first_start_has_run` pins. Compose's own `up` still waits
(`front` waits for `bphome` healthy, `bphome` for first start).

## Task 3.1 (spec slice S5, without sessions): setup-only mode and first-start progress

Until setup is complete (an admin record on the new `bphome-data` volume, and every first-start
step marked done) the home app answers `/setup`, `/healthz`, its own `/healthz/home` and the
static files, and nothing else. `bphome` and `front` no longer wait for `firststart`: they start
beside it and `/setup` shows its progress. Caddy asks the home app before it relays anything
(`forward_auth` to `/auth/check`, or to `/auth/ready` for the service API routes). There is no
sign-in yet (Task 3.2) and no setup form (Task 3.3): the harness completes setup by writing the
record.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `DEPENDS` (`tests/unit/test_compose_config.py`), `test_dependencies` | `bphome: {init: completed, firststart: completed}`; firststart's waiters `{bphome}` | `bphome: {init: completed}`; firststart's waiters are the empty set; `front` unchanged (`init` completed, `bphome` healthy) | Spec 2.2 "Early start": the progress page must answer while first start runs. What kept a half-initialised stack closed was the start order; now it is the home app's gate, which also holds for a container started by hand. |
| `VOLUMES`, `test_bphome_mounts_only_the_first_start_markers_read_only`, the goldens | 7 volumes; `bphome` mounts its secrets and the markers | plus `bphome-data`: `bphome` mounts it read-write at `/data/bphome`, `init` read-only at `/mnt/volumes/bphome-data`; rows in `volume-owners` (7108:7108 0700) and `volume-mounts` | Spec 2.3 "Volume": the admin record needs a place only the home app writes. The goldens were regenerated with `regen.py --i-reviewed-the-diff` after reading the diff: only `bphome`'s `depends_on` (no `firststart`), the two mounts and the volume changed. |
| `test_state_volume_has_one_writer_and_the_init_image_owns_it` | the init image pre-makes `/state` | also `/mnt/volumes/state/firststart` (7000:7000, 0755), after the mount points | Spec open call 6: `bphome` mounts that subpath before firststart has made it, so Docker's copy-up at init's first mount must (verified, `docs/base-images.md` "The gate"). |
| `tests/unit/test_bphome.py::test_every_service_has_a_light` (the `EXEMPT` check) | each one-shot is waited for with `service_completed_successfully` by some service | each has `restart: "no"` and no health check; every other service waits for `init` to complete; `firststart` is the init image with the one command `stores` | Nothing built so far waits for `firststart` any more. The exemption is still a rule about one-shots, stated without the waiter. |
| `/healthz` body (`test_healthz_is_the_whole_stack_...`, `test_healthz_is_not_200_until_first_start_is_complete`, `test_bphome_a2a_gateway.py`, and in `tests/container`: `test_home.py`, `test_event_router.py`, `test_a2a_gateway.py`, `test_first_start.py`) | 503 with a first line and one `name: word: reason` line per light that is not healthy | 503 with the first line only: the count and the names | Spec open call 10: the route is open before setup and without a session. Each test now reads the reason where it still is: the System page (offline) or the light on the page (container). `lights.HEALTHZ_WORDS` went with the lines. |
| The `home` fixture of `tests/unit/test_bphome.py` (used by the band and a2a-gateway tests), `test_no_private_mockup_strings.py::rendered_pages` | `create_app(collector, ...)` served every page | the app gets `gate=open_gate(tmp_path)`: an admin record written by `Store.publish_admin` and both markers | The pages are served only once setup is complete. Without it every page these tests read would be an empty 302, and they would pass on nothing; `rendered_pages` now also fails on an empty page and scans `/setup`. |
| `tests/unit/test_front_routes.py` | `@home` held the home routes, `/static/*` and `/healthz`; blocks were found by text | the whole site is one `route` block, pinned statement by statement, in order (`test_every_request_goes_through_the_gate_in_order`); `@open` is `/healthz /static/* /setup`, `@home` the pages; every request to `bphome:8180` sets `X-Bp-Client-Ip`; `/api/event-router/*` is a `route` with `forward_auth` first, not `handle_path` | Spec 2.2 "Caddy, in order". The order is the rule, so the test reads the order. |
| `tests/unit/test_a2a_gateway_runtime.py::test_caddy_routes_only_the_key_checked_gateway_api_and_only_with_a_key` | the keyed block, then `handle /api/a2a-gateway/* { respond 404 }` | the keyed block starts with `forward_auth` to `/auth/ready`; the prefix's own catch-all is gone: other paths under it reach the site's last statements (`/auth/check`, then 404) | Spec 2.1: "anything else" is 404 only after the gate, so a client is not told what exists before setup. After setup the answer is the same 404. |
| `compose_harness.one_shot_services` | services waited for with `service_completed_successfully` | those, and services with `restart: "no"` | Otherwise `stack_problems` would call the exited `firststart` a stopped long-running service and `wait_healthy` would never return. |
| `compose_harness.Stack.fetch` (and `request`, `http`) | followed redirects | returns a 3xx as it is (status and `Location`) | The gate's redirect is what the tests assert. No test relied on a redirect being followed: the app had none. |
| `compose_harness.Stack.wait_healthy` | waits for `/healthz` 200 and every container as it should be | the same, then (default `setup=True`) `complete_setup()` and `GET /` 200 | Every existing container test reads a page after `wait_healthy`. Tests about the gate pass `setup=False`. |
| `SEED_VOLUMES` | `work`, `state` | plus `bphome-data` (`/data/bphome`, as 7108:7108) | `complete_setup` writes `admin.json` (0400) through the seed container, from stdin, with `store.py`'s own serialiser. |
| `tests/container/test_first_start.py::test_first_start_resumes_after_kill` | `up` exits 1, `bphome` and `front` stay Created; a hand start never gives `/healthz` 200, with the first-start reason in its body | `up` returns with `bphome`, `front` and `event-router` running while the step blocks; `/setup` shows "1 of 2 steps done" with the Qdrant step "Waiting"; every page is 302 `/setup`, the event-router route 503, `/healthz` never 200 and names `first-start`; the same after the kill; the next `up` completes | The front door runs during first start by design (spec D16). "`up` exits 1" is gone because no container waits for firststart; what the test protects, that a half-initialised stack serves nothing, is asserted directly. |
| `tests/container/test_first_start.py::test_bphome_cannot_start_before_first_start_has_run` | Docker refuses to start `bphome` (missing subpath); `front` alone answers 502 | renamed `test_home_starts_before_first_start_completes`: with firststart not even created, a hand start of `bphome`, `event-router` and `front` works; the marker directory is there (7000:7000 0755, empty); `/setup` shows "0 of 2"; `/healthz` 503; pages 302; the API route 503 | The limit recorded for slice S1 is closed: nothing is relayed before setup is complete, because Caddy asks `/auth/ready` first. |
| `tests/container/test_home.py::test_bphome_runs_under_its_gateway_as_7108` | mounts `/secrets/bphome`, `/state/firststart`, both read-only | plus `/data/bphome`, writable, 7108:7108 0700, holding `admin.json` 0400 | The new volume. |

### Added

- `tests/unit/test_bphome_gate.py`: `test_all_paths_redirect_to_setup_before_complete` (six ways
  of being short of complete; every route, 36 odd spellings, GET and HEAD, forged
  `X-Forwarded-Uri`/`-Method`: 302 `/setup` with no body; write methods 405),
  `test_setup_complete_opens_the_routes` (the other half, and nothing is cached),
  `test_the_default_gate_is_the_real_data_directory_and_markers` (no gate argument means closed),
  `test_setup_shows_progress`, `test_setup_progress_without_a_marker_directory`,
  `test_corrupt_admin_record_closes_everything` (six kinds of damage),
  `test_static_files_are_open_only_when_the_mount_serves_them`,
  `test_static_gate_refuses_a_link_out_of_the_folder`,
  `test_auth_answers_never_depend_on_request_headers`, `test_healthz_from_outside_is_one_line`.
  Requests go straight to the ASGI app, so no client library tidies a path first.
- `tests/unit/test_front_routes.py`: `test_the_open_paths_are_the_gate_s_own`,
  `test_the_gate_statements_can_fail`.
- `tests/unit/test_compose_config.py`: `test_bphome_data_has_one_writer_and_both_images_premake_it`,
  the rule `bphome-data` and four mutants (`bphome-data-init-read-write`, `-read-only`,
  `-on-front`, `-undeclared-extra`).
- `tests/unit/test_compose_harness.py`: `test_the_test_admin_record_is_the_home_app_s_own_format`,
  `test_complete_setup_and_wait_healthy`, `test_fetch_and_raw_do_not_follow_a_redirect`.
- `tests/container/test_gate.py` (not run in this lane): the same
  `test_all_paths_redirect_to_setup_before_complete` through Caddy, `test_setup_shows_progress`,
  `test_api_paths_closed_until_setup`, `test_unknown_host_refused`,
  `test_auth_paths_not_routable`, `test_home_enforces_the_gate_without_caddy`.

### Seen failing before the code

The first commit of the task (d5aeb00) holds the offline tests alone. Against the code before
it, six of the ten test modules it touches or feeds do not import (`bphome.gate`, `bphome.store`
names in the harness, `open_gate`), so pytest reports 6 errors and runs nothing of them. Because
an import error says little about each test, three mutations of the finished code were also run
by hand: the middleware letting everything through (16 of the 20 tests in `test_bphome_gate.py`
fail), `/auth/ready` answering 204 always (14 fail), and the Host check moved after the open
routes in the Caddyfile (2 of the 7 tests in `test_front_routes.py` fail).

### Not in this task

No sign-in, session, cookie, POST route or CSRF (Task 3.2); no setup form (Task 3.3: `/setup`
says "Not installed in this build" for it); no reset command (the sentence on `/setup` for a
record that cannot be read names it; nothing else does). After setup `/setup` answers 303 `/`,
not the spec's `/login`, until `/login` exists.

## Task 3.2 (spec slice S4's sign-in half and the session half of S5): sign-in

Once setup is complete every page needs a session. `GET /login` serves the sign-in form (the
admin password and a 6-digit code), `POST /login` checks both and answers one sentence for
every wrong mix, `POST /logout` ends the session. The session key is a new generated secret,
`bphome session-key`. The library of slice S2 (`auth`, `totp`, `sessions`, `csrf`, `ratelimit`,
`audit`, `store`) is wired to these routes; `tests/unit/test_bphome_auth.py` is unchanged.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_bphome.py::test_home_is_read_only`, `app.ReadOnly` | every path answers GET and HEAD only | the same, and a POST on exactly `/setup`, `/login`, `/logout` (`app.FORM_METHODS`, by the exact path; `/logout` takes POST only); `/LOGIN`, `/login/`, `//login` and every other path still answer 405 | Spec 2.2 (b), deviation D14: sign-in needs a form. The exception is three exact paths, pinned as a table. |
| `CSP` (`test_bphome.py`, `tests/container/test_browser.py`) | `form-action 'none'` | `form-action 'self'` | D14: the forms post to this origin. A form that posts anywhere else is still blocked. |
| `test_pages_have_no_inline_script_style_form_or_action` | no `<form>`, no `<input>`, one button (the theme switch) | exactly one form, the sign-out control in the rail (`<form method="post" action="/logout" class="signout">`, one hidden `csrf` input, the button "Sign out"), then the theme switch | Spec 2.3 "Logout". Everything else in the test is unchanged (no inline script or style, no other tag). |
| `tests/unit/test_bphome_look.py::test_templates_carry_one_script_file_and_one_button` | one script, one button in all templates | renamed `..._and_only_the_named_forms`: a table `FORMS` names every form by template with its buttons (`base.html`: sign-out; `login.html`: "Sign in"); each form posts to `/setup`, `/login` or `/logout`, carries one `csrf` field, and every visible input has a label and an `autocomplete` attribute; the only button outside a form is the theme switch | The brief's rule: the allowed forms and buttons are named exactly, so an added one fails. |
| The `home` fixture, `World` (`test_bphome_gate.py`), `rendered_pages` (`test_no_private_mockup_strings.py`) | a client without a cookie read every page | the client carries a session issued by the app's own table (`session_of`, `signed_in`), and the app gets a cheap argon2 hasher through `create_app(hasher=...)`; `rendered_pages` also reads `/login`, asks without following redirects, and fails if a page it scans is the sign-in form | Without a session every page is 302 `/login`; the test client follows redirects, so these tests would have read the sign-in page and passed on it. |
| `test_bphome_gate.py::test_setup_complete_opens_the_routes` | routes 200 after setup; `/setup` 303 `/` | renamed `test_setup_complete_unlocks_routes` (the plan's name): 200 with a session, 302 `/login` without one or with a forged cookie, for every route and odd spelling; `/auth/check` 204 with a session, 302 `/login` without; `/auth/ready` 204 either way; `/setup` 303 `/login` | Spec S5. `/auth/ready` guards the service API, which has its own tokens, so it asks for setup, not for a session. |
| `test_all_paths_redirect_to_setup_before_complete` (offline and `tests/container/test_gate.py`) | every write method 405 | the same, except `POST /login`, which is 403 "This form expired..." without this origin's token and signs nobody in; `/logout` is 405 for GET and 302 `/setup` for a POST | `/login` is open so that it can be reached without a session. Before setup its GET is 302 `/setup` and its POST answers as for a wrong password (no oracle for "is there an admin"). |
| `test_auth_answers_never_depend_on_request_headers` | the gate's one Location is `SETUP_PATH`; `session_allows` exists | every `redirect` in `gate.py` returns `SETUP_PATH`, `LOGIN_PATH` or `None` (read from the syntax tree); every `location` in `app.py` is one of four constants; no form field is called `next` | Two redirects now. Spec review focus "Open redirect". |
| `tests/unit/test_front_routes.py` | `@open` was `/healthz /static/* /setup`, GET and HEAD; 5 requests to `bphome:8180` | `@open` is `/healthz /static/*`; a new `@forms` block, `/setup /login /logout`, passes GET, HEAD and POST and is the only statement that names POST; 6 requests | Brief: Caddy passes POST on those three paths only. `/logout` is relayed without `forward_auth` first: the home app's own gate asks for the session there (measuring whether `forward_auth` leaves a POST body for the next handler needs a running Caddy). |
| `test_compose_config.py::test_bphome_holds_only_probe_credentials` | no generated secret for `bphome` | renamed `test_bphome_holds_only_its_credentials`: exactly one, `bphome session-key`, copied to nobody | Spec 2.3 "Session key". |
| `compose_harness.TEST_ADMIN`, `Stack.complete_setup` | a fixed record whose hash is the hash of nothing | `new_admin()`: per stack, a random password hashed by `auth.Auth` with a small argon2 cost passed explicitly (`TEST_HASH_COST`), and a TOTP key; `Stack.login()` signs in through the real `POST /login` with a code from the harness's own RFC 6238 lines (`totp_code`, checked against the RFC's vectors) | Tests must sign in. The cost is written in the hash, so the running app's production hasher verifies it. |
| `Stack.http`, `request`, `fetch` | sent no cookie | send the session cookie of `login()` by default; `session=False` sends none; `raw` sends none unless `session=True` | Every existing container test reads a page after `wait_healthy`, which now also signs in. |
| `tests/container/test_browser.py`, `browser_probe.py` | no cookie; `ctx.cookies()` empty | the session cookie goes into the browser container as a file (`session.json`), never an argument; the only cookie afterwards is `bp_session`, HttpOnly | The pages need a session; the theme is still never a cookie. |
| `tests/container/test_home.py`, `test_probe_credentials.py` | `/secrets/bphome` lists four files | five, with `session-key` | The new secret. |

### Added

- `tests/unit/test_bphome_login.py` (requests go straight to the ASGI app): `test_login_requires_totp`,
  `test_rate_limit_after_5_failures`, `test_session_expires_after_12h`, `test_failed_login_logged`,
  `test_cookie_attributes`, `test_logout_ends_session`, `test_restart_ends_sessions`,
  `test_csrf_refused_cross_origin` (26 refused shapes), `test_forged_client_ip_header_ignored`,
  `test_home_enforces_sessions_without_caddy`, `test_no_secret_in_argv_environment_or_logs`, and
  `test_login_page_is_the_form_and_nothing_else`,
  `test_login_before_setup_goes_to_setup_and_tells_nothing`,
  `test_sign_in_always_lands_on_the_overview`, `test_form_body_is_read_whole_or_not_at_all`,
  `test_session_key_is_read_at_start_or_the_app_does_not_start`,
  `test_leftover_temp_files_are_swept_once_at_start`.
- `tests/unit/test_bphome_gate.py::test_api_paths_closed_until_setup`: the offline half of the
  container test of that name (the home app's `/auth/ready` in every state, and the Caddyfile's
  API routes asking it first).
- `tests/container/test_login.py` (not run in this lane): the same names through Caddy, plus
  `test_setup_complete_unlocks_routes` and `test_bphome_holds_only_its_credentials`.

### Seen failing before the code

The offline tests were written with the code, not before it, in one working tree. What was seen
to fail: with the session check not yet used by the tests, `test_bphome.py` failed at its first
page (302); `test_no_private_mockup_strings.py` passed while reading the sign-in page in place
of every page, which is why it now refuses that; the sign-in tests found two mistakes of their
own (a reused code) by failing.

### Not in this task

The setup form and the admin command (Task 3.3): until then an admin exists only when a test
seeds one. `/setup` with an admin record that cannot be read still answers 503 with its one
sentence (Task 3.1's choice, kept).
