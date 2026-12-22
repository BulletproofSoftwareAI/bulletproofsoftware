"""catalog.json's service versions are derived from bulletproof-marketplace's catalog/services.json.

That file is the single source of truth for service versions (catalog/v1, final). This is the
installer's consumer test of catalog/v1: it reads the pinned copy (catalog/marketplace-services.json)
the way build/sync_catalog.py does and fails when catalog.json is not derived from it. Hermetic.
"""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("sync_catalog", ROOT / "build" / "sync_catalog.py")
sc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sc)

COPY_BYTES = (ROOT / "catalog" / "marketplace-services.json").read_bytes()
SERVICES_DOC = json.loads(COPY_BYTES)
PIN = json.loads((ROOT / "catalog" / "marketplace-services.pin.json").read_text())
CATALOG = json.loads((ROOT / "catalog.json").read_text())
SERVICES, UNREADABLE = sc.read_services(SERVICES_DOC)


def test_the_copy_is_the_pinned_file():
    assert sc.pin_problems(COPY_BYTES, PIN) == []
    assert hashlib.sha256(COPY_BYTES).hexdigest() == PIN["sha256"]


def test_every_entry_of_the_copy_is_readable_as_catalog_v1():
    assert SERVICES_DOC["contract"] == "catalog/v1"
    assert UNREADABLE == []
    assert len(SERVICES) == len(SERVICES_DOC["services"])


def test_catalog_json_is_derived_from_the_copy():
    new, bad = sc.derived(CATALOG, SERVICES)
    assert bad == []
    assert new == CATALOG, "run python3 build/sync_catalog.py"
    assert (ROOT / "catalog.json").read_text() == json.dumps(CATALOG, indent=2) + "\n"


def test_every_service_the_picker_installs_from_a_repository_is_in_the_marketplace():
    for t in CATALOG["tools"]:
        if t["kind"] == "service" and t.get("repo"):
            e = SERVICES[t["name"]]
            assert (t["repo"], t["ref"], t["commit"], t["version"]) == (e["repo"], e["ref"], e["commit"], e["version"])
            if "script" in t["install"]:
                assert (t["install"]["script"], t["install"]["sha256"]) == (e["install"]["script"], e["install"]["sha256"])


def test_a_marketplace_service_the_picker_does_not_install_is_named_here_with_its_reason():
    """New entries in the marketplace are noticed: each is offered, coming soon, or listed here."""
    offered = {t["name"] for t in CATALOG["tools"] if t["kind"] == "service" and t.get("repo")}
    coming = {t["name"] for t in CATALOG["tools"] if t["status"] == "coming-soon"}
    not_offered = {
        "compliance-server": "bpcd is a team server; the picker installs the bulletproof-compliance plugin, which records to one",
    }
    assert set(SERVICES) - offered - coming == set(not_offered)


def test_a_document_that_is_not_catalog_v1_is_refused():
    doc = copy.deepcopy(SERVICES_DOC)
    doc["contract"] = "catalog/v2"
    assert sc.read_services(doc) == ({}, ["marketplace copy: contract is 'catalog/v2', not catalog/v1"])


def test_unknown_fields_are_ignored():
    """catalog/v1 may add optional fields; a reader ignores what it does not know."""
    doc = copy.deepcopy(SERVICES_DOC)
    for e in doc["services"]:
        e["a_field_from_the_future"] = {"x": 1}
    entries, bad = sc.read_services(doc)
    assert bad == [] and set(entries) == set(SERVICES)


def test_each_unusable_entry_is_refused():
    cases = [
        ({"commit": "main"}, "40-hex commit"),
        ({"ref": "v9.9.9"}, "v<version> tag"),
        ({"version": ""}, "has no version"),
        ({"install": {"script": "https://example.com/install.sh", "sha256": "0" * 64}}, "install is not that release's script"),
    ]
    for change, problem in cases:
        doc = copy.deepcopy(SERVICES_DOC)
        entry = next(e for e in doc["services"] if e["name"] == "agentxdr")
        entry.update(change)
        _, bad = sc.read_services(doc)
        assert any(problem in line for line in bad), (change, bad)


def test_a_version_that_drifts_from_the_marketplace_is_caught():
    drifted = copy.deepcopy(CATALOG)
    tool = next(t for t in drifted["tools"] if t["name"] == "memory")
    tool["ref"], tool["version"] = "v1.1.29", "1.1.29"
    new, bad = sc.derived(drifted, SERVICES)
    assert bad == [] and new == CATALOG


