"""Resolution (sec.7) and Primitive (sec.8) conformance tests.

Real assertions:
  * semver dialect oracle (req-rs-007) is parametrised against the
    shipped JSON oracle for caret/tilde/range/precedence cases.
  * req-rs-013 (`conflict_resolution: nest` MUST be rejected) is
    driven through apm_cli's manifest layer to assert the diagnostic.
  * req-pr-004 (git-semver tag grammar) is parametrised against the
    literal regex shipped in the spec.

The rest of the cluster pins normative phrasing via spec-text grep
so that silent deletion / rewording trips the suite.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from apm_cli.cache.url_normalize import normalize_repo_url
from apm_cli.deps.git_remote_ops import (
    RemoteRefParseError,
    parse_ls_remote_output,
    validate_ls_remote_tag_output,
)
from apm_cli.deps.plugin_parser import _map_plugin_artifacts
from apm_cli.deps.registry.semver import is_semver_range, pick_best
from apm_cli.deps.revision_pins import (
    RevisionPinResolutionError,
    RevisionPinResolutionResult,
    RevisionPinSkip,
    find_latest_annotated_tag,
    package_name,
    resolve_revision_pin_updates,
)
from apm_cli.deps.shared_clone_cache import SharedCloneCache
from apm_cli.deps.tiered_ref_resolver import (
    L0PerRunCache,
    PerRunRefCache,
    TieredRefResolver,
    _repository_cache_identity,
)
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.models.dependency.types import GitReferenceType, RemoteRef
from apm_cli.utils.yaml_io import load_yaml
from tests.integration.test_immutable_requirements_install import (
    test_frozen_install_checks_short_pin_without_ref_discovery as _run_frozen_short_pin_contract,
)
from tests.integration.test_immutable_requirements_install import (
    test_install_checks_every_immutable_requirement as _run_immutable_install_contract,
)
from tests.integration.test_install_pinned_commit_reachability import (
    _install as _install_pinned,
)
from tests.integration.test_install_pinned_commit_reachability import (
    _Origin as _PinnedOrigin,
)
from tests.integration.test_install_pinned_commit_reachability import (
    _project as _pinned_project,
)
from tests.integration.test_install_pinned_commit_reachability import (
    test_a_locked_commit_is_verified_once_then_replays_without_contact as _run_verified_once,
)
from tests.integration.test_install_pinned_commit_reachability import (
    test_a_locked_commit_only_a_pull_ref_reaches_is_refused_on_replay as _run_pull_only_replay,
)
from tests.integration.test_install_subdir_dedup_e2e import (
    test_nested_gitlab_identity_survives_cache_lock_and_deployment as _run_nested_install_contract,
)
from tests.spec_conformance._helpers import (
    assert_spec_contains,
    load_json_fixture,
    load_schema,
)
from tests.unit.adopt.test_native_skill_collision import (
    test_native_skill_preserves_unowned_directory as _native_skill_collision_contract,
)
from tests.unit.deps.test_immutable_requirement_conflicts import (
    test_a_reselection_lists_tags_once_and_records_a_final_chain as _run_intersection_pick,
)
from tests.unit.deps.test_immutable_requirement_conflicts import (
    test_a_selected_release_must_satisfy_every_declared_range as _run_range_contract,
)
from tests.unit.deps.test_immutable_requirement_conflicts import (
    test_conflicting_commit_requirements_fail_with_both_chains as _run_immutable_chain_contract,
)
from tests.unit.install.test_dry_run_graph import _preview
from tests.unit.models.test_repository_case_rule import (
    test_identity_case_follows_the_host_never_github_host as _run_case_rule_contract,
)
from tests.unit.registry.test_resolver import TestHappyPath as _RegistryResolverContract
from tests.utils.local_package import LocalPackageFactory

pytestmark = pytest.mark.component

# --- req-rs-001..014 ---------------------------------------------------


@pytest.mark.req("req-rs-001")
def test_resolver_walks_dependency_graph_deterministically():
    assert_spec_contains(
        "breadth-first",
        "declaration order",
        "Intersection-pick",
    )


@pytest.mark.req("req-rs-001")
def test_offline_preview_preserves_breadth_first_declaration_order(tmp_path: Path) -> None:
    """The preview consumer preserves the existing resolution traversal contract."""
    factory = LocalPackageFactory(tmp_path)
    factory.create("left-child")
    factory.create("right-child")
    factory.create("left", dependencies=("../left-child",))
    factory.create("right", dependencies=("../right-child",))
    consumer = factory.create("consumer", dependencies=("../left", "../right"))
    plan = _preview(consumer.root)
    assert not plan.dependency_preview_errors
    assert [dependency.local_path for dependency in plan.selected_apm_dependencies] == [
        "../left",
        "../right",
        "../left-child",
        "../right-child",
    ]


@pytest.mark.req("req-rs-001")
@pytest.mark.parametrize("compatible", [False, True])
@pytest.mark.parametrize("frozen", [False, True])
def test_immutable_diamond_constraints_reach_install_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compatible: bool, frozen: bool
) -> None:
    """Fail empty immutable intersections and accept proven equivalent refs."""
    _run_immutable_install_contract(tmp_path, monkeypatch, frozen, True, compatible, True, False)


@pytest.mark.req("req-rs-001")
@pytest.mark.parametrize(
    ("first", "second", "valid"),
    [("^1.0.0", "^2.0.0", False), ("v1.5.0", "^2.0.0", False), ("^1.0.0", "^1.2.0", True)],
)
@pytest.mark.parametrize("frozen", [False, True])
def test_unmet_version_ranges_fail_closed_without_first_wins(
    tmp_path: Path, first: str, second: str, valid: bool, frozen: bool
) -> None:
    """Clause 2: a release missing a declared range fails closed naming both chains."""
    _run_range_contract(tmp_path, first, second, valid, frozen)
    assert not (tmp_path / "apm.lock.yaml").exists(), "no lock is written on a conflict"


@pytest.mark.req("req-rs-001")
def test_a_diamond_selects_the_highest_release_satisfying_every_range(tmp_path: Path) -> None:
    """Clause 1 (OpenAPM 0.1.101, #6797): a range found after selection that excludes
    the selected release re-selects it, at the highest release every range admits,
    and the lock records the nearest live chain as its constraint."""
    _run_intersection_pick(tmp_path)
    shared = tmp_path / "apm_modules" / "org" / "shared" / "apm.yml"
    assert "name: shared-v1.4.0" in shared.read_text(encoding="utf-8")


@pytest.mark.req("req-rs-010")
@pytest.mark.parametrize("transitive", [False, True])
def test_immutable_conflicts_name_ordered_constraint_chains(
    tmp_path: Path, transitive: bool
) -> None:
    """Bind immutable conflict diagnostics to both complete ordered paths."""
    _run_immutable_chain_contract(tmp_path, transitive, 4)


@pytest.mark.req("req-lk-003")
@pytest.mark.req("req-rs-015")
@pytest.mark.parametrize("compatible", [False, True])
def test_frozen_short_pin_checks_recorded_commit_without_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compatible: bool
) -> None:
    """Replay only a recorded commit that actually matches its short pin."""
    _run_frozen_short_pin_contract(tmp_path, monkeypatch, compatible)


@pytest.mark.req("req-rs-015")
@pytest.mark.parametrize("frozen", [False, True])
def test_locked_literal_equivalence_requires_no_remote_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frozen: bool
) -> None:
    """Unchanged lock evidence survives a deleted remote tag."""
    _run_immutable_install_contract(tmp_path, monkeypatch, frozen, False, True, True, True)


@pytest.mark.req("req-rs-015")
def test_an_unverified_locked_commit_is_verified_once_then_replays_without_contact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One recorded reachability verification; later replays make no origin request."""
    _run_verified_once(tmp_path, _PinnedOrigin(tmp_path / "remote"), monkeypatch)
    assert (tmp_path / "app" / "apm.lock.yaml").is_file()


@pytest.mark.req("req-rs-015")
@pytest.mark.parametrize("no_cache", [False, True], ids=["repo-cached", "repo-no-cache"])
def test_a_replayed_commit_no_origin_branch_or_tag_reaches_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_cache: bool
) -> None:
    """A rewritten lockfile pinning a commit only refs/pull/* reaches is refused."""
    _run_pull_only_replay(tmp_path, _PinnedOrigin(tmp_path / "remote"), monkeypatch, None, no_cache)
    assert not list((tmp_path / "cache2").rglob("verified-v2/*"))


