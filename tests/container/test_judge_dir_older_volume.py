"""judge-dir through the running stack (Task 4.3 follow-up; Marc's ruling (6), 2026-11-20): a
bphome-data volume made before the judge's choice existed has content and no judge/, so Docker
copies the init image's judge/ into it no more; judge-dir, the owner one-shot on the init
image, makes it, and the terminal's subpath mount of it then works.

Written and NOT run in the commit that added it (the lane held no container slot); the offline
halves are tests/unit/test_judge_dir.py (the program) and tests/unit/test_compose_config.py
(judge_dir_violations and its mutants).

An older volume is made the way the stack makes any: `up init` creates bphome-data (empty, so
Docker copies init's mount point into it, judge/ included), then the volume's owner, through the
harness's seed container, removes judge/ and leaves a file of the home app's in the root, as a
volume made before 09e8491 has.
"""

from __future__ import annotations

import json

import pytest

from compose_harness import up_args

pytestmark = pytest.mark.container

SERVICE = "workspace"
JUDGE = "/mnt/volumes/bphome-data/judge"
SEEDED = "/data/bphome"  # the seed container's mount point of bphome-data (SEED_VOLUMES)
OLDER = ("set -eu; test -d {d}/judge; rmdir {d}/judge; printf 'an older volume\\n' > {d}/older; "
         "test ! -e {d}/judge && test ! -L {d}/judge").format(d=SEEDED)
# As bp in the terminal: the mounted judge/ (owner, group, mode, entries, writable or not).
PROBE = ("import json, os\n"
         "p = '/data/setup/judge'\n"
         "st = os.lstat(p)\n"
         "print(json.dumps([os.path.isdir(p) and not os.path.islink(p), st.st_uid, st.st_gid,\n"
         "                  oct(st.st_mode & 0o7777), sorted(os.listdir(p)),\n"
         "                  os.access(p, os.W_OK)]))\n")


def older_volume(stack_factory):
    """A stack whose bphome-data has the home app's content and no judge/."""
    stack = stack_factory(services=("init",))
    assert stack.wait_exited("init") == 0
    stack.seed("bphome-data", OLDER)
    return stack


def test_an_older_volume_gets_judge_and_the_terminal_starts(stack_factory):
    stack = older_volume(stack_factory)
    stack.up()
    assert stack.wait_exited("judge-dir") == 0, stack.logs("judge-dir")
    assert f"judge-dir: made {JUDGE} (7108:7108, drwxr-x---)" in stack.logs("judge-dir")

    # judge/ is the home app's, 0750, empty; the root's other content is as it was.
    proc = stack.seed("bphome-data",
                      f"set -eu; test -d {SEEDED}/judge; test ! -L {SEEDED}/judge; "
                      f"stat -c '%u:%g %a' {SEEDED}/judge; ls -A {SEEDED}/judge | wc -l; "
                      f"cat {SEEDED}/older")
    assert proc.stdout.decode().split("\n")[:3] == ["7108:7108 750", "0", "an older volume"], \
        proc.stdout

    # The terminal starts, and its subpath mount of judge/ works: bp lists it through group
    # 7108 and cannot write it.
    stack.wait_healthy(setup=False)
    rows = [r for r in stack.ps() if r.get("Service") == SERVICE]
    assert [r.get("State") for r in rows] == ["running"], rows
    got = stack.exec(SERVICE, ["/usr/bin/python3", "-I", "-c", PROBE], user="7400")
    assert got.returncode == 0, got.stderr[-2000:]
    assert json.loads(got.stdout.strip().splitlines()[-1]) == [True, 7108, 7108, "0o750", [],
                                                               False]

    # Again: judge-dir accepts the directory it made and changes nothing.
    stack.compose("start", "judge-dir", check=True, timeout_s=120)
    assert stack.wait_exited("judge-dir") == 0
    assert f"judge-dir: {JUDGE} is in place (7108:7108, drwxr-x---); left as it is" in \
        stack.logs("judge-dir")


def test_a_link_at_judge_is_refused_and_the_terminal_does_not_start(stack_factory):
    stack = older_volume(stack_factory)
    stack.seed("bphome-data", f"set -eu; ln -s /tmp {SEEDED}/judge; test -L {SEEDED}/judge")
    proc = stack.compose(*up_args(), timeout_s=600)
    assert proc.returncode != 0, "up succeeded with a link at judge/"
    assert stack.wait_exited("judge-dir") == 5
    assert f"judge-dir: {JUDGE} is a symbolic link; refused" in stack.logs("judge-dir")
    assert not [r for r in stack.ps() if r.get("Service") == SERVICE
                and r.get("State") == "running"], stack.ps_text()
    left = stack.seed("bphome-data", f"set -eu; test -L {SEEDED}/judge; readlink {SEEDED}/judge")
    assert left.stdout.decode().strip() == "/tmp"
