#!/usr/bin/python3 -I
"""secretfile: read one secret file through one descriptor (plan Revision 8, step A review 4).

The one reader of a secret file in this stack. Every check is made on the descriptor the
bytes are then read from, so nothing can be swapped in between a check and the read:
  1. the file's directory is opened with O_NOFOLLOW and O_DIRECTORY (a link there is
     refused), and the file is opened relative to it with O_NOFOLLOW (a link is refused),
     O_NONBLOCK (a FIFO cannot hang the reader) and O_NOCTTY;
  2. fstat on that descriptor: a regular file, at most MAX_BYTES long;
  3. the mode rule: no permission bit for others at all (mode & 0o007), and no write bit
     for the group (mode & 0o020). Group READ is allowed on purpose: init writes every
     secret 0440 with the service's group, and each container reads its secrets through
     that group (compose group_add);
  4. the bytes are read from that same descriptor, and only then returned.
The value is returned as bytes and never logged; a refusal names the file and why, never
its contents.

One file, byte for byte in three places (tests/unit/test_secret.py pins them equal):
  - images/init/rootfs/opt/bp/lib/secretfile.py: next to lib/secret, which reads through
    it; the python-services image copies both from the init image;
  - home/bphome/secretfile.py: the home app's SecretStore (front);
  - images/workspace/rootfs/opt/bp/lib/secretfile.py: the exporter and its health check.

Command line (lib/secret's read): secretfile.py <path> [<label>]
  prints the value on stdout, unchanged; exit 0. Otherwise one line on stderr,
  "secret: <reason>", and exit 4 (absent) or 5 (refused, or cannot be read), lib/secret's
  codes.
"""

from __future__ import annotations

import errno
import os
import stat
import sys

ABSENT = 4
REFUSED = 5
MAX_BYTES = 8192
OTHERS = 0o007       # any permission bit for others
GROUP_WRITE = 0o020  # the group may read, never write


class SecretFileError(Exception):
    """A secret file that is absent (code ABSENT) or refused (code REFUSED)."""

    def __init__(self, code: int, reason: str):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def mode_problem(mode: int) -> str | None:
    """Why a file's mode breaks the rule, or None when it keeps it."""
    perm = stat.S_IMODE(mode)
    if perm & OTHERS:
        return f"can be read or written by others (mode {perm:04o})"
    if perm & GROUP_WRITE:
        return f"can be written by its group (mode {perm:04o})"
    return None


def _flag(name: str) -> int:
    return getattr(os, name, 0)


def read(path: str | os.PathLike, label: str | None = None, max_bytes: int = MAX_BYTES) -> bytes:
    """The bytes of the secret file at ``path``; SecretFileError when it is absent or the
    file, its directory or its mode is refused. ``label`` names it in reasons."""
    path = os.fspath(path)
    label = label or path
    directory, name = os.path.split(path)
    if not name or name in (".", ".."):
        raise SecretFileError(REFUSED, f"secret {label} is not a file name")
    # O_PATH (Linux) needs no read permission on the directory, only search, as a plain
    # path lookup does; elsewhere the directory is opened for reading.
    dir_flags = (_flag("O_PATH") or os.O_RDONLY) | _flag("O_DIRECTORY") | os.O_NOFOLLOW \
        | _flag("O_CLOEXEC")
    try:
        dfd = os.open(directory or ".", dir_flags)
    except FileNotFoundError:
        raise SecretFileError(ABSENT, f"secret {label} is absent") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise SecretFileError(REFUSED, f"the directory of secret {label} is a symbolic link "
                                           f"or not a directory; refused") from None
        if exc.errno == errno.EACCES:
            raise SecretFileError(REFUSED, f"permission denied reading {label}") from None
        raise SecretFileError(REFUSED, f"cannot open the directory of {label}: "
                                       f"{exc.strerror or exc.__class__.__name__}") from None
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _flag("O_NOCTTY")
                     | _flag("O_CLOEXEC"), dir_fd=dfd)
    except FileNotFoundError:
        raise SecretFileError(ABSENT, f"secret {label} is absent") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):  # Linux and macOS; EMLINK on BSDs
            raise SecretFileError(REFUSED, f"secret {label} is a symbolic link; refused") from None
        if exc.errno == errno.EACCES:
            raise SecretFileError(REFUSED, f"permission denied reading {label}") from None
        raise SecretFileError(REFUSED, f"cannot open {label}: "
                                       f"{exc.strerror or exc.__class__.__name__}") from None
    finally:
        os.close(dfd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise SecretFileError(REFUSED, f"secret {label} is not a regular file")
        problem = mode_problem(info.st_mode)
        if problem:
            raise SecretFileError(REFUSED, f"secret {label} {problem}; refused")
        if info.st_size > max_bytes:
            raise SecretFileError(REFUSED, f"secret {label} is larger than {max_bytes} bytes")
        chunks = []
        size = 0
        while size <= max_bytes:
            chunk = os.read(fd, max_bytes + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > max_bytes:
            raise SecretFileError(REFUSED, f"secret {label} is larger than {max_bytes} bytes")
        return b"".join(chunks)
    except OSError as exc:
        raise SecretFileError(REFUSED, f"cannot read {label}: "
                                       f"{exc.strerror or exc.__class__.__name__}") from None
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print("usage: secretfile.py <path> [<label>]", file=sys.stderr)
        return 2
    try:
        value = read(argv[1], argv[2] if len(argv) == 3 else None)
    except SecretFileError as exc:
        print(f"secret: {exc.reason}", file=sys.stderr)
        return exc.code
    sys.stdout.buffer.write(value)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
