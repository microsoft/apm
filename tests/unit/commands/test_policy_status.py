"""Tests for ``apm policy status`` diagnostic command."""

from __future__ import annotations

import json
import textwrap
import unicodedata
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from click.testing import CliRunner

from apm_cli.commands.policy import (
    _build_report,
    _count_rules,
    _format_age,
    _pinned_allow_entries,
    _resolve_chain_refs,
)
from apm_cli.commands.policy import (
    policy as policy_group,
)
from apm_cli.policy.discovery import PolicyFetchResult, _CacheEntry
from apm_cli.policy.parser import load_policy
from apm_cli.policy.schema import ApmPolicy

pytestmark = pytest.mark.component

# -- Fixtures -------------------------------------------------------


@pytest.fixture
def runner():
    return CliRunner()


def _make_policy(yaml_str: str) -> ApmPolicy:
    pol, _ = load_policy(yaml_str)
    return pol


def _rich_policy() -> ApmPolicy:
    """A policy with a non-trivial set of rules across sections."""
    return _make_policy(
        textwrap.dedent(
            """\
            name: test-policy
            version: '1.0'
            enforcement: block
            dependencies:
              deny:
                - evil/*
                - bad/actor
              allow:
                - safe/*
              require:
                - org/baseline
            mcp:
              deny:
                - bad-mcp
              transport:
                allow: [stdio]
            compilation:
              target:
                allow: [vscode, claude]
            manifest:
              required_fields: [name, version]
            unmanaged_files:
              directories: [.legacy, .scratch]
            """
        )
    )


def _table_value(output: str, field: str) -> str:
    """The Value cell of *field* in a rendered status table, folded lines joined."""
    value, inside = [], False
    for line in output.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 2:
            inside = False if inside and line.strip().startswith("+") else inside
            continue
        if cells[0] == field:
            inside = True
        elif cells[0]:
            inside = False
        if inside:
            value.append(cells[1])
    return "".join(value)


def _ascii_only(text: str) -> bool:
    """Return True iff every codepoint is printable ASCII (U+0020-U+007E)."""
    for ch in text:
        if ch in ("\n", "\r", "\t"):
            continue
        cp = ord(ch)
        if cp < 0x20 or cp > 0x7E:
            # Allow Rich box-drawing characters in *rendered* output --
            # they originate from the Rich library, not our source code.
            # The encoding rule applies to source/CLI strings we author.
            if unicodedata.category(ch).startswith("C"):
                return False
            # Box-drawing & similar are tolerated in Rich-rendered output;
            # this guard exists to catch emojis or stray smart-quotes in
            # text we control.
            if 0x2500 <= cp <= 0x257F:
                continue
            if cp in (
                0x2501,
                0x2503,
                0x250F,
                0x2513,
                0x2517,
                0x251B,
                0x2523,
                0x252B,
                0x2533,
                0x253B,
                0x254B,
                0x2578,
                0x2579,
                0x257A,
                0x257B,
            ):
                continue
            return False
    return True


# -- _format_age ----------------------------------------------------


class TestFormatAge:
    def test_none(self):
        assert _format_age(None) == "n/a"

    def test_seconds(self):
        assert _format_age(5) == "5s ago"

    def test_minutes(self):
        assert _format_age(125) == "2m ago"

    def test_hours(self):
        assert _format_age(3600 * 3 + 12) == "3h ago"

    def test_days(self):
        assert _format_age(3600 * 24 * 8) == "8d ago"


# -- _count_rules ---------------------------------------------------


