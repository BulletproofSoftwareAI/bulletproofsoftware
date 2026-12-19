"""Task 3.5, offline: the Ollama light, the lights that depend on it, and health.collect.

The Ollama light is a source like the others (home/bphome/health.py): each collector round
it reads the address setup stored in ollama.json and runs the setup form's own check
(ollama.check) on it. It is green, or amber with one fix line; it is never red, and a
failing check never leaves the collector as an exception. A light whose service needs the
Ollama (lights.NEEDS) turns amber with the same fix line while the Ollama light is amber
and its own check is green. /healthz, the stack's own answer, counts neither.
tests/container/test_lights.py runs the same against the stack and the stub Ollama.
"""

from __future__ import annotations

import asyncio
import functools
import html as htmllib
import inspect
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bphome import (STACK_LIGHTS, Fake, home, lights_of, run_round,  # noqa: E402,F401
                         secrets_dir)

from bphome import app as home_app  # noqa: E402
from bphome import collector as collector_module  # noqa: E402
from bphome import health, models, ollama, probes, setupform  # noqa: E402
from bphome import lights as lights_module  # noqa: E402
from bphome.collector import Collector, Result, Source  # noqa: E402
from bphome.ollama import OllamaAnswer  # noqa: E402
from bphome.project import ProjectCache  # noqa: E402
from bphome.secrets import SecretStore  # noqa: E402
from bphome.store import Store  # noqa: E402

URL = "http://ollama.example:11434"
REQUIRED = [model for _component, model, _source in models.REQUIRED_MODELS]
NOT_SET = "ollama: not set yet: no Ollama address is stored"
UNREADABLE = "ollama: degraded: the stored Ollama address cannot be read"
NO_ANSWER = f"Ollama did not answer at {URL} within 5 seconds."
ADMIN_COMMAND = "bphome-admin ollama-url"


def answering(*names: str, url: str = URL) -> OllamaAnswer:
    return OllamaAnswer(True, ollama.OK, url, models=tuple(names), status=200)


def failing(kind: str, message: str, category: str | None = None,
            status: int | None = None) -> OllamaAnswer:
    return OllamaAnswer(False, kind, URL, category=category, status=status, message=message)


class Check:
    """The address check with a set answer (an OllamaAnswer, or an exception to raise); it
    keeps what it was asked."""

    def __init__(self, answer):
        self.answer = answer
        self.asked: list[str] = []

    def __call__(self, url: str) -> OllamaAnswer:
        self.asked.append(url)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.fixture
def data(tmp_path) -> Store:
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    return Store(root)


def stored(data: Store, url: str = URL, names: tuple[str, ...] = ()) -> None:
    """ollama.json as setup and the admin command write it."""
    setupform.write_ollama(data, answering(*names, url=url), 1_800_000_000.0)


def light(data: Store, check, tmp_path, **kwargs) -> collector_module.Entry:
    """The Ollama light after one collector round with this check."""
    (tmp_path / "none").mkdir(exist_ok=True)
    collector = Collector([health.ollama_source(data, check, **kwargs)],
                          SecretStore(tmp_path / "none"))
    asyncio.run(collector.run_round())
    assert set(collector.entries) == {"ollama"}
    return collector.entries["ollama"]


# --- the light's states ------------------------------------------------------------------


def test_ollama_light_is_green_when_it_answers_with_every_required_model(data, tmp_path):
    stored(data)
    check = Check(answering("another-model:1b", *REQUIRED))
    entry = light(data, check, tmp_path)
    assert (entry.state, entry.fix) == ("green", None)
    assert entry.reason == f"ollama: ok: Ollama at {URL} answers and has the model this release needs"
    # A table of another size says its count.
    two = (("a", "x:1", "s"), ("b", "y:1", "s"))
    entry = light(data, Check(answering("x:1", "y:1")), tmp_path, required=two)
    assert entry.reason == f"ollama: ok: Ollama at {URL} answers and has the 2 models this release needs"
    # The stored address, as it was stored, and nothing else, is what is asked.
    assert check.asked == [URL]


