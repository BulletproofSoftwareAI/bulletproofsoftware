"""The front image's Caddy, built from source (Task 1.5 follow-up, decision D2), offline.

- build/caddy/go.mod pins Caddy 2.11.7 with the fixed golang.org/x/net, go-jose,
  chi and otel sdk/trace/sdk-log, on the Go toolchain build/third-party.lock pins, with no
  replace;
- go.sum holds the module and go.mod hash of every required module;
- build/caddy/modules.published (written by build/check_go_cooldown.py) starts
  with the cutoff and records exactly the go.mod modules, each published on or
  before it (the build re-checks the compiled ones: build/check_go_published.py);
- the Dockerfile's builder keeps the checksum database on, builds read-only and
  reproducibly, and the runtime stage takes only the binary and licences.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
CADDY = BUILD / "caddy"
DOCKERFILE = REPO_ROOT / "images" / "front" / "Dockerfile"
sys.path.insert(0, str(BUILD))
import check_go_cooldown as cgc  # noqa: E402
import check_go_published as cgp  # noqa: E402
import fetch_verified as fv  # noqa: E402

CUTOFF = dt.datetime(2026, 12, 16, 23, 59, 59, tzinfo=dt.timezone.utc)


def semver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.match(r"v(\d+)\.(\d+)\.(\d+)", v).groups())


def test_go_mod_pins_caddy_the_fixed_modules_and_the_locked_toolchain():
    text = (CADDY / "go.mod").read_text()
    mods = dict(cgc.requires(text))
    assert mods["github.com/caddyserver/caddy/v2"] == "v2.11.7"
    # The fixes trivy names for Caddy 2.11.7's release binary (docs/base-images.md).
    assert semver(mods["golang.org/x/net"]) >= (0, 64, 0)  # CVE-2026-97044, CVE-2026-97047
    assert semver(mods["github.com/go-jose/go-jose/v4"]) >= (4, 1, 6)
    # The Dependabot alerts fixed on 2026-11-21 (docs/base-images.md, decision D2).
    assert semver(mods["github.com/go-chi/chi/v5"]) >= (5, 4, 0)  # GHSA-j6qf-3m9c-vwj3
    assert semver(mods["go.opentelemetry.io/otel/sdk"]) >= (1, 47, 0)  # GHSA-q7gw-24fr-5p69
    assert semver(mods["go.opentelemetry.io/otel/trace"]) >= (1, 47, 0)  # GHSA-q7gw-24fr-5p69
    # Dependabot alert 6, 2026-11-29: the v0 to v1 move (docs/base-images.md, decision D2).
    assert semver(mods["go.opentelemetry.io/otel/sdk/log"]) >= (1, 47, 0)  # GHSA-q7gw-24fr-5p69
    # Dependabot alerts 11 to 29, 2026-12-30: GHSA-49pp-h3pg-v763, GHSA-fjhj-hvgg-j937,
    # GHSA-g3pw-h497-xqr9 (docs/base-images.md, decision D2).
    otlp = "go.opentelemetry.io/otel/exporters/otlp/"
    for name in ("otlptrace", "otlptrace/otlptracegrpc", "otlptrace/otlptracehttp",
                 "otlpmetric/otlpmetricgrpc", "otlpmetric/otlpmetrichttp"):
        assert semver(mods[otlp + name]) >= (1, 48, 0), name
    for name in ("otlplog/otlploggrpc", "otlplog/otlploghttp"):
        assert semver(mods[otlp + name]) >= (0, 24, 0), name
    # The Code Hardener scan of main 158194e, 2026-11-23 (docs/base-images.md).
    assert semver(mods["github.com/klauspost/compress"]) >= (1, 20, 2)  # CVE-2026-116591
    go = re.search(r"^go (\S+)$", text, re.M)[1]
    assert go == fv.load(BUILD / "third-party.lock")["go"]["version"] == "1.26.12"
    assert not re.search(r"^\s*(replace|exclude|toolchain)\b", text, re.M)


def test_no_workspace_file():
    """A go.work (or its go.work.sum) would let other modules replace the pinned
    ones; the build sets GOWORK=off, and none may be committed."""
    assert not (CADDY / "go.work").exists()
    assert not (CADDY / "go.work.sum").exists()
    assert sorted(p.name for p in CADDY.iterdir()) == ["go.mod", "go.sum", "main.go",
                                                       "modules.published"]


def test_go_sum_covers_every_required_module():
    sums = set()
    for line in (CADDY / "go.sum").read_text().splitlines():
        mod, ver, h = line.split()
        assert h.startswith("h1:"), line
        sums.add((mod, ver))
    for mod, ver in cgc.requires((CADDY / "go.mod").read_text()):
        assert (mod, ver) in sums, f"go.sum has no module hash for {mod} {ver}"
        assert (mod, f"{ver}/go.mod") in sums, f"go.sum has no go.mod hash for {mod} {ver}"


def test_every_module_is_recorded_and_cooled():
    required = cgc.requires((CADDY / "go.mod").read_text())
    header, *lines = (CADDY / "modules.published").read_text().splitlines()
    assert header == f"cutoff={CUTOFF.date()}", header
    # No exception line: x/net v0.64.0, the owner's one exception (2026-12-18), has cooled.
    assert not [line for line in lines if line.startswith("exception=")]
    assert cgp.EXCEPTIONS == {("golang.org/x/net", "v0.64.0"):
                              "ruling=owner-2026-12-18 fixes=CVE-2026-97044,CVE-2026-97047"}
    rows = [line.split() for line in lines]
    assert [(m, v) for m, v, _ in rows] == required, \
        "modules.published is stale: re-run build/check_go_cooldown.py"
    young = []
    for mod, ver, when in rows:
        t = dt.datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        if t > CUTOFF:
            young.append((mod, ver, when))
    assert young == []


@pytest.mark.parametrize("text, want", [
    ("module m\n\ngo 1.26.10\n\nrequire a.b/c v1.2.3\n", [("a.b/c", "v1.2.3")]),
    ("module m\nrequire (\n\ta.b/c v1.2.3 // indirect\n\n\tx.y/Z v0.0.0-2026-abc\n)\n",
     [("a.b/c", "v1.2.3"), ("x.y/Z", "v0.0.0-2026-abc")]),
])
def test_requires_reads_both_forms(text, want):
    assert cgc.requires(text) == want


@pytest.mark.parametrize("text", [
    "module m\nreplace a.b/c => ../c\n",
    "module m\nexclude a.b/c v1.0.0\n",
    "module m\nrequire (\n\ta.b/c\n)\n",
    "module m\nrequire (\n\ta.b/c v1.0.0\n",
])
def test_requires_refuses_replace_exclude_and_malformed(text):
    with pytest.raises(ValueError):
        cgc.requires(text)


def test_check_go_cooldown_writes_the_cutoff_first(tmp_path, monkeypatch):
    """The record starts with the cutoff the build re-checks; a young module still
    fails the run (exit 1) after the record is written."""
    go_mod = tmp_path / "go.mod"
    go_mod.write_text("module m\n\ngo 1.26.10\n\nrequire (\n\tb.c/d v1.0.0\n\ta.b/c v1.2.3\n)\n")
    times = {"a.b/c": "2026-10-01T00:00:00Z", "b.c/d": "2026-10-26T00:00:00Z"}
    monkeypatch.setattr(cgc, "published", lambda mod, ver: dt.datetime.fromisoformat(
        times[mod].replace("Z", "+00:00")))
    out = tmp_path / "modules.published"
    assert cgc.main([str(go_mod), "2026-10-25", str(out)]) == 1
    assert out.read_text() == ("cutoff=2026-10-25\n"
                               "a.b/c v1.2.3 2026-10-01T00:00:00Z\n"
                               "b.c/d v1.0.0 2026-10-26T00:00:00Z\n")
    times["b.c/d"] = "2026-10-25T23:59:59Z"
    assert cgc.main([str(go_mod), "2026-10-25", str(out)]) == 0
    assert cgc.main([str(go_mod), "25.10.2026", str(out)]) == 2


def test_proxy_case_encoding():
    assert cgc.escape("github.com/BurntSushi/toml") == "github.com/!burnt!sushi/toml"


def stage_text() -> tuple[str, str]:
    text = DOCKERFILE.read_text()
    i = text.index("\nFROM cgr.dev/")  # the runtime stage (the builder has --platform)
    return text[:i], text[i:]


def test_builder_keeps_the_checksum_database_on_and_builds_reproducibly():
    builder, _ = stage_text()
    for needle in ("GOTOOLCHAIN=local", "GOWORK=off", '[ "$(go env GOWORK)" = off ]',
                   "python3 -I /tmp/bp-build/check_go_published.py",
                   "source=check_go_published.py,target=/tmp/bp-build/check_go_published.py",
                   '/tmp/bp-build/caddy/modules.published /caddy/buildinfo.txt "$GOPATH/pkg/mod/cache/download"',
                   "GOFLAGS=-mod=readonly", "GOSUMDB=sum.golang.org",
                   "GOPROXY=https://proxy.golang.org", "CGO_ENABLED=0", "go mod verify",
                   "go build -mod=readonly -trimpath -buildvcs=false -ldflags='-s -w -buildid='",
                   "unset GONOSUMDB GOPRIVATE GONOPROXY GOINSECURE GOFLAGS GOSUMDB GOPROXY GOWORK",
                   'fetch_verified.py /tmp/bp-build/third-party.lock go "$BUILDARCH"'):
        assert needle in builder, needle
    for banned in ("-insecure", "GONOSUMDB=", "GOPRIVATE=", "GONOPROXY=", "GOINSECURE=",
                   "GOSUMDB=off", "GOFLAGS=-mod=mod", "-mod=mod", "go get", "go mod tidy"):
        assert banned not in builder, banned


def test_runtime_stage_takes_only_the_binary_and_licences():
    _, runtime = stage_text()
    copies = re.findall(r"^COPY --from=builder (\S+) (\S+)$", runtime, re.M)
    assert copies == [("/caddy/caddy", "/usr/bin/caddy"),
                      ("/caddy/LICENSE", "/usr/share/licenses/caddy/LICENSE"),
                      ("/caddy/LICENSE.go", "/usr/share/licenses/go/LICENSE")]
    assert "the Go toolchain reached the runtime image" in runtime
