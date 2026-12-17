"""Migrate a v0.39.2 root lock row for a legacy marketplace ``subdir`` entry (#5669).

v0.39.2 ignored the ``subdir`` field of a legacy github marketplace entry, so
``apm install <plugin>@<marketplace>`` declared and locked the repository root.
0.39.3 honours ``subdir`` (#5635). This module is the one planner that moves
such a dependency to the subdirectory the catalog names:

- only a lock row with marketplace provenance (``discovered_via`` and
  ``marketplace_plugin_name``), so a user-written ``git:`` entry is never
  rewritten;
- only a row and declaration that name the repository root, or (under
  ``apm update``) a subdirectory the catalog has moved to another one of the
  same repository (#5880): the ``path:`` is retargeted, never the old folder
  deployed at the new commit;
- only when the catalog now resolves the plugin to a subdirectory of the SAME
  host and repository. Any other identity change is kept, with one ``[!]``
  line naming the explicit switch.

The declared ref is never changed here: ``apm update`` resolves the migrated
identity at the catalog's current pin (R150b: only ``apm update`` migrates).
A plain ``apm install`` keeps the root and names the stale entry once, with
``run apm update to migrate``; ``--dry-run``, ``--frozen`` and ``audit --ci``
never migrate.

:func:`rewrite_manifest` edits ``apm.yml`` line by line through the same atomic
writer as the revision-pin repair, so comments and every other entry stay
byte-identical. It raises before writing when the entry is not found exactly
once, so the lock is never re-keyed without the manifest.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..models.dependency.reference import DependencyReference
from ..utils.github_host import default_host


class SubdirMigrationError(ValueError):
    """The manifest entry for a planned migration could not be rewritten."""


@dataclass(frozen=True)
class SubdirMigration:
    """One declared root dependency the catalog now names at a subdirectory."""

    old_key: str
    subdir: str
    plugin: str
    marketplace: str
    locked_commit: str | None
    # The locked subdirectory a catalog move leaves (#5880); None for a root row.
    from_subdir: str | None = None

    @property
    def repo_key(self) -> str:
        """The repository key both the old and the new identity live under."""
        if self.from_subdir is None:
            return self.old_key
        return self.old_key.removesuffix(f"/{self.from_subdir}")

    @property
    def new_key(self) -> str:
        return f"{self.repo_key}/{self.subdir}"

    def summary(self) -> str:
        """The one user-facing line naming the migration (old -> new)."""
        return (
            f"Migrating {self.plugin}@{self.marketplace} to the catalog's subdirectory: "
            f"{self.old_key} -> {self.new_key}"
        )

    def notice(self) -> str:
        """The one line naming a stale root this command keeps."""
        from ..core.remediation import MARKETPLACE_STALE_ROOT

        stale = "repository root" if self.from_subdir is None else "subdirectory"
        return (
            f"{self.old_key} is a stale {stale} for {self.plugin}@{self.marketplace}: "
            f"the catalog now names {self.new_key}. {MARKETPLACE_STALE_ROOT.sentence()}"
        )

    def restored_line(self) -> str:
        """The one ``[x]`` line when the update fails after apm.yml named the subdirectory."""
        from ..core.remediation import MARKETPLACE_INVALID_SUBDIR

        named = f"{self.plugin}@{self.marketplace}"
        remedy = MARKETPLACE_INVALID_SUBDIR.bind(plugin=named).sentence()
        return (
            f"{self.old_key} was not migrated to the catalog's subdirectory "
            f"{json.dumps(self.subdir)} for {named}: the update failed, and apm.yml and the "
            f"lock are unchanged. {remedy}"
        )


def _host(value: str | None) -> str:
    return (value or default_host()).lower()


def _catalog_reference(plugin: str, marketplace: str, lockfile: Any) -> DependencyReference | None:
    """The catalog's current reference; a failed read raises (named by the planner).

    The alias must still name the catalog the lock recorded (#3959), and the
    resolution passes the dependency-confusion admission (#1326) like install.
    """
    from .catalog_origin import require_locked_catalog_origin
    from .dependency_confusion import admit_marketplace_resolution
    from .resolver import resolve_marketplace_plugin

    require_locked_catalog_origin(marketplace, plugin, lockfile)
    resolution = resolve_marketplace_plugin(plugin, marketplace, enforce_ref_pins=False)
    admit_marketplace_resolution(resolution)
    if resolution.dependency_reference is not None:
        return resolution.dependency_reference
    return DependencyReference.parse(resolution.canonical)


def _refused(exc: Exception) -> bool:
    """A catalog answer refused on its merits, not a read that failed (I7)."""
    from .errors import MarketplaceOriginConflictError

    return isinstance(exc, (ValueError, MarketplaceOriginConflictError))


def _refusal(plugin: str, key: str, detail: str) -> str:
    from ..core.remediation import MARKETPLACE_INVALID_SUBDIR

    remedy = MARKETPLACE_INVALID_SUBDIR.bind(plugin=plugin).sentence()
    return (
        f"The catalog entry for {plugin} was refused ({detail}); {key} was not migrated. {remedy}"
    )


def _invalid_subdir(row: Any, subdir: str) -> str | None:
    """Why the dependency grammar refuses *subdir* under the row's repository, if it does."""
    try:
        DependencyReference.parse_from_dict(
            {"git": f"https://{_host(row.host)}/{row.repo_url}", "path": subdir}
        )
    except (TypeError, ValueError) as exc:
        return f"{json.dumps(subdir)} is not a valid subdirectory: {exc}"
    return None


def _kept_line(key: str, plugin: str, current: DependencyReference) -> str:
    """Another repository, or the same one at another ref (G2): kept, with the switch."""
    from ..core.remediation import MARKETPLACE_ROOT_SWITCH

    switch = MARKETPLACE_ROOT_SWITCH.bind(plugin=plugin)
    named = current.get_unique_key()
    if current.reference:
        named = f"{named} at {current.reference}"
    return f"{key} stays the locked root of {plugin}: the catalog now names {named}. " + (
        switch.sentence()
    )


def _replaced_line(key: str, plugin: str) -> str:
    """A root a ``replace:`` rule redirects: its entry is not its own, so it is kept (#5676)."""
    from ..core.remediation import MARKETPLACE_ROOT_SWITCH

    switch = MARKETPLACE_ROOT_SWITCH.bind(plugin=plugin)
    return (
        f"{key} stays the locked root of {plugin}: a replace: rule redirects it, so "
        f"apm update does not move it to the catalog's subdirectory. {switch.sentence()}"
    )


def _identity(dependency: Any) -> str:
    """The canonical repository identity, or ``repo_url`` for a plain record."""
    return getattr(dependency, "canonical_repo_url", None) or dependency.repo_url


def _judge(
    row: Any,
    declared: DependencyReference,
    lockfile: Any,
    catalog_reference: Callable[[str, str, Any], DependencyReference | None],
    chosen: bool,
) -> SubdirMigration | str | None:
    """One locked root: its migration, the one line naming why it is kept, or None.

    A refused catalog answer (admission, origin, an invalid subdirectory) on a
    row this command updates raises :class:`SubdirMigrationError`; on any
    other row it is named and kept (C2).
    """
    plugin, marketplace = row.marketplace_plugin_name, row.discovered_via
    named, key = f"{plugin}@{marketplace}", row.get_unique_key()
    try:
        current = catalog_reference(plugin, marketplace, lockfile)
    except Exception as exc:  # I7: never silent; the root is kept as locked
        if _refused(exc):
            if chosen:
                raise SubdirMigrationError(_refusal(named, key, str(exc))) from exc
            return _refusal(named, key, str(exc))
        return f"Could not read the catalog entry for {named} ({exc}); {key} is kept as locked."
    if current is None:
        return None
    same_repo = (
        # The canonical identity: GitHub's casing is presentation-only, and the
        # lock row is already canonical (#5676 review); host and port stay exact.
        _identity(current) == _identity(row)
        and _host(current.host) == _host(row.host)
        and getattr(current, "port", None) == getattr(row, "port", None)  # another server
    )
    locked_subdir = (row.virtual_path or "").strip("/") or None
    if same_repo and (current.virtual_path or "").strip("/") == (locked_subdir or ""):
        return None  # the catalog still names the locked root or subdirectory
    if (
        not same_repo
        or not current.virtual_path  # a subdirectory back to the root: not a migration
        or (current.reference and current.reference != declared.reference)
    ):
        return _kept_line(key, named, current)
    problem = _invalid_subdir(row, current.virtual_path)
    if problem is not None:
        if chosen:
            raise SubdirMigrationError(_refusal(named, key, problem))
        return _refusal(named, key, problem)
    return SubdirMigration(
        old_key=key,
        subdir=current.virtual_path,
        plugin=plugin,
        marketplace=marketplace,
        locked_commit=row.resolved_commit,
        from_subdir=locked_subdir,
    )


def plan_subdir_migrations(
    lockfile: Any,
    declared: Sequence[DependencyReference],
    *,
    warn: Callable[[str], None] | None = None,
    catalog_reference: Callable[[str, str, Any], DependencyReference | None] = _catalog_reference,
    selected: Callable[[str], bool] | None = None,
    subdirs: bool = True,
) -> tuple[SubdirMigration, ...]:
    """Return the migrations the catalog calls for, warning once per kept root.

    *declared* are the root project's direct declarations (the staged package's
    own objects, so :func:`stage` can retarget them). *catalog_reference*
    resolves ``(plugin, marketplace)`` to the catalog's current reference.
    *selected* says which root keys this command updates (``None``: all); a
    refused catalog answer only fails the command for a selected row.
    *subdirs* also judges rows locked at a subdirectory the catalog may have
    moved (#5880); ``False`` keeps the plan to locked roots.
    """
    if lockfile is None:
        return ()
    roots = {
        dep.get_unique_key(): dep
        for dep in declared
        if not dep.is_local
        and not getattr(dep, "is_marketplace", False)
        and (not dep.virtual_path or (subdirs and not dep.is_virtual_file()))
    }
    planned: list[SubdirMigration] = []
    for row in lockfile.dependencies.values():
        if not (row.marketplace_plugin_name and row.discovered_via):
            continue
        key = row.get_unique_key()
        if row.is_local_source or key not in roots:
            continue
        chosen = selected is None or selected(key)
        verdict = _judge(row, roots[key], lockfile, catalog_reference, chosen)
        if isinstance(verdict, SubdirMigration) and getattr(roots[key], "replacement", None):
            verdict = _replaced_line(key, f"{verdict.plugin}@{verdict.marketplace}")
        if isinstance(verdict, SubdirMigration):
            planned.append(verdict)
        elif verdict is not None and warn is not None:
            warn(verdict)
    return tuple(planned)


def stage(declared: Iterable[DependencyReference], migrations: Iterable[SubdirMigration]) -> None:
    """Retarget the staged declarations so resolution installs the subdirectory."""
    by_key = {migration.old_key: migration for migration in migrations}
    for dep in declared:
        migration = by_key.get(dep.get_unique_key())
        if migration is not None:
            dep.virtual_path = migration.subdir
            dep.is_virtual = True


_COMMENT = re.compile(r"\s+#.*$")


def _entry_value(text: str) -> str:
    return _COMMENT.sub("", text).strip().strip("'\"")


def _matches(value: str, key: str) -> bool:
    try:
        return DependencyReference.parse(value).get_unique_key() == key
    except ValueError:
        return False


_NULL_PATHS = frozenset({"", "null", "~", "Null", "NULL"})
# A block-mapping item starts with a plain key and ": " (or ":" at the end); a
# scalar URL's colons (scheme, port, scp-like host) never do (#5676 review).
_MAPPING_KEY = re.compile(r"^[A-Za-z_][\w-]*\s*:(?:\s|$)")


def _transport(dependency: DependencyReference) -> tuple:
    """Everything that decides how and as whom a dependency is fetched."""
    return (
        dependency.explicit_scheme,
        dependency.ssh_user,
        dependency.host,
        dependency.port,
        dependency.is_insecure,
        dependency.repo_url,
        dependency.reference,
    )


def _git_mapping_url(value: str, parsed: DependencyReference, subdir: str) -> str:
    """The ``git:`` value for a migrated scalar, keeping its transport byte-for-byte.

    Every scalar is kept as declared, minus its ``#ref``: a URL's scheme, user,
    host, port and path decide authentication, and a shorthand names no scheme
    so the ``--ssh`` / ``APM_GIT_PROTOCOL`` preference still picks it (#5676
    review, AUTH). The mapping must fetch exactly as the scalar did.
    """
    git = value.partition("#")[0]  # the fragment carries the ref and any @alias
    mapping = {"git": git, "path": subdir}
    if parsed.reference:
        mapping["ref"] = parsed.reference
    if parsed.alias:
        mapping["alias"] = parsed.alias  # the placement apm_modules/<alias> keeps (#5676)
    try:
        migrated = DependencyReference.parse_from_dict(mapping)
    except (TypeError, ValueError) as exc:
        raise SubdirMigrationError(
            f"Cannot migrate {value} to a git mapping ({exc}). No manifest changes were written."
        ) from exc
    if _transport(migrated) != _transport(parsed) or migrated.alias != parsed.alias:
        raise SubdirMigrationError(
            f"Migrating {value} would change how it is fetched. No manifest changes were written."
        )
    return git


def _first_key(body: str) -> tuple[int, str]:
    """Column and text of the mapping key on *body* (after a ``- `` item dash)."""
    text = body.lstrip()
    column = len(body) - len(text)
    if text.startswith("- "):
        rest = text[2:].lstrip()
        return column + len(text) - len(rest), rest
    return column, text


def _sibling_path(lines: list[str], index: int, column: int) -> tuple[int, str] | None:
    """Line and value of the ``path:`` key in the mapping whose ``git:`` is on *index*."""
    candidates: list[int] = []
    starts_item = lines[index].lstrip().startswith("- ")
    for step in (1,) if starts_item else (1, -1):
        cursor = index + step
        while 0 <= cursor < len(lines):
            body = lines[cursor].rstrip("\r\n")
            text = body.lstrip()
            indent = len(body) - len(text)
            if not text or text.startswith("#") or indent > column:
                cursor += step
                continue
            if indent == column and not text.startswith("- "):
                candidates.append(cursor)
                cursor += step
                continue
            if step == -1 and text.startswith("- ") and _first_key(body)[0] == column:
                candidates.append(cursor)  # the line that opens this item
            break
    for candidate in candidates:
        _, key = _first_key(lines[candidate].rstrip("\r\n"))
        if key.startswith("path:"):
            return candidate, _entry_value(key[5:])
    return None


def _rewrite_one(lines: list[str], migration: SubdirMigration) -> list[str]:
    hits: list[tuple[int, str, str]] = []
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        stripped = body.lstrip()
        if stripped.startswith("#"):
            continue
        item = stripped[2:].lstrip() if stripped.startswith("- ") else None
        if item is not None and not item.startswith("{") and not _MAPPING_KEY.match(item):
            if _matches(_entry_value(item), migration.old_key):
                hits.append((index, "scalar", item))
            continue
        field = item if item is not None else stripped
        if field.startswith("git:") and _matches(_entry_value(field[4:]), migration.repo_key):
            sibling = _sibling_path(lines, index, body.index("git:"))
            if migration.from_subdir is not None:
                # #5880: only the entry whose path is the locked subdirectory moves.
                if sibling is not None and sibling[1].strip("/") == migration.from_subdir:
                    hits.append((sibling[0], "path", field))
            elif sibling is None:
                hits.append((index, "git", field))
            elif sibling[1] in _NULL_PATHS:
                hits.append((sibling[0], "path", field))
            # a non-null path names a subdirectory entry, not this root
    if len(hits) != 1:
        raise SubdirMigrationError(
            f"Expected exactly one apm.yml entry for {migration.old_key}, found {len(hits)}. "
            "No manifest changes were written."
        )
    index, kind, field = hits[0]
    line = lines[index]
    newline = line[len(line.rstrip("\r\n")) :]
    body = line[: len(line) - len(newline)]
    if kind == "path":
        column = body.index("path:")
        comment = _COMMENT.search(body[column + 5 :])
        value = f"path: {_scalar(migration.subdir)}{comment.group(0) if comment else ''}"
        return [*lines[:index], f"{body[:column]}{value}{newline}", *lines[index + 1 :]]
    if kind == "git":
        column = body.index("git:")
        return [
            *lines[:index],
            f"{body}{newline or chr(10)}",
            f"{' ' * column}path: {_scalar(migration.subdir)}{newline}",
            *lines[index + 1 :],
        ]
    dash = body.index("- ")
    value = _entry_value(field)
    comment = _COMMENT.search(field)
    parsed = DependencyReference.parse(value)
    pad = " " * (dash + 2)
    end = newline or chr(10)
    rewritten = [
        f"{' ' * dash}- git: {_scalar(_git_mapping_url(value, parsed, migration.subdir))}"
        f"{comment.group(0) if comment else ''}{end}",
        f"{pad}path: {_scalar(migration.subdir)}{end}",
    ]
    if parsed.reference:
        rewritten.append(f"{pad}ref: {_scalar(parsed.reference)}{end}")
    if parsed.alias:
        rewritten.append(f"{pad}alias: {_scalar(parsed.alias)}{end}")
    rewritten[-1] = rewritten[-1][: -len(end)] + newline
    return [*lines[:index], *rewritten, *lines[index + 1 :]]


def _scalar(value: str) -> str:
    """A double-quoted YAML scalar (JSON string syntax is valid YAML)."""
    return json.dumps(value)


def _textual_key(entry: dict) -> str:
    """``host/owner/repo[/path]`` of a ``git:`` entry the parser refuses (hostile path)."""
    git = re.sub(r"^[a-z+]+://", "", str(entry.get("git", ""))).removesuffix(".git").rstrip("/")
    path = entry.get("path")
    return f"{git}/{path}" if path else git


def _dependency_keys(data: Any) -> Counter:
    keys: Counter = Counter()
    for section in ("dependencies", "devDependencies"):
        entries = ((data or {}).get(section) or {}).get("apm") or []
        for entry in entries:
            try:
                if isinstance(entry, str):
                    keys[DependencyReference.parse(entry).get_unique_key()] += 1
                else:
                    keys[DependencyReference.parse_from_dict(entry).get_unique_key()] += 1
            except (TypeError, ValueError):
                keys[_textual_key(entry) if isinstance(entry, dict) else repr(entry)] += 1
    return keys


def _without_apm_lists(data: Any) -> Any:
    copy = dict(data or {})
    for section in ("dependencies", "devDependencies"):
        if isinstance(copy.get(section), dict):
            copy[section] = {k: v for k, v in copy[section].items() if k != "apm"}
    return copy


def _verify(original: str, updated: str, migrations: Iterable[SubdirMigration]) -> None:
    """Re-parse both texts: exactly old_key -> new_key per migration, nothing else."""
    from ..utils.yaml_io import load_yaml_str

    try:
        before, after = load_yaml_str(original), load_yaml_str(updated)
    except Exception as exc:
        raise SubdirMigrationError(
            f"The migrated apm.yml would not parse ({exc}). No manifest changes were written."
        ) from exc
    expected = _dependency_keys(before)
    for migration in migrations:
        expected[migration.old_key] -= 1
        expected[migration.new_key] += 1
    if +expected != +_dependency_keys(after) or _without_apm_lists(before) != _without_apm_lists(
        after
    ):
        raise SubdirMigrationError(
            "The migrated apm.yml would change more than the migrated entries. "
            "No manifest changes were written."
        )


def rewrite_manifest_text(text: str, migrations: Iterable[SubdirMigration]) -> str:
    """Return *text* with each migrated entry naming its subdirectory.

    The result is re-parsed and must differ from *text* by exactly the
    migrated keys (old -> new); otherwise :class:`SubdirMigrationError`.
    """
    migrations = tuple(migrations)
    lines = text.splitlines(keepends=True)
    for migration in migrations:
        lines = _rewrite_one(lines, migration)
    updated = "".join(lines)
    _verify(text, updated, migrations)
    return updated


def _written_path(manifest_path: Path) -> Path:
    """apm.yml is user-authored: a link stays a link and its target gets the bytes.

    The same rule as ``install.manifest_journal`` (#5602, R105 as amended).
    """
    path = Path(manifest_path)
    return Path(os.path.realpath(path)) if path.is_symlink() else path


def read_manifest_text(manifest_path: Path) -> str:
    """apm.yml exactly as on disk (no newline translation: a CRLF file stays CRLF)."""
    return Path(manifest_path).read_bytes().decode("utf-8")


def _write(manifest_path: Path, text: str) -> None:
    from ..install.manifest_journal import journal_manifest_write
    from ..utils.atomic_io import atomic_write_text

    # Under the live install transaction the pre-migration apm.yml stays on disk
    # until the lock commits, so a kill never leaves it ahead of the lock (#5676).
    if journal_manifest_write(manifest_path, text):
        return
    target = _written_path(manifest_path)
    atomic_write_text(
        target,
        text,
        normalize_line_endings=False,  # keep the user's line endings byte for byte
        temp_prefix=f".{target.name}.",
        temp_suffix=".apm-subdir-migration.tmp",
    )


def rewrite_manifest(manifest_path: Path, migrations: Sequence[SubdirMigration]) -> None:
    """Persist the migrations in ``apm.yml`` atomically; raise before any write."""
    if not migrations:
        return
    original = read_manifest_text(manifest_path)
    updated = rewrite_manifest_text(original, migrations)
    if updated != original:
        _write(manifest_path, updated)


def lock_bytes(lock_path: Path) -> bytes | None:
    """The lockfile as on disk before the update, the evidence of a later commit."""
    try:
        return Path(lock_path).read_bytes()
    except OSError:
        return None


def restore_manifest(
    manifest_path: Path, original: str, *, lock_path: Path, lock_before: bytes | None, new_keys
) -> bool:
    """Put back the pre-migration ``apm.yml`` unless THIS update committed the lock.

    The proof is both: the lock bytes changed since the migration wrote apm.yml,
    and the lock now holds a migrated key. A key already locked beside the root
    proves nothing (#5676 review). Once committed, apm.yml keeps naming the key
    the lock holds (C1). A save the user made while the update ran is kept
    (#6664). Returns whether apm.yml was restored.
    """
    from ..deps.lockfile import LockFile

    if lock_bytes(lock_path) != lock_before:
        try:
            lock = LockFile.read(lock_path)
        except Exception:
            lock = None
        if lock is not None and any(key in lock.dependencies for key in new_keys):
            return False
    from ..install.manifest_journal import kept_user_save

    try:
        current = _written_path(manifest_path).read_bytes()
    except OSError:
        current = None
    if current == original.encode("utf-8"):
        return True  # the install rollback already put it back
    if kept_user_save(manifest_path):
        return False  # the user saved apm.yml meanwhile: never restore over it (#6664)
    _write(manifest_path, original)
    return True


def note_stale_roots(ctx: Any, *, frozen_disposition: Any) -> None:
    """Name each locked marketplace root the catalog now places in a subdirectory.

    Only ``apm update`` migrates the identity (regent R150b); a plain install
    keeps the lock and prints one ``[!]`` line per stale root, exit unchanged.
    *frozen_disposition* is ``InstallService.frozen_disposition(ctx)``:
    a frozen replay never consults a catalog, so it never notes one.
    """
    lockfile = ctx.existing_lockfile
    if lockfile is None or ctx.update_refs or frozen_disposition.replay:
        return
    # The resolve phase runs before the pipeline attaches ctx.diagnostics, so the
    # notice prints through the install logger, as resolution warnings do.
    logger = getattr(ctx, "logger", None)
    if logger is None:
        return
    if not any(
        getattr(row, "marketplace_plugin_name", None)
        and getattr(row, "discovered_via", None)
        and not getattr(row, "virtual_path", None)
        for row in lockfile.dependencies.values()
    ):
        return  # no locked marketplace root: no catalog read
    from ..models.dependency.replacement import project_manifest_dependencies

    # A plain install keeps every root; a refusal is named, never fatal (C2).
    for migration in plan_subdir_migrations(
        lockfile,
        project_manifest_dependencies(ctx.apm_package),
        warn=logger.warning,
        selected=lambda _key: False,
        subdirs=False,
    ):
        logger.warning(migration.notice())
