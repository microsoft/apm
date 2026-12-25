"""Discovery functionality for primitive files."""

from __future__ import annotations

import fnmatch
import logging
import os
import time
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.scope import manifest_file

from ..constants import DEFAULT_SKIP_DIRS
from ..utils import perf_stats
from ..utils.diagnostics import printable_ascii_text
from ..utils.exclude import should_exclude, validate_exclude_patterns
from ..utils.path_security import (
    ensure_path_within,
    filesystem_containment,
    has_symlink_component,
    resolve_for_containment,
)
from ..utils.paths import portable_relpath, relative_to
from .models import PrimitiveCollection
from .parser import parse_primitive_file, parse_skill_file

if TYPE_CHECKING:
    from ..compilation.inventory import CompileInventory

logger = logging.getLogger(__name__)
from ..deps.lockfile import LockFile, resolve_lockfile_path_for_read  # noqa: E402
from ..models.apm_package import APMPackage  # noqa: E402

# Common primitive patterns for local discovery (with recursive search)
LOCAL_PRIMITIVE_PATTERNS: dict[str, list[str]] = {
    "chatmode": [
        # Standard (.agent.md)
        "**/.apm/agents/*.agent.md",
        "**/.github/agents/*.agent.md",
        "**/*.agent.md",  # Generic .agent.md files
    ],
    "instruction": [
        "**/.apm/instructions/*.instructions.md",
        "**/.github/instructions/*.instructions.md",
        "**/*.instructions.md",  # Generic .instructions.md files
    ],
    "context": [
        "**/.apm/context/*.context.md",
        "**/.apm/memory/*.memory.md",  # APM memory convention
        "**/.github/context/*.context.md",
        "**/.github/memory/*.memory.md",  # VSCode compatibility
        "**/*.context.md",  # Generic .context.md files
        "**/*.memory.md",  # Generic .memory.md files
    ],
}

# Canonical primitive-file extensions, derived from LOCAL_PRIMITIVE_PATTERNS
# so a new primitive type added there is automatically recognized anywhere
# the suffix set is consumed (e.g. ``apm compile --watch`` smart-skip).
# Computed at module load (one allocation) and exposed as a frozenset for
# O(1) membership testing on the hot path. SKILL files are matched by
# exact basename, not suffix, so they are NOT included here -- callers that
# care about skills must additionally check ``os.path.basename(p) == "SKILL.md"``.
PRIMITIVE_SUFFIXES: frozenset[str] = frozenset(
    "." + pattern.rsplit("*.", 1)[1]
    for patterns in LOCAL_PRIMITIVE_PATTERNS.values()
    for pattern in patterns
    if "*." in pattern
)


# Dependency primitive patterns (for .apm directory within dependencies)
DEPENDENCY_PRIMITIVE_PATTERNS: dict[str, list[str]] = {
    "chatmode": [
        "agents/*.agent.md",
    ],
    "instruction": ["instructions/*.instructions.md"],
    "context": ["context/*.context.md", "memory/*.memory.md"],
}

# Dependency primitive patterns for .github directory within dependencies.
# Some packages store primitives in .github/ instead of (or in addition to) .apm/.
DEPENDENCY_GITHUB_PRIMITIVE_PATTERNS: dict[str, list[str]] = {
    "chatmode": [
        "agents/*.agent.md",
    ],
    "instruction": ["instructions/*.instructions.md"],
    "context": [
        "context/*.context.md",
        "memory/*.memory.md",
    ],
}


# Process-scoped memo for ``discover_primitives``. Keyed on the
# resolved absolute base directory + canonical exclude-patterns tuple.
# Cleared explicitly at the start of every install pipeline run by
# ``clear_discovery_cache()``. NOT thread-safe by design -- the
# integrate phase that consumes it is sequential. See issue #1533.
_DISCOVERY_CACHE: dict[tuple[str, tuple[str, ...]], PrimitiveCollection] = {}


def clear_discovery_cache() -> None:
    """Drop all memoized ``discover_primitives`` results.

    Call at the start of every install pipeline invocation so counts
    from earlier runs (tests, REPL, long-lived processes) cannot leak
    into the next install's discovery results.
    """
    _DISCOVERY_CACHE.clear()


def cached_primitives(base_dir: str) -> PrimitiveCollection | None:
    """The collection this run already discovered for *base_dir*, without discovering."""
    return _DISCOVERY_CACHE.get(_discovery_cache_key(base_dir, None))


