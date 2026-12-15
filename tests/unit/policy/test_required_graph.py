"""What dependencies.require is judged against: the resolved graph (#5991).

PROMISE: P-OWN-dependency-identity-materialization -- a require entry resolves in the
graph the declared roots reach, never in a lock row no root reaches.
owner: policy/required_graph.py required_presence_graph
"""

from __future__ import annotations

import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.policy.required_graph import LockEvidence, required_presence_graph

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-dependency-identity-materialization")]


def _row(repo: str, *, parent: str | None = None, depth: int = 1, **fields) -> LockedDependency:
    fields.setdefault("resolved_commit", "a" * 40)
    return LockedDependency(repo_url=repo, depth=depth, resolved_by=parent, **fields)


def _lock(*rows: LockedDependency) -> LockFile:
    lock = LockFile()
    for row in rows:
        lock.add_dependency(row)
    return lock


def _names(graph) -> list[str]:
    return [dep.repo_url for dep in graph]


def test_a_row_counts_only_when_a_declared_root_reaches_it() -> None:
    lock = _lock(
        _row("acme/tier"),
        _row("acme/base", parent="acme/tier", depth=2),
        _row("acme/orphan", parent="acme/gone", depth=2),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier", "acme/base"]


def test_a_registry_row_without_a_resolved_hash_does_not_count() -> None:
    lock = _lock(
        _row("acme/tier"),
        _row(
            "acme/hashed",
            parent="acme/tier",
            depth=2,
            source="registry",
            resolved_commit=None,
            resolved_hash="sha256:" + "b" * 64,
        ),
        _row("acme/unhashed", parent="acme/tier", depth=2, source="registry", resolved_commit=None),
        _row("acme/uncommitted", parent="acme/tier", depth=2, resolved_commit=None),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier", "acme/hashed"]


def test_a_repo_path_parent_on_two_hosts_attaches_no_child() -> None:
    """A legacy ``resolved_by`` naming only the repository path is ambiguous when two
    hosts lock that path, so it never grafts a child onto a root on another host."""
    ghes = DependencyReference.parse("ghe.example.com/acme/tier")
    child = _row("acme/base", parent="acme/tier", depth=2)
    both = _lock(_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), child)
    assert "acme/base" not in _names(required_presence_graph([ghes], lock=both))
    only = _lock(_row("acme/tier", host="ghe.example.com"), child)
    assert "acme/base" in _names(required_presence_graph([ghes], lock=only))


class _CountedRow(LockedDependency):
    """A lock row that counts the walk's work on it: emitted into the graph, and keyed
    or linked (its unique key computed, or its ``resolved_by`` parent link read)."""

    emitted: Counter[str]
    touched: Counter[str]

    def __getattribute__(self, name: str) -> Any:
        if name == "resolved_by":
            state = object.__getattribute__(self, "__dict__")
            if "touched" in state:
                state["touched"][state["repo_url"]] += 1
        return object.__getattribute__(self, name)

    def to_dependency_ref(self, *, effective: bool = True) -> DependencyReference:
        self.emitted[self.repo_url] += 1
        return super().to_dependency_ref(effective=effective)

    def get_unique_key(self) -> str:
        self.touched[self.repo_url] += 1
        return super().get_unique_key()


def _counted_chain() -> tuple[LockFile, Counter[str], Counter[str]]:
    """A 1000-row parent chain of counted rows, with its emitted and touched counters."""
    emitted: Counter[str] = Counter()
    touched: Counter[str] = Counter()

    def counted(repo: str, **fields: Any) -> _CountedRow:
        row = _CountedRow(**vars(_row(repo, **fields)))
        row.emitted, row.touched = emitted, touched
        return row

    rows = [counted("acme/n0")]
    rows += [counted(f"acme/n{i}", parent=f"acme/n{i - 1}", depth=i + 1) for i in range(1, 1000)]
    lock = _lock(*reversed(rows))
    touched.clear()
    return lock, emitted, touched


def _quadratic_walk(lock: LockFile, root: str) -> list[DependencyReference]:
    """Seeded control: the same chain walked by rescanning every lock row per parent."""
    rows = lock.get_package_dependencies()
    frontier = [row for row in rows if row.get_unique_key() == root]
    reached = []
    while frontier:
        parent = frontier.pop(0)
        reached.append(parent.to_dependency_ref())
        frontier += [row for row in rows if row.resolved_by == parent.get_unique_key()]
    return reached


_CHAIN = [f"acme/n{i}" for i in range(1000)]
# Geometric midpoint of measured per-row touches on the 1000-row chain: the real walk
# touches a row at most 4 times, the quadratic control 2001 times; isqrt(4 * 2001) = 89.
_TOUCH_LIMIT = 89


def test_a_thousand_row_chain_is_walked_once() -> None:
    """Each row is emitted once, and keyed or linked a bounded number of times however
    long the chain (#6432; counted work, not wall-clock time)."""
    lock, emitted, touched = _counted_chain()

    graph = required_presence_graph([DependencyReference.parse("acme/n0")], lock=lock)

    assert _names(graph) == _CHAIN
    assert emitted == Counter(dict.fromkeys(_CHAIN, 1))
    assert max(touched.values()) <= _TOUCH_LIMIT, touched.most_common(3)


def test_the_walk_oracle_sees_a_quadratic_walk() -> None:
    """The seeded control reaches the same rows, but the touch bound rejects it."""
    lock, emitted, touched = _counted_chain()

    graph = _quadratic_walk(lock, "acme/n0")

    assert _names(graph) == _CHAIN
    assert emitted == Counter(dict.fromkeys(_CHAIN, 1))
    assert max(touched.values()) > _TOUCH_LIMIT, touched.most_common(3)


def test_a_bare_default_host_parent_key_is_ambiguous_on_a_legacy_lock() -> None:
    """github.com's unique key is the bare path; with a GHES row for the same path, a
    legacy bare ``resolved_by`` proves no parent, so the child does not count."""
    root = DependencyReference.parse("acme/tier")
    child = _row("acme/base", parent="acme/tier", depth=2)
    lock = _lock(_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), child)
    assert "acme/base" not in _names(required_presence_graph([root], lock=lock))