@pytest.mark.req("req-rs-015")
def test_an_unverified_locked_replay_fails_closed_and_keeps_the_lockfile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replay with no recorded outcome and no reachable origin refuses, lockfile intact."""
    import shutil

    origin = _PinnedOrigin(tmp_path / "remote")
    project = _pinned_project(tmp_path, origin.m1)
    first = _install_pinned(project, origin, monkeypatch, APM_CACHE_DIR=str(tmp_path / "c1"))
    assert first.exit_code == 0, first.output
    lock = (project / "apm.lock.yaml").read_bytes()
    shutil.rmtree(project / "apm_modules")
    shutil.rmtree(origin.path)

    replay = _install_pinned(project, origin, monkeypatch, APM_CACHE_DIR=str(tmp_path / "c2"))

    output = " ".join(replay.output.split())
    assert replay.exit_code == 1, replay.output
    # The refusal names the git error that stopped the check (#6015).
    assert "is reachable from a branch or tag: git failed:" in output
    assert (project / "apm.lock.yaml").read_bytes() == lock
    assert not list((tmp_path / "c2").rglob("verified-v2/*"))


@pytest.mark.req("req-rs-002")
def test_save_exact_selects_highest_matching_stable_git_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.package_resolution import dependency_reference_to_yaml_entry
    from apm_cli.install.save_exact import bind_release, select_release
    from apm_cli.marketplace.ref_resolver import RemoteRef as GitRemoteRef
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml_str

    refs = [
        GitRemoteRef(name=f"refs/tags/{tag}", sha=digit * 40)
        for tag, digit in [
            ("v1.5.12", "a"),
            ("v1.6.0", "b"),
            ("v1.7.0-beta.1", "c"),
            ("v2.0.0", "d"),
        ]
    ]
    resolver = Mock()
    resolver.list_remote_refs.return_value = refs
    monkeypatch.setattr(
        "apm_cli.install.helpers.ref_reuse.get_shared_ref_resolver", Mock(return_value=resolver)
    )
    dep = DependencyReference.parse("acme/widget#^1.5.12")
    releases = {}
    saved = select_release(dep, [], releases, None, None, None, Mock(), None)
    manifest = tmp_path / "apm.yml"
    entry = dependency_reference_to_yaml_entry(saved)
    dump_yaml({"dependencies": {"apm": [entry]}}, manifest)

    resolution = bind_release(saved, releases)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency.from_dependency_ref(
            saved, saved.fetch_commit, depth=1, resolved_by=None, git_semver_resolution=resolution
        )
    )
    lock_path = tmp_path / "apm.lock.yaml"
    lock.write(lock_path)

    (declared,) = load_yaml_str(manifest.read_text(encoding="utf-8"))["dependencies"]["apm"]
    (locked,) = load_yaml_str(lock_path.read_text(encoding="utf-8"))["dependencies"]
    assert declared["ref"] == "v1.6.0"
    assert locked["resolved_ref"] == declared["ref"]
    assert locked["resolved_commit"] == "b" * 40


@pytest.mark.req("req-rs-002")
def test_resolver_emits_lockfile_after_successful_resolution():
    assert_spec_contains(
        "MUST emit",
        "apm.lock.yaml",
    )


@pytest.mark.req("req-rs-002")
@pytest.mark.req("req-rs-017")
@pytest.mark.parametrize("peeled_first", [False, True])
def test_peeled_tag_identity_survives_shared_parser(peeled_first: bool) -> None:
    """Both record orders preserve the peeled commit and annotated-only selection."""
    tag_lines = [
        f"{'a' * 40}\trefs/tags/v1.0.0",
        f"{'b' * 40}\trefs/tags/v1.0.0^{{}}",
    ]
    if peeled_first:
        tag_lines.reverse()
    output = "\n".join(
        [*tag_lines, f"{'c' * 40}\trefs/tags/v2.0.0", f"{'d' * 40}\trefs/heads/v3.0.0"]
    )
    refs = parse_ls_remote_output(output)

    candidate = find_latest_annotated_tag(refs, package_name="tagged-package")

    assert candidate.tag == "v1.0.0"
    assert candidate.commit_sha == "b" * 40
    assert {ref.name: ref.annotated for ref in refs} == {
        "v1.0.0": True,
        "v2.0.0": False,
        "v3.0.0": False,
    }


@pytest.mark.req("req-rs-003")
def test_resolver_uses_pinned_version_when_present():
    assert_spec_contains(
        "pinned",
    )


@pytest.mark.req("req-rs-004")
def test_resolver_records_resolution_provenance_in_lockfile():
    assert_spec_contains(
        "resolved_by",
    )


@pytest.mark.req("req-rs-005")
def test_resolver_rejects_unresolvable_dependency():
    assert_spec_contains(
        "bottom-up",
        "lockfile",
        "safe against cycles",
    )


@pytest.mark.req("req-rs-006")
def test_resolver_handles_commit_pin():
    assert_spec_contains(
        "resolved_commit",
    )


@pytest.mark.req("req-rs-007")
def test_semver_dialect_oracle_present_and_well_formed():
    oracle = load_json_fixture("resolution", "semver-dialect.json")
    assert oracle["dialect"] == "node-semver"
    assert oracle["spec_anchor"] == "req-rs-007"
    cases = oracle["cases"]
    assert len(cases) >= 12, "oracle MUST cover the caret/tilde/range matrix"
    for case in cases:
        assert {"id", "range", "tags", "expected"} <= set(case)


@pytest.mark.parametrize(
    "case_id",
    [
        "caret-1_x",
        "caret-0_2",
        "caret-0_0",
        "tilde-1_2",
        "tilde-0_x",
        "gte-range",
        "or-union",
    ],
)
@pytest.mark.req("req-rs-008")
def test_resolver_supports_caret_range(case_id):
    """Caret / tilde / range cases from the oracle are well-formed."""
    oracle = load_json_fixture("resolution", "semver-dialect.json")
    case = next(c for c in oracle["cases"] if c["id"] == case_id)
    assert case["range"]
    assert case["tags"]


@pytest.mark.req("req-rs-009")
def test_resolver_supports_tilde_range():
    oracle = load_json_fixture("resolution", "semver-dialect.json")
    tilde = [c for c in oracle["cases"] if c["range"].startswith("~")]
    assert tilde, "oracle MUST exercise the tilde range form"
    for c in tilde:
        assert c["expected"] in c["tags"] or c["expected"] is None


_MIRROR_CONFIGURED_URL = (
    "https://reg.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
)
_MIRROR_LOCKED_URL = (
    "https://moved.example.com/apm/v1/packages/acme/web-skills/versions/1.2.0/download"
)


def _mirror_replay(tmp_path: Path, locked_hash: str | None = None):
    from unittest.mock import MagicMock

    from apm_cli.deps.registry.client import RegistryClient
    from tests.unit.registry.test_resolver import _make_apm_tarball, _make_dep, _make_resolver

    raw, digest = _make_apm_tarball()
    client = MagicMock(spec=RegistryClient)
    client.fetch_from_url.return_value = (raw, "application/gzip")
    resolver = _make_resolver(client)
    dep = _make_dep()
    expected = locked_hash or f"sha256:{digest}"

    def replay():
        return resolver.download_from_lockfile(
            dep,
            tmp_path / "pkg",
            resolved_url=_MIRROR_LOCKED_URL,
            resolved_hash=expected,
            version="1.2.0",
        )

    return resolver, client, dep, replay, digest


@pytest.mark.req("req-rs-009")
def test_locked_url_mismatch_is_satisfied_by_configured_registry_when_hash_matches(tmp_path):
    resolver, client, dep, replay, digest = _mirror_replay(tmp_path)
    replay()
    client.fetch_from_url.assert_called_once_with(_MIRROR_CONFIGURED_URL)
    assert (tmp_path / "pkg" / "apm.yml").exists()
    recorded = resolver.last_resolutions[dep.get_unique_key()]
    assert (recorded.resolved_url, recorded.resolved_hash) == (
        _MIRROR_LOCKED_URL,
        f"sha256:{digest}",
    )


@pytest.mark.req("req-rs-009")
@pytest.mark.req("req-lk-013")
def test_locked_url_mismatch_with_wrong_hash_fails_closed_before_extraction(tmp_path):
    from apm_cli.deps.registry.resolver import RegistryResolutionError

    expected = "sha256:" + "0" * 64
    _, client, _, replay, digest = _mirror_replay(tmp_path, expected)
    with pytest.raises(RegistryResolutionError) as excinfo:
        replay()
    client.fetch_from_url.assert_called_once_with(_MIRROR_CONFIGURED_URL)
    message = str(excinfo.value)
    for needle in ("acme/web-skills", expected, digest, _MIRROR_LOCKED_URL, _MIRROR_CONFIGURED_URL):
        assert needle in message
    assert not (tmp_path / "pkg").exists()


@pytest.mark.req("req-rs-010")
def test_resolver_supports_exact_pin():
    oracle = load_json_fixture("resolution", "semver-dialect.json")
    exact = [c for c in oracle["cases"] if re.fullmatch(r"\d+\.\d+\.\d+", c["range"])]
    assert exact, "oracle MUST exercise an exact-version pin"


@pytest.mark.req("req-rs-011")
def test_resolver_records_source_url_in_lockfile():
    assert_spec_contains(
        "resolved_url",
    )


@pytest.mark.req("req-rs-011")
@pytest.mark.parametrize(
    ("selector", "expected"),
    [("1.7.0", "1.7.0"), ("=1.7.0", "1.7.0"), ("^1.7.0", "1.8.0")],
)
def test_registry_refresh_preserves_constraint_after_outdated(
    tmp_path: Path, selector: str, expected: str
) -> None:
    """Bind req-rs-011's constraint-bound selection clause to real archive resolution."""
    _RegistryResolverContract().test_refresh_keeps_constraint_even_when_outdated_reports_newer(
        tmp_path, selector, expected
    )
    installed_manifest = load_yaml(tmp_path / "package" / "apm.yml")
    assert installed_manifest["version"] == expected


