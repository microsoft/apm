"""Regression traps for immutable requirements lost by single-version hoisting."""

from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from apm_cli.deps.apm_resolver import APMDependencyResolver
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.models.apm_package import invalidate_apm_yml_cache_entry
from apm_cli.models.dependency.types import GitReferenceType, RemoteRef, ResolvedReference

pytestmark = pytest.mark.component

OLD = "a" * 40
NEW = "b" * 40


def _manifest(path: Path, name: str, dependencies: list[str]) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "apm.yml").write_text(
        yaml.safe_dump({"name": name, "version": "1.0.0", "dependencies": {"apm": dependencies}}),
        encoding="utf-8",
    )


def _project(path: Path, first: str, second: str, *, transitive: bool = False) -> None:
    modules = path / "apm_modules" / "org"
    _manifest(modules / "shared", "shared", [])
    _manifest(modules / "parent", "parent", [f"org/shared#{second}"])
    _manifest(modules / "other", "other", [f"org/shared#{first}"])
    _manifest(
        path,
        "consumer",
        ["org/other" if transitive else f"org/shared#{first}", "org/parent"],
    )


@pytest.mark.parametrize("transitive", [False, True], ids=["direct-transitive", "two-transitive"])
@pytest.mark.parametrize("parallel", [1, 4])
def test_conflicting_commit_requirements_fail_with_both_chains(
    tmp_path: Path, transitive: bool, parallel: int
) -> None:
    _project(tmp_path, OLD, NEW, transitive=transitive)

    graph = APMDependencyResolver(max_parallel=parallel).resolve_dependencies(tmp_path)

    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    first_chain = "consumer -> org/other@HEAD -> " if transitive else "consumer -> "
    assert f"{first_chain}org/shared@{OLD}" in diagnostic
    assert f"consumer -> org/parent@HEAD -> org/shared@{NEW}" in diagnostic
    assert "incompatible immutable requirements" in diagnostic
    assert "Align" in diagnostic
    assert "--frozen" not in diagnostic


@pytest.mark.parametrize("same_commit", [False, True], ids=["conflict", "equivalent-tags"])
def test_tag_spelling_is_not_conflict_evidence(tmp_path: Path, same_commit: bool) -> None:
    _project(tmp_path, "v1", "shared-release")
    refs = Mock()
    refs.list_remote_refs.return_value = [
        RemoteRef("v1", GitReferenceType.TAG, OLD),
        RemoteRef("shared-release", GitReferenceType.TAG, OLD if same_commit else NEW),
    ]

    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)

    assert graph.is_valid() is same_commit
    assert refs.list_remote_refs.call_count == 1


def test_identical_requirements_need_no_remote_check(tmp_path: Path) -> None:
    _project(tmp_path, "v1", "v1")
    refs = Mock()
    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)
    assert graph.is_valid()
    refs.list_remote_refs.assert_not_called()
    refs.resolve_git_reference.assert_not_called()


@pytest.mark.parametrize("locked_commit", [OLD, NEW], ids=["collapsed-lock", "valid-lock"])
def test_frozen_transitive_requirement_must_match_locked_commit(
    tmp_path: Path, locked_commit: str
) -> None:
    _project(tmp_path, OLD, NEW)
    _manifest(tmp_path, "consumer", ["org/parent"])
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="org/parent", resolved_commit="c" * 40))
    lock.add_dependency(
        LockedDependency(repo_url="org/shared", resolved_ref=OLD, resolved_commit=locked_commit)
    )

    graph = APMDependencyResolver(existing_lockfile=lock, frozen=True).resolve_dependencies(
        tmp_path
    )

    assert graph.is_valid() is (locked_commit == NEW)
    if locked_commit != NEW:
        assert "apm.lock.yaml" in graph.resolution_errors[0]
        assert f"consumer -> org/parent@HEAD -> org/shared@{NEW}" in graph.resolution_errors[0]


@pytest.mark.parametrize("second", ["release", OLD[:8]], ids=["tag-sha", "short-full-sha"])
def test_equivalent_tag_or_short_sha_is_accepted(tmp_path: Path, second: str) -> None:
    _project(tmp_path, OLD, second)
    refs = Mock()
    refs.list_remote_refs.return_value = [RemoteRef("release", GitReferenceType.TAG, OLD)]
    refs.resolve_git_reference.return_value = ResolvedReference(
        second, GitReferenceType.COMMIT, OLD, second
    )
    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)
    assert graph.is_valid()


def test_unverifiable_names_fail_without_claiming_a_proven_conflict(tmp_path: Path) -> None:
    _project(tmp_path, "release-one", "release-two")
    refs = Mock()
    refs.list_remote_refs.side_effect = RuntimeError("remote unavailable")
    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)
    assert not graph.is_valid()
    assert "Cannot verify immutable requirements" in graph.resolution_errors[0]
    assert "incompatible immutable requirements" not in graph.resolution_errors[0]


def test_branch_collision_does_not_hide_two_incompatible_pins(tmp_path: Path) -> None:
    _project(tmp_path, OLD, NEW, transitive=True)
    _manifest(tmp_path, "consumer", ["org/shared#main", "org/other", "org/parent"])
    refs = Mock()
    refs.list_remote_refs.return_value = [RemoteRef("main", GitReferenceType.BRANCH, OLD)]
    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)
    assert not graph.is_valid()
    assert "incompatible immutable requirements" in graph.resolution_errors[0]


def test_compatible_semver_requirement_keeps_existing_resolution_policy(tmp_path: Path) -> None:
    _project(tmp_path, "^1.0.0", "v1.2.0")
    refs = Mock()
    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)
    assert graph.is_valid()
    refs.list_remote_refs.assert_not_called()


def test_different_virtual_packages_are_not_one_identity(tmp_path: Path) -> None:
    _manifest(tmp_path, "consumer", [f"org/mono/one#{OLD}", f"org/mono/two#{NEW}"])
    graph = APMDependencyResolver().resolve_dependencies(tmp_path)
    assert graph.is_valid()
    assert graph.flattened_dependencies.total_dependencies() == 2


def test_frozen_conflict_preserves_both_root_chains(tmp_path: Path) -> None:
    _project(tmp_path, OLD, NEW)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(repo_url="org/shared", resolved_ref=OLD, resolved_commit=OLD)
    )
    graph = APMDependencyResolver(existing_lockfile=lock, frozen=True).resolve_dependencies(
        tmp_path
    )
    diagnostic = "\n".join(graph.resolution_errors)
    assert not graph.is_valid()
    assert f"consumer -> org/shared@{OLD}" in diagnostic
    assert f"consumer -> org/parent@HEAD -> org/shared@{NEW}" in diagnostic


@pytest.mark.parametrize("compatible", [False, True], ids=["wrong-pin", "valid-pin"])
@pytest.mark.parametrize("length", [7, 8, 39])
def test_frozen_short_sha_validates_locked_prefix_without_discovery(
    tmp_path: Path, compatible: bool, length: int
) -> None:
    short = OLD[:length]
    _project(tmp_path, short, short)
    _manifest(tmp_path, "consumer", ["org/parent"])
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="org/parent", resolved_commit="c" * 40))
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared", resolved_ref=short, resolved_commit=OLD if compatible else NEW
        )
    )
    refs = Mock()
    refs.list_remote_refs.side_effect = AssertionError("Locked replay must not discover refs")
    refs.resolve_git_reference.side_effect = AssertionError("Do not trust a lock-seeded lookup")

    graph = APMDependencyResolver(
        existing_lockfile=lock, frozen=True, reference_resolver=refs
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid() is compatible
    if not compatible:
        diagnostic = "\n".join(graph.resolution_errors)
        assert "incompatible immutable requirements" in diagnostic
        assert f"consumer -> org/parent@HEAD -> org/shared@{short}" in diagnostic
        assert "apm.lock.yaml" in diagnostic
    refs.list_remote_refs.assert_not_called()
    refs.resolve_git_reference.assert_not_called()


@pytest.mark.parametrize("frozen", [False, True])
@pytest.mark.parametrize("name", ["release", "main"])
def test_unchanged_locked_literal_replays_offline_with_equivalent_sha(
    tmp_path: Path, frozen: bool, name: str
) -> None:
    _project(tmp_path, name, OLD)
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="org/parent", resolved_commit="c" * 40))
    lock.add_dependency(
        LockedDependency(repo_url="org/shared", resolved_ref=name, resolved_commit=OLD)
    )
    refs = Mock()
    refs.list_remote_refs.side_effect = RuntimeError("Remote ref no longer exists")

    graph = APMDependencyResolver(
        existing_lockfile=lock, frozen=frozen, reference_resolver=refs
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    refs.list_remote_refs.assert_not_called()


@pytest.mark.parametrize("update_refs", [False, True], ids=["replay", "refresh"])
def test_moved_tag_uses_locked_content_until_explicit_refresh(
    tmp_path: Path, update_refs: bool
) -> None:
    _project(tmp_path, "release", OLD)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(repo_url="org/shared", resolved_ref="release", resolved_commit=OLD)
    )
    refs = Mock()
    refs.list_remote_refs.return_value = [RemoteRef("release", GitReferenceType.TAG, NEW)]

    graph = APMDependencyResolver(
        existing_lockfile=lock, update_refs=update_refs, reference_resolver=refs
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid() is (not update_refs)
    assert refs.list_remote_refs.call_count == int(update_refs)


@pytest.mark.parametrize("explicit_tag", [False, True])
def test_branch_tag_collision_preserves_existing_reference_policy(
    tmp_path: Path, explicit_tag: bool
) -> None:
    _project(tmp_path, "refs/tags/v1.0" if explicit_tag else "v1.0", NEW)
    refs = Mock()
    refs.list_remote_refs.return_value = [
        RemoteRef("v1.0", GitReferenceType.BRANCH, NEW),
        RemoteRef("v1.0", GitReferenceType.TAG, OLD),
    ]
    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)
    assert graph.is_valid() is (not explicit_tag)


