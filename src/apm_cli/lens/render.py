"""Render a lens :class:`~apm_cli.lens.model.Inventory` as text or JSON.

Pure functions: no filesystem, network or console access. Every harness
name, record kind, channel and order rule comes from the inventory data;
nothing vendor-specific is hard-coded here. Text output is printable ASCII.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from ..utils.diagnostics import printable_ascii_text
from . import verdict
from .model import APM_LAYERS, KINDS, STATES, Inventory, Item, Location

SCHEMA_VERSION = 1
SCOPE_NOTE = "local files only; not the effective org-managed policy"

KIND_ORDER = KINDS
APM_STATES = tuple(state for state in STATES if state != "found")
_SCOPE_RANK = {"project": 0, "user": 1, "system": 2}
_MCP_KEYS = ("transport", "arg_count", "env_keys", "url_origin", "header_keys")
_DESCRIPTION_CAP = 1024
_SELF_REPORTED_CAP = 256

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
    # ``-t`` (text): absolute folders to keep, and the harness home folders among them.
    target_folders: tuple[str, ...] = ()
    harness_homes: tuple[str, ...] = ()
    # ``apm list FOLDER``: the absolute folder asked for.
    folder: str | None = None
    # NAME / FOLDER text: native plugin roots compared with the lock (lens.plugin_roots).
    plugin_roots: tuple = ()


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


def detected_harnesses(item: Item) -> list[str]:
    names: set[str] = set()
    for loc in item.locations:
        names.update(ref.harness for ref in loc.harnesses if ref.detected)
    return sorted(names)


# -- summary and duplicates ----------------------------------------------------


def summary(inv: Inventory) -> dict:
    """The JSON ``summary`` object, counting logical items (not projections)."""
    apm = dict.fromkeys(APM_STATES, 0)
    not_apm = not_checked = 0
    for item in inv.items:
        if is_apm(item) and not item.source.removed:  # a kept edit of a removed package
            # is the developer's now, never counted as APM's (#6972)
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


def duplicates(inv: Inventory) -> list[dict]:
    counts = Counter((item.kind, item.name) for item in inv.items)
    return [
        {"kind": kind, "name": name, "count": count}
        for (kind, name), count in sorted(counts.items(), key=lambda kv: (kv[0][0], kv[0][1]))
        if count > 1
    ]


# -- header --------------------------------------------------------------------


def _single_target(inv: Inventory) -> str | None:
    target = _ctx(inv).get("target")  # architecture-authority-exempt: display-row
    return target if isinstance(target, str) and target else None


# -- table ---------------------------------------------------------------------


def _sort_key(item: Item) -> tuple:
    return (item.name.casefold(), _SCOPE_RANK.get(item.scope, 9), source_text(item))


def _kind_rank(kind: str) -> tuple[int, str]:
    return (KIND_ORDER.index(kind) if kind in KIND_ORDER else len(KIND_ORDER), kind)


def grouped(items: Iterable[Item]) -> list[tuple[str, list[Item]]]:
    by_kind: dict[str, list[Item]] = {}
    for item in items:
        by_kind.setdefault(item.kind, []).append(item)
    return [
        (kind, sorted(by_kind[kind], key=_sort_key)) for kind in sorted(by_kind, key=_kind_rank)
    ]


# -- footer --------------------------------------------------------------------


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


# -- whole views ---------------------------------------------------------------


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


# -- v25 copies: one row per copy, grouped by folder ---------------------------
# A copy is a file, a folder, or an entry inside a config file. No reader
# claims: which copy a harness loads is up to that harness.

WIDTH = 80
NOT_VISIBLE = "[i] Some agent config is not visible to APM: microsoft.github.io/apm/not-visible"
HARNESS_LOADS = "[i] Which copy a harness loads is up to that harness: see its docs"
SAME_AS_NOTE = "[i] same as: identical bytes to that package's copy; not proof of origin"
MODIFIED_NOTE = "[i] modified: apm install will not overwrite your edit; it keeps it and says so"
PLUGIN_ROOTS_HEADER = "Native plugin roots, compared with apm.lock.yaml (not counted above):"
PLUGIN_ROOTS_NOTE = (
    "matches or modified: a plugin root's files against the fingerprint apm.lock.yaml"
    " records; it does not say which copy a harness loads"
)

KIND_WORDS = {
    "skill": "skill",
    "agent": "agent",
    "instruction": "instruction",
    "prompt": "prompt",
    "command": "command",
    "hook": "hook",
    "mcp": "MCP server",
    "plugin": "plugin",
    "canvas": "canvas",
}
# Per-location state -> the STATUS word (the state literals belong to verdict.py).
STATUS_WORDS = {
    "ok": "locked",
    "modified": "modified",
    "missing": "missing",
    "orphaned": "orphaned",
    "unverifiable": "edits not tracked",
    "found": "untracked",
}
# An unchanged receipt-only copy of a personal harness: this clone's, never locked.
PERSONAL = "personal"
NOT_CHECKED = "not checked"
# A kept personal edit of a package the lock dropped (#6972): never an APM copy now.
KEPT = "kept"
NO_PACKAGE = "no APM package"
_APM_STATUSES = ("locked", PERSONAL, "modified", "missing", "orphaned", "edits not tracked")


@dataclass(frozen=True)
class Copy:
    """One physical copy, as ``apm list`` shows it."""

    item: Item
    loc: Location
    folder: str  # display heading (``./...``, ``~/...`` or absolute)
    folder_abs: str
    name: str  # the row NAME: folder + NAME is the exact path (or the config key)
    path: str  # display path of the copy
    status: str
    package: str
    files: str = "only copy"

    @property
    def apm(self) -> bool:
        return self.item.source.layer in APM_LAYERS

    @property
    def kind(self) -> str:
        return KIND_WORDS.get(self.item.kind, self.item.kind)

    @property
    def scope(self) -> str:
        return self.item.scope


@dataclass(frozen=True)
class Places:
    """Where the copies were looked for (display strings)."""

    project: str | None
    home: tuple[str, ...]


# -- derivation ------------------------------------------------------------------


def _under(path: str, root: str) -> bool:
    try:
        root_abs = os.path.abspath(root)
        return os.path.commonpath([os.path.abspath(path), root_abs]) == root_abs
    except ValueError:
        return False


def show(path: str, places: Places) -> str:
    """``./rel`` under the project, ``~/rel`` under home, else absolute."""
    if not path or not os.path.isabs(path):
        return _slashes(path or "")
    if places.project and _under(path, places.project):
        rel = os.path.relpath(path, places.project)
        return "." if rel == "." else "./" + _slashes(rel)
    for home in places.home:
        if home and _under(path, home):
            rel = os.path.relpath(path, home)
            return "~" if rel == "." else "~/" + _slashes(rel)
    return _slashes(path)


def _split(item: Item, loc: Location) -> tuple[str, str]:
    """``(folder, name)``: the config file and key, or the parent and the file name."""
    if loc.entry is not None:
        return loc.path, item.name
    where = item.source.where
    if where and os.path.isabs(where) and _under(loc.path, where):
        rel = os.path.relpath(loc.path, where)
        if rel != "." and os.sep + ".." not in os.sep + rel and "/" in _slashes(rel):
            return where, _slashes(rel)
    return os.path.dirname(loc.path), os.path.basename(loc.path)


_HEX = frozenset("0123456789abcdef")
_COMMIT_LENGTHS = (40, 64)


def _short(ref: str) -> str:
    """A full commit id as its 7-character prefix (a branch, tag or version is kept)."""
    if len(ref) in _COMMIT_LENGTHS and set(ref.lower()) <= _HEX:
        return ref[:7]
    return ref


def _pin(item: Item) -> str:
    locked = item.source.locked or {}
    ref = _short(str(locked.get("ref") or ""))
    commit = str(locked.get("commit") or "")[:7]
    version = locked.get("version") or ""
    return str(ref or commit or version)


def package_cell(item: Item) -> str:
    """``name@pin`` of the APM package a copy came from, or why there is none."""
    src = item.source
    if src.layer == "apm-profile" and src.profile:
        return src.profile if src.profile.startswith("personal:") else f"personal:{src.profile}"
    if src.layer not in APM_LAYERS:
        return NO_PACKAGE
    if src.personal:
        inner = package_cell(replace(item, source=replace(src, personal=False, removed=False)))
        if src.removed:
            return f"- (was {inner})"
        return PERSONAL if inner == "this project" else f"{PERSONAL}:{inner}"
    package = src.package or ""
    if not package:
        return "this project"
    pin = _pin(item)
    if package.startswith(("local:", "./", "../", "/")):
        local = package[len("local:") :] if package.startswith("local:") else package
        local = _slashes(local)
        if not local.startswith(("./", "../", "/")):
            local = "./" + local
        return f"{local}@{pin}" if pin else local
    short = package.rstrip("/").rsplit("/", 1)[-1]
    return f"{short}@{pin}" if pin else short


def status_cell(item: Item, loc: Location) -> str:
    if item.source.layer == "not-checked":
        return NOT_CHECKED
    if item.source.layer not in APM_LAYERS:
        return STATUS_WORDS["found"]
    if item.source.removed:
        return KEPT
    word = STATUS_WORDS.get(verdict.state(loc.evidence), NOT_CHECKED)
    return PERSONAL if item.source.personal and word == STATUS_WORDS["ok"] else word


def copies(inv: Inventory, places: Places) -> list[Copy]:
    """Every copy in *inv*, labelled; ``files`` compares same-name copies by content."""
    out: list[Copy] = []
    for item in inv.items:
        for loc in item.locations:
            folder_abs, name = _split(item, loc)
            out.append(
                Copy(
                    item=item,
                    loc=loc,
                    folder=show(folder_abs, places),
                    folder_abs=folder_abs,
                    name=name,
                    path=show(loc.path, places) + (f"#{loc.entry}" if loc.entry else ""),
                    status=status_cell(item, loc),
                    package=package_cell(item),
                )
            )
    groups: dict[tuple[str, str], list[int]] = {}
    for index, cp in enumerate(out):
        groups.setdefault((cp.item.kind, cp.item.name), []).append(index)
    labelled = list(out)
    for members in groups.values():
        peers = [out[i] for i in members]
        for i in members:
            labelled[i] = _with_files(out[i], peers)
    return labelled


def _with_files(cp: Copy, peers: Sequence[Copy]) -> Copy:
    return replace(cp, files=files_label(cp, peers))


def _same(a: Copy, b: Copy) -> bool | None:
    if a.loc.content_class is None or b.loc.content_class is None:
        return None
    return a.loc.content_class == b.loc.content_class


def files_label(cp: Copy, peers: Sequence[Copy]) -> str:
    """How this copy's files compare with the other copies of its name."""
    others = [p for p in peers if p is not cp and p.loc is not cp.loc]
    if not others:
        return "only copy"
    if cp.status == "modified":
        reason = (cp.loc.evidence.reason or "").strip()
        return f"edited: {reason}" if reason else "edited since install"
    if cp.status == "missing":
        return "not on disk"
    if cp.apm:
        return _apm_label(cp, others)
    return _untracked_label(cp, others)