def _discovery_cache_key(
    base_dir: str, exclude_patterns: list[str] | None
) -> tuple[str, tuple[str, ...]]:
    """Build a stable cache key for ``discover_primitives``.

    Uses ``os.path.realpath`` instead of ``Path.resolve()`` for symlink
    canonicalization without the per-component pathlib overhead.
    """
    canonical_base = os.path.realpath(base_dir)
    canonical_excl = tuple(sorted(exclude_patterns)) if exclude_patterns else ()
    return (canonical_base, canonical_excl)


def _named_by_agent_classifier(file_path: str | Path, base_dir: str) -> bool:
    """Whether install's agent classification names this file when it is undecodable.

    That owner reads a package's root ``*.agent.md`` and ``.apm/agents/**``; any
    other undecodable primitive keeps this scan's own warning.
    """
    try:
        parts = Path(file_path).resolve().relative_to(Path(base_dir).resolve()).parts
    except ValueError:
        return False
    return (len(parts) == 1 and parts[0].endswith(".agent.md")) or parts[:2] == (
        ".apm",
        "agents",
    )


def describe_parse_failures(collection: PrimitiveCollection, base_dir: str | Path) -> list[str]:
    """Return one ASCII line naming each project file that could not be parsed."""
    from ..utils.diagnostics import printable_ascii_text

    lines = []
    for path, error in collection.parse_failures.items():
        # The parsers wrap the fault in a message that repeats the absolute path.
        reason = " ".join(str(error.__cause__ or error.__context__ or error).split())
        name = portable_relpath(path, Path(base_dir))
        lines.append(printable_ascii_text(f"{name}: could not be parsed: {reason}"))
    return lines


def discover_for_compile(
    base_dir: str,
    warnings: list[str],
    *,
    local_only: bool,
    exclude_patterns: list[str] | None,
    inventory: CompileInventory | None,
    notices: UnreadNotices | None = None,
) -> PrimitiveCollection:
    """Discover what compile needs, adding each unparsed project file to *warnings*.

    *notices* names each dependency whose instructions are partly unread.
    """
    discover = (
        discover_primitives
        if local_only
        else partial(discover_primitives_with_dependencies, notices=notices)
    )
    collection = discover(
        base_dir, exclude_patterns=exclude_patterns, inventory=inventory, report_failures=False
    )
    warnings.extend(describe_parse_failures(collection, base_dir))
    return collection


def discover_primitives(
    base_dir: str = ".",
    exclude_patterns: list[str] | None = None,
    inventory: CompileInventory | None = None,
    *,
    report_undecodable: bool = True,
    report_failures: bool = True,
) -> PrimitiveCollection:
    """Find all APM primitive files in the project.

    Searches for .agent.md, .instructions.md, .context.md, .memory.md files
    in both .apm/ and .github/ directory structures, plus SKILL.md at root.

    Results are memoized per ``(realpath(base_dir), exclude_patterns)`` for
    the lifetime of the current install pipeline run so that the integrate
    phase's per-(integrator, target) loop does not re-walk the same tree
    N times. See ``clear_discovery_cache()`` for invalidation.

    Args:
        base_dir (str): Base directory to search in. Defaults to current directory.
        exclude_patterns (Optional[List[str]]): Glob patterns for paths to exclude.
        report_undecodable (bool): Print a warning for a file that is not valid
            UTF-8. Install passes False: its classification owner names the file.
        report_failures (bool): Print parse failures. Pass False when the caller
            reports ``collection.parse_failures`` itself.

    Returns:
        PrimitiveCollection: Collection of discovered and parsed primitives.
    """
    started = time.perf_counter()
    cache_key = _discovery_cache_key(base_dir, exclude_patterns)
    cached = None if inventory is not None else _DISCOVERY_CACHE.get(cache_key)
    if cached is not None:
        perf_stats.record_discovery(
            base_dir=str(base_dir),
            duration_s=time.perf_counter() - started,
            cache_hit=True,
        )
        return cached

    collection = PrimitiveCollection()
    safe_patterns = validate_exclude_patterns(exclude_patterns)
    snapshot = inventory
    if snapshot is None and os.path.isdir(base_dir):
        from ..compilation.inventory import CompileInventory

        # One walk serves every primitive type (#5838): the snapshot is pattern-independent.
        snapshot = CompileInventory.collect(Path(base_dir), exclude_patterns=safe_patterns)

    # Find and parse files for each primitive type
    for primitive_type, patterns in LOCAL_PRIMITIVE_PATTERNS.items():  # noqa: B007
        files = find_primitive_files(
            base_dir,
            patterns,
            exclude_patterns=safe_patterns,
            inventory=snapshot,
        )

        for file_path in files:
            try:
                primitive = parse_primitive_file(file_path, source="local")
                collection.add_primitive(primitive)
            except Exception as e:
                collection.parse_failures[Path(file_path)] = e
                if report_failures and (
                    report_undecodable
                    or not isinstance(e.__cause__, UnicodeDecodeError)
                    or not _named_by_agent_classifier(file_path, base_dir)
                ):
                    print(f"Warning: Failed to parse {file_path}: {e}")

    # Discover SKILL.md at project root
    _discover_local_skill(
        base_dir, collection, exclude_patterns=safe_patterns, report_failures=report_failures
    )

    if inventory is None:
        _DISCOVERY_CACHE[cache_key] = collection
    perf_stats.record_discovery(
        base_dir=str(base_dir),
        duration_s=time.perf_counter() - started,
        cache_hit=False,
    )
    return collection


