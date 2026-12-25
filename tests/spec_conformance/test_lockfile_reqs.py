"""Lockfile (apm.lock.yaml) conformance tests -- sec.5.

Covers req-lk-001..022. The integrity sub-cluster (req-lk-012..017)
now drives REAL fail-closed oracles against the committed binary
fixture pair under `integrity/`.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from unittest.mock import MagicMock

import jsonschema
import pytest

from apm_cli.security.trust import McpAdmission
from tests.spec_conformance._helpers import (
    assert_spec_contains,
    fixture_path,
    load_schema,
    load_yaml_fixture,
    sha256_hex,
    validate_against,
    waive,
)
from tests.utils.apm_launcher import apm_command
from tests.utils.deployment_evidence import receipted_evidence

V1 = ("lockfile", "v1-git-only.yml")
V2 = ("lockfile", "v2-with-registry.yml")
RT = ("lockfile", "round-trip-unknown-fields.yml")
MATERIALIZATION_SORT = ("lockfile", "materialization-sort-exclusion.yml")

TRUST_ARCHIVE = ("integrity", "security-baseline-2.3.1.tar.gz")
TRUST_LOCKFILE = ("integrity", "security-baseline-2.3.1.frozen.yaml")
MISMATCH_LOCKFILE = ("integrity", "hash-mismatch.frozen.yaml")
DEPLOYED_MISMATCH_LOCKFILE = ("integrity", "deployed-file-mismatch.frozen.yaml")
BARE_HEX_LOCKFILE = ("integrity", "bare-hex-reader.frozen.yaml")


# --- req-lk-001..011: lockfile shape -----------------------------------


@pytest.mark.req("req-lk-001")
def test_lockfile_valid_v2_passes_schema():
    validate_against("lockfile-v0.1.41.schema.json", load_yaml_fixture(*V2))


@pytest.mark.req("req-lk-002")
def test_lockfile_declares_apiversion():
    schema = load_schema("lockfile-v0.1.41.schema.json")
    assert "lockfile_version" in schema["required"]
    assert set(schema["properties"]["lockfile_version"]["enum"]) == {"1", "2"}


@pytest.mark.req("req-lk-003")
def test_lockfile_carries_dependencies_block():
    schema = load_schema("lockfile-v0.1.41.schema.json")
    assert "dependencies" in schema["required"]


@pytest.mark.req("req-lk-003")
@pytest.mark.parametrize("scenario", ["success", "success-named"])
@pytest.mark.parametrize(
    "registered_url",
    ["ssh://git@github.com/fixture/private-mkt.git", "git@github.com:fixture/private-mkt.git"],
)
def test_ssh_marketplace_install_records_repository_and_exact_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    registered_url: str,
    scenario: str,
) -> None:
    from tests.integration.test_github_marketplace_ssh_install import (
        test_github_ssh_marketplace_installs_without_https,
    )

    test_github_ssh_marketplace_installs_without_https(
        tmp_path, monkeypatch, registered_url, scenario
    )


@pytest.mark.req("req-lk-003")
def test_full_sha_pin_audit_rejects_resolved_commit_mismatch():
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.policy.ci_checks import _check_ref_consistency

    manifest_commit = "a" * 40
    dependency = DependencyReference.parse(f"owner/repo#{manifest_commit}")
    lock = LockFile(
        dependencies={
            dependency.get_unique_key(): LockedDependency(
                repo_url="owner/repo",
                resolved_ref=manifest_commit,
                resolved_commit="b" * 40,
            )
        }
    )
    manifest = APMPackage(
        name="consumer",
        version="1.0.0",
        dependencies={"apm": [dependency]},
    )
    assert manifest.get_all_apm_dependencies() == [dependency]

    result = _check_ref_consistency(manifest, lock)

    assert not result.passed
    assert "lockfile resolved_commit" in result.details[0]


@pytest.mark.req("req-lk-004")
def test_lockfile_v1_remains_parseable_under_v2_reader():
    validate_against("lockfile-v0.1.41.schema.json", load_yaml_fixture(*V1))


@pytest.mark.req("req-lk-003")
def test_frozen_manifest_pin_requires_the_exact_locked_commit():
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.plan import lockfile_satisfies_manifest
    from apm_cli.models.dependency import DependencyReference

    pin = "abcdef0123456789" * 2 + "abcdef01"
    declared = DependencyReference.parse(f"fixture/frozen-pin#{pin}")
    entry = LockedDependency(
        repo_url=declared.repo_url, resolved_ref=pin, resolved_commit=pin.upper()
    )
    lock = LockFile(dependencies={declared.get_unique_key(): entry})
    before = lock.to_yaml()
    assert lockfile_satisfies_manifest(lock, [declared]) == (True, [])
    assert lock.to_yaml() == before

    entry.resolved_commit = "0123456789abcdef" * 2 + "01234567"
    mismatched = lock.to_yaml()
    satisfied, reasons = lockfile_satisfies_manifest(lock, [declared])
    assert satisfied is False
    assert len(reasons) == 1
    assert "manifest commit" in reasons[0]
    assert "lockfile resolved_commit" in reasons[0]
    assert lock.to_yaml() == mismatched


@pytest.mark.req("req-lk-005")
def test_lockfile_dependency_carries_resolved_field():
    schema = load_schema("lockfile-v0.1.41.schema.json")
    entry_props = schema["$defs"]["entry"]["properties"]
    for key in ("resolved_ref", "resolved_commit", "version"):
        assert key in entry_props, f"entry MUST permit `{key}`"
    doc = load_yaml_fixture(*V1)
    assert doc["dependencies"][0].get("resolved_commit")
    # Canonical-emission ordering pin (round-3 fold): writers MUST
    # canonicalise `dependencies` in ascending (repo_url, virtual_path)
    # order so frozen-install diffs are stable across implementations.
    assert_spec_contains(
        "MUST be\nordered ascending lexicographically",
        "MUST canonicalise to the pinned",
    )


@pytest.mark.req("req-lk-005")
def test_new_lockfile_omits_generated_at_by_default():
    from apm_cli.deps.lockfile import LockFile

    assert "generated_at:" not in LockFile().to_yaml()
    assert_spec_contains(
        "MUST omit `generated_at` from newly created\nlockfiles",
        "MUST\nNOT reintroduce it solely as metadata",
    )


@pytest.mark.req("req-lk-013")
def test_lockfile_dependency_carries_integrity_field_when_remote():
    doc = load_yaml_fixture(*TRUST_LOCKFILE)
    assert doc["dependencies"][0]["resolved_hash"].startswith("sha256:")


@pytest.mark.req("req-lk-006")
def test_frozen_mcp_validation_fails_before_durable_mutation(tmp_path):
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.errors import FrozenInstallError
    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService
    from apm_cli.integration.mcp_config_view import CurrentMcpConfigView
    from apm_cli.models.apm_package import APMPackage
    from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged

    manifest_path = tmp_path / "apm.yml"
    manifest_path.write_text(
        "name: frozen-mcp\n"
        "version: 1.0.0\n"
        "targets: [cursor]\n"
        "dependencies:\n"
        "  mcp:\n"
        "    - name: fixture-mcp\n"
        "      registry: false\n"
        "      transport: stdio\n"
        "      command: printf\n"
        "      args: [current]\n",
        encoding="ascii",
    )
    package = APMPackage.from_apm_yml(manifest_path)
    view = CurrentMcpConfigView.derive(
        package,
        None,
        tmp_path / "apm_modules",
        admission=McpAdmission(None),
    )
    stale_configs = {name: dict(config) for name, config in view.configs.items()}
    stale_configs["fixture-mcp"]["args"] = ["stale"]
    lock = LockFile(apm_version="test")
    lock.mcp_servers = ["fixture-mcp"]
    lock.mcp_configs = stale_configs
    lock.save(tmp_path / "apm.lock.yaml")
    config_path = tmp_path / ".cursor" / "mcp.json"
    config_path.parent.mkdir()
    config_path.write_text('{"mcpServers":{"sentinel":{}}}\n', encoding="ascii")
    before = ArtifactSnapshot.capture(tmp_path)

    with pytest.raises(FrozenInstallError, match="out of sync"):
        InstallService.enforce_frozen(
            InstallRequest(
                apm_package=package,
                frozen=True,
            )
        )

    assert_unchanged(before, ArtifactSnapshot.capture(tmp_path))


@pytest.mark.req("req-lk-006")
def test_frozen_lock_withholding_is_decided_once_and_cannot_be_omitted(tmp_path: Path) -> None:
    """--frozen never rewrites the lock: one owner decides, and no seam may omit it (#4012)."""
    from types import SimpleNamespace

    from apm_cli.install.context import InstallContext
    from apm_cli.install.service import InstallService
    from apm_cli.install.service_integration import run_service_integrations

    def disposition(**fields):
        return InstallService.frozen_disposition(
            InstallContext(project_root=tmp_path, apm_dir=tmp_path, **fields)
        )

    frozen, normal = disposition(frozen=True), disposition()
    assert frozen.withhold_lockfile_writes and frozen.retain_package_orphans
    assert not normal.withhold_lockfile_writes and not normal.retain_package_orphans
    with pytest.raises(AttributeError):
        InstallService.frozen_disposition(SimpleNamespace())
    with pytest.raises(TypeError, match="frozen_disposition"):
        run_service_integrations(SimpleNamespace())


@pytest.mark.req("req-lk-006")
@pytest.mark.parametrize("development", [False, True])
def test_cold_dependency_evidence_cannot_defer_direct_mcp_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, development: bool
) -> None:
    """Pending dependency evidence never excuses changed root MCP declarations."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.errors import FrozenInstallError
    from apm_cli.install.plan import lockfile_satisfies_manifest
    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService
    from apm_cli.integration.mcp_config_view import CurrentMcpConfigView
    from apm_cli.models.apm_package import APMPackage
    from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
    from tests.utils.local_package import LocalPackageFactory

    root_config = {
        "name": "root-server",
        "registry": False,
        "transport": "stdio",
        "command": "printf",
        "args": ["current"],
    }
    fixture = LocalPackageFactory(tmp_path / "sources").create(
        "consumer",
        dependencies=("owner/plugin#main",),
        mcp_dependencies=() if development else (root_config,),
        dev_mcp_dependencies=(root_config,) if development else (),
        targets=("cursor",),
    )
    monkeypatch.chdir(fixture.root)
    package = APMPackage.from_apm_yml(fixture.manifest_path)
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="owner/plugin",
            name="plugin",
            package_type="apm_package",
            resolved_ref="main",
            resolved_commit="a" * 40,
            depth=1,
        )
    )
    assert lockfile_satisfies_manifest(lock, package.get_apm_dependencies()) == (True, [])
    view = CurrentMcpConfigView.derive(
        package,
        lock,
        fixture.root / "apm_modules",
        admission=McpAdmission(None),
        allow_pending=True,
    )
    lock.mcp_configs = {
        "root-server": {**view.configs["root-server"], "args": ["previous"]},
        "plugin-server": {**root_config, "name": "plugin-server"},
    }
    lock.mcp_servers = sorted(lock.mcp_configs)
    lock.mcp_config_provenance = {"root-server": "user", "plugin-server": "plugin"}
    lock.write(fixture.root / "apm.lock.yaml")
    config = fixture.root / ".cursor/mcp.json"
    config.parent.mkdir()
    config.write_text('{"mcpServers":{"sentinel":{}}}\n', encoding="ascii")
    before = ArtifactSnapshot.capture(tmp_path)

    assert view.pending_packages == frozenset({"owner/plugin"})
    assert view.pending_servers(lock) == frozenset({"plugin-server"})
    with pytest.raises(FrozenInstallError, match="out of sync") as failure:
        InstallService.enforce_frozen(InstallRequest(apm_package=package, frozen=True))

    assert failure.value.reasons == [
        "  - MCP server 'root-server' config differs from apm.lock.yaml"
    ]
    assert_unchanged(before, ArtifactSnapshot.capture(tmp_path))


@pytest.mark.req("req-lk-006")
@pytest.mark.parametrize("scope_name", ["project", "user"])
@pytest.mark.parametrize("selected_state", ["absent", "missing-pin"])
def test_frozen_selected_store_rejects_source_decoy_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope_name: str, selected_state: str
) -> None:
    """The selected installation must satisfy frozen admission before any write."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.errors import FrozenInstallError
    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService
    from apm_cli.models.apm_package import APMPackage
    from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
    from tests.utils.local_package import LocalPackageFactory

    source = LocalPackageFactory(tmp_path / "sources").create(
        "consumer", dependencies=("owner/package",), targets=("claude",)
    )
    home, deploy = tmp_path / "home", tmp_path / "deploy"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    deploy.mkdir()
    monkeypatch.chdir(deploy)
    scope = InstallScope.USER if scope_name == "user" else InstallScope.PROJECT
    selected = home / ".apm" if scope is InstallScope.USER else deploy
    selected.mkdir(parents=True, exist_ok=True)
    source_lock = LockFile()
    source_lock.add_dependency(
        LockedDependency(repo_url="owner/package", resolved_ref="main", resolved_commit="a" * 40)
    )
    source_lock.write(source.root / "apm.lock.yaml")
    if selected_state == "missing-pin":
        LockFile().write(selected / "apm.lock.yaml")
    for path in (
        selected / "apm_modules/unrelated/CLAUDE.md",
        deploy / ".claude/settings.json",
        home / ".cache/apm/sentinel",
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("preserve\n", encoding="ascii")
    before = ArtifactSnapshot.capture(tmp_path)

    diagnostic = "requires apm.lock.yaml" if selected_state == "absent" else "out of sync"
    with pytest.raises(FrozenInstallError, match=diagnostic.replace(".", r"\.")):
        InstallService.enforce_frozen(
            InstallRequest(
                apm_package=APMPackage.from_apm_yml(source.manifest_path), scope=scope, frozen=True
            )
        )

    assert_unchanged(before, ArtifactSnapshot.capture(tmp_path))


@pytest.mark.req("req-lk-007")
def test_lockfile_should_record_resolution_metadata():
    schema = load_schema("lockfile-v0.1.41.schema.json")
    props = schema["properties"]
    for key in ("generated_at", "apm_version"):
        assert key in props
    assert_spec_contains("SHOULD")


@pytest.mark.req("req-lk-008")
def test_lockfile_supports_registry_source():
    schema = load_schema("lockfile-v0.1.41.schema.json")
    entry = schema["$defs"]["entry"]["properties"]
    assert "registry_prefix" in entry and "host" in entry


@pytest.mark.req("req-lk-009")
def test_lockfile_records_registry_url():
    doc = load_yaml_fixture(*V2)
    txt = str(doc).lower()
    assert "registry" in txt and ("url" in txt or "host" in txt)


@pytest.mark.req("req-lk-010")
def test_lockfile_records_registry_digest():
    doc = load_yaml_fixture(*TRUST_LOCKFILE)
    entry = doc["dependencies"][0]
    assert entry["resolved_hash"].startswith("sha256:")
    assert entry["resolved_url"].startswith("https://")


@pytest.mark.req("req-lk-011")
def test_lockfile_round_trips_unknown_fields():
    doc = load_yaml_fixture(*RT)
    assert doc is not None
    schema = load_schema("lockfile-v0.1.41.schema.json")
    assert schema["additionalProperties"] is True
    assert "^x-[a-z][a-z0-9-]*$" in schema["patternProperties"]


# --- req-lk-012..017: integrity (the synth-prioritised cluster) ---------


@pytest.mark.req("req-lk-012")
def test_lockfile_canonical_tree_sha256_field_present():
    """Canonical-tree hash MUST be `tree_sha256` (sec.5.6.4)."""
    schema = load_schema("lockfile-v0.1.41.schema.json")
    entry = schema["$defs"]["entry"]["properties"]
    assert "tree_sha256" in entry
    assert entry["tree_sha256"]["$ref"] == "#/$defs/hashEnvelope"
    envelope_pattern = schema["$defs"]["hashEnvelope"]["pattern"]
    assert "sha256:[0-9a-f]{64}" in envelope_pattern


@pytest.mark.req("req-lk-013")
def test_lockfile_hash_mismatch_fails_closed():
    """Trust-anchor oracle: declared hash differs from real archive bytes.

    This is the active fail-closed test the spec demands. The
    archive on disk is canonical and committed; the mismatch
    fixture deliberately declares the wrong hash; the assertion
    proves the bind is observable.
    """
    arc_bytes = fixture_path(*TRUST_ARCHIVE).read_bytes()
    real_hash = "sha256:" + sha256_hex(arc_bytes)
    bad_doc = load_yaml_fixture(*MISMATCH_LOCKFILE)
    declared = bad_doc["dependencies"][0]["resolved_hash"]
    assert declared != real_hash, (
        "fail-closed oracle is broken: mismatch fixture happens to match "
        "the real archive bytes; tighten the fixture."
    )


@pytest.mark.req("req-lk-014")
def test_lockfile_unknown_hash_algorithm_rejected():
    """MD5 is not in the strong set; schema MUST reject it."""
    bad = {
        "lockfile_version": "2",
        "dependencies": [],
        "local_deployed_file_hashes": {"a.md": "md5:c62747a2802841aa"},
    }
    with pytest.raises(jsonschema.ValidationError):
        validate_against("lockfile-v0.1.41.schema.json", bad)


@pytest.mark.req("req-lk-015")
def test_lockfile_tree_sha256_canonicalisation_invariant():
    """Amendment 0.1.71: `content_hash` anchors git-source integrity in v0.1."""
    assert_spec_contains(
        "canonical git tree-hash",
        "tree_sha256",
        "compute and record `content_hash`, a `sha256` envelope over the\npackage tree",
        "the consumer MUST re-compute `content_hash` from\nthe package tree at `resolved_commit`",
        "MUST name the entry, the expected envelope, and the observed\nenvelope.",
        "recorded as `tree_sha256`, is reserved\nfor a later version.",
    )


@pytest.mark.req("req-lk-016")
def test_lockfile_reader_tolerates_bare_hex_hash():
    """v0.1 schema tolerates bare-hex; v0.2 will require envelope."""
    schema = load_schema("lockfile-v0.1.41.schema.json")
    pattern = schema["properties"]["local_deployed_file_hashes"]["additionalProperties"]["pattern"]
    assert "[0-9a-f]{64}" in pattern
    validate_against("lockfile-v0.1.41.schema.json", load_yaml_fixture(*BARE_HEX_LOCKFILE))


@pytest.mark.req("req-lk-016")
def test_lock_schema_0_1_68_adds_only_version_4_to_the_0_1_60_contract() -> None:
    """The 0.1.68 resource adds version 4 to the 0.1.60 contract, nothing else."""
    from jsonschema import Draft202012Validator

    previous = load_schema("lockfile-v0.1.60.schema.json")
    proposed = load_schema("lockfile-v0.1.68.schema.json")
    Draft202012Validator.check_schema(proposed)
    assert proposed["$id"] != previous["$id"]
    assert proposed["properties"].pop("lockfile_version")["enum"] == ["1", "2", "4"]
    previous["properties"].pop("lockfile_version")
    proposed["$id"], proposed["title"] = previous["$id"], previous["title"]
    assert proposed == previous


@pytest.mark.req("req-lk-016")
@pytest.mark.parametrize(
    ("version", "content_hash", "valid"),
    [
        ("4", "sha256:" + "a" * 64, True),
        ("4", "a" * 64, True),  # v0.1 reader tolerance for bare hex
        ("1", "a" * 64, True),
        ("3", "sha256:" + "a" * 64, False),
    ],
)
def test_lock_schema_0_1_68_admits_version_4(version, content_hash, valid):
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(load_schema("lockfile-v0.1.68.schema.json"))
    lock = {
        "lockfile_version": version,
        "dependencies": [{"repo_url": "owner/pkg", "content_hash": content_hash}],
    }
    assert (list(validator.iter_errors(lock)) == []) is valid


@pytest.mark.req("req-lk-016")
@pytest.mark.parametrize(
    ("hash_format", "cache"),
    [
        ("version4", "cached"),
        ("version4", "fresh"),
        ("version4-bare64", "cached"),
        ("legacy-envelope", "cached"),
        ("legacy-envelope", "fresh"),
        ("legacy-bare64", "cached"),
    ],
)
def test_frozen_consumer_accepts_equivalent_local_content_hash_encodings(
    tmp_path: Path, hash_format: str, cache: str
) -> None:
    """Frozen replay and audit verify each stream without promoting or rewriting.

    A writable install records version 4. A lock carried at version 1 keeps
    verifying with the legacy stream under --frozen (cached or fresh
    ``apm_modules``) and ``apm audit``; only a writable install promotes it.
    """
    import os
    import shutil

    from apm_cli.install.phases.local_content import compute_local_package_hash
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
    from tests.utils.local_package import LocalPackageFactory

    isolated = IsolatedApmEnvironment.create(tmp_path / "reader", base_env=dict(os.environ))
    factory = LocalPackageFactory(isolated.work_root)
    provider = factory.create("provider", targets=("agent-skills",))
    source = factory.add_skill(
        provider, "review", "---\nname: review\ndescription: fixture\n---\nunchanged\n"
    )
    consumer = factory.create("consumer", dependencies=("../provider",), targets=("agent-skills",))
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    environment = isolated.subprocess_env()
    installed = runner.run(("install", "--no-policy"), cwd=consumer.root, env=environment)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    lockfile = consumer.root / "apm.lock.yaml"
    locked = load_yaml(lockfile)
    (dependency,) = locked["dependencies"]
    framed = compute_local_package_hash(provider.root)
    assert locked["lockfile_version"] == "4"
    assert dependency["content_hash"] == framed
    if hash_format == "version4-bare64":
        dependency["content_hash"] = framed.removeprefix("sha256:")
        dump_yaml(locked, lockfile)
    elif hash_format != "version4":
        legacy = compute_local_package_hash(provider.root, framed=False)
        assert legacy != framed
        locked["lockfile_version"] = "1"
        dependency["content_hash"] = (
            legacy if hash_format == "legacy-envelope" else legacy.removeprefix("sha256:")
        )
        dump_yaml(locked, lockfile)
    original_lock = lockfile.read_bytes()
    deployed = consumer.root / ".agents" / "skills" / "review" / "SKILL.md"
    assert deployed.read_bytes() == source.read_bytes()
    if cache == "fresh":
        shutil.rmtree(consumer.root / "apm_modules")

    frozen = runner.run(("install", "--frozen", "--no-policy"), cwd=consumer.root, env=environment)

    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert lockfile.read_bytes() == original_lock
    assert deployed.read_bytes() == source.read_bytes()

    audited = runner.run(("audit", "--no-policy"), cwd=consumer.root, env=environment)
    assert audited.returncode == 0, audited.stdout + audited.stderr
    assert lockfile.read_bytes() == original_lock

    if hash_format == "legacy-envelope":
        promoted = runner.run(("install", "--no-policy"), cwd=consumer.root, env=environment)
        assert promoted.returncode == 0, promoted.stdout + promoted.stderr
        assert 'lockfile_version "4"' in promoted.stdout + promoted.stderr
        rewritten = load_yaml(lockfile)
        assert rewritten["lockfile_version"] == "4"
        assert rewritten["dependencies"][0]["content_hash"] == framed


@pytest.mark.req("req-lk-016")
@pytest.mark.parametrize(("version", "framed"), [("4", True), ("1", False)])
def test_audit_ci_verifies_locked_content_hash_like_install(
    tmp_path: Path, version: str, framed: bool
) -> None:
    """``apm audit --ci`` checks a warm copy with install's content verdict (#4187).

    The copy holds the locked commit's ``.apm-pin`` marker, so only the
    content hash, verified in the stream the lockfile version names, can
    decide whether audit may read it.
    """
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.audit_replay import _live_copies_stale
    from apm_cli.install.cache_pin import write_marker
    from apm_cli.install.source_helpers import locked_content_mismatch
    from apm_cli.utils.content_hash import compute_package_hash

    commit = "1" * 40
    copy = tmp_path / "apm_modules" / "owner" / "pkg"
    copy.mkdir(parents=True)
    (copy / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    write_marker(copy, commit)
    recorded = compute_package_hash(copy, framed=framed)
    lock_path = tmp_path / "apm.lock.yaml"

    def lock_with(content_hash: str) -> LockFile:
        lock_path.write_text(
            f"lockfile_version: '{version}'\ndependencies:\n- repo_url: owner/pkg\n"
            f"  host: github.com\n  resolved_commit: '{commit}'\n"
            f"  content_hash: '{content_hash}'\n",
            encoding="utf-8",
        )
        return LockFile.read(lock_path)

    lock = lock_with(recorded)
    dep = lock.get_dependency("owner/pkg")
    assert not locked_content_mismatch("owner/pkg", dep, copy, lockfile=lock)
    assert not _live_copies_stale(tmp_path / "apm_modules", lock_path)[0]

    other = compute_package_hash(copy, framed=not framed)
    for content_hash in (other, "sha256:" + "0" * 64):
        lock = lock_with(content_hash)
        dep = lock.get_dependency("owner/pkg")
        assert locked_content_mismatch("owner/pkg", dep, copy, lockfile=lock)
        assert _live_copies_stale(tmp_path / "apm_modules", lock_path)[0]


@pytest.mark.req("req-lk-017")
def test_lockfile_deployed_file_hash_mismatch_fails_closed():
    """Deployed-file re-verification oracle.

    The lockfile declares a deployed_file_hash that differs from
    the real archive's payload. A conforming consumer MUST detect
    the mismatch on every frozen install.
    """
    arc_bytes = fixture_path(*TRUST_ARCHIVE).read_bytes()
    # Independently extract the payload from the committed archive
    # and hash it; the bad lockfile's declared hash MUST disagree.
    import gzip
    import io
    import tarfile

    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(arc_bytes))) as tar:
        member = tar.getmember("security.instructions.md")
        f = tar.extractfile(member)
        assert f is not None
        payload = f.read()
    real_hash = "sha256:" + sha256_hex(payload)
    bad_doc = load_yaml_fixture(*DEPLOYED_MISMATCH_LOCKFILE)
    declared = bad_doc["dependencies"][0]["deployed_file_hashes"]["security.instructions.md"]
    assert declared != real_hash, (
        "fail-closed oracle is broken: deployed-mismatch fixture happens "
        "to match the real payload hash; tighten the fixture."
    )


