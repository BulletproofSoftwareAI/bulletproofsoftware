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
exporter's uid 7300 (slice S8). Slice S9 (Task 4.4) adds the terminal's service,
rootfs/opt/bp/services/workspace (tests/unit/test_workspace_terminal.py), and bp's home
/home/bp (7400:7400 0700); the claude-config volume's mount point /data/claude is not in the
image (container suite m38-s44).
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
    # Since Task 4.4 ("Terminal tools pinned") a third stage, "ttyd", fetches the terminal server.
    assert len(froms) == 3 and froms[0].endswith(" AS plugins") and froms[1].endswith(" AS ttyd"), froms
    assert " AS " not in froms[2]
    steps = [r for r in runs() if "install_wolfi_python.sh" in r]
    assert len(steps) == len(froms) == 3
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


def stage(name: str) -> list[tuple[str, str]]:
    """The instructions of the builder stage NAME (from its FROM to the next)."""
    out: list[tuple[str, str]] = []
    inside = False
    for word, rest in instructions():
        if word == "FROM":
            inside = rest.endswith(f" AS {name}")
        if inside:
            out.append((word, rest))
    assert out, f"no stage {name}"
    return out


def final_stage() -> list[tuple[str, str]]:
    ins = instructions()
    last = max(i for i, (word, _) in enumerate(ins) if word == "FROM")
    return ins[last:]


def third_party() -> dict:
    import tomllib
    return tomllib.loads((REPO_ROOT / "build" / "third-party.lock").read_text())


def test_ttyd_is_fetched_verified_in_its_own_builder_stage():
    """Task 4.4 (spec M4 open call N12, option b): the stage "ttyd" downloads the pinned static
    binary for the build's TARGETARCH with build/fetch_verified.py, which checks its SHA-256
    against build/third-party.lock before it writes /opt/bp/libexec/ttyd, 0755. Nothing else in
    the Dockerfile downloads it: no curl, wget or ADD, and no URL of the project."""
    steps = [rest for word, rest in stage("ttyd") if word == "RUN"]
    assert len(steps) == 3, steps  # the arch guard, the locked Python, the fetch
    fetch = steps[2]
    assert "--mount=type=bind,from=bpbuild,source=fetch_verified.py,target=/tmp/bp-build/fetch_verified.py" in fetch
    assert "--mount=type=bind,from=bpbuild,source=third-party.lock,target=/tmp/bp-build/third-party.lock" in fetch
    assert fetch.endswith('python3 -I /tmp/bp-build/fetch_verified.py /tmp/bp-build/third-party.lock '
                          'ttyd "$TARGETARCH" /opt/bp/libexec')
    assert "--member" not in fetch and "chmod" not in fetch
    assert [w for w, _ in stage("ttyd")] == ["FROM", "ARG", "RUN", "RUN", "RUN"]
    text = dockerfile()
    assert len(re.findall(r"fetch_verified\.py /tmp/bp-build/third-party\.lock", text)) == 1
    code = "\n".join(rest for _, rest in instructions())
    # curl is a terminal tool since 2026-11-30 (the conductor's hardening step): the tool check
    # names it and prints its version, and no other instruction may use it.
    for tool_use in ("for tool in bash git jq curl openssl; do", "$(curl --version | head -n 1)"):
        assert code.count(tool_use) == 1, tool_use
        code = code.replace(tool_use, "")
    assert not re.search(r"\b(?:curl|wget)\b|https?://|tsl0922", code), "a second way to fetch"
    assert set(third_party()["ttyd"]["files"]) == {"amd64", "arm64"}


