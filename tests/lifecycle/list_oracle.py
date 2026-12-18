"""The one parser of ``apm list`` output for lifecycle oracles (#5754).

PROMISE: every LIST witness compares parsed structures, never a pattern over
combined output (test plan section 1.4, rule S137; QL ruling Q-F).

Witnesses never parse ``apm list`` output themselves. They hand the expected
value to ``tests.lifecycle.oracles.Evidence`` (``json_equal`` / ``rows_equal``),
and ``check_obligation`` calls the views below, so a receipt is emitted only
when the oracle saw the datum.

JSON views read ``apm list -f json`` stdout: exactly one document, validated
against ``list_contract/list.schema.json`` before any field is read. Text views
read each folder table by the column spans of its header line (the STATUS word
from the fixed vocabulary, PACKAGE@PIN as the rest of the row or the wrapped
next line), the copy summary by clause, and the footer by full line. Streams are never combined, CRLF
is normalized, and an unparseable output raises ``ListOutputError`` so the
oracle fails with no receipt.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).parent / "list_contract" / "list.schema.json"

APM_STATES = ("ok", "modified", "missing", "orphaned", "unverifiable")
# The STATUS words of a copy row, longest first so a prefix never wins.
STATUSES = (
    "edits not tracked",
    "not checked",
    "untracked",
    "modified",
    "orphaned",
    "personal",
    "missing",
    "locked",
    "kept",  # an edited copy kept from a package the lock dropped (#6972)
)
COLUMNS = ("NAME", "KIND", "SCOPE", "STATUS", "PACKAGE@PIN")
_SUB = " " * 4
_SUMMARY_HEADS = ("[+] ", "[i] No copies from APM packages here.")


class ListOutputError(ValueError):
    """The output is not the documented ``apm list`` shape; no oracle may credit it."""


def _stream(result: Any, stream: str = "stdout") -> str:
    text = result if isinstance(result, str) else getattr(result, stream)
    return text.replace("\r\n", "\n")


# -- JSON ---------------------------------------------------------------------


@cache
def schema() -> Mapping[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate(doc: Any) -> None:
    """Raise ``ListOutputError`` unless *doc* validates against the published schema."""
    import jsonschema

    errors = sorted(
        jsonschema.Draft202012Validator(schema()).iter_errors(doc),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        first = errors[0]
        where = "/".join(str(part) for part in first.absolute_path) or "<root>"
        raise ListOutputError(f"schema: {where}: {first.message}")


def document(result: Any) -> dict[str, Any]:
    """The single JSON document on stdout, schema-validated."""
    text = _stream(result)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ListOutputError(f"stdout is not one JSON document: {exc}") from exc
    validate(doc)
    return doc


def select(doc: Any, path: str) -> Any:
    """Follow a dotted *path* (integer segments index lists); ``""`` is the document."""
    value = doc
    for part in filter(None, path.split(".")):
        if isinstance(value, list) and part.isdigit():
            if int(part) >= len(value):
                raise ListOutputError(f"{path}: index {part} out of range")
            value = value[int(part)]
        elif isinstance(value, Mapping) and part in value:
            value = value[part]
        else:
            raise ListOutputError(f"{path}: no field {part!r}")
    return value


def _source_id(source: Mapping[str, Any]) -> str | None:
    return source.get("package") or source.get("profile") or source.get("plugin_id")


def item_key(item: Mapping[str, Any]) -> tuple[str, str, str, str, str | None]:
    """A logical item: (kind, name, scope, source layer, package | profile | plugin id)."""
    source = item["source"]
    return (item["kind"], item["name"], item["scope"], source["layer"], _source_id(source))


def location_key(item: Mapping[str, Any], location: Mapping[str, Any]) -> tuple:
    """One physical location of an item: (kind, name, scope, path, entry)."""
    return (item["kind"], item["name"], item["scope"], location["path"], location.get("entry"))


def _unique(pairs) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise ListOutputError(f"duplicate key {key!r}")
        out[key] = value
    return out


def items(result: Any) -> dict[tuple, dict[str, Any]]:
    """Logical items keyed by ``item_key``; a repeated key is an error."""
    return _unique((item_key(item), item) for item in document(result)["items"])


def locations(result: Any) -> dict[tuple, tuple[dict[str, Any], dict[str, Any]]]:
    """(item, location) pairs keyed by ``location_key``; a repeated key is an error."""
    return _unique(
        (location_key(item, loc), (item, loc))
        for item in document(result)["items"]
        for loc in item["locations"]
    )


def _is_apm(item: Mapping[str, Any]) -> bool:
    return str(item["source"]["layer"]).startswith("apm-")


def _names(rows) -> tuple[str, ...]:
    return tuple(sorted(row["harness"] for row in rows))


def _real(path: str) -> str:
    # Paths are filesystem identities: /var and /private/var name one location.
    return os.path.realpath(path)


def _apm_by_path(result: Any, field: Callable[[dict, dict], Any]) -> dict[str, Any]:
    return _unique(
        (_real(loc["path"]) + (f"#{loc['entry']}" if loc.get("entry") else ""), field(item, loc))
        for item, loc in locations(result).values()
        if _is_apm(item)
    )


# Named JSON views a witness may compare whole (``Evidence(json_equal={"@<view>": ...})``).
JSON_VIEWS: Mapping[str, Callable[[Any], Any]] = {
    "items": lambda r: {key: item["state"] for key, item in items(r).items()},
    "locations": lambda r: {k: i["source"]["layer"] for k, (i, _) in locations(r).items()},
    "apm_locations": lambda r: frozenset(k for k, (i, _) in locations(r).items() if _is_apm(i)),
    "apm_paths": lambda r: _apm_by_path(r, lambda item, loc: item["state"]),
    "apm_targets": lambda r: _apm_by_path(
        r, lambda item, loc: tuple(sorted(loc.get("targets", ())))
    ),
    "apm_names": lambda r: frozenset(
        (i["name"], i["scope"]) for k, (i, _) in locations(r).items() if _is_apm(i)
    ),
    "mcp_locations": lambda r: {
        (i["name"], _real(loc["path"])): (
            i["source"]["layer"],
            i["state"],
            loc["evidence"].get("content_check"),
            bool(loc.get("entry")),
        )
        for i, loc in locations(r).values()
        if i["kind"] == "mcp"
    },
    "foreign_locations": lambda r: {
        k: (i["source"]["layer"], i["source"]["owner"], i["state"])
        for k, (i, _) in locations(r).items()
        if not _is_apm(i)
    },
    "content": lambda r: {k: loc["evidence"]["content"] for k, (_, loc) in locations(r).items()},
    "harnesses": lambda r: {k: _names(loc["harnesses"]) for k, (_, loc) in locations(r).items()},
    "targets": lambda r: {
        k: tuple(sorted(loc.get("targets", ()))) for k, (_, loc) in locations(r).items()
    },
    "order": lambda r: {
        (k, h["harness"]): (h.get("order"), h.get("order_rank"))
        for k, (_, loc) in locations(r).items()
        for h in loc["harnesses"]
    },
    "coverage": lambda r: {
        (c["harness"], c["scope"], c["source"]): c["status"] for c in document(r)["coverage"]
    },
    "not_visible": lambda r: frozenset(
        (n["harness"], n["channel"]) for n in document(r)["not_visible"]
    ),
}


def _path_key(location: Mapping[str, Any]) -> str:
    return _real(location["path"]) + (f"#{location['entry']}" if location.get("entry") else "")


def _foreign_by_path(result: Any, field: Callable[[dict, dict], Any]) -> dict[str, Any]:
    return _unique(
        (_path_key(loc), field(item, loc))
        for item, loc in locations(result).values()
        if not _is_apm(item)
    )


def _foreign_order_for(result: Any, harness: str) -> dict[str, Any]:
    return _unique(
        (_path_key(loc), (ref.get("order"), ref.get("order_rank")))
        for item, loc in locations(result).values()
        if not _is_apm(item)
        for ref in loc["harnesses"]
        if ref["harness"] == harness
    )


def _coverage_at(result: Any, arg: Mapping[str, Any]) -> dict[str, str]:
    """``{source: status}`` of one harness's coverage cells for the named sources."""
    wanted = set(arg["sources"])
    return _unique(
        (c["source"], c["status"])
        for c in document(result)["coverage"]
        if c["harness"] == arg["harness"] and c["source"] in wanted
    )


