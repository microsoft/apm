"""Owner tests: the commit a same-repository ``path:`` child is fetched at (#5525)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.apm_resolver import APMDependencyResolver
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.same_repo_pin import same_repo_child_reference
from apm_cli.models.apm_package import DependencyReference
from apm_cli.models.dependency.types import GitReferenceType, ResolvedReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-source.ref_cache_coherent")]

FETCHED = "a" * 40
LOCKED = "b" * 40
REFRESHED = "c" * 40


def _parent(reference: str | None = None, commit: str | None = None) -> DependencyReference:
    dep = DependencyReference(
        repo_url="acme/agents-marketplace",
        host="gitlab.com",
        reference=reference,
        virtual_path="plugins/guild",
        is_virtual=True,
    )
    if commit is not None:
        dep.resolved_reference = ResolvedReference(
            original_ref=reference or "default",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit=commit,
            ref_name=reference or "default",
        )
    return dep


def _lock(parent: DependencyReference, *, resolved_ref=None, commit=LOCKED) -> LockFile:
    lock = LockFile()
    row = LockedDependency.from_dependency_ref(parent, commit, 1, None)
    row.resolved_ref = resolved_ref
    lock.add_dependency(row)
    return lock


def test_the_commit_the_parent_was_fetched_at_wins() -> None:
    parent = _parent(commit=FETCHED.upper())
    assert same_repo_child_reference(parent, _lock(parent)) == FETCHED
    # #5895: the parent's own later fetch is pinned to its children's commit.
    assert parent.fetch_commit == FETCHED


def test_a_cached_parent_resolves_at_its_lock_row_commit() -> None:
    parent = _parent()
    assert same_repo_child_reference(parent, _lock(parent)) == LOCKED


@pytest.mark.parametrize(
    ("declared", "locked_ref", "locked_commit"),
    [
        ("v2", "v1", LOCKED),  # the selector changed since the lock
        (None, None, None),  # the parent row has no commit
        (None, None, "cached"),  # a sentinel is not a commit
    ],
)
def test_without_a_known_parent_commit_the_child_keeps_the_selector(
    declared, locked_ref, locked_commit
) -> None:
    parent = _parent(reference=declared, commit="unknown")
    lock = _lock(parent, resolved_ref=locked_ref, commit=locked_commit)
    assert same_repo_child_reference(parent, lock) == declared
    assert same_repo_child_reference(parent, None) == declared


def test_an_update_resolves_the_parent_now_and_records_it_on_the_parent() -> None:
    parent = _parent(reference="main")
    calls: list[DependencyReference] = []

    def refresh(dep: DependencyReference) -> ResolvedReference:
        calls.append(dep)
        return ResolvedReference("main", GitReferenceType.BRANCH, REFRESHED, "main")

    lock = _lock(parent, resolved_ref="main")
    assert same_repo_child_reference(parent, lock, refresh=refresh) == REFRESHED
    # The next child of the same parent reuses the recorded commit.
    assert same_repo_child_reference(parent, lock, refresh=refresh) == REFRESHED
    assert calls == [parent]


def test_an_update_never_falls_back_to_the_stale_lock_commit() -> None:
    parent = _parent()

    def unreachable(dep: DependencyReference) -> ResolvedReference:
        raise RuntimeError("origin unreachable")

    assert same_repo_child_reference(parent, _lock(parent), refresh=unreachable) is None
    assert getattr(parent, "resolved_reference", None) is None


def test_an_update_keeps_a_commit_pinned_parent_without_asking_the_origin() -> None:
    parent = _parent(reference=FETCHED)

    def refresh(dep: DependencyReference) -> ResolvedReference:
        raise AssertionError("a pinned parent needs no ref resolution")

    assert same_repo_child_reference(parent, None, refresh=refresh) == FETCHED


def test_a_cached_semver_parent_resolves_at_its_lock_row_commit() -> None:
    parent = _parent(reference="^1.0.0")
    lock = _lock(parent, resolved_ref="v1.2.0")
    lock.get_dependency(parent.get_unique_key()).constraint = "^1.0.0"
    assert same_repo_child_reference(parent, lock) == LOCKED


def test_a_parent_that_dropped_its_ref_ignores_the_locked_branch_commit() -> None:
    parent = _parent()
    assert same_repo_child_reference(parent, _lock(parent, resolved_ref="main")) is None


COMMIT = "0123456789abcdef0123456789abcdef01234567"
PREFIX = "gitlab.com/acme/agents-marketplace/plugins/"


def _resolve(tmp_path: Path, manifests: dict[str, str]):
    """Resolve a consumer of ``plugins/guild``; the plugin is fetched at COMMIT."""
    graph, fetched, _ = _resolve_with(tmp_path, manifests)
    return graph, fetched


def _resolve_with(
    tmp_path: Path,
    manifests: dict[str, str],
    *,
    parent_commit: str | None = COMMIT,
    reference_resolver=None,
    update_refs: bool = False,
):
    """Resolve as :func:`_resolve`, the plugin fetched at *parent_commit*; return the resolver too."""
    project_root = tmp_path / "consumer"
    project_root.mkdir()
    (project_root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ndependencies:\n  apm:\n"
        "    - git: https://gitlab.com/acme/agents-marketplace.git\n"
        "      path: plugins/guild\n"
    )
    fetched: list[str | None] = []

    def download_callback(dep_ref, apm_modules_dir, parent_chain="", parent_pkg=None):
        fetched.append(dep_ref.reference)
        install_path = dep_ref.get_install_path(apm_modules_dir)
        install_path.mkdir(parents=True, exist_ok=True)
        if dep_ref.virtual_path == "plugins/guild" and parent_commit is not None:
            dep_ref.resolved_reference = ResolvedReference(
                "default", GitReferenceType.BRANCH, parent_commit, "default"
            )
        body = manifests.get(dep_ref.virtual_path, "")
        (install_path / "apm.yml").write_text(f"name: p\nversion: 1.0.0\n{body}")
        return install_path

    resolver = APMDependencyResolver(
        apm_modules_dir=project_root / "apm_modules",
        download_callback=download_callback,
        max_parallel=1,
        reference_resolver=reference_resolver,
        update_refs=update_refs,
    )
    return resolver.resolve_dependencies(project_root), fetched, resolver


class _Origin:
    """A reference resolver: the parent's selector resolves to *commit*, or fails."""

    def __init__(self, commit: str | None, failure: Exception | None = None) -> None:
        self.commit = commit
        self.failure = failure or ConnectionError("Connection refused")
        self.calls: list[str | None] = []

    def resolve_git_reference(self, dep: DependencyReference) -> ResolvedReference:
        self.calls.append(dep.reference)
        if self.commit is None:
            raise self.failure
        return ResolvedReference("default", GitReferenceType.BRANCH, self.commit, "default")