def test_ttyd_is_copied_into_the_final_stage_as_roots_and_checked():
    """One COPY --from=ttyd, to /opt/bp/libexec/ttyd, before the build's "nothing under /opt/bp
    is writable by 7300, 7400 or 7401" check, so that check covers it; and a build step that
    refuses anything but a regular root 0755 file whose --version is the locked version."""
    final = final_stage()
    copies = [(i, rest) for i, (word, rest) in enumerate(final) if word == "COPY" and "--from=ttyd" in rest]
    assert [rest for _, rest in copies] == ["--from=ttyd /opt/bp/libexec/ttyd /opt/bp/libexec/ttyd"]
    assert not [rest for word, rest in instructions() if word == "COPY" and "ttyd" in rest
                and "--from=ttyd" not in rest]
    owner = next(i for i, (word, rest) in enumerate(final) if word == "RUN" and "writable by" in rest)
    checks = [(i, rest) for i, (word, rest) in enumerate(final)
              if word == "RUN" and "t=/opt/bp/libexec/ttyd;" in rest and '"$t" --version' in rest]
    assert len(checks) == 1, checks
    at, check = checks[0]
    assert copies[0][0] < at < owner, "the COPY, then its check, then the ownership check"
    # rootfs/ is copied before it: a file of that name in the repo would be replaced, and there
    # is none.
    rootfs = next(i for i, (word, rest) in enumerate(final) if word == "COPY" and rest == "rootfs/ /")
    assert rootfs < copies[0][0]
    assert not (IMAGE / "rootfs" / "opt" / "bp" / "libexec" / "ttyd").exists()
    version = third_party()["ttyd"]["version"]
    assert version == "1.7.7"
    for needle in ("set -eu;", '[ -f "$t" ] && [ ! -L "$t" ]', "\"$(stat -c '%u:%g:%a' \"$t\")\" = \"0:0:755\"",
                   f'"ttyd version {version}-"*) ;;', "exit 1"):
        assert needle in check, needle
    # ttyd's command, bp-login-shell, and what it execs, bp-terminal-session (rootfs): made root
    # 0755 whatever the checkout's umask, then checked as the same kind of file.
    for needle in ('l=/opt/bp/libexec/bp-login-shell; chown 0:0 "$l"; chmod 0755 "$l";',
                   '[ -f "$l" ] && [ ! -L "$l" ]', "\"$(stat -c '%u:%g:%a' \"$l\")\" = \"0:0:755\"",
                   's=/opt/bp/libexec/bp-terminal-session; chown 0:0 "$s"; chmod 0755 "$s";',
                   '[ -f "$s" ] && [ ! -L "$s" ]', "\"$(stat -c '%u:%g:%a' \"$s\")\" = \"0:0:755\""):
        assert needle in check, needle
    # The five apk tools must be there too, or the build stops (no tmux since the owner's
    # ruling W2: ttyd runs the shell directly; curl and openssl since 2026-11-30).
    assert "for tool in bash git jq curl openssl; do" in check and 'command -v "$tool"' in check
    assert "tmux" not in check
    # The version in the Dockerfile is the lock's and no other.
    assert set(re.findall(r"ttyd version ([0-9][0-9.]*)", dockerfile())) == {version}


def test_the_terminal_server_runs_only_as_the_workspace_service():
    """Slice S9 replaces "the terminal server does not run yet": ttyd starts only from the
    workspace service's run script, under stack-gateway; no ENTRYPOINT, CMD, ENV or EXPOSE of
    the image names it or its port, no other file of the rootfs starts it, and no file of that
    name is in the rootfs (the binary comes from the verified stage)."""
    for word, rest in instructions():
        if word in ("ENTRYPOINT", "CMD", "ENV", "EXPOSE"):
            assert "ttyd" not in rest and "7681" not in rest, (word, rest)
    assert not [p for p in (IMAGE / "rootfs").rglob("*") if p.is_file() and b"ttyd" in p.name.encode()]
    run = IMAGE / "rootfs" / "opt" / "bp" / "services" / "workspace" / "run"
    starters = sorted(p.relative_to(IMAGE / "rootfs") for p in (IMAGE / "rootfs").rglob("*")
                      if p.is_file() and b"/opt/bp/libexec/ttyd" in p.read_bytes())
    assert starters == [run.relative_to(IMAGE / "rootfs")], starters


def test_the_terminal_s_mount_points_are_bp_s_and_empty():
    """Slice S9: /home/bp (workspace-home) with its volume-owners row (7400:7400 0700), made
    before the build's settings search. /data/claude (claude-config) is NOT in the image
    (container suite m38-s44): a layer entry named claude fails the layer test, and a fresh
    volume took the image directory's 7400 owner, which a root container with CAP_CHOWN alone
    could not chmod. init's image makes the volume's owner and mode (volume-owners), and the
    build's "nothing named claude" check refuses the directory, with no exception for it."""
    text = re.sub(r"\\\n", " ", dockerfile())
    assert "install -d -o 0 -g 0 -m 0755 /data" in text
    assert "install -d -o 7400 -g 7400 -m 0700 /home/bp" in text
    made = [r for r in runs() if "install -d" in r and "/data/claude" in r]
    assert made == [], made
    # A command that makes a path, up to the end of its shell command (;, &, | or the line):
    # "install-gate" or a path inside /data/claude named in a check is not one.
    makes = re.compile(r"\b(?:mkdir|install\s+-d|ln\s+-s\w*|cp|mv|touch)\s[^;&|\n]*"
                       r"/data/claude(?=[\s/;&|]|$)", re.M)
    assert not makes.search(text), makes.search(text)
    assert not (IMAGE / "rootfs" / "data" / "claude").exists(), "COPY rootfs/ would make it"
    step = next(r for r in runs() if "-name claude" in r)
    assert "-not -path /data/claude" not in step
    assert "[ -e /data/claude ] || [ -L /data/claude ]" in step and "exit 1" in step
    home = next(i for i, r in enumerate(runs()) if "-m 0700 /home/bp" in r)
    searched = next(i for i, r in enumerate(runs()) if "for top in /home /root /data /work" in r)
    assert home < searched < runs().index(step)
    owners = (REPO_ROOT / "images" / "init" / "rootfs" / "opt" / "bp" / "etc" /
              "volume-owners").read_text().splitlines()
    assert "claude-config 7400 7400 0700" in owners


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
                   "/opt/bp/services/workspace/run", "/opt/bp/services/workspace/data/check",
                   *("/" + f for f in GATEWAY_FILES)):
        assert needle in step, needle
    services = IMAGE / "rootfs" / "opt" / "bp" / "services"
    assert sorted(p.name for p in services.iterdir()) == ["project-state", "workspace"]
    assert "ADD" not in [w for w, _ in instructions()]


