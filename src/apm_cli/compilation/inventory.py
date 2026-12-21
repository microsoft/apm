"""Read-only project inventory shared by compilation phases."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..utils.exclude import should_exclude, validate_exclude_patterns
from ..utils.paths import relative_to
from .git_ignored import GitIgnored, git_ignored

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
    _git_ignored: list[GitIgnored] = field(default_factory=list, compare=False, repr=False)

    @classmethod
    def collect(
        cls,
        root: Path,
        *,
        exclude_patterns: list[str] | None = None,
    ) -> CompileInventory:
        """Collect one exclusion-aware, symlink-safe project snapshot."""
        try:
            root = root.resolve()
        except OSError:
            root = root.absolute()
        safe_patterns = validate_exclude_patterns(exclude_patterns)
        directories: list[InventoryDirectory] = []
        nested_repository_roots: set[Path] = set()

        for directory, child_dirs, file_names in os.walk(root, followlinks=False):
            path = Path(directory)
            if should_exclude(path, root, safe_patterns):
                child_dirs[:] = []
                continue
            if path != root and (".git" in file_names or ".git" in child_dirs):
                nested_repository_roots.add(path)
                child_dirs[:] = []
                continue

            admitted_children = sorted(
                name
                for name in child_dirs
                if name not in _UNIVERSALLY_SKIPPED_DIRS
                and not should_exclude(path / name, root, safe_patterns)
            )
            child_dirs[:] = admitted_children
            relative_path = relative_to(path, root)
            directories.append(
                InventoryDirectory(
                    path=path,
                    relative_path=relative_path,
                    depth=len(relative_path.parts),
                    child_names=tuple(admitted_children),
                    file_names=tuple(sorted(file_names)),
                )
            )

        return cls(
            root=root,
            directories=tuple(directories),
            nested_repository_roots=frozenset(nested_repository_roots),
            _directory_positions={entry.path: index for index, entry in enumerate(directories)},
        )

    def git_ignored(self, sources: frozenset[tuple[str, ...]] = frozenset()) -> GitIgnored:
        """The paths git ignores and does not track under :attr:`root` (#7446).

        Placement and coverage skip them, so a generated folder present in one
        checkout and absent in another never changes what ``apm compile`` writes.
        Asked lazily and once per snapshot, from the compile's one checkout listing.
        The first caller (primitive discovery) names its local *sources*: an untracked
        folder holding one, or a file placement reads, is asked what git ignores in it.
        """
        if not self._git_ignored:

            def reads(parts: tuple[str, ...]) -> bool:
                return any(source[: len(parts)] == parts for source in sources) or (
                    self._holds_placement_files(parts)
                )

            self._git_ignored.append(git_ignored(self.root, reads))
        return self._git_ignored[0]

    def _holds_placement_files(self, parts: tuple[str, ...]) -> bool:
        """Whether the folder at *parts* holds a file placement counts: one whose path has
        no hidden folder (placement's own rule; APM output roots such as ``.codex/``)."""
        for path in self.files_within(self.root.joinpath(*parts)):
            relative = relative_to(path, self.root).parts
            if not any(part.startswith(".") for part in relative):
                return True
        return False

    def git_ignored_sources(self, files: list[Path]) -> frozenset[Path]:
        """The local primitive *files* git ignores and does not track (#7446): one
        checkout holds them and CI does not, so compile never reads them."""
        parts: dict[Path, tuple[str, ...]] = {}
        for path in files:
            try:
                parts[path] = relative_to(path, self.root).parts
            except ValueError:
                continue
        if not parts:
            return frozenset()
        ignored = self.git_ignored(frozenset(parts.values()))
        return frozenset(path for path, rel in parts.items() if ignored.covers_file(rel))

    def contains_directory(self, path: Path) -> bool:
        """Return whether *path* was observed as a directory."""
        return path in self._directory_positions

    def nested_repository_root_for(self, path: Path) -> Path | None:
        """Return the nested repository containing *path*, if any."""
        try:
            resolved = path.resolve()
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
            resolved_directory = directory.resolve()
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