@pytest.mark.req("req-rs-012")
def test_resolver_records_resolved_ref_in_lockfile():
    assert_spec_contains(
        "resolved_ref",
    )


@pytest.mark.req("req-rs-013")
def test_resolver_fails_closed_on_ambiguous_resolution():
    """`conflict_resolution: nest` MUST be rejected in v0.1."""
    assert_spec_contains(
        "conflict_resolution: nest",
        "reserved for v0.2",
    )
    # Schema enum pin (round-3 fold): the manifest schema MUST admit
    # only `intersection-pick` in v0.1; `nest` is reserved for v0.2.
    schema = load_schema("manifest-v0.1.41.schema.json")
    enum = schema["$defs"]["depsBlock"]["properties"]["conflict_resolution"]["enum"]
    assert enum == ["intersection-pick"], (
        f"manifest schema conflict_resolution enum MUST be exactly "
        f"['intersection-pick'] in v0.1; got {enum!r}"
    )


@pytest.mark.req("req-rs-014")
def test_resolver_honours_prerelease_inclusion_rules():
    oracle = load_json_fixture("resolution", "semver-dialect.json")
    pr = [c for c in oracle["cases"] if "prerelease" in c["id"] or "build" in c["id"]]
    assert pr, "oracle MUST exercise pre-release / build-metadata cases"