def test_a_root_without_its_own_row_borrows_no_other_hosts_children() -> None:
    """A declared GHES root with no row of its own never inherits github.com's children."""
    ghes = DependencyReference.parse("ghe.example.com/acme/tier")
    lock = _lock(_row("acme/tier"), _row("acme/base", parent="acme/tier", depth=2))
    assert "acme/base" not in _names(required_presence_graph([ghes], lock=lock))


def test_a_proxy_archive_row_counts_by_its_content_hash() -> None:
    """A registry-proxy row is anchored by ``registry_prefix`` and ``content_hash``."""
    lock = _lock(
        _row("acme/tier"),
        _row(
            "acme/base",
            parent="acme/tier",
            depth=2,
            resolved_commit=None,
            registry_prefix="artifactory/github",
            content_hash="sha256:" + "c" * 64,
        ),
        _row(
            "acme/bare",
            parent="acme/tier",
            depth=2,
            resolved_commit=None,
            registry_prefix="artifactory/github",
        ),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier", "acme/base"]


def test_an_install_that_resolved_never_reads_the_lock() -> None:
    """The lock still records acme/base under acme/tier, but this run's resolution
    of acme/tier no longer brings it: only the resolution counts."""
    tier = DependencyReference.parse("acme/tier")
    lock = _lock(_row("acme/tier"), _row("acme/base", parent="acme/tier", depth=2))
    graph = required_presence_graph([tier], resolved=[tier], lock=lock)
    assert _names(graph) == ["acme/tier"]
    replay = required_presence_graph([tier], lock=lock)
    assert _names(replay) == ["acme/tier", "acme/base"]


@pytest.mark.parametrize(
    "tier",
    [
        None,
        _row("acme/tier", resolved_commit=None),
        _row("acme/tier", resolved_commit=None, source="registry"),
    ],
    ids=["no-root-row", "root-row-without-commit", "registry-root-without-hash"],
)
def test_a_root_without_a_deployed_row_proves_no_child(tier) -> None:
    """A declared root reaches its locked children only through its own deployed row;
    otherwise a child row is an orphan and never satisfies require (fail closed)."""
    child = _row("acme/base", parent="acme/tier", depth=2)
    lock = _lock(*(row for row in (tier, child) if row is not None))
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert _names(graph) == ["acme/tier"]
    deployed = _lock(_row("acme/tier"), child)
    control = required_presence_graph([DependencyReference.parse("acme/tier")], lock=deployed)
    assert _names(control) == ["acme/tier", "acme/base"]


def _virtual(path: str, **fields) -> LockedDependency:
    fields.setdefault("resolved_commit", "a" * 40)
    return LockedDependency(repo_url="acme/mono", virtual_path=path, is_virtual=True, **fields)


def test_a_legacy_repo_path_parent_is_placed_one_level_up() -> None:
    """A legacy ``resolved_by: acme/mono`` names the one ``acme/mono`` package one level
    above the child: the declared depth-1 package when it is the only one there."""
    lock = _lock(
        _virtual("pkgs/a"),
        _virtual("pkgs/b", depth=2, resolved_by="acme/gone"),
        _row("acme/base", parent="acme/mono", depth=2),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/mono/pkgs/a")], lock=lock)
    assert "acme/base" in _names(graph)


def test_a_legacy_child_of_an_unreached_parent_is_not_adopted() -> None:
    """Fail closed (Copilot #6018): the depth-3 child's parent is the depth-2 ``pkgs/b``,
    which no root reaches; the declared depth-1 ``pkgs/a`` must not adopt it."""
    lock = _lock(
        _virtual("pkgs/a"),
        _virtual("pkgs/b", depth=2, resolved_by="acme/gone"),
        _row("acme/base", parent="acme/mono", depth=3),
    )
    graph = required_presence_graph([DependencyReference.parse("acme/mono/pkgs/a")], lock=lock)
    assert "acme/base" not in _names(graph)


def test_two_legacy_parents_with_one_path_at_one_depth_prove_no_child() -> None:
    """Two packages of one repository at the child's parent depth: the legacy path names
    either, so the child is not proven (fail closed)."""
    lock = _lock(
        _virtual("pkgs/a"), _virtual("pkgs/b"), _row("acme/base", parent="acme/mono", depth=2)
    )
    graph = required_presence_graph([DependencyReference.parse("acme/mono/pkgs/a")], lock=lock)
    assert "acme/base" not in _names(graph)


def test_an_exact_keys_proxy_root_lends_its_reference_key() -> None:
    """An explicit proxy root's row key is host-qualified while its child records the
    reference's key; the matched root lends that key, and no other row's."""
    root = DependencyReference.parse("art.example.com/artifactory/github/acme/tier")
    proxy = LockedDependency.from_dependency_ref(root, "a" * 40, 1, None)
    lock = _lock(proxy, _row("acme/base", parent="acme/tier", depth=2))
    lock.replacements = []
    assert "acme/base" in _names(required_presence_graph([root], lock=lock))
    lock.add_dependency(_row("acme/tier"))
    assert "acme/base" not in _names(required_presence_graph([root], lock=lock))


def test_exact_parent_keys_follow_the_lock_discriminator() -> None:
    """A lock written under a ``replace:`` block (even an empty one) records exact parent
    keys; a parent key equal to a bare path is then exact, not a cross-host alias."""
    child = _row("acme/base", parent="acme/tier", depth=2)
    lock = _lock(_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), child)
    lock.replacements = []
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert "acme/base" in _names(graph)
    lock.replacements = None
    legacy = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert "acme/base" not in _names(legacy)


@pytest.mark.parametrize(
    "replacements",
    [[], [{"for": {"git": "https://github.com/acme/other"}, "with": {"path": "../other"}}]],
    ids=["empty-replace-block", "replace-rules"],
)
def test_an_exact_keys_lock_lends_no_bare_path_across_hosts(replacements) -> None:
    """In an exact-keys lock a bare ``resolved_by`` names only the default-host parent, so
    a GHES root never adopts the github.com row's child; the github.com root does."""
    child = _row("acme/secret-child", parent="acme/x", depth=2)
    ghes = _row("acme/x", host="ghe.corp")
    lock = _lock(_row("acme/x"), ghes, child)
    lock.replacements = replacements
    graph = required_presence_graph([DependencyReference.parse("ghe.corp/acme/x")], lock=lock)
    assert "acme/secret-child" not in _names(graph)
    control = required_presence_graph([DependencyReference.parse("acme/x")], lock=lock)
    assert "acme/secret-child" in _names(control)


def _base(**fields) -> LockedDependency:
    return _row("acme/base", parent="acme/tier", depth=2, **fields)


# Lock shapes the hermetic lifecycle world cannot build (two hosts, ports, legacy keys).
_I3_TABLE = [
    pytest.param(
        [_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), _base()],
        None,
        True,
        True,
        id="legacy-two-host-installed-manifest-decides",
    ),
    pytest.param(
        [_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), _base()],
        None,
        False,
        False,
        id="legacy-two-host-fresh-checkout",
    ),
    pytest.param(
        [_row("acme/tier"), _row("acme/tier", host="ghe.example.com"), _base()],
        [],
        True,
        True,
        id="exact-keys-two-host",
    ),
    pytest.param(
        [_row("acme/tier"), _base(port=7999, resolved_ref="v2.0.0"), _base(resolved_ref="v1.0.0")],
        None,
        True,
        True,
        id="same-path-two-ports",
    ),
    pytest.param(
        [_row("acme/tier", resolved_commit=None), _base()],
        None,
        True,
        False,
        id="root-row-without-commit",
    ),
]