def _apm_label(cp: Copy, others: Sequence[Copy]) -> str:
    if cp.status in ("locked", PERSONAL):
        return "as installed"
    ref = [p for p in others if p.status == "locked" and p.package == cp.package]
    if not ref:
        return "not recorded"
    same = _same(cp, ref[0])
    if same is None:
        return "not compared"
    return ("same as " if same else "different from ") + ref[0].package


def _untracked_label(cp: Copy, others: Sequence[Copy]) -> str:
    compared = [p for p in others if p.loc.content_class is not None]
    if cp.loc.content_class is None or not compared:
        return "not compared"
    apm_peers = [p for p in compared if p.apm]
    match = next((p for p in apm_peers if _same(cp, p)), None)
    if match is not None:
        return "same as " + match.package
    if apm_peers:
        packages = sorted({p.package for p in apm_peers})
        return "different from " + (packages[0] if len(packages) == 1 else "every APM copy")
    match = next((p for p in compared if _same(cp, p)), None)
    if match is not None:
        return "same as " + match.path
    return "different from " + (compared[0].path if len(others) == 1 else "the other copies")


def counts(cps: Sequence[Copy]) -> dict:
    """The footer numbers; ``-f json`` publishes the same as ``summary.copies``."""
    status = Counter(cp.status for cp in cps)
    return {
        "total": len(cps),
        "locked": status["locked"],
        "personal": status[PERSONAL],
        "modified": status["modified"],
        "missing": status["missing"],
        "orphaned": status["orphaned"],
        "edits_not_tracked": status["edits not tracked"],
        "untracked": status["untracked"],
        "kept": status[KEPT],
        "not_checked": status[NOT_CHECKED],
        "project_scope": sum(1 for cp in cps if cp.scope == "project"),
        "user_scope": sum(1 for cp in cps if cp.scope == "user"),
    }


