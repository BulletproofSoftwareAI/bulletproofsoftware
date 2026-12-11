"""The Ollama light, the lights that need it, and ``collect`` (plan Task 3.5; Review Focus 2).

The Ollama light is a collector source like the others. Each round it reads the address
setup stored in ollama.json (Milestone 3 spec 2.5; written by the setup form and by
``bphome-admin ollama-url``) and runs the setup form's own check on it, ``ollama.check``:
the one request, with every rule of that module. A file is not trusted more than a form
field, so an address the form would refuse (loopback, link-local, one of this stack's own
containers) is refused here too and never connected to. There is no second client: this
module opens no connection.

What the light says:

  - green: the Ollama answers and has every model of ``models.REQUIRED_MODELS``;
  - amber, with the pull line of each missing model, when it answers and lacks one;
  - amber, "Ollama must be running", when it does not answer as Ollama;
  - amber, "not set yet", when no address is stored (setup was not done through the form);
  - amber when ollama.json cannot be read or does not hold an address.

It is never red: an Ollama that is down degrades the stack and does not take it down, and
nothing here restarts anything. Every reason is a fixed sentence: the check's own, or one
of this module's. None carries a byte of an answer or of an exception's text; the names in
a pull line are the required names from models.py, never a name the Ollama sent.

The check keeps its 5 s limit (ollama.TOTAL_S) and runs in a thread, on the collector's
schedule (every 10 s, from its cache: a page view never runs it). The collector's cap is
4 s, so this source carries its own, a little above the check's limit, and gives up by
itself just before that with an amber result; a failure of any kind is caught here and is
amber too, so the collector never has a reason to turn this light red.

``finish`` is the last step of the page's view of the lights (app.view): it marks which
lights /healthz counts and whether each is healthy by its own check, and then turns a
light amber, with the needed light's fix line, when its own check is green and a light it
needs (lights.NEEDS) is amber. A light that is down stays red with its own reason.
/healthz is the stack's own answer: it does not count a light outside the stack, nor a
tool's light that is not installed (lights.ABSENT), and it counts a light that is amber
only for what it needs as healthy. A needed light that is not installed turns nothing
amber, and a light that is not installed is never turned amber.

``collect`` is the plan's ``bphome.health.collect() -> list[Light]``: the lights as the
page shows them, from the same view, without running a check.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Callable

from . import lights, models, ollama
from .collector import Collector, Result, Source
from .ollama import OllamaAnswer, OllamaUrl
from .setupform import OLLAMA_FILE, OLLAMA_SCHEMA
from .store import Store, StoreError

__all__ = ["CHECK_LIMIT_S", "FIX_ADDRESS", "FIX_NOT_ANSWERING", "LIGHT", "Light",
           "SOURCE_CAP_S", "collect", "data_store", "finish", "ollama_result",
           "ollama_source", "stored_address"]

LIGHT = "ollama"
# The check ends by itself within ollama.TOTAL_S. Should it not, the source stops waiting
# here and says amber; the collector's cap for this source comes after that.
CHECK_LIMIT_S = ollama.TOTAL_S + 0.5
SOURCE_CAP_S = ollama.TOTAL_S + 1.0
# ollama.json holds every model name the check accepted (ollama.MAX_MODELS names of up to
# ollama.MAX_MODEL_NAME characters), which is more than the data directory's default limit.
MAX_STORED = 128 * 1024

# Release one has no settings page (plan Revision 9, open call 12, option a): the fix lines
# name the command the README documents, and nothing else.
FIX_ADDRESS = ("Set the address your Ollama answers on with bphome-admin ollama-url; the "
               "README has the full line under \"Changing the Ollama address\"")
FIX_NOT_ANSWERING = ("Ollama must be running at that address: start it on the machine that "
                     "runs it. If its address changed, set the new one with bphome-admin "
                     "ollama-url; the README has the full line")
NOT_SET = f"{LIGHT}: not set yet: no Ollama address is stored"
UNREADABLE = f"{LIGHT}: degraded: the stored Ollama address cannot be read"
NO_RESULT = f"{LIGHT}: degraded: the check of the stored Ollama address could not run"
TOO_LONG = f"{LIGHT}: degraded: Ollama did not answer within {ollama.TOTAL_S:g} seconds"


class Unreadable(Exception):
    """ollama.json is there and does not give an address. Nothing of the file is kept."""


def data_store(store: Store | None) -> Store:
    """The data directory the address is read from: the home app's own unless one is given."""
    return store if store is not None else Store()