@pytest.mark.parametrize(("rows", "replacements", "installed", "present"), _I3_TABLE)
def test_install_and_audit_entries_agree_on_one_lock(
    tmp_path: Path, rows, replacements, installed, present
) -> None:
    """R-I3-OWNER (a): one lock on disk, judged by the install-side entry
    (commit_gate.mcp_gate_apm_deps -> install_preflight._full_dependency_checks, what
    install --mcp, the fast path and service-only installs run) and by the audit-side
    entry (policy_checks.run_policy_checks, what audit --ci runs), unpatched. Both
    reach the same required-packages verdict and remedy."""
    from apm_cli.install.commit_gate import mcp_gate_apm_deps
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.install_preflight import _full_dependency_checks
    from apm_cli.policy.policy_checks import run_policy_checks
    from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

    (tmp_path / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ndependencies:\n  apm:\n    - acme/tier#v1.0.0\n",
        encoding="utf-8",
    )
    lock = _lock(*rows)
    lock.replacements = replacements
    lock.write(tmp_path / "apm.lock.yaml")
    # The installed acme/tier declares acme/base, the evidence both entries verify.
    tier = tmp_path / "apm_modules" / "acme" / "tier"
    tier.mkdir(parents=True)
    (tier / "apm.yml").write_text(
        "name: tier\nversion: 1.0.0\ndependencies:\n  apm:\n    - acme/base\n",
        encoding="utf-8",
    )
    (tmp_path / "apm_modules" / "acme" / "base").mkdir()
    if not installed:
        shutil.rmtree(tmp_path / "apm_modules")
    policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(require=["acme/base"]))

    manifest = APMPackage.from_apm_yml(tmp_path / "apm.yml")
    on_disk = LockFile.read(tmp_path / "apm.lock.yaml")
    installed = _full_dependency_checks(
        [], policy, bundled_deps=(), require_deps=mcp_gate_apm_deps(manifest=manifest, lock=on_disk)
    )
    audited = run_policy_checks(tmp_path, policy, fail_fast=False)

    def verdict(result) -> tuple:
        check = next(c for c in result.checks if c.name == "required-packages")
        return check.passed, tuple(check.details), tuple(r.to_json() for r in check.remediations)

    assert verdict(installed) == verdict(audited)
    assert verdict(installed)[0] is present