def test_verification_failure_names_both_chains_without_transport_secrets(tmp_path: Path) -> None:
    _project(tmp_path, "release-one", "release-two")
    refs = Mock()
    refs.list_remote_refs.side_effect = RuntimeError("Authorization: Bearer secret-value")
    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)
    diagnostic = "\n".join(graph.resolution_errors)
    assert not graph.is_valid()
    assert "consumer -> org/shared@release-one" in diagnostic
    assert "consumer -> org/parent@HEAD -> org/shared@release-two" in diagnostic
    assert "Cannot verify immutable requirements" in diagnostic
    assert "Authorization" not in diagnostic
    assert "secret-value" not in diagnostic


_PROXY_ROW = {
    "repo_url": "acme/pkg",
    "host": "registry-proxy.example.invalid",
    "registry_prefix": "artifactory/github",
    "resolved_ref": "v1.0.0",
    "content_hash": "sha256:" + "a" * 64,
}


@pytest.mark.parametrize(
    ("proxy_url", "row", "accepted"),
    [
        ("http://registry-proxy.example.invalid/artifactory/github", {}, True),
        (None, {}, False),
        ("http://other-proxy.example.invalid/artifactory/github", {}, False),
        ("http://registry-proxy.example.invalid/artifactory/github", {"content_hash": None}, False),
        (
            "http://registry-proxy.example.invalid/artifactory/github",
            {"resolved_ref": "v0.9"},
            False,
        ),
    ],
    ids=["same-proxy", "proxy-off", "other-proxy", "no-content-hash", "ref-changed"],
)
def test_frozen_proxy_archive_row_is_verifiable_only_on_its_route(
    monkeypatch: pytest.MonkeyPatch, proxy_url: str | None, row: dict, accepted: bool
) -> None:
    """A commit-less proxy lock row replays only through its own route and ref (#4172)."""
    from apm_cli.deps.dependency_graph import DependencyNode
    from apm_cli.deps.immutable_requirements import (
        ImmutableRequirementError,
        ImmutableRequirements,
    )
    from apm_cli.models.dependency.reference import DependencyReference

    monkeypatch.delenv("PROXY_REGISTRY_URL", raising=False)
    monkeypatch.delenv("ARTIFACTORY_BASE_URL", raising=False)
    if proxy_url:
        monkeypatch.setenv("PROXY_REGISTRY_URL", proxy_url)
        monkeypatch.setenv("PROXY_REGISTRY_ALLOW_HTTP", "1")
    lock = LockFile()
    lock.add_dependency(LockedDependency(**{**_PROXY_ROW, **row}))
    node = DependencyNode(
        package=Mock(), dependency_ref=DependencyReference.parse("acme/pkg#v1.0.0")
    )
    requirements = ImmutableRequirements("consumer", lockfile=lock, frozen=True)

    if accepted:
        requirements.add(node)
    else:
        with pytest.raises(ImmutableRequirementError, match="no verifiable commit"):
            requirements.add(node)


@pytest.mark.parametrize("parallel", [1, 4])
def test_an_incompatible_pin_past_max_depth_is_a_conflict_not_a_silent_win(
    tmp_path: Path, parallel: int
) -> None:
    """#5413: an edge past max_depth to a package resolved no deeper still meets conflict selection.

    The direct org/shared pin exempts the depth-2 edge from the depth refusal, but
    that edge's incompatible pin must fail as a conflict, naming both chains.
    """
    _project(tmp_path, OLD, NEW)
    before = {p: p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}

    graph = APMDependencyResolver(max_depth=1, max_parallel=parallel).resolve_dependencies(tmp_path)

    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    assert "incompatible immutable requirements" in diagnostic
    assert f"consumer -> org/shared@{OLD}" in diagnostic
    assert f"consumer -> org/parent@HEAD -> org/shared@{NEW}" in diagnostic
    assert "Dependency depth limit" not in diagnostic
    # Resolution refuses before anything is written.
    assert {p: p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()} == before


def _range_lock(constraint: str = "^1.0.0", tag: str = "v1.5.0") -> LockFile:
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="org/parent", resolved_commit="c" * 40))
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared",
            resolved_ref=tag,
            resolved_commit=OLD,
            resolved_tag=tag,
            constraint=constraint,
            version=tag.removeprefix("v"),
        )
    )
    return lock


@pytest.mark.parametrize(
    ("first", "second", "valid"),
    [
        pytest.param("^1.0.0", "^2.0.0", False, id="disjoint-ranges"),
        pytest.param("v1.5.0", "^2.0.0", False, id="tag-outside-range"),
        pytest.param("^1.0.0", "^1.2.0", True, id="selected-satisfies-both"),
        pytest.param("v1.5.0", "~1.5.0", True, id="tag-inside-range"),
    ],
)
@pytest.mark.parametrize("frozen", [False, True])
def test_a_selected_release_must_satisfy_every_declared_range(
    tmp_path: Path, first: str, second: str, valid: bool, frozen: bool
) -> None:
    """req-rs-001: no first-wins substitution when a declared range is unmet (#5959)."""
    _project(tmp_path, first, second)
    lock = _range_lock(constraint=first if first.startswith("^") else "")

    graph = APMDependencyResolver(existing_lockfile=lock, frozen=frozen).resolve_dependencies(
        tmp_path
    )

    assert graph.is_valid() is valid, graph.resolution_errors
    # Resolution writes nothing: no lock and no deployed files, conflict or not.
    assert sorted(path.name for path in tmp_path.iterdir()) == ["apm.yml", "apm_modules"]
    if not valid:
        (diagnostic,) = graph.resolution_errors
        assert "Cannot resolve org/shared: conflicting version ranges." in diagnostic
        assert f"consumer -> org/parent@HEAD -> org/shared@{second}" in diagnostic
        if frozen or not first.startswith("^"):
            # --frozen keeps the lock's release; a literal tag pin is never re-selected.
            assert f"which does not satisfy {second}" in diagnostic
        else:
            # #6797 (req-rs-001 clause 2): an empty intersection names every range.
            assert f"No release satisfies every range ({first}, {second})." in diagnostic
        assert ("--frozen never rewrites it" in diagnostic) is frozen
        if first.startswith("^"):
            assert f"consumer -> org/shared@{first}" in diagnostic


@pytest.mark.parametrize("tag", ["v1.5.0", "1.5.0"], ids=["v-tag", "bare-tag"])
@pytest.mark.parametrize("transitive", [False, True], ids=["winner-shallower", "same-depth"])
def test_a_range_rewritten_to_its_tag_during_download_is_still_checked(
    tmp_path: Path, transitive: bool, tag: str
) -> None:
    """Install's download callback replaces the winner's range with its tag (#5959).

    The winner must still be found and checked after that rewrite, whether
    selection reran after the download (a deeper conflicting edge) or not (both
    edges at one depth, as two packages requiring one dependency).
    """
    _project(tmp_path, "^1.0.0", "^2.0.0", transitive=transitive)
    shared = tmp_path / "apm_modules" / "org" / "shared"
    for path in sorted(shared.rglob("*"), reverse=True):
        path.unlink()
    shared.rmdir()

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            # What install's resolve phase does once the range picks a tag.
            dep_ref.reference = tag
            _manifest(dep_ref.get_install_path(modules_dir), "shared", [])
        return dep_ref.get_install_path(modules_dir)

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules", download_callback=download
    ).resolve_dependencies(tmp_path)

    assert not graph.is_valid()
    (diagnostic,) = graph.resolution_errors
    # #6797 (req-rs-001 clause 2): an empty intersection names every range.
    assert "No release satisfies every range (^1.0.0, ^2.0.0)." in diagnostic
    first = "consumer -> org/other@HEAD -> " if transitive else "consumer -> "
    assert f"{first}org/shared@^1.0.0" in diagnostic
    assert "consumer -> org/parent@HEAD -> org/shared@^2.0.0" in diagnostic
    assert sorted(path.name for path in tmp_path.iterdir()) == ["apm.yml", "apm_modules"]