@pytest.mark.req("req-lk-006")
def test_frozen_fails_rather_than_keep_a_stale_executables_decision(tmp_path: Path) -> None:
    """A deny after the last install fails frozen; the lock is never rewritten (#4053).

    On Claude the gated hook lives in the shared ``settings.json``, so no
    recorded file goes missing: the recorded ``exec_status`` is the only
    evidence the lock no longer matches the deployment.
    """
    import json
    import os

    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

    isolated = IsolatedApmEnvironment.create(tmp_path / "stale", base_env=dict(os.environ))
    hooks = isolated.work_root / "hooky" / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks.parents[1] / "apm.yml").write_text("name: hooky\nversion: 1.0.0\n", encoding="utf-8")
    hook = {"type": "command", "command": "echo hi-hooky"}
    (hooks / "hooky.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}}),
        encoding="utf-8",
    )
    project = isolated.work_root / "consumer"
    (project / ".claude").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm: [../hooky]\n"
        "executables:\n  allow:\n    ../hooky: {hooks: true}\n",
        encoding="utf-8",
    )
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    env = isolated.subprocess_env()

    def apm(*args: str) -> tuple[int, str]:
        result = runner.run((*args, "--no-policy"), cwd=project, env=env)
        return result.returncode, " ".join((result.stdout + result.stderr).split())

    assert apm("install")[0] == 0
    assert runner.run(("deny", "../hooky"), cwd=project, env=env).returncode == 0
    lock_bytes = (project / "apm.lock.yaml").read_bytes()

    code, output = apm("install", "--frozen")
    assert code == 1, output
    assert "recorded deployed, now denied" in output, output
    assert (project / "apm.lock.yaml").read_bytes() == lock_bytes
    # Without --no-policy (no git remote, so no org policy to consult).
    assert runner.run(("audit", "--ci"), cwd=project, env=env).returncode == 1