def discover_primitives_with_dependencies(
    base_dir: str = ".",
    exclude_patterns: list[str] | None = None,
    inventory: CompileInventory | None = None,
    *,
    report_failures: bool = True,
    notices: UnreadNotices | None = None,
) -> PrimitiveCollection:
    """Enhanced primitive discovery including dependency sources.

    Priority Order:
    1. Local .apm/ (highest priority - always wins)
    2. Dependencies in declaration order (first declared wins)
    3. Plugins (lowest priority)

    Args:
        base_dir (str): Base directory to search in. Defaults to current directory.
        exclude_patterns (Optional[List[str]]): Glob patterns for paths to exclude.
        notices: Names each dependency whose instructions are partly unread.

    Returns:
        PrimitiveCollection: Collection of discovered and parsed primitives with source tracking.
    """
    collection = PrimitiveCollection()
    safe_patterns = validate_exclude_patterns(exclude_patterns)

    # Phase 1: Local primitives (highest priority)
    scan_local_primitives(
        base_dir,
        collection,
        exclude_patterns=safe_patterns,
        inventory=inventory,
        report_failures=report_failures,
    )

    # Phase 1b: Local SKILL.md
    _discover_local_skill(
        base_dir, collection, exclude_patterns=safe_patterns, report_failures=report_failures
    )

    # Phase 2: Dependency primitives (lower priority, with conflict detection)
    # Plugins are normalized into standard APM packages during install
    # (apm.yml + .apm/ are synthesized), so scan_dependency_primitives handles them.
    scan_dependency_primitives(base_dir, collection, inventory=inventory, notices=notices)

    return collection


def scan_local_primitives(
    base_dir: str,
    collection: PrimitiveCollection,
    exclude_patterns: list[str] | None = None,
    inventory: CompileInventory | None = None,
    *,
    report_failures: bool = True,
) -> None:
    """Scan local .apm/ directory for primitives.

    Args:
        base_dir (str): Base directory to search in.
        collection (PrimitiveCollection): Collection to add primitives to.
        exclude_patterns (Optional[List[str]]): Pre-validated exclude patterns.
    """
    # Find and parse files for each primitive type
    for primitive_type, patterns in LOCAL_PRIMITIVE_PATTERNS.items():  # noqa: B007
        files = find_primitive_files(
            base_dir,
            patterns,
            exclude_patterns=exclude_patterns,
            inventory=inventory,
        )

        # Filter out files from apm_modules to avoid conflicts with dependency scanning
        local_files = []
        base_path = Path(base_dir)
        apm_modules_path = base_path / "apm_modules"

        for file_path in files:
            # Only include files that are NOT in apm_modules directory
            if _is_under_directory(file_path, apm_modules_path):
                continue
            local_files.append(file_path)

        for file_path in local_files:
            try:
                primitive = parse_primitive_file(file_path, source="local")
                collection.add_primitive(primitive)
            except Exception as e:
                collection.parse_failures[Path(file_path)] = e
                if report_failures:
                    print(f"Warning: Failed to parse local primitive {file_path}: {e}")


def _is_under_directory(file_path: Path, directory: Path) -> bool:
    """Check if a file path is under a specific directory.

    Args:
        file_path (Path): Path to check.
        directory (Path): Directory to check against.

    Returns:
        bool: True if file_path is under directory, False otherwise.
    """
    try:
        file_path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def scan_dependency_primitives(
    base_dir: str,
    collection: PrimitiveCollection,
    inventory: CompileInventory | None = None,
    notices: UnreadNotices | None = None,
) -> None:
    """Scan all dependencies in apm_modules/ with priority handling.

    Args:
        base_dir (str): Base directory to search in.
        collection (PrimitiveCollection): Collection to add primitives to.
        notices: Names each dependency whose instructions are partly unread.
    """
    apm_modules_path = Path(base_dir) / "apm_modules"
    if not apm_modules_path.exists():
        return

    # Get dependency declaration order from apm.yml
    dependency_order = get_dependency_declaration_order(base_dir)

    # Process dependencies in declaration order
    for dep_name in dependency_order:
        # Join all path parts to handle variable-length paths:
        # GitHub: "owner/repo" (2 parts)
        # Azure DevOps: "org/project/repo" (3 parts)
        # Virtual subdirectory: "owner/repo/subdir" or deeper (3+ parts)
        parts = dep_name.split("/")
        dep_path = apm_modules_path.joinpath(*parts)

        if dep_path.exists() and dep_path.is_dir():
            scan_directory_with_source(
                dep_path,
                collection,
                source=f"dependency:{dep_name}",
                inventory=inventory,
            )
            if notices is not None:
                notices.name(dep_path, dep_name)


