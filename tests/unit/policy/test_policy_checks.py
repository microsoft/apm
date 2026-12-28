"""Tests for the policy checks engine (``run_policy_checks`` and individual checks)."""

from __future__ import annotations

import textwrap  # noqa: F401
from pathlib import Path

import pytest

from apm_cli.models.apm_package import clear_apm_yml_cache
from apm_cli.policy.compilation_target import _check_compilation_target
from apm_cli.policy.mcp_version_pinning import (
    check_mcp_pinned_version as _check_mcp_pinned_version,
)
from apm_cli.policy.models import CheckResult, CIAuditResult  # noqa: F401
from apm_cli.policy.policy_checks import (
    _check_compilation_strategy,
    _check_dependency_allowlist,
    _check_dependency_denylist,
    _check_includes_explicit,  # noqa: F401
    _check_mcp_allowlist,
    _check_mcp_denylist,
    _check_mcp_self_defined,
    _check_mcp_transport,
    _check_required_executable_untrusted,
    _check_required_manifest_fields,
    _check_required_package_version,
    _check_required_packages,
    _check_required_packages_deployed,
    _check_scripts_policy,
    _check_source_attribution,
    _check_transitive_depth,
)
from apm_cli.policy.schema import (
    CompilationPolicy,
    CompilationStrategyPolicy,
    CompilationTargetPolicy,
    DependencyPolicy,
    ExecutablesPolicy,
    ManifestPolicy,
    McpPolicy,
    McpTransportPolicy,
)

pytestmark = pytest.mark.unit

# -- Helpers --------------------------------------------------------


def _make_dep_refs(dep_strings: list[str]):
    """Parse a list of dep strings into DependencyReference objects."""
    from apm_cli.models.apm_package import DependencyReference

    return [DependencyReference.parse(s) for s in dep_strings]


def _make_mcp_deps(mcp_list: list):
    """Create MCPDependency objects from dicts or strings."""
    from apm_cli.models.dependency import MCPDependency

    result = []
    for item in mcp_list:
        if isinstance(item, str):
            result.append(MCPDependency.from_string(item))
        elif isinstance(item, dict):
            result.append(MCPDependency.from_dict(item))
    return result


