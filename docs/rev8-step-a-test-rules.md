# Plan Revision 8, step A: test rules that changed, and why

For the pull request of step A (one container per service). Each rule below changed because
plan Revision 8 changed what it describes; none is relaxed silently. The binding spec is
`_handoff/2026-11-15/spec-rev8-one-container-per-service.md`, call 11. File
`tests/unit/test_compose_config.py` unless named.

## Changed

| Rule | Before | After | Why |
|---|---|---|---|
| `SERVICES` (also `test_compose_golden.py`) | `python-services` | `event-router` | Call 9: the shared container becomes one container per service; event-router is the first. |
| `OWN_ROLES` with `ROLE_BUILDER` and `role_containers()` | each role image was one compose service of the same name | a role maps to all its containers; only the first (`ROLE_BUILDER`) carries `build:` | Call 11: several containers run one role image, as `firststart` already ran the init image. `test_test_override_never_pulls_own_images`, `own_image_violations`, `test_dev_checkout_uses_the_local_dev_tag_and_build_contexts` and `test_release_env_file_names_every_image_by_digest` now cover every container of a role, so a later container of the same image cannot escape them. |
| `SECRET_DIRS` | `"python-services": "event-router"` | `"event-router": "event-router"` | Call 5: one string per container, its own directory; the container now carries the service's name. |
| `test_own_images_use_the_in_image_check` | three named roles | every long-running container of an own image | Call 11: each new service container must keep `/opt/bp/bin/healthcheck`; checking only the first container per role would let a later block override it unseen. |
| `test_only_the_s6_run_tmpfs_is_exec` | `python-services` (7100) and `front` (7200) had an exec `/run` | only `front`; every `-python-services` container has `tmpfs: [/tmp]` and `init: true`, and its `BP_SERVICE` names a shipped service | Call 1: no s6 in service containers, so no exec `/run`; front keeps s6 until Milestone 3 (owner's answer 1). The exec exception got narrower, not wider. |
| `test_dependencies` | hand-written conditions; `python-services` waited for the three stores and firststart, front for `python-services` healthy, firststart's only waiter was `python-services` | a `DEPENDS` table pins every container's `depends_on` exactly; event-router waits for init; front waits for init and firststart completed; firststart's waiters are `{front}` | Call 7: one broken service must not keep the dashboard (and its red light) closed, while the front door still stays shut until first start completes (Review Focus 1). event-router calls no store at start (SQLite on its own volume). Pinning every row exactly is stricter than before. |
| Mutant `python-services-health-exit-0` | anchored on python-services' healthcheck comment | `event-router-health-exit-0` and `event-router-health-disabled` on event-router's own block, plus `python-service-anchor-health-exit-0` on the `x-python-service` anchor | Call 11: the check now lives in the anchor; a service block can still override it, so both places are mutated (step B adds one mutant per block). The golden's `PY_TEST` anchor moved to the anchor's lines for the same reason (`test_compose_golden.py`). |
| `tests/unit/test_bphome.py` `expected_lights` and `COVERED_BY` | compose services plus the s6 bundle's services, minus `stack-gateway` (covered by the `python-services` light) | the long-running compose services minus `EXEMPT`; `COVERED_BY` is gone and asserted gone; every light's source is its own name | Call 6: one light per long-running container; no bundle to expand. In S1 (commit b1a9dbd) the rule read the image's `services` table instead of the deleted s6 bundle, with no change to the lights, so the suite stayed green between slices. |
| `tests/unit/test_bphome.py` light counts and the gateway probe test | 7 lights; one probe filled `python-services` and `event-router` from a two-entry report | 6 lights; `test_gateway_probe_fills_one_light_per_service_container` (one source per container, on `<svc>:8099`, the gateway's down reason passes through, another service's entry is red) and `test_every_service_light_reads_its_own_container` | Call 6. The `healthz` test now shows a gateway "not running ... restarted 3 times" reason reaching `/healthz`. |
| `tests/unit/test_front_routes.py` | no reverse_proxy to `python-services:8099` | no reverse_proxy to any `:8099`; added `test_each_service_api_goes_to_its_own_gateway` (`/api/event-router/*` to `event-router:8180`, no `python-services` left) | Call 9: the Caddy route follows the container. |
| `tests/build/test_check_images_lock.py::test_the_variables_match_compose_yaml` (not in the spec's list; found by the suite) | the five `image:` lines in file order init, init, python-services, workspace, front, each followed by its role's build context | `BP_PYTHON_SERVICES_IMAGE` is read once, first, in the `x-python-service` anchor (no `build:` there); the role's one build context sits in `event-router`'s block, which merges the anchor, and appears once in the file | The image line moved into the anchor every Python service container merges (call 9, S2). Still one variable per role, none shared except the init image's. |
| `tests/unit/test_dockerfiles.py` `compose_users()` | keyed by the compose service that has `build:` | keyed by its build context's directory (the role) | The container that builds `python-services` is now `event-router`; the rules are about the role's Dockerfile. |
| The goldens (`tests/unit/golden/compose-commands*.json`) | `python-services` with the exec `/run` | S1: `init: true`, `tmpfs: [/tmp]`, the gateway's three variables. S2: renamed `event-router`, `depends_on: init`; front waits for init and firststart | Regenerated with `regen.py --i-reviewed-the-diff` in the same commit as each compose change; a key-by-key comparison showed no other change (the anchor resolves to the same keys as the old block). |
| `tests/unit/test_python_services_runtime.py` | the s6 layout: `/healthz/services` over a user bundle (several entries, missing or empty bundle), the gateway's s6 check that needed a healthy event-router | the image layout (services table, one directory per service, no s6), the gateway's run mode, its single-entry `/healthz/services`, the self-check (any HTTP answer through the relay and the listener's own 404) and the one-service healthcheck | Calls 1 and 3. The relay, connection-limit, allow-list, HEAD/405/404 and timeout-kills-the-group tests are kept with the same assertions. The event-router check tests are unchanged except for its path. |
| `tests/container/test_images.py` | s6 assertions: `/init` entrypoint, the bundle listing, s6-overlay version for `python-services` | the gateway entrypoint, no s6 path in the image, the users from the table, the one-service healthcheck failing closed; front's s6 assertions unchanged | Call 11; S3. |
| `tests/container/test_event_router.py`, `test_home.py`, `test_project_band.py`, `test_first_start.py`, `test_stores.py` | `python-services`, `s6-svc -d` to stop event-router, 7 lights | `event-router`; the child is frozen with SIGSTOP (its check times out) or killed (the gateway restarts it) instead of `s6-svc`; 6 lights | Calls 6 and 10; S3. The freeze keeps the old assertions' meaning: the light turns red with the check's reason while the container stays up. |
| `tests/container/test_first_start.py::test_first_start_resumes_after_kill` | `python-services` and `front` both left Created when firststart is killed | `front` Created; `event-router` running | Call 7: event-router no longer waits for firststart, so a failed first start keeps only the front door shut. |
| `tests/container/test_images.py` `own_images()` | keyed by the compose service that has `build:` | keyed by its build context's directory (the role), and a role built by two services fails | As `compose_users()` above: `python-services` is built by `event-router`. |
| `tests/build/test_measure.py` | `OWN_SERVICES`: each own image built by the service of the same name; one RAM row per service with no image column; no target | `OWN_ROLES` with `role_builders()`: each role built once through its builder (python-services through event-router), `built_by` on each image row; a fake second container of the role image (`a2a-gateway`, no `build:`) gets its own RAM row; the table names each container's image; the idle median total is set against 8 x 10^9 bytes | Call 8: memory is measured per container against the 8 GB target. The build-failure message names the role and the builder service. Added `test_role_builders_find_the_one_container_that_builds_each_role` and `test_role_builders_refuse_anything_else` (a role built twice, by no service, or a build of a non-own image). |

## After the container suite (2026-11-16): the first-start gate

The suite on af27976 (61 passed, 3 failed) found a real regression. `test_first_start_resumes_after_kill`
saw `[502, 200, 200, ...]`: firststart is killed inside a step, compose leaves `front` Created,
and a hand `docker start` of `front` then answered `/healthz` 200. Before step A it never could,
but only by accident: `python-services` waited for firststart, so its light stayed red. Now
event-router waits for init only (call 7), so every light was green. The assertion
(`200 not in statuses`) is kept exactly as strict, and now also requires the first-start reason.

**Mechanism chosen: (a), a "First start" light read from Revision 7's markers.**
- The light is green only when every store step the init image ships has its marker,
  `/state/firststart/<name>.done`, as a regular file. Call 5's markers are the only completion
  record Task 2.1 writes; `/state/version` is Task 8.1's and does not exist yet. No second flag
  was added.
- "Complete for this image version": the home app carries the step names
  (`probes.FIRSTSTART_STEPS`), and `test_first_start_steps_are_the_init_image_s_store_steps` pins
  them equal to `images/init/.../firststart-stores/NN-<name>.sh`. Both images come from one
  commit, so an upgrade that adds a step reads red until first start has run it.
- If first start never ran, there is no marker directory. `front`'s subpath mount then makes
  Docker refuse to start it (R8-9 in `docs/base-images.md`), and offline the light reads
  "first start has not run".
- **Mount:** `front` gets `state` by subpath `firststart`, read-only, at `/state/firststart`.
  It gets no new secret group, network, port or capability, and firststart is still the one
  writer.
- **Runner change:** the runner makes the marker directory 0755 and the markers 0644, also for
  markers written before this change. This happens after the write probe, so a read-only
  directory is still refused. The volume root stays 0700, and the log, temporary files and
  check results stay 0600. Front can read markers (timestamps) and nothing else; no secret is
  in that directory.

**Not chosen: (b), probing something only a completed first start produces.** The kill test's
kill lands after the Qdrant step's work and before its marker, so the collection, which is what
the Qdrant light probes, already exists. A product probe would also need one probe per future
step, and steps can produce nothing a probe can see.

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_bphome.py` `expected_lights()`, `fake_sources()` and every count | the long-running services minus `EXEMPT`; 6 lights | plus `NOT_A_CONTAINER = {"first-start"}`; 7 lights, first-start first | The gate is a light, so `/healthz` and the page say why the stack is not ready. firststart stays exempt as a container. |
| `tests/unit/test_bphome.py::test_the_page_speaks_to_an_owner_not_to_the_plan` | fix lines checked | the light labels checked too | The new label is user-facing. |
| `tests/unit/test_compose_config.py::test_state_volume_has_one_writer_and_the_init_image_owns_it` | no service but firststart and init mounts `state` | `front` mounts only the subpath `firststart`, read-only; still one writer | The mount the light needs, and no more. |
| `tests/container/test_browser.py` | `len(lights) == 7` | the page's light names, in order, equal `home/bphome/lights.py`'s | The count was missed in S3; the step-B checklist does not list this file, so it now follows the lights module. |
| `tests/container/test_home.py`, `test_event_router.py` | 6 lights | 7, with first-start green in every isolation check | The new light. |

Added: `test_first_start_light_reads_the_store_step_markers`,
`test_first_start_steps_are_the_init_image_s_store_steps`,
`test_default_first_start_source_reads_the_mounted_markers`,
`test_healthz_is_not_200_until_first_start_is_complete` (bphome);
`test_stores_markers_are_readable_by_the_front_door_and_nothing_else_is`,
`test_stores_opens_up_markers_written_before_the_front_door_read_them` (runner);
`test_front_mounts_only_the_first_start_markers_read_only`, a `state` rule with the mutants
`front-state-read-write`, `front-state-whole-volume` and `front-state-root` (compose);
`tests/container/test_first_start.py::test_front_cannot_start_before_first_start_has_run`.
Seen failing at 93f7b2b before the code: bphome 12 failed, runner 4 failed, compose 5 failed,
and the new container test failed against the images of the time (front started).

## After the independent review (2026-11-16): relay probe and bounded check trees

Codex reviewed 761e1e4..39b1160 and failed it on two MEDIUM findings. Both are fixed by mechanism.

1. **The relay check accepted any HTTP status.** With `BP_GATEWAY_FORWARD=8180:8099` the relay
   reached the gateway's own health listener, got its 404, and the check still passed. The
   service check passed too, because it asks 8085 directly. Fixes:
   - Each service now declares its relay probe in `/opt/bp/services/<svc>/data/probe`: a
     `path`, the `status` codes that count, and a `contains` marker that only that service's
     answer holds.
   - `stack-gateway-check` is red for any other answer, or for a missing or malformed
     declaration.
   - The gateway refuses a forward target that is one of its own ports (exit 2).
   - The Dockerfile's build fails for a service without `data/probe`.
2. **A timed-out `/healthz` check could outlive its time limit.** The check ran in the
   gateway's process group, and only the leader was killed, so a check or descendant that
   ignores SIGTERM survived and repeated requests piled up. Fixes:
   - Both of the gateway's checks (`/healthz`, `/healthz/services`) go through one
     `run_bounded()`. It starts the check in a new session; at the limit it sends the group
     SIGTERM, then SIGKILL after 1 s, and answers only once the group is gone. When a check
     finishes, it kills whatever the check left behind.
   - Concurrent requests share one run per path, as before.
   - `/opt/bp/bin/healthcheck` ran each check under `timeout(1)`, which sends one signal to
     one process. It now runs them through `/opt/bp/libexec/run-bounded`, which is Task 2.1's
     `lib/run-bounded` byte for byte.
   - The child's own start and stop already used a new session with TERM, then KILL, so they
     are unchanged.

   The other subprocess in the check tree, event-router's `data/check` calling
   `/opt/bp/lib/secret`, now runs inside a bounded group. No other "any answer counts"
   shortcut was found:
   - the health listener must answer its exact 404 body;
   - `/healthz` is 200 only on exit 0;
   - `healthcheck` passes only on exit 0.

| Rule | Before | After | Why |
|---|---|---|---|
| `test_self_check_needs_an_http_answer_through_the_relay` (200, 404, 503 all passed; `BP_GATEWAY_PROBE=/nowhere` passed with 404) | any status line | removed; `test_self_check_green_only_with_this_service_s_answer` (503, 404, another service's `/health` are red) and `test_self_check_red_when_the_relay_reaches_the_gateway_s_own_listener` | Finding 1: "the service's own check judges the answer" did not hold, because that check asks the service directly, not through the relay. |
| `test_self_check_red_when_the_relay_or_the_listener_fails` | env without `BP_SERVICE`; `BP_GATEWAY_PROBE=health` was the malformed case | the service's probe is read; malformed cases are a bad `BP_GATEWAY_FORWARD` and a bad `BP_SERVICE` | `BP_GATEWAY_PROBE` is gone; the probe lives in the service directory. |
| `test_each_service_ships_its_run_and_its_check` | `data/check`, `run` | `data/check`, `data/probe`, `run` | The per-service declaration step B adds. |
| `test_healthcheck_fails_closed` and `run_healthcheck` | under `timeout(1)` | under `run-bounded` (`BP_PYTHON`, `BP_RUN_BOUNDED`, `TMPDIR`), plus the case where there is no Python to bound a check | Finding 2. The messages are unchanged. |

Added (offline, real processes):
- `test_gateway_refuses_to_relay_to_its_own_listener[relay|health]`
- `test_self_check_needs_a_well_formed_probe_declaration` (8 cases)
- `test_every_service_declares_a_relay_probe_only_it_answers` (the step B rule)
- `test_healthz_ends_the_whole_check_tree_at_its_time_limit` (a check and a descendant that
  both ignore SIGTERM; three concurrent requests make one run; a second run leaves nothing)
- `test_healthz_ends_what_a_finished_check_left_behind`
- `test_healthz_services_ends_the_check_tree_and_its_leftovers`
- `test_healthcheck_ends_a_check_tree_that_ignores_sigterm`
- `test_the_bounded_runner_is_init_s`
- In the image (container, for the conductor):
  `tests/container/test_images.py::test_python_services_healthcheck_ends_a_check_tree_that_ignores_sigterm`

Seen failing at 097e7bd: 13 failed and 13 errors. The tree tests failed with "a timed-out
check tree was left running" and "a finished check left a process running".

### What step B branches must change

Each component branch rebased on step A adds, next to `run` and `data/check`, the file
`images/python-services/rootfs/opt/bp/services/<svc>/data/probe`:

```
path /health          # what GET through the relay asks (starts with /)
status 200            # the statuses that count (one or more)
contains <marker>     # text only this service's answer holds, not "ok", "status" or "health"
```

- Pick a marker from the service's own `/health` body, a key or a value no other service
  returns (event-router: `taxonomy_loaded`).
- If `/health` needs no token, use it; otherwise pick an unauthenticated path that answers
  with service-specific content.
- Without the file the image build fails, and
  `test_every_service_declares_a_relay_probe_only_it_answers` and
  `test_each_service_ships_its_run_and_its_check` fail.
- `BP_GATEWAY_FORWARD`'s target must be the service's loopback port. The gateway refuses its
  own 8180 or 8099.
- `BP_GATEWAY_PROBE` no longer exists; drop it from any compose block or test.
- Checks must not rely on a background process outliving them: when a check exits, its
  process group is killed.
- (Review 3) A service's run must not rely on a process that outlives the run: when the run
  exits, everything it left, in its group or detached into a session of its own, is ended
  before the restart (Linux). A service that daemonizes stays up only while its run does.
- (Review 3) A service container reads healthy 5 s after its child starts
  (`CHILD_SETTLE_S`), and 60 s after a restart that followed a run under 60 s. Container
  tests that kill a service and wait for green allow for that; nothing else changes.
- (Review 4) See "What step B branches must change (review 4)" below: one verdict, and
  every secret through the one reader.

## After the third review (2026-11-16): health is the current child's; no run survives

Codex's third review (761e1e4..3b73d41) found one MEDIUM. The gateway ended only its
child's process group, so a process that a run detached with `setsid()` /
`start_new_session=True` survived under docker-init. `/healthz` then stayed green on that
survivor while the gateway restarted a crash-looping child.

| Rule | Before | Now | Why |
|---|---|---|---|
| What health is | `/healthz` and the self-check tested whatever answered on the loopback port | they are red, and `/healthz/services` is amber, unless the CURRENT child runs and has run `CHILD_SETTLE_S` (5 s; after a run under `STABLE_RUN_S`, 60 s). `GET /healthz/child` answers that without running anything, and `stack-gateway-check` asks it | a crash loop must never read green, whatever answers on the port |
| A run's leftovers | SIGKILL to the child's group only | on Linux the gateway is a child subreaper (prctl through ctypes, no capability). When the child exits, and at shutdown, its group and every adopted process get SIGTERM, then SIGKILL after the stop grace, and are reaped, round by round. Off Linux the gateway logs that there is no subreaper | a detached process must not outlive its run |
| Restart | always after the backoff | refused while something answers on `127.0.0.1:<target>`: the child is red with the reason, and the restart count does not grow | an old server must never stand in for the new run |

How this differs from Task 2.1's accepted residual (plan Revision 7):
- There, a one-shot store-step CHECK that detaches into a new session can leave a process.
  The owner accepted that for one-shot checks.
- Here, the long-running service child is covered by the subreaper (Linux), the port-holder
  refusal and the current-child health.
- What remains for checks: a `/healthz` or `data/check` descendant that detaches is adopted
  and reaped by the gateway. It is ended only at the next restart or shutdown, not when its
  check exits, because by then it cannot be told apart from a process the running service
  detached.

Added (`tests/unit/test_python_services_runtime.py` unless named):
- `test_the_child_settle_time_is_a_named_constant_inside_the_health_interval`
- `test_the_child_counts_healthy_only_after_it_settles`
- `test_a_crash_loop_never_reads_green`
- `test_self_check_red_unless_the_gateway_counts_its_child_healthy`
- `test_a_detached_server_of_a_failed_run_never_reads_green`: the reviewed case, with real
  processes. The Linux branch expects the server ended; the other branch expects the
  restart refused while the server holds the port.
- `test_gateway_does_not_restart_its_child_while_its_port_is_in_use`
- `test_the_gateway_says_whether_it_is_a_child_subreaper`
- `test_gateway_ends_adopted_processes_when_it_stops` (Linux only)
- `tests/container/test_images.py::test_python_services_gateway_ends_what_a_failed_run_detached`
  (`--init`, the stack's hardening)

Changed: `start_gateway` waits for the child's start and sets `BP_GATEWAY_SETTLE=0`.
`test_gateway_reports_the_last_exit_after_a_restart_that_holds` sets
`BP_GATEWAY_STABLE_RUN=1`, because its first run was short.

Seen failing at eb04654: 7 failed and 1 skipped (macOS). The detached-server test got
`/healthz` 200 from the survivor.

## After the fourth review (2026-11-16): one verdict; one secret reader

Codex's fourth review (761e1e4..f665d19) failed two MEDIUM findings. Both are fixed by
mechanism.

1. **`/healthz/services` could be green while the relay was broken** (`stack-gateway:665`).
   It ran only the service's own check, which asks the service's loopback port directly.
   bphome trusts that entry for the light, so the stack's `/healthz` could be 200 while
   `/api/event-router` reached nothing. Fix: ONE implementation, `Gateway.run_verdict()`:
   the current child runs and has settled; the service's `data/check` (bounded, 4 s); the
   relay probe (`read_probe` and the GET moved out of `stack-gateway-check` into the
   gateway, sent through the gateway's OWN relay listener, so the answer is what front
   gets); still the same run. `/healthz`, `/healthz/child` and `/healthz/services` answer
   from it, and concurrent requests to any of them share one run. Docker's check no longer
   runs `data/check` itself: `bin/healthcheck` runs `stack-gateway-check` under
   `run-bounded`, now a client that checks the health listener answers its own 404 and asks
   `GET /healthz`. `BP_GATEWAY_CHECK` and `BP_GATEWAY_CHECK_TIMEOUT` are gone.
2. **A secret's mode was never checked** (`services/event-router/data/check:81`). Rule: no
   permission bit for others (`mode & 0o007`) and no group write (`mode & 0o020`); group
   read is allowed on purpose (init writes 0440 with the service's group). It is enforced
   on the descriptor in one reader, `secretfile.py`: the directory and the file are opened
   with `O_NOFOLLOW` (the directory with `O_PATH` on Linux, so it needs search, not read),
   then `fstat` on that descriptor (a regular file, at most 8192 bytes, the mode rule),
   then the bytes are read from the same descriptor. POSIX sh cannot do that, so
   `lib/secret` runs the reader for every read. `--generate`, `--copy` and `--put` narrow a
   kept file to 0440 and its group before reading it (they did so after, before), so init's
   own writes and a restored secret pass; the init healthcheck still demands exactly 0440.

### Every place that reads a secret file

"Rule on the fd" = `O_NOFOLLOW` for the file and its directory (since review 5: every
directory on the path, walked from `/`), then on that descriptor a regular file and the mode
rule, then the read. All now yes, through `secretfile.py` (one
file: `images/init/rootfs/opt/bp/lib/secretfile.py`, copied by the python-services
Dockerfile; byte-identical copies `home/bphome/secretfile.py` and
`images/workspace/rootfs/opt/bp/lib/secretfile.py`, pinned by
`test_the_reader_is_one_file_in_every_place_that_reads_a_secret`).

| Image | File | Reads | Before review 4 | Now |
|---|---|---|---|---|
| init (and every image that ships it) | `lib/secret` | the read form; `--generate`'s kept file; `--copy`'s source and destination; `--put`'s destination | sh `-L`, `-f`, `-r` by path, then `cat` (follows a swapped-in link); no mode | `secretfile.py` |
| init | `bin/healthcheck` | every listed, copied and derived secret | `lib/secret`, plus exact 0440 and group by path (`ls -lnd`) | `lib/secret` (rule on the fd), plus the same 0440 check |
| init | `bin/init` | none (its lists, markers, log) | - | - |
| init | `lib/qdrant-token`, `lib/qdrant-collection`, `lib/pg-health-role` | Qdrant's key; firststart's copies | `lib/secret` | `lib/secret` |
| init | `firststart/10-secrets.sh`, `20-shared-secrets.sh`, `30-qdrant-token.sh` | through `secret --generate`, `--copy`, `qdrant-token` | `lib/secret` | `lib/secret` |
| init | `firststart/00-volume-check.sh`; `firststart-stores/*.sh` and `*.check` | none themselves; the steps run `pg-health-role` and `qdrant-collection` | - | - |
| python-services | `libexec/event-router-serve`, `services/event-router/data/check` | `event-router/token` | `lib/secret` (no mode) | `lib/secret` |
| python-services | `stack-gateway`, `stack-gateway-check`, `bin/healthcheck`, `services/*/run` | none | - | - |
| front | `bphome-serve`, the s6 `bphome/run`, `bin/healthcheck` | none (they set or pass `BP_HOME_SECRETS`, or ask `/healthz/front`) | - | - |
| front | `bphome/secrets.py` `SecretStore`, used by `probes.py` (`postgres-bp-health`, `valkey-health`, `qdrant-token`), `project.py` (`project-state-token`), `collector.py` and `sanitize.py` (`values()` for redaction), built in `app.py` | `/secrets/bphome/*` | own `O_NOFOLLOW` open, `fstat` regular file and size; no mode; directory followed | `secretfile.py` copy |
| workspace | `bin/healthcheck` | `project-state/token` | `O_NOFOLLOW` open only: no `fstat`, no type or mode check | `secretfile.py` copy |
| workspace | `libexec/bp-project-state` `read_token` | `project-state/token`, at every request | `O_NOFOLLOW`, `fstat` regular file and size; no mode | `secretfile.py` copy |
| vendor stores (compose.yaml) | postgres (`POSTGRES_PASSWORD_FILE`, the initdb script, the health check), qdrant (config, health check), valkey (config, health check) | their own directory's secrets | `cat` or the image's `*_FILE` | **not moved**: vendor images without Python; only init writes those directories (0440). Left for the conductor (see the report). |

### Rules changed

| Rule | Before | Now | Why |
|---|---|---|---|
| `test_python_services_runtime.py`: the self-check's probe tests | `stack-gateway-check` parsed `data/probe` and sent the relay GET | the same cases as the verdict's (`test_relay_probe_*`); the self-check tests check only that it passes on a green `/healthz` and that the listener is the gateway's | Finding 1: the probe lives in the gateway now. |
| `test_healthz_services_*`, `test_gateway_reports_the_last_exit_after_a_restart_that_holds`, the settle tests, `test_healthz_ends_*` | a green entry without a relay that reached anything | the relay's target answers the probe (the fake router, or the run's own server where a restart must not be blocked by the port guard) | A green entry now needs the relay. |
| `test_healthz_ends_the_whole_check_tree_at_its_time_limit` | `BP_GATEWAY_CHECK` with a 1 s limit | the service's `data/check` under `/healthz` at 4 s | No health command runs in the gateway any more. |
| `test_healthcheck_fails_closed` (offline and `tests/container/test_images.py`) | rows for the service check | rows for the self-check only; the "named but not started" case fails at the health listener | Docker's check asks the verdict. |
| `test_healthz_answers_while_every_forward_slot_is_held` | an in-process gateway without a child answered 200 from a fake command | it answers 503 "this gateway runs no child"; the point (an answer while every relay slot is held) is unchanged | The verdict needs a child. |
| hand-written secret files in `test_secret.py`, `test_init_scripts.py`, `test_bphome*.py`, `test_project_state.py` | the default 0644 | 0640 | The reader refuses 0644. |
| `test_init_scripts.py::test_healthcheck_fails_on_a_wrong_mode` and the copy's 0444 case | 0444 reported as "has mode -r--r--r--" | 0400 for the 0440 check; 0444 refused by the reader first | Both checks stay covered. |
| `tests/container/test_scripts_busybox.py` | `BP_BUSYBOX_IMAGE` required (runs used `redis:7-alpine`) | defaults to the init image; must have `/usr/bin/python3`; adds 0444, 0660 and 0640 rows | `lib/secret` reads through Python. |
| `tests/container/test_images.py::test_workspace_healthcheck_fails_closed` | `/etc/hostname` (0644) as a token reached the HTTP request | refused with its mode; a 0440 token in `/tmp` reaches the request | The rule. |

Added: `test_every_surface_is_green_when_the_container_works`,
`test_a_broken_relay_is_red_on_every_surface` (the reviewed case),
`test_no_surface_is_green_in_any_failure_mode` (child down, child unsettled, service check
red, relay target wrong, another service's marker, probe malformed; all four surfaces),
`test_one_verdict_run_answers_every_surface`, `test_relay_probe_red_when_the_relay_s_service_is_not_there`,
`test_self_check_passes_only_on_the_gateway_s_green_verdict`,
`test_self_check_red_when_the_listener_is_not_the_gateway_s`;
`test_router_check_sends_the_token_only_under_the_mode_rule` (0444, 0660, a link, a FIFO
refused; 0640, 0440 allowed; the real `lib/secret`); all of `tests/unit/test_secret_file_rule.py`.
Seen failing: at cca6e24 7 failed, 2 passed (the child cases passed already); at bf415be 27
failed, 8 passed (the router check sent the 0444 and 0660 tokens and was green).

In the step A images (`:dev-stepa`, throwaway `docker run --rm`, the stack's hardening):
the real event-router behind the gateway with `BP_GATEWAY_FORWARD` 8180:8085 is green on
all four surfaces, and with 8180:8086 red on all four with the relay's reason, while its
own check passes; its token at 0444 or 0660 turns all four red with the mode, at 0640 green.
The reader's table, links, a FIFO and a directory with search but no read behave the same
in the init and python-services images; the workspace check refuses `/etc/hostname`
(0644); front's `SecretStore` refuses 0444 and 0660.

### What step B branches must change (review 4)

- Nothing judges health but the gateway's verdict. A service's `data/check` may ask its
  loopback port directly; the relay is the gateway's job, through `data/probe`. Do not
  add a relay or listener test to `data/check`, and do not call `data/check` from
  anywhere else.
- `BP_GATEWAY_CHECK` and `BP_GATEWAY_CHECK_TIMEOUT` no longer exist; drop them.
- A test that expects a green `/healthz`, `/healthz/child` or `/healthz/services` needs a
  relay target that answers the service's probe.
- Every launcher and check that reads a secret reads it through `/opt/bp/lib/secret`
  (sh, or `subprocess` from Python, as `event-router-serve` does) or, in Python code that
  cannot run it, imports `secretfile` from `/opt/bp/lib` (the python-services image ships
  it there). Never `open()`, `cat` or `read_text()` a secret. New images that read
  secrets ship `secretfile.py` byte for byte and add it to
  `test_the_reader_is_one_file_in_every_place_that_reads_a_secret`.
- A test that writes a secret file by hand writes it 0440 or 0640.
- (Review 5) See "What step B branches must change (review 5)" below: a fixed destination
  for every credential, and no link anywhere on a secret's path.

## After the fifth review (2026-11-17): fixed destinations; no link on a secret's path

Codex's fifth review (761e1e4..e2bad0f) failed two MEDIUM findings. Both are fixed by
mechanism.

1. **An environment variable chose where event-router's token went**
   (`services/event-router/data/check:48`). With `BP_EVENT_ROUTER_URL` pointing at another
   loopback listener that mimicked `/health` and the 401, line 90 sent it the bearer token
   (the regression test saw 3 requests reach the mimic). The option is removed, not
   narrowed: the check's destination is `ENDPOINT = ("127.0.0.1", 8085)`, a constant, and
   the launcher `event-router-serve` binds the same constant (`BP_EVENT_ROUTER_HOST` and
   `BP_EVENT_ROUTER_PORT` are gone), so no variable can move the router and leave 8085 to
   another listener. The tests reach their fake router through a copy of the check whose
   one `ENDPOINT` line names it, Task 2.1's pattern for the store helpers. The image never
   ships such a copy. The one pass found the same shape in the workspace health check
   (`BP_STATE_PORT`): now `ENDPOINT = ("127.0.0.1", 8300)`, and the exporter listens on
   `LISTEN = ("0.0.0.0", 8300)` (`BP_STATE_LISTEN`, `BP_STATE_PORT` gone).
2. **`O_NOFOLLOW` protected only the file's own directory** (`lib/secretfile.py:80`).
   `os.open()` of the directory's whole path followed a link in any earlier component, so
   `<tmp>/link/real/token` was read. The reader now walks from `/`: the path must be
   absolute with no `..`; `/` is opened, then each directory relative to its parent's
   descriptor (`dir_fd`) with `O_NOFOLLOW|O_DIRECTORY` (`O_PATH` on Linux, `O_SEARCH` on
   macOS, so search is enough, as for a plain lookup); the file relative to the last one with
   `O_NOFOLLOW`; then `fstat`, the mode rule and the read on that descriptor, as before. A
   refusal names the component: "the path of secret X has a symbolic link or a
   non-directory at /tmp/link; refused". `secretfile.py --directory <path> <label>` runs the
   same walk for a directory; `lib/secret`'s write forms (`--generate`, and `--copy` and
   `--put` through `publish`) ask it of the secrets root before `mkdir`, `chgrp`, `chmod`
   or a write, because those act by path (`refuse_root_links`). The three copies are
   byte-identical again.

   Trusted root: `/`. Measured on the `:dev-stepa` images with compose's mounts and
   hardening (throwaway `docker run --rm`): no secret path has a link in any component.
   `/secrets` is a plain image directory; `/secrets/<svc>` is the volume's subpath mount
   (`/secrets` itself in init); `/run` (front) is a tmpfs mount point. No reader of ours
   reads a secret under `/run` (qdrant's and valkey's tmpfs configs are vendor, compose
   `cat`). See `docs/base-images.md` R8-13.

### Every sender of a file-based credential (the one pass, A)

"Env" = whether any environment variable could change the host, port, scheme or path the
credential goes to. Variables that choose only the SOURCE (`BP_SECRET`, the helper;
`BP_SECRETS_DIR`, `BP_HOME_SECRETS`, `BP_STATE_TOKEN`, the file) cannot send the real
credential anywhere new, so they stay.

| Image | Sender | Credential | Destination | Env before | Now |
|---|---|---|---|---|---|
| python-services | `services/event-router/data/check` | `event-router/token` | `127.0.0.1:8085` `/events` | `BP_EVENT_ROUTER_URL` (http, loopback host, any port) | constant `ENDPOINT`; reads only `BP_SECRET`, `BP_CHECK_REQUEST_TIMEOUT` |
| python-services | `libexec/event-router-serve` (listener) | receives it | binds `127.0.0.1:8085` | `BP_EVENT_ROUTER_HOST`, `_PORT` | the same constant |
| python-services | `stack-gateway` (relay probe, relay), `stack-gateway-check`, `bin/healthcheck` | none: the probe GET has no credential; the relay carries front's requests to `127.0.0.1:<BP_GATEWAY_FORWARD target>`, pinned to `8180:8085` by `test_reachability_matches_the_design` | - | - | unchanged |
| init | `lib/qdrant-collection` | `firststart/qdrant-api-key` | `qdrant:6333` | none (Task 2.1, S3 finding 2) | unchanged, pinned by `test_store_helpers_have_a_fixed_endpoint_and_read_only_bp_secret` |
| init | `lib/pg-health-role` | `firststart/postgres-superuser`, `-bp-health` | `postgres:5432` | none (Task 2.1) | unchanged, same test |
| init | `lib/qdrant-token`, `bin/init`, `bin/healthcheck`, `firststart/*.sh`, `firststart-stores/*.sh` and `*.check` | none sent: the token is derived locally; the steps run the two helpers above | - | - | - |
| workspace | `bin/healthcheck` | `project-state/token` | `127.0.0.1:8300` `/v1/summary` | `BP_STATE_PORT` | constant `ENDPOINT`; reads only `BP_STATE_TOKEN` |
| workspace | `libexec/bp-project-state` (listener) | receives it | binds `0.0.0.0:8300` | `BP_STATE_LISTEN`, `BP_STATE_PORT` | constant `LISTEN` |
| front | bphome `probes.py` | `postgres-bp-health`, `valkey-health`, `qdrant-token` | `postgres:5432`, `valkey:6379`, `qdrant:6333` | none: function defaults, and `default_sources()` passes none; bphome reads only `BP_HOME_SECRETS` | unchanged |
| front | bphome `project.py` `workspace_source` | `project-state-token` | `workspace:8300` | none (pinned by `test_bphome_band.py`) | unchanged |
| front | bphome `collector.py`, `app.py`; `bin/healthcheck`; `bphome-serve`, s6 `bphome/run` | none sent (`bin/healthcheck` asks `BP_FRONT_HEALTH_URL`, loopback only, with no credential) | - | - | - |
| vendor stores | compose healthchecks: `psql -h 127.0.0.1`, bash `/dev/tcp/127.0.0.1/6333`, `valkey-cli -h 127.0.0.1` | their own passwords and key | fixed in compose's text | `psql` would honour `PGPORT` from the container's environment; compose sets none | **not changed** (compose, vendor images; for the conductor) |

### Secret paths not opened through the reader (the one pass, B)

After the change, every secret file the image trees and the home app read goes through
`secretfile.py` (`read`, or `--directory` for the root). What remains, each named:
- **compose (vendor stores)**: `cat /secrets/...` in postgres' initdb script and health
  check, qdrant's config and health check, valkey's config and health check, and
  `POSTGRES_PASSWORD_FILE`. Not moved, as in review 4 (vendor images, no Python); only init
  writes those directories (0440).
- **Shell pre-checks that follow links**: `lib/secret`'s `load_value` (`-d`, `-x`, `-e`, `-f`,
  `-r`) only refuse, with an early reason; the reader decides. `secure_existing`'s `chgrp` and
  `chmod`, and the write forms' `mkdir`, write, `ln` and `mv`, act by path; they now run after
  `refuse_root_links` (the root's whole path) and `refuse_links` (the root, the service
  directory and the file). init's `bin/healthcheck` runs `[ -f ] / [ -L ]` and `ls -lnd` by
  path after the reader passed; they only add refusals (the exact 0440 and group). For any of
  these, a link swapped in between the check and the act needs write access to `/secrets`,
  which only init, the writer, has.
- bphome `SecretStore.values()` lists the folder by path (`os.listdir`); it reads names only,
  and each value through the reader.
- Not secrets: `[ -r ]` / `[ -f ]` on the image's own lists, steps and markers (`bin/init`,
  `firststart/*.sh`, `firststart-stores/*`).

### The two tests that failed under load (D)

| Test | Timing assumption | Now |
|---|---|---|
| `test_no_surface_is_green_in_any_failure_mode[child down]` | the first sample came right after "started svc"; with the fixture's `BP_GATEWAY_SETTLE=0`, run 1 rightly counts healthy until the gateway sees `exit 3`. Under load (reproduced 1 in 12 with 40 CPU burners) one verdict finished first: `/healthz` and `/healthz/child` green, the next two surfaces red "not running" | waits (30 s deadline) for the gateway's log `svc exited with code 3; restart 1 in`, the premise "the child is down"; every later run must run 60 s first. 0 in 20 under the same load |
| `test_healthcheck_ends_a_check_tree_that_ignores_sigterm` | the tree (sh and a descendant) had to record both pids inside a 1 s limit; the 5 s bound counted interpreter start-up; the orphan had 1 s to be reaped (launchd on macOS). Not reproduced in 15 runs each under CPU and process-churn load | a 3 s limit; waits for both pids (30 s); the bound counts from then (limit + 3 s); 15 s for the tree to be gone (a survivor loops forever, so it is still caught). Negative control: `run-bounded` with `os.kill(leader)` instead of `killpg` fails it |

Same assertions in both: no surface green with the child down; the timeout reason, a bound
on the time after the limit, and no process of the tree left.

### Rules changed

| Rule | Before | Now | Why |
|---|---|---|---|
| the event-router check tests (`test_router_check_*`) | `BP_EVENT_ROUTER_URL` pointed the shipped check at the fake | a copy whose `ENDPOINT` line names the fake (`router_check_at`); the "not http on loopback" case is gone with the variable | Finding 1. |
| the workspace check tests (`test_project_state.py`) | `BP_STATE_PORT` | a copy (`check_at`) beside a copy of the reader | Finding 1's pattern. |
| `test_reader_refuses_links_non_regular_files_and_size` | "the directory of secret L is a symbolic link or not a directory; refused" | "the path of secret L has a symbolic link or a non-directory at <dir>; refused" | Finding 2: one reason for a link at any depth, naming where. |
| the compose anchor's healthcheck comment (mutant `python-service-anchor-health-exit-0`, golden `PY_TEST`) | "BP_SERVICE's data/check, then the gateway's relay and health listener." | "Asks the gateway's one verdict (child, BP_SERVICE's data/check, relay probe)." | C: Docker's check has asked the verdict since review 4. |

Added (offline): `test_router_check_sends_the_token_only_to_event_router_s_fixed_endpoint`
(`BP_EVENT_ROUTER_URL`, `_HOST`, `_PORT` at a mimic: it receives nothing),
`test_router_check_and_launcher_have_one_fixed_endpoint`, the `ancestor` row of
`test_router_check_sends_the_token_only_under_the_mode_rule` (no token sent);
`test_the_healthcheck_sends_the_token_only_to_the_exporter_s_fixed_port`,
`test_the_check_and_the_exporter_share_one_fixed_port`; in `test_secret_file_rule.py`:
`test_reader_refuses_a_symbolic_link_at_any_depth_of_the_path[first|middle|immediate]`,
`test_reader_refuses_a_link_at_the_first_component_below_the_root` (macOS `/var`),
`test_reader_refuses_a_linked_file_dot_dot_and_a_relative_path`,
`test_reader_walks_the_path_component_by_component`,
`test_reader_command_line_checks_a_directory`,
`test_lib_secret_refuses_a_link_above_the_secrets_root` (read, `--generate`, `--put`; nothing
written through the link), `test_the_home_app_and_the_workspace_refuse_a_link_above_their_secrets`.
Seen failing: at b1d5a36 15 router and 7 workspace tests; at c51929b 11 (the first and middle
depths were read; `lib/secret` printed the value through the link).

In the images (`:dev-stepa`, rebuilt from e6b4777): event-router behind its gateway, started
with `BP_EVENT_ROUTER_URL`, `_HOST` and `_PORT` all pointing at a mimic on `:9999`, is green on
all four surfaces and the mimic receives 0 requests; with `BP_SECRETS_DIR=/tmp/link/secrets`
(`/tmp/link -> /`) the check is red with the link's reason and the reader exits 5, while
`/secrets/event-router/token` reads; the workspace check under `BP_STATE_PORT` at a mimic is
red with no exporter and green with it (the exporter, started with the old variables, serves
on `0.0.0.0:8300`), the mimic receiving 0; front's `SecretStore` refuses `/tmp/link/...`;
init's `--generate` and `--copy` work on a fresh volume.

### What step B branches must change (review 5)

- A service's `data/check` and its launcher send or bind a credential only at a fixed
  destination, a constant in the script (event-router: `ENDPOINT = ("127.0.0.1", 8085)` in
  `data/check`, the same constant bound by `event-router-serve`). No `*_URL`, `*_HOST` or
  `*_PORT` variable may choose where a token, key or password goes, nor where the listener
  the check talks to binds. A store or peer the check calls is a compose name and port,
  written as a constant (Task 2.1's `qdrant:6333`, `postgres:5432`).
- The tests reach their fakes through a copy of the script whose one `ENDPOINT` line names
  the fake (`router_check_at` in `tests/unit/test_python_services_runtime.py`), and a test
  pins the constant and that the script reads no variable but its source (`BP_SECRET`) and
  its time limit. Add one such pair per service.
- Variables may still choose a SOURCE (`BP_SECRET`, `BP_SECRETS_DIR`) or a time limit.
- Secret paths are absolute, with no `..` and no link in any component; the reader refuses
  anything else. Do not mount a secrets directory through a link.

## Task 2.11 (2026-11-17): out of memory from the container's own memory.events

The gateway now reads its container's cgroup v2 `memory.events` from two constant paths,
`PROC_SELF_CGROUP` and `CGROUP_MOUNT` (see `docs/plan.md`, Task 2.11 "As built"). Every
`/healthz/services` entry gains an `oom` block, and after any OOM kill every surface ends with a
note.

| Rule | Before | After | Why |
|---|---|---|---|
| `test_gateway_restarts_its_child_and_reports_it` | `set(entry)` was the five keys | the five keys plus `oom` | The entry gains the block; the schema stays `bp-service-health/1` because the change only adds fields. |
| `test_gateway_reports_the_last_exit_after_a_restart_that_holds`, `test_healthz_services_answers_the_one_service`, `test_relay_probe_green_only_with_this_service_s_answer` | the entry compared whole | compared without `oom`, through `quiet()`, which first asserts the block records no kill (`kills` 0 or unknown, `service_kills` 0, `last_at` null) | These run the shipped gateway, which reads the host's real cgroup (none on macOS, so "unknown"). The rest of each comparison is unchanged. |
| `start_gateway` fixture | always the shipped script | `script=` runs a test copy (`gateway_reading`) whose two cgroup lines name a fake | Step A review 5's pattern: tests use a copy, and the image never ships one. |

Added (offline, real processes):
- In `tests/unit/test_python_services_runtime.py`:
  - `test_the_oom_counter_paths_are_fixed_constants`: the two lines appear once each; the
    gateway reads only its nine documented variables; `OomWatch()` takes no argument in
    `amain`.
  - `test_the_shipped_gateway_ignores_variables_that_name_a_cgroup`.
  - `test_the_counter_s_file_comes_from_proc_self_cgroup` (11 cases) and
    `test_memory_events_parsing` (9 cases).
  - `test_an_oom_killed_child_is_out_of_memory_on_every_surface[SIGKILL|137]`,
    `test_a_sigkill_without_a_rise_is_a_plain_kill`, `test_a_rise_while_the_child_runs_is_a_note_only`
    (a real grandchild), `test_the_last_oom_stays_as_a_note_after_a_restart_that_holds` and
    `test_a_check_killed_out_of_memory_is_not_the_service_s`.
  - `test_an_unknown_counter_is_reported_never_a_crash` (6 cases).
  - `test_the_child_s_oom_score_is_raised_above_the_gateway_s` and
    `test_the_child_runs_with_the_raised_oom_score` (Linux only).
- In `tests/unit/test_bphome.py`:
  `test_an_out_of_memory_service_light_is_red_with_the_reason_and_a_memory_fix`.
- Container tests, for the conductor: `tests/container/test_oom.py::test_oom_killed_service_reported`
  and `::test_oom_kill_of_another_process_is_a_note`. Their memory limit is an override passed to
  the harness for that stack only. `compose.test.yaml` is unchanged, so no other test stack gets
  the limit.

Seen failing at 6bd85cb, against c98000e's gateway and home app: 44 failed, 1 skipped (Linux only).

### What step B branches must change (Task 2.11)

Nothing. The gateway covers every service in the image, and a light needs no change. Two notes:
- A test that compares a whole `/healthz/services` entry from the shipped gateway compares it
  through `quiet()`.
- A test of a service killed by SIGKILL should expect `killed by signal 9 (SIGKILL)` unless the
  container's count rose.

## Kept as they were, and still binding

The one secret mount per container (`test_init_mounts_secrets_read_write_and_others_read_only_subpaths`),
group reach (`test_secret_groups_reach_only_their_owner_and_init`), secrets only from their own
files (`test_scripts_take_secrets_only_from_their_own_files`), one writer per volume
(`test_volume_owners_match_each_writer`), the internal network only
(`test_stores_only_on_internal_network`) and the names (`test_container_names_follow_the_prefix`).
Their logic did not change; only the data they read (`SECRET_DIRS`, `SERVICES`) did.

## Added

- `test_one_service_per_container`: `BP_SERVICE` equals the compose name and the image ships it,
  exactly one own secret mount, `init: true`, and no string the container sees names another
  service's `/secrets`, `/data` or `/opt/bp/services` path; its only other volume is
  `<svc>-data` at `/data/<svc>`.
- `test_service_uids_are_distinct_and_match_the_image_table`: compose `user:` equals the image's
  `opt/bp/etc/services` row (uid = gid); no two of our containers share a uid except init and
  firststart; no service uid is a secret group. The vendor stores keep their images' users
  (postgres and valkey are both 999 in their images, pinned by `VENDOR_USERS`), so the
  distinctness rule covers our own containers, which is what call 2 states.
- `test_reachability_matches_the_design`: `BP_GATEWAY_ALLOW` equals the `REACH` row
  (event-router: front), every relay is `8180:<the service's loopback port>`, and the health port
  and listen address are the gateway's defaults (8099, 0.0.0.0), never overridden.
- `test_each_role_image_is_built_by_one_container_and_shared_by_the_rest`.
- `tests/unit/test_python_services_runtime.py::test_gateway_restarts_its_child_and_reports_it`
  (offline, a fake child that exits 3: restarts after 1 s then 2 s, red with the count and the
  last exit while down, the gateway stays up), with
  `test_gateway_reports_the_last_exit_after_a_restart_that_holds`,
  `test_gateway_forwards_sigterm_to_the_child_then_exits`,
  `test_gateway_kills_a_child_that_ignores_sigterm`,
  `test_gateway_refuses_a_service_the_image_does_not_ship`,
  `test_gateway_exits_for_its_own_failure_before_starting_the_child`,
  `test_gateway_needs_one_forward_pair` and `test_restart_backoff_doubles_to_30_s_and_resets_after_a_stable_run`.
- Container tests for call 10's checks on event-router (S3, run by the conductor): see
  `tests/container/test_event_router.py`.
- `tests/container/test_images.py::test_python_services_image_has_no_s6_and_one_user_per_service`
  (no s6 or execline path, no `/init`, `/package`, `/command`, `/etc/s6-overlay`; a user and group
  per services-table row; one service directory per row).
- `tests/unit/test_compose_harness.py::test_signal_command_passes_the_command_line_and_signal_as_arguments`
  and `::test_signal_command_matches_only_the_service_process`, for the harness's
  `signal_service()`, which replaces `s6-svc` in the container tests.

## Seen failing before the code

- S1 tests at 63be315, against the s6 image: 55 failed, 11 passed.
- S2 tests at 17b8799, against the S1 code: 35 failed, 169 passed.
- S3 `tests/build/test_measure.py` at 5c9a4f6, against the unchanged `build/measure.py`: 22
  failed, 84 passed.
- S3 harness tests, without `signal_command()`: 2 failed (then 72 passed with it).
- S3 container tests are not run as a suite here (the conductor runs it). Two `test_images.py`
  bodies were run by hand against the step A image (`:dev-stepa`, throwaway `docker run --rm`
  only): both pass; against the old s6 image (`:dev`) both fail. `signal_command()` was run in a
  throwaway step A container: SIGSTOP froze event-router (state T, the health check failed),
  SIGCONT resumed it, SIGKILL was followed by the gateway's restart (`restarts: 1`).
