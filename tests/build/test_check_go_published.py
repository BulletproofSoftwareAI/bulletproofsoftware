"""build/check_go_published.py: the cooldown of Caddy's Go modules, checked in the build.

Offline: the module cache is a temporary tree of .info files shaped like the
ones proxy.golang.org serves, and the build time is passed in.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.path.insert(0, str(BUILD))
import check_go_cooldown as cgc  # noqa: E402
import check_go_published as cgp  # noqa: E402

NOW = dt.datetime(2026, 11, 9, 12, 0, 0, tzinfo=dt.timezone.utc)
RECORD = ("cutoff=2026-10-25\n"
          "github.com/BurntSushi/toml v1.5.0 2025-03-20T15:18:21Z\n"
          "github.com/caddyserver/caddy/v2 v2.11.7 2026-10-03T05:06:18Z\n"
          "golang.org/x/net v0.60.0 2026-10-08T17:22:58Z\n")
BUILDINFO = ("/caddy/caddy: go1.26.10\n"
             "\tpath\tcaddy\n"
             "\tmod\tcaddy\t(devel)\t\n"
             "\tdep\tgithub.com/BurntSushi/toml\tv1.5.0\th1:a=\n"
             "\tdep\tgithub.com/caddyserver/caddy/v2\tv2.11.7\th1:b=\n"
             "\tdep\tgolang.org/x/net\tv0.60.0\th1:c=\n"
             "\tbuild\t-trimpath=true\n")


def modcache(tmp_path: Path, record: str = RECORD, override: dict | None = None) -> Path:
    """A download cache with one .info per recorded module, as the proxy serves them."""
    root = tmp_path / "download"
    for line in record.splitlines()[1:]:
        mod, ver, when = line.split()
        info = {"Version": ver, "Time": when,
                "Origin": {"VCS": "git", "URL": "https://example.invalid", "Ref": f"refs/tags/{ver}"}}
        info.update((override or {}).get(mod, {}))
        d = root / cgp.escape(mod) / "@v"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{cgp.escape(ver)}.info").write_text(json.dumps(info))
    return root


def test_a_cooled_recorded_build_passes(tmp_path):
    assert cgp.check(RECORD, BUILDINFO, modcache(tmp_path), NOW) == (3, [])


def test_the_proxy_time_may_carry_fractional_seconds(tmp_path):
    cache = modcache(tmp_path, override={"golang.org/x/net": {"Time": "2026-10-08T17:22:58.123456Z"}})
    assert cgp.check(RECORD, BUILDINFO, cache, NOW) == (3, [])


@pytest.mark.parametrize("buildinfo, problem", [
    (BUILDINFO + "\tdep\tevil.example/x\tv1.0.0\th1:d=\n", "not in modules.published: evil.example/x v1.0.0"),
    (BUILDINFO.replace("\tdep\tgolang.org/x/net\tv0.60.0", "\tdep\tgolang.org/x/net\tv0.62.0"),
     "not in modules.published: golang.org/x/net v0.62.0"),
    (BUILDINFO + "\t=>\tgolang.org/x/net\tv0.0.0-evil\th1:e=\n",
     "a replaced module: =>\tgolang.org/x/net\tv0.0.0-evil\th1:e="),
    ("/caddy/caddy: go1.26.10\n\tpath\tcaddy\n", "no dep lines in go version -m"),
])
def test_every_compiled_module_must_be_recorded_and_unreplaced(tmp_path, buildinfo, problem):
    _, problems = cgp.check(RECORD, buildinfo, modcache(tmp_path), NOW)
    assert problem in problems, problems


def test_the_proxy_dates_each_module_as_recorded(tmp_path):
    """A record that backdates a module is caught by the proxy's own .info."""
    cache = modcache(tmp_path, override={"golang.org/x/net": {"Time": "2026-10-27T19:00:16Z"}})
    _, problems = cgp.check(RECORD, BUILDINFO, cache, NOW)
    assert problems == ["golang.org/x/net v0.60.0: the module proxy dates it 2026-10-27T19:00:16Z, "
                        "modules.published says 2026-10-08T17:22:58Z"]


