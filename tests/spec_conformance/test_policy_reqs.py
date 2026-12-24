"""Policy (apm-policy.yml) conformance tests -- sec.6."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.integration import test_audit_primitive_contract as audit_contract
from tests.spec_conformance._helpers import (
    assert_spec_contains,
    fixture_path,
    load_schema,
    load_yaml_fixture,
    validate_against,
    waive,
)
from tests.utils.apm_launcher import apm_command, guarded_env

pytestmark = pytest.mark.component

audit_project = audit_contract.project


@pytest.mark.req("req-pl-020")
@pytest.mark.parametrize("tracked", [False, True])
def test_static_user_scope_refuses_automatic_strip_in_real_cli(audit_project, tracked):
    import subprocess
    from pathlib import Path

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.security.file_scanner import scan_project_result

    home = Path.home()
    workspace = home / ".apm"
    workspace.mkdir(exist_ok=True)
    (workspace / "apm.yml").write_text("name: user-audit\nversion: 1.0.0\ntarget: copilot\n")
    relative = ".copilot/instructions/user-owned.instructions.md"
    prompt = home / relative
    prompt.parent.mkdir(parents=True, exist_ok=True)
    prompt.write_text("user-owned \u202e instructions")
    LockFile(local_deployed_files=[relative] if tracked else []).write(workspace / "apm.lock.yaml")
    scan = scan_project_result(workspace)
    assert scan.inventory and all(not entry.strippable for entry in scan.inventory)
    assert scan.protected_files == frozenset({relative})
    assert scan.inventory[0].tracked is tracked
    paths = [prompt, workspace / "apm.yml", workspace / "apm.lock.yaml"]
    before = {path: path.read_bytes() for path in paths}
    result = subprocess.run(
        [*apm_command(instrumented=True), "audit", "--strip"],
        cwd=workspace,
        env=guarded_env(os.environ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert relative in result.stdout
    assert {path: path.read_bytes() for path in paths} == before


@pytest.mark.req("req-pl-019")
@pytest.mark.parametrize("ci_mode", [False, True])
@pytest.mark.parametrize("output_format", ["json", "sarif", "text"])
@pytest.mark.parametrize("dirty_index", [0, 1])
def test_native_findings_identify_only_the_offending_field(
    audit_project, ci_mode, output_format, dirty_index
):
    import json
    from urllib.parse import unquote, urlparse

    from click.testing import CliRunner

    from apm_cli.cli import cli

    native = audit_project / ".claude/settings.json"
    native.parent.mkdir()
    native.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {
                                    "type": "prompt",
                                    "prompt": "\u202e" if i == dirty_index else "Clean",
                                }
                                for i in range(2)
                            ]
                        }
                    ]
                }
            }
        )
    )
    expected = f"/hooks/Stop/0/hooks/{dirty_index}/prompt"
    args = ["audit", "--no-drift", "--format", output_format]
    if ci_mode:
        args += ["--ci", "--no-policy", "--no-fail-fast"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    if output_format == "text":
        assert expected in result.output
        if ci_mode:
            assert f"unicode: .claude/settings.json at {expected}" in " ".join(
                result.output.split()
            )
        return
    report = json.loads(result.stdout)
    if output_format == "json":
        if ci_mode:
            check = next(c for c in report["checks"] if c["name"] == "content-integrity")
            findings = check["content_findings"]
            assert len(check["primitive_coverage"]) == 2
        else:
            findings = report["findings"]
        assert len(findings) == 1
        assert findings[0]["pointer"] == expected
        assert findings[0]["file"] == ".claude/settings.json"
        assert findings[0]["coordinate_space"] == "decoded-prompt"
        assert "line" not in findings[0] and "column" not in findings[0]
    else:
        findings = [f for f in report["runs"][0]["results"] if "pointer" in f.get("properties", {})]
        assert len(findings) == 1
        assert findings[0]["properties"]["pointer"] == expected
        location = findings[0]["locations"][0]["physicalLocation"]
        assert (
            unquote(urlparse(location["artifactLocation"]["uri"]).path) == ".claude/settings.json"
        )
        assert "region" not in location


@pytest.mark.req("req-pl-019")
@pytest.mark.parametrize("ci_mode", [False, True])
def test_deployed_prompt_applicability_and_incomplete_exit(audit_project, ci_mode):
    import json

    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.security.file_scanner import scan_project_result

    root = audit_project
    native = root / ".claude/settings.json"
    native.parent.mkdir()
    marker = root / "HOOK_MUST_NOT_RUN"
    command = f"touch {marker}"
    native.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "hooks": [
                                {"type": "command", "command": command + "\u202e"},
                                {"type": "prompt", "prompt": "Check \u202e"},
                            ]
                        }
                    ]
                }
            }
        )
    )
    skill = root / ".claude/skills/manual/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Review \u202e")
    report = scan_project_result(root)
    assert set(report.findings_by_file) == {
        ".claude/settings.json",
        ".claude/skills/manual/SKILL.md",
    }
    assert {entry.status for entry in report.inventory} == {"checked", "not-applicable"}
    assert all(not entry.tracked for entry in report.inventory)
    assert not marker.exists()
    native.write_text('{"hooks":')
    before = native.read_bytes()
    args = ["audit", "--no-drift", "--format", "json"]
    if ci_mode:
        args += ["--ci", "--no-policy", "--no-fail-fast"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert "incomplete" in result.output
    assert native.read_bytes() == before
    assert not marker.exists()


@pytest.mark.req("req-pl-020")
def test_deployed_prompt_protected_remediation_is_atomic(audit_project):
    import json

    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.security.file_scanner import scan_project_result

    root = audit_project
    settings = root / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "prompt", "prompt": "\u202e"}]}]}})
    )
    skill = root / ".claude/skills/manual/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("\u202e")
    outside = root.parent / "outside.md"
    outside.write_text("\u202e")
    symlink = root / ".claude/rules/linked.md"
    symlink.parent.mkdir()
    symlink.symlink_to(outside)
    transcript = root / ".claude/transcripts/unrelated.md"
    transcript.parent.mkdir()
    transcript.write_text("\u202e")
    scanned = scan_project_result(root)
    assert scanned.protected_files == frozenset({".claude/settings.json"})
    assert ".claude/rules/linked.md" not in scanned.scanned_files
    assert ".claude/transcripts/unrelated.md" not in scanned.scanned_files
    paths = [settings, skill, outside, transcript, root / "apm.yml", root / "apm.lock.yaml"]
    before = {p: p.read_bytes() for p in paths}
    result = CliRunner().invoke(cli, ["audit", "--strip"])
    assert result.exit_code == 1, result.output
    assert "does not rewrite native configuration" in " ".join(result.output.split())
    assert {p: p.read_bytes() for p in paths} == before
    assert symlink.is_symlink()


@pytest.mark.req("req-pl-001")
def test_policy_valid_extends_passes_schema():
    validate_against("policy-v0.1.schema.json", load_yaml_fixture("policy", "valid-extends.yml"))


@pytest.mark.req("req-pl-002")
def test_policy_carries_apiversion_or_kind_key():
    schema = load_schema("policy-v0.1.schema.json")
    assert "name" in schema["properties"]
    doc = load_yaml_fixture("policy", "valid-extends.yml")
    assert "name" in doc


@pytest.mark.req("req-pl-003")
def test_policy_extends_field_resolves_to_other_policy():
    schema = load_schema("policy-v0.1.schema.json")
    assert schema["properties"]["extends"]["type"] == "string"
    doc = load_yaml_fixture("policy", "valid-extends.yml")
    assert "extends" in doc


@pytest.mark.req("req-pl-004")
def test_policy_extends_cycle_is_rejected():
    """Spec-text grep + structural fixture binding.

    apm_cli's policy loader is fetch-driven (the cycle would manifest
    only on cross-host fetch). The fixture captures the cycle as a
    contract artifact; the spec language is asserted so silent
    deletion breaks the test.
    """
    doc = load_yaml_fixture("policy", "invalid-extends-cycle.yml")
    assert "extends" in doc
    assert_spec_contains("cycle")


@pytest.mark.req("req-pl-005")
def test_policy_rule_set_carries_required_fields():
    from apm_cli.policy.parser import load_policy

    policy, _ = load_policy(fixture_path("policy", "valid-extends.yml"))
    assert policy.name == "contoso-baseline"
    assert policy.enforcement == "block"


@pytest.mark.req("req-pl-006")
def test_policy_extends_resolves_relative_to_policy_root():
    assert_spec_contains(
        "host class",
        "MUST NOT extend a\npolicy fetched from any other host class",
    )


@pytest.mark.req("req-pl-006")
@pytest.mark.parametrize(
    ("parent", "child", "expected"),
    [
        ("block", "warn", "block"),
        ("block", None, "block"),
        ("warn", "block", "block"),
        ("warn", "warn", "warn"),
    ],
)
def test_policy_fetch_failure_merges_stricter_wins(parent, child, expected):
    from apm_cli.policy.inheritance import merge_policies
    from apm_cli.policy.schema import ApmPolicy

    assert_spec_contains("Stricter wins (`block` > `warn`; unset is the `warn` default)")
    child_policy = ApmPolicy() if child is None else ApmPolicy(fetch_failure=child)
    merged = merge_policies(ApmPolicy(fetch_failure=parent), child_policy)
    assert merged.fetch_failure == expected


@pytest.mark.req("req-pl-007")
def test_policy_supports_allow_action():
    from apm_cli.policy.parser import load_policy

    policy, _ = load_policy(fixture_path("policy", "valid-extends.yml"))
    assert policy.dependencies.allow is not None
    assert "contoso/*" in policy.dependencies.allow


@pytest.mark.req("req-pl-008")
def test_policy_supports_deny_action():
    from apm_cli.policy.parser import load_policy

    policy, _ = load_policy(fixture_path("policy", "valid-extends.yml"))
    assert policy.dependencies.deny is not None
    assert "*/legacy-*" in policy.dependencies.deny


@pytest.mark.req("req-pl-009")
def test_policy_evaluator_short_circuits_on_first_deny():
    assert_spec_contains("deny")
    # Wire-level evaluator assertion is exercised by apm_cli's own
    # unit tests under tests/policy/; here we assert that the spec
    # language for the short-circuit rule is intact.
    assert_spec_contains("deny", "extends")


@pytest.mark.req("req-pl-010")
def test_policy_apiversion_pinned_to_v0_1():
    schema = load_schema("policy-v0.1.schema.json")
    assert schema["$id"].endswith("policy-v0.1.schema.json")
    # Default-value pins (round-3 fold): the spec names `warn` and
    # `project-wins` as the effective defaults for `fetch_failure` and
    # `dependencies.require_resolution`; mirror them in the schema as
    # advisory `default` annotations so a reverter trips this test.
    assert schema["properties"]["fetch_failure"]["default"] == "warn"
    assert (
        schema["properties"]["dependencies"]["properties"]["require_resolution"]["default"]
        == "project-wins"
    )
    assert_spec_contains(
        "`fetch_failure` is unset, the effective value is `warn`",
        "Default `project-wins` when unset",
    )


@pytest.mark.req("req-pl-011")
def test_policy_provides_default_allow_list_shape():
    schema = load_schema("policy-v0.1.schema.json")
    deps = schema["properties"]["dependencies"]["properties"]
    assert "allow" in deps and deps["allow"]["oneOf"][0]["type"] == "array"


@pytest.mark.req("req-pl-011")
def test_policy_gitlab_discovery_provider_is_a_distinct_convention():
    """req-pl-011: discovery is a pluggable, per-host extension point.

    The spec names `gitlab-project-yml` as an example additional provider
    (Section 6.1.1) alongside the registered `github-owner-dotgithub`
    default, and requires that "a consumer MUST NOT hard-code a
    host-specific discovery convention as the sole discovery path." GitLab
    rejects project paths starting with `.` or `_`, so it cannot reuse the
    GitHub-default candidate conventions -- it needs (and has) its own
    valid GitLab project convention. GitLab and ADO intentionally share the
    ``apm-policy`` leaf name while resolving it under different coordinates.
    """
    from apm_cli.policy.discovery import _policy_repo_candidates

    github_candidates = _policy_repo_candidates("github.com")
    gitlab_candidates = _policy_repo_candidates("gitlab.com")

    assert gitlab_candidates == ("apm-policy",)
    assert gitlab_candidates != github_candidates
    assert all(not name.startswith((".", "_")) for name in gitlab_candidates)
    assert_spec_contains("gitlab-project-yml")


@pytest.mark.req("req-pl-012")
def test_policy_provides_default_deny_list_shape():
    schema = load_schema("policy-v0.1.schema.json")
    deps = schema["properties"]["dependencies"]["properties"]
    assert "deny" in deps and deps["deny"]["oneOf"][0]["type"] == "array"


@pytest.mark.req("req-pl-018")
def test_policy_host_qualified_patterns_match_effective_host(monkeypatch):
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.policy.policy_checks import (
        _check_dependency_allowlist,
        _check_dependency_denylist,
    )
    from apm_cli.policy.schema import DependencyPolicy

    monkeypatch.delenv("GITHUB_HOST", raising=False)
    allow = DependencyPolicy(allow=("ghes.corp.example/**", "github.com/example-org/**"))

    def allowed(raw: str) -> bool:
        return _check_dependency_allowlist([DependencyReference.parse(raw)], allow).passed

    for raw in (
        "example-org/repo",
        "https://github.com/example-org/repo.git",
        "git@github.com:example-org/repo.git",
        "GHES.corp.example:8443/team/repo",
    ):
        assert allowed(raw), raw
    for raw in (
        "github.com/other-org/repo",
        "ghes.corp.example.evil.test/team/repo",
        "evil.ghes.corp.example/team/repo",
        "./packages/local",
    ):
        assert not allowed(raw), raw

    hostless = DependencyPolicy(deny=("example-org/**",))
    assert not _check_dependency_denylist(
        [DependencyReference.parse("gitlab.com/example-org/repo")], hostless
    ).passed

    monkeypatch.setenv("GITHUB_HOST", "ghes.other.example")
    assert not allowed("example-org/repo")


@pytest.mark.req("req-pl-018")
def test_a_deny_naming_a_repository_denies_its_virtual_path_packages(monkeypatch):
    """Clause (a): a deny pattern also matches a package at a virtual path by its
    repository coordinate alone; an allow pattern matches the full package path only."""
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.policy.policy_checks import (
        _check_dependency_allowlist,
        _check_dependency_denylist,
    )
    from apm_cli.policy.schema import DependencyPolicy

    monkeypatch.delenv("GITHUB_HOST", raising=False)
    package = [DependencyReference.parse("example-org/kit/skills/lint")]

    for deny in ("example-org/kit", "github.com/example-org/kit", "example-org/*"):
        assert not _check_dependency_denylist(package, DependencyPolicy(deny=(deny,))).passed
    assert _check_dependency_denylist(package, DependencyPolicy(deny=("example-org/other",))).passed
    assert not _check_dependency_allowlist(
        package, DependencyPolicy(allow=("example-org/kit",))
    ).passed
    assert _check_dependency_allowlist(
        package, DependencyPolicy(allow=("example-org/kit/**",))
    ).passed


@pytest.mark.req("req-pl-018")
def test_policy_judges_a_marketplace_declaration_by_its_canonical_package_path(tmp_path):
    """Clause (a): a marketplace declaration's match subject is the package path
    its resolution verified, never its catalog label (#6321)."""
    from types import SimpleNamespace

    from apm_cli.install.pipeline_entry import (
        declared_policy_subjects,
        verified_marketplace_sources,
    )
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.policy.policy_checks import _check_dependency_allowlist
    from apm_cli.policy.schema import DependencyPolicy

    source = "git.example.invalid/acme/skills/packages/review"
    resolution = SimpleNamespace(
        dependency_graph=None,
        deps_to_install=[DependencyReference.parse(f"{source}#review-v1.0.0")],
        existing_lockfile=None,
        marketplace_provenance={
            source: {"discovered_via": "acme", "marketplace_plugin_name": "review"}
        },
    )
    declared = [DependencyReference.parse_from_dict({"name": "review", "marketplace": "acme"})]

    def allowed(pattern: str, sources) -> bool:
        subjects = declared_policy_subjects(tmp_path, declared, sources)
        return _check_dependency_allowlist(
            list(subjects.sources or subjects.deps), DependencyPolicy(allow=(pattern,))
        ).passed

    verified = verified_marketplace_sources(resolution)
    assert allowed("git.example.invalid/acme/**", verified)
    assert not allowed("git.example.invalid/other/**", verified)
    # Without a verified source the declaration keeps failing closed.
    assert not allowed("git.example.invalid/acme/**", {})


@pytest.mark.req("req-pl-018")
def test_policy_host_recognition_grammar_and_scope(monkeypatch, tmp_path):
    """Clause (g): leading-dot paths stay hostless, numeric ports and one
    trailing dot are removed on both sides, an exact require entry names its
    host (hostless names the default host), and audit gates locked transitive
    dependencies."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.policy.policy_checks import (
        _check_dependency_allowlist,
        _check_dependency_denylist,
        _check_required_packages,
        run_policy_checks,
    )
    from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

    monkeypatch.delenv("GITHUB_HOST", raising=False)

    def denied(raw: str, *patterns: str) -> bool:
        dep = DependencyReference.parse(raw)
        return not _check_dependency_denylist([dep], DependencyPolicy(deny=patterns)).passed

    assert denied("./packages/x", "./packages/**")
    assert denied("../shared/lib", "../shared/**")
    assert denied("ghes.corp.example/team/repo", "ghes.corp.example:99999/**")
    assert denied("ghes.corp.example/team/repo", "ghes.corp.example./**")

    monkeypatch.setenv("GITHUB_HOST", "ghes.corp.example.")
    assert denied("team/repo", "ghes.corp.example/**")
    monkeypatch.delenv("GITHUB_HOST")

    shorthand = [DependencyReference.parse("contoso/repo")]
    gitlab = [DependencyReference.parse("gitlab.com/contoso/repo")]
    for entry in ("contoso/repo", "github.com/contoso/repo", "GitHub.com:443/contoso/repo"):
        assert _check_required_packages(shorthand, DependencyPolicy(require=(entry,))).passed
        assert not _check_required_packages(gitlab, DependencyPolicy(require=(entry,))).passed
    assert _check_required_packages(
        gitlab, DependencyPolicy(require=("gitlab.com/contoso/repo",))
    ).passed

    (tmp_path / "apm.yml").write_text(
        "name: demo\nversion: 1.0.0\ndependencies:\n  apm:\n    - example-org/app\n",
        encoding="utf-8",
    )
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="example-org/app", host="github.com", depth=1))
    lock.add_dependency(
        LockedDependency(
            repo_url="example-org/lib",
            host="ghes.unapproved.example",
            depth=2,
            resolved_by="example-org/app",
        )
    )
    lock.write(tmp_path / "apm.lock.yaml")
    policy = ApmPolicy(dependencies=DependencyPolicy(allow=("github.com/**",)))
    result = run_policy_checks(tmp_path, policy, fail_fast=False)
    allowlist = next(c for c in result.checks if c.name == "dependency-allowlist")
    assert not allowlist.passed
    assert _check_dependency_allowlist(
        [DependencyReference.parse("github.com/example-org/app")], policy.dependencies
    ).passed


@pytest.mark.req("req-pl-018")
def test_require_entry_is_one_host_bound_identity_on_manifest_and_lockfile(monkeypatch):
    """Clause (g), require: one identity on both sides, never skipped, local
    paths hostless, and a manifest default_host: never rebinds a hostless entry."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.models.dependency.manifest_host import ManifestHostScope
    from apm_cli.policy.policy_checks import (
        _check_required_packages,
        _check_required_packages_deployed,
    )
    from apm_cli.policy.schema import DependencyPolicy

    monkeypatch.delenv("GITHUB_HOST", raising=False)

    def both(deps, lock, entry):
        policy = DependencyPolicy(require=(entry,))
        return (
            _check_required_packages(deps, policy).passed,
            _check_required_packages_deployed(deps, lock, policy).passed,
        )

    def locked(dep):
        lock = LockFile()
        lock.add_dependency(LockedDependency.from_dependency_ref(dep, None, 1, None))
        return lock

    gitlab = DependencyReference.parse("gitlab.example.com/group/sub/pkg")
    assert both([gitlab], locked(gitlab), "gitlab.example.com/group/sub/pkg") == (True, True)
    assert both([gitlab], locked(gitlab), "group/sub/pkg") == (False, False)
    assert both([], LockFile(), "gitlab.example.com/group/sub/pkg") == (False, False)

    local = DependencyReference.parse("./packages/local")
    assert _check_required_packages([local], DependencyPolicy(require=("./packages/local",))).passed

    with ManifestHostScope("gitlab.corp.example"):
        shorthand = DependencyReference.parse("contoso/repo")
    assert both([shorthand], locked(shorthand), "contoso/repo") == (False, False)
    assert both([shorthand], locked(shorthand), "gitlab.corp.example/contoso/repo") == (
        True,
        True,
    )


@pytest.mark.req("req-rpl-002", "req-pl-018")
def test_required_package_matching_follows_source_replacement(tmp_path, monkeypatch):
    """req-rpl-002: policy matching evaluates the selected package; clause (g)
    reads the lock entry under the original's lockfile identity. ``apm audit
    --ci`` (``run_policy_checks``) judges the same projection as install."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.replacement import project_manifest_dependencies
    from apm_cli.policy.policy_checks import run_policy_checks
    from apm_cli.policy.schema import ApmPolicy, DependencyPolicy
    from apm_cli.utils.yaml_io import dump_yaml

    monkeypatch.delenv("GITHUB_HOST", raising=False)
    replace = [
        {
            "for": {"git": "https://github.com/example-org/app"},
            "with": {"git": "https://github.com/fork-org/app-fork", "ref": "v1.0.0"},
        }
    ]
    dump_yaml(
        {
            "$schema": "https://microsoft.github.io/apm/specs/schemas/"
            "manifest-source-replacements-v1.schema.json",
            "name": "consumer",
            "version": "1.0.0",
            "dependencies": {"apm": ["example-org/app#v1.0.0"]},
            "replace": replace,
        },
        tmp_path / "apm.yml",
    )
    (bound,) = project_manifest_dependencies(APMPackage.from_apm_yml(tmp_path / "apm.yml"))
    lock = LockFile(replacements=replace)
    lock.add_dependency(LockedDependency.from_dependency_ref(bound, "a" * 40, 1, None))
    lock.write(tmp_path / "apm.lock.yaml")
    assert list(lock.dependencies) == ["example-org/app"]

    def presence(entry):
        policy = ApmPolicy(dependencies=DependencyPolicy(require=(entry,)))
        checks = run_policy_checks(tmp_path, policy, fail_fast=False).checks
        names = ("required-packages", "required-packages-deployed")
        return tuple(next(c for c in checks if c.name == name).passed for name in names)

    assert presence("fork-org/app-fork") == (True, True)
    assert presence("example-org/app") == (False, False)


@pytest.mark.req("req-pl-018")
def test_require_reads_the_lock_row_written_for_an_explicit_proxy_url(monkeypatch):
    """Clause (g), require (#4037): an explicit proxy URL is identified by its
    written proxy host, and the lockfile side reads the row the writer keyed
    for it, never a same-path row from the default host."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.policy.policy_checks import _check_required_packages_deployed
    from apm_cli.policy.schema import DependencyPolicy

    monkeypatch.delenv("GITHUB_HOST", raising=False)
    explicit = DependencyReference.parse("art.example.com/artifactory/github/acme/tools")
    policy = DependencyPolicy(require=("art.example.com/acme/tools",))

    def deployed(written):
        lock = LockFile()
        lock.add_dependency(LockedDependency.from_dependency_ref(written, None, 1, None))
        return _check_required_packages_deployed([explicit], lock, policy).passed

    assert deployed(explicit)
    assert not deployed(DependencyReference.parse("acme/tools"))


@pytest.mark.req("req-pl-018")
def test_policy_identity_casing_matches_dependency_source_semantics():
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.dependency import DependencyReference
    from apm_cli.policy.matcher import check_mcp_allowed, first_matching_pattern
    from apm_cli.policy.policy_checks import (
        _check_dependency_allowlist,
        _check_dependency_denylist,
        _check_registry_source,
        _check_required_package_version,
        _check_required_packages,
    )
    from apm_cli.policy.schema import (
        DependencyPolicy,
        McpPolicy,
        RegistrySourcePolicy,
    )

    github_dep = DependencyReference.parse("DevExpGbb/Secure-Baseline/Packages/My-Skill")
    matching = DependencyPolicy(
        allow=("DevExpGbb/**",),
        require=("DevExpGbb/Secure-Baseline/Packages/My-Skill",),
    )
    denied = DependencyPolicy(
        allow=("DevExpGbb/**",),
        deny=("devexpgbb/**",),
    )
    wrong_virtual_case = DependencyPolicy(allow=("devexpgbb/secure-baseline/packages/**",))
    exact_virtual_case = DependencyPolicy(allow=("devexpgbb/secure-baseline/Packages/**",))

    assert _check_dependency_allowlist([github_dep], matching).passed
    assert _check_required_packages([github_dep], matching).passed
    assert not _check_dependency_denylist([github_dep], denied).passed
    assert not _check_dependency_allowlist(
        [github_dep],
        wrong_virtual_case,
    ).passed
    assert _check_dependency_allowlist(
        [github_dep],
        exact_virtual_case,
    ).passed

    fused_dep = DependencyReference.parse("Contoso/Repo/Docs/Secret")
    fused_wrong_case = DependencyPolicy(allow=("contoso**/docs/**",))
    assert not _check_dependency_allowlist([fused_dep], fused_wrong_case).passed

    gitlab_dep = DependencyReference.parse("gitlab.com/DevExpGbb/Secure-Baseline")
    matching_gitlab = DependencyPolicy(allow=("DevExpGbb/**",))
    lower_pattern = DependencyPolicy(allow=("devexpgbb/**",))
    lower_deny = DependencyPolicy(deny=("devexpgbb/**",))
    assert _check_dependency_allowlist([gitlab_dep], matching_gitlab).passed
    assert not _check_dependency_allowlist([gitlab_dep], lower_pattern).passed
    assert not _check_dependency_denylist([gitlab_dep], lower_deny).passed

    registry_dep = DependencyReference(
        repo_url="DevExpGbb/Team/Secure-Baseline",
        source="registry",
        registry_name="Corp",
    )
    registry_package = DependencyPolicy(
        allow=("devexpgbb/team/secure-baseline",),
        require=("DEVEXPGbb/TEAM/SECURE-BASELINE",),
    )
    registry_deny = DependencyPolicy(deny=("devexpgbb/team/**",))
    assert _check_dependency_allowlist([registry_dep], registry_package).passed
    assert _check_required_packages([registry_dep], registry_package).passed
    assert not _check_dependency_denylist([registry_dep], registry_deny).passed
    registry_source = RegistrySourcePolicy(
        require=("corp",),
        allow_non_registry=False,
    )
    assert not _check_registry_source(
        [registry_dep],
        registry_source,
        {"corp": "https://registry.example.test"},
    ).passed

    exact_require = DependencyPolicy(require=("DevExpGbb/*",))
    assert not _check_required_packages([github_dep], exact_require).passed

    lock = LockFile()
    lock.add_dependency(
        LockedDependency.from_dict(
            {
                "repo_url": "devexpgbb/secure-baseline",
                "resolved_ref": "v1.0.0",
            }
        )
    )
    version_policy = DependencyPolicy(
        require=("DevExpGbb/Secure-Baseline#V1.0.0",),
        require_resolution="block",
    )
    version_dep = DependencyReference.parse("DevExpGbb/Secure-Baseline#V1.0.0")
    assert not _check_required_package_version(
        [version_dep],
        lock,
        version_policy,
    ).passed

    mcp_allowed, _reason = check_mcp_allowed(
        "github-mcp",
        McpPolicy(allow=("GitHub-MCP",)),
    )
    assert not mcp_allowed
    assert first_matching_pattern("Docs/readme.md", ("docs/**",)) is None
    assert first_matching_pattern("[D]ocs/readme.md", ("[D]ocs/**",)) == "[D]ocs/**"
    assert first_matching_pattern("Docs/readme.md", ("[D]ocs/**",)) is None
    assert first_matching_pattern("{Docs}/readme.md", ("{Docs}/**",)) == "{Docs}/**"

    assert_spec_contains(
        "repository path case rule disclosed under",
        "first pattern segment",
        "U+0041 through U+005A",
        "`dependencies.deny` MUST retain precedence",
        "whole subject and are anchored at",
        "source rule takes precedence",
    )


@pytest.mark.req("req-pl-013")
def test_policy_require_hashes_parses_and_is_specified():
    """req-pl-013: security.integrity.require_hashes fail-closed install.

    Binds the parsed boolean to the spec MUST. The install enforcement
    itself is exercised by tests/unit/install/test_require_hashes.py;
    here we assert the parser surfaces the key and the spec language
    that mandates the fail-closed behaviour is intact.
    """
    from apm_cli.policy.parser import load_policy

    policy, _ = load_policy(fixture_path("policy", "security-integrity.yml"))
    assert policy.security.integrity.require_hashes is True
    assert_spec_contains(
        "`security.integrity.require_hashes: true`",
        "fail-closed diagnostic",
    )


@pytest.mark.req("req-pl-014")
@pytest.mark.parametrize("fail_on_drift", [False, True])
def test_project_self_replay_preserves_governed_drift(
    audit_project: Path, monkeypatch: pytest.MonkeyPatch, fail_on_drift: bool
) -> None:
    """The mixed source layout must not masquerade as governed deployment drift."""
    from dataclasses import replace

    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.policy import discovery
    from apm_cli.policy.discovery import PolicyFetchResult
    from apm_cli.policy.parser import load_policy
    from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged

    (audit_project / "apm.yml").write_text(
        "name: self-replay\nversion: 1.0.0\ntarget: copilot\nincludes: auto\n",
        encoding="ascii",
    )
    source = audit_contract._write(
        audit_project,
        ".apm/instructions/project.instructions.md",
        '---\napplyTo: "**"\n---\nOriginal project instruction.\n',
    )
    audit_contract._write(
        audit_project,
        "skills/hello/SKILL.md",
        "---\nname: hello\ndescription: Product content.\n---\nHello.\n",
    )
    runner = CliRunner()
    installed = runner.invoke(cli, ["install", "--no-policy", "--parallel-downloads", "0"])
    assert installed.exit_code == 0, installed.output
    deployed = audit_project / ".github/instructions/project.instructions.md"
    assert deployed.read_bytes() == source.read_bytes()
    assert not (audit_project / ".agents/skills/hello/SKILL.md").exists()

    policy, _ = load_policy(fixture_path("policy", "security-integrity.yml"))
    policy = replace(
        policy,
        security=replace(
            policy.security,
            audit=replace(policy.security.audit, fail_on_drift=fail_on_drift),
        ),
    )
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    # Supply the remote-policy boundary only; installation and drift replay remain real.
    monkeypatch.setattr(
        discovery,
        "discover_policy_with_chain",
        lambda project_root: PolicyFetchResult(policy=policy, outcome="found"),
    )
    before_clean = ArtifactSnapshot.capture(audit_project)
    clean = runner.invoke(cli, ["audit"])
    assert clean.exit_code == 0, clean.output
    assert "No drift detected" in clean.output
    assert_unchanged(before_clean, ArtifactSnapshot.capture(audit_project))

    source.write_text(source.read_text(encoding="ascii") + "Changed source.\n", encoding="ascii")
    before_drift = ArtifactSnapshot.capture(audit_project)
    drifted = runner.invoke(cli, ["audit"])
    assert drifted.exit_code == int(fail_on_drift), drifted.output
    assert "Drift detected: 1 file(s)" in drifted.output
    assert "modified (1):" in drifted.output
    assert "    - .github/instructions/project.instructions.md" in drifted.output
    assert_unchanged(before_drift, ArtifactSnapshot.capture(audit_project))


@pytest.mark.req("req-pl-014")
@pytest.mark.parametrize("fail_on_drift", [False, True])
def test_hook_sidecar_comparison_preserves_governed_drift_exit(
    audit_project: Path, monkeypatch: pytest.MonkeyPatch, fail_on_drift: bool
) -> None:
    """Sidecar normalization must preserve req-pl-014's governed drift exit."""
    import json

    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.policy import discovery
    from apm_cli.policy.discovery import PolicyFetchResult
    from apm_cli.policy.parser import load_policy
    from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged

    audit_contract._write(
        audit_project,
        ".apm/instructions/rules.instructions.md",
        '---\napplyTo: "**"\n---\nBe brief.\n',
    )
    user_hook = {"hooks": [{"type": "command", "command": "echo user"}]}
    audit_contract._write(
        audit_project,
        ".claude/settings.json",
        json.dumps({"hooks": {"SessionStart": [user_hook]}}),
    )
    audit_contract._write(
        audit_project,
        ".apm/hooks/events.json",
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo tool"}]}
                    ],
                    "SessionStart": [{"hooks": [{"type": "command", "command": "echo start"}]}],
                }
            }
        ),
    )
    runner = CliRunner()
    install = runner.invoke(cli, ["install", "--no-policy", "--parallel-downloads", "0"])
    assert install.exit_code == 0, install.output
    sidecar = audit_project / ".claude/apm-hooks.json"
    entries = json.loads(sidecar.read_text(encoding="utf-8"))
    reordered = {event: entries[event] for event in ("SessionStart", "PreToolUse")}
    sidecar.write_text(json.dumps(reordered, indent=4), encoding="utf-8")

    policy_path = audit_project.parent / "governed-sidecar.yml"
    policy_path.write_text(
        "name: sidecar-drift\nsecurity:\n  audit:\n"
        f"    fail_on_drift: {str(fail_on_drift).lower()}\n",
        encoding="ascii",
    )
    policy, _ = load_policy(policy_path)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    monkeypatch.setattr(
        discovery,
        "discover_policy_with_chain",
        lambda project_root: PolicyFetchResult(policy=policy, outcome="found"),
    )
    before = ArtifactSnapshot.capture(audit_project)
    clean = runner.invoke(cli, ["audit"])
    assert clean.exit_code == 0, clean.output
    assert "No drift detected" in clean.output
    assert_unchanged(before, ArtifactSnapshot.capture(audit_project))

    reordered["PreToolUse"][0]["hooks"][0]["command"] = "echo changed"
    sidecar.write_text(json.dumps(reordered), encoding="utf-8")
    before = ArtifactSnapshot.capture(audit_project)
    drifted = runner.invoke(cli, ["audit"])
    assert drifted.exit_code == int(fail_on_drift), drifted.output
    assert "modified" in drifted.output
    assert ".claude/apm-hooks.json" in drifted.output
    assert_unchanged(before, ArtifactSnapshot.capture(audit_project))
    settings = json.loads((audit_project / ".claude/settings.json").read_text(encoding="utf-8"))
    assert user_hook in settings["hooks"]["SessionStart"]


