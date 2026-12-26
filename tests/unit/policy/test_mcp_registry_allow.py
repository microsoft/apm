"""Tests for the ``mcp.registry.allow`` policy rule and its lockfile evidence (#7668)."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.deps.lockfile import LockFile, installed_apm_version
from apm_cli.deps.lockfile_support import prune_mcp_registries, record_mcp_registries
from apm_cli.install.frozen_mcp_drift import registry_reasons, unrecorded_registry_reasons
from apm_cli.models.dependency.mcp import MCPDependency
from apm_cli.policy.inheritance import merge_policies
from apm_cli.policy.mcp_registry_allow import (
    canonical_registry_url,
    check_mcp_registry_allow,
    installed_registries,
    registries_by_server,
    registry_url_problem,
)
from apm_cli.policy.parser import PolicyValidationError, load_policy
from apm_cli.policy.policy_checks import mcp_policy_checks
from apm_cli.policy.schema import ApmPolicy, McpPolicy, McpRegistryPolicy
from apm_cli.security.trust import McpAdmission

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-DOC-policy-mcp-registry-allow")]

DEFAULT = "https://api.mcp.github.com"
CORP = "https://mcp.corp.example"


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path: Path) -> Path:
    """An empty home: servers resolve against the default registry unless a test sets a layer."""
    monkeypatch.delenv("MCP_REGISTRY_URL", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def _policy(allow) -> McpPolicy:
    return McpPolicy(registry=McpRegistryPolicy(allow=allow))


def _registry(name: str, registry=None) -> MCPDependency:
    if registry is None:
        return MCPDependency.from_string(name)
    return MCPDependency.from_dict({"name": name, "registry": registry})


def _self_defined(name: str) -> MCPDependency:
    return MCPDependency.from_dict(
        {"name": name, "registry": False, "transport": "http", "url": "https://x.example/mcp"}
    )


def _load(yaml_text: str) -> ApmPolicy:
    policy, _warnings = load_policy(textwrap.dedent(yaml_text))
    return policy


# -- Parsing ------------------------------------------------------------------


class TestParse:
    def test_missing_key_is_no_opinion(self):
        assert _load("mcp: {}\n").mcp.registry.allow is None

    def test_empty_list_is_kept_as_deny_all(self):
        policy = _load("mcp:\n  registry:\n    allow: []\n")
        assert policy.mcp.registry.allow == ()

    def test_entries_are_canonicalized_and_deduplicated(self):
        policy = _load(
            """
            mcp:
              registry:
                allow:
                  - HTTPS://API.MCP.GitHub.com:443/
                  - https://api.mcp.github.com
                  - https://mcp.corp.example/v1/
            """
        )
        assert policy.mcp.registry.allow == (DEFAULT, "https://mcp.corp.example/v1")

    @pytest.mark.parametrize(
        "entry",
        [
            "ftp://registry.example",
            "registry.example",
            "https://user:token@registry.example",
            "https://registry.example/?x=1",
            "https://registry.example/#frag",
            "https://registry.example:notaport",
        ],
    )
    def test_invalid_entries_are_rejected(self, entry):
        with pytest.raises(PolicyValidationError, match=r"mcp\.registry\.allow"):
            _load(f"mcp:\n  registry:\n    allow: ['{entry}']\n")

    @pytest.mark.parametrize(
        "entry",
        [
            "https://user:s3cret@registry.example",
            "https://user:s3cret@registry.example:notaport",
            "https://user:s3cret@[registry.example",
            "ftp://user:s3cret@registry.example",
            "user:s3cret@registry.example",
            "https://registry.example/?token=s3cret",
            "https://registry.example/#s3cret",
        ],
    )
    def test_a_rejected_entry_is_never_quoted(self, entry, home):
        source = f"mcp:\n  registry:\n    allow: ['{CORP}', '{entry}']\n"
        with pytest.raises(PolicyValidationError) as rejected:
            _load(source)
        assert "s3cret" not in str(rejected.value)
        assert "mcp.registry.allow: entry 2 " in str(rejected.value)

        policy = home / "apm-policy.yml"
        policy.write_text(source, encoding="utf-8")
        status = CliRunner().invoke(
            cli, ["policy", "status", "--policy-source", str(policy), "--json"]
        )
        assert "s3cret" not in status.output
        assert "mcp.registry.allow: entry 2 " in status.output

    def test_canonical_registry_url_rejects_non_urls(self):
        assert canonical_registry_url("not a url") is None
        assert registry_url_problem(DEFAULT) is None


# -- Inheritance ----------------------------------------------------------------


class TestInheritance:
    def _merged(self, parent, child) -> tuple[str, ...] | None:
        merged = merge_policies(ApmPolicy(mcp=_policy(parent)), ApmPolicy(mcp=_policy(child)))
        return merged.mcp.registry.allow

    def test_child_can_only_narrow(self):
        assert self._merged((DEFAULT, CORP), (CORP,)) == (CORP,)

    def test_child_cannot_widen(self):
        assert self._merged((CORP,), (DEFAULT, CORP)) == (CORP,)

    def test_null_is_transparent(self):
        assert self._merged((CORP,), None) == (CORP,)
        assert self._merged(None, (CORP,)) == (CORP,)

    def test_disjoint_lists_deny_every_registry(self):
        assert self._merged((CORP,), (DEFAULT,)) == ()


# -- Install-time check -----------------------------------------------------------


class TestCheck:
    def test_no_opinion_passes(self):
        result = check_mcp_registry_allow([_registry("io.github.a/b")], _policy(None))
        assert result.passed

    def test_default_registry_allowed(self):
        assert check_mcp_registry_allow([_registry("io.github.a/b")], _policy((DEFAULT,))).passed

    def test_default_registry_not_allowed_fails(self):
        result = check_mcp_registry_allow([_registry("io.github.a/b")], _policy((CORP,)))
        assert not result.passed
        assert result.name == "mcp-registry"
        assert "io.github.a/b" in result.details[0]
        assert "the default registry" in result.details[0]

    def test_empty_list_denies_every_registry(self):
        result = check_mcp_registry_allow([_registry("io.github.a/b", CORP)], _policy(()))
        assert not result.passed
        assert "no registry allowed" in result.details[0]

    def test_dependency_registry_url_is_judged(self):
        server = _registry("io.github.a/b", CORP + "/")
        assert check_mcp_registry_allow([server], _policy((CORP,))).passed
        result = check_mcp_registry_allow([server], _policy((DEFAULT,)))
        assert "from its registry: URL" in result.details[0]

    def test_env_override_is_judged(self, monkeypatch):
        monkeypatch.setenv("MCP_REGISTRY_URL", CORP)
        result = check_mcp_registry_allow([_registry("io.github.a/b")], _policy((DEFAULT,)))
        assert not result.passed
        assert "from MCP_REGISTRY_URL" in result.details[0]

    def test_config_override_is_judged(self, home):
        config = home / ".apm" / "config.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"mcp_registry_url": CORP}), encoding="utf-8")
        result = check_mcp_registry_allow([_registry("io.github.a/b")], _policy((CORP,)))
        assert result.passed

    def test_credentials_never_decide_a_match_or_reach_output(self):
        server = _registry("io.github.a/b", "https://user:s3cret@mcp.corp.example?token=x")
        assert check_mcp_registry_allow([server], _policy((CORP,))).passed
        result = check_mcp_registry_allow([server], _policy((DEFAULT,)))
        assert "s3cret" not in " ".join(result.details)
        assert "token=x" not in " ".join(result.details)

    def test_self_defined_servers_are_not_judged(self):
        assert check_mcp_registry_allow([_self_defined("local")], _policy(())).passed

    def test_wired_into_the_mcp_check_composition_only_when_configured(self):
        assert "mcp-registry" not in [c.name for c in mcp_policy_checks([], ApmPolicy())]
        configured = ApmPolicy(mcp=_policy((DEFAULT,)))
        names = [c.name for c in mcp_policy_checks([], configured)]
        assert names.index("mcp-registry") == names.index("mcp-transport") + 1

    def test_output_is_ascii(self):
        result = check_mcp_registry_allow([_registry("io.github.a/b")], _policy(()))
        text = result.message + " ".join(result.details)
        assert text.isascii()


# -- Audit-time evidence -------------------------------------------------------------


class TestEvidence:
    def test_recorded_registry_is_judged_not_the_current_shell(self, monkeypatch):
        monkeypatch.setenv("MCP_REGISTRY_URL", CORP)
        server = _registry("io.github.a/b")
        result = check_mcp_registry_allow(
            [server], _policy((CORP,)), evidence={"io.github.a/b": DEFAULT}
        )
        assert not result.passed
        assert "recorded in apm.lock.yaml" in result.details[0]

    def test_missing_evidence_fails_while_the_rule_is_active(self):
        result = check_mcp_registry_allow(
            [_registry("io.github.a/b")], _policy((DEFAULT,)), evidence={}
        )
        assert not result.passed
        assert "no registry recorded in apm.lock.yaml" in result.details[0]
        assert result.message == "1 MCP server(s) with no recorded registry"

    def test_the_summary_tells_missing_evidence_from_a_disallowed_registry(self):
        result = check_mcp_registry_allow(
            [_registry("io.github.a/b"), _registry("io.github.c/d")],
            _policy((CORP,)),
            evidence={"io.github.a/b": DEFAULT},
        )
        assert result.message == (
            "1 MCP server(s) from a registry the policy does not allow, "
            "1 MCP server(s) with no recorded registry"
        )

    def test_missing_evidence_is_fine_without_the_rule(self):
        assert check_mcp_registry_allow(
            [_registry("io.github.a/b")], _policy(None), evidence={}
        ).passed

    def test_self_defined_needs_no_evidence(self):
        assert check_mcp_registry_allow([_self_defined("local")], _policy(()), evidence={}).passed


# -- Lockfile evidence ------------------------------------------------------------------


class TestLockfile:
    def test_registries_by_server_skips_self_defined_and_strips_secrets(self):
        registries = registries_by_server(
            [
                _registry("io.github.a/b"),
                _registry("io.github.c/d", "https://u:p@MCP.corp.example/?t=1"),
                _self_defined("local"),
            ]
        )
        assert registries == {"io.github.a/b": DEFAULT, "io.github.c/d": CORP}

    def test_only_the_servers_a_run_installed_are_recorded(self):
        servers = [_registry("io.github.a/b"), _registry("io.github.c/d", CORP)]
        installed = {("claude", "io.github.c/d"), ("claude", "local")}
        assert installed_registries(servers, installed) == {("claude", "io.github.c/d"): CORP}

    @pytest.mark.parametrize(
        ("reached", "url", "recorded"),
        [
            (("claude", "cursor"), CORP, {"a": CORP}),
            (("claude",), CORP, {}),
            (("claude",), DEFAULT, {"a": DEFAULT}),
        ],
        ids=["every target", "one target, new registry", "one target, same registry"],
    )
    def test_a_row_stands_only_for_every_target_that_holds_the_server(self, reached, url, recorded):
        lock = LockFile()
        lock.mcp_target_servers = {"claude": ["a"], "cursor": ["a", "b"], "vscode": ["b"]}
        lock.mcp_registries = {"a": DEFAULT}
        record_mcp_registries(lock, {(runtime, "a"): url for runtime in reached})
        assert lock.mcp_registries == recorded

    def test_a_server_the_run_left_out_never_reads_the_registry_settings(self):
        config = Path.home() / ".apm" / "config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"mcp_registry_url": "https://registry.example.test:bad"}))
        assert installed_registries([_registry("io.github.a/b")], set()) == {}

    @pytest.mark.parametrize(
        ("generator", "trusted"),
        [
            (None, False),
            ("unknown", False),
            ("1.0.0", False),
            ("1.0.2a1", False),
            ("1.0.2", False),
            ("1.1.0rc1", True),
            ("1.1.0", True),
            ("1.2.0", True),
        ],
    )
    def test_rows_count_only_when_the_generator_supports_them(self, generator, trusted):
        """An older APM keeps the rows while it installs servers from elsewhere."""
        lock = LockFile(apm_version=generator)
        lock.mcp_servers = ["a"]
        lock.mcp_registries = {"a": DEFAULT}
        loaded = LockFile.from_yaml(lock.to_yaml())
        assert loaded.mcp_registries == ({"a": DEFAULT} if trusted else {})

    @pytest.mark.parametrize(
        ("generator", "trusted"), [("1.0.1", False), ("1.0.2", False), ("1.1.0", True)]
    )
    def test_a_supported_build_rejects_rows_from_older_releases(
        self, monkeypatch, generator, trusted
    ):
        """The running build trusts its own stamp, not the one of an older release."""
        monkeypatch.setattr("apm_cli.version.get_version", lambda: "1.1.0")
        lock = LockFile(apm_version=generator)
        lock.mcp_servers = ["a"]
        lock.mcp_registries = {"a": DEFAULT}
        loaded = LockFile.from_yaml(lock.to_yaml())
        assert loaded.mcp_registries == ({"a": DEFAULT} if trusted else {})

    def test_round_trip_is_sorted_and_additive(self):
        lock = LockFile(apm_version=installed_apm_version())
        lock.mcp_servers = ["b", "a"]
        lock.mcp_registries = {"b": CORP, "a": DEFAULT}
        text = lock.to_yaml()
        assert text.index("mcp_registries:\n  a:") < text.index("  b:")
        loaded = LockFile.from_yaml(text)
        assert loaded.mcp_registries == {"a": DEFAULT, "b": CORP}
        assert loaded.lockfile_version == lock.lockfile_version

    def test_prune_drops_removed_and_self_defined_servers(self):
        lock = LockFile()
        lock.mcp_servers = ["kept", "now-local"]
        lock.mcp_configs = {"kept": {"name": "kept"}, "now-local": {"registry": False}}
        lock.mcp_registries = {"kept": DEFAULT, "now-local": DEFAULT, "gone": DEFAULT}
        prune_mcp_registries(lock)
        assert lock.mcp_registries == {"kept": DEFAULT}

    def test_malformed_field_is_rejected(self):
        with pytest.raises(ValueError, match="mcp_registries"):
            LockFile.from_yaml("lockfile_version: '1'\nmcp_registries: [not, a, map]\n")


# -- --frozen ---------------------------------------------------------------------------


class _View:
    def __init__(self, deps):
        self.dependencies = deps


class TestFrozen:
    def test_registry_mismatch_is_a_reason(self, monkeypatch):
        monkeypatch.setenv("MCP_REGISTRY_URL", CORP)
        lock = LockFile()
        lock.mcp_registries = {"io.github.a/b": DEFAULT}
        reasons = registry_reasons(_View([_registry("io.github.a/b")]), lock)
        assert len(reasons) == 1
        assert CORP in reasons[0] and DEFAULT in reasons[0]

    def test_same_registry_is_no_reason(self):
        lock = LockFile()
        lock.mcp_registries = {"io.github.a/b": DEFAULT}
        assert registry_reasons(_View([_registry("io.github.a/b")]), lock) == []

    def test_lock_without_record_is_no_reason(self):
        assert registry_reasons(_View([_registry("io.github.a/b")]), LockFile()) == []

    @pytest.mark.parametrize(
        ("enforcement", "allow", "refused"),
        [("block", (CORP,), True), ("block", None, False), ("warn", (CORP,), False)],
    )
    def test_a_locked_server_without_a_row_is_refused_only_under_a_blocking_rule(
        self, enforcement, allow, refused
    ):
        policy = ApmPolicy(
            enforcement=enforcement, mcp=McpPolicy(registry=McpRegistryPolicy(allow=allow))
        )
        lock = LockFile()
        lock.mcp_servers = ["io.github.a/b", "self"]
        view = _View([_registry("io.github.a/b"), _registry("not-locked"), _self_defined("self")])
        reasons = unrecorded_registry_reasons(
            view, lock, McpAdmission(None, org_policy=lambda: policy)
        )
        assert len(reasons) == refused
        assert all("'io.github.a/b' has no registry recorded" in reason for reason in reasons)

    def test_policy_is_not_read_when_every_server_has_a_row(self):
        def unread():
            raise AssertionError("policy was read")

        lock = LockFile()
        lock.mcp_servers = ["io.github.a/b"]
        lock.mcp_registries = {"io.github.a/b": DEFAULT}
        view = _View([_registry("io.github.a/b")])
        assert unrecorded_registry_reasons(view, lock, McpAdmission(None, org_policy=unread)) == []