@pytest.mark.parametrize("tag", ["v1.5.0", "1.5.0"], ids=["v-tag", "bare-tag"])
def test_a_same_depth_winner_with_a_child_is_still_checked_after_its_rewrite(
    tmp_path: Path, tag: str
) -> None:
    """A same-depth winner that declares a child opens another level (#5977 review).

    Its download rewrites ``^1.0.0`` to the tag, and the next level's selection
    then sorts the unresolved ``^2.0.0`` first. The tag the download selected
    must still be checked against both ranges, naming both chains.
    """
    _project(tmp_path, "^1.0.0", "^2.0.0", transitive=True)
    modules = tmp_path / "apm_modules" / "org"
    _manifest(modules / "leaf", "leaf", [])
    shared = modules / "shared"
    for path in sorted(shared.rglob("*"), reverse=True):
        path.unlink()
    shared.rmdir()

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            # What install's resolve phase does once the range picks a tag.
            dep_ref.reference = tag
            _manifest(dep_ref.get_install_path(modules_dir), "shared", ["org/leaf"])
        return dep_ref.get_install_path(modules_dir)

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules", download_callback=download
    ).resolve_dependencies(tmp_path)

    assert not graph.is_valid()
    (diagnostic,) = graph.resolution_errors
    # #6797 (req-rs-001 clause 2): an empty intersection names every range.
    assert "No release satisfies every range (^1.0.0, ^2.0.0)." in diagnostic
    assert "consumer -> org/other@HEAD -> org/shared@^1.0.0" in diagnostic
    assert "consumer -> org/parent@HEAD -> org/shared@^2.0.0" in diagnostic
    assert sorted(path.name for path in tmp_path.iterdir()) == ["apm.yml", "apm_modules"]


def test_an_unpinned_winner_keeps_the_default_branch_policy(tmp_path: Path) -> None:
    """A ref-less declaration selects no release, so ranges below it are not checked."""
    _project(tmp_path, "^1.0.0", "^2.0.0")
    _manifest(tmp_path, "consumer", ["org/shared", "org/parent"])

    graph = APMDependencyResolver().resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    assert sorted(path.name for path in tmp_path.iterdir()) == ["apm.yml", "apm_modules"]


@pytest.mark.parametrize("tag", ["v1.5.0", "1.5.0"], ids=["v-tag", "bare-tag"])
def test_frozen_admission_reads_a_lock_that_recorded_only_the_literal_tag(
    tmp_path: Path, tag: str
) -> None:
    """A lock row from a literal tag has resolved_ref but no resolved_tag (#5959).

    The frozen fast path admits edges through add() alone, so add() must read
    that release and refuse the range it misses.
    """
    from apm_cli.deps.dependency_graph import DependencyNode
    from apm_cli.deps.immutable_requirements import (
        ImmutableRequirementError,
        ImmutableRequirements,
    )
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.reference import DependencyReference

    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="org/parent", resolved_commit="c" * 40))
    lock.add_dependency(
        LockedDependency(repo_url="org/shared", resolved_ref=tag, resolved_commit=OLD)
    )
    requirements = ImmutableRequirements("consumer", None, lock, frozen=True)

    def node(spec: str, parent=None) -> DependencyNode:
        return DependencyNode(
            package=APMPackage(name=spec, version="unknown"),
            dependency_ref=DependencyReference.parse(spec),
            depth=1 if parent is None else parent.depth + 1,
            parent=parent,
        )

    requirements.add(node(f"org/shared#{tag}"))
    parent = node("org/parent")
    requirements.add(parent)
    with pytest.raises(ImmutableRequirementError, match="conflicting version ranges") as raised:
        requirements.add(node("org/shared#^2.0.0", parent))

    assert f"apm.lock.yaml selects {tag}, which does not satisfy ^2.0.0" in str(raised.value)
    assert sorted(path.name for path in tmp_path.iterdir()) == []


def test_a_reselection_lists_tags_once_and_records_a_final_chain(tmp_path: Path) -> None:
    """#6797 (QL round 2 (d), 0.1.101 nearest parent): org/other needs org/shared
    ``^1.0.0``; org/mid, a level deeper, needs ``<1.5``. The first pass downloads
    v1.6.0; the re-selection pass takes v1.4.0. One tag listing serves the whole
    install. The deeper ``<1.5`` forced the pick, but the record names the nearest
    live chain: org/other and ``^1.0.0``."""
    _project(tmp_path, "^1.0.0", "<1.5", transitive=True)
    parent = tmp_path / "apm_modules" / "org" / "parent"
    _manifest(parent, "parent", ["org/mid"])
    _manifest(tmp_path / "apm_modules" / "org" / "mid", "mid", ["org/shared#<1.5"])
    listings: list[str] = []
    refs = Mock()

    def list_remote_refs(dep):
        listings.append(dep.get_unique_key())
        return [
            RemoteRef(name=tag, ref_type=GitReferenceType.TAG, commit_sha=sha * 40)
            for tag, sha in (("v1.4.0", "c"), ("v1.6.0", "d"))
        ]

    refs.list_remote_refs = list_remote_refs

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            dep_ref.reference = f"v{getattr(dep_ref, 'range_pick', None) or '1.6.0'}"
            _manifest(dep_ref.get_install_path(modules_dir), f"shared-{dep_ref.reference}", [])
        return dep_ref.get_install_path(modules_dir)

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=refs,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    assert listings == ["org/shared"]
    node = graph.dependency_tree.get_node("org/shared")
    assert node.dependency_ref.reference == "v1.4.0"
    assert node.dependency_ref.range_constraint == "^1.0.0"
    assert node.dependency_ref.range_parent.get_unique_key() == "org/other"
    # The materialized package is the lower release the re-selection fetched.
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.0"


def test_a_range_restart_keeps_the_update_scope_the_download_callback_holds(
    tmp_path: Path,
) -> None:
    """RC4 B (#6901): a targeted update shares one update-key set between the resolver
    and the install's download callback, which captured it before resolution. A range
    re-pick restarts the pass and resets the scope to the requested keys; it must reset
    that same set in place, so the callback never checks an abandoned pass's scope (a
    transitive moving-ref dep reused stale)."""
    _project(tmp_path, "^1.0.0", "<1.5", transitive=True)
    parent = tmp_path / "apm_modules" / "org" / "parent"
    _manifest(parent, "parent", ["org/mid"])
    _manifest(tmp_path / "apm_modules" / "org" / "mid", "mid", ["org/shared#<1.5"])
    refs = Mock()
    refs.list_remote_refs = lambda dep: [
        RemoteRef(name=tag, ref_type=GitReferenceType.TAG, commit_sha=sha * 40)
        for tag, sha in (("v1.4.0", "c"), ("v1.6.0", "d"))
    ]
    captured = {"org/parent"}  # the set resolve.py's download callback closes over
    seen: list[bool] = []
    resolver = None

    def download(dep_ref, modules_dir, parent_chain=""):
        seen.append(resolver._update_keys is captured)
        if dep_ref.ref_kind == "semver":
            dep_ref.reference = f"v{getattr(dep_ref, 'range_pick', None) or '1.6.0'}"
            _manifest(dep_ref.get_install_path(modules_dir), f"shared-{dep_ref.reference}", [])
        return dep_ref.get_install_path(modules_dir)

    resolver = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=refs,
        update_refs=True,
        update_keys=captured,
    )
    graph = resolver.resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    # A restart happened: the re-selection pass took the lower release.
    assert graph.dependency_tree.get_node("org/shared").dependency_ref.reference == "v1.4.0"
    assert resolver._update_keys is captured
    assert seen and all(seen), seen
    assert "org/parent" in captured
    # The re-selection fetched and materialized the lower release.
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.0"


@pytest.mark.parametrize("prefix", ["v", ""], ids=["v-tags", "bare-tags"])
def test_a_root_entry_with_several_root_edges_records_the_first_root_range(
    tmp_path: Path, prefix: str
) -> None:
    """#6797 (0.1.101 8d617fec): the consumer declares org/shared ``^1.0.0`` in
    dependencies and ``<1.5`` in devDependencies. Both are root edges: the pick is
    1.4.0, and the root entry records the FIRST root edge's range in queue order.
    Bare version tags are read with the resolver's fallback, as for one range."""
    (tmp_path / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "consumer",
                "version": "1.0.0",
                "dependencies": {"apm": ["org/shared#^1.0.0"]},
                "devDependencies": {"apm": ["org/shared#<1.5"]},
            }
        ),
        encoding="utf-8",
    )
    refs = Mock()
    refs.list_remote_refs = lambda dep: [
        RemoteRef(name=f"{prefix}{tag}", ref_type=GitReferenceType.TAG, commit_sha=sha * 40)
        for tag, sha in (("1.4.0", "c"), ("1.6.0", "d"))
    ]

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            dep_ref.reference = f"{prefix}{getattr(dep_ref, 'range_pick', None) or '1.6.0'}"
            _manifest(dep_ref.get_install_path(modules_dir), f"shared-{dep_ref.reference}", [])
        return dep_ref.get_install_path(modules_dir)

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=refs,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    node = graph.dependency_tree.get_node("org/shared")
    assert node.dependency_ref.range_constraint == "^1.0.0"
    assert node.dependency_ref.range_parent is None
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == f"shared-{prefix}1.4.0"


