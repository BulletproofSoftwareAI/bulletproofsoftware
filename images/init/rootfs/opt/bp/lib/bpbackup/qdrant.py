"""The kind "qdrant-snapshot": every collection of the stack's Qdrant, through its API.

Saving: GET /collections, then for each collection one snapshot at a time: create it, fetch
it into the part's folder, delete it. Qdrant keeps snapshots in /qdrant/snapshots, which is
a tmpfs charged to the Qdrant container's memory (compose.yaml), so no two exist at once and
a snapshot found there before a collection's own is made, a killed backup's, is deleted
first and reported.

Putting back: each snapshot is uploaded to POST /collections/<name>/snapshots/upload with
priority=snapshot, which creates the collection or replaces an empty one (measured on the
pinned v1.20.0, 2026-11-18: both, with payloads and vectors back). Before the first upload
every collection in the part is checked: absent, or present with no point. Anything else
is refused and nothing is uploaded.

The API key is read through `secret firststart qdrant-api-key`, as lib/qdrant-collection
reads it: it travels through a pipe from the helper and in the request header, never an
argv, the environment, a log line or this module's output. It goes only to qdrant:6333
(ENDPOINT, a constant).
"""

from __future__ import annotations

import http.client
import json
import os
import re
import subprocess
import urllib.parse
from typing import Callable

from .layout import (CHUNK, COMPLETE, MODE_PART, BpError, Refused, is_temporary, open_regular,
                     write_atomic)

ENDPOINT = ("qdrant", 6333)
SOURCE = ("firststart", "qdrant-api-key")
SECRET_HELPER = "/opt/bp/lib/secret"
TIMEOUT_S = 60
# Making, sending or loading a large snapshot takes Qdrant a while.
SNAPSHOT_TIMEOUT_S = 1800
MAX_JSON = 4 * 1024 * 1024
INDEX = "collections"
SUFFIX = ".snapshot"
DONE_SUFFIX = ".done"
LOADING_SUFFIX = ".loading"
# A collection name bp can hold as a file name and send in a URL path.
COLLECTION = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,120}")
SNAPSHOT_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,250}")
BOUNDARY = "bp-snapshot-boundary-7MA4YWxkTrZu0gW"


