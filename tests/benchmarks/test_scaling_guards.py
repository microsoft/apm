"""Scaling-guard tests -- verify algorithmic complexity class.

These tests run in the NORMAL test suite (no ``@pytest.mark.benchmark``).
They compare execution time at two input sizes and assert the ratio stays
below a threshold, catching O(n^2) regressions without full benchmarking.
Guards whose timings are too small to survive shared-runner noise count
the work done instead of timing it (#4753, #4857, manifest union).

Threshold rationale
-------------------
For 10x input growth an O(n) algorithm should give ~10x wall-clock growth.
An O(n^2) algorithm would give ~100x.  Each guard's threshold is set to
~30% above the measured baseline ratio so that noisy CI runners do not
flake while quadratic regressions are still caught.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile  # noqa: F401
import threading
import time
import types
from dataclasses import dataclass, field  # noqa: F401
from pathlib import Path
from typing import ClassVar, Dict, List, Optional  # noqa: F401, UP035
from unittest.mock import patch

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.dependency.replacement import (
    ReplacementIndex,
    ReplacementRule,
    parse_replace_block,
)
from tests.benchmarks import ci_bench, journeys

pytestmark = pytest.mark.component

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _median_time(fn, *, repeats=5):
    """Return the median wall-clock time of *fn* over *repeats* runs."""
    times: list[float] = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        fn()
        t1 = time.perf_counter()
        times.append(t1 - t0)
    return statistics.median(times)


class _SeededQuadraticReplacementIndex(ReplacementIndex):
    """The owner's lookup, then the hit re-found by a scan of every rule."""

    def lookup(self, dep: DependencyReference) -> ReplacementRule | None:
        hit = super().lookup(dep)
        for rule in self._rules:
            if rule is hit:
                return rule
        return hit


def _replacement_inputs(n: int) -> tuple[list[ReplacementRule], list[DependencyReference]]:
    """*n* rules and *2n* edges: half the edges hit a rule, half miss."""
    rules = parse_replace_block(
        [
            {
                "for": {"git": f"https://github.com/scaling/package-{i}"},
                "with": {"git": f"https://github.com/forks/package-{i}", "ref": "main"},
            }
            for i in range(n)
        ]
    )
    edges = [
        DependencyReference.parse(f"https://github.com/scaling/package-{i}") for i in range(2 * n)
    ]
    return rules, edges


def _replacement_operation_counts(index_cls) -> dict[int, int]:
    """Count the Python lines building *index_cls* and matching every edge runs.

    Every frame is traced, so a rule scan per edge shows up whether it lives
    in the index or a helper. The count does not depend on the runner's
    speed, unlike the wall-clock ratio this replaced (#6391).
    """
    counts = {}
    for n in (50, 500):
        rules, edges = _replacement_inputs(n)

        def _match(rules=rules, edges=edges) -> int:
            index = index_cls(rules)
            return sum(index.lookup(dep) is not None for dep in edges)

        # The first call also runs one-time imports and caches; keep them out of the count.
        assert _match() == n
        lines = [0]
        previous = sys.gettrace()
        sys.settrace(_counting_lines("", lines))
        try:
            matched = _match()
        finally:
            sys.settrace(previous)
        assert matched == n
        counts[n] = lines[0]
    assert counts[50] > 0
    return counts


def _growth(counts: dict[int, int]) -> float:
    """Work at the largest size over work at the smallest."""
    return counts[max(counts)] / counts[min(counts)]


class TestReplacementIndexScaling:
    """ReplacementIndex must stay O(R+E), counted rather than timed (#6391).

    Limit: 25x growth for 10x rules and edges, the geometric midpoint of the
    owner's 9.98x (a per-edge dict lookup) and the seeded rule scan's 65.5x:
    sqrt(9.98 * 65.5) ~= 25.6. The owner must also stay at or below half the
    limit, so headroom drift fails with its own message instead of a flake.
    """

    LIMIT = 25.0

    def test_operation_count_grows_linearly(self) -> None:
        counts = _replacement_operation_counts(ReplacementIndex)
        growth = _growth(counts)
        assert growth < self.LIMIT, (
            f"Replacement matching ran {counts[500]} lines for 500 rules and "
            f"{counts[50]} for 50 ({growth:.2f}x), an O(R*E) regression"
        )
        assert growth <= self.LIMIT / 2, (
            f"Replacement matching grew {growth:.2f}x, above half the {self.LIMIT}x "
            f"limit; re-derive the limit from the new owner and seeded ratios"
        )
        # Negative control: the same lookup with a rule scan per edge fails the guard.
        seeded = _replacement_operation_counts(_SeededQuadraticReplacementIndex)
        assert _growth(seeded) > self.LIMIT, seeded


# ---------------------------------------------------------------------------
# 1. Phase 2 -- Children-index scaling (_build_children_index)
# ---------------------------------------------------------------------------


def _make_lockfile(n: int) -> LockFile:
    """Build a synthetic lockfile with *n* dependencies.

    Half the deps are resolved_by a parent URL, the other half are
    top-level (resolved_by=None) to mirror realistic lockfiles.
    """
    lockfile = LockFile()
    for i in range(n):
        parent = f"org/parent-{i % 10}" if i % 2 == 0 else None
        lockfile.add_dependency(LockedDependency(repo_url=f"org/repo-{i}", resolved_by=parent))
    return lockfile


class _CountingDependency:
    """Locked dependency view that counts every attribute read."""

    def __init__(self, dependency: LockedDependency, ops: list[int]):
        self._dependency = dependency
        self._ops = ops

    def __getattr__(self, name):
        self._ops[0] += 1
        return getattr(self._dependency, name)


class _CountingLockfile:
    """Lockfile view that counts the dependencies it hands out (#4753).

    Every dependency the index receives costs one operation, and every
    attribute it reads on a dependency costs one more. Any other lockfile
    access raises, so a new access path must be counted here, not missed.
    """

    def __init__(self, lockfile: LockFile):
        self.ops = [0]
        self._dependencies = [
            _CountingDependency(dependency, self.ops)
            for dependency in lockfile.get_package_dependencies()
        ]

    def get_package_dependencies(self) -> list[_CountingDependency]:
        self.ops[0] += len(self._dependencies)
        return list(self._dependencies)


def _index_by_repo_url(index) -> dict[str, list[str]]:
    return {parent: [dep.repo_url for dep in deps] for parent, deps in index.items()}


def _children_index_operation_counts(build) -> dict[int, int]:
    """Count the work *build* does at 50 and 500 deps, checking its output."""
    from apm_cli.install.orphans import _build_children_index

    counts = {}
    for n in (50, 500):
        lockfile = _make_lockfile(n)
        counting = _CountingLockfile(lockfile)
        index = build(counting)
        assert _index_by_repo_url(index) == _index_by_repo_url(_build_children_index(lockfile))
        counts[n] = counting.ops[0]
    assert counts[50] > 0
    return counts