def _three_parent_project(path: Path, other: str) -> None:
    modules = path / "apm_modules" / "org"
    _manifest(modules / "parent", "parent", ["org/shared#<1.5"])
    _manifest(modules / "other", "other", [f"org/shared#{other}"])
    _manifest(path, "consumer", ["org/shared#^1.2.0", "org/parent", "org/other"])


def _tag_resolver(tags: tuple[tuple[str, str], ...]) -> Mock:
    refs = Mock()
    refs.list_remote_refs = lambda dep: [
        RemoteRef(name=tag, ref_type=GitReferenceType.TAG, commit_sha=sha * 40) for tag, sha in tags
    ]
    refs.resolve_git_reference = lambda dep: Mock(resolved_commit=dict(tags)[dep.reference] * 40)
    return refs


def _tag_download(first: str, tags: tuple[tuple[str, str], ...]):
    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            pick = getattr(dep_ref, "range_pick", None)
            dep_ref.reference = next((t for t, _ in tags if t.lstrip("v") == pick), first)
            _manifest(dep_ref.get_install_path(modules_dir), f"shared-{dep_ref.reference}", [])
        return dep_ref.get_install_path(modules_dir)

    return download


@pytest.mark.parametrize("literal", ["v1.9.0", "d" * 40], ids=["tag", "commit"])
def test_a_reselection_never_moves_off_a_literal_tag(tmp_path: Path, literal: str) -> None:
    """#6797 round 3 (Copilot 4950472169): the root needs org/shared ``^1.2.0``,
    org/parent ``<1.5`` and org/other the literal tag ``v1.9.0`` or its commit.
    Re-selection against the ranges alone would take v1.4.2 and violate the
    immutable pin; no release satisfies every requirement, so it fails closed
    naming the ranges and the literal (clause 2)."""
    _three_parent_project(tmp_path, literal)
    tags = (("v1.4.2", "c"), ("v1.9.0", "d"))

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.9.0", tags),
        reference_resolver=_tag_resolver(tags),
    ).resolve_dependencies(tmp_path)

    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    assert "conflicting version ranges" in diagnostic, diagnostic
    assert "consumer -> org/parent@HEAD -> org/shared@<1.5" in diagnostic, diagnostic
    # Rule (e), #6891: the fetched release is the range's download, never the unfetched
    # literal's node, so a tag and a commit are both named as requirements no release
    # satisfies (formerly "Selected v1.9.0, which does not satisfy <1.5" for a tag).
    assert f"consumer -> org/other@HEAD -> org/shared@{literal}\n" in diagnostic, diagnostic
    assert f"No release satisfies every range (^1.2.0, <1.5, {literal})" in diagnostic, diagnostic
    assert not (tmp_path / "apm.lock.yaml").exists(), "a refused resolution writes no lock"


def test_bare_tags_serve_a_diamond_no_prefixed_tag_satisfies(tmp_path: Path) -> None:
    """#6797 round 3 (Copilot 4950472388): tags ``v1.9.0`` and bare ``1.4.2`` under
    ``^1.2.0`` and ``<1.5``. As in GitSemverResolver.resolve, the bare-version
    fallback applies when no primary-pattern tag satisfies the ranges: 1.4.2 wins."""
    _manifest(tmp_path / "apm_modules" / "org" / "parent", "parent", ["org/shared#<1.5"])
    _manifest(tmp_path, "consumer", ["org/shared#^1.2.0", "org/parent"])
    listings: list[str] = []
    tags = (("v1.9.0", "d"), ("1.4.2", "c"))
    refs = _tag_resolver(tags)
    listed = refs.list_remote_refs
    refs.list_remote_refs = lambda dep: (listings.append(dep.get_unique_key()), listed(dep))[1]

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.9.0", tags),
        reference_resolver=refs,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    assert graph.dependency_tree.get_node("org/shared").dependency_ref.reference == "1.4.2"
    assert listings == ["org/shared"]
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-1.4.2"


def test_a_literal_queued_after_the_excluding_edge_is_discarded_unseen(tmp_path: Path) -> None:
    """#6797 round 4 (Copilot 4951398014, F1' FIFO cutoff): roots org/parent then
    org/shared ``^1.2.0``; org/parent needs ``<1.5`` and shared@v1.9.0 pins its own
    commit. The ``<1.5`` edge excludes v1.9.0 first, so v1.9.0's later literal is
    discarded unseen and the dependency-free v1.4.2 installs."""
    _manifest(tmp_path / "apm_modules" / "org" / "parent", "parent", ["org/shared#<1.5"])
    _manifest(tmp_path, "consumer", ["org/parent", "org/shared#^1.2.0"])
    tags = (("v1.4.2", "c"), ("v1.9.0", "d"))

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            pick = getattr(dep_ref, "range_pick", None)
            dep_ref.reference = next((t for t, _ in tags if t.lstrip("v") == pick), "v1.9.0")
            own = ["org/shared#" + "d" * 40] if dep_ref.reference == "v1.9.0" else []
            path = dep_ref.get_install_path(modules_dir)
            _manifest(path, f"shared-{dep_ref.reference}", own)
            # As the install's staging does when a re-selection rewrites a release in place.
            invalidate_apm_yml_cache_entry(path / "apm.yml")
        return dep_ref.get_install_path(modules_dir)

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=_tag_resolver(tags),
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    assert graph.dependency_tree.get_node("org/shared").dependency_ref.reference == "v1.4.2"
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.2"


@pytest.mark.parametrize(("pin", "valid"), [("d", False), ("c", True)], ids=["other", "equal"])
def test_a_literal_arriving_after_the_pick_is_checked_against_it(
    tmp_path: Path, pin: str, valid: bool
) -> None:
    """#6797 round 4 (Copilot, integrity): org/other's ``^1.2.0`` and org/parent's
    ``<1.5`` reach org/shared at one depth, so the diamond picks v1.4.2 there;
    org/deep -> org/mid then pins org/shared at a commit a level after the pick.
    That late literal is checked against the selected release: v1.9.0's commit fails
    closed naming both chains; the pick's own commit (control) leaves it unchanged."""
    modules = tmp_path / "apm_modules" / "org"
    _manifest(modules / "other", "other", ["org/shared#^1.2.0"])
    _manifest(modules / "parent", "parent", ["org/shared#<1.5"])
    _manifest(modules / "deep", "deep", ["org/mid"])
    _manifest(modules / "mid", "mid", ["org/shared#" + pin * 40])
    _manifest(tmp_path, "consumer", ["org/other", "org/parent", "org/deep"])
    tags = (("v1.4.2", "c"), ("v1.9.0", "d"))

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.9.0", tags),
        reference_resolver=_tag_resolver(tags),
    ).resolve_dependencies(tmp_path)

    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    if valid:
        assert graph.is_valid(), graph.resolution_errors
        assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.2"
        return
    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    assert "consumer -> org/parent@HEAD -> org/shared@<1.5" in diagnostic, diagnostic
    assert f"org/mid@HEAD -> org/shared@{pin * 40}\n" in diagnostic, diagnostic
    assert not (tmp_path / "apm.lock.yaml").exists(), diagnostic


def test_a_late_literal_is_checked_against_a_replayed_pick(tmp_path: Path) -> None:
    """#6797 round 5 (Copilot, integrity): the ``^1.2.0``/``<1.5`` diamond replays the
    lock's v1.4.2 at commit c; org/deep -> org/mid later pins org/shared at commit d.
    The replayed pick's commit is the lock's resolved_commit, so the pin is checked
    against it and the non-frozen install fails closed naming both chains."""
    modules = tmp_path / "apm_modules" / "org"
    _manifest(modules / "other", "other", ["org/shared#^1.2.0"])
    _manifest(modules / "parent", "parent", ["org/shared#<1.5"])
    _manifest(modules / "deep", "deep", ["org/mid"])
    _manifest(modules / "mid", "mid", ["org/shared#" + "d" * 40])
    _manifest(tmp_path, "consumer", ["org/other", "org/parent", "org/deep"])
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared",
            resolved_ref="v1.4.2",
            resolved_commit="c" * 40,
            version="1.4.2",
            constraint="^1.2.0",
            resolved_by="org/other",
        )
    )
    tags = (("v1.4.2", "c"), ("v1.9.0", "d"))

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.4.2", tags),
        reference_resolver=_tag_resolver(tags),
        existing_lockfile=lock,
    ).resolve_dependencies(tmp_path)

    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    assert "consumer -> org/parent@HEAD -> org/shared@<1.5" in diagnostic, diagnostic
    assert "org/mid@HEAD -> org/shared@" + "d" * 40 + "\n" in diagnostic, diagnostic
    assert not (tmp_path / "apm.lock.yaml").exists(), diagnostic


