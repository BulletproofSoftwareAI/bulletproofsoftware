"""Task 4.1 (M4 slice S3): Claude Code is installed at first start, never in an image.

claude-install is a one-shot of the -workspace image (uid 7401; spec M4, open call N2, option
a). Its entrypoint, /opt/bp/libexec/bp-claude-install, downloads the binary that the image's
copy of components.lock [tools.claude-code] pins for this architecture, through egress:8180
only (network install: egress and nothing else), checks its size and sha256, and installs it
into the claude-code volume (7401:7401 0750) as versions/<version>/claude with current
pointing at it. The terminal (slice S9) will mount the volume read-only and read it through
group 7401; /usr/local/bin/claude in the image is a link to /opt/claude-code/current/claude.

compose.test.yaml scales claude-install to 0, so the test stacks of every other container test
never download the 316 MiB binary (open call 9, option a: fixtures in every run). The tests
here run it on purpose:
  - test_claude_code_not_in_image_layers needs no network: the image itself, layer by layer.
  - the others are marked `live` as well as `container`: they download the pinned release from
    Anthropic's host through the stack's own egress, once per module (`-m "container and not
    live"` leaves them out on a machine without internet). They settle two facts S0 could not:
    that the pinned binary starts on the image's glibc (Wolfi glibc 2.44) on this architecture,
    and which glibc symbol versions it needs (read from its ELF header, not assumed).
    `claude --version` is the only command run; it needs no sign-in and no network, and it is
    run with no network at all.

Written with the slice; NOT run by its builder (the conductor runs the container suite).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tarfile
import tomllib
import uuid
from pathlib import Path

import pytest

from compose_harness import REPO_ROOT, Stack, new_project_name

pytestmark = pytest.mark.container

SERVICE = "claude-install"
INSTALLER = "/opt/bp/libexec/bp-claude-install"
IMAGE_LOCK = REPO_ROOT / "images" / "workspace" / "rootfs" / "opt" / "bp" / "etc" / "claude-code.lock"
LINK = "usr/local/bin/claude"
LINK_TARGET = "/opt/claude-code/current/claude"
# The image's glibc (build/wolfi-workspace.lock: glibc-2.44).
IMAGE_GLIBC = (2, 44)
LABEL = "bp-test-claude-install"


def lock() -> dict:
    return tomllib.loads(IMAGE_LOCK.read_text())["claude-code"]


def workspace_image() -> str:
    services = Stack(new_project_name()).config()["services"]
    return services["project-state"]["image"]


def docker(*args: str, timeout: float = 600, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, timeout=timeout, **kw)


def image_arch(image: str) -> str:
    proc = docker("image", "inspect", "-f", "{{.Architecture}}", image, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


# --- the image carries no Claude Code ------------------------------------------------------


def test_claude_code_not_in_image_layers(tmp_path):
    """No layer of the -workspace image (docker save) and no step of its history holds Claude
    Code: no regular file named claude, no file whose sha256 is the lock's for either
    architecture, no link named claude but /usr/local/bin/claude -> /opt/claude-code/current/claude;
    no history step names the download host. The image's own filesystem, before any install,
    has an empty /opt/claude-code owned by the installer (7401:7401 0750) and a dangling link."""
    image = workspace_image()
    pins = lock()
    digests = {pins[a]["sha256"] for a in ("amd64", "arm64")}
    sizes = {pins[a]["size"] for a in ("amd64", "arm64")}
    archive = tmp_path / "workspace.tar"
    proc = docker("save", "-o", str(archive), image, timeout=900)
    assert proc.returncode == 0, proc.stderr[-2000:]
    named, links, hashed = [], [], 0
    with tarfile.open(archive) as outer:
        layers = [m for m in outer.getmembers() if m.isfile()]
        assert layers, "docker save wrote no file"
        for member in layers:
            blob = outer.extractfile(member)
            try:
                inner = tarfile.open(fileobj=blob, mode="r:*")
            except tarfile.TarError:
                continue  # the manifest and config JSON
            with inner:
                for entry in inner.getmembers():
                    base = entry.name.rstrip("/").rsplit("/", 1)[-1]
                    if base == "claude":
                        if entry.issym():
                            links.append((entry.name, entry.linkname))
                        else:
                            named.append(entry.name)
                    if entry.isfile() and entry.size in sizes:
                        hashed += 1
                        data = inner.extractfile(entry).read()
                        assert hashlib.sha256(data).hexdigest() not in digests, entry.name
    assert named == [], f"a file named claude is in an image layer: {named}"
    assert set(links) == {(LINK, LINK_TARGET)}, links
    proc = docker("history", "--no-trunc", "--format", "{{.CreatedBy}}", image, text=True,
                  timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert "downloads.claude.ai" not in proc.stdout
    assert not any(d in proc.stdout for d in digests)
    # The filesystem as a container of the image sees it, before any install has run.
    name = f"{LABEL}-{uuid.uuid4().hex[:12]}"
    proc = docker("run", "--rm", "--name", name, "--label", LABEL, "--pull", "never",
                  "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt",
                  "no-new-privileges:true", "--user", "7401:7401", "--entrypoint", "/bin/sh",
                  image, "-c",
                  "find / -xdev -name claude 2>/dev/null; echo ---; "
                  "stat -c '%u:%g:%a' /opt/claude-code; ls -A /opt/claude-code; echo ---; "
                  "readlink /usr/local/bin/claude; test -e /usr/local/bin/claude || echo dangling",
                  text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    found, owner, link = proc.stdout.split("---\n")
    assert found.split() == ["/usr/local/bin/claude"], found
    assert owner.split() == ["7401:7401:750"], owner
    assert link.split() == [LINK_TARGET, "dangling"], link


# --- one real install, shared by the live tests ---------------------------------------------


@pytest.fixture(scope="module")
def installed():
    """The test stack, healthy, then one run of the real installer (the claude-install service,
    one-off, as compose runs it: its user, network, volume and entrypoint, and its name on the
    install network, which egress's gateway admits it by: --use-aliases, as `up` gives it);
    yields the stack and the run's output. Torn down with its volumes."""
    stack = Stack(new_project_name())
    try:
        stack.up()
        stack.wait_healthy()
        run = stack.run(SERVICE, [], timeout_s=1800, aliases=True)
        yield stack, run
    finally:
        stack.down()
        assert stack.leftovers() == []


def volume_container(stack: Stack, user: str, script: str, *, read_only: bool = True,
                     groups: tuple[str, ...] = ("7401",)) -> subprocess.CompletedProcess:
    """A throwaway container of the -workspace image with the stack's claude-code volume at
    /opt/claude-code and no network, as USER (the terminal's bp is 7400 with group 7401)."""
    image = stack.env["BP_WORKSPACE_IMAGE"]
    mount = f"type=volume,source={stack.project}_claude-code,target=/opt/claude-code"
    if read_only:
        mount += ",readonly"
    args = ["run", "--rm", "--name", f"{stack.project}-cc-{uuid.uuid4().hex[:8]}", "--label",
            LABEL, "--pull", "never", "--network", "none", "--read-only", "--tmpfs", "/tmp",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--user", user]
    for g in groups:
        args += ["--group-add", g]
    args += ["--mount", mount, "-e", "HOME=/tmp/home", "-e", "CLAUDE_CONFIG_DIR=/tmp/claude",
             "--entrypoint", "/bin/sh", image, "-c", script]
    return docker(*args, text=True, timeout=300)


def egress_lines(stack: Stack) -> list[str]:
    return [line for line in stack.logs("egress").splitlines()
            if line.startswith("egress-proxy: ") and " name=" in line]


@pytest.mark.live
def test_claude_install_downloads_through_egress_only(installed):
    """The first run exits 0 and prints one line per stage, never a body; the one tunnel egress
    opened for it is downloads.claude.ai:443 (test_claude_install_reaches_only_the_download_host:
    the installer has no other destination to ask for, and egress refuses every unlisted one,
    tests/container/test_workspace_egress.py); the volume holds the version and current."""
    stack, run = installed
    assert run.returncode == 0, run.stdout + run.stderr
    lines = run.stdout.splitlines()
    assert lines and all(line.startswith("bp-claude-install: ") for line in lines), lines
    pins = lock()
    assert any("downloaded" in line for line in lines), lines
    assert any(f"current -> versions/{pins['version']}" in line for line in lines), lines
    allowed = [line for line in egress_lines(stack) if " allowed " in line]
    assert allowed and all(" name=downloads.claude.ai port=443 " in line for line in allowed), allowed
    proc = volume_container(stack, "7401:7401", "cd /opt/claude-code && find . | sort && "
                            "readlink current && stat -c '%n %u:%g:%a' . versions versions/* "
                            "versions/*/claude")
    assert proc.returncode == 0, proc.stderr
    v = pins["version"]
    assert f"./versions/{v}/claude" in proc.stdout.split()
    assert f"versions/{v}" in proc.stdout.split()
    for row in (". 7401:7401:750", "versions 7401:7401:750", f"versions/{v} 7401:7401:750",
                f"versions/{v}/claude 7401:7401:750"):
        assert row in proc.stdout, (row, proc.stdout)


@pytest.mark.live
def test_claude_code_version_matches_lock(installed):
    """`claude --version`, as the terminal's user (7400, group 7401), with the volume read-only
    and no network, prints the locked version ("2.1.317 (Claude Code)", the form S0 recorded for
    2.1.326); the file it runs has the lock's sha256 for this architecture. This is also the
    first time the pinned binary starts on the image's Wolfi glibc (S0 F10)."""
    stack, run = installed
    assert run.returncode == 0, run.stderr
    pins = lock()
    arch = image_arch(stack.env["BP_WORKSPACE_IMAGE"])
    assert arch in ("amd64", "arm64"), arch
    proc = volume_container(stack, "7400:7400", "sha256sum /opt/claude-code/current/claude && "
                            "exec /usr/local/bin/claude --version")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    first, version_line = proc.stdout.splitlines()[0], proc.stdout.splitlines()[-1]
    assert first.split()[0] == pins[arch]["sha256"], first
    assert re.fullmatch(rf"{re.escape(pins['version'])} \(Claude Code\)", version_line.strip()), \
        version_line


# Reads the dynamic section's version needs and the program interpreter from an ELF64 LE file,
# without running it. argv[1]: the file. Prints JSON.
ELF_NEEDS = r"""
import json, struct, sys
f = open(sys.argv[1], "rb")
def read(off, n):
    f.seek(off)
    return f.read(n)
ident = read(0, 16)
assert ident[:4] == b"\x7fELF" and ident[4] == 2 and ident[5] == 1, "not an ELF64 LE file"
(_t, machine, _v, _e, phoff, shoff, _fl, _eh, phentsize, phnum, shentsize, shnum,
 _shstrndx) = struct.unpack("<HHIQQQIHHHHHH", read(16, 48))
interp = None
for i in range(phnum):
    p_type, _pf, p_offset, _va, _pa, p_filesz, _ms, _al = struct.unpack(
        "<IIQQQQQQ", read(phoff + i * phentsize, 56))
    if p_type == 3:
        interp = read(p_offset, p_filesz).rstrip(b"\0").decode()
sections = [struct.unpack("<IIQQQQIIQQ", read(shoff + i * shentsize, 64)) for i in range(shnum)]
libs, versions = set(), set()
for s in sections:
    if s[1] != 0x6ffffffe:  # SHT_GNU_verneed
        continue
    strtab_off = sections[s[6]][4]
    def cstr(o):
        return read(strtab_off + o, 256).split(b"\0", 1)[0].decode()
    off = s[4]
    for _ in range(s[7]):
        _ver, cnt, vn_file, vn_aux, vn_next = struct.unpack("<HHIII", read(off, 16))
        libs.add(cstr(vn_file))
        aoff = off + vn_aux
        for _ in range(cnt):
            _h, _f, _o, vna_name, vna_next = struct.unpack("<IHHII", read(aoff, 16))
            versions.add(cstr(vna_name))
            aoff += vna_next
        off += vn_next
glibc = sorted(tuple(int(x) for x in v[6:].split(".")) for v in versions
               if v.startswith("GLIBC_") and v[6:].replace(".", "").isdigit())
print(json.dumps({"machine": machine, "interp": interp, "libs": sorted(libs),
                  "glibc_max": list(glibc[-1]) if glibc else None}))
"""


@pytest.mark.live
def test_claude_code_glibc_need_is_met_by_the_image(installed):
    """S0 could not say which glibc the binary needs (the docs give none). Read, not run: the
    highest GLIBC_x.y symbol version in its ELF version needs is at most the image's 2.44, and
    its program interpreter exists in the image. The assertion message records what it needs."""
    stack, run = installed
    assert run.returncode == 0, run.stderr
    script = ELF_NEEDS.replace("'", "'\"'\"'")
    proc = volume_container(stack, "7400:7400", f"python3 -I -c '{script}' "
                            "/opt/claude-code/current/claude")
    assert proc.returncode == 0, proc.stderr
    needs = json.loads(proc.stdout)
    assert needs["glibc_max"] is not None, needs
    assert tuple(needs["glibc_max"]) <= IMAGE_GLIBC, f"the binary needs {needs}"
    assert needs["interp"], needs
    proc = volume_container(stack, "7400:7400", f"test -e '{needs['interp']}'")
    assert proc.returncode == 0, f"program interpreter {needs['interp']} is not in the image"
    print(f"claude {lock()['version']} needs: {needs}")


@pytest.mark.live
def test_claude_install_second_start_makes_no_request(installed):
    """A second run finds the version in place: exit 0, "already installed", and egress logs
    no new tunnel."""
    stack, run = installed
    assert run.returncode == 0, run.stderr
    before = egress_lines(stack)
    again = stack.run(SERVICE, [], timeout_s=600, aliases=True)
    assert again.returncode == 0, again.stdout + again.stderr
    assert "already installed" in again.stdout, again.stdout
    assert egress_lines(stack) == before


@pytest.mark.live
def test_claude_binary_not_writable_by_bp(installed):
    """The terminal's user (7400, reading through group 7401) can run the binary but cannot
    write, rename or replace it, current or versions/, even if the volume were mounted
    read-write; mounted read-only (as the terminal will), not even the installer's uid can."""
    stack, run = installed
    assert run.returncode == 0, run.stderr
    probe = ("cd /opt/claude-code; v=$(readlink current); n=0; "
             "for t in \"echo x >> $v/claude\" \"mv $v/claude $v/c2\" \"ln -sfn /tmp current\" "
             "\"rm -f current\" \"mkdir versions/9.9.9\" \"cp /bin/sh $v/claude\" \"touch .x\" "
             "\"chmod 0777 $v/claude\"; do sh -c \"$t\" 2>/dev/null && { echo \"allowed: $t\"; "
             "n=1; }; done; test -x current/claude || echo 'cannot execute'; exit $n")
    for user, read_only in (("7400:7400", False), ("7400:7400", True), ("7401:7401", True)):
        proc = volume_container(stack, user, probe, read_only=read_only)
        assert proc.returncode == 0 and proc.stdout == "", (user, read_only, proc.stdout,
                                                            proc.stderr)
    # Without the installer's group, the terminal's user cannot even read it.
    proc = volume_container(stack, "7400:7400", "ls /opt/claude-code", groups=())
    assert proc.returncode != 0