def test_the_proxy_info_must_be_for_the_version(tmp_path):
    cache = modcache(tmp_path, override={"golang.org/x/net": {"Version": "v0.62.0"}})
    _, problems = cgp.check(RECORD, BUILDINFO, cache, NOW)
    assert problems == ["golang.org/x/net v0.60.0: the module proxy's .info is for v0.62.0"]


@pytest.mark.parametrize("damage", ["missing", "not json", "no time", "list"])
def test_an_unreadable_proxy_info_fails(tmp_path, damage):
    cache = modcache(tmp_path)
    info = cache / "golang.org/x/net/@v/v0.60.0.info"
    if damage == "missing":
        info.unlink()
    elif damage == "not json":
        info.write_text("{")
    elif damage == "no time":
        info.write_text(json.dumps({"Version": "v0.60.0"}))
    else:
        info.write_text("[]")
    _, problems = cgp.check(RECORD, BUILDINFO, cache, NOW)
    assert len(problems) == 1 and problems[0].startswith(
        "golang.org/x/net v0.60.0: cannot read the module proxy's"), problems


def test_the_cache_path_uses_the_proxy_case_encoding(tmp_path):
    cache = modcache(tmp_path)
    assert (cache / "github.com/!burnt!sushi/toml/@v/v1.5.0.info").is_file()
    assert cgp.escape("github.com/BurntSushi/toml") == cgc.escape("github.com/BurntSushi/toml")
    for path in ("A/B/c", "golang.org/x/net", "github.com/Azure/go-AutoRest"):
        assert cgp.escape(path) == cgc.escape(path), path


@pytest.mark.parametrize("now, ok", [
    (dt.datetime(2026, 11, 8, 0, 0, 0, tzinfo=dt.timezone.utc), True),     # 14 days after the cutoff
    (dt.datetime(2026, 11, 7, 23, 59, 59, tzinfo=dt.timezone.utc), False),  # 13 days
    (dt.datetime(2026, 10, 1, 0, 0, 0, tzinfo=dt.timezone.utc), False),     # before the cutoff
])
def test_the_cutoff_must_be_14_days_before_the_build(tmp_path, now, ok):
    record = "cutoff=2026-10-25\ngolang.org/x/net v0.60.0 2026-09-01T00:00:00Z\n"
    buildinfo = "\tdep\tgolang.org/x/net\tv0.60.0\th1:c=\n"
    _, problems = cgp.check(record, buildinfo, modcache(tmp_path, record), now)
    cutoff_problem = [p for p in problems if p.startswith("the cutoff 2026-10-25 is less than 14 days")]
    assert bool(cutoff_problem) is not ok, problems


def test_a_recorded_time_after_the_cutoff_fails(tmp_path):
    record = RECORD.replace("2026-10-08T17:22:58Z", "2026-10-26T00:00:00Z")
    _, problems = cgp.check(record, BUILDINFO, modcache(tmp_path, record), NOW)
    assert ("golang.org/x/net v0.60.0: recorded as published 2026-10-26T00:00:00Z, after the cutoff "
            "2026-10-25") in problems, problems
    # The end of the cutoff day is still on the cutoff.
    record = RECORD.replace("2026-10-08T17:22:58Z", "2026-10-25T23:59:59Z")
    assert cgp.check(record, BUILDINFO, modcache(tmp_path / "b", record), NOW) == (3, [])


def test_a_module_younger_than_14_days_at_build_time_fails(tmp_path):
    """The cutoff counts in dates; each module is also checked to the second.
    Published 2026-10-25T23:00Z, cutoff 2026-10-25, build 2026-11-08T12:00Z: the
    dates pass, but the module is 13.5 days old."""
    record = "cutoff=2026-10-25\ngolang.org/x/net v0.60.0 2026-10-25T23:00:00Z\n"
    buildinfo = "\tdep\tgolang.org/x/net\tv0.60.0\th1:c=\n"
    cache = modcache(tmp_path, record)
    now = dt.datetime(2026, 11, 8, 12, 0, 0, tzinfo=dt.timezone.utc)
    assert cgp.check(record, buildinfo, cache, now)[1] == [
        "golang.org/x/net v0.60.0: published 2026-10-25T23:00:00Z, less than 14 days before this build"]
    assert cgp.check(record, buildinfo, cache, now + dt.timedelta(hours=11))[1] == []


