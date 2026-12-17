"""In-place native plugin roots compared with their lock fingerprint (``apm list`` text detail).

For each ``native_plugin`` lock record of a scope ``apm list NAME`` or
``apm list FOLDER`` shows, every harness the record is declared to is asked
where its documented settings (and, for Claude Code at project scope, its
marketplace record) put the plugin. Only when exactly one entry binds the
record's plugin name, marketplace name and marketplace path is that in-place
root read and compared with the record's fingerprint, by the digest rule the
record documents (:mod:`apm_cli.native_plugins.record`): path, bytes and exec
bit at user scope; path and bytes at project scope.

Every outcome is a content word: ``matches``, ``modified`` or
``unverifiable`` with a reason. A copy in a harness's plugin cache is always
``unverifiable`` and never read. Nothing here writes, spawns or opens a
socket; it reads only the scope's lockfile, the settings files each harness
documents for that scope, Claude Code's marketplace record when user scope is
read, and the bound roots. The note is text only: no JSON field, row or total
changes.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .model import Inventory, Item

MAX_ROOT_ENTRIES = 2000
MAX_ROOT_DEPTH = 16
MAX_ROOT_BYTES = 64 * 1024 * 1024
_LOCK_CAP = 8 * 1024 * 1024
_RECORD_CAP = 1 << 20
_HARNESSES = ("claude", "copilot")
_SCOPES = ("project", "user")

NOT_BOUND = "no settings entry binds it"
AMBIGUOUS = "more than one settings entry binds it"
OTHER_NAME = "its settings entry names it under another marketplace"
ELSEWHERE = "its settings entry resolves to another folder, not read"
CLAUDE_ELSEWHERE = "Claude Code's marketplace record resolves to another folder, not read"
SETTINGS_UNREADABLE = "a settings file could not be read"
ABSENT = "the root is not on disk"
NOT_DIRECTORY = "the root is not a directory"
LINK = "the root holds a link"
ROOT_LINK = "the root is a link"
LINKED_PARENT = "the root is reached through a link"
RECORD_UNREADABLE = "Claude Code's marketplace record could not be read"
LOCK_ELSEWHERE = "apm.lock.yaml records another marketplace folder, not read"
SPECIAL = "the root holds a file that is not a regular file"
UNREADABLE = "a file could not be read"
BUDGET = "the root is over the read budget"
NO_FINGERPRINT = "apm.lock.yaml records no fingerprint for it"
LOCK_UNREADABLE = "apm.lock.yaml could not be read"
CACHE = "a cached copy, not compared"


@dataclass(frozen=True)
class RootCheck:
    """One plugin root (or harness cache copy) and its content word."""

    plugin: str
    harness: str
    scope: str
    content: str
    reason: str = ""
    path: str | None = None
    cache: bool = False


@dataclass(frozen=True)
class _Row:
    """One ``native_plugin`` lock record, or what an unreadable lock still names."""

    key: str
    name: str
    marketplace: str
    marketplace_path: str
    fingerprint: str | None
    harnesses: tuple[str, ...]
    reason: str = ""


# -- lock records ------------------------------------------------------------------


def _owned_harnesses(lockfile: Any) -> dict[str, tuple[str, ...]]:
    """Harnesses each record is checked for: the ownership decision install makes.

    ``registrar.native_ownership`` narrows the format-and-scope harnesses by
    the row's ``targets:``; ``native_declared``, when recorded, narrows further.
    """
    from ..claude_plugins.registrar import native_ownership

    owned = {}
    for key, own in native_ownership(lockfile).items():
        allowed = own.harnesses if own.declared is None else own.harnesses & own.declared
        owned[key] = tuple(name for name in _HARNESSES if name in allowed)
    return owned


def _lock_rows(scope: str, cwd: str | None) -> list[_Row]:
    """The scope's native plugin records; an unreadable lock yields bare names."""
    from .apm_layers import _read_lock, scope_context

    try:
        state, path, lockfile, _reason = _read_lock(scope_context(scope, cwd=cwd))
    except Exception:
        return []
    if state == "unreadable":
        return _raw_rows(path)
    if lockfile is None:
        return []
    owned = _owned_harnesses(lockfile)
    rows = []
    for key, dep in lockfile.dependencies.items():
        record = dep.native_plugin
        if record is None:
            continue
        rows.append(
            _Row(
                key=key,
                name=record.name,
                marketplace=record.marketplace,
                marketplace_path=record.marketplace_path,
                fingerprint=record.fingerprint,
                harnesses=owned.get(key, ()),
            )
        )
    return rows


