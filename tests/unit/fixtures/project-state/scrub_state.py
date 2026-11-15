"""Scrub a real conductor-state.json into a repo fixture.

Kept: every top-level key; every value's type and shape; ISO timestamps; numbers,
booleans and null; status words from a fixed list; the nested keys of the fields the
project-state summary reads and of the two task and decision shapes (one level
into each item; deeper keys are replaced). Replaced:
every other string (neutral "Text N") and every other nested key ("field_N"). Phase
names become "Milestone <number>", the step name "Step name", the project name
"sample-project".

Usage: python3 -I scrub_state.py SRC DEST
"""
import json
import re
import sys

ISO = re.compile(r"^\d{4}-\d{2}-\d{2}([T ][0-9:.]+(Z|[+-]\d{2}:?\d{2})?)?$")
STATUS_WORDS = {"pass", "pending", "fail", "in_progress", "completed", "blocked", "failed",
                "partial", "skipped", "completed_unvalidated", "open", "resolved", "approved",
                "advisory", "blocking", "mixed", "skip", "dev", "STANDARD", "MAJOR", "MINOR",
                "TRIVIAL", "CRITICAL"}
# Fields whose nested keys are kept: the summary's fields, and the decision and task
# shapes the exporter must accept.
KEEP_NESTED = {"phases_planned", "current_phase", "current_step", "completed_tasks",
               "blocked_tasks", "failed_tasks", "verification_status", "open_decisions",
               "task_queue"}
counter = {"text": 0, "field": 0}


def fresh(kind: str) -> str:
    counter[kind] += 1
    return f"Text {counter[kind]}" if kind == "text" else f"field_{counter[kind]}"


def scrub(value, path):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            keep = not path or (path[0] in KEEP_NESTED and len(path) <= 2)
            key = k if keep else fresh("field")
            out[key] = scrub(v, path + [key])
        return out
    if isinstance(value, list):
        return [scrub(v, path + [i]) for i, v in enumerate(value)]
    if isinstance(value, str):
        if path == ["project_name"]:
            return "sample-project"
        if path == ["current_step", "name"]:
            return "Step name"
        if ISO.match(value) or value in STATUS_WORDS:
            return value
        return fresh("text")
    return value


def main():
    src, dest = sys.argv[1], sys.argv[2]
    with open(src, encoding="utf-8") as f:
        data = json.load(f)
    out = scrub(data, [])
    for item in out.get("phases_planned") or []:
        if isinstance(item, dict) and "number" in item:
            item["name"] = f"Milestone {item['number']}"
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2, ensure_ascii=True)
        f.write("\n")


main()
