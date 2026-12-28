"""Tests for apm_cli.policy.parser (load_policy, validate_policy)."""

import textwrap
import unittest

import pytest

from apm_cli.policy.parser import (
    PolicyValidationError,
    _build_policy,
    load_policy,
    validate_policy,
)
from apm_cli.policy.schema import ApmPolicy

pytestmark = pytest.mark.unit


class TestValidatePolicy(unittest.TestCase):
    """Test validate_policy on raw dicts."""

    def test_empty_dict_valid(self):
        errors, warnings = validate_policy({})
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_valid_enforcement_values(self):
        for val in ("warn", "block", "off"):
            errors, warnings = validate_policy({"enforcement": val})  # noqa: RUF059
            self.assertEqual(errors, [])

    def test_invalid_enforcement(self):
        errors, warnings = validate_policy({"enforcement": "strict"})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("enforcement", errors[0])

    def test_invalid_require_resolution(self):
        errors, warnings = validate_policy({"dependencies": {"require_resolution": "merge"}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("require_resolution", errors[0])

    def test_valid_require_resolution(self):
        for val in ("project-wins", "policy-wins", "block"):
            errors, warnings = validate_policy({"dependencies": {"require_resolution": val}})  # noqa: RUF059
            self.assertEqual(errors, [])

    def test_invalid_self_defined(self):
        errors, warnings = validate_policy({"mcp": {"self_defined": "ignore"}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("self_defined", errors[0])

    def test_valid_self_defined(self):
        for val in ("deny", "warn", "allow"):
            errors, warnings = validate_policy({"mcp": {"self_defined": val}})  # noqa: RUF059
            self.assertEqual(errors, [])

    def test_invalid_scripts(self):
        errors, warnings = validate_policy({"manifest": {"scripts": "warn"}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("scripts", errors[0])

    def test_valid_require_explicit_includes(self):
        for val in (True, False):
            errors, warnings = validate_policy({"manifest": {"require_explicit_includes": val}})
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])

    def test_invalid_require_explicit_includes_string(self):
        errors, warnings = validate_policy({"manifest": {"require_explicit_includes": "true"}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("require_explicit_includes", errors[0])

    def test_invalid_require_explicit_includes_int(self):
        errors, warnings = validate_policy({"manifest": {"require_explicit_includes": 1}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("require_explicit_includes", errors[0])

    def test_invalid_unmanaged_action(self):
        errors, warnings = validate_policy({"unmanaged_files": {"action": "block"}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("unmanaged_files.action", errors[0])

    def test_unmanaged_files_must_be_mapping(self):
        for bad in ([], ["x"], "warn", 1):
            errors, warnings = validate_policy({"unmanaged_files": bad})  # noqa: RUF059
            self.assertEqual(len(errors), 1, repr(bad))
            self.assertIn("unmanaged_files must be a YAML mapping", errors[0])

    def test_negative_cache_ttl(self):
        errors, warnings = validate_policy({"cache": {"ttl": -1}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("cache.ttl", errors[0])

    def test_zero_cache_ttl(self):
        errors, warnings = validate_policy({"cache": {"ttl": 0}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)

    def test_string_cache_ttl(self):
        errors, warnings = validate_policy({"cache": {"ttl": "fast"}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("cache.ttl", errors[0])

    def test_bool_cache_ttl(self):
        errors, warnings = validate_policy({"cache": {"ttl": True}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)

    def test_negative_max_depth(self):
        errors, warnings = validate_policy({"dependencies": {"max_depth": -5}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("max_depth", errors[0])

    def test_string_max_depth(self):
        errors, warnings = validate_policy({"dependencies": {"max_depth": "deep"}})  # noqa: RUF059
        self.assertEqual(len(errors), 1)

    def test_unknown_top_level_keys_no_error(self):
        """Unknown keys produce warnings but are not errors."""
        errors, warnings = validate_policy({"custom_field": True, "name": "test"})
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("custom_field", warnings[0])

    def test_invalid_dependency_commit_pins_warn_and_name_entry(self):
        entries = [
            "owner/repo#main",
            "owner/repo#v1.0.0",
            "owner/repo#abc1234",
            "owner/repo#^1.2.0",
            f"owner/repo#main#{'a' * 40}",
            f"owner/*#{'a' * 40}",
        ]
        errors, warnings = validate_policy({"dependencies": {"allow": entries}})

        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), len(entries))
        for entry, warning in zip(entries, warnings, strict=True):
            self.assertIn(entry, warning)
            self.assertIn("matches nothing", warning)

    def test_typo_and_wrong_typed_native_values_are_diagnosed(self):
        errors, warnings = validate_policy(
            {
                "version": "1.0",
                "enforcment": True,
                "cache": [],
                "dependencies": {"allow": ""},
            }
        )

        self.assertEqual(warnings, ["Unknown top-level policy key: 'enforcment'"])
        self.assertEqual(
            errors,
            [
                "cache must be a YAML mapping",
                "dependencies.allow must be a YAML list of package patterns (got str)",
            ],
        )

    def test_known_policy_blocks_and_pattern_items_use_native_schema_types(self):
        errors, _ = validate_policy(
            {
                "mcp": [],
                "manifest": [],
                "dependencies": {"allow": [123]},
            }
        )

        self.assertEqual(
            errors,
            [
                "mcp must be a YAML mapping",
                "manifest must be a YAML mapping",
                "dependencies.allow must be a YAML list of package patterns (got list)",
            ],
        )

    def test_non_dict_input(self):
        errors, warnings = validate_policy("not a dict")  # type: ignore[arg-type]  # noqa: RUF059
        self.assertEqual(len(errors), 1)
        self.assertIn("mapping", errors[0])

    def test_executables_block_valid(self):
        errors, warnings = validate_policy(  # noqa: RUF059
            {
                "executables": {
                    "deny_all": False,
                    "deny": ["bad/pkg"],
                    "require": ["org/hook"],
                    "recommend": ["org/vetted"],
                    "enforce": ["org/mandated"],
                }
            }
        )
        self.assertEqual(errors, [])

    def test_executables_deny_all_must_be_bool(self):
        errors, _ = validate_policy({"executables": {"deny_all": "yes"}})
        self.assertTrue(any("deny_all" in e for e in errors))

    def test_executables_deny_must_be_list(self):
        errors, _ = validate_policy({"executables": {"deny": "bad/pkg"}})
        self.assertTrue(any("executables.deny" in e for e in errors))

    def test_executables_must_be_mapping(self):
        errors, _ = validate_policy({"executables": ["bad/pkg"]})
        self.assertTrue(any("executables must be a YAML mapping" in e for e in errors))

    def test_bin_deploy_emits_deprecation_warning(self):
        _, warnings = validate_policy({"bin_deploy": {"deny_all": True}})
        self.assertTrue(any("deprecated" in w and "bin_deploy" in w for w in warnings))

    def test_enforce_emits_inert_warning(self):
        # M2 (#1873): writing executables.enforce must warn at validate time
        # that it is accepted but INERT in v1 (degrades to recommend).
        errors, warnings = validate_policy({"executables": {"enforce": ["org/mandated"]}})
        self.assertEqual(errors, [])
        self.assertTrue(any("enforce" in w and "INERT" in w and "recommend" in w for w in warnings))

    def test_empty_enforce_does_not_warn(self):
        _, warnings = validate_policy({"executables": {"enforce": []}})
        self.assertFalse(any("enforce" in w and "INERT" in w for w in warnings))

    def test_build_executables_policy(self):
        policy = _build_policy(
            {
                "executables": {
                    "deny_all": True,
                    "deny": ["bad/pkg"],
                    "require": ["org/hook"],
                    "recommend": ["org/vetted"],
                }
            }
        )
        self.assertTrue(policy.executables.deny_all)
        self.assertEqual(policy.executables.deny, ("bad/pkg",))
        self.assertEqual(policy.executables.require, ("org/hook",))
        self.assertEqual(policy.executables.recommend, ("org/vetted",))

    def test_build_executables_default_empty(self):
        policy = _build_policy({"name": "x"})
        self.assertFalse(policy.executables.deny_all)
        self.assertEqual(policy.executables.deny, ())

    def test_multiple_errors(self):
        errors, warnings = validate_policy(  # noqa: RUF059
            {
                "enforcement": "bad",
                "cache": {"ttl": -1},
                "mcp": {"self_defined": "nope"},
            }
        )
        self.assertEqual(len(errors), 3)


class TestLoadPolicyFromString(unittest.TestCase):
    """Test load_policy with YAML strings."""

    def test_valid_complete_policy(self):
        yaml_str = textwrap.dedent("""\
            name: acme-policy
            version: "1.0"
            enforcement: block
            extends: org
            cache:
              ttl: 1800
            dependencies:
              allow:
                - "contoso/*"
              deny:
                - "evil-corp/**"
              require:
                - "contoso/required-lib"
              require_resolution: policy-wins
              max_depth: 10
            mcp:
              allow:
                - "trusted-mcp/*"
              deny:
                - "bad-server"
              transport:
                allow:
                  - stdio
                  - sse
              self_defined: deny
              trust_transitive: true
            compilation:
              target:
                allow:
                  - vscode
                  - claude
                enforce: vscode
              strategy:
                enforce: distributed
              source_attribution: true
            manifest:
              required_fields:
                - description
                - version
              scripts: deny
              content_types:
                allow:
                  - rules
                  - prompts
            unmanaged_files:
              action: warn
              directories:
                - .github
                - docs
        """)
        policy, warnings = load_policy(yaml_str)

        self.assertEqual(warnings, [])
        self.assertEqual(policy.name, "acme-policy")
        self.assertEqual(policy.version, "1.0")
        self.assertEqual(policy.enforcement, "block")
        self.assertEqual(policy.extends, "org")
        self.assertEqual(policy.cache.ttl, 1800)
        self.assertEqual(policy.dependencies.allow, ("contoso/*",))
        self.assertEqual(policy.dependencies.deny, ("evil-corp/**",))
        self.assertEqual(policy.dependencies.require, ("contoso/required-lib",))
        self.assertEqual(policy.dependencies.require_resolution, "policy-wins")
        self.assertEqual(policy.dependencies.max_depth, 10)
        self.assertEqual(policy.mcp.allow, ("trusted-mcp/*",))
        self.assertEqual(policy.mcp.deny, ("bad-server",))
        self.assertEqual(policy.mcp.transport.allow, ("stdio", "sse"))
        self.assertEqual(policy.mcp.self_defined, "deny")
        self.assertTrue(policy.mcp.trust_transitive)
        self.assertEqual(policy.compilation.target.allow, ("copilot", "claude"))
        self.assertEqual(policy.compilation.target.enforce, "copilot")
        self.assertEqual(policy.compilation.strategy.enforce, "distributed")
        self.assertTrue(policy.compilation.source_attribution)
        self.assertEqual(policy.manifest.required_fields, ("description", "version"))
        self.assertEqual(policy.manifest.scripts, "deny")
        self.assertEqual(policy.manifest.content_types, {"allow": ["rules", "prompts"]})
        self.assertEqual(policy.unmanaged_files.action, "warn")
        self.assertEqual(policy.unmanaged_files.directories, (".github", "docs"))

    def test_minimal_policy(self):
        yaml_str = "name: minimal\nversion: '0.1'"
        policy, warnings = load_policy(yaml_str)
        self.assertEqual(warnings, [])
        self.assertEqual(policy.name, "minimal")
        self.assertEqual(policy.version, "0.1")
        # Everything else should be defaults
        self.assertEqual(policy.enforcement, "warn")
        self.assertEqual(policy.cache.ttl, 3600)
        self.assertIsNone(policy.dependencies.allow)
        self.assertEqual(policy.dependencies.max_depth, 50)
        self.assertFalse(policy.manifest.require_explicit_includes)
        self.assertIsNone(policy.unmanaged_files.action)
        self.assertIsNone(policy.unmanaged_files.directories)

    def test_require_explicit_includes_true(self):
        yaml_str = textwrap.dedent("""
            manifest:
              require_explicit_includes: true
        """)
        policy, warnings = load_policy(yaml_str)
        self.assertEqual(warnings, [])
        self.assertTrue(policy.manifest.require_explicit_includes)

    def test_require_explicit_includes_no_unknown_warning(self):
        yaml_str = textwrap.dedent("""
            manifest:
              require_explicit_includes: false
        """)
        policy, warnings = load_policy(yaml_str)
        self.assertEqual(warnings, [])
        self.assertFalse(policy.manifest.require_explicit_includes)

    def test_empty_yaml(self):
        policy, warnings = load_policy("")  # noqa: RUF059
        self.assertIsInstance(policy, ApmPolicy)
        self.assertEqual(policy.name, "")

    def test_invalid_enforcement_raises(self):
        with self.assertRaises(PolicyValidationError) as ctx:
            load_policy("enforcement: strict")
        self.assertIn("enforcement", ctx.exception.errors[0])

    def test_invalid_require_resolution_raises(self):
        yaml_str = "dependencies:\n  require_resolution: merge"
        with self.assertRaises(PolicyValidationError):
            load_policy(yaml_str)

    def test_invalid_self_defined_raises(self):
        yaml_str = "mcp:\n  self_defined: ignore"
        with self.assertRaises(PolicyValidationError):
            load_policy(yaml_str)

    def test_invalid_cache_ttl_negative(self):
        with self.assertRaises(PolicyValidationError):
            load_policy("cache:\n  ttl: -10")

    def test_invalid_cache_ttl_string(self):
        with self.assertRaises(PolicyValidationError):
            load_policy("cache:\n  ttl: fast")

    def test_nested_missing_sections_use_defaults(self):
        yaml_str = textwrap.dedent("""\
            name: partial
            dependencies:
              allow:
                - "org/*"
        """)
        policy, warnings = load_policy(yaml_str)  # noqa: RUF059
        self.assertEqual(policy.dependencies.allow, ("org/*",))
        self.assertIsNone(policy.dependencies.deny)
        self.assertEqual(policy.dependencies.effective_deny, ())
        self.assertEqual(policy.dependencies.max_depth, 50)
        self.assertEqual(policy.mcp.self_defined, "warn")

    def test_extends_org(self):
        policy, warnings = load_policy("extends: org")  # noqa: RUF059
        self.assertEqual(policy.extends, "org")

    def test_extends_owner_repo(self):
        policy, warnings = load_policy("extends: acme/policies")  # noqa: RUF059
        self.assertEqual(policy.extends, "acme/policies")

    def test_extends_url(self):
        policy, warnings = load_policy("extends: https://example.com/policy.yml")  # noqa: RUF059
        self.assertEqual(policy.extends, "https://example.com/policy.yml")

    def test_malformed_yaml_raises(self):
        with self.assertRaises(PolicyValidationError) as ctx:
            load_policy(":\n  bad:\n- yaml: [")
        self.assertTrue(any("YAML parse error" in e for e in ctx.exception.errors))

    def test_yaml_list_not_mapping_raises(self):
        with self.assertRaises(PolicyValidationError):
            load_policy("- item1\n- item2")

    def test_version_coerced_to_string(self):
        policy, warnings = load_policy("version: '2.0'")  # noqa: RUF059
        self.assertEqual(policy.version, "2.0")

    def test_long_yaml_string_does_not_crash(self):
        """Long YAML strings (> PATH_MAX on macOS) must not raise OSError."""
        # Build a YAML payload larger than typical PATH_MAX limits (1024 bytes)
        # so that Path.is_file() can raise ENAMETOOLONG on macOS.
        long_comment = "# " + "x" * 2048 + "\n"
        yaml_str = long_comment + "name: long-policy\n" + "version: '1.0'\n" + "enforcement: off\n"
        # Ensure the string is long enough to trigger ENAMETOOLONG on macOS
        self.assertGreater(len(yaml_str), 1024)

        # This should parse as inline YAML, not as a file path
        policy, warnings = load_policy(yaml_str)  # noqa: RUF059
        self.assertEqual(policy.name, "long-policy")
        self.assertEqual(policy.version, "1.0")
        self.assertEqual(policy.enforcement, "off")

    def test_omitted_unmanaged_files_yields_none_action(self):
        """Absent unmanaged_files block -> action is None (no opinion)."""
        policy, _ = load_policy("name: test\nenforcement: warn\n")
        self.assertIsNone(policy.unmanaged_files.action)
        self.assertEqual(policy.unmanaged_files.effective_action, "ignore")
        self.assertIsNone(policy.unmanaged_files.directories)

    def test_unmanaged_exclude_null_is_transparent(self):
        """`exclude: null` -> None (no opinion / transparent during merge)."""
        yaml_str = textwrap.dedent("""
            unmanaged_files:
              action: warn
              exclude: null
        """)
        policy, _ = load_policy(yaml_str)
        self.assertIsNone(policy.unmanaged_files.exclude)

    def test_unmanaged_exclude_empty_list_is_explicit(self):
        """`exclude: []` -> empty tuple (explicit override, not transparent)."""
        yaml_str = textwrap.dedent("""
            unmanaged_files:
              action: warn
              exclude: []
        """)
        policy, _ = load_policy(yaml_str)
        self.assertEqual(policy.unmanaged_files.exclude, ())

    def test_unmanaged_exclude_list_parses_to_tuple(self):
        """`exclude: [..]` -> tuple of globs."""
        yaml_str = textwrap.dedent("""
            unmanaged_files:
              action: warn
              exclude:
                - .github/copilot-instructions.md
                - .claude/settings.local.json
        """)
        policy, _ = load_policy(yaml_str)
        self.assertEqual(
            policy.unmanaged_files.exclude,
            (".github/copilot-instructions.md", ".claude/settings.local.json"),
        )

    def test_unmanaged_exclude_absent_is_none(self):
        """Key absent -> None (no opinion / transparent during merge)."""
        yaml_str = textwrap.dedent("""
            unmanaged_files:
              action: warn
        """)
        policy, _ = load_policy(yaml_str)
        self.assertIsNone(policy.unmanaged_files.exclude)

    def test_absent_dependencies_block_gives_none_deny_and_require(self):
        """Entirely absent dependencies: block -> deny=None, require=None (Fix 2)."""
        policy, _ = load_policy("name: p\nversion: '1'\nenforcement: warn\n")
        self.assertIsNone(policy.dependencies.deny, "absent block must yield deny=None")
        self.assertIsNone(policy.dependencies.require, "absent block must yield require=None")

    def test_yaml_null_deny_gives_none(self):
        """YAML 'deny: null' (or bare 'deny:') must be treated as no opinion, not empty list (Fix 2)."""
        yaml_str = "name: p\nversion: '1'\nenforcement: warn\ndependencies:\n  deny:\n  require:\n"
        policy, _ = load_policy(yaml_str)
        self.assertIsNone(policy.dependencies.deny, "deny: null must yield None, not ()")
        self.assertIsNone(policy.dependencies.require, "require: null must yield None, not ()")

    def test_explicit_empty_deny_list_gives_empty_tuple(self):
        """Explicit 'deny: []' must give () (explicit empty override), not None."""
        yaml_str = (
            "name: p\nversion: '1'\nenforcement: warn\ndependencies:\n  deny: []\n  require: []\n"
        )
        policy, _ = load_policy(yaml_str)
        self.assertEqual(policy.dependencies.deny, (), "deny: [] must yield ()")
        self.assertEqual(policy.dependencies.require, (), "require: [] must yield ()")


class TestSecurityAuditParsing(unittest.TestCase):
    """Validation + build for the security.audit policy section."""

    def test_valid_security_audit(self):
        data = {"security": {"audit": {"on_install": "block", "external": ["skillspector"]}}}
        errors, _ = validate_policy(data)
        self.assertEqual(errors, [])
        policy = _build_policy(data)
        self.assertEqual(policy.security.audit.on_install, "block")
        self.assertEqual(policy.security.audit.external, ("skillspector",))

    def test_invalid_on_install_value(self):
        errors, _ = validate_policy({"security": {"audit": {"on_install": "nope"}}})
        self.assertTrue(errors)
        self.assertIn("on_install", errors[0])

    def test_security_is_known_top_level_key(self):
        # Should not surface an "unknown key" warning.
        _, warnings = validate_policy({"security": {"audit": {"on_install": "warn"}}})
        self.assertFalse(any("security" in w for w in warnings))

    def test_missing_security_defaults_to_none(self):
        policy = _build_policy({})
        self.assertIsNone(policy.security.audit.on_install)
        self.assertIsNone(policy.security.audit.external)


if __name__ == "__main__":
    unittest.main()


class TestMcpTransportAllowCanonicalization(unittest.TestCase):
    """mcp.transport.allow is canonicalized once, at parse time."""

    def test_http_alias_folds_into_streamable_http(self):
        policy, warnings = load_policy(
            "mcp:\n  transport:\n    allow: [HTTP, stdio, streamable-http]\n"
        )
        self.assertEqual(warnings, [])
        self.assertEqual(policy.mcp.transport.allow, ("streamable-http", "stdio"))

    def test_unknown_transport_warns(self):
        policy, warnings = load_policy("mcp:\n  transport:\n    allow: [stdio, websocket]\n")
        self.assertEqual(policy.mcp.transport.allow, ("stdio", "websocket"))
        self.assertEqual(len(warnings), 1)
        self.assertIn("unknown transport 'websocket'", warnings[0])

    def test_inheritance_intersects_canonical_names(self):
        from apm_cli.policy.inheritance import merge_policies

        parent, _ = load_policy("mcp:\n  transport:\n    allow: [stdio, http]\n")
        child, _ = load_policy("mcp:\n  transport:\n    allow: [streamable-http, sse]\n")
        merged = merge_policies(parent, child)
        self.assertEqual(merged.mcp.transport.allow, ("streamable-http",))


class TestUnknownMcpKeyWarning(unittest.TestCase):
    """A misspelled key under ``mcp`` warns instead of silently switching a rule off (#5542)."""

    def test_misspelled_require_pinned_version_warns_with_closest_key(self):
        errors, warnings = validate_policy(
            {"mcp": {"require_pinned_versions": True, "self_defined": "deny"}}
        )
        self.assertEqual(errors, [])
        self.assertEqual(
            warnings,
            [
                "Unknown policy key: 'mcp.require_pinned_versions' "
                "(ignored; did you mean 'mcp.require_pinned_version'?)"
            ],
        )

    def test_unrelated_unknown_mcp_key_warns_without_hint(self):
        _, warnings = validate_policy({"mcp": {"zzz": 1}})
        self.assertEqual(warnings, ["Unknown policy key: 'mcp.zzz' (ignored)"])

    def test_known_and_extension_mcp_keys_do_not_warn(self):
        errors, warnings = validate_policy(
            {
                "mcp": {
                    "allow": [],
                    "deny": [],
                    "transport": {"allow": ["stdio"]},
                    "self_defined": "warn",
                    "trust_transitive": False,
                    "require_pinned_version": True,
                    "x-acme-note": "kept",
                }
            }
        )
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