def test_ollama_light_is_amber_with_the_pull_line_for_a_missing_model(data, tmp_path):
    stored(data)
    # memory's model is the one requirement since the judge became the user's pick (Marc's
    # ruling, 2026-11-20); a table of two still names both lacking ones, in order.
    assert len(REQUIRED) == 1
    for lacking in (REQUIRED,):
        found = [name for name in REQUIRED if name not in lacking]
        entry = light(data, Check(answering("another-model:1b", *found)), tmp_path)
        assert entry.state == "amber", lacking
        assert entry.reason == (
            f"ollama: degraded: Ollama at {URL} answers, but lacks the model this release "
            f"needs: {', '.join(lacking)}")
        assert entry.fix == ("On the machine that runs Ollama, run "
                             + " and ".join(f"ollama pull {model}" for model in lacking))
        for model in found:
            assert f"ollama pull {model}" not in entry.fix
    # A required name without a tag is satisfied by its :latest (models.missing's rule).
    untagged = [name for name in REQUIRED if ":" not in name]
    assert untagged, "the table has no name without a tag: this half of the test is empty"
    names = [f"{name}:latest" if name in untagged else name for name in REQUIRED]
    assert light(data, Check(answering(*names)), tmp_path).state == "green"
    # A table of two, one lacking: the count of each, and only the lacking one's pull line.
    two = (("a", "x:1", "s"), ("b", "y:1", "s"))
    entry = light(data, Check(answering("x:1")), tmp_path, required=two)
    assert entry.reason == (f"ollama: degraded: Ollama at {URL} answers, but lacks 1 of the 2 "
                            "models this release needs: y:1")
    assert entry.fix == "On the machine that runs Ollama, run ollama pull y:1"


@pytest.mark.parametrize("answer", [
    failing(ollama.NO_ANSWER, NO_ANSWER, "timeout"),
    failing(ollama.NO_ANSWER, NO_ANSWER, "name-not-found"),
    failing(ollama.REFUSED, f"{URL} refused the connection."),
    failing(ollama.STATUS, f"{URL} answered HTTP 404, not Ollama's model list.", "status", 404),
    failing(ollama.REDIRECT,
            f"{URL} answered a redirect; enter the address Ollama itself answers on.",
            "redirect", 302),
])
def test_ollama_light_is_amber_when_it_does_not_answer(data, tmp_path, answer):
    stored(data)
    entry = light(data, Check(answer), tmp_path)
    assert entry.state == "amber"
    # The check's own fixed sentence, whole, and nothing after it.
    assert entry.reason == f"ollama: degraded: {answer.message}"
    assert ADMIN_COMMAND in entry.fix and "must be running" in entry.fix
    assert "ollama pull" not in entry.fix


def test_ollama_light_is_amber_not_set_yet_without_a_stored_address(data, tmp_path):
    check = Check(answering(*REQUIRED))
    entry = light(data, check, tmp_path)
    assert (entry.state, entry.reason) == ("amber", NOT_SET)
    assert ADMIN_COMMAND in entry.fix and "settings" not in entry.fix.lower()
    assert check.asked == []
    # No data directory at all (the volume is not there yet): the same amber, not an error.
    entry = light(Store(tmp_path / "absent"), check, tmp_path)
    assert entry.state == "amber" and entry.reason in (NOT_SET, UNREADABLE)
    assert check.asked == []


@pytest.mark.parametrize("content", [
    b"", b"{}", b"not json\n", b"[]", b'"http://ollama.example:11434"', b"\xff\xfe",
    b'{"schema":"bp-ollama/2","url":"http://ollama.example:11434","checked":"x","models":[]}',
    b'{"schema":"bp-ollama/1","checked":"2026-11-17T12:00:00Z","models":[]}',
    b'{"schema":"bp-ollama/1","url":11434,"checked":"x","models":[]}',
    b'{"schema":"bp-ollama/1","url":null,"checked":"x","models":[]}',
    # An address the setup form would not have stored: it is not asked, and not repeated.
    b'{"schema":"bp-ollama/1","url":"http://user:EXAMPLE@ollama.example:11434","models":[]}',
    b'{"schema":"bp-ollama/1","url":"file:///etc/hostname","models":[]}',
    b'{"schema":"bp-ollama/1","url":"http://ollama.example:11434/?x=1","models":[]}',
    b'{"schema":"bp-ollama/1","url":"http://ollama.example:11434","url":"http://b.example"}',
])
def test_ollama_light_is_amber_when_the_stored_address_cannot_be_read(data, tmp_path, content):
    data.write(setupform.OLLAMA_FILE, content)
    check = Check(answering(*REQUIRED))
    entry = light(data, check, tmp_path)
    assert (entry.state, entry.reason) == ("amber", UNREADABLE)
    assert ADMIN_COMMAND in entry.fix
    assert check.asked == []
    assert "EXAMPLE" not in entry.reason + entry.fix


