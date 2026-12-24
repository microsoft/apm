"""Context Optimizer for APM distributed compilation system.

This module implements the Context Optimization Engine that minimizes
irrelevant context loaded by agents working in specific directories,
following the Minimal Context Principle.
"""

import builtins
import fnmatch
import os
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ..integration.targets import static_target_roots
from ..output.models import (
    CompilationResults,
    OptimizationDecision,
    OptimizationStats,
    PlacementStrategy,
    PlacementSummary,
    ProjectAnalysis,
)
from ..primitives.models import Instruction
from ..utils.exclude import matches_glob, should_exclude, validate_exclude_patterns
from ..utils.paths import portable_relpath
from ..utils.patterns import (
    literal_apply_to_top_level_roots,
    parse_apply_to,
)
from .constants import decode_utf8_prefix, has_generated_marker_header
from .inventory import CompileInventory
from .root_context_protection import catalog_root_context_markers

# CRITICAL: Shadow Click commands to prevent namespace collision
# When this module is imported during 'apm compile', Click's active context
# can cause set/list/dict to resolve to Click commands instead of builtins
set = builtins.set
list = builtins.list
dict = builtins.dict

# Default directory names excluded from compilation scanning.
# Shared across _analyze_project_structure, _should_exclude_subdir, and _get_all_files.
DEFAULT_EXCLUDED_DIRNAMES = frozenset(
    {
        "node_modules",
        "__pycache__",
        ".git",
        "dist",
        "build",
        "apm_modules",
    }
)

# Hidden roots owned by supported agent tools (the target registry's hidden
# deploy roots, plus .apm). Placement may examine these trees when an applyTo
# pattern explicitly targets their non-hidden contents.
PLACEMENT_HIDDEN_TOOL_TREES = frozenset(
    {".apm", *(root for root in static_target_roots() if root.startswith("."))}
)


def hidden_tool_root(relative_parts: tuple[str, ...], hidden_roots: frozenset[str]) -> bool:
    """Whether *relative_parts* names a top-level hidden tool root in *hidden_roots*."""
    return len(relative_parts) == 1 and relative_parts[0] in hidden_roots


def placement_prunes_dir(name: str, *, outside_tool_roots: bool) -> bool:
    """Whether placement traversal prunes the directory *name* (one owner).

    Default exclusions are always pruned; a hidden directory is pruned when it
    is *outside_tool_roots*, the top-level hidden tool roots a compile's
    applyTo expressions target. Readers of compiled outputs (#5097) count every
    root in ``PLACEMENT_HIDDEN_TOOL_TREES``.
    """
    if name in DEFAULT_EXCLUDED_DIRNAMES:
        return True
    return name.startswith(".") and outside_tool_roots


def _has_text_outside_managed_section(content: str, start_marker: str, end_marker: str) -> bool:
    """Return whether authored text surrounds a complete managed-section block."""
    start = content.find(start_marker)
    end = content.find(end_marker, start + len(start_marker)) if start >= 0 else -1
    if end < 0:
        return False
    return bool((content[:start] + content[end + len(end_marker) :]).strip())


def _is_generated_context_output(
    path: Path,
    markers: tuple[str, ...] | None,
    managed_section_markers: tuple[str, str] | None = None,
) -> bool:
    """Return whether ``path`` is a context file written by a prior ``apm compile``.

    Only regular files with catalog context filenames are probed. Symlinks,
    special files, unreadable or non-UTF-8 files, and managed-section files
    with authored text outside the managed block count as authored.
    """
    if markers is None:
        return False
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as handle:
            raw = handle.read() if managed_section_markers else handle.read(4096)
        content = decode_utf8_prefix(raw)
    except (OSError, UnicodeDecodeError):
        return False
    if managed_section_markers is not None and _has_text_outside_managed_section(
        content, *managed_section_markers
    ):
        return False
    return has_generated_marker_header(content, markers)


@dataclass
class DirectoryAnalysis:
    """Analysis of a directory's file distribution and patterns."""

    directory: Path
    depth: int
    total_files: int
    pattern_matches: builtins.dict[str, int] = field(default_factory=dict)  # pattern -> count
    file_types: builtins.set[str] = field(default_factory=set)

    def get_relevance_score(self, pattern: str) -> float:
        """Calculate relevance score for a pattern in this directory."""
        if self.total_files == 0:
            return 0.0
        matches = self.pattern_matches.get(pattern, 0)
        return matches / self.total_files


@dataclass
class InheritanceAnalysis:
    """Analysis of context inheritance chain for a working directory."""

    working_directory: Path
    inheritance_chain: builtins.list[Path]  # From most specific to root
    total_context_load: int = 0
    relevant_context_load: int = 0
    pollution_score: float = 0.0

    def get_efficiency_ratio(self) -> float:
        """Calculate context efficiency ratio."""
        if self.total_context_load == 0:
            return 1.0
        return self.relevant_context_load / self.total_context_load


@dataclass
class PlacementCandidate:
    """Candidate placement for an instruction with optimization scores."""

    instruction: Instruction
    directory: Path
    direct_relevance: float
    inheritance_pollution: float
    depth_specificity: float
    total_score: float

    def __post_init__(self):
        """Calculate total optimization score."""
        self.total_score = (
            self.direct_relevance * 1.0  # Direct relevance weight
            + -self.inheritance_pollution * 0.5  # Pollution penalty
            + self.depth_specificity * 0.1  # Depth bonus
        )


