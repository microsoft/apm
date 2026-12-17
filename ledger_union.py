#!/usr/bin/env python3
"""Three-way union of one lifecycle bug-ledger file (tests/fixtures/lifecycle_bug_ledger/bugs/*.json).

Usage: python3 ledger_union.py BASE|- OURS THEIRS OUT [--strict-scalars]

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


def dump(value: object) -> str:
    """The repo writer's format (scripts/lifecycle_ledger._dump)."""
    return json.dumps(value, indent=2, ensure_ascii=True) + "\n"


def union(base: object, ours: object, theirs: object, *, strict_scalars: bool = False):
    """Return (merged, conflicts). *base* is None for an add/add."""
    runner = _Union(strict_scalars)
    merged = runner.merge("$", {} if base is None else base, ours, theirs)
    return merged, runner.conflicts


def render(merged: object, ours_bytes: bytes) -> bytes:
    """OURS' bytes when nothing changed (an untouched file round-trips), else canonical."""
    if _key(merged) == _key(json.loads(ours_bytes)) and json.loads(ours_bytes) == merged:
        return ours_bytes
    return dump(merged).encode("ascii")


def main(argv: list[str]) -> int:
    args = [a for a in argv if a != "--strict-scalars"]
    strict = len(args) != len(argv)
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
    merged, conflicts = union(base, ours, theirs, strict_scalars=strict)
    if conflicts:
        print("\n".join(conflicts))
        return 1
    Path(out_path).write_bytes(render(merged, ours_bytes))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