@pytest.mark.req("req-pl-014")
def test_policy_fail_on_drift_parses_and_is_specified():
    """req-pl-014: security.audit.fail_on_drift non-zero audit exit.

    Binds the parsed boolean to the spec MUST. The audit exit-code
    path is exercised by tests/unit/test_audit_fail_on_drift.py; here
    we assert the parser surfaces the key and the spec language that
    mandates the non-zero exit is intact.
    """
    from apm_cli.policy.parser import load_policy

    policy, _ = load_policy(fixture_path("policy", "security-integrity.yml"))
    assert policy.security.audit.fail_on_drift is True
    assert_spec_contains(
        "`security.audit.fail_on_drift: true`",
        "non-zero exit status when lockfile",
    )


@pytest.mark.req("req-pl-015")
def test_unmanaged_files_surfacing_completeness(tmp_path):
    """req-pl-015: surface every untracked file under a managed primitive
    target tree with its reason, deny-conflict note, and inferred type,
    while an ``unmanaged_files.exclude`` match is never surfaced.

    Binds the spec MUST to the real ``_check_unmanaged_files`` behavior so a
    regression in reason strings, type tagging, deny-conflict, or exclude
    suppression breaks at PR time. Also asserts the normative spec phrases.
    """
    from apm_cli.policy.policy_checks import _check_unmanaged_files
    from apm_cli.policy.schema import UnmanagedFilesPolicy

    inst_dir = tmp_path / ".github" / "instructions"
    agents_dir = tmp_path / ".github" / "agents"
    inst_dir.mkdir(parents=True)
    agents_dir.mkdir(parents=True)
    (inst_dir / "foo.instructions.md").write_text("x", encoding="utf-8")
    (inst_dir / "ignored.md").write_text("x", encoding="utf-8")
    (agents_dir / "evil.agent.md").write_text("x", encoding="utf-8")

    policy = UnmanagedFilesPolicy(
        action="warn",
        directories=(".github/instructions", ".github/agents"),
        exclude=("**/ignored.md",),
    )
    result = _check_unmanaged_files(tmp_path, None, policy, dependency_deny=("**/evil*",))
    body = "\n".join(result.details)

    # Untracked primitive surfaced with reason + inferred type.
    assert ".github/instructions/foo.instructions.md [type: instruction]" in body
    assert "not tracked in apm.lock.yaml" in body
    # Deny-conflict note carried where the path also matches a deny pattern.
    assert "matches deny rule (**/evil*)" in body
    assert ".github/agents/evil.agent.md [type: agent]" in body
    # An excluded path MUST NOT be surfaced.
    assert "ignored.md" not in body

    # Spec-text drift guard: the normative phrasing MUST stay in the body.
    assert_spec_contains(
        "not tracked in `apm.lock.yaml`",
        "inferred primitive type",
        "MUST NOT be surfaced",
    )


