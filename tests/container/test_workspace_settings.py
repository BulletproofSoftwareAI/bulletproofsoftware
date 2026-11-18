"""Task 4.3 (M4 slice S7): the seed settings, merged into bp's Claude Code settings at a start.

The -workspace image carries the seed /opt/bp/claude-seed/settings.json (root 0644) and
/opt/bp/libexec/bp-claude-seed (root 0755), which merges it into /data/claude/settings.json
(tests/unit/test_claude_seed.py pins the rules and the seed). Nothing starts it yet: the terminal's
start (services/workspace/run, slice S9) runs it as bp before the plugin install and ttyd, with
the claude-config volume at /data/claude. Until then these tests run that step themselves, the
way S9 will: a throwaway container of the image as bp (uid 7400), read-only root, no
capabilities, no network, a test volume at /data/claude owned 7400 0700 (the claude-config row
S9 adds to volume-owners). "A start" is one such container; "a restart" is the next one on the
same volume.

What these settle that the offline tests cannot: the image's seed is the repo's, root's and read
only to bp; the status line's command exists in the image, root's, executable by bp; the program
runs on the image's Python as bp and writes 0600 files bp owns; user values survive restarts.
What only a signed-in session shows (the status line rendering, the plugins using the two data
directories) is in docs/release-checklist.md, rows S7.1 and S7.2.

Written with the slice; NOT run by its builder (the conductor runs the container suite). They
need no Claude Code binary and no sign-in. They fail, never skip, on an image without the slice.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import uuid

import pytest

from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = pytest.mark.container

LABEL = "bp-test-workspace-settings"
SEED_PATH = "/opt/bp/claude-seed/settings.json"
PROGRAM = "/opt/bp/libexec/bp-claude-seed"
TARGET = "/data/claude/settings.json"
SEED = REPO_ROOT / "images" / "workspace" / "rootfs" / SEED_PATH.lstrip("/")
STATUS_SCRIPT = "/opt/bp/claude-seed/marketplace/plugins/context-guard/scripts/statusline.sh"


def docker(*args: str, timeout: float = 300) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def workspace_image() -> str:
    # The -workspace image, by the service that builds it (Milestone 4, slice S8).
    return Stack(new_project_name()).config()["services"]["project-state"]["image"]


def run_image(image: str, argv: list[str], *, volume: str | None = None,
              user: str = "7400:7400", caps: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    """A throwaway container of IMAGE as USER: read-only root, every capability dropped (but
    CAPS), no new privileges, no network, /tmp a tmpfs, VOLUME at /data/claude. argv runs with
    no shell around it. Removed when it exits."""
    args = ["run", "--rm", "--name", f"{LABEL}-{uuid.uuid4().hex[:12]}", "--label", LABEL,
            "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--user", user, "--tmpfs", "/tmp"]
    for cap in caps:
        args += ["--cap-add", cap]
    if volume:
        args += ["--mount", f"type=volume,source={volume},target=/data/claude"]
    args += ["--entrypoint", argv[0], image, *argv[1:]]
    return docker(*args)


def python_as_bp(image: str, volume: str | None, script: str) -> dict:
    proc = run_image(image, ["/usr/bin/python3", "-I", "-B", "-c", script], volume=volume)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture()
def claude_config():
    """A fresh volume at /data/claude, owned 7400:7400 0700 as the claude-config row will be
    (spec M4, section 2): set by a root container with CHOWN only. Removed afterwards; the
    test checks nothing with its label is left."""
    name = f"{LABEL}-{uuid.uuid4().hex[:12]}"
    proc = docker("volume", "create", "--label", LABEL, name)
    assert proc.returncode == 0, proc.stderr
    try:
        prep = run_image(workspace_image(), ["/bin/sh", "-c",
                                             "chmod 0700 /data/claude && chown 7400:7400 /data/claude"],
                         volume=name, user="0:0", caps=("CHOWN",))
        assert prep.returncode == 0, prep.stderr
        yield name
    finally:
        docker("volume", "rm", "-f", name)
        left = docker("ps", "-aq", "--filter", f"label={LABEL}")
        vols = docker("volume", "ls", "-q", "--filter", f"label={LABEL}")
        assert left.stdout.strip() == "" and name not in vols.stdout.split(), (left.stdout,
                                                                               vols.stdout)


def start(image: str, volume: str) -> subprocess.CompletedProcess:
    """One start of the terminal's seed step, as S9's run will do it."""
    return run_image(image, [PROGRAM], volume=volume)


STATE = r"""
import hashlib, json, os, stat
t = "/data/claude/settings.json"
st = os.lstat(t)
print(json.dumps({"data": json.load(open(t, encoding="utf-8")),
                  "sha256": hashlib.sha256(open(t, "rb").read()).hexdigest(),
                  "mode": stat.S_IMODE(st.st_mode), "uid": st.st_uid, "gid": st.st_gid,
                  "regular": stat.S_ISREG(st.st_mode), "ino": st.st_ino,
                  "mtime": st.st_mtime_ns, "entries": sorted(os.listdir("/data/claude"))}))