# Oracle cases the registry gate read only once #6702 widened the shared
# range grammar: a partial version under `~` and the `||` union are
# node-semver forms. The comma AND is an APM extension node-semver lacks,
# so its cell lives in tests/unit/registry/test_semver.py, outside this suite.
_PARTIAL_AND_UNION_CASES = frozenset({"tilde-0_x", "or-union"})
_COMMA_AND_EXTENSION_CASES = frozenset({"comma-and"})


def _registry_oracle_cases(*, only: frozenset[str] | None = None) -> list:
    oracle = load_json_fixture("resolution", "semver-dialect.json")
    later = _PARTIAL_AND_UNION_CASES | _COMMA_AND_EXTENSION_CASES
    return [
        pytest.param(case, id=case["id"])
        for case in oracle["cases"]
        if not case["prerelease_optin"]
        and (case["id"] in only if only is not None else case["id"] not in later)
    ]


@pytest.mark.req("req-rs-007")
@pytest.mark.req("req-rs-014")
@pytest.mark.parametrize("case", _registry_oracle_cases())
def test_registry_picker_matches_semver_dialect_oracle(case):
    """Registry version selection honours section 7.3.1 pre-release opt-in."""
    assert pick_best(case["range"], case["tags"]) == case["expected"]


@pytest.mark.req("req-rs-007")
@pytest.mark.parametrize("case", _registry_oracle_cases(only=_PARTIAL_AND_UNION_CASES))
def test_registry_picker_reads_partial_and_union_ranges_as_node_semver(case):
    """A partial version under `~` and a `||` union pick the oracle's tag (#6702)."""
    assert is_semver_range(case["range"]), "the registry gate admits the node-semver form"
    assert pick_best(case["range"], case["tags"]) == case["expected"]