@pytest.mark.parametrize("line", ["\tdep golang.org/x/net v0.60.0 h1:c=", "dep golang.org/x/net v0.60.0",
                                  "\t=> golang.org/x/net v0.0.0-evil h1:e=", "\tdep\tgolang.org/x/net",
                                  "\tdep\tgolang.org/x/net\tv0.60.0 h1:c=",
                                  "\t=>\tgolang.org/x/net\tv0.0.0-evil h1:e="])
def test_a_dep_or_replacement_line_not_in_go_s_tab_format_is_refused(tmp_path, line):
    """go version -m separates fields with tabs; anything else is malformed, not skipped."""
    with pytest.raises(ValueError, match="cannot read build info line"):
        cgp.check(RECORD, BUILDINFO + line + "\n", modcache(tmp_path), NOW)


@pytest.mark.parametrize("record, needle", [
    (RECORD.replace("cutoff=2026-10-25\n", ""), "must start with cutoff=YYYY-MM-DD"),
    ("cutoff=25.10.2026\n" + RECORD.split("\n", 1)[1], "must start with cutoff=YYYY-MM-DD"),
    (RECORD + "golang.org/x/net v0.60.0\n", "cannot read modules.published line"),
    (RECORD + "golang.org/x/net v0.60.0 2026-10-08T17:22:58Z\n", "lists golang.org/x/net v0.60.0 twice"),
    ("cutoff=2026-10-25\n", "records no module"),
    ("", "must start with cutoff=YYYY-MM-DD"),
])
def test_a_malformed_record_is_refused(tmp_path, record, needle):
    with pytest.raises(ValueError, match=needle):
        cgp.check(record, BUILDINFO, modcache(tmp_path), NOW)


def test_main_exit_codes_and_messages(tmp_path, capsys):
    record, buildinfo = tmp_path / "modules.published", tmp_path / "buildinfo.txt"
    record.write_text(RECORD)
    buildinfo.write_text(BUILDINFO)
    cache = modcache(tmp_path)
    assert cgp.main([str(record), str(buildinfo), str(cache)], now=NOW) == 0
    assert capsys.readouterr().out == (
        "check_go_published: caddy: 3 compiled modules, all in modules.published, dated by the "
        "module proxy as recorded and at least 14 days before this build\n")
    buildinfo.write_text(BUILDINFO + "\tdep\tevil.example/x\tv1.0.0\th1:d=\n")
    assert cgp.main([str(record), str(buildinfo), str(cache)], now=NOW) == 1
    err = capsys.readouterr().err
    assert "check_go_published: not in modules.published: evil.example/x v1.0.0\n" in err
    assert "the built caddy is not cooled as recorded" in err
    record.write_text("no cutoff\n")
    assert cgp.main([str(record), str(buildinfo), str(cache)], now=NOW) == 2
    assert cgp.main([str(record)], now=NOW) == 2
    assert cgp.main([str(tmp_path / "absent"), str(buildinfo), str(cache)], now=NOW) == 2


@pytest.mark.parametrize("days_ago, rc", [(14, 0), (13, 1)])
def test_main_uses_the_current_utc_date_by_default(tmp_path, days_ago, rc):
    """Without now=, the cutoff is measured from today (UTC): 14 days ago passes,
    13 days ago does not. The one module is old, so only the cutoff decides."""
    cutoff = dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=days_ago)
    record_text = f"cutoff={cutoff}\ngolang.org/x/net v0.60.0 2026-01-01T00:00:00Z\n"
    record, buildinfo = tmp_path / "modules.published", tmp_path / "buildinfo.txt"
    record.write_text(record_text)
    buildinfo.write_text("\tdep\tgolang.org/x/net\tv0.60.0\th1:c=\n")
    assert cgp.main([str(record), str(buildinfo), str(modcache(tmp_path, record_text))]) == rc


# --- the owner's exception of 2026-12-18: golang.org/x/net v0.64.0, and nothing else -----------

EXC_LINE = "exception=golang.org/x/net v0.64.0 ruling=owner-2026-12-18 fixes=CVE-2026-97044,CVE-2026-97047"
EXC_NOW = dt.datetime(2026, 12, 18, 12, 0, 0, tzinfo=dt.timezone.utc)
EXC_ROWS = ("github.com/caddyserver/caddy/v2 v2.11.7 2026-10-03T05:06:18Z\n"
            "golang.org/x/crypto v0.60.0 2026-12-04T22:11:39Z\n"
            "golang.org/x/net v0.64.0 2026-12-08T21:49:24Z\n")