def different_files(cps: Sequence[Copy]) -> list[str]:
    """Names with two or more copies here whose files differ."""
    classes: dict[tuple[str, str], set[int]] = {}
    for cp in cps:
        if cp.loc.content_class is not None:
            classes.setdefault((cp.item.kind, cp.item.name), set()).add(cp.loc.content_class)
    return sorted({name for (_, name), found in classes.items() if len(found) > 1})


# -- text building blocks ----------------------------------------------------------

Lines = list[str]


def _words(text: str) -> list[str]:
    """Words, with a short parenthetical such as ``(user scope)`` kept as one."""
    words: list[str] = []
    for word in text.split(" "):
        if words and words[-1].startswith("(") and ")" not in words[-1] and len(words[-1]) < 24:
            words[-1] += " " + word
        else:
            words.append(word)
    return words


def wrap(prefix: str, text: str, indent: int = 4) -> Lines:
    out: Lines = []
    line = prefix
    for word in _words(text):
        if len(line) + 1 + len(word) > WIDTH and line.strip():
            out.append(line.rstrip())
            line = " " * indent + word
        elif line.strip() and not line.endswith(" "):
            line += " " + word
        else:
            line += word
    out.append(line.rstrip())
    return out


def right(left: str, value: str) -> Lines:
    """*value* right-aligned at column 80, or on its own line when it does not fit."""
    if len(left) + 2 + len(value) <= WIDTH:
        return [left + value.rjust(WIDTH - len(left))]
    return [left, value.rjust(WIDTH)]


