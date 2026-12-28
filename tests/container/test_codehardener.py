"""F2: Code Hardener beside the stack, connected automatically (owner ruling 2026-11-30, "Own
stack, auto-joined"); checks I1 (its light is green) and I6 (a scan from the terminal, findings
on the BPS Code Hardener page) of the minimum install bar.

A real stack, then codehardener/codehardener-setup.sh exactly as docs/install.md step 4 runs it,
in a folder holding images.lock (naming this run's init image) and codehardener.bps.yaml:
it downloads Code Hardener 0.2.2's source release from GitHub (checked against its sha256),
pulls the published images, starts Code Hardener as compose project <stack>-codehardener,
applies the migrations and pairs. Then, from the terminal as bp: a session's login shell has
CODEHARDENER_API_KEY; with it, the terminal reaches http://codehardener:4000 directly (no
proxy), creates a project for /work/sample with consent "denied", scans it to completion and
reads findings; the same key cannot make keys. The home app's Code Hardener light turns green
and its page shows Code Hardener's numbers. A second run of the setup script keeps both keys.
Code Hardener's project (only the one this test made) is removed with its volumes at the end.

live: it downloads the source release and needs the published images (the scanner is ~12 GB).
"""

from __future__ import annotations

import json
import re
import subprocess
import time

import pytest

import compose_harness
from compose_harness import REPO_ROOT

pytestmark = [pytest.mark.container, pytest.mark.live]

BP = "7400"
SETUP = REPO_ROOT / "codehardener" / "codehardener-setup.sh"
OVERRIDE = REPO_ROOT / "codehardener" / "codehardener.bps.yaml"
LIGHT = "codehardener"   # compose_harness.CODEHARDENER_LIGHT, the light's name on the page

# As bp in the terminal: what a conductor run does, with the shell's own environment.
SCAN = r"""
set -eu
[ -n "${CODEHARDENER_API_KEY:-}" ] || { echo "no CODEHARDENER_API_KEY in the session"; exit 3; }
api() { curl -sS --noproxy codehardener -H "Authorization: ApiKey $CODEHARDENER_API_KEY" \
  -H 'Content-Type: application/json' "$@"; }
U=http://codehardener:4000
P=$(api -X POST "$U/api/v1/projects" \
  -d '{"name": "f2-sample", "repositoryUrl": "file:///host-code/sample", "consent": "denied"}')
PID=$(printf %s "$P" | jq -r '.data.id')
S=$(api -X POST "$U/api/v1/scans" -d "{\"projectId\": \"$PID\", \"profile\": \"comprehensive\"}")
SID=$(printf %s "$S" | jq -r '.data.id')
i=0
while [ $i -lt 120 ]; do
  D=$(api "$U/api/v1/scans/$SID")
  ST=$(printf %s "$D" | jq -r '.data.status')
  case "$ST" in completed|failed|cancelled) break;; esac
  i=$((i+1)); sleep 5
done
N=$(api "$U/api/v1/scans/$SID/findings?limit=100" \
  | jq '.data | if type == "array" then length else (.findings | length) end')
K=$(api -o /dev/null -w '%{http_code}' -X POST "$U/api/v1/api-keys" \
  -d '{"name": "escalate", "permissions": ["projects:read"]}')
# The scan record goes along (cut short) so that a failed scan says why.
jq -nc --arg st "$ST" --argjson n "$N" --arg k "$K" --arg d "$(printf %s "$D" | cut -c1-1500)" \
  '{status: $st, findings: $n, keys: $k, scan: $d}'
"""

# In the home app's container, as its own user: its own check of the summary, so a failure says
# which part of Code Hardener's answer it refused (the error and its line, and the answer's
# first part). The key is read there through the app's own reader and is never printed.
CHECK = r"""
import asyncio, json, sys, traceback
sys.path.insert(0, "/opt/bp/bphome/app")
from bphome import codehardener as ch, probes
from bphome.secrets import SecretStore
store = SecretStore()
status, body = asyncio.run(probes.http_get(ch.HOST, ch.PORT, ch.SUMMARY_PATH,
    (("Authorization", "ApiKey " + store.read(ch.KEY_FILE)),), limit=ch.SUMMARY_LIMIT))
print("HTTP", status, "bytes", len(body))
try:
    ch.normalize(json.loads(body), store.values())
    print("normalize: ok")
except Exception:
    print("".join(traceback.format_exc().splitlines(True)[-4:]))
doc = json.loads(body)
print(json.dumps({k: doc.get("data", {}).get(k) for k in ("qualityScore", "qualityScoreLevel",
      "projectCount", "scansThisMonth", "openFindings", "recentScans")})[:2500])
"""

SAMPLE = r"""
set -e
mkdir -p /work/sample && cd /work/sample
printf 'import subprocess, sys\n\ndef run(cmd):\n    return subprocess.call(cmd, shell=True)\n' > app.py
git init -q -b main && git add app.py
git -c user.email=t@t.invalid -c user.name=t commit -qm init
"""