def _grows_linearly(counts: dict[int, int]) -> bool:
    # Linear work grows at most as fast as the input (10x for 50 -> 500);
    # quadratic work grows with its square (~100x).
    small, large = min(counts), max(counts)
    return counts[large] * small <= counts[small] * large


def _seeded_quadratic_children_index(lockfile):
    """Same index as the owner, rebuilt by rescanning every dependency per edge."""
    children = {}
    for dep in lockfile.get_package_dependencies():
        for parent in dep.parent_keys:
            if parent is not None:
                children[parent] = [
                    other
                    for other in lockfile.get_package_dependencies()
                    if parent in other.parent_keys
                ]
    return children


class TestChildrenIndexScaling:
    """_build_children_index must stay O(n), counted rather than timed (#4753)."""

    def test_operation_count_grows_linearly(self):
        from apm_cli.install.orphans import _build_children_index

        counts = _children_index_operation_counts(_build_children_index)
        assert _grows_linearly(counts), (
            f"_build_children_index did {counts[500]} operations for 500 deps and "
            f"{counts[50]} for 50, an O(n^2) regression"
        )
        # Negative control: the same index built quadratically fails the guard.
        seeded = _children_index_operation_counts(_seeded_quadratic_children_index)
        assert not _grows_linearly(seeded), seeded


# ---------------------------------------------------------------------------
# 2. Phase 6 -- Discovery scanning scaling (find_primitive_files)
# ---------------------------------------------------------------------------


def _create_file_tree(root: str, n: int) -> None:
    """Populate *root* with *n* files spread across subdirectories.

    Roughly 30% are ``.instructions.md``, 30% are ``.agent.md``,
    and 40% are non-matching files to exercise the filter path.
    """
    for i in range(n):
        # Spread across subdirs to exercise os.walk depth
        subdir = os.path.join(root, f"dir-{i % 20}", f"sub-{i % 5}")
        os.makedirs(subdir, exist_ok=True)
        if i % 10 < 3:
            fname = f"file-{i}.instructions.md"
        elif i % 10 < 6:
            fname = f"file-{i}.agent.md"
        else:
            fname = f"file-{i}.txt"
        filepath = os.path.join(subdir, fname)
        with open(filepath, "w") as fh:
            fh.write(f"# file {i}\n")


class TestDiscoveryScaling:
    """find_primitive_files must stay O(n) in file count."""

    def test_scaling_ratio(self, tmp_path):
        from apm_cli.primitives.discovery import find_primitive_files

        patterns = ["**/*.instructions.md", "**/*.agent.md"]

        small_dir = str(tmp_path / "small")
        large_dir = str(tmp_path / "large")
        os.makedirs(small_dir)
        os.makedirs(large_dir)

        _create_file_tree(small_dir, 100)
        _create_file_tree(large_dir, 1000)

        t_small = _median_time(lambda: find_primitive_files(small_dir, patterns))
        t_large = _median_time(lambda: find_primitive_files(large_dir, patterns))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        # Threshold 20x: a true O(n^2) regression for 10x input would
        # produce ~100x. The slack above 10x absorbs measurement noise
        # plus the fact that small-tree timings (~5ms) are dominated by
        # per-call overhead (Path.resolve on the base dir, perf-stats
        # bookkeeping) that does NOT scale with file count; further
        # optimizing the per-file loop makes the small case faster
        # proportionally faster than the large case, inflating the
        # ratio without any algorithmic regression. See #1533 perf
        # work.
        assert ratio < 20, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"O(n^2) regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 3. Console singleton scaling (_get_console)
# ---------------------------------------------------------------------------


def _console_operation_counts(get_console) -> tuple[dict[int, int], dict[int, int]]:
    """Count Rich console constructions for 50 and 500 calls (#4857).

    Returns the construction count and the number of distinct consoles
    handed out per call count. Only the Rich ``Console`` collaborator is
    replaced, by a counting factory returning a cheap sentinel, so the real
    singleton and ``_ascii_console`` run but Rich construction time does not.
    """
    from apm_cli.utils import console

    counts: dict[int, int] = {}
    instances: dict[int, int] = {}
    for n in (50, 500):
        console._reset_console()
        ops = [0]

        def build(*_args, _ops=ops, **_kwargs):
            _ops[0] += 1
            return object()

        with patch.object(console, "Console", build):
            consoles = [get_console() for _ in range(n)]
        instances[n] = len({id(c) for c in consoles})
        console._reset_console()
        counts[n] = ops[0]
    assert counts[50] > 0
    return counts, instances


def _seeded_quadratic_get_console():
    """Same singleton, rebuilt once per prior call."""
    from apm_cli.utils import console

    _seeded_quadratic_get_console.calls += 1
    for _ in range(_seeded_quadratic_get_console.calls):
        built = console._ascii_console(console.Console)
    return built


class TestConsoleSingletonScaling:
    """_get_console() must build once and stay O(1) per call, counted not timed (#4857)."""

    def test_operation_count_grows_linearly(self):
        from apm_cli.utils.console import _get_console

        counts, instances = _console_operation_counts(_get_console)
        assert instances == {50: 1, 500: 1}, (
            f"_get_console handed out {instances} distinct consoles, a caching regression"
        )
        assert _grows_linearly(counts), (
            f"_get_console built {counts[500]} consoles for 500 calls and "
            f"{counts[50]} for 50, a super-linear regression"
        )
        # Negative control: the same singleton rebuilt quadratically fails the guard.
        _seeded_quadratic_get_console.calls = 0
        seeded, _ = _console_operation_counts(_seeded_quadratic_get_console)
        assert not _grows_linearly(seeded), seeded


# ---------------------------------------------------------------------------
# 4. compute_package_hash scaling
# ---------------------------------------------------------------------------


def _populate_hash_dir(base: Path, file_count: int) -> None:
    """Create *file_count* files (~1 KB each) under *base*."""
    base.mkdir(parents=True, exist_ok=True)
    for i in range(file_count):
        subdir = base / f"sub-{i // 20}"
        subdir.mkdir(parents=True, exist_ok=True)
        (subdir / f"file-{i}.dat").write_bytes(os.urandom(1024))


def _counting_lines(source_root: str, lines: list[int]):
    """A tracer counting the lines run in files under *source_root* ("" for all)."""

    def _local(frame, event, _arg):
        if event == "line":
            lines[0] += 1
        return _local

    def _global(frame, _event, _arg):
        return _local if frame.f_code.co_filename.startswith(source_root) else None

    return _global