def _make_lockfile(deps_data: list[dict]):
    """Create a LockFile from a list of dependency dicts."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    lock = LockFile()
    for d in deps_data:
        lock.add_dependency(LockedDependency.from_dict(d))
    return lock


def test_audit_source_dependencies_carries_locked_commits_for_direct_and_transitive(tmp_path):
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.policy.policy_checks import _audit_source_dependencies

    manifest = APMPackage.from_mapping(
        {
            "name": "root",
            "version": "1.0.0",
            "dependencies": {"apm": ["owner/direct"]},
        },
        package_path=tmp_path,
    )
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(repo_url="owner/direct", resolved_commit="a" * 40, depth=1)
    )
    lock.add_dependency(
        LockedDependency(
            repo_url="owner/transitive", resolved_commit="b" * 40, depth=2, resolved_by="owner/direct"
        )
    )

    deps = _audit_source_dependencies(manifest, lock)
    commits = {dep.repo_url: dep.resolved_commit for dep in deps}
    assert commits["owner/direct"] == "a" * 40
    assert commits["owner/transitive"] == "b" * 40
    result = _check_dependency_allowlist(
        deps,
        DependencyPolicy(
            allow=(f"owner/direct#{'a' * 40}", f"owner/transitive#{'a' * 40}")
        ),
    )
    assert not result.passed
    assert "owner/transitive" in result.details[0]


# -- Fixtures -------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_cache():
    """Clear the APMPackage parse cache between tests."""
    clear_apm_yml_cache()
    yield
    clear_apm_yml_cache()


# -- Check 1: dependency-allowlist ----------------------------------


class TestDependencyAllowlist:
    def test_pass_when_no_allow_list(self):
        deps = _make_dep_refs(["owner/repo"])
        policy = DependencyPolicy()
        result = _check_dependency_allowlist(deps, policy)
        assert result.passed
        assert "No dependency allow list" in result.message

    def test_pass_when_in_allow_list(self):
        deps = _make_dep_refs(["owner/repo"])
        policy = DependencyPolicy(allow=["owner/*"])
        result = _check_dependency_allowlist(deps, policy)
        assert result.passed

    def test_fail_not_in_allow_list(self):
        deps = _make_dep_refs(["evil/pkg"])
        policy = DependencyPolicy(allow=["owner/*"])
        result = _check_dependency_allowlist(deps, policy)
        assert not result.passed
        assert "evil/pkg" in result.details[0]

    def test_empty_deps(self):
        policy = DependencyPolicy(allow=["owner/*"])
        result = _check_dependency_allowlist([], policy)
        assert result.passed


# -- Check 2: dependency-denylist -----------------------------------


class TestDependencyDenylist:
    def test_pass_when_no_deny_list(self):
        deps = _make_dep_refs(["owner/repo"])
        policy = DependencyPolicy()
        result = _check_dependency_denylist(deps, policy)
        assert result.passed

    def test_pass_when_not_denied(self):
        deps = _make_dep_refs(["owner/repo"])
        policy = DependencyPolicy(deny=["evil/*"])
        result = _check_dependency_denylist(deps, policy)
        assert result.passed

    def test_fail_when_denied(self):
        deps = _make_dep_refs(["evil/malware"])
        policy = DependencyPolicy(deny=["evil/*"])
        result = _check_dependency_denylist(deps, policy)
        assert not result.passed
        assert "denied by pattern" in result.details[0]


# -- Check 3: required-packages -------------------------------------


class TestRequiredPackages:
    def test_pass_no_requirements(self):
        deps = _make_dep_refs(["owner/repo"])
        policy = DependencyPolicy()
        result = _check_required_packages(deps, policy)
        assert result.passed

    def test_pass_required_present(self):
        deps = _make_dep_refs(["org/required-pkg"])
        policy = DependencyPolicy(require=["org/required-pkg"])
        result = _check_required_packages(deps, policy)
        assert result.passed

    def test_pass_required_with_version_pin(self):
        deps = _make_dep_refs(["org/required-pkg#v1.0.0"])
        policy = DependencyPolicy(require=["org/required-pkg#v2.0.0"])
        result = _check_required_packages(deps, policy)
        assert result.passed  # version checked separately in check 5

    def test_fail_required_missing(self):
        deps = _make_dep_refs(["other/pkg"])
        policy = DependencyPolicy(require=["org/required-pkg"])
        result = _check_required_packages(deps, policy)
        assert not result.passed
        assert "org/required-pkg" in result.details[0]

    def test_no_prefix_collision(self):
        """Regression: 'org/package-v2' must NOT match requirement 'org/package'."""
        deps = _make_dep_refs(["org/package-v2"])
        policy = DependencyPolicy(require=["org/package"])
        result = _check_required_packages(deps, policy)
        assert not result.passed
        assert "org/package" in result.details


# -- Check 4: required-packages-deployed ----------------------------


class TestRequiredPackagesDeployed:
    def test_pass_no_requirements(self):
        deps = _make_dep_refs(["owner/repo"])
        policy = DependencyPolicy()
        result = _check_required_packages_deployed(deps, None, policy)
        assert result.passed

    def test_pass_deployed(self):
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "deployed_files": [".github/prompts/x.md"]}])
        policy = DependencyPolicy(require=["org/pkg"])
        result = _check_required_packages_deployed(deps, lock, policy)
        assert result.passed

    def test_pass_present_but_parked(self):
        """Gap B (#1873): a package present in the lockfile with NO deployed
        files (executables gated pending approval) is PRESENT and must pass --
        the old deployed_files test mis-fired on this healthy parked state."""
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "deployed_files": []}])
        policy = DependencyPolicy(require=["org/pkg"])
        result = _check_required_packages_deployed(deps, lock, policy)
        assert result.passed

    def test_fail_absent_from_lockfile(self):
        """A required package in the manifest but absent from the lockfile is a
        genuine presence failure; the hint is the plain install, never a bypass."""
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "other/pkg", "deployed_files": ["x.md"]}])
        policy = DependencyPolicy(require=["org/pkg"])
        result = _check_required_packages_deployed(deps, lock, policy)
        assert not result.passed
        assert "org/pkg" in result.details[0]
        assert "Run 'apm install' to record the required packages" in result.message
        assert "--no-policy" not in result.message

    def test_install_that_locks_the_required_package_is_not_blocked(self):
        """The install gate must not refuse the install that satisfies the check."""
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "other/pkg", "deployed_files": ["x.md"]}])
        policy = DependencyPolicy(require=["org/pkg"])
        result = _check_required_packages_deployed(deps, lock, policy, installing=True)
        assert result.passed

    def test_fail_if_not_in_manifest(self):
        """An entry naming no declared package is not skipped (#3993)."""
        deps = _make_dep_refs(["other/pkg"])
        lock = _make_lockfile([{"repo_url": "other/pkg", "deployed_files": ["x.md"]}])
        policy = DependencyPolicy(require=["org/missing"])
        result = _check_required_packages_deployed(deps, lock, policy)
        assert not result.passed
        assert result.details == ["org/missing"]


# -- Check 4b: required-executable-untrusted ------------------------


class TestRequiredExecutableUntrusted:
    def test_pass_no_required_executables(self):
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg"}])
        result = _check_required_executable_untrusted(deps, lock, ExecutablesPolicy())
        assert result.passed

    def test_pass_required_executable_deployed(self):
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "exec_status": "deployed"}])
        result = _check_required_executable_untrusted(
            deps, lock, ExecutablesPolicy(require=("org/pkg",))
        )
        assert result.passed

    def test_fail_required_executable_parked(self):
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "exec_status": "gated_pending_approval"}])
        result = _check_required_executable_untrusted(
            deps, lock, ExecutablesPolicy(require=("org/pkg",))
        )
        assert not result.passed
        assert "org/pkg" in result.details
        assert "apm approve" in result.message

    def test_fail_required_executable_denied(self):
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "exec_status": "denied"}])
        result = _check_required_executable_untrusted(
            deps, lock, ExecutablesPolicy(require=("org/pkg",))
        )
        assert not result.passed

    def test_skip_if_not_in_manifest(self):
        deps = _make_dep_refs(["other/pkg"])
        lock = _make_lockfile([{"repo_url": "other/pkg", "exec_status": "deployed"}])
        result = _check_required_executable_untrusted(
            deps, lock, ExecutablesPolicy(require=("org/missing",))
        )
        assert result.passed

    def test_require_only_message_omits_recommended_noop(self):
        # S2 (#1873): a require-only package (not in recommend) must NOT be
        # told to run `apm approve --recommended` -- that is a no-op when the
        # recommend set is empty. Lead with the per-package remedy instead.
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "exec_status": "gated_pending_approval"}])
        result = _check_required_executable_untrusted(
            deps, lock, ExecutablesPolicy(require=("org/pkg",))
        )
        assert not result.passed
        assert "`apm approve org/pkg`" in result.message
        assert "--recommended" not in result.message

    def test_require_and_recommend_message_offers_bulk(self):
        # When the untrusted required package IS in the recommend set, the
        # bulk one-liner is genuinely actionable, so surface it.
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "exec_status": "gated_pending_approval"}])
        result = _check_required_executable_untrusted(
            deps,
            lock,
            ExecutablesPolicy(require=("org/pkg",), recommend=("org/pkg",)),
        )
        assert not result.passed
        assert "--recommended" in result.message