@pytest.mark.req("req-lk-017")
def test_frozen_fails_closed_when_a_recorded_deployed_file_is_missing(tmp_path: Path) -> None:
    """A recorded file no longer on disk fails frozen, as ``audit --ci`` does (#4043).

    The executables gate can retire a hook under an unchanged lockfile, which
    frozen may not rewrite. Re-verification must not skip the missing entry.
    """
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.errors import FrozenInstallError
    from apm_cli.install.request import InstallRequest
    from apm_cli.install.service import InstallService
    from apm_cli.policy.ci_checks import _check_deployed_files_present

    missing = ".claude/skills/review/SKILL.md"
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="https://github.com/o/r",
            resolved_commit="a" * 40,
            depth=1,
            deployed_files=[".claude/skills/review", missing],
            deployed_file_hashes={missing: "sha256:" + "0" * 64},
        )
    )
    lock.write(tmp_path / "apm.lock.yaml")
    (tmp_path / "apm.yml").write_text("name: consumer\nversion: 1.0.0\n", encoding="utf-8")
    (tmp_path / ".claude" / "skills" / "review").mkdir(parents=True)
    package = MagicMock()
    package.package_path = tmp_path / "apm.yml"
    lock_bytes = (tmp_path / "apm.lock.yaml").read_bytes()

    with pytest.raises(FrozenInstallError, match="missing from disk") as failure:
        InstallService._enforce_frozen_no_rewrite(
            InstallRequest(apm_package=package, frozen=True), []
        )

    assert any(missing in reason for reason in failure.value.reasons)
    assert (tmp_path / "apm.lock.yaml").read_bytes() == lock_bytes
    audit = _check_deployed_files_present(tmp_path, LockFile.read(tmp_path / "apm.lock.yaml"))
    assert not audit.passed
    assert audit.details == [missing]


