"""Offline tests for images/init/rootfs/opt/bp/bin/judge-dir (Task 4.3 follow-up; Marc's ruling
(6), 2026-11-20): the owner one-shot that makes bphome-data's judge/ on an older volume.

The program runs on the host under /bin/sh and /bin/dash against a temporary directory standing
for the volume's root (BP_BPHOME_DATA_DIR), with BP_JUDGE_UID and BP_JUDGE_GID set to the owner
and group a mkdir by the test user gives (the image's constants, 7108:7108, are pinned by
tests/unit/test_compose_config.py). The test user is not root, so it cannot make a directory
of another owner: the wrong-owner and wrong-group refusals are shown by asking for an owner or
group the directory does not have, which runs the same comparison. Each script mutant below
is shown failing the test that names it. The run inside the init image, on a volume made
without judge/, is tests/container/test_judge_dir_older_volume.py.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "bin" / "judge-dir"
SHELLS = ("/bin/sh", "/bin/dash")
MADE = 0o750


def snapshot(root: Path) -> dict:
    """Every entry under root (root included, as "."), never following a link: its type, mode,
    owner, group, size, mtime and, for a file, its bytes; for a link, its target."""
    out = {}
    paths = [root, *sorted(root.rglob("*"))]
    for p in paths:
        st = p.lstat()
        key = "." if p == root else str(p.relative_to(root))
        entry = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid)
        if stat.S_ISREG(st.st_mode):
            entry += (st.st_size, st.st_mtime_ns, p.read_bytes())
        elif stat.S_ISLNK(st.st_mode):
            entry += (os.readlink(p),)
        elif p != root:
            # A directory's mtime is kept (the program writes nothing in judge/); root's own
            # mtime changes when judge/ is made in it, so it is compared without it.
            entry += (st.st_mtime_ns,)
        out[key] = entry
    return out


class Vol:
    """A temporary bphome-data root, and how to run a judge-dir program against it."""

    def __init__(self, tmp: Path, shell: str, program: Path = PROGRAM):
        self.tmp = tmp
        self.shell = shell
        self.program = program
        self.root = tmp / "bphome-data"
        self.root.mkdir()
        # 0755, not the volume's 0700, so a mutant's chmod of the root to 0700 shows.
        self.root.chmod(0o755)
        self.judge = self.root / "judge"
        # The owner and group one mkdir by this user gives in a directory made like root
        # (BSD takes the parent's group, Linux the process's).
        probe_parent = tmp / "probe"
        probe_parent.mkdir()
        (probe_parent / "judge").mkdir()
        st = (probe_parent / "judge").stat()
        self.uid, self.gid = st.st_uid, st.st_gid
        self.extra: dict[str, str] = {}
        self.path_prefix: str | None = None

    def environ(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("BP_")}
        env.update(BP_BPHOME_DATA_DIR=str(self.root), BP_JUDGE_UID=str(self.uid),
                   BP_JUDGE_GID=str(self.gid))
        if self.path_prefix:
            env["PATH"] = f"{self.path_prefix}:{env.get('PATH', '/usr/bin:/bin')}"
        env.update(self.extra)
        return env

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([self.shell, str(self.program), *args], env=self.environ(),
                              capture_output=True, text=True, timeout=30)


@pytest.fixture(params=SHELLS)
def vol(request, tmp_path) -> Vol:
    return Vol(tmp_path, request.param)


def mode_of(p: Path) -> int:
    return stat.S_IMODE(p.lstat().st_mode)


# --- the scenarios (each is a test below, and the check a mutant must fail) -----------------


def made_when_missing(vol: Vol) -> None:
    """judge/ missing: made 0750, the uid and gid asked for, exit 0; the root is otherwise
    exactly as it was (no chmod, no other entry)."""
    before = snapshot(vol.root)
    r = vol.run()
    assert r.returncode == 0, r.stderr
    after = snapshot(vol.root)
    assert set(after) == set(before) | {"judge"}, ("other entries", sorted(set(after)))
    assert after["."] == before["."], ("the root changed", after["."], before["."])
    assert {k: v for k, v in after.items() if k != "judge"} == before
    st = vol.judge.lstat()
    assert stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode)
    assert (stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid) == (MADE, vol.uid, vol.gid)
    assert list(vol.judge.iterdir()) == []
    assert r.stderr == f"judge-dir: made {vol.judge} ({vol.uid}:{vol.gid}, drwxr-x---)\n"


def kept_when_present(vol: Vol) -> None:
    """judge/ present and correct, with the home app's choice in it: exit 0, and everything
    under the root left exactly as it was (modes, owners, contents, mtimes)."""
    vol.judge.mkdir()
    vol.judge.chmod(MADE)
    choice = vol.judge / "model.json"
    choice.write_text('{"schema": "bp-judge/1"}\n')
    choice.chmod(0o640)
    old = 1_600_000_000_000_000_000
    os.utime(choice, ns=(old, old))
    os.utime(vol.judge, ns=(old, old))
    before = snapshot(vol.root)
    for _ in range(2):
        r = vol.run()
        assert r.returncode == 0, r.stderr
        assert snapshot(vol.root) == before, "the root or judge/ changed"
        assert r.stderr == (f"judge-dir: {vol.judge} is in place ({vol.uid}:{vol.gid}, "
                            "drwxr-x---); left as it is\n")
    assert vol.judge.lstat().st_mtime_ns == old and choice.lstat().st_mtime_ns == old


def symlink_refused(vol: Vol) -> None:
    """judge/ a link to a directory that would pass every other check: refused, exit 5; the
    link and its target are left as they were."""
    target = vol.tmp / "elsewhere"
    target.mkdir()
    target.chmod(MADE)
    (target / "model.json").write_text("{}\n")
    vol.judge.symlink_to(target)
    before, target_before = snapshot(vol.root), snapshot(target)
    r = vol.run()
    assert r.returncode == 5, (r.returncode, r.stderr)
    assert r.stderr == (f"judge-dir: {vol.judge} is a symbolic link; refused "
                        "(it is left as it is)\n")
    assert snapshot(vol.root) == before and snapshot(target) == target_before


def raced_mkdir_accepted(vol: Vol) -> None:
    """The home app makes judge/ (0700, between its mkdir and its fchmod) after the program saw
    none and before its mkdir: the one mkdir (no -p) fails, and the directory is checked as an
    existing one, accepted and left 0700. A mkdir shim earlier on PATH plays the home app."""
    shim = vol.tmp / "shim"
    shim.mkdir()
    real = subprocess.run(["sh", "-c", "command -v mkdir"], capture_output=True, text=True,
                          check=True).stdout.strip()
    (shim / "mkdir").write_text(
        f'#!/bin/sh\n{real} -m 0700 "{vol.judge}"\nexec {real} "$@"\n')
    (shim / "mkdir").chmod(0o755)
    vol.path_prefix = str(shim)
    r = vol.run()
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert r.stderr == (f"judge-dir: {vol.judge} is in place ({vol.uid}:{vol.gid}, "
                        "drwx------); left as it is\n")
    assert mode_of(vol.judge) == 0o700


def made_group_writable_refused(vol: Vol) -> None:
    """The directory the program's own mkdir makes is held to the rule for one found in place:
    a mkdir shim earlier on PATH makes it 0770 (group-writable), and the program refuses it,
    exit 5, leaving it as it is."""
    shim = vol.tmp / "shim"
    shim.mkdir()
    real = subprocess.run(["sh", "-c", "command -v mkdir"], capture_output=True, text=True,
                          check=True).stdout.strip()
    (shim / "mkdir").write_text(f'#!/bin/sh\nexec {real} -m 0770 "$@"\n')
    (shim / "mkdir").chmod(0o755)
    vol.path_prefix = str(shim)
    r = vol.run()
    assert r.returncode == 5, (r.returncode, r.stderr)
    assert f"judge-dir: {vol.judge} has mode drwxrwx---" in r.stderr, r.stderr
    assert mode_of(vol.judge) == 0o770


# --- the tests -------------------------------------------------------------------------------


def test_a_made_group_writable_judge_is_refused(vol):
    made_group_writable_refused(vol)



def test_missing_judge_is_made_0750_and_nothing_else_is_written(vol):
    made_when_missing(vol)


def test_running_again_is_a_no_op(vol):
    made_when_missing(vol)
    before = snapshot(vol.root)
    r = vol.run()
    assert r.returncode == 0 and "is in place" in r.stderr, r.stderr
    assert snapshot(vol.root) == before


def test_a_correct_judge_is_left_exactly_as_it_was(vol):
    kept_when_present(vol)


def test_a_symlink_is_refused_and_its_target_untouched(vol):
    symlink_refused(vol)


def test_a_dangling_symlink_is_refused_and_nothing_is_made(vol):
    vol.judge.symlink_to(vol.tmp / "nowhere")
    r = vol.run()
    assert r.returncode == 5 and "is a symbolic link; refused" in r.stderr, r.stderr
    assert vol.judge.is_symlink() and not (vol.tmp / "nowhere").exists()


def test_a_file_is_refused_and_left_as_it_was(vol):
    vol.judge.write_text("not a directory\n")
    vol.judge.chmod(0o640)
    before = snapshot(vol.root)
    r = vol.run()
    assert r.returncode == 5, r.stderr
    assert r.stderr == (f"judge-dir: {vol.judge} is not a directory; refused "
                        "(it is left as it is)\n")
    assert snapshot(vol.root) == before


@pytest.mark.parametrize("mode", [0o770, 0o752, 0o755, 0o751, 0o754, 0o757, 0o1750, 0o777])
def test_a_group_writable_or_open_directory_is_refused_and_left_as_it_was(vol, mode):
    vol.judge.mkdir()
    vol.judge.chmod(mode)
    (vol.judge / "model.json").write_text("{}\n")
    before = snapshot(vol.root)
    r = vol.run()
    assert r.returncode == 5, (oct(mode), r.stderr)
    assert "writable by its group, open to others or an ACL" in r.stderr, r.stderr
    assert snapshot(vol.root) == before and mode_of(vol.judge) == mode


@pytest.mark.parametrize("mode", [0o750, 0o700, 0o740, 0o710, 0o2750])
def test_modes_without_group_write_or_other_bits_are_accepted(vol, mode):
    vol.judge.mkdir()
    vol.judge.chmod(mode)
    before = snapshot(vol.root)
    r = vol.run()
    assert r.returncode == 0, (oct(mode), r.stderr)
    assert snapshot(vol.root) == before


@pytest.mark.parametrize("which", ["uid", "gid"])
def test_another_owner_or_group_is_refused(vol, which):
    """The test user cannot make a directory of another owner, so it asks for one the
    directory does not have: the same comparison of ls's owner and group with 7108:7108."""
    vol.judge.mkdir()
    vol.judge.chmod(MADE)
    before = snapshot(vol.root)
    if which == "uid":
        vol.uid += 1
    else:
        vol.gid += 1
    r = vol.run()
    assert r.returncode == 5, r.stderr
    st = vol.judge.lstat()
    assert r.stderr == (f"judge-dir: {vol.judge} is owned by {st.st_uid}:{st.st_gid}, not "
                        f"{vol.uid}:{vol.gid}; refused (it is left as it is)\n")
    assert snapshot(vol.root) == before