def _raw_rows(path: Path) -> list[_Row]:
    """Native plugin names a lock the parser refused still records (no comparison)."""
    from ..utils.yaml_io import load_yaml_str
    from .readers.walk import read_file

    result = read_file(str(path), _LOCK_CAP)
    if result.status != "read" or result.data is None:
        return []
    try:
        data = load_yaml_str(result.data.decode("utf-8"))
    except Exception:
        return []
    deps = data.get("dependencies") if isinstance(data, dict) else None
    stand_ins = {}
    for index, dep in enumerate(deps if isinstance(deps, list) else ()):
        stand_in = _stand_in(dep)
        if stand_in is not None:
            stand_ins[f"{index}:{dep.get('repo_url') or ''}"] = stand_in
    from types import SimpleNamespace

    owned = _owned_harnesses(SimpleNamespace(dependencies=stand_ins))
    return [
        _Row(
            key=key.split(":", 1)[1] or dep.native_plugin.name,
            name=dep.native_plugin.name,
            marketplace=dep.marketplace,
            marketplace_path=dep.marketplace_path,
            fingerprint=None,
            harnesses=owned.get(key, ()),
            reason=dep.reason,
        )
        for key, dep in stand_ins.items()
    ]


def _strings(value: Any) -> list[str] | None:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else None