def _package_hash_operation_counts(hash_tree, tmp_path: Path) -> dict[int, int]:
    """Count the Python lines *hash_tree* runs over 50 and 500 files.

    Every frame is traced, the standard library's included, so pathlib's
    path comparisons count too: a list scan per file shows up as well as a
    nested loop. The count does not depend on the runner's speed or disk,
    unlike the wall-clock ratio this replaced (#5983).
    """
    from apm_cli.utils.content_hash import compute_package_hash

    trees = {}
    for n in (50, 500):
        trees[n] = tmp_path / f"files-{n}"
        _populate_hash_dir(trees[n], n)

    def _count(n: int) -> int:
        lines = [0]
        previous = sys.gettrace()
        sys.settrace(_counting_lines("", lines))
        try:
            digest = hash_tree(trees[n])
        finally:
            sys.settrace(previous)
        assert digest == compute_package_hash(trees[n])
        return lines[0]

    # The first call also runs one-time imports and caches; keep them out of the count.
    hash_tree(trees[50])
    counts = {n: _count(n) for n in (50, 500)}
    assert counts[50] > 0
    return counts


def _seeded_quadratic_package_hash(package_path: Path) -> str:
    """The owner's hash after rechecking every file against the list of all files."""
    from apm_cli.utils.content_hash import compute_package_hash

    files = sorted(package_path.rglob("*.dat"))
    assert all(path in files for path in files)
    return compute_package_hash(package_path)


class TestComputePackageHashScaling:
    """compute_package_hash must stay O(n) in file count, counted rather than timed."""

    def test_operation_count_grows_linearly(self, tmp_path):
        from apm_cli.utils.content_hash import compute_package_hash

        counts = _package_hash_operation_counts(compute_package_hash, tmp_path / "owner")
        assert _grows_linearly(counts), (
            f"compute_package_hash ran {counts[500]} lines for 500 files and "
            f"{counts[50]} for 50, an O(n^2) regression"
        )
        # Negative control: the same hash with a list scan per file fails the guard.
        seeded = _package_hash_operation_counts(_seeded_quadratic_package_hash, tmp_path / "seeded")
        assert not _grows_linearly(seeded), seeded


# ---------------------------------------------------------------------------
# 5. is_semantically_equivalent scaling
# ---------------------------------------------------------------------------


def _make_equiv_lockfile_pair(n: int, files_per_dep: int = 10):
    """Build two identical LockFiles with *n* deps, each carrying *files_per_dep* files."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    def _build(count: int) -> "LockFile":
        lf = LockFile()
        for i in range(count):
            dep = LockedDependency(
                repo_url=f"https://github.com/org/pkg-{i}",
                depth=(i % 5) + 1,
                deployed_files=[
                    f".github/agents/agent-{i}-{j}.agent.md" for j in range(files_per_dep)
                ],
                deployed_file_hashes={
                    f".github/agents/agent-{i}-{j}.agent.md": f"sha256:{'ab' * 32}"
                    for j in range(files_per_dep)
                },
            )
            lf.add_dependency(dep)
        return lf

    return _build(n), _build(n)


class TestSemanticEquivalenceScaling:
    """is_semantically_equivalent must stay O(n) in dependency count."""

    def test_scaling_ratio(self):
        lf1_small, lf2_small = _make_equiv_lockfile_pair(50)
        lf1_large, lf2_large = _make_equiv_lockfile_pair(500)

        t_small = _median_time(lambda: lf1_small.is_semantically_equivalent(lf2_small))
        t_large = _median_time(lambda: lf1_large.is_semantically_equivalent(lf2_large))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 25, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"O(n^2) regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 6. Deployment manifest reconciliation scaling
# ---------------------------------------------------------------------------


_PATH_TESTS = [0]


class _CountedPath(str):
    """A deployed path that counts every equality test made on it.

    Set and dict lookups find these paths by identity, so a linear reconcile
    tests none; a list scan per path tests every element and is counted.
    """

    __slots__ = ()

    def __eq__(self, other: object) -> bool:
        _PATH_TESTS[0] += 1
        return str.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        _PATH_TESTS[0] += 1
        return str.__ne__(self, other)

    __hash__ = str.__hash__


def _reconcile_operation_counts(reconcile) -> dict[int, int]:
    """Count the work *reconcile* does at 50 and 500 paths, checking its output.

    Work is every line apm_cli executes plus every equality test on a path, so
    a Python loop and a C-level list scan both show up. The count does not
    depend on the runner's speed, unlike the wall-clock ratio this replaced,
    whose 6 ms small side let shared-runner noise cross the limit (run 48560061631).
    """
    import apm_cli

    source_root = str(Path(apm_cli.__file__).parent)

    def _count(n: int) -> int:
        current = [_CountedPath(f"custom/current-{i}.json") for i in range(n // 2)]
        prior = [*current, *(_CountedPath(f"custom/prior-{i}.json") for i in range(n // 2))]
        hashes = {path: f"sha256:{'ab' * 32}" for path in prior}
        lines = [0]
        _PATH_TESTS[0] = 0
        previous = sys.gettrace()
        with patch("apm_cli.integration.targets.KNOWN_TARGETS", {}):
            sys.settrace(_counting_lines(source_root, lines))
            try:
                files, _hashes = reconcile(
                    current, {path: hashes[path] for path in current}, prior, hashes
                )
            finally:
                sys.settrace(previous)
        assert sorted(files) == sorted(prior)
        return lines[0] + _PATH_TESTS[0]

    # The first call also runs one-time imports and caches; keep them out of the count.
    _count(50)
    counts = {n: _count(n) for n in (50, 500)}
    assert counts[50] > 0
    return counts


def _reconcile(current, current_hashes, prior, prior_hashes):
    from apm_cli.install.manifest_reconcile import union_preserving

    return union_preserving(current, current_hashes, prior, prior_hashes, targets=[])


def _seeded_quadratic_reconcile(current, current_hashes, prior, prior_hashes):
    """The owner's union, then the preserved paths rechecked by a list scan each."""
    files, hashes = _reconcile(current, current_hashes, prior, prior_hashes)
    return [path for path in files if path in prior], hashes


class TestDeploymentManifestReconcileScaling:
    """Manifest union must stay linear in deployed paths, counted rather than timed."""

    def test_operation_count_grows_linearly(self):
        counts = _reconcile_operation_counts(_reconcile)
        assert _grows_linearly(counts), (
            f"union_preserving did {counts[500]} operations for 500 paths and "
            f"{counts[50]} for 50, an O(n^2) regression"
        )
        # Negative control: the same union with a list scan per path fails the guard.
        seeded = _reconcile_operation_counts(_seeded_quadratic_reconcile)
        assert not _grows_linearly(seeded), seeded


# ---------------------------------------------------------------------------
# 7. should_exclude scaling with ** patterns
# ---------------------------------------------------------------------------


def _make_test_tree(base: Path, depth: int) -> Path:
    """Create a file at the given depth under *base* and return its path.

    E.g. depth=5 -> base/a/b/c/d/test.py
    """
    parts = [chr(ord("a") + (i % 26)) for i in range(depth - 1)]
    parts.append("test.py")
    file_path = base
    for p in parts:
        file_path = file_path / p
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text("# test\n")
    return file_path