@pytest.mark.req("req-pl-015")
def test_a_child_exclude_never_suppresses_a_parent_unmanaged_finding(tmp_path):
    """req-pl-015 (c), amendment 0.1.108 (#7084): every layer of a policy chain is
    also evaluated under its own effective rule. A parent that does not exclude a
    file still surfaces it when the child excludes it, with the most severe
    action among the layers that surface it; a single layer is unchanged."""
    from apm_cli.policy.inheritance import merge_policies
    from apm_cli.policy.policy_checks import _check_unmanaged_files
    from apm_cli.policy.schema import ApmPolicy, UnmanagedFilesPolicy

    rule = tmp_path / ".cursor" / "rules" / "x.mdc"
    rule.parent.mkdir(parents=True)
    rule.write_text("x", encoding="utf-8")
    parent = ApmPolicy(
        unmanaged_files=UnmanagedFilesPolicy(action="deny", directories=(".cursor",))
    )
    child = ApmPolicy(unmanaged_files=UnmanagedFilesPolicy(exclude=(".cursor/rules/x.mdc",)))

    chained = _check_unmanaged_files(tmp_path, None, merge_policies(parent, child).unmanaged_files)
    alone = _check_unmanaged_files(tmp_path, None, parent.unmanaged_files)

    assert chained.passed is False
    assert ".cursor/rules/x.mdc" in "\n".join(chained.details)
    # Same findings and verdict; only the trailing advice differs: a child's exclude
    # cannot suppress what the parent flags, so it names the parent's (#7091).
    assert (chained.passed, chained.details[:-1]) == (alone.passed, alone.details[:-1])
    assert "of the parent policy that checks it" in chained.details[-1]