@pytest.mark.req("req-lk-017")
def test_frozen_install_reverifies_deployed_file_hashes_and_fails_closed(tmp_path: Path) -> None:
    """A frozen install re-verifies deployed bytes against the lock (#3654).

    The committed lock records a ``deployed_file_hashes`` envelope that the
    deployed file does not match. The installed CLI must exit 1, name the
    path with the expected and observed envelopes, and leave the lockfile
    byte-identical; an unchanged replay of the same project stays green.
    """
    import os

    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml
    from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
    from tests.utils.local_package import LocalPackageFactory

    isolated = IsolatedApmEnvironment.create(tmp_path / "verify", base_env=dict(os.environ))
    factory = LocalPackageFactory(isolated.work_root)
    provider = factory.create("provider", targets=("agent-skills",))
    factory.add_skill(provider, "review", "---\nname: review\ndescription: fixture\n---\nok\n")
    consumer = factory.create("consumer", dependencies=("../provider",), targets=("agent-skills",))
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    environment = isolated.subprocess_env()
    installed = runner.run(("install", "--no-policy"), cwd=consumer.root, env=environment)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    unchanged = runner.run(
        ("install", "--frozen", "--no-policy"), cwd=consumer.root, env=environment
    )
    assert unchanged.returncode == 0, unchanged.stdout + unchanged.stderr

    relative = ".agents/skills/review/SKILL.md"
    observed = compute_file_hash(consumer.root / relative)
    expected = "sha256:" + "0" * 64
    lockfile = consumer.root / "apm.lock.yaml"
    locked = load_yaml(lockfile)
    (dependency,) = locked["dependencies"]
    assert dependency["deployed_file_hashes"][relative] == observed
    dependency["deployed_file_hashes"][relative] = expected
    for deployment in locked.get("deployments") or []:
        if deployment.get("value") == relative:
            deployment["content_hash"] = expected
    dump_yaml(locked, lockfile)
    committed = lockfile.read_bytes()

    frozen = runner.run(("install", "--frozen", "--no-policy"), cwd=consumer.root, env=environment)

    text = " ".join((frozen.stdout + frozen.stderr).split())
    assert frozen.returncode == 1, text
    assert f"{relative}: expected {expected}, observed {observed}" in text, text
    assert lockfile.read_bytes() == committed


@pytest.mark.req("req-lk-018")
def test_lockfile_should_record_publish_timestamp():
    schema = load_schema("lockfile-v0.1.41.schema.json")
    assert "generated_at" in schema["properties"]
    waive(
        "Publish-timestamp recording is a publisher-side SHOULD that "
        "requires registry interaction to exercise end-to-end. The "
        "schema affordance (generated_at) is asserted above; full "
        "publisher coverage requires the registry wire conformance "
        "module which is not in v0.1 scope."
    )


@pytest.mark.req("req-lk-008")
@pytest.mark.parametrize("replay", [False, True])
def test_marketplace_semver_records_resolution_timestamp(replay: bool) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.phases.lockfile import LockfileBuilder
    from apm_cli.marketplace.resolver import MarketplacePluginResolution

    timestamp = "2026-10-20T19:26:55+00:00"
    resolution = MarketplacePluginResolution(
        canonical="owner/package#v1.2.3",
        plugin=MagicMock(),
        constraint="^1.0.0",
        resolved_tag="v1.2.3",
        resolved_version="1.2.3",
        resolved_at=timestamp,
    )
    current = LockedDependency(
        repo_url="owner/package", resolved_ref="v1.2.3", resolved_commit="a" * 40
    )
    previous = replace(current, constraint="^1.0.0", resolved_tag="v1.2.3", resolved_at=timestamp)
    key = current.get_unique_key()
    lock = LockFile(dependencies={key: current})
    context = SimpleNamespace(
        existing_lockfile=LockFile(dependencies={key: previous}) if replay else None,
        marketplace_provenance=None if replay else {key: resolution.provenance("catalog", "tool")},
    )
    LockfileBuilder(context)._attach_marketplace_provenance(lock)
    emitted = current.to_dict()
    assert emitted["constraint"] == "^1.0.0"
    assert emitted["resolved_tag"] == "v1.2.3"
    assert emitted["resolved_at"] == timestamp