def unread_instructions(package: Path) -> dict[str, int]:
    """Count the instruction files of *package* that dependency discovery does not read.

    Maps ``.apm/instructions`` and ``.github/instructions`` to the number of files
    below them that no dependency pattern matches: those in sub-folders (#7574).
    Lists these folders only and opens no file. A link (a symbolic link or a Windows
    junction) is neither followed nor counted, wherever it points.
    """
    return _unread_instruction_folders(package)[0]


def _unread_instruction_folders(package: Path) -> tuple[dict[str, int], list[str]]:
    """:func:`unread_instructions`, and the folders it could not read (5047455946).

    A folder that can be listed but not searched raises from a stat; it is named, its
    files are not counted, and the command goes on.
    """
    unread: dict[str, int] = {}
    unreadable: list[str] = []
    for base, patterns in (
        (".apm", DEPENDENCY_PRIMITIVE_PATTERNS),
        (".github", DEPENDENCY_GITHUB_PRIMITIVE_PATTERNS),
    ):
        read = patterns["instruction"]
        folder = package / base / "instructions"
        try:
            if not folder.is_dir() or has_symlink_component(package, folder):
                continue
            with os.scandir(folder) as children:
                if not any(child.is_dir() for child in children):
                    continue  # flat: do not load the compile package for an install
            from ..compilation.inventory import CompileInventory

            inventory = CompileInventory.collect(folder, skip_links=True)
            count = _count_unread(package, folder, inventory, read, unreadable)
        except (OSError, ValueError) as exc:  # a notice never fails the command
            logger.debug("Not listing %s: %s", folder, exc)
            if isinstance(exc, OSError):
                unreadable.append(_unreadable_folder(package, folder, exc))
            continue
        if count:
            unread[f"{base}/instructions"] = count
    return unread, unreadable


def _count_unread(
    package: Path,
    folder: Path,
    inventory: CompileInventory,
    read: list[str],
    unreadable: list[str],
) -> int:
    """Nested instruction files under *folder* a flat read skips. A file it cannot stat
    adds its folder to *unreadable* once; the readable files still count (5048093488)."""
    count = 0
    for path in inventory.files_within(inventory.root):
        if not fnmatch.fnmatch(path.name, "*.instructions.md"):
            continue
        try:
            if path.is_symlink():
                continue
        except OSError as exc:
            if (named := _unreadable_folder(package, folder, exc)) not in unreadable:
                unreadable.append(named)
            continue
        rel = relative_to(path, inventory.root).as_posix()
        count += not _matches_any_pattern(f"instructions/{rel}", read)
    return count


def _unreadable_folder(package: Path, folder: Path, exc: OSError) -> str:
    """The folder *exc* could not read, below *package*, as a printed path."""
    named = Path(exc.filename) if isinstance(exc.filename, str) else folder
    if named != folder and not named.is_relative_to(folder):
        named = folder
    if named.suffix == ".md":  # a file it could not stat: name the folder that holds it
        named = named.parent
    return relative_to(named, package).as_posix()


def unread_instruction_notice(package: Path, name: str) -> str | None:
    """The one line ``apm install`` and ``apm compile`` print for dependency *name*, or None.

    Project scope only: ``apm compile -g`` reads a package's sub-folders
    (``compilation/user_root_context.py``), so the line would be untrue there.
    """
    unread, unreadable = _unread_instruction_folders(package)
    shown = printable_ascii_text(name)
    parts = []
    if unread:
        parts.append(
            f"{shown}: {sum(unread.values())} instruction file(s) in "
            f"sub-folders of {' and '.join(unread)} were skipped; "
            "dependency instructions are read from a flat layout"
        )
    if unreadable:
        folders = " and ".join(f"{shown}/{printable_ascii_text(f)}" for f in unreadable)
        parts.append(f"could not read {folders}; its files were not counted")
    return "; ".join(parts) or None


