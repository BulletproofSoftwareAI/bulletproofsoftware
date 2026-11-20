"""bp doctor: what the plan's four checks can truthfully say from inside one container.

Run in the doctor one-shot: the init image, with every stack volume mounted read-only as
init mounts them, a uid that can read none of them, and no network. It prints:

  1. the bind-mount check, lib/firststart/00-volume-check.sh, unchanged: one line per
     volume. It is complete only where every volume is mounted, which is this container:
     init's list (etc/volume-mounts) and the backups volume at /backups, which init does
     not mount;
  2. the memory Docker offers (MemTotal of /proc/meminfo, the Docker VM's on Docker
     Desktop) against the design's figure, 8 GB of Docker memory (docs/design.md,
     "Runs ... within 8 GB of Docker memory");
  3. this container's own memory and pids limits, as its cgroup states them. compose.yaml
     sets no memory limit on any service (owner's ruling, plan Revision 8: no per-container
     mem_limit until the per-container figures are measured) and a pids_limit only on
     workspace (2048) and claude-install (512) (owner, 2026-11-20; SECURITY.md "Process
     limits"), so "none set" is the truthful answer for doctor's own container, and a
     container cannot read another container's limits;
  4. where to read the Ollama check: doctor has no network, so it names bp status.

Nothing is invented: a check that cannot be made prints "not checked: <why>".
Exit code: 0 when no line is a WARNING, 1 when one is, 2 when a check could not be run.
"""

from __future__ import annotations

import subprocess
from typing import Callable

from .layout import COMPOSE

VOLUME_CHECK = "/opt/bp/lib/firststart/00-volume-check.sh"
VOLUME_LIST = "/opt/bp/etc/volume-mounts"
# The backups volume, where the tools mount it (init does not: review finding 3).
BACKUPS_MOUNT = "/backups"
MEMINFO = "/proc/meminfo"
# docs/design.md: "within 8 GB of Docker memory". A Docker Desktop set to 8 GB reports a
# little less than 8 GiB as MemTotal (the VM's kernel keeps some), so the comparison allows
# a tenth before it warns.
DESIGN_GB = 8
DESIGN_BYTES = DESIGN_GB * 1024 ** 3
ALLOWANCE = 0.9
CGROUP_FILES = {
    "memory": ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    "pids": ("/sys/fs/cgroup/pids.max", "/sys/fs/cgroup/pids/pids.max"),
}
# cgroup v1 states "no limit" as a number near 2^63.
V1_UNLIMITED = 1 << 60
STATUS_LINE = f"{COMPOSE} exec -T bphome /opt/bp/libexec/bp status"


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="ascii", errors="replace") as f:
            return f.read(65536)
    except OSError:
        return None


def mem_total(text: str | None) -> int | None:
    """MemTotal of a /proc/meminfo text, in bytes; None when it is not there."""
    for line in (text or "").splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == "MemTotal:" and fields[1].isdigit():
            return int(fields[1]) * 1024
    return None


def limit(paths: tuple[str, ...], read: Callable[[str], str | None] = _read) -> str:
    """"none set", a number, or "not checked: ..." for one cgroup limit of this container."""
    for path in paths:
        text = read(path)
        if text is None:
            continue
        value = text.strip()
        if value == "max":
            return "none set"
        if value.isdigit():
            return "none set" if int(value) >= V1_UNLIMITED else value
        return f"not checked: {path} holds an unexpected value"
    return "not checked: this container's cgroup files are not readable (" + ", ".join(paths) + ")"


def gib(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GiB"


def run(out: Callable[[str], None], version: str, volume_check: str = VOLUME_CHECK,
        read: Callable[[str], str | None] = _read) -> int:
    code = 0
    out(f"bp doctor (version {version})")
    out("")
    out("Volumes (a host folder instead of a named volume corrupts SQLite databases):")
    listed = [line.strip() for line in (read(VOLUME_LIST) or "").splitlines()
              if line.strip() and not line.lstrip().startswith("#")]
    proc = None
    if not listed:
        out(f"  not checked: the list of volumes {VOLUME_LIST} cannot be read")
        code = 2
    else:
        try:
            proc = subprocess.run(["/bin/sh", volume_check, *listed, BACKUPS_MOUNT],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            out(f"  not checked: the volume check could not be run ({exc.__class__.__name__})")
            code = 2
    if proc is not None:
        lines = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()]
        for line in lines:
            out(f"  {line}")
            if line.startswith("WARNING"):
                code = max(code, 1)
        if proc.returncode != 0:
            out(f"  not checked: the volume check ended with exit code {proc.returncode}")
            code = 2
    out("")
    out("Memory:")
    total = mem_total(read(MEMINFO))
    if total is None:
        out(f"  not checked: MemTotal is not in {MEMINFO}")
        code = max(code, 2)
    elif total < DESIGN_BYTES * ALLOWANCE:
        out(f"  WARNING: Docker offers {gib(total)} of memory; the design needs {DESIGN_GB} GB "
            f"of Docker memory. Give Docker more memory in its settings")
        code = max(code, 1)
    else:
        out(f"  Docker offers {gib(total)} of memory; the design needs {DESIGN_GB} GB of "
            f"Docker memory")
    out(f"  this container's memory limit: {limit(CGROUP_FILES['memory'], read)}")
    out("  not checked: the other containers' memory limits (a container reads only its own; "
        "compose.yaml sets none on any service)")
    out("")
    out("Process limit:")
    out(f"  this container's pids limit: {limit(CGROUP_FILES['pids'], read)}")
    out("  not checked: the other containers' pids limits (a container reads only its own; "
        "compose.yaml sets pids_limit only on workspace, 2048, and claude-install, 512)")
    out("")
    out("Ollama:")
    out("  not checked: doctor has no network. The Ollama check is the ollama line of:")
    out(f"    {STATUS_LINE}")
    return code