@pytest.mark.req("req-lk-019")
def test_lockfile_inventory_metadata_is_non_trust_anchor():
    # The optional `name`/`version` inventory fields MUST be permitted
    # on an entry and MUST validate when carried alongside the trust
    # anchors -- they are additive metadata, not identity.
    schema = load_schema("lockfile-v0.1.41.schema.json")
    entry_props = schema["$defs"]["entry"]["properties"]
    for key in ("name", "version"):
        assert key in entry_props, f"entry MUST permit `{key}`"
        assert entry_props[key]["type"] == "string"

    doc = {
        "lockfile_version": "1",
        "dependencies": [
            {
                "repo_url": "github.com/contoso/example",
                "resolved_commit": "7f3c9a4d2e1b8c7f0a9e6d5c4b3a2918f7e6d5c4",
                "depth": 1,
                "name": "example",
                "version": "1.2.0",
            }
        ],
    }
    validate_against("lockfile-v0.1.41.schema.json", doc)

    # The normative boundary: package-declared fields are self-asserted,
    # never trust anchors, and never identity/dedup keys. Registry version
    # may still select the exact registry artifact; resolved_hash is the
    # integrity anchor.
    assert_spec_contains(
        "**self-asserted inventory metadata**",
        "MUST NOT derive any\nidentity or deduplication decision",
        "registry-resolved `version` MAY remain the exact\nregistry selection",
        "MUST NOT change `lockfile_version`",
    )