class ContextOptimizer:
    """Context Optimization Engine for distributed AGENTS.md placement."""

    # Mathematical optimization parameters
    COVERAGE_EFFICIENCY_WEIGHT = 1.0
    POLLUTION_MINIMIZATION_WEIGHT = 0.8
    MAINTENANCE_LOCALITY_WEIGHT = 0.3
    DEPTH_PENALTY_FACTOR = 0.1
    DIVERSITY_FACTOR_BASE = 0.5

    # Distribution score thresholds for placement strategy
    LOW_DISTRIBUTION_THRESHOLD = 0.3
    HIGH_DISTRIBUTION_THRESHOLD = 0.7

    def __init__(
        self,
        base_dir: str = ".",
        exclude_patterns: builtins.list[str] | None = None,
        inventory: CompileInventory | None = None,
        managed_section_markers: tuple[str, str] | None = None,
    ):
        """Initialize the context optimizer.

        Args:
            base_dir (str): Base directory for optimization analysis.
            exclude_patterns (Optional[List[str]]): Glob patterns for directories to exclude.
            managed_section_markers: Configured AGENTS.md managed-section
                start/end markers, when managed-section mode is active.
        """
        try:
            self.base_dir = Path(base_dir).resolve()
        except (OSError, FileNotFoundError):
            self.base_dir = Path(base_dir).absolute()

        self._directory_cache: builtins.dict[Path, DirectoryAnalysis] = {}
        self._pattern_cache: builtins.dict[str, builtins.set[Path]] = {}

        # Performance optimization caches
        self._glob_cache: builtins.dict[str, builtins.list[str]] = {}
        self._glob_set_cache: builtins.dict[str, builtins.set[str]] = {}
        self._rel_path_cache: builtins.dict[Path, tuple[str, bool]] = {}
        self._file_list_cache: builtins.list[Path] | None = None
        self._placement_hidden_tool_trees: frozenset[str] = frozenset()
        self._scan_top_level_roots: frozenset[str] | None = None
        self._inheritance_cache: builtins.dict[Path, builtins.list[Path]] = {}  # (#171)
        self._resolved_dir_cache: builtins.dict[Path, Path] = {}
        self._timing_enabled = False
        self._phase_timings: builtins.dict[str, float] = {}

        # In-memory directory indexes populated by the canonical os.walk
        # traversal in _analyze_project_structure.  These eliminate per-pattern
        # and per-candidate Path.iterdir() filesystem calls in
        # _find_matching_directories and _calculate_inheritance_pollution.
        self._files_by_directory: builtins.dict[Path, builtins.list[Path]] = {}
        self._children_by_directory: builtins.dict[Path, builtins.list[Path]] = {}

        # Data collection for output formatting
        self._optimization_decisions: builtins.list[OptimizationDecision] = []
        self._warnings: builtins.list[str] = []
        self._errors: builtins.list[str] = []
        self._start_time: float | None = None

        # Configurable exclusion patterns (validated at init time)
        self._exclude_patterns = validate_exclude_patterns(exclude_patterns)
        self._inventory = inventory
        self._managed_section_markers = managed_section_markers

    def enable_timing(self, verbose: bool = False):
        """Enable performance timing instrumentation."""
        self._timing_enabled = verbose
        self._phase_timings.clear()

    def _time_phase(self, phase_name: str, operation_func, *args, **kwargs):
        """Time a phase of optimization and optionally log it."""
        if not self._timing_enabled:
            return operation_func(*args, **kwargs)

        start_time = time.time()
        result = operation_func(*args, **kwargs)
        duration = time.time() - start_time
        self._phase_timings[phase_name] = duration

        # Only show timing in verbose mode with professional formatting
        if self._timing_enabled and hasattr(self, "_verbose") and self._verbose:
            print(f"  {phase_name}: {duration * 1000:.1f}ms")
        return result

    def _cached_glob(self, pattern: str) -> builtins.list[str]:
        """Return project files matching ``pattern`` (``**`` recursive), cached.

        Replaces ``glob.glob(pattern, recursive=True)``, whose ``**`` follows
        directory **symlinks** and descends excluded trees like
        ``node_modules``/``dist``. On a pnpm project the symlinked ``.pnpm``
        store exposes shared packages through exponentially many paths, so a
        single ``**`` pattern made ``apm compile`` walk an effectively
        unbounded space -- pinning one core near 100% CPU with multi-GB RSS and
        never terminating.

        Instead, filter the cached project file list (:meth:`_get_all_files`,
        which walks once with :func:`os.walk` -- no symlink following -- and
        prunes excluded/hidden dirs) with the shared ``**``-aware matcher
        (:func:`apm_cli.utils.exclude.matches_glob`).
        """
        if pattern not in self._glob_cache:
            self._glob_cache[pattern] = self._safe_recursive_glob(pattern)
        return self._glob_cache[pattern]

    def _project_rel_path(self, path: Path) -> tuple[str, bool]:
        cached = self._rel_path_cache.get(path)
        if cached is None:
            try:
                cached = (path.resolve().relative_to(self.base_dir).as_posix(), True)
            except (ValueError, OSError, RuntimeError):
                cached = (portable_relpath(path, self.base_dir), False)
            self._rel_path_cache[path] = cached
        return cached

    def _resolved_dir(self, path: Path) -> Path:
        resolved = self._resolved_dir_cache.get(path)
        if resolved is None:
            resolved = self._resolved_dir_cache[path] = path.resolve()
        return resolved

    def _safe_recursive_glob(self, pattern: str) -> builtins.list[str]:
        """Symlink-safe, exclusion-aware ``glob(recursive=True)`` replacement:
        match the cached project file list against ``pattern`` (POSIX rel paths).
        """
        results: builtins.list[str] = []
        for path in self._get_all_files():
            rel = self._project_rel_path(path)[0]
            if matches_glob(rel, pattern):
                results.append(rel)
        return results

    def _get_all_files(self) -> builtins.list[Path]:
        """Get cached list of all files in project.

        Routes through :meth:`_analyze_project_structure` when the cache is
        empty so the single canonical walk builds both ``_file_list_cache``
        and ``_directory_cache`` in one pass.  Callers that invoke this method
        directly (before :meth:`optimize_instruction_placement`) are handled
        correctly: the walk runs once and the result is reused.  Triggering
        that walk clears and rebuilds ``_directory_cache`` and
        ``_pattern_cache`` as part of the canonical analysis lifecycle.
        """
        if self._file_list_cache is None:
            self._analyze_project_structure()
        return self._file_list_cache

    def optimize_instruction_placement(
        self,
        instructions: builtins.list[Instruction],
        verbose: bool = False,
        enable_timing: bool = False,
    ) -> builtins.dict[Path, builtins.list[Instruction]]:
        """Optimize placement of instructions across directories with performance timing.

        Args:
            instructions (List[Instruction]): Instructions to optimize.
            verbose (bool): Collect verbose analysis data.
            enable_timing (bool): Enable detailed timing measurements.

        Returns:
            Dict[Path, List[Instruction]]: Optimized placement mapping.
        """
        self._start_time = time.time()
        self._timing_enabled = enable_timing
        self._verbose = verbose  # Store verbose mode for timing display

        # Don't show the "timing enabled" message - it's not professional
        if enable_timing and verbose:
            self._compilation_start_time = time.time()

        self.enable_timing(verbose)
        self._optimization_decisions.clear()
        self._warnings.clear()
        self._errors.clear()
        # Shared file discovery runs once per compile batch, so traverse the
        # union of roots explicitly targeted by its instructions.
        self._placement_hidden_tool_trees = self._targeted_hidden_tool_roots(instructions)
        self._scan_top_level_roots = literal_apply_to_top_level_roots(
            instruction.apply_to for instruction in instructions
        )
        self._file_list_cache = None
        self._glob_cache.clear()
        self._glob_set_cache.clear()
        # Clear before the timed phase; analysis also clears so direct callers
        # receive the same deterministic rebuild.
        self._files_by_directory.clear()
        self._children_by_directory.clear()

        # Phase 1: Analyze project structure
        self._time_phase("Project Analysis", self._analyze_project_structure)

        # Phase 2: Analyze each instruction for optimal placement
        placement_map: builtins.dict[Path, builtins.list[Instruction]] = defaultdict(list)

        def process_instructions():
            for instruction in instructions:
                if not instruction.apply_to:
                    # Instructions without patterns go to root
                    placement_map[self.base_dir].append(instruction)

                    # Record global instruction decision
                    # Global instructions have maximum relevance since they apply everywhere
                    global_relevance = 1.0

                    self._optimization_decisions.append(
                        OptimizationDecision(
                            instruction=instruction,
                            pattern="(global)",
                            matching_directories=1,
                            total_directories=self._placement_directory_count(),
                            distribution_score=1.0,
                            strategy=PlacementStrategy.DISTRIBUTED,
                            placement_directories=[self.base_dir],
                            reasoning="Global instruction placed at project root",
                            relevance_score=global_relevance,
                        )
                    )
                    continue

                optimal_placements = self._find_optimal_placements(instruction, verbose)

                # Add instruction to optimal placement(s)
                for directory in optimal_placements:
                    placement_map[directory].append(instruction)

        self._time_phase("Instruction Processing", process_instructions)

        return dict(placement_map)

    def analyze_context_inheritance(
        self,
        working_directory: Path,
        placement_map: builtins.dict[Path, builtins.list[Instruction]],
    ) -> InheritanceAnalysis:
        """Analyze context inheritance chain for a working directory.

        Args:
            working_directory (Path): Directory where agent is working.
            placement_map (Dict[Path, List[Instruction]]): Current placement mapping.

        Returns:
            InheritanceAnalysis: Analysis of inheritance efficiency.
        """
        inheritance_chain = self._get_inheritance_chain(working_directory)

        total_context = 0
        relevant_context = 0

        for directory in inheritance_chain:
            if directory in placement_map:
                instructions = placement_map[directory]
                total_context += len(instructions)

                # Count relevant instructions for working directory
                for instruction in instructions:
                    if self._is_instruction_relevant(instruction, working_directory):
                        relevant_context += 1

        pollution_score = 1.0 - (relevant_context / total_context) if total_context > 0 else 0.0

        return InheritanceAnalysis(
            working_directory=working_directory,
            inheritance_chain=inheritance_chain,
            total_context_load=total_context,
            relevant_context_load=relevant_context,
            pollution_score=pollution_score,
        )

    def get_optimization_stats(
        self, placement_map: builtins.dict[Path, builtins.list[Instruction]]
    ) -> OptimizationStats:
        """Calculate optimization statistics for the placement map."""
        if not placement_map:
            return OptimizationStats(
                average_context_efficiency=0.0,
                total_agents_files=0,
                directories_analyzed=len(self._directory_cache),
            )

        # Calculate average context efficiency across all directories with files
        all_directories = set(self._directory_cache.keys())
        efficiency_scores = []

        for directory in all_directories:
            if self._directory_cache[directory].total_files > 0:
                inheritance = self.analyze_context_inheritance(directory, placement_map)
                efficiency_scores.append(inheritance.get_efficiency_ratio())

        average_efficiency = (
            sum(efficiency_scores) / len(efficiency_scores) if efficiency_scores else 0.0
        )

        return OptimizationStats(
            average_context_efficiency=average_efficiency,
            total_agents_files=len(placement_map),
            directories_analyzed=len(self._directory_cache),
        )

    def get_compilation_results(
        self,
        placement_map: builtins.dict[Path, builtins.list[Instruction]],
        is_dry_run: bool = False,
    ) -> CompilationResults:
        """Generate comprehensive compilation results for output formatting.

        Args:
            placement_map: Final instruction placement mapping.
            is_dry_run: Whether this is a dry run.

        Returns:
            CompilationResults with all analysis data.
        """
        # Calculate generation time
        generation_time_ms = None
        if self._start_time is not None:
            generation_time_ms = int((time.time() - self._start_time) * 1000)

        # Create project analysis
        file_types = set()
        total_files = 0

        for analysis in self._directory_cache.values():
            file_types.update(analysis.file_types)
            total_files += analysis.total_files

        # Check for constitution
        from .constitution import find_constitution

        constitution_path = find_constitution(Path(self.base_dir))
        constitution_detected = constitution_path.exists()

        project_analysis = ProjectAnalysis(
            directories_scanned=len(self._directory_cache),
            files_analyzed=total_files,
            file_types_detected=file_types,
            instruction_patterns_detected=len(self._optimization_decisions),
            max_depth=max((a.depth for a in self._directory_cache.values()), default=0),
            constitution_detected=constitution_detected,
            constitution_path=portable_relpath(constitution_path, self.base_dir)
            if constitution_detected
            else None,
        )

        # Create placement summaries
        placement_summaries = []

        # Special case: if no instructions but constitution exists, create root placement
        if not placement_map and constitution_detected:
            # Create a root placement for constitution-only projects
            root_sources = {"constitution.md"}
            summary = PlacementSummary(
                path=Path(self.base_dir),
                instruction_count=0,
                source_count=len(root_sources),
                sources=list(root_sources),
            )
            placement_summaries.append(summary)
        else:
            # Normal case: create summaries for each placement in the map
            for directory, instructions in placement_map.items():
                # Count unique sources
                sources = set()
                for instruction in instructions:
                    if hasattr(instruction, "source_file") and instruction.source_file:
                        sources.add(instruction.source_file)
                    elif hasattr(instruction, "source") and instruction.source:
                        sources.add(str(instruction.source))

                # Add constitution as a source if it exists and will be injected
                if constitution_detected:
                    sources.add("constitution.md")

                summary = PlacementSummary(
                    path=directory,
                    instruction_count=len(instructions),
                    source_count=len(sources),
                    sources=list(sources),
                )
                placement_summaries.append(summary)

        # Get optimization statistics
        optimization_stats = self.get_optimization_stats(placement_map)
        optimization_stats.generation_time_ms = generation_time_ms

        return CompilationResults(
            project_analysis=project_analysis,
            optimization_decisions=self._optimization_decisions.copy(),
            placement_summaries=placement_summaries,
            optimization_stats=optimization_stats,
            warnings=self._warnings.copy(),
            errors=self._errors.copy(),
            is_dry_run=is_dry_run,
        )

    def _analyze_project_structure(self) -> None:
        """Project full accounting and scoped candidate files from one inventory."""
        self._directory_cache.clear()
        self._pattern_cache.clear()
        self._rel_path_cache.clear()
        self._resolved_dir_cache.clear()
        self._file_list_cache = []
        self._files_by_directory.clear()
        self._children_by_directory.clear()

        inventory = self._inventory or CompileInventory.collect(self.base_dir)
        self._inventory = inventory
        selected_files = (
            None
            if self._scan_top_level_roots is None
            else set(inventory.files_under(self._scan_top_level_roots))
        )
        generated_markers_by_name = catalog_root_context_markers()
        # Git-ignored, untracked paths differ per checkout; they never place (#7446).
        ignored = inventory.git_ignored()
        for entry in inventory.directories:
            current_path = entry.path
            parts = entry.relative_path.parts
            if not self._is_placement_path(current_path, entry.relative_path) or (
                ignored and ignored.covers_directory(parts)
            ):
                continue

            # Prior compile outputs are not authored content; counting them
            # feeds placement its own output and breaks idempotency (#3506).
            project_files = [
                current_path / name
                for name in entry.file_names
                if not name.startswith(".")
                and not (ignored and ignored.covers_file((*parts, name)))
                and not _is_generated_context_output(
                    current_path / name,
                    generated_markers_by_name.get(name),
                    self._managed_section_markers,
                )
            ]
            self._children_by_directory[current_path] = [
                current_path / name
                for name in entry.child_names
                if self._is_placement_path(current_path / name)
                and not (ignored and ignored.covers_directory((*parts, name)))
            ]
            if not project_files:
                continue

            self._directory_cache[current_path] = DirectoryAnalysis(
                directory=current_path,
                depth=entry.depth,
                total_files=len(project_files),
                file_types={path.suffix for path in project_files},
            )
            candidate_files = (
                project_files
                if selected_files is None
                else [path for path in project_files if path in selected_files]
            )
            matching_files = [path for path in candidate_files if path.is_file()]
            self._file_list_cache.extend(candidate_files)
            if matching_files:
                self._files_by_directory[current_path] = matching_files

    def _is_placement_path(self, path: Path, relative_path: Path | None = None) -> bool:
        """Return whether an inventory path participates in placement accounting."""
        relative_path = relative_path or self._relative_path(path)
        if relative_path is None:
            return False
        return not (
            self._contains_unsupported_hidden_directory(path, relative_path)
            or any(part in DEFAULT_EXCLUDED_DIRNAMES for part in relative_path.parts)
            or self._should_exclude_path(path)
        )

    def _should_exclude_subdir(self, path: Path) -> bool:
        """Check if a subdirectory should be pruned from os.walk traversal.

        This is an optimization to avoid descending into excluded directories,
        which significantly improves performance in large monorepos.

        Args:
            path: Subdirectory path to check

        Returns:
            True if subdirectory should be pruned from traversal
        """
        # Check if the subdirectory itself matches an exclusion pattern
        if self._should_exclude_path(path):
            return True

        # Only roots named by this compile's applyTo expressions participate.
        # Every other hidden directory remains excluded from placement traversal.
        return placement_prunes_dir(
            path.name, outside_tool_roots=not self._is_supported_hidden_tool_root(path)
        )

    def _is_supported_hidden_tool_root(self, path: Path) -> bool:
        """Return whether ``path`` is a top-level hidden root targeted this run."""
        relative_path = self._relative_path(path)
        if relative_path is None:
            return False
        return hidden_tool_root(relative_path.parts, self._placement_hidden_tool_trees)

    def _contains_unsupported_hidden_directory(
        self, path: Path, relative_path: Path | None = None
    ) -> bool:
        """Return whether ``path`` enters a hidden tree not targeted this run."""
        relative_path = relative_path or self._relative_path(path)
        if relative_path is None:
            return True
        return bool(
            relative_path.parts
            and (
                (
                    relative_path.parts[0].startswith(".")
                    and relative_path.parts[0] not in self._placement_hidden_tool_trees
                )
                or any(part.startswith(".") for part in relative_path.parts[1:])
            )
        )

    def _targeted_hidden_tool_roots(
        self, instructions: builtins.list[Instruction]
    ) -> frozenset[str]:
        """Return supported top-level hidden roots named by applyTo patterns.

        A pattern can name the root after a wildcard (for example,
        ``**/.apm/**/*.md``), but traversal still admits only the top-level
        root through :meth:`_is_supported_hidden_tool_root`.
        """
        targeted_roots: builtins.set[str] = set()
        for instruction in instructions:
            for pattern in parse_apply_to(instruction.apply_to):
                targeted_roots.update(
                    PLACEMENT_HIDDEN_TOOL_TREES.intersection(pattern.replace("\\", "/").split("/"))
                )
        return frozenset(targeted_roots)

    def _relative_path(self, path: Path) -> Path | None:
        """Return a lexical path for a directory discovered under ``base_dir``."""
        try:
            return path.relative_to(self.base_dir)
        except ValueError:
            return None

    def _should_exclude_path(self, path: Path) -> bool:
        """Check if a path matches any exclusion pattern.

        Args:
            path: Path to check against exclusion patterns

        Returns:
            True if path should be excluded, False otherwise
        """
        return should_exclude(path, self.base_dir, self._exclude_patterns)

    def _placement_directory_count(self) -> int:
        """Count every directory in historic placement accounting."""
        return len(self._directory_cache)

    def _find_optimal_placements(
        self, instruction: Instruction, verbose: bool = False
    ) -> builtins.list[Path]:
        """Find optimal placement(s) for an instruction using mathematical optimization.

        This implements constraint satisfaction optimization that guarantees every
        instruction gets placed at its mathematically optimal location(s).

        Args:
            instruction (Instruction): Instruction to place.
            verbose (bool): Collect verbose analysis data.

        Returns:
            List[Path]: List of optimal directory placements.
        """
        return self._solve_placement_optimization(instruction, verbose)

    def _solve_placement_optimization(
        self, instruction: Instruction, verbose: bool = False
    ) -> builtins.list[Path]:
        """Mathematical optimization solver for instruction placement.

        Implements the mathematician's objective function:
        minimize: sum(context_pollution x directory_weight)
        subject to: for_all instruction -> exists placement

        Args:
            instruction (Instruction): Instruction to optimize placement for.
            verbose (bool): Collect verbose analysis data.

        Returns:
            List[Path]: Mathematically optimal placement(s).
        """
        pattern = instruction.apply_to.strip()

        # Find all directories with matching files
        matching_directories = self._find_matching_directories(pattern)

        if not matching_directories:
            # Smart fallback: Try to place in semantically appropriate directory
            intended_dir = self._extract_intended_directory_from_pattern(pattern)
            name = getattr(instruction, "name", None) or instruction.file_path.stem

            if intended_dir:
                # Place in the intended directory (e.g., docs/ for docs/**/*.md)
                placement = intended_dir
                reasoning = f"No matching files found, placed in intended directory '{portable_relpath(intended_dir, self.base_dir)}'"
                self._warnings.append(
                    f"applyTo for '{name}' matched no files - placing in '{portable_relpath(intended_dir, self.base_dir)}'"
                )
            else:
                # Fallback to root for global patterns
                placement = self.base_dir
                reasoning = "No matching files found, fallback to root placement"
                self._warnings.append(
                    f"applyTo for '{name}' matched no files - placing at project root"
                )

            # Calculate relevance score for the fallback placement
            relevance_score = 0.0  # No matches means no relevance
            if placement in self._directory_cache:
                relevance_score = self._calculate_coverage_efficiency(placement, pattern)

            decision = OptimizationDecision(
                instruction=instruction,
                pattern=pattern,
                matching_directories=0,
                total_directories=self._placement_directory_count(),
                distribution_score=0.0,
                strategy=PlacementStrategy.DISTRIBUTED,
                placement_directories=[placement],
                reasoning=reasoning,
                relevance_score=relevance_score,
            )
            self._optimization_decisions.append(decision)

            return [placement]

        # Calculate distribution score with diversity factor
        distribution_score = self._calculate_distribution_score(matching_directories)

        # Apply three-tier placement strategy based on mathematical analysis
        if distribution_score < self.LOW_DISTRIBUTION_THRESHOLD:
            # Low distribution: Single Point Placement
            strategy = PlacementStrategy.SINGLE_POINT
            placements = self._optimize_single_point_placement(
                matching_directories, instruction, verbose
            )
            reasoning = "Low distribution pattern optimized for minimal pollution"
        elif distribution_score > self.HIGH_DISTRIBUTION_THRESHOLD:
            # High distribution: Distributed Placement
            strategy = PlacementStrategy.DISTRIBUTED
            placements = self._optimize_distributed_placement(
                matching_directories, instruction, verbose
            )
            reasoning = "High distribution pattern placed at root to minimize duplication"
        else:
            # Medium distribution: Selective Multi-Placement
            strategy = PlacementStrategy.SELECTIVE_MULTI
            placements = self._optimize_selective_placement(
                matching_directories, instruction, verbose
            )
            reasoning = "Medium distribution pattern with selective high-relevance placement"

        # Calculate relevance score for the primary placement directory
        relevance_score = 0.0
        if placements:
            primary_placement = placements[0]  # Use first placement as representative
            analysis = self._placement_analysis(primary_placement, pattern)
            if analysis is not None:
                relevance_score = analysis.get_relevance_score(pattern)

        # Record optimization decision
        decision = OptimizationDecision(
            instruction=instruction,
            pattern=pattern,
            matching_directories=len(matching_directories),
            total_directories=self._placement_directory_count(),
            distribution_score=distribution_score,
            strategy=strategy,
            placement_directories=placements,
            reasoning=reasoning,
            relevance_score=relevance_score,
        )
        self._optimization_decisions.append(decision)

        return placements

    def _git_ignored_dir(self, name: str) -> bool:
        """Whether the top-level folder *name* is git-ignored and untracked (#7446): an
        applyTo folder that only some checkouts hold never receives the placement."""
        inventory = self._inventory
        return inventory is not None and inventory.git_ignored().covers_directory((name,))

    def _extract_intended_directory_from_pattern(self, pattern: str) -> Path | None:
        """Extract the intended directory from a pattern like 'docs/**/*.md' -> 'docs'.

        Args:
            pattern (str): File pattern (may be a comma-separated list).

        Returns:
            Optional[Path]: Intended directory path, or None if pattern is global.
        """
        # For comma-lists, only the first segment is consulted - the
        # placement still flows into a single directory. Decoding also
        # unescapes a sole pattern that carries ``\,``.
        segments = parse_apply_to(pattern)
        if not segments:
            return None
        pattern = segments[0]

        if not pattern or pattern.startswith("**/"):
            return None  # Global pattern

        if "/" in pattern:
            # Extract the first directory component
            parts = pattern.split("/")
            first_part = parts[0]

            # Skip if it's a wildcard
            if "*" not in first_part and first_part:
                intended_dir = self.base_dir / first_part
                if (
                    intended_dir.exists()
                    and intended_dir.is_dir()
                    and not self._should_exclude_subdir(intended_dir)
                    and not self._git_ignored_dir(first_part)
                ):
                    return intended_dir

        return None

    def _expand_glob_pattern(self, pattern: str) -> builtins.list[str]:
        """Expand glob pattern with brace expansion, supporting multiple brace groups.

        Args:
            pattern (str): Pattern like '**/*.{css,scss}' or '**/*.{test,spec}.{ts,js}'

        Returns:
            List[str]: Expanded patterns like ['**/*.css', '**/*.scss']
                       or ['**/*.test.ts', '**/*.test.js', '**/*.spec.ts', '**/*.spec.js']
        """
        import re

        # Handle brace expansion like {css,scss}
        brace_match = re.search(r"\{([^}]+)\}", pattern)
        if brace_match:
            alternatives = brace_match.group(1).split(",")
            prefix = pattern[: brace_match.start()]
            suffix = pattern[brace_match.end() :]
            # Recursively expand remaining brace groups in each result
            expanded = []
            for alt in alternatives:
                expanded.extend(self._expand_glob_pattern(prefix + alt + suffix))
            return expanded

        return [pattern]

    def _file_matches_pattern(self, file_path: Path, pattern: str) -> bool:
        """Check if a file matches a given pattern with optimized performance.

        Args:
            file_path (Path): File path to check
            pattern (str): Glob pattern or comma-separated list of globs.

        Returns:
            bool: True if file matches pattern (or any segment of a list).
        """
        # applyTo accepts a comma-separated list of globs; treat any
        # segment match as a hit so list patterns mirror per-glob semantics.
        # parse_apply_to splits only on top-level commas (commas inside
        # ``**/*.{css,scss}`` stay attached for brace expansion) and decodes
        # ``\,`` escapes, so a sole escaped pattern is decoded too.
        return any(self._segment_matches(file_path, seg) for seg in parse_apply_to(pattern))

    def _segment_matches(self, file_path: Path, pattern: str) -> bool:
        """Check *file_path* against one decoded applyTo glob."""
        # Expand any brace patterns
        expanded_patterns = self._expand_glob_pattern(pattern)

        for expanded_pattern in expanded_patterns:
            # For patterns with **, use cached glob results
            if "**" in expanded_pattern:
                rel_path, inside_project = self._project_rel_path(file_path)

                # Files resolving outside the project never match recursive patterns.
                if inside_project:
                    # Use cached glob results instead of repeated glob calls
                    matches = self._cached_glob(expanded_pattern)
                    # Use cached Set[str] to avoid recreating on every call
                    if expanded_pattern not in self._glob_set_cache:
                        self._glob_set_cache[expanded_pattern] = set(matches)
                    if rel_path in self._glob_set_cache[expanded_pattern]:
                        return True
            else:
                rel_str = self._project_rel_path(file_path)[0]
                # Preserve both legacy matches for slash-free patterns, including
                # Windows patterns whose backslashes fnmatch normalizes.
                if "/" not in expanded_pattern:
                    if fnmatch.fnmatch(rel_str, expanded_pattern) or fnmatch.fnmatch(
                        file_path.name, expanded_pattern
                    ):
                        return True
                    continue

                path_parts = rel_str.split("/")
                pattern_parts = expanded_pattern.replace(os.sep, "/").split("/")
                if len(path_parts) == len(pattern_parts) and all(
                    fnmatch.fnmatch(part, glob)
                    for part, glob in zip(path_parts, pattern_parts, strict=True)
                ):
                    return True

        return False

    def _find_matching_directories(self, pattern: str) -> builtins.set[Path]:
        """Find directories that contain files matching the pattern.

        Args:
            pattern (str): File pattern to match.

        Returns:
            Set[Path]: Set of directories with matching files.
        """
        # Use cached result if available
        if pattern in self._pattern_cache:
            return self._pattern_cache[pattern]

        normalized_pattern = pattern.strip()
        if normalized_pattern == "**":
            matching_dirs = set(self._directory_cache)
            for analysis in self._directory_cache.values():
                analysis.pattern_matches[normalized_pattern] = analysis.total_files
            self._pattern_cache[normalized_pattern] = matching_dirs
            return matching_dirs

        matching_dirs: builtins.set[Path] = set()

        # This lookup is entirely in memory; no filesystem error path remains.
        for directory, analysis in sorted(self._directory_cache.items()):
            files = self._files_by_directory.get(directory, [])

            match_count = 0
            for file_path in files:
                if self._file_matches_pattern(file_path, pattern):
                    match_count += 1
                    matching_dirs.add(directory)

            if match_count > 0:
                analysis.pattern_matches[pattern] = match_count

        self._pattern_cache[pattern] = matching_dirs
        return matching_dirs

    def _calculate_inheritance_pollution(self, directory: Path, pattern: str) -> float:
        """Calculate inheritance pollution score for placing instruction at directory.

        Args:
            directory (Path): Candidate placement directory.
            pattern (str): Instruction pattern.

        Returns:
            float: Pollution score (higher = more pollution).
        """
        pollution_score = 0.0

        # Use the in-memory children-by-directory index populated by the
        # canonical os.walk, eliminating per-candidate iterdir() calls.
        # Filter to children present in _directory_cache (i.e. have files).
        direct_children = [
            child
            for child in self._children_by_directory.get(directory, [])
            if child in self._directory_cache
        ]

        # Check only direct child directories for pollution
        for child_dir in direct_children:
            analysis = self._directory_cache[child_dir]

            # If child has no matching files, this creates pollution
            child_relevance = analysis.get_relevance_score(pattern)
            if child_relevance == 0.0:
                pollution_score += 0.5  # Strong pollution penalty
            elif child_relevance < 0.1:  # Weak relevance threshold
                pollution_score += 0.2  # Weak pollution penalty

        return pollution_score

    def _calculate_distribution_score(self, matching_directories: builtins.set[Path]) -> float:
        """Calculate distribution score with diversity factor.

        Args:
            matching_directories: Set of directories with pattern matches.

        Returns:
            float: Distribution score accounting for spread and depth diversity.
        """
        # _directory_cache only holds directories with files.
        total_dirs_with_files = len(self._directory_cache)
        if total_dirs_with_files == 0:
            return 0.0

        base_ratio = len(matching_directories) / total_dirs_with_files

        # Calculate diversity factor based on depth distribution
        depths = [self._directory_cache[d].depth for d in matching_directories]
        if not depths:
            return base_ratio

        mean_depth = sum(depths) / len(depths)
        depth_variance = sum((d - mean_depth) ** 2 for d in depths) / len(depths)
        diversity_factor = 1.0 + (depth_variance * self.DIVERSITY_FACTOR_BASE)

        return base_ratio * diversity_factor

    def _optimize_single_point_placement(
        self,
        matching_directories: builtins.set[Path],
        instruction: Instruction,
        verbose: bool = False,
    ) -> builtins.list[Path]:
        """Optimize placement for low distribution patterns (< 0.3 ratio).

        Strategy: Ensure mandatory coverage constraint first, then optimize for minimal pollution.
        Coverage guarantee takes priority over efficiency optimization.
        """
        candidates = self._generate_all_candidates(matching_directories, instruction)

        if not candidates:
            return [self.base_dir]

        # CRITICAL: Mandatory coverage constraint - filter candidates that provide complete coverage
        coverage_candidates = []
        for candidate in candidates:
            # Verify this placement can provide hierarchical coverage for ALL matching directories
            if all(
                self._is_hierarchically_covered(target, candidate.directory)
                for target in matching_directories
            ):
                # This candidate satisfies the mandatory coverage constraint
                coverage_candidates.append(candidate)

        # If no single candidate provides complete coverage, find minimal coverage placement
        if not coverage_candidates:
            minimal_coverage = self._find_minimal_coverage_placement(matching_directories)
            if minimal_coverage:
                return [minimal_coverage]
            else:
                # Ultimate fallback to root to guarantee coverage
                return [self.base_dir]

        # Among coverage-compliant candidates, select the one with best efficiency/pollution ratio
        best_candidate = max(
            coverage_candidates, key=lambda c: c.coverage_efficiency - c.pollution_score
        )

        return [best_candidate.directory]

    def _optimize_distributed_placement(
        self,
        matching_directories: builtins.set[Path],
        instruction: Instruction,
        verbose: bool = False,
    ) -> builtins.list[Path]:
        """Optimize placement for high distribution patterns (> 0.7 ratio).

        Strategy: Place at root to minimize duplication while maintaining accessibility.
        """
        return [self.base_dir]

    def _optimize_selective_placement(
        self,
        matching_directories: builtins.set[Path],
        instruction: Instruction,
        verbose: bool = False,
    ) -> builtins.list[Path]:
        """Optimize placement for medium distribution patterns (0.3-0.7 ratio).

        Strategy: Ensure hierarchical coverage - all matching files must be able
        to inherit the instruction through the hierarchical AGENTS.md system.
        """
        # First check if we can achieve complete coverage with a single high-level placement
        coverage_placement = self._find_minimal_coverage_placement(matching_directories)
        if coverage_placement:
            return [coverage_placement]

        # If single placement doesn't work, use multi-placement strategy
        candidates = self._generate_all_candidates(matching_directories, instruction)

        if not candidates:
            return [self.base_dir]

        # Filter for high-relevance candidates (top 20% or relevance > 0.8)
        high_relevance_threshold = max(
            0.8,
            sorted([c.coverage_efficiency for c in candidates], reverse=True)[
                max(0, len(candidates) // 5)
            ],
        )

        high_relevance_candidates = [
            c for c in candidates if c.coverage_efficiency >= high_relevance_threshold
        ]

        if not high_relevance_candidates:
            # Fallback: use best candidate
            high_relevance_candidates = [max(candidates, key=lambda c: c.total_score)]

        optimal_placements = [c.directory for c in high_relevance_candidates]

        # CRITICAL: Verify hierarchical coverage
        covered_directories = self._calculate_hierarchical_coverage(
            optimal_placements, matching_directories
        )
        uncovered_directories = matching_directories - covered_directories

        if uncovered_directories:
            # Coverage violation! Find minimal placement that covers everything
            minimal_coverage = self._find_minimal_coverage_placement(matching_directories)
            if minimal_coverage:
                return [minimal_coverage]
            else:
                # Fallback to root to ensure no coverage gaps
                return [self.base_dir]

        return optimal_placements

    def _generate_all_candidates(
        self, matching_directories: builtins.set[Path], instruction: Instruction
    ) -> builtins.list[PlacementCandidate]:
        """Generate all placement candidates with optimization scores.

        This includes both matching directories AND their common ancestors to ensure
        the mandatory coverage constraint can be satisfied.
        """
        candidates = []
        pattern = instruction.apply_to

        # Collect all potential placement directories:
        # 1. The matching directories themselves
        # 2. Their common ancestors (for coverage guarantee)
        potential_directories = set(matching_directories)

        # Add common ancestor directories to ensure coverage options exist
        if len(matching_directories) > 1:
            # Find common ancestors that could provide coverage
            common_ancestor = self._find_minimal_coverage_placement(matching_directories)
            if common_ancestor:
                potential_directories.add(common_ancestor)

            # Also add any intermediate directories in the inheritance chains
            for directory in matching_directories:
                chain = self._get_inheritance_chain(directory)
                # Add intermediate directories that could provide coverage
                for intermediate in chain:
                    if intermediate != directory and intermediate in self._directory_cache:
                        potential_directories.add(intermediate)

        # Generate candidates for all potential directories
        for directory in sorted(potential_directories):
            analysis = self._placement_analysis(directory, pattern)
            if analysis is None:
                continue

            # Calculate the three optimization objectives
            coverage_efficiency = analysis.get_relevance_score(pattern)
            pollution_score = self._calculate_pollution_minimization(directory, pattern)
            maintenance_locality = (
                min(1.0, analysis.pattern_matches.get(pattern, 0) / analysis.total_files)
                if analysis.total_files
                else 0.0
            )

            # Apply depth penalty for excessive nesting
            depth_penalty = max(0, (analysis.depth - 3) * self.DEPTH_PENALTY_FACTOR)

            # Calculate total objective function score
            total_score = (
                coverage_efficiency * self.COVERAGE_EFFICIENCY_WEIGHT
                + (1.0 - pollution_score) * self.POLLUTION_MINIMIZATION_WEIGHT
                + maintenance_locality * self.MAINTENANCE_LOCALITY_WEIGHT
                - depth_penalty
            )

            candidate = PlacementCandidate(
                instruction=instruction,
                directory=directory,
                direct_relevance=coverage_efficiency,  # Legacy field
                inheritance_pollution=pollution_score,  # Legacy field
                depth_specificity=analysis.depth * 0.1,  # Legacy field
                total_score=0.0,  # Temporary value, will be overwritten
            )

            # Add new optimization fields
            candidate.coverage_efficiency = coverage_efficiency
            candidate.pollution_score = pollution_score
            candidate.maintenance_locality = maintenance_locality

            # Set the mathematical optimization score (after __post_init__ has run)
            candidate.total_score = total_score

            candidates.append(candidate)

        return candidates

    def _placement_analysis(self, directory: Path, pattern: str) -> DirectoryAnalysis | None:
        """The analysis a placement candidate is scored by: its own, or, for a directory
        with no direct files (a common ancestor holding only subdirectories, #7039), one
        summed from its cached descendants. The sum is never cached, so a directory with
        direct files scores exactly as before. ``None`` when nothing below holds a file.

        cost: one walk of the candidate's subtree over the child index, reusing each
        descendant's cached analysis; only a candidate absent from the cache walks.
        """
        cached = self._directory_cache.get(directory)
        if cached is not None:
            return cached
        total = matches = 0
        pending = list(self._children_by_directory.get(directory, ()))
        while pending:
            child = pending.pop()
            analysis = self._directory_cache.get(child)
            if analysis is not None:
                total += analysis.total_files
                matches += analysis.pattern_matches.get(pattern, 0)
            pending.extend(self._children_by_directory.get(child, ()))
        if total == 0:
            return None
        depth = len(self._resolved_dir(directory).relative_to(self.base_dir).parts)
        return DirectoryAnalysis(
            directory=directory,
            depth=depth,
            total_files=total,
            pattern_matches={pattern: matches},
        )

    def _find_minimal_coverage_placement(
        self, matching_directories: builtins.set[Path]
    ) -> Path | None:
        """Find the highest directory that can provide hierarchical coverage for all matching directories.

        Args:
            matching_directories: Directories that contain files matching the pattern

        Returns:
            Path to the minimal covering directory, or None if no single placement works
        """
        if not matching_directories:
            return None

        # Convert to relative paths for easier analysis
        relative_dirs = [
            self._resolved_dir(d).relative_to(self.base_dir) for d in matching_directories
        ]

        # Find the lowest common ancestor that covers all directories
        if len(relative_dirs) == 1:
            # Single directory - we can place instruction in that directory or any parent
            return list(matching_directories)[0]

        # Find common path prefix for all directories
        common_parts = []
        min_depth = min(len(d.parts) for d in relative_dirs)

        for i in range(min_depth):
            parts_at_level = [d.parts[i] for d in relative_dirs]
            if len(set(parts_at_level)) == 1:
                # All directories share this path component
                common_parts.append(parts_at_level[0])
            else:
                break

        if common_parts:
            # Found common ancestor
            common_ancestor = self.base_dir / Path(*common_parts)
            return common_ancestor
        else:
            # No common ancestor beyond root - place at root
            return self.base_dir

    def _calculate_hierarchical_coverage(
        self, placements: builtins.list[Path], target_directories: builtins.set[Path]
    ) -> builtins.set[Path]:
        """Calculate which target directories are covered by the given placements through hierarchical inheritance.

        Args:
            placements: List of directories where AGENTS.md files will be placed
            target_directories: Directories that need to be covered

        Returns:
            Set of target directories that are covered by the placements
        """
        covered = set()

        for target in target_directories:
            for placement in placements:
                if self._is_hierarchically_covered(target, placement):
                    covered.add(target)
                    break

        return covered

    def _is_hierarchically_covered(self, target_dir: Path, placement_dir: Path) -> bool:
        """Check if target_dir can inherit instructions from placement_dir through hierarchy.

        This is true if placement_dir is target_dir itself or any parent of target_dir.
        """
        try:
            # Check if target is the same as placement or is a subdirectory of placement
            self._resolved_dir(target_dir).relative_to(self._resolved_dir(placement_dir))
            return True
        except ValueError:
            # target_dir is not under placement_dir
            return False

    def _calculate_coverage_efficiency(self, directory: Path, pattern: str) -> float:
        """Calculate how well placement covers actual usage."""
        analysis = self._directory_cache[directory]
        return analysis.get_relevance_score(pattern)

    def _calculate_pollution_minimization(self, directory: Path, pattern: str) -> float:
        """Calculate pollution score (higher = more pollution)."""
        return self._calculate_inheritance_pollution(directory, pattern)

    def _calculate_maintenance_locality(self, directory: Path, pattern: str) -> float:
        """Calculate maintenance locality score."""
        # Simple heuristic: prefer directories with more related files
        analysis = self._directory_cache[directory]
        pattern_matches = analysis.pattern_matches.get(pattern, 0)

        if analysis.total_files == 0:
            return 0.0

        return min(1.0, pattern_matches / analysis.total_files)

    def _select_clean_separation_placements(
        self, candidates: builtins.list[PlacementCandidate], pattern: str
    ) -> builtins.list[Path]:
        """Select placements that provide clean separation of concerns.

        Args:
            candidates (List[PlacementCandidate]): Sorted placement candidates.
            pattern (str): Instruction pattern.

        Returns:
            List[Path]: List of directories for clean separation.
        """
        # Look for distinct clusters of files
        clusters = []

        for candidate in candidates:
            # Check if this directory is isolated (not a parent/child of others)
            is_isolated = True

            for other in candidates:
                if candidate.directory == other.directory:
                    continue

                if self._is_child_directory(
                    candidate.directory, other.directory
                ) or self._is_child_directory(other.directory, candidate.directory):
                    is_isolated = False
                    break

            if is_isolated and candidate.direct_relevance >= 0.1:  # Use fixed threshold
                clusters.append(candidate.directory)

        # If we found clean clusters, use them
        if len(clusters) > 1:
            return clusters

        # Otherwise, return single best placement
        return []

    def _get_inheritance_chain(self, working_directory: Path) -> builtins.list[Path]:
        """Get inheritance chain from working directory to root.

        Args:
            working_directory (Path): Starting directory.

        Returns:
            List[Path]: Inheritance chain (most specific to root).
        """
        cached = self._inheritance_cache.get(working_directory)
        if cached is not None:
            return cached

        chain = []
        # Resolve the starting directory to ensure consistent path comparison
        try:
            current = working_directory.resolve()
        except (OSError, ValueError):
            current = working_directory.absolute()

        seen_paths = set()  # Track visited paths to prevent infinite loops

        # Build chain from working directory up to (and including) base_dir
        while current not in seen_paths:
            seen_paths.add(current)
            chain.append(current)

            # Stop at base_dir
            if current == self.base_dir:
                break

            # Stop if we can't go higher or hit filesystem root
            try:
                parent = current.parent
                if parent == current:  # We've hit filesystem root
                    break
                current = parent
            except (OSError, ValueError):
                break

        self._inheritance_cache[working_directory] = chain
        return chain

    def _is_child_directory(self, child: Path, parent: Path) -> bool:
        """Check if child is a subdirectory of parent.

        Args:
            child (Path): Potential child directory.
            parent (Path): Potential parent directory.

        Returns:
            bool: True if child is subdirectory of parent.
        """
        try:
            child.resolve().relative_to(parent.resolve())
            return child.resolve() != parent.resolve()
        except ValueError:
            return False

    def _is_instruction_relevant(self, instruction: Instruction, working_directory: Path) -> bool:
        """Check if instruction is relevant for the working directory.

        Args:
            instruction (Instruction): Instruction to check.
            working_directory (Path): Directory where agent is working.

        Returns:
            bool: True if instruction is relevant.
        """
        if not instruction.apply_to:
            return True  # Global instructions are always relevant

        pattern = instruction.apply_to.strip()
        if not pattern:
            return True

        # Resolve working directory to handle path inconsistencies
        try:
            resolved_working_dir = self._resolved_dir(working_directory)
        except (OSError, ValueError):
            resolved_working_dir = working_directory.absolute()

        # Check if working directory has files matching the pattern
        analysis = self._directory_cache.get(resolved_working_dir)
        if not analysis:
            return False

        # If pattern already analyzed, use cached result
        if pattern in analysis.pattern_matches:
            return analysis.pattern_matches[pattern] > 0

        # Otherwise, analyze this specific directory for the pattern
        # Only check direct files in this directory (not subdirectories for simplicity)
        matching_files = 0

        for file_path in self._files_by_directory.get(resolved_working_dir, ()):
            if self._file_matches_pattern(file_path, pattern):
                matching_files += 1

        # Cache the result
        analysis.pattern_matches[pattern] = matching_files

        return matching_files > 0

    # Debug print methods removed - replaced by structured data collection
    # for professional output formatting via CompilationResults
