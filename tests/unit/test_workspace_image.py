"""images/workspace/Dockerfile after Task 4.1 (M4 slice S3), offline.

The -workspace image gains what the terminal and the installer need, and no Claude Code:
- its own apk lock, build/wolfi-workspace.lock (tests/build/test_wolfi_workspace_lock.py);
- the users bp (7400, the terminal's, Milestone 4) and claude-install (7401, the installer's;
  spec M4, open call N2), beside the exporter's bpstate (7300);
- stack-gateway's files from images/python-services/rootfs through the named context
  bpgateway (one source, as the Node image; spec M4, section 1.2), and since slice S8 its
  healthcheck too: the exporter runs under the gateway, as the service project-state
  (rootfs/opt/bp/services/project-state; tests/unit/test_project_state.py), and its old
  check became that service's data/check;
- the installer /opt/bp/libexec/bp-claude-install and the image's copy of the pin,
  /opt/bp/etc/claude-code.lock, checked in the build with the installer's own reader;
- the claude-code volume's mount point /opt/claude-code (7401:7401 0750) and the link
  /usr/local/bin/claude -> /opt/claude-code/current/claude, dangling until the install runs.
The build fails if any regular file named claude is in the image, or if anything under
/opt/bp or /usr is writable by 7300, 7400 or 7401. The entrypoint is the gateway, as the
exporter's uid 7300 (slice S8); the terminal is slice S9.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
IMAGE = REPO_ROOT / "images" / "workspace"
GATEWAY = REPO_ROOT / "images" / "python-services" / "rootfs"
GATEWAY_FILES = ("opt/bp/libexec/stack-gateway", "opt/bp/libexec/stack-gateway-check",
                 "opt/bp/libexec/run-bounded", "opt/bp/bin/healthcheck")


def dockerfile() -> str:
    return (IMAGE / "Dockerfile").read_text()


def instructions() -> list[tuple[str, str]]:
    joined = re.sub(r"\\\n", " ", dockerfile())
    out = []
    for line in joined.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            word, _, rest = line.partition(" ")
            out.append((word.upper(), rest.strip()))
    return out


def runs() -> list[str]:
    return [rest for word, rest in instructions() if word == "RUN"]


def test_the_image_installs_from_its_own_lock():
    """One install per stage, each from the workspace's own lock: the final stage, and since
    Task 4.2 (M4 slice S5) the builder stage "plugins" that makes the plugin seed and
    governance's venv (docs/m4-test-rules.md, slice S5)."""
    froms = [rest for word, rest in instructions() if word == "FROM"]
    assert len(froms) == 2 and froms[0].endswith(" AS plugins"), froms
    steps = [r for r in runs() if "install_wolfi_python.sh" in r]
    assert len(steps) == len(froms) == 2
    for step in steps:
        assert "source=wolfi-workspace.lock" in step
        assert step.endswith("sh /tmp/bp-build/install_wolfi_python.sh /tmp/bp-build/wolfi-workspace.lock")
    assert not [rest for _, rest in instructions() if "wolfi-python.lock" in rest]


def test_the_three_users_and_no_other():
    users = [r for r in runs() if "adduser" in r]
    assert len(users) == 1, users
    step = users[0]
    for want in ("addgroup -S -g 7300 bpstate",
                 "adduser -S -D -H -u 7300 -G bpstate -h /nonexistent -s /sbin/nologin bpstate",
                 "addgroup -S -g 7400 bp",
                 "adduser -S -D -H -u 7400 -G bp -h /home/bp -s /sbin/nologin bp",
                 "addgroup -S -g 7401 claude-install",
                 "adduser -S -D -H -u 7401 -G claude-install -h /nonexistent -s /sbin/nologin "
                 "claude-install"):
        assert want in step, want
    assert step.count("adduser") == 3 and step.count("addgroup") == 3