class TestCountRules:
    def test_empty_policy(self):
        counts = _count_rules(ApmPolicy())
        # Allow-list "no opinion" reports -1 to distinguish from explicit empty.
        assert counts["dependencies_allow"] == -1
        assert counts["dependencies_deny"] == 0
        assert counts["mcp_transports_allowed"] == -1
        assert counts["compilation_targets_allowed"] == -1
        assert counts["compilation_target_enforced"] == 0
        assert counts["compilation_strategy_enforced"] == 0

    def test_rich_policy(self):
        counts = _count_rules(_rich_policy())
        assert counts["dependencies_deny"] == 2
        assert counts["dependencies_allow"] == 1
        assert counts["dependencies_require"] == 1
        assert counts["mcp_deny"] == 1
        assert counts["mcp_transports_allowed"] == 1
        assert counts["compilation_targets_allowed"] == 2
        assert counts["manifest_required_fields"] == 2
        assert counts["unmanaged_files_directories"] == 2

    def test_none(self):
        assert _count_rules(None) == {}

    def test_pinned_allow_entries_are_listed(self):
        policy = _make_policy(
            "dependencies:\n  allow:\n    - owner/repo#" + "a" * 40 + "\n"
        )
        assert _pinned_allow_entries(policy) == ["owner/repo#" + "a" * 40]
        assert _pinned_allow_entries(ApmPolicy()) == []

    def test_compilation_target_enforce_only(self, runner):
        policy = _make_policy(
            "name: target-enforce\nversion: '1'\ncompilation:\n  target:\n    enforce: copilot\n"
        )
        counts = _count_rules(policy)
        assert counts["compilation_target_enforced"] == 1
        assert counts["compilation_strategy_enforced"] == 0
        result_obj = PolicyFetchResult(policy=policy, source="org:contoso/.github", outcome="found")
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status"])
        assert result.exit_code == 0, result.output
        assert "enforced compilation target (copilot)" in result.output
        assert "Effective rules | none" not in result.output
        assert _ascii_only(result.output)

    def test_compilation_strategy_enforce_only(self, runner):
        policy = _make_policy(
            "name: strategy-enforce\nversion: '1'\ncompilation:\n  strategy:\n    enforce: distributed\n"
        )
        counts = _count_rules(policy)
        assert counts["compilation_strategy_enforced"] == 1
        assert counts["compilation_target_enforced"] == 0
        result_obj = PolicyFetchResult(policy=policy, source="org:contoso/.github", outcome="found")
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status"])
        assert result.exit_code == 0, result.output
        assert "enforced compilation strategy (distributed)" in result.output
        assert "Effective rules | none" not in result.output
        assert _ascii_only(result.output)

    def test_whitespace_enforce_counts_as_unset(self, runner):
        policy = _make_policy(
            "name: blank-enforce\nversion: '1'\ncompilation:\n  target:\n    enforce: '   '\n"
            "  strategy:\n    enforce: ''\n"
        )
        result_obj = PolicyFetchResult(policy=policy, source="org:contoso/.github", outcome="found")
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["rule_counts"]["compilation_target_enforced"] == 0
        assert data["rule_counts"]["compilation_strategy_enforced"] == 0
        assert not any("enforced compilation" in line for line in data["rule_summary"])

    def test_allow_only_policy_keeps_enforce_counts_zero(self, runner):
        policy = _make_policy(
            "name: allow-only\nversion: '1'\ncompilation:\n  target:\n    allow: [copilot]\n"
        )
        result_obj = PolicyFetchResult(policy=policy, source="org:contoso/.github", outcome="found")
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["rule_counts"]["compilation_targets_allowed"] == 1
        assert data["rule_counts"]["compilation_target_enforced"] == 0
        assert data["rule_counts"]["compilation_strategy_enforced"] == 0
        assert data["rule_summary"] == ["1 compilation target restrictions"]


# -- Status command renderings -------------------------------------


class TestStatusFoundOutcome:
    def test_json_lists_pinned_dependency_allow_entries(self, runner):
        entry = "owner/repo#" + "a" * 40
        policy = _make_policy(f"dependencies:\n  allow:\n    - {entry}\n")
        result_obj = PolicyFetchResult(policy=policy, source="org:contoso/.github", outcome="found")
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["pinned_dependency_allow_entries"] == [entry]
        assert entry in data["rule_summary"][-1]

    def test_renders_found_outcome(self, runner):
        result_obj = PolicyFetchResult(
            policy=_rich_policy(),
            source="org:contoso/.github",
            outcome="found",
            cached=True,
            cache_age_seconds=120,
        )
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status"])
        assert result.exit_code == 0, result.output
        assert "found" in result.output
        assert "block" in result.output  # enforcement
        assert "org:contoso/.github" in result.output
        assert "2m ago" in result.output
        assert "dependency denies" in result.output
        assert _ascii_only(result.output)


class TestStatusAbsentOutcome:
    def test_renders_absent_cleanly(self, runner):
        result_obj = PolicyFetchResult(
            source="org:contoso/.github",
            outcome="absent",
        )
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status"])
        assert result.exit_code == 0, result.output
        assert "absent" in result.output
        assert "n/a" in result.output  # enforcement + cache_age
        assert "none" in result.output  # extends + rules
        assert _ascii_only(result.output)

    def test_shows_masked_404_hint(self, runner):
        """#3754: `apm policy status` is where the masked-404 hint is visible."""
        result_obj = PolicyFetchResult(
            outcome="absent",
            discovery_hint="contoso/.github-private returned 404.",
        )
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            table = runner.invoke(policy_group, ["status"])
            as_json = runner.invoke(policy_group, ["status", "--json"])
        assert "contoso/.github-private returned 404." in table.output
        assert json.loads(as_json.output)["discovery_hint"] == result_obj.discovery_hint


