"""The AgentXDR light and its panel (C5.3).

AgentXDR (BulletproofSoftwareAI/bulletproof-agentxdr) is a standalone tool: the installer's
picker installs it as its own compose project, from the compose.yaml its release's install.sh
writes into {dir}/run. While the dashboard is installed too, the picker writes
agentxdr/agentxdr.bps.yaml there as compose.override.yaml, which joins AgentXDR to this stack's
`xdr` network as `agentxdr`: an internal network that holds this app alone (never the terminal,
which is on `agent`). Its API answers this app there at agentxdr:8701 (HOST, PORT and PATH:
constants, no setting). One request goes out, with no credential:

  GET /health   the health/v1 document, open to anyone (src/agentxdr/server.py, `def health`,
                AgentXDR 0.4.4): {"contract": "health/v1", "name": "agentxdr", "version",
                "status": "ok" | "degraded" | "down", "checks": [{"name", "status": "ok" |
                "degraded" | "down" | "off", "detail"}], "ok", "mode"}; HTTP 200 while ok or
                degraded, 503 when down.

The alerts (/v1/alerts) need a reader token and have a source of their own
(agentxdr_alerts.py): this panel shows health only. The request goes through probes.http_get, one plain socket to the constant
address: no proxy setting (HTTP_PROXY and the rest) is ever read. It is cut off after CALL_S
seconds. The collector asks every 10 s like any source and the page renders from its cache;
nothing is written to disk.

The source fills one light, LIGHT, and the cache the panel shows:
  - "Not installed" (lights.ABSENT, grey) when BP_TOOLS_NOT_INSTALLED names agentxdr
    (probes.not_installed: the installer writes it into tools.env while AgentXDR is not
    installed, and compose.yaml makes it name agentxdr in a stack started without the
    installer, which never has AgentXDR beside it), and when BP_TOOLS_JOINED, the tools the
    installer joined to the stack (tools.env; empty unless set), does not name it: a list of
    tools left out kept from before, which never named agentxdr, leaves it grey. Nothing is
    asked; the panel shows the one line that adds it (lights.add_line);
  - green when the document says ok;
  - amber when it says degraded: the reason names the degraded checks;
  - red when it says down (the reason names the checks that are down), and for a status but
    200 with no such document, no answer, an answer of the wrong shape or of a contract other
    than health/v1, or one that holds a credential; the reason names the request and the status
    or the kind of error, never a trace or the answer's text.
The light is outside the stack (stack=False, as Code Hardener's): AgentXDR is its own product,
so /healthz does not count it, installed or not.

Only the version, the overall status, the mode and each check's name, status and detail are
kept. Every string is untrusted text: checked, redacted of every current credential value, cut
to a bound and escaped (project.text, Jinja2's autoescape). An answer that holds one of this
app's own credentials is dropped whole (memory.holds_credential).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass
from typing import Mapping

from .collector import ProbeError, Result, Source, describe
from .lights import ABSENT, BY_NAME, absent_view
from .memory import holds_credential
from .project import text as clean_text

LIGHT = "agentxdr"
TOOL = "agentxdr"
HOST = "agentxdr"
PORT = 8701
PATH = "/health"
CONTRACT = "health/v1"
JOINED_VARIABLE = "BP_TOOLS_JOINED"
CALL_S = 3.0  # the request's limit
ASK_S = 3.5   # the whole round's, inside the collector's 4 s cap
STALE_AFTER_S = 30
MAX_CHECKS = 12
MAX_WORD = 40     # a check's name, the version, the mode
MAX_DETAIL = 160  # a check's detail
STATUSES = ("ok", "degraded", "down")
CHECK_STATUSES = (*STATUSES, "off")
# The light (and the panel's dot) for each status; "off" is a check that is not configured.
DOTS = {"ok": "green", "degraded": "amber", "down": "red", "off": "none"}
DOWN_FIX = ("AgentXDR runs as its own stack beside BPS.ai. Check that its container is running "
            "(docker ps lists it; docker compose logs, in the folder the installer put it in, "
            "says why it stopped); this page checks again every few seconds")
DEGRADED_FIX = ("AgentXDR runs, and an optional part of it does not answer: the panel names "
                "it. Its console (http://127.0.0.1:8701/console) and docker compose logs, in "
                "AgentXDR's folder, say why")
STALE_FIX = ("This view has not been refreshed. Run docker compose logs bphome, then docker "
             "compose restart bphome")


@dataclass
class AgentXDRCache:
    """The last health document AgentXDR answered, checked, and when."""
    view: dict | None = None
    fetched_at: float | None = None


class Shape(Exception):
    """An answer that is not the health/v1 document."""


def word(value, secrets: list[str], limit: int = MAX_WORD) -> str:
    """One string of the document: cleaned, redacted, at most ``limit`` characters."""
    if not isinstance(value, str):
        raise Shape
    cleaned = clean_text(value, secrets)
    return cleaned if len(cleaned) <= limit else cleaned[:limit - 1] + "…"


def normalize(doc, secrets: list[str]) -> dict:
    """The parts of the document this app shows, each checked; Shape for anything else.
    A document of another contract is ProbeError, with the contract it names."""
    if not isinstance(doc, dict):
        raise Shape
    contract = doc.get("contract")
    if contract != CONTRACT:
        if isinstance(contract, str):
            raise ProbeError(f"GET {PATH} answered the contract {word(contract, secrets)}, not "
                             f"{CONTRACT}")
        raise Shape
    if doc.get("name") != "agentxdr" or doc.get("status") not in STATUSES:
        raise Shape
    checks_in = doc.get("checks")
    if not isinstance(checks_in, list):
        raise Shape
    # Every check's shape is checked, but only the ones kept are cleaned and redacted: a long
    # list costs this (synchronous) round no more than MAX_CHECKS of them.
    for item in checks_in:
        if (not isinstance(item, dict) or item.get("status") not in CHECK_STATUSES
                or not isinstance(item.get("name"), str)
                or not isinstance(item.get("detail"), str)):
            raise Shape
    checks = [{"name": word(item["name"], secrets),
               "status": item["status"],
               "word": DOTS[item["status"]],
               "detail": word(item["detail"], secrets, MAX_DETAIL)}
              for item in checks_in[:MAX_CHECKS]]
    return {"version": word(doc.get("version"), secrets),
            "status": doc["status"],
            "mode": word(doc.get("mode"), secrets),
            "checks": checks}


def joined(environ: Mapping[str, str]) -> frozenset[str]:
    """The tool ids BP_TOOLS_JOINED names, read as probes.not_installed reads its list: the
    tools beside the stack that the installer joined to it. Unset or empty, none."""
    entries = (environ.get(JOINED_VARIABLE) or "").replace(",", " ").lower().split()
    return frozenset(entries)


def named(view: dict, status: str) -> str:
    return ", ".join(c["name"] for c in view["checks"] if c["status"] == status)


def kept(view: dict) -> Result:
    """The light for a document that is kept (ok or degraded). The panel's heading, line and
    fix come from here too, so they always describe the same document as its checks."""
    if view["status"] == "degraded":
        which = named(view, "degraded")
        return Result("amber", f"{LIGHT}: degraded" + (f": {which}" if which else ""),
                      DEGRADED_FIX, view["version"])
    n = len(view["checks"])
    return Result("green", f"{LIGHT}: ok: AgentXDR {view['version']} answers; mode "
                           f"{view['mode']}; {n} check{'' if n == 1 else 's'}",
                  version=view["version"])


# --- the source --------------------------------------------------------------------------


def agentxdr_source(store, cache: AgentXDRCache, clock=time.time, host: str = HOST,
                    port: int = PORT, environ: Mapping[str, str] | None = None) -> Source:
    """The light, LIGHT, and the panel's cache: GET /health. ``environ`` is the home app's
    environment unless one is given; when its BP_TOOLS_NOT_INSTALLED names agentxdr, or its
    BP_TOOLS_JOINED does not, the light is "Not installed" every round and nothing is asked."""
    from . import probes
    env = os.environ if environ is None else environ

    if TOOL in probes.not_installed(env):
        # It decides presence (collector.ABSENT): the install says AgentXDR is not there.
        return probes.absent_source(LIGHT, probes.not_installed_reason(LIGHT, TOOL))
    if TOOL not in joined(env):
        # Nor is it there for this stack until the installer says it joined AgentXDR to it.
        return probes.absent_source(LIGHT, f"{LIGHT}: not installed: {JOINED_VARIABLE} does "
                                           f"not name {TOOL}")

    def down(line: str) -> Result:
        return Result("red", f"{LIGHT}: {line}", DOWN_FIX)

    async def ask() -> Result:
        try:
            status, body = await asyncio.wait_for(probes.http_get(host, port, PATH), CALL_S)
        except TimeoutError:
            return down(f"GET {PATH} had no answer within {CALL_S:g} s")
        except ProbeError as exc:
            return down(str(exc))
        except OSError as exc:
            return down(f"not reachable: {describe(exc)}")
        if status not in (200, 503):
            return down(f"GET {PATH} answered HTTP {status}")
        secrets = store.values()
        if holds_credential(body, secrets):
            return down(f"the answer to GET {PATH} held a credential; it was dropped")
        try:
            view = normalize(json.loads(body), secrets)
        except ProbeError as exc:
            return down(str(exc))
        except (ValueError, Shape, TypeError, AttributeError, KeyError, RecursionError):
            if status == 503:
                return down(f"GET {PATH} answered HTTP {status}")
            return down(f"GET {PATH} did not answer the {CONTRACT} document")
        if view["status"] == "down":
            # Not kept: the panel shows a light that is down as down, with the time of the
            # last document that was not.
            which = named(view, "down")
            return down(f"down: {which}" if which else "down")
        if status != 200:
            return down(f"GET {PATH} answered HTTP {status}")
        cache.view, cache.fetched_at = view, clock()
        return kept(view)

    async def probe() -> dict[str, Result]:
        try:
            result = await asyncio.wait_for(ask(), ASK_S)
        except TimeoutError:
            result = down(f"no answer within {ASK_S:g} s")
        except Exception as exc:  # noqa: BLE001 - this light's red, never a trace
            result = down(f"the health document could not be read: {exc.__class__.__name__}")
        return {LIGHT: result}

    # Installed: it never says ABSENT, but it is the source that decides presence for this
    # light, so the "Not installed" answer above and this one are the same kind of source.
    return Source(LIGHT, (LIGHT,), probe, decides_presence=True)


# --- the panel ---------------------------------------------------------------------------


def panel_view(entry, cache: AgentXDRCache, now: float, when) -> dict:
    """What the panel shows now. ``entry`` is the light's cache entry."""
    if entry is None:
        return {"state": "checking", "word": "Checking", "dot": "checking"}
    if now - entry.checked_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale", "dot": "stale",
                "line": f"No answer from the check of AgentXDR for "
                        f"{int(now - entry.checked_at)} s.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    if entry.state == ABSENT:
        return absent_view(BY_NAME[LIGHT].tool)
    if entry.state == "red":
        return {"state": "down", "word": "Down", "dot": "red", "line": entry.reason,
                "last_good": when(cache.fetched_at), "fix": entry.fix or DOWN_FIX}
    if cache.view is None or cache.fetched_at is None:
        return {"state": "checking", "word": "Checking", "dot": "checking"}
    if now - cache.fetched_at > STALE_AFTER_S:
        return {"state": "stale", "word": "Stale", "dot": "stale",
                "line": f"The last health document from AgentXDR is "
                        f"{int(now - cache.fetched_at)} s old.",
                "last_good": when(cache.fetched_at), "fix": STALE_FIX}
    # The probe keeps a new document before the collector publishes the round's entry (after
    # every other source has answered), so the live panel reads all of it from the document.
    seen = kept(cache.view)
    amber = seen.state == "amber"
    return {"state": "live", "word": "Degraded" if amber else "Healthy",
            "dot": "amber" if amber else "green", "checked": when(cache.fetched_at),
            "line": seen.reason, "fix": seen.fix if amber else None, **cache.view}