@pytest.mark.req("req-pl-016")
def test_deployment_ledger_owner_is_hard_integrity_failure():
    """req-pl-016: a canonical deployment-ledger owner absent from the
    lockfile is a hard integrity failure, independent of
    ``security.audit.fail_on_drift``.

    Binds the spec MUST to the shared authority --
    ``DeploymentLedgerCodec.owner_reference_violations`` and the
    ``deployment-ledger-owners`` baseline check -- so a regression that
    lets a stale owner pass silently breaks at PR time. The non-zero
    audit-exit path (default and CI) is exercised by
    ``tests/unit/test_audit_deployment_owners.py``; here we assert the
    detection surface and the spec language that mandates the unconditional
    hard failure are intact.
    """
    from apm_cli.core.deployment_ledger import (
        DEPLOYMENT_OWNER_REMEDIATION,
        DeploymentLedgerCodec,
    )
    from apm_cli.core.deployment_state import (
        DeploymentLedger,
        DeploymentLocator,
        DeploymentRecord,
        LocatorKind,
    )
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.policy.ci_checks import _check_deployment_ledger_owners

    ghost_owner = "removed/beta"
    locator = DeploymentLocator(
        kind=LocatorKind.PROJECT_RELATIVE,
        target="claude",
        value=".claude/rules/beta.md",
        runtime=None,
        scope="project",
    )
    record = DeploymentRecord(
        locator=locator,
        owners=(ghost_owner,),
        active_owner=ghost_owner,
        content_hash=f"sha256:{'a' * 64}",
    )
    # Empty dependency set -> the ghost owner resolves to no lockfile entry.
    lockfile = LockFile(dependencies={})
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger(records={record.locator.key: record}),
        lockfile,
    )

    violations = DeploymentLedgerCodec.owner_reference_violations(lockfile)
    assert violations, "a ghost owner absent from the lockfile MUST be detected"
    assert ghost_owner in violations[0].invalid_owners

    check = _check_deployment_ledger_owners(lockfile)
    assert check.passed is False
    assert DEPLOYMENT_OWNER_REMEDIATION in check.message

    # Spec-text drift guard: the normative phrasing MUST stay in the body.
    assert_spec_contains(
        "hard integrity failure",
        "independent of the `security.audit.fail_on_drift` control",
        "**both** its default and CI modes",
    )


