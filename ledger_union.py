#!/usr/bin/env python3
"""Three-way union of one lifecycle bug-ledger file (tests/fixtures/lifecycle_bug_ledger/bugs/*.json).

Usage: python3 ledger_union.py BASE|- OURS THEIRS OUT [--strict-scalars] [--owners]

BASE, OURS and THEIRS are the merge-base, tip and member versions (git index
stages :1:, :2:, :3:); pass ``-`` for BASE on an add/add. Exit 0 writes the
merged ledger to OUT. Exit 1 writes nothing and prints one line per conflict:
``CONFLICT <json-path> base=<v> ours=<v> theirs=<v>``. Exit 2 is a usage or
parse error.

Field-wise rules, deterministic and idempotent:
- Objects: OURS' keys in OURS' order, then THEIRS' new keys in THEIRS' order.
- Lists: OURS' rows in OURS' order, then THEIRS' new rows in THEIRS' order.
  A row's identity is its whole canonical JSON value (ledger rows are strings
  or ints), so a row both sides added appears once. A row OURS removed since
  BASE stays removed. A row THEIRS removed that OURS still has is a conflict.
- Scalars: equal values merge. Otherwise a value only one side changed since
  BASE wins, and both sides changing it differently is a conflict. With
  ``--strict-scalars``, any difference between OURS and THEIRS is a conflict.
- Output: when the union equals OURS, OURS' bytes are written unchanged;
  otherwise the repo writer's format (scripts/lifecycle_ledger._dump:
  indent 2, ASCII, trailing newline).

``--owners`` merges an .apm/architecture/owners/*.json file instead:
- String lists (selectors, guards) are three-way: an entry either side removed
  since BASE stays removed; either side's additions are kept, OURS' order
  first, then THEIRS' additions. A member removal is honoured, not a conflict.
- Row lists are matched by their "id": OURS' rows in order, then THEIRS' new
  rows. A row one side removed stays removed; if the other side edited it,
  that is a delete/modify CONFLICT (a silent keep could resurrect a stale
  owner row for code that moved). Rows both sides kept merge field by field.
- Scalars as above: a one-sided change wins, two different changes fail.
- Output keeps OURS' bytes for every row whose value did not change (the files
  are hand-formatted); a changed or added row is written with its string lists
  inline when the line fits 100 columns, else one entry per line.

Python 3 standard library only: no apm_cli import, no network, no subprocess.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_MISSING = object()


class Conflict(Exception):
    """A field the union cannot decide."""


def _show(value: object) -> str:
    return "<absent>" if value is _MISSING else json.dumps(value, ensure_ascii=True, sort_keys=True)


def _key(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True)


def _same(a: object, b: object) -> bool:
    return a is b if _MISSING in (a, b) else _key(a) == _key(b)


class _Union:
    def __init__(self, strict_scalars: bool) -> None:
        self.strict = strict_scalars
        self.conflicts: list[str] = []

    def conflict(self, path: str, base: object, ours: object, theirs: object) -> None:
        self.conflicts.append(
            f"CONFLICT {path} base={_show(base)} ours={_show(ours)} theirs={_show(theirs)}"
        )

    def merge(self, path: str, base: object, ours: object, theirs: object) -> object:
        if isinstance(ours, dict) and isinstance(theirs, dict):
            return self._objects(path, base if isinstance(base, dict) else {}, ours, theirs)
        if isinstance(ours, list) and isinstance(theirs, list):
            return self._lists(path, base if isinstance(base, list) else [], ours, theirs)
        return self._scalar(path, base, ours, theirs)

    def _scalar(self, path: str, base: object, ours: object, theirs: object) -> object:
        if _same(ours, theirs):
            return ours
        if not self.strict:
            if _same(ours, base):
                return theirs
            if _same(theirs, base):
                return ours
        self.conflict(path, base, ours, theirs)
        return ours

    def _objects(self, path: str, base: dict, ours: dict, theirs: dict) -> dict:
        out: dict = {}
        keys = list(ours) + [key for key in theirs if key not in ours]
        for key in keys:
            at = f"{path}.{key}"
            b, o, t = base.get(key, _MISSING), ours.get(key, _MISSING), theirs.get(key, _MISSING)
            if o is _MISSING:
                if b is not _MISSING and not _same(t, b):
                    self.conflict(at, b, o, t)  # OURS removed a field THEIRS changed
                elif b is _MISSING:
                    out[key] = t  # THEIRS added it
                continue  # OURS removed it since BASE: it stays removed
            if t is _MISSING:
                if b is _MISSING:
                    out[key] = o  # OURS added it
                else:
                    self.conflict(at, b, o, t)  # THEIRS removed a field OURS has
                    out[key] = o
                continue
            out[key] = self.merge(at, _MISSING if b is _MISSING else b, o, t)
        return out

    def _lists(self, path: str, base: list, ours: list, theirs: list) -> list:
        base_keys = {_key(row) for row in base}
        ours_keys = [_key(row) for row in ours]
        theirs_keys = {_key(row) for row in theirs}
        for row, key in zip(ours, ours_keys):
            if key in base_keys and key not in theirs_keys:
                self.conflict(f"{path}[{_key(row)}]", row, row, _MISSING)
        out, seen = [], set()
        for row, key in zip(ours, ours_keys):
            if key not in seen:
                out.append(row)
                seen.add(key)
        for row in theirs:
            key = _key(row)
            if key not in seen and key not in base_keys:
                out.append(row)
                seen.add(key)
        return out


class _OwnersUnion(_Union):
    """Three-way union for an owners file: removals honoured, rows matched by id."""

    def _lists(self, path: str, base: list, ours: list, theirs: list) -> list:
        if any(isinstance(row, dict) and "id" in row for row in (*ours, *theirs)):
            return self._rows(path, base, ours, theirs)
        base_keys = {_key(x) for x in base}
        ours_keys = {_key(x) for x in ours}
        theirs_keys = {_key(x) for x in theirs}
        out, seen = [], set()
        for row in ours:
            key = _key(row)
            if (key in theirs_keys or key not in base_keys) and key not in seen:
                out.append(row)
                seen.add(key)
        for row in theirs:
            key = _key(row)
            if key not in base_keys and key not in ours_keys and key not in seen:
                out.append(row)
                seen.add(key)
        return out

    def _rows(self, path: str, base: list, ours: list, theirs: list) -> list:
        by_id = lambda rows: {row.get("id"): row for row in rows if isinstance(row, dict)}  # noqa: E731
        b, o, t = by_id(base), by_id(ours), by_id(theirs)
        out = []
        for row in ours:
            rid = row.get("id") if isinstance(row, dict) else None
            at = f"{path}[{rid}]"
            if rid in b and rid not in t:
                if not _same(row, b[rid]):
                    self.conflict(at, b[rid], row, _MISSING)  # delete/modify
                continue  # THEIRS removed it: honoured
            if rid in t:
                out.append(self.merge(at, b.get(rid, _MISSING), row, t[rid]))
            else:
                out.append(row)
        for row in theirs:
            rid = row.get("id") if isinstance(row, dict) else None
            if rid in o:
                continue
            if rid not in b:
                out.append(row)  # added by THEIRS
            elif not _same(row, b[rid]):
                self.conflict(f"{path}[{rid}]", b[rid], _MISSING, row)  # delete/modify
        return out


def _emit(value: object, indent: int, prefix: str = "", width: int = 100) -> str:
    pad = " " * indent
    if isinstance(value, dict):
        if not value:
            return prefix + "{}"
        lines = [prefix + "{"]
        items = list(value.items())
        for index, (key, item) in enumerate(items):
            comma = "," if index < len(items) - 1 else ""
            head = " " * (indent + 2) + json.dumps(key, ensure_ascii=False) + ": "
            lines.append(_emit(item, indent + 2, head, width) + comma)
        return "\n".join([*lines, pad + "}"])
    if isinstance(value, list):
        if not value:
            return prefix + "[]"
        if all(not isinstance(x, (dict, list)) for x in value):
            inline = prefix + "[" + ", ".join(json.dumps(x, ensure_ascii=False) for x in value) + "]"
            if len(inline) + 1 <= width:
                return inline
        lines = [prefix + "["]
        for index, item in enumerate(value):
            comma = "," if index < len(value) - 1 else ""
            lines.append(_emit(item, indent + 2, " " * (indent + 2), width) + comma)
        return "\n".join([*lines, pad + "]"])
    return prefix + json.dumps(value, ensure_ascii=False)


def _row_spans(text: str, key: str) -> list[tuple[int, int]] | None:
    """The (start, end) text span of each object in the top-level *key* array."""
    start = text.find(f'"{key}": [')
    if start < 0:
        return None
    decoder, spans, at = json.JSONDecoder(), [], text.index("[", start) + 1
    while True:
        while text[at] in " \t\r\n,":
            at += 1
        if text[at] == "]":
            return spans
        _, end = decoder.raw_decode(text, at)
        spans.append((at, end))
        at = end


def render_owners(merged: dict, ours_bytes: bytes) -> bytes:
    """OURS' bytes for each unchanged row; changed or added rows are emitted."""
    text = ours_bytes.decode("utf-8")
    ours = json.loads(text)
    if _key(merged) == _key(ours) and merged == ours:
        return ours_bytes
    key = next((k for k, v in ours.items() if isinstance(v, list)), None)
    spans = _row_spans(text, key) if key else None
    others_same = key is not None and all(
        merged.get(k) == v for k, v in ours.items() if k != key
    ) and list(merged) == list(ours)
    if spans is None or not others_same or len(spans) != len(ours[key]):
        return (_emit(merged, 0) + "\n").encode("utf-8")
    original = {
        row.get("id"): text[a:b] for row, (a, b) in zip(ours[key], spans) if isinstance(row, dict)
    }
    by_id = {row.get("id"): row for row in ours[key] if isinstance(row, dict)}
    rows = [
        original[row["id"]] if by_id.get(row.get("id")) == row else _emit(row, 4)
        for row in merged[key]
    ]
    head = text[: spans[0][0]] if spans else text[: text.index("[", text.find(f'"{key}": [')) + 1] + "\n    "
    tail = text[spans[-1][1] :] if spans else "\n  ]\n}\n"
    return (head + ",\n    ".join(rows) + tail).encode("utf-8")