# -- Check 5: required-package-version ------------------------------


class TestRequiredPackageVersion:
    def test_pass_no_pins(self):
        deps = _make_dep_refs(["org/pkg"])
        policy = DependencyPolicy(require=["org/pkg"])  # no #ref
        result = _check_required_package_version(deps, None, policy)
        assert result.passed

    def test_pass_version_matches(self):
        deps = _make_dep_refs(["org/pkg#v1.0.0"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "resolved_ref": "v1.0.0"}])
        policy = DependencyPolicy(require=["org/pkg#v1.0.0"])
        result = _check_required_package_version(deps, lock, policy)
        assert result.passed

    def test_fail_block_mismatch(self):
        deps = _make_dep_refs(["org/pkg#v2.0.0"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "resolved_ref": "v2.0.0"}])
        policy = DependencyPolicy(require=["org/pkg#v1.0.0"], require_resolution="block")
        result = _check_required_package_version(deps, lock, policy)
        assert not result.passed
        assert "expected ref 'v1.0.0'" in result.details[0]

    def test_fail_policy_wins_mismatch(self):
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "resolved_ref": "v2.0.0"}])
        policy = DependencyPolicy(require=["org/pkg#v1.0.0"], require_resolution="policy-wins")
        result = _check_required_package_version(deps, lock, policy)
        assert not result.passed

    def test_pass_project_wins_mismatch(self):
        deps = _make_dep_refs(["org/pkg"])
        lock = _make_lockfile([{"repo_url": "org/pkg", "resolved_ref": "v2.0.0"}])
        policy = DependencyPolicy(require=["org/pkg#v1.0.0"], require_resolution="project-wins")
        result = _check_required_package_version(deps, lock, policy)
        assert result.passed
        # Should have warnings in details
        assert len(result.details) > 0


# -- Check 6: transitive-depth --------------------------------------


class TestTransitiveDepth:
    def test_pass_default_limit(self):
        lock = _make_lockfile([{"repo_url": "org/pkg", "depth": 3}])
        policy = DependencyPolicy()  # max_depth=50 (default)
        result = _check_transitive_depth(lock, policy)
        assert result.passed
        assert "No transitive depth limit" in result.message

    def test_pass_within_limit(self):
        lock = _make_lockfile([{"repo_url": "org/pkg", "depth": 2}])
        policy = DependencyPolicy(max_depth=3)
        result = _check_transitive_depth(lock, policy)
        assert result.passed

    def test_fail_exceeds_limit(self):
        lock = _make_lockfile([{"repo_url": "org/deep-pkg", "depth": 5}])
        policy = DependencyPolicy(max_depth=3)
        result = _check_transitive_depth(lock, policy)
        assert not result.passed
        assert "depth 5" in result.details[0]


# -- Check 7: mcp-allowlist -----------------------------------------


class TestMcpAllowlist:
    def test_pass_no_allow_list(self):
        mcp = _make_mcp_deps(["io.github.owner/server"])
        policy = McpPolicy()
        result = _check_mcp_allowlist(mcp, policy)
        assert result.passed

    def test_pass_in_allow_list(self):
        mcp = _make_mcp_deps(["io.github.owner/server"])
        policy = McpPolicy(allow=["io.github.owner/*"])
        result = _check_mcp_allowlist(mcp, policy)
        assert result.passed

    def test_fail_not_in_allow_list(self):
        mcp = _make_mcp_deps(["io.github.evil/server"])
        policy = McpPolicy(allow=["io.github.owner/*"])
        result = _check_mcp_allowlist(mcp, policy)
        assert not result.passed


# -- Check 8: mcp-denylist ------------------------------------------


class TestMcpDenylist:
    def test_pass_no_deny_list(self):
        mcp = _make_mcp_deps(["io.github.owner/server"])
        policy = McpPolicy()
        result = _check_mcp_denylist(mcp, policy)
        assert result.passed

    def test_pass_not_denied(self):
        mcp = _make_mcp_deps(["io.github.owner/server"])
        policy = McpPolicy(deny=["io.github.evil/*"])
        result = _check_mcp_denylist(mcp, policy)
        assert result.passed

    def test_fail_denied(self):
        mcp = _make_mcp_deps(["io.github.evil/server"])
        policy = McpPolicy(deny=["io.github.evil/*"])
        result = _check_mcp_denylist(mcp, policy)
        assert not result.passed
        assert "denied by pattern" in result.details[0]


# -- Check 9: mcp-transport -----------------------------------------


class TestMcpTransport:
    """Check 9 judges canonical effective transports supplied by the owner."""

    def test_pass_no_restrictions(self):
        result = _check_mcp_transport({"srv": frozenset({"sse"})}, McpPolicy())
        assert result.passed

    def test_pass_allowed_transport(self):
        policy = McpPolicy(transport=McpTransportPolicy(allow=("stdio", "sse")))
        result = _check_mcp_transport({"srv": frozenset({"stdio"})}, policy)
        assert result.passed

    def test_fail_disallowed_transport(self):
        policy = McpPolicy(transport=McpTransportPolicy(allow=("stdio",)))
        result = _check_mcp_transport({"srv": frozenset({"streamable-http"})}, policy)
        assert not result.passed
        assert result.details == ["srv: transport 'streamable-http' not in allowed [stdio]"]

    def test_package_and_remote_both_checked(self):
        policy = McpPolicy(transport=McpTransportPolicy(allow=("stdio", "streamable-http")))
        result = _check_mcp_transport({"srv": frozenset({"stdio", "sse"})}, policy)
        assert not result.passed
        assert result.details == ["srv: transport 'sse' not in allowed [stdio, streamable-http]"]

    def test_unresolved_transport_fails_with_remedy(self):
        from apm_cli.mcp_transport import UnresolvedTransport

        policy = McpPolicy(transport=McpTransportPolicy(allow=("stdio",)))
        result = _check_mcp_transport(
            {"srv": UnresolvedTransport("MCP registry https://r.example is unreachable")},
            policy,
        )
        assert not result.passed
        detail = result.details[0]
        assert detail.startswith("srv: effective transport unknown (MCP registry")
        assert "unreachable" in detail
        assert "make the MCP registry reachable, then retry" in detail
        assert "A declared 'transport:' cannot stand in" in detail


