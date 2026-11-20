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
import re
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
# Task 4.3 (2026-11-20): the judge's seed and validation-gate's per-user config, which the same
# program merges after the settings (tests/unit/test_claude_seed.py, the judge's rules).
JUDGE_SEED_PATH = "/opt/bp/claude-seed/validation-gate-config.json"
JUDGE_TARGET = "/data/claude/validation-gate/config.json"
JUDGE_SEED = REPO_ROOT / "images" / "workspace" / "rootfs" / JUDGE_SEED_PATH.lstrip("/")
# A start with no choice of the judge's model (no /data/setup/judge here; Marc's ruling,
# 2026-11-20): the judge's seed, the judge on claude -p, and the record of the key it owns.
OWNS = "bp-claude-seed:owns"


def no_choice() -> dict:
    return {**json.loads(JUDGE_SEED.read_text(encoding="utf-8")),
            "VALIDATION_GATE_JUDGE": "claude-cli", OWNS: {"VALIDATION_GATE_JUDGE": "claude-cli"}}
STATUS_SCRIPT = "/opt/bp/claude-seed/marketplace/plugins/context-guard/scripts/statusline.sh"
# The keys whose value Claude Code runs, by shape (tests/unit/test_claude_seed.py, the same
# pattern): a `command`, or a key ending in Helper, Refresh or Export.
COMMAND_KEY = re.compile(r"(?:^command|Helper|Refresh|Export)$")


def seed_commands(value) -> list:
    """Every value of a command-valued key in VALUE, at any depth, in order."""
    found, stack = [], [value]
    while stack:
        v = stack.pop(0)
        if isinstance(v, dict):
            for k, child in v.items():
                if COMMAND_KEY.search(k):
                    found.append(child)
                stack.append(child)
        elif isinstance(v, list):
            stack.extend(v)
    return found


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


JUDGE_STATE = r"""
import json, os, stat
t, d = "/data/claude/validation-gate/config.json", "/data/claude/validation-gate"
st, dst = os.lstat(t), os.lstat(d)
print(json.dumps({"data": json.load(open(t, encoding="utf-8")), "mode": stat.S_IMODE(st.st_mode),
                  "uid": st.st_uid, "regular": stat.S_ISREG(st.st_mode),
                  "dir_mode": stat.S_IMODE(dst.st_mode), "dir_uid": dst.st_uid,
                  "entries": sorted(os.listdir(d))}))
"""