def home_check(stack) -> str:
    proc = stack.exec("bphome", ["/opt/bp/bphome/venv/bin/python", "-I", "-c", CHECK], timeout_s=60)
    return (proc.stdout + proc.stderr)[-4000:]


@pytest.fixture
def paired(stack_factory, tmp_path):
    stack = stack_factory()
    stack.wait_healthy(setup=False)
    stack.complete_setup()
    stack.login()   # the home app's pages answer a session only (a redirect to /login otherwise)
    folder = tmp_path / "install"
    folder.mkdir()
    (folder / "images.lock").write_text(f"BP_INIT_IMAGE={stack.env['BP_INIT_IMAGE']}\n")
    # Code Hardener's own network would take a range from Docker's default pools, which a machine
    # with many networks has none left of. It gets the last one of this stack's block instead.
    override = OVERRIDE.read_text()
    assert override.endswith("  codehardener:\n    internal: true\n"), override[-200:]
    addressing = compose_harness._ADDRESSING[stack.project]
    subnet = list(addressing.block.subnets(new_prefix=compose_harness.NETWORK_PREFIX))[-1]
    assert subnet not in addressing.subnets.values(), addressing.subnets
    (folder / "codehardener.bps.yaml").write_text(
        f"{override}    ipam:\n      config:\n        - subnet: {subnet}\n")
    ch_project = f"{stack.project}-codehardener"

    def setup() -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(SETUP)], cwd=folder, capture_output=True, text=True,
                              timeout=3600, env={**stack.env, "BP_PROJECT": stack.project})

    def logs(service: str) -> str:
        proc = subprocess.run(["docker", "logs", "--tail", "60", f"{ch_project}-{service}-1"],
                              capture_output=True, text=True, timeout=120)
        return proc.stdout[-4000:] + proc.stderr[-500:]

    stack.ch_setup = setup
    stack.ch_logs = logs
    try:
        yield stack
    finally:
        ch_dir = folder / "codehardener-0.2.2"
        if ch_dir.is_dir():
            subprocess.run(["docker", "compose", "-p", ch_project, "down", "-v",
                            "--remove-orphans"], cwd=ch_dir, capture_output=True, timeout=600)


def test_setup_connects_code_hardener_and_the_conductor_scans_through_it(paired):
    stack = paired
    first = stack.ch_setup()
    out = first.stdout + first.stderr
    assert first.returncode == 0, out[-3000:]
    assert "codehardener-pair: made workspace/codehardener-api-key" in out, out[-3000:]
    assert "codehardener-pair: made bphome/codehardener-read-key" in out
    assert "codehardener-setup: done" in out

    # The terminal: a session's login shell has the key; the scan runs through it.
    proc = stack.exec("workspace", ["sh", "-c", SAMPLE], user=BP)
    assert proc.returncode == 0, proc.stderr[-1000:]
    proc = stack.exec("workspace", ["/opt/bp/libexec/bp-login-shell"], user=BP,
                      stdin=SCAN, timeout_s=900)
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    if not (result["status"] == "completed" and result["findings"] > 0):
        pytest.fail(f"the scan did not complete with findings: {json.dumps(result)}\n"
                    f"--- scanner\n{stack.ch_logs('scanner')}\n"
                    f"--- backend\n{stack.ch_logs('backend')}", pytrace=False)
    assert result["keys"] == "403", result

    # The BPS Code Hardener page and its light.
    from test_home import parse_lights   # the suite's own reader of the System view
    deadline = time.monotonic() + 120
    while True:
        status, page = stack.http("/codehardener")
        if status == 200 and "Not installed" not in page and "f2-sample" in page:
            break
        if time.monotonic() > deadline:
            main = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page.partition("<main")[2]))
            light = parse_lights(stack.http("/system")[1]).get(LIGHT)
            pytest.fail(f"the Code Hardener page did not show f2-sample: HTTP {status}\n"
                        f"page: {main[:3000]}\nlight: {light}\n"
                        f"--- the home app's check\n{home_check(stack)}", pytrace=False)
        time.sleep(5)
    status, system = stack.http("/system")
    assert status == 200
    light = parse_lights(system)[LIGHT]
    assert light["state"] == "green", light

    # The backup saves the two keys: init's user owns them, though the pairing runs as root.
    saved = stack.tool("backup")
    assert saved.returncode == 0, saved.stderr.decode()[-3000:]
    assert "bp backup: saved: init (secrets)" in saved.stderr.decode()

    # Again: both keys kept.
    second = stack.ch_setup()
    assert second.returncode == 0, (second.stdout + second.stderr)[-3000:]
    assert second.stdout.count("(it still works)") == 2, second.stdout[-2000:]
