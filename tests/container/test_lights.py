"""Task 3.5: the Ollama light on the running stack (plan Review Focus 2).

A stack set up through the real form against the stub Ollama of compose.ollama-stub.yaml,
which here lists every model this release needs (the names come from the home app's
models.py, through an override written at run time, never from a file of the repo): every
light is green. With the stub stopped the Ollama light turns amber with its one fix line,
no light of the stack turns red, /healthz stays 200, and no container restarts; with the
stub started again the lights return to green. tests/unit/test_bphome_health.py pins the
same rules offline, with every state of the light.

Not run in the lane that wrote them (no stack may be started there): they were written
against the offline behaviour and parse; the first run on a stack is their real test.
"""

from __future__ import annotations

import html
import json
import time
from pathlib import Path

import pytest

from compose_harness import (EXPECTED_AMBER, EXPECTED_OUTSIDE_ABSENT,
                             OLLAMA_STUB_FILE, OLLAMA_STUB_URL, healthz_answer, one_shot_services)
from test_first_start import inspect
from test_home import (HEALTHY_LIGHTS, LIGHT_NAMES, OLLAMA_LIGHT, light_as_expected, page_lights,
                       parse_lights, wait_all_healthy, wait_light)

from bphome import lights as home_lights  # the harness put home/ on the path
from bphome import models

pytestmark = pytest.mark.container

STUB = "ollama-stub"
REQUIRED = [model for _component, model, _source in models.REQUIRED_MODELS]
# memory's model alone since the judge became the user's pick (Marc's ruling, 2026-11-20).
assert len(REQUIRED) == 1, REQUIRED
GREEN = f"ollama: ok: Ollama at {OLLAMA_STUB_URL} answers and has the model this release needs"
# The stub's container is stopped, so its name has no address, or, on a host whose resolver
# still answers one, nothing listens there: either way the check's own sentence.
DOWN = (f"ollama: degraded: Ollama did not answer at {OLLAMA_STUB_URL} within 5 seconds.",
        f"ollama: degraded: {OLLAMA_STUB_URL} refused the connection.")
# M4 slice S9: the whole test stack's answer names the terminal alone, amber by design.
HEALTHZ_OK = healthz_answer(len(LIGHT_NAMES))


def with_required_models(tmp_path: Path) -> Path:
    """An override that makes the stub list every required model and one more. JSON is
    YAML; the names are read from models.py here."""
    override = {"services": {STUB: {"entrypoint": [
        "python3", "-I", "/stub/ollama_stub.py", "11434", "example-model:1b", *REQUIRED]}}}
    path = tmp_path / "compose.ollama-stub-models.yaml"
    path.write_text(json.dumps(override, indent=2) + "\n")
    return path


@pytest.fixture
def set_up_stack(stack_factory, tmp_path):
    """A stack with the stub Ollama on edge, set up through the real form: ollama.json
    holds the stub's address."""
    stack = stack_factory(extra_files=[OLLAMA_STUB_FILE, with_required_models(tmp_path)])
    stack.wait_healthy(setup=False)
    stack.setup_through_form()
    return stack


def long_running(stack) -> list[str]:
    config = stack.config()
    return sorted(set(config["services"]) - one_shot_services(config))


def restarts(stack) -> dict[str, tuple[int, str]]:
    """Per long-running container: Docker's restart count and the time it last started."""
    return {service: (int(inspect(stack, service, "{{.RestartCount}}")),
                      inspect(stack, service, "{{.State.StartedAt}}"))
            for service in long_running(stack)}