class TestStatusCachedStaleOutcome:
    def test_renders_stale_with_refresh_error(self, runner):
        result_obj = PolicyFetchResult(
            policy=_rich_policy(),
            source="org:contoso/.github",
            outcome="cached_stale",
            cached=True,
            cache_stale=True,
            cache_age_seconds=3600 * 24 * 8,
            fetch_error="HTTP 503 fetching contoso/.github",
        )
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status"])
        assert result.exit_code == 0, result.output
        assert "cached_stale" in result.output
        assert "stale" in result.output
        assert "8d ago" in result.output
        assert "refresh failed" in result.output
        assert "HTTP 503" in result.output
        assert _ascii_only(result.output)


class TestStatusJsonOutput:
    def test_json_is_valid_with_expected_schema(self, runner):
        result_obj = PolicyFetchResult(
            policy=_rich_policy(),
            source="org:contoso/.github",
            outcome="found",
            cached=False,
            cache_age_seconds=None,
        )
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        for key in (
            "outcome",
            "source",
            "enforcement",
            "cache_age_seconds",
            "cache_age_human",
            "cache_stale",
            "cached",
            "fetch_error",
            "error",
            "extends_chain",
            "rule_counts",
            "rule_summary",
        ):
            assert key in data, f"missing key: {key}"
        assert data["outcome"] == "found"
        assert data["enforcement"] == "block"
        assert data["rule_counts"]["dependencies_deny"] == 2
        assert isinstance(data["extends_chain"], list)
        assert isinstance(data["rule_summary"], list)
        assert _ascii_only(result.output)

    def test_dash_o_json_alias(self, runner):
        result_obj = PolicyFetchResult(
            source="org:contoso/.github",
            outcome="absent",
        )
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "-o", "json"])
        assert result.exit_code == 0, result.output
        json.loads(result.output)  # must parse


class TestStatusCredentialRedaction:
    def test_legacy_cache_refs_and_source_are_redacted(self, tmp_path: Path) -> None:
        raw_leaf = "https://alice:s3cr3t@policy.example.com/apm-policy.yml?sig=private-signature"
        raw_parent = "https://bob:parent-secret@policy.example.com/base.yml"
        policy = _rich_policy()
        result = PolicyFetchResult(
            policy=policy,
            source=f"url:{raw_leaf}",
            outcome="found",
        )
        legacy_entry = _CacheEntry(
            policy=policy,
            source=f"url:{raw_leaf}",
            age_seconds=10,
            stale=False,
            chain_refs=[raw_parent, raw_leaf],
        )

        with patch(
            "apm_cli.commands.policy._read_cache_entry",
            return_value=legacy_entry,
        ):
            chain = _resolve_chain_refs(result, tmp_path)
        report = _build_report(result, chain, _count_rules(policy))

        source = urlparse(report["source"].removeprefix("url:"))
        assert source.username is None
        assert source.password is None
        assert source.query == ""
        assert source.hostname == "policy.example.com"
        assert source.path == "/apm-policy.yml"

        assert len(report["extends_chain"]) == 1
        parent = urlparse(report["extends_chain"][0])
        assert parent.username is None
        assert parent.password is None
        assert parent.query == ""
        assert parent.hostname == "policy.example.com"
        assert parent.path == "/base.yml"
        assert "s3cr3t" not in json.dumps(report)
        assert "parent-secret" not in json.dumps(report)


class TestStatusNoCache:
    def test_no_cache_routes_through_chain_aware_discovery(self, runner):
        result_obj = PolicyFetchResult(source="org:contoso/.github", outcome="absent")
        with (
            patch(
                "apm_cli.commands.policy.discover_policy",
                side_effect=AssertionError("lower-level discovery bypass"),
                create=True,
            ),
            patch(
                "apm_cli.commands.policy.discover_policy_with_chain",
                return_value=result_obj,
            ) as mock_chain,
        ):
            result = runner.invoke(policy_group, ["status", "--no-cache"])
        assert result.exit_code == 0, result.output
        mock_chain.assert_called_once()
        assert mock_chain.call_args.kwargs["no_cache"] is True