def test_ollama_light_refuses_a_stored_file_the_reader_refuses(data, tmp_path):
    """The data directory's reader (store.py): a link, or a file others may read, is not
    read at all."""
    stored(data)
    check = Check(answering(*REQUIRED))
    path = data.root / setupform.OLLAMA_FILE
    path.chmod(0o644)
    assert light(data, check, tmp_path).reason == UNREADABLE
    path.unlink()
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_bytes(setupform.ollama_document(answering(), 1_800_000_000.0))
    elsewhere.chmod(0o600)
    path.symlink_to(elsewhere)
    assert light(data, check, tmp_path).reason == UNREADABLE
    assert check.asked == []


def test_ollama_light_reads_the_largest_document_setup_can_write(data, tmp_path):
    """ollama.json holds every model name the check accepted: up to 500 names of 200
    characters, far more than the data directory's default read limit."""
    names = tuple(f"{i:03d}-" + "m" * (ollama.MAX_MODEL_NAME - 4) for i in range(ollama.MAX_MODELS))
    stored(data, names=names)
    assert (data.root / setupform.OLLAMA_FILE).stat().st_size > 8192
    assert light(data, Check(answering(*REQUIRED)), tmp_path).state == "green"


# --- the setup check, with its defences ------------------------------------------------------


class NoNetwork:
    """A resolver and a connect that record every call and reach nothing."""

    def __init__(self):
        self.lookups: list[str] = []
        self.connections: list[tuple[str, int]] = []

    def resolve(self, host: str) -> list[str]:
        self.lookups.append(host)
        return ["192.0.2.10"]

    def connect(self, address: str, port: int, timeout: float):
        self.connections.append((address, port))
        raise ConnectionRefusedError


def test_the_light_runs_the_setup_check_itself():
    """No second client: the default check of the source is ollama.check, and health.py
    opens no connection of its own."""
    assert inspect.signature(health.ollama_source).parameters["check"].default is ollama.check
    source = Path(health.__file__).read_text()
    for name in ("socket", "http.client", "urllib", "ssl", "requests", "httpx"):
        assert f"import {name}" not in source and f"from {name}" not in source, name


def test_security_md_names_the_light_s_request_and_its_interval():
    """Review finding 3: SECURITY.md asks the owner to accept the home app's outbound
    request, so it says when the request goes out. Since this task that is also every
    collector round, for the stored address: the entry names the light, the interval and
    the constant it is read from, and the two older sentences that said "only at setup or
    through bphome-admin" are gone."""
    text = (Path(__file__).resolve().parents[2] / "SECURITY.md").read_text()
    start = text.index("**The home app makes one kind of outbound request")
    end = text.find("\n**", start + 1)
    entry = text[start:end if end != -1 else len(text)]
    assert collector_module.INTERVAL_S == 10.0
    assert Collector([], None).interval == collector_module.INTERVAL_S
    assert f"every {collector_module.INTERVAL_S:g} seconds" in entry, entry
    assert "`INTERVAL_S`" in entry and "`home/bphome/collector.py`" in entry, entry
    assert "`home/bphome/health.py`" in entry and "`ollama_source`" in entry, entry
    assert "at setup and when `bphome-admin ollama-url` runs. The check" not in text
    assert "it runs only before setup or through `bphome-admin`" not in text


@pytest.mark.parametrize("url,category", [
    ("http://127.0.0.1:11434", "loopback"), ("http://[::1]:11434", "loopback"),
    ("http://169.254.169.254", "link-local"), ("http://0.0.0.0:11434", "unspecified"),
    ("http://qdrant:6333", "stack"), ("http://bphome:8001", "stack"),
    ("http://front:8080", "stack"),
])
def test_a_stored_loopback_or_stack_address_is_refused_not_fetched(data, tmp_path, url,
                                                                    category):
    """ollama.json is a file: whatever address it holds meets the same rules as one typed
    into the form, and a refused one is never connected to."""
    data.write(setupform.OLLAMA_FILE, setupform.ollama_document(answering(url=url), 0.0))
    net = NoNetwork()
    check = functools.partial(ollama.check, resolver=net.resolve, connect=net.connect)
    entry = light(data, check, tmp_path)
    assert entry.state == "amber"
    assert entry.reason == (f"ollama: degraded: {url} is not an address setup may use. "
                            f"Reason: {category}.")
    assert ADMIN_COMMAND in entry.fix
    assert net.connections == []