def _stand_in(dep: Any) -> Any:
    """A raw lock row as the shape ``native_ownership`` reads, or ``None``.

    Values the strict parser would refuse are replaced by placeholders that
    keep the ownership rule (format, scope, ``targets:``) and are never read.
    """
    import re
    from types import SimpleNamespace

    from ..native_plugins.record import NativePluginRecord, is_safe_plugin_name

    native = dep.get("native_plugin") if isinstance(dep, dict) else None
    if not isinstance(native, dict) or not is_safe_plugin_name(native.get("name")):
        return None
    binding = native.get("marketplace") if isinstance(native.get("marketplace"), dict) else {}
    market = binding.get("name") if isinstance(binding.get("name"), str) else ""
    market_path = binding.get("path") if isinstance(binding.get("path"), str) else ""
    fingerprint = native.get("fingerprint")
    valid = isinstance(fingerprint, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", fingerprint)
    record = NativePluginRecord(
        native["name"],
        f"sha256:{'0' * 64}",
        market if is_safe_plugin_name(market) else "unknown",
        market_path or "unknown",
    )
    return SimpleNamespace(
        native_plugin=record,
        package_type=dep.get("package_type"),
        target_subset=_strings(dep.get("target_subset")) or [],
        native_declared=_strings(dep.get("native_declared")),
        source=dep.get("source"),
        local_path=dep.get("local_path"),
        resolved_commit=None,
        resolved_hash=None,
        marketplace=market,
        marketplace_path=market_path,
        reason=LOCK_UNREADABLE if valid else NO_FINGERPRINT,
    )


# -- harness settings and records ------------------------------------------------


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


class _Context:
    """The documented files each harness reads at one scope, each read at most once."""

    def __init__(self, inv_ctx: Mapping[str, Any]) -> None:
        from .readers.sources import ScanContext, repo_root

        roots = inv_ctx.get("roots") or {}
        scopes = list(inv_ctx.get("scopes") or ())
        self.project = roots.get("project") if "project" in scopes else None
        self.home = roots.get("user") or os.path.expanduser("~")
        self.scopes = scopes
        self.scan = ScanContext.from_ctx(
            {"cwd": self.project, "home": self.home, "scopes": scopes, "harnesses": _HARNESSES}
        )
        self.repo = repo_root(self.project) if self.project else None
        self._documents: dict[str, Any] = {}

    def document(self, path: str, fmt: str, max_bytes: int, *, follow: bool) -> Any:
        """The parsed document at *path*: ``None`` when absent, ``False`` when unreadable."""
        if path not in self._documents:
            from .readers.sources import parse_document
            from .readers.walk import read_file

            result = read_file(path, max_bytes, follow_user_link=follow)
            if result.status == "absent":
                parsed: Any = None
            elif result.status != "read" or result.data is None:
                parsed = False
            else:
                try:
                    parsed = parse_document(result.data, fmt)
                except ValueError:
                    parsed = False
            self._documents[path] = parsed
        return self._documents[path]

    def settings(self, harness: str, scope: str) -> list[Any]:
        from .readers.records import READERS
        from .readers.sources import resolve

        documents = []
        for source in READERS[harness].sources:
            if source.kind != "settings" or source.scope != scope:
                continue
            for root in resolve(source, self.scan, repo=self.repo) or ():
                documents.append(
                    self.document(
                        root.path, source.format, source.max_bytes, follow=scope == "user"
                    )
                )
        return documents

    def claude_marketplaces(self) -> Any:
        """Claude Code's marketplace record, read only when user scope is read."""
        if "user" not in self.scopes:
            return None
        from .readers.records import READERS
        from .readers.sources import resolve

        for source in READERS["claude"].sources:
            if source.scope == "user" and source.format == "plugin-json":
                for root in resolve(source, self.scan) or ():
                    path = os.path.join(os.path.dirname(root.path), "known_marketplaces.json")
                    return self.document(path, "json", _RECORD_CAP, follow=True)
        return None


def _directory_path(value: Any) -> str | None:
    source = value.get("source") if isinstance(value, dict) else None
    if not isinstance(source, dict) or source.get("source") != "directory":
        return None
    path = source.get("path")
    return path if isinstance(path, str) and path else None


def _bindings(row: _Row, documents: list[Any], base: str, expected: str) -> set[tuple[str, str]]:
    """``(marketplace, absolute path)`` of every entry naming the plugin there or by name."""
    from ..native_plugins.settings import ENABLED_KEY, MARKETPLACES_KEY

    enabled: set[str] = set()
    for document in documents:
        table = document.get(ENABLED_KEY) if isinstance(document, dict) else None
        if isinstance(table, dict):
            enabled.update(key for key in table if isinstance(key, str))
    found: set[tuple[str, str]] = set()
    for document in documents:
        table = document.get(MARKETPLACES_KEY) if isinstance(document, dict) else None
        if not isinstance(table, dict):
            continue
        for market, value in table.items():
            path = _directory_path(value)
            if path is None or f"{row.name}@{market}" not in enabled:
                continue
            resolved = os.path.normpath(os.path.join(base, os.path.expanduser(path)))
            if market == row.marketplace or _norm(resolved) == _norm(expected):
                found.add((market, resolved))
    return found


def _resolve(row: _Row, harness: str, scope: str, ctx: _Context) -> tuple[str | None, str, str]:
    """``(root or None, reason, shown path)`` for one record and harness."""
    base = ctx.project if scope == "project" else ctx.home
    if base is None:
        return None, NOT_BOUND, ""
    expected = _recorded_folder(row, scope, base)
    if expected is None:
        return None, LOCK_ELSEWHERE, os.path.join(row.marketplace_path, row.name)
    documents = ctx.settings(harness, scope)
    if False in documents:
        return None, SETTINGS_UNREADABLE, ""
    bindings = _bindings(row, documents, base, expected)
    if len(bindings) != 1:
        return None, AMBIGUOUS if bindings else NOT_BOUND, ""
    ((market, path),) = bindings
    if market != row.marketplace:
        return None, OTHER_NAME, ""
    if _norm(path) != _norm(expected):
        return None, ELSEWHERE, os.path.join(path, row.name)
    root = os.path.join(expected, row.name)
    problem = (
        _claude_record_problem(ctx, market, expected, row.name)
        if harness == "claude" and scope == "project"
        else None
    )
    if problem is None and _linked_parent(base, root):
        problem = (None, LINKED_PARENT, "")
    return problem or (root, "", "")


def _recorded_folder(row: _Row, scope: str, base: str) -> str | None:
    """This scope's plugins folder when the lock records exactly it, else ``None``.

    Project scope records the relative profile path; user scope the absolute
    folder under the home (as spelled resolved or as ``~`` expands). Judged
    lexically, so another checkout's or home's folder is never touched.
    """
    from ..native_plugins.record import PLUGINS_RELATIVE
    from ..native_plugins.scopes import is_project_path

    parts = PLUGINS_RELATIVE.split("/")
    if scope == "project":
        recorded = is_project_path(row.marketplace_path)
        return os.path.normpath(os.path.join(base, *parts)) if recorded else None
    if not os.path.isabs(row.marketplace_path):
        return None
    homes = {base, os.path.expanduser("~")}
    wanted = {_norm(os.path.join(home, *parts)) for home in homes}
    return os.path.normpath(row.marketplace_path) if _norm(row.marketplace_path) in wanted else None


def _claude_record_problem(
    ctx: _Context, market: str, expected: str, name: str
) -> tuple[None, str, str] | None:
    """Claude Code's marketplace record, when read, must name the same folder."""
    known = ctx.claude_marketplaces()
    if known is None:
        return None
    if not isinstance(known, dict):
        return None, RECORD_UNREADABLE, ""
    entry = known.get(market)
    if not isinstance(entry, dict):
        return None
    # The binding is the source path (the registry owner reads it); an
    # installLocation that is present must agree too.
    for location in (_directory_path(entry), entry.get("installLocation")):
        if isinstance(location, str) and location and _norm(location) != _norm(expected):
            return None, CLAUDE_ELSEWHERE, os.path.join(location, name)
    return None


def _linked_parent(base: str, root: str) -> bool:
    """Whether a folder between the scope's base and *root* is a link or junction.

    The boundary is the spelling of the base *root* sits under (the resolved
    base, or the home as ``~`` expands, as ``_recorded_folder`` accepts), so
    ``.agents`` itself is always checked; under neither it fails closed.
    """
    from ..utils.path_security import has_symlink_component

    for home in (base, os.path.expanduser("~")):
        if _norm(root).startswith(_norm(home).rstrip(os.sep) + os.sep):
            return has_symlink_component(Path(home), Path(os.path.dirname(root)))
    return True


# -- the root itself -------------------------------------------------------------


def _root_problem(root: str) -> str | None:
    """Why the bound root itself cannot be walked, from one ``lstat``."""
    try:
        st = os.lstat(root)
    except FileNotFoundError:
        return ABSENT
    except OSError:
        return UNREADABLE
    from ..utils.path_security import is_link_stat

    if is_link_stat(st):
        return ROOT_LINK
    return None if stat.S_ISDIR(st.st_mode) else NOT_DIRECTORY


def _entry_problem(root: str, entry: Any, total: list[int]) -> str | None:
    """Why one walked entry stops the comparison; *total* accumulates file bytes."""
    if entry.is_link:
        return LINK
    if entry.is_dir:
        return BUDGET if entry.rel.count("/") + 1 >= MAX_ROOT_DEPTH else None
    if not entry.is_file:
        return SPECIAL
    try:
        total[0] += os.lstat(os.path.join(root, *entry.rel.split("/"))).st_size
    except OSError:
        return UNREADABLE
    return BUDGET if total[0] > MAX_ROOT_BYTES else None


def _shape_problem(root: str) -> str | None:
    """Why the bound root cannot be compared within budget, from lstat and one walk."""
    from .readers.walk import walk

    problem = _root_problem(root)
    if problem is not None:
        return problem
    listing = walk(root, MAX_ROOT_DEPTH, max_entries=MAX_ROOT_ENTRIES)
    if listing.status != "read":
        return BUDGET if listing.status == "truncated" else UNREADABLE
    total = [0]
    for entry in listing.entries:
        problem = _entry_problem(root, entry, total)
        if problem is not None:
            return problem
    return None


def _compare(root: str, fingerprint: str, scope: str) -> tuple[str, str]:
    problem = _shape_problem(root)
    if problem is not None:
        return "unverifiable", problem
    from ..claude_plugins.admission import (
        ClaudeNativePluginError,
        fingerprint_native_claude_source,
    )
    from ..utils.content_hash import bounded_native_reads

    try:
        with bounded_native_reads(
            MAX_ROOT_BYTES, max_entries=MAX_ROOT_ENTRIES, max_depth=MAX_ROOT_DEPTH
        ):
            observed = fingerprint_native_claude_source(Path(root), portable=scope == "project")
    except ClaudeNativePluginError as exc:
        # A tree that grew past the budget, or a member swapped for a link, mid-read.
        over = getattr(exc.__cause__, "errno", None) == errno.EFBIG
        return "unverifiable", BUDGET if over else UNREADABLE
    return ("matches", "") if observed == fingerprint else ("modified", "")


# -- selection ---------------------------------------------------------------------


def _cache_checks(row: _Row, items: Iterable[Item]) -> list[RootCheck]:
    """The harness's cache records of *row*, whoever the lock says owns them.

    A record APM enabled is judged as APM's (#6764), which replaces its layer and
    its ``present`` evidence, so a cache record is told from a settings
    activation entry by where it was read, never by ownership.
    """
    from ..native_plugins.settings import ENABLED_KEY

    plugin_id = f"{row.name}@{row.marketplace}"
    found = []
    for item in items:
        source = item.source
        if item.kind != "plugin" or source.plugin_id != plugin_id or not source.record_kind:
            continue
        for loc in item.locations:
            if (loc.entry or "").startswith(f"{ENABLED_KEY}."):
                continue  # a settings entry, not a cache record
            harness = source.record_kind.split(" ", 1)[0]
            path = loc.path + (f"#{loc.entry}" if loc.entry else "")
            found.append(
                RootCheck(row.name, harness, item.scope, "unverifiable", CACHE, path, cache=True)
            )
    return found


def check(
    inv: Inventory,
    wanted: Callable[[_Row, str], bool],
    *,
    harnesses: Iterable[str] = (),
) -> tuple[RootCheck, ...]:
    """Every record *wanted* selects, per declared harness, plus its cache copies."""
    ctx = _Context(inv.context or {})
    only = frozenset(harnesses)
    out: list[RootCheck] = []
    for scope in _SCOPES:
        if scope not in ctx.scopes or (scope == "project" and ctx.project is None):
            continue
        for row in _lock_rows(scope, ctx.project):
            if not wanted(row, scope):
                continue
            for harness in row.harnesses:
                if only and harness not in only:
                    continue
                out.append(_check_one(row, harness, scope, ctx))
            out.extend(
                cache
                for cache in _cache_checks(row, inv.items)
                if not only or cache.harness in only
            )
    unique = {(c.plugin, c.harness, c.scope, c.cache, c.path): c for c in out}
    return tuple(
        sorted(
            unique.values(),
            key=lambda c: (c.plugin, c.cache, c.scope != "project", c.harness, c.path or ""),
        )
    )


def _check_one(row: _Row, harness: str, scope: str, ctx: _Context) -> RootCheck:
    if row.fingerprint is None:
        return RootCheck(row.name, harness, scope, "unverifiable", row.reason)
    root, reason, shown = _resolve(row, harness, scope, ctx)
    if root is None:
        return RootCheck(row.name, harness, scope, "unverifiable", reason, shown or None)
    content, why = _compare(root, row.fingerprint, scope)
    return RootCheck(row.name, harness, scope, content, why, root)


def _names(row: _Row) -> set[str]:
    short = row.key.rstrip("/").rsplit("/", 1)[-1]
    return {
        value.casefold()
        for value in (row.name, f"{row.name}@{row.marketplace}", row.key, short)
        if value
    }


def for_name(inv: Inventory, name: str, *, harnesses: Iterable[str] = ()) -> tuple[RootCheck, ...]:
    """Records ``apm list NAME`` names: plugin name, ``plugin@marketplace`` or package."""
    wanted = name.casefold()
    return check(inv, lambda row, _scope: wanted in _names(row), harnesses=harnesses)


def for_folder(
    inv: Inventory, shown: Iterable[Any], folder: str, *, harnesses: Iterable[str] = ()
) -> tuple[RootCheck, ...]:
    """Records behind the plugin rows ``apm list FOLDER`` shows, or whose root is under it."""
    ids = {
        cp.item.source.plugin_id.casefold()
        for cp in shown
        if cp.item.kind == "plugin" and cp.item.source.plugin_id
    }
    from ..native_plugins.record import PLUGINS_RELATIVE

    project = ((inv.context or {}).get("roots") or {}).get("project")
    target = _norm(os.path.realpath(folder))

    def wanted(row: _Row, scope: str) -> bool:
        if f"{row.name}@{row.marketplace}".casefold() in ids:
            return True
        if scope == "project":
            plugins = os.path.join(project or "", *PLUGINS_RELATIVE.split("/"))
        else:
            plugins = row.marketplace_path
        if not plugins or not os.path.isabs(plugins):
            return False
        root = _norm(os.path.join(plugins, row.name))
        return root == target or root.startswith(target.rstrip(os.sep) + os.sep)

    return check(inv, wanted, harnesses=harnesses)


__all__ = ["RootCheck", "check", "for_folder", "for_name"]