def _row(cells: Sequence[str], widths: Sequence[int], status: str, package: str) -> Lines:
    left = "  " + "  ".join(c.ljust(w) for c, w in zip(cells, widths, strict=True)) + "  " + status
    return right(left, package)


def _sorted(cps: Iterable[Copy]) -> list[Copy]:
    return sorted(cps, key=lambda cp: (cp.name, cp.scope != "project", cp.path))


def _folder_key(folder: str) -> tuple[int, str]:
    rank = 0 if folder == "." or folder.startswith("./") else 1 if folder.startswith("~") else 2
    return rank, folder


def runs_line(cp: Copy) -> str | None:
    """What an MCP server or hook runs, without printing commands or values."""
    if cp.item.kind == "mcp":
        mcp = cp.item.mcp or {}
        origin = mcp.get("url_origin")
        transport = str(mcp.get("transport") or "")
        if origin:
            host = str(origin).split("://", 1)[-1].split("/", 1)[0]
            return f"runs: remote ({transport or 'http'}): {host}"
        if transport == "stdio" or not transport:
            return "runs: a local program (stdio)"
        return f"runs: {transport}"
    if cp.item.kind == "hook":
        if cp.loc.path.endswith(".json"):
            return "runs: not inspected"
        return "runs: a script file (contents not inspected)"
    return None


def folder_tables(cps: Sequence[Copy], extra: Callable[[Copy], Lines] | None = None) -> Lines:
    """One block per folder: heading, header row, one row per copy."""
    folders: dict[str, list[Copy]] = {}
    for cp in cps:
        folders.setdefault(cp.folder, []).append(cp)
    out: Lines = []
    for folder in sorted(folders, key=_folder_key):
        members = _sorted(folders[folder])
        widths = [
            max(len(head), *(len(v) for v in values))
            for head, values in (
                ("NAME", [cp.name for cp in members]),
                ("KIND", [cp.kind for cp in members]),
                ("SCOPE", [cp.scope for cp in members]),
            )
        ]
        noun = "copy" if len(members) == 1 else "copies"
        out += ["", f"{folder} ({len(members)} {noun})"]
        out += _row(("NAME", "KIND", "SCOPE"), widths, "STATUS", "PACKAGE@PIN")
        for cp in members:
            out += _row((cp.name, cp.kind, cp.scope), widths, cp.status, cp.package)
            runs = runs_line(cp)
            if runs:
                out.append("    " + runs)
            if extra is not None:
                out += extra(cp)
    return out


def _qualifier(cps: Sequence[Copy]) -> str:
    scopes = sorted({cp.scope for cp in cps}, key=lambda s: s != "project")
    kinds = sorted({cp.kind for cp in cps})
    noun = f"{kinds[0]}s" if len(kinds) == 1 else "items"
    return f"{' and '.join(scopes)}-scope {noun}"


def summary_block(cps: Sequence[Copy]) -> Lines:
    """``[+]``/``[i]`` copy counts, edits not tracked and different files."""
    n = counts(cps)
    from_apm = n["locked"] + n["personal"] + n["modified"] + n["missing"] + n["orphaned"]
    out: Lines = [""]
    kept_removed = n["kept"]  # outside the APM count
    if from_apm + n["edits_not_tracked"] + kept_removed == 0:
        out.append("[i] No copies from APM packages here.")
    else:
        tail = f", {n['orphaned']} orphaned" if n["orphaned"] else ""
        mine = f"{n['personal']} personal, " if n["personal"] else ""
        out.append(
            f"[+] {from_apm} {'copy' if from_apm == 1 else 'copies'} from APM packages"
            f" checked: {n['locked']} locked, {mine}"
            f"{n['modified']} modified, {n['missing']} missing{tail}."
        )
    out.append(f"    {n['untracked']} untracked (no APM package).")
    if kept_removed:
        kept = kept_removed
        out.append(
            f"[i] {kept} edited {'file' if kept == 1 else 'files'} kept from a removed package"
            " (still excluded from git): delete it, or keep it as yours."
        )
    if n["not_checked"]:
        out.append(f"    {n['not_checked']} not checked.")
    untracked_edits = [cp for cp in cps if cp.status == "edits not tracked"]
    if untracked_edits:
        per_name = Counter(cp.name for cp in untracked_edits)
        names = ", ".join(
            name + (f" ({count} copies)" if count > 1 else "")
            for name, count in sorted(per_name.items())
        )
        out += wrap("    ", f"Edits not tracked ({_qualifier(untracked_edits)}): {names}")
    return out


def different_block(cps: Sequence[Copy]) -> Lines:
    names = different_files(cps)
    if not names:
        return []
    involved = [cp for cp in cps if cp.item.name in names]
    return wrap("[i] ", f"Copies with different files ({_qualifier(involved)}): {', '.join(names)}")


def _hint(label: str, command: str) -> str:
    return f"[>] {label.ljust(28)}{command}"