class UnreadNotices:
    """One compile run's :func:`unread_instruction_notice` lines, each dependency's once.

    The team and the personal compile of a run share one, so a dependency both read is
    named once. Keyed by dependency, since two names can print alike in ASCII. Every
    run, each watch rebuild included, makes its own.
    """

    def __init__(self, logger=None, warnings: list[str] | None = None) -> None:
        """Lines go to *logger*, or without one to *warnings*, which the caller reports."""
        self._logger = logger
        self._warnings = [] if warnings is None else warnings
        self._seen: set[str] = set()

    def name(self, package: Path, name: str) -> None:
        """Print dependency *name*'s line, if it has one and this run has not looked yet."""
        if name in self._seen:
            return
        self._seen.add(name)
        if line := unread_instruction_notice(package, name):
            if self._logger is None:
                self._warnings.append(line)
            else:
                self._logger.warning(line)

    def name_all(self, root: Path) -> None:
        """The same for every dependency of *root*, for a run whose own compile prints none:
        a personal dry run renders nothing, and ``--check`` compiles without output.
        Reads only; never fails the command."""
        try:
            names = get_dependency_declaration_order(str(root))
        except (OSError, ValueError) as exc:
            logger.debug("Not looking for unread instructions: %s", exc)
            return
        for name in names:
            self.name(root.joinpath("apm_modules", *name.split("/")), name)


def unread_instruction_notices(
    root: Path, package: APMPackage | None, lock: LockFile | None
) -> list[str]:
    """Install's lines: one per affected dependency, in the order compile reads them.

    *package* and *lock* are the manifest and lockfile the install already holds, so
    neither is read again. Only packages they name count: a directory a removed
    dependency left in *root*'s ``apm_modules`` is not reported.
    """
    modules = root / "apm_modules"
    try:
        ensure_path_within(modules, root)
        names = _declaration_order(package, lock, modules)
    except (OSError, ValueError) as exc:  # a notice never fails the command
        logger.debug("Not looking for unread instructions: %s", exc)
        return []
    lines = (unread_instruction_notice(modules.joinpath(*n.split("/")), n) for n in names)
    return [line for line in lines if line is not None]


def get_dependency_declaration_order(
    base_dir: str, *, installation_root: Path | None = None
) -> list[str]:
    """Get APM dependency installed paths in their declaration order.

    The returned list contains the actual installed path for each dependency,
    combining:
    1. Direct dependencies from apm.yml (highest priority, declaration order)
    2. Transitive dependencies from the selected lockfile (after direct deps)

    This ensures transitive dependencies are included in primitive discovery
    and compilation, not just direct dependencies. Canonical materialization
    preserves host namespace depth, virtual subdirectories, aliases, and casing.

    Args:
        base_dir (str): Base directory containing apm.yml.
        installation_root: Root containing the installed modules and lockfile.
            Defaults to base_dir; may differ after ``apm install --root``.

    Returns:
        List[str]: List of dependency installed paths in declaration order.
    """
    project_root = Path(base_dir)
    installed_root = installation_root if installation_root is not None else project_root
    modules_root = installed_root / "apm_modules"
    ensure_path_within(modules_root, installed_root)
    apm_yml_path = manifest_file(project_root)
    ensure_path_within(apm_yml_path, project_root)
    package = None
    if apm_yml_path.exists() or apm_yml_path.is_symlink():
        package = APMPackage.from_apm_yml(apm_yml_path)
    lockfile_path = resolve_lockfile_path_for_read(installed_root, read_only=True)
    ensure_path_within(lockfile_path, installed_root)
    return _declaration_order(package, LockFile.read(lockfile_path), modules_root)


def _declaration_order(
    package: APMPackage | None, lock: LockFile | None, modules_root: Path
) -> list[str]:
    """:func:`get_dependency_declaration_order` for a manifest and lockfile already read."""
    dependency_names: list[str] = []
    if package is not None:
        for dep in package.get_apm_dependencies():
            # Marketplace references acquire their source coordinates at install;
            # their resolved roots come from the lockfile below.
            if not dep.is_marketplace:
                dependency_names.append(
                    portable_relpath(dep.get_install_path(modules_root), modules_root)
                )

    if lock is not None:
        dependency_names.extend(lock.get_installed_paths(modules_root))
        # Local bundles stage primitives without adding a manifest dependency.
        # Only lockfile-proven staging roots count, never arbitrary directories.
        for slug in lock.local_staging_slugs():
            ensure_path_within(modules_root / slug, modules_root)
            dependency_names.append(slug)

    return list(dict.fromkeys(dependency_names))