@pytest.mark.parametrize("exact", [False, True], ids=["legacy", "exact-keys"])
@pytest.mark.parametrize("host", ["same-host", "other-host"])
@pytest.mark.parametrize("depth", [1, 2, 3])
@pytest.mark.parametrize("owner", ["root", "shadow"])
def test_adoption_matrix_across_depths_hosts_and_key_modes(exact, host, depth, owner) -> None:
    """Gate A matrix: the declared root ``acme/tier`` and an undeclared shadow sharing its
    path (another package of the repo, or another host) at depth 1-3. Only the root's
    own child counts, and a legacy edge whose path names two rows at one depth counts
    for neither (fail closed)."""
    fields = {"depth": depth, "resolved_by": "acme/gone" if depth > 1 else None}
    if host == "same-host":
        shadow = LockedDependency(
            repo_url="acme/tier",
            virtual_path="pkgs/x",
            is_virtual=True,
            resolved_commit="a" * 40,
            **fields,
        )
    else:
        shadow = _row(
            "acme/tier", host="ghe.example.com", parent=fields["resolved_by"], depth=depth
        )
    if owner == "root":
        child = _row("acme/base", parent="acme/tier", depth=2)
    else:
        parent_key = shadow.get_unique_key() if exact else "acme/tier"
        child = _row("acme/base", parent=parent_key, depth=depth + 1)
    lock = _lock(_row("acme/tier"), shadow, child)
    lock.replacements = [] if exact else None
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    expected = owner == "root" and (exact or depth > 1)
    assert ("acme/base" in _names(graph)) is expected


