"""Read the probe credentials under /secrets/bphome (plan Revision 6, call 1).

The folder is the secrets volume's bphome subpath, mounted read-only into bphome's
container with group 7005; init writes each file 0440 with that group (images/init's
lib/secret). Files are read at every use, so a regenerated value is picked up
without a restart. Every read goes through secretfile.py, the stack's one secret
reader (a byte-identical copy of images/init's lib/secretfile.py, step A review 4):
a link anywhere on the path is never followed, anything but a regular file is refused, and so is a file
whose mode has any bit for others or group write, all checked on the descriptor the
value is read from. The value must also be non-empty ASCII. ``values`` lists every
value, for redaction (sanitize.py). A file that is not there raises ``Absent``, a
ProbeError with the same reason, so a caller can tell "not installed" from "refused"
(codehardener.py).
"""

from __future__ import annotations

import os
from pathlib import Path

from . import secretfile
from .collector import ProbeError

MAX_BYTES = 8192


class Absent(ProbeError):
    """The credential's file is not there (secretfile's ABSENT)."""


class SecretStore:
    def __init__(self, root: str | Path = "/secrets/bphome"):
        self.root = Path(root)

    def _read(self, name: str) -> str:
        if not name or "/" in name or name.startswith("."):
            raise ProbeError(f"cannot read the credential {name}: not a plain file name")
        try:
            data = secretfile.read(self.root / name, name, MAX_BYTES)
        except secretfile.SecretFileError as exc:
            # The reader's reason reads "secret <name> is ..."; here: "...: <why>".
            why = exc.reason.removeprefix(f"secret {name} ").removeprefix("is ")
            error = Absent if exc.code == secretfile.ABSENT else ProbeError
            raise error(f"cannot read the credential {name}: {why}") from None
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