class TestStatusPolicySourceOverride:
    def test_policy_source_override(self, runner, tmp_path):
        policy_file = tmp_path / "apm-policy.yml"
        policy_file.write_text(
            "name: override-policy\nversion: '1.0'\nenforcement: warn\n",
            encoding="utf-8",
        )
        with runner.isolated_filesystem(temp_dir=tmp_path):
            result = runner.invoke(
                policy_group,
                ["status", "--policy-source", str(policy_file), "--json"],
            )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["enforcement"] == "warn"
        assert data["source"].startswith("file:")
        assert str(policy_file) in data["source"]

    def test_json_surfaces_unknown_top_level_key_warning(self, runner, tmp_path):
        policy_file = tmp_path / "apm-policy.yml"
        policy_file.write_text(
            ("version: '1.0'\nenforcment: true\ndependencies:\n  deny: [blocked/package]\n"),
            encoding="utf-8",
        )

        result = runner.invoke(
            policy_group,
            ["status", "--check", "--policy-source", str(policy_file), "--json"],
        )

        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["warnings"] == ["Unknown top-level policy key: 'enforcment'"]

    def test_json_preserves_warning_when_policy_has_schema_errors(self, runner, tmp_path):
        policy_file = tmp_path / "apm-policy.yml"
        policy_file.write_text(
            ("version: '1.0'\nenforcment: true\ncache: []\ndependencies:\n  allow: ''\n"),
            encoding="utf-8",
        )

        result = runner.invoke(
            policy_group,
            ["status", "--check", "--policy-source", str(policy_file), "--json"],
        )

        assert result.exit_code == 1, result.output
        data = json.loads(result.output)
        assert data["error"] is not None
        assert "cache must be a YAML mapping" in data["error"]
        assert "dependencies.allow must be a YAML list" in data["error"]
        assert data["warnings"] == ["Unknown top-level policy key: 'enforcment'"]

    @pytest.mark.parametrize("as_json", [False, True])
    def test_a_pinned_policy_shows_its_schema_pin(self, runner, tmp_path, as_json):
        """#6626: the pinned contract is a status row and a JSON key."""
        pin = "https://microsoft.github.io/apm/specs/schemas/policy-v0.1.schema.json"
        policy_file = tmp_path / "apm-policy.yml"
        policy_file.write_text(
            f"$schema: '{pin}'\nname: pinned\ndependencies:\n  deny: [evil/*]\n",
            encoding="utf-8",
        )
        args = ["status", "--policy-source", str(policy_file)]
        result = runner.invoke(policy_group, [*args, "--json"] if as_json else args)
        assert result.exit_code == 0, result.output
        if as_json:
            data = json.loads(result.output)
            assert data["schema_pin"] == pin
            assert data["warnings"] == []
        else:
            rows = [line for line in result.output.splitlines() if "Schema pin" in line]
            assert len(rows) == 1, result.output
            shown = urlparse(_table_value(result.output, "Schema pin"))
            assert (shown.hostname, shown.path) == (urlparse(pin).hostname, urlparse(pin).path)

    def test_an_unpinned_policy_has_no_schema_pin(self, runner, tmp_path):
        """Control: an unpinned policy's report is the one main renders."""
        policy_file = tmp_path / "apm-policy.yml"
        policy_file.write_text("name: plain\ndependencies:\n  deny: [evil/*]\n", encoding="utf-8")
        args = ["status", "--policy-source", str(policy_file)]
        data = json.loads(runner.invoke(policy_group, [*args, "--json"]).output)
        assert "schema_pin" not in data
        assert "Schema pin" not in runner.invoke(policy_group, args).output

    def test_an_unknown_major_is_reported_and_fails_check(self, runner, tmp_path):
        pin = "https://microsoft.github.io/apm/specs/schemas/policy-2.0.0.schema.json"
        policy_file = tmp_path / "apm-policy.yml"
        policy_file.write_text(f"$schema: '{pin}'\nname: future\n", encoding="utf-8")
        result = runner.invoke(
            policy_group,
            ["status", "--check", "--policy-source", str(policy_file), "--json"],
        )
        assert result.exit_code == 1, result.output
        data = json.loads(result.output)
        assert data["outcome"] == "unsupported_schema"
        assert "major 0" in data["error"]

    def test_policy_source_routes_through_chain_aware_discovery(self, runner):
        result_obj = PolicyFetchResult(
            policy=_rich_policy(),
            source="url:https://example.com/p.yml",
            outcome="found",
        )
        with (
            patch(
                "apm_cli.commands.policy.discover_policy",
                side_effect=AssertionError("lower-level discovery bypass"),
                create=True,
            ),
            patch(
                "apm_cli.commands.policy.discover_policy_with_chain",
                return_value=result_obj,
            ) as mock_chain,
        ):
            result = runner.invoke(
                policy_group,
                ["status", "--policy-source", "https://example.com/p.yml"],
            )
        assert result.exit_code == 0, result.output
        mock_chain.assert_called_once()
        assert mock_chain.call_args.kwargs["policy_override"] == "https://example.com/p.yml"