def read_key(helper: str = SECRET_HELPER) -> str:
    """Qdrant's API key from firststart's copy, through the secret helper (which refuses a
    placeholder, a link or a loose mode). BpError carries the helper's exit code."""
    try:
        proc = subprocess.run([helper, *SOURCE], input="", capture_output=True, text=True,
                              timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BpError(f"cannot run the secret helper: {exc.__class__.__name__}", 5) from None
    if proc.returncode != 0:
        # The helper's stderr holds status or refusal lines only, never a value.
        raise BpError(proc.stderr.strip() or "the secret helper failed", proc.returncode)
    return proc.stdout.rstrip("\n")


class Client:
    """Requests to the stack's Qdrant. ``connect`` is replaced by the offline tests."""

    def __init__(self, key: str,
                 connect: Callable[[float], http.client.HTTPConnection] | None = None):
        self._key = key
        self._connect = connect or (lambda timeout: http.client.HTTPConnection(
            *ENDPOINT, timeout=timeout))

    def _open(self, method: str, path: str, body=None, headers: dict | None = None,
              timeout: float = TIMEOUT_S):
        conn = self._connect(timeout)
        try:
            conn.request(method, path, body=body, headers={"api-key": self._key,
                                                           **(headers or {})})
            return conn, conn.getresponse()
        except ValueError:
            conn.close()
            raise BpError("the API key cannot be sent in a header", 3) from None
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise BpError(f"cannot reach Qdrant at {ENDPOINT[0]}:{ENDPOINT[1]}: "
                          f"{exc.__class__.__name__}") from None

    @staticmethod
    def _answer(conn, resp, what: str) -> tuple[int, dict]:
        try:
            raw = resp.read(MAX_JSON + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise BpError(f"Qdrant's answer to {what} broke off: "
                          f"{exc.__class__.__name__}") from None
        finally:
            conn.close()
        try:
            answer = json.loads(raw) if len(raw) <= MAX_JSON else {}
        except ValueError:
            answer = {}
        return resp.status, answer if type(answer) is dict else {}

    def json(self, method: str, path: str, body: dict | None = None,
             timeout: float = TIMEOUT_S) -> tuple[int, dict]:
        """One JSON request: (status, the answer's object, {} when it is not one)."""
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        conn, resp = self._open(method, path, data, headers, timeout)
        return self._answer(conn, resp, f"{method} {path}")

    def download(self, path: str, dest: str) -> int:
        """GET ``path`` into the new file ``dest``; returns its size. The length Qdrant
        announces must be the length received."""
        conn, resp = self._open("GET", path, timeout=SNAPSHOT_TIMEOUT_S)
        try:
            if resp.status != 200:
                raise BpError(f"GET {path} answered {resp.status}")
            announced = resp.getheader("content-length")
            size = 0
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    size += len(chunk)
                out.flush()
                os.fchmod(out.fileno(), MODE_PART)
                os.fsync(out.fileno())
            if announced is not None and announced.isdigit() and int(announced) != size:
                raise BpError(f"GET {path} sent {size} bytes of the {announced} it announced")
            return size
        except (OSError, http.client.HTTPException) as exc:
            raise BpError(f"fetching {path} failed: {exc.__class__.__name__}") from None
        finally:
            conn.close()

    def upload(self, path: str, source: str) -> tuple[int, dict]:
        """POST the file ``source`` to ``path`` as the multipart field "snapshot"."""
        head = (f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"snapshot\"; "
                f"filename=\"upload.snapshot\"\r\nContent-Type: application/octet-stream\r\n"
                f"\r\n").encode()
        tail = f"\r\n--{BOUNDARY}--\r\n".encode()
        size = os.stat(source).st_size

        def body():
            yield head
            with open(source, "rb") as f:
                left = size
                while left:
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        raise BpError(f"{source} became shorter while it was sent")
                    left -= len(chunk)
                    yield chunk
            yield tail

        conn, resp = self._open(
            "POST", path, body(),
            {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
             "Content-Length": str(len(head) + size + len(tail))}, SNAPSHOT_TIMEOUT_S)
        return self._answer(conn, resp, "the upload")


def _quoted(name: str) -> str:
    return urllib.parse.quote(name, safe="")


def collections(client: Client) -> list[str]:
    status, answer = client.json("GET", "/collections")
    found = (answer.get("result") or {}).get("collections") if status == 200 else None
    if not isinstance(found, list):
        raise BpError(f"GET /collections answered {status} without a list of collections")
    names = []
    for entry in found:
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not COLLECTION.fullmatch(name):
            raise BpError("Qdrant has a collection whose name bp cannot hold as a file name "
                          "(letters, digits, '_', '.', '-'); nothing was saved")
        names.append(name)
    if len(set(n.lower() for n in names)) != len(names):
        raise BpError("Qdrant has two collections whose names differ only by case; nothing "
                      "was saved")
    return sorted(names)


def _snapshots(client: Client, collection: str) -> list[str]:
    status, answer = client.json("GET", f"/collections/{_quoted(collection)}/snapshots")
    found = answer.get("result") if status == 200 else None
    if not isinstance(found, list):
        raise BpError(f"listing the snapshots of {collection} answered {status}")
    names = [e.get("name") for e in found if isinstance(e, dict)]
    if not all(isinstance(n, str) and SNAPSHOT_NAME.fullmatch(n) for n in names):
        raise BpError(f"Qdrant lists a snapshot of {collection} with an unexpected name")
    return names


def _delete_snapshot(client: Client, collection: str, name: str) -> None:
    status, _ = client.json(
        "DELETE", f"/collections/{_quoted(collection)}/snapshots/{_quoted(name)}?wait=true",
        timeout=SNAPSHOT_TIMEOUT_S)
    if status not in (200, 404):
        raise BpError(f"deleting the snapshot of {collection} answered {status}; it still "
                      f"takes memory in the Qdrant container")


def export(client: Client, part: str, say: Callable[[str], None]) -> dict:
    """Save every collection as ``part``/<collection>.snapshot, then mark the part complete."""
    names = collections(client)
    total = 0
    # What a killed backup left in Qdrant's snapshot folder goes first, for every collection,
    # so that this run never holds more than its one snapshot there.
    for collection in names:
        for old in _snapshots(client, collection):
            _delete_snapshot(client, collection, old)
            say(f"removed an older snapshot of {collection} from Qdrant's snapshot folder")
    for collection in names:
        status, answer = client.json(
            "POST", f"/collections/{_quoted(collection)}/snapshots?wait=true", {},
            SNAPSHOT_TIMEOUT_S)
        name = (answer.get("result") or {}).get("name") if status == 200 else None
        if not isinstance(name, str) or not SNAPSHOT_NAME.fullmatch(name):
            raise BpError(f"creating the snapshot of {collection} answered {status}")
        tmp = os.path.join(part, f".{collection}{SUFFIX}.tmp.{os.getpid()}")
        try:
            try:
                size = client.download(
                    f"/collections/{_quoted(collection)}/snapshots/{_quoted(name)}", tmp)
            finally:
                _delete_snapshot(client, collection, name)
            os.replace(tmp, os.path.join(part, collection + SUFFIX))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        total += size
        say(f"saved the collection {collection} ({size} bytes)")
    write_atomic(part, INDEX, "".join(f"{n}\n" for n in names).encode())
    write_atomic(part, COMPLETE, b"")
    return {"collections": len(names), "bytes": total}


def part_collections(part: str) -> list[str]:
    """The collections a qdrant part holds, from its index; each has its snapshot file."""
    try:
        with open(os.path.join(part, INDEX), encoding="ascii") as f:
            names = f.read(MAX_JSON).split()
    except (OSError, UnicodeDecodeError):
        raise Refused("the archive's qdrant part has no readable list of collections") from None
    present = {n for n in os.listdir(part) if not is_temporary(n)}
    for name in names:
        if not COLLECTION.fullmatch(name):
            raise Refused("the archive's qdrant part names a collection bp does not accept")
        if name + SUFFIX not in present:
            raise Refused(f"the archive's qdrant part has no snapshot of {name}")
    if len(set(names)) != len(names):
        raise Refused("the archive's qdrant part names a collection twice")
    return names


def points(client: Client, collection: str) -> int | None:
    """How many points the collection holds; None when it does not exist."""
    status, _ = client.json("GET", f"/collections/{_quoted(collection)}")
    if status == 404:
        return None
    if status != 200:
        raise BpError(f"GET /collections/{collection} answered {status}")
    status, answer = client.json("POST", f"/collections/{_quoted(collection)}/points/count",
                                 {"exact": True})
    count = (answer.get("result") or {}).get("count") if status == 200 else None
    if not isinstance(count, int):
        raise BpError(f"counting the points of {collection} answered {status}")
    return count


def _loading_line(collection: str, sha256: str) -> str:
    return f"loading {collection} of {sha256}\n"


def restore(client: Client, part: str, say: Callable[[str], None], marks: str,
            prefix: str, sha256: str) -> dict:
    """Load every snapshot of ``part`` into Qdrant. The marks are ``marks``/<prefix>
    <collection>.loading and .done, outside the part, so no file of the archive can stand for
    one. Before an upload "loading <collection> of <archive sha256>" is written, after it the
    collection is marked done.

    A run killed and run again: a collection marked done is skipped. One this restore was
    loading is not checked for points and is uploaded again: Qdrant's recovery from a
    snapshot replaces the collection whole, and it was absent or empty when this restore
    began. A loading mark of another archive is refused. Every other collection must be
    absent or empty, checked for all before the first upload."""
    names = part_collections(part)
    todo = [n for n in names
            if not os.path.lexists(os.path.join(marks, prefix + n + DONE_SUFFIX))]
    again = []
    for collection in todo:
        loading = os.path.join(marks, prefix + collection + LOADING_SUFFIX)
        if os.path.lexists(loading):
            with os.fdopen(open_regular(loading), "rb") as f:
                said = f.read(512)
            if said != _loading_line(collection, sha256).encode():
                raise Refused(f"the Qdrant collection {collection} was being loaded by a "
                              f"restore of another archive; nothing was loaded")
            again.append(collection)
            continue
        count = points(client, collection)
        if count:
            raise Refused(f"the Qdrant collection {collection} already holds {count} points; "
                          f"restore only goes into a fresh store, and nothing was loaded")
    for collection in todo:
        if collection in again:
            say(f"loading {collection} again: a killed run of this restore was loading it")
        write_atomic(marks, prefix + collection + LOADING_SUFFIX,
                     _loading_line(collection, sha256).encode())
        status, answer = client.upload(
            f"/collections/{_quoted(collection)}/snapshots/upload?priority=snapshot&wait=true",
            os.path.join(part, collection + SUFFIX))
        if status != 200 or answer.get("result") is not True:
            raise BpError(f"loading the snapshot of {collection} answered {status}")
        write_atomic(marks, prefix + collection + DONE_SUFFIX, b"")
        os.unlink(os.path.join(marks, prefix + collection + LOADING_SUFFIX))
        say(f"loaded the collection {collection}")
    return {"collections": len(names), "loaded": len(todo)}