def test_a_self_listed_file_is_fetched_at_the_plugin_commit(tmp_path: Path) -> None:
    manifests = {"plugins/guild": "dependencies:\n  apm:\n    - ./prompts/review.prompt.md\n"}
    graph, fetched = _resolve(tmp_path, manifests)

    child = graph.dependency_tree.get_node(PREFIX + "guild/prompts/review.prompt.md")
    assert child is not None
    assert child.dependency_ref.reference == COMMIT
    # An inherited commit is not a pin the user declared (immutable checks skip it).
    assert child.dependency_ref.pinned_by_parent
    assert fetched == [None, COMMIT]


def test_the_inherited_marker_survives_nested_same_repo_children(tmp_path: Path) -> None:
    manifests = {
        "plugins/guild": "dependencies:\n  apm:\n    - ./sub\n",
        "plugins/guild/sub": (
            "dependencies:\n  apm:\n    - ./x.prompt.md\n"
            "    - git: parent\n      path: plugins/shared\n"
        ),
    }
    graph, _ = _resolve(tmp_path, manifests)

    for path in ("guild/sub", "guild/sub/x.prompt.md", "shared"):
        node = graph.dependency_tree.get_node(PREFIX + path)
        assert node is not None, path
        assert node.dependency_ref.reference == COMMIT, path
        assert node.dependency_ref.pinned_by_parent, path


def _reason(capsys) -> str:
    captured = capsys.readouterr()
    return " ".join((captured.out + captured.err).split())


REVIEW = {"plugins/guild": "dependencies:\n  apm:\n    - ./prompts/review.prompt.md\n"}
REVIEW_KEY = PREFIX + "guild/prompts/review.prompt.md"


def test_a_same_repo_file_with_no_knowable_commit_is_refused(tmp_path: Path, capsys) -> None:
    """#2818 G2, proposed OpenAPM 0.1.93 clause (e)(2): when neither the plugin's fetch nor
    its lock row records a full commit, the file is refused, never fetched at the moving
    selector; a commit resolved only now could differ from the manifest's snapshot, so the
    origin is not asked."""
    origin = _Origin(commit=REFRESHED)
    graph, fetched, resolver = _resolve_with(
        tmp_path, REVIEW, parent_commit=None, reference_resolver=origin
    )

    assert graph.dependency_tree.get_node(REVIEW_KEY) is None
    assert fetched == [None]
    assert resolver._rejected_remote_local_keys == {"./prompts/review.prompt.md"}
    assert origin.calls == []
    reason = _reason(capsys)
    assert "(reason: no-resolved-commit)" in reason, reason
    remedy = "Run 'apm update' to pin it to the commit its declaring package's ref resolves to."
    assert remedy in reason, reason


