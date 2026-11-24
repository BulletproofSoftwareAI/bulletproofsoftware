"""bphome-admin: the two things an owner does to the home app from a terminal (Milestone 3
spec 2.5 "Changing the Ollama address later" and slice S6; open calls 7 and 8).

    docker compose exec -T bphome /opt/bp/libexec/bphome-admin ollama-url < address.txt
    docker compose exec -T bphome /opt/bp/libexec/bphome-admin reset

- ``ollama-url`` reads one address on standard input, runs the setup form's own check
  (ollama.check: the same rules, the same fixed sentences), prints what the form would
  show (the models found and the pull line for each required model that is missing),
  writes ollama.json and one audit line. An address that does not answer changes nothing.
- ``reset`` reads the word ``reset`` on standard input and then removes the admin record,
  the last used code and the failed sign-in counter, after writing its audit line. The
  running app reads those files on every request, so setup is open again at once and every
  session is worth nothing (it names an admin that is gone). It is the answer to a lost
  authenticator and to an admin record that cannot be read; whoever can run it already
  controls the host. ollama.json and the audit log stay.

Every value comes from standard input. The command line holds the command's name and
nothing else, and anything more is refused without being repeated: a command line is
readable by every process on the host. Nothing is read from the environment.

The command must run as the home app's own user (the owner of /data/bphome), which is what
``docker compose exec bphome`` does: files written by another user would be unreadable to
the app, or refused by its reader.
"""

from __future__ import annotations

import os
import time
from typing import Callable, TextIO

from . import audit, ollama, ratelimit, setupform, shares, totp
from .audit import Audit
from .ollama import OllamaAnswer
from .store import ADMIN_FILE, Store, StoreError

NAME = "bphome-admin"
USAGE = (f"usage: {NAME} ollama-url   (the address is read from standard input)\n"
         f"       {NAME} reset        (the word reset is read from standard input)")
# The address in the audit line: the command runs inside the home app's container.
LOCAL = "127.0.0.1"
MAX_INPUT = 1024
RESET_WORD = "reset"
# What reset removes, in this order: the record first, so sign-in closes before anything else.
RESET_FILES = (ADMIN_FILE, totp.LAST_STEP_FILE, ratelimit.FAILURES_FILE)


def one_line(stdin: TextIO) -> str | None:
    """Standard input when it is one line of at most MAX_INPUT characters (its line end
    dropped); None otherwise."""
    text = stdin.read(MAX_INPUT + 2)
    if text.endswith("\n"):
        text = text[:-1]
    if text.endswith("\r"):
        text = text[:-1]
    if not text or len(text) > MAX_INPUT or "\n" in text or "\r" in text:
        return None
    return text


def wrong_user(store: Store) -> bool:
    try:
        return os.stat(store.root).st_uid != os.geteuid()
    except OSError:
        return False  # no directory: the write below says so


def set_ollama_url(store: Store, stdin: TextIO, stdout: TextIO, stderr: TextIO,
                   check: Callable[[str], OllamaAnswer], clock: Callable[[], float]) -> int:
    text = one_line(stdin)
    if text is None:
        print(f"{NAME}: send one address, on one line, on standard input", file=stderr)
        return 2
    answer = check(text)
    if not answer.ok:
        reason = (f" Reason: {answer.category}." if answer.kind == ollama.NOT_ALLOWED
                  and answer.category else "")
        print(f"{answer.message}{reason}", file=stderr)
        print(f"{NAME}: nothing was changed", file=stderr)
        return 1
    for line in setupform.report(answer).lines():
        print(line, file=stdout)
    now = clock()
    try:
        setupform.write_ollama(store, answer, now)
        Audit(store, stdout).write(audit.OLLAMA_URL_SET, LOCAL, now)
        sync_shares(store, stderr)
    except StoreError as exc:
        print(f"{NAME}: {exc.reason}", file=stderr)
        return 1
    return 0


def sync_shares(store: Store, stderr: TextIO) -> None:
    """W12c and W12 (shares.py): the step-up copy goes with the admin record, the relay's
    address follows ollama.json. A problem is one line; the command's own change stands."""
    for line in shares.sync(store):
        print(f"{NAME}: {line}", file=stderr)


def remove(store: Store, names: tuple[str, ...]) -> list[str]:
    """Remove the named files of the data directory; returns those that were there. The
    one place the admin record is ever removed (store.py has no call that could). A name
    held by an empty folder goes too: reset is also the repair for a damaged record."""
    dfd = store._open_dir()  # the store's own walk to the directory, following no link
    removed = []
    try:
        for name in names:
            try:
                os.unlink(name, dir_fd=dfd)
            except FileNotFoundError:
                continue
            except (IsADirectoryError, PermissionError):
                os.rmdir(name, dir_fd=dfd)
            removed.append(name)
        os.fsync(dfd)
    except OSError as exc:
        raise StoreError(f"cannot remove a file of the data directory: "
                         f"{exc.strerror or exc.__class__.__name__}") from None
    finally:
        os.close(dfd)
    return removed


def reset(store: Store, stdin: TextIO, stdout: TextIO, stderr: TextIO,
          clock: Callable[[], float]) -> int:
    if one_line(stdin) != RESET_WORD:
        print(f"{NAME}: nothing was removed. To reset the admin, send the word "
              f"{RESET_WORD} on standard input", file=stderr)
        return 2
    # The step-up copy first (W12c; review W12 r2, finding 1): a reset that cannot withdraw
    # it from compliance changes nothing, and a reset killed after it leaves no old admin's
    # TOTP key readable there. Removing it alone is harmless: the next start or setup writes
    # it again from the record.
    try:
        shares.remove(shares.STEP_UP)
    except shares.ShareError as exc:
        print(f"{NAME}: nothing was removed: {exc}", file=stderr)
        return 1
    try:
        # Then the line: a reset that cannot be recorded does not happen.
        Audit(store, stdout).write(audit.ADMIN_RESET, LOCAL, clock())
        removed = remove(store, RESET_FILES)
        sync_shares(store, stderr)
    except StoreError as exc:
        print(f"{NAME}: {exc.reason}", file=stderr)
        return 1
    print(f"{NAME}: removed {', '.join(removed) if removed else 'nothing (there was no admin)'}. "
          f"Every session has ended. Open /setup to set up again.", file=stdout)
    return 0


def main(argv: list[str], stdin: TextIO, stdout: TextIO, stderr: TextIO,
         store: Store | None = None, check: Callable[[str], OllamaAnswer] = ollama.check,
         clock: Callable[[], float] = time.time) -> int:
    """Exit code 0 when the command did its work, 1 when it could not, 2 when it was not
    called as the usage says. Arguments are never repeated in a message."""
    if len(argv) != 2 or argv[1] not in ("ollama-url", "reset"):
        print(USAGE, file=stderr)
        return 2
    store = store if store is not None else Store()
    if wrong_user(store):
        print(f"{NAME}: run this as the home app's own user: docker compose exec bphome "
              f"/opt/bp/libexec/{NAME} {argv[1]}, without -u", file=stderr)
        return 1
    if argv[1] == "reset":
        return reset(store, stdin, stdout, stderr, clock)
    return set_ollama_url(store, stdin, stdout, stderr, check, clock)
