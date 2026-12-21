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