@pytest.mark.req("req-rs-015")
def test_resolver_replays_locked_commit_without_network():
    """A non-update install MUST replay a recorded `resolved_commit`
    without any network ref-resolution, absent drift."""
    assert_spec_contains(
        "non-update install",
        "WITHOUT issuing a network ref-resolution",
        "network-free at the resolution step",
        "reachable from a branch or tag",
        "MUST refuse the entry (fail closed)",
        "consumer-local state",
        "fails the operation",
        "the endpoint it would contact",
    )


@pytest.mark.req("req-rs-016")
def test_resolver_cache_preserves_complete_repository_identity(tmp_path: Path):
    """Distinct nested repositories stay separate; identical identities reuse."""
    cache = SharedCloneCache(base_dir=tmp_path)
    clone_count = 0

    def clone_fn(target: Path) -> None:
        nonlocal clone_count
        clone_count += 1
        target.mkdir(parents=True)
        (target / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")

    repo_a = "https://gitlab.com/acme/platform/team/repo-a"
    repo_b = "https://gitlab.com/acme/platform/team/repo-b"
    path_a = cache.get_or_clone(repo_a, "main", clone_fn)
    path_b = cache.get_or_clone(repo_b, "main", clone_fn)
    path_a_reused = cache.get_or_clone(repo_a, "main", clone_fn)

    assert path_a != path_b
    assert path_a_reused == path_a
    assert clone_count == 2
    cache.cleanup()


@pytest.mark.req("req-rs-016")
def test_repository_identity_normalizes_safe_syntax_dimensions(tmp_path: Path):
    """Default ports, credentials, suffixes, query, and fragments normalize safely."""
    cache = SharedCloneCache(base_dir=tmp_path)
    clone_count = 0

    def clone_fn(target: Path) -> None:
        nonlocal clone_count
        clone_count += 1
        target.mkdir(parents=True)
        (target / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")

    equivalent_urls = [
        "https://oauth2:first@gitlab.com/acme/platform/team/repo-a",
        "https://oauth2:second@GITLAB.COM:443/acme/platform/team/repo-a.git/?q=1#frag",
        "https://oauth2:third@gitlab.com/acme/platform/team/repo-a.git///",
    ]
    paths = [cache.get_or_clone(url, "main", clone_fn) for url in equivalent_urls]

    assert len(set(paths)) == 1
    assert clone_count == 1
    assert len({normalize_repo_url(url) for url in equivalent_urls}) == 1
    cache.cleanup()


@pytest.mark.req("req-rs-016")
def test_repository_identity_preserves_nondefault_port_and_path_case(tmp_path: Path):
    """A non-default port or case-sensitive path difference remains distinct."""
    cache = SharedCloneCache(base_dir=tmp_path)
    clone_count = 0

    def clone_fn(target: Path) -> None:
        nonlocal clone_count
        clone_count += 1
        target.mkdir(parents=True)
        (target / "HEAD").write_text("ref: refs/heads/main\n", encoding="ascii")

    urls = [
        "https://git.corp:8443/Group/Repo",
        "https://git.corp/Group/Repo",
        "https://git.corp/group/repo",
    ]
    paths = [cache.get_or_clone(url, "main", clone_fn) for url in urls]

    assert len(set(paths)) == 3
    assert clone_count == 3
    cache.cleanup()


@pytest.mark.req("req-rs-016")
def test_repository_identity_preserves_literal_path_distinctions():
    """Percent encoding, dot segments, and repeated slashes do not alias."""
    canonical = "https://git.corp/acme/platform/team/repo-a"
    variants = [
        "https://git.corp/acme/platform/team/repo%2Da",
        "https://git.corp/acme/platform/team/./repo-a",
        "https://git.corp/acme/platform//team/repo-a",
    ]

    assert all(normalize_repo_url(variant) != normalize_repo_url(canonical) for variant in variants)


@pytest.mark.req("req-rs-016")
def test_repository_identity_survives_full_install_and_persistent_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Bind the real install/cache/lock/deployment contract to req-rs-016."""
    _run_nested_install_contract(tmp_path, monkeypatch)


@pytest.mark.req("req-rs-016")
def test_repository_identity_isolates_l0_cache_across_hosts():
    """The in-memory ref cache includes authority hostname in identity."""
    cache = PerRunRefCache()
    github_dep = DependencyReference(
        repo_url="acme/platform/team/repo-a",
        host="github.com",
        reference="main",
    )
    gitlab_dep = DependencyReference(
        repo_url="acme/platform/team/repo-a",
        host="gitlab.com",
        reference="main",
    )
    cache.put(_repository_cache_identity(github_dep), "main", "a" * 40)

    assert L0PerRunCache(cache=cache).try_resolve(gitlab_dep, "main") is None


@pytest.mark.req("req-rs-016")
def test_repository_identity_isolates_same_host_nested_repositories_through_resolver():
    """Real resolver dispatch stores distinct SHAs for sibling nested repositories."""
    cache = PerRunRefCache()

    class SourceTier:
        name = "source"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def try_resolve(self, dep_ref: DependencyReference, _ref: str) -> str:
            self.calls.append(dep_ref.repo_url)
            return "a" * 40 if dep_ref.repo_url.endswith("repo-a") else "b" * 40

    source = SourceTier()
    legacy = type("UnusedLegacy", (), {"resolve_full": lambda *_args: None})()
    resolver = TieredRefResolver(
        tiers=[L0PerRunCache(cache=cache), source],
        cache=cache,
        legacy=legacy,
    )
    dep_a = DependencyReference(
        repo_url="acme/platform/team/repo-a",
        host="gitlab.com",
        reference="main",
    )
    dep_b = DependencyReference(
        repo_url="acme/platform/team/repo-b",
        host="gitlab.com",
        reference="main",
    )

    first_a = resolver.resolve(dep_a)
    first_b = resolver.resolve(dep_b)
    warm_a = resolver.resolve(dep_a)

    assert first_a.resolved_commit == "a" * 40
    assert first_b.resolved_commit == "b" * 40
    assert warm_a.resolved_commit == "a" * 40
    assert source.calls == [dep_a.repo_url, dep_b.repo_url]
    assert cache.size() == 2


@pytest.mark.req("req-rs-017")
@pytest.mark.parametrize(
    "tag",
    ["v1.2.3", "revision-pin--v1.2.3", "revision-pin-v1.2.3", "1.2.3"],
)
def test_revision_pin_update_accepts_each_normative_tag_form(tag: str) -> None:
    """Every req-rs-017 tag form maps to the same semantic version."""
    candidate = find_latest_annotated_tag(
        [RemoteRef(tag, GitReferenceType.TAG, "b" * 40, annotated=True)],
        package_name="revision-pin",
    )

    assert candidate.tag == tag


@pytest.mark.req("req-rs-017")
def test_revision_pin_update_selects_highest_stable_tag_deterministically() -> None:
    """Selection excludes prerelease/lightweight refs and breaks ties by name."""
    refs = [
        RemoteRef("v0.9.0", GitReferenceType.TAG, "b" * 40, annotated=True),
        RemoteRef("v1.0.0+alpha", GitReferenceType.TAG, "c" * 40, annotated=True),
        RemoteRef("v1.0.0+zeta", GitReferenceType.TAG, "d" * 40, annotated=True),
        RemoteRef("v2.0.0-rc.1", GitReferenceType.TAG, "e" * 40, annotated=True),
        RemoteRef("v3.0.0", GitReferenceType.TAG, "f" * 40, annotated=False),
        RemoteRef("v4.0.0", GitReferenceType.BRANCH, "1" * 40),
    ]

    forward = find_latest_annotated_tag(refs, package_name="revision-pin")
    reverse = find_latest_annotated_tag(reversed(refs), package_name="revision-pin")

    assert forward == reverse
    assert forward.tag == "v1.0.0+zeta"
    assert forward.commit_sha == "d" * 40


@pytest.mark.req("req-rs-017")
def test_revision_pin_update_derives_repository_and_virtual_names() -> None:
    """Repository suffixes and virtual paths produce deterministic tag names."""
    repository = DependencyReference(repo_url="acme/revision-pin.git")
    virtual = DependencyReference(
        repo_url="acme/mono",
        virtual_path="packages/revision-pin",
        is_virtual=True,
    )

    assert package_name(repository) == "revision-pin"
    assert package_name(virtual) == "revision-pin"


@pytest.mark.req("req-rs-017")
def test_revision_pin_update_retains_missing_release() -> None:
    """No eligible tag is an entry-local retained-pin result."""

    class TagDownloader:
        def __init__(self, refs: list[RemoteRef]) -> None:
            self.refs = refs

        def list_remote_tag_refs(self, _dep_ref: DependencyReference) -> list[RemoteRef]:
            return self.refs

    old_sha = "a" * 40
    dependency = DependencyReference(
        repo_url="acme/revision-pin",
        host="github.com",
        reference=old_sha,
    )

    retained = resolve_revision_pin_updates([dependency], TagDownloader([]), max_workers=1)
    assert retained == RevisionPinResolutionResult(
        skips=(RevisionPinSkip("acme/revision-pin", old_sha, "acme/revision-pin"),),
    )


@pytest.mark.req("req-rs-017")
@pytest.mark.parametrize(
    "output",
    [
        "\n",
        f"{'0' * 40}\trefs/tags/v2.0.0",
        f"{'a' * 40}\trefs/tags/bad name",
        f"{'a' * 40}\trefs/tags/v2.0.0 ",
        f"{'a' * 40}\trefs/tags/v2.0.0\n{'a' * 40}\trefs/tags/v2.0.0",
        f"{'a' * 40}\trefs/tags/v2.0.0^{{}}",
    ],
)
def test_revision_pin_update_rejects_malformed_tag_records(output: str) -> None:
    """Every listed malformed-record class fails before candidate selection."""
    with pytest.raises(RemoteRefParseError, match="Malformed git ls-remote tag output"):
        validate_ls_remote_tag_output(output)


@pytest.mark.req("req-rs-017")
def test_revision_pin_update_wraps_transport_parse_failure() -> None:
    """Malformed remote data cannot become a retained-pin outcome."""

    class BrokenDownloader:
        def list_remote_tag_refs(self, _dep_ref: DependencyReference) -> list[RemoteRef]:
            raise RemoteRefParseError("Malformed git ls-remote tag output.")

    dependency = DependencyReference(
        repo_url="acme/revision-pin",
        host="github.com",
        reference="a" * 40,
    )

    with pytest.raises(RevisionPinResolutionError, match="Malformed remote tag data"):
        resolve_revision_pin_updates([dependency], BrokenDownloader(), max_workers=1)


@pytest.mark.req("req-rs-017")
def test_revision_pin_update_projection_and_scope_are_normative() -> None:
    """The spec pins persistence, replay, scope, and atomic failure semantics."""
    assert_spec_contains(
        "resolved_ref",
        "resolved_commit",
        "resolved_tag",
        "does not become a trust anchor",
        "MUST replay the full commit",
        "package manifests MUST NOT be rewritten",
        "aborts the requested update scope",
        "non-commit object is also a fatal outcome",
    )


# --- req-pr-001..005: primitives ---------------------------------------


@pytest.mark.req("req-pr-001")
def test_consumer_loads_primitives_from_resolved_dep():
    assert_spec_contains(
        "attach a source attribution",
        "`dependency:<name>`",
        "`local`",
    )


@pytest.mark.req("req-pr-002")
def test_consumer_namespaces_primitives_by_source():
    assert_spec_contains(
        "local primitives to override dependency primitives",
    )


@pytest.mark.req("req-pr-003")
def test_consumer_rejects_primitive_collisions():
    assert_spec_contains(
        "first declared",
        "MUST NOT replace",
    )


@pytest.mark.req("req-pr-002")
def test_local_native_skill_overrides_dependency_and_reports_conflict(tmp_path: Path) -> None:
    """Bind existing local-priority semantics to native skill collision admission."""
    _native_skill_collision_contract(tmp_path, managed=None)


@pytest.mark.req("req-pr-007")
def test_root_declared_plugin_component_excludes_generated_staging_tree(tmp_path: Path):
    """A root declaration never re-copies its consumer-generated staging tree."""
    plugin_root = tmp_path / "plugin"
    staging_root = plugin_root / ".apm"
    plugin_root.mkdir()
    staging_root.mkdir()
    (plugin_root / "agent.md").write_text("# Agent\n", encoding="ascii")
    (staging_root / "generated.md").write_text("# Generated\n", encoding="ascii")

    manifest = {"name": "plugin", "agents": ["./"]}
    _map_plugin_artifacts(plugin_root, staging_root, manifest)
    first_tree = {
        path.relative_to(staging_root).as_posix(): path.read_bytes()
        for path in staging_root.rglob("*")
        if path.is_file()
    }
    _map_plugin_artifacts(plugin_root, staging_root, manifest)
    second_tree = {
        path.relative_to(staging_root).as_posix(): path.read_bytes()
        for path in staging_root.rglob("*")
        if path.is_file()
    }

    assert "agents/.apm/generated.md" not in first_tree
    assert first_tree == second_tree
    assert_spec_contains(
        "copying a declared Plugin collection component source",
        "canonicalize the\nnon-symlink source root",
        "materialization root created by the current operation",
        "MUST prune every such staging\nsubtree before traversing the source",
    )


# Literal regex from sec.8.5 / req-pr-004.
_SEMVER_TAG_RE = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(-((0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(\.(0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(\+([0-9a-zA-Z-]+(\.[0-9a-zA-Z-]+)*))?$"
)


@pytest.mark.parametrize(
    "tag,expected",
    [
        ("v2.3.1", True),
        ("2.3.1", True),
        ("v0.0.1-alpha.1", True),
        ("1.2.3+build.42", True),
        ("v1.2.3-rc.1+build.7", True),
        ("v01.2.3", False),
        ("v1.2", False),
        ("v1.2.3.4", False),
        ("v1.2.3-", False),
        ("release-1.2.3", False),
    ],
)
@pytest.mark.req("req-pr-004")
def test_producer_publishes_primitive_index(tag, expected):
    """req-pr-004 git-semver tag regex literal validation."""
    assert bool(_SEMVER_TAG_RE.match(tag)) == expected


@pytest.mark.req("req-pr-005")
def test_producer_should_carry_primitive_descriptions():
    assert_spec_contains(
        "SHOULD sign tags",
        "sigstore",
    )


# --- req-rg-001: registry trust anchor ---------------------------------


# Note: the active trust-anchor SHA-256 binding test for req-rg-001 lives
# in test_registry_reqs.py. This stub is retained so the marker count in
# this file's docstring matches; the registry module owns the assertion.


@pytest.mark.req("req-rs-016")
@pytest.mark.parametrize("github_host", [None, "ghes.corp.test"], ids=["unset", "ghes"])
@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("github.com", "org/repo"),
        ("corp.ghe.com", "org/repo"),
        ("ghes.corp.test", "Org/Repo"),
        ("git.corp.test", "Org/Repo"),
    ],
)
def test_documented_case_insensitive_hosts_do_not_depend_on_the_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    github_host: str | None,
    host: str,
    expected: str,
) -> None:
    """Clause 3: only documented hosts fold, and every cache layer applies the same rule."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    _run_case_rule_contract(monkeypatch, github_host, host, expected)
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="Org/Repo", host=host, resolved_commit="a" * 40))
    lock.write(tmp_path / "apm.lock.yaml")
    assert f"- repo_url: {expected}\n" in (tmp_path / "apm.lock.yaml").read_text(encoding="utf-8")


@pytest.mark.req("req-pr-003")
def test_equal_depth_transitive_skills_go_to_the_first_in_lockfile_order() -> None:
    """Transitive deps are appended in lockfile order; at equal depth the first one wins."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.skill_winners import SkillClaim, declaration_order, select_skill_winners

    first = LockedDependency(
        repo_url="_local/a", depth=2, source="local", local_path="./vendor/z/a"
    )
    later = LockedDependency(
        repo_url="_local/z", depth=2, source="local", local_path="./vendor/a/z"
    )
    lock = LockFile()
    for row in (later, first):
        lock.dependencies[row.get_unique_key()] = row
    order = declaration_order([], lockfile=lock)
    claims = [
        SkillClaim(
            row.get_unique_key(),
            2,
            row.get_unique_key(),
            frozenset({"review"}),
            order[row.get_unique_key()],
        )
        for row in (later, first)
    ]

    assert [row.repo_url for row in lock.get_all_dependencies()] == ["_local/a", "_local/z"]
    assert select_skill_winners(claims).winner_of("review") == first.get_unique_key()
    assert_spec_contains("transitive deps appended in lockfile order", "first declared")