def _should_exclude_operation_counts(exclude_fn, tmp_path: Path) -> dict[int, int]:
    """Count the Python lines *exclude_fn* runs at path depth 5 and 50.

    Every frame is traced, pathlib and fnmatch included, so the count does
    not depend on the runner's speed or disk, unlike the wall-clock ratio
    this replaced, whose microsecond timings let noise cross the limit (#6391).
    """
    from apm_cli.utils.exclude import validate_exclude_patterns

    pattern = validate_exclude_patterns(["**/a/**/b/*.py"])
    counts = {}
    for depth in (5, 50):
        base = tmp_path / f"depth-{depth}"
        file_path = _make_test_tree(base, depth)
        # The first call also fills fnmatch's pattern cache; keep it out of the count.
        assert exclude_fn(file_path, base, pattern) is False
        lines = [0]
        previous = sys.gettrace()
        sys.settrace(_counting_lines("", lines))
        try:
            excluded = exclude_fn(file_path, base, pattern)
        finally:
            sys.settrace(previous)
        assert excluded is False
        counts[depth] = lines[0]
    assert counts[5] > 0
    return counts


def _seeded_quadratic_should_exclude(file_path: Path, base_dir: Path, patterns: list[str]) -> bool:
    """The owner's answer after rematching every prefix of the path."""
    from apm_cli.utils.exclude import matches_glob, should_exclude

    parts = file_path.relative_to(base_dir).parts
    for end in range(1, len(parts)):
        for pattern in patterns:
            matches_glob("/".join(parts[:end]), pattern)
    return should_exclude(file_path, base_dir, patterns)


class TestShouldExcludeScaling:
    """should_exclude() with ** patterns must stay linear in path depth, counted not timed.

    Both test paths are designed to NOT match the pattern, exercising the full
    backtracking path before rejection -- the worst case for recursive matchers.
    Limit: 12x growth for 10x depth, the geometric midpoint of the owner's
    5.3x (path resolution adds a fixed cost) and the seeded prefix rematch's
    25.8x: sqrt(5.3 * 25.8) ~= 11.7. The owner must also stay at or below half
    the limit, so headroom drift fails with its own message instead of a flake.
    """

    LIMIT = 12.0

    def test_operation_count_grows_linearly(self, tmp_path):
        from apm_cli.utils.exclude import should_exclude

        counts = _should_exclude_operation_counts(should_exclude, tmp_path / "owner")
        growth = _growth(counts)
        assert growth < self.LIMIT, (
            f"should_exclude ran {counts[50]} lines at depth 50 and "
            f"{counts[5]} at depth 5 ({growth:.2f}x), a super-linear regression"
        )
        assert growth <= self.LIMIT / 2, (
            f"should_exclude grew {growth:.2f}x, above half the {self.LIMIT}x "
            f"limit; re-derive the limit from the new owner and seeded ratios"
        )
        # Negative control: the same answer after rematching every prefix fails the guard.
        seeded = _should_exclude_operation_counts(
            _seeded_quadratic_should_exclude, tmp_path / "seeded"
        )
        assert _growth(seeded) > self.LIMIT, seeded


# ---------------------------------------------------------------------------
# 7. Sparse-cone variant key scaling (_variant_key)
# ---------------------------------------------------------------------------


def _make_sparse_paths(n: int) -> list[str]:
    """Build a list of *n* distinct top-level sparse-cone paths."""
    return [f"plugins/pkg-{i}/skills/skill-{i}" for i in range(n)]


class TestVariantKeyScaling:
    """_variant_key must stay O(n log n) in path count.

    The function sorts, deduplicates, JSON-serialises and SHA-256-hashes
    the sparse path list. For 10x input growth (200->2000) an O(n log n)
    algorithm gives a theoretical ratio of ~14.3x; an O(n^2) algorithm
    would give ~100x. We use ``ratio < 25`` as the guard -- tight enough
    to catch quadratic regressions while leaving ~74% margin above the
    theoretical baseline.

    Uses repeated calls per sample to push total runtime above the
    measurement floor and reduce timer noise on fast CI runners.
    """

    def test_scaling_ratio(self) -> None:
        from apm_cli.cache.git_cache import _variant_key

        small_paths = _make_sparse_paths(200)
        large_paths = _make_sparse_paths(2000)
        repeats = 500

        def call_n(paths: list[str]) -> None:
            for _ in range(repeats):
                _variant_key(paths)

        t_small = _median_time(lambda: call_n(small_paths))
        t_large = _median_time(lambda: call_n(large_paths))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 25, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"O(n^2) regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )

    def test_canonicalization(self) -> None:
        """Variant key is order-insensitive, duplicate-insensitive, and deterministic."""
        from apm_cli.cache.git_cache import _variant_key

        # Order-insensitive
        assert _variant_key(["b", "a"]) == _variant_key(["a", "b"])
        # Duplicate-insensitive
        assert _variant_key(["a", "a"]) == _variant_key(["a"])
        # Distinct sets produce distinct keys
        assert _variant_key(["a"]) != _variant_key(["b"])
        # None / empty -> "full"
        assert _variant_key(None) == "full"
        assert _variant_key([]) == "full"


# ---------------------------------------------------------------------------
# 8. Sparse-cone checkout variant lookup scaling
# ---------------------------------------------------------------------------


