#!/usr/bin/env python3
"""Derive the service versions in catalog.json from the marketplace's catalog/v1 service list.

bulletproof-marketplace's catalog/services.json is the single source of truth for which release
of each Bulletproof service to install. This repository keeps a copy of it,
catalog/marketplace-services.json, pinned by commit and sha256 in
catalog/marketplace-services.pin.json, so the picker works offline and a change of version is a
reviewed diff here. catalog.json keeps what only this installer needs (install steps, env files,
secrets, links, the recommended set); its version fields are derived:

  ref, commit, version                   from the service entry of the same name
  install.script, install.sha256         from the entry's install, for a tool installed by its
                                         release's own script

The entries of kind "core" (bulletproof-core for Codex, LangGraph and the OpenAI Agents SDK) come
from catalog/core.pin.json instead: the core's release version and the sha256 of that release's
wheel. While both are empty the entries are coming-soon, so nobody can pick them; with both filled
in they are available, with the wheel's address, its sha256 and the version.

Usage:
  sync_catalog.py            rewrite catalog.json's version fields from the pinned copy
  sync_catalog.py --check    exit 1, naming each difference, when catalog.json is not derived
                             from the pinned copy, the copy does not match its pin, or the copy
                             is not a catalog/v1 document this script can read

Standard library only. Never touches the network: re-pinning is copying a published
services.json over the copy and updating the pin (commit and sha256) in the same change.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "catalog.json"
COPY = ROOT / "catalog" / "marketplace-services.json"
PIN = ROOT / "catalog" / "marketplace-services.pin.json"
CORE_PIN = ROOT / "catalog" / "core.pin.json"
CORE_REPO = "BulletproofSoftwareAI/bulletproof-core"
CORE_REASON = "bulletproof-core has no public release yet"

# The fields of a catalog/v1 service entry this script reads (contracts/catalog-v1.md in
# bulletproof-marketplace). catalog/v1 is final: these keep their meaning for every v1 document,
# and fields this script does not know are ignored.
READ_FIELDS = ("name", "repo", "ref", "commit", "version")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
CORE_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+([a-z0-9.]*[a-z0-9])?$")


def read_services(doc: dict) -> tuple[dict[str, dict], list[str]]:
    """The entries of a catalog/v1 service list by name, and every reason it cannot be used."""
    bad: list[str] = []
    if doc.get("contract") != "catalog/v1":
        return {}, [f"marketplace copy: contract is {doc.get('contract')!r}, not catalog/v1"]
    entries: dict[str, dict] = {}
    for e in doc.get("services", []):
        name = e.get("name", "?")
        missing = [k for k in READ_FIELDS if not e.get(k)]
        if missing:
            bad.append(f"marketplace copy: {name} has no {', '.join(missing)}")
            continue
        if name in entries:
            bad.append(f"marketplace copy: {name} is listed twice")
        if not HEX40.match(e["commit"]) or e["ref"] != "v" + e["version"]:
            bad.append(f"marketplace copy: {name} does not pin a v<version> tag and its 40-hex commit")
        inst = e.get("install")
        if inst is not None and not (str(inst.get("script", "")).startswith(f"https://github.com/{e['repo']}/releases/download/{e['ref']}/")
                                     and HEX64.match(str(inst.get("sha256", "")))):
            bad.append(f"marketplace copy: {name}'s install is not that release's script with a sha256")
        entries[name] = e
    return entries, bad


def derived(catalog: dict, services: dict[str, dict]) -> tuple[dict, list[str]]:
    """catalog with every service's version fields taken from services; and what cannot be derived."""
    out = json.loads(json.dumps(catalog))
    bad: list[str] = []
    for t in out["tools"]:
        if t.get("kind") != "service" or not t.get("repo"):
            continue
        e = services.get(t["name"])
        if e is None:
            bad.append(f"catalog.json: {t['name']} installs from {t['repo']}, which the marketplace lists under no entry of that name")
            continue
        if e["repo"] != t["repo"]:
            bad.append(f"catalog.json: {t['name']} names repo {t['repo']}, the marketplace {e['repo']}")
            continue
        t["ref"], t["commit"], t["version"] = e["ref"], e["commit"], e["version"]
        if "script" in t.get("install", {}):
            if not e.get("install"):
                bad.append(f"catalog.json: {t['name']} installs by its release's script, but the marketplace entry has no install")
                continue
            t["install"]["script"], t["install"]["sha256"] = e["install"]["script"], e["install"]["sha256"]
    return out, bad