"""


def state(image: str, volume: str) -> dict:
    return python_as_bp(image, volume, STATE)


def test_the_seed_and_the_program_in_the_image():
    """As bp: the seed is the repo's file byte for byte, root 0644 and not writable; the program
    is root 0755; the status line's command is a root-owned regular file bp can run and cannot
    change, and every directory above it is root's and not writable by bp."""
    script = r"""
import hashlib, json, os, stat
def st(p):
    s = os.lstat(p)
    return [s.st_uid, s.st_gid, oct(stat.S_IMODE(s.st_mode)), stat.S_ISREG(s.st_mode)]
sensor = "%s"
parents, p = [], os.path.dirname(sensor)
while p != "/":
    parents.append([p, st(p), os.access(p, os.W_OK)])
    p = os.path.dirname(p)
print(json.dumps({"seed": st("%s"), "program": st("%s"), "sensor": st(sensor),
    "sha256": hashlib.sha256(open("%s", "rb").read()).hexdigest(),
    "sensor_x": os.access(sensor, os.X_OK), "sensor_w": os.access(sensor, os.W_OK),
    "seed_w": os.access("%s", os.W_OK), "parents": parents}))
""" % (STATUS_SCRIPT, SEED_PATH, PROGRAM, SEED_PATH, SEED_PATH)
    found = python_as_bp(workspace_image(), None, script)
    assert found["sha256"] == hashlib.sha256(SEED.read_bytes()).hexdigest()
    assert found["seed"] == [0, 0, "0o644", True] and found["seed_w"] is False
    assert found["program"] == [0, 0, "0o755", True]
    assert found["sensor"][:2] == [0, 0] and found["sensor"][3] is True, found["sensor"]
    assert found["sensor_x"] is True and found["sensor_w"] is False
    for path, (uid, _gid, _mode, _reg), writable in found["parents"]:
        assert uid == 0 and writable is False, path


def test_statusline_configured_after_a_start(claude_config):
    """A first start on an empty claude-config volume: exit 0, one line on stdout, nothing on
    stderr; bp's settings.json is the seed (statusLine with context-guard's sensor, the two data
    directories), a regular file of bp's, mode 0600, and no temp file is left beside it."""
    image = workspace_image()
    proc = start(image, claude_config)
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stdout + proc.stderr
    assert proc.stdout.count("\n") == 1 and proc.stdout.startswith("bp-claude-seed: ")
    found = state(image, claude_config)
    seed = json.loads(SEED.read_text(encoding="utf-8"))
    assert found["data"] == seed
    assert found["data"]["statusLine"] == {"type": "command", "command": STATUS_SCRIPT}
    assert (found["mode"], found["uid"], found["gid"], found["regular"]) == (0o600, 7400, 7400, True)
    assert found["entries"] == ["settings.json"]