# -- Check 10: mcp-self-defined -------------------------------------


class TestMcpSelfDefined:
    def test_pass_allow_policy(self):
        mcp = _make_mcp_deps(
            [{"name": "local-srv", "registry": False, "transport": "stdio", "command": "node"}]
        )
        policy = McpPolicy(self_defined="allow")
        result = _check_mcp_self_defined(mcp, policy)
        assert result.passed

    def test_pass_warn_policy(self):
        mcp = _make_mcp_deps(
            [{"name": "local-srv", "registry": False, "transport": "stdio", "command": "node"}]
        )
        policy = McpPolicy(self_defined="warn")
        result = _check_mcp_self_defined(mcp, policy)
        assert result.passed
        assert len(result.details) > 0

    def test_fail_deny_policy(self):
        mcp = _make_mcp_deps(
            [{"name": "local-srv", "registry": False, "transport": "stdio", "command": "node"}]
        )
        policy = McpPolicy(self_defined="deny")
        result = _check_mcp_self_defined(mcp, policy)
        assert not result.passed

    def test_pass_no_self_defined_servers(self):
        mcp = _make_mcp_deps(["registry-server"])
        policy = McpPolicy(self_defined="deny")
        result = _check_mcp_self_defined(mcp, policy)
        assert result.passed


# -- Check 10a: mcp-pinned-version ----------------------------------


class TestMcpPinnedVersion:
    def test_disabled_by_default(self):
        mcp = _make_mcp_deps(["io.github.owner/server"])
        result = _check_mcp_pinned_version(mcp, McpPolicy())
        assert result.passed
        assert not result.details

    def test_fail_unpinned_registry_server(self):
        mcp = _make_mcp_deps(["io.github.owner/server"])
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert not result.passed
        assert result.details == [
            "io.github.owner/server: no version (declare an exact version such as 1.2.3)"
        ]
        assert [s.ref for s in result.subjects] == ["io.github.owner/server"]

    @pytest.mark.parametrize("version", ["", "  ", "latest", "LATEST"])
    def test_fail_placeholder_versions(self, version):
        mcp = _make_mcp_deps([{"name": "io.github.owner/server", "version": version}])
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert not result.passed

    @pytest.mark.parametrize(
        "version",
        ["^1.2.0", "~1.2.0", "1.x", "1.2.X", "*", ">=1.0.0", "1.0.0 || 2.0.0"],
    )
    def test_fail_floating_range_versions(self, version):
        mcp = _make_mcp_deps([{"name": "io.github.owner/server", "version": version}])
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert not result.passed
        assert len(result.details) == 1
        assert result.details[0].startswith("io.github.owner/server: ")

    def test_pass_pinned_registry_server(self):
        mcp = _make_mcp_deps([{"name": "io.github.owner/server", "version": "1.4.2"}])
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert result.passed

    @pytest.mark.parametrize("version", ["1.2.0", "v1.2.0", "1.2.0-rc.1"])
    def test_pass_exact_pinned_versions(self, version):
        mcp = _make_mcp_deps([{"name": "io.github.owner/server", "version": version}])
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert result.passed

    def test_self_defined_server_is_not_judged(self):
        mcp = _make_mcp_deps(
            [{"name": "local-srv", "registry": False, "transport": "stdio", "command": "node"}]
        )
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert result.passed

    def test_transitive_server_is_not_judged(self):
        mcp = _make_mcp_deps(["io.github.owner/server"])
        mcp[0].resolved_by = "some/package"
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert result.passed

    def test_each_unpinned_server_is_named_once(self):
        mcp = _make_mcp_deps(
            [
                "io.github.owner/one",
                {"name": "io.github.owner/two", "version": "2.0.0"},
                "io.github.owner/one",
            ]
        )
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert [s.ref for s in result.subjects] == ["io.github.owner/one"]

    @pytest.mark.parametrize("version", [False, True, [], {}, 1, 1.2])
    def test_fail_non_string_versions(self, version):
        mcp = _make_mcp_deps([{"name": "io.github.owner/server", "version": version}])
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert not result.passed
        assert result.details == [
            "io.github.owner/server: version is not a string "
            "(declare an exact version such as 1.2.3)"
        ]

    def test_unpinned_duplicate_fails_when_the_effective_server_is_pinned(self):
        """A first-wins projection keeps the pin; the later root declaration still fails."""
        root = _make_mcp_deps(
            [
                {"name": "io.github.owner/server", "version": "1.2.0"},
                {"name": "io.github.owner/server"},
            ]
        )
        result = _check_mcp_pinned_version(root, McpPolicy(require_pinned_version=True))
        assert not result.passed
        assert [s.ref for s in result.subjects] == ["io.github.owner/server"]

    @pytest.mark.parametrize("version", ["1.2", "1", "abc", "1.2.3.4", "release-2024", "01.2.3"])
    def test_fail_a_version_that_is_not_one_exact_release(self, version):
        """Not a range or wildcard, still not an exact SemVer release: never a pin."""
        mcp = _make_mcp_deps([{"name": "io.github.owner/server", "version": version}])
        result = _check_mcp_pinned_version(mcp, McpPolicy(require_pinned_version=True))
        assert result.details == [
            f"io.github.owner/server: '{version}' is not an exact version "
            "(declare an exact version such as 1.2.3)"
        ]

    def test_locked_audit_rejects_an_unpinned_duplicate_root_declaration(self, tmp_path: Path):
        """Audit with a lockfile judges every root declaration, not the kept server."""
        from apm_cli.policy.policy_checks import run_policy_checks
        from apm_cli.policy.schema import ApmPolicy

        server = "io.example/server"
        (tmp_path / "apm.yml").write_text(
            "name: test\n"
            "version: 1.0.0\n"
            "dependencies:\n"
            "  mcp:\n"
            f"    - name: {server}\n"
            "      version: '1.2.0'\n"
            "devDependencies:\n"
            "  mcp:\n"
            f"    - name: {server}\n",
            encoding="utf-8",
        )
        (tmp_path / "apm.lock.yaml").write_text(
            "lockfile_version: '1'\n"
            "generated_at: '2025-01-01T00:00:00Z'\n"
            "dependencies: []\n"
            "mcp_servers:\n"
            f"  - {server}\n",
            encoding="utf-8",
        )

        result = run_policy_checks(
            tmp_path,
            ApmPolicy(mcp=McpPolicy(require_pinned_version=True)),
            fail_fast=False,
        )
        check = next(item for item in result.checks if item.name == "mcp-pinned-version")
        assert not check.passed
        assert [subject.ref for subject in check.subjects] == [server]

    def test_locked_audit_accepts_one_pinned_root_declaration(self, tmp_path: Path):
        from apm_cli.policy.policy_checks import run_policy_checks
        from apm_cli.policy.schema import ApmPolicy

        server = "io.example/server"
        (tmp_path / "apm.yml").write_text(
            "name: test\n"
            "version: 1.0.0\n"
            "dependencies:\n"
            "  mcp:\n"
            f"    - name: {server}\n"
            "      version: '1.2.0'\n",
            encoding="utf-8",
        )
        (tmp_path / "apm.lock.yaml").write_text(
            "lockfile_version: '1'\n"
            "generated_at: '2025-01-01T00:00:00Z'\n"
            "dependencies: []\n"
            "mcp_servers:\n"
            f"  - {server}\n",
            encoding="utf-8",
        )

        result = run_policy_checks(
            tmp_path,
            ApmPolicy(mcp=McpPolicy(require_pinned_version=True)),
            fail_fast=False,
        )
        check = next(item for item in result.checks if item.name == "mcp-pinned-version")
        assert check.passed
        assert not check.details

    @pytest.mark.parametrize("version_yaml", ["false", "[]", "{}"])
    def test_audit_rejects_non_string_version_yaml(self, tmp_path: Path, version_yaml: str):
        from apm_cli.policy.policy_checks import run_policy_checks
        from apm_cli.policy.schema import ApmPolicy

        (tmp_path / "apm.yml").write_text(
            "name: test\n"
            "version: 1.0.0\n"
            "dependencies:\n"
            "  mcp:\n"
            "    - name: io.example/server\n"
            f"      version: {version_yaml}\n",
            encoding="utf-8",
        )
        result = run_policy_checks(
            tmp_path,
            ApmPolicy(mcp=McpPolicy(require_pinned_version=True)),
            fail_fast=False,
        )
        check = next(item for item in result.checks if item.name == "mcp-pinned-version")
        assert not check.passed
        assert "not a string" in check.details[0]


