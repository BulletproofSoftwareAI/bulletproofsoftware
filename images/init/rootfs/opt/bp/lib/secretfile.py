#!/usr/bin/python3 -I
"""secretfile: read one secret file through one descriptor (plan Revision 8, step A review 4).

The one reader of a secret file in this stack. Every check is made on the descriptor the
bytes are then read from, so nothing can be swapped in between a check and the read:
  1. the path must be absolute, with no '..' component. It is walked from "/" one
     directory at a time: each component is opened relative to its parent's descriptor
     (dir_fd) with O_NOFOLLOW and O_DIRECTORY, so a symbolic link at ANY depth is refused,
     not only in the file's own directory (step A review 5: os.open() of a whole path
     follows links in every component but the last). The file is opened relative to the
     last directory with O_NOFOLLOW (a link is refused), O_NONBLOCK (a FIFO cannot hang
     the reader) and O_NOCTTY;
  2. fstat on that descriptor: a regular file, at most MAX_BYTES long;
  3. the mode rule: no permission bit for others at all (mode & 0o007), and no write bit
     for the group (mode & 0o020). Group READ is allowed on purpose: init writes every
     secret 0440 with the service's group, and each container reads its secrets through
     that group (compose group_add);
  4. the bytes are read from that same descriptor, and only then returned.
The value is returned as bytes and never logged; a refusal names the file and why, never
its contents. Mount points are directories, not links, so the secrets volume's subpath
mounts (/secrets/<svc>) are walked like any directory.

One file, byte for byte in three places (tests/unit/test_secret_file_rule.py pins them):
  - images/init/rootfs/opt/bp/lib/secretfile.py: next to lib/secret, which reads through
    it; the python-services image copies both from the init image;
  - home/bphome/secretfile.py: the home app's SecretStore (bphome);
  - images/workspace/rootfs/opt/bp/lib/secretfile.py: the exporter and its health check.

Command line:
  secretfile.py <path> [<label>]
      lib/secret's read: prints the value on stdout, unchanged; exit 0.
  secretfile.py --directory <path> <label>
      lib/secret's write forms, before they act on paths: exit 0 when <path> is a
      directory reached from / with no link on the way; nothing on stdout.
  Otherwise one line on stderr, "secret: <reason>", and exit 4 (absent) or 5 (refused,
  or cannot be read), lib/secret's codes.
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


# O_PATH (Linux) and O_SEARCH (macOS) need no read permission on a directory, only
# search, as a plain path lookup does; elsewhere each directory is opened for reading.
DIR_FLAGS = (_flag("O_PATH") or _flag("O_SEARCH") or os.O_RDONLY) | _flag("O_DIRECTORY") \
    | os.O_NOFOLLOW | _flag("O_CLOEXEC")


def _components(path: str, subject: str) -> list[str]:
    """The directory names of the absolute ``path``, in order; '' and '.' are skipped."""
    if not path.startswith("/"):
        raise SecretFileError(REFUSED, f"{subject} is not absolute; refused")
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise SecretFileError(REFUSED, f"{subject} has a '..' component; refused")
    return parts


def _walk(parts: list[str], subject: str, absent: str, label: str) -> int:
    """A descriptor for the directory "/" + "/".join(parts), opened from "/" one component
    at a time relative to its parent's descriptor, each with O_NOFOLLOW and O_DIRECTORY."""
    fd = os.open("/", DIR_FLAGS)
    done = ""
    try:
        for part in parts:
            done = f"{done}/{part}"
            try:
                nfd = os.open(part, DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                raise SecretFileError(ABSENT, absent) from None
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
                    raise SecretFileError(REFUSED, f"{subject} has a symbolic link or a "
                                                   f"non-directory at {done}; refused") from None
                if exc.errno == errno.EACCES:
                    raise SecretFileError(REFUSED, f"permission denied reading {label}") from None
                raise SecretFileError(REFUSED, f"cannot open {done} ({subject}): "
                                               f"{exc.strerror or exc.__class__.__name__}") \
                    from None
            os.close(fd)
            fd = nfd
    except BaseException:
        os.close(fd)
        raise
    return fd


def check_directory(path: str | os.PathLike, label: str) -> None:
    """SecretFileError unless ``path`` is a directory reached from / with no link on the
    way (lib/secret's write forms ask this of the secrets root before acting on paths)."""
    path = os.fspath(path)
    fd = _walk(_components(path, label), label, f"{label} is absent", label)
    os.close(fd)


def read(path: str | os.PathLike, label: str | None = None, max_bytes: int = MAX_BYTES) -> bytes:
    """The bytes of the secret file at ``path``; SecretFileError when it is absent or the
    file, any directory on its path or its mode is refused. ``label`` names it in reasons."""
    path = os.fspath(path)
    label = label or path
    subject = f"the path of secret {label}"
    if path.rsplit("/", 1)[-1] in ("", ".", ".."):
        raise SecretFileError(REFUSED, f"secret {label} is not a file name")
    parts = _components(path, subject)
    name = parts.pop()
    dfd = _walk(parts, subject, f"secret {label} is absent", label)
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
    try:
        if len(argv) == 4 and argv[1] == "--directory":
            check_directory(argv[2], argv[3])
            return 0
        if len(argv) not in (2, 3) or argv[1].startswith("--"):
            print("usage: secretfile.py <path> [<label>] | --directory <path> <label>",
                  file=sys.stderr)
            return 2
        value = read(argv[1], argv[2] if len(argv) == 3 else None)
    except SecretFileError as exc:
        print(f"secret: {exc.reason}", file=sys.stderr)
        return exc.code
    sys.stdout.buffer.write(value)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