def test_a_stored_name_that_resolves_into_the_stack_is_refused_not_fetched(data, tmp_path):
    stored(data)
    net = NoNetwork()

    def resolve(host: str) -> list[str]:
        net.lookups.append(host)
        return ["172.30.0.7"] if host in ("ollama.example", "qdrant") else ["172.30.0.99"]

    check = functools.partial(ollama.check, resolver=resolve, connect=net.connect)
    entry = light(data, check, tmp_path)
    assert entry.state == "amber" and entry.reason.endswith("Reason: stack.")
    assert net.connections == []


def test_an_allowed_stored_address_is_connected_to_by_its_checked_address(data, tmp_path):
    stored(data)
    net = NoNetwork()

    def resolve(host: str) -> list[str]:
        return ["192.0.2.10"] if host == "ollama.example" else ["172.30.0.99"]

    check = functools.partial(ollama.check, resolver=resolve, connect=net.connect)
    entry = light(data, check, tmp_path)
    assert net.connections == [("192.0.2.10", 11434)]
    assert (entry.state, entry.reason) == ("amber",
                                           f"ollama: degraded: {URL} refused the connection.")


# --- never red, never out of the collector -----------------------------------------------


def test_a_failing_ollama_source_never_raises_out_of_the_collector(data, tmp_path, capsys):
    stored(data)
    marker = "EXAMPLE-exception-text-with-a-body-byte"
    for failure in (RuntimeError(marker), OSError(5, marker), ValueError(marker),
                    KeyError(marker), MemoryError(marker)):
        (tmp_path / "none").mkdir(exist_ok=True)
        other = Fake(("valkey",))
        collector = Collector([health.ollama_source(data, Check(failure)),
                               Source("valkey", ("valkey",), other)],
                              SecretStore(tmp_path / "none"))
        asyncio.run(collector.run_round())  # does not raise
        entry = collector.entries["ollama"]
        assert entry.state == "amber", failure
        assert entry.reason == ("ollama: degraded: the check of the stored Ollama address "
                                "could not run")
        assert marker not in entry.reason + (entry.fix or "")
        assert collector.entries["valkey"].state == "green"
    assert marker not in "".join(capsys.readouterr())
    # A check that answers something that is not an answer at all.
    for junk in (None, "ok", {"ok": True}, 7):
        entry = light(data, Check(junk), tmp_path)
        assert entry.state == "amber", junk


def test_a_check_that_hangs_is_amber_within_its_limit_and_the_other_lights_are_filled(
        data, tmp_path, monkeypatch):
    """The check has its own 5 s limit; should it ever pass it, the source gives up a little
    later and says amber, before the collector's cap for this source would say red."""
    assert ollama.TOTAL_S == 5.0
    assert ollama.TOTAL_S < health.CHECK_LIMIT_S < health.SOURCE_CAP_S <= ollama.TOTAL_S + 2
    assert health.ollama_source(data).cap == health.SOURCE_CAP_S
    stored(data)
    monkeypatch.setattr(health, "CHECK_LIMIT_S", 0.2)
    release = threading.Event()

    def hangs(url: str) -> OllamaAnswer:
        release.wait(10)
        return answering(*REQUIRED)

    (tmp_path / "none").mkdir()
    collector = Collector([health.ollama_source(data, hangs),
                           Source("valkey", ("valkey",), Fake(("valkey",)))],
                          SecretStore(tmp_path / "none"))
    took = []

    async def one_round() -> None:
        began = time.monotonic()
        try:
            await collector.run_round()
            took.append(time.monotonic() - began)
        finally:
            release.set()  # the thread ends, so the loop can close

    asyncio.run(one_round())
    assert took and took[0] < 3, took
    entry = collector.entries["ollama"]
    assert (entry.state, entry.reason) == (
        "amber", "ollama: degraded: Ollama did not answer within 5 seconds")
    assert ADMIN_COMMAND in entry.fix
    assert collector.entries["valkey"].state == "green"


