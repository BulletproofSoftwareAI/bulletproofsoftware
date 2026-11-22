"""The shell scripts under BusyBox sh, as they run in a Wolfi or Alpine base.

BP_BUSYBOX_IMAGE names a locally available image whose /bin/sh is BusyBox and
which has /usr/bin/python3 (lib/secret reads every secret through secretfile.py,
step A review 4; every role image has both, redis:7-alpine has no Python), by
default the init image of this checkout (dev.env). The container never pulls and
has no network. The scripts are mounted read-only and run as a non-root user with
an extra group, like -init.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid

import pytest

from compose_harness import REPO_ROOT, dev_images

pytestmark = pytest.mark.container

SERVICE_GID = 2000
HOME_GID = 2001
FOREIGN_GID = 3000
SCENARIO = f"""
set -u
S=/opt/bp/lib/secret
V=/opt/bp/lib/firststart/00-volume-check.sh
export BP_SECRETS_DIR=/t/secrets BP_SECRET_GROUPS=/t/groups
export BP_PLACEHOLDERS=/opt/bp/etc/placeholders.txt
mkdir /t/secrets
printf 'memory {SERVICE_GID}\\nhome {HOME_GID}\\nforeign {FOREIGN_GID}\\n' > /t/groups
r() {{
  label=$1
  shift
  "$@" > /t/out 2> /t/err
  rc=$?
  printf '%s\\t%s\\t%s\\t%s\\n' "$label" "$rc" "$(tr '\\n' '|' < /t/out)" "$(tr '\\n' '|' < /t/err)"
}}
r shell readlink -f /bin/sh
r python test -x /usr/bin/python3
r gen1 sh $S --generate memory k
r gen2 sh $S --generate memory k
r read sh $S memory k
r filestat stat -c '%a %g' /t/secrets/memory/k
r dirstat stat -c '%a %g' /t/secrets/memory
printf 'changeme-governance-key\\n' > /t/secrets/memory/p
chmod 0640 /t/secrets/memory/p
r placeholder sh $S memory p
r copy1 sh $S --copy memory k home
r copy2 sh $S --copy memory k home
r copystat stat -c '%a %g' /t/secrets/home/memory-k
r copydirstat stat -c '%a %g' /t/secrets/home
r copysame cmp /t/secrets/memory/k /t/secrets/home/memory-k
r copyph sh $S --copy memory p home
sh $S --generate memory x 2>/dev/null
ln -s /t/secrets/memory/k /t/secrets/home/memory-x
r copylink sh $S --copy memory x home
r copyself sh $S --copy memory k memory
r putok sh -c 'printf EXAMPLE.tok-en_1 | sh /opt/bp/lib/secret --put home tok'
r putstat stat -c '%a %g' /t/secrets/home/tok
r putread sh $S home tok
r putbad sh -c 'printf "tok\\303\\251n" | sh /opt/bp/lib/secret --put home bad'
r putph sh -c 'printf changeme | sh /opt/bp/lib/secret --put home ph'
r absent sh $S memory nope
sh $S --generate memory m 2>/dev/null
chmod 0444 /t/secrets/memory/m
r mode444 sh $S memory m
chmod 0660 /t/secrets/memory/m
r mode660 sh $S memory m
chmod 0640 /t/secrets/memory/m
r mode640 sh $S memory m
r traversal sh $S ../etc passwd
r foreign sh $S --generate foreign k
r nogroups env BP_SECRET_GROUPS=/t/none sh $S --generate memory z
r arch_ok env TARGETARCH=arm64 sh /build/check_arch.sh
r arch_bad env TARGETARCH=riscv64 sh /build/check_arch.sh
r arch_unset env -u TARGETARCH sh /build/check_arch.sh
r volumes sh $V /vol /bind /t /nothing
r nolist env BP_VOLUME_MOUNTS=/t/no-such-list sh $V
r deflist sh $V
"""


def test_scripts_under_busybox_sh(tmp_path):
    image = os.environ.get("BP_BUSYBOX_IMAGE") or dev_images()["BP_INIT_IMAGE"]
    if shutil.which("docker") is None:
        pytest.fail("docker is not on PATH")
    run_id = uuid.uuid4().hex[:12]
    label = f"bp-test-busybox={run_id}"
    bind = tmp_path / "bind"
    bind.mkdir()
    cmd = [
        "docker", "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "1000:1000", "--group-add", str(SERVICE_GID), "--group-add", str(HOME_GID),
        "--label", label, "--tmpfs", "/t:mode=1777",
        "--mount", f"type=volume,dst=/vol,volume-label={label}",
        "-v", f"{bind}:/bind",
        "-v", f"{REPO_ROOT / 'images' / 'init' / 'rootfs' / 'opt' / 'bp'}:/opt/bp:ro",
        "-v", f"{REPO_ROOT / 'build'}:/build:ro",
        "--entrypoint", "/bin/sh", image, "-c", SCENARIO,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    finally:
        left = []
        for kind in ("ps -a", "volume ls"):
            out = subprocess.run(["docker", *kind.split(), "-q", "--filter", f"label={label}"],
                                 capture_output=True, text=True, timeout=60)
            left += out.stdout.split()
        assert left == [], f"left behind: {left}"
    assert proc.returncode == 0, proc.stderr

    res = {}
    for line in proc.stdout.splitlines():
        name, rc, out, err = line.split("\t")
        res[name] = (int(rc), out, err)

    # Alpine has /bin/busybox, Wolfi (the init image) /usr/bin/busybox.
    assert res["shell"][1] in ("/bin/busybox|", "/usr/bin/busybox|"), "/bin/sh is not BusyBox"
    assert res["python"][0] == 0, f"{image} has no /usr/bin/python3, which lib/secret reads with"
    assert res["gen1"] == (0, "", "secret: generated memory/k|")
    assert res["gen2"] == (0, "", "secret: kept memory/k|")
    rc, out, _ = res["read"]
    assert rc == 0 and re.fullmatch(r"[A-Za-z0-9_-]{43}\|", out)
    assert res["filestat"][:2] == (0, f"440 {SERVICE_GID}|")
    assert res["dirstat"][:2] == (0, f"750 {SERVICE_GID}|")
    assert res["placeholder"][0] == 3 and "placeholder secret refused" in res["placeholder"][2]
    # --copy and --put (etc/shared-secrets, derived secrets) under BusyBox: the copy gets
    # the target group even though BusyBox, unlike BSD, gives a new file the creator's gid.
    assert res["copy1"] == (0, "", "secret: copied memory/k to home/memory-k|")
    assert res["copy2"] == (0, "", "secret: kept home/memory-k|")
    assert res["copystat"][:2] == (0, f"440 {HOME_GID}|")
    assert res["copydirstat"][:2] == (0, f"750 {HOME_GID}|")
    assert res["copysame"] == (0, "", "")
    assert res["copyph"][0] == 3 and "placeholder secret refused: memory/p" in res["copyph"][2]
    assert res["copylink"][0] == 5 and "home/memory-x is a symbolic link; refused" in res["copylink"][2]
    assert res["copyself"][0] == 2
    assert res["putok"] == (0, "", "secret: stored home/tok|")
    assert res["putstat"][:2] == (0, f"440 {HOME_GID}|")
    assert res["putread"] == (0, "EXAMPLE.tok-en_1|", "")
    assert res["putbad"][0] == 3 and "contains a non-ASCII byte" in res["putbad"][2]
    assert res["putph"][0] == 3 and "matches a known placeholder" in res["putph"][2]
    assert res["absent"][0] == 4
    # The one reader's mode rule under BusyBox (step A review 4).
    assert res["mode444"][:2] == (5, "") and "(mode 0444); refused" in res["mode444"][2]
    assert res["mode660"][:2] == (5, "") and "(mode 0660); refused" in res["mode660"][2]
    assert res["mode640"][0] == 0 and len(res["mode640"][1]) == 44, res["mode640"]
    assert res["traversal"][0] == 2
    assert res["foreign"][0] == 5 and "cannot set group" in res["foreign"][2]
    assert res["nogroups"][0] == 2 and "secret group map /t/none is missing" in res["nogroups"][2]
    assert res["arch_ok"] == (0, "", "")
    assert res["arch_bad"] == (1, "", "unsupported TARGETARCH riscv64|")
    assert res["arch_unset"] == (1, "", "unsupported TARGETARCH <empty>|")
    rc, out, _ = res["volumes"]
    lines = out.rstrip("|").split("|")
    assert rc == 0
    assert lines[0] == "volume-check: /vol is a named volume"
    assert lines[1].startswith("WARNING: /bind is a bind mount of a host folder")
    assert lines[2].startswith("WARNING: /t is not a volume (it is on tmpfs")
    assert lines[3].startswith("WARNING: /nothing is not a volume (nothing is mounted there")
    rc, _, err = res["nolist"]
    assert rc == 2 and "volume list /t/no-such-list is missing" in err
    # With no arguments and no override, the shipped volume-mounts list is read:
    # one line per listed mount point (none is mounted in this container).
    listed = [ln.strip() for ln in (REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc"
                                    / "volume-mounts").read_text().splitlines()
              if ln.strip() and not ln.lstrip().startswith("#")]
    rc, out, _ = res["deflist"]
    assert rc == 0
    assert out.rstrip("|").split("|") == [
        f"WARNING: {p} is not a volume (nothing is mounted there, so its data is lost when the "
        "container is removed)" for p in listed]


# --- init stores under BusyBox ash (Task 2.1) -------------------------------------------

INIT_LOG_CAP = 262144
# Runs in the init image (its /bin/sh is BusyBox ash, and it has the Python that
# lib/run-bounded needs) with this repo's bin/ and lib/ mounted over the image's, as
# `sh -c STORES_SCENARIO`. Every case gets its own steps (/t/<case>) and state
# (/t/s<case>); a step records each run in /t/fx. `r` runs one command under a
# KILL watchdog, so a blocked runner shows as 137 instead of hanging the test, and
# prints "label TAB rc TAB stdout TAB stderr" with newlines as "|". `ev` prints a
# state's log without the timestamps, and counts lines that are not
# "<UTC time> <name> <event>".
STORES_SCENARIO = r"""
set -u
I=/opt/bp/bin/init
NL=$(printf '\nx')
NL=${NL%x}
mkdir /t/fx
r() {
  label=$1
  shift
  timeout -s KILL 30 "$@" > /t/out 2> /t/err
  rc=$?
  printf '%s\t%s\t%s\t%s\n' "$label" "$rc" "$(tr '\n' '|' < /t/out)" "$(tr '\n' '|' < /t/err)"
}
p() { printf '%s\t0\t%s\t\n' "$1" "$2"; }
ev() {
  bad=$(grep -cvE '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z [^ ]+ [^ ]' "$2")
  printf '%s\t0\t%s\t%s\n' "$1" "$(cut -d' ' -f2- "$2" | tr '\n' '|')" "$bad"
}
runs() { if [ -f "/t/fx/$1" ]; then wc -l < "/t/fx/$1" | tr -d ' '; else echo 0; fi; }
step() {
  mkdir -p "/t/$1"
  printf 'echo run >> /t/fx/%s-%s\n%s\n' "$1" "$2" "${4:-}" > "/t/$1/$3"
}
# rs LABEL CASE [VAR=value...]: r on the runner for CASE (a command, not a function, so
# timeout can run it).
rs() {
  label=$1
  c=$2
  shift 2
  r "$label" env BP_STATE_DIR="/t/s$c" BP_FIRSTSTART_DIR="/t/$c" "$@" sh $I stores
}
# beatcheck PREFIX FILE: a check that detaches a grandchild writing a heartbeat to
# /t/fx/PREFIX-beat (its pid in /t/fx/PREFIX-gc), then spins.
beatcheck() {
  printf '%s\n' "( /bin/sh -c 'echo \$\$ > /t/fx/$1-gc; while :; do echo beat >> /t/fx/$1-beat; sleep 0.2; done' & )" \
    'while :; do :; done' > "$2"
}
premark() { mkdir -p "/t/s$1/firststart"; echo 2026-01-01T00:00:00Z > "/t/s$1/firststart/$2.done"; }