@pytest.mark.skipif(os.geteuid() != 0, reason="chown to another owner needs root")
def test_another_real_owner_is_refused(vol):
    vol.judge.mkdir()
    vol.judge.chmod(MADE)
    os.chown(vol.judge, vol.uid + 1, vol.gid)
    r = vol.run()
    assert r.returncode == 5 and "is owned by" in r.stderr, r.stderr


def test_an_acl_mark_is_refused(vol):
    """ls marks an ACL with a + after the mode (GNU coreutils; BSD shows @ instead when the
    entry also has extended attributes, BusyBox shows neither), and an ACL can grant what the
    mode does not show, so a + is refused. An ls shim earlier on PATH adds the mark."""
    vol.judge.mkdir()
    vol.judge.chmod(MADE)
    shim = vol.tmp / "shim"
    shim.mkdir()
    real = subprocess.run(["sh", "-c", "command -v ls"], capture_output=True, text=True,
                          check=True).stdout.strip()
    (shim / "ls").write_text(
        f'#!/bin/sh\n{real} "$@" | sed \'s/^\\(d[-rwxsStT]\\{{9\\}}\\)[@.]*/\\1+/\'\n')
    (shim / "ls").chmod(0o755)
    vol.path_prefix = str(shim)
    before = snapshot(vol.root)
    r = vol.run()
    assert r.returncode == 5 and "has mode drwxr-x---+" in r.stderr, r.stderr
    assert snapshot(vol.root) == before