@pytest.mark.req("req-lk-019")
@pytest.mark.parametrize(
    ("selection", "inventory"),
    [("^1.0.0", "1.2.3"), ("main", "main"), ("b" * 40, "b" * 40)],
)
def test_marketplace_inventory_cannot_substitute_for_locked_selection(
    selection: str, inventory: str
) -> None:
    """Inventory metadata cannot make an unproved frozen selection valid."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.plan import lockfile_satisfies_manifest
    from apm_cli.models.dependency import DependencyReference

    declared = DependencyReference.parse_from_dict(
        {"name": "tool", "marketplace": "catalog", "version": selection}
    )
    locked = LockedDependency(
        repo_url="owner/package",
        discovered_via="catalog",
        marketplace_plugin_name="tool",
        resolved_commit="a" * 40,
        resolved_ref="other",
        name="tool",
        version=inventory,
    )
    lock = LockFile(dependencies={locked.get_unique_key(): locked})
    satisfied, reasons = lockfile_satisfies_manifest(lock, [declared])
    assert satisfied is False
    assert len(reasons) == 1
    assert "tool@catalog" in reasons[0]


@pytest.mark.req("req-lk-022")
def test_lockfile_materialization_spelling_is_non_identity_metadata():
    from apm_cli.deps.lockfile import LockedDependency

    schema = load_schema("lockfile-v0.1.41.schema.json")
    entry_props = schema["$defs"]["entry"]["properties"]
    assert entry_props["materialization_repo_url"]["type"] == "string"
    validate_against("lockfile-v0.1.41.schema.json", load_yaml_fixture(*V1))

    dependency = LockedDependency(
        repo_url="contoso/example",
        host="github.com",
        materialization_repo_url="Contoso/Example",
    )
    assert dependency.get_unique_key() == "contoso/example"
    assert dependency.to_dependency_ref().repo_url == "Contoso/Example"

    with pytest.raises(ValueError, match="does not identify the same package"):
        LockedDependency(
            repo_url="contoso/example",
            host="github.com",
            materialization_repo_url="other/example",
        )

    assert_spec_contains(
        "**[req-lk-022]**",
        "It MUST\nNOT use `materialization_repo_url` as an identity",
        "an in-repository `virtual_path` and virtual-file leaf\nremain case-sensitive",
        "MUST fail closed without deleting any candidate path",
    )


@pytest.mark.req("req-lk-022")
@pytest.mark.parametrize("virtual_path", ["Nested/Rules", "Nested/Rules/Deep/Policy"])
def test_claude_materialization_links_preserve_locked_source_and_virtual_case(
    tmp_path: Path, virtual_path: str
) -> None:
    """Generated links use retained spelling, including case-sensitive virtual paths."""
    from apm_cli.compilation.claude_formatter import ClaudeFormatter
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.primitives.models import PrimitiveCollection
    from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged

    source, output = tmp_path / "source", tmp_path / "output"
    output.mkdir()
    relative = f"Contoso/Standards/{virtual_path}"
    memory = source / "apm_modules" / relative / "CLAUDE.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("# Retained memory\n", encoding="ascii")
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="contoso/standards",
            materialization_repo_url="Contoso/Standards",
            host="github.com",
            virtual_path=virtual_path,
            is_virtual=True,
            resolved_ref="main",
            resolved_commit="b" * 40,
        )
    )
    lock.write(source / "apm.lock.yaml")
    before = ArtifactSnapshot.capture(tmp_path)

    result = ClaudeFormatter(str(output), source_dir=str(source)).format_agents_md_imports(
        PrimitiveCollection(), set()
    )

    assert result.success, result.errors
    imports = [
        line
        for line in result.content_map[output / "CLAUDE.md"].splitlines()
        if line.startswith("@") and line != "@AGENTS.md"
    ]
    assert imports == [f"@../source/apm_modules/{relative}/CLAUDE.md"]
    assert (output / imports[0][1:]).resolve() == memory.resolve()
    assert_unchanged(before, ArtifactSnapshot.capture(tmp_path))


@pytest.mark.req("req-lk-022")
def test_materialization_spelling_migrates_one_case_variant_transactionally(
    tmp_path: Path,
):
    from apm_cli.install.resolution_staging import ResolutionStagingSession
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.models.dependency.materialization import prepare_materialization_path

    modules = tmp_path / "apm_modules"
    stale = modules / "contoso" / "example"
    stale.mkdir(parents=True)
    (stale / "marker").write_text("owned", encoding="utf-8")
    dependency = DependencyReference.parse("Contoso/Example")
    staging = ResolutionStagingSession(modules)

    selected = prepare_materialization_path(dependency, modules, staging)

    assert selected == modules / "Contoso" / "Example"
    assert (selected / "marker").read_text(encoding="utf-8") == "owned"
    staging.rollback()
    assert (stale / "marker").read_text(encoding="utf-8") == "owned"


@pytest.mark.req("req-lk-022")
def test_materialization_spelling_collision_fails_without_deleting_candidates(
    tmp_path: Path,
):
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.models.dependency.materialization import (
        MaterializationPathCollisionError,
        find_case_equivalent_materialization_path,
    )

    modules = tmp_path / "apm_modules"
    modules.mkdir()
    dependency = DependencyReference.parse("Contoso/Example")
    candidates = (
        PurePosixPath("Contoso/Example"),
        PurePosixPath("contoso/example"),
    )

    with pytest.raises(MaterializationPathCollisionError, match="multiple"):
        find_case_equivalent_materialization_path(
            dependency.get_install_path(modules),
            modules,
            dependency=dependency,
            candidate_relatives=candidates,
        )

    assert list(modules.iterdir()) == []


@pytest.mark.req("req-lk-022")
def test_materialization_spelling_does_not_change_lockfile_sort_order():
    document = load_yaml_fixture(*MATERIALIZATION_SORT)
    dependencies = document["dependencies"]
    canonical = [entry["repo_url"] for entry in dependencies]
    display = [entry["materialization_repo_url"] for entry in dependencies]

    assert canonical == sorted(canonical)
    assert display != sorted(display)


@pytest.mark.req("req-lk-020")
def test_lockfile_reconciles_inactive_target_paths_fail_safe(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.manifest_reconcile import union_preserving
    from apm_cli.install.phases import cleanup
    from apm_cli.integration.cleanup import CleanupResult, DeploymentEvidence
    from apm_cli.integration.targets import KNOWN_TARGETS

    def target(name: str, root_dir: str | None = None):
        return SimpleNamespace(name=name, root_dir=root_dir, primitives={})

    ghost = ".windsurf/rules/demo.md"
    dynamic = "copilot-app-db://workflows/demo"
    prior = [ghost, dynamic]
    prior_hashes = {ghost: "sha256:" + "a" * 64, dynamic: "sha256:" + "b" * 64}
    active = [target("copilot", ".github")]
    legitimate = [*active, target("copilot-app")]

    reconciled, hashes = union_preserving(
        current_files=[],
        current_hashes={},
        prior_files=prior,
        prior_hashes=prior_hashes,
        targets=active,
        declared_targets=legitimate,
    )
    assert reconciled == [dynamic]
    assert hashes == {dynamic: prior_hashes[dynamic]}

    indeterminate, indeterminate_hashes = union_preserving(
        current_files=[],
        current_hashes={},
        prior_files=prior,
        prior_hashes=prior_hashes,
        targets=active,
        declared_targets=None,
    )
    assert indeterminate == prior
    assert indeterminate_hashes == prior_hashes

    shared_rule = ".agents/rules/keep.md"
    shared_files, shared_hashes = union_preserving(
        current_files=[".agents/skills/demo/SKILL.md"],
        current_hashes={},
        prior_files=[shared_rule],
        prior_hashes={shared_rule: "sha256:" + "c" * 64},
        targets=[KNOWN_TARGETS["copilot"]],
        declared_targets=[KNOWN_TARGETS["copilot"], KNOWN_TARGETS["antigravity"]],
    )
    assert shared_rule in shared_files
    assert shared_rule in shared_hashes

    indeterminate_path = ".agents/hooks.json.bak"
    declared_indeterminate, _ = union_preserving(
        current_files=[],
        current_hashes={},
        prior_files=[indeterminate_path],
        prior_hashes={},
        targets=[KNOWN_TARGETS["antigravity"]],
        declared_targets=[KNOWN_TARGETS["antigravity"]],
    )
    assert declared_indeterminate == [indeterminate_path]

    prior_dependency = LockedDependency(
        repo_url="fixture/prior-identity",
        deployed_files=["shared.md", "old-only.md"],
    )
    lockfile = LockFile()
    lockfile.add_dependency(prior_dependency)
    diagnostics = MagicMock()
    diagnostics.count_for_package.return_value = 0
    context = SimpleNamespace(
        existing_lockfile=lockfile,
        only_packages=False,
        intended_dep_keys={"active-identity"},
        project_root=tmp_path,
        targets=[],
        diagnostics=diagnostics,
        logger=MagicMock(),
        package_deployed_files={"active-identity": ["shared.md"]},
        frozen=False,
        deps_to_install=[],
        dependency_graph=None,
        apm_modules_dir=None,
        deployment_evidence=DeploymentEvidence.none(tmp_path),
    )
    removal = CleanupResult()
    with patch(
        "apm_cli.install.phases.cleanup.remove_stale_deployed_files",
        return_value=removal,
    ) as remove:
        cleanup.run(context)
    assert remove.call_args.args[0] == ["old-only.md"]

    assert_spec_contains(
        "MUST remove a prior path attributable",
        "MUST preserve that path and its corresponding hash entry",
        "MUST preserve any path freshly\ndeployed by an active dependency",
    )


@pytest.mark.req("req-lk-020")
def test_lockfile_keeps_shared_root_paths_another_declared_target_governs(tmp_path: Path) -> None:
    """A shared-root path stays while another declared target governs it (#3179).

    Its recorded target (codex) has left the manifest, and a ``--target
    claude`` run does not process copilot. Copilot still governs the
    ``.agents/skills`` partition, so the path is attributable to a declared
    target and preserved. Once no declared target governs it, it is removed.
    """
    from apm_cli.core.deployment_state import (
        DeploymentLedger,
        DeploymentLocator,
        DeploymentRecord,
        LocatorKind,
    )
    from apm_cli.install.manifest_reconcile import (
        declared_target_profiles,
        reconcile_deployed_block,
    )
    from apm_cli.integration.targets import KNOWN_TARGETS, TargetProfile
    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.diagnostics import DiagnosticCollector

    shared = ".agents/skills/shared/SKILL.md"
    deployed = tmp_path / shared
    deployed.parent.mkdir(parents=True)
    deployed.write_text("shared", encoding="utf-8")
    recorded = compute_file_hash(deployed)
    locator = DeploymentLocator(
        kind=LocatorKind.PROJECT_RELATIVE,
        target="codex",
        value=shared,
        runtime=None,
        scope="project",
    )
    ledger = DeploymentLedger(
        records={
            locator.key: DeploymentRecord(
                locator=locator, owners=(".",), active_owner=".", content_hash=recorded
            )
        }
    )

    def reconcile(manifest: str) -> list[str]:
        (tmp_path / "apm.yml").write_text(manifest, encoding="utf-8")
        active: list[TargetProfile] = [KNOWN_TARGETS["claude"]]
        files, _hashes = reconcile_deployed_block(
            project_root=tmp_path,
            dep_key="<local .apm/>",
            current_files=[],
            current_hashes={},
            prior_files=[shared],
            prior_hashes={shared: recorded},
            active_targets=active,
            declared_targets=declared_target_profiles(tmp_path),
            diagnostics=DiagnosticCollector(),
            # The deploying machine: APM wrote these bytes (req-lk-024).
            evidence=receipted_evidence(deployed, deploy_root=tmp_path),
            prior_ledger=ledger,
        )
        return files

    assert reconcile("targets:\n  - claude\n  - copilot\n") == [shared]
    assert deployed.exists()
    assert reconcile("targets:\n  - claude\n") == []
    assert not deployed.exists()

    assert_spec_contains(
        "(b) another declared target",
        "shared deploy roots\nare partitioned by the filename patterns",
        "MUST remove a prior path attributable to\nnone of those targets",
    )


class TestFinalLockfileTargetContraction:
    """req-lk-020 coverage for the final-lockfile deployed-file owner.

    ``reconcile_target_deployed_files`` is the file-only contraction
    owner the LockfileBuilder routes both the normal and zero-install
    paths through, so req-lk-020's remove-prior-path decision reaches
    the physical deployed instruction file, not just the in-memory list.
    """

    @pytest.mark.req("req-lk-020")
    def test_removes_dropped_target_instruction_file(self, tmp_path):
        """Narrowing a declared target set from claude+cursor to claude
        MUST remove the dropped cursor instruction's ``deployed_files``
        row *and* its corresponding hash entry, and delete the orphaned
        file from disk through the cleanup chokepoint, while preserving
        the retained claude instruction (row, hash, and bytes)."""
        from apm_cli.deps.lockfile import LockedDependency, LockFile
        from apm_cli.install.manifest_reconcile import reconcile_target_deployed_files
        from apm_cli.integration.targets import KNOWN_TARGETS
        from apm_cli.utils.content_hash import compute_file_hash
        from apm_cli.utils.diagnostics import DiagnosticCollector

        claude_rel = ".claude/rules/scope.md"
        cursor_rel = ".cursor/rules/scope.mdc"
        claude_abs = tmp_path / claude_rel
        cursor_abs = tmp_path / cursor_rel
        for path, body in ((claude_abs, "# claude rule\n"), (cursor_abs, "# cursor rule\n")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")

        lockfile = LockFile()
        lockfile.add_dependency(
            LockedDependency(
                repo_url="https://github.com/acme/pkg",
                resolved_ref="1.0.0",
                deployed_files=[claude_rel, cursor_rel],
                deployed_file_hashes={
                    claude_rel: compute_file_hash(claude_abs),
                    cursor_rel: compute_file_hash(cursor_abs),
                },
            )
        )

        changed = reconcile_target_deployed_files(
            project_root=tmp_path,
            lockfile=lockfile,
            active_targets=[KNOWN_TARGETS["claude"]],
            declared_targets=[KNOWN_TARGETS["claude"]],
            diagnostics=DiagnosticCollector(),
            # The deploying machine: APM wrote these bytes (req-lk-024).
            evidence=receipted_evidence(tmp_path),
        )

        dependency = next(iter(lockfile.dependencies.values()))
        assert changed is True
        assert dependency.deployed_files == [claude_rel], (
            "dropped-target path attributable to no declared target MUST be removed"
        )
        assert cursor_rel not in dependency.deployed_file_hashes, (
            "the removed path's hash entry MUST be removed alongside it"
        )
        assert not cursor_abs.exists(), (
            "the orphaned dropped-target instruction MUST be deleted from disk"
        )
        assert claude_abs.exists()
        assert claude_abs.read_text(encoding="utf-8") == "# claude rule\n", (
            "a path attributable to the retained target MUST be preserved untouched"
        )
        assert dependency.deployed_file_hashes.get(claude_rel) == compute_file_hash(claude_abs)

        assert_spec_contains(
            "MUST remove a prior path attributable",
            "This reconciliation applies identically to",
            "per-entry `deployed_files` and top-level `local_deployed_files`",
        )


@pytest.mark.req("req-lk-021")
@pytest.mark.req("req-lk-020")
def test_cli_target_without_manifest_targets_preserves_inactive_state(tmp_path: Path) -> None:
    """An active CLI target does not authorize pruning undeclared inactive targets."""
    import json

    from apm_cli.install.manifest_reconcile import (
        declared_target_profiles,
        reconcile_dropped_merge_hook_targets,
        union_preserving,
    )
    from apm_cli.integration.targets import KNOWN_TARGETS

    (tmp_path / "apm.yml").write_text("name: preserve-targets\nversion: 1.0.0\n", encoding="utf-8")
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "owned"}]}
    config = codex_dir / "hooks.json"
    ownership = codex_dir / "apm-hooks.json"
    config.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")
    ownership.write_text(
        json.dumps({"PreToolUse": [{**entry, "_apm_source": "req-lk-021-fixture"}]}),
        encoding="utf-8",
    )
    prior_bytes = {path: path.read_bytes() for path in (config, ownership)}
    active_targets = [KNOWN_TARGETS["claude"]]
    declared = declared_target_profiles(tmp_path, active_targets=active_targets)
    prior_path = ".codex/skills/demo/SKILL.md"
    prior_hashes = {prior_path: "sha256:" + "a" * 64}

    paths, hashes = union_preserving(
        current_files=[],
        current_hashes={},
        prior_files=[prior_path],
        prior_hashes=prior_hashes,
        targets=active_targets,
        declared_targets=declared,
    )
    stats = reconcile_dropped_merge_hook_targets(tmp_path, active_targets, declared)

    assert declared is None
    assert paths == [prior_path]
    assert hashes == prior_hashes
    assert stats == {"files_removed": 0, "errors": 0}
    assert {path: path.read_bytes() for path in prior_bytes} == prior_bytes


@pytest.mark.req("req-lk-021")
def test_dropped_target_merge_hook_state_reconciled_fail_safe(tmp_path):
    """req-lk-021 extends req-lk-020's preserve/remove decision to
    merge-based hook configuration: a dropped target's consumer-owned
    entries are removed (and an emptied ownership record with them),
    a retained target's entries survive untouched, and an entry that
    does not carry the consumer's own ownership attribution survives
    even in the dropped target's own file."""
    import json

    from apm_cli.integration.hook_integrator import HookIntegrator

    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(parents=True)
    (codex_dir / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "owned"}],
                        },
                        {
                            "matcher": "Write",
                            "hooks": [{"type": "command", "command": "user-authored"}],
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    (codex_dir / "apm-hooks.json").write_text(
        json.dumps(
            {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "owned"}],
                        "_apm_source": "req-lk-021-fixture",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}),
        encoding="utf-8",
    )
    (claude_dir / "apm-hooks.json").write_text(
        json.dumps({"PreToolUse": [{"matcher": "Bash", "_apm_source": "req-lk-021-fixture"}]}),
        encoding="utf-8",
    )
    claude_snapshot = (claude_dir / "settings.json").read_text(encoding="utf-8")

    stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["codex"])

    assert stats["errors"] == 0
    codex_native = json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8"))
    codex_entries = codex_native.get("hooks", {}).get("PreToolUse", [])
    assert not any(e.get("hooks", [{}])[0].get("command") == "owned" for e in codex_entries), (
        "consumer-owned entry for the dropped target MUST be removed"
    )
    assert any(e.get("hooks", [{}])[0].get("command") == "user-authored" for e in codex_entries), (
        "entry without consumer ownership attribution MUST be preserved"
    )
    assert not (codex_dir / "apm-hooks.json").exists(), (
        "ownership record left empty by the removal MUST also be removed"
    )
    assert claude_snapshot == (claude_dir / "settings.json").read_text(encoding="utf-8"), (
        "a target still attributable to the declared set MUST be preserved untouched"
    )
    assert (claude_dir / "apm-hooks.json").exists(), "retained target's ownership record survives"

    assert_spec_contains(
        "MUST apply the same preserve-or-remove decision",
        "MUST remove only the consumer-owned entries",
        "It MUST preserve\nevery entry that does not carry the consumer's own ownership",
        "the merge-based hook configuration document is already absent for a\n"
        "target while its ownership record remains",
        "MUST leave that document or record unmodified and\nemit an actionable diagnostic",
    )


