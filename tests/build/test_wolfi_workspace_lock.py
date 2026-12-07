"""build/wolfi-workspace.lock: the -workspace image's apk lock (Task 4.1, M4 slice S3).

The workspace image installs from its own lock, through the same build/install_wolfi_python.sh,
so the packages only it needs (Task 4.4: bash, git, jq, the terminal server) are added
without touching the other role images. It must still carry the stack's one Python runtime:
every pin of build/wolfi-python.lock is in it at the same version and build date, under the
same cutoff, and every line follows the same cooldown rules (tests/build/test_wolfi_python_lock.py).
Claude Code's binary needs only glibc, which the Python runtime already pins (its exact need is
measured by tests/container/test_workspace_claude_install.py).

Since Task 4.4 ("Terminal tools pinned", docs/m4-test-rules.md) it adds the terminal's
tools, bash, git and jq, and the 16 packages they need that the runtime does not already pin:
EXTRA below names each with the reason it is there. tmux and libevent, which only tmux needed,
left with the owner's ruling W2 (2026-11-21: ttyd runs the shell directly), and UNWANTED keeps
them out. curl and the openssl CLI followed on 2026-11-30 for the conductor's hardening step,
with no new dependency. ttyd is not an apk package (Wolfi has none): it is build/third-party.lock's.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import test_wolfi_python_lock as py_lock
from test_wolfi_python_lock import fake  # noqa: F401  (the fixture)

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK = REPO_ROOT / "build" / "wolfi-workspace.lock"
# The packages the workspace pins beyond the Python runtime, each with the reason it is there
# (added by Task 4.4, "Terminal tools pinned", but curl and openssl-4.0, added on 2026-11-30;
# measured against the signed aarch64 APKINDEX and the x86_64 one on 2026-11-18 and 2026-11-30,
# docs/base-images.md "The terminal's apk packages").
TOOLS = ("bash", "git", "jq", "curl", "openssl-4.0")
EXTRA: dict[str, str] = {
    "bash": "the terminal's shell (Task 4.4); governance's secret-output guard rewrites a command "
            "with PIPESTATUS, which needs bash",
    "git": "git for local repositories in /work (Task 4.4)",
    "jq": "the terminal's JSON tool (Task 4.4); the plugins' shell hooks use it",
    "oniguruma": "jq needs libonig.so.5",
    "libpcre2-8-0": "git needs libpcre2-8.so.0",
    "libcurl-openssl4": "git needs libcurl.so.4 (Wolfi's git links it; it is not a subpackage). "
                        "The OpenSSL build, so the image keeps one TLS library",
    "krb5-libs": "libcurl needs libgssapi_krb5.so.2",
    "krb5-conf": "krb5-libs depends on it",
    "keyutils-libs": "krb5-libs needs libkeyutils.so.1",
    "libcom_err": "krb5-libs needs libcom_err.so.2",
    "libverto": "krb5-libs needs libverto.so.1",
    "libidn2": "libcurl needs libidn2.so.0",
    "libunistring": "libidn2 and libpsl need libunistring.so.5",
    "libpsl": "libcurl needs libpsl.so.5",
    "libnghttp2-14": "libcurl needs libnghttp2.so.14",
    "nghttp3": "libcurl needs libnghttp3.so.9",
    "ngtcp2": "libcurl needs libngtcp2.so.16 and libngtcp2_crypto_ossl.so.0",
    "libldap-2.7": "libcurl needs libldap.so.2 and liblber.so.2. 2.7, not apk's default 2.6: 2.7 "
                   "links the OpenSSL 4 the runtime already pins, 2.6 would add OpenSSL 3.6",
    "cyrus-sasl-mit-libs": "libldap needs libsasl2.so.3. The MIT Kerberos build, which uses the "
                           "krb5-libs libcurl already needs; apk's default, the Heimdal build, "
                           "would add heimdal-libs and lmdb",
    "curl": "conductor-dev's hardening step runs scripts/codehardener-curl.sh, which needs curl "
            "(added 2026-11-30). The same build as libcurl-openssl4, so no second libcurl",
    "openssl-4.0": "the openssl CLI: conductor-dev's commands/conduct.md makes a nonce with "
                   "`openssl rand -hex 16` (added 2026-11-30). The 4.0 CLI, which links the OpenSSL 4 "
                   "the runtime already pins; Wolfi's package named openssl is the 3.6 CLI",
}
# What must not arrive with them: a second OpenSSL or Kerberos (the openssl package is the 3.6
# CLI), git's optional subpackages (none is needed for local repositories), an ssh client, a second
# curl build, or tmux and its libevent (the terminal has no tmux since the owner's ruling W2).
UNWANTED = re.compile(r"^(?:openssl-3|openssl$|libcrypto3|libssl3|heimdal|cyrus-sasl-heimdal|lmdb"
                      r"|libldap-2\.6|git-.+|openssh|libcurl-rustls|curl-.+|perl|less|ttyd|tmux|libevent)")


def rows(text: str) -> dict[str, re.Match]:
    return {m["name"]: m for m in py_lock.lock_rows(text)}


def test_the_workspace_lock_follows_the_cooldown_rules():
    text = LOCK.read_text()
    assert py_lock.rule_problems(py_lock.lock_rows(text), py_lock.lock_cutoff(text)) == []


def test_the_workspace_lock_carries_the_one_python_runtime():
    """Every wolfi-python.lock pin at the same version, rule and date; the same cutoff; nothing
    else but EXTRA."""
    text = LOCK.read_text()
    assert py_lock.lock_cutoff(text) == py_lock.lock_cutoff()
    mine, python = rows(text), rows(py_lock.LOCK.read_text())
    for name, m in python.items():
        assert name in mine, f"{name} is in wolfi-python.lock but not in the workspace lock"
        assert mine[name].group(0) == m.group(0), name
    assert set(mine) - set(python) == set(EXTRA)
    assert re.search(r"^glibc-2\.44=2\.44-r\d+ ", text, re.M), "the workspace's glibc moved"


def test_the_real_workspace_lock_passes_the_installer(fake):  # noqa: F811
    text = LOCK.read_text()
    pins = py_lock.lock_rows(text)
    index = [(m["name"], m["ver"], py_lock.stamp(m["built"])) for m in pins]
    index += [(m["name"], m["rb_ver"], py_lock.stamp(m["rb_built"])) for m in pins if m["rb_ver"]]
    installed = [f"{m['name']}-{m['ver']}" for m in pins]
    pyver = "Python " + next(m["ver"] for m in pins if m["name"] == "python-3.14").split("_")[0]
    proc = fake.run(text, installed, pyver=pyver, index=index, now="2026-12-07T12:00:00")
    assert proc.returncode == 0, proc.stderr
    assert len(fake.add_args()) == len(pins) + 2
    assert py_lock.lock_cutoff(text) <= dt.date(2026, 12, 7) - dt.timedelta(days=14)


def test_the_terminal_tools_are_pinned_cooled_with_their_reasons():
    """Task 4.4: bash, git and jq, and since 2026-11-30 curl and the openssl CLI, each a cooled
    pin (no security exception is used for them), but the openssl CLI since 2026-12-07: 4.0.4-r0,
    the same build as the runtime's OpenSSL 4.0 libraries, under the owner's exception of
    2026-12-07. Every package beyond the Python runtime says why it is there."""
    mine = rows(LOCK.read_text())
    for tool in TOOLS:
        assert tool in mine and tool in EXTRA, tool
    for name, why in EXTRA.items():
        assert mine[name]["rule"] == ("exception" if name == "openssl-4.0" else "cooled"), name
        assert len(why) > 20, name
    assert len(EXTRA) == 21 and len(mine) == 57


def test_nothing_unwanted_came_with_the_tools():
    """One OpenSSL (4.0, the runtime's), one Kerberos, no optional git subpackage, no ssh client,
    no tmux or libevent, and no ttyd line (Wolfi has no such package; it is
    build/third-party.lock's)."""
    mine = rows(LOCK.read_text())
    assert [n for n in mine if UNWANTED.match(n)] == []
    assert sorted(n for n in mine if n.startswith("openssl-")) == [
        "openssl-4.0", "openssl-4.0-libcrypto", "openssl-4.0-libssl", "openssl-provider-legacy-allowed"]
    assert UNWANTED.match("git-daemon") and UNWANTED.match("openssl-3.6-libcrypto")
    assert UNWANTED.match("tmux") and UNWANTED.match("libevent")
    assert not UNWANTED.match("git") and not UNWANTED.match("libcurl-openssl4")
    assert UNWANTED.match("openssl") and UNWANTED.match("curl-rustls")
    assert not UNWANTED.match("curl") and not UNWANTED.match("openssl-4.0")