r shell readlink -f /bin/sh

# a: each step once, then skipped (one with a passing check).
mkdir /t/sa
step a alpha 10-alpha.sh
step a beta 20-beta.sh
echo 'exit 0' > /t/a/20-beta.check
rs a1 a
rs a2 a
ev aev /t/sa/firststart/log
p aruns "$(runs a-alpha) $(runs a-beta)"

# b: the runner killed by its step's last line, after the step's work and before the
# marker: no marker, and the next run does the step again in full.
mkdir /t/sb
step b alpha 10-alpha.sh 'if [ ! -e /t/fx/b-killed ]; then : > /t/fx/b-killed; kill -KILL $PPID; fi'
rs b1 b
r bmark test -e /t/sb/firststart/alpha.done
rs b2 b
ev bev /t/sb/firststart/log
p bruns "$(runs b-alpha)"

# c: what a kill at the flush leaves (a temporary marker, never the final name) and a
# kill during a check leaves (a check result): removed, and the step runs.
mkdir -p /t/sc/firststart
step c alpha 10-alpha.sh
printf 2026- > /t/sc/firststart/.alpha.done.tmp.4242
printf 'exit 0' > /t/sc/firststart/.check-result.4242
rs c1 c
p cleft "$(ls -A /t/sc/firststart | tr '\n' ' ')"
p cmark "$(grep -cxE '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z' /t/sc/firststart/alpha.done)"
p cruns "$(runs c-alpha)"