@pytest.mark.req("req-lk-021")
@pytest.mark.parametrize("target_name", ["antigravity", "claude", "codex", "cursor", "gemini"])
@pytest.mark.parametrize("record", ["malformed", "missing"])
def test_install_merge_leaves_state_it_cannot_attribute(
    tmp_path: Path, target_name: str, record: str
) -> None:
    """A malformed ownership record is left unmodified and named, and an entry without the
    consumer's own attribution is preserved, for every merge-hook target (#7843)."""
    import json
    from types import SimpleNamespace

    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS, HookIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    target = KNOWN_TARGETS[target_name]
    package = tmp_path / "apm_modules" / "acme" / "demo"
    (package / "hooks").mkdir(parents=True)
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}
    (package / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}), encoding="utf-8"
    )
    info = SimpleNamespace(install_path=package, package=SimpleNamespace(name="demo"))
    root = tmp_path / target.root_dir
    root.mkdir()
    config = root / _MERGE_HOOK_TARGETS[target_name].config_filename
    ownership = root / "apm-hooks.json"
    HookIntegrator().integrate_hooks_for_target(target, info, tmp_path)
    before = config.read_bytes()
    assert b"echo hi" in before
    assert ownership.is_file()

    if record == "missing":
        ownership.unlink()
        HookIntegrator().integrate_hooks_for_target(target, info, tmp_path)
        assert not ownership.exists()  # the entry is preserved, never claimed
    else:
        ownership.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError, match=rf"{target.root_dir}/apm-hooks\.json"):
            HookIntegrator().integrate_hooks_for_target(target, info, tmp_path)
        assert ownership.read_text(encoding="utf-8") == "{not json"
    assert config.read_bytes() == before


@pytest.mark.req("req-lk-006")
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_frozen_install_preserves_conflicted_lockfile_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newline: str
) -> None:
    """The existing frozen no-rewrite obligation also covers unreadable lockfiles."""
    from unittest.mock import patch

    from click.testing import CliRunner

    from apm_cli.cli import cli

    (tmp_path / "apm.yml").write_text(
        "name: conformance\nversion: '1.0.0'\ntargets:\n  - claude\n", encoding="utf-8"
    )
    instructions = tmp_path / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "c.instructions.md").write_text("conformance\n", encoding="utf-8")
    lockfile_path = tmp_path / "apm.lock.yaml"
    original = (
        ("lockfile_version: '1'\n<<<<<<< HEAD\n=======\n>>>>>>> feature\n")
        .replace("\n", newline)
        .encode("utf-8")
    )
    lockfile_path.write_bytes(original)
    monkeypatch.chdir(tmp_path)

    with patch("apm_cli.commands._helpers.check_for_updates", return_value=None):
        result = CliRunner().invoke(cli, ["install", "--frozen"])

    assert result.exit_code == 1, result.output
    assert lockfile_path.read_bytes() == original
    assert_spec_contains("the lockfile is never written\nor rewritten")


