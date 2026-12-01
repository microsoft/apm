"""Migrate a v0.39.2 root lock row for a legacy marketplace ``subdir`` entry (#5669).

v0.39.2 ignored the ``subdir`` field of a legacy github marketplace entry, so
``apm install <plugin>@<marketplace>`` declared and locked the repository root.
0.39.3 honours ``subdir`` (#5635). This module is the one planner that moves
such a dependency to the subdirectory the catalog names:

- only a lock row with marketplace provenance (``discovered_via`` and
  ``marketplace_plugin_name``), so a user-written ``git:`` entry is never
  rewritten;
- only a row and declaration that name the repository root;
- only when the catalog now resolves the plugin to a subdirectory of the SAME
  host and repository. Any other identity change is kept, with one ``[!]``
  line naming the explicit switch.

The declared ref is never changed here. ``apm update`` resolves the migrated
identity at the catalog's current pin; a plain ``apm install`` pins it at the
locked row's ``resolved_commit`` (:func:`pin_to_locked_commit`), so it never
moves a commit. ``apm install --frozen`` never migrates.

:func:`rewrite_manifest` edits ``apm.yml`` line by line through the same atomic
writer as the revision-pin repair, so comments and every other entry stay
byte-identical. It raises before writing when the entry is not found exactly
once, so the lock is never re-keyed without the manifest.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..models.dependency.reference import DependencyReference
from ..utils.github_host import default_host

SWITCH_REMEDY = (
    "apm uninstall {plugin}@{marketplace}, then apm install --refresh {plugin}@{marketplace}"
)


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

    @property
    def new_key(self) -> str:
        return f"{self.old_key}/{self.subdir}"

    def summary(self) -> str:
        """The one user-facing line naming the migration (old -> new)."""
        return (
            f"Migrating {self.plugin}@{self.marketplace} to the catalog's subdirectory: "
            f"{self.old_key} -> {self.new_key}"
        )


def _host(value: str | None) -> str:
    return (value or default_host()).lower()


def _catalog_reference(plugin: str, marketplace: str) -> DependencyReference | None:
    from .resolver import resolve_marketplace_plugin

    try:
        resolution = resolve_marketplace_plugin(plugin, marketplace, enforce_ref_pins=False)
    except Exception:  # provenance problems are judged by their own owners
        return None
    if resolution.dependency_reference is not None:
        return resolution.dependency_reference
    try:
        return DependencyReference.parse(resolution.canonical)
    except ValueError:
        return None


def plan_subdir_migrations(
    lockfile: Any,
    declared: Sequence[DependencyReference],
    *,
    warn: Callable[[str], None] | None = None,
    catalog_reference: Callable[[str, str], DependencyReference | None] = _catalog_reference,
) -> tuple[SubdirMigration, ...]:
    """Return the migrations the catalog calls for, warning once per kept root.

    *declared* are the root project's direct declarations (the staged package's
    own objects, so :func:`stage` can retarget them). *catalog_reference*
    resolves ``(plugin, marketplace)`` to the catalog's current reference.
    """
    if lockfile is None:
        return ()
    roots = {
        dep.get_unique_key(): dep
        for dep in declared
        if not dep.is_local and not dep.virtual_path and not getattr(dep, "is_marketplace", False)
    }
    planned: list[SubdirMigration] = []
    for row in lockfile.dependencies.values():
        plugin, marketplace = row.marketplace_plugin_name, row.discovered_via
        if not (plugin and marketplace) or row.virtual_path or row.is_local_source:
            continue
        key = row.get_unique_key()
        if key not in roots:
            continue
        current = catalog_reference(plugin, marketplace)
        if current is None or not current.virtual_path:
            continue
        same = current.repo_url == row.repo_url and _host(current.host) == _host(row.host)
        if same:
            planned.append(
                SubdirMigration(
                    old_key=key,
                    subdir=current.virtual_path,
                    plugin=plugin,
                    marketplace=marketplace,
                    locked_commit=row.resolved_commit,
                )
            )
        elif warn is not None:
            warn(
                f"Kept {key} for {plugin}@{marketplace}: the catalog now names "
                f"{current.get_unique_key()}, another repository. To switch: "
                + SWITCH_REMEDY.format(plugin=plugin, marketplace=marketplace)
            )
    return tuple(planned)


def stage(declared: Iterable[DependencyReference], migrations: Iterable[SubdirMigration]) -> None:
    """Retarget the staged declarations so resolution installs the subdirectory."""
    by_key = {migration.old_key: migration for migration in migrations}
    for dep in declared:
        migration = by_key.get(dep.get_unique_key())
        if migration is not None:
            dep.virtual_path = migration.subdir
            dep.is_virtual = True


def pin_to_locked_commit(
    declared: Iterable[DependencyReference], migrations: Iterable[SubdirMigration]
) -> None:
    """Resolve each staged migration at its locked commit (plain install)."""
    by_key = {migration.new_key: migration for migration in migrations}
    for dep in declared:
        migration = by_key.get(dep.get_unique_key())
        if migration is not None and migration.locked_commit and not dep.reference:
            dep.reference = migration.locked_commit


_COMMENT = re.compile(r"\s+#.*$")


def _entry_value(text: str) -> str:
    return _COMMENT.sub("", text).strip().strip("'\"")


def _matches(value: str, key: str) -> bool:
    try:
        return DependencyReference.parse(value).get_unique_key() == key
    except ValueError:
        return False


def _rewrite_one(lines: list[str], migration: SubdirMigration) -> list[str]:
    hits: list[tuple[int, str, str]] = []
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        stripped = body.lstrip()
        if stripped.startswith("#"):
            continue
        item = stripped[2:].lstrip() if stripped.startswith("- ") else None
        if (
            item is not None
            and not item.startswith(("git:", "path:", "{"))
            and ":" not in (_entry_value(item).split("://", 1)[-1])
        ):
            if _matches(_entry_value(item), migration.old_key):
                hits.append((index, "scalar", item))
            continue
        field = item if item is not None else stripped
        if field.startswith("git:") and _matches(_entry_value(field[4:]), migration.old_key):
            hits.append((index, "git", field))
    if len(hits) != 1:
        raise SubdirMigrationError(
            f"Expected exactly one apm.yml entry for {migration.old_key}, found {len(hits)}. "
            "No manifest changes were written."
        )
    index, kind, field = hits[0]
    line = lines[index]
    newline = line[len(line.rstrip("\r\n")) :]
    body = line[: len(line) - len(newline)]
    if kind == "git":
        column = body.index("git:")
        return [
            *lines[: index + 1],
            f"{' ' * column}path: {migration.subdir}{newline or chr(10)}",
            *lines[index + 1 :],
        ]
    dash = body.index("- ")
    value = _entry_value(field)
    comment = _COMMENT.search(field)
    parsed = DependencyReference.parse(value)
    pad = " " * (dash + 2)
    rewritten = [
        f"{' ' * dash}- git: {parsed.to_github_url()}{comment.group(0) if comment else ''}{newline or chr(10)}"
    ]
    rewritten.append(f"{pad}path: {migration.subdir}{newline or chr(10)}")
    if parsed.reference:
        rewritten.append(f"{pad}ref: {parsed.reference}{newline or chr(10)}")
    return [*lines[:index], *rewritten, *lines[index + 1 :]]


def rewrite_manifest_text(text: str, migrations: Iterable[SubdirMigration]) -> str:
    """Return *text* with each migrated entry naming its subdirectory."""
    lines = text.splitlines(keepends=True)
    for migration in migrations:
        lines = _rewrite_one(lines, migration)
    return "".join(lines)


def rewrite_manifest(manifest_path: Path, migrations: Sequence[SubdirMigration]) -> None:
    """Persist the migrations in ``apm.yml`` atomically; raise before any write."""
    if not migrations:
        return
    path = Path(manifest_path)
    original = path.read_text(encoding="utf-8")
    updated = rewrite_manifest_text(original, migrations)
    if updated == original:
        return
    from ..utils.yaml_io import write_yaml_text_atomic

    write_yaml_text_atomic(path, updated, tmp_suffix=".apm-subdir-migration.tmp")
