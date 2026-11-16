"""Task 2.10: first-start step 90 makes Qdrant's process_knowledge collection.

process-knowledge-mcp is a stdio MCP server that Claude Code starts in -workspace
(Milestone 4); it has no container, relay or route of its own (plan Task 2.10, the design's
container table, plan Revision 8). Its install in -workspace waits for the component release
that reads Qdrant's key from a file and ships a verified offline model, so the server itself
is not in an image yet. What this build delivers is its store: the collection v1.0.4's
server.py and ingest.py read and fill (384-dimension vectors, the size of its default model
sentence-transformers/all-MiniLM-L6-v2, Cosine distance, keyword indexes on id and domain),
made once by firststart-stores/90-process-knowledge-collection.sh and checked on every later
start by its .check.

Qdrant is read through a throwaway firststart container (Task 2.1) with the key firststart
mounts; the key is read into that process only and never printed.
"""

from __future__ import annotations

import json

import pytest

pytestmark = pytest.mark.container

COLLECTION = "process_knowledge"

# Runs in a throwaway firststart container with `python3 -I -c`: prints the collection's
# vector size, distance, payload index types and points count as JSON, or why not.
DESCRIBE = r'''
import http.client, json, sys
with open("/secrets/firststart/qdrant-api-key") as f:
    key = f.read().strip()
c = http.client.HTTPConnection("qdrant", 6333, timeout=10)
c.request("GET", "/collections/" + sys.argv[1], headers={"api-key": key})
r = c.getresponse()
body = r.read()
key = None
if r.status != 200:
    raise SystemExit(f"GET /collections/{sys.argv[1]} answered {r.status}")
result = json.loads(body)["result"]
vectors = result["config"]["params"]["vectors"]
print(json.dumps({"size": vectors["size"], "distance": vectors["distance"],
                  "indexes": {k: v["data_type"] for k, v in result["payload_schema"].items()},
                  "points": result.get("points_count")}))
'''


def describe(stack) -> dict:
    proc = stack.run("firststart", ["-I", "-c", DESCRIBE, COLLECTION],
                     entrypoint="/usr/bin/python3")
    assert proc.returncode == 0, proc.stderr[-1000:]
    return json.loads(proc.stdout)


def first_start_log(stack) -> list[str]:
    proc = stack.run("firststart", ["-c", "cat /state/firststart/log"], entrypoint="/bin/sh")
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.splitlines()


def test_process_knowledge_collection_dims(stack):
    """The collection exists after the first start with the shape the server expects,
    and holds nothing yet: step 90 creates, it never writes points."""
    stack.wait_healthy()
    assert describe(stack) == {"size": 384, "distance": "Cosine",
                               "indexes": {"id": "keyword", "domain": "keyword"},
                               "points": 0}


def test_process_knowledge_step_runs_once_then_checks(stack):
    """A second `up` reruns firststart; step 90's .check passes, so the step is skipped and
    the collection is unchanged (not recreated)."""
    stack.wait_healthy()
    first = [line for line in first_start_log(stack) if " process-knowledge-collection " in line]
    assert [line.split()[2] for line in first] == ["start", "done"], first
    before = describe(stack)
    stack.up()
    assert stack.wait_exited("firststart") == 0, stack.logs("firststart")
    stack.wait_healthy()
    again = [line for line in first_start_log(stack) if " process-knowledge-collection " in line]
    assert [line.split()[2] for line in again] == ["start", "done", "skipped"], again
    assert describe(stack) == before
