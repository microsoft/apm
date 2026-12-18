"""Retained patch preparation stays isolated from deployment."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile, records_framed_content_hashes
from apm_cli.install.context import InstallContext
from apm_cli.install.errors import DirectDependencyError
from apm_cli.install.patch_preparation import (
    PatchIntent,
    guard_patch_admission,
    load_patch_intents,
    prepare_patch_batch,
    selected_patch_keys,
)
from apm_cli.install.sources import CachedDependencySource, FreshDependencySource, Materialization
from apm_cli.models.apm_package import APMPackage, PackageInfo
from apm_cli.models.dependency import DependencyReference
from apm_cli.models.dependency.types import GitReferenceType, ResolvedReference
from apm_cli.models.validation import PackageType
from apm_cli.policy.discovery import _policy_to_dict
from apm_cli.policy.parser import load_policy
from apm_cli.policy.policy_checks import run_dependency_policy_checks
from apm_cli.utils.content_hash import compute_native_bundle_hash, compute_package_hash

pytestmark = pytest.mark.component("install")

_PATCH = b"--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-old\n+new\n"
_COMMIT = "a" * 40


def _intent(data: bytes = _PATCH) -> PatchIntent:
    return PatchIntent("patches/rules.patch", data, f"sha256:{hashlib.sha256(data).hexdigest()}")


def _materialization(
    ctx: InstallContext, root: Path, key: str, *, fresh: bool
) -> tuple[CachedDependencySource | FreshDependencySource, Materialization]:
    root.mkdir(parents=True)
    (root / "rules.md").write_bytes(b"old\n")
    dep = DependencyReference.parse(key)
    ctx.deps_to_install.append(dep)
    pin = ResolvedReference("main", GitReferenceType.COMMIT, _COMMIT)
    package = APMPackage(name="package", version="1.0.0", package_path=root)
    info = PackageInfo(package, root, resolved_reference=pin, dependency_ref=dep)
    locked = ctx.existing_lockfile
    framed = records_framed_content_hashes(locked)
    content_hash = compute_package_hash(root, framed=framed)
    ctx.package_hashes[key] = content_hash
    ctx.package_framed_hashes[key] = compute_package_hash(root)
    if fresh:
        source = FreshDependencySource(ctx, dep, root, key, pin, None, False)
    else:
        assert locked is not None
        row = LockedDependency(repo_url=key, resolved_commit=_COMMIT, content_hash=content_hash)
        locked.add_dependency(row)
        source = CachedDependencySource(ctx, dep, root, key, pin, row)
    return source, Materialization(info, root, key)


@pytest.mark.parametrize("fresh", [False, True], ids=["cached", "fresh"])
def test_prepare_selected_package_with_verified_upstream(tmp_path: Path, fresh: bool) -> None:
    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path, existing_lockfile=LockFile())
    ctx.patch_intents = {"owner/one": _intent(), "owner/not-selected": _intent()}
    source, materialization = _materialization(ctx, tmp_path / "upstream", "owner/one", fresh=fresh)
    original = ctx.package_hashes.copy()
    assert selected_patch_keys(ctx) == {"owner/one"}
    with prepare_patch_batch(ctx, [(source, materialization)]) as prepared:
        _, effective = prepared[0]
        assert effective.package_info is not None
        assert effective.package_info.install_path == effective.install_path
        evidence = effective.patch_evidence
        assert evidence is not None
        assert evidence.record.hash == ctx.patch_intents["owner/one"].digest
        assert evidence.record.image_hash == compute_native_bundle_hash(effective.install_path)
        assert evidence.upstream_content_hash == original["owner/one"]
        assert (effective.install_path / "rules.md").read_bytes() == b"new\n"
        assert (materialization.install_path / "rules.md").read_bytes() == b"old\n"
    assert not effective.install_path.exists()
    assert ctx.package_hashes == original


def test_later_package_failure_cleans_first_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install import patch_image

    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    first = _materialization(ctx, tmp_path / "one", "owner/one", fresh=True)
    second = _materialization(ctx, tmp_path / "two", "owner/two", fresh=True)
    ctx.patch_intents = {
        "owner/one": _intent(),
        "owner/two": _intent(_PATCH.replace(b"-old", b"-mismatch")),
    }
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setattr(patch_image, "gettempdir", lambda: str(private))
    with pytest.raises(DirectDependencyError, match=r"owner/two.*preimage"):
        with prepare_patch_batch(ctx, [first, second]):
            pytest.fail("partial batch exposed")
    assert list(private.iterdir()) == []
    assert (first[1].install_path / "rules.md").read_bytes() == b"old\n"


def test_root_snapshot_ignores_dependency_and_deploy_manifests(tmp_path: Path) -> None:
    source = tmp_path / "source"
    deploy = tmp_path / "deploy"
    dependency = deploy / "apm_modules" / "owner" / "one"
    source.mkdir()
    dependency.mkdir(parents=True)
    (deploy / "apm.yml").write_text("patches: invalid", encoding="utf-8")
    (dependency / "apm.yml").write_text("patches: invalid", encoding="utf-8")
    (source / "apm.yml").write_text("name: test\nversion: 1.0.0\n", encoding="utf-8")
    assert not load_patch_intents(source)
    with (source / "apm.yml").open("a", encoding="utf-8") as manifest:
        manifest.write(
            "dependencies: {apm: [owner/one]}\npatches: [{package: owner/one, path: rules.patch}]\n"
        )
    artifact = source / "rules.patch"
    artifact.write_bytes(_PATCH)
    intents = load_patch_intents(source)
    artifact.write_bytes(b"changed after snapshot")
    assert intents["owner/one"].artifact == _PATCH


def test_existing_executable_grant_does_not_admit_patched_bytes(tmp_path: Path) -> None:
    from apm_cli.security.executables import build_exec_trust_context

    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path, frozen=True)
    source, materialization = _materialization(ctx, tmp_path / "one", "owner/one", fresh=True)
    hook = b'--- /dev/null\n+++ b/.apm/hooks/hooks.json\n@@ -0,0 +1 @@\n+{"hooks": {}}\n'
    ctx.patch_intents = {source.dep_key: _intent(hook)}
    ctx.exec_trust_ctx = build_exec_trust_context(
        project_data={"executables": {"allow": {source.dep_key: {"hooks": True}}}},
        policy=None,
        include_user=False,
    )
    with prepare_patch_batch(ctx, [(source, materialization)]) as prepared:
        with pytest.raises(DirectDependencyError, match="content-bound executable consent"):
            guard_patch_admission(ctx, prepared)


def test_patch_consent_binds_identity_image_and_current_denials(tmp_path: Path) -> None:
    from apm_cli.security.executables import RETAINED_PATCH_GRANT_KEY, build_exec_trust_context

    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path, frozen=True)
    key = "owner/one"
    source, materialization = _materialization(ctx, tmp_path / "one", key, fresh=True)
    hook = b'--- /dev/null\n+++ b/.apm/hooks/hooks.json\n@@ -0,0 +1 @@\n+{"hooks": {}}\n'
    ctx.patch_intents = {key: _intent(hook)}
    with prepare_patch_batch(ctx, [(source, materialization)]) as prepared:
        effective = prepared[0][1]
        digest = effective.patch_evidence.record.image_hash

        def set_trust(identity, fingerprint, *, deny=False):
            grants = {"allow": {identity: {RETAINED_PATCH_GRANT_KEY: fingerprint}}}
            if deny:
                grants["deny"] = {key: {"hooks": True}}
            ctx.exec_trust_ctx = build_exec_trust_context(
                project_data={"executables": grants}, policy=None, include_user=False
            )

        for identity, fingerprint in (("owner/two", digest), (key, "sha256:" + "1" * 64)):
            set_trust(identity, fingerprint)
            with pytest.raises(DirectDependencyError, match="content-bound executable consent"):
                guard_patch_admission(ctx, prepared)
        set_trust(key, digest, deny=True)
        with pytest.raises(DirectDependencyError, match="executable content is denied"):
            guard_patch_admission(ctx, prepared)
        set_trust(key, digest)
        guard_patch_admission(ctx, prepared)
        (effective.install_path / "rules.md").write_bytes(b"changed after verification\n")
        with pytest.raises(DirectDependencyError, match="image fingerprint differs"):
            guard_patch_admission(ctx, prepared)


@pytest.mark.parametrize("kind", [PackageType.AGENT_PLUGIN, PackageType.MARKETPLACE_PLUGIN])
def test_native_images_are_refused_before_publication(tmp_path: Path, kind: PackageType) -> None:
    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    source, materialization = _materialization(ctx, tmp_path / "one", "owner/one", fresh=True)
    assert materialization.package_info is not None
    materialization.package_info.package_type = kind
    ctx.patch_intents = {source.dep_key: _intent()}
    with prepare_patch_batch(ctx, [(source, materialization)]) as prepared:
        with pytest.raises(DirectDependencyError, match="content-bound executable consent"):
            guard_patch_admission(ctx, prepared)


def test_organization_can_deny_selected_patches() -> None:
    policy, _ = load_policy("enforcement: block\ndependencies: {deny_patched: true}\n")
    assert _policy_to_dict(policy)["dependencies"]["deny_patched"] is True
    ref = DependencyReference.parse("owner/one")
    result = run_dependency_policy_checks(
        [ref], policy=policy, patched_dep_keys=frozenset({ref.get_unique_key()})
    )
    assert not result.passed
    failed = next(check for check in result.checks if not check.passed)
    assert failed.name == "dependency-patches"
    assert [subject.ref for subject in failed.subjects] == ["owner/one"]
    assert run_dependency_policy_checks([ref], policy=policy).passed


@pytest.mark.parametrize("commit", [False, True])
def test_patch_preflight_routes_the_patched_view_and_skips_upstream_lsp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commit: bool
) -> None:
    from apm_cli.install import template
    from apm_cli.install.lsp import integration as lsp
    from apm_cli.install.patch_preparation import preflight_patch_materializations
    from apm_cli.install.phases import integrate

    ctx = InstallContext(
        project_root=tmp_path, apm_dir=tmp_path, apm_modules_dir=tmp_path / "modules"
    )
    acquired = _materialization(ctx, tmp_path / "one", "owner/one", fresh=True)
    ctx.patch_intents = {"owner/one": _intent()}
    images: list[Path] = []

    def verify_routed_lsp(ctx: InstallContext, *, effective_sources: dict | None = None) -> None:
        assert effective_sources is not None
        source = effective_sources["owner/one"]
        assert (source.path / "rules.md").read_bytes() == b"new\n"

    def check_plan(ctx: InstallContext, materialized: list) -> tuple[dict, None]:
        effective = materialized[0][1]
        assert (effective.install_path / "rules.md").read_bytes() == b"new\n"
        images.append(effective.install_path)
        return {}, None

    monkeypatch.setattr(lsp, "preflight_lsp_targets", verify_routed_lsp)
    monkeypatch.setattr(template, "preflight_skill_materializations", check_plan)
    monkeypatch.setattr(
        "apm_cli.install.patch_preparation.require_loose_patch_route", lambda *_: None
    )

    def persistent_sources(sources: dict, modules_path: Path, *, publish: bool) -> dict:
        assert len(images) == 1, "scan the effective image before persistent publication"
        assert modules_path == ctx.apm_modules_dir
        assert publish is (not ctx.frozen)
        return sources

    monkeypatch.setattr(
        "apm_cli.install.service_integration._persistent_package_service_sources",
        persistent_sources,
    )
    integrate._preflight_unpatched_lsp(ctx)
    preflight_patch_materializations(ctx, [acquired])
    assert len(images) == 1
    assert images[0].is_dir()
    if commit:
        from apm_cli.models.results import InstallResult

        assert ctx.transaction.complete(InstallResult()).committed
    else:
        ctx.transaction.rollback()
    assert not images[0].exists()


def test_selected_patch_cannot_skip_missing_materialization(tmp_path: Path) -> None:
    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    ctx.deps_to_install = [DependencyReference.parse("owner/one")]
    ctx.patch_intents = {"owner/one": _intent()}
    with pytest.raises(DirectDependencyError, match="Unable to acquire retained patch source"):
        with prepare_patch_batch(ctx, []):
            pytest.fail("selected patch was skipped")


def test_commit_gate_refuses_before_upstream_mcp_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install import commit_gate

    ctx = InstallContext(
        project_root=tmp_path, apm_dir=tmp_path, apm_package=object(), dry_run=True
    )
    ctx.patch_intents = {"owner/one": _intent()}
    ctx.deps_to_install = [DependencyReference.parse("owner/one")]

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("upstream MCP discovery ran for a patched selection")

    monkeypatch.setattr(commit_gate, "_check_merged_mcp_policy", unexpected)
    with pytest.raises(DirectDependencyError, match="Retained patch installation is unavailable"):
        commit_gate.check_before_deploy(ctx)


def test_policy_gate_blocks_registered_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.errors import PolicyViolationError
    from apm_cli.install.phases import policy_gate
    from apm_cli.policy.discovery import PolicyFetchResult

    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    ctx.patch_intents = {"owner/one": _intent()}
    policy, _ = load_policy("enforcement: block\ndependencies: {deny_patched: true}\n")
    fetched = PolicyFetchResult(policy=policy, source="org:test", outcome="found", cached=False)
    monkeypatch.setattr(policy_gate, "_discover_with_chain", lambda ctx: fetched)

    ctx.deps_to_install = [DependencyReference.parse("owner/two")]
    policy_gate.run(ctx)
    ctx.deps_to_install = [DependencyReference.parse("owner/one")]
    with pytest.raises(PolicyViolationError, match="Install blocked by org policy"):
        policy_gate.run(ctx)


def test_prepared_image_must_match_committed_patch_fingerprint(tmp_path: Path) -> None:
    from apm_cli.deps.patch_evidence import LockedPatchEvidence

    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path, existing_lockfile=LockFile())
    source, materialization = _materialization(ctx, tmp_path / "upstream", "owner/one", fresh=False)
    intent = _intent()
    ctx.patch_intents = {source.dep_key: intent}
    assert ctx.existing_lockfile is not None
    row = ctx.existing_lockfile.dependencies[source.dep_key]
    row.patch = LockedPatchEvidence(
        source.dep_key, intent.path, intent.digest, "sha256:" + "0" * 64
    )
    with pytest.raises(DirectDependencyError, match="prepared patch conflicts"):
        with prepare_patch_batch(ctx, [(source, materialization)]):
            pytest.fail("image with an incorrect fingerprint was accepted")


def test_native_payload_and_upstream_pins_are_independent(tmp_path: Path) -> None:
    from apm_cli.install.patch_consent import (
        native_patch_payload_fingerprint,
        require_patch_consent,
    )
    from apm_cli.install.patch_preparation import prepared_service_sources
    from apm_cli.security.executables import build_exec_trust_context
    from apm_cli.security.trust import admit_native_plugin
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint

    key = "owner/one"
    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path, frozen=True)
    source, materialization = _materialization(ctx, tmp_path / "one", key, fresh=True)
    ctx.patch_intents = {key: _intent()}
    upstream = source.install_path
    upstream_pin = native_plugin_fingerprint(upstream)
    with prepare_patch_batch(ctx, [(source, materialization)]) as prepared:
        image = prepared_service_sources(prepared)[key]
        payload = native_patch_payload_fingerprint(image)
        digest = image.evidence.record.image_hash
        assert payload != upstream_pin
        grants = {key: {"plugin": upstream_pin}}

        def trust(deny=False):
            store = {"allow": grants}
            if deny:
                store["deny"] = {key: {"hooks": True}}
            return build_exec_trust_context(
                policy=None, project_data={"executables": store}, include_user=False
            )

        def admit(provider=trust):
            require_patch_consent(image, upstream, provider, approval_key=key, native=True)

        assert admit_native_plugin(trust(), (key,), upstream).allowed
        with pytest.raises(ValueError, match="content-bound executable consent"):
            admit()
        grants[key]["retained-patch"] = digest
        grants["owner/other"] = {"patched-native": {payload: digest}}
        with pytest.raises(ValueError, match="native payload consent"):
            admit()
        grants[key]["patched-native"] = {upstream_pin: digest, payload: "sha256:" + "1" * 64}
        with pytest.raises(ValueError, match="native payload consent"):
            admit()
        grants[key]["patched-native"][payload] = digest
        admit()
        assert admit_native_plugin(trust(), (key,), upstream).allowed
        assert not admit_native_plugin(trust(), (key,), image.path).allowed
        with pytest.raises(ValueError, match="executable content is denied"):
            admit(lambda: trust(deny=True))
        del grants[key]["patched-native"][payload]
        with pytest.raises(ValueError, match="native payload consent"):
            admit()


def test_mcp_preflight_binds_prepared_evidence_without_mutating_upstream_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install import commit_gate
    from apm_cli.install.lsp import integration as lsp
    from apm_cli.install.patch_preparation import prepared_service_sources
    from apm_cli.integration.service_sources import ServiceSourceError

    key = "owner/one"
    ctx = InstallContext(
        project_root=tmp_path,
        apm_dir=tmp_path,
        apm_package=object(),
        apm_modules_dir=tmp_path / "apm_modules",
        install_mcp=True,
    )
    acquired = _materialization(ctx, tmp_path / "one", key, fresh=True)
    ctx.patch_intents = {key: _intent()}
    monkeypatch.setattr(lsp, "preflight_lsp_targets", lambda *args, **kwargs: None)

    upstream = LockedDependency(repo_url=key, content_hash=ctx.package_hashes[key])
    prospective = LockFile()
    prospective.add_dependency(upstream)
    monkeypatch.setattr(commit_gate, "prospective_lockfile", lambda ctx: prospective)

    def verify(_ctx, candidate, *, effective_sources):
        row = candidate.dependencies[key]
        assert row is not upstream
        assert row.content_hash == upstream.content_hash
        assert row.patch == effective_sources[key].evidence.record

    monkeypatch.setattr(commit_gate, "_check_merged_mcp_policy", verify)
    with prepare_patch_batch(ctx, [acquired]) as prepared:
        sources = prepared_service_sources(prepared)
        commit_gate.check_prepared_patch_services(ctx, sources)
        assert upstream.patch is None
        prospective.dependencies.clear()
        with pytest.raises(ServiceSourceError, match="no prospective lock row"):
            commit_gate.check_prepared_patch_services(ctx, sources)
        upstream.content_hash = "sha256:" + "0" * 64
        prospective.add_dependency(upstream)
        with pytest.raises(ServiceSourceError, match="upstream hash does not match"):
            commit_gate.check_prepared_patch_services(ctx, sources)