# -- Check 11: compilation-target -----------------------------------


def _decision_targets(value):
    """Project a target selection the way every caller of the check must."""
    from apm_cli.core.target_detection import EffectiveTargetDecision

    return EffectiveTargetDecision(value, "apm.yml").canonical_targets


def _target_policy(*, allow=None, enforce=None) -> CompilationPolicy:
    return CompilationPolicy(target=CompilationTargetPolicy(allow=allow, enforce=enforce))


class TestCompilationTarget:
    def test_pass_no_restrictions(self):
        result = _check_compilation_target(_decision_targets("vscode"), CompilationPolicy())
        assert result.passed

    def test_pass_enforce_match(self):
        policy = _target_policy(enforce="vscode")
        result = _check_compilation_target(_decision_targets("vscode"), policy)
        assert result.passed

    def test_fail_enforce_mismatch(self):
        policy = _target_policy(enforce="vscode")
        result = _check_compilation_target(_decision_targets("claude"), policy)
        assert not result.passed
        assert "enforced" in result.details[0]

    def test_pass_in_allow_list(self):
        policy = _target_policy(allow=["vscode", "claude"])
        result = _check_compilation_target(_decision_targets("claude"), policy)
        assert result.passed

    def test_fail_not_in_allow_list(self):
        policy = _target_policy(allow=["vscode"])
        result = _check_compilation_target(_decision_targets("claude"), policy)
        assert not result.passed

    def test_pass_no_target_in_manifest(self):
        policy = _target_policy(enforce="vscode")
        result = _check_compilation_target(None, policy)
        assert result.passed

    # -- Multi-target (list) tests ----------------------------------

    def test_target_list_enforce_present(self):
        """List target containing the enforced value passes."""
        policy = _target_policy(enforce="claude")
        result = _check_compilation_target(_decision_targets(["claude", "copilot"]), policy)
        assert result.passed

    def test_target_list_enforce_missing(self):
        """List target missing the enforced value fails."""
        policy = _target_policy(enforce="claude")
        result = _check_compilation_target(_decision_targets(["cursor", "copilot"]), policy)
        assert not result.passed
        assert "enforced" in result.details[0]

    def test_target_list_allow_all_in(self):
        """All items in list target within allow set passes."""
        policy = _target_policy(allow=["claude", "copilot", "cursor"])
        result = _check_compilation_target(_decision_targets(["claude", "copilot"]), policy)
        assert result.passed

    def test_target_list_allow_some_disallowed(self):
        """List target with items outside allow set fails."""
        policy = _target_policy(allow=["claude"])
        result = _check_compilation_target(_decision_targets(["claude", "copilot"]), policy)
        assert not result.passed
        assert "copilot" in result.message

    def test_target_list_single_item(self):
        """Single-element list target with matching enforce passes."""
        policy = _target_policy(enforce="copilot")
        result = _check_compilation_target(_decision_targets(["copilot"]), policy)
        assert result.passed

    # -- Canonical comparison (#3732) -------------------------------

    @pytest.mark.parametrize("spelling", ["vscode", "agents", "copilot", ["vscode"]])
    def test_alias_matches_canonical_allow(self, spelling):
        """Aliases compare as the profile they deploy, on the manifest side."""
        policy = _target_policy(allow=["claude", "copilot"])
        assert _check_compilation_target(_decision_targets(spelling), policy).passed

    def test_policy_alias_matches_canonical_target(self):
        """Aliases also compare as profiles on the policy side."""
        policy = _target_policy(allow=["vscode"], enforce=None)
        assert _check_compilation_target(_decision_targets("copilot"), policy).passed
        policy = _target_policy(enforce="vscode")
        assert _check_compilation_target(_decision_targets(["claude", "copilot"]), policy).passed

    def test_mcp_only_target_judged_as_its_profile(self):
        """intellij configures Copilot, so policy judges it as copilot."""
        policy = _target_policy(allow=["copilot"])
        assert _check_compilation_target(_decision_targets("intellij"), policy).passed

    def test_all_in_allow_is_unrestricted(self):
        """``allow: [all]`` permits every target."""
        policy = _target_policy(allow=["all"])
        assert _check_compilation_target(_decision_targets(["claude", "cursor"]), policy).passed

    def test_singular_all_judges_the_install_expansion(self):
        """``target: all`` deploys everywhere, so a narrow allow list fails."""
        policy = _target_policy(allow=["claude", "copilot"])
        result = _check_compilation_target(_decision_targets("all"), policy)
        assert not result.passed
        assert "'all'" not in result.message
        assert "cursor" in result.message

    def test_enforce_all_requires_the_full_expansion(self):
        policy = _target_policy(enforce="all")
        assert _check_compilation_target(_decision_targets("all"), policy).passed
        assert not _check_compilation_target(_decision_targets("claude"), policy).passed

    def test_violation_names_the_selection_source(self):
        policy = _target_policy(allow=["claude"])
        result = _check_compilation_target(
            _decision_targets(["claude", "cursor"]), policy, source="--target flag"
        )
        assert "--target flag" in result.details[0]