def test_conflicting_literals_queued_after_the_excluding_edge_are_discarded_unseen(
    tmp_path: Path,
) -> None:
    """#6797 round 5 (Copilot, FLNwL class): roots org/parent then org/shared ``^1.2.0``;
    org/parent needs ``<1.5`` and shared@v1.9.0 pins org/shared at two different
    commits. The ``<1.5`` edge is seen first and re-selects v1.4.2, so v1.9.0's two
    conflicting pins are discarded unseen and never compared: v1.4.2 installs."""
    _manifest(tmp_path / "apm_modules" / "org" / "parent", "parent", ["org/shared#<1.5"])
    _manifest(tmp_path, "consumer", ["org/parent", "org/shared#^1.2.0"])
    tags = (("v1.4.2", "c"), ("v1.9.0", "d"))
    pins = ["org/shared#" + "d" * 40, "org/shared#" + "e" * 40]

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            pick = getattr(dep_ref, "range_pick", None)
            dep_ref.reference = next((t for t, _ in tags if t.lstrip("v") == pick), "v1.9.0")
            path = dep_ref.get_install_path(modules_dir)
            own = pins if dep_ref.reference == "v1.9.0" else []
            _manifest(path, f"shared-{dep_ref.reference}", own)
            invalidate_apm_yml_cache_entry(path / "apm.yml")
        return dep_ref.get_install_path(modules_dir)

    refs = _tag_resolver(tags)
    refs.resolve_git_reference = lambda dep: Mock(resolved_commit=dep.reference)

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=refs,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    assert graph.dependency_tree.get_node("org/shared").dependency_ref.reference == "v1.4.2"
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.2"


_SENTINEL = "org/sentinel"


def _sha(key: str, tag: str) -> str:
    """A distinct, stable commit per (identity, tag) in the release-graph harness."""
    import hashlib

    return hashlib.sha256(f"{key}@{tag}".encode()).hexdigest()[:40]


def _release_graph(
    tmp_path: Path, roots: list[str], deps: dict, lock=None, moved: dict | None = None
) -> tuple:
    """Resolve *roots* over releases ``deps[(key, tag)] -> edges``; return the graph, the
    number of resolver passes (restarts + 1) and the final tag per identity. Passes are
    counted at the download boundary: every pass fetches the sentinel root once."""
    _manifest(tmp_path, "consumer", [_SENTINEL, *roots])
    tags = sorted({tag for _key, tag in deps if tag})

    def listing(dep):
        key = dep.get_unique_key()
        return [
            RemoteRef(
                name=tag,
                ref_type=GitReferenceType.TAG,
                commit_sha=(moved or {}).get((k, tag), _sha(k, tag)),
            )
            for k, tag in deps
            if k == key and tag and not tag.isalnum()
        ]

    refs = Mock()
    refs.list_remote_refs = listing
    # A tag resolves to its harness commit; a full commit resolves to itself.
    # *moved* re-points a tag on the remote after this install fetched it.
    refs.resolve_git_reference = lambda dep: Mock(
        resolved_commit=dep.reference
        if len(dep.reference or "") == 40
        else (moved or {}).get(
            (dep.get_unique_key(), dep.reference), _sha(dep.get_unique_key(), dep.reference)
        )
    )

    passes = []
    fetched: dict[str, str] = {}

    def download(dep_ref, modules_dir, parent_chain=""):
        key = dep_ref.get_unique_key()
        if key == _SENTINEL:
            passes.append(1)
            fetched.clear()  # a new pass: only this pass's fetches are the final releases
            path = dep_ref.get_install_path(modules_dir)
            _manifest(path, "sentinel", [])
            return path
        if dep_ref.ref_kind == "semver":
            pick = getattr(dep_ref, "range_pick", None)
            dep_ref.reference = f"v{pick}" if pick else max(t for k, t in deps if k == key)
        path = dep_ref.get_install_path(modules_dir)
        fetched[key] = dep_ref.reference
        # As a real download does: the node records the commit it materialized.
        dep_ref.resolved_reference = ResolvedReference(
            original_ref=dep_ref.reference,
            ref_type=GitReferenceType.TAG,
            resolved_commit=_sha(key, dep_ref.reference),
            ref_name=dep_ref.reference,
        )
        _manifest(path, key.split("/")[1], deps[(key, dep_ref.reference)])
        (path / "RELEASE").write_text(dep_ref.reference, encoding="ascii")  # the bytes fetched
        invalidate_apm_yml_cache_entry(path / "apm.yml")
        return path

    # Serial downloads: the sentinel, declared first, opens each pass deterministically.
    graph = APMDependencyResolver(
        max_parallel=1,
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=refs,
        existing_lockfile=lock,
    ).resolve_dependencies(tmp_path)
    final = dict(fetched) if graph.is_valid() else {}
    assert len(passes) <= len(tags) * len({k for k, _ in deps}), passes
    return graph, len(passes), final


def _assert_consistent(final: dict, deps: dict) -> None:
    """Every edge each finally-selected release declares is satisfied by the final pick."""
    from apm_cli.deps.git_semver_resolver import parse_semver, satisfies_range

    for key, tag in final.items():
        for edge in deps[(key, tag)] if tag else ():
            target, _, rng = edge.partition("#")
            assert satisfies_range(parse_semver(final[target].lstrip("v")), rng), (
                key,
                tag,
                edge,
                final,
            )


def test_a_cycle_that_forces_several_reselections_terminates(tmp_path) -> None:
    """#6797 (Regent, termination): org/a and org/b at v1..v3 require each other with
    excluding ranges (a@3 -> b<3, b@3 -> a<3, a@2 -> b<2, b@2 -> a<2). Restart-from-roots
    re-selection terminates within sum(tags) passes and the install is consistent."""
    deps = {
        ("org/a", "v3.0.0"): ["org/b#<3.0.0"],
        ("org/a", "v2.0.0"): ["org/b#<2.0.0"],
        ("org/a", "v1.0.0"): [],
        ("org/b", "v3.0.0"): ["org/a#<3.0.0"],
        ("org/b", "v2.0.0"): ["org/a#<2.0.0"],
        ("org/b", "v1.0.0"): [],
    }

    graph, passes, final = _release_graph(tmp_path, ["org/a#>=1.0.0", "org/b#>=1.0.0"], deps)

    assert graph.is_valid(), graph.resolution_errors
    assert passes > 2, "the cycle must force several re-selections"
    _assert_consistent(final, deps)
    shared = tmp_path / "apm_modules" / "org" / "a" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "a"


def test_a_chain_where_each_restart_lowers_one_identity_terminates(tmp_path) -> None:
    """#6797 (Regent, termination, worst case): each re-selection lowers one identity and
    exposes the range that lowers the next (a@3 -> b<3, b@2 -> c<2). The passes stay
    within sum(tags) and the final selection satisfies every edge it declares."""
    deps = {
        ("org/a", "v3.0.0"): ["org/b#<3.0.0"],
        ("org/a", "v2.0.0"): [],
        ("org/a", "v1.0.0"): [],
        ("org/b", "v3.0.0"): [],
        ("org/b", "v2.0.0"): ["org/c#<2.0.0"],
        ("org/b", "v1.0.0"): [],
        ("org/c", "v3.0.0"): [],
        ("org/c", "v2.0.0"): [],
        ("org/c", "v1.0.0"): [],
    }

    graph, passes, final = _release_graph(
        tmp_path, ["org/a#>=1.0.0", "org/b#>=1.0.0", "org/c#>=1.0.0"], deps
    )

    assert graph.is_valid(), graph.resolution_errors
    assert final == {"org/a": "v3.0.0", "org/b": "v2.0.0", "org/c": "v1.0.0"}, final
    assert passes == 3, passes
    _assert_consistent(final, deps)
    assert (tmp_path / "apm_modules" / "org" / "c" / "apm.yml").is_file()


@pytest.mark.parametrize("order", ["a-first", "b-first"])
def test_the_cross_required_ab_graph_installs_a_consistent_pair(tmp_path, order: str) -> None:
    """#6797 (QL (C), Copilot range_selection:86, #6809 0.1.101 note): roots a, b ``>=1``;
    a@2 -> a<2 (and c), a@1 -> b<2, b@2 -> a>=2. Restart-from-roots re-selection: a first
    installs a@1 and b@1, a consistent selection (every final edge holds) after three
    passes, and c, expanded only under the abandoned a@2, is not in the final tree.
    b first fails closed under clause 2 (>=1.0.0, >=2.0.0, <2.0.0 admit no release)."""
    deps = {
        ("org/a", "v2.0.0"): ["org/a#<2.0.0", "org/c#>=1.0.0"],
        ("org/a", "v1.0.0"): ["org/b#<2.0.0"],
        ("org/b", "v2.0.0"): ["org/a#>=2.0.0"],
        ("org/b", "v1.0.0"): [],
        ("org/c", "v1.0.0"): [],
        (_SENTINEL, None): [],
    }

    roots = ["org/a#>=1.0.0", "org/b#>=1.0.0"]
    graph, passes, final = _release_graph(
        tmp_path, roots if order == "a-first" else roots[::-1], deps
    )

    if order == "b-first":
        assert not graph.is_valid()
        diagnostic = "\n".join(graph.resolution_errors)
        assert "No release satisfies every range (>=1.0.0, >=2.0.0, <2.0.0)." in diagnostic
        assert "consumer -> org/b@v2.0.0 -> org/a@>=2.0.0" in diagnostic, diagnostic
        assert not (tmp_path / "apm.lock.yaml").exists()
        return
    assert graph.is_valid(), graph.resolution_errors
    assert (final["org/a"], final["org/b"]) == ("v1.0.0", "v1.0.0"), final
    assert passes == 3, passes
    # org/c was expanded only under the abandoned a@2: it is not in the final tree.
    assert graph.dependency_tree.get_node("org/c") is None
    _assert_consistent({k: v for k, v in final.items() if v}, deps)
    assert (tmp_path / "apm_modules" / "org" / "b" / "apm.yml").is_file()