def test_an_update_pins_a_same_repo_file_to_the_commit_it_resolves(tmp_path: Path) -> None:
    """Negative control for G2: an update that resolves the plugin's selector records the
    commit on the plugin and pins the file to it."""
    origin = _Origin(commit=REFRESHED)
    graph, fetched, _ = _resolve_with(
        tmp_path, REVIEW, parent_commit=None, reference_resolver=origin, update_refs=True
    )

    child = graph.dependency_tree.get_node(REVIEW_KEY)
    assert child is not None
    assert child.dependency_ref.reference == REFRESHED
    assert child.dependency_ref.pinned_by_parent
    assert fetched[-1] == REFRESHED


def test_an_offline_update_refuses_a_same_repo_file_naming_the_origin(
    tmp_path: Path, capsys
) -> None:
    """#2818 G2: when an update cannot reach the plugin's origin, the file is refused and
    the refusal names the unreachable origin."""
    origin = _Origin(commit=None)
    graph, _, resolver = _resolve_with(
        tmp_path, REVIEW, parent_commit=None, reference_resolver=origin, update_refs=True
    )

    assert graph.dependency_tree.get_node(REVIEW_KEY) is None
    assert resolver._rejected_remote_local_keys == {"./prompts/review.prompt.md"}
    assert "(reason: origin-unreachable)" in _reason(capsys)


def test_an_auth_failure_resolving_the_plugin_ref_is_reported_as_auth(tmp_path: Path) -> None:
    """#2818 G2 (L1/PGM): when an update's resolution of the plugin's ref fails on
    authentication, that failure surfaces as the auth resolver reported it, never as an
    unknown commit."""
    denied = RuntimeError(
        "Failed to list remote refs for acme/agents-marketplace. Authentication failed"
    )
    origin = _Origin(commit=None, failure=denied)

    with pytest.raises(RuntimeError, match="Authentication failed") as raised:
        _resolve_with(
            tmp_path, REVIEW, parent_commit=None, reference_resolver=origin, update_refs=True
        )

    assert raised.value is denied


def test_a_frozen_install_refuses_a_child_locked_at_another_commit_than_its_parent() -> None:
    """Proposed OpenAPM 0.1.93 clause (e)(2): under --frozen, a same-repository child pinned
    to its parent's commit A whose lock row records commit B is refused."""
    from apm_cli.deps.dependency_graph import DependencyNode
    from apm_cli.deps.immutable_requirements import (
        ImmutableRequirementError,
        ImmutableRequirements,
    )
    from apm_cli.models.apm_package import APMPackage

    child = DependencyReference(
        repo_url="acme/agents-marketplace",
        host="gitlab.com",
        reference=FETCHED,
        virtual_path="plugins/guild/prompts/review.prompt.md",
        is_virtual=True,
        pinned_by_parent=True,
    )
    lock = LockFile()
    lock.add_dependency(LockedDependency.from_dependency_ref(child, LOCKED, 2, None))
    requirements = ImmutableRequirements("consumer", lockfile=lock, frozen=True)
    node = DependencyNode(package=APMPackage(name="review", version="1.0.0"), dependency_ref=child)

    with pytest.raises(ImmutableRequirementError, match=r"apm\.lock\.yaml") as refused:
        requirements.add(node)

    assert FETCHED in str(refused.value) and LOCKED in str(refused.value), refused.value


def test_a_frozen_install_keeps_a_child_locked_at_its_parent_s_commit() -> None:
    """Negative control: a parent-pinned child locked at the commit it is fetched at passes."""
    from apm_cli.deps.dependency_graph import DependencyNode
    from apm_cli.deps.immutable_requirements import ImmutableRequirements
    from apm_cli.models.apm_package import APMPackage

    child = DependencyReference(
        repo_url="acme/agents-marketplace",
        host="gitlab.com",
        reference=FETCHED,
        virtual_path="plugins/guild/prompts/review.prompt.md",
        is_virtual=True,
        pinned_by_parent=True,
    )
    lock = LockFile()
    lock.add_dependency(LockedDependency.from_dependency_ref(child, FETCHED, 2, None))
    requirements = ImmutableRequirements("consumer", lockfile=lock, frozen=True)

    assert (
        requirements.add(
            DependencyNode(package=APMPackage(name="review", version="1.0.0"), dependency_ref=child)
        )
        is None
    )