# -- Check 12: compilation-strategy ---------------------------------


class TestCompilationStrategy:
    @pytest.mark.parametrize(
        ("manifest", "enforce", "passed"),
        [
            ({"compilation": {"strategy": "distributed"}}, None, True),
            ({"compilation": {"strategy": "distributed"}}, "distributed", True),
            ({"compilation": {"strategy": "distributed"}}, "single-file", False),
            ({}, "distributed", True),
        ],
        ids=["pass-no-enforce", "pass-enforce-match", "fail-enforce-mismatch", "pass-no-strategy"],
    )
    def test_strategy_enforcement(self, manifest, enforce, passed):
        policy = (
            CompilationPolicy()
            if enforce is None
            else CompilationPolicy(strategy=CompilationStrategyPolicy(enforce=enforce))
        )
        assert _check_compilation_strategy(manifest, policy).passed is passed


# -- Check 13: source-attribution -----------------------------------


class TestSourceAttribution:
    @pytest.mark.parametrize(
        ("manifest", "required", "passed"),
        [
            ({}, False, True),
            ({"compilation": {"source_attribution": True}}, True, True),
            ({}, True, False),
        ],
        ids=["pass-not-required", "pass-enabled", "fail-not-enabled"],
    )
    def test_source_attribution_requirement(self, manifest, required, passed):
        policy = CompilationPolicy(source_attribution=True) if required else CompilationPolicy()
        assert _check_source_attribution(manifest, policy).passed is passed


# -- Check 14: required-manifest-fields -----------------------------


class TestRequiredManifestFields:
    def test_pass_no_requirements(self):
        result = _check_required_manifest_fields({}, ManifestPolicy())
        assert result.passed

    def test_pass_fields_present(self):
        policy = ManifestPolicy(required_fields=["description", "author"])
        result = _check_required_manifest_fields({"description": "A pkg", "author": "Me"}, policy)
        assert result.passed

    def test_fail_field_missing(self):
        policy = ManifestPolicy(required_fields=["description", "license"])
        result = _check_required_manifest_fields({"description": "A pkg"}, policy)
        assert not result.passed
        assert "license" in result.details

    def test_fail_field_empty(self):
        policy = ManifestPolicy(required_fields=["description"])
        result = _check_required_manifest_fields({"description": ""}, policy)
        assert not result.passed


# -- Check 15: scripts-policy ---------------------------------------


class TestScriptsPolicy:
    def test_pass_scripts_allowed(self):
        result = _check_scripts_policy({"scripts": {"build": "echo hi"}}, ManifestPolicy())
        assert result.passed

    def test_pass_deny_no_scripts(self):
        policy = ManifestPolicy(scripts="deny")
        result = _check_scripts_policy({}, policy)
        assert result.passed

    def test_fail_deny_with_scripts(self):
        policy = ManifestPolicy(scripts="deny")
        result = _check_scripts_policy({"scripts": {"build": "echo hi"}}, policy)
        assert not result.passed
        assert "build" in result.details


# -- Check 16: unmanaged-files --------------------------------------