# d: real kills at 40 points from 0 to 78 ms, the flush included: a final marker is
# always whole and only exists after its step's work; then a full run completes.
mkdir /t/sd
for n in alpha beta gamma; do step d $n "$(printf '%s' $n | cut -c1 | tr abg 123)0-$n.sh"; done
viol=0
i=0
while [ $i -lt 40 ]; do
  env BP_STATE_DIR=/t/sd BP_FIRSTSTART_DIR=/t/d sh $I stores >/dev/null 2>&1 &
  pid=$!
  usleep $((i * 2000))
  kill -KILL $pid 2>/dev/null
  wait $pid 2>/dev/null
  for m in /t/sd/firststart/*.done; do
    [ -f "$m" ] || continue
    n=${m##*/}
    n=${n%.done}
    grep -qxE '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z' "$m" || viol=$((viol + 1))
    [ -s "/t/fx/d-$n" ] || viol=$((viol + 1))
  done
  i=$((i + 1))
done
sleep 1
p dviol "$viol"
rs d1 d
p dmarks "$(ls /t/sd/firststart | tr '\n' ' ')"
p dleft "$(ls -A /t/sd/firststart | grep -c '^\.')"

# e: a check past BP_CHECK_TIMEOUT is killed with its whole process group, including a
# grandchild it detached that writes a heartbeat; exit 6, marker kept, step not run.
step e alpha 10-alpha.sh
beatcheck e /t/e/10-alpha.check
premark e alpha
rs e1 e BP_CHECK_TIMEOUT=2
s1=$(wc -c < /t/fx/e-beat 2>/dev/null || echo 0)
sleep 1.2
s2=$(wc -c < /t/fx/e-beat 2>/dev/null || echo 0)
gc=$(cat /t/fx/e-gc 2>/dev/null || echo 0)
alive=no
if [ "$gc" != 0 ] && kill -0 "$gc" 2>/dev/null; then alive=yes; kill -KILL "$gc"; fi
p ebeat "$(echo $s1 | tr -d ' ') $(echo $s2 | tr -d ' ') $alive"
p emark "$(cat /t/se/firststart/alpha.done)"
p eruns "$(runs e-alpha)"
ev eev /t/se/firststart/log

