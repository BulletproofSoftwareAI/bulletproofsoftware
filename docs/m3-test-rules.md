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
| `tests/container/test_first_start.py::test_first_start_resumes_after_kill` | `up` exits 1, `bphome` and `front` stay Created; a hand start never gives `/healthz` 200, with the first-start reason in its body | `bphome`, `front` and `event-router` run while the step blocks, and the `up` that started them (in the background) has not returned; `/setup` shows "1 of N steps done" (N the shipped steps, 4 since Tasks 2.2 and 2.10) with the Postgres step "Done" and every other step "Waiting"; every page is 302 `/setup`, the event-router route 503, `/healthz` never 200 and names `first-start`; after the kill the background `up` returns non-zero naming firststart, and the same holds, with `/healthz` naming `first-start, memory, memory-dashboard` (13 of 16: the two memory services were never started); the next `up` completes | The front door runs during first start by design (spec D16). "`up` exits 1" is gone because no container waits for firststart; what the test protects, that a half-initialised stack serves nothing, is asserted directly. Amended, owner ruling 2026-11-18 ("Amend D16 for memory"): with memory installed, `up` waits for first start (memory, memory-setup and memory-dashboard depend on firststart); D16's protection, front door up and only /setup served, is unchanged. The test runs that `up` in the background and asserts it has not returned while first start is blocked. |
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

## Task 3.3 (spec slices S4's setup half, S3's wiring and S6): the setup form and the admin command

`/setup`, once first start is done and nobody has set the stack up, is the setup form in two
steps (spec 2.5): `POST /setup` with `step=password` checks the password and the Ollama address
and answers step 2 with the new key, once; `step=code` makes the admin and signs in;
`step=restart` drops a setup in progress. `bphome` joins `edge` and gets `host.docker.internal`.
`/opt/bp/libexec/bphome-admin` has `ollama-url` and `reset`.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `test_stores_only_on_internal_network`, `SERVICE_NETWORKS` (`test_compose_config.py`), both compose goldens | `bphome` on `internal`, `work` | `bphome` on `edge`, `internal`, `work`, with `extra_hosts: ["host.docker.internal:host-gateway"]`; it still publishes and exposes nothing | Spec 2.5 "Ollama check": `edge` is the only network with a way out, and the check must reach the user's Ollama. What the check may reach is `ollama.py`'s rule (`test_ollama_check_refuses_reserved_and_stack_addresses`), not the network's. |
| `test_all_paths_redirect_to_setup_before_complete` (offline and container) | every write method on `/setup` 405 | PUT, PATCH, DELETE, OPTIONS 405 with `Allow: GET, HEAD, POST`; POST is 409 "First start has not finished." while first start runs or its markers are missing, and 403 "This form expired..." once the form is open and the post lacks this origin's token. No answer sets a cookie | Spec 2.2 (the 409) and 2.5. A post before first start is done must not make an admin. |
| `test_setup_shows_progress` (offline and container) | with both steps done `/setup` showed "2 of 2 steps done", both steps "Done" and "Not installed in this build", and no form | with both steps done `/setup` is the setup form: no step list, no refresh, `<form method="post" action="/setup" class="form">`. The container test waits for `data-setup="password"` and also asks for the 409 while a step is held | The spec's "2 of 2" page was the empty state of a form that now exists; a finished first start has nothing left to show. The step list is still on the progress page and on a corrupt record's page. |
| `test_bphome_look.py`, `FORMS` | `base.html` and `login.html` | also `setup_form.html` (the "Start again" form of an interrupted setup, and step 1, "Continue") and `setup_totp.html` (step 2, "Finish setup", and a small "Start again") | The new forms; each still posts to `/setup` and carries the hidden `csrf` field first. |
| `test_bphome_auth.py`, `ADDED_EVENTS` | one event beyond spec 2.4's list | two: `admin-reset` | Spec S6 asks for an audit line for reset and 2.4's list has no event for it. |
| `test_front_home_split.py`, the image's import check | `import argon2, cffi, bphome.app` and one hash | also `segno`, `bphome.admin`, `bphome.setupform`, one QR code drawn, and in the runtime stage the placeholder list read; `/opt/bp/libexec/bphome-admin` must be executable | The brief: extend the import check for `segno`. The app does not start without the placeholder list, so the image proves it is there. |
| `test_bphome_login.py::test_session_key_is_read_at_start_or_the_app_does_not_start` | `serve()` needed the session key | it also needs the placeholder list (`setupform.PLACEHOLDERS_FILE`), and without it exits 1 with one line | Setup must not accept a known default because a file is missing. |
| The image's "pip is still in the venv" check (`images/python-services/Dockerfile`; no rule changed) | the `-python-services` image had not built since slice S2 locked `argon2-cffi`: `cffi` ships `cffi/setuptools_ext.py`, and the check refuses any file named `setuptools*` | the builder stage removes that one file (and its `.pyc`) from the venv after `pip` is gone, and stops if the file is not where it was; the leftover checks are unchanged and excuse no name; `test_front_home_split.py` pins the line | Found by this lane's image build. Nothing at run time imports the file (it is a hook for building C extensions with setuptools); the import check hashes once with `argon2` afterwards. |
| `test_bphome_requirements.py::test_bphome_imports_only_locked_packages`, `IMPORT_NAMES` | six third-party imports | eight: `segno` and `markupsafe`, both already in `home/requirements.txt` with hashes | The QR code, and marking that one `<svg>` as trusted markup for the template (`app.py`, `code_page`); every other value on the page is still escaped. |
| `tests/build/test_measure.py::test_measure_stack_sets_every_attribute_the_harness_stack_sets` (no rule changed) | failed since the Task 3.2 commit: `Stack` had gained `admin`, `session`, `_last_step` | `build/measure.py` sets the three | Found by the whole offline run of the Task 3.2 commit, after it was made. |
| `compose_harness.py` | an admin only by seeding (`complete_setup`) | also `setup_through_form()` (the real form against the stub Ollama; the record is read back from the volume), `setup_step1`, `setup_step2`, `key_on`; `OLLAMA_STUB_FILE`, `OLLAMA_STUB_URL`, `OLLAMA_STUB_MODELS`. `wait_healthy()` still seeds, so the other container tests need no stub | Spec S5: the harness drives the real form. Seeding stays the default because only the setup tests need an Ollama. |
| `browser_probe.py`, `test_browser.py::inputs` | modes `check`, `shots`; `session.json` holds the session | a mode `setup`; `session.json` also holds the password the probe types | `test_qr_rendered_locally`. The password is a file, never an argument. |

### Added

- `tests/unit/test_bphome_setup.py` (requests go straight to the ASGI app; the form's Ollama
  check is the real `ollama.check` against the fake server of `test_bphome_ollama.py`):
  `test_setup_rejects_short_or_placeholder_password`, `test_setup_ollama_unreachable_message`
  and `test_setup_lists_missing_models_with_pull_command` (both through the form),
  `test_setup_twice_keeps_first_admin`, `test_two_browsers_race_one_admin`,
  `test_killed_setup_restarts_cleanly`, `test_totp_secret_shown_once`,
  `test_qr_rendered_locally` (the offline half: the inline `<svg>` is the one `segno` draws
  for the key on the page and refers to nothing), `test_no_secret_in_argv_environment_or_logs`
  (the setup half), `test_admin_ollama_url_runs_the_same_check`,
  `test_admin_reset_reopens_setup_and_ends_sessions`,
  `test_admin_command_reads_values_only_on_stdin`, and `test_setup_form_is_step_one`,
  `test_step_two_page_is_the_spec`, `test_setup_through_the_form_makes_the_admin_and_signs_in`,
  `test_wrong_code_has_five_tries`, `test_setup_in_progress_lasts_ten_minutes`,
  `test_pending_table_limits`, `test_setup_form_checks_origin_token_and_fields`,
  `test_setup_that_cannot_be_saved_makes_no_admin`,
  `test_admin_reset_that_cannot_be_recorded_removes_nothing`.
