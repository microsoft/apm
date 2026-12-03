"""The one parser of ``apm list`` output for lifecycle oracles (#5754).

PROMISE: every LIST witness compares parsed structures, never a pattern over
combined output (test plan section 1.4, rule S137; QL ruling Q-F).

Witnesses never parse ``apm list`` output themselves. They hand the expected
value to ``tests.lifecycle.oracles.Evidence`` (``json_equal`` / ``rows_equal``),
and ``check_obligation`` calls the views below, so a receipt is emitted only
when the oracle saw the datum.

JSON views read ``apm list -f json`` stdout: exactly one document, validated
against ``list_contract/list.schema.json`` before any field is read. Text views
read the text table by column spans taken from its header line, the summary
line by clause, and the footer by full line. Streams are never combined, CRLF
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

# Text section titles, in the fixed render order, and the JSON kind each lists.
SECTIONS: Mapping[str, str] = {
    "Skills": "skill",
    "Agents": "agent",
    "Instructions": "instruction",
    "Prompts": "prompt",
    "Commands": "command",
    "Hooks": "hook",
    "MCP servers": "mcp",
    "Plugins": "plugin",
    "Canvases": "canvas",
}
APM_STATES = ("ok", "modified", "missing", "orphaned", "unverifiable")
_DETAIL = " " * 6
_COLUMNS = ("NAME", "SCOPE", "SOURCE", "HARNESSES", "ORDER", "STATE")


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


def _header_index(lines: list[str]) -> int:
    for index, line in enumerate(lines):
        tokens = line.split()
        if line.startswith("  ") and tokens[:2] == ["NAME", "SCOPE"]:
            return index
    raise ListOutputError("no table header line (NAME SCOPE ...)")


def _spans(header: str) -> list[tuple[str, int]]:
    spans: list[tuple[str, int]] = []
    for token in header.split():
        if token not in _COLUMNS:
            raise ListOutputError(f"unknown column {token!r} in header {header!r}")
        start = header.index(token, spans[-1][1] + 1 if spans else 0)
        spans.append((token, start))
    return spans


def _section(line: str) -> str | None:
    title, sep, rest = line.partition(" (")
    count, sep2, _ = rest.partition(")")
    if line.startswith(" ") or not sep or not sep2 or not count.isdigit():
        return None
    if title not in SECTIONS:
        raise ListOutputError(f"unknown section {title!r}")
    return title


def header(result: Any) -> tuple[str, ...]:
    lines = _lines(result)
    return tuple(name for name, _ in _spans(lines[_header_index(lines)]))


def rows(result: Any) -> list[tuple[str, ...]]:
    """Table rows as ``(section, <cell per header column>)``, in printed order.

    Cells are cut at the column starts of the header line, so a SOURCE value with
    spaces stays one cell. A row before any section, or a section count that
    differs from its rows, raises.
    """
    lines = _lines(result)
    start = _header_index(lines)
    spans = _spans(lines[start])
    out: list[tuple[str, ...]] = []
    counts: dict[str, int] = {}
    section: str | None = None
    for line in lines[start + 1 :]:
        if not line:
            break
        title = _section(line)
        if title is not None:
            section = title
            counts[title] = int(line.partition(" (")[2].partition(")")[0])
            continue
        if section is None or not line.startswith("  "):
            raise ListOutputError(f"row outside a section: {line!r}")
        if line.startswith(_DETAIL):
            raise ListOutputError(f"-v detail line in a default view: {line!r}; use details()")
        cells = []
        for index, (_, begin) in enumerate(spans):
            end = spans[index + 1][1] if index + 1 < len(spans) else len(line)
            cells.append(line[begin:end].strip())
        out.append((section, *cells))
    for title, count in counts.items():
        seen = sum(1 for row in out if row[0] == title)
        if seen != count:
            raise ListOutputError(f"section {title} says {count} rows, has {seen}")
    return out


def details(result: Any) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    """``-v`` output: each table row with the detail lines printed under it, exact.

    Detail lines are indented 6 spaces and belong to the row above them; the
    rows themselves are cut exactly as ``rows`` cuts them.
    """
    lines = _lines(result)
    start = _header_index(lines)
    plain: list[str] = []
    attached: list[list[str]] = []
    for line in lines[start + 1 :]:
        if not line:
            break
        if line.startswith(_DETAIL):
            if not attached or attached[-1] is None:
                raise ListOutputError(f"detail line with no row above: {line!r}")
            attached[-1].append(line.strip())
            continue
        plain.append(line)
        attached.append([] if _section(line) is None else None)
    table = rows("\n".join([*lines[: start + 1], *plain, ""]))
    details_per_row = [tuple(found) for found in attached if found is not None]
    return list(zip(table, details_per_row, strict=True))


def _summary_index(lines: list[str]) -> int:
    for index, line in enumerate(lines):
        words = line.split()
        if len(words) >= 5 and words[0].isdigit() and words[1] in ("item", "items"):
            return index
    raise ListOutputError("no summary line (<N> items in <M> locations: ...)")


def _clauses(text: str) -> list[str]:
    out, depth, current = [], 0, ""
    for char in text:
        depth += char == "("
        depth -= char == ")"
        if char == "," and depth == 0:
            out.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        out.append(current.strip())
    return out


def _apm_states(total: int, detail: str) -> dict[str, int]:
    states = dict.fromkeys(APM_STATES, 0)
    if detail == f"all {APM_STATES[0]}":
        states[APM_STATES[0]] = total
        return states
    for part in _clauses(detail):
        count, _, state = part.partition(" ")
        if not count.isdigit() or state not in states:
            raise ListOutputError(f"bad state clause {part!r}")
        states[state] = int(count)
    if sum(states.values()) != total:
        raise ListOutputError(f"state clauses sum to {sum(states.values())}, not {total}")
    return states


def summary(result: Any) -> dict[str, Any]:
    """The text summary line as the JSON ``summary`` shape (zero clauses restored)."""
    lines = _lines(result)
    line = lines[_summary_index(lines)]
    head, sep, tail = line.partition(": ")
    words = head.split()
    if len(words) != 5 or words[2] != "in" or not words[3].isdigit():
        raise ListOutputError(f"bad summary head {head!r}")
    # Zero clauses are dropped, so an empty inventory has no clause at all.
    if not sep and words[0] != "0":
        raise ListOutputError(f"summary of {words[0]} items has no clause: {line!r}")
    out: dict[str, Any] = {
        "items": int(words[0]),
        "locations": int(words[3]),
        "apm": dict.fromkeys(APM_STATES, 0),
        "not_apm": 0,
        "not_checked": 0,
    }
    for clause in _clauses(tail):
        count, _, rest = clause.partition(" ")
        if not count.isdigit():
            raise ListOutputError(f"bad summary clause {clause!r}")
        if rest.startswith("managed by APM (") and rest.endswith(")"):
            out["apm"] = _apm_states(int(count), rest[len("managed by APM (") : -1])
        elif rest == "not installed by APM":
            out["not_apm"] = int(count)
        elif rest == "not checked":
            out["not_checked"] = int(count)
        else:
            raise ListOutputError(f"unknown summary clause {clause!r}")
    return out


def footer(result: Any) -> list[str]:
    """Every stdout line after the summary line, exact (trailing spaces dropped)."""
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
    """The ``[!]`` lines printed before the summary line, exact (unreadable sources)."""
    lines = _lines(result)
    return [line for line in lines[: _summary_index(lines)] if line.startswith("[!] ")]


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