# Real-path keyed views of non-APM locations (``<realpath>[#<entry>]``), so the
# expected side is built from the files a witness planted, never from list output.
JSON_VIEWS = {
    **JSON_VIEWS,
    "foreign_paths": lambda r: _foreign_by_path(
        r,
        lambda item, loc: (
            item["kind"],
            item["name"],
            item["source"]["layer"],
            item["source"]["owner"],
            item["state"],
        ),
    ),
    "foreign_harnesses": lambda r: _foreign_by_path(r, lambda item, loc: _names(loc["harnesses"])),
}

# Views with one JSON argument: ``@<view>:<json>``.
JSON_ARG_VIEWS: Mapping[str, Callable[[Any, Any], Any]] = {
    "coverage_at": _coverage_at,
    "not_visible_for": lambda r, harness: frozenset(
        (n["channel"], tuple(n["os"]))
        for n in document(r)["not_visible"]
        if n["harness"] == harness
    ),
    "foreign_order_for": _foreign_order_for,
}


def json_view(result: Any, path: str) -> Any:
    """``@<view>`` names a JSON view; anything else is a dotted path into the document.

    ``@<view>:<json>`` passes one JSON-encoded argument to a view in ``JSON_ARG_VIEWS``.
    """
    if path.startswith("@"):
        name, colon, arg = path[1:].partition(":")
        if colon:
            arg_view = JSON_ARG_VIEWS.get(name)
            if arg_view is None:
                raise ListOutputError(f"unknown JSON view {path!r}")
            return arg_view(result, json.loads(arg))
        view = JSON_VIEWS.get(name)
        if view is None:
            raise ListOutputError(f"unknown JSON view {path!r}")
        return view(result)
    return select(document(result), path)


