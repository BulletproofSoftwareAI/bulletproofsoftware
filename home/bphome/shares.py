"""The two files the home app hands to one other service (the owner's rulings W12c and W12,
2026-11-23), each in a directory of its own that only the home app and that one service can
read:

- /secrets/step-up/totp-secret, group step-up (7018: bphome and compliance): the admin's TOTP
  key as the admin record holds it (32 base32 characters), so bpcd's step-up checks the same
  codes as the dashboard and no second QR exists. Present only while an admin record exists:
  written at setup, removed by the admin reset.
- /settings/ollama-url, group settings (7019: bphome and ollama-relay): the Ollama address the
  setup page checked and stored (ollama.json), so the relay dials what the owner typed. The
  operator's BP_OLLAMA_URL still overrides it in the relay. Kept across an admin reset: it is
  not a credential, and the owner's Ollama does not change with the admin.

sync() derives both from the data directory and makes each file match: written when it
differs, removed when it should not exist. It runs when the app starts, after setup, after
admin set-ollama and after admin reset, so a recreated volume is repaired at the next start.
A file is written atomically: a new file in the same directory under a random name
(O_CREAT|O_EXCL|O_NOFOLLOW, mode 0600), its group set, written, fsynced, made 0440, renamed
over the old name, and the directory fsynced; a reader sees the old file or the new one,
never part of one. A temp file a killed write left behind (.<name>.*.tmp) is removed before
the next write or removal, so a restart is never stopped by one. Each directory must be a
real directory (no link) owned by this uid with that group, closed to the group's writes and
to others: anything else is refused and nothing is written there. No message here quotes a
value.
"""
from __future__ import annotations

import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path

from .health import Unreadable, stored_address
from .store import CorruptRecord, Store


@dataclass(frozen=True)
class Share:
    directory: Path
    name: str
    gid: int
    label: str


STEP_UP = Share(Path("/secrets/step-up"), "totp-secret", 7018, "the step-up TOTP copy")
SETTINGS = Share(Path("/settings"), "ollama-url", 7019, "the Ollama address for the relay")
MODE = 0o440
_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)


class ShareError(Exception):
    """A share that cannot be written or removed; the message names the share, never a value."""


def _open_dir(share: Share) -> int:
    try:
        dfd = os.open(share.directory, _DIR_FLAGS)
    except OSError as exc:
        raise ShareError(f"{share.label}: {share.directory} cannot be opened "
                         f"({exc.strerror or exc.__class__.__name__})") from None
    st = os.fstat(dfd)
    if st.st_uid != os.getuid() or st.st_gid != share.gid or st.st_mode & 0o027:
        os.close(dfd)
        raise ShareError(f"{share.label}: {share.directory} is not this app's, group "
                         f"{share.gid}, closed to the group's writes and to others")
    return dfd


def _sweep(dfd: int, share: Share) -> None:
    """Remove the temp files (.<name>.*.tmp) a killed write left in the share's directory."""
    prefix = f".{share.name}."
    for entry in os.listdir(dfd):
        if entry.startswith(prefix) and entry.endswith(".tmp"):
            try:
                os.unlink(entry, dir_fd=dfd)
            except FileNotFoundError:
                pass


def _current(dfd: int, name: str) -> bytes | None:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    except OSError:  # absent, or a link (ELOOP) or anything else: replaced by the rename
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
            return None
        return os.read(fd, 4097)
    finally:
        os.close(fd)


def write(share: Share, data: bytes) -> bool:
    """Make the share hold ``data``; False when it already did."""
    dfd = _open_dir(share)
    tmp = f".{share.name}.{secrets.token_hex(8)}.tmp"
    try:
        _sweep(dfd, share)
        if _current(dfd, share.name) == data:
            return False
        fd = os.open(tmp, _FLAGS, 0o600, dir_fd=dfd)
        try:
            os.fchown(fd, -1, share.gid)
            os.write(fd, data)
            os.fsync(fd)
            os.fchmod(fd, MODE)
        finally:
            os.close(fd)
        os.rename(tmp, share.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        os.fsync(dfd)
        return True
    except OSError as exc:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise ShareError(f"{share.label} cannot be written "
                         f"({exc.strerror or exc.__class__.__name__})") from None
    finally:
        os.close(dfd)


def remove(share: Share) -> bool:
    """Remove the share; False when it was not there."""
    dfd = _open_dir(share)
    try:
        _sweep(dfd, share)
        os.unlink(share.name, dir_fd=dfd)
        os.fsync(dfd)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ShareError(f"{share.label} cannot be removed "
                         f"({exc.strerror or exc.__class__.__name__})") from None
    finally:
        os.close(dfd)


def wanted(store: Store) -> dict[str, bytes | None]:
    """What each share (by its file name) should hold now, from the data directory: None
    means absent. A record or ollama.json that cannot be read leaves its share as it is (it
    is not in the result)."""
    out: dict[str, bytes | None] = {}
    try:
        record = store.read_admin()
        out[STEP_UP.name] = record.totp_secret.encode("ascii") if record is not None else None
    except (CorruptRecord, ValueError):  # ValueError: not ASCII (review W12 r2, finding 3)
        pass
    try:
        address = stored_address(store)
        out[SETTINGS.name] = address.display.encode("ascii") if address is not None else None
    except (Unreadable, ValueError):
        pass
    return out


def sync(store: Store, shares: tuple[Share, ...] | None = None) -> list[str]:
    """Make every share match the data directory (STEP_UP and SETTINGS unless named).
    Returns one line per problem (empty when all is well); a problem with one share never
    stops the other."""
    shares = (STEP_UP, SETTINGS) if shares is None else shares
    problems = []
    want = wanted(store)
    for share in shares:
        if share.name not in want:
            continue
        try:
            if want[share.name] is None:
                remove(share)
            else:
                write(share, want[share.name])
        except ShareError as exc:
            problems.append(str(exc))
    return problems
