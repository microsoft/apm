"""A user-scope command prints every remedy in its -g form, and only its own (#7365)."""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from apm_cli.core.remediation import (
    DRY_RUN_INCOMPLETE,
    FROZEN_LOCKFILE_WITHHELD,
    LOCKFILE_MISSING,
    bind_remedy_scope,
    either,
    scoped_command,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]


@pytest.mark.parametrize(
    ("command", "user_scope_form"),
    [
        ("apm install", "apm install -g"),
        ("apm install --no-frozen", "apm install -g --no-frozen"),
        ("apm uninstall {package}", "apm uninstall -g {package}"),
        ("apm update", "apm update -g"),
        ("apm lock", "apm lock -g"),
        ("apm approve --pending", "apm approve -g --pending"),
        ("apm deps update", "apm deps update -g"),
        ("apm install -g", "apm install -g"),
        ("apm install --global --no-frozen", "apm install --global --no-frozen"),
        ("apm install --root <dir>", "apm install --root <dir>"),
        ("apm audit --ci", "apm audit --ci"),
        ("apm cache clean", "apm cache clean"),
        ("apm deps why <package>", "apm deps why <package>"),
        ("apm export-patch", "apm export-patch"),
    ],
)
def test_the_user_scope_form_adds_g_only_where_the_command_takes_it(
    command: str, user_scope_form: str
) -> None:
    remedy = LOCKFILE_MISSING.with_command(command)
    assert remedy.for_scope(user_scope=True).command == user_scope_form
    assert remedy.for_scope(user_scope=False).command == command


def _command(remedies):
    @click.command()
    @click.option("-g", "global_", is_flag=True)
    @click.option("--fail", is_flag=True)
    def run(global_: bool, fail: bool) -> None:
        bind_remedy_scope(user_scope=global_)
        for remedy in remedies:
            click.echo(remedy.sentence())
        if fail:
            raise click.ClickException("refused")

    return run


def test_a_user_scope_command_prints_its_remedies_with_g() -> None:
    result = CliRunner().invoke(_command([DRY_RUN_INCOMPLETE, FROZEN_LOCKFILE_WITHHELD]), ["-g"])

    assert "Run 'apm install -g' to resolve the full dependency plan." in result.output
    assert "'apm install -g --no-frozen'" in result.output


@pytest.mark.parametrize("fail", [False, True], ids=["after-success", "after-a-refusal"])
def test_the_user_scope_binding_ends_with_its_command(fail: bool) -> None:
    """A -g command, refused or not, never leaves the next command printing -g."""
    runner = CliRunner()
    command = _command([LOCKFILE_MISSING])
    first = runner.invoke(command, ["-g", *(["--fail"] if fail else [])])
    second = runner.invoke(command, [])

    assert "'apm install -g'" in first.output
    assert second.output.strip() == "Run 'apm install' to generate apm.lock.yaml."
    assert "Run 'apm install' to generate apm.lock.yaml." == LOCKFILE_MISSING.sentence()


def test_the_rendered_command_and_its_json_agree_at_user_scope() -> None:
    """``argv`` and ``to_json`` print the same scoped command the sentence names."""
    seen: dict[str, object] = {}

    @click.command()
    def run() -> None:
        bind_remedy_scope(user_scope=True)
        seen["argv"] = LOCKFILE_MISSING.argv()
        seen["json"] = LOCKFILE_MISSING.to_json()["command"]
        seen["either"] = either(DRY_RUN_INCOMPLETE, LOCKFILE_MISSING)

    assert CliRunner().invoke(run, []).exit_code == 0
    assert seen["argv"] == ("apm", "install", "-g")
    assert seen["json"] == "apm install -g"
    assert "'apm install' " not in str(seen["either"])


def test_a_command_named_in_prose_takes_the_same_scope() -> None:
    """``scoped_command`` follows the bound scope unless the caller names one."""
    seen: dict[str, str] = {}

    @click.command()
    def run() -> None:
        bind_remedy_scope(user_scope=True)
        seen["bound"] = scoped_command("apm approve --pending")
        seen["explicit"] = scoped_command("apm install", user_scope=False)

    assert CliRunner().invoke(run, []).exit_code == 0
    assert seen == {"bound": "apm approve -g --pending", "explicit": "apm install"}
    assert scoped_command("apm update") == "apm update"
    assert scoped_command("apm update", user_scope=True) == "apm update -g"