# -- text ---------------------------------------------------------------------


def _lines(result: Any, stream: str = "stdout") -> list[str]:
    return [line.rstrip() for line in _stream(result, stream).split("\n")]


def _folder(line: str) -> tuple[str, int] | None:
    """``<folder> (<n> copy|copies)`` -> ``(folder, n)``; anything else -> None."""
    if not line or line.startswith((" ", "[")):
        return None
    head, sep, rest = line.rpartition(" (")
    count, _, noun = rest.partition(" ")
    if not sep or not count.isdigit() or noun not in ("copy)", "copies)"):
        return None
    return head, int(count)


def _spans(line: str) -> list[int]:
    tokens = line.split()
    if tokens != list(COLUMNS):
        raise ListOutputError(f"bad table header {line!r}")
    starts, at = [], 0
    for token in tokens:
        at = line.index(token, at)
        starts.append(at)
        at += len(token)
    return starts


def _status_and_package(rest: str, line: str) -> tuple[str, str]:
    rest = rest.strip()
    for status in STATUSES:
        if rest == status or rest.startswith(status + " "):
            return status, rest[len(status) :].strip()
    raise ListOutputError(f"unknown STATUS in row {line!r}")


def _tables(result: Any) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    """Every copy row as ``((folder, name, kind, scope, status, package), sub-lines)``."""
    lines = _lines(result)
    out: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    _summary_index(lines)  # an output with no copy summary is not a list view
    index = 0
    while index < len(lines):
        found = _folder(lines[index])
        if found is None:
            index += 1
            continue
        folder, count = found
        starts = _spans(lines[index + 1]) if index + 1 < len(lines) else []
        if not starts:
            raise ListOutputError(f"folder {folder!r} has no table header")
        index += 2
        seen = 0
        while index < len(lines) and lines[index].startswith("  "):
            line = lines[index]
            if line.startswith(_SUB):
                if not out or seen == 0:
                    raise ListOutputError(f"sub-line with no row above: {line!r}")
                out[-1][1].append(line.strip())
                index += 1
                continue
            name, kind, scope = (line[starts[i] : starts[i + 1]].strip() for i in range(3))
            status, package = _status_and_package(line[starts[3] :], line)
            if not package:
                index += 1
                package = lines[index].strip() if index < len(lines) else ""
                if not package:
                    raise ListOutputError(f"row with no PACKAGE@PIN: {line!r}")
            out.append(((folder, name, kind, scope, status, package), []))
            seen += 1
            index += 1
        if seen != count:
            raise ListOutputError(f"folder {folder} says {count} copies, has {seen}")
    return [(row, tuple(sub)) for row, sub in out]


def header(result: Any) -> tuple[str, ...]:
    for line in _lines(result):
        if line.startswith("  ") and line.split() == list(COLUMNS):
            return tuple(COLUMNS)
    raise ListOutputError("no table header line (NAME KIND SCOPE STATUS PACKAGE@PIN)")


