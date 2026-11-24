"""The front door's identity answers for the full views (the owner's rulings W12 and W12c,
2026-11-23; home/bphome/identity.py, docs/trust.md):

- /auth/identity: the session gate's decision; with a session, 204 and X-Bp-User: admin
  (memory's dashboard, trusted-header mode, on /memory/* only);
- /auth/compliance: the same, and the 204 carries X-Bp-Identity, lane 4's v1 assertion,
  HMAC-SHA256 under compliance's identity key, for bpcd on /compliance/* only;
- /auth/check, every page and every other answer carry neither header.

The assertion is checked here against the contract's own words, not against identity.py's
code: a second implementation of what bpcd verifies."""
from __future__ import annotations

import base64
import hashlib
import hmac
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "home"))
sys.path.insert(0, str(HERE))

from bphome import app as home_app  # noqa: E402
from bphome import gate as gate_module  # noqa: E402
from bphome import identity  # noqa: E402
from bphome.collector import ProbeError  # noqa: E402
from test_bphome import secrets_dir  # noqa: E402,F401
from test_bphome_gate import (NOT_COMPLETE, ODD_PATHS, STEPS, World,  # noqa: E402
                              assert_sent_to_login, assert_sent_to_setup, call)

# Shaped like init's values: 32 bytes as 43 base64url characters. A fixture, never a real key.
KEY_BYTES = bytes(range(32))
KEY_TEXT = base64.urlsafe_b64encode(KEY_BYTES).rstrip(b"=").decode("ascii")
FORGED = {"X-Bp-User": "intruder", "X-Bp-Identity": "v1.9999999999.aW50cnVkZXI.AAAA",
          "X-Forwarded-Uri": "/compliance/", "X-Bp-Client-Ip": "127.0.0.1"}
HEADERS = (identity.USER_HEADER, identity.COMPLIANCE_HEADER)


def b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def verify(value: str, key: bytes, now: float) -> str:
    """bpcd's check, from lane 4's contract v1: the subject, or AssertionError."""
    version, exp, user_b64, mac_b64 = value.split(".")
    assert version == "v1" and exp.isdigit()
    subject = b64decode(user_b64).decode("utf-8")
    want = hmac.new(key, f"bp-identity/v1\ncompliance\n{exp}\n{subject}".encode(),
                    hashlib.sha256).digest()
    assert hmac.compare_digest(b64decode(mac_b64), want)
    assert now <= int(exp) <= now + 60
    assert "=" not in user_b64 and "=" not in mac_b64
    return subject


@pytest.fixture
def world(tmp_path, secrets_dir) -> World:  # noqa: F811
    return World(tmp_path, secrets_dir, compliance_identity_key=lambda: KEY_TEXT)


def test_the_identity_answers_are_session_gate_answers():
    assert gate_module.AUTH_IDENTITY == "/auth/identity"
    assert gate_module.AUTH_COMPLIANCE == "/auth/compliance"
    assert gate_module.AUTH_PATHS == ("/auth/check", "/auth/ready", "/auth/docs-portal",
                                      "/auth/identity", "/auth/compliance")
    for path in (gate_module.AUTH_IDENTITY, gate_module.AUTH_COMPLIANCE):
        assert path not in gate_module.OPEN_PATHS
    assert identity.USER_HEADER == "x-bp-user" and identity.USER == "admin"
    assert identity.COMPLIANCE_HEADER == "x-bp-identity"
    assert identity.COMPLIANCE_SUBJECT == "admin@localhost"
    assert home_app.COMPLIANCE_IDENTITY_KEY_FILE == "compliance-identity-key"


@pytest.mark.parametrize("admin, done", NOT_COMPLETE)
def test_closed_before_setup(world, admin, done):
    if admin:
        world.admin()
    world.steps(*done)
    for path in ("/auth/identity", "/auth/compliance"):
        for headers in (None, FORGED, {"Cookie": "bp_session=anything"}):
            answer = call(world.app, "GET", path, headers)
            assert_sent_to_setup(answer, headers)
            assert not set(HEADERS) & set(answer[1]), (path, headers)