@pytest.mark.parametrize("frozen", [False, True], ids=["install", "frozen"])
def test_a_respelled_range_keeps_the_locked_release_and_repairs_only_the_pair(
    tmp_path: Path, frozen: bool
) -> None:
    """#6809:843 (QL): the lock holds org/shared v1.4.0 under ``^1.2.0``; the diamond now
    spells org/other's range ``>=1.2.0 <2.0.0`` and org/parent adds ``<1.9``, with v1.6.0
    available. The locked release satisfies every seen range, so a plain install keeps
    it with no tag listing and repairs only the constraint/resolved_by pair; --frozen
    replays it too (the pair difference is tolerated)."""
    modules = tmp_path / "apm_modules" / "org"
    _manifest(modules / "other", "other", ["org/shared#>=1.2.0 <2.0.0"])
    _manifest(modules / "parent", "parent", ["org/shared#<1.9"])
    _manifest(tmp_path, "consumer", ["org/other", "org/parent"])
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared",
            resolved_ref="v1.4.0",
            resolved_commit="c" * 40,
            version="1.4.0",
            constraint="^1.2.0",
            resolved_by="org/other",
            depth=2,
        )
    )
    tags = (("v1.4.0", "c"), ("v1.6.0", "d"))
    refs = _tag_resolver(tags)
    listed = refs.list_remote_refs
    listings: list[str] = []
    refs.list_remote_refs = lambda dep: (listings.append(dep.get_unique_key()), listed(dep))[1]

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.6.0", tags),
        reference_resolver=refs,
        existing_lockfile=lock,
        frozen=frozen,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    assert listings == [], "a locked release every range admits replays with no listing"
    node = graph.dependency_tree.get_node("org/shared")
    assert node.dependency_ref.range_pick == "1.4.0"
    assert node.dependency_ref.range_constraint == ">=1.2.0 <2.0.0"
    assert node.dependency_ref.range_parent.get_unique_key() == "org/other"
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.0"


def test_a_ghost_range_never_moves_the_forcing_chain(tmp_path) -> None:
    """#6809 (QL N ruling): N is the lowest release above the pick that an ATTRIBUTABLE
    chain admits. org/x needs shared ``<1.4.5 || >=1.5.0`` and org/y ``<1.4.5``; z@2's
    ``>=1.0.0`` is a ghost (w re-selects z to v1). The pick is v1.4.0. The ghost admits
    v1.4.5, which no attributable chain admits; N is v1.5.0, which org/y alone excludes,
    so resolved_by names org/y, never org/x."""
    deps = {
        ("org/x", "v1.0.0"): ["org/shared#<1.4.5 || >=1.5.0"],
        ("org/y", "v1.0.0"): ["org/shared#<1.4.5"],
        ("org/z", "v2.0.0"): ["org/shared#>=1.0.0"],
        ("org/z", "v1.0.0"): [],
        ("org/w", "v1.0.0"): ["org/z#<2.0.0"],
        ("org/shared", "v1.4.0"): [],
        ("org/shared", "v1.4.5"): [],
        ("org/shared", "v1.5.0"): [],
    }
    roots = ["org/x#>=1.0.0", "org/y#>=1.0.0", "org/z#>=1.0.0", "org/w#>=1.0.0"]

    graph, _passes, final = _release_graph(tmp_path, roots, deps)

    assert graph.is_valid(), graph.resolution_errors
    assert (final["org/shared"], final["org/z"]) == ("v1.4.0", "v1.0.0"), final
    node = graph.dependency_tree.get_node("org/shared")
    assert node.dependency_ref.range_parent.get_unique_key() == "org/y"
    assert node.dependency_ref.range_constraint == "<1.4.5"
    _assert_consistent(final, deps)
    assert (tmp_path / "apm_modules" / "org" / "shared" / "apm.yml").is_file()


@pytest.mark.parametrize(
    ("root", "kept"),
    [(">=1.2.0 <2.0.0", False), ("^1.2.0", True)],
    ids=["root-respelled-drifts", "root-equal-transitive-respelled"],
)
def test_a_root_declared_range_follows_req_rs_004(tmp_path: Path, root: str, kept: bool) -> None:
    """#6809:843 scoped by QL: req-rs-004 governs root manifest entries. With org/shared
    also root-declared, a root range that is not character-equal to the locked
    ``^1.2.0`` is drift and re-resolves (v1.6.0); a character-equal root range keeps the
    locked v1.4.0 even though a transitive range is respelled."""
    modules = tmp_path / "apm_modules" / "org"
    _manifest(modules / "other", "other", ["org/shared#>=1.2.0 <2.0.0"])
    _manifest(modules / "parent", "parent", ["org/shared#<1.9"])
    _manifest(tmp_path, "consumer", [f"org/shared#{root}", "org/other", "org/parent"])
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared",
            resolved_ref="v1.4.0",
            resolved_commit="c" * 40,
            version="1.4.0",
            constraint="^1.2.0",
            depth=1,
        )
    )
    tags = (("v1.4.0", "c"), ("v1.6.0", "d"))

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            locked = dep_ref.reference == "^1.2.0"  # req-rs-004: only an equal range replays
            dep_ref.reference = "v1.4.0" if locked else "v1.6.0"
            _manifest(dep_ref.get_install_path(modules_dir), f"shared-{dep_ref.reference}", [])
        return dep_ref.get_install_path(modules_dir)

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=_tag_resolver(tags),
        existing_lockfile=lock,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    name = yaml.safe_load(shared.read_text(encoding="utf-8"))["name"]
    assert name == ("shared-v1.4.0" if kept else "shared-v1.6.0"), name


@pytest.mark.parametrize("listing", ["a-first", "z-first"])
def test_a_build_metadata_tie_picks_the_ascii_highest_full_tag(
    tmp_path: Path, listing: str
) -> None:
    """req-rs-014: "When two candidate tags have equal precedence under semver 2.0.0
    Section 11 (i.e. they differ only in build-metadata identifier), a conforming
    consumer MUST select the tag whose name compares highest under bytewise ASCII
    ordering of the full tag string." A ``^1.0.0``/``<2.0.0`` diamond over v1.4.2+a and
    v1.4.2+z picks v1.4.2+z (its own commit) in either listing order (Copilot :371)."""
    _project(tmp_path, "^1.0.0", "<2.0.0", transitive=True)
    tags = (("v1.4.2+a", "c"), ("v1.4.2+z", "d"))
    ordered = tags if listing == "a-first" else tags[::-1]

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.4.2+a", tags),
        reference_resolver=_tag_resolver(ordered),
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    node = graph.dependency_tree.get_node("org/shared")
    assert (node.dependency_ref.range_tag, node.dependency_ref.range_sha) == ("v1.4.2+z", "d" * 40)
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.2+z"


def test_a_carried_literal_still_binds_a_literal_only_identity(tmp_path) -> None:
    """#6797 step 3 (Copilot :194): a@2 pins org/shared at commit c before its own
    ``a<2`` edge re-selects a to v1; a@1 pins shared at commit d. The c pin was seen, so
    it stays considered (0.1.101 literal requirements): the final pass compares it with
    d and fails closed, naming both pins."""
    c, d = "c" * 40, "d" * 40
    deps = {
        ("org/a", "v2.0.0"): [f"org/shared#{c}", "org/a#<2.0.0"],
        ("org/a", "v1.0.0"): [f"org/shared#{d}"],
        ("org/shared", c): [],
        ("org/shared", d): [],
    }

    graph, _passes, _final = _release_graph(tmp_path, ["org/a#>=1.0.0"], deps)

    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    assert "incompatible immutable requirements" in diagnostic, diagnostic
    assert f"org/a@v2.0.0 -> org/shared@{c}" in diagnostic, diagnostic
    assert f"org/a@v1.0.0 -> org/shared@{d}" in diagnostic, diagnostic
    assert not (tmp_path / "apm.lock.yaml").exists()


def test_a_long_release_history_settles_in_a_loop_not_nested_passes(tmp_path) -> None:
    """#6797 step 4 (Copilot range_selection:86): org/shared has 300 releases and each
    v{k} requires an older release of itself (``<{k}.0.0``), so re-selection walks
    down the history. The restart passes run in a loop, never nested: with the
    recursion limit set to only 150 frames above this test's own stack, resolution
    still settles on the dependency-free v1.0.0 within the pass bound (candidate tags
    plus one per package). Nested passes overflow that limit."""
    import inspect
    import sys

    count = 300
    deps = {("org/shared", f"v{k}.0.0"): [f"org/shared#<{k}.0.0"] for k in range(2, count + 1)}
    deps[("org/shared", "v1.0.0")] = []
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(inspect.stack(0)) + 150)
    try:
        graph, passes, final = _release_graph(tmp_path, ["org/shared#>=1.0.0"], deps)
    finally:
        sys.setrecursionlimit(limit)

    assert graph.is_valid(), graph.resolution_errors
    assert final["org/shared"] == "v1.0.0", final
    assert 2 < passes <= count + 2, passes
    assert (tmp_path / "apm_modules" / "org" / "shared" / "apm.yml").is_file()