def test_a_judge_made_meanwhile_is_checked_as_an_existing_one(vol):
    raced_mkdir_accepted(vol)


def test_a_missing_or_linked_volume_root_is_refused(vol, tmp_path):
    vol.extra["BP_BPHOME_DATA_DIR"] = str(tmp_path / "absent")
    r = vol.run()
    assert r.returncode == 5 and "is missing" in r.stderr, r.stderr
    assert not (tmp_path / "absent").exists()
    link = tmp_path / "linked"
    link.symlink_to(vol.root)
    vol.extra["BP_BPHOME_DATA_DIR"] = str(link)
    r = vol.run()
    assert r.returncode == 5 and "is a symbolic link; refused" in r.stderr, r.stderr
    assert not vol.judge.exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes a 0555 directory anyway")
def test_a_root_it_cannot_write_is_refused_and_nothing_is_made(vol):
    vol.root.chmod(0o555)
    try:
        r = vol.run()
    finally:
        vol.root.chmod(0o755)
    assert r.returncode == 5 and "cannot make" in r.stderr, r.stderr
    assert not vol.judge.exists()


@pytest.mark.parametrize("extra, args", [({}, ("extra",)), ({"BP_JUDGE_UID": "7108x"}, ()),
                                          ({"BP_JUDGE_GID": "71 08"}, ()),
                                          ({"BP_JUDGE_UID": "-1"}, ())])
