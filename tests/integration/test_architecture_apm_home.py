"""Architecture regression for the canonical APM-owned metadata root."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.architecture_linter.runner import run_selected_rules

pytestmark = pytest.mark.component

_ROOT = Path(__file__).resolve().parents[2]
_RULE_ID = "registry_delegation.apm_home_resolution"
_SCOPE_PATH = "src/apm_cli/core/scope.py"
_LIFECYCLE_PATH = "src/apm_cli/core/lifecycle_scripts.py"


def test_apm_home_owner_boundary_is_clean() -> None:
    result = run_selected_rules(_ROOT, {_RULE_ID})

    assert result.failures == ()
    assert result.violations == ()


def test_apm_home_guard_rejects_parallel_environment_lookup() -> None:
    source = (_ROOT / _LIFECYCLE_PATH).read_text(encoding="utf-8")
    mutated = source.replace(
        "return get_manifest_path(InstallScope.USER)",
        'return Path(os.environ.get("APM_HOME", "~/.apm")) / "apm.yml"',
        1,
    )
    assert mutated != source

    result = run_selected_rules(
        _ROOT,
        {_RULE_ID},
        source_overrides={_LIFECYCLE_PATH: mutated},
    )

    assert any("APM_HOME must be read only" in item.message for item in result.violations)


def test_apm_home_guard_requires_the_canonical_owner() -> None:
    source = (_ROOT / _SCOPE_PATH).read_text(encoding="utf-8")
    mutated = source.replace("def get_apm_home()", "def get_user_metadata_root()", 1)
    assert mutated != source

    result = run_selected_rules(
        _ROOT,
        {_RULE_ID},
        source_overrides={_SCOPE_PATH: mutated},
    )

    assert any("get_apm_home must be defined only" in item.message for item in result.violations)


def test_apm_home_guard_rejects_module_level_call() -> None:
    source = (_ROOT / "src/apm_cli/config.py").read_text(encoding="utf-8")
    mutated = "from apm_cli.core.scope import get_apm_home\n_SEEDED = get_apm_home()\n" + source

    result = run_selected_rules(
        _ROOT,
        {_RULE_ID},
        source_overrides={"src/apm_cli/config.py": mutated},
    )

    assert any(
        "get_apm_home must not be called at module level" in item.message
        for item in result.violations
    )


def test_apm_home_guard_rejects_eager_default_and_class_body_calls() -> None:
    source = (_ROOT / "src/apm_cli/config.py").read_text(encoding="utf-8")
    mutated = (
        source
        + "\ndef _reader(home=get_apm_home()):\n    return home\n\n"
        + "class _Settings:\n    CONFIG_DIR = get_apm_home()\n"
    )

    result = run_selected_rules(
        _ROOT,
        {_RULE_ID},
        source_overrides={"src/apm_cli/config.py": mutated},
    )

    eager_violations = [
        item
        for item in result.violations
        if "get_apm_home must not be called at module level" in item.message
    ]
    assert len(eager_violations) == 2


def test_apm_home_guard_allows_deferred_calls_in_conditional_blocks() -> None:
    source = (_ROOT / "src/apm_cli/config.py").read_text(encoding="utf-8")
    mutated = (
        source
        + "\nif True:\n    def _deferred_helper():\n        return get_apm_home()\n\n"
        + "try:\n    _deferred_lambda = lambda: get_apm_home()\nexcept Exception:\n    pass\n"
    )

    result = run_selected_rules(
        _ROOT,
        {_RULE_ID},
        source_overrides={"src/apm_cli/config.py": mutated},
    )

    assert not [
        item
        for item in result.violations
        if "get_apm_home must not be called at module level" in item.message
    ]


def test_apm_home_guard_requires_canonical_resolver_in_config() -> None:
    source = (_ROOT / "src/apm_cli/config.py").read_text(encoding="utf-8")
    mutated = source.replace(
        "return os.fspath(get_apm_home())",
        'return os.path.expanduser("~/.apm")',
    )

    result = run_selected_rules(
        _ROOT,
        {_RULE_ID},
        source_overrides={"src/apm_cli/config.py": mutated},
    )

    assert any(
        "APM-owned user metadata path must route through get_apm_home" in item.message
        for item in result.violations
    )
