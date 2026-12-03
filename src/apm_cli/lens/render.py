"""Render a lens :class:`~apm_cli.lens.model.Inventory` as text or JSON.

Pure functions: no filesystem, network or console access. Every harness
name, record kind, channel and order rule comes from the inventory data;
nothing vendor-specific is hard-coded here. Text output is printable ASCII.
"""

from __future__ import annotations

import os
import sys
import textwrap
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from ..utils.diagnostics import printable_ascii_text
from .model import APM_LAYERS, KINDS, STATES, Inventory, Item, Location

SCHEMA_VERSION = 1

KIND_ORDER = KINDS
_SECTION_TITLES = {
    "skill": "Skills",
    "agent": "Agents",
    "instruction": "Instructions",
    "prompt": "Prompts",
    "command": "Commands",
    "hook": "Hooks",
    "mcp": "MCP servers",
    "plugin": "Plugins",
    "canvas": "Canvases",
}
APM_STATES = tuple(state for state in STATES if state != "found")
_SCOPE_RANK = {"project": 0, "user": 1, "system": 2}
_DIR_KINDS = frozenset({"skill", "plugin"})
_MCP_KEYS = ("transport", "arg_count", "env_keys", "url_origin", "header_keys")
_DESCRIPTION_CAP = 1024
_SELF_REPORTED_CAP = 256
_HARNESS_CELL_CAP = 16
_FOOTER_WIDTH = 78
_STATE_STYLES = {
    "ok": "green",
    "modified": "yellow",
    "missing": "yellow",
    "orphaned": "yellow",
    "unverifiable": "dim",
    "-": "dim",
}

Segment = tuple[str, "str | None"]
Line = tuple[Segment, ...]


@dataclass(frozen=True)
class RenderOptions:
    """Presentation switches for :func:`text` and :func:`lines`."""

    verbose: bool = False
    name: str | None = None
    width: int | None = None
    home: str | None = None
    # Other spellings of the same home (for example the unresolved symlink path).
    home_aliases: tuple[str, ...] = ()
    os_name: str | None = None
    ci: bool = False


@dataclass(frozen=True)
class NameMatch:
    """The result of matching ``apm list NAME`` against an inventory."""

    items: tuple[Item, ...]
    packages: tuple[str, ...]
    profiles: tuple[str, ...]

    @property
    def found(self) -> bool:
        return bool(self.items or self.packages or self.profiles)

    @property
    def types(self) -> int:
        return sum(1 for group in (self.items, self.packages, self.profiles) if group)


# -- small value helpers -------------------------------------------------------


