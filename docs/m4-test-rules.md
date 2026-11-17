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

### Seen failing before the code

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