def dump(value: object) -> str:
    """The repo writer's format (scripts/lifecycle_ledger._dump)."""
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"


def union(
    base: object, ours: object, theirs: object, *, strict_scalars: bool = False, owners: bool = False
):
    """Return (merged, conflicts). *base* is None for an add/add."""
    runner = (_OwnersUnion if owners else _Union)(strict_scalars)
    merged = runner.merge("$", {} if base is None else base, ours, theirs)
    return merged, runner.conflicts


def render(merged: object, ours_bytes: bytes) -> bytes:
    """OURS' bytes when nothing changed (an untouched file round-trips), else canonical."""
    if _key(merged) == _key(json.loads(ours_bytes)) and json.loads(ours_bytes) == merged:
        return ours_bytes
    return dump(merged).encode("ascii")


def main(argv: list[str]) -> int:
    strict = "--strict-scalars" in argv
    owners = "--owners" in argv
    args = [a for a in argv if a not in ("--strict-scalars", "--owners")]
    if len(args) != 4:
        print(__doc__.splitlines()[2], file=sys.stderr)
        return 2
    base_path, ours_path, theirs_path, out_path = args
    try:
        ours_bytes = Path(ours_path).read_bytes()
        ours = json.loads(ours_bytes)
        theirs = json.loads(Path(theirs_path).read_bytes())
        base = None if base_path == "-" else json.loads(Path(base_path).read_bytes())
    except (OSError, ValueError) as exc:
        print(f"[x] {exc}", file=sys.stderr)
        return 2
    merged, conflicts = union(base, ours, theirs, strict_scalars=strict, owners=owners)
    if conflicts:
        print("\n".join(conflicts))
        return 1
    Path(out_path).write_bytes((render_owners if owners else render)(merged, ours_bytes))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