USER_EDIT = r"""
import json, os
t = "/data/claude/settings.json"
d = json.load(open(t, encoding="utf-8"))
d["statusLine"]["command"] = "/home/bp/bin/my-status"
d["env"]["GOVERNANCE_DATA_DIR"] = "/data/claude/my-governance"
del d["env"]["CONTEXT_GUARD_STATE_DIR"]
d["bpTestUserKey"] = {"kept": [1, 2, 3], "empty": None}
with open(t + ".new", "w", encoding="utf-8") as f:
    json.dump(d, f, separators=(",", ":"))
os.chmod(t + ".new", 0o600)
os.replace(t + ".new", t)
print(json.dumps(d))
"""


def test_user_values_survive_a_restart(claude_config):
    """After a first start, bp changes two seed values, deletes one and adds its own key. The
    next start (a new container on the same volume) keeps every user value and key, and adds
    back only the deleted one (absent, so added: the rule). A third start changes no byte: same
    content, inode, mode and mtime, and it says there was nothing to add."""
    image = workspace_image()
    assert start(image, claude_config).returncode == 0
    edited = python_as_bp(image, claude_config, USER_EDIT)
    proc = start(image, claude_config)
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stdout + proc.stderr
    assert "env.CONTEXT_GUARD_STATE_DIR" in proc.stdout
    found = state(image, claude_config)
    want = dict(edited)
    want["env"] = {**edited["env"], "CONTEXT_GUARD_STATE_DIR": "/data/claude/context-guard/state"}
    assert found["data"] == want
    assert found["data"]["statusLine"]["command"] == "/home/bp/bin/my-status"
    assert found["data"]["env"]["GOVERNANCE_DATA_DIR"] == "/data/claude/my-governance"
    assert (found["mode"], found["uid"]) == (0o600, 7400)
    proc = start(image, claude_config)
    assert (proc.returncode, proc.stderr) == (0, ""), proc.stderr
    assert proc.stdout.strip().endswith("nothing to add"), proc.stdout
    again = state(image, claude_config)
    for key in ("sha256", "ino", "mtime", "mode", "uid", "entries"):
        assert again[key] == found[key], key


def test_a_link_in_place_of_the_settings_is_refused(claude_config):
    """bp's settings.json replaced by a link to a file elsewhere: the start exits 1 with one
    stderr line, the link is still a link to the same place, and nothing was written there."""
    image = workspace_image()
    made = run_image(image, ["/usr/bin/python3", "-I", "-B", "-c",
                             f"import os; os.symlink('/tmp/elsewhere.json', {TARGET!r})"],
                     volume=claude_config)
    assert made.returncode == 0, made.stderr
    proc = start(image, claude_config)
    assert proc.returncode == 1 and proc.stdout == "", proc.stdout + proc.stderr
    assert proc.stderr.count("\n") == 1 and "symbolic link" in proc.stderr, proc.stderr
    found = python_as_bp(image, claude_config,
                         "import json, os; print(json.dumps([os.readlink('/data/claude/settings.json'), "
                         "sorted(os.listdir('/data/claude'))]))")
    assert found == ["/tmp/elsewhere.json", ["settings.json"]]


def test_the_seed_step_runs_only_as_bp(claude_config):
    """The exporter's uid (7300) and the installer's (7401) are refused with exit 2, before any
    file is read or written."""
    image = workspace_image()
    for user in ("7300:7300", "7401:7401"):
        proc = run_image(image, [PROGRAM], volume=claude_config, user=user)
        assert proc.returncode == 2 and proc.stdout == "", (user, proc.stdout, proc.stderr)
        assert "uid" in proc.stderr
    found = python_as_bp(image, claude_config,
                         "import json, os; print(json.dumps(os.listdir('/data/claude')))")
    assert found == []