def test_arguments_and_malformed_ids_are_usage_errors(vol, extra, args):
    vol.extra.update(extra)
    r = vol.run(*args)
    assert r.returncode == 2, r.stderr
    assert not vol.judge.exists()


def test_the_program_is_init_style_posix_sh():
    text = PROGRAM.read_text()
    assert text.startswith("#!/bin/sh\n") and os.access(PROGRAM, os.X_OK)
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    body = "\n".join(code)
    assert "umask 027" in body
    assert "mkdir -p" not in body and "mkdir -m" not in body
    for word in ("chmod", "chown", "chgrp", "touch", "rm ", "mv ", "ln ", "stat "):
        assert word not in body, word


# --- script mutants: each must fail the scenario that names it ------------------------------


MUTANTS = [
    # mkdir -p succeeds on a judge/ made meanwhile, so the program says it "made" the 0700
    # directory the home app left; raced_mkdir_accepted requires "is in place" and fails.
    ("mkdir-p", 'if ! mkdir -- "$JUDGE" 2>/dev/null; then',
     'if ! mkdir -p -- "$JUDGE" 2>/dev/null; then', raced_mkdir_accepted),
    # A chmod of the root (to the volume's own 0700) is a write outside judge/.
    ("chmod-root", "JUDGE=$DATA/judge\n", 'JUDGE=$DATA/judge\nchmod 0700 "$DATA"\n',
     made_when_missing),
    ("chmod-root-when-present", "JUDGE=$DATA/judge\n",
     'JUDGE=$DATA/judge\nchmod 0700 "$DATA"\n', kept_when_present),
    # No rule applied to the directory the program just made (its owner and mode read only).
    ("no-check-after-mkdir",
     "the first start fail and the second pass.\ncheck_judge\n",
     'the first start fail and the second pass.\nmeta "$JUDGE"\n', made_group_writable_refused),
    # A marker file in the root.
    ("marker-file", 'printf \'%s: made %s',
     ': > "$DATA/.judge-dir-ran"\nprintf \'%s: made %s', made_when_missing),
    # Following a link: no link check, and the listing of judge/ through it (a trailing /).
    ("follow-symlink", 'meta "$JUDGE"\n',
     'meta "$JUDGE/"\n', symlink_refused, ('  if [ -L "$JUDGE" ]; then\n'
                                            '    die 5 "$JUDGE is a symbolic link',
                                            '  if false; then\n'
                                            '    die 5 "$JUDGE is a symbolic link')),
]


def mutate(tmp: Path, old: str, new: str, more: tuple[str, str] | None) -> Path:
    text = PROGRAM.read_text()
    for o, n in ((old, new), *((more,) if more else ())):
        assert text.count(o) == 1, f"mutation anchor not unique in judge-dir: {o!r}"
        text = text.replace(o, n)
    out = tmp / "mutant" / "judge-dir"
    out.parent.mkdir()
    out.write_text(text)
    out.chmod(0o755)
    return out


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("mutant", MUTANTS, ids=[m[0] for m in MUTANTS])
def test_mutant_fails_its_scenario(tmp_path, shell, mutant):
    _, old, new, scenario, *more = mutant
    program = mutate(tmp_path, old, new, more[0] if more else None)
    # The real program passes the scenario in a fresh directory, the mutant does not.
    (tmp_path / "real").mkdir()
    scenario(Vol(tmp_path / "real", shell))
    (tmp_path / "mut").mkdir()
    with pytest.raises(AssertionError):
        scenario(Vol(tmp_path / "mut", shell, program))