def top_name(cps: Sequence[Copy]) -> str | None:
    """The name with the most copies (then the most APM copies, then A-Z)."""
    if not cps:
        return None
    total = Counter(cp.item.name for cp in cps)
    apm = Counter(cp.item.name for cp in cps if cp.apm)
    return min(total, key=lambda n: (-total[n], -apm[n], n))


def top_folder(cps: Sequence[Copy]) -> str | None:
    if not cps:
        return None
    folders = Counter(cp.folder for cp in cps if cp.loc.entry is None) or Counter(
        cp.folder for cp in cps
    )
    return min(folders, key=lambda f: (-folders[f], f))


def shell_word(value: str) -> str:
    """*value* as one pasteable shell word (``~`` kept for expansion)."""
    safe = all(ch.isalnum() or ch in "@%+=:,./-_~" for ch in value)
    if safe:
        return value
    head, tail = ("~/", value[2:]) if value.startswith("~/") else ("", value)
    return head + "'" + "'\"'\"'".join(tail.split("'")) + "'"


# -- v25 copy views -------------------------------------------------------------


def _places(inv: Inventory, opts: RenderOptions):
    scopes = _ctx(inv).get("scopes") or []
    project = _roots(inv).get("project") if "project" in scopes else None
    return Places(project=project, home=_home(inv, opts))


def _harness_names(inv: Inventory) -> list[str]:
    return [clean(h) for h in _ctx(inv).get("harnesses") or []]


def _targets(inv: Inventory) -> list[str]:
    target = _single_target(inv)
    names = _ctx(inv).get("targets") or (  # architecture-authority-exempt: display-row
        [target] if target else []
    )
    return [clean(t) for t in names]


def _where_phrase(inv: Inventory, opts: RenderOptions) -> str:
    """``~/Repos/apm (project scope) and ~ (user scope)``, plus scopes not read."""
    ctx = _ctx(inv)
    scopes = list(ctx.get("scopes") or [])
    parts = []
    project = _roots(inv).get("project")
    if "project" in scopes and project:
        parts.append(f"{clean(display_path(project, None, _home(inv, opts)))} (project scope)")
    if "user" in scopes:
        parts.append("~ (user scope)")
    phrase = " and ".join(parts) or "no folders"
    not_read = ctx.get("scopes_not_read") or []
    if not_read:
        skipped = " and ".join(str(cell.get("scope")) for cell in not_read)
        reasons = ", ".join(sorted({str(cell.get("reason", "")).upper() for cell in not_read}))
        phrase += f"; {skipped} scope not read ({reasons})"
    return phrase


def _header(inv: Inventory, opts: RenderOptions, cps) -> list[str]:
    scopes = _ctx(inv).get("scopes") or []
    if "project" not in scopes and "user" in scopes:
        first = "Agent config in your user folders (~, user scope); this project is skipped"
    else:
        first = f"Agent config for {_where_phrase(inv, opts)}"
    harnesses = _harness_names(inv)
    second = (
        f"Harnesses: {', '.join(harnesses)}"
        if harnesses
        else "Harnesses: none detected (see 'apm targets')"
    )
    profiles = [clean(p) for p in _ctx(inv).get("profiles_applied") or []]
    if profiles:
        second += f"; profile: {', '.join(profiles)}"
    third = []
    if harnesses:
        third.append(f"One harness, e.g.: apm list -t {harnesses[0]}")
    name = top_name(cps)
    if name:
        third.append(f"One name, e.g.: apm list {shell_word(clean(name))}")
    out = [*wrap("", first, 0), *wrap("", second, 4)]
    if third:
        out.append("   ".join(third))
    return out


def _footer_extras(inv: Inventory, opts: RenderOptions, cps) -> list[str]:
    """Missing-copy and CI hints, before the navigation hints."""
    out = []
    missing = sum(1 for cp in cps if cp.status == "missing")
    if missing:
        out.append(f"[>] {_missing_hint(missing)}")
    if opts.ci and any(cp.apm and cp.status not in ("locked", PERSONAL) for cp in cps):
        out.append("[>] To gate on this, run 'apm audit --ci'")
    return out


def _with_unreadable(block: list[str], inv: Inventory, opts: RenderOptions) -> list[str]:
    unreadable = [
        wrapped
        for line in unreadable_lines(inv, opts)
        for wrapped in wrap("", "".join(seg for seg, _ in line))
    ]
    return block[:1] + unreadable + block[1:]


def _files_line(cp) -> list[str]:
    return [f"    files: {clean(cp.files)}"]


def _clean_copies(cps):
    return [
        replace(
            cp,
            name=clean(cp.name),
            folder=clean(cp.folder),
            path=clean(cp.path),
            package=clean(cp.package),
        )
        for cp in cps
    ]


def _all_copies(inv: Inventory, opts: RenderOptions):
    return _clean_copies(copies(inv, _places(inv, opts)))