def test_the_seed_and_the_program_in_the_image():
    """As bp: the seed (and since Task 4.3 the judge's seed) is the repo's file byte for byte,
    root 0644 and not writable; the program
    is root 0755; every command the seed names (the status line's today) is a root-owned
    regular file bp can run and cannot change, and every directory above it is root's and not
    writable by bp."""
    commands = seed_commands(json.loads(SEED.read_text(encoding="utf-8")))
    assert commands == [STATUS_SCRIPT]
    script = r"""
import hashlib, json, os, stat, sys
def st(p):
    s = os.lstat(p)
    return [s.st_uid, s.st_gid, oct(stat.S_IMODE(s.st_mode)), stat.S_ISREG(s.st_mode)]
sensors = {}
for sensor in json.loads(sys.argv[1]):
    parents, p = [], os.path.dirname(sensor)
    while p != "/":
        parents.append([p, st(p), os.access(p, os.W_OK)])
        p = os.path.dirname(p)
    sensors[sensor] = {"st": st(sensor), "x": os.access(sensor, os.X_OK),
                       "w": os.access(sensor, os.W_OK), "parents": parents}
print(json.dumps({"seed": st("%s"), "program": st("%s"), "sensors": sensors,
    "sha256": hashlib.sha256(open("%s", "rb").read()).hexdigest(),
    "seed_w": os.access("%s", os.W_OK), "judge": st("%s"),
    "judge_sha256": hashlib.sha256(open("%s", "rb").read()).hexdigest(),
    "judge_w": os.access("%s", os.W_OK)}))
""" % (SEED_PATH, PROGRAM, SEED_PATH, SEED_PATH, JUDGE_SEED_PATH, JUDGE_SEED_PATH,
       JUDGE_SEED_PATH)
    proc = run_image(workspace_image(), ["/usr/bin/python3", "-I", "-B", "-c", script,
                                         json.dumps(commands)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = json.loads(proc.stdout)
    assert found["sha256"] == hashlib.sha256(SEED.read_bytes()).hexdigest()
    assert found["seed"] == [0, 0, "0o644", True] and found["seed_w"] is False
    # Task 4.3: the judge's seed too, the repository's file, root 0644, not writable by bp.
    assert found["judge_sha256"] == hashlib.sha256(JUDGE_SEED.read_bytes()).hexdigest()
    assert found["judge"] == [0, 0, "0o644", True] and found["judge_w"] is False
    assert found["program"] == [0, 0, "0o755", True]
    assert sorted(found["sensors"]) == sorted(commands)
    for command, sensor in found["sensors"].items():
        assert command.startswith("/opt/bp/"), command
        assert sensor["st"][:2] == [0, 0] and sensor["st"][3] is True, (command, sensor["st"])
        assert sensor["x"] is True and sensor["w"] is False, command
        for path, (uid, _gid, _mode, _reg), writable in sensor["parents"]:
            assert uid == 0 and writable is False, (command, path)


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
    assert found["entries"] == ["settings.json", "validation-gate"]
    # The judge's config (Task 4.3): the judge seed with no model chosen (claude -p), bp's 0600
    # in bp's 0700 directory.
    judge = python_as_bp(image, claude_config, JUDGE_STATE)
    assert judge["data"] == no_choice()
    assert "OLLAMA_VERIFIER_MODEL" not in judge["data"]
    assert judge["data"]["OLLAMA_URL"] == "http://ollama-relay:8180/api/generate"
    assert (judge["mode"], judge["uid"], judge["regular"]) == (0o600, 7400, True)
    assert (judge["dir_mode"], judge["dir_uid"]) == (0o700, 7400)
    assert judge["entries"] == ["config.json"]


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


LINKED = r"""
import hashlib, json, os, stat
e = "/data/claude/elsewhere.json"
st = os.lstat(e)
print(json.dumps({"link": os.readlink("/data/claude/settings.json"),
                  "entries": sorted(os.listdir("/data/claude")),
                  "bytes": open(e, "rb").read().decode("utf-8"),
                  "sha256": hashlib.sha256(open(e, "rb").read()).hexdigest(),
                  "file": [st.st_ino, stat.S_IMODE(st.st_mode), st.st_mtime_ns, st.st_size]}))
"""


def test_a_link_in_place_of_the_settings_is_refused(claude_config):
    """bp's settings.json replaced by a link to another file on the same volume: the start exits
    1 with one stderr line, the link is still a link to the same place, and the file it points
    at keeps its bytes, inode, mode and mtime (it lives on the volume, so it outlives the
    containers and can be checked afterwards)."""
    image = workspace_image()
    body = '{"elsewhere": true}\n'
    made = run_image(image, ["/usr/bin/python3", "-I", "-B", "-c",
                             "import os; e = '/data/claude/elsewhere.json'; "
                             f"open(e, 'w', encoding='utf-8').write({body!r}); "
                             f"os.chmod(e, 0o600); os.symlink(e, {TARGET!r})"],
                     volume=claude_config)
    assert made.returncode == 0, made.stderr
    before = python_as_bp(image, claude_config, LINKED)
    assert before["bytes"] == body
    assert before["sha256"] == hashlib.sha256(body.encode("utf-8")).hexdigest()
    proc = start(image, claude_config)
    assert proc.returncode == 1 and proc.stdout == "", proc.stdout + proc.stderr
    assert proc.stderr.count("\n") == 1 and "symbolic link" in proc.stderr, proc.stderr
    found = python_as_bp(image, claude_config, LINKED)
    assert found["link"] == "/data/claude/elsewhere.json"
    assert found["entries"] == ["elsewhere.json", "settings.json"]
    assert found["bytes"] == body and found["sha256"] == before["sha256"]
    assert found["file"] == before["file"]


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