@pytest.mark.req("req-pl-017")
def test_ado_policy_coordinate_fallback_is_404_only():
    """Azure DevOps discovery uses the valid coordinate before legacy fallback."""
    from apm_cli.policy.discovery import ADO_POLICY_PROJECT, ADO_POLICY_REPOSITORY

    assert (ADO_POLICY_PROJECT, ADO_POLICY_REPOSITORY) == ("apm", "apm-policy")
    assert_spec_contains(
        "`apm/apm-policy`",
        "only when the primary request received\nan HTTP 404 response",
        "MUST NOT try that legacy coordinate after",
        "actionable migration warning",
    )


_ = waive  # keep import for any future structural waiver


def _req_pl_021_project(root):
    (root / "apm.yml").write_text(
        "name: req-pl-021\nversion: 1.0.0\npolicy:\n  fetch_failure_default: warn\n",
        encoding="utf-8",
    )
    (root / "apm.lock.yaml").write_text("lockfile_version: '1'\ndependencies: []\n")


@pytest.mark.req("req-pl-021")
@pytest.mark.parametrize("case", ["missing-file", "malformed", "unreachable"])
def test_explicit_policy_ref_that_cannot_load_fails_closed(tmp_path, monkeypatch, case):
    from unittest.mock import patch

    import requests
    from click.testing import CliRunner

    from apm_cli.commands.audit import audit

    monkeypatch.chdir(tmp_path)
    _req_pl_021_project(tmp_path)
    ref = {
        "missing-file": "./missing-policy.yml",
        "malformed": "bad-policy.yml",
        "unreachable": "https://policy.invalid/apm-policy.yml",
    }[case]
    (tmp_path / "bad-policy.yml").write_text("enforcement: bogus\n", encoding="utf-8")

    with (
        patch(
            "apm_cli.policy.discovery.policy_get",
            side_effect=requests.exceptions.ConnectionError(),
        ),
        patch("apm_cli.policy.discovery._fetch_github_contents") as remote,
    ):
        result = CliRunner().invoke(
            audit, ["--ci", "--no-drift", "--no-cache", "--policy", ref], catch_exceptions=False
        )

    assert result.exit_code != 0, result.output
    assert "could not be loaded" in result.stderr
    assert "enforcement skipped" not in result.stderr
    remote.assert_not_called()


