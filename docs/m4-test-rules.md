# Milestone 4: test rules that changed, and why

Milestone 4 ("Claude Code inside") changes what several offline rules describe. Each slice
records here every rule it changed, with the reason; none is relaxed silently. The binding
spec is `_handoff/2026-11-17/installer/spec-m4-claude-code-inside.md`; the facts it rests on
are `_handoff/2026-11-17/installer/m4-s0-claude-code-facts.md`. File
`tests/unit/test_compose_config.py` unless named.

## Slice S2: Task 4.10, the egress allow-list (2026-11-18)

Open calls relied on: 7 (a) an egress proxy container, 8 (a) the proxy lands before the
install, 9 (a) fixtures in every container run.

What it adds: the `egress` container (the `-python-services` image, uid 7109, one child
`services/egress/run` under `stack-gateway`, the proxy on the constant `127.0.0.1:3128`, relay
`8180:3128`), the networks `install` and `agent` (both `internal: true`), the image's
allow-list `/opt/bp/etc/egress/allow` (root 0644), and the tests. Nothing uses the proxy yet:
the installer (slice S3) and the terminal (slice S9) attach to it later.

### The allow-list

Only the hosts the S0 facts file (claim 8, Anthropic's "Network access requirements" table)
confirms Claude Code needs for the three functions the spec's outbound table allows:

| Name | Row | Purpose |
|---|---|---|
| `downloads.claude.ai` | O2 | the pinned binary and its manifest (Task 4.1) |
| `claude.ai` | O3 | claude.ai account sign-in |
| `claude.com` | O3 | the sign-in page that redirects to claude.ai |
| `platform.claude.com` | O3 | OAuth token exchange, refresh and revocation |
| `api.anthropic.com` | O4 | model requests (it also carries feature flags and telemetry events; a name cannot split them) |

Left off, so refused and logged: the telemetry and error-reporting hosts (Datadog),
`storage.googleapis.com` (the installer before 2.1.116; plugin install counts), `github.com`,
`raw.githubusercontent.com` and `registry.npmjs.org` (plugins, marketplaces, release notes;
the plugins are seeded offline, open call N10 puts no git host on the list, and the
registries are Task 4.9's), `mcp-proxy.anthropic.com` (claude.ai connectors), `code.claude.com`
(documentation), `sso.claude.com` (organisation SSO sign-in; a Pro or Max subscription does not
use it). Adding a name is a reviewed pull request: `test_egress_allow_list_pinned` pins the file
entry for entry.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `SERVICES` (also `tests/unit/test_compose_golden.py`) | nine services | plus `egress` | The new container. |
| `SERVICE_UIDS`, `LOOPBACK_PORTS` | event-router, a2a-gateway | plus `egress: 7109`, `3128` | Spec section 2 table: 7109 is the next uid after M3's bphome 7108. `test_service_uids_are_distinct_and_match_the_image_table` still pins compose against the image's table. |
| `REACH` | event-router, a2a-gateway | plus `egress: front, workspace, claude-install` | The spec names `workspace,claude-install`. front comes first, as for every service: the home app's light for every long-running container reads the gateway's `:8099`, which the same allow list guards, and front already has its own route out on `edge`, so the relay gives it nothing new. |
| `test_reachability_matches_the_design` | every service container on `internal` only | `SERVICE_NETWORKS`: egress on `edge`, `install`, `agent`; every other one still on `internal` only | The one way out has to reach outside; it joins no network with a store or the exporter. |
| `test_stores_only_on_internal_network` | front, workspace, init, firststart, the rest on `internal` | plus `egress: {edge, install, agent}` | As above; every other branch unchanged. |
| `test_one_service_per_container` | exactly one own `/secrets/<svc>` mount | the same, except `CREDENTIAL_FREE = {egress}`: no secrets mount at all, no `SECRET_DIRS` row, no group | Spec section 2 table: egress "holds no credential". This is stricter for egress, not an exemption: zero mounts and zero groups. `test_init_mounts_secrets_read_write_and_others_read_only_subpaths` and `test_secret_groups_reach_only_their_owner_and_init` already require exactly that of a container without a `SECRET_DIRS` row, unchanged. |
| `DEPENDS` (`test_dependencies`) | a row per container | plus `egress: {}` | No volume, no secret, nothing init writes: it waits for nothing. |
| `tests/unit/test_python_services_runtime.py::test_services_table_lists_every_shipped_service_with_its_own_uid` | two rows | plus `egress 7109` | The image's table. |
| `tests/unit/test_python_services_runtime.py::test_every_service_declares_a_relay_probe_only_it_answers` | every probe asks for a 2xx | the same, except `REFUSING_PROBES`: egress's probe must be exactly `GET /`, `405`, `bp-egress: refused` | The proxy serves CONNECT only and refuses every other request with one fixed body, as the brief requires; there is no 2xx answer to a GET. The rule's point, that the relay reached this service and nothing else, holds: the marker is the fixed body's own words (`test_the_relay_probe_asks_for_the_fixed_refusal` pins it to `REFUSAL_BODY`). The exception names one service and one exact probe. |
| `tests/unit/test_python_services_runtime.py::test_scripts_are_executable_with_the_image_interpreters` | the existing scripts | plus `egress-proxy`, egress's `data/check` and `run` | New scripts. |
| `tests/unit/test_bphome.py` light counts, `fake_sources()`, `test_default_sources_cover_every_light` | 8 lights | 9, with `egress` ("Outbound proxy") after `a2a-gateway` | Plan Revision 8, call 6: one light per long-running container. |
| `tests/container/test_home.py`, `test_project_band.py` | 8 lights | 9, egress green in every isolation check | The new light. |
| `tests/container/compose_harness.py` `SERVICE_COMMANDS` | two rows | plus egress's command line | So `signal_service()` can stop the proxy in a later test. |
| The goldens | | regenerated with `regen.py --i-reviewed-the-diff`: the `egress` service and the `agent` and `install` networks added, nothing else changed | Same commit as the compose change. |

### Added

- `test_only_egress_and_front_join_a_network_with_outside_access` (`outside_access_violations`,
  in `RULES` as `outside`): the one network that is not internal is `edge`, and it holds front
  and egress only; every other network, declared ones no service joins included (read from the
  `--no-interpolate` model), is internal; `install` and `agent` hold egress only
  (`NETWORK_MEMBERS`; slices S3 and S9 add `claude-install`, `workspace` and `front` here, each
  with its reason); no service sets a `network_mode` other than `none`. Mutants: a2a-gateway on
  edge, workspace on agent or install, egress on internal, agent, install or internal not
  internal, a second open network.
- `test_egress_holds_no_credential` and `test_shipped_stack_has_no_enforcement_off_switch`
  (`egress_violations`, in `RULES` as `egress`): no volume of any kind (nothing can mount over
  the list), no group, exactly the gateway's three variables, no `extra_hosts`, `dns`,
  `configs`, `secrets`, `entrypoint`, `command`, `sysctls`, ports or capabilities, user
  7109:7109, `/tmp` its only tmpfs; no service in the shipped or test stack mounts anything under
  `/opt/bp`; the proxy's code reads no argument and no environment. Mutants: a secrets mount,
  a tmpfs over the list's directory, an extra variable, `extra_hosts`, a `command`.
- Mutant `egress-health-exit-0` on egress's own block (the step B rule: one per block).
- `tests/unit/test_egress_proxy.py`: the pinned list and its parser (wildcards, addresses,
  upper case, trailing dots, ports, bad labels, numeric last labels, non-ASCII, duplicates, an
  empty list, links and non-files refused); the address rules (loopback, private, CGNAT,
  link-local, multicast, reserved, unspecified, not global, IPv4-mapped, NAT64, 6to4, Teredo);
  an in-process proxy with a fake resolver and dialler: a listed name on 443 tunnels to the
  address it checked, everything else gets the one fixed body before any lookup, a forbidden
  or stack-service answer is refused, unresolvable or unreachable is 502 or 504, the log holds
  no header and no tunnel byte, malformed names log as `-`, repeated refusals are counted, the
  tunnel cap and the head, idle and total limits, an unforeseen exception answered with the
  fixed 502 and logged by its class only (52b0d28, failing, then 7a915b8); the real script as a process: hostile proxy
  variables and planted modules change nothing, a bad list stops it (exit 2), SIGTERM ends it;
  the service's `run`, `data/check` (green against the real proxy, red against an impostor,
  nothing listening or a bad list) and relay probe; the image build's list check.
- `tests/unit/test_bphome_egress.py`: the Outbound proxy light.
- `tests/container/test_workspace_egress.py` with `compose.egress-fixtures.yaml` (test only):
  the health check, the uid and process tree, no credential, the list pinned and immutable to
  egress's uid and to 7400 (bp's future uid), the loopback listener and who the gateway lets
  through; the plan's default-deny pair (`test_unlisted_fixture_reachable_with_enforcement_off`,
  the control, through a list written into a temporary override; then
  `test_unlisted_fixture_refused_with_enforcement_on` with the shipped list),
  `test_unlisted_address_by_ip_refused`, `test_alternate_dns_does_not_bypass`,
  `test_ipv6_does_not_bypass`, `test_egress_refuses_private_and_stack_destinations`,
  `test_egress_log_holds_no_tunnel_content`,
  `test_outside_name_does_not_resolve_on_an_internal_only_network` (spec S0 F6, which S0 did not
  measure: this test is the experiment) and `test_existing_containers_gained_no_route_to_egress`.
  The fixtures use the public-unicast subnet `11.0.0.0/24` (spec S0 F8, also unmeasured: the
  fixtures file is that experiment).