def test_a_carried_range_binds_a_literal_selected_identity(tmp_path) -> None:
    """#6797 class A (Copilot :244): a@2 declares shared ``<2.0.0`` before its own
    ``a<2`` edge re-selects a to v1; a@1 pins shared at the tag v2.0.0. The ``<2.0.0``
    range was seen and stays considered, so the final validator refuses v2.0.0 under
    clause 2, naming the range."""
    deps = {
        ("org/a", "v2.0.0"): ["org/shared#<2.0.0", "org/a#<2.0.0"],
        ("org/a", "v1.0.0"): ["org/shared#v2.0.0"],
        ("org/shared", "v2.0.0"): [],
        ("org/shared", "v1.0.0"): [],
    }

    graph, _passes, _final = _release_graph(tmp_path, ["org/a#>=1.0.0"], deps)

    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    assert "conflicting version ranges" in diagnostic, diagnostic
    assert "org/a@v2.0.0 -> org/shared@<2.0.0" in diagnostic, diagnostic
    assert not (tmp_path / "apm.lock.yaml").exists()


def test_a_carried_pin_binds_a_range_selected_identity(tmp_path) -> None:
    """#6797 class A (Copilot :281): a@2 pins org/shared at v1.0.0's commit before
    ``a<2`` re-selects a to v1; a@1 needs shared ``^1.0.0``, whose highest release
    v1.1.0 has another commit. The carried pin stays considered: the final validator compares
    the selected commit with it and fails closed, naming both."""
    pin = _sha("org/shared", "v1.0.0")
    deps = {
        ("org/a", "v2.0.0"): [f"org/shared#{pin}", "org/a#<2.0.0"],
        ("org/a", "v1.0.0"): ["org/shared#^1.0.0"],
        ("org/shared", "v1.0.0"): [],
        ("org/shared", "v1.1.0"): [],
        ("org/shared", pin): [],
    }

    graph, _passes, _final = _release_graph(tmp_path, ["org/a#>=1.0.0"], deps)

    assert not graph.is_valid()
    diagnostic = "\n".join(graph.resolution_errors)
    assert f"org/a@v2.0.0 -> org/shared@{pin}" in diagnostic, diagnostic
    assert not (tmp_path / "apm.lock.yaml").exists()


def test_a_cached_respelled_replay_is_still_checked_by_a_deeper_range(tmp_path) -> None:
    """#6797 class A (Copilot :248): the lock holds org/shared v1.4.0 under ``^1.2.0``;
    the shallow ranges ``>=1.2.0 <2.0.0`` and ``<1.9`` replay it from the existing
    install (no download), and org/deep -> org/mid then needs ``<1.4``. The replayed
    selection is known, so the deeper range excludes it and shared is re-selected:
    v1.3.0, the highest release every range admits."""
    modules = tmp_path / "apm_modules" / "org"
    _manifest(modules / "other", "other", ["org/shared#>=1.2.0 <2.0.0"])
    _manifest(modules / "parent", "parent", ["org/shared#<1.9"])
    _manifest(modules / "deep", "deep", ["org/mid"])
    _manifest(modules / "mid", "mid", ["org/shared#<1.4"])
    _manifest(modules / "shared", "shared-v1.4.0", [])  # the cached replay
    _manifest(tmp_path, "consumer", ["org/other", "org/parent", "org/deep"])
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared",
            resolved_ref="v1.4.0",
            resolved_commit="c" * 40,
            version="1.4.0",
            constraint="^1.2.0",
            resolved_by="org/other",
            depth=2,
        )
    )
    tags = (("v1.3.0", "b"), ("v1.4.0", "c"), ("v1.6.0", "d"))

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.6.0", tags),
        reference_resolver=_tag_resolver(tags),
        existing_lockfile=lock,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    node = graph.dependency_tree.get_node("org/shared")
    assert (node.dependency_ref.range_tag, node.dependency_ref.range_sha) == ("v1.3.0", "b" * 40)
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.3.0"


def test_a_lock_from_another_replacement_contract_is_never_replayed(tmp_path) -> None:
    """#6797 class C (Copilot :435): the lock row was written while a replacement rule
    routed org/shared to a fork (v1.4.0 there). The rule is gone, so that row is another
    source contract: the ``^1.0.0``/``<1.5`` diamond re-resolves upstream (v1.3.0) and
    never requests the fork's v1.4.0."""
    from types import SimpleNamespace

    _project(tmp_path, "^1.0.0", "<1.5", transitive=True)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared",
            resolved_ref="v1.4.0",
            resolved_commit="f" * 40,
            version="1.4.0",
            constraint="^1.0.0",
            resolved_by="org/other",
            depth=2,
            replacement=SimpleNamespace(rule="fork", requests={}),
        )
    )
    tags = (("v1.3.0", "b"), ("v1.6.0", "d"))

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.6.0", tags),
        reference_resolver=_tag_resolver(tags),
        existing_lockfile=lock,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    node = graph.dependency_tree.get_node("org/shared")
    assert (node.dependency_ref.range_tag, node.dependency_ref.range_sha) == ("v1.3.0", "b" * 40)
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.3.0"


def test_an_unverifiable_literal_queued_after_the_excluding_edge_is_discarded_unseen(
    tmp_path: Path,
) -> None:
    """#6797 class B (Copilot :206): roots org/parent then org/shared ``^1.2.0``;
    org/parent needs ``<1.5`` and shared@v1.9.0 pins its own commit and then a named ref
    that does not exist. The ``<1.5`` edge is seen first, so v1.9.0's pins are discarded
    unseen: their verification failure never refuses the install, and v1.4.2 installs."""
    _manifest(tmp_path / "apm_modules" / "org" / "parent", "parent", ["org/shared#<1.5"])
    _manifest(tmp_path, "consumer", ["org/parent", "org/shared#^1.2.0"])
    tags = (("v1.4.2", "c"), ("v1.9.0", "d"))
    pins = ["org/shared#" + "d" * 40, "org/shared#no-such-ref"]

    def download(dep_ref, modules_dir, parent_chain=""):
        if dep_ref.ref_kind == "semver":
            pick = getattr(dep_ref, "range_pick", None)
            dep_ref.reference = next((t for t, _ in tags if t.lstrip("v") == pick), "v1.9.0")
            path = dep_ref.get_install_path(modules_dir)
            _manifest(
                path, f"shared-{dep_ref.reference}", pins if dep_ref.reference == "v1.9.0" else []
            )
            invalidate_apm_yml_cache_entry(path / "apm.yml")
        return dep_ref.get_install_path(modules_dir)

    refs = _tag_resolver(tags)

    def resolve(dep):
        if dep.reference == "no-such-ref":
            raise ValueError("no such ref")
        return Mock(resolved_commit=dep.reference)

    refs.resolve_git_reference = resolve

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=download,
        reference_resolver=refs,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.4.2"


def test_a_cycle_in_the_selected_graph_refuses(tmp_path) -> None:
    """#6809 Cycles paragraph (#6891, QL): the root declares org/a ``>=1.0.0`` and
    ``v3.0.0``; both admit a@3, the release the range fetched, and a@3 requires a itself.
    The selection holds the cycle, so the install is refused and writes no lock."""
    deps = {
        ("org/a", "v1.0.0"): [],
        ("org/a", "v3.0.0"): ["org/a#>=1.0.0"],
    }

    graph, _passes, _final = _release_graph(tmp_path, ["org/a#>=1.0.0", "org/a#v3.0.0"], deps)

    assert not graph.is_valid()
    assert [ref.cycle_path for ref in graph.circular_dependencies] == [["org/a", "org/a"]]
    assert not (tmp_path / "apm.lock.yaml").exists()


def test_a_cycle_only_in_a_losing_duplicate_no_longer_refuses(tmp_path) -> None:
    """Former named residual (#6797, QL ruling i; #6809 Cycles paragraph), removed by
    #6891: the root declares org/a ``>=1.0.0`` and ``v1.0.0``; a@3, fetched for the range
    edge whose node loses the re-sort to the unfetched literal, requires a itself. The
    literal is now checked against the materialized a@3, which it excludes, so org/a
    re-selects to v1.0.0 before the final pass; that pass never reaches a@3's cycle and
    the install succeeds with the acyclic selection (a@1, no edges)."""
    deps = {
        ("org/a", "v1.0.0"): [],
        ("org/a", "v2.0.0"): [],
        ("org/a", "v3.0.0"): ["org/a#>=1.0.0"],
    }

    graph, passes, final = _release_graph(tmp_path, ["org/a#>=1.0.0", "org/a#v1.0.0"], deps)

    assert graph.is_valid(), graph.resolution_errors
    assert not graph.circular_dependencies
    assert (passes, final) == (2, {"org/a": "v1.0.0"})
    with open(tmp_path / "apm_modules" / "org" / "a" / "RELEASE", encoding="ascii") as fh:
        assert fh.read() == "v1.0.0"