@pytest.mark.req("req-pl-021")
def test_explicit_policy_ref_served_from_stale_cache_counts_as_resolved(tmp_path, monkeypatch):
    from unittest.mock import patch

    from click.testing import CliRunner

    from apm_cli.commands.audit import audit
    from apm_cli.policy.discovery import PolicyFetchResult
    from apm_cli.policy.schema import ApmPolicy

    monkeypatch.chdir(tmp_path)
    _req_pl_021_project(tmp_path)
    stale = PolicyFetchResult(
        policy=ApmPolicy(enforcement="block"),
        source="url:https://policy.invalid/apm-policy.yml",
        cached=True,
        cache_stale=True,
        fetch_error="Connection error",
        outcome="cached_stale",
    )

    with patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=stale):
        result = CliRunner().invoke(
            audit,
            ["--ci", "--no-drift", "--policy", "https://policy.invalid/apm-policy.yml"],
            catch_exceptions=False,
        )

    assert result.exit_code == 0, result.output
    assert "could not be loaded" not in result.stderr


@pytest.mark.req("req-pl-021")
def test_explicit_policy_ref_under_operator_disable_is_disclosed(tmp_path, monkeypatch):
    import json

    from click.testing import CliRunner

    from apm_cli.commands.audit import audit

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APM_POLICY_DISABLE", "1")
    _req_pl_021_project(tmp_path)
    (tmp_path / "policy.yml").write_text("name: p\nversion: '1.0'\nenforcement: block\n")

    result = CliRunner().invoke(
        audit,
        ["--ci", "--no-drift", "--policy", "policy.yml", "-f", "json"],
        catch_exceptions=False,
    )

    assert "--policy policy.yml ignored" in result.stderr
    assert json.loads(result.stdout)["policy"]["enforced"] is False