### What later slices must change

- S3 (claude-install): add `claude-install` to `NETWORK_MEMBERS["install"]`, and replace the
  fixture caller's alias `claude-install` in `compose.egress-fixtures.yaml` with the real service
  (two containers cannot hold one name on one network). If
  `test_outside_name_does_not_resolve_on_an_internal_only_network` fails, give claude-install
  `dns: ["127.0.0.1"]` (spec Task 4.10, DNS).
- S9 (terminal): add `workspace` and `front` to `NETWORK_MEMBERS["agent"]`; the same DNS rule
  for workspace.
- Every slice that adds a compose service adds it to the proxy's `STACK_NAMES`
  (`test_stack_names_are_compose_services` fails until it does), as for front's Ollama relay.
- Task 4.9 adds the registries (O5, O6) to the list, each under its row's comment, in the
  same pull request as the gate.
- S4 sets the proxy address `http://egress:8180` in the managed `env` (Task 4.7).

### Seen failing before the code (S2)

The tests at f0c728d, against main 2c6e48e (no egress): in the touched files, 43 failed and
108 errors. Three mutant cases (`a2a-gateway-joins-edge`, `internal-not-internal`,
`second-open-network`) already passed there, because the unmutated file breaks the new rule on
main (no egress on edge), not because the mutation was caught.

