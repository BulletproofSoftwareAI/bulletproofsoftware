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