def _in_folders(cp, roots: Sequence[str]) -> bool:
    if any(_is_under(cp.loc.path, root) for root in roots):
        return True
    # Matching only (never what is read): a copy reached through a link.
    real = os.path.realpath(cp.loc.path)
    return real != cp.loc.path and any(_is_under(real, root) for root in roots)


def bare_view(inv: Inventory, opts: RenderOptions) -> list[str]:
    cps = _all_copies(inv, opts)
    out = _header(inv, opts, cps)
    out += folder_tables(cps, _files_line if opts.verbose else None)
    out += _with_unreadable(summary_block(cps), inv, opts)
    out += different_block(cps)
    out += _footer_extras(inv, opts, cps)
    hints = []
    name, folder, harnesses = top_name(cps), top_folder(cps), _harness_names(inv)
    if name:
        hints.append(("One name, e.g.:", f"apm list {shell_word(clean(name))}"))
    if folder:
        hints.append(("One folder, e.g.:", f"apm list {shell_word(folder)}"))
    if harnesses:
        hints.append(("One harness, e.g.:", f"apm list -t {harnesses[0]}"))
    if cps:
        hints.append(("Copies compared by content:", "apm list -v"))
    hints.append(("A ticket:", "apm list -f json"))
    out += [_hint(label, command) for label, command in hints]
    return [*out, NOT_VISIBLE]


def _multi_note(cps) -> list[str]:
    groups: dict[tuple[str, str], list] = {}
    for cp in cps:
        groups.setdefault(
            (cp.item.kind, cp.name if cp.item.kind != "plugin" else cp.item.name), []
        ).append(cp)
    notes = []
    for (kind, _), members in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if len(members) < 2:
            continue
        name = members[0].item.name
        if kind == "plugin":
            notes.append(f"{clean(name)} ({len(members)} plugins)")
            continue
        classes = {cp.loc.content_class for cp in members}
        if None in classes:
            word = "not compared"
        else:
            word = "same files" if len(classes) == 1 else "different files"
        notes.append(f"{clean(name)} ({word})")
    if not notes:
        return []
    return wrap("[i] ", "In more than one folder here: " + ", ".join(notes))


def target_view(inv: Inventory, opts: RenderOptions) -> list[str]:
    places = _places(inv, opts)
    names = ", ".join(_targets(inv)) or "?"
    cps = [cp for cp in _all_copies(inv, opts) if _in_folders(cp, opts.target_folders)]
    homes = ", ".join(show(h, places) for h in opts.harness_homes)
    head = f"Harness: {names}. "
    if homes:
        head += f"Everything under {homes}, plus the folders APM deploys to for {names}"
    else:
        head += f"The folders APM deploys to for {names}"
    out = wrap("", f"{head}, in {_where_phrase(inv, opts)}", 0)
    out += folder_tables(cps, _files_line if opts.verbose else None)
    out += _with_unreadable(summary_block(cps), inv, opts)
    out += _multi_note(cps)
    out += _footer_extras(inv, opts, cps)
    repeated = Counter(cp.item.name for cp in cps if cp.item.kind != "plugin")
    name = min(
        (n for n, c in repeated.items() if c > 1), key=lambda n: (-repeated[n], n), default=None
    )
    name = name or top_name(cps)
    targets = _targets(inv)
    if name and len(targets) == 1:
        out.append(
            f"[>] One name, only {targets[0]} folders: "
            f"apm list {shell_word(clean(name))} -t {targets[0]}"
        )
    return [*out, NOT_VISIBLE]


def plugin_root_lines(checks: Sequence, places: Places) -> list[str]:
    """The separate note on native plugin roots: one line per root, then its path."""
    if not checks:
        return []
    out = ["", PLUGIN_ROOTS_HEADER]
    for check in checks:
        who = f"{check.harness} cache" if check.cache else check.harness
        line = f"{check.plugin} ({who}, {check.scope} scope): {check.content}"
        out += wrap("  ", clean(f"{line}: {check.reason}" if check.reason else line), 6)
        if check.path:
            out.append("    " + clean(show(check.path, places)))
    return [*out, *wrap("[i] ", PLUGIN_ROOTS_NOTE)]


def _origin_line(cp, places) -> str:
    if not cp.apm:
        return "    who put it there is unknown"
    src = cp.item.source
    package = clean(src.package or "this project's apm.yml")
    if src.declared_in:
        where = show(src.declared_in, places)
        if not os.path.isabs(where) and not where.startswith(("./", "../", "~")):
            where = "./" + where
        return f"    from {package}, in {clean(where)}"
    return f"    from {package}"


def _table(rows: Sequence[Sequence[str]], indent: int = 2) -> list[str]:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return [
        (" " * indent + "  ".join(v.ljust(widths[i]) for i, v in enumerate(row))).rstrip()
        for row in rows
    ]