Two of the new source-scan tests were corrected after that commit, before the code commit:
they matched the word "environ" inside the proxy's docstring, and now inspect the code's names,
attributes and imports with `ast`, which is stricter (it also refuses `exec`, `eval`,
`__import__`, `subprocess` and any module outside a fixed set). `outside_access_violations`
also gained the `--no-interpolate` model, after the `second-open-network` mutant showed that a
declared network no service joins is absent from the resolved model.

The container tests were not run by this slice's builder; the conductor runs the suite.

## Slice S3: Task 4.1, the Claude Code install (2026-11-18)

Open calls relied on: N2 (a) a one-shot `claude-install` as uid 7401 owning the volume, N3 (a)
our code downloads Anthropic's artifact and checks the lock's sha256 (no Anthropic script),
7 (a) the egress proxy is the only way out, 8 (a) the proxy landed first (S2), 9 (a) fixtures in
every container run.

What it adds: the `claude-install` one-shot (the `-workspace` image, user 7401:7401, entrypoint
`/opt/bp/libexec/bp-claude-install`, network `install` only, the `claude-code` volume at
`/opt/claude-code`, no environment, no secret, no group, no health check; it waits for init and a
healthy egress, and nothing waits for it yet); the `claude-code` volume (7401:7401 0750); the
image's copy of the pin `/opt/bp/etc/claude-code.lock`; `build/wolfi-workspace.lock`; users bp
(7400) and claude-install (7401) in the image; stack-gateway's three files through the named
context `bpgateway`; the link `/usr/local/bin/claude -> /opt/claude-code/current/claude`.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `SERVICES` (also `tests/unit/test_compose_golden.py`) | ten services | plus `claude-install` | The new one-shot. |
| `ONE_SHOT` | init, firststart | plus `claude-install` | It runs once and exits (`restart: "no"`); `healthcheck_violations` therefore requires it to have no health check, and `long_running()` leaves it out. |
| `DEPENDS` (`test_dependencies`) | a row per container | plus `claude-install: {init: completed, egress: healthy}`; its `restart` is pinned to `"no"` | init gives the empty volume its owner; egress is its one way out. |
| `NETWORK_MEMBERS` (`outside_access_violations`) | `install: {egress}` | `install: {egress, claude-install}` | Spec section 2 table. `agent` still holds egress alone (S9). |
| `test_stores_only_on_internal_network` | branches for front, egress, workspace, init, firststart | plus `claude-install: {install}` | Every other branch unchanged. |
| `VOLUMES`, `test_volume_owners_match_each_writer` | seven volumes | plus `claude-code`, pinned to `7401 7401 0750` | The spec says 0755. The existing rule refuses any world-accessible volume root, and rules are not loosened: 0750, and the terminal (S9) reads it through group 7401. Its one writer is claude-install, whose user equals the owner (the rule's generic branch, unchanged). |
| `test_each_role_image_is_built_by_one_container_and_shared_by_the_rest` | | plus: the workspace image runs exactly `workspace` and `claude-install` | The installer has no build key of its own. |
| `test_project_and_services`, `test_dependencies` and the rest on the test model | the test stack has every service | unchanged: `claude-install` is in the test model too, scaled to 0 | So every rule still sees it. |
| `tests/container/compose_harness.py` `stack_problems` (with `tests/unit/test_compose_harness.py`) | every service has a container | a service the config scales to 0 must have **no** container (a leftover one is a problem); every other service as before | `compose.test.yaml` scales `claude-install` to 0, so no test stack downloads the 316 MiB release (open call 9 a). |
| `tests/unit/test_bphome.py` `EXEMPT` and its one-shot check | init, firststart; each must be `restart: "no"` and waited for | plus `claude-install`; every exempt service must also have no health check; `UNWAITED_ONE_SHOTS = {claude-install: S9}` names the one nothing waits for yet, and for it the rule requires that nothing waits for it in any way | Nothing may wait for the installer until the terminal does: making the exporter wait would hide the project band behind a 316 MiB download. Light counts stay 9 (a one-shot has no light). |
| `tests/unit/test_dockerfiles.py::test_one_python_base_across_the_roles` | every stage installs `wolfi-python.lock` | `ROLE_LOCKS`: the workspace installs `wolfi-workspace.lock`, every other role as before | `tests/build/test_wolfi_workspace_lock.py` keeps every `wolfi-python.lock` line in it at the same version, so "one Python" still holds. |
| `egress-proxy` `STACK_NAMES` (`test_stack_names_are_compose_services`) | ten names | plus `claude-install` | The test requires every compose service. |
| `tests/build/test_check_images_lock.py::test_the_variables_match_compose_yaml` | `BP_INIT_IMAGE` is the one variable read twice (init, firststart) | `BP_WORKSPACE_IMAGE` is also read twice (workspace, then claude-install), and claude-install's block has no `build:` | The installer is a second container of the -workspace image, the firststart pattern. Found by the full offline suite after the failing-test commit; extended in the code commit. |
| `tests/container/test_workspace_egress.py`, `compose.egress-fixtures.yaml` | the caller `egress-client` with the alias `claude-install` | the real `claude-install` service, scaled back to 1, with a pause in place of the installer | Two containers cannot hold one name on one network; the caller is now the real image, uid and network. |
| The goldens | | regenerated with `regen.py --i-reviewed-the-diff`: `claude-install` added (in the test golden with `pull_policy: never` and `scale: 0`), init's read-only mount of `claude-code`, the workspace's `bpgateway` context, the `claude-code` volume; nothing else changed | Same commit as the compose change. |

### Added

- `claude_install_violations` (in `RULES` as `install`), with
  `test_claude_install_is_a_credential_free_one_shot_with_constant_destinations` and
  `test_test_stacks_never_run_the_installer`: the workspace image without a build key, user
  7401:7401, `restart: "no"`, exactly the installer as entrypoint, no command, no environment,
  network `install` only, exactly the `claude-code` mount read-write, `/tmp` its only tmpfs, no
  group, `extra_hosts`, `dns`, ports, sysctls, labels or health check, the hardening, and the two
  dependencies; in the shipped stack nothing waits for it; the test override changes only `scale`
  (0) and `pull_policy`. Mutants: joins internal, joins edge (caught by `outside`), a proxy
  variable, `extra_hosts`, a `command`, an entrypoint that pipes Anthropic's install script, a
  secrets mount, another uid, `restart: unless-stopped`, a host bind behind the volume.
- `test_claude_code_volume_has_one_writer_and_no_other_reader_yet` and
  `test_the_workspace_image_takes_the_gateway_from_python_services`.
- `tests/unit/test_claude_install.py` (66 tests): the installer against a TLS fixture origin (a
  throwaway CA made by the `openssl` CLI in a temporary directory) and the real egress proxy
  class with the shipped allow-list. Constants only; the code reads the environment only in its
  clean re-exec and runs nothing else; hostile proxy, CA and path variables change nothing; the
  image lock equals `components.lock`'s entry; 22 malformed locks refused with exit 2 and no
  connection; a link, writable or foreign lock; an unknown machine; each machine's own platform;
  the first install (one tunnel, the exact request, one line per stage, the exact tree and
  modes); a one-byte checksum mismatch; wrong or missing Content-Length, a long body, truncated
  bodies; five redirect codes and four error codes (no body printed); egress's refusal; no
  proxy; a non-HTTP proxy; an untrusted and a wrong-name certificate; an idempotent rerun that
  connects nowhere; repairs of `current` and the mode without network; a tampered file; planted
  links in the final place and for `versions`; an install root that is a link or group-writable;
  leftover temporary files; a real SIGKILL just before the rename, during the download (the
  partial file is 0600) and before the `current` switch; two runs at once; the fixture binary,
  a shell script that would leave a marker, is never run.
- `tests/unit/test_workspace_image.py` and `tests/build/test_wolfi_workspace_lock.py`.
- `tests/container/test_workspace_claude_install.py` (not run by this builder):
  `test_claude_code_not_in_image_layers` (every layer of `docker save` and the history: no
  regular file named claude, no file with either sha256, the one link; an empty mount point
  owned 7401:7401 0750) and, with the new marker `live` (in `pytest.ini`; the internet is needed),
  one real install per module: `test_claude_install_downloads_through_egress_only` (egress opened
  only `downloads.claude.ai:443`), `test_claude_code_version_matches_lock`,
  `test_claude_code_glibc_need_is_met_by_the_image` (the ELF version needs, read; S0 F10),
  `test_claude_install_second_start_makes_no_request`, `test_claude_binary_not_writable_by_bp`.

### What later slices must change

- S9 (terminal): `workspace` waits for `claude-install` (`service_completed_successfully`); remove
  it from `UNWAITED_ONE_SHOTS`; mount `claude-code` read-only with `group_add: ["7401"]`; extend
  `test_claude_code_volume_has_one_writer_and_no_other_reader_yet` with that reader. If
  `test_outside_name_does_not_resolve_on_an_internal_only_network` fails, `claude-install` gets
  `dns: ["127.0.0.1"]` too (then `claude_install_violations` must allow exactly that value).
- S8 (exporter under the gateway): the gateway's `healthcheck` comes through `bpgateway` then.
- Task 4.4: the terminal's packages go into `build/wolfi-workspace.lock`, each named in
  `EXTRA` of `tests/build/test_wolfi_workspace_lock.py`.
- A new Claude Code pin: change `components.lock`, then regenerate the image's copy with
  `python3 build/check_tools_lock.py --image-lock > images/workspace/rootfs/opt/bp/etc/claude-code.lock`.

### Seen failing before the code (S3)

The tests at f3f26f3, against b5b4be8 (S1 + S2): in the touched files, 38 failed and 65 errors.
Three corrections to the tests after that commit, before the code commit: the loader registers
the module in `sys.modules` before running it (a dataclass needs that); the expected tree no
longer lists `current/claude` (`Path.rglob` does not descend through a link); the in-thread proxy
cancels its tasks on close. The installer reads with `read1` (a buffered `read(n)` waits for all
n bytes, which the mid-download kill test showed). The container module was renamed from the
spec's `tests/container/test_claude_install.py` to `tests/container/test_workspace_claude_install.py`:
pytest's default import mode cannot collect two test modules with one basename, and the unit
module keeps the spec's `tests/unit/test_claude_install.py` (the S2 module is
`test_workspace_egress.py` the same way).
