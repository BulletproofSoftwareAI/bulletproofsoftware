"""The CI workflow's one job, `offline`, and where it runs.

The owner's ruling of 2026-11-18: while GitHub refuses GitHub-hosted jobs for the org, the
required check `offline` may run on his self-hosted runner. These things must hold, and this
file pins them as text (the test venv has no YAML parser):

- the job keeps its name, `offline`: branch protection requires a check of that name;
- code from outside this repository never runs on the owner's machine: only a push, or a pull
  request whose head repository is positively this repository, may use the repository variable;
  a fork, a cross-repository head and a deleted (null) head repository all get GitHub-hosted.
  The `runs-on` expression is read from the file and evaluated below over those cases;
- the job is never skipped and never green without its tests: there is no `if` and no
  `continue-on-error` anywhere in the file, at any indentation, quoted or not (a skipped
  required check counts as passed);
- the workflow fires only on a push to main and a pull request to main, asks for
  `contents: read` once and nowhere else, and checks out without persisting the token.

Without the repository variable BP_RUNNER_LINUX_SUDO the job runs GitHub-hosted, as before.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"

RUNS_ON = ("    runs-on: ${{ (github.event_name != 'pull_request' || "
           "github.event.pull_request.head.repo.full_name == github.repository) && "
           "vars.BP_RUNNER_LINUX_SUDO || 'ubuntu-latest' }}")

CHECKOUT = ["      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4",
            "        with:",
            "          persist-credentials: false"]

TESTS_STEP = ["      - name: Tests",
              "        # Blocking: the offline suite needs no services, so a failure is a real failure.",
              "        # ci_two_groups.sh only gives the job's user the second group that the "
              "group-enforcement",
              "        # tests demand (the owner's runner user has one); with two groups it is a "
              "plain exec.",
              "        # -rs prints every skipped test's reason: the tests that need the pinned "
              "Claude Code",
              "        # (tests/unit/test_personal_hooks.py) are skipped here, which has no copy "
              "of it.",
              "        run: |",
              '          sh build/ci_two_groups.sh python -m pytest -q -rs -m "not container"']

# A key that could skip the job or a step, or let a failure pass: plain, single- or
# double-quoted, in block or flow style. Not anchored to an indentation on purpose.
BANNED_KEY = re.compile(r"""(?<![\w.-])(['"]?)(if|continue-on-error)\1\s*:""")


def text() -> str:
    return CI.read_text(encoding="utf-8")


def job_section(src: str, job: str = "offline") -> list[str]:
    """Every line from `  <job>:` to the next jobs-level or top-level key, or end of file.

    Only a line whose first non-space character is not `#` and which is indented zero or two
    spaces ends the section. Blank lines, whitespace-only lines and comments at any
    indentation never end it, so nothing placed after them can hide from the checks.
    """
    lines = src.splitlines()
    start = lines.index(f"  {job}:")
    section = []
    for line in lines[start + 1:]:
        if re.match(r"^(?:  )?[^\s#]", line):
            break
        section.append(line)
    return section


def banned_keys(lines: list[str]) -> list[str]:
    return [line for line in lines if BANNED_KEY.search(line)]


# ---------------------------------------------------------------------------------------
# A tiny evaluator for GitHub's expression syntax: string literals, true/false/null,
# context lookups (a missing property is null), `!`, `==`, `!=`, `&&`, `||` and parentheses.
# `a && b` yields b when a is truthy, else a; `a || b` yields a when a is truthy, else b.
# null, false, 0, NaN and '' are falsy. `==` compares strings case-insensitively and coerces
# mixed types to numbers (null is 0, a non-numeric string is NaN), as GitHub documents.

_TOKEN = re.compile(r"""\s*(?:(?P<str>'(?:[^']|'')*')|(?P<op>&&|\|\||==|!=|!|\(|\))"""
                    r"""|(?P<word>[A-Za-z_][A-Za-z0-9_.-]*))""")


def _tokens(expr: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    while expr[pos:].strip():
        m = _TOKEN.match(expr, pos)
        if not m:
            raise ValueError(f"cannot read the expression at {expr[pos:]!r}")
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


def _parse(expr: str):
    toks = _tokens(expr)
    pos = 0

    def peek():
        return toks[pos][1] if pos < len(toks) else None

    def take():
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def p_or():
        node = p_and()
        while peek() == "||":
            take()
            node = ("||", node, p_and())
        return node

    def p_and():
        node = p_eq()
        while peek() == "&&":
            take()
            node = ("&&", node, p_eq())
        return node

    def p_eq():
        node = p_not()
        while peek() in ("==", "!="):
            op = take()[1]
            node = (op, node, p_not())
        return node

    def p_not():
        if peek() == "!":
            take()
            return ("!", p_not())
        return p_primary()

    def p_primary():
        if pos >= len(toks):
            raise ValueError("the expression ends early")
        kind, value = take()
        if value == "(" and kind == "op":
            node = p_or()
            if peek() != ")":
                raise ValueError("unbalanced parentheses")
            take()
            return node
        if kind == "str":
            return ("lit", value[1:-1].replace("''", "'"))
        if kind == "word":
            literals = {"true": True, "false": False, "null": None}
            return ("lit", literals[value]) if value in literals else ("ctx", value)
        raise ValueError(f"unexpected {value!r}")

    node = p_or()
    if pos != len(toks):
        raise ValueError(f"trailing tokens: {toks[pos:]}")
    return node


def _truthy(value) -> bool:
    if isinstance(value, float) and math.isnan(value):
        return False
    return value not in (None, False, 0, "")


def _number(value) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip()) if value.strip() else 0.0
        except ValueError:
            return math.nan
    return math.nan


def _equal(a, b) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.casefold() == b.casefold()
    if type(a) is type(b) and not isinstance(a, (int, float)):
        return a == b
    return _number(a) == _number(b)


def evaluate(expr: str, contexts: dict):
    def lookup(path: str):
        value = contexts
        for part in path.split("."):
            if not isinstance(value, dict) or part not in value:
                return None
            value = value[part]
        return value

    def ev(node):
        op = node[0]
        if op == "lit":
            return node[1]
        if op == "ctx":
            return lookup(node[1])
        if op == "!":
            return not _truthy(ev(node[1]))
        if op == "&&":
            left = ev(node[1])
            return ev(node[2]) if _truthy(left) else left
        if op == "||":
            left = ev(node[1])
            return left if _truthy(left) else ev(node[2])
        if op == "==":
            return _equal(ev(node[1]), ev(node[2]))
        if op == "!=":
            return not _equal(ev(node[1]), ev(node[2]))
        raise AssertionError(op)

    return ev(_parse(expr))


def runs_on_expression() -> str:
    """The expression inside `${{ }}` on the file's own `runs-on:` line."""
    lines = [line for line in job_section(text()) if line.lstrip().startswith("runs-on:")]
    assert len(lines) == 1, lines
    m = re.fullmatch(r"\s*runs-on:\s*\$\{\{(.*)\}\}\s*", lines[0])
    assert m, lines[0]
    return m.group(1)


REPO = "BulletproofSoftwareAI/bulletproofsoftware"
LABEL = "bp-linux-sudo"


def _pr(head_repo):
    return {"pull_request": {"head": {"repo": head_repo}}}


EVENTS = {
    "push to main": ("push", {"ref": "refs/heads/main"}),
    "same-repository pull request": ("pull_request", _pr({"full_name": REPO, "fork": False})),
    "fork pull request": ("pull_request", _pr({"full_name": "someone/bulletproofsoftware",
                                                "fork": True})),
    # Only if this repository were itself a fork: the parent's pull requests say fork: false.
    "cross-repository head with fork false": (
        "pull_request", _pr({"full_name": "upstream/bulletproofsoftware", "fork": False})),
    "pull request whose head repository is null": ("pull_request", _pr(None)),
}

VARIABLE = {"set": {"BP_RUNNER_LINUX_SUDO": LABEL}, "unset": {}, "empty": {"BP_RUNNER_LINUX_SUDO": ""}}

# What the job must run on. Only a push or a pull request whose head repository is positively
# this repository may use the variable; anything that cannot be attributed to this repository,
# a null head repository included, fails closed to GitHub-hosted.
EXPECTED = {
    ("push to main", "set"): LABEL,
    ("same-repository pull request", "set"): LABEL,
}


@pytest.mark.parametrize("variable", sorted(VARIABLE))
@pytest.mark.parametrize("event", sorted(EVENTS))
def test_runs_on_evaluates_to_the_owners_runner_only_for_this_repositorys_code(event, variable):
    event_name, payload = EVENTS[event]
    contexts = {"github": {"event_name": event_name, "repository": REPO, "event": payload},
                "vars": VARIABLE[variable]}
    expected = EXPECTED.get((event, variable), "ubuntu-latest")
    assert evaluate(runs_on_expression(), contexts) == expected


@pytest.mark.parametrize("expr, contexts, expected", [
    ("null && 'a'", {}, None),
    ("'' || 'b'", {}, "b"),
    ("'a' && 'b' || 'c'", {}, "b"),
    ("false || x.y.z || 'd'", {}, "d"),
    ("x.y == 'ABC'", {"x": {"y": "abc"}}, True),
    ("x.y == 'abc'", {}, False),
    ("!(x.y != 'q')", {"x": {"y": "q"}}, True),
    ("'it''s'", {}, "it's"),
    # The round-1 expression lets a null head repository through to the variable.
    ("(github.event_name == 'pull_request' && github.event.pull_request.head.repo.fork)"
     " && 'ubuntu-latest' || vars.V || 'ubuntu-latest'",
     {"github": {"event_name": "pull_request", "event": _pr(None)}, "vars": {"V": "self"}},
     "self"),
])
def test_the_evaluator_follows_githubs_rules(expr, contexts, expected):
    assert evaluate(expr, contexts) == expected


def test_the_evaluator_refuses_what_it_cannot_read():
    for bad in ("a &&", "(a", "a ) b", "a + b", "a ?? b"):
        with pytest.raises(ValueError):
            evaluate(bad, {})


# ---------------------------------------------------------------------------------------

def test_the_one_job_is_named_offline():
    jobs = re.findall(r"^  ([A-Za-z0-9_-]+):\s*$", text().split("\njobs:\n", 1)[1], re.M)
    assert jobs == ["offline"], jobs


def test_offline_runs_on_the_owners_runner_except_for_outside_code():
    section = job_section(text())
    assert [line for line in section if line.lstrip().startswith("runs-on:")] == [RUNS_ON], section


@pytest.mark.parametrize("hide", ["  ", "", "  # a note", "# a note", "      # a note", "   "])
def test_the_job_section_reaches_past_blank_and_comment_lines(hide):
    src = ("jobs:\n  offline:\n    runs-on: x\n" + hide + "\n"
           "    if: ${{ !github.event.pull_request.head.repo.fork }}\n"
           "  other:\n    if: elsewhere\n")
    section = job_section(src)
    assert "    if: ${{ !github.event.pull_request.head.repo.fork }}" in section
    assert "  other:" not in section and "    if: elsewhere" not in section
    assert banned_keys(section)


@pytest.mark.parametrize("line", [
    "    if: false", "        if: ${{ false }}", "    'if': false", '    "if": false',
    "    if : false", "      - { name: Tests, if: false, run: true }",
    "    continue-on-error: true", "        continue-on-error: true",
    "    'continue-on-error': true", '    "continue-on-error": true',
])
def test_a_banned_key_is_seen_at_any_indentation_and_quoting(line):
    assert banned_keys([line]) == [line]


def test_offline_is_never_skipped_and_never_green_without_its_tests():
    section = job_section(text())
    assert banned_keys(section) == [], banned_keys(section)
    # The whole file too: one job, and a YAML anchor defined elsewhere could carry a key in.
    assert banned_keys(text().splitlines()) == [], banned_keys(text().splitlines())
    assert section[-len(TESTS_STEP):] == TESTS_STEP, section


def test_the_workflow_fires_only_on_push_and_pull_request_to_main():
    top = re.findall(r"^([^\s#][^:]*):", text(), re.M)
    assert top == ["name", "on", "permissions", "jobs"], top
    assert "\non:\n  push: { branches: [main] }\n  pull_request: { branches: [main] }\npermissions:\n" \
        in text()
    assert "pull_request_target" not in text() and "workflow_run" not in text()


def test_the_workflow_asks_for_read_only_contents_once():
    assert text().count("permissions") == 1
    assert "\npermissions:\n  contents: read\njobs:\n" in text()


def test_checkout_does_not_persist_the_token():
    section = job_section(text())
    start = section.index(CHECKOUT[0])
    assert section[start:start + len(CHECKOUT)] == CHECKOUT, section[start:start + 4]
    assert text().count("actions/checkout@") == 1
    assert "git push" not in text()
