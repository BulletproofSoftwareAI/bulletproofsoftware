"""The files the home app hands to one other service (W12c and W12, 2026-11-23;
home/bphome/shares.py): the step-up TOTP copy for compliance and the Ollama address for the
relay. Written atomically, 0440 with the share's own group; the step-up copy exists exactly
while an admin record does; the address follows ollama.json and survives an admin reset; a
directory that is not this app's, with that group and closed to others, gets nothing."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "home"))
sys.path.insert(0, str(HERE))

from bphome import admin, shares  # noqa: E402
from bphome.setupform import OLLAMA_FILE, OLLAMA_SCHEMA  # noqa: E402
from bphome.store import Store  # noqa: E402
from test_bphome_gate import example_admin  # noqa: E402

GID = os.getgid()


def share_dir(tmp_path: Path, name: str, mode: int = 0o2750) -> Path:
    d = tmp_path / name
    d.mkdir()
    os.chmod(d, mode)
    return d


@pytest.fixture
def world(tmp_path):
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    step_up = shares.Share(share_dir(tmp_path, "step-up"), "totp-secret", GID, "step-up")
    settings = shares.Share(share_dir(tmp_path, "settings"), "ollama-url", GID, "settings")
    return Store(data), step_up, settings


def put_ollama(store: Store, url: str) -> None:
    store.write(OLLAMA_FILE, json.dumps({"schema": OLLAMA_SCHEMA, "url": url,
                                         "checked": "2026-11-23T00:00:00Z",
                                         "models": []}).encode("ascii") + b"\n")


def held(share: shares.Share) -> tuple[bytes, int, int] | None:
    p = share.directory / share.name
    if not p.exists():
        return None
    st = p.lstat()
    return p.read_bytes(), stat.S_IMODE(st.st_mode), st.st_gid


def test_the_constants_are_the_contract():
    """Read from the source: conftest's _no_host_shares replaces both shares in every test."""
    import ast
    tree = ast.parse((HERE.parents[1] / "home/bphome/shares.py").read_text())
    found = {t.id: ast.unparse(node.value) for node in tree.body if isinstance(node, ast.Assign)
             for t in node.targets if isinstance(t, ast.Name)}
    assert found["STEP_UP"] == ("Share(Path('/secrets/step-up'), 'totp-secret', 7018, "
                                "'the step-up TOTP copy')")
    assert found["SETTINGS"] == ("Share(Path('/settings'), 'ollama-url', 7019, "
                                 "'the Ollama address for the relay')")
    assert shares.MODE == 0o440


def test_setup_writes_the_step_up_copy_and_reset_removes_it(world, monkeypatch):
    store, step_up, settings = world
    monkeypatch.setattr(shares, "STEP_UP", step_up)
    monkeypatch.setattr(shares, "SETTINGS", settings)
    assert shares.sync(store, (step_up, settings)) == []
    assert held(step_up) is None and held(settings) is None
    record = example_admin()
    store.publish_admin(record)
    put_ollama(store, "http://host.docker.internal:11434")
    assert shares.sync(store, (step_up, settings)) == []
    assert held(step_up) == (record.totp_secret.encode("ascii"), 0o440, GID)
    assert held(settings) == (b"http://host.docker.internal:11434", 0o440, GID)
    assert sorted(os.listdir(step_up.directory)) == ["totp-secret"]  # no temporary file left
    # The admin reset removes the record; the next sync removes the copy, keeps the address.
    admin.remove(store, admin.RESET_FILES)
    assert shares.sync(store, (step_up, settings)) == []
    assert held(step_up) is None
    assert held(settings) == (b"http://host.docker.internal:11434", 0o440, GID)


def test_a_changed_address_replaces_the_file_and_an_unchanged_one_is_left_alone(world):
    store, _, settings = world
    put_ollama(store, "http://10.0.0.5:11434")
    assert shares.write(settings, b"http://10.0.0.5:11434") is True
    inode = (settings.directory / settings.name).stat().st_ino
    assert shares.sync(store, (settings,)) == []
    assert (settings.directory / settings.name).stat().st_ino == inode  # not rewritten
    put_ollama(store, "http://10.0.0.6:11434")
    assert shares.sync(store, (settings,)) == []
    assert held(settings)[0] == b"http://10.0.0.6:11434"
    assert (settings.directory / settings.name).stat().st_ino != inode  # renamed over


def test_a_temp_file_a_killed_write_left_is_swept_and_never_blocks(world):
    """r1 finding 2: a write killed between its create and its rename leaves a temp file;
    the next write (or removal) removes it and goes on, whatever the pid. Temp names are
    random, never the pid's."""
    _, step_up, _ = world
    left = step_up.directory / f".{step_up.name}.{os.getpid()}.tmp"
    left.write_bytes(b"half")
    other = step_up.directory / f".{step_up.name}.0123456789abcdef.tmp"
    other.write_bytes(b"half")
    assert shares.write(step_up, b"A" * 32) is True
    assert sorted(os.listdir(step_up.directory)) == ["totp-secret"]
    (step_up.directory / f".{step_up.name}.1.tmp").write_bytes(b"half")
    assert shares.remove(step_up) is True
    assert os.listdir(step_up.directory) == []
    source = (HERE.parents[1] / "home/bphome/shares.py").read_text()
    assert "getpid" not in source and "secrets.token_hex(8)" in source