def current_os() -> str:
    """Return the reader-record OS word for this process."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


def clean(value: object) -> str:
    """Printable ASCII for any text cell (escape and markup safe)."""
    return printable_ascii_text(str(value))


def is_apm(item: Item) -> bool:
    return item.source.layer in APM_LAYERS


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _ctx(inv: Inventory) -> dict:
    return inv.context or {}


def _roots(inv: Inventory) -> dict:
    return _ctx(inv).get("roots") or {}


def _home(inv: Inventory, opts: RenderOptions) -> tuple[str, ...]:
    primary = opts.home or _roots(inv).get("user") or os.path.expanduser("~")
    return (primary, *(alias for alias in opts.home_aliases if alias != primary))


def _is_under(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == (
            os.path.abspath(root)
        )
    except ValueError:
        return False


def _slashes(value: str) -> str:
    return "/".join(value.split("\\"))


def display_path(path: str, project: str | None, home: str | tuple[str, ...] | None) -> str:
    """Project-relative, ``~/``-relative or absolute, always with ``/``."""
    if not path:
        return ""
    if not os.path.isabs(path):
        return _slashes(path)
    homes = (home,) if isinstance(home, str) else tuple(home or ())
    shown = path
    if project and _is_under(path, project):
        shown = os.path.relpath(path, project)
        if shown == ".":
            shown = os.path.basename(os.path.abspath(project)) or path
    else:
        for root in homes:
            if root and _is_under(path, root):
                rel = os.path.relpath(path, root)
                shown = "~" if rel == "." else "~/" + rel
                break
    return _slashes(shown)


def _location_display(item: Item, loc: Location, inv: Inventory, opts: RenderOptions) -> str:
    shown = display_path(loc.path, _roots(inv).get("project"), _home(inv, opts))
    if loc.entry:
        return f"{shown}#{loc.entry}"
    if item.kind in _DIR_KINDS and not shown.endswith("/"):
        return shown + "/"
    return shown


def _short_commit(locked: dict | None) -> str:
    commit = str((locked or {}).get("commit") or "")
    return commit[:8]


def _locked_text(locked: dict | None) -> str:
    """``1.4.0 @3f9c2ab1`` from a lock record (empty when nothing is locked)."""
    if not locked:
        return ""
    version = locked.get("version") or locked.get("ref") or ""
    commit = _short_commit(locked)
    parts = [str(version)] if version else []
    if commit:
        parts.append(f"@{commit}")
    return " ".join(parts)


# -- cells ---------------------------------------------------------------------


_WHERE_PREFIX = {"org-file": "org: ", "not-checked": "not checked: "}


def source_parts(item: Item) -> tuple[str, str]:
    """Return (layer words, identifier); only the identifier may be truncated."""
    src = item.source
    layer = src.layer
    if layer in ("apm-project", "apm-user"):
        return ("apm ", src.package) if src.package else ("apm (apm.yml)", "")
    if layer == "apm-profile":
        profile = src.profile or ""
        return ("", profile if profile.startswith("personal:") else f"personal:{profile}")
    if layer == "harness-plugin":
        return (src.record_kind or "plugin", "")
    if layer == "self-reported":
        ident = src.package or src.where
        return ("reported ", ident) if ident else ("reported (invalid)", "")
    return (_WHERE_PREFIX.get(layer, "unrecorded: "), src.where or "")


def source_text(item: Item) -> str:
    head, ident = source_parts(item)
    return clean(head + ident)


def state_word(state: str) -> str:
    return "-" if state == "found" else state


def detected_harnesses(item: Item) -> list[str]:
    names: set[str] = set()
    for loc in item.locations:
        names.update(ref.harness for ref in loc.harnesses if ref.detected)
    return sorted(names)


def _undetected_harnesses(item: Item) -> list[str]:
    detected = set(detected_harnesses(item))
    names = {ref.harness for loc in item.locations for ref in loc.harnesses}
    return sorted(names - detected)


def _recorded_targets(item: Item) -> list[str]:
    return sorted({target for loc in item.locations for target in loc.targets})


def _compact_names(names: Sequence[str]) -> str:
    joined = ",".join(names)
    if len(joined) <= _HARNESS_CELL_CAP or len(names) <= 2:
        return joined
    return f"{names[0]},{names[1]}+{len(names) - 2}"


def harness_cell(item: Item, header: Sequence[str]) -> str:
    """``all``, a compact comma list, or ``-``."""
    names = detected_harnesses(item)
    if not names and item.state == "missing":
        names = _recorded_targets(item)
    if not names:
        return "-"
    if len(header) > 1 and set(header) <= set(names):
        return "all"
    return _compact_names([clean(n) for n in names])


def order_cell(item: Item, target: str) -> str:
    """ORDER under a single target: the vendor-documented rank word or ``-``."""
    if item.state == "missing":
        return "-"
    for loc in item.locations:
        for ref in loc.harnesses:
            if ref.harness == target and ref.order:
                return clean(ref.order)
    return "-"


# -- summary and duplicates ----------------------------------------------------


def summary(inv: Inventory) -> dict:
    """The JSON ``summary`` object, counting logical items (not projections)."""
    apm = dict.fromkeys(APM_STATES, 0)
    not_apm = not_checked = 0
    for item in inv.items:
        if is_apm(item):
            if item.state in apm:
                apm[item.state] += 1
        elif item.source.layer == "not-checked":
            not_checked += 1
        else:
            not_apm += 1
    return {
        "items": len(inv.items),
        "locations": sum(len(item.locations) for item in inv.items),
        "apm": apm,
        "not_apm": not_apm,
        "not_checked": not_checked,
    }


def _apm_state_phrase(apm: dict, total: int, *, say_all: bool = True) -> str:
    if say_all and apm.get("ok", 0) == total and total > 1:
        return "all ok"
    return ", ".join(f"{apm[state]} {state}" for state in APM_STATES if apm.get(state))


def summary_line(inv: Inventory) -> str:
    """``<N> items in <M> locations: <a> managed by APM (...), <b> not installed by APM``."""
    counts = summary(inv)
    if not counts["items"]:
        return "0 items in 0 locations"
    apm_total = sum(counts["apm"].values())
    clauses = []
    if apm_total:
        phrase = _apm_state_phrase(counts["apm"], apm_total)
        clauses.append(f"{apm_total} managed by APM ({phrase})")
    if counts["not_apm"]:
        clauses.append(f"{counts['not_apm']} not installed by APM")
    if counts["not_checked"]:
        clauses.append(f"{counts['not_checked']} not checked")
    head = f"{plural(counts['items'], 'item')} in {plural(counts['locations'], 'location')}"
    return f"{head}: {', '.join(clauses)}" if clauses else head


def duplicates(inv: Inventory) -> list[dict]:
    counts = Counter((item.kind, item.name) for item in inv.items)
    return [
        {"kind": kind, "name": name, "count": count}
        for (kind, name), count in sorted(counts.items(), key=lambda kv: (kv[0][0], kv[0][1]))
        if count > 1
    ]


# -- header --------------------------------------------------------------------


def scopes_phrase(inv: Inventory) -> str:
    ctx = _ctx(inv)
    scopes = list(ctx.get("scopes") or [])
    phrase = " + ".join(scopes) + " scope" if scopes else "no scope"
    not_read = [cell.get("scope") for cell in ctx.get("scopes_not_read") or []]
    if not_read:
        reasons = sorted({str(cell.get("reason", "")).upper() for cell in ctx["scopes_not_read"]})
        phrase += f"; {' and '.join(not_read)} not read: {', '.join(reasons)}"
    if "project" in scopes and ctx.get("has_manifest") is False:
        phrase += "; no apm.yml here"
    return phrase


def _single_target(inv: Inventory) -> str | None:
    target = _ctx(inv).get("target")  # architecture-authority-exempt: display-row
    return target if isinstance(target, str) and target else None


def header_lines(inv: Inventory, opts: RenderOptions) -> list[Line]:
    ctx = _ctx(inv)
    roots = _roots(inv)
    home = _home(inv, opts)
    where = roots.get("project") if "project" in (ctx.get("scopes") or []) else None
    shown = display_path(where, None, home) if where else "~"
    first = f"Agent config for {clean(shown)} ({scopes_phrase(inv)})"
    harnesses = [clean(h) for h in ctx.get("harnesses") or []]
    target = _single_target(inv)
    if target:
        second = f"Harness: {clean(target)} (--target)"
    elif harnesses:
        second = f"Harnesses: {', '.join(harnesses)}"
    else:
        second = "Harnesses: none detected (see 'apm targets')"
    skipped = [clean(h) for h in ctx.get("skipped") or []]
    if skipped and not target:
        second += f"; skipped: {', '.join(skipped)}"
    profiles = [clean(p) for p in ctx.get("profiles_applied") or []]
    if profiles:
        second += f"; profile: {', '.join(profiles)}"
    return [((first, "bold"),), ((second, "bold"),)]


# -- table ---------------------------------------------------------------------


def _sort_key(item: Item) -> tuple:
    return (item.name.casefold(), _SCOPE_RANK.get(item.scope, 9), source_text(item))


def _kind_rank(kind: str) -> tuple[int, str]:
    return (KIND_ORDER.index(kind) if kind in KIND_ORDER else len(KIND_ORDER), kind)


def section_title(kind: str, count: int) -> str:
    title = _SECTION_TITLES.get(kind) or f"{kind.capitalize()}s"
    return f"{title} ({count})"


def grouped(items: Iterable[Item]) -> list[tuple[str, list[Item]]]:
    by_kind: dict[str, list[Item]] = {}
    for item in items:
        by_kind.setdefault(item.kind, []).append(item)
    return [
        (kind, sorted(by_kind[kind], key=_sort_key)) for kind in sorted(by_kind, key=_kind_rank)
    ]


def _truncate_right(value: str, cap: int) -> str:
    return value if len(value) <= cap else value[: max(cap - 3, 1)] + "..."


def _truncate_source(head: str, ident: str, cap: int) -> str:
    if len(head) + len(ident) <= cap or not ident:
        return head + ident
    keep = max(cap - len(head) - 3, 1)
    return f"{head}...{ident[-keep:]}"


@dataclass(frozen=True)
class _Columns:
    names: tuple[str, ...]
    middle: str | None


def _columns(inv: Inventory) -> _Columns:
    target = _single_target(inv)
    if target:
        return _Columns(("NAME", "SCOPE", "SOURCE", "ORDER", "STATE"), "order")
    if len(_ctx(inv).get("harnesses") or []) > 1:
        return _Columns(("NAME", "SCOPE", "SOURCE", "HARNESSES", "STATE"), "harnesses")
    return _Columns(("NAME", "SCOPE", "SOURCE", "STATE"), None)


def _row_cells(item: Item, inv: Inventory, cols: _Columns) -> list[str]:
    cells = [clean(item.name), item.scope, source_text(item)]
    if cols.middle == "order":
        cells.append(order_cell(item, _single_target(inv) or ""))
    elif cols.middle == "harnesses":
        cells.append(harness_cell(item, _ctx(inv).get("harnesses") or []))
    cells.append(state_word(item.state))
    return cells


def _fit(rows: list[list[str]], items: list[Item], opts: RenderOptions) -> list[list[str]]:
    """Apply TTY truncation: NAME on the right, SOURCE identifiers on the left."""
    if not opts.width:
        return rows
    cap = 32 if opts.width >= 120 else 24
    fitted = [[_truncate_right(row[0], cap), *row[1:]] for row in rows]
    other = sum(max(len(r[i]) for r in fitted) + 2 for i in range(len(fitted[0])) if i != 2)
    source_cap = max(opts.width - other - 2, 16)
    for row, item in zip(fitted, items, strict=True):
        head, ident = source_parts(item)
        row[2] = clean(_truncate_source(head, ident, source_cap))
    return fitted


def _format_row(cells: Sequence[str], widths: Sequence[int], state_style: bool) -> Line:
    segments: list[Segment] = [("  ", None)]
    for index, cell in enumerate(cells):
        last = index == len(cells) - 1
        if last:
            segments.append((cell, _STATE_STYLES.get(cell) if state_style else None))
        else:
            segments.append((cell.ljust(widths[index]) + "  ", None))
    return tuple(segments)


def _detail_lines(item: Item, inv: Inventory, opts: RenderOptions) -> list[Line]:
    """``-v``: one dim line per location, plus the not-detected readers."""
    out: list[Line] = []
    for loc in item.locations:
        shown = _location_display(item, loc, inv, opts)
        evidence = _evidence_phrase(item, loc, inv, opts)
        text = f"      {clean(shown)}" + (f"  {clean(evidence)}" if evidence else "")
        out.append(((text, "dim"),))
    undetected = _undetected_harnesses(item)
    if undetected:
        names = ", ".join(clean(n) for n in undetected)
        out.append(((f"      also documented for {names} (not detected here)", "dim"),))
    return out


def _evidence_phrase(item: Item, loc: Location, inv: Inventory, opts: RenderOptions) -> str:
    ev = loc.evidence
    parts: list[str] = []
    if is_apm(item):
        locked = _locked_text(item.source.locked)
        if locked:
            parts.append(locked)
    elif item.source.layer == "unrecorded":
        parts.append("no origin record")
    elif item.source.layer == "self-reported":
        parts.append("self-reported in the item")
    if ev.content == "modified":
        parts.append(f"modified: {ev.reason}" if ev.reason else "differs from recorded hash")
    elif ev.content in ("missing", "unverifiable"):
        parts.append(f"{ev.content}: {ev.reason}" if ev.reason else ev.content)
    if ev.configured and ev.configured != "n/a":
        where = ev.evidence_source or ""
        shown = display_path(where, _roots(inv).get("project"), _home(inv, opts)) if where else ""
        parts.append(f"{ev.configured} in {shown}" if shown else ev.configured)
    if not any(ref.detected for ref in loc.harnesses) and loc.targets:
        parts.append(f"deployed for: {', '.join(loc.targets)}")
    return "; ".join(parts)


def table_lines(
    items: Sequence[Item], inv: Inventory, opts: RenderOptions, *, sections: bool = True
) -> list[Line]:
    """The borderless table: one header row, kind sections, aligned columns."""
    cols = _columns(inv)
    groups = grouped(items) if sections else [("", sorted(items, key=_sort_key))]
    ordered = [item for _, members in groups for item in members]
    if not ordered:
        return []
    rows = _fit([_row_cells(item, inv, cols) for item in ordered], ordered, opts)
    widths = [max(len(cols.names[i]), *(len(r[i]) for r in rows)) for i in range(len(cols.names))]
    out: list[Line] = [_format_row(cols.names, widths, False)]
    row_of = dict(zip((id(item) for item in ordered), rows, strict=True))
    for kind, members in groups:
        if sections:
            out.append(((section_title(kind, len(members)), "bold cyan"),))
        for item in members:
            out.append(_format_row(row_of[id(item)], widths, True))
            if opts.verbose:
                out.extend(_detail_lines(item, inv, opts))
    return out


# -- footer --------------------------------------------------------------------


_UNBREAKABLE = ("(apm list -v)",)
_GLUE = str.maketrans(" ", "\x00")
_UNGLUE = str.maketrans("\x00", " ")


_NOTICE_PREFIXES = ("[i] ", "[!] ", "[>] ")


def _wrap(text: str, width: int) -> list[str]:
    """Wrap one notice for a terminal, continuation lines indented 4."""
    for phrase in _UNBREAKABLE:
        text = phrase.translate(_GLUE).join(text.split(phrase))
    wrapped = textwrap.wrap(
        text,
        width=width,
        subsequent_indent="    ",
        break_long_words=False,
        break_on_hyphens=False,
    ) or [text]
    return [line.translate(_UNGLUE) for line in wrapped]


def _wrap_notices(rendered: list[Line], width: int | None) -> list[Line]:
    """On a terminal, wrap long notice lines; elsewhere one notice is one line."""
    if not width:
        return rendered
    limit = max(min(width - 1, _FOOTER_WIDTH), 40)
    out: list[Line] = []
    for line in rendered:
        text = line[0][0] if len(line) == 1 else ""
        if text.startswith(_NOTICE_PREFIXES) and len(text) > limit:
            out.extend(((part, line[0][1]),) for part in _wrap(text, limit))
        else:
            out.append(line)
    return out


def _info(text: str, style: str | None = None) -> list[Line]:
    return [((text, style),)]


def _view_file_path(item: Item, loc: Location, inv: Inventory, opts: RenderOptions) -> str:
    shown = display_path(loc.path, _roots(inv).get("project"), _home(inv, opts))
    if item.kind == "skill" and not loc.entry:
        shown = shown.rstrip("/") + "/SKILL.md"
    suffix = " -g" if item.scope == "user" else ""
    return f"{clean(shown)}{suffix}"


def _compare_target(inv: Inventory, item_name: str) -> str | None:
    """A detected harness that reads every copy and has a documented rule."""
    rules = _ctx(inv).get("order_rules") or {}
    copies = [item for item in inv.items if item.name == item_name]
    if not copies:
        return None
    kind = copies[0].kind
    common = set.intersection(*(set(detected_harnesses(item)) for item in copies))
    for harness in sorted(common):
        if kind in (rules.get(harness) or {}):
            return harness
    return None


def _edited_location(item: Item) -> Location:
    """The first location whose content differs, else the first location."""
    return next(
        (lc for lc in item.locations if lc.evidence.content == "modified"), item.locations[0]
    )


def _modified_hint(modified: list[Item], inv: Inventory, opts: RenderOptions) -> str | None:
    if not modified:
        return None
    if len(modified) == 1 and modified[0].locations:
        item = modified[0]
        path = _view_file_path(item, _edited_location(item), inv, opts)
        return f"Inspect the edit: apm view --file {path}"
    return "Inspect edits: apm list -v, then apm view --file <path>"


def _missing_hint(count: int) -> str:
    from ..core.remediation import LIST_MISSING_ITEMS

    return LIST_MISSING_ITEMS.bind(count=plural(count, "missing item")).sentence().rstrip(".")


def hints(inv: Inventory, opts: RenderOptions, dup_names: Sequence[str]) -> list[str]:
    """Up to two actionable next steps, in the fixed priority order."""
    from ..core.remediation import DRIFT_KIND_REMEDIATION

    apm_items = [item for item in inv.items if is_apm(item)]
    by_state = {state: [i for i in apm_items if i.state == state] for state in APM_STATES}
    out: list[str] = []
    if by_state["missing"]:
        out.append(_missing_hint(len(by_state["missing"])))
    modified = _modified_hint(by_state["modified"], inv, opts)
    if modified:
        out.append(modified)
    resync = DRIFT_KIND_REMEDIATION.get("orphaned")
    if by_state["orphaned"] and resync is not None:
        out.append(resync.sentence().rstrip("."))
    if opts.ci and any(item.state != "ok" for item in apm_items):
        out.append("To gate on this, run 'apm audit --ci'")
    if dup_names and not _single_target(inv):
        for name in dup_names:
            harness = _compare_target(inv, name)
            if harness:
                out.append(f"Compare copies for one harness: apm list {name} --target {harness}")
                break
    ctx = _ctx(inv)
    if ctx.get("has_manifest") is False and len(apm_items) < len(inv.items):
        out.append("Preview adopting these into apm.yml: apm init --discover")
    if not inv.items:
        out.append("Add agent config: apm install <owner/repo>")
    return out[:2]


def _order_rule_line(inv: Inventory, items: Sequence[Item]) -> list[Line]:
    target = _single_target(inv)
    names = {item.name for item in items}
    kinds = sorted(
        {item.kind for item in items if sum(1 for i in items if i.name == item.name) > 1}
    )
    if not target or not kinds or len(names) == len(items):
        return []
    rules = (_ctx(inv).get("order_rules") or {}).get(target) or {}
    out: list[Line] = []
    for kind in kinds:
        rule = rules.get(kind) or {}
        if rule.get("text"):
            url = f" ({rule['url']})" if rule.get("url") else ""
            out.extend(_info(f"[i] {clean(rule['text'])}{clean(url)}"))
        else:
            out.extend(_info(f"[i] {clean(target)} documents no order for same-name {kind}s"))
    return out


def _not_read_clauses(inv: Inventory, opts: RenderOptions) -> list[str]:
    ctx = _ctx(inv)
    clauses: list[str] = []
    not_read = ctx.get("scopes_not_read") or []
    if not_read:
        scopes = " and ".join(str(cell.get("scope")) for cell in not_read)
        reasons = ", ".join(sorted({str(cell.get("reason", "")).upper() for cell in not_read}))
        clauses.append(f"{scopes} scope ({reasons})")
    ancestor = ctx.get("ancestor_manifest")
    project = _roots(inv).get("project")
    if ancestor and project:
        # The producer gives a POSIX path relative to the project ("../apm.yml").
        absolute = ancestor if os.path.isabs(ancestor) else os.path.join(project, ancestor)
        absolute = os.path.normpath(absolute)
        rel = _slashes(os.path.relpath(absolute, project))
        parent = display_path(os.path.dirname(absolute), None, _home(inv, opts))
        clauses.append(
            f"{clean(rel)} and skill folders above this one (run 'apm list' in {clean(parent)})"
        )
    clauses.extend(f"{clean(h)} (no documented sources yet)" for h in ctx.get("skipped") or [])
    return clauses


def _visible_channels(inv: Inventory, opts: RenderOptions) -> list:
    os_name = opts.os_name or current_os()
    return [nv for nv in inv.not_visible if not nv.os or os_name in nv.os]


def _org_files(inv: Inventory, opts: RenderOptions) -> list[str]:
    return [
        display_path(cell.source, None, _home(inv, opts))
        for cell in inv.coverage
        if cell.scope == "system" and cell.status == "read"
    ]


def visibility_line(inv: Inventory, opts: RenderOptions) -> list[Line]:
    """``[i] Not read: ... Not visible to APM: ... (apm list -v)``, the last line."""
    segments: list[str] = []
    not_read = _not_read_clauses(inv, opts)
    if not_read:
        segments.append(f"Not read: {'; '.join(not_read)}")
    channels = [f"{clean(nv.harness)} {clean(nv.channel)}" for nv in _visible_channels(inv, opts)]
    if channels and not opts.verbose:
        segments.append(f"Not visible to APM: {', '.join(channels)} (apm list -v)")
    org = _org_files(inv, opts)
    if org:
        paths = ", ".join(clean(p) for p in org)
        segments.append(f"Org files read: {paths}. They do not establish which policy applies")
    if not segments:
        return []
    text = ". ".join(segments) + ("." if org else "")
    return _info(f"[i] {text}")


# Coverage cells for lockfile rows APM recorded but cannot list (lens/apm_layers.py).
_RECORDED_REASON = "recorded "
_NOT_CONFINED_REASON = "recorded path outside or not confined"
_SOURCE_WITHHELD = "(recorded path not shown)"


def _not_confined(cell) -> bool:
    return cell.reason.startswith(_NOT_CONFINED_REASON)


def cell_source(cell, inv: Inventory, opts: RenderOptions) -> str:
    """The display source of a coverage cell; a not-confined record is never echoed."""
    if _not_confined(cell):
        return _SOURCE_WITHHELD
    return clean(display_path(cell.source, _roots(inv).get("project"), _home(inv, opts)))


def unreadable_lines(inv: Inventory, opts: RenderOptions) -> list[Line]:
    """One ``[!]`` line per unreadable file and per recorded row APM cannot list."""
    out: list[Line] = []
    for cell in inv.coverage:
        recorded = cell.reason.startswith(_RECORDED_REASON)
        if cell.status != "unreadable" and not (cell.status == "unsupported" and recorded):
            continue
        reason = clean(cell.reason)
        if recorded and _not_confined(cell):
            text = f"[!] Not listed: a {clean(cell.harness)} {cell.scope} record: {reason}"
        elif recorded:
            text = (
                f"[!] Not listed: {cell_source(cell, inv, opts)} ({clean(cell.harness)}): {reason}"
            )
        else:
            detail = f" ({reason})" if reason else ""
            text = f"[!] Could not read {cell_source(cell, inv, opts)}{detail}; its items are not listed"
        if all(line[0][0] != text for line in out):
            out.extend(_info(text, "yellow"))
    return out


def verbose_blocks(inv: Inventory, opts: RenderOptions) -> list[Line]:
    """``-v``: the Sources read and Not visible to APM blocks."""
    out: list[Line] = []
    if inv.coverage:
        out.append((("", None),))
        out.append((("Sources read", "bold"),))
        rows = [
            (
                clean(cell.harness),
                cell.scope,
                cell.status,
                cell_source(cell, inv, opts) + (f" ({clean(cell.reason)})" if cell.reason else ""),
            )
            for cell in inv.coverage
        ]
        out.extend(_aligned(rows))
    channels = _visible_channels(inv, opts)
    if channels:
        out.append((("", None),))
        out.append((("Not visible to APM", "bold"),))
        out.extend(
            _aligned([(clean(nv.harness), clean(nv.channel), clean(nv.doc_url)) for nv in channels])
        )
    return out


def _aligned(rows: Sequence[Sequence[str]]) -> list[Line]:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    out: list[Line] = []
    for row in rows:
        cells = [cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])] + [row[-1]]
        out.append((("  " + "  ".join(cells), None),))
    return out


# -- whole views ---------------------------------------------------------------


def inventory_lines(inv: Inventory, opts: RenderOptions) -> list[Line]:
    """The unfiltered view: header, table, summary, copies, hints, footer."""
    out = header_lines(inv, opts)
    out.append((("", None),))
    out.extend(table_lines(inv.items, inv, opts))
    if inv.items:
        out.append((("", None),))
    out.extend(unreadable_lines(inv, opts))
    out.append(((summary_line(inv), None),))
    dup_names = sorted({entry["name"] for entry in duplicates(inv)}, key=str.casefold)
    if dup_names and not _single_target(inv):
        out.extend(
            _info(f"[i] Same name in more than one place: {', '.join(clean(n) for n in dup_names)}")
        )
    out.extend(_order_rule_line(inv, inv.items))
    for hint in hints(inv, opts, dup_names):
        out.extend(_info(f"[>] {clean(hint)}"))
    out.extend(visibility_line(inv, opts))
    if opts.verbose:
        out.extend(verbose_blocks(inv, opts))
    return out


def match_name(inv: Inventory, name: str) -> NameMatch:
    """Exact, case-insensitive matching of ``apm list NAME`` (report 2.1)."""
    wanted = name.casefold()
    if wanted.startswith("personal:"):
        profiles = sorted({i.source.profile for i in inv.items if _profile_id(i) == wanted})
        return NameMatch((), (), tuple(p for p in profiles if p))
    items = tuple(
        i
        for i in inv.items
        if i.name.casefold() == wanted or (i.source.plugin_id or "").casefold() == wanted
    )
    packages = sorted(
        {
            i.source.package
            for i in inv.items
            if is_apm(i) and i.source.package and _package_matches(i.source.package, wanted)
        }
    )
    return NameMatch(items, tuple(packages), ())


def _profile_id(item: Item) -> str:
    profile = item.source.profile or ""
    if item.source.layer != "apm-profile" or not profile:
        return ""
    full = profile if profile.startswith("personal:") else f"personal:{profile}"
    return full.casefold()


def _package_matches(package: str, wanted: str) -> bool:
    lowered = package.casefold()
    return lowered == wanted or lowered.rsplit("/", 1)[-1] == wanted


def no_match_line(inv: Inventory, name: str) -> str:
    return f"No item, package or profile named '{clean(name)}' in the sources read ({scopes_phrase(inv)})."


def _block_label(label: str, value: str) -> Line:
    return ((f"    {label.ljust(11)}{value}", None),)


def _item_source_line(item: Item) -> str:
    text = source_text(item)
    if is_apm(item):
        locked = _locked_text(item.source.locked)
        if locked:
            text += f" {clean(locked)}"
        if item.source.declared_in:
            text += f", declared in {clean(item.source.declared_in)}"
    return text


def _content_line(loc: Location) -> str | None:
    ev = loc.evidence
    if ev.content == "not-checked":
        return None
    return f"{ev.content}: {clean(ev.reason)}" if ev.reason else ev.content


def item_drilldown_lines(match: NameMatch, inv: Inventory, opts: RenderOptions) -> list[Line]:
    items = sorted(match.items, key=_sort_key)
    if _single_target(inv):
        out = table_lines(items, inv, opts, sections=False)
        out.extend(_order_rule_line(inv, items))
        return out
    first = items[0]
    locations = sum(len(i.locations) for i in items)
    title = f"{first.kind} {clean(first.name)} ({plural(len(items), 'item')}, {plural(locations, 'location')})"
    out: list[Line] = [((title, "bold"),), (("", None),)]
    for item in items:
        for loc in item.locations:
            out.append(
                (
                    (
                        f"  {item.scope.ljust(7)}  {clean(_location_display(item, loc, inv, opts))}",
                        None,
                    ),
                )
            )
            out.append(_block_label("Source", _item_source_line(item)))
            content = _content_line(loc)
            if content:
                out.append(_block_label("Content", content))
            if loc.evidence.configured:
                out.append(_block_label("Configured", _configured_text(loc, inv, opts)))
            names = [clean(ref.harness) for ref in loc.harnesses if ref.detected]
            out.append(_block_label("Harnesses", ", ".join(names) or "-"))
            if not names and loc.targets:
                out.append(_block_label("Deployed", f"for {', '.join(loc.targets)}"))
    out.append((("", None),))
    out.append(((_drilldown_summary(items), None),))
    for hint in _item_hints(items, inv, opts, match.types):
        out.extend(_info(f"[>] {hint}"))
    return out


def _configured_text(loc: Location, inv: Inventory, opts: RenderOptions) -> str:
    ev = loc.evidence
    value = clean(ev.configured or "")
    if ev.evidence_source:
        where = display_path(ev.evidence_source, _roots(inv).get("project"), _home(inv, opts))
        return f"{value} in {clean(where)}"
    return f"{value} ({clean(ev.reason)})" if ev.reason else value


def _drilldown_summary(items: Sequence[Item]) -> str:
    counts = Counter(state_word(i.state) if is_apm(i) else "not installed by APM" for i in items)
    order = [*APM_STATES, "not installed by APM"]
    if len(items) == 1:
        state = next(iter(counts))
        return f"1 item: {state}"
    parts = [f"{counts[key]} {key}" for key in order if counts.get(key)]
    return f"{plural(len(items), 'item')}: {', '.join(parts)}"


def _item_hints(
    items: Sequence[Item], inv: Inventory, opts: RenderOptions, types: int
) -> list[str]:
    from ..core.remediation import LOCAL_EDITS_EXPORT, RESTORE_EDITED

    out: list[str] = []
    modified = [i for i in items if is_apm(i) and i.state == "modified"]
    if len(modified) == 1 and modified[0].locations:
        item = modified[0]
        loc = _edited_location(item)
        restore = RESTORE_EDITED.bind(subject="the edited file").sentence().rstrip(".")
        out.append(f"{restore}, or upstream your edit: {LOCAL_EDITS_EXPORT.command}")
        out.append(f"Full provenance: apm view --file {_view_file_path(item, loc, inv, opts)}")
    missing = [i for i in items if is_apm(i) and i.state == "missing"]
    if missing:
        out.append(_missing_hint(len(missing)))
    if len(items) > 1 and types == 1:
        harness = _compare_target(inv, items[0].name)
        if harness:
            out.append(
                f"Compare copies for one harness: apm list {clean(items[0].name)} --target {harness}"
            )
    return out[:2]


def _members_table(items: Sequence[Item], inv: Inventory, opts: RenderOptions) -> list[Line]:
    """NAME / KIND / HARNESSES / STATE rows for a package or profile drill-down."""
    header = _ctx(inv).get("harnesses") or []
    ordered = sorted(items, key=lambda i: (_kind_rank(i.kind), *_sort_key(i)))
    rows = [[clean(i.name), i.kind, harness_cell(i, header), state_word(i.state)] for i in ordered]
    names = ("NAME", "KIND", "HARNESSES", "STATE")
    widths = [max(len(names[c]), *(len(r[c]) for r in rows)) for c in range(4)]
    out: list[Line] = [_format_row(names, widths, False)]
    for item, row in zip(ordered, rows, strict=True):
        out.append(_format_row(row, widths, True))
        if opts.verbose:
            out.extend(_detail_lines(item, inv, opts))
    return out


def package_drilldown_lines(package: str, inv: Inventory, opts: RenderOptions) -> list[Line]:
    items = [i for i in inv.items if is_apm(i) and i.source.package == package]
    first = items[0]
    locked = _locked_text(first.source.locked)
    declared = (
        f"; declared in {clean(first.source.declared_in)}" if first.source.declared_in else ""
    )
    title = (
        f"apm {clean(package)}"
        + (f" {clean(locked)}" if locked else "")
        + f" ({first.scope}{declared})"
    )
    out: list[Line] = [((title, "bold"),), (("", None),)]
    out.extend(_members_table(items, inv, opts))
    counts = summary(replace(inv, items=tuple(items)))
    phrase = _apm_state_phrase(counts["apm"], len(items), say_all=False)
    out.append((("", None),))
    out.append(
        (
            (
                f"{plural(len(items), 'item')} in {plural(counts['locations'], 'location')} from {clean(package)}: {phrase}",
                None,
            ),
        )
    )
    return out


def profile_drilldown_lines(profile: str, inv: Inventory, opts: RenderOptions) -> list[Line]:
    items = [
        i for i in inv.items if i.source.layer == "apm-profile" and i.source.profile == profile
    ]
    label = profile if profile.startswith("personal:") else f"personal:{profile}"
    out: list[Line] = [((f"{clean(label)} (receipts for this checkout)", "bold"),), (("", None),)]
    out.extend(_members_table(items, inv, opts))
    out.append((("", None),))
    out.extend(_info("[i] CI and apm pack do not read personal profile state."))
    return out


def name_lines(match: NameMatch, inv: Inventory, opts: RenderOptions) -> list[Line]:
    """Drill-down view: items, then packages, then profiles."""
    blocks: list[list[Line]] = []
    if match.items:
        blocks.append(item_drilldown_lines(match, inv, opts))
    for package in match.packages:
        block = package_drilldown_lines(package, inv, opts)
        if match.types == 1:
            scope_flag = (
                " -g"
                if any(i.scope == "user" and i.source.package == package for i in inv.items)
                else ""
            )
            block.append((("", None),))
            block.extend(_info(f"[>] Remove with: apm uninstall{scope_flag} {clean(package)}"))
        blocks.append(block)
    for profile in match.profiles:
        blocks.append(profile_drilldown_lines(profile, inv, opts))
    out: list[Line] = []
    for index, block in enumerate(blocks):
        if index:
            out.append((("", None),))
        out.extend(block)
    return out


def lines(inv: Inventory, opts: RenderOptions) -> list[Line]:
    """Every output line as styled segments (styles are emphasis only)."""
    if opts.name:
        match = match_name(inv, opts.name)
        if not match.found:
            return [((no_match_line(inv, opts.name), None),)]
        return _wrap_notices(name_lines(match, inv, opts), opts.width)
    return _wrap_notices(inventory_lines(inv, opts), opts.width)


def plain(rendered: Iterable[Line]) -> str:
    return "\n".join("".join(seg for seg, _ in line).rstrip() for line in rendered) + "\n"


def text(inv: Inventory, opts: RenderOptions | None = None) -> str:
    """Render *inv* as plain text (no styling)."""
    return plain(lines(inv, opts or RenderOptions()))


# -- JSON ------------------------------------------------------------------------


def _drop_none(data: dict, keep: Iterable[str] = ()) -> dict:
    kept = set(keep)
    return {k: v for k, v in data.items() if v is not None or k in kept}


def _strip_controls(value: str, cap: int) -> str:
    stripped = "".join(ch for ch in value if ord(ch) >= 0x20 and ord(ch) != 0x7F)
    return stripped[:cap]


def _source_json(item: Item) -> dict:
    src = item.source
    self_reported = None
    if src.self_reported:
        self_reported = {
            str(k): _strip_controls(str(v), _SELF_REPORTED_CAP)
            for k, v in src.self_reported.items()
        }
    locked = None
    if src.locked:
        locked = {k: src.locked[k] for k in ("ref", "commit", "version") if src.locked.get(k)}
    return _drop_none(
        {
            "layer": src.layer,
            "owner": src.owner,
            "tier": src.tier,
            "package": src.package,
            "profile": src.profile,
            "plugin_id": src.plugin_id,
            "record_kind": src.record_kind,
            "where": src.where,
            "declared_in": src.declared_in,
            "locked": locked,
            "self_reported": self_reported,
        }
    )


def _location_json(loc: Location) -> dict:
    ev = loc.evidence
    return _drop_none(
        {
            "path": loc.path,
            "entry": loc.entry,
            "targets": list(loc.targets),
            "harnesses": [
                _drop_none(
                    {
                        "harness": ref.harness,
                        "detected": ref.detected,
                        "order": ref.order,
                        "order_rank": ref.order_rank,
                        "rule_url": ref.rule_url,
                    },
                    keep=("order", "order_rank"),
                )
                for ref in loc.harnesses
            ],
            "evidence": _drop_none(
                {
                    "declared": ev.declared,
                    "present": ev.present,
                    "configured": ev.configured,
                    "content": ev.content,
                    "content_check": ev.content_check,
                    "evidence_source": ev.evidence_source,
                    "reason": ev.reason,
                }
            ),
        }
    )


def item_json(item: Item) -> dict:
    data: dict = {"kind": item.kind, "name": item.name, "scope": item.scope}
    if item.description is not None:
        data["description"] = _strip_controls(item.description, _DESCRIPTION_CAP)
    if item.mcp is not None:
        data["mcp"] = {k: item.mcp[k] for k in _MCP_KEYS if k in item.mcp}
    data["source"] = _source_json(item)
    data["state"] = item.state
    data["locations"] = [_location_json(loc) for loc in item.locations]
    return data


def _context_json(inv: Inventory) -> dict:
    ctx = _ctx(inv)
    return {
        "roots": {k: v for k, v in (ctx.get("roots") or {}).items() if v is not None},
        "scopes": list(ctx.get("scopes") or []),
        "scopes_not_read": [dict(c) for c in ctx.get("scopes_not_read") or []],
        "harnesses": list(ctx.get("harnesses") or []),
        "skipped": list(ctx.get("skipped") or []),
        "target": _single_target(inv),
        "profiles_applied": list(ctx.get("profiles_applied") or []),
        "name": ctx.get("name"),
    }


def envelope(*, ok: bool, apm_version: str | None = None) -> dict:
    if apm_version is None:
        from ..version import get_version

        apm_version = get_version()
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "list",
        "apm_version": apm_version,
        "ok": ok,
    }


def json(inv: Inventory, *, apm_version: str | None = None) -> dict:
    """The ``-f json`` document (always complete; ``-v`` has no effect)."""
    ordered = [item for _, members in grouped(inv.items) for item in members]
    doc = envelope(ok=True, apm_version=apm_version)
    doc.update(
        {
            "context": _context_json(inv),
            "summary": summary(inv),
            "items": [item_json(item) for item in ordered],
            "duplicates": duplicates(inv),
            "coverage": [
                _drop_none(
                    {
                        "harness": c.harness,
                        "scope": c.scope,
                        "source": _SOURCE_WITHHELD if _not_confined(c) else c.source,
                        "status": c.status,
                        "reason": c.reason or None,
                        "doc_url": c.doc_url or None,
                    }
                )
                for c in inv.coverage
            ],
            "not_visible": [
                {
                    "harness": nv.harness,
                    "channel": nv.channel,
                    "os": list(nv.os),
                    "doc_url": nv.doc_url,
                }
                for nv in inv.not_visible
            ],
        }
    )
    return doc


def error_json(code: str, message: str, *, apm_version: str | None = None) -> dict:
    doc = envelope(ok=False, apm_version=apm_version)
    doc["errors"] = [{"code": code, "message": printable_ascii_text(message)}]
    return doc


def filtered(inv: Inventory, match: NameMatch) -> Inventory:
    """The inventory restricted to a NAME match (for JSON)."""
    keep: list[Item] = list(match.items)
    seen = {id(i) for i in keep}
    for item in inv.items:
        if id(item) in seen:
            continue
        if (is_apm(item) and item.source.package in match.packages) or (
            item.source.layer == "apm-profile" and item.source.profile in match.profiles
        ):
            keep.append(item)
    return replace(inv, items=tuple(keep))