EXC_RECORD = "cutoff=2026-12-04\n" + EXC_LINE + "\n" + EXC_ROWS
EXC_BUILDINFO = ("/caddy/caddy: go1.26.12\n"
                 "\tdep\tgithub.com/caddyserver/caddy/v2\tv2.11.7\th1:b=\n"
                 "\tdep\tgolang.org/x/crypto\tv0.60.0\th1:d=\n"
                 "\tdep\tgolang.org/x/net\tv0.64.0\th1:c=\n")
# x/crypto v0.60.0 is cooled under the cutoff but 14 days old only from 2026-12-18T22:11:39Z.
EXC_LATER = dt.datetime(2026, 12, 18, 22, 11, 39, tzinfo=dt.timezone.utc)


def exc_cache(tmp_path: Path, record: str = EXC_RECORD) -> Path:
    return modcache(tmp_path, "cutoff\n" + "".join(
        f"{line}\n" for line in record.splitlines()[1:] if not line.startswith("exception=")))


def test_the_owners_exception_admits_x_net_v0_64_0(tmp_path):
    """x/net v0.64.0 is younger than the cutoff and 10 days old at this build; the exception
    line admits it, and the proxy still dates it as recorded."""
    assert cgp.EXCEPTIONS == {("golang.org/x/net", "v0.64.0"):
                              "ruling=owner-2026-12-18 fixes=CVE-2026-97044,CVE-2026-97047"}
    assert cgp.check(EXC_RECORD, EXC_BUILDINFO, exc_cache(tmp_path), EXC_LATER) == (3, [])
    # Before x/crypto's own 14 days, only x/crypto is refused, never the excepted x/net.
    assert cgp.check(EXC_RECORD, EXC_BUILDINFO, exc_cache(tmp_path / "b"), EXC_NOW)[1] == [
        "golang.org/x/crypto v0.60.0: published 2026-12-04T22:11:39Z, less than 14 days before "
        "this build"]


def test_an_excepted_module_is_still_dated_by_the_proxy(tmp_path):
    cache = exc_cache(tmp_path)
    (cache / "golang.org/x/net/@v/v0.64.0.info").write_text(
        json.dumps({"Version": "v0.64.0", "Time": "2026-12-09T00:00:00Z"}))
    assert cgp.check(EXC_RECORD, EXC_BUILDINFO, cache, EXC_LATER)[1] == [
        "golang.org/x/net v0.64.0: the module proxy dates it 2026-12-09T00:00:00Z, "
        "modules.published says 2026-12-08T21:49:24Z"]


YOUNG_NET = ("golang.org/x/net v0.64.0: recorded as published 2026-12-08T21:49:24Z, after the "
             "cutoff 2026-12-04")


@pytest.mark.parametrize("line, problem", [
    # Without its ruling, without its fixes, or with neither.
    ("exception=golang.org/x/net v0.64.0 fixes=CVE-2026-97044,CVE-2026-97047",
     "needs the owner's ruling (ruling=)"),
    ("exception=golang.org/x/net v0.64.0 ruling=owner-2026-12-18",
     "needs the CVEs it fixes (fixes=)"),
    ("exception=golang.org/x/net v0.64.0", "needs the owner's ruling and the fixes"),
    # Another ruling, other or reordered fixes, the fields swapped.
    ("exception=golang.org/x/net v0.64.0 ruling=owner-2026-12-17 fixes=CVE-2026-97044,CVE-2026-97047",
     "is not an exception the owner ruled"),
    ("exception=golang.org/x/net v0.64.0 ruling=owner-2026-12-18 fixes=CVE-2026-97044",
     "is not an exception the owner ruled"),
    ("exception=golang.org/x/net v0.64.0 ruling=owner-2026-12-18 fixes=CVE-2026-97047,CVE-2026-97044",
     "is not an exception the owner ruled"),
    ("exception=golang.org/x/net v0.64.0 fixes=CVE-2026-97044,CVE-2026-97047 ruling=owner-2026-12-18",
     "is not an exception the owner ruled"),
    # Another version of x/net.
    ("exception=golang.org/x/net v0.65.0 ruling=owner-2026-12-18 fixes=CVE-2026-97044,CVE-2026-97047",
     "is not an exception the owner ruled"),
])
def test_the_exception_refuses_anything_but_the_ruled_line(tmp_path, line, problem):
    record = EXC_RECORD.replace(EXC_LINE, line)
    _, problems = cgp.check(record, EXC_BUILDINFO, exc_cache(tmp_path, record), EXC_LATER)
    assert any(problem in p for p in problems), problems
    # And the young module it was meant to admit is refused.
    assert YOUNG_NET in problems, problems


