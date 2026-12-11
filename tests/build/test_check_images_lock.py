"""build/check_images_lock.py: a release names every own image by digest, never by tag.

Offline: the lock files are temporary; the digests have the right shape and name
no real image.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BUILD = REPO_ROOT / "build"
sys.path.insert(0, str(BUILD))
import check_images_lock as cil  # noqa: E402

# The line of firststart's block in compose.yaml, with the anchor that restore-store-steps
# merges (Task 8.1, review 2, finding 1).
FIRSTSTART_LINE = r"\n  firststart:(?: &firststart)?\n"

DIGEST = "sha256:" + "0123456789abcdef" * 4
GOOD = {var: f"{cil.REGISTRY}{role}@{DIGEST}" for var, role in cil.ROLES.items()}
COMPOSE_MESSAGE = ("use --env-file images.lock for a release or --env-file dev.env "
                   "for a local build")


def write(tmp_path: Path, entries: dict[str, str], extra: str = "") -> Path:
    path = tmp_path / "images.lock"
    path.write_text("# written by the release build\n\n"
                    + "".join(f"{k}={v}\n" for k, v in entries.items()) + extra)
    return path


def test_a_digest_only_lock_passes(tmp_path):
    assert cil.main([str(write(tmp_path, GOOD))]) == 0


@pytest.mark.parametrize("value", [
    cil.REGISTRY + "init:dev",
    cil.REGISTRY + "init:1.0.0",
    cil.REGISTRY + "init",
    cil.REGISTRY + "init:1.0.0@" + DIGEST,          # tag plus digest: the tag is noise
    cil.REGISTRY + "init@sha256:abc",
    cil.REGISTRY + "init@sha256:" + "G" * 64,
    cil.REGISTRY + "init@sha512:" + "0" * 64,
    cil.REGISTRY + "front@" + DIGEST,                # another role's image
    "ghcr.io/someone-else/bulletproofsoftware-init@" + DIGEST,
    "docker.io/library/busybox@" + DIGEST,
])
def test_a_reference_that_is_not_the_roles_digest_fails(tmp_path, value, capsys):
    assert cil.main([str(write(tmp_path, {**GOOD, "BP_INIT_IMAGE": value}))]) == 1
    assert "BP_INIT_IMAGE" in capsys.readouterr().err


@pytest.mark.parametrize("missing", sorted(cil.ROLES))
def test_a_missing_image_fails(tmp_path, missing, capsys):
    entries = {k: v for k, v in GOOD.items() if k != missing}
    assert cil.main([str(write(tmp_path, entries))]) == 1
    assert f"{missing}: missing" in capsys.readouterr().err


@pytest.mark.parametrize("key", ["BP_NAME_PREFIX", "BP_FRONT_PORT", "COMPOSE_FILE"])
def test_any_other_key_fails(tmp_path, key):
    assert cil.main([str(write(tmp_path, {**GOOD, key: "dev"}))]) == 1


@pytest.mark.parametrize("extra", [
    "BP_INIT_IMAGE=" + cil.REGISTRY + "init:dev\n",   # a second value would win in compose
    "export BP_FRONT_PORT=8080\n",
    "BP_INIT_IMAGE = x\n",
    "junk line\n",
])
def test_a_malformed_or_duplicated_line_is_refused(tmp_path, extra):
    assert cil.main([str(write(tmp_path, GOOD, extra))]) == 2


def test_quoted_and_interpolated_values_fail(tmp_path):
    for value in (f'"{GOOD["BP_INIT_IMAGE"]}"', cil.REGISTRY + "init@${BP_DIGEST}"):
        assert cil.main([str(write(tmp_path, {**GOOD, "BP_INIT_IMAGE": value}))]) == 1


def test_missing_file_and_bad_arguments(tmp_path):
    assert cil.main([str(tmp_path / "absent.lock")]) == 2
    assert cil.main([]) == 2
    assert cil.main(["a", "b"]) == 2


def test_the_variables_match_compose_yaml():
    """The four variables are the ones compose.yaml reads, each on its own role: one
    required variable per image, with no default and nothing nested inside it."""
    text = (REPO_ROOT / "compose.yaml").read_text()
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("image: ${")]
    # firststart (Task 2.1, spec call 1) runs the init image, so BP_INIT_IMAGE is read a
    # second time, by the service right after init. Plan Revision 8: the -python-services
    # image is read once, in the x-python-service anchor (before the services) that every
    # Python service container merges. Task 4.1 (M4 slice S3): claude-install runs the
    # -workspace image, so BP_WORKSPACE_IMAGE is read a second time, by the service right after
    # project-state (M4 slice S8: the exporter's container, which carries that image's build:
    # key; it was named workspace). M4 slice S9: the terminal, workspace, after claude-install,
    # reads it a third time. Marc's ruling (6), 2026-11-20: judge-dir, between claude-install and
    # workspace, runs the init image, so BP_INIT_IMAGE is read once more there. No other
    # variable is ever shared.
    # Task 8.2: the tools profile's one-shots (bp backup, restore, doctor) run the init
    # image too, read once more in the x-bp-tool-base anchor (before the services) that
    # every one of them merges. The host-stores profile's relay (opt-in, gap 7a), right after
    # front, runs the init image's python3, so BP_INIT_IMAGE is read once more there.
    assert lines == [f"image: ${{{var}:?{COMPOSE_MESSAGE}}}"
                     for var in ("BP_PYTHON_SERVICES_IMAGE", "BP_INIT_IMAGE",
                                 "BP_NODE_SERVICES_IMAGE", "BP_INIT_IMAGE", "BP_INIT_IMAGE",
                                 "BP_WORKSPACE_IMAGE", "BP_WORKSPACE_IMAGE", "BP_INIT_IMAGE",
                                 "BP_WORKSPACE_IMAGE", "BP_FRONT_IMAGE", "BP_INIT_IMAGE")]
    tools = text.split("\nx-bp-tool-base: &bp-tool-base\n", 1)[1].split("\nx-bp-tool:", 1)[0]
    assert f"image: ${{BP_INIT_IMAGE:?{COMPOSE_MESSAGE}}}" in tools and "build:" not in tools
    # firststart's line carries the anchor restore-store-steps merges (Task 8.1, review 2).
    firststart = re.split(FIRSTSTART_LINE, text, maxsplit=1)[1].split("\n  postgres:\n", 1)[0]
    assert f"image: ${{BP_INIT_IMAGE:?{COMPOSE_MESSAGE}}}" in firststart
    assert "build:" not in firststart
    installer = text.split("\n  claude-install:\n", 1)[1].split("\n  front:\n", 1)[0]
    assert f"image: ${{BP_WORKSPACE_IMAGE:?{COMPOSE_MESSAGE}}}" in installer
    assert "build:" not in installer
    anchor = text.split("\nx-python-service: &python-service\n", 1)[1].split("\nservices:\n", 1)[0]
    assert f"image: ${{BP_PYTHON_SERVICES_IMAGE:?{COMPOSE_MESSAGE}}}" in anchor
    assert "build:" not in anchor
    # Task 2.2: the -node-services image, read once in the x-node-service anchor that
    # memory and memory-setup merge; memory builds it.
    anchor = text.split("\nx-node-service: &node-service\n", 1)[1].split("\nservices:\n", 1)[0]
    assert f"image: ${{BP_NODE_SERVICES_IMAGE:?{COMPOSE_MESSAGE}}}" in anchor
    assert "build:" not in anchor
    assert set(cil.ROLES) == {"BP_INIT_IMAGE", "BP_PYTHON_SERVICES_IMAGE", "BP_NODE_SERVICES_IMAGE",
                              "BP_WORKSPACE_IMAGE", "BP_FRONT_IMAGE"}
    for var, role in cil.ROLES.items():
        if var == "BP_PYTHON_SERVICES_IMAGE":
            # The role's one build: is its first container's, which merges the anchor.
            block = text.split("\n  event-router:\n", 1)[1].split("\n  project-state:\n", 1)[0]
            assert "    <<: *python-service\n" in block and f"context: images/{role}\n" in block
            assert text.count(f"context: images/{role}\n") == 1
            continue
        if var == "BP_INIT_IMAGE":
            # Task 8.2: the variable is read first in the x-bp-tool-base anchor, which
            # has no build: (asserted above). The role's one build: is init's own block.
            block = re.split(FIRSTSTART_LINE, text.split("\n  init:\n", 1)[1], maxsplit=1)[0]
            assert f"image: ${{{var}:?{COMPOSE_MESSAGE}}}" in block
            assert f"context: images/{role}\n" in block
            assert text.count(f"context: images/{role}\n") == 1
            continue
        if var == "BP_NODE_SERVICES_IMAGE":
            block = text.split("\n  memory:\n", 1)[1].split("\n  memory-setup:\n", 1)[0]
            assert "    <<: *node-service\n" in block and f"context: images/{role}\n" in block
            assert text.count(f"context: images/{role}\n") == 1
            continue
        block = text.split(f"image: ${{{var}:?", 1)[1].split("image:", 1)[0]
        assert f"context: images/{role}\n" in block, var


def test_dev_env_is_not_a_release_lock(capsys):
    """dev.env names the local :dev tags, so the release check must refuse it."""
    assert cil.main([str(REPO_ROOT / "dev.env")]) == 1
    err = capsys.readouterr().err
    for var in cil.ROLES:
        assert f"{var}: " in err, err
    assert err.count("a tag is not accepted") == len(cil.ROLES), err
