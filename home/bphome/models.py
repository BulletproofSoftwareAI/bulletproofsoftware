"""The Ollama models this release needs, and which of them an Ollama lacks (Milestone 3
spec 2.5, "Required models"; open call 18).

Setup lists the models the user's Ollama has and, for each required one that is missing,
the exact ``ollama pull <model>`` line. A missing model does not block setup.

Each row of ``REQUIRED_MODELS`` is (component, model, source). The source says where the
name was read, ``<repo>@<commit>:<file>:<line> (<variable>)``: the component's own example
configuration, or its code default where the staged component has no example file, at the
commit ``components.lock`` pins. Read on 2026-11-17; memory's row again on 2026-11-18 at
the lock's v1.1.20 commit, whose staged tree has no example file (the merge of Milestone 2),
on 2026-11-20 at v1.1.22's (Task 3.4): the same name, at the same line; and on 2026-11-23
at v1.1.23's: the same name, now at line 432 (the time limits added above it); and again
on 2026-11-23 at v1.1.24's and v1.1.25's, on 2026-11-24 at v1.1.27's (W24), on
2026-11-28 at v1.1.28's, on 2026-12-01 at v1.1.29's, and on 2026-12-07 at v1.1.30's: the
same name at the same line; on 2026-12-09 at v1.1.31's: the same name, now at line 433 (the
AAB signer's import added above it); on 2026-12-23 at v3.1.0's: the same name, now at
line 486; on 2026-12-25 at v3.1.1's: the same name, now at line 489;
on 2026-12-26 at v3.3.1's: the same name, now at line 502; and on the same day at v3.4.0's:
the same name, now at line 503; on 2026-12-27 at v3.4.2's: the same name at the same line;
on 2026-12-30 at v3.5.1's: the same name, now at line 506; and on the same day at v3.6.0's:
the same name at the same line; on 2027-01-01 at v4.0.0's: the same name at the same line.
tests/unit/test_bphome_ollama.py pins each commit to the lock, so a lock bump fails until
the name has been read again at the new commit.

validation-gate's judge is not a row (Marc's ruling, 2026-11-20: "Any given user might have
different models in Ollama and should be able to select from what they have, not what I have
currently"). No model is assumed for it: the setup page offers the models the user's own Ollama
lists and stores the one picked (setupform.py, judge/model.json), and with none the judge is
`claude -p`. A model the user picks is never missing, so it has no pull line and no light.

Not built here: the spec's build test that stages both components and compares these
constants with the files' values. The two repositories are private and the offline check
cannot fetch them, so nothing in this checkout proves the names against the files; the
commit pin above is the guard until that test exists.
"""

from __future__ import annotations

from typing import Iterable

__all__ = ["REQUIRED_MODELS", "missing"]

REQUIRED_MODELS: tuple[tuple[str, str, str], ...] = (
    # memory's embedding model.
    ("memory", "nomic-embed-text",
     "bulletproof-memory@839f5a444b3b83b441179c8305ad6cb96ad1f11a:"
     "packages/mcp-server/src/index.ts:506 "
     "(EMBED_MODEL)"),
)


def _tagged(name: str) -> str:
    """The name with its tag: a name without one means ``:latest``. The tag is looked for
    after the last slash, so a registry's port is not taken for one."""
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def missing(found_names: Iterable[str],
            required: tuple[tuple[str, str, str], ...] = REQUIRED_MODELS,
            ) -> list[tuple[str, str, str]]:
    """The required models the found names do not cover, in the table's order, each as
    (component, model, "ollama pull <model>"). Names match exactly once both carry a tag,
    so ``x:latest`` satisfies ``x`` and another tag of the same model does not."""
    found = {_tagged(name) for name in found_names}
    return [(component, model, f"ollama pull {model}")
            for component, model, _source in required if _tagged(model) not in found]