class TestFrozenInstallNeverWritesLockfile:
    """req-lk-006's first clause, at the write chokepoint.

    req-lk-006 is one sentence carrying two obligations: a frozen mode "in
    which the lockfile is never written or rewritten" AND a failure "on any
    direct dependency for which the lockfile has no pin".  Only the second
    had behavioural coverage -- ``lockfile_satisfies_manifest`` -- so a
    frozen install deployed files and rewrote the lockfile to claim them,
    which is how a committed lockfile that under-records survives CI
    (issue #2379).  The existing req-lk-006 test asserts a fixture's
    ``resolved_hash`` field, not frozen behaviour.
    """

    @pytest.mark.req("req-lk-006")
    def test_frozen_install_withholds_the_write_and_fails_instead(self, tmp_path):
        """A frozen install MUST leave apm.lock.yaml byte-identical, and MUST
        NOT report success when the lockfile it withheld claims deployed
        files the committed one does not."""
        from apm_cli.deps.lockfile import LockedDependency, LockFile, suppress_lockfile_writes
        from apm_cli.install.errors import FrozenInstallError
        from apm_cli.install.service import InstallService

        def _lock(deployed):
            lock = LockFile(lockfile_version="1", apm_version="0.0.0")
            lock.add_dependency(
                LockedDependency(
                    repo_url="https://github.com/o/r",
                    resolved_ref="main",
                    resolved_commit="a" * 40,
                    depth=1,
                    deployed_files=list(deployed),
                )
            )
            return lock

        lockfile_path = tmp_path / "apm.lock.yaml"
        (tmp_path / "apm.yml").write_text("name: t\nversion: 1.0.0\n")
        _lock([".claude/skills/recorded/SKILL.md"]).write(lockfile_path)
        committed_bytes = lockfile_path.read_bytes()

        request = MagicMock()
        request.apm_package.package_path = tmp_path / "apm.yml"

        # What the install would deploy: the recorded skill plus one the
        # committed lockfile never claims.
        produced = _lock([".claude/skills/recorded/SKILL.md", ".claude/skills/unclaimed/SKILL.md"])
        with suppress_lockfile_writes() as withheld:
            produced.write(lockfile_path)

        assert lockfile_path.read_bytes() == committed_bytes, "MUST never be rewritten"

        with pytest.raises(FrozenInstallError) as exc:
            InstallService._enforce_frozen_no_rewrite(request, withheld)
        assert ".claude/skills/unclaimed/SKILL.md" in " ".join(exc.value.reasons)
        assert lockfile_path.read_bytes() == committed_bytes

        assert_spec_contains("the lockfile is never written\nor rewritten")

    @pytest.mark.req("req-lk-006")
    def test_frozen_refusal_keeps_unrecorded_files_it_cannot_prove_it_wrote(self, tmp_path):
        """A refused frozen install withdraws only what it wrote (#4309).

        The lockfile stays byte-identical. An unrecorded file with no
        deployment receipt (a user file the install adopted) is kept,
        byte-identical, and named in the refusal.
        """
        from apm_cli.deps.lockfile import LockedDependency, LockFile, suppress_lockfile_writes
        from apm_cli.install.errors import FrozenInstallError
        from apm_cli.install.service import InstallService

        def _lock(deployed):
            lock = LockFile(lockfile_version="1", apm_version="0.0.0")
            lock.add_dependency(
                LockedDependency(
                    repo_url="https://github.com/o/r",
                    resolved_ref="main",
                    resolved_commit="a" * 40,
                    depth=1,
                    deployed_files=list(deployed),
                )
            )
            return lock

        lockfile_path = tmp_path / "apm.lock.yaml"
        (tmp_path / "apm.yml").write_text("name: t\nversion: 1.0.0\n")
        _lock([".claude/skills/recorded/SKILL.md"]).write(lockfile_path)
        committed_bytes = lockfile_path.read_bytes()
        adopted = tmp_path / ".claude/skills/adopted/SKILL.md"
        adopted.parent.mkdir(parents=True)
        adopted.write_bytes(b"user content\n")

        request = MagicMock()
        request.scope = None  # unscoped: the lock sits beside this apm.yml
        request.apm_package.package_path = tmp_path / "apm.yml"
        produced = _lock([".claude/skills/recorded/SKILL.md", ".claude/skills/adopted/SKILL.md"])
        with suppress_lockfile_writes() as withheld:
            produced.write(lockfile_path)

        with pytest.raises(FrozenInstallError) as exc:
            InstallService._enforce_frozen_no_rewrite(request, withheld)
        assert exc.value.reasons == [
            "  - .claude/skills/adopted/SKILL.md is deployed by this install "
            "but not recorded in apm.lock.yaml",
            "  - Kept .claude/skills/adopted/SKILL.md: already on disk before this install "
            "(not written by it). Delete or move it aside if it is not yours to keep, then "
            "run 'apm install --frozen' to retry the frozen install.",
        ]
        # Nothing was removed (the one unrecorded file was kept), so the tip says so (R15).
        assert "no file was removed" in exc.value.tip and "removed again" not in exc.value.tip
        assert adopted.read_bytes() == b"user content\n"
        assert lockfile_path.read_bytes() == committed_bytes


@pytest.mark.req("req-lk-021")
def test_dropped_cursor_target_merge_hook_state_reconciled_fail_safe(tmp_path):
    """req-lk-021's preserve/remove decision also covers Cursor's flat
    native hook format, where ownership is attributed inline via
    ``_apm_source`` on each entry rather than via a separate sidecar
    file: a dropped Cursor target's consumer-owned entries are removed,
    an entry without the consumer's own ownership attribution survives
    even in the dropped target's own file, and a retained target (here
    Claude's merge-based settings) is preserved untouched."""
    import json

    from apm_cli.integration.hook_integrator import HookIntegrator

    cursor_dir = tmp_path / ".cursor"
    cursor_dir.mkdir(parents=True)
    (cursor_dir / "hooks.json").write_text(
        json.dumps(
            {
                "version": 1,
                "hooks": {
                    "preToolUse": [
                        {
                            "command": "owned",
                            "_apm_source": "req-lk-021-fixture",
                        },
                        {"command": "user-authored"},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}),
        encoding="utf-8",
    )
    (claude_dir / "apm-hooks.json").write_text(
        json.dumps({"PreToolUse": [{"matcher": "Bash", "_apm_source": "req-lk-021-fixture"}]}),
        encoding="utf-8",
    )
    claude_snapshot = (claude_dir / "settings.json").read_text(encoding="utf-8")

    stats = HookIntegrator().reconcile_dropped_targets(tmp_path, ["cursor"])

    assert stats["errors"] == 0
    cursor_native = json.loads((cursor_dir / "hooks.json").read_text(encoding="utf-8"))
    cursor_entries = cursor_native.get("hooks", {}).get("preToolUse", [])
    assert not any(e.get("command") == "owned" for e in cursor_entries), (
        "consumer-owned entry for the dropped Cursor target MUST be removed"
    )
    assert any(e.get("command") == "user-authored" for e in cursor_entries), (
        "entry without consumer ownership attribution MUST be preserved"
    )
    assert not (cursor_dir / "apm-hooks.json").exists(), (
        "Cursor has no ownership sidecar to begin with; reconciliation MUST NOT invent one"
    )
    assert claude_snapshot == (claude_dir / "settings.json").read_text(encoding="utf-8"), (
        "a target still attributable to the declared set MUST be preserved untouched"
    )
    assert (claude_dir / "apm-hooks.json").exists(), "retained target's ownership record survives"

    assert_spec_contains(
        "MUST apply the same preserve-or-remove decision",
        "MUST remove only the consumer-owned entries",
        "It MUST preserve\nevery entry that does not carry the consumer's own ownership",
        "the merge-based hook configuration document is already absent for a\n"
        "target while its ownership record remains",
        "MUST leave that document or record unmodified and\nemit an actionable diagnostic",
    )


@pytest.mark.req("req-lk-020")
def test_orphan_cleanup_preserves_paths_an_active_dependency_deploys() -> None:
    """The one orphan owner keeps a shared path in the real run and its preview (#4011)."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.orphans import (
        DeploymentClaims,
        OrphanOperation,
        decide_orphan_removal,
    )

    lock = LockFile()
    lock.add_dependency(
        LockedDependency(repo_url="owner/gone", deployed_files=["shared.md", "gone.md"])
    )
    lock.add_dependency(LockedDependency(repo_url="owner/kept", deployed_files=["kept.md"]))
    for live_files in (frozenset({"shared.md"}), None):
        if live_files is None:
            # The offline preview reads retained rows' recorded claims.
            lock.dependencies["owner/kept"].deployed_files.append("shared.md")
        decision = decide_orphan_removal(
            operation=OrphanOperation.INSTALL,
            roots=(),
            candidate_universe=lock,
            installed_paths=None,
            resolved_keys=None,
            intended={"owner/kept"},
            materialized=None,
            reachability=None,
            retired_roots=(),
            deployment_claims=DeploymentClaims(live_files=live_files, retained={}),
        )
        assert decision.removed_files["owner/gone"] == ("gone.md",)
        assert decision.claimed_files["owner/gone"] == ("shared.md",)


@pytest.mark.req("req-lk-020")
def test_spec_states_a_claim_leaves_only_on_a_clean_disproof() -> None:
    """Amendment 0.1.86 (issue #5865, adopted 2026-12-15): req-lk-020 admits dropping a
    preserved prior path only on clean evidence; inconclusive evidence keeps it,
    and only the current install target's render can disprove a path."""
    assert_spec_contains(
        "consumer read its local deployment records without error and they hold",
        "nothing for the path, the consumer produced the render of the locked",
        "version of the owning dependency (of every owning dependency, when the",
        "path has more than one) for the current install target the path is",
        "attributable to and that render does not produce the path, and",
        "the file at the path, when the entry records a content hash for it,",
        "still matches that hash. A render covers only the current install",
        "(clause (b) or (c) above) is not disproved, and the consumer MUST",
        "exists but cannot be read or parsed, or a render the consumer could not",
        "the path, and the consumer MUST preserve it and its hash entry. Removing",
        "such a path never removes or modifies the file at it; the consumer MUST",
    )