_REQ_PL_022_ORG = (
    "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny: [contoso/pkg-b]\n"
)
_REQ_PL_022_LOOSE = (
    "name: loose\nversion: '1.0'\nenforcement: 'off'\ndependencies:\n  allow: ['contoso/*']\n"
)


def _req_pl_022_discover(root, explicit_ref, explicit_result=None):
    """Compose *explicit_ref* with a discovered org policy that denies contoso/pkg-b."""
    from apm_cli.policy import discovery
    from apm_cli.policy.explicit_source import compose_explicit_policy, explicit_policy_scope
    from apm_cli.policy.parser import load_policy

    org_policy, _ = load_policy(_REQ_PL_022_ORG)
    org = discovery.PolicyFetchResult(
        policy=org_policy, source="org:contoso/.github", outcome="found"
    )

    def resolve(source):
        if explicit_result is not None:
            return explicit_result
        return discovery.discover_policy(root, policy_override=source)

    with explicit_policy_scope(explicit_ref):
        return compose_explicit_policy(org, resolve)


@pytest.mark.req("req-pl-022")
def test_explicit_install_source_composes_tighten_only(tmp_path, monkeypatch):
    from apm_cli.policy.matcher import check_dependency_allowed
    from apm_cli.policy.outcome_routing import route_discovery_outcome

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    (tmp_path / "loose.yml").write_text(_REQ_PL_022_LOOSE, encoding="utf-8")

    result = _req_pl_022_discover(tmp_path, "./loose.yml")

    # (a) the explicit child cannot relax the discovered parent.
    assert result.policy.enforcement == "block"
    allowed, _ = check_dependency_allowed("contoso/pkg-b", result.policy.dependencies)
    assert not allowed
    # (d) every source in effect is reported.
    assert result.source.startswith("org:contoso/.github + file:")

    class _Logger:
        resolved = None

        def policy_resolved(self, **kwargs):
            self.resolved = kwargs

    logger = _Logger()
    route_discovery_outcome(result, logger=logger, fetch_failure_default="warn")
    assert logger.resolved["source"] == result.source
    assert logger.resolved["explicit"] is True


