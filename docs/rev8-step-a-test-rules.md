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