def _name_block(kind_cps, title_suffix: str, places) -> list[str]:
    first = kind_cps[0]
    classes = {cp.loc.content_class for cp in kind_cps}
    n = len(kind_cps)
    head = f"{clean(first.item.name)} ({first.kind}): {n} {'copy' if n == 1 else 'copies'}"
    head += title_suffix
    if n > 1:
        if None in classes:
            head += ", not all compared by content"
        elif len(classes) == 1:
            head += ", all with the same files"
        else:
            head += f", {len(classes)} different sets of files"
    rows = [("NAME", "KIND", "SCOPE", "STATUS", "FILES")] + [
        (
            cp.name if cp.loc.entry else clean(cp.item.name),
            cp.kind,
            cp.scope,
            cp.status,
            clean(cp.files),
        )
        for cp in kind_cps
    ]
    table = _table(rows)
    out = [head, "", table[0], *right("    PATH", "PACKAGE@PIN")]
    for line, cp in zip(table[1:], kind_cps, strict=True):
        out.append(line)
        out += right(f"    {cp.path}", cp.package)
        out.append(_origin_line(cp, places))
    return out


def name_view(match: NameMatch, inv: Inventory, opts: RenderOptions) -> list[str]:
    places = _places(inv, opts)
    if not match.items:
        return _package_view(match, inv, opts)
    wanted = {id(item) for item in match.items}
    cps = [cp for cp in _all_copies(inv, opts) if id(cp.item) in wanted]
    targets = _targets(inv)
    suffix = ""
    if opts.target_folders:
        cps = [cp for cp in cps if _in_folders(cp, opts.target_folders)]
        suffix = f" in {', '.join(targets)}'s folders"
    by_kind: dict[str, list] = {}
    for cp in sorted(cps, key=lambda cp: (not cp.apm, cp.path)):
        by_kind.setdefault(cp.item.kind, []).append(cp)
    out: list[str] = []
    for kind_cps in by_kind.values():
        out += ([""] if out else []) + _name_block(kind_cps, suffix, places)
    if not cps:
        out.append(f"{clean(match.items[0].name)}: no copies in {', '.join(targets)}'s folders")
    out += plugin_root_lines(opts.plugin_roots, places)
    out.append("")
    if any(cp.files.startswith("same as ") for cp in cps):
        out.append(SAME_AS_NOTE)
    out.append(HARNESS_LOADS)
    modified = [cp for cp in cps if cp.status == "modified"]
    if modified:
        out.append(MODIFIED_NOTE)
        if any(cp.scope == "project" for cp in modified):
            out.append("[>] Send the edit upstream: apm export-patch")
    out += _footer_extras(inv, opts, cps)
    harnesses = _harness_names(inv)
    if not opts.target_folders and harnesses and cps:
        name = shell_word(clean(match.items[0].name))
        out.append(f"[>] Only one harness's folders, e.g.: apm list {name} -t {harnesses[0]}")
    return [*out, NOT_VISIBLE]


def _package_view(match: NameMatch, inv: Inventory, opts: RenderOptions) -> list[str]:
    members = filtered(inv, match)
    cps = _all_copies(members, opts)
    if match.packages:
        head = f"APM package {clean(', '.join(match.packages))}"
    else:
        head = f"Profile {clean(', '.join(match.profiles))}"
    n = len(cps)
    out = [f"{head}: {n} {'copy' if n == 1 else 'copies'}"]
    out += folder_tables(cps, _files_line if opts.verbose else None)
    out += summary_block(cps)
    out += plugin_root_lines(opts.plugin_roots, _places(inv, opts))
    return [*out, NOT_VISIBLE]


def not_found_view(inv: Inventory, name: str, opts: RenderOptions | None = None) -> list[str]:
    scopes = ", ".join(s for s in (_ctx(inv).get("scopes") or []) if s != "system") or "none"
    out = [f"{clean(name)}: not found"]
    out += _table(
        [
            ("NAME", "KIND", "SCOPE", "STATUS", "PACKAGE@PIN"),
            (clean(name), "any", scopes, "not found", "none"),
        ]
    )
    harnesses = _harness_names(inv)
    if harnesses:
        out.append(f"[i] Searched every folder above for: {', '.join(harnesses)}")
    if _ctx(inv).get("has_manifest"):
        out.append("[i] ./apm.yml does not declare a package with it")
    if harnesses:
        out.append(f"[>] Everything in one harness, e.g.: apm list -t {harnesses[0]}")
    if opts is not None:
        out += plugin_root_lines(opts.plugin_roots, _places(inv, opts))
    return [*out, NOT_VISIBLE]


def folder_copies(inv: Inventory, opts: RenderOptions):
    """``(exact, cps)``: the copies in or under ``opts.folder``."""
    # Matching only: the argument and each copy's folder are compared by realpath,
    # so ~ reached through a link still matches. Nothing is read because of it.
    folder = os.path.realpath(opts.folder or "")
    cps = _all_copies(inv, opts)
    exact = [cp for cp in cps if os.path.realpath(cp.folder_abs) == folder]
    if exact:
        return True, exact, cps
    return False, [cp for cp in cps if _is_under(os.path.realpath(cp.loc.path), folder)], cps