@pytest.mark.parametrize("mode", [0o2757, 0o2755, 0o2751, 0o2770, 0o2730])
def test_a_directory_open_to_others_gets_nothing(tmp_path, mode):
    d = share_dir(tmp_path, "open", mode)
    share = shares.Share(d, "totp-secret", GID, "step-up")
    with pytest.raises(shares.ShareError) as err:
        shares.write(share, b"A" * 32)
    assert "A" * 32 not in str(err.value)
    assert os.listdir(d) == []


def test_a_directory_of_another_group_or_a_link_gets_nothing(tmp_path):
    d = share_dir(tmp_path, "real")
    other = shares.Share(d, "totp-secret", GID + 1, "step-up")
    with pytest.raises(shares.ShareError):
        shares.write(other, b"A" * 32)
    link = tmp_path / "link"
    link.symlink_to(d)
    with pytest.raises(shares.ShareError):
        shares.write(shares.Share(link, "totp-secret", GID, "step-up"), b"A" * 32)
    assert os.listdir(d) == []


def test_a_link_in_place_of_the_file_is_never_followed(world, tmp_path):
    _, step_up, _ = world
    target = tmp_path / "elsewhere"
    target.write_bytes(b"keep")
    (step_up.directory / step_up.name).symlink_to(target)
    shares.write(step_up, b"B" * 32)
    assert target.read_bytes() == b"keep"
    assert not (step_up.directory / step_up.name).is_symlink()
    assert held(step_up) == (b"B" * 32, 0o440, GID)


def test_one_share_s_problem_does_not_stop_the_other(world, tmp_path):
    store, _, settings = world
    store.publish_admin(example_admin())
    put_ollama(store, "http://10.0.0.5:11434")
    broken = shares.Share(tmp_path / "missing", "totp-secret", GID, "the step-up TOTP copy")
    problems = shares.sync(store, (broken, settings))
    assert len(problems) == 1 and problems[0].startswith("the step-up TOTP copy:")
    assert example_admin().totp_secret not in problems[0]
    assert held(settings)[0] == b"http://10.0.0.5:11434"


def test_a_reset_removes_the_step_up_copy_before_the_admin_record(world, monkeypatch):
    """r1 finding 9: bphome-admin reset removes compliance's TOTP copy first, so a reset
    killed before the record goes leaves no old key readable by compliance."""
    import io

    store, step_up, settings = world
    monkeypatch.setattr(shares, "STEP_UP", step_up)
    monkeypatch.setattr(shares, "SETTINGS", settings)
    store.publish_admin(example_admin())
    assert shares.sync(store, (step_up, settings)) == []
    assert held(step_up) is not None

    class Killed(BaseException):
        pass

    def killed(*_args):
        raise Killed

    monkeypatch.setattr(admin, "remove", killed)
    with pytest.raises(Killed):
        admin.reset(store, io.StringIO(admin.RESET_WORD + "\n"), io.StringIO(), io.StringIO(),
                    lambda: 1_800_000_000.0)
    assert held(step_up) is None
    assert store.read_admin() is not None  # the record itself was not reached


def test_a_reset_that_cannot_withdraw_the_copy_changes_nothing(world, monkeypatch):
    """Review W12 r2, finding 1: when the step-up copy cannot be removed, reset exits 1 and
    the admin record stays, so compliance never keeps a key whose admin is gone."""
    import io

    store, step_up, settings = world
    monkeypatch.setattr(shares, "STEP_UP", step_up)
    monkeypatch.setattr(shares, "SETTINGS", settings)
    store.publish_admin(example_admin())
    assert shares.sync(store, (step_up, settings)) == []

    def refused(_share):
        raise shares.ShareError("the step-up TOTP copy cannot be removed (EACCES)")

    monkeypatch.setattr(shares, "remove", refused)
    err = io.StringIO()
    assert admin.reset(store, io.StringIO(admin.RESET_WORD + "\n"), io.StringIO(), err,
                       lambda: 1_800_000_000.0) == 1
    assert "nothing was removed" in err.getvalue()
    assert store.read_admin() is not None and held(step_up) is not None


def test_an_address_that_is_not_ascii_leaves_the_share_as_it_is(world, monkeypatch):
    """Review W12 r2, finding 3: a value that cannot be ASCII never stops the app."""
    store, _, settings = world
    put_ollama(store, "http://10.0.0.5:11434")

    class Odd:
        display = "http://hôst:11434"

    monkeypatch.setattr(shares, "stored_address", lambda _store: Odd())
    assert shares.SETTINGS.name not in shares.wanted(store)
    assert shares.sync(store, (settings,)) == []