def test_only_a_session_is_told_who_it_is(world):
    world.admin()
    world.steps(*STEPS)
    world.round()
    for path in ("/auth/identity", "/auth/compliance"):
        for headers in (None, FORGED, {"Cookie": "bp_session=anything"},
                        {**FORGED, "Cookie": "bp_session=anything"}):
            answer = call(world.app, "GET", path, headers)
            assert_sent_to_login(answer, headers)
            assert not set(HEADERS) & set(answer[1]), (path, headers)
    session = world.session()
    for headers in (session, {**session, **FORGED}):
        for method in ("GET", "HEAD"):
            status, got, body = call(world.app, method, "/auth/identity", headers)
            assert (status, body) == (204, ""), (method, status, body)
            assert got[identity.USER_HEADER] == "admin"  # never the forged "intruder"
            assert identity.COMPLIANCE_HEADER not in got
            assert got.get("cache-control") == "no-store"
            status, got, body = call(world.app, method, "/auth/compliance", headers)
            assert (status, body) == (204, ""), (method, status, body)
            assert identity.USER_HEADER not in got
            assert verify(got[identity.COMPLIANCE_HEADER], KEY_BYTES,
                          world.clock.t) == "admin@localhost"
            assert got[identity.COMPLIANCE_HEADER] != FORGED["X-Bp-Identity"]
    for method in ("POST", "PUT", "DELETE"):
        for path in ("/auth/identity", "/auth/compliance"):
            status, got, _ = call(world.app, method, path, session)
            assert status == 405 and not set(HEADERS) & set(got), (method, path)


def test_the_assertion_lasts_60_seconds_and_names_its_audience():
    value = identity.assertion(KEY_BYTES, 1_700_000_000.9)
    assert value.split(".")[1] == "1700000060"
    assert verify(value, KEY_BYTES, 1_700_000_000) == "admin@localhost"
    with pytest.raises(AssertionError):
        verify(value, KEY_BYTES, 1_700_000_061)  # expired
    with pytest.raises(AssertionError):
        verify(value, bytes(32), 1_700_000_000)  # another key
    # The audience is inside the MAC: the same key signs a different value for another one.
    other = identity.assertion(KEY_BYTES, 1_700_000_000.9, audience="memory")
    assert other.split(".")[3] != value.split(".")[3]


def test_no_other_answer_carries_either_header(world):
    world.admin()
    world.steps(*STEPS)
    world.round()
    session = world.session()
    for path in (*home_app.ROUTES, "/auth/check", "/auth/ready", "/auth/docs-portal", "/setup",
                 "/login", "/static/bphome.css", *ODD_PATHS, "/auth/identity/",
                 "/AUTH/identity", "/auth/Compliance", "/auth/compliance/x"):
        for headers in (None, session, {**session, **FORGED}):
            status, got, body = call(world.app, "GET", path, headers)
            assert not set(HEADERS) & set(got), (path, headers)
            assert "intruder" not in body, path


def test_auth_compliance_stays_closed_without_a_usable_key(tmp_path, secrets_dir):  # noqa: F811
    """No reader, a failing reader, or text that is not 32 bytes of base64url: 503 with a line
    that names neither the key nor its path. /auth/identity is unaffected: a key problem
    closes compliance alone."""

    def failing():
        raise ProbeError("cannot read the credential compliance-identity-key: missing")

    readers = {"no reader": None, "fails": failing, "empty": lambda: "",
               "short": lambda: KEY_TEXT[:-4], "long": lambda: KEY_TEXT + "AAAA",
               "padded": lambda: KEY_TEXT + "=", "not base64url": lambda: KEY_TEXT[:-1] + "+",
               "two lines": lambda: KEY_TEXT + "\n\n"}
    for name, reader in readers.items():
        here = tmp_path / name.replace(" ", "-")
        here.mkdir()
        w = World(here, secrets_dir, compliance_identity_key=reader)
        w.admin()
        w.steps(*STEPS)
        session = w.session()
        status, got, body = call(w.app, "GET", "/auth/compliance", session)
        assert (status, body) == (503, home_app.IDENTITY_KEY_UNAVAILABLE), (name, status, body)
        assert identity.COMPLIANCE_HEADER not in got, name
        assert "/secrets" not in body and KEY_TEXT not in body, name
        assert call(w.app, "GET", "/auth/identity", session)[0] == 204, name


def test_the_key_file_may_end_in_one_newline():
    assert identity.key_of(KEY_TEXT + "\n") == KEY_BYTES == identity.key_of(KEY_TEXT)
