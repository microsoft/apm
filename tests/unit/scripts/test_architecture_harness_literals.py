"""Contract for the harness-literal and native-settings-writer registry guards."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.architecture_linter.checks.registry_harness_literals import (
    HARNESS_LITERAL_LEGACY_PATH,
    RULE_HARNESS_LITERALS,
    RULE_NATIVE_SETTINGS,
)
from scripts.architecture_linter.models import Violation
from scripts.architecture_linter.runner import run_selected_rules

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-accepted-target-vocabulary")]

ROOT = Path(__file__).resolve().parents[3]
_CATALOG = "src/apm_cli/core/target_catalog.py"
_PROFILES = "src/apm_cli/integration/targets.py"
_CONSUMER = "src/apm_cli/utils/paths.py"
_ENV_REFERENCES = "src/apm_cli/mcp_env_reference.py"

# The 19 harness names whose literals predate the guard. Growing this set is a
# reviewed decision: it needs an edit here and in the allowlist file.
_LEGACY = (
    "agent-skills",
    "antigravity",
    "claude",
    "codex",
    "copilot",
    "copilot-app",
    "copilot-cowork",
    "cursor",
    "gemini",
    "grok-bot",
    "grok-build",
    "grok-cloud",
    "hermes",
    "intellij",
    "kiro",
    "openclaw",
    "opencode",
    "vscode",
    "windsurf",
)


def _source(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _run(rule_id: str, overrides: dict[str, str] | None = None) -> list[Violation]:
    report = run_selected_rules(ROOT, (rule_id,), source_overrides=overrides)
    assert report.failures == ()
    return [v for v in report.violations if v.rule_id == rule_id]


def _with_new_target(consumer_snippet: str) -> dict[str, str]:
    """Register a post-guard ``zeta`` target (alias ``zt``) and inject *consumer_snippet*."""
    catalog = _source(_CATALOG).replace(
        "    (\n        _capability(\n",
        '    (\n        _capability("zeta", "Zeta native .zeta config", aliases=("zt",)),\n'
        "        _capability(\n",
        1,
    )
    profiles = _source(_PROFILES).replace(
        "KNOWN_TARGETS: dict[str, TargetProfile] = {\n",
        "KNOWN_TARGETS: dict[str, TargetProfile] = {\n"
        '    "zeta": TargetProfile(capability=None, root_dir=".zeta", primitives={}),\n',
        1,
    )
    return {
        _CATALOG: catalog,
        _PROFILES: profiles,
        _CONSUMER: _source(_CONSUMER) + "\n\n" + consumer_snippet,
    }


def test_legacy_allowlist_is_exactly_the_pre_guard_harnesses() -> None:
    document = json.loads(_source(HARNESS_LITERAL_LEGACY_PATH))
    assert document == {"version": 1, "targets": list(_LEGACY)}


def test_repository_is_clean() -> None:
    assert _run(RULE_HARNESS_LITERALS) == []
    assert _run(RULE_NATIVE_SETTINGS) == []


def test_new_target_name_and_root_literals_are_flagged() -> None:
    snippet = (
        'def _zeta_branch(name, path):\n    return name == "zeta" or path in (".zeta", ".zeta/")\n'
    )
    found = _run(RULE_HARNESS_LITERALS, _with_new_target(snippet))
    assert {v.path for v in found} == {_CONSUMER}
    assert len(found) == 3


def test_new_target_alias_literal_is_flagged() -> None:
    snippet = 'def _zeta_alias(name):\n    return name == "zt"\n'
    found = _run(RULE_HARNESS_LITERALS, _with_new_target(snippet))
    assert [v.path for v in found] == [_CONSUMER]


def _with_allowlist(targets: list[str]) -> dict[str, str]:
    return {HARNESS_LITERAL_LEGACY_PATH: json.dumps({"version": 1, "targets": targets})}


def test_stale_allowlist_entry_is_flagged() -> None:
    found = _run(RULE_HARNESS_LITERALS, _with_allowlist([*_LEGACY, "zz-gone"]))
    assert [v.message for v in found] == [
        "stale legacy entry zz-gone: not a catalog target; remove it"
    ]


def test_unsorted_allowlist_is_flagged() -> None:
    found = _run(RULE_HARNESS_LITERALS, _with_allowlist([*_LEGACY[1:], _LEGACY[0]]))
    assert [v.message for v in found] == ["must be sorted, unique"]


def test_matching_is_exact_not_substring() -> None:
    snippet = (
        "def _zeta_unrelated():\n"
        '    return (".zeta/prompts", "zetas", "x.zeta", "Zeta native .zeta config")\n'
    )
    assert _run(RULE_HARNESS_LITERALS, _with_new_target(snippet)) == []


def test_registry_files_may_spell_the_new_target() -> None:
    assert _run(RULE_HARNESS_LITERALS, _with_new_target("")) == []


def test_reader_records_may_spell_the_new_target() -> None:
    readers = "src/apm_cli/lens/readers/records.py"
    overrides = _with_new_target("")
    overrides[readers] = _source(readers) + '\n\n_ZETA = ("zeta", ".zeta", "zt")\n'
    assert _run(RULE_HARNESS_LITERALS, overrides) == []


def test_the_mcp_env_reference_table_may_key_the_new_target() -> None:
    """The MCP env reference row is registry data; the same key elsewhere is flagged."""
    row = '\n_ZETA_ROW = {("zeta", "project"): None}\n'
    overrides = _with_new_target("")
    overrides[_ENV_REFERENCES] = _source(_ENV_REFERENCES) + row
    assert _run(RULE_HARNESS_LITERALS, overrides) == []
    found = _run(RULE_HARNESS_LITERALS, _with_new_target(row))
    assert [v.path for v in found] == [_CONSUMER]


def test_native_settings_keys_and_writer_outside_owners_are_flagged() -> None:
    snippet = (
        "def _rogue_settings(path, document):\n"
        '    document["enabledPlugins"] = {}\n'
        "    write_settings_document(path, document)\n"
    )
    overrides = {_CONSUMER: _source(_CONSUMER) + "\n\n" + snippet}
    found = _run(RULE_NATIVE_SETTINGS, overrides)
    assert {v.path for v in found} == {_CONSUMER}
    assert len(found) == 2