def test_the_gateway_comes_from_python_services_through_bpgateway():
    copies = [rest for word, rest in instructions() if word == "COPY" and "--from=bpgateway" in rest]
    assert copies == [f"--from=bpgateway {f} /{f}" for f in GATEWAY_FILES], copies
    for f in GATEWAY_FILES:
        assert os.access(GATEWAY / f, os.X_OK), f
    # No second copy of the gateway in the workspace's own rootfs; that holds for its
    # healthcheck too since slice S8 (the exporter's own check is the service's data/check).
    for f in GATEWAY_FILES:
        assert not (IMAGE / "rootfs" / f).exists(), f
    # The four are copied before the image's own rootfs, which therefore cannot be shadowed
    # by them, and holds none of them.
    words = [(word, rest) for word, rest in instructions() if word == "COPY"]
    assert words.index(("COPY", "rootfs/ /")) > max(
        words.index(("COPY", c)) for c in copies)


def test_the_installer_and_the_lock_ship_and_are_checked_in_the_build():
    root = IMAGE / "rootfs" / "opt" / "bp"
    assert os.access(root / "libexec" / "bp-claude-install", os.X_OK)
    assert (root / "etc" / "claude-code.lock").is_file()
    step = next(r for r in runs() if "claude-code.lock" in r and "stat -c" in r)
    assert '"0:0:644"' in step
    assert 'SourceFileLoader("bp_claude_install", "/opt/bp/libexec/bp-claude-install")' in step
    assert "read_lock(" in step and "$TARGETARCH" in step


def test_the_mount_point_and_the_link():
    text = re.sub(r"\\\n", " ", dockerfile())
    assert "install -d -o 7401 -g 7401 -m 0750 /opt/claude-code" in text
    assert "ln -s /opt/claude-code/current/claude /usr/local/bin/claude" in text


def test_the_build_refuses_a_claude_file_and_anything_the_users_can_write():
    step = next(r for r in runs() if "-name claude" in r)
    assert "-type f" in step and "/usr/local/bin/claude" in step and "exit 1" in step
    owner = next(r for r in runs() if "writable by" in r)
    for uid in ("7300", "7400", "7401"):
        assert uid in owner, uid
    assert "-perm -0002" in owner and "-perm -0020" in owner
    assert "/opt/bp" in owner and "/usr" in owner


def test_the_entrypoint_is_the_gateway_as_the_exporter_s_user():
    """Slice S8 (plan Revision 8): the image starts stack-gateway, which needs BP_SERVICE from
    compose and refuses to start without it; the image sets no service itself. The default
    user stays the exporter's, the user of the container that carries the build: key."""
    text = dockerfile()
    assert re.search(r'^ENTRYPOINT \["/opt/bp/libexec/stack-gateway"\]$', text, re.M)
    assert [rest for word, rest in instructions() if word == "ENTRYPOINT"] == [
        '["/opt/bp/libexec/stack-gateway"]']
    assert [rest for word, rest in instructions() if word == "CMD"] == ["[]"]
    assert [rest for word, rest in instructions() if word == "USER"] == ["7300:7300"]
    assert not [rest for word, rest in instructions() if word == "ENV" and "BP_" in rest]


def test_the_build_checks_every_service_directory():
    """As the -python-services image's build does: every directory under /opt/bp/services
    must hold an executable run and data/check and a relay probe, and here the probe must
    also parse with the gateway's own reader, so an image whose service the gateway would
    refuse or never count healthy cannot be built. The gateway's four files and the exporter
    must be regular, executable files."""
    steps = [r for r in runs() if "/opt/bp/services" in r]
    assert len(steps) == 1, steps
    step = steps[0]
    assert "for d in /opt/bp/services/*" in step
    for needle in ('[ -x "$d/$f" ]', '[ -f "$d/data/probe" ]', "read_probe(", "exit 1",
                   'SourceFileLoader("stack_gateway", "/opt/bp/libexec/stack-gateway")',
                   "/opt/bp/services/project-state/run", "/opt/bp/libexec/bp-project-state",
                   *("/" + f for f in GATEWAY_FILES)):
        assert needle in step, needle
    services = IMAGE / "rootfs" / "opt" / "bp" / "services"
    assert sorted(p.name for p in services.iterdir()) == ["project-state"]
    assert "ADD" not in [w for w, _ in instructions()]