def test_an_exact_keys_lock_with_only_a_ghes_row_drops_a_bare_child() -> None:
    """AUD step-A required cell: an exact-keys lock locks only ``ghe.corp/acme/x``; a
    child naming the bare ``acme/x`` names a row that does not exist, so the declared
    GHES root does not reach it."""
    root = DependencyReference.parse("ghe.corp/acme/x")
    lock = _lock(_row("acme/x", host="ghe.corp"), _row("acme/child", parent="acme/x", depth=2))
    lock.replacements = []
    assert "acme/child" not in _names(required_presence_graph([root], lock=lock))


def _installed(tmp_path: Path, declares: list[str]) -> LockEvidence:
    tier = tmp_path / "apm_modules" / "acme" / "tier"
    tier.mkdir(parents=True)
    deps = "".join(f"    - {name}\n" for name in declares)
    body = "name: tier\nversion: 1.0.0\n" + (f"dependencies:\n  apm:\n{deps}" if deps else "")
    (tier / "apm.yml").write_text(body, encoding="utf-8")
    (tmp_path / "apm_modules" / "acme" / "base").mkdir()
    return LockEvidence(tmp_path / "apm_modules")


@pytest.mark.parametrize(
    ("declares", "present"),
    [(["acme/base"], True), ([], False)],
    ids=["installed-parent-declares-child", "forged-child-row"],
)
def test_installed_manifests_corroborate_every_lock_edge(tmp_path: Path, declares, present):
    """P2 (#6018 Gate A shape a): once packages are installed, a locked child counts only
    when its reached parent's installed manifest declares it."""
    evidence = _installed(tmp_path, declares)
    lock = _lock(_row("acme/tier"), _base())
    graph = required_presence_graph(
        [DependencyReference.parse("acme/tier")], lock=lock, evidence=evidence
    )
    assert ("acme/base" in _names(graph)) is present


def _fresh(tmp_path: Path, *files: str) -> LockEvidence:
    for rel in files:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x", encoding="utf-8")
    return LockEvidence(tmp_path / "apm_modules")


def test_a_fresh_checkout_trusts_the_committed_lock(tmp_path: Path) -> None:
    """No apm_modules: the committed lock is the evidence, so its structural graph
    stands for a transitive row whose own deployed files are present."""
    evidence = _fresh(tmp_path, ".agents/skills/base/SKILL.md")
    lock = _lock(_row("acme/tier"), _base(deployed_files=[".agents/skills/base/SKILL.md"]))
    graph = required_presence_graph(
        [DependencyReference.parse("acme/tier")], lock=lock, evidence=evidence
    )
    assert _names(graph) == ["acme/tier", "acme/base"]


def test_an_installed_proxy_row_counts_only_when_its_content_hash_matches(tmp_path: Path):
    """P2 (#6018 Gate A shape b): a commit-less proxy row is deployed, and so reaches its
    child, only when the installed tree hashes to its recorded content_hash."""
    from apm_cli.utils.content_hash import compute_package_hash

    evidence = _installed(tmp_path, ["acme/base"])
    real = compute_package_hash(tmp_path / "apm_modules" / "acme" / "tier", framed=True)
    for content_hash, present in ((real, True), ("sha256:" + "0" * 64, False)):
        proxy = _row(
            "acme/tier",
            resolved_commit=None,
            registry_prefix="artifactory/github",
            content_hash=content_hash,
        )
        graph = required_presence_graph(
            [DependencyReference.parse("acme/tier")], lock=_lock(proxy, _base()), evidence=evidence
        )
        assert ("acme/base" in _names(graph)) is present, content_hash


