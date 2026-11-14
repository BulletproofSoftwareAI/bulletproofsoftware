"""The shell scripts under BusyBox sh, as they run in a Wolfi or Alpine base.

BP_BUSYBOX_IMAGE names a locally available image whose /bin/sh is BusyBox
(the container never pulls and has no network). The test fails when it is
unset. The scripts are mounted read-only and run as a non-root user with an
extra group, like -init.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid

import pytest

from compose_harness import REPO_ROOT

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
r gen1 sh $S --generate memory k
r gen2 sh $S --generate memory k
r read sh $S memory k
r filestat stat -c '%a %g' /t/secrets/memory/k
r dirstat stat -c '%a %g' /t/secrets/memory
printf 'changeme-governance-key\\n' > /t/secrets/memory/p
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
    image = os.environ.get("BP_BUSYBOX_IMAGE")
    if not image:
        pytest.fail("set BP_BUSYBOX_IMAGE to a locally available image whose /bin/sh is BusyBox")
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

    assert res["shell"][1] == "/bin/busybox|", "the image's /bin/sh is not BusyBox"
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
