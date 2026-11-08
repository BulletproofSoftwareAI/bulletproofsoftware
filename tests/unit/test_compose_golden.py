"""Golden pinning of what every container runs (owner ruling 2026-11-08: "Pin exact commands").

REVIEW RULE. tests/unit/golden/compose-commands*.json pin, per service, the exact
entrypoint, command, health check (test and timings), user, groups, capabilities,
security options, read-only flag, networks, ports, mounts, tmpfs, environment,
image, dependencies and the set of keys, as `docker compose config --format json`
resolves them. Any change to these is a change to what runs, so:
  1. a golden change is committed in the SAME commit as the compose change that
     causes it, never on its own;
  2. it is regenerated only with `python3 tests/unit/golden/regen.py
     --i-reviewed-the-diff`, after reading the diff that command prints;
  3. the reviewer reads the golden diff, not only the compose diff.
The pattern rules in test_compose_config.py stay as a second layer: they explain
why a command is unsafe; this test makes any unreviewed change fail, including
variants no pattern anticipates.
"""

from __future__ import annotations

import difflib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
sys.path.insert(0, str(GOLDEN_DIR))
import regen  # noqa: E402

REGEN = "python3 tests/unit/golden/regen.py --i-reviewed-the-diff"


def golden(name: str) -> dict:
    return json.loads((GOLDEN_DIR / name).read_text())


def mismatch_report(want: dict, got: dict) -> str:
    """A unified diff per service (and for the stack-level fields) that differs."""
    parts = []
    names = sorted(set(want["services"]) | set(got["services"]))
    for name in names:
        a = regen.render(want["services"].get(name) or {}).splitlines(keepends=True)
        b = regen.render(got["services"].get(name) or {}).splitlines(keepends=True)
        if a != b:
            parts.append("".join(difflib.unified_diff(a, b, f"golden/{name}", f"compose/{name}")))
    for key in ("name", "volumes", "networks"):
        if want.get(key) != got.get(key):
            parts.append(f"--- golden {key}: {want.get(key)!r}\n+++ compose {key}: {got.get(key)!r}\n")
    return "".join(parts)


def check(golden_name: str, files: tuple[str, ...], root: Path = REPO_ROOT) -> str:
    got = regen.project(regen.compose_model(files, root))
    want = golden(golden_name)
    return "" if got == want else mismatch_report(want, got)


@pytest.mark.parametrize("golden_name, files", sorted(regen.GOLDENS.items()))
def test_service_runtime_matches_golden(golden_name, files):
    report = check(golden_name, files)
    assert not report, (f"{' + '.join(files)} differs from tests/unit/golden/{golden_name}:\n"
                        f"{report}\nIf the change is intended and reviewed, regenerate with:\n"
                        f"  {REGEN}\nand commit the golden with the compose change.")


def test_goldens_cover_every_service_and_no_host_path():
    for name in regen.GOLDENS:
        text = (GOLDEN_DIR / name).read_text()
        assert str(REPO_ROOT) not in text and str(Path.home()) not in text
        assert set(json.loads(text)["services"]) == {
            "init", "postgres", "qdrant", "valkey", "python-services", "front"}


def test_regen_refuses_without_the_review_flag(tmp_path, monkeypatch, capsys):
    golden_copy = tmp_path / "golden"
    golden_copy.mkdir()
    for name in regen.GOLDENS:
        (golden_copy / name).write_text("{}\n")
    monkeypatch.setattr(regen, "HERE", golden_copy)
    assert regen.main([]) == 1
    out = capsys.readouterr()
    assert "refusing to write" in out.err
    assert "+++ b/tests/unit/golden/compose-commands.json" in out.out
    assert all((golden_copy / n).read_text() == "{}\n" for n in regen.GOLDENS)
    assert regen.main(["--i-reviewed-the-diff"]) == 0
    assert all((golden_copy / n).read_text() == (GOLDEN_DIR / n).read_text() for n in regen.GOLDENS)


# --- near-variants the deny-list rules could miss; the golden must catch each -------

VALKEY_HEALTH = "ping | grep -qx PONG"
POSTGRES_HEALTH = "grep -qx 1\n"
FRONT_TEST = ('      # The image\'s check asks /healthz, which passes only when every service does.\n'
              '      test: ["CMD", "/opt/bp/bin/healthcheck"]')
PY_TEST = ("      # The image's check exercises each service it supervises.\n"
           '      test: ["CMD", "/opt/bp/bin/healthcheck"]')
QDRANT_GROUPS = '    group_add: ["7002"]\n'
VALKEY_USER = '    user: "999:1000"\n'
GOLDEN_MUTANTS = [
    ("or-subshell-true", VALKEY_HEALTH, VALKEY_HEALTH + " || (true)"),
    ("or-group-true", VALKEY_HEALTH, VALKEY_HEALTH + " || { true; }"),
    ("or-quoted-true", VALKEY_HEALTH, VALKEY_HEALTH + " || 'true'"),
    ("exit-quoted-0", PY_TEST, '      test: ["CMD-SHELL", "exit \'0\'"]'),
    ("set-plus-o-errexit", 'REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli',
     'set +o errexit; REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli'),
    ("cmd-echo-ok", FRONT_TEST, '      test: ["CMD", "echo", "ok"]'),
    ("semicolon-echo-ok", POSTGRES_HEALTH, "grep -qx 1; echo ok\n"),
    ("newline-trailing-true", FRONT_TEST, '      test: ["CMD-SHELL", "/opt/bp/bin/healthcheck\\ntrue"]'),
    ("valkey-cli-a-literal", 'REDISCLI_AUTH="$$(cat /secrets/valkey/password)"\n          valkey-cli',
     "valkey-cli -a hunter2hunter2"),
    ("pass-flag", VALKEY_USER, VALKEY_USER + '    command: ["--pass", "hunter2hunter2"]\n'),
    ("token-file-value", QDRANT_GROUPS, QDRANT_GROUPS + '    command: ["--token-file-value=hunter2"]\n'),
    ("auth-header", QDRANT_GROUPS, QDRANT_GROUPS + '    command: ["--auth-header=hunter2"]\n'),
    ("split-flag-in-healthcheck", PY_TEST,
     '      test: ["CMD", "/opt/bp/bin/healthcheck", "--token", "hunter2hunter2"]'),
]


def mutant_root(tmp_path: Path, old: str, new: str) -> Path:
    """A scratch copy of compose.yaml and compose.test.yaml with one mutation."""
    text = (REPO_ROOT / "compose.yaml").read_text()
    assert text.count(old) == 1, f"mutation anchor not unique in compose.yaml: {old!r}"
    (tmp_path / "compose.yaml").write_text(text.replace(old, new))
    (tmp_path / "compose.test.yaml").write_text((REPO_ROOT / "compose.test.yaml").read_text())
    return tmp_path


def test_unmodified_copy_matches_golden(tmp_path):
    root = mutant_root(tmp_path, "name: bulletproofsoftware\n", "name: bulletproofsoftware\n")
    for golden_name, files in regen.GOLDENS.items():
        assert check(golden_name, files, root) == ""


@pytest.mark.parametrize("old, new", [m[1:] for m in GOLDEN_MUTANTS], ids=[m[0] for m in GOLDEN_MUTANTS])
def test_golden_kills_mutant(tmp_path, old, new):
    root = mutant_root(tmp_path, old, new)
    for golden_name, files in regen.GOLDENS.items():
        assert check(golden_name, files, root) != "", golden_name