class TestVariantLookupScaling:
    """Checkout variant resolution must be O(1) per lookup.

    The cache layout places variants at ``<shard>/<sha>/<variant>/``.
    This guard creates many sibling variant directories for the same
    SHA and verifies that checking whether one specific variant exists
    does not degrade with the number of siblings. The ``is_dir()``
    call is an inode lookup -- O(1) on all supported filesystems.
    Measured baseline is ~1x; we use ``ratio < 2`` to leave ~30% margin
    for noisy CI runners while catching any accidental directory scan.
    """

    def test_scaling_ratio(self, tmp_path: Path) -> None:
        from apm_cli.cache.git_cache import _variant_key

        sha_dir_small = tmp_path / "small" / "abc123"
        sha_dir_large = tmp_path / "large" / "abc123"
        sha_dir_small.mkdir(parents=True)
        sha_dir_large.mkdir(parents=True)

        target_variant = _variant_key(["target/path"])

        # Small: 50 sibling variants
        for i in range(50):
            v = _variant_key([f"path-{i}"])
            (sha_dir_small / v).mkdir()
        (sha_dir_small / target_variant).mkdir(exist_ok=True)

        # Large: 500 sibling variants
        for i in range(500):
            v = _variant_key([f"path-{i}"])
            (sha_dir_large / v).mkdir()
        (sha_dir_large / target_variant).mkdir(exist_ok=True)

        repeats = 2000

        def check_exists(sha_dir: Path) -> None:
            target = sha_dir / target_variant
            for _ in range(repeats):
                target.is_dir()

        t_small = _median_time(lambda: check_exists(sha_dir_small))
        t_large = _median_time(lambda: check_exists(sha_dir_large))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 2, (
            f"Scaling ratio {ratio:.1f}x for 10x sibling variants suggests "
            f"linear scan regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 9. Hook sidecar re-injection scaling (_reinject_apm_source_from_sidecar)
# ---------------------------------------------------------------------------


def _make_hook_and_sidecar(n: int) -> tuple[dict, dict]:
    """Build hooks + sidecar dicts with *n* entries per event."""
    entries = [{"command": f"echo {i}", "pattern": f"*.{i}"} for i in range(n)]
    sidecar_entries = [
        {"command": f"echo {i}", "pattern": f"*.{i}", "_apm_source": f"pkg-{i}"} for i in range(n)
    ]
    return {"onFileCreate": list(entries)}, {"onFileCreate": list(sidecar_entries)}


class TestSidecarReinjectionScaling:
    """_reinject_apm_source_from_sidecar must stay O(n).

    The function matches disk entries against sidecar entries to restore
    ownership markers. Uses dict-based lookup for O(n) matching.
    """

    def test_scaling_ratio(self) -> None:
        import copy

        from apm_cli.integration.hook_integrator import (
            _reinject_apm_source_from_sidecar,
        )

        hooks_s, sidecar_s = _make_hook_and_sidecar(50)
        hooks_l, sidecar_l = _make_hook_and_sidecar(500)
        repeats = 200

        def run(hooks, sidecar):
            for _ in range(repeats):
                h = copy.deepcopy(hooks)
                _reinject_apm_source_from_sidecar(h, sidecar)

        t_small = _median_time(lambda: run(hooks_s, sidecar_s))
        t_large = _median_time(lambda: run(hooks_l, sidecar_l))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 15, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"super-linear regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 10. Hook dedup scaling (inline dedup from _integrate_merged_hooks)
# ---------------------------------------------------------------------------


def _dedup_hook_entries(entries: list[dict]) -> list[dict]:
    """Reproduce the dedup logic from _integrate_merged_hooks.

    Uses set-based lookup for O(n) deduplication.
    """
    import json

    seen_keys: set[str] = set()
    deduped: list = []
    for entry in entries:
        if not isinstance(entry, dict):
            deduped.append(entry)
            continue
        cmp = {k: v for k, v in sorted(entry.items()) if k != "_apm_source"}
        source = entry.get("_apm_source")
        dedup_key = json.dumps({"s": source, "c": cmp}, sort_keys=True)
        if dedup_key not in seen_keys:
            seen_keys.add(dedup_key)
            deduped.append(entry)
    return deduped


class TestHookDedupScaling:
    """Hook entry deduplication must stay O(n).

    Previously used a list scan (O(n^2)); now uses set-based lookup.
    This guard catches regressions back to quadratic.
    """

    def test_scaling_ratio(self) -> None:
        small_entries = [
            {"command": f"echo {i}", "pattern": f"*.{i}", "_apm_source": f"pkg-{i}"}
            for i in range(50)
        ]
        large_entries = [
            {"command": f"echo {i}", "pattern": f"*.{i}", "_apm_source": f"pkg-{i}"}
            for i in range(500)
        ]
        repeats = 200

        def run(entries):
            for _ in range(repeats):
                _dedup_hook_entries(entries)

        t_small = _median_time(lambda: run(small_entries))
        t_large = _median_time(lambda: run(large_entries))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 15, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"quadratic regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 11. Dependency tree flattening scaling (flatten_dependencies)
# ---------------------------------------------------------------------------


def _make_dependency_tree(n: int, depths: int = 3):
    """Build a synthetic DependencyTree with *n* nodes across *depths* levels."""
    from apm_cli.deps.dependency_graph import DependencyNode, DependencyTree
    from apm_cli.models.apm_package import APMPackage, DependencyReference

    root = APMPackage(name="root", version="1.0.0")
    tree = DependencyTree(root_package=root)
    per_level = max(1, n // depths)

    for d in range(1, depths + 1):
        for i in range(per_level):
            idx = (d - 1) * per_level + i
            dep_ref = DependencyReference(repo_url=f"org/pkg-{idx}")
            pkg = APMPackage(name=f"pkg-{idx}", version="1.0.0")
            node = DependencyNode(package=pkg, dependency_ref=dep_ref, depth=d)
            tree.add_node(node)

    return tree


class TestFlattenDependenciesScaling:
    """flatten_dependencies must stay O(n log n).

    BFS traversal with sort per depth level. This guard catches
    accidental quadratic regressions in the core install path.
    Uses same depth for both sizes to isolate node-count scaling.
    """

    def test_scaling_ratio(self) -> None:
        from apm_cli.deps.apm_resolver import APMDependencyResolver

        resolver = APMDependencyResolver.__new__(APMDependencyResolver)

        small_tree = _make_dependency_tree(50, depths=3)
        large_tree = _make_dependency_tree(500, depths=3)
        repeats = 200

        def run(tree):
            for _ in range(repeats):
                resolver.flatten_dependencies(tree)

        t_small = _median_time(lambda: run(small_tree))
        t_large = _median_time(lambda: run(large_tree))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 21, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"O(n^2) regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 12. JSON key diff scaling (json_key_diff)
# ---------------------------------------------------------------------------


def _make_flat_diff_dict(n: int, prefix: str = "") -> dict:
    """Build a flat dict with *n* keys for diff benchmarking."""
    return {f"{prefix}key-{i}": f"value-{i}" for i in range(n)}


class TestJsonKeyDiffScaling:
    """json_key_diff must stay O(n log n) in total key count.

    Recursive tree walk that emits per-leaf differences. The
    sorted(set(old.keys()) | set(new.keys())) at each level adds
    an n log n factor. This guard catches quadratic regressions.
    """

    def test_scaling_ratio(self) -> None:
        from apm_cli.marketplace.drift_check import json_key_diff

        small_a = _make_flat_diff_dict(100)
        small_b = _make_flat_diff_dict(100, "alt-")
        large_a = _make_flat_diff_dict(1000)
        large_b = _make_flat_diff_dict(1000, "alt-")
        repeats = 200

        def run(a, b):
            for _ in range(repeats):
                json_key_diff(a, b)

        t_small = _median_time(lambda: run(small_a, small_b))
        t_large = _median_time(lambda: run(large_a, large_b))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 22, (
            f"Scaling ratio {ratio:.1f}x for 10x key count suggests "
            f"quadratic regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 13. Render instructions block scaling (render_instructions_block)
# ---------------------------------------------------------------------------


class TestRenderInstructionsScaling:
    """render_instructions_block must stay O(n log n).

    Groups by pattern + sorts within each group. Central to
    AGENTS.md / CLAUDE.md compilation.
    """

    def test_scaling_ratio(self, tmp_path: Path) -> None:
        from apm_cli.compilation.template_builder import render_instructions_block
        from apm_cli.primitives.models import Instruction

        def make_instructions(n: int) -> list[Instruction]:
            instrs = []
            for i in range(n):
                pattern = "src/**/*.py" if i % 3 == 0 else ("tests/**/*.py" if i % 3 == 1 else "")
                instrs.append(
                    Instruction(
                        name=f"instr-{i}",
                        file_path=tmp_path / f"pkg-{i % 20}" / f"instr-{i}.instructions.md",
                        description=f"Instruction {i}",
                        apply_to=pattern,
                        content=f"# Instruction {i}\nDo thing {i}.\n",
                    )
                )
            return instrs

        small = make_instructions(50)
        large = make_instructions(500)

        def emit(inst):
            return [f"<!-- {inst.name} -->", inst.content, ""]

        repeats = 200

        def run(instrs):
            for _ in range(repeats):
                render_instructions_block(instrs, base_dir=tmp_path, emit_instruction=emit)

        t_small = _median_time(lambda: run(small))
        t_large = _median_time(lambda: run(large))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 21, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"O(n^2) regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 14. LockFile.get_installed_paths scaling
# ---------------------------------------------------------------------------


class TestGetInstalledPathsScaling:
    """LockFile.get_installed_paths must stay O(n log n).

    Iterates all deps (via sorted get_all_dependencies), computes
    install paths, deduplicates via set. Called from multiple code paths.
    """

    def test_scaling_ratio(self, tmp_path: Path) -> None:
        from apm_cli.deps.lockfile import LockedDependency, LockFile

        def make_lockfile(n: int) -> LockFile:
            lf = LockFile()
            for i in range(n):
                lf.add_dependency(
                    LockedDependency(
                        repo_url=f"https://github.com/org/pkg-{i}",
                        depth=(i % 5) + 1,
                    )
                )
            return lf

        small_lf = make_lockfile(50)
        large_lf = make_lockfile(500)
        modules_dir = tmp_path / "apm_modules"
        modules_dir.mkdir()
        repeats = 20

        def run(lf):
            for _ in range(repeats):
                lf.get_installed_paths(modules_dir)

        t_small = _median_time(lambda: run(small_lf))
        t_large = _median_time(lambda: run(large_lf))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        ratio = t_large / t_small
        assert ratio < 21, (
            f"Scaling ratio {ratio:.1f}x for 10x input suggests "
            f"O(n^2) regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# 15. Hook data rewriting scaling (_rewrite_hooks_data)
# ---------------------------------------------------------------------------


class TestRewriteHooksDataScaling:
    """_rewrite_hooks_data must stay O(E * M) -- linear in total matchers.

    Deep-copies + rewrites command paths for each event/matcher/key.
    This guard catches regressions from the deep copy or nested loop.
    """

    def test_scaling_ratio(self, tmp_path: Path) -> None:
        from apm_cli.integration.hook_integrator import HookIntegrator

        integrator = HookIntegrator()

        def make_hooks_data(events: int, matchers: int) -> dict:
            data: dict = {"hooks": {}}
            for e in range(events):
                data["hooks"][f"onEvent{e}"] = [
                    {"command": f"echo {m}", "pattern": f"*.{m}"} for m in range(matchers)
                ]
            return data

        pkg_path = tmp_path / "pkg"
        pkg_path.mkdir()

        small_data = make_hooks_data(10, 5)
        large_data = make_hooks_data(50, 20)
        repeats = 100

        def run(data):
            for _ in range(repeats):
                integrator._rewrite_hooks_data(data, pkg_path, "test-pkg", "copilot")

        t_small = _median_time(lambda: run(small_data))
        t_large = _median_time(lambda: run(large_data))

        if t_small < 1e-7:
            pytest.skip("below measurement threshold -- too fast to measure reliably")

        # 10*5=50 -> 50*20=1000: 20x growth in total matchers
        ratio = t_large / t_small
        assert ratio < 30, (
            f"Scaling ratio {ratio:.1f}x for 20x total matchers suggests "
            f"super-linear regression (t_small={t_small:.6f}s, "
            f"t_large={t_large:.6f}s)"
        )


# ---------------------------------------------------------------------------
# CI bench tooling (tests/benchmarks/ci_bench.py, journeys.py): the Perf bench
# workflow never runs pytest, so its report and runner contracts live here.
# ---------------------------------------------------------------------------


def _write_bench_record(
    root: Path,
    shard: int,
    side: str,
    pair: int,
    cpu: float,
    error: str = "",
    wall: float | None = None,
    traffic: dict | None = None,
    nested: str = "",
) -> None:
    directory = root / f"perf-bench-shard-{shard}" / nested / f"{side}-{pair:02d}"
    directory.mkdir(parents=True)
    record = {
        "fixture": "tree-10",
        "journey": "install-noop",
        "rtt_ms": 30.0,
        "cpu_p50_s": cpu,
        "p50_s": wall,
        "traffic": traffic or {"requests": 4 if side == "base" else 0},
        "spawns": {"git": 8} if side == "base" else {},
        "modules": 900,
        "error": error,
    }
    (directory / "journeys-abc.json").write_text(json.dumps({"results": [record]}))


def _bench_report(root: Path, shards: int, pairs: int, result: Path | None = None) -> int:
    args = argparse.Namespace(
        root=str(root),
        json=str(result) if result else None,
        base="a",
        new="b",
        shards=str(shards),
        pairs=str(pairs),
    )
    return ci_bench.report(args)


def test_bench_paired_ratio_cancels_a_slower_runner(tmp_path: Path, capsys) -> None:
    # Runner 2 is twice as slow on both sides; new is exactly half of base everywhere.
    for shard, scale in ((1, 1.0), (2, 2.0)):
        for pair in range(2):
            _write_bench_record(tmp_path, shard, "base", pair, 3.0 * scale)
            _write_bench_record(tmp_path, shard, "new", pair, 1.5 * scale)
    result = tmp_path / "result.json"

    assert _bench_report(tmp_path, shards=2, pairs=2, result=result) == 0
    (row,) = json.loads(result.read_text(encoding="utf-8"))["rows"]
    assert "| 0.500 (n=4, no CI) | - | - | 4->0 | - | - | 8->0 | 4/4 | 0/0 |" in (
        capsys.readouterr().out
    )
    assert row["paired_new_over_base"] == 0.5


def test_bench_pairs_stay_within_their_shard_under_a_nested_artifact_root(
    tmp_path: Path, capsys
) -> None:
    # Artifacts that also carry profiles keep a ``runs/`` level under each shard.
    for shard, scale in ((1, 1.0), (2, 2.0)):
        _write_bench_record(tmp_path, shard, "base", 0, 3.0 * scale, nested="runs")
        _write_bench_record(tmp_path, shard, "new", 0, 1.5 * scale, nested="runs")
    result = tmp_path / "result.json"

    assert _bench_report(tmp_path, shards=2, pairs=1, result=result) == 0
    (row,) = json.loads(result.read_text(encoding="utf-8"))["rows"]
    assert row["paired_new_over_base"] == 0.5


def test_bench_pairs_a_single_runs_directory(tmp_path: Path, capsys) -> None:
    # Reporting one shard's runs/ directly: base-00 and new-00 are one pair.
    _write_bench_record(tmp_path, 1, "base", 0, 3.0, nested="runs")
    _write_bench_record(tmp_path, 1, "new", 0, 1.5, nested="runs")

    assert _bench_report(tmp_path / "perf-bench-shard-1" / "runs", shards=1, pairs=1) == 0
    assert "| 2.00x | +50.0% | 0.500 (n=1, no CI) |" in capsys.readouterr().out


def test_bench_report_pairs_modeled_rtt_wall_and_round_trips(tmp_path: Path, capsys) -> None:
    # A network-bound journey: new halves the round trips and the modeled-RTT wall.
    for pair in range(2):
        base = {"requests": 10, "round_trips": 20, "connects": 10}
        new = {"requests": 10, "round_trips": 10, "connects": 1}
        _write_bench_record(tmp_path, 1, "base", pair, 3.0, wall=2.0, traffic=base)
        _write_bench_record(tmp_path, 1, "new", pair, 3.0, wall=1.0, traffic=new)
    result = tmp_path / "result.json"

    assert _bench_report(tmp_path, shards=1, pairs=2, result=result) == 0
    (row,) = json.loads(result.read_text(encoding="utf-8"))["rows"]
    out = capsys.readouterr().out
    assert "| 1.000 (n=2, no CI) | 2.000->1.000 | 0.500 (n=2, no CI) | 10->10 |" in out
    assert row["paired_wall_new_over_base"] == 0.5
    assert row["paired_wall_band"] is None
    assert row["paired_wall_n"] == 2


def test_bench_report_fails_on_a_failed_sample(tmp_path: Path, capsys) -> None:
    _write_bench_record(tmp_path, 1, "base", 0, 3.0)
    _write_bench_record(tmp_path, 1, "new", 0, 1.0, error="install failed")

    assert _bench_report(tmp_path, shards=1, pairs=1) == 1
    assert "| - | - | - | 4->0 | - | - | 8->0 | 1/0 | 0/1 |" in capsys.readouterr().out


def test_bench_report_fails_when_a_shard_is_missing(tmp_path: Path, capsys) -> None:
    # Two runners x one pair were requested; only runner 1 uploaded.
    _write_bench_record(tmp_path, 1, "base", 0, 3.0)
    _write_bench_record(tmp_path, 1, "new", 0, 1.5)

    assert _bench_report(tmp_path, shards=2, pairs=1) == 1
    assert "| 1/1 | 0/0 |" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX wait4 path")
def test_bench_timed_run_kills_a_hung_command(tmp_path: Path) -> None:
    marker = tmp_path / "still-running"
    script = f"import time, pathlib; time.sleep(30); pathlib.Path({str(marker)!r}).touch()"
    proc = subprocess.Popen([sys.executable, "-c", script])

    with pytest.raises(subprocess.TimeoutExpired):
        journeys._wait4_with_deadline(proc, 0.2)
    assert proc.poll() is not None
    assert not marker.exists()


class _FakeChildWorld:
    """Fake children on a virtual clock that only the fake waits and sleeps advance.

    Each child exits *duration_ns* after its spawn. ``kqueue`` (macOS) or ``waitid``
    (Linux) is the non-reaping exit wait; ``calls`` logs every kill and reap.
    """

    class _Usage:
        ru_utime = 0.0
        ru_stime = 0.0

    def __init__(self, monkeypatch, wait: str, duration_ns: int) -> None:
        self.clock = 0
        self.duration_ns = duration_ns
        self.children: list = []
        self.calls: list[tuple[str, int]] = []
        self.os = types.SimpleNamespace(
            wait4=self.wait4,
            kill=self.kill,
            waitstatus_to_exitcode=lambda status: status,
            P_PID=1,
            WEXITED=4,
            WNOWAIT=0x1000000,
            WNOHANG=1,
        )
        self.select = types.SimpleNamespace()
        if wait == "waitid":
            self.os.waitid = lambda _idtype, _pid, _options: self.block_until_exit()
        else:
            self.select = types.SimpleNamespace(
                kqueue=lambda: self,
                kevent=lambda *_args, **_kwargs: None,
                KQ_FILTER_PROC=-5,
                KQ_EV_ADD=1,
                KQ_EV_ONESHOT=16,
                KQ_NOTE_EXIT=0x80000000,
            )
        fake_time = types.SimpleNamespace(
            perf_counter_ns=lambda: self.clock,
            monotonic=lambda: self.clock / 1e9,
            sleep=lambda seconds: self.advance(int(seconds * 1e9)),
        )
        fake_subprocess = types.SimpleNamespace(
            Popen=self.popen, TimeoutExpired=subprocess.TimeoutExpired
        )
        monkeypatch.setattr(journeys, "os", self.os)
        monkeypatch.setattr(journeys, "select", self.select, raising=False)
        # Windows has no SIGKILL: the fake world runs on every OS.
        monkeypatch.setattr(journeys, "signal", types.SimpleNamespace(SIGKILL=9))
        monkeypatch.setattr(journeys, "time", fake_time)
        monkeypatch.setattr(journeys, "subprocess", fake_subprocess)

    def advance(self, ns: int) -> None:
        self.clock += ns

    def popen(self, argv, **_kwargs):
        child = types.SimpleNamespace(
            pid=4242 + len(self.children),
            args=argv,
            returncode=None,
            exit_at=self.clock + self.duration_ns,
        )
        self.children.append(child)
        return child

    def block_until_exit(self) -> None:
        self.clock = max(self.clock, self.children[-1].exit_at)

    def kill(self, pid, _signal) -> None:
        self.calls.append(("kill", pid))
        child = self.children[-1]
        child.exit_at = min(child.exit_at, self.clock)

    # The kqueue: exit or timeout, whichever comes first on the virtual clock.
    def control(self, _changes, _max_events, timeout_s):
        deadline = self.clock + int(timeout_s * 1e9)
        if self.children[-1].exit_at <= deadline:
            self.block_until_exit()
            return [object()]
        self.clock = deadline
        return []

    def close(self) -> None:
        pass

    def wait4(self, pid, options):
        if options & self.os.WNOHANG and self.clock < self.children[-1].exit_at:
            return 0, 0, None
        self.block_until_exit()
        self.calls.append(("reap", pid))
        return pid, 0, self._Usage()


@pytest.mark.parametrize("wait", ["waitid", "kqueue"])
def test_bench_wall_resolves_a_37ms_child_within_5ms(monkeypatch, wait: str) -> None:
    # The old WNOHANG poll slept 5, 10, 20, 40 ms between checks and reported 75 ms.
    world = _FakeChildWorld(monkeypatch, wait, duration_ns=37_000_000)

    errors_ms = sorted(
        abs(journeys._run_measured(["fake"], 30.0, platform="linux")[2] / 1e6 - 37.0)
        for _ in range(20)
    )

    assert [child.returncode for child in world.children] == [0] * 20
    assert statistics.median(errors_ms) <= 1.0, errors_ms
    assert errors_ms[-1] <= 20.0, errors_ms


def test_bench_no_waitid_exit_at_the_deadline_is_not_killed_after_its_reap(monkeypatch) -> None:
    # macOS before Python 3.13 has no waitid. The deadline fires right after the reap
    # (the PID is free again); nothing may kill that PID or report a timeout.
    world = _FakeChildWorld(monkeypatch, "kqueue", duration_ns=1_000_000)
    deadline_callbacks: list = []

    class _Timer:
        def __init__(self, _interval, callback) -> None:
            deadline_callbacks.append(callback)

        def start(self) -> None:
            pass

        def cancel(self) -> None:
            pass

    def reap_then_deadline(pid, options):
        reaped = _FakeChildWorld.wait4(world, pid, options)
        for callback in deadline_callbacks:
            callback()
        return reaped

    world.os.wait4 = reap_then_deadline
    monkeypatch.setattr(
        journeys,
        "threading",
        types.SimpleNamespace(Timer=_Timer, Event=threading.Event, Lock=threading.Lock),
    )

    code, _cpu, _wall_ns = journeys._run_measured(["fake"], 30.0, platform="linux")

    assert world.children[0].returncode == code == 0
    assert world.calls == [("reap", 4242)]


def test_bench_kqueue_deadline_kills_the_child_before_reaping_it(monkeypatch) -> None:
    world = _FakeChildWorld(monkeypatch, "kqueue", duration_ns=60_000_000_000)

    with pytest.raises(subprocess.TimeoutExpired):
        journeys._run_measured(["fake"], 0.2, platform="linux")

    assert world.calls == [("kill", 4242), ("reap", 4242)]
    assert world.clock == 200_000_000


def test_bench_run_measured_reports_job_cpu_and_exit_code_on_windows(monkeypatch) -> None:
    # Job Object times are 100 ns units of user plus kernel time.
    assert journeys._job_cpu_seconds(12_500_000, 2_500_000) == 1.5

    class _Proc:
        returncode = 3

    proc = _Proc()
    calls: list[tuple] = []

    def fake_popen(argv, **kwargs):
        calls.append(("popen", argv, kwargs))
        return proc, 42

    def fake_wait(waited, job, timeout_s):
        calls.append(("wait", waited, job, timeout_s))
        return 1.25

    def no_wait4(*_args):
        raise AssertionError("wait4 must not run on Windows")

    monkeypatch.setattr(journeys, "_job_popen", fake_popen)
    monkeypatch.setattr(journeys, "_job_wait_with_deadline", fake_wait)
    monkeypatch.setattr(journeys, "_wait4_with_deadline", no_wait4)

    code, cpu, wall_ns = journeys._run_measured(["apm", "install"], 9.0, platform="win32", cwd="x")

    assert (code, cpu) == (proc.returncode, 1.25)
    assert wall_ns >= 0
    assert calls == [("popen", ["apm", "install"], {"cwd": "x"}), ("wait", proc, 42, 9.0)]


def test_bench_run_measured_counts_a_grandchild(tmp_path: Path) -> None:
    # wait4 on POSIX, the Job Object on Windows: the grandchild's CPU counts.
    burn = (
        "import time\nt = time.process_time()\n"
        "while time.process_time() - t < 0.3: pass\nprint('burned')"
    )
    parent = (
        f"import subprocess, sys; subprocess.run([sys.executable, '-c', {burn!r}]); sys.exit(5)"
    )
    log = tmp_path / "child.out"

    with log.open("w") as out:
        code, cpu, _wall_ns = journeys._run_measured(
            [sys.executable, "-c", parent], 30.0, stdout=out
        )

    assert log.read_text() == "burned\n"
    assert code == 5
    assert cpu >= 0.3


class _ComparedPath(str):
    """A deployed path that counts every equality check made against it."""

    compared: ClassVar[list[int]] = [0]
    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        _ComparedPath.compared[0] += 1
        return str.__eq__(self, other)


class TestLinkedLegacyRetentionScaling:
    """Keeping -g stale paths in a linked legacy skills root is O(N) (#6848).

    cost: one ``_legacy_folder`` key and one dict lookup per stale path, and one
    set built from the deployed list; no stale path is compared with every
    linked folder or every deployed path. Limit: 12x growth for 10x paths, linear
    with headroom for fixed overhead (observed 9.63x: {50: 365, 500: 3515};
    quadratic was 92x).
    """

    def test_retaining_paths_in_a_linked_root_grows_linearly(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from apm_cli.core.invocation_memo import invocation_scope
        from apm_cli.install.phases import cleanup
        from apm_cli.install.phases.cleanup import _keep_linked_user_legacy

        counts: dict[int, int] = {}
        for n in (50, 500):
            home = tmp_path / f"home-{n}"
            outside = tmp_path / f"dotfiles-{n}"
            outside.mkdir()
            (home / ".config" / "opencode").mkdir(parents=True)
            # The whole legacy skills root is a link: every skill folder in it is linked.
            (home / ".config" / "opencode" / "skills").symlink_to(outside)
            stale = {f".config/opencode/skills/s{i}/SKILL.md" for i in range(n)}
            for path in stale:
                (outside / path.split("/")[3]).mkdir()
            prev = SimpleNamespace(deployed_file_hashes=dict.fromkeys(stale, "sha256:aa"))

            def keep(deployed: list[str], stale=stale, prev=prev, home=home) -> set[str]:
                ctx = SimpleNamespace(project_root=home, package_cleanup_retained={})
                with invocation_scope():
                    return _keep_linked_user_legacy(ctx, stale, deployed, prev, "demo")

            # The first call also runs one-time imports and caches; keep them out of the count.
            keep([])
            deployed = [_ComparedPath(f".claude/skills/s{i}/SKILL.md") for i in range(n)]
            # Retention's own work: lines run in cleanup.py and comparisons with deployed
            # paths (the link verdicts it asks for are memoized elsewhere and linear).
            lines = [0]
            _ComparedPath.compared[0] = 0
            previous = sys.gettrace()
            sys.settrace(_counting_lines(cleanup.__file__, lines))
            try:
                kept = keep(deployed)
            finally:
                sys.settrace(previous)
            assert kept == stale
            assert len(deployed) == 2 * n
            # Retention removes nothing: every linked skill folder is still on disk.
            assert all((outside / f"s{i}").exists() for i in range(n))
            counts[n] = lines[0] + _ComparedPath.compared[0]
        assert counts[50] > 0
        assert counts[500] / counts[50] <= 12, counts