# f: no supervisor for the check: the check is not run, exit 6, marker kept. With no
# interpreter at all, the version comparison, which every mode runs first (Task 8.1),
# fails closed already: exit 7, nothing run, nothing logged.
step f alpha 10-alpha.sh
echo 'exit 0' > /t/f/10-alpha.check
premark f alpha
rs f1 f BP_RUN_BOUNDED=/t/no-run-bounded
rs f2 f BP_PYTHON=/t/no-python
p fmark "$(cat /t/sf/firststart/alpha.done)"
p fruns "$(runs f-alpha)"
ev fev /t/sf/firststart/log

# j: the runner stopped with TERM while a check runs: its supervisor ends the check's
# whole group (the detached heartbeat too) before the runner exits 143.
step j alpha 10-alpha.sh
beatcheck j /t/j/10-alpha.check
premark j alpha
env BP_STATE_DIR=/t/sj BP_FIRSTSTART_DIR=/t/j sh $I stores >/dev/null 2>&1 &
pid=$!
k=0
while [ ! -s /t/fx/j-beat ] && [ $k -lt 100 ]; do usleep 100000; k=$((k + 1)); done
kill -TERM $pid
wait $pid
jrc=$?
s1=$(wc -c < /t/fx/j-beat 2>/dev/null || echo 0)
sleep 1.2
s2=$(wc -c < /t/fx/j-beat 2>/dev/null || echo 0)
gc=$(cat /t/fx/j-gc 2>/dev/null || echo 0)
alive=no
if [ "$gc" != 0 ] && kill -0 "$gc" 2>/dev/null; then alive=yes; kill -KILL "$gc"; fi
p jterm "$jrc $(echo $s1 | tr -d ' ') $(echo $s2 | tr -d ' ') $alive"
p jmark "$(cat /t/sj/firststart/alpha.done)"