# -- Check 16b: enriched unmanaged-files (#1775) --------------------


class TestUnmanagedClassification:
    """Lazy primitive-type classification of already-flagged files."""

    def test_classify_skill_dir(self):
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".claude/skills/my-skill/helper.md") == "skill"

    def test_classify_instruction_file(self):
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".github/instructions/x.instructions.md") == "instruction"

    def test_classify_agent_dir(self):
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".github/agents/reviewer.agent.md") == "agent"

    def test_classify_mcp_config(self):
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".vscode/mcp.json") == "mcp"

    def test_classify_agent_in_mcp_named_dir(self):
        # A path segment literally named "mcp" must NOT override an explicit
        # .agent.md filename convention.
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".github/agents/mcp/rogue.agent.md") == "agent"

    def test_classify_dot_mcp_root_config(self):
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".mcp/servers.json") == "mcp"

    def test_classify_plain_mcp_segment_not_mcp(self):
        # A non-config file under a dir merely named "mcp" is not an MCP config.
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".github/mcp/notes.txt") is None

    def test_classify_unknown_returns_none(self):
        from apm_cli.policy.policy_checks import _classify_primitive_type

        assert _classify_primitive_type(".github/random/notes.txt") is None


# -- Group 1: _load_raw_apm_yml malformed-manifest tests -----------


# -- Group 2: run_policy_checks malformed-manifest tests -----------


class TestContentTypes:
    """manifest.content_types.allow names primitive kinds a package may ship."""

    @staticmethod
    def _package(root, *files: str):
        for relative in files:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n", encoding="utf-8")
        return root

    def test_kinds_come_from_the_shipped_primitive_files(self, tmp_path):
        from apm_cli.policy.content_types_check import package_content_kinds

        root = self._package(
            tmp_path,
            ".apm/instructions/a.instructions.md",
            ".apm/prompts/p.md",
            "skills/s/SKILL.md",
            "hooks/h.json",
            "apm_modules/dep/x.agent.md",
        )
        assert package_content_kinds(root) == {"instruction", "prompt", "skill", "hook"}

    def test_plugin_root_and_unnamed_apm_dirs_fail_closed(self, tmp_path):
        from apm_cli.policy.content_types_check import check_content_types, package_content_kinds

        root = self._package(
            tmp_path, "SKILL.md", "agents/reviewer.md", "commands/c.md", ".apm/rules/r.md"
        )
        assert package_content_kinds(root) == {"skill", "agent", "command", "rules"}
        policy = ManifestPolicy(content_types={"allow": ["skill", "agents", "commands"]})
        (subject,) = check_content_types({"p": (root,)}, policy).violation_subjects()
        assert "rules" in subject.reason
        allowed = ManifestPolicy(content_types={"allow": ["skill", "agent", "command", "Rules"]})
        assert check_content_types({"p": (root,)}, allowed).passed

    @pytest.mark.parametrize("count", [10, 200])
    def test_the_walk_never_enters_dependency_trees(self, tmp_path, monkeypatch, count):
        """Cost: apm_modules, node_modules and .git are pruned, not walked and filtered."""
        import os

        from apm_cli.policy.content_types_check import package_content_kinds

        root = self._package(tmp_path, ".apm/skills/my-a/SKILL.md")
        for i in range(count):
            self._package(root, f"apm_modules/dep{i}/.apm/agents/a.agent.md")
            self._package(root, f"node_modules/m{i}/index.js")
        real = os.scandir
        opened: list[str] = []

        def counting(path=".", *args, **kwargs):
            opened.append(os.fspath(path))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(os, "scandir", counting)
        assert package_content_kinds(root) == {"skill"}
        assert len(opened) <= 6, opened

    def test_plugin_manifest_components_at_custom_paths_count(self, tmp_path):
        from apm_cli.policy.content_types_check import package_content_kinds

        root = self._package(tmp_path, "personas/reviewer.md", "SKILL.md")
        (root / "plugin.json").write_text(
            '{"name": "p", "agents": "./personas/reviewer.md"}', encoding="utf-8"
        )
        assert package_content_kinds(root) == {"skill", "agent"}

    @pytest.mark.parametrize(
        ("parent", "child", "allowed"),
        [
            ({}, None, True),
            ({"allow": ["instruction", "skill"]}, {"allow": ["instructions", "skills"]}, True),
            ({"allow": ["skill"]}, {"allow": ["instructions"]}, False),
        ],
        ids=["absent-allow-stays-unrestricted", "aliases-intersect-by-kind", "disjoint"],
    )
    def test_inherited_allow_lists_merge_by_kind(self, tmp_path, parent, child, allowed):
        from apm_cli.policy.content_types_check import check_content_types
        from apm_cli.policy.inheritance import merge_policies
        from apm_cli.policy.schema import ApmPolicy

        root = self._package(tmp_path / "pkg", "SKILL.md", ".apm/instructions/i.instructions.md")
        merged = merge_policies(
            ApmPolicy(manifest=ManifestPolicy(content_types=parent)),
            ApmPolicy(manifest=ManifestPolicy(content_types=child)),
        )
        assert check_content_types({"p": (root,)}, merged.manifest).passed is allowed

    @pytest.mark.parametrize(
        ("allow", "passed"),
        [
            (None, True),
            (["skill"], False),
            (["skills", "Instructions"], True),
            ([], False),
        ],
        ids=["unrestricted", "skill-only", "aliases", "empty-allows-nothing"],
    )
    def test_a_package_passes_only_when_every_kind_is_allowed(self, tmp_path, allow, passed):
        from apm_cli.policy.content_types_check import check_content_types

        root = self._package(tmp_path / "pkg", "SKILL.md", ".apm/instructions/i.instructions.md")
        policy = ManifestPolicy(content_types=None if allow is None else {"allow": allow})
        check = check_content_types({"acme/pkg": (root,)}, policy)
        assert check.passed is passed
        if not passed:
            (subject,) = check.violation_subjects()
            assert subject.ref == "acme/pkg"
            assert "instruction" in subject.reason and "manifest.content_types" in subject.reason