def rows(result: Any) -> list[tuple[str, ...]]:
    """Copy rows as ``(folder, NAME, KIND, SCOPE, STATUS, PACKAGE@PIN)``, in printed order.

    A folder whose count differs from its rows, an unknown STATUS word or a row
    with no package raises. Sub-lines (``runs:``, ``files:``) are not rows.
    """
    return [row for row, _ in _tables(result)]


def details(result: Any) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    """Each copy row with the sub-lines printed under it (``runs:``, ``-v`` ``files:``)."""
    return _tables(result)


def _summary_index(lines: list[str]) -> int:
    for index, line in enumerate(lines):
        if line.startswith(_SUMMARY_HEADS[0]) and "from APM packages checked:" in line:
            return index
        if line == _SUMMARY_HEADS[1]:
            return index
    raise ListOutputError("no copy summary line ([+] ... checked / [i] No copies ...)")


def _count(text: str, word: str) -> int:
    count, _, rest = text.strip().partition(" ")
    if not count.isdigit() or not rest.startswith(word):
        raise ListOutputError(f"bad summary clause {text!r}")
    return int(count)


def summary(result: Any) -> dict[str, Any]:
    """The copy summary block as the JSON ``summary.copies`` shape."""
    lines = _lines(result)
    start = _summary_index(lines)
    out = dict.fromkeys(
        ("locked", "personal", "modified", "missing", "orphaned", "edits_not_tracked", "untracked"),
        0,
    )
    out["not_checked"] = 0
    first = lines[start]
    if first.startswith("[+] "):
        _, _, clauses = first.rstrip(".").partition(": ")
        for clause in clauses.split(", "):
            count, _, word = clause.partition(" ")
            if not count.isdigit() or word not in (
                "locked",
                "personal",
                "modified",
                "missing",
                "orphaned",
            ):
                raise ListOutputError(f"bad summary clause {clause!r}")
            out[word] = int(count)
    index = start + 1
    while index < len(lines) and lines[index].startswith(_SUB):
        line = lines[index].strip()
        if line.endswith("untracked (no APM package)."):
            out["untracked"] = _count(line, "untracked")
        elif line.endswith("not checked."):
            out["not_checked"] = _count(line, "not checked")
        elif line.startswith("Edits not tracked ("):
            text = line
            while index + 1 < len(lines) and lines[index + 1].startswith(_SUB):
                index += 1
                text += " " + lines[index].strip()
            names = text.partition("): ")[2]
            out["edits_not_tracked"] = sum(
                int(part.rpartition(" (")[2].partition(" ")[0]) if part.endswith(" copies)") else 1
                for part in names.split(", ")
            )
        else:
            raise ListOutputError(f"unknown summary line {lines[index]!r}")
        index += 1
    table = rows(result)
    out["total"] = len(table)
    out["kept"] = sum(1 for row in table if row[4] == "kept")  # #6972: never an APM copy
    out["project_scope"] = sum(1 for row in table if row[3] == "project")
    out["user_scope"] = sum(1 for row in table if row[3] == "user")
    return out


def footer(result: Any) -> list[str]:
    """Every stdout line after the copy summary line, exact (trailing spaces dropped)."""
    lines = _lines(result)
    tail = lines[_summary_index(lines) + 1 :]
    while tail and not tail[-1]:
        tail.pop()
    return tail


def stderr_lines(result: Any) -> list[str]:
    lines = _lines(result, "stderr")
    while lines and not lines[-1]:
        lines.pop()
    return lines


def notices(result: Any) -> list[str]:
    """The ``[!]`` notices before the copy summary, each joined across its wrapped lines."""
    lines = _lines(result)
    out: list[str] = []
    joining = False
    for line in lines[: _summary_index(lines)]:
        if line.startswith("[!] "):
            out.append(line)
            joining = True
        elif joining and line.startswith(_SUB):
            out[-1] += " " + line.strip()
        else:
            joining = False
    return out


# Named text views (``Evidence(rows_equal={"<view>": ...})``).
TEXT_VIEWS: Mapping[str, Callable[[Any], Any]] = {
    "notices": notices,
    "header": header,
    "rows": rows,
    "details": details,
    "summary": summary,
    "footer": footer,
    "stderr": stderr_lines,
}


def text_view(result: Any, name: str) -> Any:
    view = TEXT_VIEWS.get(name)
    if view is None:
        raise ListOutputError(f"unknown text view {name!r}")
    return view(result)