# g: a log or log.1 that is not a regular file is refused (exit 5) before any step, and a
# FIFO at log does not block; nothing is written through a link.
head -c 262144 /dev/zero | tr '\0' x > /t/full-past
echo >> /t/full-past
for how in fifo dir link log1link log1dir; do
  st=/t/sg$how/firststart
  mkdir -p $st /t/out-$how
  step g$how alpha 10-alpha.sh
  case $how in
    fifo) mkfifo $st/log ;;
    dir) mkdir $st/log ;;
    link) ln -s /t/out-$how/file $st/log ;;
    log1link) cp /t/full-past $st/log; ln -s /t/out-$how $st/log.1 ;;
    log1dir) cp /t/full-past $st/log; mkdir $st/log.1 ;;
  esac
  rs g$how g$how
  p gout$how "$(ls -A /t/out-$how | tr '\n' ' ')$(runs g$how-alpha)"
done
p glog "$(cmp -s /t/full-past /t/sglog1link/firststart/log && cmp -s /t/full-past /t/sglog1dir/firststart/log && echo same)"

# h: rotation past 256 KiB: an older regular log.1 is replaced; exactly 256 KiB is not
# past the cap, so "start" lands in the old log and "done" in the new one.
mkdir -p /t/sh/firststart
step h alpha 10-alpha.sh
head -c 262143 /dev/zero | tr '\0' x > /t/full-cap
echo >> /t/full-cap
cp /t/full-cap /t/sh/firststart/log
echo older > /t/sh/firststart/log.1
rs h1 h
p hold "$(head -c 262144 /t/sh/firststart/log.1 | cmp -s - /t/full-cap && echo same) $(grep -c older /t/sh/firststart/log.1) $(tail -n 1 /t/sh/firststart/log.1 | cut -d' ' -f2-)"
ev hev /t/sh/firststart/log