def test_a_young_module_without_an_exception_line_is_refused(tmp_path):
    record = EXC_RECORD.replace(EXC_LINE + "\n", "")
    _, problems = cgp.check(record, EXC_BUILDINFO, exc_cache(tmp_path, record), EXC_LATER)
    assert problems == [YOUNG_NET, "golang.org/x/net v0.64.0: published 2026-12-08T21:49:24Z, less "
                        "than 14 days before this build"], problems
    # Under a later cutoff the dates pass, but at build time it is less than 14 days old (cooled only from 2026-12-22T21:49:24Z).
    record = record.replace("cutoff=2026-12-04", "cutoff=2026-12-08")
    now = dt.datetime(2026, 12, 22, 12, 0, 0, tzinfo=dt.timezone.utc)
    _, problems = cgp.check(record, EXC_BUILDINFO, exc_cache(tmp_path / "b", record), now)
    assert problems == ["golang.org/x/net v0.64.0: published 2026-12-08T21:49:24Z, less than 14 days "
                        "before this build"], problems


def test_another_young_module_does_not_ride_on_the_exception(tmp_path):
    record = EXC_RECORD.replace("golang.org/x/crypto v0.60.0 2026-12-04T22:11:39Z",
                                "golang.org/x/crypto v0.60.0 2026-12-05T10:00:00Z")
    _, problems = cgp.check(record, EXC_BUILDINFO, exc_cache(tmp_path, record), EXC_LATER)
    assert ("golang.org/x/crypto v0.60.0: recorded as published 2026-12-05T10:00:00Z, after the "
            "cutoff 2026-12-04") in problems, problems


def test_a_stale_or_doubled_exception_is_refused(tmp_path):
    # x/net v0.64.0 recorded on or before the cutoff: the exception covers nothing.
    record = EXC_RECORD.replace("cutoff=2026-12-04", "cutoff=2026-12-08")
    now = dt.datetime(2026, 12, 23, 0, 0, 0, tzinfo=dt.timezone.utc)
    _, problems = cgp.check(record, EXC_BUILDINFO, exc_cache(tmp_path, record), now)
    assert problems == ["the record's exception for golang.org/x/net v0.64.0 covers no module it "
                        "lists as published after the cutoff"], problems
    record = EXC_RECORD.replace(EXC_LINE, EXC_LINE + "\n" + EXC_LINE)
    _, problems = cgp.check(record, EXC_BUILDINFO, exc_cache(tmp_path / "b", record), EXC_LATER)
    assert problems == ["the record names the exception for golang.org/x/net v0.64.0 twice"]


def test_an_exception_line_after_the_rows_is_malformed(tmp_path):
    record = EXC_RECORD.replace(EXC_LINE + "\n", "") + EXC_LINE + "\n"
    with pytest.raises(ValueError, match="must come right after the cutoff line"):
        cgp.check(record, EXC_BUILDINFO, exc_cache(tmp_path, record), EXC_LATER)


def test_main_names_the_exception_it_admitted(tmp_path, capsys):
    record, buildinfo = tmp_path / "modules.published", tmp_path / "buildinfo.txt"
    record.write_text(EXC_RECORD)
    buildinfo.write_text(EXC_BUILDINFO)
    assert cgp.main([str(record), str(buildinfo), str(exc_cache(tmp_path))], now=EXC_LATER) == 0
    assert capsys.readouterr().out.endswith(
        "at least 14 days before this build; except under the owner's exception: golang.org/x/net "
        "v0.64.0 ruling=owner-2026-12-18 fixes=CVE-2026-97044,CVE-2026-97047\n")