class TestStatusExitCodes:
    @pytest.mark.parametrize(
        "outcome",
        [
            "found",
            "absent",
            "cached_stale",
            "cache_miss_fetch_fail",
            "garbage_response",
            "malformed",
            "no_git_remote",
            "disabled",
            "empty",
        ],
    )
    def test_exit_code_is_always_zero(self, runner, outcome):
        result_obj = PolicyFetchResult(outcome=outcome)
        if outcome in ("found", "cached_stale", "empty"):
            result_obj.policy = _rich_policy()
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status"])
        assert result.exit_code == 0, (
            f"outcome={outcome} produced exit {result.exit_code}\noutput:\n{result.output}"
        )


class TestStatusDiscoveryException:
    def test_unexpected_error_still_exits_zero(self, runner):
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            side_effect=RuntimeError("boom"),
        ):
            result = runner.invoke(policy_group, ["status"])
        assert result.exit_code == 0
        # The synthetic outcome should land in the rendered table.
        assert "cache_miss_fetch_fail" in result.output


class TestStatusAsciiOnly:
    @pytest.mark.parametrize(
        "outcome,policy_obj,extras",
        [
            ("found", _rich_policy(), {"cached": True, "cache_age_seconds": 60}),
            ("absent", None, {}),
            (
                "cached_stale",
                _rich_policy(),
                {
                    "cached": True,
                    "cache_stale": True,
                    "cache_age_seconds": 99999,
                    "fetch_error": "boom",
                },
            ),
            ("disabled", None, {}),
        ],
    )
    def test_renderings_are_ascii_safe(self, runner, outcome, policy_obj, extras):
        result_obj = PolicyFetchResult(
            outcome=outcome,
            policy=policy_obj,
            source="org:contoso/.github",
            **extras,
        )
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            table_result = runner.invoke(policy_group, ["status"])
            json_result = runner.invoke(policy_group, ["status", "--json"])
        assert _ascii_only(table_result.output), (
            f"non-ASCII output for outcome={outcome}: {table_result.output!r}"
        )
        assert _ascii_only(json_result.output), (
            f"non-ASCII JSON for outcome={outcome}: {json_result.output!r}"
        )


class TestStatusCheckFlag:
    """``--check`` flips exit code to 1 when no usable policy is found."""

    def test_check_exits_zero_when_outcome_is_found(self, runner):
        result_obj = PolicyFetchResult(outcome="found", policy=_rich_policy())
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "--check"])
        assert result.exit_code == 0, result.output

    @pytest.mark.parametrize(
        "outcome",
        [
            "absent",
            "cache_miss_fetch_fail",
            "garbage_response",
            "malformed",
            "no_git_remote",
            "disabled",
            "empty",
        ],
    )
    def test_check_exits_one_when_policy_unresolvable(self, runner, outcome):
        result_obj = PolicyFetchResult(outcome=outcome)
        if outcome == "empty":
            result_obj.policy = _rich_policy()
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "--check"])
        assert result.exit_code == 1, (
            f"outcome={outcome} should exit 1 with --check, got "
            f"{result.exit_code}\noutput:\n{result.output}"
        )

    def test_check_exits_one_on_discovery_exception(self, runner):
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            side_effect=RuntimeError("boom"),
        ):
            result = runner.invoke(policy_group, ["status", "--check"])
        assert result.exit_code == 1
        assert "cache_miss_fetch_fail" in result.output

    def test_check_with_json_output(self, runner):
        """--check still emits JSON; only the exit code changes."""
        result_obj = PolicyFetchResult(outcome="absent")
        with patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=result_obj,
        ):
            result = runner.invoke(policy_group, ["status", "--check", "--json"])
        assert result.exit_code == 1
        payload = json.loads(result.output)
        assert payload["outcome"] == "absent"