# --- Task 4.5 (M4 slice S10): the approver config and the approvals mount points ------------

APPROVER = IMAGE / "rootfs" / "usr" / "local" / "governance-lib" / "governance-approver.env"
# Lane 5's interface, CORRECTION section: the four lines, exactly. governance 0.3.7's
# guards/web_approval.py reads this root-owned file and nothing else when it exists
# (config_source): the backend, the approvals directory (required, never a variable), the one
# accepted decision owner (the home app, 7108) and the group a request file must carry to be
# written 0640 (bp's, 7400, which bphome reads through its group_add).
APPROVER_LINES = (b"GOVERNANCE_APPROVER=web\n"
                  b"GOVERNANCE_WEB_APPROVAL_DIR=/data/approvals\n"
                  b"GOVERNANCE_WEB_APPROVER_UIDS=7108\n"
                  b"GOVERNANCE_WEB_APPROVER_GID=7400\n")


def test_the_approver_config_is_exactly_lane_5s_four_lines():
    assert APPROVER.read_bytes() == APPROVER_LINES
    assert not APPROVER.is_symlink() and not os.access(APPROVER, os.X_OK)
    # The only file of its directory in the repo, so the build's "only this file" check holds.
    assert sorted(p.name for p in APPROVER.parent.iterdir()) == ["governance-approver.env"]


def test_the_build_makes_the_approver_config_root_s_and_checks_it():
    """Root 0644 in a root 0755 directory, every directory up to / root's 0755 and no link (the
    hook refuses the file otherwise and the gate fails closed), the directory holds this one
    file, and its bytes are the four lines (the build compares them), so an image whose hook
    would read another backend, directory or approver cannot be built."""
    steps = [r for r in runs() if "governance-approver.env" in r]
    assert len(steps) == 1, steps
    step = steps[0]
    for needle in ("set -eu;", "chown 0:0 /usr/local/governance-lib", "chmod 0755 /usr/local/governance-lib",
                   "chmod 0644", "for p in / /usr /usr/local /usr/local/governance-lib; do",
                   '"0:0:755"', '"0:0:644"', '[ ! -L "$p" ]', '[ ! -L "$f" ]',
                   '[ "$(ls -A /usr/local/governance-lib)" = governance-approver.env ]',
                   "cmp -s", "exit 1"):
        assert needle in step, needle
    for line in APPROVER_LINES.decode().splitlines():
        assert line in step, line
    # After the image's rootfs is copied, and before the ownership check at the end.
    final = final_stage()
    at = next(i for i, (w, r) in enumerate(final) if w == "RUN" and "governance-approver.env" in r)
    rootfs = next(i for i, (w, r) in enumerate(final) if w == "COPY" and r == "rootfs/ /")
    owner = next(i for i, (w, r) in enumerate(final) if w == "RUN" and "writable by" in r)
    assert rootfs < at < owner


def test_the_ownership_check_covers_bp_s_added_groups():
    """Since Task 4.5 bp also holds 7108 (the decisions) and 7014 (its secret group): nothing
    under /opt/bp, /usr or /etc/claude-code may be writable through either group, so neither
    the approver config nor any program is bp's to change."""
    owner = next(r for r in runs() if "writable by" in r)
    for gid in ("7108", "7014"):
        assert gid in owner, gid
    assert "for gid in 7108 7014; do" in owner
    assert "/usr/local/governance-lib" not in owner  # /usr covers it, -xdev included


def test_the_approvals_mount_points():
    """/data/approvals root 0755 (bp cannot add a sibling of requests/ or decisions/), and the
    requests volume's mount point with its volume-owners row, 7400:7400 0750, so a fresh
    approval-requests volume gets it whichever container mounts it first. The decisions' mount
    point is the home app's image's (images/python-services/Dockerfile, Task 5.2)."""
    text = re.sub(r"\\\n", " ", dockerfile())
    assert "install -d -o 0 -g 0 -m 0755 /data/approvals " in text
    assert "install -d -o 7400 -g 7400 -m 0750 /data/approvals/requests" in text
    made = next(i for i, r in enumerate(runs()) if "/data/approvals/requests" in r)
    searched = next(i for i, r in enumerate(runs()) if "for top in /home /root /data /work" in r)
    assert made < searched
