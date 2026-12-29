#!/usr/bin/env python3
"""The JSON and XML reading that build/release.sh needs. Standard library only; run with -I.

Usage:
  release_lib.py digests METADATA ROLE=TARGET...   print "ROLE sha256:..." per role, from the
                                                   file `docker buildx bake --metadata-file` wrote
  release_lib.py state COMMIT VERSION DIGESTS      print one hash that names a commit, a version
                                                   and the images built for it
  release_lib.py sha256 FILE                       print the file's SHA-256
  release_lib.py sums DIR                          print "SHA-256  name" for every file in DIR
                                                   except SHA256SUMS itself, sorted by name
  release_lib.py changelog FILE VERSION            print the date and text of VERSION's section
                                                   ("## VERSION - YYYY-MM-DD") of a changelog;
                                                   1 when there is not exactly one (of any
                                                   form), no such day, or no text to show
  release_lib.py trivy-verdict REPORT              0 when an operating system was detected and
                                                   there is no finding; else 1, findings printed
  release_lib.py sbom-check SBOM ROOTFS            0 when the SPDX document lists a package, and
                                                  every npm package installed in ROOTFS
  release_lib.py licences OUT SBOM...              write the licence inventory (Markdown) to OUT
  release_lib.py junit-passed REPORT TEST...       0 when every named test ran and passed
  release_lib.py manifest-digest                   print the digest of the manifest JSON on stdin
  release_lib.py docker-login REGISTRY             0 when docker's config names a stored login
  release_lib.py strip-devices IN OUT              copy the tar IN to OUT without its character
                                                   and block devices (by entry type, never by
                                                   name) and the hard links to them; print the
                                                   number dropped
  release_lib.py gitleaks-allow REPORT ROOT ROLE LOCK
                                                   0 when every finding in gitleaks' REPORT (a
                                                   scan of ROOT, the ROLE image's filesystem) is
                                                   one LOCK accepts, by rule, path, line and the
                                                   file's SHA-256, and every LOCK entry for ROLE
                                                   matched; else 1, each finding or entry printed
                                                   by rule, path and line (never its text)
  release_lib.py placeholder-allow HITS ROOT ROLE ARCH LOCK LIST PATTERNS
                                                   0 when every placeholder hit in HITS (lines
                                                   "MODE<tab>PATTERN<tab>FILE" from a scan of
                                                   ROOT, the ROLE image's ARCH filesystem) is one
                                                   LOCK accepts, by mode, patterns, path and the
                                                   file's SHA-256, LIST (placeholders.txt) and
                                                   PATTERNS (the pattern files built from it) are
                                                   the ones LOCK was read against, every LOCK entry
                                                   for ROLE and ARCH matched; else 1, each hit or
                                                   entry printed by path (never its text)
  release_lib.py placeholder-lock LOCK LIST PATTERNS
                                                   0 when LOCK is well formed and LIST and
                                                   PATTERNS are the ones it was read against
  release_lib.py roles COMPOSE                     print "ROLE VARIABLE TARGET" per own image: the
                                                   roles and variables of check_images_lock.py,
                                                   each with the one compose service that builds
                                                   images/ROLE
  release_lib.py vendor-images COMPOSE             print, once each, every image of COMPOSE that
                                                   is not an own image (any `image:` line); each
                                                   must be pinned by digest (NAME:TAG@sha256:...)

Nothing here prints a credential: `docker-login` reads only the names of the registries in
docker's config file and prints nothing. Exit codes: 0 yes; 1 no; 2 usage or unreadable input.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import os
import re
import sys
import tarfile
import xml.etree.ElementTree as ET
from pathlib import Path

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

# SPDX identifiers treated as permissive. Anything else, an unknown identifier or no licence at
# all is listed for the owner: the list errs towards showing him more.
PERMISSIVE = frozenset("""
0BSD Apache-2.0 BSD-1-Clause BSD-2-Clause BSD-2-Clause-Patent BSD-3-Clause BSD-3-Clause-Clear
BSD-4-Clause BlueOak-1.0.0 BSL-1.0 CC0-1.0 HPND ISC MIT MIT-0 MIT-CMU NCSA OpenSSL PSF-2.0
PostgreSQL Python-2.0 Unicode-3.0 Unicode-DFS-2016 Unlicense Zlib bzip2-1.0.6 curl
""".split())


class InputError(Exception):
    """The input cannot be read as what the command expects (exit 2)."""


def load_json(path: str):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputError(f"cannot read {path} as JSON: {exc}") from None


def cmd_digests(args: list[str]) -> int:
    if len(args) < 2:
        raise InputError("digests needs METADATA and at least one ROLE=TARGET")
    meta = load_json(args[0])
    if not isinstance(meta, dict):
        raise InputError(f"{args[0]}: not a bake metadata object")
    lines = []
    for pair in args[1:]:
        role, sep, target = pair.partition("=")
        if not sep:
            raise InputError(f"{pair!r} is not ROLE=TARGET")
        entry = meta.get(target)
        digest = entry.get("containerimage.digest") if isinstance(entry, dict) else None
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            print(f"error: the build recorded no image digest for {role} (target {target})",
                  file=sys.stderr)
            return 1
        lines.append(f"{role} {digest}")
    print("\n".join(lines))
    return 0


def sha256_file(path: str) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc}") from None


def cmd_state(args: list[str]) -> int:
    if len(args) != 3:
        raise InputError("state needs COMMIT, VERSION and DIGESTS")
    try:
        body = Path(args[2]).read_bytes()
    except OSError as exc:
        raise InputError(f"cannot read {args[2]}: {exc}") from None
    print(hashlib.sha256(f"{args[0]}\n{args[1]}\n".encode() + body).hexdigest())
    return 0


def cmd_sha256(args: list[str]) -> int:
    if len(args) != 1:
        raise InputError("sha256 needs FILE")
    print(sha256_file(args[0]))
    return 0


def cmd_sums(args: list[str]) -> int:
    if len(args) != 1:
        raise InputError("sums needs DIR")
    try:
        files = sorted(p for p in Path(args[0]).iterdir()
                       if p.is_file() and p.name != "SHA256SUMS")
    except OSError as exc:
        raise InputError(f"cannot list {args[0]}: {exc}") from None
    for path in files:
        print(f"{sha256_file(str(path))}  {path.name}")
    return 0


def unshown_lines(lines: list[str]) -> tuple[set[int], int | None]:
    """The numbers of the lines in Markdown's fenced code blocks and HTML comments, first and
    last line included, and the line that opens one which never ends (or None). As on GitHub, a
    fence or a comment indented by four or more, counted from the text of the list item it is
    in, is literal text and opens nothing."""
    inside: set[int] = set()
    items: list[int] = []   # the columns where the text of the open list items starts
    fence, opened = "", None   # fence is "" in a comment
    for i, line in enumerate(lines):
        line = line.expandtabs(4)
        rest = line.lstrip(" ")
        column = len(line) - len(rest)
        if opened is not None:
            inside.add(i)
            if not fence:
                ends = "-->" in line
            else:
                mark = re.fullmatch(r"(`{3,}|~{3,})\s*", rest)
                ends = bool(mark and mark[1].startswith(fence)
                            and column - (items[-1] if items else 0) < 4)
            if ends:
                opened = None
            continue
        if not rest:
            continue
        while items and column < items[-1]:
            items.pop()
        while column - (items[-1] if items else 0) < 4:
            item = re.match(r"(?:[-*+]|\d{1,9}[.)])( +)(?=\S)", rest)
            if item:
                # Five spaces or more after the marker: one belongs to it, the rest is code.
                width = item.end() if len(item[1]) < 5 else item.end() - len(item[1]) + 1
                items.append(column + width)
                column, rest = column + item.end(), rest[item.end():]
                continue
            mark = re.match(r"`{3,}(?=[^`]*$)|~{3,}", rest)
            if mark or rest.startswith("<!--"):
                inside.add(i)
                if mark or "-->" not in rest:
                    fence, opened = mark[0] if mark else "", i
            break
    return inside, opened


def cmd_changelog(args: list[str]) -> int:
    if len(args) != 2:
        raise InputError("changelog needs FILE and VERSION")
    path, version = args
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"{path} could not be read") from exc
    unshown, unclosed = unshown_lines(lines)
    # Every heading of the version counts, so a second one in another form is refused too. One
    # that goes on in words ("## 1.0.8 upgrade notes") is another heading, unless it has a date
    # or says "unreleased". As in Markdown, up to three spaces may stand before a heading.
    named = re.compile(rf" {{0,3}}##\s+\[?v?{re.escape(version)}(?![\w.-])"
                       r"(?:\s*(?:[^\w\s].*|\d.*)?|.*(?:\d{4}-\d{2}-\d{2}|\bunreleased\b).*)",
                       re.IGNORECASE)
    found = [i for i, line in enumerate(lines) if i not in unshown and named.fullmatch(line)]
    dated = re.fullmatch(rf" {{0,3}}## {re.escape(version)} - (\d{{4}}-\d{{2}}-\d{{2}})\s*",
                         lines[found[0]]) if len(found) == 1 else None
    if not dated:
        print(f"{len(found)} section(s) of {version}; needed: one, named "
              f"\"## {version} - YYYY-MM-DD\"", file=sys.stderr)
        return 1
    start, day = found[0], dated[1]
    try:
        datetime.date.fromisoformat(day)
    except ValueError:
        print(f"the section of {version} is dated {day}, which is no day", file=sys.stderr)
        return 1
    end = next((i for i in range(start + 1, len(lines))
                if i not in unshown and re.match(r" {0,3}##[ \t]", lines[i])), len(lines))
    if unclosed is not None and start < unclosed < end:
        print(f"the section of {version} has a code block or a comment that does not end",
              file=sys.stderr)
        return 1
    body = lines[start + 1:end]
    shown = re.sub(r"<!--.*?(?:-->|\Z)", "", "\n".join(body), flags=re.DOTALL)
    if not any(line.strip() and not line.startswith("#") for line in shown.split("\n")):
        print(f"the section of {version} is empty", file=sys.stderr)
        return 1
    print(f"Released {day}.\n\n" + "\n".join(body).strip())
    return 0


def cmd_trivy_verdict(args: list[str]) -> int:
    if len(args) != 1:
        raise InputError("trivy-verdict needs REPORT")
    report = load_json(args[0])
    if not isinstance(report, dict):
        raise InputError(f"{args[0]}: not a trivy report")
    meta = report.get("Metadata")
    os_info = meta.get("OS") if isinstance(meta, dict) else None
    family = os_info.get("Family") if isinstance(os_info, dict) else None
    if not family:
        print("no operating system was detected, so no package was checked")
        return 1
    found = 0
    for result in report.get("Results") or []:
        for vuln in (result.get("Vulnerabilities") or []) if isinstance(result, dict) else []:
            found += 1
            print(f"{vuln.get('Severity', '?')} {vuln.get('VulnerabilityID', '?')} "
                  f"{vuln.get('PkgName', '?')} {vuln.get('InstalledVersion', '?')} "
                  f"(fixed in {vuln.get('FixedVersion', '?')})")
    print(f"operating system {family}: {found} fixable HIGH or CRITICAL finding(s)")
    return 1 if found else 0


def spdx_packages(path: str) -> list[dict]:
    doc = load_json(path)
    packages = doc.get("packages") if isinstance(doc, dict) else None
    if not isinstance(packages, list):
        raise InputError(f"{path}: not an SPDX document with a package list")
    # syft adds one entry for the scanned directory itself; it is not a package.
    return [p for p in packages if isinstance(p, dict)
            and not str(p.get("SPDXID", "")).startswith("SPDXRef-DocumentRoot")]


def installed_npm(rootfs: str) -> set[tuple[str, str]]:
    """(name, version) of every package in a node_modules folder of an exported image."""
    def unreadable(exc: OSError) -> None:
        raise InputError(f"a folder of the image cannot be read: {exc}")

    found = set()
    for folder, _dirs, files in os.walk(rootfs, onerror=unreadable):
        parts = Path(folder).parts
        # node_modules/<name> or node_modules/@<scope>/<name>; deeper folders are a package's own.
        is_package = parts[-2:-1] == ("node_modules",) and not parts[-1].startswith(("@", ".")) or (
            parts[-3:-2] == ("node_modules",) and parts[-2].startswith("@"))
        if is_package and "package.json" in files:
            try:
                doc = json.loads(Path(folder, "package.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise InputError(f"{folder}/package.json cannot be read: {exc}") from None
            if isinstance(doc, dict) and doc.get("name") and doc.get("version"):
                found.add((str(doc["name"]), str(doc["version"])))
    return found


def cmd_sbom_check(args: list[str]) -> int:
    """Status 1: the SBOM lists no package. Status 3: it leaves out installed npm packages."""
    if len(args) != 2:
        raise InputError("sbom-check needs SBOM and ROOTFS")
    packages = spdx_packages(args[0])
    print(f"{len(packages)} package(s)")
    if not packages:
        return 1
    listed = {(str(p.get("name")), str(p.get("versionInfo"))) for p in packages}
    missing = sorted(installed_npm(args[1]) - listed)
    for name, version in missing[:10]:
        print(f"    not in the SBOM: {name} {version}", file=sys.stderr)
    if missing:
        print(f"    {len(missing)} npm package(s) in the image are not in its SBOM", file=sys.stderr)
    return 3 if missing else 0


def licence_of(package: dict) -> str:
    for key in ("licenseConcluded", "licenseDeclared"):
        value = package.get(key)
        if isinstance(value, str) and value and value != "NOASSERTION":
            return value
    return "NOASSERTION"


def is_permissive(expression: str) -> bool:
    words = [w for w in re.split(r"[\s()]+", expression) if w]
    ids = [w for w in words if w not in ("AND", "OR")]
    return bool(ids) and "WITH" not in ids and all(w in PERMISSIVE for w in ids)


def cmd_licences(args: list[str]) -> int:
    if len(args) < 2:
        raise InputError("licences needs OUT and at least one SBOM")
    rows: dict[tuple[str, str, str], set[str]] = {}
    for path in args[1:]:
        source = Path(path).name.removesuffix(".spdx.json").removeprefix("sbom-")
        for package in spdx_packages(path):
            key = (str(package.get("name", "?")), str(package.get("versionInfo", "")),
                   licence_of(package))
            rows.setdefault(key, set()).add(source)
    if not rows:
        print("error: the SBOMs list no package", file=sys.stderr)
        return 1

    def table(items) -> list[str]:
        out = ["| Package | Version | Licence | Images |", "|---|---|---|---|"]
        out += [f"| {n} | {v} | {lic} | {', '.join(sorted(src))} |"
                for (n, v, lic), src in sorted(items)]
        return out

    flagged = [(k, v) for k, v in rows.items() if not is_permissive(k[2])]
    text = ["# Licence inventory", "",
            "Made by build/release.sh from the release's SBOMs (one per role image and platform).",
            "", "## Not permissive, or not known: for the owner to read", ""]
    text += table(flagged) if flagged else ["None."]
    text += ["", "## Every package", ""] + table(rows.items()) + [""]
    try:
        Path(args[0]).write_text("\n".join(text), encoding="utf-8")
    except OSError as exc:
        raise InputError(f"cannot write {args[0]}: {exc}") from None
    print(f"{len(rows)} package(s), {len(flagged)} not permissive or not known")
    return 0


def cmd_junit_passed(args: list[str]) -> int:
    if len(args) < 2:
        raise InputError("junit-passed needs REPORT and at least one TEST")
    try:
        raw = Path(args[0]).read_bytes()
        # pytest writes no document type; one here means the file is not pytest's report, and
        # refusing it keeps entity expansion away from the standard-library parser.
        if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
            raise InputError(f"{args[0]}: a JUnit report with a document type is refused")
        root = ET.fromstring(raw)
    except (OSError, ET.ParseError) as exc:
        raise InputError(f"cannot read {args[0]} as a JUnit report: {exc}") from None
    results: dict[str, list[bool]] = {}
    for case in root.iter("testcase"):
        name = str(case.get("name", "")).split("[", 1)[0]
        passed = not any(child.tag in ("failure", "error", "skipped") for child in case)
        results.setdefault(name, []).append(passed)
    status = 0
    for name in args[1:]:
        if name not in results:
            print(f"{name}: did not run")
            status = 1
        elif not all(results[name]):
            print(f"{name}: failed, errored or was skipped")
            status = 1
    return status


def cmd_manifest_digest(args: list[str]) -> int:
    if args:
        raise InputError("manifest-digest takes no argument")
    try:
        doc = json.loads(sys.stdin.read())
    except ValueError as exc:
        raise InputError(f"stdin is not JSON: {exc}") from None
    digest = doc.get("digest") if isinstance(doc, dict) else None
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise InputError("the manifest has no sha256 digest")
    print(digest)
    return 0


def cmd_docker_login(args: list[str]) -> int:
    if len(args) != 1:
        raise InputError("docker-login needs REGISTRY")
    base = os.environ.get("DOCKER_CONFIG") or str(Path.home() / ".docker")
    try:
        config = json.loads((Path(base) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 1
    auths = config.get("auths") if isinstance(config, dict) else None
    if not isinstance(auths, dict):
        return 1
    names = {re.sub(r"^https?://", "", str(name)).split("/", 1)[0] for name in auths}
    return 0 if args[0] in names else 1


def release_roles() -> dict[str, str]:
    """check_images_lock.py's ROLES, {variable: role}: the one list of the stack's own images."""
    path = Path(__file__).resolve().parent / "check_images_lock.py"
    spec = importlib.util.spec_from_file_location("check_images_lock", path)
    if spec is None or spec.loader is None:
        raise InputError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (OSError, SyntaxError) as exc:
        raise InputError(f"cannot load {path}: {exc}") from None
    roles = getattr(module, "ROLES", None)
    if not isinstance(roles, dict) or not roles:
        raise InputError(f"{path} has no ROLES mapping")
    return roles


SERVICE = re.compile(r"^  ([A-Za-z0-9][A-Za-z0-9_.-]*):\s*(#.*)?$")
CONTEXT = re.compile(r"^\s+context:\s*(?:\./)?images/([A-Za-z0-9_.-]+)/?\s*(#.*)?$")


def image_builders(compose: str) -> dict[str, list[str]]:
    """{image folder: [compose services whose build context is images/<folder>]}."""
    try:
        lines = Path(compose).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise InputError(f"cannot read {compose}: {exc}") from None
    builders: dict[str, list[str]] = {}
    in_services, service = False, None
    for line in lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            in_services, service = line.rstrip() == "services:", None
            continue
        if not in_services:
            continue
        match = SERVICE.match(line)
        if match:
            service = match.group(1)
            continue
        match = CONTEXT.match(line)
        if match and service is not None:
            builders.setdefault(match.group(1), []).append(service)
    return builders


def cmd_roles(args: list[str]) -> int:
    if len(args) != 1:
        raise InputError("roles needs COMPOSE")
    roles = release_roles()
    builders = image_builders(args[0])
    problems = [f"images/{folder} is built by compose ({', '.join(services)}) but is not a "
                "role in build/check_images_lock.py"
                for folder, services in sorted(builders.items()) if folder not in roles.values()]
    for role in roles.values():
        services = builders.get(role, [])
        if len(services) != 1:
            problems.append(f"the {role} image must be built by exactly one compose service, "
                            f"not {len(services)} ({', '.join(services) or 'none'})")
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        return 1
    for variable, role in roles.items():
        print(role, variable, builders[role][0])
    return 0


IMAGE_LINE = re.compile(r"^\s+image:\s*(.*?)\s*$")
OWN_IMAGE = re.compile(r"^\$\{([A-Z][A-Z0-9_]*):\?[^}]*\}$")
PINNED = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")


def cmd_vendor_images(args: list[str]) -> int:
    """The images the stack runs besides its own, which the container suite never pulls
    (tests/container/compose_harness.py): release.sh fetches them for each platform it tests.
    With the containerd image store, an image held for one platform is "found but does not
    provide" another, so the 1.0.0 dry run of 2026-11-27 failed its amd64 smoke test on qdrant.
    Every `image:` line of the file counts, in services and in x- blocks that services merge
    alike. An own image is a role variable of check_images_lock.py; anything else, unpinned or
    unknown, is refused rather than skipped."""
    if len(args) != 1:
        raise InputError("vendor-images needs COMPOSE")
    try:
        lines = Path(args[0]).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise InputError(f"cannot read {args[0]}: {exc}") from None
    roles = release_roles()
    found: list[str] = []
    problems: list[str] = []
    for number, line in enumerate(lines, 1):
        match = IMAGE_LINE.match(line)
        if not match:
            continue
        value = match.group(1)
        own = OWN_IMAGE.match(value)
        if own:
            if own.group(1) not in roles:
                problems.append(f"line {number}: {own.group(1)} is not an own-image variable")
        elif PINNED.match(value):
            if value not in found:
                found.append(value)
        else:
            problems.append(f"line {number}: {value!r} is not pinned as NAME:TAG@sha256:<64 hex>")
    if problems or not found:
        for problem in problems or [f"{args[0]} names no vendor image"]:
            print(f"error: {problem}", file=sys.stderr)
        return 1
    for value in found:
        print(value)
    return 0


def cmd_strip_devices(args: list[str]) -> int:
    """docker export adds the container runtime's character devices (dev/null, dev/random,
    dev/urandom, dev/zero), which only root may create, so a non-root `tar -xf` of the export
    fails (the 1.0.0 dry run, 2026-11-25). Drop them by entry type: a pattern made from a name
    could also drop a directory or another file (review pr113 r1). Every other member is copied
    as it is, a regular file under dev/ included."""
    if len(args) != 2:
        raise InputError("strip-devices takes IN and OUT")
    src, dst = args
    dropped: set[str] = set()
    try:
        with tarfile.open(src, "r:") as tin, \
                tarfile.open(dst, "w:", format=tarfile.PAX_FORMAT) as tout:
            for member in tin:
                if member.ischr() or member.isblk():
                    dropped.add(member.name)
                    continue
                if member.islnk() and member.linkname in dropped:
                    dropped.add(member.name)
                    continue
                tout.addfile(member, tin.extractfile(member) if member.isreg() else None)
        # tarfile ends its loop without an error at a damaged header after the first member,
        # and at a cut on a member boundary (review pr113 r2; bsdtar lists both with exit 0):
        # what follows the last member must be the end-of-archive marker, two zero blocks at
        # least, and nothing but zeros.
        zeros = 0
        with open(src, "rb") as raw:
            raw.seek(tin.offset)
            while chunk := raw.read(1 << 20):
                if chunk.strip(b"\0"):
                    raise InputError(f"{src} has data after its last readable member")
                zeros += len(chunk)
        if zeros < 2 * tarfile.BLOCKSIZE:
            raise InputError(f"{src} ends without the end-of-archive marker (cut short)")
    except (OSError, tarfile.TarError) as exc:
        raise InputError(f"{src} cannot be copied as a tar: {exc}") from None
    print(len(dropped))
    return 0


# build/gitleaks-allow.lock: "<role> <rule> <path in the image>:<line> sha256=<the file's hash>".
ALLOW_LINE = re.compile(r"(?P<role>[a-z][a-z0-9-]*) (?P<rule>[A-Za-z0-9][A-Za-z0-9_.-]*) "
                        r"(?P<path>[^\s:]+):(?P<line>[1-9][0-9]*) sha256=(?P<sha>[0-9a-f]{64})")


def read_allow_lock(path: str) -> list[dict]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"cannot read {path}: {exc}") from None
    entries = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = ALLOW_LINE.fullmatch(line)
        parts = match["path"].split("/") if match else []
        if not match or match["path"].startswith("/") or "" in parts or "." in parts or ".." in parts:
            raise InputError(f"{path}:{number}: not '<role> <rule> <path>:<line> sha256=<hex>' "
                             "with a relative path")
        entries.append({"role": match["role"], "rule": match["rule"], "path": match["path"],
                        "line": int(match["line"]), "sha256": match["sha"], "used": False})
    return entries


def file_sha256(root: Path, rel: str) -> str | None:
    """The hash of the regular file ROOT/REL, or None when it is a link, is missing or lies
    outside ROOT (no component of REL may be a link)."""
    here = root
    for part in rel.split("/"):
        here = here / part
        if here.is_symlink():
            return None
    if not here.is_file():
        return None
    digest = hashlib.sha256()
    with open(here, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cmd_gitleaks_allow(args: list[str]) -> int:
    if len(args) != 4:
        raise InputError("gitleaks-allow needs REPORT ROOT ROLE LOCK")
    report, root, role, lock = args
    findings = load_json(report)
    if not isinstance(findings, list):
        raise InputError(f"{report}: not a gitleaks JSON report")
    root_real = Path(os.path.realpath(root))
    entries = [e for e in read_allow_lock(lock) if e["role"] == role]
    refused = accepted = 0
    for finding in findings:
        if not isinstance(finding, dict):
            raise InputError(f"{report}: a finding is not an object")
        rule, line = str(finding.get("RuleID", "?")), finding.get("StartLine")
        file_real = Path(os.path.realpath(str(finding.get("File", ""))))
        try:
            rel = file_real.relative_to(root_real).as_posix()
        except ValueError:
            rel = None
        entry = next((e for e in entries if rel is not None and (e["rule"], e["path"], e["line"])
                      == (rule, rel, line)), None)
        if entry is not None and file_sha256(root_real, rel) == entry["sha256"]:
            entry["used"] = True
            accepted += 1
            continue
        refused += 1
        where = rel if rel is not None else "(a file outside the scanned filesystem)"
        why = ("its file's SHA-256 is not the pinned one" if entry is not None
               else "no entry in the allow list")
        print(f"finding: {rule!r} {where!r}:{line} ({why})")
    unused = [e for e in entries if not e["used"]]
    for e in unused:
        print(f"allow-list entry matched nothing: {e['rule']!r} {e['path']!r}:{e['line']}")
    print(f"{role}: {len(findings)} finding(s), {accepted} accepted by the allow list, "
          f"{refused} refused, {len(unused)} allow-list entr{'y' if len(unused) == 1 else 'ies'} "
          "unused")
    return 1 if refused or unused else 0


# build/placeholder-allow.lock: one "list sha256=<hash of placeholders.txt>" line, one
# "patterns sha256=<hash of the pattern files release.sh builds from it>" line, then
# "<role> <platform or any> <mode>:<pattern>[,<pattern>...] <path in the image> sha256=<hash>",
# the hash as placeholder_sha256 takes it.
PLACEHOLDER_HEAD_LINE = re.compile(r"(?P<what>list|patterns) sha256=(?P<sha>[0-9a-f]{64})")
PLACEHOLDER_LINE = re.compile(r"(?P<role>[a-z][a-z0-9-]*) (?P<arch>[a-z][a-z0-9]*) "
                              r"(?P<mode>F|E|iE):(?P<patterns>[1-9][0-9]*(?:,[1-9][0-9]*)*) "
                              r"(?P<path>\S+) sha256=(?P<sha>[0-9a-f]{64})")
PLACEHOLDER_HIT = re.compile(r"(?P<mode>F|E|iE)\t(?P<pattern>[1-9][0-9]*)\t(?P<file>.+)")


def read_placeholder_lock(path: str) -> tuple[dict[str, str], list[dict]]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"cannot read {path}: {exc}") from None
    heads: dict[str, str] = {}
    entries, seen = [], set()
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        head = PLACEHOLDER_HEAD_LINE.fullmatch(line)
        if head:
            if head["what"] in heads:
                raise InputError(f"{path}:{number}: a second '{head['what']} sha256=' line")
            heads[head["what"]] = head["sha"]
            continue
        match = PLACEHOLDER_LINE.fullmatch(line)
        parts = match["path"].split("/") if match else []
        if not match or match["path"].startswith("/") or "" in parts or "." in parts or ".." in parts:
            raise InputError(f"{path}:{number}: not '<role> <platform|any> <mode>:<patterns> "
                             "<path> sha256=<hex>' with a relative path")
        patterns = tuple(sorted({int(p) for p in match["patterns"].split(",")}))
        key = (match["role"], match["arch"], match["mode"], match["path"], match["sha"])
        if key in seen:
            raise InputError(f"{path}:{number}: the same hit is listed twice")
        seen.add(key)
        entries.append({"role": match["role"], "arch": match["arch"], "mode": match["mode"],
                        "patterns": patterns, "path": match["path"], "sha256": match["sha"],
                        "used": False})
    for what in ("list", "patterns"):
        if what not in heads:
            raise InputError(f"{path}: no '{what} sha256=<hash>' line")
    return heads, entries


def placeholder_sha256(root: Path, rel: str) -> str | None:
    """file_sha256, except that a timestamp-checked .pyc (flags word 0) is hashed with its
    source-mtime field (bytes 8-11) set to zero: pip stamps the install time into every .py,
    so that field changes with each build while the compiled code does not (1.0.0 dry run of
    2026-11-26: amd64 and arm64 .pyc files differed in those 4 bytes only)."""
    sha = file_sha256(root, rel)
    if sha is None or not rel.endswith(".pyc"):
        return sha
    data = (root / rel).read_bytes()
    if len(data) < 16 or data[2:4] != b"\r\n" or data[4:8] != b"\0\0\0\0":
        return sha
    return hashlib.sha256(data[:8] + b"\0\0\0\0" + data[12:]).hexdigest()


def placeholder_heads_match(heads: dict[str, str], lock: str, placeholder_list: str,
                            patterns_file: str) -> bool:
    for what, given in (("list", placeholder_list), ("patterns", patterns_file)):
        try:
            sha = file_sha256(Path(given).parent, Path(given).name)
        except OSError as exc:
            raise InputError(f"cannot read {given}: {exc}") from None
        if sha != heads[what]:
            print(f"the placeholder {what} is not the one {Path(lock).name} was read against "
                  f"(its SHA-256 is {sha}): every hit must be read again")
            return False
    return True


def cmd_placeholder_lock(args: list[str]) -> int:
    if len(args) != 3:
        raise InputError("placeholder-lock needs LOCK LIST PATTERNS")
    heads, _ = read_placeholder_lock(args[0])
    return 0 if placeholder_heads_match(heads, *args) else 1


def cmd_placeholder_allow(args: list[str]) -> int:
    if len(args) != 7:
        raise InputError("placeholder-allow needs HITS ROOT ROLE ARCH LOCK LIST PATTERNS")
    hits_path, root, role, arch, lock, placeholder_list, patterns_file = args
    heads, entries = read_placeholder_lock(lock)
    if not placeholder_heads_match(heads, lock, placeholder_list, patterns_file):
        return 1
    try:
        text = Path(hits_path).read_bytes().decode("utf-8", "surrogateescape")
        # Lines end at \n only: a file name may hold \r or another of splitlines()' breaks.
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
    except OSError as exc:
        raise InputError(f"cannot read {hits_path}: {exc}") from None
    root_real = Path(os.path.realpath(root))
    hits: dict[tuple[str, str], set[int]] = {}
    for number, line in enumerate(lines, 1):
        match = PLACEHOLDER_HIT.fullmatch(line)
        if not match:
            raise InputError(f"{hits_path}:{number}: not 'MODE<tab>PATTERN<tab>FILE'")
        hits.setdefault((match["mode"], match["file"]), set()).add(int(match["pattern"]))
    entries = [e for e in entries if e["role"] == role and e["arch"] in ("any", arch)]
    refused = accepted = 0
    for (mode, file), found in sorted(hits.items()):
        file_real = Path(os.path.realpath(file))
        try:
            rel = file_real.relative_to(root_real).as_posix()
        except ValueError:
            rel = None
        patterns = tuple(sorted(found))
        named = ",".join(map(str, patterns))
        candidates = [e for e in entries
                      if rel is not None and (e["mode"], e["path"]) == (mode, rel)]
        sha = placeholder_sha256(root_real, rel) if candidates else None
        entry = next((e for e in candidates
                      if e["patterns"] == patterns and e["sha256"] == sha), None)
        if entry is not None:
            entry["used"] = True
            accepted += 1
            continue
        refused += 1
        where = repr(rel) if rel is not None else "(a file outside the scanned filesystem)"
        if not candidates:
            why = "no entry in the allow list"
        elif not any(e["sha256"] == sha for e in candidates):
            why = "its file's SHA-256 is not the pinned one"
        else:
            why = "the allow list names other patterns for it"
        print(f"placeholder value in {role} ({arch}): {where} {mode}:{named} ({why})")
    unused = [e for e in entries if not e["used"]]
    for e in unused:
        print(f"allow-list entry matched nothing in {role} ({arch}): {e['mode']}:"
              f"{','.join(map(str, e['patterns']))} {e['path']!r}")
    print(f"{role} ({arch}): {len(hits)} hit(s), {accepted} accepted by the allow list, "
          f"{refused} refused, {len(unused)} allow-list entr{'y' if len(unused) == 1 else 'ies'} "
          "unused")
    return 1 if refused or unused else 0


COMMANDS = {"digests": cmd_digests, "state": cmd_state, "sha256": cmd_sha256,
            "sums": cmd_sums, "changelog": cmd_changelog,
            "trivy-verdict": cmd_trivy_verdict, "sbom-check": cmd_sbom_check,
            "licences": cmd_licences, "junit-passed": cmd_junit_passed,
            "manifest-digest": cmd_manifest_digest, "docker-login": cmd_docker_login,
            "roles": cmd_roles, "vendor-images": cmd_vendor_images,
            "strip-devices": cmd_strip_devices,
            "gitleaks-allow": cmd_gitleaks_allow, "placeholder-allow": cmd_placeholder_allow,
            "placeholder-lock": cmd_placeholder_lock}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] not in COMMANDS:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        return COMMANDS[args[0]](args[1:])
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