def pin_problems(copy_bytes: bytes, pin: dict) -> list[str]:
    bad = []
    if pin.get("repo") != "BulletproofSoftwareAI/bulletproof-marketplace" or pin.get("path") != "catalog/services.json":
        bad.append("pin: does not name bulletproof-marketplace's catalog/services.json")
    if not HEX40.match(str(pin.get("commit", ""))):
        bad.append("pin: commit is not 40 hex characters")
    got = hashlib.sha256(copy_bytes).hexdigest()
    if got != pin.get("sha256"):
        bad.append(f"pin: the copy's sha256 is {got}, not the pinned {pin.get('sha256')}")
    return bad


def with_core(catalog: dict, pin: dict) -> tuple[dict, list[str]]:
    """catalog with every core entry's status, version, wheel and sha256 taken from the core's pin."""
    out = json.loads(json.dumps(catalog))
    version, sha256 = str(pin.get("version", "")), str(pin.get("sha256", ""))
    if pin.get("repo") != CORE_REPO:
        return out, [f"core pin: does not name {CORE_REPO}"]
    if (version or sha256) and not (CORE_VERSION.match(version) and HEX64.match(sha256)):
        return out, ["core pin: needs a release version and the 64-hex sha256 of its wheel, or neither"]
    for t in out["tools"]:
        if t.get("kind") != "core":
            continue
        for key in ("status", "reason", "version", "install"):
            t.pop(key, None)
        if version:
            t["status"], t["version"] = "available", version
            t["install"] = {
                "wheel": f"https://github.com/{CORE_REPO}/releases/download/v{version}/bulletproof_core-{version}-py3-none-any.whl",
                "sha256": sha256}
        else:
            t["status"], t["reason"] = "coming-soon", CORE_REASON
    return out, []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="report differences instead of rewriting catalog.json")
    args = ap.parse_args()
    copy_bytes = COPY.read_bytes()
    bad = pin_problems(copy_bytes, json.loads(PIN.read_text()))
    services, unreadable = read_services(json.loads(copy_bytes))
    bad += unreadable
    text = CATALOG.read_text()
    catalog = json.loads(text)
    new, underivable = derived(catalog, services)
    bad += underivable
    new, core_bad = with_core(new, json.loads(CORE_PIN.read_text()))
    bad += core_bad
    new_text = json.dumps(new, indent=2) + "\n"
    if args.check:
        if new_text != text:
            for old_t, new_t in zip(catalog["tools"], new["tools"]):
                for key in ("ref", "commit", "version"):
                    if old_t.get(key) != new_t.get(key):
                        bad.append(f"catalog.json: {old_t['name']} {key} is {old_t.get(key)!r}, the marketplace pins {new_t.get(key)!r}")
                if old_t.get("install", {}).get("sha256") != new_t.get("install", {}).get("sha256"):
                    bad.append(f"catalog.json: {old_t['name']} install.sha256 differs from the marketplace's")
                if old_t.get("kind") == "core" and old_t != new_t:
                    bad.append(f"catalog.json: {old_t['name']} is not what catalog/core.pin.json gives")
            if not bad:
                bad.append("catalog.json: not in the form this script writes (json.dumps, indent 2)")
        for line in bad:
            print(line)
        print("catalog.json: derived from the marketplace copy" if not bad else f"{len(bad)} problems")
        return 1 if bad else 0
    if bad:
        for line in bad:
            print(line)
        return 1
    if new_text != text:
        CATALOG.write_text(new_text)
        print("catalog.json: version fields rewritten from the pins")
    else:
        print("catalog.json: already derived from the marketplace copy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