def _matches_any_pattern(rel_path: str, patterns: list[str]) -> bool:
    """Return ``True`` if *rel_path* matches at least one glob pattern."""
    for pattern in patterns:  # noqa: SIM110
        if _glob_match(rel_path, pattern):
            return True
    return False


def _scan_patterns(
    base_dir: Path,
    patterns: dict[str, list[str]],
    collection: PrimitiveCollection,
    source: str,
    inventory: CompileInventory | None = None,
    package_root: Path | None = None,
) -> bool:
    """Walk *base_dir* once, match files against all patterns, parse and collect.

    Replaces the previous per-pattern ``glob.glob`` loop with a single
    ``os.walk`` pass, reducing filesystem traversals from O(patterns) to O(1).

    Args:
        base_dir: Directory to scan (e.g., dep/.apm or dep/.github).
        patterns: Primitive-type → glob-pattern mapping.
        collection: Collection to add primitives to.
        source: Source identifier for discovered primitives.
    """
    if not base_dir.exists():
        return False
    shown_root = base_dir.name  # the package's own spelling, before any link resolves
    try:
        base_dir = base_dir.resolve()
    except OSError:
        base_dir = base_dir.absolute()

    # Flatten all patterns into a single list for matching
    all_patterns: list[str] = []
    for _primitive_type, type_patterns in patterns.items():
        all_patterns.extend(type_patterns)
    instruction_patterns = patterns.get("instruction", [])

    if inventory is None:
        from ..compilation.inventory import CompileInventory

        inventory = CompileInventory.collect(base_dir)
    files = inventory.files_within(base_dir)

    for file_path in files:
        rel_path = relative_to(file_path, base_dir).as_posix()
        if not _matches_any_pattern(rel_path, all_patterns):
            continue
        if package_root is not None and _links_outside(file_path, package_root):
            # Only a skipped instruction is named (#7535); any other link stays skipped.
            if _matches_any_pattern(rel_path, instruction_patterns):
                collection.outside_package_links.append((source, f"{shown_root}/{rel_path}"))
            continue
        if not file_path.is_symlink() and file_path.is_file() and _is_readable(file_path):
            try:
                primitive = parse_primitive_file(file_path, source=source)
                collection.add_primitive(primitive)
            except Exception as e:
                print(f"Warning: Failed to parse dependency primitive {file_path}: {e}")
    return bool(files)  # whether the scan listed any file (#7535 root links)


def _links_outside(file_path: Path, package_root: Path) -> bool:
    """Whether *file_path* is a link whose target lies outside *package_root*.

    Resolves the link's path only; the target is never opened. Containment is
    path_security's filesystem-aware verdict; an undecidable one counts as outside.
    """
    try:
        if not file_path.is_symlink():
            return False
        target = resolve_for_containment(file_path)
    except (OSError, RuntimeError):  # unsearchable parent or looping link: left as main
        return False
    return filesystem_containment(target, resolve_for_containment(package_root)) is not True


def _name_outside_roots(
    base_dir: Path,
    patterns: dict[str, list[str]],
    package_root: Path,
    collection: PrimitiveCollection,
    read: bool,
    source: str,
) -> None:
    """Record each instruction root of *base_dir* that is a link out of the package.

    A root is ``base_dir`` itself, named only when its scan listed nothing (*read*
    False: a root linking elsewhere in the project compiles as before), or the
    first directory of an instruction pattern (``instructions``), which discovery
    never enters as a link. Other primitive roots stay unnamed (#7535 names
    skipped instructions only).
    """
    if not read and _links_outside(base_dir, package_root):
        collection.outside_package_links.append((source, base_dir.name))
        return
    roots = sorted({pattern.split("/", 1)[0] for pattern in patterns.get("instruction", [])})
    for root in roots:
        if _links_outside(base_dir / root, package_root):
            collection.outside_package_links.append((source, f"{base_dir.name}/{root}"))


def outside_package_link_warnings(primitives: PrimitiveCollection) -> list[str]:
    """One printable warning per package instruction skipped as a link out of its package.

    Deduplicated on the raw (source, path) pair; both fields are shown with
    control and non-ASCII characters replaced, so a file name cannot forge lines.
    """
    pairs = dict.fromkeys(getattr(primitives, "outside_package_links", ()))
    return [
        f"Skipped {printable_ascii_text(path)} from "
        f"{printable_ascii_text(source.removeprefix('dependency:'))}: it is a link that "
        "resolves outside the package, so it was not compiled"
        for source, path in pairs
    ]


