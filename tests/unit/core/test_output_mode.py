"""Regression tests for machine-output detection at the root CLI."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.policy.discovery import PolicyFetchResult


@pytest.fixture(autouse=True)
def _update_notice_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """E2E mode silences the update notice these cells assert on; run them outside it."""
    monkeypatch.delenv("APM_E2E_TESTS", raising=False)


@pytest.mark.parametrize(
    "args",
    [
        ["policy", "status", "--output=json"],
        ["policy", "status", "-ojson"],
        ["audit", "--ci", "--no-drift", "--no-policy", "--format=json"],
        ["audit", "--ci", "--no-drift", "--no-policy", "-fjson"],
        ["--verbose", "policy", "status", "--output", "json"],
    ],
)
def test_machine_output_keeps_update_notice_off_stdout(args: list[str]) -> None:
    """Every Click spelling must leave stdout as one parseable JSON document."""
    from apm_cli.cli import cli

    with (
        patch("apm_cli.commands._helpers.is_self_update_enabled", return_value=True),
        patch("apm_cli.commands._helpers.get_version", return_value="1.0.0"),
        patch("apm_cli.commands._helpers.check_for_updates", return_value="2.0.0"),
        # The daily check is due, so the notice runs (update_notice declines otherwise).
        patch("apm_cli.utils.version_checker.should_check_for_updates", return_value=True),
        patch(
            "apm_cli.commands.policy.discover_policy_with_chain",
            return_value=PolicyFetchResult(outcome="absent"),
        ),
        CliRunner().isolated_filesystem(),
    ):
        # audit --ci fails without a manifest (#3688); give it one to audit.
        Path("apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
        result = CliRunner().invoke(cli, args)

    assert result.exception is None, result.output
    json.loads(result.stdout)
    assert "A new version of APM is available" in result.stderr
    assert "A new version of APM is available" not in result.stdout


def test_failing_machine_output_keeps_update_notice_off_stdout() -> None:
    """A failing gate (no apm.yml, #3688) still emits only JSON on stdout."""
    from apm_cli.cli import cli

    with (
        patch("apm_cli.commands._helpers.is_self_update_enabled", return_value=True),
        patch("apm_cli.commands._helpers.get_version", return_value="1.0.0"),
        patch("apm_cli.commands._helpers.check_for_updates", return_value="2.0.0"),
        # The daily check is due, so the notice runs (update_notice declines otherwise).
        patch("apm_cli.utils.version_checker.should_check_for_updates", return_value=True),
        CliRunner().isolated_filesystem(),
    ):
        result = CliRunner().invoke(cli, ["audit", "--ci", "--no-policy", "--format=json"])

    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["passed"] is False
    assert "A new version of APM is available" in result.stderr
    assert "A new version of APM is available" not in result.stdout


def test_human_output_is_not_machine_readable() -> None:
    from apm_cli.core.output_mode import detect_output_mode

    assert not detect_output_mode(("policy", "status", "--output", "table")).machine_readable


@pytest.mark.parametrize(
    ("argv", "machine"),
    [
        (("update", "-gf", "json"), True),
        (("update", "-gfjson"), True),
        (("policy", "status", "-vo", "json"), True),
        (("update", "-gf", "text"), False),
        (("update", "-g", "json"), False),
        (("install", "--frozen", "json"), False),
    ],
)
def test_grouped_short_flags_carry_the_format_value_as_click_parses_them(
    argv: tuple[str, ...], machine: bool
) -> None:
    """#6912: Click reads ``-gf json`` as ``-g -f json``; the root detector must too."""
    from apm_cli.core.output_mode import detect_output_mode

    assert detect_output_mode(argv).machine_readable is machine


@pytest.mark.parametrize(
    ("argv", "machine"),
    [
        (("pack", "-ofjson"), False),
        (("pack", "-o", "fjson"), False),
        (("update", "-gfjson"), True),
        (("update", "-gf", "json"), True),
        (("policy", "status", "-ojson"), True),
        (("pack", "-o", "-gfjson", "--dry-run"), False),
        (("pack", "--output", "-gfjson"), False),
        (("pack", "--output=-gfjson"), False),
        (("update", "-g", "-f", "json"), True),
    ],
)
def test_an_attached_option_value_never_reads_as_grouped_flags(
    argv: tuple[str, ...], machine: bool
) -> None:
    """#6919 review (output_mode.py:48, :38): ``pack -ofjson`` is ``-o fjson`` and
    ``pack -o -gfjson`` gives -o the value ``-gfjson`` (an output folder), so both stay
    human; the value-taking short options come from the real
    Click commands, so ``update -gfjson`` still reserves stdout for JSON."""
    import click

    from apm_cli.cli import cli
    from apm_cli.core.output_mode import detect_output_mode, short_value_options

    with click.Context(cli) as ctx:
        takes_value = short_value_options(ctx, argv)

    assert detect_output_mode(argv, takes_value=takes_value).machine_readable is machine