# i: marker names that are not step names (a newline and a forged log line; a space and
# a capital) are counted, never copied; a well-formed unknown one is logged by name.
mkdir -p /t/si/firststart
step i alpha 10-alpha.sh
echo 2026-01-01T00:00:00Z > "/t/si/firststart/x${NL}2026-01-01T00:00:00Z forged unknown-marker.done"
echo 2026-01-01T00:00:00Z > "/t/si/firststart/Bad Name.done"
echo 2026-01-01T00:00:00Z > /t/si/firststart/retired.done
rs i1 i
ev iev /t/si/firststart/log
p iforged "$(grep -c -e forged -e Bad /t/si/firststart/log)"
n=0
for m in /t/si/firststart/*.done; do n=$((n + 1)); done
p ikept "$n"
"""


def test_runner_stores_mode_under_busybox_ash(tmp_path):
    """Task 2.1 (S1 findings 1-4) under the shell the runner really has: init stores in the
    init image, whose /bin/sh is BusyBox ash, as a non-root user on a read-only root.
    Each step once; a kill from a step's last line and kills at 40 points (the flush
    included) never leave a partial or early marker; what a kill at the flush leaves is
    cleaned; the check time limit and a TERM to the runner both end the check's whole
    process group (a detached heartbeat stops); no interpreter fails closed; a hostile log
    is refused without blocking; the log rotates once; hostile marker names are counted,
    not copied."""
    image = os.environ.get("BP_INIT_IMAGE") or dev_images()["BP_INIT_IMAGE"]
    if shutil.which("docker") is None:
        pytest.fail("docker is not on PATH")
    init = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp"
    assert f"LOG_CAP={INIT_LOG_CAP}" in (init / "bin" / "init").read_text()
    label = f"bp-test-busybox={uuid.uuid4().hex[:12]}"
    cmd = [
        "docker", "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "7000:7000",
        "--label", label, "--tmpfs", "/t:mode=1777",
        "-v", f"{init / 'bin'}:/opt/bp/bin:ro", "-v", f"{init / 'lib'}:/opt/bp/lib:ro",
        "--entrypoint", "/bin/sh", image, "-c", STORES_SCENARIO,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    finally:
        out = subprocess.run(["docker", "ps", "-a", "-q", "--filter", f"label={label}"],
                             capture_output=True, text=True, timeout=60)
        assert out.stdout.split() == [], f"left behind: {out.stdout.split()}"
    assert proc.returncode == 0, proc.stderr
    res = check_stores_scenario(proc.stdout)
    assert res["shell"][1].endswith("/busybox|"), "the init image's /bin/sh is not BusyBox"


def check_stores_scenario(stdout: str) -> dict[str, tuple[int, str, str]]:
    """STORES_SCENARIO's results, asserted; returns them by label."""
    res = {}
    for line in stdout.splitlines():
        name, rc, out, err = line.split("\t")
        res[name] = (int(rc), out, err)

    def events(key: str) -> list[str]:
        rc, out, bad = res[key]
        assert bad == "0", f"{key}: {bad} malformed log lines: {out}"
        return out.rstrip("|").split("|") if out else []

    assert res["a1"][0] == 0, res["a1"]
    assert res["a2"][0] == 0, res["a2"]
    assert "first start of the stores complete (2 steps: 0 run, 2 skipped)" in res["a2"][2]
    assert events("aev") == ["alpha start", "alpha done", "beta start", "beta done",
                             "alpha skipped", "beta skipped"]
    assert res["aruns"][1] == "1 1"

    assert res["b1"][0] == 137, res["b1"]
    assert res["bmark"][0] == 1, "a marker was written for a step whose runner was killed"
    assert res["b2"][0] == 0, res["b2"]
    assert events("bev") == ["alpha start", "alpha start", "alpha done"]
    assert res["bruns"][1] == "2"

    assert res["c1"][0] == 0, res["c1"]
    assert res["cleft"][1] == "alpha.done log ", "a temporary marker or check result was left"
    assert res["cmark"][1] == "1"
    assert res["cruns"][1] == "1"

    assert res["dviol"][1] == "0", "a kill left a partial marker or a marker before its work"
    assert res["d1"][0] == 0, res["d1"]
    assert res["dmarks"][1].split() == ["alpha.done", "beta.done", "gamma.done", "log"]
    assert res["dleft"][1] == "0", "a temporary file was left after a full run"

    assert res["e1"][0] == 6, res["e1"]
    assert "did not finish within 2 s" in res["e1"][2], res["e1"]
    s1, s2, alive = res["ebeat"][1].split()
    assert int(s1) > 0, "the detached grandchild never wrote its heartbeat"
    assert (s2, alive) == (s1, "no"), "the detached grandchild survived the time limit"
    assert res["emark"][1] == "2026-01-01T00:00:00Z"
    assert res["eruns"][1] == "0"
    assert events("eev") == ["alpha check-timeout 2"]

    assert res["f1"][0] == 6, res["f1"]
    assert "cannot run the check of 10-alpha.sh under its time limit" in res["f1"][2]
    # Task 8.1: the version gate runs before any step and fails closed (exit 7) when no
    # interpreter can compare the versions (bin/init, "Versions and migrations").
    assert res["f2"][0] == 7, res["f2"]
    assert "cannot compare the data's version with the image's" in res["f2"][2], res["f2"]
    assert res["fmark"][1] == "2026-01-01T00:00:00Z"
    assert res["fruns"][1] == "0"
    assert events("fev") == ["alpha check-error"]

    jrc, s1, s2, alive = res["jterm"][1].split()
    assert jrc == "143", res["jterm"]
    assert int(s1) > 0, "the TERM case's grandchild never wrote its heartbeat"
    assert (s2, alive) == (s1, "no"), "the check's group survived a TERM to the runner"
    assert res["jmark"][1] == "2026-01-01T00:00:00Z"

    for how in ("fifo", "dir", "link", "log1link", "log1dir"):
        rc, _, err = res[f"g{how}"]
        assert rc == 5, (how, res[f"g{how}"])
        assert re.search(r"init: first-start log \S+/log(\.1)? is not a regular file", err), err
        assert res[f"gout{how}"][1] == "0", (how, "a step ran or a link was written through")
    assert res["glog"][1] == "same", "the log was moved or written"

    assert res["h1"][0] == 0, res["h1"]
    assert res["hold"][1] == "same 0 alpha start", res["hold"]
    assert events("hev") == ["alpha done"]

    assert res["i1"][0] == 0, res["i1"]
    assert "forged" not in res["i1"][2] and "Bad" not in res["i1"][2], res["i1"]
    assert "2 marker files whose names are not store-step names; kept" in res["i1"][2]
    assert events("iev") == ["retired unknown-marker", "- unrecognised-markers 2",
                             "alpha start", "alpha done"]
    assert res["iforged"][1] == "0"
    assert res["ikept"][1] == "4"
    return res