def test_a_source_may_have_a_cap_of_its_own(tmp_path):
    """The collector's 4 s cap is every source's but one: the Ollama check is allowed its
    5 s, so its source carries a longer cap. A source without one keeps the collector's."""
    (tmp_path / "none").mkdir()

    async def slow() -> dict[str, Result]:
        await asyncio.sleep(0.3)
        return {"a": Result("green", "a: ok")}

    async def slow_b() -> dict[str, Result]:
        await asyncio.sleep(0.3)
        return {"b": Result("green", "b: ok")}

    collector = Collector([Source("a", ("a",), slow, cap=2.0), Source("b", ("b",), slow_b)],
                          SecretStore(tmp_path / "none"), cap=0.05)
    asyncio.run(collector.run_round())
    assert collector.entries["a"].state == "green"
    assert (collector.entries["b"].state, collector.entries["b"].reason) == (
        "red", "b: no answer within 0.05 s")
    assert Source("b", ("b",), slow_b).cap is None
    assert collector_module.CAP_S == 4.0


def test_default_sources_fill_the_ollama_light_from_the_data_directory(secrets_dir, tmp_path,
                                                                       monkeypatch):
    seen = []

    def spy(store=None, check=ollama.check, required=None):
        seen.append((store, check, required))
        return real(store, check, required)

    real = health.ollama_source
    monkeypatch.setattr(health, "ollama_source", spy)
    sources = probes.default_sources(SecretStore(secrets_dir), ProjectCache())
    assert seen == [(None, ollama.check, None)]
    [source] = [s for s in sources if s.key == "ollama"]
    assert source.lights == ("ollama",) and "ollama" in probes.OWN_PROBES
    # Without a store it reads the home app's own data directory.
    assert health.data_store(None).root == Path("/data/bphome")


# --- on the page -------------------------------------------------------------------------


def amber_ollama() -> dict[str, Result]:
    return {"ollama": Result("amber", f"ollama: degraded: {NO_ANSWER}", health.FIX_NOT_ANSWERING)}


def test_the_page_shows_the_fix_line_under_an_amber_ollama_light(home):
    client, collector, _, fakes = home
    spec = lights_module.BY_NAME["ollama"]
    assert (spec.label, spec.source, spec.stack) == ("Ollama", "ollama", False)
    run_round(collector)
    for path in ("/", "/system"):
        shown = lights_of(client.get(path).text)["ollama"]
        assert (shown["state"], shown["word"]) == ("green", "Healthy"), path
        assert "Fix: " not in shown["body"]
    fakes["ollama"].answer = amber_ollama()
    run_round(collector)
    for path in ("/", "/system"):
        page = client.get(path).text
        shown = lights_of(page)["ollama"]
        assert (shown["state"], shown["word"]) == ("amber", "Degraded"), path
        assert htmllib.unescape(shown["reason"]) == f"ollama: degraded: {NO_ANSWER}"
        assert (f'<span class="fix">Fix: {health.FIX_NOT_ANSWERING}</span>'
                in htmllib.unescape(shown["body"])), path
        # memory needs a model from the Ollama (lights.NEEDS), and since the merge of
        # Milestone 2 it is a light of the stack: it follows the Ollama light, with its fix
        # line. Every other light is as it was.
        memory = lights_of(page)["memory"]
        assert (memory["state"], memory["word"]) == ("amber", "Degraded"), path
        assert (f'<span class="fix">Fix: {health.FIX_NOT_ANSWERING}</span>'
                in htmllib.unescape(memory["body"])), path
        # The bar counts the stack's lights (app.page): the Ollama is outside it, and memory,
        # which follows it, is the one stack light not green; the dot is amber for it.
        stack = [spec.name for spec in lights_module.LIGHTS if spec.stack]
        assert f"{len(stack) - 1} of {len(stack)} healthy" in page
        assert '<span class="dot" data-state="amber"' in page
        assert {n: v["word"] for n, v in lights_of(page).items()
                if n not in ("ollama", "memory", "codehardener", "agentxdr")} == {
            name: "Healthy" for name in STACK_LIGHTS if name != "memory"}


