"""The backup table: one row per service, "<service> <kind> <target>" (etc/backup-table)."""

from __future__ import annotations

import re
from dataclasses import dataclass

TABLE = "/opt/bp/etc/backup-table"
KINDS = ("files", "sqlite", "pg-dump", "qdrant-snapshot", "none")
# Kinds whose volume is read and written as files by its owner; the others are stores,
# read and written over the network once the store runs.
FILE_KINDS = ("files", "sqlite")
STORE_KINDS = ("pg-dump", "qdrant-snapshot")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
NO_TARGET = "-"


class TableError(Exception):
    """The table cannot be used; the message names the line."""


@dataclass(frozen=True)
class Row:
    service: str
    kind: str
    target: str  # a volume name, or "-" when the service keeps nothing
    reason: str = ""  # kind "none" only: why it is not in the archive

    @property
    def saved(self) -> bool:
        return self.kind != "none"


def parse(text: str) -> list[Row]:
    """The rows, in file order. Refused: an unknown kind, a name outside
    ^[a-z0-9][a-z0-9-]*$, a service or a volume named twice, a saved row without a volume,
    a "none" row without a reason, a saved row with anything after its target."""
    rows: list[Row] = []
    services: set[str] = set()
    targets: set[str] = set()
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split(None, 3)
        if len(fields) < 3:
            raise TableError(f"line {number}: expected <service> <kind> <target>")
        service, kind, target = fields[:3]
        reason = fields[3].strip() if len(fields) == 4 else ""
        if not NAME.fullmatch(service):
            raise TableError(f"line {number}: invalid service name")
        if kind not in KINDS:
            raise TableError(f"line {number}: unknown kind for {service} "
                             f"(one of: {', '.join(KINDS)})")
        if target != NO_TARGET and not NAME.fullmatch(target):
            raise TableError(f"line {number}: invalid target for {service}")
        if service in services:
            raise TableError(f"line {number}: {service} has a row already")
        if target != NO_TARGET and target in targets:
            raise TableError(f"line {number}: the volume {target} has a row already")
        if kind == "none":
            if not reason:
                raise TableError(f"line {number}: a none row needs its reason ({service})")
        else:
            if target == NO_TARGET:
                raise TableError(f"line {number}: {service} is saved but names no volume")
            if reason:
                raise TableError(f"line {number}: unexpected text after the target of {service}")
        services.add(service)
        if target != NO_TARGET:
            targets.add(target)
        rows.append(Row(service, kind, target, reason))
    if not rows:
        raise TableError("the table has no row")
    return rows


def load(path: str = TABLE) -> list[Row]:
    try:
        with open(path, encoding="utf-8") as f:
            return parse(f.read())
    except OSError as exc:
        raise TableError(f"cannot read {path}: {exc.strerror or exc.__class__.__name__}") from None
    except UnicodeDecodeError:
        raise TableError(f"{path} is not UTF-8 text") from None


def row_for(rows: list[Row], service: str) -> Row:
    for row in rows:
        if row.service == service:
            return row
    raise TableError(f"no row for {service!r} in the backup table")