def test_a_repo_the_marketplace_names_differently_is_refused():
    renamed = copy.deepcopy(CATALOG)
    next(t for t in renamed["tools"] if t["name"] == "agentxdr")["repo"] = "BulletproofSoftwareAI/bulletproof-agentdr"
    _, bad = sc.derived(renamed, SERVICES)
    assert any("names repo BulletproofSoftwareAI/bulletproof-agentdr" in line for line in bad), bad


# AgentXDR in the suite (C5.1): the picker installs the release the marketplace pins, by its tag,
# the tag's peeled commit and its release's install.sh. Each value was read from its source when
# the copy was re-pinned, not from the copy: git ls-remote refs/tags/v0.5.1 (a lightweight tag,
# so it is the commit), sha256 of the release asset install.sh, and the image digest from
# `docker buildx imagetools inspect`. A re-pin that moves AgentXDR updates these with it.
# This checks the catalog and the marketplace copy, not what runs: the release's install.sh
# pulls its image by tag, so the digest here is the record of what was verified at re-pin time.
AGENTXDR_PIN = {
    "ref": "v0.5.1",
    "commit": "3cc58209d8dd218c117daf8ceae6a3f3b621c4a3",
    "script": "https://github.com/BulletproofSoftwareAI/bulletproof-agentxdr/releases/download/v0.5.1/install.sh",
    "sha256": "35086060ca13cf364920581ff1b0554dedf61b97da34095bded6125a7bda6f1b",
    "image": "sha256:24ebe5657d8b5b3b50bef6b3f0f46e8efde40c90d39bd978574586669bc4e716",
}


def test_agentxdr_s_install_writes_its_first_run_tokens_to_a_file_not_the_screen():
    # AgentXDR's install.sh --tokens-out (since 0.4.9, bulletproofsoftware#176): like the broker's,
    # a new node's tokens go to a 0600 file, so an install logged to a file never holds them.
    tool = next(t for t in CATALOG["tools"] if t["name"] == "agentxdr")
    assert tool["install"]["steps"] == [["sh", "install.sh", "--tokens-out", "{dir}/run/first-run-tokens"]]
    assert tool["install"]["command"] == "sh install.sh --tokens-out {dir}/run/first-run-tokens"
    assert "{dir}/run/first-run-tokens (mode 0600)" in tool["note"]


def test_the_catalog_pins_agentxdr_at_the_release_read_from_its_sources():
    tool = next(t for t in CATALOG["tools"] if t["name"] == "agentxdr")
    assert tool["status"] == "available"
    assert (tool["ref"], tool["commit"], tool["version"]) == (AGENTXDR_PIN["ref"], AGENTXDR_PIN["commit"], "0.5.1")
    assert (tool["install"]["script"], tool["install"]["sha256"]) == (AGENTXDR_PIN["script"], AGENTXDR_PIN["sha256"])
    entry = SERVICES["agentxdr"]
    assert [i["digest"] for i in entry["images"]] == [AGENTXDR_PIN["image"]]
    assert entry["images"][0]["ref"].endswith(":0.5.1")


# authz-broker 0.5.0: keeps the responder role AgentXDR contains with (since 0.4.0, C5.2) and
# install.sh --tokens-out, so the picker never prints the first-run tokens. Read from the
# release on 2026-12-20: the tag's commit, the install.sh line of SHA256SUMS, image-digest.txt.
BROKER_PIN = {
    "ref": "v0.5.0",
    "commit": "5ef4282d9b118ed2c399ed0c71e6ff716aa9910b",
    "script": "https://github.com/BulletproofSoftwareAI/bulletproof-authz-broker/releases/download/v0.5.0/install.sh",
    "sha256": "19dc1611fc206fbf7967023074e977fa27d33bce71cc2c84168e7e65cdf518ce",
    "image": "sha256:13ba98d9924cdd57a0307f443719b467da229c2cba3fc2aa75f8b8b8ec10eaf2",
}


def test_the_catalog_pins_the_broker_at_the_release_read_from_its_sources():
    tool = next(t for t in CATALOG["tools"] if t["name"] == "authz-broker")
    assert tool["status"] == "available"
    assert (tool["ref"], tool["commit"], tool["version"]) == (BROKER_PIN["ref"], BROKER_PIN["commit"], "0.5.0")
    assert (tool["install"]["script"], tool["install"]["sha256"]) == (BROKER_PIN["script"], BROKER_PIN["sha256"])
    assert tool["install"]["steps"][0] == ["sh", "install.sh", "--tokens-out", "{dir}/run/first-run-tokens"]
    entry = SERVICES["authz-broker"]
    assert [i["digest"] for i in entry["images"]] == [BROKER_PIN["image"]]
    assert entry["images"][0]["ref"].endswith(":0.5.0")