def test_healthz_is_the_stack_s_answer_and_does_not_count_the_ollama_light(home):
    """An Ollama outage degrades; it does not take the stack down. /healthz stays 200, with
    the same line, whatever the Ollama light says."""
    client, collector, _, fakes = home
    ok = (200, f"healthz: ok: {len(STACK_LIGHTS)} of {len(STACK_LIGHTS)} services healthy\n")
    for answer in (amber_ollama(), {"ollama": Result("amber", NOT_SET, health.FIX_ADDRESS)},
                   RuntimeError("boom"), {}):
        fakes["ollama"].answer = answer
        run_round(collector)
        r = client.get("/healthz")
        assert (r.status_code, r.text) == ok, answer
    # A stack light that is down still fails it, and is the only name on the line.
    fakes["valkey"].answer = {"valkey": Result("red", "valkey: PING did not answer PONG")}
    run_round(collector)
    r = client.get("/healthz")
    assert (r.status_code, r.text) == (
        503, f"healthz: {len(STACK_LIGHTS) - 1} of {len(STACK_LIGHTS)} services healthy; "
             f"not healthy: valkey\n")


# --- the lights that need the Ollama -----------------------------------------------------


def test_the_dependency_table_names_the_components_that_need_a_model():
    """lights.NEEDS is data: light -> the lights it needs. Its rows are the components of
    models.REQUIRED_MODELS, each needing the Ollama light, so a component that gains a
    required model gains its row."""
    components = {component for component, _model, _source in models.REQUIRED_MODELS}
    assert set(lights_module.NEEDS) == components == {"memory"}
    assert all(needs == ("ollama",) for needs in lights_module.NEEDS.values())
    assert "ollama" in lights_module.BY_NAME and "ollama" not in lights_module.NEEDS
    # health.py has no branch per service: it names none of them.
    source = Path(health.__file__).read_text()
    for name in (*components, *STACK_LIGHTS):
        assert f'"{name}"' not in source, name


def test_dependent_lights_turn_amber_with_the_ollama_fix_line(home, monkeypatch):
    """Neither memory nor validation-gate is in the stack on this branch, so two lights that
    are stand in for them in the table. Green on its own check and the Ollama amber: amber,
    with the Ollama light's fix line. Down on its own check: still red, with its own reason
    and fix."""
    client, collector, _, fakes = home
    monkeypatch.setattr(lights_module, "NEEDS", {"valkey": ("ollama",),
                                                 "event-router": ("ollama",),
                                                 "memory": ("ollama",)})
    run_round(collector)
    assert {v["word"] for v in lights_of(client.get("/").text).values()} == {"Healthy"}
    fakes["ollama"].answer = amber_ollama()
    down = "event-router: not running: exited with code 1"
    fakes["event-router"].answer = {"event-router": Result("red", down)}
    run_round(collector)
    for path in ("/", "/system"):
        page = client.get(path).text
        shown = lights_of(page)
        valkey = shown["valkey"]
        assert (valkey["state"], valkey["word"]) == ("amber", "Degraded"), path
        assert htmllib.unescape(valkey["reason"]) == (
            "valkey: degraded: it needs Ollama, and the Ollama light is not healthy")
        assert (f'<span class="fix">Fix: {health.FIX_NOT_ANSWERING}</span>'
                in htmllib.unescape(valkey["body"])), path
        router = shown["event-router"]
        assert (router["state"], router["word"], router["reason"]) == ("red", "Down", down)
        assert (f"Fix: {lights_module.BY_NAME['event-router'].fix}"
                in htmllib.unescape(router["body"]))
        assert health.FIX_NOT_ANSWERING not in htmllib.unescape(router["body"])
        # memory's own row of the table (in the stack since the merge of Milestone 2).
        assert shown["memory"]["word"] == "Degraded", path
        for name in set(STACK_LIGHTS) - {"valkey", "event-router", "memory"}:
            assert shown[name]["word"] == "Healthy", (path, name)
        # The bar counts the stack's lights (app.page): valkey, event-router and memory are
        # not green; the Ollama, outside the stack, is not counted.
        stack = [spec.name for spec in lights_module.LIGHTS if spec.stack]
        assert f"{len(stack) - 3} of {len(stack)} healthy" in page
    # /healthz counts valkey by its own check, which is green: only event-router is down.
    r = client.get("/healthz")
    assert (r.status_code, r.text) == (
        503, f"healthz: {len(STACK_LIGHTS) - 1} of {len(STACK_LIGHTS)} services healthy; "
             f"not healthy: event-router\n")
    # The pull line travels the same way.
    pull = "On the machine that runs Ollama, run ollama pull " + REQUIRED[0]
    fakes["ollama"].answer = {"ollama": Result("amber", "ollama: degraded: lacks a model", pull)}
    fakes["event-router"].answer = {"event-router": Result("green", "event-router: ok")}
    run_round(collector)
    shown = lights_of(client.get("/system").text)
    for name in ("valkey", "event-router"):
        assert shown[name]["state"] == "amber", name
        assert f'<span class="fix">Fix: {pull}</span>' in htmllib.unescape(shown[name]["body"])
    assert client.get("/healthz").status_code == 200
    # The Ollama answers again: both are green, with their own reasons.
    fakes["ollama"].answer = {"ollama": Result("green", "ollama: ok")}
    run_round(collector)
    shown = lights_of(client.get("/system").text)
    assert {v["word"] for v in shown.values()} == {"Healthy"}
    assert shown["valkey"]["reason"] == "valkey: ok: fake"


