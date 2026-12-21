"""A refusal's next step reruns the install that was invoked, and never echoes a secret.

PROMISE: P-LAW-outcome.printed_remedy_converges -- a step naming ``apm install`` keeps the
package the user named on the command line (a bundle path), so running it verbatim
converges; it carries only what to install and where, never a header, an env value, a
credentialed URL or an MCP stdio command line (source: install/argv.py).
"""

from __future__ import annotations

import shlex

import click
import pytest

from apm_cli.cli import cli
from apm_cli.commands.install import install
from apm_cli.install.argv import invoked_install_command

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]


def _command(*args: str) -> str | None:
    root = click.Context(cli, info_name="apm")
    root.meta["apm_raw_args"] = args
    with root, click.Context(install, parent=root, info_name="install"):
        return invoked_install_command()


def test_a_bundle_path_and_the_scope_are_kept() -> None:
    command = _command("install", "-g", "--target", "claude", "./dist/rh-pack-1.0.0")

    assert shlex.split(command) == [
        "apm",
        "install",
        "-g",
        "--target",
        "claude",
        "./dist/rh-pack-1.0.0",
    ]


@pytest.mark.parametrize("selector", [("-t", "claude"), ("--runtime", "codex")])
def test_every_spelling_that_selects_the_harness_is_kept(selector: tuple[str, str]) -> None:
    command = _command("install", "-g", *selector, "./dist/rh-pack-1.0.0")

    assert shlex.split(command) == ["apm", "install", "-g", *selector, "./dist/rh-pack-1.0.0"]


@pytest.mark.parametrize(
    ("spelling", "expected"),
    [
        (("-tclaude",), ["-t", "claude"]),
        (("-gtclaude",), ["-g", "-t", "claude"]),
        (("-gt", "claude"), ["-g", "-t", "claude"]),
    ],
    ids=["attached", "cluster", "cluster-then-value"],
)
def test_an_attached_short_option_keeps_its_harness_and_scope(
    spelling: tuple[str, ...], expected: list[str]
) -> None:
    """#7186 review: Click reads -tclaude and -gtclaude as -t claude (and -g); the rerun
    keeps them, so following the hint installs into the same harness and scope."""
    command = _command("install", *spelling, "./dist/rh-pack-1.0.0")

    assert shlex.split(command) == ["apm", "install", *expected, "./dist/rh-pack-1.0.0"]


def test_headers_env_values_url_credentials_and_a_stdio_command_are_never_echoed() -> None:
    command = _command(
        "--verbose",
        "install",
        "--header",
        "Authorization: Bearer s3cret",
        "--env=API_KEY=s3cret",
        "--no-policy",
        "--dry-run",
        "https://user:s3cret@example.com/o/r?token=s3cret",
        "--mcp",
        "srv",
        "--",
        "npx",
        "s3cret-arg",
    )

    assert "s3cret" not in command, command
    assert shlex.split(command) == ["apm", "install", "https://example.com/o/r"]


def test_another_command_keeps_its_own_step() -> None:
    root = click.Context(cli, info_name="apm")
    root.meta["apm_raw_args"] = ("uninstall", "pkg")

    with root:
        assert invoked_install_command() is None


_CREDENTIALED = ("install", "-g", "https://user:s3cret@example.com/o/r?token=s3cret")


def _refusal(render) -> str:
    root = click.Context(cli, info_name="apm")
    root.meta["apm_raw_args"] = _CREDENTIALED
    with root, click.Context(install, parent=root, info_name="install"):
        return render()


def test_the_unreadable_settings_step_never_echoes_a_credential(tmp_path) -> None:
    from apm_cli.native_plugins.settings import NativeSettingsError, read_settings

    settings = tmp_path / "settings.json"
    settings.write_bytes(b"")

    def render() -> str:
        with pytest.raises(NativeSettingsError) as refused:
            read_settings(settings)
        return str(refused.value)

    said = _refusal(render)

    assert "s3cret" not in said, said
    assert "then run 'apm install -g https://example.com/o/r' to declare" in said, said


def test_the_not_regular_settings_step_never_echoes_a_credential(tmp_path) -> None:
    from apm_cli.integration.hook_event_validation import special_hook_config_refusal

    settings = tmp_path / ".claude" / "settings.json"
    settings.mkdir(parents=True)

    said = _refusal(lambda: special_hook_config_refusal(settings, tmp_path, user_scope=True))

    assert "s3cret" not in said, said
    assert "then run 'apm install -g https://example.com/o/r' to merge" in said, said