def report_outside_links(primitives: PrimitiveCollection, logger, warnings: list[str]) -> None:
    """Name each package instruction skipped as a link out of its package (#7535).

    Logged when a *logger* is attached; otherwise added to *warnings*, which the
    initial ``apm compile --watch`` run (no logger) reports from the result.
    """
    for message in outside_package_link_warnings(primitives):
        if logger:
            logger.warning(message)
        else:
            warnings.append(message)


def scan_directory_with_source(
    directory: Path,
    collection: PrimitiveCollection,
    source: str,
    inventory: CompileInventory | None = None,
) -> None:
    """Scan a directory for primitives with a specific source tag.

    Args:
        directory (Path): Directory to scan (e.g., apm_modules/package_name).
        collection (PrimitiveCollection): Collection to add primitives to.
        source (str): Source identifier for discovered primitives.
    """
    # Scan .apm directory within the dependency
    apm_dir = directory / ".apm"
    apm_read = apm_dir.exists() and _scan_patterns(
        apm_dir,
        DEPENDENCY_PRIMITIVE_PATTERNS,
        collection,
        source,
        inventory=inventory,
        package_root=directory,
    )
    _name_outside_roots(
        apm_dir, DEPENDENCY_PRIMITIVE_PATTERNS, directory, collection, apm_read, source
    )

    # Also scan .github directory — some packages store primitives there instead of (or
    # in addition to) .apm/.  Without this, dependency instructions in .github/instructions/
    # are silently skipped in the normal compile path (issue #631).
    github_dir = directory / ".github"
    github_read = github_dir.exists() and _scan_patterns(
        github_dir,
        DEPENDENCY_GITHUB_PRIMITIVE_PATTERNS,
        collection,
        source,
        inventory=inventory,
        package_root=directory,
    )
    _name_outside_roots(
        github_dir, DEPENDENCY_GITHUB_PRIMITIVE_PATTERNS, directory, collection, github_read, source
    )

    # Check for SKILL.md in the dependency root
    _discover_skill_in_directory(
        directory,
        collection,
        source,
        inventory=inventory,
    )


def _discover_local_skill(
    base_dir: str,
    collection: PrimitiveCollection,
    exclude_patterns: list[str] | None = None,
    *,
    report_failures: bool = True,
) -> None:
    """Discover SKILL.md at the project root.

    Args:
        base_dir (str): Base directory to search in.
        collection (PrimitiveCollection): Collection to add skill to.
        exclude_patterns (Optional[List[str]]): Pre-validated exclude patterns.
    """
    skill_path = Path(base_dir) / "SKILL.md"
    if skill_path.exists() and _is_readable(skill_path):
        if should_exclude(skill_path, Path(base_dir), exclude_patterns):
            logger.debug("Excluded by pattern: %s", skill_path)
            return
        try:
            skill = parse_skill_file(skill_path, source="local")
            collection.add_primitive(skill)
        except Exception as e:
            collection.parse_failures[skill_path] = e
            if report_failures:
                print(f"Warning: Failed to parse SKILL.md: {e}")


def _discover_skill_in_directory(
    directory: Path,
    collection: PrimitiveCollection,
    source: str,
    inventory: CompileInventory | None = None,
) -> None:
    """Discover SKILL.md in a package directory.

    Args:
        directory (Path): Package directory to check.
        collection (PrimitiveCollection): Collection to add skill to.
        source (str): Source identifier for the skill.
    """
    if inventory is not None and inventory.nested_repository_root_for(directory) is not None:
        return
    skill_path = directory / "SKILL.md"
    if not skill_path.is_symlink() and skill_path.exists() and _is_readable(skill_path):
        try:
            skill = parse_skill_file(skill_path, source=source)
            collection.add_primitive(skill)
        except Exception as e:
            print(f"Warning: Failed to parse SKILL.md in {directory}: {e}")


def _glob_match(rel_path: str, pattern: str) -> bool:
    """Match a forward-slash relative path against a glob pattern.

    Segment-aware: ``*`` and ``?`` match within a single path segment only,
    while ``**`` matches zero or more complete segments. This preserves
    standard glob semantics so a pattern like
    ``**/.apm/instructions/*.instructions.md`` does not accidentally match
    ``.apm/instructions/sub/x.instructions.md`` (the trailing ``*`` must
    not cross ``/``).

    Args:
        rel_path: Relative path using forward slashes.
        pattern: Glob pattern using forward slashes.

    Returns:
        True if the path matches the pattern.
    """
    path_parts: list[str] = [p for p in rel_path.split("/") if p]
    pattern_parts: list[str] = [p for p in pattern.split("/") if p]
    return _glob_match_parts(tuple(path_parts), tuple(pattern_parts))


