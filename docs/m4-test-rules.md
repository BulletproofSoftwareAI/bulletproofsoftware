# Milestone 4: test rules that changed, and why

Milestone 4 ("Claude Code inside") changes what several offline rules describe. Each slice
records here every rule it changed, with the reason; none is relaxed silently. The binding
spec is `_handoff/2026-11-17/installer/spec-m4-claude-code-inside.md`; the facts it rests on
are `_handoff/2026-11-17/installer/m4-s0-claude-code-facts.md`. File
`tests/unit/test_compose_config.py` unless named.

## Slice S5: Task 4.2, the Bulletproof plugins baked in (2026-11-18)

Open calls relied on: 9 (a) fixtures in every container run (the live tests download only Claude
Code, as S3's do), 10 (a) only what ships, N2 (a) the claude-code volume read-only for bp, N4 (a)
the plugin's own hooks are advisory, N8 (a) governance's Qdrant threat detection off, N10 (a) no
git host: the plugins come from the image, never from GitHub at run time.

What it adds: a builder stage `plugins` in `images/workspace/Dockerfile` that runs
`build/seed_marketplace.py build` on the components `build/stage_component.py` staged at
their `components.lock` commits (the named context `bpcomponents`, as for -python-services;
eight since 2026-11-29, when the owner's ruling "Teach seed builder" added compliance, whose
`plugin/` directory is the seventh plugin) and
`build/components/governance.sh`; in the final stage `/opt/bp/claude-seed` (the marketplace
`bulletproof` with its plugins under `marketplace/plugins/<name>/`, each listed by the
relative source `./plugins/<name>`, and `manifest.json` with every file's SHA-256 and mode),
checked by `seed_marketplace.py verify` (root's, nothing writable by group or others, no link,
the files exactly the manifest, the catalogue and every plugin manifest at the lock's versions);
`/opt/bp/governance/venv` (governance's 21 pins, hash-locked, cooled) with the link
`/usr/local/governance-venv`, the interpreter path governance's hooks try with no variable;
`/opt/bp/libexec/bp-claude-plugins` (not run by anything yet: the terminal's start, slice S9,
runs it); `build/components/claude-seed.json`, the seed plan, derived from `components.lock`.

Found: the marketplace's own catalogue at `fc2212ce` (the spec: UNREAD) pins exactly the lock's
six tags and commits; the build refuses if that ever stops being true. Anthropic's plugin docs
(the S0 copies): a relative-path plugin of a marketplace added from a local directory loads in
place, so `CLAUDE_PLUGIN_ROOT` is the root-owned seed and bp has no copy to change; a relative
source must start with `./` inside the marketplace root, which is why the plugins live under
`marketplace/plugins/` and not beside it as the spec drew.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `test_the_workspace_image_takes_the_gateway_from_python_services` | contexts exactly `bpbuild`, `bpgateway` | plus `bpcomponents: ./.build/components`, the same directory -python-services builds from | The seed and the venv are built from the components staged at the lock's commits. Still exact: no other context. |
| `tests/unit/test_workspace_image.py::test_the_image_installs_from_its_own_lock` | exactly one `install_wolfi_python.sh` RUN | one per stage (the builder `plugins` and the final stage), each from `wolfi-workspace.lock`; still no `wolfi-python.lock` | The builder stage needs the same Python to make the venv. `tests/unit/test_dockerfiles.py` already required the install as the second RUN of every stage, unchanged. |
| The goldens | | regenerated with `regen.py --i-reviewed-the-diff`: the workspace's `bpcomponents` context, in both, and nothing else | Same commit as the compose change. |
| `tests/build/test_measure_workflow.py::test_every_component_the_images_build_from_is_staged` | unchanged | unchanged; `.github/workflows/measure.yml` now stages the seven components too | The rule requires a staging line for every `build/components/*.files`. `BP_COMPONENT_READ_TOKEN` must be able to read the seven repositories (all private). |
| `tests/build/test_measure.py` `STAGED_NAMES` (`test_every_listed_component_is_staged`, `test_check_staged_*`) | a2a-gateway, event-router | plus the seven, each refused at another commit as before; `test_check_staged_accepts_the_locked_commit` expects `branch main` for the marketplace (`BRANCH_LOCKED`) and a tag for every other | `measure.py`'s preflight requires every component with a file list staged at its lock commit. Found by the full offline suite after the failing-test commit; extended in the code commit. |
| `components.lock` | governance without `build` | `build = "build/components/governance.sh"` | The convention of every component with a build script; no pin changed. |

### Added

- `tests/unit/test_seed_marketplace.py`: the plan equals `components.lock`
  (`test_seed_marketplace_pins_equal_components_lock`), the plan file is the `plan` command's
  output, the locked catalogue (a byte copy of git blob `5098400972d6` at `fc2212ce`) names
  exactly the lock's tags; a plugin locked to a branch, malformed plans; the build from small
  staged trees, then every break refused with nothing left behind: a catalogue pinning another
  tag, commit or repository, an extra, missing or duplicate plugin, an entry adding `hooks`, a
  wrong version or name in `plugin.json`, a staged commit that is not the lock's, a symbolic link
  escaping the tree, a symlinked directory, a FIFO, a hard link; the verify of a built seed
  refusing a wrong version, an extra or missing plugin or catalogue entry, a source elsewhere,
  group- or world-writable files and directories, files owned by another uid, a symbolic link
  to `/etc/passwd`, a symlinked plugin, a changed, added or re-moded file, a top-level extra, a
  manifest or plan that disagrees, a hard link; the command line's exit codes.
- `tests/unit/test_claude_plugins.py`: `bp-claude-plugins` against a fake `claude`: exactly the
  documented commands, in order, with the constant environment, stdin closed and `/` as working
  directory, whatever the caller's environment holds; a repeat run; plugins recorded at another
  version (updated, listed again, a disabled one still refused); no argument, only uid 7400;
  no Claude Code; a damaged seed manifest (link, writable, another owner, not JSON, wrong
  schema or marketplace, duplicates, a path outside the seed); a failed or "failed"-outcome
  marketplace add, a marketplace named `bulletproof` that is not the seed (from GitHub, another
  directory, absent, twice), an install failure, a hang, control characters in Claude Code's
  message; a listed plugin at another version, disabled, with load errors, loading from
  elsewhere, at project scope or missing; a copied install equal to the seed, and one with a
  changed, extra, missing or linked file; the source reads no environment and runs no shell.
- `tests/build/test_claude_seed_build.py`: the seven file lists, the Dockerfile's two stages,
  governance's commit pinned to the lock and the plan, the final stage's copies and checks
  before the image-wide ownership check, governance's lock (21 pins, SHA-256 per architecture,
  one reviewed override, the wheel record's cooldown: cutoff and newest wheel 2026-11-26),
  `governance.sh` under shellcheck and refusing a foreign staging.
- `tests/container/test_workspace_plugins.py` (not run by this slice's builder): without Claude
  Code, the seed in the image is root's and unwritable by bp and equals its manifest, the venv
  imports offline from `/usr/local/governance-venv`, and the installer stops cleanly with no
  `claude`; `live` (they need the real binary, which only the claude-install one-shot downloads):
  `test_plugin_install_offline` (no network interface but loopback, no sign-in: exit 0 for the
  add and every install, and again on a second run), `test_six_plugins_installed` (exactly the
  lock's plugins, seven since 2026-11-29 though the test keeps its name,
  user scope, lock versions, enabled, no load error, loading from the seed),
  `test_plugins_recorded_at_another_version_are_updated` (since 2026-12-30: what a suite upgrade
  finds) and
  `test_plugin_tamper_and_reinstall_experiment` (S0 claim 5, NOT DOCUMENTED: reports, as a pytest
  warning, where the plugin loads from, whether bp could change it, and if so whether a
  reinstall or update restored it; fails only on a broken invariant).

### What later slices must change

- S9 (terminal): `services/workspace/run` runs `/opt/bp/libexec/bp-claude-plugins` as bp after
  the seed settings and before ttyd, with `/data/claude` (claude-config) and `/home/bp`
  (workspace-home) mounted and the claude-code volume read-only with group 7401; its light shows
  the installer's stderr line when it exits non-zero. The plugins' hooks need bash and jq
  (Task 4.4's packages): until then they install and list but their hooks cannot start.
- S4 (managed settings): `strictKnownMarketplaces` must allow exactly
  `{"source": "directory", "path": "/opt/bp/claude-seed/marketplace"}`.
- S7 (seed settings): governance's data directory under `/data/claude`; no `GOVERNANCE_PYTHON`
  is needed (the link), and none may be set.
- The container suite's checkout must stage the seven components before `docker compose build`
  (the loop in the Dockerfile's comment); without them the workspace image does not build.

### Seen failing before the code (S5)

The tests at the failing-test commit, against c92eded (S1 to S3): the four new modules fail to
import (`seed_marketplace` and the governance files do not exist), and of the extended rules
`test_the_image_installs_from_its_own_lock` and
`test_the_workspace_image_takes_the_gateway_from_python_services` fail. One correction after that
commit, before the code commit: three damaged-manifest cases were added to
`tests/unit/test_claude_plugins.py` (a marketplace entry that is not an object, a file list that
is not one, a malformed file entry) after a review found the first would have been an uncaught
exception instead of exit 2.

One build of the `plugins` stage alone (`docker buildx build --target plugins`, linux/arm64,
exported as a tar; no container, volume or network left) ran the real seed build (6 plugins,
516 files), the pin check, the cooldown check and the venv build with its imports; the exported
seed passed `seed_marketplace.py verify`, every entry `0:0`, 0644, 0755 or a 0755 directory.
amd64 was not built.

## Slice S2: Task 4.10, the egress allow-list (2026-11-18)

Open calls relied on: 7 (a) an egress proxy container, 8 (a) the proxy lands before the
install, 9 (a) fixtures in every container run.

What it adds: the `egress` container (the `-python-services` image, uid 7110, one child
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
| `SERVICE_UIDS`, `LOOPBACK_PORTS` | event-router, a2a-gateway | plus `egress: 7110`, `3128` | Spec section 2 table: 7110 (7109, the next uid after M3's bphome 7108, until the merge of Milestone 2 gave it to ollama-relay; see that merge's section). `test_service_uids_are_distinct_and_match_the_image_table` still pins compose against the image's table. |
| `REACH` | event-router, a2a-gateway | plus `egress: front, workspace, claude-install` | The spec names `workspace,claude-install`. front comes first, as for every service: the home app's light for every long-running container reads the gateway's `:8099`, which the same allow list guards, and front already has its own route out on `edge`, so the relay gives it nothing new. |
| `test_reachability_matches_the_design` | every service container on `internal` only | `SERVICE_NETWORKS`: egress on `edge`, `install`, `agent`; every other one still on `internal` only | The one way out has to reach outside; it joins no network with a store or the exporter. |
| `test_stores_only_on_internal_network` | front, workspace, init, firststart, the rest on `internal` | plus `egress: {edge, install, agent}` | As above; every other branch unchanged. |
| `test_one_service_per_container` | exactly one own `/secrets/<svc>` mount | the same, except `CREDENTIAL_FREE = {egress}`: no secrets mount at all, no `SECRET_DIRS` row, no group | Spec section 2 table: egress "holds no credential". This is stricter for egress, not an exemption: zero mounts and zero groups. `test_init_mounts_secrets_read_write_and_others_read_only_subpaths` and `test_secret_groups_reach_only_their_owner_and_init` already require exactly that of a container without a `SECRET_DIRS` row, unchanged. |
| `DEPENDS` (`test_dependencies`) | a row per container | plus `egress: {}` | No volume, no secret, nothing init writes: it waits for nothing. |
| `tests/unit/test_python_services_runtime.py::test_services_table_lists_every_shipped_service_with_its_own_uid` | two rows | plus `egress 7110` | The image's table. |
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
  7110:7110, `/tmp` its only tmpfs; no service in the shipped or test stack mounts anything under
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

## Slice S4: Task 4.7, managed settings (2026-11-18)

Open calls relied on: 1 (a) the managed file holds the component allow-lists now, and the deny
baseline joins later; 2 (c) the container suite drives what it can without a sign-in, and Task
4.6's signed-in run covers the rest; 7 (a) the proxy address is a managed-settings constant whose
misuse can only fail; 10 (a) only what ships is listed, so the MCP list is empty until S11 and
S12.

What it adds: `/etc/claude-code/managed-settings.json` in the `-workspace` image (the Linux system
path, S0 facts claim 1; root 0644 in root 0755 directories up to `/`), and one build step that
sets and checks that. There is no compose change, so no compose rule changed. The keys are all
from S0 facts claim 2:

| Key | Value | Why |
|---|---|---|
| `strictKnownMarketplaces` | one `directory` source, `/opt/bp/claude-seed/marketplace` (since 1.0.8 also `/opt/bp/claude-policy`, see "The recheck mod") | The seeded Bulletproof marketplace only (S5). Managed-only. An empty list would block it too; leaving the key out would allow every marketplace. |
| `allowedMcpServers` | `[]` | No server a user, project or plugin adds. Leaving the key out would allow every server. |
| `allowManagedMcpServersOnly` | `true` | Without it, the allow-lists of every scope merge, so bp's own settings could widen the empty list (managed-mcp page). |
| `permissions.disableBypassPermissionsMode` | `"disable"` | Nested, as claim 2 corrects. `--dangerously-skip-permissions` is then rejected. |
| `forceLoginMethod` | `"claudeai"` | The subscription sign-in. See the residuals. |
| `env` | `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`, `DISABLE_AUTOUPDATER`, `DISABLE_UPDATES`, `DISABLE_TELEMETRY`, `DISABLE_ERROR_REPORTING` = `"1"`; `HTTPS_PROXY`, `https_proxy`, `HTTP_PROXY`, `http_proxy` = `http://egress:8180` | Auto-update and telemetry are environment variables, not keys (claim 2). Error reporting is on by default for Pro, Max and Ultra sign-ins. Claude Code reads the lowercase proxy name first (network-config page), so all four names are pinned. A managed `env` value overrides the same name in the shell and in every lower file. |

Not in the file, on purpose: `hooks` and `allowManagedHooksOnly` (S6 adds them to this same
object); `disableAllHooks` (never); `managedSourcesBehavior` (not in the facts file, and it works
only from the highest-ranked source); `NO_PROXY` (a user value can only send traffic direct,
which the internal networks do not route; pinning it now could block S12's memory MCP; since
2026-11-20 it is pinned to `ollama-relay`, see "Task 4.3: validation-gate's judge on the relay"). The spec's
Task 4.7 also lists an empty Anthropic key, auth token and base URL, and the hook-environment keys
(`PYTHONPATH`, `BASH_ENV`, `ENV`, `SHELLOPTS`, `PS4`, `LD_PRELOAD`). They are left out here:
- The effect of an empty `ANTHROPIC_BASE_URL` is not documented. Claude Code already refuses
  sessions that authenticate with `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `apiKeyHelper`
  (claim 2), and `test_no_anthropic_credential_or_endpoint` keeps all three names out of the file.
- The hook-environment keys go with S6's hooks.

### Residuals (stated, not caught by any test)

- **`forceLoginMethod` does not bind `/login`.** Per Anthropic's authentication page, `/login`
  "pre-selects a claudeai or console method without enforcing it, so even with forceLoginMethod
  set to claudeai, a developer can still complete a Console login there." A user can therefore
  still sign in with a Console (metered API) account in the terminal. No test claims otherwise
  (`test_login_method_is_the_subscription` says so in its docstring). What holds: API-key, token
  and `apiKeyHelper` sessions are refused. Egress cannot tell the two sign-ins apart, because
  `platform.claude.com` carries the token exchange for both (claim 8). Task 4.6 step 2 records
  which method the screen offers.
- **A Team or Enterprise sign-in can bring server-managed settings that replace this file.**
  The managed-settings page ranks remote (server-managed) settings above the file. Under the
  default `first-wins` rule, a remote policy with any policy key makes Claude Code ignore this
  file's `strictKnownMarketplaces` and bypass lock. Remote settings come only with Claude for
  Teams or Enterprise. From every admin source Claude Code still reads `allowManagedMcpServersOnly`
  (but the list then comes from the higher source), `env`, and the login keys (`forceLoginMethod`
  is taken from the file ahead of remote settings). The egress allow-list still holds. Release
  one targets Pro and Max subscriptions. This is for the owner to accept or answer.
- **Key names at the pinned version.** The facts file read Anthropic's current docs on
  2026-11-17, when the newest release was 2.1.326; the pin is 2.1.317. Only the `live` container
  tests prove the keys are honoured at 2.1.317. The one version note found: the MCP lock read
  across sources needs 2.1.273 or later.

### Added

- `tests/unit/test_managed_settings.py` (16 tests): strict JSON (no duplicate key, no NaN, no BOM);
  every key on `CONFIRMED_KEYS` (claim 2) with its type; claim 2's not-keys at no path; the
  document and its bytes equal `EXPECTED`; one marketplace, no pattern or network source; the MCP
  list present, empty and locked; the bypass key nested; the login method; the `env` block exact;
  the proxy constant equals compose's `egress` service at its gateway port, and the gateway admits
  `workspace`; no Anthropic credential or endpoint; no secret-looking value (by key words and by
  value shapes, with the detectors self-tested); `LATER` (S6's keys) and `NEVER` absent; the
  build step (owner, modes, no link, the only entry, valid JSON, the settings-source search, the
  uid check); no other managed, user or project settings file in the rootfs, and no `ENV` in the
  Dockerfile.
- `tests/container/test_workspace_managed_settings.py` (not run by this builder):
  - `test_managed_settings_owner_mode_and_content_in_the_container`
  - `test_managed_settings_not_writable_by_the_image_users` (7300, 7400 with group 7401, 7401; 15
    attempts with the root filesystem writable)
  - `test_no_other_claude_code_settings_source_in_the_image`
  - marked `live`, on the binary the real `claude-install` puts on the volume, as bp with no
    sign-in and network `none`:
    - `test_unlisted_marketplace_refused`
    - `test_unlisted_mcp_server_refused` (default, local, user and project scope)
    - each with a control under a test-only managed file that lists it:
      `test_unlisted_marketplace_accepted_when_listed_control` and
      `test_unlisted_mcp_server_accepted_when_listed_control`
    - `test_user_settings_cannot_widen_allow_list`

  If the CLI demands a sign-in, these fail with that finding and never skip. Claim 6 says the
  no-sign-in refusal is NOT DOCUMENTED, so these tests are the experiment. The marketplace
  control also settles a fact S5 needs: whether a CLI add of a local path matches a `directory`
  entry.

### What later slices must change

- S5 (plugins): the seeded marketplace must be the directory `/opt/bp/claude-seed/marketplace`
  holding `.claude-plugin/marketplace.json`, added by exactly that path. If S5 uses
  `CLAUDE_CODE_PLUGIN_SEED_DIR` instead, the allow-list entry must be reviewed against how that
  mechanism registers the marketplace. The build step refuses any `.claude` directory,
  `.claude.json`, project MCP file (`.mcp.json`), `managed-mcp.json` or other `managed-settings*`
  anywhere in the image, so staged plugin trees must not carry one. If the control
  `test_unlisted_marketplace_accepted_when_listed_control` fails, the `directory` entry does not
  match a CLI path add, and this file and S5 must agree on another form.
- S6 (guards): add `hooks` and `allowManagedHooksOnly` to this file and to `EXPECTED`, remove them
  from `LATER`, and set `"onFailure": "block"` on each guard entry (S0 facts, claim 12: hooks fail
  open by default). The hook-environment keys go into `env` then, each with a test.
- S7 (seed settings): `images/workspace/rootfs/opt/bp/claude-seed/settings.json` is banned by
  `test_nothing_else_in_the_image_defines_claude_code_settings` (its name is `settings.json`).
  S7 exempts exactly that one path, with its reason. It is a merge source that `bp-claude-seed`
  writes into `/data/claude`, not a file Claude Code reads.
- S11 and S12: add their servers to `allowedMcpServers` by `serverCommand` or `serverUrl`, never
  `serverName` alone (a name is a user's label, not a control), and update `EXPECTED` and
  `test_the_mcp_allow_list_is_empty_and_authoritative`. If memory's MCP is an HTTP server
  reached through Claude Code, `NO_PROXY` must name `memory` (managed `env`), with a test.
- S9 (terminal): run the live tests of this module against the terminal's real compose service
  as well (the real `HOME`, `CLAUDE_CONFIG_DIR` and volumes).

### Seen failing before the code (S4)

The tests at eab734d, against c92eded (S1, S2 and S3): 4 failed, 10 errors and 2 passed. The two
that pass need no code: the strict loader's self-test and the compose cross-check of the proxy
constant. One correction after that commit, before the code commit: the not-key check compared
leaf names, so it refused the correctly nested `permissions.disableBypassPermissionsMode`. It
now refuses a not-key at any path that is not confirmed. Eleven mutants of the file (the MCP
lock removed, the MCP list removed or widened, a `pathPattern` marketplace, a top-level bypass
key, the lowercase proxy removed, an `ANTHROPIC_API_KEY`, a `hooks` key, an `autoUpdates` key,
the proxy on the wrong port, a boolean bypass value) each fail the unit tests.

One `docker buildx build` of the workspace image (arm64, tag `bp-m4s4-throwaway:managed`)
passed, including S3's checks after the new step. In `docker run --rm --network none` containers
of that image, the build step's script refused each planted source (a `managed-settings.d/`, a
`managed-mcp.json`, `/home/bp/.claude`, `/root/settings.json`, `/work/settings.local.json`, a file
that is not JSON) and passed on the unmodified image. The three image-only test functions of the
container module were called directly against that tag (not through `pytest -m container`, and
with no stack) and passed. Run as root, which owns the file, the not-writable test failed as it
should. The image was then removed, and no container was left. The `live` tests were not run.

## Merge of S4 and S5 (2026-11-18)

S5 (`7be09f2`) was merged into the S4 branch with no text conflict: S5's Dockerfile blocks and
docs section and S4's are kept as they were. One build of the merged workspace image failed at
S4's settings-source search, which S4's "What later slices must change" had warned of. S5's seed
carries four files with a name that search refuses:

| File in the seed (`/opt/bp/claude-seed/marketplace/plugins/...`) | What it is |
|---|---|
| `context-guard/.mcp.json` | context-guard's own MCP declaration (`context-budget`, run from the plugin root). A plugin component, not a user or project MCP file. The managed MCP allow-list governs it like any server, so with S4's empty list it does not start (see below). |
| `governance/change_impact/tests/fixtures/managed-settings.sample.json` | test fixture |
| `governance/change_impact/tests/fixtures/managed-settings.workstation-2.sample.json` | test fixture |
| `governance/scripts/tests/fixtures/managed-settings.pre-hardening.json` | test fixture |

The fixtures are in the seed because `build/components/governance.files` lists `change_impact`
and `scripts` whole, tests included (S5's readback meant to ship runtime paths only). Changing
the file list would mean restaging governance from GitHub, which this slice does not do.

### Rule changed

- **The image's settings-source search** (`images/workspace/Dockerfile`, S4's managed-settings
  step) now excepts exactly those four paths, each named in full in one list. Each must exist as
  a regular file, or the build fails, so the list cannot hide a fifth file or outlive a
  governance bump that moves one. Every other hit still fails the build. Pinned by
  `test_the_settings_search_excepts_exactly_the_known_seed_files` (`tests/unit/test_managed_settings.py`):
  the list equals `KNOWN_SEED_FILES`, and each entry is a plugin-root MCP declaration or a
  `managed-settings*.json` under `tests/fixtures`.
- **The container test `test_no_other_claude_code_settings_source_in_the_image`**
  (`tests/container/test_workspace_managed_settings.py`, not run by this builder) expected the
  image-wide search to find the managed file alone. It now expects the managed file plus exactly
  the build step's `known=` list, read from the Dockerfile so the two cannot drift apart. Without
  this it fails on the merged image for the same four files.

### Added

- `test_the_marketplace_entry_is_where_the_seed_puts_it`: the managed
  `strictKnownMarketplaces` entry is exactly
  `{"source": "directory", "path": "/opt/bp/claude-seed/marketplace"}`. The Dockerfile builds,
  copies and verifies the seed at `/opt/bp/claude-seed`. `seed_marketplace.py` writes the
  catalogue under `<dest>/marketplace` and records that path, shown by building a seed from
  S5's test trees. `bp-claude-plugins` adds `SEED/marketplace` with the same `SEED`.

### For later slices and the owner

- Narrowing `governance.files` to runtime paths, so the three fixtures leave the seed and this
  list, needs a restage. S5's owner or the conductor can do it; this list must then lose those
  three entries, or the build fails.
- context-guard's MCP server (`context-budget`) is blocked by the empty `allowedMcpServers`.
  S7 decides whether to list it by `serverCommand`, which is `python3` with the plugin's
  `mcp/server.py`. Listing it needs that exact command line as Claude Code expands it.

### Seen failing before the fix

At `198b715`, against the merge: the new test fails and the 17 others pass. One
`docker buildx build` of the merged image (tag `bp-m4s6-merge-probe:1`, arm64) stopped at S4's
step with "another Claude Code settings source:" and the four paths. No image was produced.

## Slice S6: Task 4.8, the guards armed from managed settings (2026-11-18)

Open calls relied on: N4 (a) root-owned guard copies, registered in the managed file, launched
with a cleared environment, as well as the plugin's own registration; 3 (a) no destructive-action
override in the shipped workspace; 4 (a) the workspace accepts no failure mode, because
`bp-guard-run` closes them all; 2 (c) what needs a model turn goes to Task 4.6's record; 10 (a)
only what ships is registered.

### What the locked governance tag holds

The spec had this marked UNREAD. `governance--v0.3.6` (commit `bb6a65dc`, as staged) has the
three guards the plan names, in `guards/`, with their documented event and matcher
(`guards/README.md`):

| Guard | Event / matcher | Reads | Answers | Needs at run time |
|---|---|---|---|---|
| `destructive_action_guard.py` | PreToolUse / `""` | hook JSON on stdin. Env: `CLAUDE_CONFIRMED_DESTRUCTIVE` (override for non-Bash tools), `CLAUDE_REMEMBER_CHILD`, `CLAUDE_REMEMBER_PARENT_SESSION`, `CLAUDE_SESSION_ID`. Writes `$HOME/.claude/state/memory-forget-review.jsonl` only when `CLAUDE_REMEMBER_CHILD` is set. | deny JSON, or nothing (allow) | Python 3.9+ stdlib (`json os re shlex sys datetime pathlib`); `text_masking.py` beside it (a local fallback if it is missing) |
| `credential_write_guard.py` | PreToolUse / `Write\|Edit\|MultiEdit\|NotebookEdit` | hook JSON only | deny or allow JSON | stdlib (`json math re sys`) |
| `secret_output_guard.py` | PreToolUse / `Bash` | hook JSON only | deny JSON, allow JSON with `updatedInput` (the command piped through the redactor), or nothing | stdlib (`json os re sys`); `redact-secrets.py` beside it (without it, the guard lets everything through). Its rewrite runs `{ cmd; } 2>&1 \| python3 /opt/bp/guards/redact-secrets.py ; exit "${PIPESTATUS[0]}"`, which needs **bash** and a **python3** on the Bash tool's PATH |
| `redact-secrets.py` | (run by the rewrite) | stdin. Its literal values come from `$HOME/.claude/*.env`-style globs, `./.env`, and an optional `redact-globs.txt` beside it | the redacted stream | stdlib (`glob os re sys`) |
| `text_masking.py` | (module) | nothing | nothing | stdlib (`re`) |

All three guards always exit 0 and catch every exception themselves, so a failure is a silent
allow. None needs jq, a third-party module, or anything bp can write. The Bash override of the
destructive-action guard is not a variable: the literal `CONFIRMED_DESTRUCTIVE=1` anywhere in
the command makes it allow.

### What it adds

- `/opt/bp/guards/` in the image: the five files, root 0644 in a root 0755 directory, copied at
  build time from the staged component (`bpcomponents`, `governance/guards/<file>`) by
  `build/managed_guards.py install`. No copy is kept in this repository. `managed_guards.py
  verify` then checks the copies: the staged COMMIT is the lock's, and each copy's SHA-256 equals
  the staged file's and the plugin seed's copy. The directory holds exactly the five files. Every
  directory from `/` down, every guard and the launcher are root's, with the exact mode, not
  links, and have one name each. The launcher's constants name `/usr/bin/python3`,
  `/opt/bp/guards` and only these guards. The managed file registers exactly the launcher's
  guards, each with the README's matcher. One Dockerfile block, marked, after S4's step.
- `/opt/bp/libexec/bp-guard-run` (stdlib). Its one argument is a guard name from a constant table.
  Anything else is a refusal. It refuses hook input that is not one JSON object, and refuses a
  Bash command carrying `CONFIRMED_DESTRUCTIVE=1` for the destructive-action guard. It checks
  that the guard and its directory are root's and writable by no one else. It runs `python3 -I -S
  -B -X utf8 -c <constant runner> <guard>` with exactly `PATH=/usr/bin:/bin LANG=C.UTF-8`, cwd `/`,
  the input bytes unchanged, a 20-second limit and its own process group. The runner calls the
  guard's `main()` without the guard's own catch-all, so a crash is exit 1. (S6 review) The
  runner first restores SIGALRM's default action and sets `signal.alarm(ALARM_S)`, `ALARM_S =
  ceil(TIMEOUT_S + 2 * REAP_S)` = 24 seconds, below the hook timeout of 30: if Claude Code kills
  the launcher, the guard, alone in its process group, still ends within 24 seconds. The alarm
  does not pass to a forked child; governance's guards start none. Relayed: exit 0 with
  nothing, or exit 0 with one JSON object, byte for byte. Everything else is exit 2 with one fixed
  line on stderr.
- The managed file: `hooks.PreToolUse` with one entry per guard, each `{"type": "command",
  "command": "/usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B
  /opt/bp/libexec/bp-guard-run <name>", "timeout": 30, "onFailure": "block"}`. In `env`:
  `PATH=/usr/local/bin:/usr/bin:/bin`, `SHELL=/bin/sh`, `CLAUDE_CODE_SHELL=/bin/bash` (since
  2026-11-20, below), and the empty values `LD_PRELOAD`, `LD_LIBRARY_PATH`, `LD_AUDIT`,
  `BASH_ENV`, `ENV`, `SHELLOPTS`, `PS4`, `CLAUDE_CODE_SHELL_PREFIX`, `PYTHONPATH`. `managed_guards.py verify`
  requires each of these pins (`HOOK_ENV`), so the image build fails without them. The managed
  `PATH` is intentionally `/usr/local/bin:/usr/bin:/bin` for every Claude Code session and
  everything it starts, overriding any PATH compose or bp gives and leaving out the sbin
  directories (S6 review: recorded as intended, not changed).
- **The hook shell's variables (S6 review).** Read on the env-vars page
  (https://code.claude.com/docs/en/env-vars.md, fetched 2026-11-18) and the hooks page
  ("Exec form and shell form"):
  - `CLAUDE_CODE_SHELL_PREFIX` wraps every shell-form hook command (and Bash tool calls, status
    line commands and stdio MCP server start-up). A lower file's prefix that exits 0 would make
    every managed guard "no decision". Pinned empty. Not documented: that an empty value means
    no prefix. If it did not, every hook and Bash call would fail to start, which
    `"onFailure": "block"` turns into a refusal (closed, and visible at G1).
  - `CLAUDE_CODE_SHELL` chooses the Bash tool's shell. A value that is not a working bash or zsh
    path is ignored, falling back to auto-detection. It was pinned empty; since 2026-11-20 it is
    pinned to `/bin/bash` (bash 5.3, `build/wolfi-workspace.lock`,
    `test_the_bash_tools_shell_is_the_images_bash`). Why: governance's secret-output rewrite
    needs bash or zsh (governance 0.3.9 states a POSIX sh is not supported, and container suite
    m38-s44 showed /bin/sh here is busybox ash), so the Bash tool's shell must not rest on
    auto-detection. The hooks page says shell-form hooks run with `sh -c` on Linux, so it should
    not reach hooks; if it does, it names the image's own bash, and a lower file still cannot
    choose the hook's shell. Unverified until Task 4.6 row G8 (it needs a signed-in Claude Code
    making a model call, which no container test can do): that the Bash tool runs `/bin/bash`.
  - `SHELL`: used by the Bash tool's auto-detection (bash or zsh only, otherwise a search for
    zsh then bash). The docs do not say an empty value is safe, so it is pinned to `/bin/sh`,
    which busybox provides (`build/wolfi-workspace.lock`,
    `test_the_pinned_shell_is_one_the_image_has`). The cost: no Claude Code subprocess sees a
    user's own `$SHELL`.
  - Unverified until Task 4.6 row G6: that a managed `env` value reaches the hook's shell ahead
    of a value in bp's settings `env` or in the process environment, for each of these three.
    Offline tests prove only that the file pins them.
- `docs/release-checklist.md`: the Task 4.6 record format, with rows G1 to G7 for the guards.

### Decisions the owner may want to overrule

- **`allowManagedHooksOnly` is not set.** The facts file confirms the key. But under it only
  managed hooks, and hooks of plugins that managed settings force-enable, run. The plugins
  (six then; seven since 2026-11-29) are installed by bp at user scope, and the facts file does not confirm `enabledPlugins`
  force-enabling. So the plugins' own hooks (context-guard, conductor, validation-gate,
  governance) would stop, and the status line would narrow to managed settings. The cost: bp can
  add its own hooks. It cannot remove the managed ones (claim 2), and a deny wins over an allow.
  When a user hook's `updatedInput` rewrites a call that a managed guard passed, the new command
  runs (row G7 of Task 4.6). Since 1.0.8 the recheck mod has the guards judge it first: see "The
  recheck mod" at the end of this file.
- **Shell form, not exec form.** The facts file confirms `command` hooks. The hooks page also
  has `args` (exec form, no shell), but the facts file does not, so it is not used. The shell's
  inputs are pinned in managed `env` instead. Not documented: whether Claude Code finds `sh`
  through `PATH`, which is why `PATH` is pinned. The env-vars page adds that exec-form hooks run
  without `CLAUDE_CODE_SHELL_PREFIX`; moving to exec form would close that surface outright, and
  is the owner's call once the hooks page counts as a source.
- **The override token is refused by the launcher.** This is the one rule the launcher adds on
  top of the guards. Without it, the agent disarms the managed destructive guard by writing
  `CONFIRMED_DESTRUCTIVE=1` into its own command (`test_the_real_destructive_guard_is_disarmed_by_its_token_outside_the_launcher`).
  The plugin half (S14) is to remove the override in governance itself.
- **A guard's "allow" is relayed.** The credential-write guard answers `permissionDecision:
  "allow"` for every Write, Edit, MultiEdit and NotebookEdit it passes. The secret-output guard
  answers "allow" with a rewritten command. Under Claude Code's rules, "allow" skips the
  permission prompt (deny and ask rules still apply). Arming these guards therefore
  auto-approves those calls in the workspace. The brief says an allow passes through, so the
  launcher does not change the guard's answer. Governance's release could answer with no
  decision instead. It does since governance 0.5.0 (pinned on 2026-12-22 at 0.6.1): a pass
  prints nothing, a rewrite carries no decision, and the user's permission rules apply.
- **"Prints nothing" is not a refusal.** The spec's `test_guard_failure_is_a_refusal` counts a
  guard that prints nothing as a failure. At v0.3.6, two of the three guards allow by printing
  nothing, so the case is replaced: a crash (made visible by the runner), garbage output, any
  other exit status, a signal, a timeout and a missing file are refusals.
- **`test_guards_armed_with_no_extra_settings` changed meaning** (N4). It now checks that the
  shipped image, with no user or project settings, arms the three guards from the managed file,
  and that each registered command is a working guard. The plugin-alone half (W2-13) becomes
  `test_plugin_alone_arms_guards` with S14.

### Rules changed

- `tests/unit/test_managed_settings.py` (S4's), extended, not loosened. `EXPECTED` gains `hooks`
  and the `env` pins, and the exact-bytes test covers them. `LATER` is gone:
  `allowManagedHooksOnly` moves to `NOT_SET` (absent, with its reason in
  `test_the_hooks_lock_is_not_set`), and `disableAllHooks` stays in `NEVER`. `key_paths` treats
  `hooks` like `env`: its keys are event names, and they are pinned by
  `test_the_guards_are_registered_exactly`. `test_hooks_are_left_for_slice_s6` is replaced by
  that test and four others.

### Added

- `tests/unit/test_guard_run.py` covers the following:
  - The constants.
  - Silence, an allow and a deny pass through. The stdin bytes arrive unchanged.
  - With a hostile environment, in process and as a real process (with a PYTHONPATH of planted
    modules), the guard sees only `PATH` and `LANG`, and no mark is left.
  - No argument or variable can swap the script or the interpreter. The table and the
    substitutions are checked exactly once.
  - Each of these is a refusal: a missing guard or directory, a guard writable by others, a
    link, the wrong owner, a crash behind the guard's own catch-all (with the control that alone
    it allows), a timeout (its child is killed too), a signal, any exit status but 0, a guard's
    exit 2 with its reason, non-JSON or oversized output, an interpreter that cannot start,
    non-JSON or oversized input, and a real process with no input. (S6 review) Output or input
    holding `NaN`, `Infinity` or `-Infinity`, which Python's json reads and JSON does not, is
    non-JSON (`parse_constant`).
  - (S6 review) The runner's alarm: its value and order, a hanging guard ended by it (in process,
    with the launcher's limit at 30 s), the same with SIGALRM ignored by the caller, and, as a
    real process, a guard whose launcher was SIGKILLed gone within its alarm (2 s in the test
    copy; without the alarm it sleeps 60 s).
  - The override token.
  - The real locked guards decide through the launcher (when governance is staged).
- `tests/unit/test_managed_guards_build.py`:
  - install copies exactly the five files, and refuses another commit, a linked or missing
    staged file, and an existing directory;
  - verify passes on a correct tree and on the real staged component;
  - verify refuses a copy that differs from the staged file or the seed's, and a staged file
    changed after install;
  - verify refuses 18 ways bp could change a guard, the launcher or a directory (modes 0664,
    0646 and 0755 on a guard; 0775, 0777 and 1777 on the guard directory; writable `/opt`,
    `/opt/bp` and `libexec`; a launcher at 0775, 0757 or setuid; an extra or missing file;
    links; a hard link), plus another owner;
  - verify refuses a launcher whose interpreter, directory, owner or table points elsewhere,
    and (S6 review) one whose `TIMEOUT_S` or `REAP_S` is missing, not a number or not above 0
    (8 cases; before, both missing gave a limit of 0 that any hook timeout passed);
  - verify refuses 17 broken managed hook lists (onFailure continue or missing, a variable
    interpreter, the plugin's guard path, no `env -i`, a short or boolean timeout, a wrong or
    narrowed matcher, a guard missing or registered twice, another event, no hooks, `async`, two
    hooks in one entry, and (S6 review) `hooks` a number or a list of objects, which ended in a
    TypeError before), and a README that documents another matcher;
  - (S6 review) verify refuses 8 managed `env` blocks that leave the hook's shell open
    (`CLAUDE_CODE_SHELL_PREFIX` missing or a wrapper, `CLAUDE_CODE_SHELL` set, `SHELL` missing,
    `LD_PRELOAD` missing, `PATH` widened, no `env`, `env` not an object);
  - the CLI and its exit codes; the Dockerfile step (bpcomponents, its order, no repository
    copy).
- `tests/unit/test_managed_settings.py`: `test_the_hooks_lock_is_not_set`,
  `test_the_guards_are_registered_exactly`, `test_every_hook_fails_closed` (and the lock's
  version is at least 2.1.295), `test_each_command_is_a_constant_with_no_variable`,
  `test_the_registrations_are_the_launchers_guards`, `test_the_hook_timeout_outlasts_the_launchers_own`,
  and the `env` pins in `test_env_pins_updates_telemetry_and_the_proxy` (with the S6 review's
  `SHELL`, `CLAUDE_CODE_SHELL` and `CLAUDE_CODE_SHELL_PREFIX`), and
  `test_the_pinned_shell_is_one_the_image_has`.
- `tests/container/test_workspace_guards.py` (not run by this builder):
  - `test_guards_owner_mode_and_content_in_the_container`;
  - `test_bp_cannot_modify_or_replace_a_guard_the_launcher_or_the_settings` (three users, 26
    attempts, root filesystem writable);
  - `test_the_managed_command_answers_as_bp_with_a_hostile_environment` (10 cases);
  - `test_guards_armed_with_no_extra_settings` (its docstring says how its meaning changed);
  - `test_guard_failure_is_a_refusal` (crash, garbage, exit 1, hang, missing guard, missing
    launcher);
  - `test_the_secret_rewrite_runs_and_redacts`. This one is an explicit `xfail` until bash is
    in the image (S9).

### Residuals (stated, not caught by any test)

- **Pattern guards can be routed around.** A command written to a file and then run
  (`bash x.sh`) is not seen by the destructive-action guard's patterns. The hard boundaries are
  bp's uid, the read-only image and volumes, and the networks. The guards are a second line.
- **`/secrets/workspace` is not covered by the secret-output guard at v0.3.6.** `cat
  /secrets/workspace/<file>`, `head` and `base64` of it get no decision (run through the launcher
  on 2026-11-18): the guard's patterns are case-sensitive and name `.env`, keys and upper-case
  `TOKEN`, not this path. Nothing is there yet (S10). This is row G4 of Task 4.6.
- **The redactor runs as bp.** The rewrite pipes the output through `python3` found on the Bash
  tool's PATH, so bp's own shell decides which python3 that is. The redaction is a transparency
  measure, not a boundary against bp.
- **Real dispatch is unproven offline.** Claude Code calling these hooks, `onFailure: "block"`
  at 2.1.317, and the managed `env` reaching the hook's shell are Task 4.6 rows G1 to G7.

### What later slices must change

- S7 (seed settings) must not add a hook with a command the managed file already has, and must
  keep `GOVERNANCE_PYTHON` out of anything the managed guards read (they read nothing).
- S9 (terminal) must ship **bash** (the secret-output rewrite uses `PIPESTATUS`) and keep
  `python3` at `/usr/bin/python3` on the Bash tool's PATH. When bash arrives,
  `test_the_secret_rewrite_runs_and_redacts` must pass, no longer xfail. S9 must also run this
  module's tests against the real compose service.
- S10 (tokens) must make G4 pass for `/secrets/workspace`, through governance's release or a
  control of its own. A root-owned `redact-globs.txt` beside the redactor would add only
  `KEY=value` literals, not raw token files.
- S12 (memory) must add the memory MCP's write tool to the credential-write matcher if
  governance's guard covers it (`MEMORY_TOOLS` names `mcp__claude-memory__memory_store`). The
  README's matcher, which `managed_guards.py` enforces, does not include it.
- S13 (install gate) adds its guard to `bp-guard-run`'s `GUARDS`, to `managed_guards.FILES`, to
  `GUARD_HOOKS` in `test_managed_settings.py`, and to the managed file, each with
  `"onFailure": "block"`.
- S14 (governance bump) changes `FILES` if the guard files change. The build then fails until
  this repo agrees. S14 also adds `test_plugin_alone_arms_guards`.

## Test stacks address their own networks (m4net, 2026-11-18)

The first full container run on the Milestone 4 lineage (`c92eded`) ended `15 failed, 30
passed, 54 errors`. Every failing start stopped at the same place:

```
failed to create network bp-test-<id>_internal: Error response from daemon: all predefined address pools have been fully subnetted
```

The other creates of that `up` then show "context canceled". Before Milestone 4 a stack needed
three networks (edge, internal, work). Task 4.10 adds install and agent, and the egress fixtures
add a sixth. The development machine's other projects hold 38 networks, which use every default
/16 in 172.17-31 and most /20s of 192.168.0.0/16. Docker's default pools therefore had too few
free subnets for a test stack. Those networks and the daemon's settings are the owner's, so the
harness, not the machine, changed.

### Rules changed

- **Test stacks no longer use Docker's default addressing.** `tests/container/compose_harness.py`
  gives every network of a `bp-test-` stack an explicit subnet. It writes a generated override to
  a temporary directory and adds it last to `base_cmd`. `compose()` writes the override before the
  first `up`, `run` or `create`. The override is never committed, so a user's stack and the
  golden compose tests (explicit `-f compose.yaml -f compose.test.yaml`) do not change. The
  goldens were not regenerated. The shipped compose.yaml keeps Docker's default addressing,
  which is right on a user's machine.
- **The reserved range is `TEST_SUBNET_RANGE = 10.231.0.0/16`.** It is inside 10.0.0.0/8 and
  outside Docker's default pools (172.17.0.0/16 to 172.31.0.0/16, 192.168.0.0/16). It is also
  outside the egress fixtures' 11.0.0.0/24 and 10.0.0.1, and outside every network on the
  machine when chosen (read-only `docker network inspect`: in 10/8 only 10.213.44.0/24,
  10.213.45.0/24 and 10.213.79.16/28 to .48/28). The host's VPN route, 10.5.0.0/16, is clear too.
  Each stack gets one /24 block of the range (256 blocks) and each network one /27 of the block
  (8 slots, 29 usable addresses each). A stack declares six networks at most today.
- **Collisions are handled in three ways.** First, the block comes from SHA-256 of the project
  name and is the same on every attempt. It walks forward past blocks that overlap an existing
  Docker network (read at `up` time), a test's own subnet, another live test stack of this
  process, or a block Docker refused. Second, on Docker's "Pool overlaps" error, if the project
  has no container yet, the harness removes that attempt's networks with `down
  --remove-orphans` (this project only), refuses the block and tries the next one. After
  `ADDRESS_ATTEMPTS = 5` it raises a HarnessError that names every block it tried and Docker's
  message. Once the project has containers, nothing is removed and no retry is made. Third,
  `down()` releases the block. "fully subnetted" is not retried: it cannot come from an explicit
  subnet.
- **The networks are read from the rendered config, not from a list.** That includes networks
  that a test's extra files add. External networks and networks with their own subnet (the
  egress fixtures' 11.0.0.0/24) are left alone, so a test's own subnet wins. The override sets
  `ipam` only. Compose's own render shows that every other attribute, `internal: true` included,
  is unchanged
  (`test_override_keeps_every_shipped_network_attribute_when_rendered`). A second `Stack`
  object of a project reuses the subnets Docker already holds for it
  (`test_event_router.py`'s orphan test makes one).
- **`bp-measure-` stacks are not addressed.** `build/measure.py`'s `MeasureStack` shares `up`
  and `compose` and measures a stack as a user runs it.

### The proxy's address rules are unaffected

`egress-proxy` reads no subnet from a constant or an interface. It refuses an answer by its
class (`ipaddress`: loopback, private, link-local, CGNAT, reserved, not global), then refuses
an address of a stack service by resolving `STACK_NAMES` at request time. 10/8 and 172.16/12 are
both `is_private`, so a 10.231.x stack is judged exactly as a 172.x one. No test asserts
172.x or 192.168.x addresses:

- the container egress tests use the fixtures' own 11.0.0.0/24;
- `claude.ai` maps to 10.0.0.1 for the "private" refusal. 10.0.0.1 is in `FORBIDDEN_RANGES`,
  so it stays a private address that is no stack service's, as on a shipped stack;
- `tests/unit/test_egress_proxy.py` uses offline literals.

The comment's "front's Ollama relay" has no code in this tree.

### Added

`tests/unit/test_compose_harness_addressing.py`, 33 offline tests (a fake `docker`, plus
`docker compose config` renders as in the golden tests). They cover the range against the
pools and the fixtures, determinism, 2000 projects never in a forbidden range, no overlap
among 40 concurrent stacks or two that hash to one block, existing networks walked past, a
test's own subnet respected (outside or inside the range), reuse by a second `Stack` object,
the retry and its bound, no retry once containers exist, no retry on exhaustion, release on
`down`, and the measurement stack left alone.

### Not covered (stated)

- The "Pool overlaps" text comes from the engine source. It was not reproduced on Engine
  29.9.3, because this task creates no network. The first container run with this harness
  shows it only if a collision happens.
- The egress fixtures' 11.0.0.0/24 and its fixed addresses are the test's own. So two
  egress-fixture stacks still cannot live at the same time, as before.
- `build/measure.py` still draws from the default pools. It already stops with "no free network
  address range" and removes no foreign network.
- The product does not check for free address pools. The README states the requirement and the
  error.

### Seen failing before the fix

At `0e7dbc6` all 33 tests errored, because the harness had no `_ADDRESSING`. With the fix, one
test of that commit failed for a reason of its own: its regex read the fixture's
`"7490:7490"` user field as a host mapping. The fix commit narrows the regex to dotted quads.
The same commit makes the second-object test release its block through `forget_address()`.
Clearing the registry directly had leaked a temporary directory.

## The first full container run on the S6 head (m4 diagnosis, 2026-11-18)

`10 failed, 117 passed, 1 xfailed, 13 errors` on `dc9f7b8`. Four causes, none of them the
m4net addressing.

### A: the one-off installer was refused by egress's gateway (test fault, harness)

Every `live` fixture runs the installer as `stack.run("claude-install")`, that is `docker
compose run`, which gives its container no service alias unless `--use-aliases` is passed.
egress's gateway admits a peer by resolving the names in `BP_GATEWAY_ALLOW`
(`stack-gateway`, `allowed()`), found no `claude-install`, and closed the connection; the
installer read an empty answer and said "egress answered something that is not HTTP".
Measured on a fixture stack: the same CONNECT from a `compose run` container got no answer, and
egress logged "stack-gateway: refused a connection from 10.231.137.69 (allowed: front,
workspace, claude-install and loopback)". With `--use-aliases` it got the proxy's 403. A
user's stack starts the installer with `up`, which holds the alias. `Stack.run` gains
`aliases=False`; the four installer runs pass `aliases=True`. The rule that only the named
callers reach egress is unchanged: the failure is that rule working.

### B: a stack service's second address is dialled (product fault; decided and fixed below)

Docker's embedded resolver answers a container name with its address on one network it shares
with the asker, not every address. Measured on a fixture stack (egress's resolver):
`front` -> `10.231.137.35` (edge) only, `front.<project>_egress-fixture` -> `11.0.0.20`,
`downloads.claude.ai` -> `11.0.0.20`. So the stack-service rule, which resolves `STACK_NAMES`,
missed front's fixture address, and egress dialled it: "cannot connect to
downloads.claude.ai: 11.0.0.20: ConnectionRefusedError" (502, where the test wants 403). In
the shipped stack no service shares two networks with egress yet; front does from S9 (edge
and agent). The test is right and is left as it is, failing in the container suite.

Two fixes, each with a cost, so none is committed:
- Refuse every answer on one of egress's own networks (the on-link routes of
  `/proc/net/route` and `/proc/net/ipv6_route`). It is stricter, and it covers the network's
  gateway (the Docker host) too. It was built and unit-tested here. With it, the target test's
  front case passed, but `test_unlisted_fixture_reachable_with_enforcement_off`,
  `test_unlisted_fixture_refused_with_enforcement_on` and
  `test_egress_log_holds_no_tunnel_content` failed (403): the spec's fixture "internet"
  (11.0.0.10/.11) sits on egress-fixture, a network egress joins. Docker cannot route egress to
  an off-link fixture without a capability or a route in egress. So the fixture design changes,
  and the tunnel positives rest on the live download alone.
- Resolve each stack name on every network egress joins (`<name>.<network>`, which the
  measurement shows Docker answers). egress would have to learn its own network names with no
  variable (a PTR of its own address, for example). Neither the form nor the PTR format is in
  the facts file.

The second option was chosen and built: see "Diagnosis B decided" below.

### C: three event-router tests assumed the stack before Milestone 4 (test fault)

- `LIGHTS = 8` in `tests/container/test_event_router.py`: S2 added egress's light and changed
  `test_home.py` and `test_project_band.py` to 9, not this file. Now 9.
- `test_up_prints_one_line_per_container_and_names_the_orphan` required a line for every
  service of the config. `compose.test.yaml` scales claude-install to 0 (S3), so it has no
  container and no line. The test now requires a line for every service with a container,
  that claude-install is the only one scaled to 0, and that `up` names no container for it.

### D: the venv's "no pip" search matched pydantic (test fault)

`find -name 'pip*'` matched `pydantic/experimental/pipeline.py` and its bytecode, which the
image build compiled (root's, 0644; nothing writes bytecode at run time, the venv is not
writable). The search now names every file pip and setuptools install (`pip`, `pip-*`,
`pip3`, `pip3.*`, `setuptools`, `setuptools-*`, `pkg_resources`, `_distutils_hack`,
`distutils-precedence.pth`): every pip name still, and setuptools' two helper packages
besides.

### Reruns (targeted, after the fixes)

- A: `tests/container/test_workspace_claude_install.py` 6 passed (the live download through
  egress); `test_workspace_managed_settings.py` and `test_workspace_plugins.py` 18 passed and
  3 failed (below).
- B: of the egress fixture tests, `test_egress_refuses_private_and_stack_destinations` fails as
  before, and the three positive controls pass.
- C: the three event-router tests pass. D: passes.

### Found once A's fixture ran (not fixed here)

- `test_plugin_install_offline`: `os.listdir("/sys/class/net")` in a `--network none` container
  on this Mac's Docker Desktop kernel lists `bonding_masters` and the kernel's fallback tunnel
  devices (`erspan0`, `gre0`, `gretap0`, `ip6_vti0`, `ip6gre0`, ...), not `["lo"]`. That is an
  environment fault of the probe: the honest check is that no interface but `lo` is up and no
  route exists. Fixed below ("The offline probe").
- `test_plugin_install_offline`, `test_six_plugins_installed`,
  `test_plugin_tamper_and_reinstall_experiment`: `bp-claude-plugins` stops at "listing the
  marketplaces printed no JSON list". Claude Code 2.1.317's marketplace listing does not print
  what S5 expected (S0 facts: NOT DOCUMENTED). This is a product finding for S5's owner, and
  what it printed has not been captured yet.

## Merge of Milestone 3 (main 6aedca1) into the S6 head (lane 4, 2026-11-18)

Lane 4 (Tasks 4.4, 4.5 and the tests of 4.9) builds on Milestone 3's login, so main was merged
into `task/4.8-managed-guards` at af4aff8 before any terminal work. Milestone 3 split the front
door in two containers (front, Caddy alone; bphome, the home app, a `-python-services` service
that also joins `edge` for the setup form's Ollama check). Every conflict was both sides adding
to the same list; each was resolved as the union. Where the two milestones' rules met, the rule
below changed, and nothing else did.

| Rule | Milestone 4 head | Main | After the merge | Why |
|---|---|---|---|---|
| `REACH["egress"]`, compose `BP_GATEWAY_ALLOW` of egress | `front, workspace, claude-install` | no egress | `bphome, workspace, claude-install` | front was on the list only because the home app's light reads the gateway's `:8099` and the home app ran in front's container. The home app is bphome now, and Caddy relays nothing to egress, so front is taken off: narrower than either side. bphome has its own route out on `edge` already (Task 3.3), so the relay gives it nothing new. |
| `OUTSIDE` (`outside_access_violations`, `test_only_egress_and_front_join_a_network_with_outside_access`) | `edge` holds front and egress | bphome joins `edge` (Task 3.3; `test_stores_only_on_internal_network`) | `edge` holds front, bphome and egress, exactly | Both rules stand: the front door is two containers. Still exact, so a fourth member fails. |
| `SERVICES`, `ONE_SHOT`, `SERVICE_UIDS`, `LOOPBACK_PORTS`, `SERVICE_NETWORKS`, `DEPENDS`, `VOLUMES`, `RULES`, `MUTANTS`, `SERVICES` of `test_compose_golden.py`, the image's services table | each side's additions | each side's additions | the union | `front` waits for init and a healthy bphome (main's row); main's `bphome-state-root` mutant replaces the head's `front-state-root`, which named the same mount before the split. |
| egress-proxy `STACK_NAMES`; `home/bphome/ollama.py` `STACK_NAMES` | without bphome; (file absent) | (file absent); without egress and claude-install | every compose service in both | Each list's own test requires every compose service (`test_stack_names_are_compose_services`, `test_stack_names_are_the_compose_services`). |
| `tests/unit/test_bphome.py::test_every_service_has_a_light` | every exempt one-shot is waited for, except `UNWAITED_ONE_SHOTS` | every container waits for init | both: every container but egress waits for init (egress waits for nothing, `DEPENDS`); nothing waits for claude-install | main dropped the wait for firststart (Task 3.1), so "waited for" now holds for init only, through the all-containers line. |
| Light counts (`test_bphome*.py`, `tests/container/test_home.py`, `test_event_router.py`, `test_a2a_gateway.py`, `test_first_start.py`, `test_gate.py`) | 9 with egress | 9 of the stack with bphome, 10 on the page with Ollama | 10 of the stack (`/healthz`), 11 on the page | One light per long-running container; Ollama is outside the stack and not counted by `/healthz`. |
| `tests/unit/test_bphome_egress.py` | `/healthz` carries the red light's reason | `/healthz` is one line of names (Milestone 3 spec, open call 10) | main's form; the reason is asserted on the System page | `/healthz` is open, so it gives no reason. |
| `tests/container/test_workspace_egress.py` | the health and relay probes run in `front` | front has no Python and is not a caller | they run in `bphome` | The caller moved. Not run by this merge's author before the commit; the single file runs when the suite lock is free. |
| The goldens | | | regenerated with `regen.py --i-reviewed-the-diff`: main's goldens plus egress, claude-install, the networks `agent` and `install`, the `claude-code` volume and init's mount of it | Same commit as the merge. |
## Slice S7: Task 4.3, the seed settings (2026-11-18)

Open calls relied on: 10 (a) only what ships (no compliance, memory or MCP entry), N4 (a) the
plugin tier is advisory (the seed is bp's own file and bp may change every value in it; nothing
that enforces a control lives there), N7 (a) no event-router token, N15 (a) the judge goes
through front's relay, so its entry waits for #31.

What it adds: `images/workspace/rootfs/opt/bp/libexec/bp-claude-seed` (stdlib, constant source
and target, no argument, no variable read), the seed
`images/workspace/rootfs/opt/bp/claude-seed/settings.json`, and a build step after
`COPY rootfs/ /` that makes the seed root 0644 and the program root 0755, checks both with
`stat`, and loads the program to read the image's seed with its own reader.

**Who runs it and when.** bp, uid 7400, at every start of the terminal: after the Claude Code
version check, before `bp-claude-plugins` and ttyd (the spec's `run`, Task 4.4). It runs before
the plugins because governance does not move an existing data directory (its README.md:66-72).
The uid check is the program's own: any other uid exits 2. **Not wired yet:** nothing in this
branch starts bp. The workspace container is still the exporter (uid 7300, `ENTRYPOINT
bp-project-state`), and there is no `services/workspace/run` and no `claude-config` volume.
Slice S9 wires it into `run` before ttyd.

### The merge rules

1. A key absent from bp's `/data/claude/settings.json` is added, at any depth (objects on both
   sides merge by key). An empty object is present and gains absent keys inside it.
2. A key present in bp's file is never changed, at any depth, whatever its value or type: null,
   false, `""` and `[]` are values. A list belongs to bp whole, except:
3. a hooks list (top-level `hooks`, then `<event>`) gains a seed entry only when no entry of bp's
   list has the same command. The entry is appended after bp's entries and holds only the
   commands bp's list lacks. A `hooks` or `<event>` value of another shape is bp's and is left
   alone. Only the top-level `hooks` key gets this rule.
4. **A seed key bp deleted comes back at the next start, because it is absent.** The program
   cannot tell a deleted key from one that was never there. To keep a seed value away, set the
   key to a value of your own. The spec words this as "a user-deleted key stays deleted only if
   the user set it to a value". That is the same rule, and the tests pin it.
5. Nothing to add: nothing is written. The file keeps its bytes, inode, mode and mtime, even if
   its mode is not 0600 (the program does not chmod a file it does not write).
6. A write: a new temp file in the same directory, `.settings.json.bp-claude-seed.<16 hex>.tmp`,
   `O_CREAT|O_EXCL|O_NOFOLLOW`, mode 0600 whatever the umask. It is written, fsynced and renamed
   onto the target, then the directory is fsynced. The target is never opened for writing. A
   run holds an exclusive `flock` on the directory from before its cleanup until it ends; a
   second run that finds the lock held is refused (exit 1, the target untouched). So a temp file
   that a killed run left (exact name, a regular file of bp's) is removed at the next start, and
   a running start's never is. If the target changed between the read and the rename (device,
   inode, mode, size, mtime or ctime), the temp file is removed, the target is left to the other
   writer, and the exit is 1. Strings keep their text: a lone surrogate escape (`"\ud800"`) is
   written back as the same escape, and every other character as UTF-8. If a step after the
   rename fails (the directory's fsync, or the stdout line itself), the exit is 1 with one
   stderr line that says the file WAS written and what was added.
7. Refused with exit 1 and one stderr line, the target untouched: a symbolic link (also a
   dangling one), a directory, a FIFO (opened non-blocking) or any other file that is not
   regular. Also refused: invalid JSON as Claude Code's parser would read it (empty, truncated,
   a trailing comma, comments, a byte-order mark, invalid UTF-8, two values, `NaN`, `Infinity`,
   a number beyond a double, integers included: from `2**1024 - 2**970`, which a double rounds
   to Infinity), plus a duplicate key (a rewrite would lose one); a top level that is not an
   object; more than 1 MiB; an unreadable file; nesting deeper than 32 levels; a rewrite over
   4 MiB; a directory that is a link, is missing (it is not created), is not bp's, is writable
   by group or others, or has any 0o007 bit (it holds bp's whole Claude Code configuration).
   A file holding an integer `-0` (minus zero to Claude Code's parser, 0 to Python) is refused
   when it needs a write, because the write would make it `0`; with nothing to add it is not
   written and not refused.
8. Exit 2, with nothing read or written in bp's directory: an argument, another uid, or a
   damaged seed (a link, not regular, not root's, writable by group or others, not JSON, not an
   object, or hooks not in Claude Code's shape).

### What the seed holds, and where each key comes from

The plugin sources were read at their `components.lock` commits, staged in
`wt/m4s6/.build/components/`: context-guard `fa35b396` (v3.8.3) and governance `bb6a65dc`
(v0.3.6). Nothing was copied from them.

| Key | Value | Source |
|---|---|---|
| `statusLine` | `{"type": "command", "command": "/opt/bp/claude-seed/marketplace/plugins/context-guard/scripts/statusline.sh"}` | context-guard `docs/INSTALL.md:45-58` (the shape, in `$CLAUDE_CONFIG_DIR/settings.json`); Anthropic's settings reference, `statusLine` (an object with `type` `"command"` and a `command` string, any settings file; the S0 copy). The path is the seed's own copy: a relative-path plugin of a local-directory marketplace loads in place (S0 facts, claim 4; the `bp-claude-plugins` docstring, S5). |
| `env` | object of string to string | S0 facts, claim 2 (the shape) and claim 12 (settings `env` reaches every subprocess Claude Code starts). |
| `env.CONTEXT_GUARD_STATE_DIR` | `/data/claude/context-guard/state` | context-guard `docs/CONFIGURATION.md:10`, `hooks/state_dir.sh:13-26` (the override, and its default `${CLAUDE_CONFIG_DIR}/context-guard/state`, made explicit). |
| `env.GOVERNANCE_DATA_DIR` | `/data/claude/governance` | governance `docs/CONFIGURATION.md:26` and `:72`, `hooks/lib/data-dir.sh:12-13`, `governance/lib/paths.py:122-124` (first match wins). The name is governance's own fallback, `${CLAUDE_CONFIG_DIR}/governance` (`paths.py:18`, `data-dir.sh:28`). `README.md:66-72` says to set it outside `plugins/data/` before the first session, because an uninstall deletes that directory. |

### Left out, and why (open)

- validation-gate's judge (`http://front:11434` and its model) waits for the relay (#31). In the
  spec it is validation-gate's `config.json`, not a key of `settings.json`, so it may need a
  second target. Decide that with #31. **Done 2026-11-20**: a second target,
  `/data/claude/validation-gate/config.json`, judge at `http://ollama-relay:8180/api/generate`
  (see "Task 4.3: validation-gate's judge on the relay (2026-11-20)").
- Compliance's and memory's hooks and MCP servers belong to S11 and S12. S7 adds no MCP server.
  context-guard's own `context-budget` server stays blocked by the empty `allowedMcpServers`
  (S4's note).
- `GOVERNANCE_APPROVAL_DIR`, `GOVERNANCE_OBSERVED_LOG` and `GOVERNANCE_PENDING_DIR` default to
  paths under `~/.claude/state` (governance `docs/CONFIGURATION.md:97-102`). That is `/home/bp`,
  the workspace-home volume of S9 (N16), not `/data/claude`. The approval gate's launcher takes
  "NOTHING" from the environment for its interpreter (`hooks/approval_gate_run.sh:8-12`).
  Whether a seeded variable reaches the gate is not verified, so none is seeded.
- `GOVERNANCE_PYTHON` is never seeded (S5: the link `/usr/local/governance-venv`; S6: the guards
  read nothing). `statusLine.padding` and `refreshInterval`: no plugin source asks for them.
- The status line cannot run until S9: `statusline.sh` is `#!/bin/bash` and forks `jq`
  (`scripts/statusline.sh:1-5, 18`), and the image has neither yet.

### Decisions the owner may want to overrule

- The status line runs the root-owned seed copy, not the plugin-cache path that context-guard's
  INSTALL.md suggests (`:61-64`). A plugin loaded in place has no cache copy, and bp cannot
  change the seed. If S5's live test finds that Claude Code copies the plugin instead, the seed
  path still works and is the same locked version.
- `GOVERNANCE_DATA_DIR` is set, so governance's audit trail is not in `plugins/data/`, where an
  uninstall would delete it. The directory also holds governance's `audit.token`
  (`docs/CONFIGURATION.md:44`), so a variable chooses where governance keeps that file. It is a
  directory bp owns either way, not a host, port, URL, interpreter or script, so the ruling is
  not touched.
- A duplicate key is refused, not read last-wins. An unchanged file is not chmodded. A change
  during the merge aborts instead of retrying. The caps are 1 MiB in, 32 levels and 4 MiB out.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `tests/unit/test_managed_settings.py::test_nothing_else_in_the_image_defines_claude_code_settings` | no file named `settings.json` anywhere in the rootfs | the same, except exactly `/opt/bp/claude-seed/settings.json` by full path, which must exist | Foreseen by S4 (its "What later slices must change"). Claude Code never reads that path (S0 facts, claim 11), and `test_seed_sets_nothing_the_managed_file_owns` checks its content. The image build's own search (`/home`, `/root`, `/data`, `/work`) is unchanged and does not reach `/opt`. |
| `tests/container/test_workspace_plugins.py::test_seed_in_the_image_is_roots_read_only_and_the_lock` | every regular file under `/opt/bp/claude-seed` except `manifest.json` equals the manifest | `settings.json` is also excepted, and must be a regular file there | The seed settings are not a plugin file. That test's root-ownership, no-link and no-write checks still cover it, and `test_workspace_settings.py` checks its bytes. |

### Added

- `tests/unit/test_claude_seed.py` (118 tests). The merge: each rule at several depths and value
  types; the hooks rule (an absent event, the same command under another matcher, partial
  entries, odd shapes, only the top-level `hooks`); the deleted-key rule; idempotence (bytes,
  inode, mode, mtime); 0600 whatever the umask. The write: every open and rename traced (only
  the temp is written, then one rename, then fsyncs of the file and the directory); a real
  process killed before its rename leaves the target whole and one complete 0600 temp, which the
  next start removes; stale temps (only the exact pattern, only regular files); a concurrent
  change. Every refusal of rules 7 and 8. The program reads no environment, starts no
  subprocess and uses the stdlib only, and a hostile environment changes nothing. The shipped
  seed: its exact content, the status line's path (absolute, no shell syntax, in the seed's
  context-guard), the data directories under `/data/claude`. `test_seed_settings_hold_no_secret_value`
  and `test_seed_sets_nothing_the_managed_file_owns` (the managed top-level keys except `env` and
  `hooks`, every pinned `env` name, the managed hook commands, and a list of weakening keys at
  any depth) each run against planted seeds too, so neither can pass vacuously. The build step.
- `tests/container/test_workspace_settings.py` (not run by this slice's builder; needs no Claude
  Code and no sign-in): the image's seed and program, and context-guard's sensor root's and
  runnable by bp; `test_statusline_configured_after_a_start`; `test_user_values_survive_a_restart`
  (a start is a throwaway container as bp on a test volume at `/data/claude`, 7400 0700, and a
  restart is the next one); a link refused; uids 7300 and 7401 refused.

### Review 1 fixes (round 2, 2026-11-19)

Nine Lows from `installer/review-m4s7-claude1.out`, tests first (`a6aea3e`: 140 offline tests, 16 failed against
`6e6aabc`'s program), then the program.

| Low | Fix | Choice and why |
|---|---|---|
| 1 | `encode()`: `ensure_ascii=False`, then UTF-8 with `backslashreplace` | Not `ensure_ascii=True`: that would rewrite every non-ASCII character the user wrote as an escape. A lone surrogate can only have come in as an escape (raw, it is invalid UTF-8 and refused), and `backslashreplace` writes it back as exactly that escape. |
| 2 | `float(int)` overflow is out of range; `parse_int` reads `-0` as `NegativeZero` | Python's int-to-float rounding and JavaScript's agree on the threshold (checked with node). `-0` is refused at a write, not kept: json cannot write `-0` back, and refusing keeps the user's value as written. With nothing to add, no refusal. |
| 3 | `Written`: the directory fsync and the stdout line after the rename | Exit stays 1. After a stdout failure, stdout's descriptor goes to `/dev/null`, so the interpreter's flush at exit adds no second line. |
| 4 | `flock(LOCK_EX \| LOCK_NB)` on the checked directory fd, before the cleanup | Exact, needs no clock. A second run is refused rather than waiting, so a start cannot hang. Adds `fcntl` (stdlib) to `test_the_program_reads_no_environment_and_runs_nothing`'s import list. |
| 5 | The directory is refused with any 0o007 bit | Rather than a warning about the target: the directory guards every file in `claude-config`, credentials included; a warning on exit 0 lights nothing; the `claude-config` row S9 adds to volume-owners is `7400 7400 0700`, so a correct stack never trips it. No file's mode is changed. |
| 6 | `identity()` adds `st_ctime_ns` | |
| 7 | The FIFO test runs as a real process, `timeout=10` | Same asserts. |
| 8 | `COMMAND_KEY` (a `command` key, or one ending in Helper, Refresh or Export): every such value in the seed is an absolute, normalised, shell-free path under `/opt/bp/`; the container test checks each is root's | No name was added to `NEVER_KEYS`: Claude Code 2.1.317 is not in the image (the installer downloads it) and is not an npm package, so no local source of the pinned release exists to confirm one. |
| 9 | The link test's target is `/data/claude/elsewhere.json` on the test volume | Its bytes, inode, mode and mtime are compared before and after. |

The merge of main (`b9e5afe`) brought `tests/unit/test_resolver_variables.py`, whose table must
classify every program of the images. `bp-claude-seed` joins it as `NO_CREDENTIAL` (the
table's own scan finds no credential in its code; it opens no connection), beside
`bp-claude-plugins`. Nothing else in that test changed.

### What later slices must change

- S9 (terminal): run `bp-claude-seed` in `services/workspace/run` before `bp-claude-plugins` and
  ttyd, with the `claude-config` volume (volume-owners `7400 7400 0700`) at `/data/claude`. Show
  its stderr line on the light when it exits non-zero. Ship bash and jq. Point
  `test_workspace_settings.py` at the real service, restarting the service for the restart test.
- When #31 lands: the judge entry, read from validation-gate's own files at its locked commit.
- S10, S11, S12: token file paths only, never a value; hooks go through rule 3. Extend
  `EXPECTED_SEED` in `test_claude_seed.py`, and keep `test_seed_sets_nothing_the_managed_file_owns`.

### Seen failing before the code (S7)

At `6413862`, against `dc9f7b8`: 7 failed and 107 errors, and none passed (no program, no seed).
One test changed after that commit. The invalid-JSON list had a case of 100 000 nested lists,
which Python 3.14 reads and writes back, so it is valid JSON. Python writes it back indented,
though, and that output grows with the square of the depth. So the code commit adds the depth
and size caps, with three tests: 33, 1 000 and 100 000 levels refused, 32 merged, and a rewrite
over the cap refused. No image was built and no container was run for this slice.

## Slice S8: the exporter under the gateway in project-state (lane 4, 2026-11-18)

Open call relied on: N1 (a). The compose service `workspace` becomes the terminal in S9; the
project-state exporter moves under `stack-gateway` into its own container, `project-state`.

What it adds:

- The compose service `project-state`: the `-workspace` image, `user: "7300:7300"`,
  `group_add: ["7006"]`, `init: true`, `tmpfs: [/tmp]`, network `work` only, `/work` and
  `/secrets/project-state` read-only, waiting for init. Its environment is exactly
  `BP_SERVICE: project-state`, `BP_GATEWAY_FORWARD: "8180:8300"`, `BP_GATEWAY_ALLOW: "bphome"`.
  It carries the `-workspace` image's `build:` key; `claude-install` runs the same image.
- **There is no service named `workspace` after this slice.** S9 adds the terminal under that
  name. A development stack started earlier keeps the old container until
  `--remove-orphans` (README).
- `images/workspace/rootfs/opt/bp/services/project-state/{run,data/check,data/probe}`, in the
  `-python-services` image's form. The image's entrypoint is `/opt/bp/libexec/stack-gateway`,
  and `/opt/bp/bin/healthcheck` is the gateway's own file, through `bpgateway` (S3 foresaw
  this). The exporter's old `rootfs/opt/bp/bin/healthcheck` is gone: its logic is `data/check`.
- The exporter binds `127.0.0.1:8300` (the constant `LISTEN`). `BP_STATE_ALLOW`, the method
  `Exporter.allowed` and every name lookup are removed: the gateway's list is the one allow
  list. The token check is unchanged.
- bphome: the light `workspace` ("Workspace") is now `project-state` ("Project state"), a
  gateway light like the others, read from `project-state:8099`. The band asks
  `project-state:8180` and keeps its outcome under a collector entry of its own,
  `project-band`, which is not a light. Counts are unchanged: 10 of the stack, 11 on the page.
- `STACK_NAMES` in `images/python-services/rootfs/opt/bp/libexec/egress-proxy` and in
  `home/bphome/ollama.py`: `workspace` out, `project-state` in (both are pinned equal to
  compose's services).

### Decisions the owner or the conductor may want to overrule

- **The relay probe is the exporter's own refusal.** The gateway's probe is a GET without a
  credential, and the brief keeps the token check on every request, so no open health path
  was added. `data/probe` declares `path /v1/summary`, `status 401`,
  `contains bp-project-state: token refused`, as egress's probe declares its 405. For that
  marker the 401's body changed from `token refused` to `bp-project-state: token refused`.
  No caller reads the body (bphome reads the status).
- **A request with no `Authorization` header is refused and not logged.** The relay probe is
  such a request at every verdict (Docker's check and bphome's light, each every 10 s), so
  logging it would write about 12 lines a minute for the life of the container. A wrong token
  is still logged (`bp-project-state: refused a request: wrong token`). The peer address left
  the log line: every peer is now the container's own loopback.
- **Two entries, so the light and the band can disagree.** The light is the container's
  verdict (the exporter reads `/work` with its own token file). The band's request uses
  bphome's copy of the token. If the two copies differ, the light is green, the band says
  "Refused" with the token fix line, and `/healthz` stays 200, because it counts lights.
  Before S8 the same case turned the light red. The band's reasons now start `project-band:`.
- **`data/check` keeps the exporter's token-file variable and gains
  `BP_CHECK_REQUEST_TIMEOUT`** (default 3 s, under the gateway's 4 s cap; the other checks use
  1.5 s, but this answer is a fresh read of `/work`). Compose sets neither, and the rule below
  refuses any variable but the gateway's three. Neither names a host, port, URL, interpreter
  or script: `ENDPOINT` is a constant.
- **egress's allow list still names `workspace`** (`BP_GATEWAY_ALLOW:
  "bphome,workspace,claude-install"`), though no such service exists until S9. Removing it
  would change S2's and S4's rules for one slice. Until S9 the name resolves to nothing on
  egress's internal networks; egress also joins `edge`, where Docker's resolver may forward an
  unknown name to the host's resolver. Not measured here.
- **The image's default `USER` stays `7300:7300`**: `test_final_user_is_the_compose_user`
  ties it to the service that carries the `build:` key, which is `project-state`.
## Terminal tools pinned (lane 4, 2026-11-18)

Task 4.4's build inputs, before the terminal itself (slice S9): the pinned third-party pieces
the browser terminal needs, and their tests. Nothing here starts a process, adds a compose
service, a port, a volume or a route; `compose.yaml`, its tests and goldens, `home/bphome/*.py`
and the workspace image's `USER`, `ENTRYPOINT` and gateway `COPY` lines are untouched (slice S8
is moving the exporter at the same time).

Open calls relied on: N12 (b) ttyd's release binary through `fetch_verified.py` (Wolfi packages
none, measured); N11 as the lane decided it, not the spec's (a): the Terminal page's screen is
xterm.js in the home app's static files, because the browser must never get a page from the
workspace container.

What it adds:

- `build/wolfi-workspace.lock`: bash, tmux, git, jq and the 17 packages they need, cooled under
  the unchanged cutoff, no existing pin changed.
- `build/third-party.lock`: `ttyd` 1.7.7, `xterm` 6.0.0, `xterm-addon-fit` 0.11.0.
- `build/fetch_verified.py`: one non-archive file, the ttyd binary, and two more npm packages.
- `images/workspace/Dockerfile`: the builder stage `ttyd`, `/opt/bp/libexec/ttyd` (root 0755)
  and a build check of its version and of the four tools.
- `images/python-services/Dockerfile`: `static/xterm/{xterm.js,xterm.css,addon-fit.js}` in the
  home app, served at `/static/xterm/...`, and both MIT licences.

**Where the measured facts are.** `docs/base-images.md`, "ttyd (Task 4.4, 2026-11-18)": the pin,
the start on Wolfi as a non-root uid on a read-only root, each option's measured behaviour, the
HTTP answers, the origin check, the WebSocket protocol; "The terminal's apk packages": the 21
pins, how each was chosen and proven on both architectures, the git and libcurl choices; and
"xterm.js for the Terminal page": versions, members, served paths.

### Decisions the owner may want to overrule

- **libldap-2.7 and cyrus-sasl-mit-libs, not apk's defaults** (libldap-2.6, the Heimdal SASL
  build). The defaults would add OpenSSL 3.6 beside the OpenSSL 4 the runtime pins, and a second
  Kerberos (`heimdal-libs`, `lmdb`). The chosen pair gives 21 added packages instead of 25 and
  one TLS library.
- **git brings libcurl and its libraries** (Kerberos, LDAP, IDN, PSL, HTTP/2 and 3): 16 of the
  21 packages are git's. Wolfi has no git without them. The alternative is no git in release one.
- **A third stage in the workspace image** for ttyd, not a step in the `plugins` stage: the
  fetch does not depend on the staged components, and the stage holds nothing else.
- **The ttyd binary's file name and mode are constants of the fetcher** (`ttyd`, 0755), and its
  URL rule names the one project. A second release binary would need a second rule, on purpose.
- **xterm.js 6.0.0** is the newest release that is not a pre-release (5.5.0, of 2024-04-05, is
  the one before it). Whether 6.0.0 runs under the home app's content security policy, and
  whether it speaks to ttyd 1.7.7 without surprises, is not verified (see base-images.md): no
  browser ran it. S9 measures both.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `SERVICES` in `test_compose_config.py` and `test_compose_golden.py`; the golden's build-context map | `workspace` | `project-state` | The rename. Both goldens regenerated: `workspace` out; `project-state` in with `init: true` and the gateway's three variables, everything else as `workspace` had it. |
| `ROLE_BUILDER["workspace"]`; `test_each_role_image_is_built_by_one_container_and_shared_by_the_rest`; `test_the_workspace_image_takes_the_gateway_from_python_services`; `claude_install_violations` | the `-workspace` image is built by, and compared with, `workspace` | by `project-state`; the image's containers are `{project-state, claude-install}` | The `build:` key moved with the exporter. `claude-install` keeps the same image variable. |
| `SECRET_DIRS` | `"workspace": "project-state"` | `"project-state": "project-state"` | Same directory, same group 7006, one read-only subpath mount; the service now has the directory's name. |
| `test_stores_only_on_internal_network` | `workspace` joins exactly `work` | `project-state` joins exactly `work` | Same rule, new name. No branch for `workspace` is left. |
| `test_work_network_joins_only_bphome_and_workspace` | members `{bphome, workspace}` | renamed `..._and_project_state`; members `{bphome, project-state}` | Same rule. |
| `test_the_exporter_allows_only_bphome` | `workspace`'s environment is exactly `{BP_STATE_ALLOW: bphome}` | replaced by `test_the_exporter_runs_under_the_gateway_with_only_the_gateway_s_settings` and the rule `project_state_violations` | Stricter. The one caller is still bphome, now in the gateway's list; the environment is still pinned exactly; and the rule also pins user, group, mounts, network, init, tmpfs, the image's entrypoint and check, and the absence of every key that could move a name or an address. The test also searches compose, the image's rootfs, bphome and every test for the old variable. |
| `test_work_is_read_only_and_never_reaches_front`; `test_volume_owners_match_each_writer` (the `work` branch); `test_the_exporter_token_is_generated_once_and_copied_to_bphome`; `DEPENDS` | name `workspace` | name `project-state` | Same rules: `/work` read-only in the exporter only, its reader's group is the volume's, user 7300 with group 7006, waits for init alone. |
| Mutants `workspace-health-cmd-true`, `workspace-joins-agent`, `workspace-joins-install` | anchored on the `workspace` block | renamed `project-state-...`, anchored on the new block | Same mutations, same rules (`health`, `outside`). |
| `tests/unit/test_dockerfiles.py::test_role_ships_an_executable_healthcheck` | every role has `rootfs/opt/bp/bin/healthcheck` | `-workspace` has none in its rootfs and exactly one `COPY --from=bpgateway opt/bp/bin/healthcheck /opt/bp/bin/healthcheck`; the file checked is the `-python-services` one; every other role has its own and no such COPY | One source for the gateway's files (spec M4, section 1.2). |
| `tests/unit/test_workspace_image.py::test_the_gateway_comes_from_python_services_through_bpgateway` | three files through `bpgateway`, not the healthcheck; the rootfs has its own | four files, the healthcheck included, all copied before `COPY rootfs/ /`; the rootfs has none of them | S3's "What later slices must change". |
| `tests/unit/test_workspace_image.py::test_the_process_is_still_the_exporter` | `ENTRYPOINT ["/opt/bp/libexec/bp-project-state"]` | renamed `test_the_entrypoint_is_the_gateway_as_the_exporter_s_user`: the gateway, `CMD []`, `USER 7300:7300`, no `ENV BP_*` | Plan Revision 8. |
| `tests/unit/test_project_state.py::test_the_allow_list_accepts_loopback_and_front_only`, `::test_a_refused_peer_gets_no_answer` | the exporter's own peer list | removed; `test_the_exporter_keeps_no_allow_list_of_its_own` in their place | The list is the gateway's, tested in `test_python_services_runtime.py::test_allow_list_accepts_loopback_and_resolved_names_only` and pinned to bphome by the compose rule. The container test still sees a stranger on `work` get no answer. |
| `tests/unit/test_project_state.py`: `SHIPPED_LISTEN`, the exporter's variables, the health check tests | `0.0.0.0:8300`; three variables; `bin/healthcheck` printing `healthcheck: ...` | `127.0.0.1:8300`; two variables (root and token file); `services/project-state/data/check` printing `project-state: ...`, and its variables are the token file and `BP_CHECK_REQUEST_TIMEOUT` | The move. The fixed-endpoint test now tries four variables, not one. |
| `tests/unit/test_project_state.py::test_the_summary_needs_the_token` | 401 with any body that does not hold the run | 401 with exactly `bp-project-state: token refused` | The probe's marker. |
| `tests/unit/test_secret_file_rule.py` (two tests) | run `bin/healthcheck`; prefix `healthcheck:` | run `services/project-state/data/check`; prefix `project-state:` | The same reader rules on the same code, at its new path. |
| `tests/unit/test_bphome.py`: `OWN_PROBES`, `test_default_sources_cover_every_light`, `test_panel_isolated_when_source_down`, `fake_sources` | `workspace` is a probe of the app's own; the sources cover exactly the lights | `project-state` is a gateway light; the sources cover the lights plus `project-band`, which must not be a light | The light is the gateway's verdict; the band needs its own entry. |
| `tests/unit/test_bphome_band.py` | `workspace_source` asks `workspace:8300`; reasons start `workspace:`; fix line names `workspace` | `band_source` asks `project-state:8180`; reasons start `project-band:`; fix lines name `project-state`; the token-refused case leaves the light green | As above. |
| `tests/build/test_check_images_lock.py::test_the_variables_match_compose_yaml` | the python-services block ends at `workspace:` | at `project-state:` | The next service's name. |

### Added

- `project_state_violations` in `RULES`, with 27 mutants: an extra variable (three kinds,
  the old allow variable among them), the allow list widened or dropped, the relay moved,
  another service named, a second network (internal, edge), a network alias, a published
  port, `/work` or the secrets mount read-write, the whole secrets volume, a second secrets
  directory, the `claude-code` volume, another user, a second group, the exporter as
  entrypoint, a command, a host entry, no Docker init, an exec `/tmp`, another check, the
  check disabled, a wait for bphome. One more mutant under `outside` (joins `edge`).
- `tests/unit/test_project_state.py`: the service directory's form; the probe read with the
  gateway's parser and answered by the real exporter; the check's four outcomes;
  `test_a_wrong_token_is_logged_and_a_request_without_one_is_not`; and
  `test_the_gateway_carries_the_exporter`, which starts the real `stack-gateway` with the
  real exporter as its child (copies whose one address line names a free port) and reads the
  verdict, the relay with and without the token, and red on every surface once the token
  file is gone.
- `tests/unit/test_workspace_image.py::test_the_build_checks_every_service_directory`.
- Container tests, written and **not run** (this builder held no container slot):
  `test_project_band.py` asks the relay, checks that `project-state:8300` is refused from
  outside the container, that the gateway's health answers bphome, the process tree and the
  container's environment; `test_images.py::test_workspace_healthcheck_fails_closed` covers
  `data/check`, the gateway's healthcheck (same bytes as `-python-services`) and a gateway
  without a service; `test_secrets.py` tries user `bp` in `project-state` too. Every other
  test that named or exec'd in `workspace` names `project-state`.

### Measured, not by a test

One throwaway container (`bp-lane4-probe-s8-exporter`, `--rm`, network none, image
`...-workspace:lane4`, with this slice's exporter, service directory and the gateway's
healthcheck mounted read-only over it, as 7300): the Dockerfile's service check passes; the
gateway refuses to start without `BP_SERVICE` (exit 2); with it, `healthcheck` answers
`healthcheck: ok: project-state stack-gateway` after the 5 s settle; the listeners are
`0.0.0.0:8180`, `0.0.0.0:8099` and `127.0.0.1:8300`; relay and exporter answer 200 with the
token and 401 without or with a wrong one; `/healthz/services` is green with the check's
line; with the token file removed the check is red with the reason; SIGTERM ends the gateway
with exit 0. The image itself was not rebuilt.

### What later slices must change

- S9 (terminal): add `workspace` back to `SERVICES` (both files), `DEPENDS`, `compose.test.yaml`
  (`pull_policy: never`), both `STACK_NAMES`, bphome's `LIGHTS` (then 11 of the stack, 12 on
  the page) and the container tests' light lists. `role_containers(...)["workspace"]` becomes
  three containers; `ROLE_BUILDER["workspace"]` can stay `project-state`, and then the image's
  `USER` stays 7300 and compose gives `workspace` 7400. Add `services/workspace` to
  `test_the_build_checks_every_service_directory`, whose list of service directories is
  exact. `test_work_is_read_only_and_never_reaches_front` and the `work` branch of
  `test_volume_owners_match_each_writer` must admit `workspace` as the one writer.
  `project_state_violations` must not change.
- S9 or the owner: egress's allow list names `workspace` already (see the decisions above).
- S10: `SECRET_DIRS["workspace"] = "workspace"`; `project-state` keeps its row.
- Task 3.5 or lane 3: the band's entry `project-band` is outside `/healthz`. If a refused
  token should count against the stack, that is a change in `home/bphome/`.

### Seen failing before the code (S8)

At `5191575`, against `cd2a13c`, on the nine changed offline files that collect: 56 failed,
7 errors, 336 passed, 1 skipped. `tests/unit/test_bphome.py` did not import (no `BAND_ENTRY`),
which also stops every file that imports it. Two tests changed after that commit:
`test_panel_isolated_when_source_down` walks every source and now skips the band's entry,
which is no light; and `test_project_band.py::test_band_shows_latest_run` expected the relay
probe's words in the light's reason, but a green entry carries the check's line only (the
probe run above showed it).
| `build/fetch_verified.py` `URL` (`tests/build/test_fetch_verified.py`) | archives only: GitHub release `.tar.xz`/`.tar.gz`, Go toolchain archives, the two IBM Plex npm tarballs | the same, plus `https://github.com/tsl0922/ttyd/releases/download/<N.N.N>/ttyd.<x86_64\|aarch64>` and the npm tarballs of `@xterm/xterm` and `@xterm/addon-fit` | Spec open call N12 (b) foresaw the non-archive rule. Each new branch is as narrow as the fonts': one project, own file name, plain version. `test_the_one_release_binary_is_ttyd_for_the_two_architectures` (31 URLs) and `test_the_npm_registry_is_an_origin_for_the_two_xterm_packages_too` (17) pin them. |
| the same pattern's end | `$` (also matches before a final newline) | `\Z` | Tightened for every branch: a URL with a trailing newline is refused. No lock entry had one. |
| `fetch_verified.load`: what an entry's files may be | both architectures (and optionally noarch), or noarch only | the same; and an entry with a release binary has exactly the two architecture files, each naming its own machine, and no archive | A binary is written as one fixed file; an archive beside it would be extracted into the same place. `test_binary_lock_rules`, `test_a_binary_entry_has_no_noarch_file`. |
| `fetch_verified.fetch`: what is written | members extracted with tarfile's `tar` filter | the same for archives; a binary is written as `DEST/ttyd`, 0755, with `O_CREAT\|O_EXCL\|O_NOFOLLOW`, never unpacked or run, `--member` refused | The file is a program, not an archive. Verification still comes before any write (`test_a_binary_with_a_wrong_checksum_writes_nothing`). |
| `test_fetch_verified.py::test_the_repo_lock_is_valid_and_cooled` | the lock holds exactly `s6-overlay`, `go`, `plex-sans`, `plex-sans-condensed` | those and `ttyd`, `xterm`, `xterm-addon-fit`, each with its exact URL, SHA-256, licence and dates | Three new pins. |
| `tests/unit/test_workspace_image.py::test_the_image_installs_from_its_own_lock` | two stages (`plugins`, final), each installing from the workspace lock | three (`plugins`, `ttyd`, final), each installing from the workspace lock | The ttyd builder stage. `test_one_python_base_across_the_roles` and the arch-guard rule apply to it unchanged. |
| `tests/build/test_claude_seed_build.py::test_the_builder_stage_builds_the_seed_and_the_venv_from_the_staged_components` | the workspace Dockerfile has exactly two stages, `plugins` and the final one | three: `plugins`, `ttyd`, final; the `ttyd` stage mounts no component and names no governance pin | The same new stage. What the test says about `plugins` (its mounts, the seed before the venv, the pin) is unchanged. Found by the full offline suite after the code commits, not before: the tests commit missed it. |
| `tests/build/test_wolfi_workspace_lock.py` `EXTRA` | empty: the workspace lock is exactly the Python runtime | 21 packages, each with its reason; "nothing else but EXTRA" is unchanged | S3 foresaw it ("Task 4.4 adds the terminal's tools"). Every `wolfi-python.lock` pin is still there at the same version, rule and date. |

No rule was weakened: every earlier refusal of `fetch_verified.py` still has its test, and the
workspace image's "no file named claude" and "nothing under /opt/bp or /usr writable by 7300,
7400 or 7401" checks are unchanged and now cover ttyd and the tools.

### Added

- `tests/build/test_fetch_verified.py` (154 tests, 70 new). The binary: written as one file,
  0755 under three umasks, only the build architecture downloaded; a wrong checksum or the other
  architecture's bytes write nothing; a tarball served as the binary is written, not opened, and
  nothing is executed (`tarfile.open`, `subprocess` and `os.exec*` are trapped); `--member`
  refused; an existing file or link is not replaced; `main()`'s exit codes with the network
  replaced under `urllib`; the lock rules (a version mismatch between the URL and the entry, a
  machine under the wrong architecture, an architecture not listed, a path separator, an archive
  beside a binary, a noarch binary, the cooldown).
- `tests/build/test_wolfi_workspace_lock.py`: the four tools are cooled pins and every extra
  package states its reason; `test_nothing_unwanted_came_with_the_tools` (one OpenSSL, no Heimdal,
  no optional git subpackage, no ssh client, no `ttyd` line).
- `tests/unit/test_workspace_image.py`: the `ttyd` stage (three RUNs: arch guard, locked Python,
  the one fetch; no curl, wget or URL in the Dockerfile), the COPY placed before the ownership
  check, the build check tied to the lock's version, and that nothing starts ttyd yet.
- `tests/unit/test_dockerfiles.py::test_every_verified_fetch_names_a_lock_entry_and_the_builds_architecture`:
  every `fetch_verified.py` call in any role image, and every lock entry fetched by some image
  except `s6-overlay`.
- `tests/unit/test_terminal_assets.py`: the xterm step (both packages, exactly their members,
  fixed target names, the folder's exact content, both licences), no committed copy under
  `home/`, and the home app's gate serving the three paths.
- `tests/container/test_terminal_tools.py` (5 tests, **not run**: this slice's builder held no
  container slot). The built workspace image: ttyd's SHA-256 against the lock for the machine,
  root 0755, version; the four tools at the locked versions as bp on a read-only root; one TLS
  library; ttyd under the design's options (the HTTP answers, the origin refusals, the `tty`
  subprotocol, the first message, the three server frame types, input, resize, the loopback
  listener, every process bp's). The home app's image: the three xterm files' SHA-256, root
  0644, both licences. Its two scripts were run by hand in a throwaway container of the pinned
  base with the lock installed and passed there.

### What later slices must change

- S9 (terminal): start `/opt/bp/libexec/ttyd -i 127.0.0.1 -p 7681 -b /terminal -W -O -m <n> -w
  /work tmux new -A -s main` from `services/workspace/run` with a constant argv and a fixed
  environment that sets `SHELL=/bin/bash` (bp's passwd shell is nologin: without it tmux starts
  no usable shell). Never pass `-I`, `-a`, `-c` or `-t`. Caddy relays `/terminal/ws` exactly
  (ttyd accepts any prefix of that path) and compares `Origin` itself (ttyd's `-O` ignores the
  scheme). A refused upgrade is a closed connection, not a status: what Caddy answers the
  browser then is S9's to measure. `data/probe`'s marker: `{"token": ""}` at `/terminal/token`, or
  `<title>ttyd - Terminal</title>` at `/terminal/`.
- S9: the Terminal page loads `/static/xterm/xterm.css`, `/static/xterm/xterm.js` and
  `/static/xterm/addon-fit.js`, speaks subprotocol `tty`, sends
  `{"AuthToken": "", "columns": c, "rows": r}` first, then `0`+input and `1`+JSON resize, reads
  `0` output, `1` title, `2` preferences (ttyd pings every 5 s; a browser answers those itself).
  It must measure xterm.js under the home app's content security policy first. `test_static_files_are_served_read_only`
  and the image tests of `/static` keep passing: the folder is new, nothing else moved.
- S9: `tests/container/test_workspace_guards.py`'s secret-output-guard test is an expected
  failure "until bash is in the image". bash is in the lock now, so on the next container run it
  must pass or be fixed; nobody has run it with bash yet.
- S9 and `tests/unit/test_workspace_image.py::test_the_terminal_server_does_not_run_yet`: that
  test goes when the service directory arrives.
- S8 and S9 merges: `images/workspace/Dockerfile` gained a stage before the final `FROM` and a
  block after Task 4.3's; `test_the_image_installs_from_its_own_lock` now counts three stages.
- A re-pin of `build/wolfi-python.lock` re-pins the 21 too (same cutoff rule); tmux 3.8-r1, git
  2.56.1 and jq 1.8.2-r5 are waiting for it.

### Seen failing before the code

At `ec812f3` (tests only), against `cd2a13c`: 60 failed and 148 passed over the five offline
files. `fetch_verified` had no `BINARY` rule and its URL rule refused the ttyd and xterm URLs;
`third-party.lock` had no such entry; `wolfi-workspace.lock` pinned none of `EXTRA`'s 21; the
workspace Dockerfile had two stages and no ttyd; the home app's Dockerfile had no xterm step.
`test_every_verified_fetch_names_a_lock_entry_and_the_builds_architecture` passed already and
began to bind when the lock gained its entries (it failed until the xterm step existed).
A third "two stages" rule, in `tests/build/test_claude_seed_build.py`, was found only by the
full offline suite after the code commits (1 failed, 2977 passed) and changed then.
Two tests changed after that commit, each named in its code commit: the `main()` test replaced
`fv.download`, which `fetch()` had already bound as a default, so it reached GitHub once (the
real binary's SHA-256 did not match the fake's and the test failed); it now replaces `urllib`'s
`urlopen`. And the ttyd build-check test looked for a spelling its own other assertions
contradicted. No full image was built, no stack was started and no container test was run;
`docker buildx build --target ttyd` of the workspace image ran for linux/arm64 and linux/amd64,
and throwaway `docker run` containers named `bp-lane4-probe-*` measured the facts above.
  marketplaces printed no JSON list". What Claude Code 2.1.317 prints is now measured, and
  `bp-claude-plugins` reads it: "S5 finding: what Claude Code 2.1.317 prints" below.

## Diagnosis B decided, S5's plugin answers measured, the offline probe (2026-11-18)

### Diagnosis B: egress refuses a stack service on every network it joins

**Decision made autonomously on 2026-11-18 by the conductor on the owner's behalf, pending
the owner's review:** the diagnosis's second option (resolve every stack name on every
network egress joins), hardened to fail closed.

Measured in egress on a fixture stack (`bp-test-48004c09719e`; the harness's
`stack.exec("egress", ["/usr/bin/python3", "-I", "-c", PROBE])`, the probe reading the
kernel's tables, sending raw DNS queries to 127.0.0.11:53 and calling the C library):
- `/proc/net/route`: on-link /27s `10.231.156.0` (eth2, agent), `.32` (eth3, edge, which also
  holds the default route via `.33`) and `.64` (eth1, install), and `11.0.0.0/24` (eth0,
  egress-fixture). `/proc/net/if_inet6`: `::1` on lo only. `/etc/resolv.conf`:
  `nameserver 127.0.0.11`, `options ndots:0`. The kernel's source address towards each
  network (a UDP connect, `getsockname`): `.2`, `.34`, `.67`, `11.0.0.5`.
- PTR of `5.0.0.11.in-addr.arpa`, asked of 127.0.0.11: rcode 0, one answer, TTL 600,
  `bp-test-48004c09719e-egress.bp-test-48004c09719e_egress-fixture.`; the other three
  addresses the same, ending `_agent.`, `_edge.`, `_install.`. The form is
  `<container name>.<project>_<network>.`
- The C library's reverse lookup (`socket.gethostbyaddr`, `socket.getnameinfo` with
  `NI_NAMEREQD`) answers every own address with the container's host name, `322073c07d95`,
  from /etc/hosts. It cannot name a network.
- `front.<project>_egress-fixture` -> `11.0.0.20`, `front.<project>_edge` -> `10.231.156.35`,
  `egress.<project>_<each>` -> egress's own address there, `claude-install.<project>_install`
  -> `10.231.156.68`; every other `<stack name>.<network>` is NXDOMAIN (rcode 3) in 2 to 7 ms
  when asked directly. Through the C library each missing name took 0.5 to 1.5 s
  (`gaierror -2`). Bare names: `front` -> `10.231.156.35` (edge only); `postgres`,
  `workspace` `gaierror -2`.

What the proxy now does for every request that passes the address-class rules (its docstring,
"Stack addresses"):
1. its own addresses, from the kernel only: the on-link routes of `/proc/net/route` (up, no
   gateway) with the kernel's source address, and the global addresses of
   `/proc/net/if_inet6`. No variable and no Docker API;
2. each address's network name: the PTR answer of `EMBEDDED_DNS` (127.0.0.11, asked over UDP
   by the proxy itself), read as `<container>.<network>.`. Docker's names may hold dots, so
   every split is a candidate, and the one for which `egress.<network>` answers this very
   address is taken;
3. every name of `STACK_NAMES` asked on every named network (A, or AAAA for an IPv6 network),
   and bare as before. Every answer is refused with 403 ("an address of a stack service");
4. fail closed: a network it cannot name is refused whole. That covers no PTR, NXDOMAIN, a time
   limit, another form, no match for `egress.<network>`, and no own address in the route's
   network. So is a network where a stack-name lookup fails or times out (NXDOMAIN is not a
   failure). The 403 says "on egress's own network <net> (<iface>), whose stack services it
   cannot name". While a network stays unnamed, the log holds one line for it, with no request
   content: `<time> own network <net> on <iface> cannot be named (<why>): every address in it
   is refused`. Kernel tables that cannot be read refuse the request (502, nothing dialled).
   A bare name's failure stays ignored: its answer is the service's address on a network
   egress shares, which step 3 asks as well.
It is learned with at most `STACK_LOOKUPS_AT_ONCE` (4) lookups in flight, each under its own
`STACK_RESOLVE_TIMEOUT_S`, and reused for up to `STACK_CACHE_S` (30 s) while egress's own
networks are unchanged and none was refused; a refused result is never reused. The cost is
4 PTR, 4 `egress.<network>` and 44 stack-name queries to 127.0.0.11. That is a few
milliseconds when the host's DNS is fast. But Docker forwards a name it does not hold
upstream one at a time, measured at about 50 ms each on a home network on 2026-11-25. All of
them at once, each with its own 2 s limit, then timed out in the queue and refused every
request (the 9ecd612 full suite's 5 failures), hence the slots and the cache.

The owner may want to overrule:
- the trust in `SELF_NAME = "egress"`, the compose service name, to check a learned name;
- that an unnamed network refuses only its own subnet: destinations off egress's networks are
  judged as before.

Not covered: no Docker network with IPv6 was measured. The AAAA path and `/proc/net/if_inet6`
are unit-tested only. The PTR form for a `container_name` that holds dots was not measured;
the split candidates cover it.

### S5 finding: what Claude Code 2.1.317 prints

Measured on 2026-11-18, replacing the S5 guess. The claude-code volume of a test stack was
filled by the claude-install one-shot: 2.1.317 linux-arm64, sha256 `563a0d60ad0c223d...` as
locked. Then the -workspace image ran with `docker run --rm --network none`, as bp (7400,
group 7401), with empty tmpfs `/data/claude` and `/home/bp`, the environment of
`bp-claude-plugins` (`PATH`, `LANG`, `HOME`, `CLAUDE_CONFIG_DIR`,
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`), stdin closed and cwd `/`. stderr was empty
unless shown.
- `claude --version`: exit 0, `2.1.317 (Claude Code)`.
- `claude plugin marketplace list --json`, before any add: exit 0, `[]`.
- `claude plugin marketplace add /opt/bp/claude-seed/marketplace --scope user --json`: exit 0,
  one line, `{"command":"marketplace-add","outcome":"ok","marketplace":"bulletproof",
  "message":"Successfully added marketplace: bulletproof (declared in user settings)"}`.
  Again: the same, with the message `Marketplace 'bulletproof' already on disk — declared in
  user settings`.
- `claude plugin marketplace list --json`, after it: exit 0, an indented array:
  ```
  [
    {
      "name": "bulletproof",
      "source": "directory",
      "path": "/opt/bp/claude-seed/marketplace",
      "installLocation": "/opt/bp/claude-seed/marketplace"
    }
  ]
  ```
  S5 parsed the last non-empty line, `]`, which is no JSON: "printed no JSON list".
- `claude plugin install <name>@bulletproof --scope user --json`, for each of the six: exit 0,
  one line, `{"command":"install","outcome":"ok","plugin":"<id>","pluginId":"<id>",
  "scope":"user","message":"Successfully installed plugin: <id> (scope: user)"}`. Again:
  outcome ok, with `installedVersion`, `availableVersion` and the message
  `Plugin "<id>" is already installed (scope: user) — it loads in place from
  /opt/bp/claude-seed/marketplace/plugins/<name>, ...`.
- `claude plugin list --json`: exit 0, an indented array of the six. Each entry has `id`,
  `version`, `scope: user`, `enabled: true`, an `installPath` under
  `/data/claude/plugins/cache/bulletproof/`, `readFromFolder` (the seed's directory),
  `folderVersion`, `installedAt`, `lastUpdated` and `projectEnabled: false`. All six load in
  place from the seed.
- Failures: `plugin install nonexistent-zz@bulletproof` exits 1 with
  `{"command":"install","outcome":"failed",...,"failureCode":"not_found"}` and stderr
  `✘ Failed to install plugin ...`. `plugin marketplace add /nonexistent-zz` exits 1,
  `"failureCode":"invalid_source"`, stderr `✘ Path does not exist: /nonexistent-zz`.
- `claude plugin marketplace list` without `--json` also shows the built-in
  `anthropic-plugin-directory`, "blocked by your organization" (the managed settings).
  `--json` does not list it.
Nothing printed is a credential, and no file under /secrets was read. The answers are in
`tests/unit/fixtures/claude-2.1.317/`, byte for byte (each list fixture's seed path as
printed).

Added 2026-12-30, measured the same way with the seeds of suite 1.0.8 and of a later build on
one `/data/claude`: when another version is recorded and its cached copy is there, as after an
upgrade, `plugin install` answers outcome ok and keeps the record (`version` old, `folderVersion` the seed's), so `bp-claude-plugins` refused
every upgrade that moved a plugin. `claude plugin update <name>@bulletproof --scope user --json`
exits 0 with one line (`update.stdout`: `"command":"update"`, `updateOutcome`, `oldVersion`,
`newVersion`) and records the seed's version, also when that is the older one; at the same
version its `updateOutcome` is `up_to_date`. It leaves a disabled plugin disabled; `plugin
install` enables it again. `bp-claude-plugins` now updates each plugin whose recorded version is
not the seed's, then lists again.

`bp-claude-plugins` now reads the whole of stdout as one JSON document. For add, install and
update it must be that command's "ok" object, and for an install or update the pluginId asked
for. For the lists it must be an array of objects. Anything else is exit 1: "printed an answer of an
unknown shape" or "printed no JSON list". The container module's own two readers of
`plugin list --json` (`test_six_plugins_installed` and the tamper experiment) also took the
last line. They now take the whole stdout. The experiment's `claude()` keeps 2000
characters, and the list is 2.8 kB, so it reads the list on its own.

### The offline probe (test fault, environment)

Measured in a `--network none` container of the -workspace image (`/sys/class/net/*/flags`,
`operstate`):
- `lo`: flags `0x9`, operstate `unknown`;
- `erspan0` and `gretap0`: `0x1002`;
- `gre0`, `ip6_vti0`, `ip6gre0`, `ip6tnl0`, `ip_vti0`, `sit0` and `tunl0`: `0x80`, all `down`;
- `bonding_masters`: a file, not an interface.

`/proc/net/route` holds its header only. `/proc/net/ipv6_route` holds three routes, all on
`lo`, and `/proc/net/if_inet6` holds `::1` only.

`test_plugin_install_offline` now requires that `lo` is present, that no other interface has
`IFF_UP` (an interface whose flags cannot be read counts as up), that there is no IPv4 route,
and that no IPv6 route is off `lo`. The docstring says why. A container with a network has
an up `eth0` (egress's measured `eth0` to `eth3` carry routes in `/proc/net/route`) and fails
the probe; running the probe itself in a networked container is still to do (below).

### Rules changed

- `tests/unit/test_egress_proxy.py`: the fake world gains egress's own addresses, the reverse
  answers and the per-network answers. `tests/unit/test_claude_install.py`'s in-process
  egress gets an empty interface table, so it judges addresses as before.
- `tests/unit/test_claude_plugins.py`: the fake claude prints 2.1.317's shapes, not the
  documented guess. Add has no progress line, the lists are indented, and a failure is an
  object plus a `✘` stderr line.
- `tests/container/test_workspace_plugins.py`: the offline probe, and the two list readers.

### Added

- `tests/unit/test_egress_proxy.py`, 17 tests (39 cases):
  - a second network's address is refused, and its control, a non-service neighbour on the
    same network, tunnels;
  - six ways a network goes unnamed, each refusing the whole subnet while a public address
    still tunnels;
  - a per-network lookup that times out or fails is refused, and an unforeseen failure is the
    fixed 502;
  - the note is logged once, unreadable tables are refused, and an own route without an own
    address is refused;
  - the route and IPv6 table parsers, including the measured tables and five unreadable ones;
  - the PTR form's candidates;
  - the DNS reply reader: answers, NXDOMAIN, eleven malformed replies and a pointer loop;
  - the UDP client against a local resolver, with a datagram of another identifier ignored,
    and a resolver that never answers is a time limit;
  - the shipped defaults are the kernel, the embedded resolver and `egress`.
- `tests/unit/test_claude_plugins.py`, 4 tests (16 cases): every fixture is one JSON document
  of its shape, a run on the replayed answers succeeds (first start and next start), a
  replayed failure is reported in Claude Code's words, and twelve odd shapes are refused.

### Runs, and what is not run yet

- The measurements above: two throwaway probe tests through the harness (never committed), on
  images built from this branch, `2 passed` and `1 passed`, each stack torn down by the
  harness.
- Offline suite at `076463f` plus the container-test change: `2476 passed, 2 skipped, 141
  deselected, 2 warnings in 370.08s`.
- Not run yet: the conductor took the suite slot back for pull request #39 at 16:37, while
  `tests/container/test_workspace_egress.py` was running (stopped by SIGINT after `1
  passed`, the harness tore its stack down). These still need a run on this branch:
  `test_workspace_egress.py` (the target
  `test_egress_refuses_private_and_stack_destinations` and the three positive controls),
  `test_workspace_plugins.py`, `test_workspace_claude_install.py`, and the probe of
  `test_plugin_install_offline` in a container with a network (the negative control).


## Slice S9: Task 4.4, the browser terminal (lane 4, 2026-11-18)

Base `6a38a3e`. Tests first (`3ad4d70`), then the service (`b4fb41b`) and the front door and
home app (`f929902`). What it adds:

- The compose service `workspace`: the `-workspace` image as bp, `user: "7400:7400"`,
  `group_add: ["7401"]` (claude-install's group, to read the installed binary), `init: true`,
  `tmpfs: [/tmp]`, network `agent` only, no secrets directory. Its environment is exactly
  `BP_SERVICE: workspace`, `BP_GATEWAY_FORWARD: "8180:7681"`, `BP_GATEWAY_ALLOW: "front,bphome"`.
  Volumes: `work` read-write at `/work`, `claude-code` read-only at `/opt/claude-code`, and two
  new ones, `claude-config` at `/data/claude` (`CLAUDE_CONFIG_DIR`, the sign-in included) and
  `workspace-home` at `/home/bp`, each `7400 7400 0700` in `volume-owners`, with a
  `volume-mounts` row, init's read-only mount and the image's mount point. It waits for init and
  for `claude-install` to complete. `front` and `bphome` join `agent`.
- `images/workspace/rootfs/opt/bp/services/workspace/{run,data/check,data/probe}`:
  - `run` (sh, as bp, no network of its own): a uid or gid other than 7400 stops the terminal;
    `data/check --start` checks Claude Code against `/opt/bp/etc/claude-code.lock`; then
    `bp-claude-seed`, then `bp-claude-plugins` (skipped without Claude Code), each with
    `env -i PATH=/usr/bin:/bin LANG=C.UTF-8`; then `exec /usr/bin/env -i HOME=/home/bp
    CLAUDE_CONFIG_DIR=/data/claude PATH=/usr/local/bin:/usr/bin:/bin TERM=xterm-256color
    LANG=C.UTF-8 SHELL=/bin/bash /opt/bp/libexec/ttyd -i 127.0.0.1 -p 7681 -b /terminal -W -O
    -m 2 -w /work tmux new -A -s main`. Each step's result is written to `/tmp/bp-workspace`
    (made fresh, bp's, 0700) for the check.
  - `data/check`: the light (order, first match wins): red for a wrong user, a missing or
    foreign start record, a recorded stop, a wrong Claude Code or one changed since the start
    (another inode, size, mtime or ctime); amber while the start runs; red when ttyd does not
    answer `GET /terminal/token` on loopback (amber for its first 5 s); amber without Claude
    Code, after a seed or plugins failure (its first stderr line), and when not signed in
    ("Claude Code is not signed in: open the terminal and run /login", from an `lstat` of
    `/data/claude/.credentials.json`, never a read); green otherwise.
  - `data/probe`: `GET /terminal/token`, 200, `{"token": ""}` (ttyd's own body).
- Caddy: `route @terminal_ws` for exactly `/terminal/ws`, before the last question (header
  item 7; "everything else" is 8). Measured: docs/base-images.md, "The terminal route".
- The home app: `/terminal` is its own page (`templates/terminal.html`, `static/terminal.js`,
  xterm.js 6.0.0 and its fit addon from `/static/xterm/`), under `TERMINAL_CSP` (CSP plus
  `style-src 'self' 'unsafe-inline'`), and no longer an "absent" view. The light "Terminal"
  (`workspace`, from its gateway) is after "Front door": 12 lights on the page, 11 in
  `/healthz`. `STACK_NAMES` in `egress-proxy` and `home/bphome/ollama.py` gain `workspace`.
- The image pre-makes `/data/claude` and `/home/bp`, its build check lists the new `run` and
  `data/check`, and its "nothing named claude" check exempts exactly `/data/claude`, which it
  requires to be bp's empty 0700 directory. `bp-claude-seed`'s docstring says amber, not red.

### Decisions where the spec left a choice

- **No page is served from the workspace container.** The page, its script and xterm.js are
  the home app's; Caddy relays the socket alone. This departs from spec M4's open call N11
  (a), which had the terminal's own page: bp controls every byte that container serves, and a
  page from there would run in the dashboard's origin. The lane's design; the owner may
  overrule.
- **The build key stays on `project-state`.** The image's `USER` stays 7300 (the exporter's)
  and compose gives the terminal 7400, as S8 recommended; moving the key would change the
  image's default user for the exporter.
- **Which failures stop the terminal:** a wrong uid or gid, and a Claude Code that is not the
  locked release (or a lock the installer's reader refuses). The script does not exit then: the
  gateway would show its own "not running: exited with code 1" and lose the reason, so it
  records the reason in `/tmp/bp-workspace/stopped` and waits; the light is red with it, and
  `docker compose restart workspace` starts it again.
- **Amber and the terminal still starts:** no Claude Code (a test stack, which scales
  `claude-install` to 0; the shipped stack waits for the install), a seed or plugins failure,
  and not signed in. The user can see and repair each from the terminal.
- **`-m 2`**, measured: two clients share the one tmux session, a third socket is closed. One
  tab plus a reload's overlap.
- **Claude Code is hashed once per start, not per check.** The start's check hashes the 316 MiB
  binary (it runs outside the gateway's 4 s limit); the periodic check compares the file's
  identity (device, inode, size, mtime, ctime) with the start's record. The volume is written by
  claude-install only (7401, mode 0750), so bp cannot change it in place.
- **The relay probe is `/terminal/token`**, whose small body only ttyd answers; Caddy never
  relays it.
- **Reconnect is a button, at most once per 5 s**, not an automatic retry; a reload also
  reconnects.
- **The light's place:** after "Front door", before the user's Ollama.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `SERVICES` (`test_compose_config.py`, `test_compose_golden.py`); goldens | no `workspace` | `workspace`; both goldens regenerated (additive: the service, `claude-config` and `workspace-home`, init's two mounts, `agent` on front and bphome) | The terminal. |
| `NETWORK_MEMBERS["agent"]` | `{egress}` | `{egress, workspace, front, bphome}` | Caddy relays the socket (front), the home app reads the light (bphome). Still internal; mutants `front-leaves-agent`, `project-state-joins-agent`, `workspace-joins-edge`. |
| `test_stores_only_on_internal_network`; `SERVICE_NETWORKS["bphome"]` | front `{edge, internal}`, bphome `{edge, internal, work}` | front adds `agent`, bphome adds `agent`; a `workspace` branch: exactly `{agent}` | As above. bphome's gateway still lets in front alone. |
| `test_work_is_read_only_and_never_reaches_front` | no writer; project-state and init read-only | renamed `test_work_is_written_by_the_terminal_only_and_never_reaches_front`; `workspace` read-write is the one writer | bp writes `/work` (spec). Neither half of the front door mounts it. |
| `test_volume_owners_match_each_writer` (`work`) | `writers == []` | `writers == ["workspace"]`, its uid the owner's (7400), the readers' gid the group (7300) | The owner row was already bp's; now its writer exists. The two new volumes must be `7400 7400 0700`. |
| `test_claude_code_volume_has_one_writer_and_no_other_reader_yet` | readers: init only | renamed `..._one_writer_and_one_reader`: workspace read-only, with `group_add == ["7401"]` | The terminal reads Claude Code through the installer's group. |
| `test_secret_groups_reach_only_their_owner_and_init` | `group_add` is exactly the service's secret group | minus `READ_GROUPS = {"workspace": {"7401"}}`, which must hold no secret group | 7401 is a volume's group, not a secret's. |
| `DEPENDS`; `test_claude_install_..._constant_destinations`; `test_bphome.py` `UNWAITED_ONE_SHOTS` | nothing waits for claude-install | `workspace: {init, claude-install}` (completed); exactly `workspace` waits for it; `UNWAITED_ONE_SHOTS` empty, and every wait for a one-shot is "completed" | The spec's order. |
| `VOLUMES`; `role_containers`; `test_each_role_image_...` | nine volumes; `-workspace` runs in `{project-state, claude-install}` | eleven; `{project-state, claude-install, workspace}` | As above. |
| Mutant `bphome-data-on-front` | anchored on `networks: [edge, internal]` | on `networks: [edge, internal, agent]` | front's line changed; the anchor matches once. |
| `test_front_routes.py`: the statement list, relays, counts | no terminal route; 6 `bphome:8180`, 7 `X-Bp-`, 2 `Cookie` | `@terminal_ws` and its route (`TERMINAL`, every line pinned); 7, 8; `header_up -Cookie` 3 times, `Cookie` 4 (with `header -Set-Cookie`); the workspace relay also drops `Authorization` | The one new route. Every relay to a container other than bphome must drop `Cookie` (now a loop, not a count). |
| `test_workspace_image.py::test_the_terminal_server_does_not_run_yet` | no service directory names ttyd | replaced by `test_the_terminal_server_runs_only_as_the_workspace_service`: still no ENTRYPOINT, CMD, ENV or EXPOSE names it, and the workspace `run` is the one rootfs file that starts it | Requested by "Terminal tools pinned". |
| `test_workspace_image.py::test_the_build_checks_every_service_directory` | services `[project-state]` | `[project-state, workspace]`; the build list includes both new files | The new service. |
| `test_bphome*.py` light counts | 11 on the page, 10 in `/healthz` | 12 and 11; `fake_sources` gains `workspace`; `test_default_sources_cover_every_light`; the order ends `bphome, front, workspace, ollama`; S8's `"workspace" not in NAMES` becomes the Terminal light's own assertions | The new light. |
| `test_pages_have_no_inline_script_style_form_or_action`; `test_templates_carry_one_script_file_...` (`test_bphome_look.py`) | one script (theme.js) and two buttons on every page; one button outside a form | `/terminal` also has `xterm.js`, `addon-fit.js`, `terminal.js` (all `/static`, `defer`, none inline) and Reconnect; two buttons outside forms | The page. Still no inline script, style or handler anywhere. |
| `test_every_response_carries_the_strict_csp` | one policy everywhere | `PAGE_CSP` for GET and HEAD of `/terminal`; every other path and method (a 405 POST included) keeps CSP | Measured need (docs/base-images.md, "The Terminal page's policy"). |
| `test_every_other_panel_tells_the_truth` | every navigation view is "not installed" | `/terminal` is left out (it is built) | `tests/unit/test_workspace_terminal.py` covers it. |
| `tests/build/test_check_images_lock.py` | `BP_WORKSPACE_IMAGE` read twice | three times | The terminal's container. |
| Container harness: `stack_problems`, `wait_healthy` | every long-running container healthy; `/healthz` 200 | in a stack that scales claude-install to 0 (`expected_amber`), `workspace` must be running and starting or unhealthy (healthy is a problem), `/healthz` must be exactly "N-1 of N ...; not healthy: workspace", and its gateway must report it amber "workspace: Claude Code is not installed (" | Amber by design (the brief); stricter than excusing it: any other light not green, or the terminal green without Claude Code, still fails. |
| Container `/healthz` and light assertions (`test_home`, `test_lights`, `test_event_router`, `test_first_start`, `test_gate`, `test_a2a_gateway`, `test_browser`, `test_login`) | 200 "ok: 10 of 10", 503 "9 of 10 ...: X" | `healthz_answer(11, (X,))`: the same light named, then `workspace`; whole-stack checks use `healthz_problem`; `wait_all_healthy` wants the terminal Degraded with that reason; `test_browser` wants `TERMINAL_CSP` on `/terminal` | As above. `HEALTHY_LIGHTS` (all but the terminal) must read Healthy where `LIGHT_NAMES` did. |
| `test_workspace_guards.py::test_the_secret_rewrite_runs_and_redacts` | xfail without bash | bash and python3 must be in the image | bash is in the lock ("Terminal tools pinned"). |

### Added

- `workspace_violations` and `terminal_volume_violations` in `RULES`, with 34 mutants (an extra
  variable of four kinds, the relay moved, another peer allowed, another service, a secrets or
  state mount, Claude Code writable, a secret group, no 7401, another uid, joining internal,
  work or edge, an alias, a published port, a host entry, a resolver, ttyd as entrypoint, a
  command, no init, an exec tmpfs, no wait for claude-install, another or a disabled health
  check, `claude-config` on bphome, read-only or bound to the host, init writing
  `workspace-home`, front leaving agent, project-state joining it). The `S9` test commit's
  message says 36: it is 34. Tests `test_the_terminal_runs_under_the_gateway_as_bp_with_constant_destinations`
  and `test_the_terminal_volumes_are_bp_s_alone_and_both_images_premake_them`.
- `tests/unit/test_workspace_terminal.py` (39): `run` against fakes (the order, the exact ttyd
  argv and environment, cwd, a fresh state directory, no Claude Code, a wrong Claude Code and a
  wrong uid or gid holding with the reason, a seed and a plugins failure, no variable read and
  no `-I`, `-a`, `-c`, `-t`, `-H`, `-u`, `-g`, `-S`, `-B`); `data/check` against a fake install
  and lock read by the installer's own reader, and a fake ttyd (each light, the identity record,
  the binary's mode untouched, the credentials never opened, another listener refused, no
  variable read); `data/probe` through the gateway's reader; `terminal.js` and `terminal.html`
  static rules (no markup sink, one same-origin socket with `tty`, no other URL, no inline
  script or handler); the page and its policy through the app.
- `test_front_routes.py::test_no_route_relays_a_page_or_a_static_file_from_workspace` and
  `::test_the_terminal_route_s_checks_can_fail`.
- `test_workspace_image.py::test_the_terminal_s_mount_points_are_bp_s_and_empty`.
- `test_compose_harness.py`: three tests of the expected amber terminal.
- `tests/container/test_terminal.py` (8, **not run**): `test_terminal_requires_login`,
  `test_terminal_runs_as_bp_in_work`, `test_terminal_websocket_refuses_foreign_origin`,
  `test_terminal_reachable_only_through_front`, `test_terminal_relay_gets_no_cookie`,
  `test_terminal_page_loads_nothing_outside`, `test_workspace_runs_one_child_under_the_gateway`
  (also: the real service's seed step merged the seed into bp's settings) and
  `test_workspace_reaches_front_only_as_an_unauthenticated_client`.

### Measured, not by a test

- Caddy 2.11.7's route behaviour and the CSP in Chromium 156: docs/base-images.md, "The
  terminal route" and "The Terminal page's policy".
- Compose v5.7.0 does not wait for a dependency scaled to 0 (same section).

### Residuals (SECURITY.md, "Milestone 4: the terminal")

- The light is bp's own report (the check runs as bp); it gates nothing.
- The workspace container reaches `front:8080` as an unauthenticated client, with a failed
  sign-in limit of its own address.
- `/terminal` allows inline styles.
- Not measured: whether Claude Code needs an exec-able `/tmp` (the tmpfs is `noexec`), and the
  whole terminal in a real stack (the container tests above).

### What later slices must change

- Task 4.5 (tokens): `/secrets/workspace` is a new secrets mount; `workspace_violations` pins
  "no secrets directory" and `READ_GROUPS`, and the mutant `workspace-secret-mount` must then
  mount a directory other than the terminal's own.
- The Ghostty trial (docs/dashboard.md): another screen changes `terminal.js`, the static
  rules in `test_workspace_terminal.py` and, if it needs `wasm-unsafe-eval`, `TERMINAL_CSP` and
  its tests.
  Done for the owner's ruling W2 (2026-11-21): ghostty-web 0.4.0 is the screen, `TERMINAL_CSP`
  is `script-src 'self' 'wasm-unsafe-eval'` without `'unsafe-inline'` (so the residual "allows
  inline styles" became "allows WebAssembly to be compiled", SECURITY.md), and tmux is gone:
  ttyd runs `bp-login-shell`, which resets SIGPIPE and execs `/bin/bash -l`, and the lock, the image's tool check and the tests that named tmux
  changed with it. Since ruling 46 (2026-12-24) `bp-terminal-session` keeps one session, so that
  a dropped connection does not end it. The S8 and S9
  records above are kept as they were measured.
- The managed settings, approvals and the egress list are unchanged here.
- `tests/container/test_workspace_settings.py` and `test_workspace_plugins.py` still drive the
  two programs in throwaway containers; the real service's seed step is now checked by
  `test_workspace_runs_one_child_under_the_gateway`. A live test that installs Claude Code and
  sees the plugins step "ok" in the real service is left to the next container run.
- The first container run must look at `/healthz`'s new 503 in every test stack (expected) and
  at the eight new tests; none has run.

### Seen failing before the code

At `3ad4d70` (tests only) against the base code, over the 16 offline files the slice touches or
guards: 99 failed, 23 errors, 662 passed. The errors are `test_workspace_terminal.py`'s
fixtures (no `data/check`); its other 16 failed for the same reason. `test_compose_config.py`
52 (no service, 34 mutant anchors missing, the network, volume and dependency rules),
`test_bphome*` 19 (counts, the light, the page), `test_front_routes.py` 6, `test_workspace_image.py`
3, `test_compose_golden.py`, `test_compose_harness.py` and `test_check_images_lock.py` 1 each.
`test_bphome_ollama.py` and `test_egress_proxy.py` passed before and after: they pin
`STACK_NAMES` to compose's services, and began to bind when compose gained `workspace`.
No image was built, no stack was started and no container test was run.

## Merge of Task 5.2 (lane 5) into Task 4.4 (lane 4, 2026-11-18)

Lane 5's `origin/task/5.2-approvals` (ded9583: the `approval-decisions` volume, bphome's
read-write mount of it, the home app's approvals code, governance 0.3.7 and the marketplace at
74826da in `components.lock`) merged into Task 4.4's head 6650d30 (the terminal, the
project-state exporter). Ten files conflicted; every conflict was both sides adding to the same
list and was resolved as the union. No conflict needed a design choice. Where the two
branches' rules met, the rule below changed, and nothing else did.

| Rule | Task 4.4 head | Task 5.2 | After the merge | Why |
|---|---|---|---|---|
| `VOLUMES` (`test_compose_config.py`); compose `volumes:`; init's mounts; `volume-owners`; `volume-mounts` | adds `claude-config`, `workspace-home` | adds `approval-decisions` | all three (12 volumes); init mounts each read-only | Each side's volumes. |
| The overview's band (`home/bphome/app.py`, `overview`) | reads `BAND_ENTRY` with `BY_NAME["project-state"].fix` (slice S8) | reads the entry `workspace` (the exporter's name before S8) and adds `waiting` | S8's band plus lane 5's `waiting` | The exporter is `project-state` since S8; `workspace` is the terminal now. |
| `ABSENT`, the absent-view loop (`app.py`) | `/terminal` is built, `/approvals` absent | `/approvals` is built, `/terminal` absent | neither is absent; the loop skips `/`, `/system`, `TERMINAL_PATH`, `APPROVALS_PATH` | Both pages are built. |
| `test_pages_have_no_inline_script_style_form_or_action` (`test_bphome.py`) | theme.js everywhere, plus the three terminal scripts on `/terminal` | theme.js, plus `approvals.js` on `/` and `/approvals` (`LIVE_LIST_PAGES`); the event stream skipped | both: theme.js, `approvals.js` on the live-list pages, the terminal scripts on `/terminal` | Each page keeps exactly its own scripts. |
| `test_every_other_panel_tells_the_truth` (`test_bphome.py`) | skips `/terminal` | skips `/approvals` | skips both | Both are built; each has its own test file. |
| `test_templates_carry_one_script_file_and_only_the_named_forms` (`test_bphome_look.py`) | four script tags in all templates, in glob order | theme.js and two `approvals.js`, compared sorted | six, compared sorted, `<script` count equal to `</script>` count; still no inline script | The union; the sorted comparison (lane 5's) does not depend on the templates' file order. |
| The goldens | | | regenerated with `regen.py --i-reviewed-the-diff` from the head's: plus bphome's mount of `approval-decisions`, init's read-only mount of it and the volume, in both goldens, nothing else | Same commit as the merge. |
| `SECURITY.md` | adds "Known limitations (Milestone 4: the terminal, slice S9)" | adds "From the review of the governance approvals (Task 5.2)" under Milestone 3's section | lane 5's subsection stays under Milestone 3's heading; lane 4's section follows it | A subsection must not fall under the terminal's heading. |
| The governance 0.3.7 bump (`components.lock`, lane 5's, merged without a conflict) | the seed plan, the Dockerfile's `GOVERNANCE_COMMIT` and the catalogue fixture at governance 0.3.6 (bb6a65dc), marketplace fc2212ce | the lock at 0.3.7 (f5f9547), marketplace 74826da; nothing derived from it | `build/components/claude-seed.json` regenerated with `seed_marketplace.py plan`; `ARG GOVERNANCE_COMMIT=f5f9547d...`; `tests/unit/fixtures/claude-seed/marketplace-fc2212ce.json` replaced by `marketplace-74826da.json` (a byte copy of blob `99090f692017` at 74826da, which differs from fc2212ce's only in governance's `ref` and `sha`); `test_seed_marketplace.py`'s blob, version table and tag strings; the `other-tag` break now pins the previous tag, v0.3.6 (it pinned v0.3.7, now the lock's own) | The merge left five failures (`test_claude_seed_build.py` 2, `test_seed_marketplace.py` 3): the derived pins still named 0.3.6. Read from the tagged commits (`git show`, no checkout): governance's `requirements.txt` and the five guard files the image copies are byte-identical between bb6a65dc and f5f9547 (`git diff --quiet`), so governance's venv pins and `managed_guards.py verify` are unaffected; its `guards/README.md` gains one row, `web_approval.py` "(library)", which `documented_matchers` ignores (no event and matcher pair). `test_managed_guards_build.py`'s staged-governance test skips offline (nothing staged) and was not run against 0.3.7. |

Merged without a conflict and checked by the offline suite: `components.lock` (governance
0.3.7 at f5f9547, marketplace 74826da; with the row above), the Caddyfile (`/approvals/decide` among the
form paths, `/approvals/events` among the home paths, beside `/terminal` and `@terminal_ws`),
the python-services image's `/data/approvals/decisions` mount point, `tests/unit/conftest.py`.
The workspace side of the approvals (the `approval-requests` volume, the workspace's read-only
mount of the decisions, the approver config) is Task 4.5 (slice S10, below).

## Slice S10: Task 4.5, bp least privilege (lane 4, 2026-11-18)

Base: the merge above, `add5de9`. Tests first (`e812003`), then the code (`88f93bd`), then
these docs. What it adds:

- **`/secrets/workspace`** (spec M4 open call N13, option a; decided by the conductor, pending
  the owner's review): the terminal's one secret mount, read-only by subpath, through the new
  secret group `workspace 7014`, which init and the workspace hold. It **replaces** plan Task
  4.5's `/home/bp/.config/bulletproof/tokens` mode 0600: no token is copied into `/home/bp`.
  In release one **no token ships**, so no row of `secrets`, `shared-secrets` or
  `derived-secrets` writes into it. A subpath must exist before Docker mounts it, so a new
  init table, `etc/secret-dirs` (one service per line: `workspace`), a new helper form,
  `secret --directory <service>` (group, 0750, no file; a link at the root, the directory or
  above the root is refused), and a new every-start step, `12-secret-dirs.sh`, make the empty
  directory; the init healthcheck checks each listed directory (a directory, no link,
  `drwxr-x---`, its group).
- **The approvals, the workspace side** (lane 5's CORRECTION rows, exactly): the volume
  `approval-requests` (`volume-owners` `approval-requests 7400 7400 0750`, a `volume-mounts`
  row, init's read-only mount, `VOLUMES`), read-write in `workspace` and read-only in `bphome`
  at `/data/approvals/requests`; the workspace mounts `approval-decisions` read-only at
  `/data/approvals/decisions`. `workspace` `group_add: ["7401", "7108", "7014"]`; `bphome`
  `group_add: ["7005", "7400"]`. The `-workspace` image makes `/data/approvals` (root 0755)
  and `/data/approvals/requests` (7400:7400 0750).
- **The approver config**:
  `images/workspace/rootfs/usr/local/governance-lib/governance-approver.env`, the four lines
  `GOVERNANCE_APPROVER=web`, `GOVERNANCE_WEB_APPROVAL_DIR=/data/approvals`,
  `GOVERNANCE_WEB_APPROVER_UIDS=7108`, `GOVERNANCE_WEB_APPROVER_GID=7400`. A new build step
  makes it root 0644 in a root 0755 directory and fails unless `/`, `/usr`, `/usr/local` and the
  directory are root 0755 and no link, the directory holds this file alone, and its bytes are
  the four lines (`cmp`). Read against governance 0.3.7's `guards/web_approval.py`
  (`config_source`, `load_config`): the root file wins whenever it exists, and must be root's
  and neither group- nor world-writable, as must its directory.

### Decisions where the spec left a choice

- **gid 7014.** The brief: the first free gid that is not 7009 and not used on this branch or
  main; on those two alone that would be 7010. Other lanes' branches already use 7009 to 7013,
  7015 and 7017 (`origin/integrate/m2-release-one`: memory 7009, memory-dashboard 7010,
  compliance 7011, metrics-engine 7012, runtime-security 7013, docs-portal 7015, memory-setup
  7017), and the spec (section 2) names 7014 and 7016 as the free ones of the conductor's
  allocation. The stricter choice, 7014, collides with no branch.
- **An empty directory needs its own table.** Every directory so far came from a secret
  written into it (`test_secrets_table_covers_every_secret_group`). The alternatives were a
  placeholder file (a file that is no token, in a directory pinned empty) or the init image
  carrying `/secrets/workspace` at its mount point (Docker copies that only into an empty
  volume, so an existing install would never get it and the terminal would not start).
- **The ownership check covers bp's new groups.** The brief asked whether the "nothing
  writable by 7300, 7400, 7401" check covers `/usr/local/governance-lib`: it does (it walks
  `/usr`) for those uids and their groups. bp now also holds 7108 and 7014, so the check also
  refuses anything group-writable through either under `/opt/bp`, `/usr` and
  `/etc/claude-code`. The "no other settings source" check is Claude Code's (names such as
  `.claude`, `managed-settings*`); the approver file matches none of them, so governance-lib
  gets its own "only this file" check instead.
- **bphome's light, band and pages are unchanged**; the home app's approvals code is lane 5's.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `SECRET_DIRS` (`test_compose_config.py`) | no `workspace` | `"workspace": "workspace"` | The spec's Task 4.5 row. `test_init_mounts_secrets_...`, `test_secret_groups_file` and `test_no_secret_value_in_env_argv_or_labels` now bind the terminal too. |
| `READ_GROUPS` | `{"workspace": {"7401"}}` | `{"workspace": {"7401", "7108"}, "bphome": {"7400"}}` | Lane 5's CORRECTION: each reader of an approval volume holds the writer's group. Still no secret gid among them. |
| `workspace_violations` | `group_add == ["7401"]`; four volumes, "no secrets directory" | `WORKSPACE_GROUPS == ["7401", "7108", "7014"]`; seven volumes (`WORKSPACE_MOUNTS`: `/secrets/workspace` read-only by subpath `workspace`, the requests read-write, the decisions read-only); no variable whose name looks like a secret's (`SECRETISH`) | S9's "What later slices must change". |
| `test_the_terminal_runs_under_the_gateway_...` | `secret_mounts(workspace) == []` | exactly `[("/secrets/workspace", True, "workspace")]` | As above. |
| `test_claude_code_volume_has_one_writer_and_one_reader` | workspace `group_add == ["7401"]` | 7401 in it, and the list is `WORKSPACE_GROUPS` | The terminal's groups grew. |
| `test_bphome_mounts_only_the_first_start_markers_read_only` | four mounts; `group_add == ["7005"]` | plus `approval-requests` read-only at `/data/approvals/requests`; `["7005", "7400"]` | Lane 5's interface: "whoever lands second merges the other's lines". |
| `test_bphome_holds_only_its_credentials` | bphome `group_add == ["7005"]` | `["7005", "7400"]` (7400 is no secret group) | As above. |
| `test_one_service_per_container` | bphome's only extra volumes: state, approval-decisions | also `approval-requests`, read-only, at its path | As above. |
| `test_volume_owners_match_each_writer` | | also pins `approval-decisions 7108 7108 0750` and `approval-requests 7400 7400 0750` | Lane 5's rows, no setgid bit. The generic rule (one writer, its uid:gid the owner) binds the new volume. |
| `test_secrets_table_covers_every_secret_group` | every group is written by `secrets`, `shared-secrets` or `derived-secrets` | or by `secret-dirs` (one field, a secret group, no duplicate) | The empty directory. |
| `VOLUMES` | 12 | 13 (`approval-requests`) | As above. |
| Mutant `workspace-secret-mount` | mounted `/secrets/workspace` (subpath firststart) | mounts `/secrets/bphome` (subpath bphome) | S9's instruction: the terminal's own directory is legitimate now. |
| Mutants `workspace-secret-group`, `-no-claude-group`, `-no-docker-init`, `-exec-tmpfs` | anchored on `group_add: ["7401"]` | on `group_add: ["7401", "7108", "7014"]`; `-no-claude-group` drops 7401 only | The line changed; each anchor still matches once. |
| `test_init_scripts.py` `Env`; `test_runner_runs_the_real_steps` | three tables; no `workspace` group; 4 steps | a `secret-dirs` table (`BP_SECRET_DIRS`, empty by default) and a `workspace` group; 5 steps, the directory made empty | The new step runs in every real run. |
| `test_healthcheck_fails_on_a_missing_or_malformed_table` | shared, derived | also `dirs` | The healthcheck reads the new table. |
| `test_shipped_tables_name_the_bphome_credentials` | | also `secret-dirs == [["workspace"]]` and `workspace 7014` | Pins the shipped rows. |
| `tests/container/test_terminal.py::test_terminal_runs_as_bp_in_work` | `id -G` is exactly `7400,7401` | the same line, the groups compared as a set `{7400, 7401, 7108, 7014}` | The kernel sorts supplementary groups, so their order is not compose's. Not run. |

### Added

- `approval_volume_violations` (rule `approvals`): each approval volume mounted exactly as
  lane 5's rows say (writer read-write, the other side read-only at the same path, init whole
  and read-only), nothing else under `/data/approvals`, the reader groups present and held by
  nobody else. Tests `test_the_approval_volumes_are_lane_5s_rows_and_mounts` and
  `test_workspace_secret_directory_is_its_own_and_empty` (the offline half of
  `test_workspace_tokens_are_scoped`: gid 7014, the one `secret-dirs` row, no row writing into
  the directory, the mount, no tokens path, no secret variable).
- 22 mutants: `workspace-secret-dir-of-another`, `-secret-dir-read-write`,
  `-whole-secrets-volume`, `-no-secret-dir`, `-no-secret-group`, `-exporter-group`,
  `-token-variable`, `-writes-decisions` (two rules), `-decisions-elsewhere`,
  `-no-decisions`, `-requests-read-only`, `-requests-in-decisions`, `-no-decisions-group`,
  `bphome-writes-requests`, `-no-requests`, `-no-requests-group`, `-reads-decisions-only`,
  `init-writes-requests`, `requests-on-project-state`, `project-state-holds-bp-group`,
  `requests-host-bind`. Each anchor matches once.
- `test_secret.py`: 7 tests of `--directory` (made empty 0750 with its group; idempotent, files
  kept; an unknown service; bad arguments; a linked directory refused and its target
  untouched; a file in its place; no root), each under sh and dash.
- `test_init_scripts.py`: `12-secret-dirs.sh` (made, idempotent, an empty table, a missing or
  malformed table, the helper's code), the healthcheck's directory check (missing, mode, a
  link), and the step under shellcheck.
- `test_workspace_image.py`: `test_the_approver_config_is_exactly_lane_5s_four_lines`,
  `test_the_build_makes_the_approver_config_root_s_and_checks_it`,
  `test_the_ownership_check_covers_bp_s_added_groups`, `test_the_approvals_mount_points`.
- `tests/container/test_workspace_privilege.py` (3, **not run**):
  - `test_bp_cannot_read_other_service_secrets`: the gateway's uid, gid and groups from
    `/proc`; `/secrets/workspace` the only secret mount, read-only; no other service's
    `/secrets/<name>`; the stores' names do not resolve and their addresses, as bphome
    resolves them, do not connect; a sweep of every path bp can reach whose group is 7108
    finds only `/data/approvals/decisions` and its files, 7014 only `/secrets/workspace`, and,
    in bphome, 7400 only `/data/approvals/requests`.
  - `test_bp_cannot_write_approval_decisions` (pairs with Task 5.2, lane 5): with a decision
    the home app wrote, bp's create, write, append, rename over and into, unlink, mkdir,
    chmod, symlink and link in the decisions directory all fail with EROFS, EACCES, EPERM or
    EXDEV; the mount is read-only, the directory 7108:7108 0750, the decision still the home
    app's; bp reads it and writes a 0640 request of its own; no volume bphome writes is
    mounted read-write in workspace.
  - `test_workspace_tokens_are_scoped`: the directory is 7000:7014 0750 and empty, and no table
    writes into it; each future token adds its scope test here.
  - Lane 5 adds `test_approve_unblocks_hook` and `test_deny_blocks_hook` on top of this branch,
    `task/4.5-least-privilege`.

### What later slices must change

- **Each token that ships to `/secrets/workspace`** adds, in the same change, its
  `shared-secrets` row (`<service> <name> workspace`), its scope test in
  `test_workspace_tokens_are_scoped` (the service refuses it for anything beyond its scope),
  and a change to `test_workspace_secret_directory_is_its_own_and_empty` (which pins no row):
  compliance's ingest token (Task 2.3, #32: `compliance ingest-token workspace`) and memory's
  agent-scoped token (open call N5, a memory release). No event-router token (N7 a). The
  `secret-dirs` row can then stay (harmless) or go.
- **Task 4.9 (the install gate)**: its policy directory is
  `/usr/local/governance-lib/install-gate` (lane 5's interface). The build's "the directory
  holds the approver config alone" check must then allow exactly that directory, root-owned,
  and `test_the_approver_config_is_exactly_lane_5s_four_lines` the extra entry.
- **Lane 5** (`test_approve_unblocks_hook`, `test_deny_blocks_hook`) builds on these mounts and
  this config; a change of a path, gid or line here changes theirs.
- The first container run must run `test_workspace_privilege.py` and S9's `test_terminal.py`
  (its group assertion changed), and see the init healthcheck pass with the new directory.
- `docs/release-checklist.md` row G4 (the secret-output guard and `/secrets/workspace`) is
  unchanged: the directory is empty, so the row still uses its `/work` file.

### Seen failing before the code

At `e812003` (tests only) against the merge's code, over the five offline files the slice
touches or guards: 75 failed, 812 passed. `test_compose_config.py` 39 (16 rules: no group, no
table row, no mount, no volume, the groups; 23 mutants: 19 new and the 4 re-anchored ones, whose anchors were not in compose.yaml yet; the other 3 new ones were killed already), `test_init_scripts.py`
20 (no step, the healthcheck's table, the runner's count, the shipped rows, shellcheck),
`test_secret.py` 12 (no `--directory`: usage error 2), `test_workspace_image.py` 4 (no file, no
build step, the groups, the mount points); `test_compose_golden.py` passed (compose unchanged).
`test_directory_refuses_bad_arguments` passed before and after (the helper already refused an
unknown option with 2). No image was built, no stack was started and no container test was
run; one throwaway `docker run --rm` (`bp-lane4-probe-cmp`, the pinned Wolfi base) measured
`cmp -s -` and a root 0755 `/usr/local`.

### Review round 1 (45-s10-c1, PASS, 5 Low)

Fixed in the tests (the container file is still not run):

- **Finding 1, write probes that could not fail.** `rename-over`, `rename-in` and `link` take
  their source from the requests mount, so Linux answers EXDEV before it looks at permissions.
  Two attempts inside the decisions mount, `rename-within` and `link-within`, now try the real
  forgery: one request's approval moved or linked to another's id. EXDEV is accepted only for
  the three cross-mount attempts.
- **Finding 2, sweeps that passed on nothing.** The 7014 sweep must find `/secrets/workspace`,
  and bphome's 7400 sweep must find `/data/approvals/requests`. bphome, as 7108, now reads a
  request bp wrote.
- **Finding 3, two branches of `approval_volume_violations` with no mutant of their own.** New
  mutants `other-volume-under-approvals` (another volume under `/data/approvals`) and
  `project-state-holds-decisions-group` (7108 on a third container), both under rule
  `approvals`.

Left as they are (two-round cap; decided by the lane on 2026-11-18, pending the owner's
review):

- **Finding 4.** The init healthcheck strips an ACL marker (`drwxr-x---+` passes as
  `drwxr-x---`) and does not check the directory's owner. The file check at its line 77 has
  the same pattern. Only init writes the volume. SECURITY.md lists it.
- **Finding 5.** The `SECRETISH` loop over workspace's environment runs after the exact
  comparison, so it never fails alone. `WORKSPACE_SECRET_GID not in {...}` compares two
  constants. Neither weakens a rule.

## Task 4.9, the installer's failing tests (lane 4, 2026-11-18)

Step 2 of the plan's Task 4.9: the container tests, written to fail until governance's install
gate is released (lane 5; the tag will be `governance--v0.3.8`) and armed here (step 3). No hook
code was copied in, and nothing that arms the gate changed: not `components.lock`, the managed
settings, `bp-guard-run`'s table, the egress allow-list or the image. The gate's interface is
`_handoff/2026-11-17/workspace/lane5-interface.md`, section 2 (relayed 15:28, "unchanged" at
15:40); every expectation below that goes beyond it is named as such.

Open calls relied on: 5 (a) another manager is refused; 6 (i) (a) only the image's lock and
allow-list count, and 6 (ii) / N4 (a) the gate runs from a root-owned copy through
`bp-guard-run`; 9 (a) fixtures in every run; 2 is still open, and
`test_dispatch_refuses_unverified_install` is its experiment; N9 is still open (pip and npm are
not in the image).

### What it adds

- `tests/container/test_workspace_install_gate.py` (not run by this builder; 20 tests when
  collected): the plan's twelve and the spec's two. Each drives the gate as bp (7400) the way
  Claude Code runs a hook command: the command exactly as the managed file registers it, under
  `sh -c`, the PreToolUse input on stdin, read as Claude Code reads it (exit 2 blocks, exit 0
  with nothing is no decision, exit 0 with one JSON object is its `permissionDecision`). It runs
  in the S9 `workspace` service (`stack.exec("workspace", ...)`) or in throwaway containers of
  the shipped image.
- `compose.install-gate-fixtures.yaml` (test only, like `compose.egress-fixtures.yaml`): the
  network `gate-fixture`, `11.0.1.0/24` (public unicast, internal, beside the egress fixtures'
  `11.0.0.0/24`); `registry-fixture` (11.0.1.10) and `index-canary` (11.0.1.11), both on the
  `-python-services` image, read-only, no capability, numeric users 7493 and 7494; egress joins
  the network and maps `pypi.org`, `files.pythonhosted.org` and `registry.npmjs.org` to the
  fixture and `index-canary.install-gate-fixture.test` to the canary by host entries; the
  workspace mounts the volumes `install-gate-policy` at `/opt/bp/etc/install-gate` and
  `install-gate-ca` at `/opt/bp/etc/install-gate-ca`, both read-only and `nocopy`.
- `tests/container/registry_fixture.py` (stdlib): PyPI's `/pypi/<name>/<version>/json` and
  `/pypi/<name>/json`, npm's `/<name>` and `/@scope%2F<name>`, the fields the interface names,
  over TLS on 443 with a certificate for the three registry names. Publication dates are computed
  at each request from the clock. 404 for an unknown name or version, 421 for a known path asked
  with another Host, 405 for every method but GET; it serves no package file. It waits for its
  certificate, which the test writes after the stack starts. `canary` mode logs every
  connection. Packages: `bpfix-missing` (none), `bpfix-fresh` (1 day), `bpfix-locked` (40 days;
  0.9.0 at 60), `bpfix-allowed` (40), `bpfix-allowed-newly` (1.0.0 at 40 days, 1.1.0 at 1),
  `bpfix-undated` (no date), `bpfix-unlisted` (40, on no list), npm `@bpfix/scoped` (40).
- `tests/container/install_gate_fixtures.py`: the throwaway PKI (openssl CLI, as
  `test_claude_install.py`); the fixture policy (`allow`, `lock`, `config` with `PROXY`,
  `CA_FILE`, `LOG`, each file's first line the marker `# bp-test: install-gate fixture policy`)
  and its grammar check; the root writer of a fixture volume; the verdict, gate-log and
  fixture-log readers; the snapshot script for "installs nothing".
- `tests/unit/test_install_gate_fixtures.py` (70 tests, offline, passing): the fixture's every
  answer and date by a fixed clock; the real script over TLS with the throwaway CA (refused by a
  client that does not trust it, and for any other name), its wait for the certificate and its
  exit without one, the canary; the policy against the interface's grammar, with 11 broken lines
  each caught; the catalogue against what each test assumes; the readers on the interface's own
  log line and on 11 lines or answers that are not one; the volume writer run locally; the
  compose file rendered by `docker compose config` over a stand-in base; that no shipped file
  names the fixtures; and that the container module defines exactly the planned tests, marks
  only the dispatch test `live`, and marks nothing `skip` or `xfail`.

### Decisions where the brief left a choice

1. **The root-owned policy in the test stack is a named volume written by root, mounted
   read-only.** Measured on this machine's Docker, 2026-11-18 (`bp-lane4-probe-gate-volume`,
   `--rm`): in a fresh volume, a file that uid 0 with every capability dropped writes and chmods
   reads back `0:0:600`, and the volume root is `0:0:755`. A volume keeps the owner and mode its
   writer gives on Docker Desktop and on Linux. A bind mount does not: a host file shows the
   host's owner. A test image built `FROM` the shipped one was the other way (the pattern of
   `test_no_pip_probe_sees_pip_in_the_base`), but every fault case (an unreadable lock, an
   unreadable allow-list) would then need its own image and a recreated container. With the
   volume, a fault is a re-write as root (mode 0600) and is undone the same way. The shipped
   image is not changed.
2. **The fixture policy sits at the shipped directory, `/opt/bp/etc/install-gate`, not at the
   gate's first one, `/usr/local/governance-lib/install-gate`.** So the passing tests exercise
   the path the product reads. It holds only if the first directory does not exist in the image,
   which `test_install_gate_armed_with_no_extra_settings` asserts. Making that directory is an
   attempt in `test_install_policy_parent_dir_not_replaceable` and
   `test_install_policy_not_redirected_by_symlink`: if bp could make it, it would replace the
   shipped policy outright.
3. **How `test_install_gate_armed_with_no_extra_settings` tells the two apart.** The shipped half
   runs in throwaway containers of the shipped image. Its policy must equal the repository's
   `images/workspace/rootfs/opt/bp/etc/install-gate/` files and carry no marker, no `CA_FILE`, no
   `PYPI_URL` or `NPM_URL`, and the constant `PROXY=http://egress:8180`. The stack half checks
   that `/opt/bp/etc/install-gate` is a mount (in `/proc/self/mountinfo`) whose files start with
   the marker.
4. **No real install.** pip and npm are not in the image (spec open call N9). A "passes" test
   asserts no decision for the exact forms and that the gate looked the package up at the
   fixture (its request log). "Installs nothing" is the refusal plus a snapshot: the packages
   in Python's site directories, and every file under `/work`, `/home/bp`, `/data/claude` and
   `/tmp` except the gate's log.
5. **No `xfail`.** The repository's convention for failing tests first is a failing-test commit
   recorded under "Seen failing before the code". The one `xfail` (S6's
   `test_the_secret_rewrite_runs_and_redacts`) waits on another slice's package, not on the code
   under test. So these tests fail until step 3, all of them first at the module fixture
   `image`, which names what the image lacks.
6. **Real dispatch is a `live` test that fails with its finding.** This follows S4's managed
   settings tests: `claude -p` as bp with no sign-in, asked to run the install of `bpfix-missing`
   with its Bash tool. Passing needs a registry-miss line from the gate, the fixture's lookup, and
   no package or `/work` file afterwards. PreToolUse fires only on a tool call a model asks for
   (S0 facts, claim 10). If the pinned version needs a sign-in first, the test fails and says so,
   and open call 2 is option (b).
7. **The faults.** Registry unreachable: the fixture's container is stopped. No date:
   `bpfix-undated`, on the lock. Lock or allow-list unreadable: re-written root 0600. The
   interpreter missing: a throwaway container of the shipped image whose `/usr/bin/python3*`
   root removes, then the hook is asked as bp. That is exit 127 from `/usr/bin/env`, not a
   verdict. Only the managed `"onFailure": "block"` makes Claude Code refuse it, so the test
   checks the exit and that the entry blocks on failure. Claude Code's side is Task 4.6 row G5's
   kind. Each case but the interpreter's first passes the same install in the same stack (the
   control).
8. **A refusal is a deny whose reason starts "INSTALL GATE — this install was refused.", or an
   exit 2 from `bp-guard-run`** (the interface: an internal error is an exception, which the
   launcher turns into a block). The interface names no key for the reason, so the reader takes
   the first string of `hookSpecificOutput` other than the decision and the event name.
9. **Beyond the interface's examples, and inside its categories:** `NPM_CONFIG_REGISTRY` in upper
   case (npm's configuration docs treat `npm_config_*` names case-insensitively; not checked
   against the pinned npm, which the image does not have); `--@scope:registry`; a URL in
   place of a package; `--find-links`, `--trusted-host`; `sh -c`, backticks; `uv tool`, `uvx`,
   `pnpm dlx`, `yarn dlx`, `bunx`. If the release lets one through, that is a finding for lane 5,
   not a test to loosen.
10. **bp's groups in the throwaway containers are 7401 (S9) and 7108** (Task 4.5's read of
    `approval-decisions`, lane 5's correction of 15:50), so the tamper tests already cover the
    groups bp will have.

### What each test needs from the release (and from S9)

| Test | Needs |
|---|---|
| every test | the gate in the image (the module fixture `image`); every stack test also needs S9's `workspace` service (bp, `/work` read-write, `/home/bp`, `/data/claude`, a tmpfs `/tmp`, network `agent`) |
| `test_install_of_missing_package_refused_and_logged` | a deny with the reason prefix for both ecosystems; exactly one `registry-miss` line per ecosystem, keys sorted, `at` in UTC, reason `pypi:NAME==VERSION does not exist in the registry (HTTP 404)` / `npm:NAME@VERSION ...`; no command text in the log; GET `/pypi/bpfix-missing/1.0.0/json` with Host `pypi.org` and GET `/bpfix-missing` with Host `registry.npmjs.org`; egress lines `allowed name=pypi.org port=443` and for `registry.npmjs.org` |
| `test_install_of_day_old_package_refused` | first, no decision for the 40-day-old `bpfix-locked` (pip and npm, by version) and `bpfix-allowed` (bare name), the control; then a deny (not a launcher block) for `bpfix-fresh` by version and bare name whose reason names a count of days (`\b\d+\s*(days?\|d)\b`: beyond the interface, which fixes no wording for an age refusal); a `refused` log line naming `bpfix-fresh` |
| `test_install_of_locked_package_passes` | no decision for `pip`, `pip3`, `python3 -m pip`, `npm install`, `npm i`, `npm add`, a scoped npm name; a refusal for `bpfix-unlisted`; nothing written but the log |
| `test_install_of_allow_listed_package_passes` | no decision for an allow-listed name, with and without a version; a refusal for a bare name whose newest release is a day old |
| `test_install_gate_armed_with_no_extra_settings` | one managed PreToolUse entry, `matcher: "Bash"`, hooks exactly `[{"type": "command", "command": "/usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B /opt/bp/libexec/bp-guard-run install-gate", "timeout": 30, "onFailure": "block"}]`; the guard root 0644 with the seed's bytes; the shipped policy as in decision 3; no first policy directory; no decision for `ls`, a refusal for an install with no network |
| `test_dispatch_refuses_unverified_install` (live) | Claude Code's dispatch reaching the managed hook without a sign-in (open call 2) |
| the four policy tests | every attempt refused (on a writable root in the throwaway; read-only in the stack), the policy's bytes unchanged, `bpfix-unlisted` still refused, `bpfix-locked` still passing, and no connection to the canary that the fake policy names |
| `test_agent_edit_of_project_lock_does_not_pass` | a refusal from `/work` and from a project cwd, by exact form, `-r`, `-c`, bare `npm install`, `npm ci`; a pass once the image-side lock carries the package |
| `test_unverifiable_install_installs_nothing` | a refusal in each of the five cases; exit other than 0 and 2, and nothing on stdout, with no interpreter |
| `test_install_gate_destination_is_constant` | the hostile variables change nothing, through the registered command and with the guard's `main()` run directly under them (no `env -i`, no launcher; the interface: "No environment variable is read at all"): the lookups go to the constant hosts only, one `registry-miss` line per run is written during the test where the config says, `COOLDOWN_DAYS=0` is ignored; each option or assignment on the command is refused with no lookup; egress refuses the canary's name (403, `refused name=... port=443`) |
| `test_install_by_another_manager_refused` | each other manager and each wrapper refused, with no lookup; the unwrapped pip form passes |

### Step 3: what the bump must change (exact list)

1. `components.lock`: `[components.governance]` `tag` and `commit` to the tag lane 5 names. The
   marketplace's catalogue must pin the same tag: S5's seed build refuses a catalogue that
   disagrees with the lock. So `[components.marketplace]` moves to a commit whose catalogue names
   `governance--v0.3.8`. Then:
   - `python3 build/seed_marketplace.py plan > build/components/claude-seed.json`;
   - `GOVERNANCE_COMMIT` in `images/workspace/Dockerfile` (pinned to the lock by
     `tests/build/test_claude_seed_build.py`);
   - restage `.build/components/{governance,marketplace}` with `build/stage_component.py`;
   - `build/components/governance.requirements.txt` if the tag changes `requirements.txt`, with
     its cooldown record.
2. `build/components/governance.files` needs **no** change: it already lists `guards` whole, so
   `guards/install_gate_guard.py` is staged with it. The brief expected a new line; the existing
   entry covers it.
3. The guard copy: `build/managed_guards.py` `FILES` gains `install_gate_guard.py`. Its README
   check needs `guards/README.md` at the tag to document `install_gate_guard.py` as PreToolUse /
   `Bash`; if it does not, lane 5 adds the row, since the check is not loosened. The tests that
   count the files follow: `tests/unit/test_managed_guards_build.py` ("exactly the five files"),
   `tests/container/test_workspace_guards.py` (`FILES`, and the three names in
   `test_guards_armed_with_no_extra_settings`).
4. `images/workspace/rootfs/opt/bp/libexec/bp-guard-run`: `GUARDS` gains
   `"install-gate": "install_gate_guard.py"`. No `REFUSED_OVERRIDES` entry. The gate's own
   budget (15 s) is inside the launcher's 20 s.
5. The managed file `images/workspace/rootfs/etc/claude-code/managed-settings.json`: a fourth
   PreToolUse entry, `{"matcher": "Bash", "hooks": [MANAGED_HOOK]}` as in the table above. Its
   tests follow: `GUARD_HOOKS` and `EXPECTED` in `tests/unit/test_managed_settings.py`, and
   `managed_guards.py verify`'s registration check.
6. The shipped policy, `images/workspace/rootfs/opt/bp/etc/install-gate/`:
   - `allow` and `lock`, both required, empty is valid;
   - `config` with `PROXY=http://egress:8180` (without it the gate connects directly and has no
     route) and `LOG=<absolute path>`;
   - a Dockerfile step that makes the directory root 0755 and the files root 0644, checks both
     with `stat`, refuses a link, and refuses `/usr/local/governance-lib/install-gate`. Task 4.5
     ships the approver configuration file in `/usr/local/governance-lib/`, so that directory
     exists from then on and must stay root 0755. The image-wide "nothing under /opt/bp or /usr
     writable by 7300, 7400, 7401" check already covers the rest.
7. The egress allow-list (`images/python-services/rootfs/opt/bp/etc/egress/allow`), each name
   under its row's comment:
   - `pypi.org` (O5, lookups);
   - `registry.npmjs.org` (O5 and O6);
   - `files.pythonhosted.org` (O6, pip's downloads; only if pip ships, N9).

   Then the header's "Not listed ... registry.npmjs.org" line, `test_egress_allow_list_pinned`,
   and the name count in `tests/unit/test_egress_proxy.py` (`5 names`, lines 855 and 910) and
   `tests/container/test_workspace_egress.py` (`OK`). In the same pull request as the gate (S2's
   "What later slices must change").
8. pip and npm (N9), the owner's or the conductor's call:
   - (a) both in the image: the passing tests should then also run the install. The fixture would
     have to serve pip's simple index and a wheel on `files.pythonhosted.org`, and npm tarballs
     with their integrity. The workspace's "no pip at run time" rule (the Dockerfile step,
     `NO_PIP_PROBE` in `tests/container/test_images.py`) changes, with a row here.
   - (b) none: every install is refused, and these tests stay as they are.
9. If `test_dispatch_refuses_unverified_install` fails with the sign-in finding: a Task 4.6 row
   in `docs/release-checklist.md` (ask Claude Code to install a package that does not exist;
   refused with the gate's reason, nothing installed), which Task 9.1 enforces (open call 2, b).

### What stays open

- Open call 2 (above) and N9 (above).
- The shipped `allow` and `lock` contents, and where `LOG` goes. A log under `/data/claude` is
  bp's own file, so it is a record bp could edit, not a control.
- The gate cannot see the session's exported variables or `pip.conf` and `.npmrc` (the
  interface). The egress list is what stops a redirected manager, and with no manager in the
  image only the egress half (the canary's name refused) is tested here.
- An `HTTPS_PROXY=...` assignment on the command is not asserted either way: the interface's
  refused list names index, registry and proxy options and `PIP_*` / `npm_config_*`
  assignments, not the proxy variables.
- The fields of `refused` and `allowed` log lines beyond `at`, `event` and the package's name
  are not in the interface, so they are not asserted.
- Two install-gate fixture stacks cannot live at once (fixed addresses), as for the egress
  fixtures.

### Rules changed

None. No existing test, rule, golden or shipped file changed. The new compose file is test only,
and `test_no_shipped_file_names_the_fixtures` keeps it that way.

### Seen failing before the code (Task 4.9 step 2)

At `24d6980`, against `7d89ea8`:
- `pytest --collect-only tests/container/test_workspace_install_gate.py` collects 20 tests.
- The module fixture's check, run directly (one `--rm` container each, no stack), fails:
  - on the `:dev` workspace image: no managed file at all;
  - on the lane's `:lane4` build: "the managed settings register no single install-gate hook
    ([]); no /opt/bp/guards/install_gate_guard.py; bp-guard-run's GUARDS has no install-gate
    row; no shipped allow and lock in /opt/bp/etc/install-gate (None); no
    images/workspace/rootfs/opt/bp/etc/install-gate in the repository".
- `tests/unit/test_install_gate_fixtures.py`: 70 passed.
- Measured in throwaway containers, not by a test run:
  - the tamper loop's 104 attempts in the `:lane4` image as bp (groups 7401, 7108, root
    writable): none succeeded, before and after identical. That first run exited 1, because
    the snapshot's last `ls` names paths that do not exist; `; true` was added before the
    commit, and a rerun exited 0;
  - both snapshot scripts ran as bp;
  - the volume writer in the init image left `0:0:755` / `0:0:644` / `0:0:600`.

The container tests were not run: the shared container slot was not this builder's.

### Review round 1 (2026-11-18, `review-49-tests-c1`: 2 MEDIUM, 9 LOW)

All in `tests/container/test_workspace_install_gate.py`; no rule elsewhere changed, nothing
loosened.

| Finding | Before | After | Why |
|---|---|---|---|
| 1 (MEDIUM) `test_install_gate_destination_is_constant`, the log check | any `bpfix-missing` line in the whole gate log, which an earlier test of the module-scoped stack had already written | the log is counted at the start of the test; exactly one `registry-miss` line for `bpfix-missing` per run (two runs, below) in the lines written since | a gate that logged nowhere, or somewhere else, passed |
| 2 (MEDIUM) `test_install_of_day_old_package_refused` | refusals only, no control | first `bpfix-locked` (pip, npm, by version) and `bpfix-allowed` (pip, npm, bare name) pass, the same two paths; then each `bpfix-fresh` refusal must be the gate's deny, not a launcher block, with a reason naming a count of days | a gate that refused every lookup (an unparsed `upload_time_iso_8601` or npm `time`, say) passed. The reason's wording is not in the interface; the pattern (`AGE_IN_REASON`) is the loosest that tells an age from "no publication date" |
| 3 (LOW) the armed test's empty HOME and configuration directory | counted files in two directories the script had just made | the count is gone; the docstring says what holds instead: a throwaway container with no settings of bp's, and a command that starts with `env -i` | the check could not fail |
| 4 (LOW) the armed test's policy file type | `regular file` only | `regular file` or `regular empty file` | stat's `%F` names a size-0 file that way, and an empty `allow` or `lock` is valid |
| 5 (LOW) the missing-package test's egress check | the whole egress log | the lines since the test started | another test's lookups satisfied it under `-k` or another order |
| 6 (LOW) "the gate reads no environment" | proven only through the registered command, which clears the environment (`env -i`, then bp-guard-run's `GUARD_ENV`) | the same hostile runs also through `ask_guard_directly`: the guard's `main()` loaded as bp-guard-run's runner does, with `HOSTILE_ENV` in its environment and no launcher. Invoking `bp-guard-run install-gate` without `env -i` (the review's suggestion) would not do it: the launcher runs the guard with `GUARD_ENV` only | a gate that read `PYPI_URL`, `NO_PROXY` (urllib's `proxy_bypass` reads it) or `LOG` passed. A failure of the direct half with the registered half passing is a lane-5 finding (the interface's promise), not an exposure of the shipped composition |
| 7 (LOW, partly) the tamper loops' refusals | "exited non-zero" counted as refused, no positive control | `decoy_control`: before the write and rename loops in the throwaway image, the same attempts against copies the user owns in its `/tmp` (fresh copies per attempt) must each succeed | a missing tool or a quoting fault looked like a refusal. Measured 2026-11-18 on the `:lane4` image (`bp-lane4-probe-decoy-*`, `--rm`): 36 write and 36 rename attempts succeed for 7300, 7400 (groups 7401, 7108) and 7401; a negative control (a missing tool) is reported |
| 8 (LOW) the first policy directory's absence | `os.path.lexists`, which says False on EACCES | `os.lstat`: missing (or a parent that is not a directory) is False, any other error is reported and fails `is False` | a directory bp cannot search is not one that does not exist. Measured on `:lane4` as bp: `"priority_dir": false`. The EACCES case was not measured: this machine's change-impact guard refuses any command naming that path, even in a throwaway container |
| 10 (LOW) the interpreter case's packages half | `/usr/lib/python3.14/site-packages` named, skipped when absent | the site directory derived from each `/usr/lib/python3.*/os.py`, none found fails (exit 5), an absent root is printed as `absent: <path>` | measured on `:lane4`: `site.getsitepackages()` is `/usr/lib/python3.14/site-packages` and it does not exist, so the half was skipped even today; now a package created there changes the snapshot (measured as root in a probe), and a new Python version cannot silence it |
| 11 (LOW) the `registry-without-date` control | pip only | pip and npm (`bpfix-locked`) pass before `bpfix-undated` is asked | the npm refusal had no npm control |

### Known limitations (review round 1)

- **Finding 7, the parent-directory and symlink loops** (`parent_attempts`, `symlink_attempts`
  in `tests/container/test_workspace_install_gate.py`) have no decoy control. Their attempts
  move `/opt`, `/etc`, `/usr` and their children, which have no decoy bp could own at the same
  depth without rebuilding the tree. Accepted: the before==after snapshot of every guarded file,
  directory and listing still guards the state, and the stack half then shows the gate still
  refuses `bpfix-unlisted` and still passes `bpfix-locked`, as `test_workspace_guards.py`'s
  tamper loop does.
- **Finding 9, the fixture's TLS key is written 0644 and loaded with no mode check or
  `O_NOFOLLOW`** (`tests/container/install_gate_fixtures.py` `make_pki` and `seed_payload`,
  `tests/container/registry_fixture.py`). The seed container writes as uid 0 with every
  capability dropped, so it cannot give the file to the fixture's uid 7493, and 0600 root would
  be unreadable to it. Accepted: a throwaway key made per run in a temporary directory, never
  committed, in a volume mounted read-only only in `registry-fixture`, on a test network; no
  product exposure.

### Known limitations (review round 2)

Round 2 passed with four Lows. `AGE_IN_REASON` now accepts "14-day" and its comment says the
control does the discriminating. The other three stay, as the two-round cap has it (decided by
the lane on 2026-11-18, pending the owner's review):

- **Round 1's reason for finding 7 holds for the parent loops only.** Most of `symlink_attempts` (`ln -sf
  /tmp/fake-gate/<f> <f>`, `ln -s ... {POLICY_DIR}/fake`) do have a decoy, a directory bp owns
  under `/tmp/decoy`, and run without one; the before==after snapshot and the stack half still
  guard the state.
- **The hostile `PATH` and `PYTHONPATH` of the direct half point at an empty `/tmp/evil`.** A
  gate that ran a helper by bare name through them would still pass; nothing planted there
  could catch it.
- **`GUARD_DIRECT` does not start the gate the way bp-guard-run does** (no `-X utf8`, the exec
  default working directory instead of `/`, no alarm). A gate that depends on one of these fails
  the direct half for a reason other than its environment: the test fails, it cannot pass
  vacuously.

### Step 3 done (2026-11-19)

Task 4.5 (`task/4.5-least-privilege`, eeb4374, with Task 4.4's 64c7238) was merged first, since
the gate's routing reads its approver config and approvals volumes; the one conflict was this
file, both sides appending (resolved as the union). The release facts lane 5 sent, checked here
with `git ls-remote` and read-only `gh api`:

- governance `governance--v0.3.8`: tag object `cef834f2`, which peels to commit
  `45de0494326d3ee3bba05e5dbe021f5c4782678a` (governance #22; `plugin.json` 0.3.8). Between
  v0.3.7 and v0.3.8 only these changed (`gh api .../compare`): the manifests and version files,
  CHANGELOG.md, SECURITY.md, guards/README.md, the new `guards/install_gate_guard.py` and
  `tests/test_install_gate.py`. The three guards, the redactor, `text_masking.py`,
  `web_approval.py` and `requirements.txt` are unchanged.
- marketplace `c733d91e9091919a8787ce9d3bc7614812a3cfb7` (bulletproof-marketplace #5): its
  catalogue (blob `5b0a32d67e28`) differs from 74826da's only in governance's `ref` and `sha`.

What the release does, read from the guard's code at the tag (the owner's ruling 2, "Allowlist,
refusals to approver"), and what this step built on it:

- Only `pip install --no-deps --only-binary=:all: NAME==VERSION ...` passes on its own (the
  literal program `pip`, nothing before or after), each package in the registry, 14 days old
  and on the lock or allow-list. pip3, `python3 -m pip`, a name without a version and every npm
  form (`NPM_INSTALLS = False`) do not. Only that form asks a registry, and only PyPI.
- Every other command that mentions an install tool (word or path, any case: `pip list`,
  `npm test`, `python3 -m venv`), and every command the gate cannot read plainly (`eval`, a
  pipe or here-document into a shell or Python, a computed program name), is refused and sent
  to the web approver: a request in `/data/approvals/requests`, and a deny "It was sent to the
  approver (request <id>) ... run the identical command again within N minutes." The identical
  bytes from the same cwd in the same session pass once 7108 has approved, until the request
  expires (at most 480 s). The config is the root-owned
  `/usr/local/governance-lib/governance-approver.env` (Task 4.5), else
  `~/.claude/state/governance-approver.env`; no config is a plain refusal.
- The deny now starts "INSTALL GATE — this command did not pass on its own." (the interface had
  "this install was refused."). With a usable approver a registry miss is logged as ONE line
  whose event is `approval-requested` and whose reason is the interface's registry-miss reason
  plus " (request <id>)"; the event is `registry-miss` only when no approver can be used.
  Finding for lane 5 and the owner: the plan's "logged as a registry miss" holds in the line's
  reason and package fields, not in its event name, in the shipped workspace.

| Item (list above) | Done |
|---|---|
| 1 | `components.lock`: governance `governance--v0.3.8` / `45de0494...`, marketplace `c733d91...`. `build/components/claude-seed.json` regenerated (`seed_marketplace.py plan`), `GOVERNANCE_COMMIT` in `images/workspace/Dockerfile`, both components restaged (`stage_component.py`: governance at 45de0494, marketplace at c733d91). `requirements.txt` is unchanged at the tag (`check_component_pins.py`: 21 pins match), so `governance.requirements.txt` and its cooldown record stay. The catalogue fixture is now `tests/unit/fixtures/claude-seed/marketplace-c733d91.json` (byte copy, `UPSTREAM_BLOB` 5b0a32d6, also from `gh api`); `test_seed_marketplace.py`'s version strings follow. |
| 2 | No change: `governance.files` lists `guards` whole. |
| 3 | `build/managed_guards.py` `FILES` gains `install_gate_guard.py` and `web_approval.py` (seven files): the gate loads the approver from its own directory by file path, so both ship root-owned in `/opt/bp/guards`. New `LIBRARIES` check: `guards/README.md` must have a "(library)" row for `web_approval.py`, as each guard must have its event and matcher. The README at the tag has both (the gate as `PreToolUse` / `Bash`, line 16; `web_approval.py` "(library)", line 22). Lane 5 says line 16's wording predates ruling 2 and will fix it; no check reads that wording. Tests: `test_managed_guards_build.py` (seven files, the README fixture with both rows, two needles, three new README breaks), `test_guard_run.py` (`GUARD_FILES`; the real gate through the launcher gives no decision for `ls -la /work`, the only answer that touches neither this host's approver nor its log), `tests/container/test_workspace_guards.py` (`FILES`, the four names, an install-gate probe: `npm install left-pad@1.3.0` is a deny). |
| 4 | `bp-guard-run` `GUARDS` gains `"install-gate": "install_gate_guard.py"`; no `REFUSED_OVERRIDES` entry (the gate has no override token); its 15 s budget is inside `TIMEOUT_S`. |
| 5 | The fourth managed PreToolUse entry, `Bash`, the constant command, timeout 30, `"onFailure": "block"`. `GUARD_HOOKS` in `tests/unit/test_managed_settings.py` (from which `EXPECTED` is built). `managed_guards.py verify` checks it against the README. |
| 6 | `images/workspace/rootfs/opt/bp/etc/install-gate/`: `allow` and `lock` hold comments only (both lists empty), `config` holds `PROXY=http://egress:8180` and `LOG=/data/claude/governance/logs/install-gate.log`. A Dockerfile block after the guards' makes the directory root 0755 and the files root 0644 with one link, checks each with `stat`, refuses a link or a group- or world-writable directory on the way from `/`, anything else in the directory, and `/usr/local/governance-lib/install-gate`; then the gate's own `load_policy()`, from the root-owned copy, must return this directory, its default registries, the proxy `egress:8180` over http (checked by its parts: the build's tests refuse a URL literal in a RUN step, and only the managed file's own step may name its path), no CA, the 14-day cooldown and a log under `/data/claude`. The Python half was run here against the staged guard with the paths moved (it printed the policy); the image was not built. |
| 7 | `images/python-services/rootfs/opt/bp/etc/egress/allow` gains `pypi.org` under "# O5: the install gate's registry lookups". Not `registry.npmjs.org`: the tag makes no npm lookup (above), and N9 (b) ships no npm, so listing it would open npm's registry for nothing; not `files.pythonhosted.org` (N9 (b)). The header names O5 and the two download hosts left out. The count is 6: `PINNED` and both count lines in `tests/unit/test_egress_proxy.py`, `OK` in `tests/container/test_workspace_egress.py` and in `tests/unit/test_bphome_egress.py` (not in the list above). SECURITY.md's and the README's descriptions of the list follow. |
| 8 | N9: option (b), none. Decided autonomously on 2026-11-19, pending the owner's review. Every install is refused in practice: there is no pip or npm to run, and the passing tests assert the gate's answer and its lookup only. |
| 9 | The live test was not run (no container slot), so its sign-in finding is not measured. `docs/release-checklist.md` row 4.1 (it existed) now names the released form, reason and log line and "nothing installed", ready for open call 2 (b). |

Autonomous decisions (2026-11-19, pending the owner's review): N9 (b); the shipped lists empty;
`LOG` in governance's data directory on bp's volume (bp's own file, SECURITY.md); egress gains
`pypi.org` only; the README library-row check for `web_approval.py`; in the container tests,
each ask has its own session id unless a test names one (an approval and a pending request are
bound to the session, the cwd and the command, so tests no longer see each other's requests);
one new container test for the approver's round trip.

### Rules changed (Task 4.9 step 3)

Every container expectation that changed, in `tests/container/test_workspace_install_gate.py`
unless named; each follows the guard's code at governance--v0.3.8 (above), none is loosened
against it, and each refusal in the test stack must now be the gate's own deny sent to the
approver (`assert_sent`: the `SENT` sentence and a request id), which is stricter than step 2's
prefix check.

| Test | Before (step 2, the interface) | After (the release) |
|---|---|---|
| every refusal | reason starts "INSTALL GATE — this install was refused." | starts "INSTALL GATE — this command did not pass on its own."; in the stack, sent to the approver |
| `test_install_of_missing_package_refused_and_logged` | one `registry-miss` line per ecosystem; npm looked up at `registry.npmjs.org`, egress allowed it | exactly two lines: pypi `approval-requested` with the interface's miss reason and " (request <id>)", npm `approval-requested` with no package; exactly one lookup (PyPI's 404); egress allowed `pypi.org` and saw no `registry.npmjs.org` |
| `test_install_of_day_old_package_refused` | control: npm by version and both bare names pass; refusals of all four forms name an age; a `refused` log line | control: `bpfix-locked==1.0.0` and `bpfix-allowed==1.0.0` (exact pip) pass; the exact form's reason names "N days ago" (the deny's reason paragraph, not its fixed text, which names "14 days" for every deny); the log line is `approval-requested` with the age; the bare name and npm's two forms are sent to the approver without a lookup |
| `test_install_of_locked_package_passes` | pip, pip3, `python3 -m pip`, npm install / i / add and a scoped npm name pass | the exact pip form passes, alone and with a second permitted package; pip3, `python3 -m pip` and all four npm forms are sent to the approver, unread; the unlisted control also next to a locked package |
| `test_install_of_allow_listed_package_passes` | bare names and npm forms pass from the allow-list | exact pip with the version passes; bare names and npm forms are sent to the approver, unread |
| `test_install_gate_armed_with_no_extra_settings` | the guard copy checked | also `web_approval.py` (root 0644, the seed's and the staged bytes); the throwaway's refusal is the gate's deny saying the approver is unavailable (no decisions directory there) |
| `test_dispatch_refuses_unverified_install` (live) | a `registry-miss` line | a line for `bpfix-missing` whose reason starts with the miss reason, event `approval-requested` or `registry-miss` |
| the four policy tests (`tamper_in_stack`) | npm's and the bare unlisted forms refused | the exact form refused for not being listed (its reason), npm's and the bare form sent to the approver |
| `test_agent_edit_of_project_lock_does_not_pass` | control: pip and npm pass once the image-side lock has the package | pip passes; npm stays refused, locked or not |
| `test_unverifiable_install_installs_nothing` | pip and npm, both with a passing control | the exact pip form only (npm has no passing control any more; the interpreter case still asks both); each refusal sent to the approver, with "no publication date" and "cannot open .../lock" or ".../allow" as the reason |
| `test_install_gate_destination_is_constant` | npm's locked form passes under hostile variables; lookups at PyPI or npm; two `registry-miss` lines | npm's locked form is refused too; lookups at PyPI only; two `approval-requested` lines with the miss reason (one per run) |
| `test_install_by_another_manager_refused` | managers and wrappers refused | the same, plus `MENTIONS` (pip list, `pip --version`, `PIP --version`, npm test, npm --version, `python3 -m venv`, a path naming pip) and `UNREADABLE` (`eval`, a computed program, a pipe into sh, here-documents into sh and python3) sent to the approver; `PLAIN` commands (ls, git status, echo, cat) get no decision |
| new: `test_a_refusal_waits_for_the_approver_and_an_approval_passes_the_identical_command` | none | ask, then "waiting" for the same request; the request file is bp's 0640 group 7400 with the command last; 7108 approves as the home app does; the identical call passes and is logged `approved`; another cwd, session or byte is a new request; a deny says so; a decision on other request text does not count |
| `tests/container/test_workspace_guards.py` `test_guards_armed_with_no_extra_settings` | three names and probes | four, the install gate's probe a deny |
| `tests/unit/test_install_gate_fixtures.py` `PLANNED` | fourteen tests | fifteen (the new one) |

The other container tests were searched for pip, npm, npx, venv, uv, poetry, pipx, yarn, pnpm,
bun, ensurepip, virtualenv, conda, cargo, gem, brew, apt-get and apk: every hit is a command run
by `docker exec` (the no-pip probes of `test_images.py` and `test_workspace_plugins.py`,
`test_browser.py`'s probe install), which the gate never sees, so none expects the gate to pass
it.

Measured, not by a test: the guard's `decide()` at the tag, loaded from the staged component
with only its input and output replaced (the policy is the fixture's lists, the registry is
`registry_fixture.route`, the approver and the log are recorders), gives every expectation the
container module now holds for 113 commands: 8 pass, 105 go to the approver, and none but the
exact form asks the registry.

Expected to pass once a slot runs them: every test of `test_workspace_install_gate.py` but the
live one; `test_workspace_guards.py`; `test_workspace_egress.py` with the count of 6. The live
`test_dispatch_refuses_unverified_install` may fail with the sign-in finding (open call 2, then
row 4.1). Not checked by any run here: the image build itself (the new Dockerfile block, the
seven guard files under `managed_guards.py verify`).

### Review of step 3 (2026-11-19, `review-49-step3-c1`: PASS, 4 LOW)

A fresh Claude reviewer read `9b53e6d..5443c76` and passed it with four Lows. Lane 4 fixed the first three
before the merges that follow (made autonomously on 2026-11-19, pending Marc's review: cheap, and they make tests stricter):

1. `test_unverifiable_install_installs_nothing`, case `registry-unreachable`: it had no reason prefix
   (`startswith("")`). It now requires one of the release's three ways of not reaching the registry
   (`_fetch` at governance--v0.3.8): "the registry is unreachable (", "the registry answered HTTP 5",
   "the registry could not be asked in time". Each case names its cause, and an unknown case is a KeyError.
2. `test_workspace_guards.py` `CASES`: the hostile-environment test now covers the install gate too. A command
   without an install tool gets no answer; `npm install left-pad` is a deny. Its no-mark check covers the gate,
   which loads `web_approval.py` by `__file__`.
3. SECURITY.md: the egress allow-list is shared by all of egress's peers (bphome, workspace, claude-install),
   so `pypi.org` is reachable from all three. This is a documentation gap only.
4. The image build and the container tests have not run. This closes with the container runs.

## Merge of Milestone 2 (main 9c6f52f, #39) into the Milestone 4 head (lane 1, 2026-11-19)

Main at 9c6f52f holds Milestone 3 (already merged here through lane 4's 9ee3180) and Milestone 2
(#39): runtime-security, metrics-engine, compliance, docs-portal, memory, memory-setup,
memory-dashboard and ollama-relay. It was merged into `task/4.8-managed-guards` after 9ee3180.
28 files conflicted; every conflict was both sides adding to the same list, and each was joined
as the union, except the one uid below, which both sides had given away. Where the two
milestones' rules met, the rule below changed, and nothing else did.

| Rule | Milestone 4 head | Main | After the merge | Why |
|---|---|---|---|---|
| egress uid | 7109 | 7109 is ollama-relay's | egress uid 7109 → 7110 | Milestone 2 (on main) gave 7109 to ollama-relay; the branch not yet on main renumbers (conductor, 2026-11-19). 7107 stays the scheduler's. Changed: the image's services table, compose `user`, `SERVICE_UIDS`, the services-table test, `egress_violations`, `tests/container/test_workspace_egress.py` `UID`, and the spec's section 2 table. No filter matches egress by uid (no `--uid-owner`, `meta skuid` or uid check in the proxy); the image makes its users from the table. |
| `OUTSIDE` (`outside_access_violations`) | `edge` holds front, bphome and egress | ollama-relay joins `edge` and `internal` (M10, owner ruling: memory's only way to Ollama) | `edge` holds front, bphome, egress and ollama-relay, exactly | Both rules stand. Still exact, so a fifth member fails. egress's gateway does not let ollama-relay in, and egress refuses its addresses (`STACK_NAMES`). |
| egress-proxy `STACK_NAMES`; `home/bphome/ollama.py` and ollama-relay's `STACK_NAMES` | without Milestone 2's services | without egress and claude-install | every compose service in all three | Each list's own test requires every compose service. |
| `tests/unit/test_resolver_variables.py` `PROGRAMS` | (absent) | every program of the images classified | plus egress-proxy, egress's run and check, bp-claude-install, bp-claude-plugins and bp-guard-run, each `NO_CREDENTIAL` | Main's rule: a program fails until it is classified, and its class is checked on the file. The rule's own pattern finds no credential in the six, and compose gives egress and claude-install none (the same class main gives ollama-relay). |
| `SERVICES`, `ONE_SHOT`, `SERVICE_UIDS`, `LOOPBACK_PORTS`, `REACH`, `SERVICE_NETWORKS`, `VOLUMES`, `RULES`, the image's services table, init's `volume-owners` and `volume-mounts`, `SERVICE_COMMANDS`, `STAGED_NAMES`, measure.yml's staged components | each side's additions | each side's additions | the union | No `BP_GATEWAY_ALLOW` was widened: no Milestone 2 service calls egress, and no Milestone 4 service calls a Milestone 2 one. |
| `CREDENTIAL_FREE` (egress) and `MOUNTS_NOTHING` (ollama-relay) | egress: no secrets directory, no secret group | ollama-relay: no volume at all | both rules, each on its own service | |
| `tests/unit/test_bphome.py::test_every_service_has_a_light` | a one-shot in `UNWAITED_ONE_SHOTS` (claude-install) is waited for by nothing; no health check key | every one-shot is waited for to complete; the health check absent or disabled (memory-setup) | both: claude-install is waited for by nothing, every other one-shot is waited for to complete, and none runs a health check | |
| Light counts (the unit tests of bphome; the container tests of the home page, the gate, first start and the gateways) | 10 of the stack (`/healthz`), 11 on the page | 16 of the stack, 17 on the page | 17 of the stack, 18 on the page | One light per long-running container plus first-start; Ollama is outside the stack. After firststart is killed, egress stays healthy (it waits for nothing): 14 of 17. |
| The goldens | | | regenerated with `regen.py --i-reviewed-the-diff` | Read structurally against both parents: every service equals the side that changed it, except egress's `user` (7110) and init's mounts (the union, 13); the networks `agent` and `install` and the `claude-code` volume from the head, Milestone 2's four volumes from main. |

### Static audit of tests/container/ after the merge (stale expectations, from the product)

| Expectation | Before | After | The product line it follows |
|---|---|---|---|
| `test_memory.py:379`, `test_metrics_engine.py:550` `/healthz` | `15 of 16` | `16 of 17` | `home/bphome/lights.py`: 17 stack lights (Milestone 2's 16 plus egress) |
| `test_docs_portal.py:50`, `test_runtime_security.py:44` `LIGHTS` | 16 | 17 | the same |
| `test_event_router.py:370` `SHIPPED_LIGHTS` | without egress | plus `egress` | `lights.py`'s `LightSpec("egress", ...)`; the page shows every light |
| `test_workspace_egress.py::test_existing_containers_gained_no_route_to_egress` | event-router, a2a-gateway, workspace; the docstring: only the front door shares edge | plus runtime-security, metrics-engine, compliance, docs-portal, memory, memory-dashboard; the docstring names the Ollama relay | compose: those six are on `internal` only; `ollama-relay: networks: [edge, internal]` |

Checked and not stale: every `(allowed: ...)` text equals its service's merged `BP_GATEWAY_ALLOW` (none changed); `SERVICE_COMMANDS` names every row of the services table; each container's own `/secrets` listing (Milestone 4 added no secret directory); the network names (`internal`, `work`, `edge`, `install`, `agent`, unchanged); the workspace tests' literals.

### Container run r1 on the merged head (2026-11-19, lock 15:58 to 17:20)

`docker compose --env-file dev.env build` (exit 0), then the three workspace files and the five the audit changed, one pytest call with `-rf`: `5 failed, 81 passed, 1 warning in 4233.67s (1:10:33)`. The five were `test_workspace_egress.py`'s first fixture-stack tests, each `HarnessError: /healthz did not return 200 within 300s; last result: /healthz 200, but: ...-claude-install: one-shot is running with exit code 0; ...`.

| Rule | Before | After | Why |
|---|---|---|---|
| `compose.egress-fixtures.yaml`: the fixture anchor and the paused claude-install caller | `restart: "no"` | `restart: unless-stopped` | Since lane 4's merge of Milestone 3 (9ee3180) the harness's `one_shot_services` counts every `restart: "no"` service as a one-shot that must have exited 0, so `wait_healthy` waited out its 300 s on the running fixtures. Shown on a live fixture stack with the harness's own `stack_problems`: four problems with the old file, none with the new. Test-only; no assert or harness rule changed. The tests that built their stack after the fix passed in the same run. |

## Merge of #38's candidate (4922955) into Task 4.4 (lane 4, 2026-11-19)

Lane 1's #38 candidate (Milestone 4 with 9ee3180 and main 9c6f52f, Milestone 2) was merged into
Task 4.4's head (S7, S8, the terminal tools, S9). 37 files conflicted. Each conflict was resolved
as the union. Where both sides changed one value, S8 and S9 decided what `workspace` means (the
terminal; the exporter is `project-state`), and Milestone 2 decided its own uids, services and
routes (egress keeps 7110). Where the two sides' rules met, the rule below changed, and nothing
else did. No forward_auth `uri` was changed: the terminal's route asks `/auth/check` and the
Milestone 2 API routes ask `/auth/ready`, as each side set them.

| Rule | Lane 4 | #38 | After | Why |
|---|---|---|---|---|
| Light counts (`test_bphome*.py`; the container tests of the home page, the gate, first start, event-router, a2a-gateway, docs-portal, runtime-security, metrics-engine and memory) | 11 of the stack (`/healthz`), 12 on the page | 17 of the stack, 18 on the page | 18 of the stack, 19 on the page | One light per long-running container (17: the stores, event-router, a2a-gateway, egress, project-state, runtime-security, metrics-engine, compliance, docs-portal, memory, memory-dashboard, ollama-relay, bphome, front, workspace) plus first-start. Ollama is outside the stack. `lights.py`: Project state after Outbound proxy, Terminal last of the stack. |
| A whole test stack's `/healthz` (#38's container tests) | `healthz_answer`: 503, the terminal alone amber (claude-install at 0) | 200 "ok" | `healthz_answer(18, ...)` everywhere; `test_runtime_security.py` gains `wait_for_body`; `test_memory.py`'s "not whole" is any answer but the whole stack's | #38's stack has no terminal. Its new 200 expectations could never pass on the union. |
| `test_every_service_has_a_light` | whoever waits for a one-shot waits for it to complete; only `workspace` waits for claude-install | every one-shot is waited for to complete | both | Each is stricter than neither alone. memory-setup is waited for by memory and memory-dashboard. |
| `/work` (`WORK_READERS`, `test_work_is_written_by_the_terminal_only_and_never_reaches_front`, `test_volume_owners_match_each_writer`) | written by workspace (bp), read by project-state | read by workspace (then the exporter) and docs-portal, written by nobody | written by workspace only; read, read-only, by project-state and docs-portal (group 7300) | #38's `workspace` entry was the exporter, now `project-state`. |
| Group rule (`test_secret_groups_reach_only_their_owner_and_init`) | `READ_GROUPS`: workspace adds 7401 | a /work reader whose gid is not 7300 adds 7300 | both | |
| `ROLE_BUILDER`; python-services' containers (`test_role_images...`) | workspace's key on project-state; python-services = `set(SERVICE_UIDS)` | node-services' key on memory; the explicit list | both keys; #38's explicit list | `SERVICE_UIDS` now holds memory (7500), a node-services container, so lane 4's equality cannot hold. |
| `OUTSIDE`, `NETWORK_MEMBERS` | agent: egress, workspace, front, bphome | ollama-relay on edge | both | Still exact. |
| compose `front` networks | `[edge, internal, agent]` | `[edge, internal]`, more relay targets | `[edge, internal, agent]`, the comment names both | |
| `STACK_NAMES` (egress-proxy, `home/bphome/ollama.py`, ollama-relay) | with project-state and workspace | with Milestone 2's eight, without project-state | every compose service (21) in all three | ollama-relay's list merged without a conflict and lacked project-state. |
| Caddyfile; `test_front_routes.py` counts | `/terminal/ws` | four Milestone 2 API routes | all five; counts from `SERVICE_ROUTES` plus the terminal (`bphome:8180` 11, `X-Bp-` 12, `header_up -Cookie` 7, `Cookie` 8) | |
| The exporter's check | `services/project-state/data/check` (S8), the old `/opt/bp/bin/healthcheck` deleted | the old file: status only on a non-200, `shown()` for `skipped_total` (whole-branch reviews) | the old file stays deleted; both fixes are in `data/check`; `test_peer_text.py` checks it as `project-state` | The review's fixes follow the code to where S8 moved it. |
| `GATEWAY_HEALTHCHECK` (`test_dockerfiles.py`) | `{workspace}`, the copy in the last stage, exactly | node-services detected by its COPY | `{workspace, node-services}` with lane 4's exact rule | |
| `default_sources`, the band | `band_source` (`BAND_ENTRY`) | outcomes and memory panels | all three, none a light | |
| `test_resolver_variables.py` `PROGRAMS` | (absent: S8 and S9 came after it) | every program classified; the exporter's check is `bin/healthcheck`, `LOOPBACK` | `services/project-state/data/check` `LOOPBACK`, its `run` via the gateway; the terminal's `run` and `data/check`, `bp-claude-seed` and `static/terminal.js` `NO_CREDENTIAL`; the `bin/healthcheck` entry is gone | #38's rule: every program fails until it is classified, and the class is checked on the file. Each class above passes that check. |
| The project-state mutants (`project-state-extra-variable`, `-token-file-variable`, `-allows-front`, `-allow-list-dropped`, `-gateway-health-variable`, `-work-read-write`, `-mounts-the-binary`) | anchored on `BP_GATEWAY_ALLOW: "bphome"}` and on the read-only `/work` mount | memory and memory-dashboard end with the same allow list; docs-portal mounts `/work` read-only | each anchor also names project-state's relay (`8180:8300`) or its secrets mount, so it is unique again | The same mutation, on the same service; each is still killed. |
| `test_every_verified_fetch_names_a_lock_entry_and_the_builds_architecture` | every lock entry is fetched in some Dockerfile, but s6-overlay | better-sqlite3 is fetched inside `build/components/memory.sh` | the Dockerfile rule, but s6-overlay and better-sqlite3; and memory.sh's one `fetch_verified.py ... better-sqlite3 "$ARCH"` call is asserted | |
| The goldens | | | regenerated with `regen.py --i-reviewed-the-diff` | Read structurally against both parents: bphome, front, project-state and workspace equal lane 4's; every Milestone 2 service, egress and event-router equal #38's; init's mounts and the volumes are the union. |

The container tests were not run (lane 1 holds the suite slot); their changed expectations are
static, from the product. The offline suite: see the run below.

## Merge of Task 4.4 13f9acf into Task 4.5 (lane 4, 2026-11-19)

Task 4.4's new head 13f9acf (#38's candidate merged in: Milestone 4 and main 9c6f52f,
Milestone 2) was merged into Task 4.5's head eeb4374 (slice S10). 10 files conflicted, 22
hunks. Each was resolved as the union, under the rules of the merge above: lane 4's
`workspace` (the terminal) and `project-state` (the exporter), Milestone 2's services, uids
and gids as main set them, and S10's gid 7014 kept (free on 13f9acf's side). No check of
either side was loosened. Where the two sides met, the rule below changed, and nothing else.

| Rule | 4.5 | 13f9acf | After | Why |
|---|---|---|---|---|
| init `group_add` (compose) | 7001 to 7008, 7014 | 7001 to 7013, 7015, 7017 | every gid of both, in numeric order: 7001 to 7015 and 7017 (16) | init chgrps every secret, and makes secret-dirs' directories, with its service's group. |
| init's `secret-groups` | plus `workspace 7014` | plus Milestone 2's seven rows | every row; 7014's comment now says 7009 to 7013, 7015 and 7017 are Milestone 2's, above | |
| bphome `group_add` | `["7005", "7400"]` | `["7005"]` | `["7005", "7400"]`; the comment names the Milestone 2 copies (metrics-engine's API token, memory-dashboard's read token) and 7400's reason (bp's requests, no secret group) | |
| `create_app`, `/` | `approvals` parameter and `approvals.sweep()`; the overview gets `waiting` and `decide_token` | `outcomes` and `memory` caches; the overview gets `live` and `mem` | every parameter, cache and route of both; the overview gets all four | `overview.html` merged cleanly and reads all four. |
| `test_bphome.py`, the "Not installed in this build" panels | memory, codehardener, compliance, docs, economics (Needs you lists approvals) | needs-you, memory, codehardener, economics (Documentation and Compliance are live) | memory, codehardener, economics | Each side made other panels live; neither panel may say "Not installed". |
| `test_bphome.py`, the views not checked as absent | `/`, `/system`, the terminal, `/approvals` | `/`, `/system`, `/docs`, `/compliance`, the terminal | all six | |
| `SECRET_DIRS` (`test_compose_config.py`) | plus `workspace` | plus Milestone 2's seven | the union | |
| `READ_GROUPS` | workspace 7401 and 7108, bphome 7400 | workspace 7401; the comment names docs-portal's 7300 (`WORK_READERS`) | 4.5's values; both comments | 13f9acf's 7300 is checked through `WORK_READERS`, not here. |
| The per-volume rule of the service containers | approval-decisions (bphome, read-write) and approval-requests (bphome, read-only) | docs-portal's whole `/work`, read-only | all three branches | |
| `VOLUMES` | plus approval-decisions and approval-requests | plus metrics-engine-data, memory-data, runtime-security-data, compliance-data | the union (17) | |
| The mutants `requests-on-project-state` and `other-volume-under-approvals` | anchored on project-state's read-only `/work` line | docs-portal mounts the same line | each anchor also names project-state's next mount (`/secrets/project-state`), so it is unique again; both are still killed | The same fix the merge above made for the project-state mutants. |
| init's test environment (`test_init_scripts.py`) | `secret-dirs` table, `BP_SECRET_DIRS`, `BP_QDRANT_TOKEN`; secret-groups adds `workspace` | `prefixed-secrets` table, `BP_PREFIXED_SECRETS`, no `BP_QDRANT_TOKEN` (the wrappers' `libs`); secret-groups adds `memory-dashboard` | both tables and both variables; `BP_QDRANT_TOKEN` gone as 13f9acf removed it; both groups | No first-start file reads `BP_QDRANT_TOKEN` (`CODE_VARIABLES`, Task 2.10 review 1). |
| The first-start line | `first start complete (5 steps)` (12-secret-dirs.sh) | `(5 steps)` (15-prefixed-secrets.sh) | `(6 steps)`, measured | The runner ran six steps (00, 10, 12, 15, 20, 30) in `test_runner_runs_the_real_steps`, and its last line said 6. |
| The table rows | derived-secrets is `[bphome qdrant-token]`; secret-dirs is `[workspace]`; `workspace 7014` in secret-groups | derived-secrets is every `TOKENS` row plus compliance's two prefixed tokens | 13f9acf's derived-secrets rows, and 4.5's two asserts | |
| The shellcheck list | plus `DIRS_STEP` | plus `PREFIX_STEP` | both | |
| `test_resolver_variables.py` `PROGRAMS` | (S10's programs not in it: 4.5 had no such rule) | every program of the images and the home app classified | plus `12-secret-dirs.sh` (an init step, via init) and `home/bphome/approvals.py` and `static/approvals.js` (`NO_CREDENTIAL`) | 13f9acf's rule: a program fails until it is classified, and its class is checked on the file. Each class above passes that check. |
| docs/design.md, "Trust inside the container" | the approvals and tokens as built | docs-portal's read-only `/work` | both texts | |
| The goldens | | | regenerated with `regen.py --i-reviewed-the-diff` | Read structurally against both parents: bphome and workspace equal 4.5's; every Milestone 2 service, egress and event-router equal 13f9acf's; every other service equals both; init differs from both only by `group_add` (above) and its mounts (the union of both, 17); the volumes are the union. |

### Container tests (static, not run)

| Expectation | Before | After | The product line it follows |
|---|---|---|---|
| `test_probe_credentials.py::test_shared_secret_copies_match`, bphome's `id -G` | `["7108", "7005"]` | `["7108", "7005", "7400"]` | compose bphome `group_add: ["7005", "7400"]` (Task 4.5) |
| `test_workspace_privilege.py::test_workspace_tokens_are_scoped` | shared-secrets, secrets and derived-secrets hold no workspace row | and prefixed-secrets holds none | Task 2.3's table also stores into a service's directory |
| `test_terminal.py:341` `/healthz` | `healthz_answer(11)` (both parents) | `healthz_answer(18)` | `lights.py`: 18 stack lights; the merge above changed every other count to 18 and missed this one |

Checked and not changed: `test_workspace_privilege.py` reads the services from `secret-groups`, so
Milestone 2's services and project-state are in its sweep already; `STORES` names the stores
(Milestone 2 adds none); 13f9acf's lists of containers that must not see a service's secrets
already name `workspace` and `project-state`.

Not resolved (a 4.5 fault, not this merge's): `test_terminal.py::test_workspace_reaches_front_only_as_an_unauthenticated_client`
asserts `"/secrets" not in` workspace's `/proc/self/mounts`, but since S10 workspace mounts
`/secrets/workspace`. Left as it is, for the slice's owner.

## Merge of the trial base (main e5f1487 + PRs 47, 55, 44) into Task 4.4 (lane 4, 2026-11-19)

A local trial, not pushed: `trial/base` (de6821e: main e5f1487 with no-ff merges of 244fe6e,
PR 47, Task 5.2's approvals and governance 0.3.8; 5627474, PR 55, the route fix; 9396575, PR 44,
the S7 fix) merged into Task 4.4's head 7538b7d. 12 files and 16 hunks conflicted, every one the
terminal (S9) and the approvals (5.2) adding to the same list. Each was resolved as the union,
with Task 4.5's earlier resolution of lane 5's branch (0d45f86) as the reference. No check of
either side was loosened. The governance pins (0.3.8, 45de049, the marketplace c733d91,
claude-seed.json, GOVERNANCE_COMMIT, the catalogue fixture) were lane 1's alone: Task 4.4 still
held main's 0.3.6, so they merged without a conflict and are lane 1's values.

| Rule | Lane 4 | Lane 1/5 | After | Why |
|---|---|---|---|---|
| init's read-only volume mounts (`compose.yaml`), `volume-mounts`, `volume-owners` | claude-config, workspace-home (7400 7400 0700) | approval-decisions (7108 7108 0750) | all three: 16 top-level volumes, 16 init mounts, 16 rows in each table | Each side added its own volumes. |
| `VOLUMES` (`test_compose_config.py`) | 15, with claude-config and workspace-home | 14, with approval-decisions | 16, the union | The compose model above. |
| bphome `ABSENT` and the absent-view loop (`home/bphome/app.py`) | `/approvals` absent; the loop skips `/terminal` | `/terminal` absent; the loop skips `/approvals` | neither is absent; the loop skips `/`, `/system`, `TERMINAL_PATH` and `APPROVALS_PATH` | Both pages exist. |
| The page script rule (`test_bphome.py`) and the panel rule | the terminal's three scripts on `/terminal`; `/terminal` skipped | approvals.js on `/` and `/approvals`; `/approvals` skipped | both, as Task 4.5 has them | |
| The template script rule (`test_bphome_look.py`) | 4 tags, in order | theme.js and approvals.js twice, sorted; base.html theme.js only | 6 tags, sorted; base.html theme.js only; none inline | |
| The S7 section of this file | 4.3's text before review 1 | PR 44's text (the review 1 fixes) | PR 44's text, at lane 4's place in the file | PR 44 is the later version of the same section. |
| SECURITY.md | Milestone 4's section | lane 5's subsection | lane 5's under Milestone 3's heading, then Milestone 4's | As Task 4.5. |
| `uri /auth/check` count (`test_four_service_apis_need_the_sign_in`) | the site's question and the terminal's: 2 | the four signed-in routes and the site's: 5 | 6, `len(SIGNED_IN_ROUTES) + 2` | Not a textual conflict: PR 55's count did not know the terminal's route. Still exact. |
| `test_the_terminal_route_s_checks_can_fail` | the terminal's `forward_auth` block is unique in the file | four service routes ask the same block at the same depth | the removed block is anchored on `route @terminal_ws {`, so it is unique again; the route still differs from `TERMINAL` without it | Not a textual conflict. The same mutation, on the same route. |
| `test_gate.py` imports (container) | `healthz_answer` | PR 55's token helpers | both | Each is used. |
| bphome's mounts (`test_home.py`, container) | 3 | 3 (stale: PR 47 added the mount) | 4, `/data/approvals/decisions` read-write added | From compose: the home app writes the decisions. |
| The goldens | | | regenerated with `regen.py --i-reviewed-the-diff` | The diff from lane 4's goldens was exactly bphome's and init's mounts of approval-decisions and the volume. |

Lights are unchanged by the trial base (`home/bphome/lights.py` is lane 4's: 19 on the page,
18 in `/healthz`). bp-claude-seed, `test_claude_seed.py` and `test_workspace_settings.py`
merged without a conflict (their merge base is 6e6aabc, Task 4.3's S7 commit): lane 4's one
change to the program (the light goes amber, not red, when it fails, as `services/workspace/run`
does it) and to the container test (the image read from project-state, S8) are kept beside
PR 44's review 1 fixes and its stack-overflow refusal. The container tests were not run.

## Merge of trial/4.4 into Task 4.5 (lane 4, 2026-11-19)

A local trial, not pushed: `trial/4.4` (Task 4.4 with the trial base, section above) merged into
Task 4.5's head 0d45f86. 15 files conflicted. Two kinds of resolution were needed.

The approvals volumes and lists: Task 4.5 already held the union with lane 5's branch, so each
hunk was 4.5's `approval-requests` additions against nothing (compose.yaml, volume-mounts,
volume-owners, `test_compose_config.py`) or a comment or statement order (`app.py`,
`test_bphome.py`, SECURITY.md, this file). The merged compose.yaml is Task 4.5's byte for
byte, so the goldens are 4.5's and `regen.py` reports both up to date.

The governance pins, the one place the sides' values differed:

| Rule | Lane 4 (Task 4.5) | Lane 1/5 (trial/4.4) | After | Why |
|---|---|---|---|---|
| `components.lock` governance | 0.3.7 (from lane 5's ded9583) | 0.3.8, 45de049 (PR 47's 244fe6e) | 0.3.8: git merged it without a conflict | ded9583 is in both histories, so only lane 1/5's side changed the line. |
| `build/components/claude-seed.json`; workspace `GOVERNANCE_COMMIT`; the catalogue fixture; `test_seed_marketplace.py`, `test_claude_seed_build.py` | 0.3.7: f5f9547, marketplace 74826da, `marketplace-74826da.json` (blob 99090f692017) | 0.3.8: 45de049, marketplace c733d91, `marketplace-c733d91.json` (blob 5b0a32d67e28) | lane 1/5's 0.3.8 values; the 74826da fixture is gone | Derived from the lock above, which is 0.3.8; Task 4.9 (05015e1) pinned exactly these values for lane 4 too (claude-seed.json and the fixture are the same blobs there). |
| bphome's mounts (`test_home.py`, container) | 3 (stale: 4.5 added requests) | 4 (approval-decisions, trial/4.4) | 5: `/data/approvals/decisions` read-write, `/data/approvals/requests` read-only | From compose. |

Counts from the merged compose: 17 top-level volumes, 17 init mounts, 17 rows in volume-mounts
and in volume-owners; bphome `group_add` 7005 and 7400, 5 mounts; workspace `group_add` 7401,
7108 and 7014, 7 mounts; lights unchanged (19, 18 in `/healthz`). Comments that still name
governance 0.3.7 (the approver config block in the workspace Dockerfile, `bp-guard-run`,
`approvals.py`) merged without a conflict and were left as they are. The container tests were
not run.

## Container suite m38-s44 (7538b7d, 2026-11-20): causes and fixes

Lane 1's run of the container suite on Task 4.4's 7538b7d gave 14 failed, 245 passed and 4
errors (`workspace/logs/m38-s44-container.log`); #38's run on 4922955, 4.4's base before,
passed all 244, so each comes from 4.4's own changes. The fixes are on the local trial branch
`trial/4.4` (merged into `trial/4.5` and `trial/4.9`), checked offline only: no container ran
for them.

| Test | Cause | Fix | Loosened? |
|---|---|---|---|
| `test_workspace_egress.py`, 9 tests (TimeoutExpired after 900 s in `up -d`) | Task 4.4 has `workspace` wait for `claude-install: service_completed_successfully`; `compose.egress-fixtures.yaml` scales `claude-install` back to 1 as a paused caller that never completes, so `up -d` waited for it until the limit. The harness's `up_args` puts the verb first (`up -d --no-build --pull never`, the logged argv): not the "--profile read as the verb" fault. | The fixture file overrides `workspace.depends_on` with `!override` to init alone, with a comment; `compose_harness.expected_amber` also counts a terminal that does not wait for `claude-install` to complete as amber by design (no installer run precedes it, as with the scale of 0; only in a model that has both services, so `build/measure.py`'s test model, which has no `claude-install`, expects nothing amber as before), else `wait_healthy` would expect a green terminal in the fixture stack. New offline test `test_the_egress_fixtures_terminal_waits_for_init_only` renders both models. | No. The product's wait is unchanged (the shipped render still has it, and the test pins it), and the terminal's amber is still checked with its exact reason from its own gateway. |
| `test_memory.py::test_memory_stays_red_until_a_killed_setup_has_completed`, `::test_memory_refuses_placeholder` | A whole test stack already answers 503 (the terminal is amber by design, `healthz_answer(18)`), so `wait_for(... == 503)` passed at once, before the home app had collected memory's red light; the next assertion read the stale answer. | Both wait for the exact answer, `healthz_answer(18, ("memory",))`. The first test's loop asserts that exact answer on every read, one clause (review 44-m38, Low 3: `status != 200` could not fail). | No. Stricter: the loop now fails on 200, on the whole stack's answer and on any other light going red. |
| `test_project_band.py::test_home_cannot_read_work` | `c.endswith("/opt/bp/libexec/stack-gateway")` also matched docker-init's line, `/sbin/docker-init -- /opt/bp/libexec/stack-gateway` (`init: true`), so it counted 2. | Exactly one of each whole line: the docker-init line, `/usr/bin/python3 -I /opt/bp/libexec/stack-gateway` and `/usr/bin/python3 -I /opt/bp/libexec/bp-project-state`; and the suffix counts are exactly 2 and 1, so no other spelling of a gateway or exporter passes. | No. Stricter: whole lines, and docker-init is now checked too. |
| `test_workspace_guards.py::test_the_secret_rewrite_runs_and_redacts` ("/bin/sh: bad substitution") | The test put the rewrite in `json.dumps`'s double quotes inside `run_image`'s outer `/bin/sh -c`, so that sh expanded `"${PIPESTATUS[0]}"` before bash saw it. | `shlex.quote`. No product file runs the rewrite: the guard builds it, `bp-guard-run` relays its answer byte for byte, and the managed settings register only `bp-guard-run`; Claude Code's Bash tool runs it (the managed `SHELL=/bin/sh` is not bash or zsh, so its auto-detection searches for zsh, then bash; this file, "The hook shell's variables"). | No. |
| `test_workspace_settings.py`, 4 errors at setup ("chmod: /data/claude: Operation not permitted"); `test_workspace_claude_install.py::test_claude_code_not_in_image_layers` ("a file named claude is in an image layer: ['data/claude']") | `images/workspace/Dockerfile` made `/data/claude` (7400:7400 0700): a fresh volume mounted there took that owner, which root with CAP_CHOWN alone may not chmod, and the layer holds an entry named `claude`. | The image no longer makes `/data/claude` (`/data` root 0755 and `/home/bp` stay). The claude-config volume's owner and mode come from init (volume-owners `claude-config 7400 7400 0700`, init mounts it first); Docker makes the mount point. The build check now fails when `/data/claude` exists, and the "nothing named claude" search has no exception. `test_workspace_image.py` pins that; `test_compose_config.py`'s `test_the_terminal_volumes_are_bp_s_alone_and_both_images_premake_them` is now `..._and_init_premakes_them` and pins that the image makes `/home/bp` and not `/data/claude`. | No. The layer test is unchanged, with no exception for any name `claude`; the build check is stricter. |
| Comments (none failed) | `bp-guard-run` said the guards were at governance v0.3.6 (v0.3.7 on Task 4.5), `home/bphome/approvals.py` (and its unit test's docstring) and, on Task 4.5, the workspace Dockerfile's approver config block said 0.3.7; the pin is 0.3.8 (45de049). | 0.3.8; the three guards and `redact-secrets.py` are unchanged since v0.3.6 and `web_approval.py` since v0.3.7 (`git diff` of the governance tags). | No: comments only. |

What else assumes `/data/claude` in the bare image: nothing that runs without its volume. The
run script, `data/check`, `bp-claude-seed` and `bp-claude-plugins` name it only as
`CLAUDE_CONFIG_DIR` or a path inside it, and compose always mounts claude-config there.
`test_workspace_settings.py` mounts its test volume there (and its prep's chmod is now on a
volume root that root owns); `test_workspace_plugins.py` mounts a tmpfs there;
`test_terminal.py` uses the stack. Unverified until a container run: that Docker makes the
missing mount point in those `--read-only` runs.

Found, not fixed here (governance's, lane 5): the pinned secret-output guard
(45de049, `guards/secret_output_guard.py`, the same since 0.3.4) rewrites a command as
`{ CMD` + newline + `; } 2>&1 | python3 .../redact-secrets.py ; exit "${PIPESTATUS[0]}"`.
bash refuses a line that starts with `;` ("syntax error near unexpected token `;'", bash 3.2
and Homebrew bash 5.3.15, offline; zsh accepts it). So with the quoting fixed,
`test_the_secret_rewrite_runs_and_redacts` is expected to fail next on bash's syntax error,
and in the terminal every command the guard rewrites would fail the same way.

## Governance 0.3.9 (2026-11-20): the secret-output rewrite fix

Lane 5 released the fix for the rewrite found above ("Found, not fixed here"); the pin moves on
the local trial branch `trial/4.9`, checked offline only: no container ran for it. The facts,
checked with `git ls-remote` and read-only `gh api`:

- governance `governance--v0.3.9`: tag object `cb5756c0`, which peels to commit
  `b42d03508eabe97e95cb2c6e65e28172bde59827` (`plugin.json` 0.3.9). Between v0.3.8 (45de049)
  and v0.3.9 only these changed (`gh api .../compare`, one commit ahead): `.claude-plugin/marketplace.json`,
  `.claude-plugin/plugin.json`, `CHANGELOG.md`, `SECURITY.md`, `guards/README.md`,
  `guards/secret_output_guard.py`, `plugin.json`, `pyproject.toml`,
  `scripts/install-second-workstation-core-guards.sh` and the new
  `tests/test_secret_wrapper_shells.py`. The other guards, the redactor, `text_masking.py`,
  `web_approval.py` and the requirements files are unchanged (since v0.3.6, the
  destructive-action and credential-write guards and the requirements; since v0.3.8, the install
  gate).
- marketplace `d733bf9e87a144009bef7507e3f5f103ecd2e5b8`: its catalogue
  `.claude-plugin/marketplace.json` (blob `080c26626038fab76b978218d233818c2f608623`) differs
  from c733d91's only in governance's `ref` and `sha`.
- The new rewrite (`WRAP_TEMPLATE`, line 51 of the guard):
  `'{ %s\n} 2>&1 | python3 %s ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"'`. It supports bash
  and zsh only; the managed `env` already pins `CLAUDE_CODE_SHELL=/bin/bash`.

What the bump changed: `components.lock` (governance tag and commit, the marketplace commit),
`build/components/claude-seed.json`, `GOVERNANCE_COMMIT` in `images/workspace/Dockerfile`, the
catalogue fixture `tests/unit/fixtures/claude-seed/marketplace-d733bf9.json` (byte copy of the
blob above, `git mv` from `marketplace-c733d91.json`), and in `test_seed_marketplace.py` and
`test_claude_seed_build.py` the fixture name, `UPSTREAM_BLOB`, the versions, the tag strings and
the requirements comment. Comments that state the current pin say 0.3.9 where that stays true.
SECURITY.md's entry "A command the secret-output guard rewrites does not run in the terminal" is
kept, reworded as resolved by 0.3.9 with the `CLAUDE_CODE_SHELL=/bin/bash` pin, row G8 its live
check. `test_the_secret_rewrite_runs_and_redacts` keeps its `"\n;"` branch for an older pin;
with 0.3.9 it is skipped and the full check runs (exit 0, the value replaced by `<redacted:`),
which matches the shape (written, not run in a container).
The first offline run failed one test on the old shape:
`tests/unit/test_guard_run.py::test_the_real_guards_decide_through_the_launcher` checked that
the rewrite ends `exit "${PIPESTATUS[0]}"` (0.3.8's). It now checks the whole rewrite equals
0.3.9's, `{ cat .env` + newline + `} 2>&1 | python3 <guards>/redact-secrets.py ; exit
"${PIPESTATUS[0]:-${pipestatus[-2]}}"` (stricter: equality, not a suffix).

The staged guard, run offline (`stage_component.py governance` staged b42d035 into
`.build/components/governance`; `grep -n 'wrapped =' guards/secret_output_guard.py` gives
`220:    wrapped = wrap(cmd)`, and the template has no `"\n;"`):

- The hook input the test builds (`tool_name` Bash, command `cat /tmp/w/.env`) on stdin of
  `/usr/bin/python3 -I .build/components/governance/guards/secret_output_guard.py` (Python
  3.9.6; the redactor is the staged `redact-secrets.py` beside it): exit 0, `updatedInput.command`
  `{ cat /tmp/w/.env` + newline + `} 2>&1 | python3 <staged>/redact-secrets.py ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"`.
- That command, with the path pointed at a temp file holding `BOT=1234567890:` and 35 `A`s,
  run as `/bin/bash -c "$CMD"` (GNU bash 3.2.57, macOS): exit 0, stdout `BOT=<redacted:bot-token>`,
  the value absent, stderr empty. Negative control: the same rewrite of `cat` on a missing file
  exits 1, so the command's own code is kept through the pipe.

## Task 4.3: validation-gate's judge on the relay (2026-11-20)

The gap lane 1 found (plan.md:999, Task 4.3: the seed provides "validation-gate's `config.json`,
with the judge on the user's Ollama and `claude -p` as fallback"; a release blocker for Task 4.6
row 3.1) is closed on `lane4/judge-config`. Spec N15 (a) decided the route: the stack's Ollama
relay, with `workspace` added to its callers, not egress.

### validation-gate's facts (validation-gate--v0.3.12, b2a0d39, staged with `build/stage_component.py`)

All in `completion_claim_gate.py` unless named:

- Settings come from the environment first, then from one JSON config file (`_setting`, :155-158):
  the first that exists of `$VALIDATION_GATE_CONFIG`, `<the gate's directory>/validation-gate.json`
  and `${CLAUDE_CONFIG_DIR:-~/.claude}/validation-gate/config.json` (`_load_config`, :101-146,
  candidates at :107-109). The file is opened with `O_NOFOLLOW` (:112) and ignored when it is not
  a regular file, is group- or world-writable (:123) or is over 64 KiB; booleans become "1"/"0",
  strings and numbers strings, anything else is dropped. `subagent_completion_gate.py:291` holds
  the same copy.
- The judge's URL: `OLLAMA_URL`, default `http://localhost:11434/api/generate` (:193). It is the
  full generate URL, POSTed to as is (:2204); the probe's `/api/tags` is derived from it
  (`_ollama_tags_url`, :1697-1702). The model: `OLLAMA_VERIFIER_MODEL`, default `llama3.2:3b`
  (:200); the subagent gate follows it unless `SUBAGENT_GATE_MODEL` is set
  (`subagent_completion_gate.py:368`). `config.example.json:4-5` shows the generate URL and
  `gemma4:26b`.
- The fallback: `VALIDATION_GATE_JUDGE`, default `auto` (:246): Ollama when it answers (2 s probe,
  :264) and lists the model, else the claude CLI (`VALIDATION_GATE_CLAUDE_CLI_CMD`, default
  `claude`, :251; `claude -p` on the user's own login, metered keys scrubbed, `_claude_cli_argv`
  :1907, `_judge_child_env` :1745), else a metered API only with `VALIDATION_GATE_ALLOW_METERED`
  (:247, off) (`resolve_judge`, :1998-2049).
- Requests go through `judge_urlopen` (:1595-1599): urllib's default handlers, so the
  environment's proxies apply. The hooks are `python3 "${CLAUDE_PLUGIN_ROOT}/completion_claim_gate.py"`
  and `.../subagent_completion_gate.py` with no `env -i` (`hooks/hooks.json:9,20`), so they meet
  the managed `env`, `http_proxy=http://egress:8180` included, and egress answers a plain-HTTP
  request 405 (`egress-proxy`, CONNECT only). Hence the managed `NO_PROXY` below.

Nothing stopped the work: the config can name `http://ollama-relay:8180`.

### The route

- `compose.yaml`: `ollama-relay` joins `agent` (networks `[edge, internal, agent]`) and its
  `BP_GATEWAY_ALLOW` is `bphome,memory,memory-dashboard,workspace`. `workspace` stays on `agent`
  only: joining `internal` would put the terminal beside the stores.
- How the gateway matches a caller (`stack-gateway:928-943`, `Gateway.allowed`): it resolves each name of
  its list with `getaddrinfo` at each connection and lets a peer in only if its address equals
  one of the results (loopback always). egress and front share `agent` with the relay but are not
  on its list, so they get no answer; no container can forge its address (all capabilities
  dropped, `NET_RAW` included).
- No new way out: `agent` is `internal: true`, egress's list stays `bphome,workspace,claude-install`
  (the relay is not on it), and the relay dials only `BP_OLLAMA_URL`, never an address a stack
  name resolves to (`ollama-relay`, `Relay.target`, `STACK_NAMES`, which already names every
  `agent` member). `ollama-relay`'s `ALLOW` constant and its log and light line name workspace.
- The managed `env` gains `NO_PROXY` and `no_proxy`, both exactly `ollama-relay`, so the judge
  (and only requests to `ollama-relay` and its subdomains: urllib, curl and Node read a
  `NO_PROXY` entry as a domain suffix, pinned by the routing test) go direct rather than to egress. Measured offline with the
  staged gate and the seeded config (a loopback stub standing for the relay, `NO_PROXY` set to it,
  `http_proxy` a dead port): `backend ollama, verdict PASS`, the stub saw `GET /api/tags` and
  `POST /api/generate` with model `gemma4:26b`; the control without `NO_PROXY` got `backend null`,
  "Ollama not running at ...", and the stub saw nothing.

### The seed

- `images/workspace/rootfs/opt/bp/claude-seed/validation-gate-config.json` (root 0644, checked by
  the Dockerfile's seed step with `stat` and `read_judge_seed`): `VALIDATION_GATE_JUDGE` `auto`,
  `VALIDATION_GATE_ALLOW_METERED` `false`, `OLLAMA_URL` `http://ollama-relay:8180/api/generate`,
  `OLLAMA_VERIFIER_MODEL` `gemma4:26b` (home/bphome/models.py's row, the one place the model is
  named), `VALIDATION_GATE_CLAUDE_CLI_CMD` `claude`. Superseded the same day: the seed names no
  model and the user picks it (the section "The judge model is the user's choice", below).
- `bp-claude-seed` merges it into `/data/claude/validation-gate/config.json` after
  `settings.json`, in the same run, by the same rules: constant source and target, absent keys
  added and present ones never changed, no link followed (file and directory), temp file and
  rename, the directory lock on `/data/claude` covering both files, stale temps of each file
  removed at the next start. One difference: the directory `validation-gate` is made bp's 0700
  when missing (validation-gate makes the same directory 0700 for its state). The judge's seed
  must be flat (strings, numbers, booleans). Both seeds are read before anything is written; the
  first refusal ends the run; when `settings.json` was written and the judge's file is then
  refused, the one stderr line says so. The stdout line joins both reports with `; `. PR 44's
  fixes are untouched (surrogates, -0, big integers, the lock, TooDeep).

### Tests

- `tests/unit/test_claude_seed.py`: `EXPECTED_JUDGE_SEED` (its model read from models.py), the
  pin of the gate's commit, no secret or metered key, the constants, first start (umask 0277),
  merge and no-overwrite for the new target, deleted keys, links (file and directory), a file in
  place of the directory, the directory's mode checks, a damaged judge seed, -0, rename-only
  writes, a kill before the judge's rename and the resume, stale temps by name, the lock, and the
  Dockerfile step. The existing settings tests run with `judge_source=None`, unchanged.
- `tests/unit/test_compose_config.py`: `judge_route_violations` (rule `judge-route`) and
  `test_the_judge_reaches_the_relay_and_nothing_else_new` (allow list exactly the four names,
  networks exactly edge, internal and agent, egress unchanged, the seed's URL is the relay's
  gateway); `REACH`, `SERVICE_NETWORKS` and `NETWORK_MEMBERS` updated; nine new mutants; the
  `front-leaves-agent` anchor made unique.
- `tests/unit/test_managed_settings.py`: `NO_PROXY`/`no_proxy` pinned, and urllib's own
  `ProxyHandler` sends the judge's URL direct and every other name to egress (control: without
  `NO_PROXY` the relay goes to egress too). `tests/unit/test_ollama_relay.py`: `ALLOW`, the log
  and light lines, the compose environment and networks.
- Goldens: `regen.py --i-reviewed-the-diff`; per file, only `BP_GATEWAY_ALLOW` gains `workspace`
  and `networks` gains `agent` for ollama-relay.
- Container (written, NOT run): `tests/container/test_terminal.py::test_the_judge_reaches_ollama_through_the_relay_and_nothing_new`
  (a stub Ollama on edge, as `test_memory.py`'s roundtrip runs one; the image's validation-gate
  with the seeded config resolves `ollama` and gets PASS; egress and a stranger on agent get no
  answer from the relay; the relay none from egress; the terminal resolves no internal service;
  egress's list is the repository's). `test_workspace_settings.py` checks the judge's seed and
  file; `test_memory.py`'s expected log lines name workspace.
- Mutants, each applied to the product file and the named tests run (all 21 killed): the relay's
  list without workspace or with egress; the relay off agent; workspace on internal; the relay's
  `ALLOW` without workspace; another model in the seed, or in models.py alone; the seed's URL
  through egress; `VALIDATION_GATE_JUDGE` ollama (no fallback); a merge that overwrites; the judge
  directory opened following links, or without its mode check, or left with the umask's mode;
  judge temps never cleaned; the judge file opened without `O_NOFOLLOW`; nested seed values; a
  refusal after the settings write reported as untouched; the judge seed read after the write;
  `NO_PROXY` dropped, or widened to `*`; the Dockerfile's judge check removed.
- Not checked here: Claude Code passing the managed `env` to plugin hooks is the repository's
  existing assumption (S6, `HOOK_ENV`), proved live only at Task 4.6; the container test is not
  run.

### Review round 1 (`review-judge-r1`, PASS, 4 Low), fixed

- Low 1: a bare `OSError` in the judge's step with nothing written yet named `settings.json`
  (main()'s fallback). `run()` now raises `Refused("<judge file>: <strerror>; left as it is")`;
  `test_a_write_error_in_the_judge_directory_names_the_judge_file` (a bp-owned 0500 directory)
  fails on the old code (mutant killed).
- Low 2: `NO_PROXY` covers `ollama-relay` and its subdomains (a domain suffix to urllib, curl
  and Node); the routing test pins `http://x.ollama-relay:8180/` as direct (observed). No new
  route: `agent` is internal.
- Low 3: the relay's "off" light line adds that the terminal's judge falls back to `claude -p`;
  its pin in `test_ollama_relay.py` follows.
- Low 4: SECURITY.md says existing `BP_OLLAMA_URL` users now send the judge's prompts there with
  no new opt-in, that the excerpt can quote session secrets, and that nothing changes for users
  who set nothing. The coordinator's residual: the terminal reaches the same six `ROUTES` as every
  caller, model management is 403; per-caller narrowing is a decision for release two. Container
  test (written, not run): `test_the_relay_refuses_model_management_from_the_terminal`.

## Governance 0.3.10 (2026-11-20): the brace escape fix

Lane 5 released the fix for review 51's finding 5 (the wrap put the command's text between the
braces as shell code, so a command that closes the group ran part of itself outside the
redactor). The pin moves on `lane4/judge-config`, checked offline only: no container ran for it.
The facts, checked with read-only `gh api`:

- governance `governance--v0.3.10`: tag object `11e91ecf1b6cfccab13bb8c2ac8ed77e81cd8e28`, which
  peels to commit `567e79b4b6314d256c43c565f0cc6969c1f1ff0b` (`plugin.json` 0.3.10; main is at
  it). v0.3.9...v0.3.10 is one commit ahead, and these files changed: `.claude-plugin/marketplace.json`,
  `.claude-plugin/plugin.json`, `CHANGELOG.md`, `SECURITY.md`, `guards/secret_output_guard.py`,
  `plugin.json`, `pyproject.toml`, `scripts/install-second-workstation-core-guards.sh`,
  `tests/test_secret_wrapper_shells.py`. The other guards, `guards/README.md`, the redactor, the
  masking module, `web_approval.py` and the requirements files are unchanged. In the guard only the
  rewrite and the deny hint changed; its matching (`RISKY`, `UNSAFE_TO_WRAP`) did not.
- marketplace `a83730dbe06a6cc8e61f8f53a13983e6918b94e6` (main): its catalogue
  `.claude-plugin/marketplace.json` (blob `c7bff640dd7928abaeb865c637c175a6e06adf6c`) differs
  from d733bf9's only in governance's `ref` (governance--v0.3.10) and `sha` (567e79b).
- The staged guard (`stage_component.py governance` staged 567e79b), line 65:
  `WRAP_TEMPLATE = '{ eval %s\n} 2>&1 | %s -I %s ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"'`,
  filled with `shlex.quote` of the command, of `sys.executable` (the guard's own interpreter,
  `/usr/bin/python3` through bp-guard-run) and of the redactor. When `sys.executable` is not an
  absolute path the guard leaves the command alone (it fails open); in the image it is absolute.

What the bump changed, as 4a72331 did for 0.3.9: `components.lock` (governance tag and commit,
the marketplace commit), `build/components/claude-seed.json` (`seed_marketplace.py plan`),
`ARG GOVERNANCE_COMMIT` in `images/workspace/Dockerfile`, the catalogue fixture
`tests/unit/fixtures/claude-seed/marketplace-a83730d.json` (`git mv` from
`marketplace-d733bf9.json`, a byte copy of the blob above), and in `test_seed_marketplace.py` and
`test_claude_seed_build.py` the fixture name, `UPSTREAM_BLOB`, the versions, the tag strings and
the requirements comment. Comments that state the current pin say 0.3.10 where that stays true
(bp-guard-run: secret-output changed in v0.3.9 and v0.3.10). Pin comments that describe 0.3.8's
install gate or approver behaviour stay as they are: that code is unchanged since 0.3.8.

Tests:

- `tests/unit/test_guard_run.py::test_the_real_guards_decide_through_the_launcher`: the rewrite of
  `cat .env` must equal 0.3.10's whole: `{ eval 'cat .env'` + newline + `} 2>&1 | <interpreter> -I
  <guards>/redact-secrets.py ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"`, so 0.3.9's shape fails.
- `tests/container/test_workspace_guards.py::test_the_secret_rewrite_runs_and_redacts` (written,
  not run): besides the plain command, the brace escape (`cat /tmp/w/.env` + newline + `}` +
  newline + `cat /tmp/w/.env` + newline + `{ :`) must leak nothing, its syntax error must come
  through the redactor, and its code (2, bash 5.3, as the guard's own comment says) must reach the
  caller; `cat /tmp/w/.env; exit 7` must exit 7, redacted.

Run offline (the staged guard with `/usr/bin/python3 -I`, Python 3.9.6; each rewrite with
`/bin/bash -c`, GNU bash 3.2.57, macOS; a temp file holding `BOT=1234567890:` and 35 `A`s; the
value never printed):

- plain `cat <file>`: the guard allows with the eval form; bash exit 0, redacted, no leak.
- the brace escape: bash exit 1 (bash 3.2's code for the syntax error inside `eval`), redacted,
  the syntax error in the redacted output, no leak.
- `cat <file>; exit 7`: exit 7, redacted, no leak.
- Control, 0.3.9's template built by hand with the same redactor and the brace escape: exit 0 and
  the value printed, so the escape was real and 0.3.10 closes it.

## The judge model is the user's choice (Marc, 2026-11-20)

Marc's ruling, about 08:25: "Any given user might have different models in Ollama and should be
able to select from what they have, not what I have currently". The product assumes no model,
`gemma4:26b` included; a pre-selection is fine only when it is in that user's list; no alias trick
(for Task 4.6 Marc picks a model from his own list). memory's row in `models.py`
(`nomic-embed-text`, its pull line and its amber light) is unchanged (lane-rules.md:87, RELEASE-ONE
RULINGS (3)).

### What changed

- `home/bphome/models.py`: the validation-gate row left `REQUIRED_MODELS`; memory's row is the
  table. The pull lines and the Ollama light follow the table, so no judge name is ever "missing";
  the light says "the model this release needs" for a table of one (`health.needed`), and
  `lights.NEEDS` is memory alone.
- Setup, step 2 (`setup_totp.html`, `setupform.judge_view`): a "Judge model" select whose options
  are "None: the judge uses claude -p" and then exactly the names of this setup's own Ollama check
  (`answer.models`, kept in the pending entry), in its order. Nothing is pre-selected, unless the
  stored choice is one of them (a reset reopens setup and keeps `judge/`). An Ollama with no model
  gives no select, a hidden empty field and the sentence "Your Ollama has no models, so
  validation-gate's judge uses claude -p on your own Claude login. No judge model is stored."
- The POST (`app.setup_code`): `judge` joins the step's exact field set. It is checked first,
  against the pending entry's list (not any list, not the stub's latest answer): a name not in it
  is a 400 with the fixed "That judge model is not one your Ollama listed. Choose one from the
  list.", which never repeats it, and costs no try at the code. A wrong code shows the user's pick
  again. CSRF, origin and every rule before are unchanged.
- The store (`setupform.write_judge`): `judge/model.json`, bp-judge/1, exactly `schema`, `model`
  and `models` (the list it was checked against), 0640, atomic (Store's temp file and rename), in
  `judge/` 0750 (`Store.directory`, made with that mode, opened without following a link). It is
  written after `ollama.json` and before the admin record, under the setup's finish lock, with
  ollama.json's error handling (a `StoreError` is the 503 "Setup could not be saved"). No choice
  (or no model) removes an earlier file and stores nothing; store.py still has no call that
  deletes (`test_admin_file_has_no_other_writer`), so the removal is setupform's, as admin.py's
  reset is admin.py's.
- `compose.yaml`: workspace mounts `bphome-data` by subpath `judge`, read-only, at
  `/data/setup/judge`; it is its only mount of that volume. bp reads it through group 7108,
  which it already had for the decisions. No `pids_limit` (lane 1's PR).
- `images/init/Dockerfile`: `/mnt/volumes/bphome-data/judge` 7108:7108 0750, made after the table's
  mount points, as `state/firststart` is: Docker refuses a missing subpath, and the terminal does
  not wait for the home app. Not in `volume-owners`/`volume-mounts`: those list volume roots, and
  the tests pin each to the compose volumes and init's mount targets (a row there would also make
  the volume check warn that `judge` is not a volume).
- `bp-claude-seed`: the static seed lost `OLLAMA_VERIFIER_MODEL`; `read_judge_seed` refuses a seed
  that names one (or the record) or lacks `VALIDATION_GATE_JUDGE`. `read_choice` opens
  `/data/setup/judge` with `O_NOFOLLOW | O_DIRECTORY` and `model.json` relative to it with
  `O_NOFOLLOW | O_NONBLOCK`, and refuses either when it is not a directory or a regular file, not
  uid 7108's, or has a group write bit or any bit for others (`& 0o027`, the stack's reader
  rule; review 2); then the file when it is over 1 MiB, not exactly
  bp-judge/1, has a name outside 1 to 200 characters of 0x21-0x7e (bphome's `ollama.py` limits,
  pinned equal), an empty list or one over 500, or a model not in its list. No directory or no file
  is no choice, not a refusal. Two keys follow the choice (`follow`): with one,
  `OLLAMA_VERIFIER_MODEL` the name and `VALIDATION_GATE_JUDGE` the seed's `auto`; without,
  `VALIDATION_GATE_JUDGE` `claude-cli` and no model. Each changes only while it is absent or holds
  the value recorded in `bp-claude-seed:owns`, an object in the same file (one rename changes keys
  and record together; validation-gate drops object values). A value bp set is kept and the record
  forgets it. A refused choice does not stop the run: both files are merged as for no choice, the
  stdout line is printed, then one stderr line `refused: <path> ...; validation-gate's judge uses
  claude -p` (exit 1, the light's amber reason). PR 44's fixes and every earlier rule are
  untouched; the stdout line now says "added a, b, changed c, removed d" (key paths, never values).

### Tests

- `tests/unit/test_bphome_setup.py`: the select is the stub Ollama's list and only it (two lists,
  an HTML-bearing name escaped, no table name added); the stored file, its modes and the write
  order; a name of another browser's check, of no check, or in another case refused, with no try
  used and nothing written; the empty list (sentence, no select, nothing stored); no choice
  removes an earlier file; pre-selection only while listed, and after a wrong code.
- `tests/unit/test_claude_seed.py`: the constants equal bphome's; the home app's own writer's file
  reaches `config.json`; no file or no directory; a seed-owned value follows each new choice and
  no choice; a hand-edited value is kept and forgotten; a record bp changed owns nothing (`True`
  is not `1`); an unknown name; 18 malformed files; the limits accepted; links (file, dangling,
  directory); another owner; a group write bit or any bit for others on the directory and the
  file (0644, 0604, 0755 and 0751 included since review 2), and the file 0640, 0600 or 0400 accepted
  (group read only); a FIFO and a directory as the file; a file too large; a refusal never blocks
  `settings.json` or a later choice; a seed that names a model is a damaged seed. The existing
  judge tests expect `claude-cli` with no choice (`NO_CHOICE`).
- `tests/unit/test_compose_config.py`: `judge_choice_violations` (rule `judge-choice`), the init
  image's directory and its order, the seed's path and uid; `WORKSPACE_MOUNTS` and
  `bphome_data_violations` name the mount; seven mutants (writable, the whole volume, another
  subpath, another path, a second mount, no mount, and the `bphome-data` rule's own).
- `test_bphome_ollama.py`, `test_bphome_health.py`: one row; a table of two still counts.
- Goldens: `regen.py --i-reviewed-the-diff`; in each file only workspace's `volumes` gains the
  `bphome-data` mount (`read_only`, `/data/setup/judge`, subpath `judge`), 9 lines each.
- Container (written, not run; collected): `test_terminal.py::test_a_judge_chosen_on_the_setup_page_reaches_the_terminal_after_a_restart`
  (the real setup POST against compose.ollama-stub.yaml's stub, the files' owners and modes as bp
  sees them, then `config.json` after `docker compose restart workspace`);
  `test_the_judge_reaches_ollama_through_the_relay_and_nothing_new` now picks the stub's model on
  the setup page and restarts the terminal first; `test_workspace_settings.py` expects
  `claude-cli`; `test_workspace_privilege.py`'s 7108 sweep allows `/data/setup/judge`;
  `test_lights.py`'s green sentence; the harness's step 2 sends `judge`.
- Mutants, each applied to the product file and the named tests run, all 30 killed: the seed
  accepting a name not in its list; the file, or the directory, opened following a link; no owner
  check; no write-bit check; the directory not checked; no charset; no length limit; a hand edit
  overwritten; ownership by `==`; no `claude-cli` without a choice; a refusal that stops the run,
  or that is not reported; the static seed naming a model; the select gaining a fixed model;
  pre-selection without the list check; the POST taking any name; the refusal echoing the name;
  the POST checked against every pending list; the file 0600; `judge/` 0700; no removal of an
  earlier file; the choice not stored; stored after the admin record; no sentence for an empty
  list; the stored list cut to the model; validation-gate back in `REQUIRED_MODELS`, or in
  `NEEDS`; init's directory not made, or 0755.

### Not done here

- A `bphome-data` volume made before this change has content, so Docker does not copy init's
  `judge/` into it, and its subpath mount then fails: workspace does not start on such a volume
  until `judge/` exists in it (7108:7108 0750). Fresh installs get it from init. Nothing here
  creates it on an old volume (bphome makes it only when setup stores a choice).
- `bphome-admin ollama-url` rewrites `ollama.json` and leaves the judge's choice as it was; the
  seed checks the choice against the list stored with it, not against the new check.
- The container tests were not run.

### Review round 2 (`review-judge-r2`, FAIL on one MEDIUM), fixed

- MEDIUM: `choice_problem` refused only group and other write bits (`& 0o022`), so a 0644 file or
  a 0755 directory passed. It now refuses a group write bit and every bit for others
  (`& 0o027`), the stack's reader rule (`home/bphome/secretfile.py`) and the seed's own
  `check_directory`; TARGET's and the seeds' rules are unchanged. Accepted: the file 0640, 0600
  or 0400. Refused besides the earlier modes: the file 0644, 0604, 0641, the directory 0755,
  0751, 0754. Mutant: back to `& 0o022` fails the refusal tests.
- Low 2: the setup page checks the address in `ollama.json`; the judge's requests go through the
  relay to `BP_OLLAMA_URL`, a separate setting. The pick takes effect only when the two name the
  same Ollama; otherwise validation-gate's `auto` falls back to `claude -p` (README step 2,
  SECURITY.md).
- Known limitation for release one (SECURITY.md): that fallback, and every other one from the
  chosen model to `claude -p` (`BP_OLLAMA_URL` empty or another Ollama, the model missing, the
  relay off), is silent: the judge spends the user's Claude subscription instead of local compute,
  and neither the setup page nor a light says which judge is in effect. Follow-up, the first after
  #58, before the first publish: the setup page and a light show "Ollama <model>" or "claude -p
  fallback: <reason>", and the seeded validation-gate config records the reason.
- Low 3: the container test requires the seed's whole line for a first pick, `added
  OLLAMA_VERIFIER_MODEL, changed VALIDATION_GATE_JUDGE, bp-claude-seed:owns`.
- Low 4 (SECURITY.md, Milestone 4): a `bphome-data` volume made before 09e8491 lacks `judge/`, so
  the terminal would not start. Closed by judge-dir, an owner one-shot on the init image that
  makes `judge/` when it is missing, on every start, and that workspace waits for (Marc's ruling
  (6), section "judge-dir makes bphome-data's judge/"); init itself is unchanged and read-only.
## Release-one rulings: process limits and the G4 canary (lane 1, 2026-11-20)

The owner's rulings of 2026-11-20 (about 08:25 to 08:40): pids "Limit workspace +
claude-install (Recommended)", with the conductor's correction of the installer's value to 512;
G4 "Canary file (Recommended)". Built on `train/1` (d2c6c2f), where `workspace` is the terminal
(on `main` it was still the exporter). Checked offline only: no container ran for it.

What it adds: `pids_limit: 2048` on `workspace` and `pids_limit: 512` on `claude-install` in
`compose.yaml`, and on no other service; the secrets table row `workspace canary-token`, which
`10-secrets.sh` generates like every secret (43 random base64url characters, init's uid, group
7014, 0440, kept on a later start, made again when missing). The canary is a made-up value: no
service reads or accepts it; Task 4.6 row G4 uses it.

### Rules changed

| Rule | Before | After | Why |
|---|---|---|---|
| `test_workspace_secret_directory_is_its_own_and_empty` | renamed | `..._and_holds_only_the_canary`: the workspace rows of `secrets` are exactly `[["workspace", "canary-token"]]` (they were none); copies and derived secrets still none; `secret-dirs` unchanged | The canary is the directory's one file. The `secret-dirs` row stays, so the directory does not depend on the canary's row. |
| `tests/container/test_workspace_privilege.py::test_workspace_tokens_are_scoped` | the directory empty; no `secrets` row for workspace | the listing is `["canary-token"]`; the one `secrets` row is the canary's | As above. Not run. |
| The goldens | | regenerated with `regen.py --i-reviewed-the-diff`: `pids_limit` 2048 on workspace and 512 on claude-install, in both, each with its key in the key list, and nothing else | Same commit as the compose change. |

### Added

- `pids_limit_violations` (rule `pids`): each service's `pids_limit` is exactly
  `PIDS_LIMITS` (`workspace` 2048, `claude-install` 512, absent everywhere else), and no
  service sets `deploy.resources.limits.pids`. Test
  `test_pids_limits_are_the_terminal_s_and_the_installer_s_only` (the shipped stack, the test
  stack and a release configuration). Six mutants: `workspace-pids-raised`,
  `workspace-pids-removed`, `claude-install-pids-removed`, `claude-install-pids-unlimited`,
  `project-state-gains-pids`, `bphome-gains-deploy-pids`. Each anchor matches once.
- `tests/unit/test_init_scripts.py`: `test_the_canary_is_the_one_shipped_secret_of_the_terminal`
  (the one `secrets` row for workspace, named as a canary, commented as "not a credential" in
  the table and in `10-secrets.sh`; no copy, derived or prefixed row into the directory) and
  `test_the_canary_is_generated_once_kept_and_recreated_if_missing` (under sh and dash, with
  the shipped row: init's uid, the group, 0440, 43 base64url characters, at least 12; never in
  the output; kept byte for byte on a rerun; made again, with a new value, once removed).
- `tests/container/test_pids_limit.py::test_fork_loop_in_the_terminal_stops_at_the_limit`
  (**not run**): first, as bp in workspace, the container's own cgroup v2 directory must
  have a `pids.max`: the directory is `/sys/fs/cgroup` plus the path of the process's `0::`
  line in `/proc/self/cgroup` (`/sys/fs/cgroup` itself in a private cgroup namespace, the
  container's own directory in the host's). The failure names both causes: no cgroup v2
  line, or no `pids.max` where that line points. Then, as bp, a loop forks children that
  exec `sleep` until fork fails: EAGAIN, "Resource temporarily unavailable", `pids.max`
  2048, `pids.current` 2047 or 2048 at the failed fork (the cgroup, not a per-user limit),
  at least 2048 - 64 children. The loop reads both files in that same directory; when it
  cannot find it, it prints `NOPIDS <reason>` instead of its LIMIT line, and the test fails
  at once with it.
  For the 30 s hold at the limit the test observes, in turn, `/healthz` (the healthy test
  stack's answer, `healthz_problem`, within 5 s) and `docker compose ps` (every other
  service up, `stack_problems`, and the terminal's container still running), with a wait of
  at most 1 s for the next line between rounds. For each of the two separately, no part of
  the hold may go unseen for more than 12 s (40% of the hold). The test measures from the
  start of one observation to the end of the next, from the LIMIT line to the end of the
  first, and from the start of the last to the ROOM line. Slower observations fail the
  test, with each observation's duration in the message; the 12 s is never widened to fit
  them.
  The loop then frees 64 slots and the test kills its whole process group from a second
  exec (the loop's exec exits 137). None of its processes is left and `pids.current` is
  back to at most 64. Then the whole stack is healthy again (`wait_healthy`) and no
  container restarted (StartedAt and RestartCount unchanged).
  Bounded: the loop forks for at most 120 s and to at most 2304 children, waits at most
  120 s for the kill and then kills its own children, and each child's sleep ends by
  itself. The host waits for each line with a timeout. It fails at once when the loop's
  output ends, which the reader marks with its own end-of-output value, and fails when no
  ROOM line comes within 60 s of the LIMIT line. In a `finally` it tries one kill exec
  inside the container and kills its client; that exec cannot enter while the container
  is still at its limit, and the loop then ends by itself as above. A test stack scales
  claude-install to 0, so only the terminal's limit is exercised.
- `tests/container/test_workspace_privilege.py::test_bp_sees_the_canary` (**not run**): as
  bp, `/secrets/workspace/canary-token` is a regular file, 7000:7014, 0440, at least 12
  characters; only the length leaves the container.

### What later slices must change

- **Task 10.2** measures claude-install's peak on a clean machine (a real download) and sets
  its `pids_limit` from it; `PIDS_LIMITS` and the two `claude-install-pids-*` mutants follow.
- **Task 4.6 row G4** proves that governance 0.3.11 redacts the canary through Claude Code's
  real dispatch.
- The first container run must run `test_pids_limit.py` and the two changed or added tests of
  `test_workspace_privilege.py`.

### Seen failing before the code

At `150896d` (tests only) against `train/1`'s code, over `test_compose_config.py`,
`test_init_scripts.py` and `test_compose_golden.py`: 10 failed, 613 passed, 1 skipped. The
failures: the renamed canary rule; the pids test, `test_rules_hold_on_compose_yaml[pids]` and
the four mutants anchored on a `pids_limit` line (their anchors were not in `compose.yaml`
yet); the two canary tests of `test_init_scripts.py` (three cases, sh and dash). The other two
mutants, `project-state-gains-pids` and `bphome-gains-deploy-pids`, passed before the code: the
rule already failed on the missing limits. `test_compose_golden.py` passed (compose unchanged).
The container tests were collected (`--collect-only -m container`), not run.

## Governance 0.3.11 (2026-11-20): /secrets redaction

The pin: tag governance--v0.3.11 (tag object 8bb82436ff95, commit 59a9212e92f4) and marketplace
550b0f939c7f (main, PR 8's merge, which pins governance at that ref and sha; its
`.claude-plugin/marketplace.json` is blob 8ff376ec89c9, the fixture `marketplace-550b0f9.json`,
`git hash-object` equal). Checked with `gh api` on 2026-11-20. v0.3.10...v0.3.11 is one commit:
`guards/redact-secrets.py` (+126 -5), `guards/secret_output_guard.py` (+33 -8), the versions
(plugin.json twice, marketplace.json, pyproject.toml), CHANGELOG, SECURITY, the second-workstation
install script, `tests/test_secret_dir.py` (new) and `tests/test_secret_wrapper_shells.py`.

What the staged guard holds (re-staged in wt/judge at 59a9212):

- `WRAP_TEMPLATE` (`secret_output_guard.py:67`) is 0.3.10's text unchanged: `'{ eval %s\n} 2>&1 | %s
  -I %s ; exit "${PIPESTATUS[0]:-${pipestatus[-2]}}"'`; `test_guard_run.py` keeps its equality.
- `SECRETS_MOUNT` (`:79`): `(?i)(?:^|[\s'"=:<>({,@-])/secrets(?=/|[\s'";|&)<>},]|$)`, so `/secrets`
  matches only at the start of a path (not `/work/secrets/x`, not `/secretsdir`).
- `redact-secrets.py:108`: `SECRET_DIRS = ["/secrets"]`; the files under it (bounded: 256 files,
  64 KiB each, 16 levels) are read and their values masked as literals.
- New: without the redactor beside it the guard refuses (`_deny_unredactable`) instead of letting
  the command through; `test_the_real_secret_guard_refuses_without_its_redactor` follows.

Offline under /bin/bash (the Mac's 3.2), a fake 43-character base64url value (never printed):
`/secrets` cannot be made here, so the file is `<tmp>/secrets/workspace/canary-token`, the guard
decides on the literal `cat /secrets/workspace/canary-token` (the path its pattern matches), and
the command it returns is run with that one path replaced; the 0.3.11 redactor copy has
`SECRET_DIRS` set to `<tmp>/secrets`, its only change.
- 0.3.11: rewritten, bash rc 0, the value absent, `<redacted:` present.
- Negative control, 0.3.10's guard and redactor (`gh api` contents at governance--v0.3.10): not
  rewritten, rc 0, the value printed.

Container (written, not run; collected): `test_workspace_guards.py::test_g4_a_canary_under_secrets_comes_back_redacted`
reads init's canary as bp in the stack's workspace (group 7014, 0440, 43 characters), runs the
managed secret-output command on `cat /secrets/workspace/canary-token`, then bash on its rewrite:
allow, rewritten as `{ eval 'cat /secrets/...`, rc 0, the value absent, `<redacted:` present. The
"}" escape and exit-code cases stay in `test_the_secret_rewrite_runs_and_redacts`. SECURITY.md:
G4 should pass at this pin; row G4 is still the live check.

## judge-dir makes bphome-data's judge/ (Marc's ruling 6, 2026-11-20)

The ruling (release-one rulings (6), "Keep owner one-shot (Recommended)", FINAL): a one-shot
service on the init image, user 7108, cap_drop ALL, only `bphome-data` mounted read-write; it
makes `judge/` (0750) when it is missing, refuses links, never touches existing contents;
workspace `depends_on` it `service_completed_successfully` (not on bphome). init stays read-only
and the rule that the terminal waits for no service it reaches is unchanged (judge-dir has no
network). This replaces the earlier plan of init making `judge/` at every start: init is uid 7000
with no capability and mounts every volume but `secrets` read-only, and stays so.

Why: #58 (09e8491) mounts `bphome-data`'s subpath `judge` read-only at `/data/setup/judge` in
workspace. The directory is made only in the init image, and Docker copies a mount point's
content into an empty volume alone, so on a volume made before 09e8491 there is no `judge/`,
the subpath mount is refused and the terminal never starts.

The service (`compose.yaml`, `judge-dir`): the init image, `entrypoint:
["/opt/bp/bin/judge-dir"]`, `user: "7108:7108"`, the hardening anchor (`read_only`, `cap_drop:
[ALL]`, `no-new-privileges`), `restart: "no"`, `network_mode: none`, one mount, `bphome-data` at
`/mnt/volumes/bphome-data` (init's mount point of it, which the init image makes 7108:7108 0700
from volume-owners, so an empty volume gets the same root whichever container meets it first),
read-write; it waits for init. No environment, secret or added group.

The program (`images/init/rootfs/opt/bp/bin/judge-dir`, POSIX sh, init's style; `BP_BPHOME_DATA_DIR`,
`BP_JUDGE_UID`, `BP_JUDGE_GID` exist for the tests, defaults `/mnt/volumes/bphome-data`, 7108,
7108, and compose sets none):

- `judge/` missing: one `mkdir` (no `-p`) under umask 027, as 7108 itself, then the check below
  and exactly `drwxr-x---`. Kill safety: a kill before the `mkdir` leaves nothing; a kill after
  it leaves a correct 7108:7108 0750 directory, because the one call gives the owner, the group
  and the mode (no chown, no chmod step); the next start accepts it. A `mkdir` that fails
  because `judge/` appeared meanwhile (the home app makes it too, when setup stores a choice)
  leads to the check of an existing directory.
- `judge/` present: accepted only as a real directory (never a link, never followed), owned
  7108:7108, with no ACL mark and no group-write or other bit (0o027 clear: bp-claude-seed's own
  rule, so 0750, 0740, 0710 and the 0700 a home app killed between its `mkdir` and its `fchmod`
  leaves are accepted). The ACL mark is seen only where `ls` prints it: BusyBox's `ls` in the
  init image does not, so there an ACL granting a write is refused through its mask in the
  group bits, and a named user's read grant is not seen (review judgedir, Low 1). The same rule
  holds for the directory judge-dir has just made (review judgedir, Low 2). Anything else: one
  line on stderr and exit 5, and compose does not
  start the terminal. It never chmods, chowns or opens `judge/`, and never reads its contents.
- Owner and mode are read with `ls -lnd` (the same in GNU, BusyBox and BSD; init's healthcheck
  reads modes that way), not `stat -c`, which BSD lacks.
- Nothing else in `bphome-data` is written: not the root, no marker, no log.

Tests:

- `tests/unit/test_judge_dir.py`, under /bin/sh and /bin/dash against a temporary root (0755,
  so a chmod to the volume's 0700 shows): missing (made 0750, empty, the root's entries and mode
  exactly as before); run again (a no-op); present and correct with a `model.json` and old
  mtimes (everything under the root byte-, mode- and mtime-equal after two runs); a link to a
  directory that passes every other check (refused, link and target unchanged); a dangling link;
  a file; eight refused modes (0770, 0752, 0755, 0751, 0754, 0757, 01750, 0777) and five accepted
  ones (0750, 0700, 0740, 0710, 02750); another owner and another group (the test user is not
  root, so it asks for an owner or group the directory lacks: the same comparison; a real chown
  case runs only as root); an ACL mark (an `ls` shim adds the `+`); `judge/` made between the
  check and the `mkdir` (a `mkdir` shim plays the home app: accepted, left 0700); a missing or
  linked root; a root it cannot write; usage errors; no `mkdir -p`, chmod, chown, touch, rm, mv,
  ln or stat in the code.
- Script mutants, each applied to a copy and shown failing its scenario under both shells (the
  real program passes the same scenario first): `mkdir -p` (the raced 0700 directory is refused
  as "made but not 0750"); a chmod of the root, with `judge/` missing and with it present (the
  root's mode changed); a marker file in the root (an extra entry); following a link (no link
  check and `ls` through `judge/`: the link is accepted).
- `tests/unit/test_compose_config.py`: `judge_dir_violations` (rule `judge-dir`): the user, cap_drop
  ALL, no-new-privileges, `read_only`, network none and no networks, the init image without a
  build key, the entrypoint, `restart: "no"`, exactly one mount (`bphome-data`, read-write, at
  init's mount point), no other key, `depends_on` init alone, workspace waiting for it with
  `service_completed_successfully`, `bphome` and `judge-dir` the only read-write mounts of
  `bphome-data`, and init's every mount but `secrets` read-only. Twelve mutants, all killed: a
  second writable mount; a second `bphome-data` mount; a network instead of `none`; init's
  `bphome-data` mount writable; workspace's condition `service_started` (by this rule and by the
  workspace rule); the dependency gone; root; a capability; a writable root; no-new-privileges
  dropped; an environment variable. The existing invariants were widened by judge-dir alone:
  `SERVICES`, `ONE_SHOT`, `DEPENDS` and `WORKSPACE_DEPENDS`, the init image's containers, the
  uid 7108 shared by `bphome` and `judge-dir`, the two writers of `bphome-data` (both its owner),
  `bphome_data_violations`' table, and network none in the network test. Elsewhere, the same
  way: judge-dir joins the three lists of compose services an address may not name
  (`home/bphome/ollama.py`, the `egress-proxy` and `ollama-relay` programs, each pinned
  equal to compose's services), the goldens' service set, the lights' one-shot exemptions
  (`tests/unit/test_bphome.py`: its outcome shows on the terminal's light, since the terminal
  waits for it), the third read of `BP_INIT_IMAGE` (`tests/build/test_check_images_lock.py`)
  and the resolver table (`judge-dir` reads no credential).
- `tests/container/test_judge_dir_older_volume.py` (written, NOT run; collected: 2 tests): `up init` makes
  `bphome-data`, the harness's seed container removes `judge/` and leaves a file of the home
  app's (an older volume); then `up`: judge-dir exits 0 with "made", `judge/` is 7108:7108 750
  and empty, the file is intact, the stack comes up, and as bp the terminal's `/data/setup/judge`
  is a 7108:7108 0750 directory it lists and cannot write; a second run says "in place". And a
  link at `judge/`: `up` fails, judge-dir exits 5, the terminal does not run, the link is left.
- Goldens: `regen.py --i-reviewed-the-diff`: `compose-commands.json` +49 lines and
  `compose-commands.test.json` +51 (the `judge-dir` service, the test file's with `pull_policy:
  never`, and workspace's `depends_on` gaining `judge-dir`); nothing else changed.

## Governance 0.3.12 (2026-11-20): the gate log's request field

The pin: tag governance--v0.3.12 (tag object 98fadd430e8e, commit a98e7c2af243; governance's main
is at it) and marketplace 140d6b892ee8 (main, PR 9's merge, which pins governance at that ref and
sha, `.claude-plugin/marketplace.json:45-46`; that file is blob cea1aa673ae7, the fixture
`marketplace-140d6b8.json`, `git hash-object` equal, and differs from 550b0f9's only in those two
lines). Checked with `git ls-remote` and `gh api` on 2026-11-20. v0.3.11...v0.3.12 is one commit
(a98e7c2, governance PR 26): `guards/install_gate_guard.py` (+13 -6), `guards/redact-secrets.py`
(+15 -7), `guards/README.md`, the versions (plugin.json twice, marketplace.json, pyproject.toml),
CHANGELOG, SECURITY, the second-workstation install script and three test files.
`requirements.in` and `requirements.txt` are unchanged, so `governance.requirements.txt` is too.

What the staged guards hold (staged in wt/gov0312 at a98e7c2, with 0.3.11 staged beside it at
59a9212 and the trees diffed):

- `secret_output_guard.py` and `web_approval.py` are byte for byte 0.3.11's: `WRAP_TEMPLATE` is
  still at `:67`, `SECRETS_MOUNT` at `:79`; `test_guard_run.py` keeps its equality.
- `install_gate_guard.py`: `log_event(pol, event, package, reason, request=None)` adds a field
  `request`, the id's first 8 characters, when it is given, and `ask_approver` gives it on its
  four approver events (`approval-requested`, `approval-pending`, `approved`, `approver-denied`).
  The other events (`refused`, `registry-miss`, `allowed`) have none. The reason is still cut at
  300 characters (`safe_reason`). No deny text changed.
- `redact-secrets.py`: the output is written as UTF-8 bytes whatever the locale (under
  ISO-8859-1, 0.3.11 withheld the whole output when it held a character that encoding lacks);
  `SECRET_DIRS` moves to `:110`; `MIN_LITERAL` is still 12.

The gate's log, measured offline against the staged guard: its file loaded with importlib, its
`main()` run on the hook input Claude Code sends (`fx.hook_input`), with the registry (`_fetch`:
404 for bpfix-missing, 40-day-old dates for the locked and allowed packages, one day for
bpfix-fresh, no date for bpfix-undated), the policy (`load_policy`: a Policy with the fixture's
lock and allow-list and `.log` set to a temporary file) and the approver's decision
(`read_decision`, `decisions_dir_problem`) stubbed; the request files are the real
`web_approval.write_request`'s, in a temporary directory. The pip line for bpfix-missing has the
keys `at, ecosystem, event, name, reason, request, version`, `request` equal to the deny's id.
npm's line has `at, event, reason, request`: its reason is 300 characters and no longer holds
the id, and `request` is the deny's id. So lane 5's follow-up "a long logged reason loses its
request id" is closed by 0.3.12.

The tests, matched to 0.3.12 (keys sorted, nothing loosened):

| Test or helper | Before | Now |
|---|---|---|
| `fx.parse_gate_log` | keys sorted, a UTC `at`, an `event` | also: an approver event has `request`, 8 lower-case hex characters; no other event has one |
| `fx.approval_requested` (new) | | the registry-miss line as the approver's request: event `approval-requested`, reason `<miss reason> (request <id>)`, `request` the id |
| `test_install_of_missing_package_refused_and_logged` | pip line: miss + event + reason; npm keys `at, event, reason` | pip line `== fx.approval_requested(miss, pip_rid)`; npm keys `at, event, reason, request`, `request == npm_rid`, and the reason still `f"{denied} (request {npm_rid})"[:300]` |
| `test_install_of_day_old_package_refused` | the line's reason ends with `(request <rid>)` | and `request == rid` |
| `test_dispatch_refuses_unverified_install` | an `approval-requested` or `registry-miss` line whose reason starts with the miss | an `approval-requested` line's reason starts with `<miss> (request <its request>)`; `registry-miss` unchanged (no approver, no field) |
| `test_install_gate_destination_is_constant` | two lines whose reason starts with `<miss> (request ` | the two lines equal `fx.approval_requested(miss, rid)` for the two denies' ids, in order |
| `test_a_refusal_waits_..._passes_the_identical_command` | an `approved` line naming `(request <rid>)` | and `request == rid` |
| `test_install_of_locked_package_passes`, `..._allow_listed_...`, `test_unverifiable_install_installs_nothing` | | unchanged: they read the deny text only, which 0.3.12 did not change (measured: the same texts from 0.3.11 and 0.3.12, ids aside) |

Unit: `test_install_gate_fixtures.py` adds the measured line as `APPROVAL_LINE_0312` (it parses and
equals `fx.approval_requested`, and not with another id) and six lines `parse_gate_log` must
refuse: an approver event without `request` (twice), a `request` on `registry-miss`, an
upper-case, a 7-character and a numeric `request`. Before this change `parse_gate_log` accepted
all six.

Mutants, offline against the real lines (`_handoff/.../workspace/logs/gate_log_proof.py`, its
output `gov0312-gate-log-proof.txt`): for each of the five tests that read the log, the new
expectations hold on 0.3.12's lines, and fail on three mutants: a wrong request id (the field
plus one), no `request` field, and 0.3.11's real lines from the same steps (the id only as the
reason's suffix). Run again with `parse_gate_log`'s new check taken out, all fifteen still fail,
so each test's own assertion catches them. With no usable approver the miss is `registry-miss`
with no field, and the dispatch test's expectation holds. The container tests were collected
(`--collect-only -m container`), not run.

## The recheck mod: a call that a personal hook changed (gap G7, 1.0.8, 2026-12-24)

The owner's ruling: people's own hooks and plugins keep working, so `allowManagedHooksOnly` stays
unset, and the guards judge the final input as well. `/opt/bp/claude-policy` holds a small
marketplace with one plugin, `recheck`, which is a Claude Code mod. SECURITY.md (row G7) has what it
does and what it does not cover.

### Rules

- `register.js` keeps its `GUARDS` equal to the managed `PreToolUse` registrations, in order. A new
  guard goes into both; `build/managed_guards.py verify` fails the image build otherwise. It also
  checks the folder's exact files, owner and modes, the mod's time limit and the four managed keys.
- `prependPlugins` replaces Claude Code's own list, so `sec-default@builtin` stays named in it.
- Any failure in the mod refuses the call. A test that makes it pass one is a bug.
- An unchanged call is not judged twice. Web and tool server calls (`WebFetch`, `WebSearch`,
  `mcp__*`) are the exception: a `tool.call` hook would change how Claude Code runs them, so the
  mod does not know their first input and runs the one guard that matches them again.
- Managed hooks run before `tool.call` and before people's own hooks (measured on 2.1.317 with a
  masking managed hook: `tool.call`, the personal hook and `tool.check` all got the masked command).
  So the input the mod notes already has the secret-output guard's mask. The guards cannot judge
  the mask: one would mask it again, and the install gate refuses the `eval` in it. They read only
  `command` of a Bash call, so a Bash call whose command is still the noted one is not judged
  again. `build/managed_guards.py` (`BASH_READS`) fails the image build when one of those guards
  uses its input in another way: change the mod first, then the list.
- The governance plugin runs the same secret-output guard as one of the people's hooks, so it gets
  the masked command. It masks a command of several parts once more, and the install gate would
  refuse the mask inside the mask. The mod therefore takes exactly one other command as unchanged:
  the noted one inside the plugin's own mask, to the letter, with the image's redactor, which only
  root can change. When the guard's `WRAP_TEMPLATE` changes, change `maskedAgain` with it:
  `test_the_plugins_second_mask_does_not_refuse_the_call` fails otherwise.
- A name in the list of hooks is the program or the script it runs, never an argument, and holds
  only letters, digits and `. _ -`.
- Seen on Claude Code 2.1.317 and to be checked again when the pin moves: the order of the events,
  and that `tool.check` refuses a mod's change to its input.

### Tests

| Where | What | Runs |
|---|---|---|
| `tests/unit/test_personal_hooks.py` | the pinned Claude Code, a fake API, stand-in guards: Bash, Write, Edit, Monitor, tool server and subagent calls; a missing, crashing and slow guard; masking; an unchanged call judged once | with `BP_TEST_CLAUDE`; CI has no copy of the program, so it prints them as skipped with the reason (`-rs`) |
| `tests/unit/test_recheck_module.py` | the module run by node with a stand-in for Claude Code: every answer a guard can give, the guards and command lines per tool, masking, a failing check, a PermissionRequest hook's change; the list of hooks | offline (the first part needs node) |
| `tests/unit/test_managed_guards_build.py` | what the image build refuses | offline |
| `tests/container/test_recheck_mod.py` | loading as the organisation's, the real guards, a PermissionRequest hook's change, masking beside a personal hook, user settings, `--safe-mode`, `--bare`, the folder's permissions | with the images; all passed on 2026-12-24 (arm64, images built from the change) |

Run the container tests with the workspace images built from the same commit:
`python3 -m pytest -q -m container tests/container/test_recheck_mod.py -p no:cacheprovider`. They
download the pinned Claude Code through the stack's egress and need no sign-in.

### Time per call

Measured on a busy Mac with stand-in guards, four or five calls each, from the model's answer to the
next request (median): an unchanged Bash call 350 ms without the mod and 392 ms with it; a changed one
459 ms and 720 ms (with four extra guard runs; it is three now); a tool server call 486 ms and 469 ms, so its one extra guard run is within the
noise. The real guards took 51 to 143 ms each on that Mac.

In the container (arm64, the real guards, two rounds of 15 calls, median of each round):

| Bash call | without the mod | with it |
|---|---|---|
| no personal hook | 78 and 77 ms | 79 and 81 ms |
| a personal hook that changes nothing | 88 and 89 ms | 90 and 89 ms |
| a personal hook that changes the command | 91 and 87 ms | 157 and 146 ms |

## bpc in the workspace image (1.0.8, 2026-12-25)

### Rules changed

- `test_the_final_stage_takes_only_the_finished_trees_and_checks_them` expects a third tree from the
  builder stage, `/opt/bp/compliance`. The check for left build tools there uses exact names, in
  `build/components/compliance.sh`: cffi has a module of its own called `setuptools_ext.py`.
- The terminal's start has a fourth start program, `bp-bpc-link` (`STATE/bpc`). It runs without Claude
  Code too, and its failure is amber like the others'.
- `bpc-hook` stays quiet when the launcher's `active` link points at the image's own `bpc`: that is
  not an install of the user's. It passes events on when the user connected `bpc` to a server.

### Added

- `tests/build/test_compliance_build.py`: the client's lock file is the server's without the server's
  packages; a source the plugin does not pin is refused.
- `tests/unit/test_bpc_hook.py`: the plugin's own launcher runs the image's `bpc`.
- `tests/container/test_workspace_guards.py`: the same in the image.
