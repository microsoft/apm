"""Read-only project inventory shared by compilation phases."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ..utils.exclude import matches_glob, should_exclude, validate_exclude_patterns
from ..utils.paths import relative_to

_UNIVERSALLY_SKIPPED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
    }
)


@dataclass(frozen=True)
class InventoryDirectory:
    """One directory observed during a compilation inventory walk."""

    path: Path
    relative_path: Path
    depth: int
    child_names: tuple[str, ...]
    file_names: tuple[str, ...]


@dataclass(frozen=True)
class CompileInventory:
    """Deterministic, read-only filesystem snapshot for one compile invocation.

    The inventory owns the active-checkout boundary. Nested Git repositories
    remain recorded as roots but their contents are never admitted to consumers.
    """

    root: Path
    directories: tuple[InventoryDirectory, ...]
    nested_repository_roots: frozenset[Path]
    _directory_positions: dict[Path, int]
    # The compile's validated ``exclude:`` patterns this snapshot honoured.
    exclude_patterns: tuple[str, ...] = ()
    # Paths are recorded as the project spells them (a linked apm_modules store, #7508).
    lexical: bool = False

    @classmethod
    def collect(
        cls,
        root: Path,
        *,
        exclude_patterns: list[str] | tuple[str, ...] | None = None,
        logical_root: str = "",
        logical_base: Path | None = None,
    ) -> CompileInventory:
        """Collect one exclusion-aware, symlink-safe project snapshot.

        *logical_root* is the project-relative path *root* is reached by when it
        lies outside the project (a linked ``apm_modules`` store, #7508): every
        exclusion is then judged on that path, as for a regular folder there.
        *logical_base* is that path, absolute: the snapshot then records every
        file below it, never at the store's own location, so nothing downstream
        (link text, source attribution) sees where the store really lives.
        """
        try:
            root = root.resolve()
        except OSError:
            root = root.absolute()
        safe_patterns = validate_exclude_patterns(list(exclude_patterns or ()))

        def excluded(path: Path) -> bool:
            if not logical_root:
                return should_exclude(path, root, safe_patterns)
            rel = relative_to(path, root).as_posix()
            logical = logical_root if rel == "." else f"{logical_root}/{rel}"
            return any(matches_glob(logical, pattern) for pattern in safe_patterns)

        directories: list[InventoryDirectory] = []
        nested_repository_roots: set[Path] = set()

        for directory, child_dirs, file_names in os.walk(root, followlinks=False):
            path = Path(directory)
            if excluded(path):
                child_dirs[:] = []
                continue
            if path != root and (".git" in file_names or ".git" in child_dirs):
                nested_repository_roots.add(path)
                child_dirs[:] = []
                continue

            admitted_children = sorted(
                name
                for name in child_dirs
                if name not in _UNIVERSALLY_SKIPPED_DIRS and not excluded(path / name)
            )
            child_dirs[:] = admitted_children
            relative_path = relative_to(path, root)
            directories.append(
                InventoryDirectory(
                    path=path if logical_base is None else logical_base / relative_path,
                    relative_path=relative_path,
                    depth=len(relative_path.parts),
                    child_names=tuple(admitted_children),
                    file_names=tuple(sorted(file_names)),
                )
            )

        if logical_base is not None:
            nested_repository_roots = {
                logical_base / relative_to(path, root) for path in nested_repository_roots
            }
        return cls(
            root=root if logical_base is None else logical_base,
            directories=tuple(directories),
            nested_repository_roots=frozenset(nested_repository_roots),
            _directory_positions={entry.path: index for index, entry in enumerate(directories)},
            exclude_patterns=tuple(safe_patterns or ()),
            lexical=logical_base is not None,
        )

    def spelled(self, path: Path) -> Path:
        """*path* as this snapshot records it: resolved, or as the project spells it."""
        if self.lexical:
            return Path(os.path.abspath(path))
        return path.resolve()

    def contains_directory(self, path: Path) -> bool:
        """Return whether *path* was observed as a directory."""
        return path in self._directory_positions

    def nested_repository_root_for(self, path: Path) -> Path | None:
        """Return the nested repository containing *path*, if any."""
        try:
            resolved = self.spelled(path)
        except OSError:
            resolved = path.absolute()
        try:
            relative_to(resolved, self.root)
        except ValueError:
            return None
        current = resolved
        while current != self.root:
            if current in self.nested_repository_roots:
                return current
            current = current.parent
        return None

    def files_under(self, roots: frozenset[str] | None = None) -> tuple[Path, ...]:
        """Return non-hidden candidate files, optionally under literal roots."""
        files: list[Path] = []
        for entry in self.directories:
            if roots is not None and (
                not entry.relative_path.parts or entry.relative_path.parts[0] not in roots
            ):
                continue
            files.extend(entry.path / name for name in entry.file_names if not name.startswith("."))
        return tuple(files)

    def files_within(self, directory: Path) -> tuple[Path, ...]:
        """Return every recorded file beneath an inventory directory."""
        try:
            resolved_directory = self.spelled(directory)
            relative_directory = relative_to(resolved_directory, self.root)
        except (OSError, ValueError):
            return ()
        start = self._directory_positions.get(resolved_directory)
        if start is None:
            return ()
        files: list[Path] = []
        # os.walk emits each directory's subtree contiguously in this snapshot.
        for entry in self.directories[start:]:
            try:
                entry.relative_path.relative_to(relative_directory)
            except ValueError:
                break
            files.extend(entry.path / name for name in entry.file_names)
        return tuple(files)
