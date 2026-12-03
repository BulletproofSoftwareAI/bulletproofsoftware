"""What the setup form and the admin command share (Milestone 3 spec 2.5, Task 3.3).

- Setups in progress. Between the form's two steps the new password's hash and the new
  TOTP key exist in this process's memory only, under the SHA-256 of the browser's bp_csrf
  cookie: 10 minutes, at most 16 at a time (the one that ends first makes room), 5 tries at
  the code. Nothing of a setup in progress is on disk, so a restart or a kill leaves no
  admin behind and setup starts again from its first step.
- ollama.json (schema bp-ollama/1): the checked address, when it was checked and the models
  it named. Written at setup, before the admin record, and by the admin command.
- judge/model.json (schema bp-judge/1; Marc's ruling, 2026-11-20): validation-gate's judge
  model, which the user picks on step 2 from the models their own Ollama listed in step 1's
  check, and nothing else: no model is assumed, none is pre-selected unless a stored choice
  is in that list, and a name not in it is refused with a fixed sentence that never repeats
  it. The file holds the name and the list it was checked against; judge/ is 0750 and the
  file 0640, so the terminal's container reads them through the home app's group (its
  bp-claude-seed holds the file to its own rules). With no choice, or an Ollama that lists
  no model, nothing is stored (an earlier file is removed) and the judge is `claude -p`.
  Written after ollama.json, before the admin record.
- The QR code of the otpauth address, as inline SVG made here by segno: no request leaves
  the page to draw it.
- The lines that say what the Ollama check found, the same on the page and from the admin
  command.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import stat
import threading
import time

import segno

from . import models
from .auth import Enrollment
from .ollama import OllamaAnswer
from .store import Store, StoreError

PENDING_S = 600
MAX_PENDING = 16
MAX_TRIES = 5
OLLAMA_FILE = "ollama.json"
OLLAMA_SCHEMA = "bp-ollama/1"
PLACEHOLDERS_FILE = "/opt/bp/etc/placeholders.txt"
QR_TITLE = "QR code for your authenticator app"
PULL_LINE = "Run this on the machine that runs Ollama:"
JUDGE_DIR = "judge"
JUDGE_FILE = "model.json"
JUDGE_SCHEMA = "bp-judge/1"
JUDGE_DIR_MODE = 0o750
# 0640: the workspace reads the judge choice through the directory's group, read-only
# (tests/unit/test_shared_file_modes.py pins it).
JUDGE_FILE_MODE = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
# 500 names of 200 characters (ollama.MAX_MODELS, MAX_MODEL_NAME), twice, and the frame.
JUDGE_MAX_BYTES = 256 * 1024
JUDGE_LABEL = "Judge model"
JUDGE_NONE = "None: the judge uses claude -p"
JUDGE_HINT = ("validation-gate's judge checks Claude's claims that work is done, on this model "
              "of your Ollama. With none, it uses claude -p on your own Claude login.")
JUDGE_NO_MODELS = ("Your Ollama has no models, so validation-gate's judge uses claude -p on "
                   "your own Claude login. No judge model is stored.")
JUDGE_NOT_LISTED = "That judge model is not one your Ollama listed. Choose one from the list."


@dataclasses.dataclass
class Pending:
    """One setup between its two steps."""

    enrollment: Enrollment = dataclasses.field(repr=False)
    ollama: OllamaAnswer
    expires: float
    tries: int = 0


class PendingTable:
    """The setups in progress, by the hash of the bp_csrf cookie. Every time is an argument."""

    def __init__(self) -> None:
        self._table: dict[str, Pending] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._table)

    @staticmethod
    def _key(cookie: object) -> str | None:
        if type(cookie) is not str or not cookie:
            return None
        return hashlib.sha256(cookie.encode("utf-8", "replace")).hexdigest()

    def _expire(self, now: float) -> None:
        for key in [k for k, entry in self._table.items() if now >= entry.expires]:
            del self._table[key]

    def put(self, cookie: str, enrollment: Enrollment, ollama: OllamaAnswer, now: float) -> None:
        """Keep a setup for 10 minutes from ``now``, replacing one under the same cookie."""
        key = self._key(cookie)
        if key is None:
            raise ValueError("no cookie to keep the setup under")
        with self._lock:
            self._expire(now)
            self._table.pop(key, None)
            while len(self._table) >= MAX_PENDING:
                del self._table[min(self._table, key=lambda k: self._table[k].expires)]
            self._table[key] = Pending(enrollment, ollama, now + PENDING_S)

    def get(self, cookie: object, now: float) -> Pending | None:
        key = self._key(cookie)
        with self._lock:
            self._expire(now)
            return self._table.get(key) if key is not None else None

    def wrong_code(self, cookie: object) -> bool:
        """Count one wrong code; True when that was the last try and the setup is gone."""
        key = self._key(cookie)
        with self._lock:
            entry = self._table.get(key) if key is not None else None
            if entry is None:
                return True
            entry.tries += 1
            if entry.tries >= MAX_TRIES:
                del self._table[key]
                return True
            return False

    def discard(self, cookie: object) -> None:
        key = self._key(cookie)
        with self._lock:
            if key is not None:
                self._table.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._table.clear()


def ollama_document(answer: OllamaAnswer, now: float) -> bytes:
    """ollama.json for a check that succeeded at ``now``."""
    if not answer.ok or answer.url is None:
        raise ValueError("only an address that answered is stored")
    doc = {"schema": OLLAMA_SCHEMA, "url": answer.url,
           "checked": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
           "models": list(answer.models)}
    return json.dumps(doc, separators=(",", ":")).encode("ascii") + b"\n"


def write_ollama(store: Store, answer: OllamaAnswer, now: float) -> None:
    """Replace ollama.json (0600, atomically). StoreError when it cannot be written."""
    store.write(OLLAMA_FILE, ollama_document(answer, now))


class JudgeRefused(ValueError):
    """A judge model that is not in the list of the check made for this setup."""

    message = JUDGE_NOT_LISTED


def judge_choice(value: str, names: tuple[str, ...]) -> str | None:
    """The form's judge field against the names of this setup's own Ollama check: "" is no
    choice (None); a name of the list is the choice; anything else is JudgeRefused, whose
    message never repeats it."""
    if value == "":
        return None
    if value not in tuple(names):
        raise JudgeRefused(JUDGE_NOT_LISTED)
    return value


def judge_document(model: str, names: tuple[str, ...]) -> bytes:
    """judge/model.json for ``model``, one of ``names`` (the list it was checked against)."""
    if model not in names:
        raise ValueError("only a model of the list is stored")
    doc = {"schema": JUDGE_SCHEMA, "model": model, "models": list(names)}
    return json.dumps(doc, separators=(",", ":")).encode("ascii") + b"\n"


def write_judge(store: Store, model: str | None, names: tuple[str, ...]) -> None:
    """Store the choice as judge/model.json (0640, atomically, in judge/ 0750), or remove an
    earlier one when there is no choice. A temp file a killed write left in judge/ goes first
    (setup's finish lock keeps a second write away). StoreError when it cannot be done."""
    if model is None and not os.path.lexists(store.root / JUDGE_DIR):
        return  # nothing stored before, and nothing to store
    judge = store.directory(JUDGE_DIR, JUDGE_DIR_MODE)
    judge.sweep()
    if model is None:
        _remove_choice(judge)
    else:
        judge.write(JUDGE_FILE, judge_document(model, names), JUDGE_FILE_MODE)


def _remove_choice(judge: Store) -> None:
    """Delete judge/model.json, if it is there, through the store's own walk to judge/ (no
    link followed), as admin.remove deletes reset's files: store.py has no call that does."""
    dfd = judge._open_dir()
    try:
        try:
            os.unlink(JUDGE_FILE, dir_fd=dfd)
        except FileNotFoundError:
            return
        os.fsync(dfd)
    except OSError as exc:
        raise StoreError(f"cannot remove {JUDGE_DIR}/{JUDGE_FILE}: "
                         f"{exc.strerror or exc.__class__.__name__}") from None
    finally:
        os.close(dfd)


def read_judge(store: Store) -> str | None:
    """The stored choice, only to pre-select it; None when there is none, or the file is
    refused or is not a bp-judge/1 document."""
    try:
        data = Store(store.root / JUDGE_DIR).read(JUDGE_FILE, JUDGE_MAX_BYTES)
    except StoreError:
        return None
    if data is None:
        return None
    try:
        doc = json.loads(data.decode("ascii"))
    except (ValueError, RecursionError):
        return None
    if type(doc) is not dict or doc.get("schema") != JUDGE_SCHEMA:
        return None
    model = doc.get("model")
    return model if type(model) is str else None


@dataclasses.dataclass(frozen=True)
class JudgeView:
    """The judge select on step 2: the names of this setup's Ollama check, in its order, and
    the one pre-selected, which is only ever one of them."""

    names: tuple[str, ...]
    selected: str | None

    label = JUDGE_LABEL
    none = JUDGE_NONE
    hint = JUDGE_HINT
    no_models = JUDGE_NO_MODELS


def judge_view(names: tuple[str, ...], preselect: str | None = None) -> JudgeView:
    names = tuple(names)
    return JudgeView(names, preselect if preselect in names else None)


@dataclasses.dataclass(frozen=True)
class OllamaReport:
    """What a successful check found, as the page and the admin command say it."""

    url: str
    names: tuple[str, ...]
    missing: tuple[tuple[str, str, str], ...]  # (component, model, "ollama pull <model>")

    @property
    def found_line(self) -> str:
        count = len(self.names)
        return f"Ollama at {self.url}: {count} {'model' if count == 1 else 'models'} found."

    def lines(self) -> list[str]:
        out = [self.found_line, *self.names]
        if self.missing:
            # The sentence once, then one command per missing model.
            out += [PULL_LINE, *(command for _component, _model, command in self.missing)]
        return out


def report(answer: OllamaAnswer,
           required: tuple[tuple[str, str, str], ...] = models.REQUIRED_MODELS) -> OllamaReport:
    if not answer.ok or answer.url is None:
        raise ValueError("only an address that answered has a report")
    return OllamaReport(answer.url, tuple(answer.models),
                        tuple(models.missing(answer.models, required)))


def qr_svg(uri: str) -> str:
    """The QR code of ``uri`` as one <svg> element: black on white in both themes (a
    scanner needs the contrast), sized by its viewBox, with no style attribute and no
    reference to anything outside itself."""
    out = io.BytesIO()
    segno.make(uri, error="m", micro=False).save(
        out, kind="svg", scale=1, border=4, xmldecl=False, svgns=False, omitsize=True,
        dark="#000000", light="#ffffff", title=QR_TITLE, svgclass="qr-code", lineclass=None,
        nl=False)
    return out.getvalue().decode("ascii")


def grouped(key: str) -> str:
    """The base32 key in groups of four, as a person types it into an app."""
    return " ".join(key[i:i + 4] for i in range(0, len(key), 4))


def read_placeholders(path: str | None = None) -> list[str]:
    """The lines of the image's placeholder list (auth.Auth takes them). OSError when the
    file cannot be read: setup must not run without the list."""
    with open(PLACEHOLDERS_FILE if path is None else path, encoding="utf-8") as handle:
        return handle.read().splitlines()