def _once(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def stored_address(store: Store) -> OllamaUrl | None:
    """The address in ollama.json, parsed by the form's own rule; None when there is no
    file (or no data directory yet); Unreadable when the data directory's reader refuses the
    file, it is not a bp-ollama/1 document, or its address is not one the form accepts."""
    try:
        data = store.read(OLLAMA_FILE, MAX_STORED)
    except StoreError:
        if not store.root.exists():
            return None
        raise Unreadable from None
    if data is None:
        return None
    try:
        document = json.loads(data.decode("ascii"), object_pairs_hook=_once)
        if type(document) is not dict or document.get("schema") != OLLAMA_SCHEMA:
            raise ValueError("not a bp-ollama/1 document")
        return ollama.parse_url(document.get("url"))
    except (ValueError, RecursionError):  # UrlRefused and UnicodeDecodeError are ValueErrors
        raise Unreadable from None


def needed(count: int) -> str:
    """The models the table names, as the light says them: one model since validation-gate's
    judge became the user's pick (Marc's ruling, 2026-11-20), so "the model", and "the N
    models" for a table of another size."""
    return ("the model this release needs" if count == 1
            else f"the {count} models this release needs")


def _pull_fix(lacking: list[tuple[str, str, str]]) -> str:
    return ("On the machine that runs Ollama, run "
            + " and ".join(command for _component, _model, command in lacking))


def ollama_result(store: Store, check: Callable[[str], OllamaAnswer],
                  required: tuple[tuple[str, str, str], ...]) -> Result:
    """The light, from the stored address and one run of the check. Blocks for as long as
    the check does (about 5 s at most): call it off the event loop."""
    try:
        target = stored_address(store)
    except Unreadable:
        return Result("amber", UNREADABLE, FIX_ADDRESS)
    if target is None:
        return Result("amber", NOT_SET, FIX_ADDRESS)
    answer = check(target.display)
    if not isinstance(answer, OllamaAnswer):
        return Result("amber", NO_RESULT, FIX_NOT_ANSWERING)
    if not answer.ok:
        if answer.kind == ollama.NOT_ALLOWED:
            reason = f" Reason: {answer.category}." if answer.category else ""
            return Result("amber", f"{LIGHT}: degraded: {answer.message}{reason}", FIX_ADDRESS)
        return Result("amber", f"{LIGHT}: degraded: {answer.message}", FIX_NOT_ANSWERING)
    lacking = models.missing(answer.models, required)
    if lacking:
        return Result(
            "amber",
            f"{LIGHT}: degraded: Ollama at {target.display} answers, but lacks "
            + (needed(1) if len(required) == 1 else f"{len(lacking)} of {needed(len(required))}")
            + ": " + ", ".join(model for _component, model, _command in lacking),
            _pull_fix(lacking))
    return Result("green", f"{LIGHT}: ok: Ollama at {target.display} answers and has "
                           f"{needed(len(required))}")


def ollama_source(store: Store | None = None,
                  check: Callable[[str], OllamaAnswer] = ollama.check,
                  required: tuple[tuple[str, str, str], ...] | None = None) -> Source:
    """The Ollama light's source. ``store`` is the data directory (the home app's own by
    default), ``check`` the address check (the setup form's; tests pass one that needs no
    network) and ``required`` the model table (models.REQUIRED_MODELS, read at each run)."""
    data = data_store(store)

    async def probe() -> dict[str, Result]:
        table = required if required is not None else models.REQUIRED_MODELS
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(ollama_result, data, check, table), CHECK_LIMIT_S)
        except TimeoutError:
            result = Result("amber", TOO_LONG, FIX_NOT_ANSWERING)
        except Exception:  # noqa: BLE001 - never red, and never the exception's text
            result = Result("amber", NO_RESULT, FIX_NOT_ANSWERING)
        return {LIGHT: result}

    return Source(LIGHT, (LIGHT,), probe, cap=SOURCE_CAP_S)


# --- the lights as the page shows them ---------------------------------------------------


def finish(view: list[dict], needs: dict[str, tuple[str, ...]] | None = None) -> list[dict]:
    """The last step of app.view, in place. Each light gets ``counted`` (it is one of the
    stack's own and its tool is installed, so /healthz counts it) and ``healthy`` (green by
    its own check). Then a light that is green and needs a light that is amber becomes
    amber: its reason says which light it needs, and its fix line is that light's. Only
    amber is followed: a needed light that is still "checking", or stale, says nothing
    about what it checks, and one that is not installed (lights.ABSENT) is no fault."""
    needs = lights.NEEDS if needs is None else needs
    own = {light["name"]: dict(light) for light in view}
    for light in view:
        spec = lights.BY_NAME.get(light["name"])
        light["counted"] = (spec is None or spec.stack) and light["state"] != lights.ABSENT
        light["healthy"] = light["state"] == "green"
        if not light["healthy"]:
            continue
        for name in needs.get(light["name"], ()):
            needed = own.get(name)
            if needed is not None and needed["state"] == "amber":
                light.update(
                    state="amber", word=lights.WORDS["amber"], fix=needed["fix"],
                    reason=f"{light['name']}: degraded: it needs {needed['label']}, and the "
                           f"{needed['label']} light is not healthy")
                break
    return view


@dataclass(frozen=True)
class Light:
    """One light as the page shows it: ``state`` is green, amber or red, absent for a
    tool that is not installed, or, for a light with no fresh result, checking or stale.
    ``fix`` is the one line to act on, when there is one."""
    name: str
    state: str
    reason: str
    fix: str | None = None


def collect(collector: Collector, now: float | None = None) -> list[Light]:
    """Every light, in page order, from the collector's cache at ``now`` (the clock's time
    when it is not given). It runs no check: the collector does, on its schedule."""
    # The page's own view, so that the two cannot differ. Imported here: app imports this
    # module for finish().
    from .app import view
    at = time.time() if now is None else now
    return [Light(light["name"], light["state"], light["reason"], light["fix"])
            for light in view(collector, at)]