def test_lights_all_green_after_setup(set_up_stack):
    stack = set_up_stack
    wait_all_healthy(stack, ollama="Healthy")
    for path in ("/", "/system"):
        status, page = stack.http(path)
        assert status == 200, path
        # The bar counts the stack's lights only (bphome app.page): the Ollama's and Code
        # hardener's are not counted, so "not installed" leaves it as it is.
        total = len(LIGHT_NAMES)
        assert f"{total - len(EXPECTED_AMBER)} of {total} healthy" in page, path
        if path == "/":
            continue  # the overview has a row for each tool; the lights are on /system
        lights = parse_lights(page)
        assert sorted(lights) == sorted([*LIGHT_NAMES, OLLAMA_LIGHT,
                                         *EXPECTED_OUTSIDE_ABSENT]), path
        for name, light in lights.items():
            if name in EXPECTED_AMBER or name in EXPECTED_OUTSIDE_ABSENT:
                # The terminal without Claude Code (M4 slice S9): amber, with its fix line. F2
                # (2026-11-30, "Own stack, auto-joined"): Code hardener, grey "Not installed".
                assert light_as_expected(name, light, "Healthy"), (path, name, light)
                continue
            assert (light["state"], light["word"]) == ("green", "Healthy"), (path, name, light)
            assert '<span class="fix">' not in light["body"], (path, name)
        assert html.unescape(lights[OLLAMA_LIGHT]["reason"]) == GREEN, lights[OLLAMA_LIGHT]
        assert '<span class="name">Ollama</span>' in lights[OLLAMA_LIGHT]["body"]
    assert stack.http("/healthz") == HEALTHZ_OK
    # No model name is in a file the browser loads.
    status, css = stack.http("/static/bphome.css")
    assert status == 200 and not any(model in css for model in REQUIRED)


def test_ollama_down_turns_amber_not_crash(set_up_stack):
    """Review Focus 2: the Ollama stops answering after setup. Its light and the lights of
    the services that need it turn amber with the fix line; nothing turns red, nothing
    restarts, the page keeps answering; when it answers again the lights are green."""
    stack = set_up_stack
    wait_all_healthy(stack, ollama="Healthy")
    before = restarts(stack)
    assert STUB in before and set(LIGHT_NAMES) - {"first-start"} <= set(before), before
    stack.compose("stop", STUB, check=True, timeout_s=120)
    stopped_at = time.monotonic()
    try:
        wait_light(stack, OLLAMA_LIGHT, "Degraded", timeout_s=60)
        seen = []
        while True:
            took, lights = page_lights(stack)
            assert took < 2, f"GET / took {took:.2f}s with the Ollama down"
            ollama = lights[OLLAMA_LIGHT]
            reason, body = html.unescape(ollama["reason"]), html.unescape(ollama["body"])
            seen.append(reason)
            assert ollama["state"] == "amber" and reason in DOWN, seen
            fix = body.split('<span class="fix">Fix: ', 1)[1].split("</span>", 1)[0]
            assert "bphome-admin ollama-url" in fix and "must be running" in fix, fix
            assert "settings" not in fix.lower(), fix
            # The lights of the services that need the Ollama (home/bphome/lights.py, NEEDS):
            # those in this stack are amber with the same fix line. Every other light of the
            # stack is green; none is red.
            needing = [name for name in home_lights.NEEDS if name in lights]
            for name in needing:
                light = lights[name]
                assert light["state"] == "amber", (name, light)
                assert f'<span class="fix">Fix: {fix}</span>' in html.unescape(light["body"]), name
            for name in set(HEALTHY_LIGHTS) - set(needing):
                assert lights[name]["word"] == "Healthy", (name, lights[name])
            assert stack.http("/healthz") == HEALTHZ_OK
            if time.monotonic() - stopped_at >= 60:
                break
            time.sleep(5)
        # 60 s with the Ollama down: no container of the stack restarted more than once
        # (in fact none at all), and each is still the process that was started.
        after = restarts(stack)
        for service, (count, started) in after.items():
            assert count - before[service][0] <= 1, (service, before[service], count)
            if service != STUB:
                assert (count, started) == before[service], (service, before[service], count)
                assert inspect(stack, service, "{{.State.Running}}") == "true", service
    finally:
        stack.compose("start", STUB, check=True, timeout_s=120)
    wait_all_healthy(stack, ollama="Healthy", timeout_s=120)
    _, lights = page_lights(stack)
    assert html.unescape(lights[OLLAMA_LIGHT]["reason"]) == GREEN
    assert stack.http("/healthz") == HEALTHZ_OK
