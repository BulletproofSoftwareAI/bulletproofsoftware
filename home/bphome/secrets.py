"""Read the probe credentials under /secrets/bphome (plan Revision 6, call 1).

The folder is the secrets volume's bphome subpath, mounted read-only into -front
with group 7005; init writes each file 0440 with that group (images/init's
lib/secret). Files are read at every use, so a regenerated value is picked up
without a restart. A link is never followed and anything but a regular, non-empty
file is refused. ``values`` lists every value, for redaction (sanitize.py).
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .collector import ProbeError

MAX_BYTES = 8192


class SecretStore:
    def __init__(self, root: str | Path = "/secrets/bphome"):
        self.root = Path(root)

    def _read(self, name: str) -> str:
        if not name or "/" in name or name.startswith("."):
            raise ProbeError(f"cannot read the credential {name}: not a plain file name")
        try:
            fd = os.open(self.root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as exc:
            raise ProbeError(f"cannot read the credential {name}: "
                             f"{exc.strerror or exc.__class__.__name__}") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise ProbeError(f"cannot read the credential {name}: not a regular file")
            if info.st_size > MAX_BYTES:
                raise ProbeError(f"cannot read the credential {name}: larger than {MAX_BYTES} bytes")
            data = os.read(fd, MAX_BYTES + 1)
        except OSError as exc:
            raise ProbeError(f"cannot read the credential {name}: "
                             f"{exc.strerror or exc.__class__.__name__}") from None
        finally:
            os.close(fd)
        try:
            value = data.decode("ascii").strip()
        except UnicodeDecodeError:
            raise ProbeError(f"cannot read the credential {name}: not ASCII") from None
        if not value:
            raise ProbeError(f"the credential {name} is empty")
        return value

    def read(self, name: str) -> str:
        return self._read(name)

    def values(self) -> list[str]:
        """Every readable value in the folder; anything unreadable is skipped (it
        cannot leak what this process cannot read)."""
        out = []
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            return out
        for name in names:
            try:
                out.append(self._read(name))
            except ProbeError:
                continue
        return out
