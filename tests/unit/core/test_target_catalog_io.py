"""Characterization tests for target capability metadata (filesystem, process and CLI boundary cases)."""

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from apm_cli.core.target_catalog import (
    accepted_target_values,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-OWN-effective-install-target-selection", "P-OWN-accepted-target-vocabulary"
    ),
]

COMMANDS = ("compile", "install", "update")


@pytest.mark.parametrize("command", COMMANDS)
def test_command_help_and_errors_advertise_every_accepted_value(command: str) -> None:
    """Real Click surfaces advertise the same values accepted by parsing."""
    runner = CliRunner()
    help_result = runner.invoke(cli, [command, "--help"], terminal_width=1000)
    error_result = runner.invoke(
        cli,
        [command, "--target", "definitely-bogus"],
        terminal_width=1000,
    )

    assert help_result.exit_code == 0
    assert error_result.exit_code == 2
    valid_line = next(
        line for line in error_result.output.splitlines() if line.startswith("Valid targets:")
    )
    labels = [target.strip() for target in valid_line.partition(":")[2].split(",")]
    error_values = {label.split(" (")[0] for label in labels}
    flag_values = accepted_target_values(command) - {"agents"}
    assert error_values == set(flag_values)
    # RA-037: every alias names its target; a deprecated one says so.
    assert "vscode (deprecated alias of copilot)" in labels
    assert "agy (alias of antigravity)" in labels
    # '--target agents' was removed in v1.0.0 (#6296): never advertised.
    assert not [label for label in labels if label.startswith("agents")]
    assert [label for label in labels if "(" not in label] == sorted(
        value for value in flag_values if value not in {"vscode", "agy"}
    )
    for value in flag_values:
        assert value in help_result.output


def test_deprecated_aliases_are_accepted_but_never_advertised(tmp_path) -> None:
    """vscode still parses with a warning, but generated manifests and errors omit it."""
    from apm_cli.core.errors import UnknownTargetError
    from apm_cli.core.target_catalog import (
        advertised_manifest_target_names,
        manifest_target_names,
    )
    from apm_cli.core.target_detection import _validate_canonical_v2

    assert "vscode" in manifest_target_names()
    assert "vscode" not in advertised_manifest_target_names()
    with pytest.raises(UnknownTargetError) as excinfo:
        _validate_canonical_v2(["bogus"])
    assert "vscode" not in str(excinfo.value)


_VALID_TARGETS_LINE = (
    "Valid targets: agent-skills, agy (alias of antigravity), "
    "all, antigravity, claude, codex, copilot, copilot-app, copilot-cowork, cursor, "
    "devin, gemini, grok-bot, grok-build, grok-cloud, hermes, intellij, kiro, openclaw, "
    "opencode, pi, vscode (deprecated alias of copilot), windsurf"
)


def test_unknown_target_error_marks_aliases_exactly() -> None:
    """RA-037: the listing equals the documented targets, each alias marked."""
    result = CliRunner().invoke(cli, ["install", "--target", "bogus"], terminal_width=1000)

    assert result.exit_code == 2
    assert _VALID_TARGETS_LINE in result.output.splitlines()


@pytest.mark.parametrize("argv", [("pack",), ("lock",), ("init",), ("plugin", "init")])
def test_unknown_target_error_lists_the_vocabulary_on_every_target_flag(argv) -> None:
    """RA-039: commands outside install/compile/update accept the same values,
    so their error lists them all, not only "all, vscode"."""
    result = CliRunner().invoke(cli, [*argv, "--target", "bogus"], terminal_width=1000)

    assert result.exit_code == 2
    lines = result.output.splitlines()
    assert "Error: Unknown target 'bogus'" in lines
    assert _VALID_TARGETS_LINE in lines


@pytest.mark.parametrize("command", ["pack", "install", "compile"])
def test_unknown_target_error_names_only_the_bad_token(command: str) -> None:
    """RA-040: in a multi-target value the error names the one unknown token."""
    result = CliRunner().invoke(cli, [command, "--target", "vscode,bogus"], terminal_width=1000)

    assert result.exit_code == 2
    lines = result.output.splitlines()
    assert "Error: Unknown target 'bogus'" in lines
    assert "vscode,bogus" not in result.output
    assert _VALID_TARGETS_LINE in lines