@pytest.mark.parametrize("constraint", [">=1.0.0", ""], ids=["range-row", "literal-row"])
def test_a_literal_first_reselection_with_a_lock_row_installs_the_literal(
    tmp_path, constraint: str
) -> None:
    """#6797 (Copilot immutable_requirements:489): a@3 pins org/c#v1.0.0 and b@3 ranges it;
    the literal excludes the first pick before any range edge is seen, so the
    re-selection decides org/c from the literal alone. A lock row for org/c at the
    literal's release must not be attributed to a range that does not exist (it raised
    IndexError): the install settles on v1.0.0."""
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/c",
            resolved_ref="v1.0.0",
            resolved_commit=_sha("org/c", "v1.0.0"),
            resolved_tag="v1.0.0",
            constraint=constraint,
            version="1.0.0",
        )
    )
    deps: dict = {}
    for tag in ("v1.0.0", "v2.0.0", "v3.0.0"):
        deps[("org/a", tag)] = ["org/c#v1.0.0"]
        deps[("org/b", tag)] = ["org/c#>=1.0.0"]
        deps[("org/c", tag)] = []

    graph, _passes, final = _release_graph(tmp_path, ["org/a#>=1.0.0", "org/b#>=1.0.0"], deps, lock)

    assert graph.is_valid(), graph.resolution_errors
    assert final["org/c"] == "v1.0.0"
    with open(tmp_path / "apm_modules" / "org" / "c" / "RELEASE", encoding="ascii") as fh:
        assert fh.read() == "v1.0.0"  # the materialized org/c is the literal's release


def test_a_moved_tag_never_admits_a_pin_the_fetched_release_does_not_hold(tmp_path) -> None:
    """#6797 class A (Copilot immutable_requirements:347): a single range fetches
    org/x v1.4.0 at C; the tag then moves to D on the remote, and a deeper edge pins D.
    The pin is checked against the commit this install materialized (C), never the tag's
    current remote commit: C is not D, so the pin excludes the selection and the install
    refuses rather than locking C under a pin that names D."""
    moved_to = "d" * 40
    deps = {
        ("org/x", "v1.4.0"): [],
        ("org/p", "v1.0.0"): [f"org/x#{moved_to}"],
    }

    graph, _passes, _final = _release_graph(
        tmp_path,
        ["org/x#>=1.0.0", "org/p#v1.0.0"],
        deps,
        moved={("org/x", "v1.4.0"): moved_to},
    )

    assert not graph.is_valid()
    with open(tmp_path / "apm_modules" / "org" / "x" / "RELEASE", encoding="ascii") as fh:
        assert fh.read() == "v1.4.0"  # what was fetched (C), which the pin on D never holds


def test_a_moved_tag_never_admits_a_pin_through_a_resorted_winner(tmp_path) -> None:
    """#6797 class A (Copilot immutable_requirements:266): org/x v1.4.0 is fetched at C
    and has a child, so a later level re-sorts org/x's nodes and the unresolved commit
    pin on D can win. The fallback recovers the materialized node with its release, and
    the pin is checked against that node's fetched commit (C), never the tag's current
    remote commit (D): the install refuses."""
    moved_to = "d" * 40
    # Both edges at depth 2: the range wins first ('>' sorts before 'd'), downloads and
    # becomes org/x#v1.4.0, which then sorts after the unresolved pin org/x#ddd...
    deps = {
        ("org/x", "v1.4.0"): ["org/y#v1.0.0"],
        ("org/y", "v1.0.0"): [],
        ("org/p1", "v1.0.0"): ["org/x#>=1.0.0"],
        ("org/p2", "v1.0.0"): [f"org/x#{moved_to}"],
    }

    graph, _passes, _final = _release_graph(
        tmp_path,
        ["org/p1#v1.0.0", "org/p2#v1.0.0"],
        deps,
        moved={("org/x", "v1.4.0"): moved_to},
    )

    assert not graph.is_valid()
    with open(tmp_path / "apm_modules" / "org" / "x" / "RELEASE", encoding="ascii") as fh:
        assert fh.read() == "v1.4.0"  # what was fetched (C), which the pin on D never holds


def test_a_resorted_literal_tag_winner_is_checked_against_the_fetched_release(tmp_path) -> None:
    """#6891 (Copilot immutable_requirements:676, follow-up F-6803-resorted-literal-winner,
    pre-existing on main): org/x ``>=1.0.0`` fetches v2.0.0, which has a child, so a later
    level re-sorts and the unfetched ``org/x#v1.0.0`` literal (same depth) wins. The
    check must read the materialized v2.0.0, which the literal excludes, so org/x
    re-selects to v1.0.0; today v2.0.0 stays on disk under the v1.0.0 literal."""
    deps = {
        ("org/x", "v1.0.0"): [],
        ("org/x", "v2.0.0"): ["org/y#v1.0.0"],
        ("org/y", "v1.0.0"): [],
        ("org/p1", "v1.0.0"): ["org/x#>=1.0.0"],
        ("org/p2", "v1.0.0"): ["org/x#v1.0.0"],
    }

    graph, _passes, _final = _release_graph(tmp_path, ["org/p1#v1.0.0", "org/p2#v1.0.0"], deps)

    assert graph.is_valid(), graph.resolution_errors
    with open(tmp_path / "apm_modules" / "org" / "x" / "RELEASE", encoding="ascii") as fh:
        assert fh.read() == "v1.0.0"  # the materialized org/x must be the literal's release


def test_a_literal_only_diamond_on_one_untagged_commit_installs(tmp_path: Path) -> None:
    """#6809 0.1.101 (Copilot :693): org/other and org/parent both pin org/shared to the
    same full commit, which no tag names. An identity reached only by literal
    requirements lists no candidate tags; the agreeing literals select that commit."""
    _project(tmp_path, OLD, OLD, transitive=True)
    refs = Mock()
    refs.list_remote_refs.return_value = []

    graph = APMDependencyResolver(reference_resolver=refs).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    assert not graph.circular_dependencies
    assert not (tmp_path / "apm.lock.yaml").exists()  # resolution alone writes no lock


def test_a_cycle_among_root_declared_identities_refuses_the_install(tmp_path) -> None:
    """#6809 0.1.101 Cycles (Copilot :727): roots org/a and org/b ``>=1.0.0``; a@1 requires
    b and b@1 requires a. No traversal chain repeats an identity (a, b, a->b, b->a), but
    the selected releases' edges form a cycle, so the install is refused."""
    deps = {
        ("org/a", "v1.0.0"): ["org/b#>=1.0.0"],
        ("org/b", "v1.0.0"): ["org/a#>=1.0.0"],
    }

    graph, _passes, _final = _release_graph(tmp_path, ["org/a#>=1.0.0", "org/b#>=1.0.0"], deps)

    assert not graph.is_valid()
    assert [ref.cycle_path for ref in graph.circular_dependencies] == [["org/a", "org/b", "org/a"]]
    assert not (tmp_path / "apm.lock.yaml").exists()


@pytest.mark.parametrize("frozen", [False, True], ids=["install", "frozen"])
def test_a_literal_lock_row_replayed_under_a_range_records_the_tags_version(
    tmp_path: Path, frozen: bool
) -> None:
    """#6803 (Copilot immutable_requirements:524, QL fold): a literal ``v1.5.0`` lock row
    records the package manifest's version (``1.0.0``), not the tag's. Respelled as a
    diamond of ranges (``^1.4.0``, ``<2.0.0``), the locked release is admitted by its tag
    (1.5.0); the pick must carry that version, so the replay materializes v1.5.0 and a
    range lock row never records 1.0.0, which ``^1.4.0`` would reject."""
    modules = tmp_path / "apm_modules" / "org"
    _manifest(modules / "other", "other", ["org/shared#^1.4.0"])
    _manifest(modules / "parent", "parent", ["org/shared#<2.0.0"])
    _manifest(tmp_path, "consumer", ["org/other", "org/parent"])
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared",
            resolved_ref="v1.5.0",
            resolved_commit="d" * 40,
            version="1.0.0",
            resolved_by="org/other",
            depth=2,
        )
    )
    tags = (("v1.4.0", "c"), ("v1.5.0", "d"))

    graph = APMDependencyResolver(
        apm_modules_dir=tmp_path / "apm_modules",
        download_callback=_tag_download("v1.4.0", tags),
        reference_resolver=_tag_resolver(tags),
        existing_lockfile=lock,
        frozen=frozen,
    ).resolve_dependencies(tmp_path)

    assert graph.is_valid(), graph.resolution_errors
    node = graph.dependency_tree.get_node("org/shared")
    assert node.dependency_ref.range_pick == "1.5.0", node.dependency_ref.range_pick
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert yaml.safe_load(shared.read_text(encoding="utf-8"))["name"] == "shared-v1.5.0"