@pytest.mark.parametrize(
    ("allow", "deny", "refused"),
    [
        (None, ("other",), True),
        (("srv",), (), False),
        (("srv",), ("srv",), False),
        (("other",), (), True),
    ],
    ids=["no-allow", "listed", "listed-and-denied", "unlisted"],
)
def test_transitive_eligibility_reads_mcp_allow_alone_on_both_paths(
    allow: tuple[str, ...] | None, deny: tuple[str, ...], refused: bool
) -> None:
    """Admission and the policy check agree; mcp.deny is left to the deny check (req-sc-016)."""
    from dataclasses import replace

    from apm_cli.models.dependency.mcp import MCPDependency
    from apm_cli.policy.policy_checks import mcp_policy_checks
    from apm_cli.policy.schema import ApmPolicy, McpPolicy
    from apm_cli.security.trust import McpAdmission

    policy = ApmPolicy(
        enforcement="block", mcp=McpPolicy(allow=allow, deny=deny, trust_transitive=False)
    )
    admission = McpAdmission(None, one_off=True, org_policy=lambda: policy)
    server = MCPDependency.from_dict(
        {"name": "srv", "registry": False, "transport": "stdio", "command": "x"}
    )
    transitive = replace(server, resolved_by="leaf", declared_depth=2)
    verdicts = {check.name: check.passed for check in mcp_policy_checks([transitive], policy)}
    assert admission.refuses_transitive("srv") is refused
    assert verdicts["mcp-trust-transitive"] is not refused
    assert verdicts["mcp-denylist"] is ("srv" not in deny)


class _UnreadablePath(type(Path())):
    """A claim the symlink probe cannot stat (for example ENAMETOOLONG)."""

    def is_symlink(self):
        raise OSError(36, "File name too long")


def test_an_unreadable_recorded_path_makes_the_proof_fail_not_the_audit(tmp_path: Path) -> None:
    """The symlink probe never aborts the audit: an unreadable claim proves nothing."""
    from types import SimpleNamespace

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.policy.allowlist_remedy import _final_symlinks

    deployed = ".github/instructions/evil.instructions.md"
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(repo_url="acme/evil-pkg", depth=1, deployed_files=[deployed])
    )
    project = SimpleNamespace(
        project_root=_UnreadablePath(tmp_path), lock=lock, modules_dir=tmp_path / "apm_modules"
    )

    assert _final_symlinks(set(lock.dependencies), [], project) is None


class TestEnforceJudgesADeclaredEmptyTeam:
    """#6968 (QL 21:59): ``targets: []`` is a declared selection, so ``enforce`` judges it;
    an undeclared selection (``None``) is unchanged, and personal harnesses are judged by
    ``allow`` only."""

    def test_a_declared_empty_team_fails_enforce_and_names_the_add_remedy(self):
        result = _check_compilation_target(_decision_targets([]), _target_policy(enforce="claude"))

        assert not result.passed
        assert "apm targets add claude" in result.next_step
        assert [r.command for r in result.remediations] == ["apm targets add claude"]

    def test_control_an_undeclared_selection_still_passes_enforce(self):
        result = _check_compilation_target(
            _decision_targets(None), _target_policy(enforce="claude")
        )

        assert result.passed

    def test_a_personal_harness_is_never_judged_by_enforce(self):
        result = _check_compilation_target(
            None, _target_policy(enforce="claude"), personal=("cursor",)
        )

        assert result.passed

    def test_a_personal_harness_is_judged_by_allow(self):
        result = _check_compilation_target(
            None, _target_policy(allow=["claude"]), personal=("cursor",)
        )

        assert not result.passed
        assert "cursor" in result.message


class TestEnforceAndAllowAreJudgedIndependently:
    """#6968 add-on (QL 22:24): with both rules set, ``allow`` is still judged when
    ``enforce`` passes, and a selection failing both reports both."""

    def test_a_disallowed_target_fails_even_when_enforce_passes(self):
        policy = _target_policy(enforce="claude", allow=["claude"])

        result = _check_compilation_target(_decision_targets(["claude", "cursor"]), policy)

        assert not result.passed
        assert "cursor" in result.message
        assert [hit.rule for hit in result.rule_hits] == ["compilation.target.allow"]

    def test_a_selection_failing_both_rules_reports_both(self):
        policy = _target_policy(enforce="claude", allow=["claude"])

        result = _check_compilation_target(_decision_targets(["cursor"]), policy)

        assert not result.passed
        assert "Enforced target 'claude'" in result.message and "cursor" in result.message
        assert [hit.rule for hit in result.rule_hits] == [
            "compilation.target.enforce",
            "compilation.target.allow",
        ]
        assert len(result.details) == 2

    def test_control_a_selection_passing_both_rules_passes(self):
        policy = _target_policy(enforce="claude", allow=["claude", "copilot"])

        result = _check_compilation_target(_decision_targets(["claude", "copilot"]), policy)

        assert result.passed


def test_an_enforce_all_miss_names_every_missing_target_in_one_add() -> None:
    """#6968 review: under `enforce: all`, the remedy adds every enforced target, so
    running it clears the verdict (naming only the first never converged)."""
    from apm_cli.core.target_detection import EffectiveTargetDecision

    result = _check_compilation_target(_decision_targets([]), _target_policy(enforce="all"))
    required = EffectiveTargetDecision("all", "policy").canonical_targets

    assert not result.passed
    assert result.next_step.count("apm targets add ") == 1
    assert all(name in result.next_step for name in required), result.next_step