_SKILL = ".agents/skills/base/SKILL.md"


@pytest.mark.parametrize(
    ("child_files", "root_files", "present"),
    [
        ([_SKILL], [], True),
        ([], [], False),
        ([_SKILL], [_SKILL], False),
        (["/etc/passwd"], [], False),
        (["../outside/SKILL.md"], [], False),
        ([".agents/skills/missing/SKILL.md"], [], False),
    ],
    ids=["own-file", "empty-list", "borrowed-from-root", "absolute", "dot-dot", "missing-file"],
)
def test_a_fresh_checkout_needs_files_only_the_transitive_row_deployed(
    tmp_path: Path, child_files, root_files, present
) -> None:
    """R-FRESH-EVIDENCE 1-3: on a fresh checkout a transitive row counts only through
    deployed files it alone records, all present inside the project."""
    evidence = _fresh(tmp_path, _SKILL)
    lock = _lock(_row("acme/tier", deployed_files=root_files), _base(deployed_files=child_files))
    graph = required_presence_graph(
        [DependencyReference.parse("acme/tier")], lock=lock, evidence=evidence
    )
    assert ("acme/base" in _names(graph)) is present


def test_an_unresolved_legacy_edge_proves_nothing() -> None:
    """Gate A t3: a depth-3 child names the root's path, but no row of that path sits at
    depth 2, so the legacy edge has no parent and the child does not count."""
    lock = _lock(_row("acme/tier"), _row("acme/base", parent="acme/tier", depth=3))
    graph = required_presence_graph([DependencyReference.parse("acme/tier")], lock=lock)
    assert "acme/base" not in _names(graph)


def test_a_fresh_proxy_row_proves_no_child(tmp_path: Path) -> None:
    """Gate A shape b on a fresh checkout: a commit-less proxy row has no tree to hash,
    so it reaches no child, even one whose own deployed files are present."""
    evidence = _fresh(tmp_path, _SKILL)
    proxy = _row(
        "acme/tier",
        resolved_commit=None,
        registry_prefix="artifactory/github",
        content_hash="sha256:" + "0" * 64,
    )
    lock = _lock(proxy, _base(deployed_files=[_SKILL]))
    graph = required_presence_graph(
        [DependencyReference.parse("acme/tier")], lock=lock, evidence=evidence
    )
    assert "acme/base" not in _names(graph)


def test_a_shared_legacy_path_needs_the_installed_parent_to_declare_the_child(
    tmp_path: Path,
) -> None:
    """AUD F1: apm_modules exists, but the github.com parent is not installed; with a
    GHES row on the same path and depth, the bare edge stays ambiguous."""
    (tmp_path / "apm_modules" / "acme" / "other").mkdir(parents=True)
    evidence = _fresh(tmp_path, _SKILL)
    lock = _lock(
        _row("acme/tier"),
        _row("acme/tier", host="ghe.example.com"),
        _base(deployed_files=[_SKILL]),
    )
    graph = required_presence_graph(
        [DependencyReference.parse("acme/tier")], lock=lock, evidence=evidence
    )
    assert "acme/base" not in _names(graph)


def test_an_empty_install_dir_does_not_prove_a_child_of_a_fresh_parent(tmp_path: Path) -> None:
    """AUD F2: the parent is not installed and the child records no deployed files; an
    empty ``apm_modules/<child>`` directory proves nothing for that edge."""
    (tmp_path / "apm_modules" / "acme" / "base").mkdir(parents=True)
    evidence = LockEvidence(tmp_path / "apm_modules")
    lock = _lock(_row("acme/tier"), _base())
    graph = required_presence_graph(
        [DependencyReference.parse("acme/tier")], lock=lock, evidence=evidence
    )
    assert "acme/base" not in _names(graph)