def _glob_match_parts(path_parts: tuple[str, ...], pattern_parts: tuple[str, ...]) -> bool:
    """Variant of :func:`_glob_match` that accepts pre-split tuples.

    Hot-path optimization: ``find_primitive_files`` pre-splits patterns
    once per call (instead of once per file) and re-uses the segment
    tuple. The split path tuple changes per file but is cheap.
    """
    memo: dict[tuple[int, int], bool] = {}

    def _match(pi: int, qi: int) -> bool:
        key = (pi, qi)
        if key in memo:
            return memo[key]

        if qi == len(pattern_parts):
            result = pi == len(path_parts)
            memo[key] = result
            return result

        current = pattern_parts[qi]

        if current == "**":
            # ** matches zero segments, OR consumes one segment and stays at **
            result = _match(pi, qi + 1)
            if not result and pi < len(path_parts):
                result = _match(pi + 1, qi)
            memo[key] = result
            return result

        if pi >= len(path_parts):
            memo[key] = False
            return False

        # Use platform-aware fnmatch semantics so Windows matching remains
        # case-insensitive, consistent with prior glob.glob() behavior.
        result = fnmatch.fnmatch(path_parts[pi], current) and _match(pi + 1, qi + 1)
        memo[key] = result
        return result

    return _match(0, 0)


def find_primitive_files(
    base_dir: str,
    patterns: list[str],
    exclude_patterns: list[str] | None = None,
    inventory: CompileInventory | None = None,
) -> list[Path]:
    """Find primitive files matching the given patterns.

    Uses os.walk with early directory pruning instead of glob.glob(recursive=True)
    so that exclude_patterns prevent traversal into expensive subtrees.

    Symlinks are rejected outright to prevent symlink-based traversal
    attacks from malicious packages.

    Args:
        base_dir (str): Base directory to search in.
        patterns (List[str]): List of glob patterns to match.
        exclude_patterns (Optional[List[str]]): Pre-validated exclude patterns
            to prune directories early during traversal.

    Returns:
        List[Path]: List of file paths found.
    """
    if not os.path.isdir(base_dir):
        return []

    started = time.perf_counter()
    base_path = Path(base_dir).resolve()
    pattern_tuples: list[tuple[str, ...]] = [
        tuple(p for p in pat.split("/") if p) for pat in patterns
    ]
    if inventory is None:
        from ..compilation.inventory import CompileInventory

        inventory = CompileInventory.collect(base_path, exclude_patterns=exclude_patterns)
    return _find_primitive_inventory_files(
        inventory,
        base_path,
        pattern_tuples,
        exclude_patterns,
        started,
    )


def _find_primitive_inventory_files(
    inventory: CompileInventory,
    base_path: Path,
    pattern_tuples: list[tuple[str, ...]],
    exclude_patterns: list[str] | None,
    started: float,
) -> list[Path]:
    """Classify a compile inventory with the existing primitive glob grammar."""
    candidates = inventory.files_within(base_path)
    valid_files: list[Path] = []
    for file_path in candidates:
        relative_path = file_path.relative_to(base_path)
        if any(part in DEFAULT_SKIP_DIRS for part in relative_path.parts[:-1]):
            continue
        path_parts = relative_path.parts
        if not any(_glob_match_parts(path_parts, pattern) for pattern in pattern_tuples):
            continue
        if exclude_patterns and should_exclude(file_path, base_path, exclude_patterns):
            continue
        if file_path.is_file() and not file_path.is_symlink():
            valid_files.append(file_path)

    perf_stats.record_walk(
        base_dir=str(base_path),
        pattern_count=len(pattern_tuples),
        duration_s=time.perf_counter() - started,
        files_visited=len(candidates),
        files_matched=len(valid_files),
    )
    return valid_files


def _exclude_matches_dir(
    dir_path: Path,
    base_path: Path,
    exclude_patterns: list[str] | None,
) -> bool:
    """Check if a directory matches any exclude pattern (for early pruning)."""
    if not exclude_patterns:
        return False
    return should_exclude(dir_path, base_path, exclude_patterns)


def _is_readable(file_path: Path) -> bool:
    """Check if a file is readable.

    Args:
        file_path (Path): Path to check.

    Returns:
        bool: True if file is readable, False otherwise.
    """
    try:
        with open(file_path, encoding="utf-8") as f:
            f.read(1)
        return True
    except (PermissionError, UnicodeDecodeError, OSError):
        return False


def _should_skip_directory(dir_path: str) -> bool:
    """Check if a directory should be skipped during scanning.

    Args:
        dir_path (str): Directory path to check.

    Returns:
        bool: True if directory should be skipped, False otherwise.
    """
    dir_name = os.path.basename(dir_path)
    return dir_name in DEFAULT_SKIP_DIRS