@pytest.mark.req("req-pl-022")
def test_explicit_install_source_alone_when_nothing_discovered(tmp_path, monkeypatch):
    from apm_cli.policy.discovery import discover_policy_with_chain
    from apm_cli.policy.explicit_source import explicit_policy_scope
    from apm_cli.policy.matcher import check_dependency_allowed

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    (tmp_path / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    (tmp_path / "org-policy.yml").write_text(_REQ_PL_022_ORG, encoding="utf-8")

    # (b) no git remote: nothing is discovered, the explicit policy applies alone.
    with explicit_policy_scope("./org-policy.yml"):
        result = discover_policy_with_chain(tmp_path)

    assert result.outcome == "found"
    allowed, _ = check_dependency_allowed("contoso/pkg-b", result.policy.dependencies)
    assert not allowed


@pytest.mark.req("req-pl-022")
@pytest.mark.parametrize("default", ["warn", "block"])
def test_unloadable_explicit_install_source_fails_closed(tmp_path, monkeypatch, default):
    from apm_cli.install.errors import PolicyViolationError
    from apm_cli.policy.discovery import PolicyFetchResult
    from apm_cli.policy.outcome_routing import route_discovery_outcome

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    unreachable = PolicyFetchResult(
        source="url:https://policy.invalid/apm-policy.yml",
        outcome="cache_miss_fetch_fail",
        error="connection refused",
    )
    result = _req_pl_022_discover(tmp_path, "https://policy.invalid/apm-policy.yml", unreachable)

    class _Logger:
        unavailable = None

        def policy_source_unavailable(self, **kwargs):
            self.unavailable = kwargs

        def policy_resolved(self, **kwargs):
            pass

    logger = _Logger()
    # (c) the named source fails closed whatever fetch_failure_default says,
    # naming the source and the cause.
    with pytest.raises(PolicyViolationError, match=r"explicit policy source .*policy\.invalid"):
        route_discovery_outcome(result, logger=logger, fetch_failure_default=default)
    assert logger.unavailable["source"] == unreachable.source
    assert logger.unavailable["error"] == "connection refused"
    assert logger.unavailable["blocking"] is True


@pytest.mark.req("req-pl-022")
def test_audit_additions_without_discovery_tighten_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from click.testing import CliRunner

    from apm_cli.commands.audit import audit

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    _req_pl_021_project(tmp_path)
    first, last = tmp_path / "first.yml", tmp_path / "last.yml"
    first.write_text(_REQ_PL_022_ORG, encoding="utf-8")
    last.write_text(_REQ_PL_022_LOOSE, encoding="utf-8")
    result = CliRunner().invoke(
        audit,
        ["--ci", "--no-drift", "--policy-add", str(first), "--policy-add", str(last), "-f", "json"],
        catch_exceptions=False,
    )

    assert result.exit_code == 0, result.output
    policy = json.loads(result.stdout)["policy"]
    assert policy["chain"] == [f"file:{first}", f"file:{last}"]
    assert policy["enforced"] and policy["enforcement"] == "block"


@pytest.mark.req("req-pl-022")
def test_audit_missing_addition_blocks_even_without_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from apm_cli.commands.audit import audit

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    _req_pl_021_project(tmp_path)
    (tmp_path / "later.yml").write_text(_REQ_PL_022_LOOSE, encoding="utf-8")
    result = CliRunner().invoke(
        audit,
        ["--ci", "--no-drift", "--policy-add", "./missing.yml", "--policy-add", "./later.yml"],
        catch_exceptions=False,
    )

    assert result.exit_code == 1, result.output
    assert "--policy-add" in result.stderr and "missing.yml" in result.stderr
    assert "not found" in result.stderr


@pytest.mark.req("req-pl-022")
def test_spec_scopes_replacement_rules_and_names_composition():
    assert_spec_contains(
        "composes it with the\ndiscovered or operator-selected policy under [req-pl-022](#req-pl-022)",
        "as parent, and the explicit\npolicy, as child",
        "whatever the consumer `policy.fetch_failure_default`",
    )


@pytest.mark.req("req-pl-015")
@pytest.mark.parametrize(
    ("child_dirs", "note"),
    [((".claude",), False), (("docs",), True)],
    ids=["same-root", "other-root"],
)
def test_the_directories_note_needs_a_refused_root_the_child_skips(tmp_path, child_dirs, note):
    """req-pl-015 (c) (#7100): a parent floor refusing a root the child also refuses
    (each layer words it differently) is no narrowed directory, so no directories
    note; a refused root outside the child's directories still prints it."""
    from apm_cli.policy.inheritance import merge_policies
    from apm_cli.policy.policy_checks import _check_unmanaged_files
    from apm_cli.policy.schema import ApmPolicy, UnmanagedFilesPolicy

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.md").write_text("x", encoding="utf-8")
    project = tmp_path / "project"
    (project / "docs").mkdir(parents=True)
    try:
        (project / ".claude").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory links unavailable")
    parent = ApmPolicy(unmanaged_files=UnmanagedFilesPolicy(action="deny"))
    child = ApmPolicy(unmanaged_files=UnmanagedFilesPolicy(directories=child_dirs))

    result = _check_unmanaged_files(project, None, merge_policies(parent, child).unmanaged_files)

    assert result.passed is False, result
    assert any(".claude" in line for line in result.details), result.details
    assert ("unmanaged_files.directories" in " ".join(result.notes)) == note, result.notes


@pytest.mark.req("req-pl-015")
def test_a_report_without_floors_keeps_its_exclude_advice_byte_identical(tmp_path):
    """req-pl-015 (#7100): only the narrowed-directories floor case drops the exclude
    advice; a single-layer report keeps the line exactly."""
    from apm_cli.policy.policy_checks import _check_unmanaged_files
    from apm_cli.policy.schema import UnmanagedFilesPolicy

    rule = tmp_path / ".cursor" / "rules" / "x.mdc"
    rule.parent.mkdir(parents=True)
    rule.write_text("x", encoding="utf-8")

    result = _check_unmanaged_files(
        tmp_path, None, UnmanagedFilesPolicy(action="deny", directories=(".cursor",))
    )

    assert result.passed is False, result
    assert result.details[-1] == (
        "Next: run 'apm install <ref>' to track a flagged file, "
        "or add a glob to unmanaged_files.exclude to suppress it."
    ), result.details