def folder_view(inv: Inventory, opts: RenderOptions) -> list[str]:
    places = _places(inv, opts)
    exact, cps, every = folder_copies(inv, opts)
    shown = clean(show(os.path.abspath(opts.folder or ""), places))
    if not cps:
        note = plugin_root_lines(opts.plugin_roots, places)
        return [f"[x] No agent config found in {shown}", *note, NOT_VISIBLE]
    scopes = " and ".join(sorted({cp.scope for cp in cps}, key=lambda s: s != "project"))

    def others(cp) -> list[str]:
        alike = [
            o
            for o in every
            if o.item.kind == cp.item.kind and o.item.name == cp.item.name and o.loc is not cp.loc
        ]
        if not alike:
            return ["    other copies of this name: none"]
        lines_out = ["    other copies, compared with this one:"]
        for other in sorted(alike, key=lambda o: o.path):
            same = _same(cp, other)
            word = "not compared" if same is None else "same files" if same else "different files"
            lines_out.append(f"      {other.path}  {other.package}, {word}")
        return lines_out

    head = f"Everything {'in' if exact else 'under'} {shown} ({scopes} scope)"
    out = [head]
    out += folder_tables(cps, others if exact else (_files_line if opts.verbose else None))
    out += _with_unreadable(summary_block(cps), inv, opts)
    out += plugin_root_lines(opts.plugin_roots, places)
    return [*out, NOT_VISIBLE]


def _as_lines(text_lines: Iterable[str]) -> list[Line]:
    return [((line, None),) for line in text_lines]


def lines(inv: Inventory, opts: RenderOptions) -> list[Line]:
    """Every output line as styled segments (styles are emphasis only)."""
    if opts.folder:
        return _as_lines(folder_view(inv, opts))
    if opts.name:
        match = match_name(inv, opts.name)
        if not match.found:
            return _as_lines(not_found_view(inv, opts.name, opts))
        return _as_lines(name_view(match, inv, opts))
    if opts.target_folders:
        return _as_lines(target_view(inv, opts))
    return _as_lines(bare_view(inv, opts))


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


def _copy_json(cp) -> dict:
    """The v25 per-copy fields (additive to schema 1; never a content digest)."""
    # A personal copy is this clone's receipt, never apm.lock.yaml (#6608 C3i).
    locked = cp.apm and not cp.item.source.personal
    targets = [t for t in cp.loc.targets if t != "legacy"] if locked else []
    return {
        "status": cp.status,
        "package": None if cp.package == _NO_PACKAGE else cp.package,
        "files": cp.files,
        "lock_target": targets or None,
        "origin": "apm-lock-record" if locked else "unknown",
    }


_NO_PACKAGE = "no APM package"


def item_json(item: Item, per_copy: dict | None = None) -> dict:
    data: dict = {"kind": item.kind, "name": item.name, "scope": item.scope}
    if item.description is not None:
        data["description"] = _strip_controls(item.description, _DESCRIPTION_CAP)
    if item.mcp is not None:
        data["mcp"] = {k: item.mcp[k] for k in _MCP_KEYS if k in item.mcp}
    data["source"] = _source_json(item)
    if item.source.personal:
        data["personal"] = True  # whatever its status: ownership, not state (#6608)
    data["state"] = item.state
    data["locations"] = [
        {**_location_json(loc), **(per_copy or {}).get(id(loc), {})} for loc in item.locations
    ]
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
    from ..core.json_envelope import envelope as _envelope

    return _envelope("list", ok=ok, schema_version=SCHEMA_VERSION, apm_version=apm_version)


def json(inv: Inventory, *, apm_version: str | None = None) -> dict:
    """The ``-f json`` document (always complete; ``-v`` has no effect)."""
    ordered = [item for _, members in grouped(inv.items) for item in members]
    cps = copies(inv, _places(inv, RenderOptions()))
    per_copy = {id(cp.loc): _copy_json(cp) for cp in cps}
    doc = envelope(ok=True, apm_version=apm_version)
    doc.update(
        {
            "scope_note": SCOPE_NOTE,
            "context": _context_json(inv),
            "summary": {**summary(inv), "copies": counts(cps)},
            "items": [item_json(item, per_copy) for item in ordered],
            "duplicates": duplicates(inv),
            "different_files": different_files(cps),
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


def under_folder(inv: Inventory, folder: str) -> Inventory:
    """The inventory restricted to locations in or under *folder* (for JSON)."""
    kept: list[Item] = []
    for item in inv.items:
        locations = tuple(loc for loc in item.locations if _is_under(loc.path, folder))
        if locations:
            kept.append(replace(item, locations=locations))
    return replace(inv, items=tuple(kept))