def test_a_dependent_light_follows_only_an_amber_ollama_light(home, monkeypatch):
    """Before the first result the Ollama light reads "Checking", and after 30 s without one
    "Stale": neither says the Ollama is in trouble, so the dependent light keeps its own
    state."""
    client, collector, clock, fakes = home
    monkeypatch.setattr(lights_module, "NEEDS", {"valkey": ("ollama",)})
    collector.sources = [s for s in collector.sources if s.key != "ollama"]
    run_round(collector)
    shown = lights_of(client.get("/").text)
    assert (shown["ollama"]["state"], shown["valkey"]["state"]) == ("checking", "green")


def test_no_model_name_is_in_a_template_or_a_static_file():
    home_dir = Path(home_app.__file__).parent
    files = [p for d in ("templates", "static") for p in (home_dir / d).rglob("*")
             if p.is_file() and p.suffix in (".html", ".css", ".js")]
    assert len(files) > 5
    for path in files:
        text = path.read_text()
        for model in REQUIRED:
            assert model not in text, (path.name, "a required model's name")
        assert "bphome-admin" not in text and "ollama pull" not in text, path.name


# --- health.collect ----------------------------------------------------------------------


def test_collect_is_the_page_s_lights_as_name_state_reason(home, monkeypatch):
    """The plan's bphome.health.collect() -> list[Light]: the same computation the page and
    /healthz render from (app.view over the collector's cache), not a second one, and never
    a new round of checks."""
    client, collector, clock, fakes = home
    assert [(light.name, light.state) for light in health.collect(collector, clock())] == [
        (spec.name, "checking") for spec in lights_module.LIGHTS]
    monkeypatch.setattr(lights_module, "NEEDS", {"valkey": ("ollama",)})
    fakes["ollama"].answer = amber_ollama()
    fakes["qdrant"].answer = {"qdrant": Result("red", "qdrant: GET /collections answered 500")}
    run_round(collector)
    calls = {key: fake.calls for key, fake in fakes.items()}
    got = health.collect(collector, clock())
    assert {key: fake.calls for key, fake in fakes.items()} == calls
    assert all(isinstance(light, health.Light) for light in got)
    assert [light.name for light in got] == [spec.name for spec in lights_module.LIGHTS]
    by = {light.name: light for light in got}
    assert (by["ollama"].state, by["ollama"].reason, by["ollama"].fix) == (
        "amber", f"ollama: degraded: {NO_ANSWER}", health.FIX_NOT_ANSWERING)
    assert (by["valkey"].state, by["valkey"].fix) == ("amber", health.FIX_NOT_ANSWERING)
    assert (by["qdrant"].state, by["qdrant"].reason) == (
        "red", "qdrant: GET /collections answered 500")
    assert (by["postgres"].state, by["postgres"].fix) == ("green", None)
    assert {light.state for light in got} <= {"green", "amber", "red", "checking", "stale"}
    page = {v["name"]: (v["state"], v["reason"], v["fix"])
            for v in home_app.view(collector, clock())}
    assert page == {light.name: (light.state, light.reason, light.fix) for light in got}
    # After 30 s without a round every light is stale here as on the page.
    clock.t += 31
    assert {light.state for light in health.collect(collector, clock())} == {"stale"}
    # Without a time it reads the clock.
    assert [light.name for light in health.collect(collector)] == [
        spec.name for spec in lights_module.LIGHTS]
