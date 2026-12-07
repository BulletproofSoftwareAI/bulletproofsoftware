"""build/check_npm_cooldown.py: the 14-day cooldown for a Node component's npm packages, offline.

The checker reads a component's package-lock.json (lockfileVersion 2 or 3). `record` asks
the npm registry when each locked version was published and what integrity it serves,
and writes a dated record; `verify` checks a lock against a record with no network, as
the image build does before `npm ci` (Task 2.2, S2). Here the registry is a fake.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "build"))
import check_npm_cooldown as cnc  # noqa: E402

SHA = "sha512-" + "A" * 86 + "=="
SHA_B = "sha512-" + "B" * 86 + "=="
SHA_C = "sha512-" + "C" * 86 + "=="


def lock(packages: dict, version: int = 3) -> dict:
    return {"name": "app", "version": "1.0.0", "lockfileVersion": version, "requires": True,
            "packages": {"": {"name": "app", "version": "1.0.0"}, **packages}}


def pkg(name: str, version: str, integrity: str = SHA, **extra) -> dict:
    base = name.rsplit("/", 1)[-1]
    return {"version": version,
            "resolved": f"https://registry.npmjs.org/{name}/-/{base}-{version}.tgz",
            "integrity": integrity, **extra}


GOOD = lock({
    "node_modules/hono": pkg("hono", "4.12.3"),
    "node_modules/@modelcontextprotocol/sdk": pkg("@modelcontextprotocol/sdk", "1.29.0", SHA_B),
    "node_modules/express/node_modules/qs": pkg("qs", "6.14.0", SHA_C),
    "node_modules/vitest": pkg("vitest", "4.0.1", dev=True),
})


# --- reading the lock ---------------------------------------------------------------


def test_entries_reads_names_versions_and_integrity():
    got = cnc.entries(GOOD)
    assert [(e.name, e.version, e.integrity, e.dev) for e in got] == [
        ("@modelcontextprotocol/sdk", "1.29.0", SHA_B, False),
        ("hono", "4.12.3", SHA, False),
        ("qs", "6.14.0", SHA_C, False),
        ("vitest", "4.0.1", SHA, True),
    ]


def test_entries_can_leave_out_dev_packages():
    assert [e.name for e in cnc.entries(GOOD, omit_dev=True)] == [
        "@modelcontextprotocol/sdk", "hono", "qs"]


def test_the_same_package_twice_is_one_entry():
    doc = lock({"node_modules/qs": pkg("qs", "6.14.0", SHA_C),
                "node_modules/express/node_modules/qs": pkg("qs", "6.14.0", SHA_C)})
    assert [(e.name, e.version) for e in cnc.entries(doc)] == [("qs", "6.14.0")]


def test_a_name_field_wins_over_the_folder_name():
    """npm aliases ("x": "npm:real@1") record the real package in "name"."""
    doc = lock({"node_modules/alias": {**pkg("real-pkg", "2.0.0"), "name": "real-pkg"}})
    assert [(e.name, e.version) for e in cnc.entries(doc)] == [("real-pkg", "2.0.0")]


@pytest.mark.parametrize("packages, needle", [
    ({"node_modules/x": {**pkg("x", "1.0.0"), "link": True}}, "a link"),
    ({"node_modules/x": {**pkg("x", "1.0.0"), "resolved": "git+https://github.com/a/x.git#abc"}},
     "not a tarball on https://registry.npmjs.org/"),
    ({"node_modules/x": {**pkg("x", "1.0.0"),
                         "resolved": "https://registry.example.com/x/-/x-1.0.0.tgz"}},
     "not a tarball on https://registry.npmjs.org/"),
    ({"node_modules/x": {**pkg("x", "1.0.0"),
                         "resolved": "https://registry.npmjs.org/x/-/x-1.0.1.tgz"}},
     "names another version"),
    ({"node_modules/x": {**pkg("x", "1.0.0"),
                         "resolved": "https://registry.npmjs.org/y/-/y-1.0.0.tgz"}},
     "names another package"),
    ({"node_modules/x": pkg("x", "1.0.0", "sha1-abc=")}, "no sha512 integrity"),
    ({"node_modules/x": {k: v for k, v in pkg("x", "1.0.0").items() if k != "integrity"}},
     "no sha512 integrity"),
    ({"node_modules/x": {k: v for k, v in pkg("x", "1.0.0").items() if k != "version"}},
     "no version"),
    ({"node_modules/x": {**pkg("x", "1.0.0"), "inBundle": True}}, "bundled"),
    ({"lib/x": pkg("x", "1.0.0")}, "not under node_modules/"),
    ({"node_modules/X Y": pkg("X Y", "1.0.0")}, "not a valid package name"),
    ({"node_modules/x": pkg("x", "1.0.0 || 2")}, "not an exact version"),
])
def test_entries_refuses_anything_but_registry_tarballs(packages, needle):
    with pytest.raises(cnc.LockError, match=needle):
        cnc.entries(lock(packages))


@pytest.mark.parametrize("doc, needle", [
    ({"lockfileVersion": 1, "dependencies": {}}, "lockfileVersion 2 or 3"),
    ({"lockfileVersion": 3}, "no packages"),
    ([], "not a package-lock"),
])
def test_entries_refuses_other_lock_formats(doc, needle):
    with pytest.raises(cnc.LockError, match=needle):
        cnc.entries(doc)


# --- record (registry faked) --------------------------------------------------------


class Registry:
    """A fake registry: (name -> {version: (published ISO time, integrity)})."""

    def __init__(self, data: dict[str, dict[str, tuple[str, str]]]):
        self.data = data
        self.asked: list[str] = []

    def __call__(self, name: str) -> dict:
        self.asked.append(name)
        if name not in self.data:
            raise OSError("HTTP Error 404: Not Found")
        versions = self.data[name]
        return {"name": name,
                "time": {v: t for v, (t, _) in versions.items()},
                "versions": {v: {"dist": {"integrity": i}} for v, (_, i) in versions.items()}}


REG = {
    "hono": {"4.12.3": ("2026-09-30T10:00:00.000Z", SHA)},
    "@modelcontextprotocol/sdk": {"1.29.0": ("2026-10-02T08:30:00.000Z", SHA_B)},
    "qs": {"6.14.0": ("2025-01-01T00:00:00.000Z", SHA_C)},
    "vitest": {"4.0.1": ("2026-10-25T23:59:59.000Z", SHA)},
}


def write_lock(tmp_path: Path, doc: dict) -> Path:
    p = tmp_path / "package-lock.json"
    p.write_text(json.dumps(doc))
    return p


def test_record_writes_every_package_with_its_publish_time(tmp_path, monkeypatch, capsys):
    reg = Registry(REG)
    monkeypatch.setattr(cnc, "fetch_packument", reg)
    out = tmp_path / "npm.published"
    rc = cnc.main(["record", str(write_lock(tmp_path, GOOD)), "2026-10-25", str(out)])
    assert rc == 0, capsys.readouterr().err
    assert out.read_text() == (
        "cutoff=2026-10-25\nscope=all\n"
        f"@modelcontextprotocol/sdk 1.29.0 2026-10-02T08:30:00Z {SHA_B}\n"
        f"hono 4.12.3 2026-09-30T10:00:00Z {SHA}\n"
        f"qs 6.14.0 2025-01-01T00:00:00Z {SHA_C}\n"
        f"vitest 4.0.1 2026-10-25T23:59:59Z {SHA}\n")
    # One registry request per package name; a scoped name is escaped in the URL only.
    assert sorted(reg.asked) == sorted(REG)
    assert cnc.packument_url("@modelcontextprotocol/sdk") == \
        "https://registry.npmjs.org/@modelcontextprotocol%2Fsdk"


def test_record_production_scope_leaves_out_dev(tmp_path, monkeypatch):
    monkeypatch.setattr(cnc, "fetch_packument", Registry(REG))
    out = tmp_path / "npm.published"
    assert cnc.main(["record", str(write_lock(tmp_path, GOOD)), "2026-10-25", str(out),
                     "--omit-dev"]) == 0
    lines = out.read_text().splitlines()
    assert lines[:2] == ["cutoff=2026-10-25", "scope=production"]
    assert [ln.split()[0] for ln in lines[2:]] == ["@modelcontextprotocol/sdk", "hono", "qs"]


def test_record_refuses_a_package_younger_than_the_cutoff(tmp_path, monkeypatch, capsys):
    reg = dict(REG, hono={"4.12.3": ("2026-10-26T00:00:01.000Z", SHA)})
    monkeypatch.setattr(cnc, "fetch_packument", Registry(reg))
    out = tmp_path / "npm.published"
    rc = cnc.main(["record", str(write_lock(tmp_path, GOOD)), "2026-10-25", str(out)])
    err = capsys.readouterr().err
    assert rc == 1
    assert "younger than 2026-10-25: hono 4.12.3 published 2026-10-26T00:00:01Z" in err
    # The record is still written, as the Go checker does, so the dates can be read.
    assert "hono 4.12.3 2026-10-26T00:00:01Z" in out.read_text()


@pytest.mark.parametrize("reg, needle", [
    ({k: v for k, v in REG.items() if k != "qs"}, "lookup failed: qs 6.14.0"),
    (dict(REG, qs={"6.13.0": ("2025-01-01T00:00:00.000Z", SHA_C)}),
     "lookup failed: qs 6.14.0: the registry lists no such version"),
    (dict(REG, qs={"6.14.0": ("2025-01-01T00:00:00.000Z", SHA)}),
     "qs 6.14.0: the registry serves integrity sha512-AAAA"),
])
def test_record_refuses_what_the_registry_does_not_confirm(tmp_path, monkeypatch, capsys, reg,
                                                           needle):
    monkeypatch.setattr(cnc, "fetch_packument", Registry(reg))
    rc = cnc.main(["record", str(write_lock(tmp_path, GOOD)), "2026-10-25",
                   str(tmp_path / "out")])
    assert rc == 1
    assert needle in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["record"], ["record", "a", "b"], ["verify", "a"],
                                  ["record", "lock", "25.10.2026", "out"], ["other", "a", "b"]])
def test_usage_errors_exit_2(tmp_path, monkeypatch, argv):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lock").write_text(json.dumps(GOOD))
    assert cnc.main(argv) == 2


# --- verify (offline) ---------------------------------------------------------------


def record_text(cutoff: str = "2026-10-25", scope: str = "all", drop: str | None = None,
                **changes: str) -> str:
    rows = {"@modelcontextprotocol/sdk": ("1.29.0", "2026-10-02T08:30:00Z", SHA_B),
            "hono": ("4.12.3", "2026-09-30T10:00:00Z", SHA),
            "qs": ("6.14.0", "2025-01-01T00:00:00Z", SHA_C),
            "vitest": ("4.0.1", "2026-10-25T23:59:59Z", SHA)}
    for name, line in changes.items():
        rows[name.replace("__", "/").replace("_at_", "@")] = tuple(line.split())
    if drop:
        rows.pop(drop)
    body = "".join(f"{n} {v} {t} {i}\n" for n, (v, t, i) in sorted(rows.items()))
    return f"cutoff={cutoff}\nscope={scope}\n{body}"


NOW = dt.date(2026, 11, 15)


def test_verify_accepts_the_matching_record():
    assert cnc.verify(GOOD, record_text(), NOW) == []


@pytest.mark.parametrize("text, needle", [
    (record_text(drop="qs"), "qs 6.14.0 is locked but not in the record"),
    (record_text() + f"left-pad 1.3.0 2016-03-23T00:00:00Z {SHA}\n",
     "left-pad 1.3.0 is in the record but not locked"),
    (record_text(hono=f"4.12.3 2026-09-30T10:00:00Z {SHA_B}"),
     "hono 4.12.3: the lock's integrity differs from the record"),
    (record_text(hono=f"4.12.3 2026-10-26T00:00:00Z {SHA}"),
     "hono 4.12.3 was published 2026-10-26T00:00:00Z, after the cutoff 2026-10-25"),
    (record_text(cutoff="2026-11-02"), "the cutoff 2026-11-02 is less than 14 days before"),
    (record_text(scope="production"), "the record covers scope production"),
    ("scope=all\n", "the record must start with cutoff=YYYY-MM-DD"),
    ("cutoff=2026-10-25\n", "the record's second line must be scope=all or scope=production"),
    (record_text() + "hono 4.12.3\n", "malformed record line"),
])
def test_verify_refuses_any_difference(text, needle):
    problems = cnc.verify(GOOD, text, NOW)
    assert any(needle in p for p in problems), problems


def test_verify_production_scope_ignores_dev_packages():
    text = record_text(scope="production", drop="vitest")
    assert cnc.verify(GOOD, text, NOW, omit_dev=True) == []
    assert any("vitest 4.0.1 is locked but not in the record" in p
               for p in cnc.verify(GOOD, text, NOW, omit_dev=False))


def test_verify_cli(tmp_path, capsys):
    lock_path = write_lock(tmp_path, GOOD)
    rec = tmp_path / "npm.published"
    rec.write_text(record_text())
    assert cnc.main(["verify", str(lock_path), str(rec), "--now", "2026-11-15"]) == 0
    assert capsys.readouterr().out == (
        "check_npm_cooldown: 4 locked packages, all in the record, published on or before "
        "2026-10-25\n")
    rec.write_text(record_text(drop="hono"))
    assert cnc.main(["verify", str(lock_path), str(rec), "--now", "2026-11-15"]) == 1
    assert "hono 4.12.3 is locked but not in the record" in capsys.readouterr().err


# --- the owner's exception (2026-12-07: cross-spawn 7.1.1 only) -------------------------

RULED = ("cross-spawn", "7.1.1")
RULED_SHA = cnc.EXCEPTIONS[RULED][0]
RULING = "ruling=owner-2026-12-07 fixes=CVE-2026-137197,CVE-2026-137198,CVE-2026-137199"
EXCEPTION_LINE = f"exception=cross-spawn 7.1.1 {RULING}\n"
# Published after the cutoff 2026-11-21, before the build on 2026-12-07.
YOUNG = "2026-11-28T23:09:49Z"
LATER = dt.date(2026, 12, 7)


def young_lock(name: str = "cross-spawn", version: str = "7.1.1", integrity: str = RULED_SHA):
    return lock({**GOOD["packages"], f"node_modules/{name}": pkg(name, version, integrity)})


def young_record(name: str = "cross-spawn", version: str = "7.1.1", integrity: str = RULED_SHA,
                 exception: str = EXCEPTION_LINE) -> str:
    head, scope, body = record_text(cutoff="2026-11-21").split("\n", 2)
    rows = sorted(body.splitlines() + [f"{name} {version} {YOUNG} {integrity}"])
    return f"{head}\n{scope}\n{exception}" + "".join(f"{r}\n" for r in rows)


def test_the_one_entry_is_the_owner_s_ruling():
    assert cnc.EXCEPTIONS == {RULED: (
        "sha512-5C1f5EJPk6MZcJQRmWrfv8T5Vo+9H/OIZTOJdrTAZlmQDeMdmZxMQD6IHJMkvmF253SajbDvJ8UHJy3xjj9tyA==",
        RULING)}


def test_verify_accepts_cross_spawn_7_1_1_under_the_ruling():
    assert cnc.verify(young_lock(), young_record(), LATER) == []


@pytest.mark.parametrize("doc, text, needle", [
    # Another version of the same package, its record line naming the same ruling.
    (young_lock(version="7.1.2"),
     young_record(version="7.1.2", exception=EXCEPTION_LINE.replace("7.1.1", "7.1.2")),
     "cross-spawn 7.1.2 was published 2026-11-28T23:09:49Z, after the cutoff 2026-11-21"),
    (young_lock(version="7.1.2"),
     young_record(version="7.1.2", exception=EXCEPTION_LINE.replace("7.1.1", "7.1.2")),
     "is not an exception the owner ruled"),
    # Another package under the same ruling.
    (young_lock("hono-extra", "1.0.0", SHA),
     young_record("hono-extra", "1.0.0", SHA, f"exception=hono-extra 1.0.0 {RULING}\n"),
     "hono-extra 1.0.0 was published 2026-11-28T23:09:49Z, after the cutoff 2026-11-21"),
    # The ruled version without its exception line.
    (young_lock(), young_record(exception=""),
     "cross-spawn 7.1.1 was published 2026-11-28T23:09:49Z, after the cutoff 2026-11-21"),
    # The exception line with the ruling cut short (one CVE missing) or misdated.
    (young_lock(), young_record(exception=EXCEPTION_LINE.replace(",CVE-2026-137199", "")),
     "is not an exception the owner ruled"),
    (young_lock(), young_record(exception=EXCEPTION_LINE.replace("2026-12-07", "2026-12-08")),
     "is not an exception the owner ruled"),
    (young_lock(), young_record(exception="exception=cross-spawn 7.1.1\n"),
     "is not an exception the owner ruled"),
    # The ruled name and version, but a tarball other than the one ruled on.
    (young_lock(integrity=SHA_B), young_record(integrity=SHA_B),
     "after the cutoff 2026-11-21: not the integrity the owner's exception names"),
    # An exception line left in a record whose lock no longer needs it.
    (GOOD, record_text(cutoff="2026-11-21").replace("scope=all\n", "scope=all\n" + EXCEPTION_LINE),
     "the record's exception for cross-spawn 7.1.1 covers no locked package"),
])
def test_verify_refuses_everything_else_young(doc, text, needle):
    problems = cnc.verify(doc, text, LATER)
    assert any(needle in p for p in problems), problems


def test_the_exception_does_not_lift_the_cutoff_s_own_age():
    """The ruling admits one package; the record's cutoff must still be 14 days old."""
    problems = cnc.verify(young_lock(), young_record(), dt.date(2026, 12, 4))
    assert problems == ["the cutoff 2026-11-21 is less than 14 days before 2026-12-04: the "
                        "record is not cooled yet"], problems


def test_verify_cli_under_the_exception_and_its_refusals_fail_closed(tmp_path, capsys):
    rec = tmp_path / "npm.published"
    rec.write_text(young_record())
    assert cnc.main(["verify", str(write_lock(tmp_path, young_lock())), str(rec),
                     "--now", "2026-12-07"]) == 0
    assert capsys.readouterr().out == (
        "check_npm_cooldown: 5 locked packages, all in the record, published on or before "
        f"2026-11-21; except under the owner's exception: cross-spawn 7.1.1 {RULING}\n")
    for doc, text in ((young_lock(), young_record(exception="")),
                      (young_lock(version="7.1.2"),
                       young_record(version="7.1.2",
                                    exception=EXCEPTION_LINE.replace("7.1.1", "7.1.2")))):
        rec.write_text(text)
        assert cnc.main(["verify", str(write_lock(tmp_path, doc)), str(rec),
                         "--now", "2026-12-07"]) == 1
        captured = capsys.readouterr()
        assert captured.out == "" and "after the cutoff 2026-11-21" in captured.err