- `compose.ollama-stub.yaml`: the stub Ollama (`tests/container/ollama_stub.py`, run by the
  init image's Python) on `edge`. It mounts that one script from the checkout, read-only: a
  test override, never part of an install.
- `tests/container/test_setup.py` (not run in this lane): the same names through Caddy against
  the stub, and `tests/container/test_browser.py::test_qr_rendered_locally` in a browser.

### Seen failing before the code

The offline tests were again written with the code. What was seen to fail first: the nine
tests of Task 3.2's rules that the form changes (listed above) failed against the new routes
before they were updated; the new file's first run failed 13 of 21, each on a mistake of the
test (the brand mark is an `<svg>` too; Jinja2 writes an apostrophe as `&#39;`; a malformed
form is 403, not 400), not of the app. The import check of the image read `from bphome import
...` at the start of a line as a base image (`tests/build/test_measure.py` failed), so it
imports `bphome.setupform` instead.

### Choices the spec leaves open

- The spec's sentences are used word for word, including "1 models found." for one model.
- A wrong address is shown again in the form only as `ollama.parse_url` rewrote it; text that
  did not parse is not shown again (it may hold a credential), and a password never is.
- The fifth wrong code ends the setup in progress with "Setup timed out. Start again."
- A setup in progress is found by the `bp_csrf` cookie step 1 was posted with, and step 2 is
  bound to that cookie (no new one is set). In that browser "Start again", or the browser's own
  same-origin navigation to `/setup` (a reload, the back button, the address typed in), drops
  it; any other `GET` with that cookie keeps it, and another browser's `GET /setup` does not
  touch it. The rule is the `csrf.is_navigation` row of "Low findings of the two reviews"
  below, which replaced "a reload of `/setup` in that browser drops it".
- `reset` writes its audit line before it removes anything, and removes nothing when the line
  cannot be written. Both commands refuse to run as another user than the data directory's
  owner. The audit line a command writes is also the last line it prints.
- The lock around the admin record's `link` holds no `await`, so nothing can wait on it today;
  the write-once `link` is what decides a race. The lock stays, as the spec asks.

### Not in this task

No settings page (Task 3.6 is out). `/setup` with an admin record that cannot be read still
answers 503 with its one sentence; `bphome-admin reset` is the repair. The spec's build test
that stages the two components and compares the required models' names with their files
(`models.py` says why) is still not built. Task 3.5's Ollama light does not read `ollama.json`
yet.

## Fixes after the early review of Tasks 3.0 to 3.3

The review's findings 1, 3, 4 and 7 are fixed here. Findings 2 and 5 are not fixed in code:
`SECURITY.md`, "Known limitations (Milestone 3)", records them with the points release one
accepts.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_front_routes.py::test_every_request_goes_through_the_gate_in_order` | `request_body { max_size 8KB }` was the fourth statement of the site's one `route` block, so it covered every route | the statement is gone from the top; `handle @forms` (`/setup`, `/login`, `/logout`) holds it, after the method check and before the relay (`BODY_LIMIT`) | Review finding 1: the limit was written for the forms (the home app reads at most 8 KiB of one), and at the top it also cut every event, invoke and MCP request over 8 KB with a 413. `main` had no limit on the service API routes; they have none again. Not relaxed for the forms: the same statement, the same size, on the same three paths. |
| `test_the_gate_statements_can_fail` | moved `request_header -X-Bp-*` to before `request_body {` | moves it to before `@front_health path` (the same place: the third statement) | Its anchor was the statement that moved. |

### Added

- `tests/unit/test_front_routes.py::test_the_body_limit_covers_the_form_paths_only`: the limit is
  in `handle @forms` and nowhere else; neither statement that relays to a service's own gateway
  (`route @event_router`, `route @a2a_keyed`) holds one; the reader sees a limit put back at the
  top of the block.
- `tests/container/test_gate.py::test_api_bodies_have_no_front_door_limit` (not run in this
  lane): an event over 8 KiB posted to `/api/event-router/events/sync` gets event-router's own
  answer (401 without its token, routed with it), a keyed a2a-gateway request over 8 KiB gets
  the gateway's own refusal of a wrong key, and the same size on `/login` is still 413.
- `tests/unit/test_bphome_setup.py::test_setup_whose_step_cannot_be_recorded_is_still_complete`
  (review finding 3): the admin record is published and the used step's write then fails. The
  answer is 303 `/login` with no session, not "Setup could not be saved"; the audit line is
  `setup-complete`; the setup code and the one before it are refused at `/login` by the running
  app; the next code signs in and records its step.
- `test_killed_between_the_admin_record_and_the_step` (finding 3): the same disk state met by a
  new process. Setup is over and one admin exists. The test also pins the remainder that
  `auth.Auth.finish_enrollment` and `SECURITY.md` state: the new process accepts the setup code
  once more, with the password, and never twice.
- `test_step_two_gives_the_state_s_own_answer` (finding 4): the state changes while step 2 is
  handled. A record that cannot be read answers the 503 sentence with no audit line, unfinished
  first start the 409 with `setup-refused reason=first-start`, each byte for byte what a post of
  step 1 gets; neither is logged as `already-done` or sent to `/login`.

### Seen failing before the code

Each test was written first and run against the code before its fix: three tests of
`test_front_routes.py` failed against the old Caddyfile; the two finding 3 tests failed (the
first on the 503 notice, which has no `Location`); `test_step_two_gives_the_state_s_own_answer`
failed with 303 where it asks for 503. Its first draft changed the state before the post and
passed against the old code, because the route's first look at the state already answered; the
test now changes the state between the two looks, which is the path the finding names.

## Task 3.5: the Ollama light, and the lights that need it

`home/bphome/health.py`: a collector source, `ollama`, that reads the address in `ollama.json`
and runs the setup form's own check (`ollama.check`) on it every round; green, or amber with one
fix line, never red. `lights.NEEDS` is the table of lights that need another light; `health.finish`
(the last step of `app.view`) turns a light that is green on its own check amber, with the needed
light's fix line, while the needed light is amber. `health.collect()` is the plan's function, over
the same view. `collector.Source` may carry a cap of its own.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `test_bphome.py::test_every_service_has_a_light`, `expected_lights()` | the lights are the long-running compose services plus `first-start` | plus `ollama` (`OUTSIDE`), the one light whose `LightSpec.stack` is False; it is not a compose service | The plan: "Ollama gets its own light". It is the user's Ollama, outside the stack. |
| `/healthz` (`test_healthz_is_the_whole_stack_and_healthz_home_is_the_home_app`; new `test_healthz_is_the_stack_s_answer_and_does_not_count_the_ollama_light`) | 200 only when every light is green and fresh; the line counts every light | 200 only when every light of the stack (`LightSpec.stack`) is green and fresh by its own check; the line still says "N of 9 services healthy" and names stack lights only. The Ollama light, and a light that is amber only because it needs the Ollama, do not make it 503 | Review Focus 2: an Ollama outage degrades, it does not take the stack down. The harness's `wait_healthy()` waits for `/healthz` before any setup, when no Ollama address can be stored yet, and every seeded test stack has none: counting the light would make `/healthz` 503 for good there. No container test's `/healthz` line changes. |
| The pages' count (`test_checking_before_the_first_result`, `test_no_stale_as_live`, `test_amber_reads_degraded`) | "0 of 9 healthy", "8 of 9 healthy" | "0 of 10 healthy", "9 of 10 healthy": the page counts every light it shows, the Ollama light too, by the state it shows | The page shows ten lights. A dependent light that is amber counts as not healthy on the page, and as healthy for `/healthz`. |
| `test_home_shows_bphome`, the order of the lights | the last two are `bphome`, `front` | the last three are `bphome`, `front`, `ollama` | The light outside the stack comes last. |
| `test_default_sources_cover_every_light`, `test_every_service_light_reads_its_own_container`, `probes.OWN_PROBES` | six probes of their own; nine source keys | seven and ten: `ollama` (`health.ollama_source()`, on the home app's own data directory) | The new source. |
| The collector's cap (`test_a_source_may_have_a_cap_of_its_own`) | every source is cut off at 4 s and its lights turn red | a source may carry its own cap; only the Ollama source does (6 s). Its check keeps its own 5 s limit, the source gives up by itself at 5.5 s with amber, so the collector's red never applies to it. Every other source keeps 4 s | The brief: each check keeps a 5 s limit, and the Ollama light is never red. A round with an Ollama that hangs takes up to about 5.5 s instead of 4 s; the 10 s schedule and the 30 s stale rule are unchanged. |
| `tests/container/test_home.py`: `wait_all_healthy`, `test_light_red_when_service_stopped` (not run in this lane) | every light on the page reads "Healthy"; the page's lights are `LIGHT_NAMES` | every stack light reads "Healthy" and the Ollama light reads "Degraded", "not set yet" (an argument: "Healthy" in `test_lights.py`); the page's lights are `LIGHT_NAMES` and `ollama` | These stacks are set up by seeding the admin record, so no address is stored. |

### Added

- `tests/unit/test_bphome_health.py`: the light for each state
  (`test_ollama_light_is_green_when_it_answers_with_every_required_model`,
  `..._is_amber_with_the_pull_line_for_a_missing_model`, `..._is_amber_when_it_does_not_answer`,
  `..._is_amber_not_set_yet_without_a_stored_address`,
  `..._is_amber_when_the_stored_address_cannot_be_read`,
  `..._refuses_a_stored_file_the_reader_refuses`,
  `..._reads_the_largest_document_setup_can_write`); the setup check's defences on a stored
  address, with the real `ollama.check` and a connect that records
  (`test_the_light_runs_the_setup_check_itself`,
  `test_a_stored_loopback_or_stack_address_is_refused_not_fetched`,
  `test_a_stored_name_that_resolves_into_the_stack_is_refused_not_fetched`,
  `test_an_allowed_stored_address_is_connected_to_by_its_checked_address`);
  `test_a_failing_ollama_source_never_raises_out_of_the_collector`,
  `test_a_check_that_hangs_is_amber_within_its_limit_and_the_other_lights_are_filled`,
  `test_default_sources_fill_the_ollama_light_from_the_data_directory`; the page
  (`test_the_page_shows_the_fix_line_under_an_amber_ollama_light`); the dependent lights
  (`test_the_dependency_table_names_the_components_that_need_a_model`,
  `test_dependent_lights_turn_amber_with_the_ollama_fix_line`,
  `test_a_dependent_light_follows_only_an_amber_ollama_light`);
  `test_no_model_name_is_in_a_template_or_a_static_file`;
  `test_collect_is_the_page_s_lights_as_name_state_reason`.
- `tests/container/test_lights.py` (not run in this lane): `test_lights_all_green_after_setup`
  and `test_ollama_down_turns_amber_not_crash`. The stub lists every required model there,
  through an override the test writes at run time from `models.py`; no file of the repo names a
  model.

### Seen failing before the code

`test_bphome_health.py` and the changed rows of `test_bphome.py` were written before
`health.py`: the first run failed at collection (`LightSpec` had no `stack`). With the code, the
first run failed 4: two existing rules that the new light changes (the order of the last lights,
`OWN_PROBES`; both listed above) and two mistakes of the new tests (a resolver that gave the
stack's names the Ollama's address, so the check rightly refused it; a hanging thread that held
the test's event loop open for 10 s).

### Choices the brief leaves open

- `/healthz` does not count the Ollama light (the row above). The page does.
- Neither memory nor validation-gate is a service of `compose.yaml` on this branch, so
  `lights.NEEDS` has their two rows and no light to act on yet. The mechanism is tested offline
  with two existing lights put in the table; the container test checks every name of the table
  that has a light, which is none today.
- All the lights that need the Ollama follow the Ollama light as a whole: when one required
  model is missing, both rows turn amber with the same pull line, as the brief says ("the same
  fix line").
- A stored address that the form's rules refuse (`not-allowed`) is amber with the form's
  sentence and its reason category, and the fix line is `bphome-admin ollama-url`.
- `ollama.json` is read with a 128 KiB limit: the document holds every model name the check
  accepted (up to 500 names of 200 characters), more than the data directory's 8 KiB default.
- The fix lines name `bphome-admin ollama-url` and point to the README for the full
  `docker compose ... exec` line; none names a settings page (Revision 9, open call 12, option a).

### Not in this task

The container tests were not run. The lights of memory and validation-gate turn amber only once
those services are in the stack under those names. The check runs every 10 s against the user's
Ollama (one `GET /api/tags`); there is no slower schedule for it.

## Fixes after the first full container suite

The first full container suite on the milestone (head 79f6fc5) gave 4 failed, 108 passed. One
failure was the product; three were rules that Tasks 3.2 and 3.3 had made out of date and that
had not been run since.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_bphome.py::test_every_response_carries_the_strict_csp`, `app.REFERRER_POLICY` | `Referrer-Policy: no-referrer` on every response | `same-origin` | A product bug, seen by `tests/container/test_browser.py::test_qr_rendered_locally`: under `no-referrer` a browser sends `Origin: null` with a form post, also to the page's own origin (Fetch, "serializing a request origin"; measured on Chrome: `no-referrer` gives `Origin: null`, `same-origin` gives the page's origin). `csrf.check_origin` rightly refuses `null`, so `/setup`, `/login` and `/logout` answered 403 "This form expired" to every real browser. The harness's form path writes the `Origin` header itself and never met it. Not relaxed: the CSRF rule and its tests (`null` refused, also with `Sec-Fetch-Site`) are unchanged, and `same-origin` still sends no referrer to any other origin. `test_qr_rendered_locally` itself is unchanged. |
| `tests/container/test_home.py::test_bphome_runs_under_its_gateway_as_7108` | after the kill, waited 90 s for `/system` to answer 200 with the session of before the kill | waits (90 s, as before) for `/login` to answer 200 without a session; the gateway's child has a new pid; `/system` with the old session is 302 `/login`; a new sign-in; `/system` is 200 | The session table is in the home app's memory (Task 3.2, D9), so the old session ended with the killed process and the wait could never end. Start time is not the cause and the deadline is not raised: the form answered 2.0 s after the kill in the container (1 s of that is the gateway's restart delay), and offline the import takes 0.66 s, the argon2 stand-in hash 0.02 s, `Store.sweep` under 1 ms. Stricter: the test now also pins that a kill signs everyone out. |
| `test_home.py::test_home_is_read_only`, `direct` | `/openapi.json`, `/redoc`, `/docs/` asked directly at 127.0.0.1:8001 without a cookie: 404 | with the session: 404, through Caddy and directly; without one: 302 `/login`, through Caddy and directly. `direct(..., session=True)` sends the stack's session cookie (on stdin, never in the argv); its default sends none, as before | Since Task 3.2 the gate answers before routing: a client is told what exists only after it. Both cases are now stated. |
| `tests/container/test_probe_credentials.py::test_shared_secret_copies_match` | `healthcheck: ok: 16 secrets in place` (twice) | the count of the rows of init's `secrets`, `shared-secrets` and `derived-secrets` (`secrets_in_place`; at least 17) | Task 3.2 added `bphome session-key`: 9 generated, 7 copies and 1 derived are 17. The rows themselves are pinned by `tests/unit/test_compose_config.py`. |

### Seen

The four tests, run in the container on the three commits before this note: `4 passed`.

## Polish after the first screenshots (branch `task/m3-polish`)

Four small faults seen on the screenshots of 2026-11-17. Each row is a rule that changed with
its fix; each was seen failing before the fix. The container tests named here were updated in
step and run afterwards, on eceff95 from a fresh build: `tests/container/test_setup.py
test_login.py test_gate.py test_browser.py` printed "32 passed in 669.98s (0:11:09)" (the
handoff's log `dashboard/logs/polish-container.log`).

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_bphome_setup.py::test_setup_lists_missing_models_with_pull_command`, `::test_admin_ollama_url_runs_the_same_check`; `tests/container/test_setup.py`, `FOUND` | one model found reads "1 models found." (Task 3.3, "Choices the spec leaves open": the sentence word for word) | "1 model found."; 0 and every other count keep "models" ("0 models found.", "2 models found."); `OllamaReport.found_line` is pinned for 0, 1, 2 and 11 | The page and `bphome-admin ollama-url` said "1 models found." to anyone whose Ollama has one model. The sentence is still the spec's, with the noun in the number the count asks for; the word is chosen in `setupform.py` from the count alone, with no model name in it. That choice of Task 3.3 is replaced by this row. |
| `test_bphome_setup.py::test_setup_lists_missing_models_with_pull_command`; `tests/container/test_setup.py::test_setup_lists_missing_models_with_pull_command`, `::test_admin_ollama_url_runs_the_same_check` | "Run this on the machine that runs Ollama:" once before each missing model's command (twice for two) | the sentence once, then one `<p class="cmd"><code>ollama pull <model></code></p>` per missing model, in the table's order; no sentence when nothing is missing; `OllamaReport.lines()` (what `bphome-admin ollama-url` prints) the same: the sentence, then a line per model | The page and the command repeated the same sentence for every model. Each command is still its own code element and its own printed line, so each is copied alone. The Ollama light's fix line has its own sentence (`health.py`) and is unchanged. |
| `tests/unit/test_bphome_look.py::test_the_header_is_compact_below_820_px_with_or_without_the_navigation` (new); `test_bphome_login.py::test_login_page_is_the_form_and_nothing_else`, `test_bphome_setup.py::test_setup_form_is_step_one` | below 820 px the shell had one column and no rule for its rows; `.brand div{display:none}` on every page; `<aside class="rail">` on every page | the narrow shell is `grid-template-rows:auto 1fr`; a page without the navigation list has `<aside class="rail bare">`, and only below 820 px the bare rail shows the brand name (it may shorten with an ellipsis); the wide layout has no rule for `.bare` | At 400 px the sign-in and setup pages showed a tall empty block with only the logo and the theme switch. The shell is at least as tall as the window and its two rows shared the height a short page leaves, so the bar grew; a page with the navigation list hid it only by being longer than the window. The name was hidden to make room for the list, also where there is no list. No colour is added: the name uses `--ink` and `--ink-3` on `--surface`, pairs the contrast test has. Seen in Chromium (headless shell) at 320, 400 and 1440 px in both themes on the sign-in template rendered from the checkout, with the system fonts; no container test pins the rail, and none was changed. |
| `tests/unit/test_bphome_login.py::test_signed_in_admin_is_sent_home_from_the_open_forms` (new); `test_bphome_gate.py::test_setup_complete_unlocks_routes`, `test_bphome_setup.py::test_setup_through_the_form_makes_the_admin_and_signs_in`; `tests/container/test_gate.py::test_all_paths_redirect_to_setup_before_complete`, `test_login.py::test_setup_complete_unlocks_routes`, `test_setup.py::test_setup_twice_keeps_first_admin` | once setup is complete: `/setup` 303 `/login` and `GET /login` 200 with the form, with or without a session | with a live session of the current admin: `GET`/`HEAD /login` and any request to `/setup` are 303 `/` (the constant `AFTER_SIGN_IN`), no body, no cookie; a post to `/setup` still writes `setup-refused reason=already-done`. Without such a session (none, forged, spoiled, sent twice, signed out, expired) every answer is as before, and `POST /login` is unchanged | A signed-in admin who opened `/setup` was shown the sign-in form again. The spec (2.5, "After the record exists, `GET`/`POST /setup` → 303 `/login`"; 2.1 says only that bphome refuses `/setup` once setup is complete) does not speak of a request that is signed in, so this is a choice it leaves open. Not relaxed: nothing of the request chooses the address (`test_auth_answers_never_depend_on_request_headers` still finds only the four constants; a `next` in the query changes nothing), the decision is `gate.Access.session`, the one the pages use, and `/` with that session is 200, so there is no loop. The Caddyfile is unchanged: it relays `/setup` and `/login` to the home app without asking and passes its `Location` on. |

## Low findings of the two reviews (branch `task/m3-review-lows`)

The review of Milestone 3 passed the code with six Low findings, and the review of the page
fixes with four. Each row is a rule that changed with its fix; each new or changed offline test
was seen failing before the fix. No image was built and no container test was run on this
branch: a container test named here was edited to match and not run. The findings that are
recorded and not fixed are in `SECURITY.md`, "From the full review of Milestone 3".

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_front_routes.py::test_no_service_is_sent_the_browser_s_cookie` (new), `::test_every_request_goes_through_the_gate_in_order`, `::test_each_service_api_goes_to_its_own_gateway`; `test_bphome_gate.py::test_api_paths_closed_until_setup`; `test_a2a_gateway_runtime.py::test_caddy_routes_only_the_key_checked_gateway_api_and_only_with_a_key` | the relays to `event-router:8180` and `a2a-gateway:8180` were one line each and passed every request header on, `Cookie` included | each is `reverse_proxy <service>:8180 {` with `header_up -Cookie`; the word `Cookie` is in the Caddyfile's statements twice, in these two relays; the three relays to `bphome:8180` and the three `forward_auth` questions are unchanged | Review finding 1: a signed-in browser's request to a service API route carried `bp_session` and `bp_csrf` to that service, so a compromised event-router or a2a-gateway held a live admin session it could replay at `front:8080`. Each service checks its own token or key and never read the cookie. The home app's relays keep it (pages, forms and `/auth/check` read it); `/auth/ready` reads nothing of the request (`app.py`, `auth_ready` takes no request). Stricter, nothing relaxed. Pinned offline only: no container test observes the headers an upstream receives, and `caddy validate` runs in the `-front` image build, which was not run. |
| `tests/unit/test_bphome_setup.py::test_only_a_deliberate_restart_drops_a_setup_in_progress`, `::test_start_again_and_a_reload_drop_a_setup_in_progress` (both new), `::test_totp_secret_shown_once`; `tests/container/test_setup.py::test_totp_secret_shown_once` | any `GET` or `HEAD` of `/setup` with the `bp_csrf` cookie of a setup between its steps dropped that setup, answered "Setup was interrupted." and set a new cookie | the setup is dropped by "Start again" (a post with the form's token, as before) and by a `GET` whose headers are `Sec-Fetch-Mode: navigate`, `Sec-Fetch-Dest: document` and `Sec-Fetch-Site: same-origin` or `none`, each once (`csrf.is_navigation`). Any other `GET` or `HEAD` with that cookie gets the same page and leaves the setup as it is: no `Set-Cookie`, and its "Start again" carries the token of the cookie the request brought. The two tests of the name `test_totp_secret_shown_once` now send the three headers with their reload; the container one also asks once without them | Review finding 5: a cookie reaches every port of a host, so a page on another local port could cancel the owner's step 2 again and again with an image whose address is `/setup`. `Sec-Fetch-Site` is part of the rule because a window such a page opens is a top-level navigation too, and says `same-site`. A new cookie on the kept answer would have cancelled the setup just as well (the token of the page with the code is bound to the old one), so none is set. A browser that sends no Sec-Fetch header is not believed; it starts again with the button, and a setup nobody finishes ends after `setupform.PENDING_S` (600 s). The headers a real browser sends with a reload were not measured in a browser; if one sends something else, the reload keeps the setup and shows the button, which is the safe side. Not relaxed: the key is still on one answer only, and a kept setup shows none of it. The container test was edited and not run. |
| `tests/unit/test_bphome_health.py::test_security_md_names_the_light_s_request_and_its_interval` (new) | no test read `SECURITY.md`; its outbound-request entry said the `GET` goes out "at setup and when `bphome-admin ollama-url` runs", and the entry on the stack lookups that the check "runs only before setup or through `bphome-admin`" | the outbound-request entry names `home/bphome/health.py`, `ollama_source`, and "every 10 seconds" with the constant it is read from (`collector.INTERVAL_S`, which the test compares with the number in the text); the two older sentences are gone | Review finding 3: since Task 3.5 the Ollama light sends the same `GET /api/tags` to the stored address on every collector round, for as long as the container runs, and the owner is asked to accept the request as it is. A text only; no behaviour changed. |
| `tests/unit/test_bphome_setup.py::test_a_setup_that_loses_at_the_record_gets_the_one_answer_of_a_finished_setup` (new) | a step 2 whose record link is refused (`store.AlreadySetUp`), or whose used step cannot be written (`StepNotRecorded`), answered 303 `/login` whatever the request carried; every other "setup is over" answer went through `setup_over` | both branches return `setup_over(request)`: 303 `/` for a request with a live session of the current admin, 303 `/login` otherwise; the audit lines, the dropped setups and "no session is issued" are unchanged | Review of the page fixes, finding 1: two answers for one state, depending on which look at the state a losing request met. No reason was found for the two to differ. The new test pins the `AlreadySetUp` branch with and without a session (the record is published between step 2's look at the state and its link). For `StepNotRecorded` the session case cannot arise: the admin's id is made in the same call, so no session of theirs exists yet; its answer stays 303 `/login`, as `test_setup_whose_step_cannot_be_recorded_is_still_complete` pins. The Location is still one of the constants `test_auth_answers_never_depend_on_request_headers` finds. |
| `tests/unit/test_bphome_look.py::test_the_header_is_compact_below_820_px_with_or_without_the_navigation` | "the wide layout" was `CSS[:start] + CSS[start + len(narrow):]`, with `narrow` the block's inside only: the block's first line (25 characters) was dropped and the last 25 characters of the block and its closing brace were kept | the block is cut by its match's own start and end, so "wide" is the stylesheet without the whole 820 px block (its length is checked, and neither the block's inside nor `max-width:820px` is in it); a `.bare` or a `grid-template-rows` rule written before or after the block is seen in "wide" | Review of the page fixes, finding 3: the cut was at the wrong place. The rule the test states was already the intended one, and nothing in the stylesheet changed. Seen: the length check failed on the old cut; with the new cut the test passes, and fails when `.rail.bare .brand div{display:block}` is appended to `bphome.css` at the top level (the line was then removed). |

## A sign-in is for the admin record it verified (branch `task/m3-signin-binds-admin`)

An audit of the sign-in code returned one Medium finding: the password and the code were
checked against the admin record read at the start of an attempt, and the session was issued
for whatever record was there at the end. The row is the rule that changed with the fix; each
new test was seen failing before it. No existing test was changed. No image was built and no
container test was run or edited on this branch. What remains is in `SECURITY.md`, "From the
audit of the sign-in code".

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_bphome_login.py::test_a_sign_in_is_for_the_admin_it_verified_or_for_nobody`, `::test_a_sign_in_overtaken_by_a_reset_is_a_failed_sign_in`, `::test_the_route_issues_a_session_for_the_verified_admin_only`; `tests/unit/test_bphome_auth.py::test_a_step_is_used_up_for_one_admin_record_only` (all new) | `Auth.verify` answered yes or no; `totp.commit` wrote the used step whatever record was in the directory; `POST /login` then read the record again and issued the session for that one. With the record replaced in between (`bphome-admin reset`, then a new setup), the old admin's password and code gave a session of the new admin and wrote the old admin's step as the new admin's last one; with a reset alone the attempt was logged `login-ok`, cleared the address's count and wrote `totp-last-step` back into the directory the reset had emptied, and was answered 401 | `Auth.verify_admin` returns the admin id of the record it checked (`verify` is the same check as yes or no, unchanged for its callers) and `auth.SignIn` carries it as `admin_id`. `totp.commit(store, step, admin_id)` reads the record again under the lock that writes the step and writes only while the record with that id is there: no record, another id or an unreadable record is a refusal and nothing is written. `POST /login` issues the session for `result.admin_id` and only when the record the gate reads has that id. A refused attempt is a failed sign-in like any other: 401 with the one sentence, `login-failed reason=credentials`, one counted failure, no session | The finding. The step file is one per data directory, so the check is where the step is written and under the same lock: setup writes its first step with `totp.record_step`, under that lock and after its record is published, so a step written for the old record comes before the new record's first step, which replaces it, never after it. The record format and the step file's format are unchanged. Nothing is relaxed: one argon2 verification, one TOTP comparison and the read of the last step on every call, as `test_verify_runs_both_checks` pins unchanged; the record is read again only for an attempt that passed everything else. The tests replace the record at a fixed point inside one request (after `totp.match` returns in `Auth.verify_admin`, and after `sign_in` returns in the route), with no thread and no sleep. In the running app step 1 of a setup waits for the sign-in in flight (`one_sign_in`), so the whole replacement needs a setup begun before the reset; the reset alone needs nothing, and the tests pin the rule without leaning on that lock. |

## Low findings left open by the reviews (branch `task/m3-followups`)

The reviews of the two branches above passed the code and left Low findings open. Each row is a
rule that changed with its fix; each new or changed offline test was seen failing before the
fix, or, for a test that was itself the finding, seen failing on a spoiled input. No image was
built and no container test was run on this branch: a container test named here was edited to
match and not run. Two findings are recorded and not fixed, with the reason, in `SECURITY.md`:
"A setup that loses to another process has already replaced `ollama.json`" and "Any `GET` of a
form page replaces the `bp_csrf` cookie" (narrowed since by release-one blocker 0; its entry is now
"A navigation to a form page replaces the `bp_csrf` cookie").

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_bphome_setup.py::test_only_a_deliberate_restart_drops_a_setup_in_progress`, `::test_start_again_and_a_reload_drop_a_setup_in_progress`, `::test_totp_secret_shown_once`; `tests/container/test_setup.py::test_totp_secret_shown_once` | a `GET` of `/setup` that keeps a setup in progress (no navigation of the browser's own) answered the page of a setup that ended: "Setup was interrupted." and "The page with the authenticator code is shown once. Start again to get a new one." | the kept answer says "Setup is still open." and "Finish it on the page where you started it. Start again only if that page is lost." (`app.SETUP_STILL_OPEN`, `SETUP_STILL_OPEN_NEXT`); the two sentences of a setup that ended (`SETUP_INTERRUPTED`, `SETUP_INTERRUPTED_NEXT`) are only on the answer that dropped it, and neither answer holds the other's. Both sentences of each case are constants of `app.py`; the template holds none | Review of the Low fixes, finding 2: the page told the owner to start again while the page with the code still worked, and "Start again" then dropped a good setup. Nothing else changed: the kept answer still sets no cookie, shows no key, carries "Start again" with the token of the cookie the request brought, and keeps `data-setup="interrupted"` (the look of the one-button page; no test or style tells the two apart by it). The container test was edited and not run. |
| `tests/unit/test_bphome_look.py::test_the_header_is_compact_below_820_px_with_or_without_the_navigation` | the cut of the 820 px block was checked by a sum of lengths (`len(wide) + ... == len(CSS)`) that the pattern of `split` itself guarantees | the block is found a second time by plain search (`CSS.index` of its one opening line, then the first `\n}` after it), and `narrow` and `wide` must be exactly the inside and the rest that this search gives | Review of the Low fixes, finding 3: the length check could never fail. Seen on spoiled inputs, each then put back: with `split` cutting at the old wrong place the new check fails; with `.rail.bare .brand div{display:block}` appended to `bphome.css` at the top level the test fails (`.bare` is in "wide"); with a `split` that drops that rule from "wide" the injected-rule loop fails. The stylesheet is unchanged. |
| `tests/unit/test_front_routes.py::test_no_service_is_sent_the_browser_s_cookie` | "no `Cookie` removal in a `forward_auth` question or in a relay to the home app" looked only at statements with `bphome` inside their braces, so the top-level `forward_auth bphome:8180` (`/auth/check`), whose `bphome` is in its first line, was never looked at | the statement's first line and its inner lines are both read (`cookie_lines_to_home`), and the test spoils the Caddyfile's text itself: `header_up -Cookie` put into the top-level `/auth/check` block is found, and so is one in each of the three relays to the home app | Review of the Low fixes, finding 4: the line did less than its comment said; the count of the word `Cookie` (twice) covered the case, so nothing was unpinned. Seen: with the old filter the new spoiled-text check fails (`[] == ['header_up -Cookie']`); with the line added to the real Caddyfile the test fails at the count, and with the count taken out of the way it fails at the new line. The Caddyfile is unchanged. |
| `tests/unit/test_bphome_login.py::test_the_route_issues_a_session_for_the_verified_admin_only` (changed), `::test_login_ok_is_written_where_the_session_is_issued` (new); `tests/unit/test_bphome_auth.py`, `Stack.sign_in` | `auth.sign_in` ended every attempt itself: for a right password and code it cleared the address's count and wrote `login-ok`, and the route then looked at the record again. When the record had been replaced in between, the answer was the failed sign-in's 401 and the log said `login-ok`, the count was cleared and no failure was counted; the test pinned `["login-ok", "admin-reset"]` | `auth.sign_in` ends a locked or a wrong attempt as before, and for a right password and code only names the admin. `POST /login` ends that attempt where it looks at the record: `auth.accept_sign_in` (the count cleared, `login-ok`) and then the session, or `auth.refuse_sign_in` (one counted failure, `login-failed reason=credentials`) and the one 401 page. The test pins `["admin-reset", "login-failed reason=credentials"]`, one counted failure, the same page as a wrong password and no `login-ok` line at all; the new test pins that `auth.sign_in` alone writes and clears nothing, that the route writes `login-ok` before it issues the session, and that an `audit.log` that cannot be appended to gives 503 and no session | Review of the sign-in fix, Low 1: an attempt that gets no session is a failed sign-in in every respect, and `login-ok` is the line of an attempt that got a session. Not relaxed: `Auth.verify_admin` is untouched (one argon2 verification, one TOTP comparison and the read of the last step on every call, no early exit; `test_verify_runs_both_checks` unchanged), a locked address is still answered before any hash, and every wrong mix still gets the one answer. The record is looked at and the attempt ended with nothing awaited in between, on the event loop: two small file writes that used to run in the hashing thread. `Stack.sign_in`, the library tests' whole attempt, now ends a right one as the route does, so its tests of the count and the lines read as before. `tests/container/test_login.py` pins `login-ok` after a sign-in that got its session, which is unchanged; no container test was edited. |
| `tests/unit/test_bphome_auth.py::test_a_step_is_never_used_up_without_naming_its_admin` (new), `::test_totp_replay_refused`, `::test_totp_step_is_written_before_success_and_a_failed_write_refuses` | `totp.commit(store, step, admin_id=None)`: without an id the record was not looked at and the step was written whatever record was there; `totp.accept(store, secret, text, now)` committed that way, and the two older tests used it on a directory with no admin record | `totp.commit(store, step, admin_id)`: the id is required (a call without it is a `TypeError`), `None` and `""` are nobody's id and are refused with nothing written, and `totp.accept` is removed. The two older tests publish the example record and use a code up as sign-in does, `totp.match` and then the commit for that record's id (`use_up`); every answer they pin is the same. The new test also reads `home/bphome/*.py`: one call of `totp.commit`, `Auth.verify_admin`'s, with the id of the record it checked | Review of the sign-in fix, Low 2: the only callers of `accept` were those two tests, and the only caller of `commit` in the app is `Auth.verify_admin`, which always named the admin. A later sign-in path that called either without an id would have brought the audit's finding back with no test failing. Setup's `totp.record_step`, after its own record is published, is unchanged. Seen: the new test failed on the old code (`DID NOT RAISE TypeError`). |
| `tests/unit/test_bphome_setup.py::test_the_browser_that_loses_the_race_leaves_the_winner_s_ollama_address` (new) | `test_two_browsers_race_one_admin` gave both browsers the same Ollama address and ran the two posts one after the other (nothing in a test request gives way), so it could not tell whose `ollama.json` was left, and the loser was always answered by the route's first look at the state | two browsers with an address each, both past the route's first look before either finishes (each gives way once while its body is read), in either order: `ollama.json` is written once, with the winner's address, the record is the winner's, and the loser gets no session and no key | The finding said a setup that loses at the record has already replaced the winner's `ollama.json`. In one process it has not: nothing is awaited between step 2's look at the state under its lock and the link, and the winner drops every setup in progress. No code changed, and the order stays the spec's (2.5: `ollama.json`, then the link, which is the commit; a kill before the link leaves no admin, and an admin always has a stored address). What is left needs a record published from outside the process between two statements, and is in `SECURITY.md`. Seen failing on a spoiled app (no second look, and a winner that leaves the other setup in progress): two writes, the second the loser's. The loser's status is not pinned here: when its post was being read while the winner finished, it is answered 400 "Setup timed out. Start again." (its setup is gone) and not 303 `/login`; reported, not changed. |

## Four Milestone 2 service APIs behind the sign-in (branch `fix/m2-routes-signin`, 2026-11-19)

Codex audit run 1 of main found a HIGH: six service routes asked the home app's `/auth/ready`
(setup complete) instead of `/auth/check` (signed in). The owner's ruling of 2026-11-19, "Sign-in
on 4, keep 2": runtime-security, metrics-engine, docs-portal and compliance ask `/auth/check`;
event-router and the keyed a2a-gateway routes stay on `/auth/ready`; event-router's token-free
`/metrics` and `/static/*` are Caddy's 404. Each row is a rule that changed with it. Every
offline test here was seen failing on the old Caddyfile (8 failed, 189 passed, in
`test_front_routes.py`, `test_docs_portal_runtime.py`, `test_metrics_engine_runtime.py`,
`test_bphome_gate.py` and `test_a2a_gateway_runtime.py`) and passing on the new one. The
existing container tests that call the four services through the front door already sign in
(`wait_healthy` completes setup and calls `login` since Task 3.2), so none of them needed a
session added; each keeps every check and adds the request without one. No image was built and
no container test was run on this branch: the container tests named here were edited to match
and are run by the conductor under the suite lock.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_front_routes.py::test_every_request_goes_through_the_gate_in_order` | the four Milestone 2 routes start with `forward_auth` to `/auth/ready`; `route @event_router` is the question, `uri strip_prefix`, the relay | the four start with `forward_auth` to `/auth/check`; `route @event_router` has `@router_closed path /api/event-router/metrics /api/event-router/metrics/* /api/event-router/static /api/event-router/static/*` and `respond @router_closed "Not found" 404` between the question and `uri strip_prefix` | The ruling. The matcher is on the client's path, before the prefix is stripped, so Caddy reads it as it read the route's own matcher. |
| `tests/unit/test_front_routes.py::test_each_service_api_goes_to_its_own_gateway` | every service route's first four lines ask `/auth/ready` | the two token-only routes ask `/auth/ready`, the four others `/auth/check` (`TOKEN_ONLY_ROUTES`) | The ruling. Nothing is relayed before setup either way: `/auth/check` answers 302 `/setup` until then. |
| `tests/unit/test_front_routes.py::test_caddy_sends_only_bpcd_s_two_read_paths_to_its_own_gateway` | `route @compliance` asks `/auth/ready` | it asks `/auth/check` | The ruling: the summary needs a session as well as bpcd's token. |
| `tests/unit/test_front_routes.py::test_the_gate_statements_can_fail` | with the first `/auth/ready` question taken out, `route @event_router` starts with `uri strip_prefix /api/event-router` | it starts with `@router_closed ...`, the route's next statement | The same check on the new statement list: the question is gone, and the reader sees it. |
| `tests/unit/test_docs_portal_runtime.py::test_caddy_routes_the_docs_portal_api_to_its_own_gateway`, `tests/unit/test_metrics_engine_runtime.py::test_caddy_routes_the_metrics_engine_api_through_its_relay_but_not_its_page` | the route's regex has `uri /auth/ready` | `uri /auth/check`; every other line of the regex is unchanged | The ruling. |
| `tests/container/test_gate.py::test_api_paths_closed_until_setup` | before setup: event-router and the keyed a2a routes 503 | the same, and `/api/event-router/metrics` 503; the four signed-in APIs (16 method and path pairs, odd spellings and paths that climb out of `/api/event-router/` included, with and without a bearer token) 302 `/setup`, the answer every page gets before setup | The four now ask `/auth/check`, whose answer before setup is 302 `/setup`, not 503. |
| `tests/container/test_runtime_security.py::test_runtime_security_not_503_after_setup` | with the session: `/health` 200, the dashboard 401 without the token and 200 with it in either header | the same, and without a session, with no token or the token in either header, `/health`, the dashboard and `/` are 302 `/login` | The ruling: the token alone opens nothing at the front door. |
| `tests/container/test_metrics_engine.py::test_metrics_engine_health_and_token_gate` | with the session: `/health` 200, the API 401 without the token and 200 with it, backfill 503, its page Caddy's 404 | the same, and without a session, with or without the token, `/health`, outcomes, sync, backfill and `/` are 302 `/login` | The ruling; the backfill route, open in the component and shut only by the missing HMAC secret, is behind the session now too. |
| `tests/container/test_docs_portal.py::test_docs_portal_requires_token` | with the session: 401 without the token, 200 with it in either header | the same, and without a session, with or without the token, the portal, its `/healthz` and a document are 302 `/login` | The ruling. |
| `tests/container/test_compliance.py::test_front_gives_bpcd_s_two_read_paths_and_nothing_else` | with the session: `readyz` 200, the summary 401 without its token, 405 for a write, Caddy's 404 elsewhere | the same, and the summary with its token is 200 with its totals; without a session, with or without the token, both paths are 302 `/login`; the token is not in the stack's logs | The ruling. The summary with its token was checked only by bpcd's own health check before, never through the front door. |

### Added

| Test | What it pins |
|---|---|
| `tests/unit/test_front_routes.py::test_four_service_apis_need_the_sign_in` | the four routes ask `/auth/check`; exactly two routes ask `/auth/ready` (event-router, the keyed a2a-gateway routes), so `uri /auth/ready` appears twice and `uri /auth/check` five times; every relay drops the Cookie and no question to the home app does; a signed-in route put back on `/auth/ready` is found. |
| `tests/unit/test_front_routes.py::test_event_router_metrics_and_static_are_closed_before_the_relay` | `@router_closed` and its 404 sit after the `/auth/ready` question and before `uri strip_prefix` and the relay, with the four paths named in full; the 404 moved after the relay is found. |
| `tests/container/test_gate.py::test_four_service_apis_need_the_sign_in` | after setup, the 16 method and path pairs of the four APIs (each named with its service, so each is also sent with that service's own token; three climb out of `/api/event-router/` with `..` or `%2e%2e` into a signed-in prefix) answer 302 `/login` with no cookie, a forged `bp_session`, the service's own token, and the token with forged forwarding headers, and set no cookie; 20 spellings of event-router's `/metrics` and `/static` (a trailing slash, other cases, doubled slashes, `%6d`, `%2F`, `%73`, `./`, `x/..`, `static/..`, `static/%2e%2e`, `static/%2E%2E`) are Caddy's `404 Not found` with and without the token and the session; event-router routes an event and a2a-gateway lists its agents with their token or key and no session; neither token is in the stack's logs. |

The new Caddyfile was measured before these were run on a stack: Caddy of the `-front:dev`
image in a throwaway container (`docker run --rm --network none --read-only`) with loopback fake
upstreams, as G7 was: `caddy validate` exit 0; the 20 spellings of `/metrics` and `/static` above answered Caddy's 404
with and without a session; the four routes answered 302 `/login` without a session (a `POST` to
the backfill route included) and were relayed with one, with the `Cookie` header removed; the
three paths that climb out of `/api/event-router/` answered 302 `/login` without a session (the
signed-in route's answer, not the relay's). `/api/event-router/static/%2e%2e/x` is cleaned to
`/api/event-router/x` and relayed to event-router as `/x`, an ordinary path of the token-only API,
so it is not in the closed list.

## Task 3.4, docs-portal: the front door supplies its token (branch `task/3.4-front-door-trust`, 2026-11-20)

Plan option 1 through the front door (`docs/trust.md`): docs-portal's route removes the client's
`Authorization` and `X-Docs-Token`, asks the home app's `/auth/docs-portal` (the `/auth/check`
decision; with a session its 204 carries the token from bphome's own copy), copies
`X-Docs-Token` onto the relayed request, and every response drops `X-Docs-Token`. A signed-in
browser now reaches the portal with no token of its own, so the rules that said "a session
without the token is the portal's 401" changed. No image was built and no container test was
run on this branch; the container tests were edited, compiled and are run by the conductor.

### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_front_routes.py::test_every_request_goes_through_the_gate_in_order` | the site starts with `request_header -X-Bp-*`; `route @docs_portal` is the `/auth/check` question, `uri strip_prefix`, the relay | `header -X-Docs-Token` is the second statement; `route @docs_portal` starts with the two strips and asks `/auth/docs-portal` with `copy_headers X-Docs-Token` (`DOCS_STRIP`, `DOCS_ASK`) | Task 3.4. |
| `test_front_routes.py::test_caddy_sends_exactly_the_home_routes_to_bphome` | no `copy_headers` in the file | exactly one, `copy_headers X-Docs-Token` | The token reaches the portal on the relayed request only. |
| `test_front_routes.py::test_each_service_api_goes_to_its_own_gateway`, `::test_four_service_apis_need_the_sign_in` | every signed-in route's first four lines ask `/auth/check`; `uri /auth/check` five times; the mutant puts docs-portal back on `/auth/ready` | docs-portal's question (after its strips) is `DOCS_ASK`; `uri /auth/check` four times and `uri /auth/docs-portal` once; the mutant uses runtime-security | The docs route has its own question. |
| `test_front_routes.py::test_the_gate_statements_can_fail` | the moved `X-Bp-*` strip lands at index 2 | index 3 | One more statement before it. |
| `tests/unit/test_docs_portal_runtime.py::test_caddy_routes_the_docs_portal_api_to_its_own_gateway` | the route's regex has the `/auth/check` question and no `Docs-Token` | the two strips, `/auth/docs-portal` and `copy_headers X-Docs-Token`; the header's name twice in the route | Task 3.4. |
| `tests/unit/test_compose_config.py::test_bphome_holds_only_its_credentials`, `test_init_scripts.py::test_shipped_tables_name_the_bphome_credentials` | five copies to bphome | six: and `docs-portal token bphome` | bphome's own copy of the token. |
| `test_compose_config.py::test_docs_portal_token_is_its_own_and_reaches_no_other_container` | renamed `::test_docs_portal_token_is_its_own_and_reaches_only_bphome`; no copy of the token | one copy, to bphome | The owner stays docs-portal. |
| `tests/unit/test_bphome_docs.py::test_no_docs_portal_token_reaches_the_home_app_or_a_page` | renamed `::test_no_docs_portal_token_reaches_a_page`; bphome's directory holds no docs-portal value | the fixture holds the copy, and no page carries it | The copy exists now. |
| `tests/container/test_docs_portal.py::test_docs_portal_requires_token` | removed: with a session, 401 without the token, 200 with it | replaced by the three tests below | A session alone is now 200. |
| `tests/container/test_home.py`, `test_login.py`, `test_probe_credentials.py` (bphome's directory) | seven files | eight: and `docs-portal-token`, equal to `docs-portal/token` | The copy. |

### Added

| Test | What it pins |
|---|---|
| `tests/unit/test_front_door_trust.py` | `docs_token_problems`, the Caddyfile rule (strip before the question on every route that relays to docs-portal; `copy_headers` and `/auth/docs-portal` there and nowhere else; `header -X-Docs-Token` the site's second statement; the header named nowhere else), with 17 mutants that each break it; `/auth/docs-portal` (302 `/setup`, 302 `/login`, 204 with the token only for a session, forged headers change nothing, 503 for an unreadable or unfit value); no other answer carries the token; serve() reads bphome's copy at every use; the compose and secret wiring (owner docs-portal, one copy to bphome, front without a secret). |
| `tests/container/test_docs_portal.py::test_docs_portal_reachable_after_home_login_without_second_login` | after the home login the portal, its `/healthz` and a document answer 200 with no other credential; no answer carries `X-Docs-Token`; the token is in no body and no log. |
| `tests/container/test_docs_portal.py::test_docs_portal_rejects_forged_header_from_outside` | TRUST HEADER GATE: seven forged `X-Docs-Token` and `Authorization` mixes (the real token or a guess): without a session 302 `/login` and never relayed; with one 200, so the client's bearer header was removed; `/auth/docs-portal` is 404 from outside. |
| `tests/container/test_docs_portal.py::test_docs_portal_refuses_a_stack_container_without_the_token` | from front and bphome (the two peers docs-portal's relay lets in), no token or a guess is the portal's own 401. |
| `tests/container/test_compliance.py`, `test_memory_dashboard.py`: `test_<svc>_reachable_after_home_login_without_second_login`, `test_<svc>_rejects_forged_header_from_outside` | skipped (not xfail) until compliance v0.1.0.dev12 is locked with its identity header, and (memory, since the section below) until the owner decides how the dashboard is routed. |

Review 1 of pull request 62 (Low 1) added a path and method guard to the docs-portal route, between the strips and the question:

- any path but `/`, `/p/*` and `/healthz` is 404, so the portal's `/docs`, `/redoc` and `/openapi.json`, which load a CDN script, stay closed;
- any method but GET and HEAD is 405.

Tests for the guard:

| Test | What it pins |
|---|---|
| `tests/unit/test_front_door_trust.py::test_the_docs_route_opens_only_the_portal_s_pages_and_reads` | the guard is there, before the question, and no wider; 7 mutants |
| `tests/unit/test_front_routes.py` (`DOCS_GUARD`), `test_docs_portal_runtime.py::test_caddy_routes_the_docs_portal_api_to_its_own_gateway` | the route's statements and its regex include the guard |
| `tests/container/test_docs_portal.py::test_docs_portal_reachable_after_home_login_without_second_login` | with a session: the API pages are 404 (`DOCS` too), and a POST is 405 with `Allow: GET, HEAD` |

The 10-case stand-in run below was made before the guard. The guard is pinned offline by the tests above, and the container tests check it in train 3.

The new Caddyfile was measured offline with Caddy 2.11.7 built from `build/caddy` (no docker):
`caddy validate` exit 0, and against loopback stand-ins for the home app and docs-portal the
portal saw only the front door's `X-Docs-Token`, no `Authorization` and no `Cookie`, with and
without forged headers; no answer carried `X-Docs-Token`, though the stand-in portal sent one;
`/auth/docs-portal` was Caddy's 404. The same check on a mutant without the `Authorization`
strip and the response strip failed 4 of its 10 cases.

### Task 3.4, memory dashboard: v1.1.22 locked, its trusted-header mode off (branch `task/3.4-memory-1.1.22`, 2026-11-20)

Coordinator ruling, 2026-11-20: `components.lock` moves to memory v1.1.22 (`a87dbf0`, tag
object `227db5b`; it replaces v1.1.20 `ab84968`), and the dashboard's new trusted-header mode
stays off: compose's memory-dashboard environment stays exactly `BP_SERVICE`,
`BP_GATEWAY_FORWARD` and `BP_GATEWAY_ALLOW: "bphome"`, and the front door routes none of its
pages. Routing it is the owner's open decision. The launcher was already compatible with
1.1.22: it sets neither the mode's file nor `FORWARDED_ALLOW_IPS`, and runs uvicorn with
`--no-proxy-headers`, as the release's own image does; it was not changed but for its notes.
No image was built and no container test was run on this branch.

#### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_memory_in_stack.py::test_memory_is_locked_to_the_stack_integration_release` | v1.1.20 at `ab84968` | v1.1.22 at `a87dbf0` | The lock bump. |
| `tests/build/test_memory_dashboard_build.py::test_every_locked_package_is_pinned_by_version_and_sha256`, `::test_the_component_s_own_pins_are_in_the_lock` | `python-multipart` 0.0.32 | 0.0.33 | v1.1.22's own pin; the wheel was uploaded on 2026-10-31, before the cutoff 2026-11-03. |
| `test_memory_dashboard_build.py::test_the_committed_wheel_record_proves_the_cooldown` | record locked on 2026-11-17 | 2026-11-20 | Regenerated with `build/lock_pypi.py` (cutoff 2026-11-03, unchanged). |
| `tests/unit/test_bphome_ollama.py::test_required_models_name_the_locked_commits` | memory's model read at `ab84968` | at `a87dbf0` (`index.ts:423`, `EMBED_MODEL`, unchanged) | The commit pin follows the lock. |
| `tests/unit/test_memory_dashboard_runtime.py::test_launcher_starts_uvicorn_with_files_constants_and_stdin_dev_null` | `HOSTILE` without the mode's variables | `HOSTILE` also sets `DASHBOARD_TRUSTED_HEADER_FILE` and `DASHBOARD_TRUSTED_HEADER`; neither reaches the dashboard | The start environment cannot turn the mode on. |
| `tests/container/test_memory_dashboard.py`: the two Task 3.4 scaffolding tests | reason "needs memory 1.1.22 with the identity header" | "memory 1.1.22 is locked with its trusted-header mode off; routing the dashboard awaits the owner's decision" | Still skipped; still no header name. |

`build/components/memory.npm-cooldown` was re-recorded with `build/check_npm_cooldown.py record`
(cutoff 2026-11-03): one row changed, `@modelcontextprotocol/sdk` 1.32.1 to 1.32.2 (published
2026-10-23), 270 packages.

#### Added

| Test | What it pins |
|---|---|
| `tests/unit/test_memory_dashboard_runtime.py::test_the_trusted_header_mode_stays_off_in_the_launcher_and_compose` | the launcher's text and compose's resolved memory-dashboard environment name neither `DASHBOARD_TRUSTED_HEADER*` nor `FORWARDED_ALLOW_IPS` (nor uvicorn's `--forwarded-allow-ips` or `--proxy-headers`); the launcher keeps `--no-proxy-headers`; a start environment that sets the three variables starts the dashboard without them |
| `test_memory_dashboard_runtime.py::test_the_off_rule_fails_when_the_mode_is_turned_on` | six mutants (the file setting or `FORWARDED_ALLOW_IPS` in the launcher's environment, `--proxy-headers`, `--forwarded-allow-ips`, and either variable in compose's environment): each is named by the rule |

### Task 3.4, docs-portal: v0.2.7 locked, its base path `/api/docs-portal` (branch `task/3.4-docs-portal-0.2.7`, 2026-11-20)

Owner's ruling (8), 2026-11-20: `components.lock` moves to docs-portal v0.2.7 (`29ca728`, tag
object `cbbd4f2`; it replaces v0.2.6 `07d36d1`), which writes `DOCS_BASE_PATH` in front of every
link and of the trailing-slash redirect's `Location`. The launcher sets it to `/api/docs-portal`,
a constant equal to the prefix the Caddyfile's docs-portal route strips, over whatever the start
environment holds. v0.2.7's `requirements.txt` is v0.2.6's, so the venv lock is unchanged. The
token gate, the route and compose are unchanged. No image was built and no container test was run
on this branch.

#### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/build/test_docs_portal_build.py::test_dockerfile_pins_the_lock_commit_and_the_lock_names_the_script` | `07d36d1` | `29ca728` | The lock bump. |
| `tests/unit/test_docs_portal_runtime.py::test_relay_probe_asks_the_public_health_route_for_this_release`, `::test_verdict_green_only_when_the_relay_reaches_docs_portal`; `tests/container/test_docs_portal.py` (`RELAY_OK`) | marker and fake portal `"version":"0.2.6"` | `"version":"0.2.7"` | The probe's marker is the locked release's version field. |
| `test_docs_portal_runtime.py::test_launcher_hands_the_token_to_the_app_only_and_binds_loopback` | the stand-in app records the token, the root and the PDF opt-in | and `DOCS_BASE_PATH`, which must be `/api/docs-portal` | The launcher sets it. |
| `test_docs_portal_runtime.py::test_check_and_launcher_have_one_fixed_endpoint` | the launcher names `BP_SECRET`, `DOCS_PORTAL_TOKEN`, `DOCS_ROOT` | and `DOCS_BASE_PATH` (set, never read) | The launcher sets it. |
| `tests/container/test_docs_portal.py::test_docs_portal_reachable_after_home_login_without_second_login` | the index, `/healthz` and one document answer 200 | also: the index's link to the project and that page's link to `README.md` are followed and answer 200 from the portal; every `href` starting with `/` starts with `/api/docs-portal/`; `/api/docs-portal/p/demo-project/` is a 307 whose `Location` starts with `/api/docs-portal/` | v0.2.6's links left the prefix (PR 62 review 2, Low 4). |
| `tests/unit/test_memory_dashboard_runtime.py::test_the_trusted_header_mode_stays_off_in_the_launcher_and_compose` | two assertions on the test's own `DASHBOARD_ENV` and `ARGV_TAIL` | on the environment and argv captured from the run: no name or value and no argument turns the mode on; `--no-proxy-headers` is in the argv | PR 64 review, Low 1: the old two could not fail. |

#### Added

| Test | What it pins |
|---|---|
| `tests/unit/test_docs_portal_runtime.py::test_the_launcher_hands_the_app_the_caddyfile_s_prefix_as_a_constant` | `base_path_problems`: the Caddyfile's docs-portal route strips exactly `/api/docs-portal` under its own matcher; the launcher's `BASE_PATH` is that constant; no code line of the launcher names `DOCS_BASE_PATH` but the one that sets it; run with a stand-in app, the launcher hands the app `/api/docs-portal` at import and when uvicorn runs, with no `DOCS_BASE_PATH` in its start environment and with `/evil`, empty, `https://evil.example` and `/api/docs-portal/` |
| `test_docs_portal_runtime.py::test_the_base_path_rule_fails_on_each_mutant` | eight mutants, each named by the rule: the constant with a trailing `/` or another prefix; the variable not set, set with `setdefault`, read from the environment with a fallback, or set only after the import; the Caddyfile stripping another prefix, or the route moved to another one. Every launcher mutant is named by a run. |

Six mutants of the shipped files (the constant, the set line removed, `setdefault`, the environment
read with a fallback, the line moved after the import, the Caddyfile's strip) were also applied in
place, outside the suite: each failed the base path test, and the files were restored.

### Task 3.4, done for release one: bpcd and the memory dashboard not routed (branch `task/3.4-followups`, 2026-11-20)

The owner's rulings of 2026-11-20: Q1, "Skip for release one": no compliance v0.1.0.dev12.
bpcd's identity header is out of Task 3.4. (Marc's ruling of 2026-11-23, "Pin dev12": the
identity-header dev12 Q1 skipped was never cut; v0.1.0.dev12 as released (5dee791) carries
only the Code Hardener fixes, and components.lock pins it.) Q2, "Not in release one": the front door routes
neither the memory dashboard's UI nor bpcd's portal UI. Home's panels cover both. Routing, and
sub-path support for the memory dashboard, go to release two. So the four scaffolding tests no
longer wait for a release or a decision in release one; they stay skipped with the ruling as
their reason, and still name no header. No image was built and no container test was run on
this branch.

#### Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/container/test_frames.py` (W12; `test_compliance.py` until then): `test_compliance_reachable_after_home_login_without_second_login`, `test_compliance_rejects_forged_header_from_outside` (`TRUST_PENDING_COMPLIANCE`) | skipped, reason "Task 3.4: needs compliance v0.1.0.dev12 with the identity header; see docs/trust.md" | skipped, reason "Task 3.4: not routed in release one (owner's ruling 2026-11-20); see docs/trust.md" | Rulings Q1 and Q2. |
| `tests/container/test_frames.py` (W12; `test_memory_dashboard.py` until then): `test_memory_dashboard_reachable_after_home_login_without_second_login`, `test_memory_dashboard_rejects_forged_header_from_outside` (`TRUST_PENDING_MEMORY`) | skipped, reason "Task 3.4: memory 1.1.22 is locked with its trusted-header mode off; routing the dashboard awaits the owner's decision; see docs/trust.md" | skipped, reason "Task 3.4: not routed in release one (owner's ruling 2026-11-20); see docs/trust.md" | Ruling Q2. |
| `tests/unit/test_docs_portal_runtime.py::test_the_launcher_hands_the_app_the_caddyfile_s_prefix_as_a_constant` (`caddy_docs_prefix`) | counted only `reverse_proxy X {` lines at exactly three tabs | counts every `reverse_proxy` in the route, at any depth, with or without a `{` block (`^\t+reverse_proxy (\S+)`); the relay to `docs-portal:8180` must be the only one | PR 67 review 2, Low 3. |

#### Added

| Test | What it pins |
|---|---|
| `tests/unit/test_docs_portal_runtime.py::test_the_base_path_rule_fails_on_each_mutant[caddy-second-blockless-relay]` | a second relay with no `{` block, `reverse_proxy other:80`, after the strip and the relay to `docs-portal:8180`, is named by the rule ("strips None"). It survived the old three-tab, block-only count, since the strip still sits right before that relay. The mutant test now holds 11 mutants: the eight above, the two of PR 67 review 2, Low 4 (`caddy-strip-after-relay`, `caddy-other-upstream`), and this one. |
