"""A user-scope command prints every remedy in its -g form, and only its own (#7365)."""

from __future__ import annotations

import re

import click
import pytest
from click.testing import CliRunner

from apm_cli.core.remediation import (
    COPILOT_APP_WORKFLOW_UNBOUND,
    DEPLOYED_PATH_NOT_REGULAR,
    DRY_RUN_INCOMPLETE,
    FROZEN_LOCKFILE_WITHHELD,
    LOCKFILE_MISSING,
    LOCKFILE_MISSING_LOCK,
    MCP_ADMITTED_UNAPPROVED,
    bind_remedy_scope,
    bound_remedy_root,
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
        ("apm lock export --format spdx", "apm lock export -g --format spdx"),
        (
            "apm install --skill 'skills/two  spaces' owner/repo",
            "apm install -g --skill 'skills/two  spaces' owner/repo",
        ),
        ("apm installer", "apm installer"),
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
    assert LOCKFILE_MISSING.sentence() == "Run 'apm install' to generate apm.lock.yaml."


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


def _rendered_at_user_scope(render) -> str:
    seen: dict[str, str] = {}

    @click.command()
    def run() -> None:
        bind_remedy_scope(user_scope=True)
        seen["text"] = render()

    assert CliRunner().invoke(run, []).exit_code == 0
    return seen["text"]


def test_a_follow_up_step_takes_the_scope_too() -> None:
    """``then`` commands render in the same scope as the main command (T-b)."""
    remedy = MCP_ADMITTED_UNAPPROVED.bind(target="owner/pkg")
    text = _rendered_at_user_scope(remedy.sentence)
    assert text == (
        "Run 'apm approve -g owner/pkg' to approve its MCP servers, then run 'apm install -g'."
    )
    assert _rendered_at_user_scope(lambda: remedy.to_json()["then"]) == "run 'apm install -g'"
    assert remedy.sentence().endswith("then run 'apm install'.")


def test_a_project_only_remedy_keeps_its_project_form_at_user_scope() -> None:
    """A -g install that advises a project install prints the project command (T-d)."""
    clause = _rendered_at_user_scope(COPILOT_APP_WORKFLOW_UNBOUND.clause)
    assert "run 'apm install' to bind the workflows to that project" in clause
    assert _rendered_at_user_scope(lambda: " ".join(COPILOT_APP_WORKFLOW_UNBOUND.argv())) == (
        "apm install"
    )
    assert COPILOT_APP_WORKFLOW_UNBOUND.for_scope(user_scope=True).command == "apm install"


def test_the_frozen_repair_tip_is_rendered_in_the_refusals_scope() -> None:
    """The withheld-lockfile tip is built when the refusal happens, not at import (T-a)."""
    from apm_cli.install.service import _frozen_repair_tip

    assert "'apm install -g --no-frozen'" in _rendered_at_user_scope(_frozen_repair_tip)
    assert "'apm install --no-frozen'" in _frozen_repair_tip()


def test_the_unrecorded_deployment_tip_names_g_in_every_install() -> None:
    """The --frozen refusal tip for an unrecorded deployment names only -g installs at
    user scope (#7678 had regressed its second sentence to the project form)."""
    from apm_cli.install.frozen_withdrawal import refusal_tip

    installs = re.findall(r"'(apm install[^']*)'", _rendered_at_user_scope(lambda: refusal_tip({})))
    assert installs and all(c.split()[2:3] == ["-g"] for c in installs), installs
    assert re.findall(r"'(apm install[^']*)'", refusal_tip({})) == ["apm install --no-frozen"]


def test_the_deps_update_deprecation_and_lock_export_name_their_scope() -> None:
    from apm_cli.core.deprecations import deprecation_message

    assert "'apm update -g'" in _rendered_at_user_scope(lambda: deprecation_message("deps-update"))
    assert _rendered_at_user_scope(LOCKFILE_MISSING_LOCK.sentence).startswith("Run 'apm lock -g'")


def _gone_in_workers() -> list[str]:
    """Render the resolver's commit-gone failure in worker threads, as a parallel
    download does (#7400)."""
    from concurrent.futures import ThreadPoolExecutor

    from apm_cli.cache.commit_reachability import _commit_gone

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="apm-resolve") as pool:
        return list(pool.map(lambda _: str(_commit_gone("v1", "a" * 40, "b" * 12)), range(2)))


def test_a_remedy_rendered_in_a_worker_thread_takes_the_command_scope() -> None:
    """Worker threads start with an empty context: the -g command's failures rendered
    there still name `apm update -g`, and the binding still ends with the command."""

    @click.command()
    @click.option("-g", "global_", is_flag=True)
    def run(global_: bool) -> None:
        bind_remedy_scope(user_scope=global_)
        click.echo("|".join(_gone_in_workers()))

    runner = CliRunner()
    user = runner.invoke(run, ["-g"])
    project = runner.invoke(run, [])

    assert user.output.count("'apm update -g'") == 2, user.output
    assert project.output.count("'apm update'") == 2, project.output
    assert all("'apm update'" in line for line in _gone_in_workers())


@pytest.mark.parametrize(
    ("command", "under_ci"),
    [
        ("apm install", "apm install --no-frozen"),
        ("apm install --root ./site", "apm install --root ./site --no-frozen"),
        ("apm install <package>", "apm install <package>"),
        ("apm install --update", "apm install --update"),
        ("apm install --no-frozen", "apm install --no-frozen"),
        ("apm update", "apm update"),
    ],
)
def test_under_ci_a_printed_install_names_the_form_that_converges(
    monkeypatch: pytest.MonkeyPatch, command: str, under_ci: str
) -> None:
    """#7394: a truthy CI freezes a plain install (req-lk-018), so a printed one gets
    --no-frozen; an install that resolves or names its mode, and other commands, keep
    their form. Without CI nothing changes."""
    assert scoped_command(command) == command
    monkeypatch.setenv("CI", "1")
    assert scoped_command(command) == under_ci
    assert LOCKFILE_MISSING.sentence() == "Run 'apm install --no-frozen' to generate apm.lock.yaml."
    result = CliRunner().invoke(_command([LOCKFILE_MISSING]), ["-g"])
    assert "'apm install -g --no-frozen'" in result.output, result.output


@pytest.mark.parametrize("ci", [False, True], ids=["local", "ci"])
def test_a_remedy_that_repeats_the_command_names_only_the_command(
    monkeypatch: pytest.MonkeyPatch, ci: bool
) -> None:
    """#7554: the user runs the command they ran, so its packages and options are never
    repeated, and CI's --no-frozen, which they may not have given, is not added."""
    if ci:
        monkeypatch.setenv("CI", "1")
    seen: list[str] = []

    @click.command("install")
    @click.option("-g", "global_", is_flag=True)
    def run(global_: bool) -> None:
        bind_remedy_scope(user_scope=global_)
        seen.append(DEPLOYED_PATH_NOT_REGULAR.same_command_sentence())

    for argv in ([], ["-g"]):
        CliRunner().invoke(run, argv, catch_exceptions=False)

    assert seen == [
        "Move it aside, then run the same 'apm install' command again to finish the install.",
        "Move it aside, then run the same 'apm install -g' command again to finish the install.",
    ]


_AGAIN = "command again to finish the install."


@pytest.mark.parametrize(
    ("word", "step", "expected"),
    [
        ("deploy", None, f"Move it aside, then run the same 'apm install --root deploy' {_AGAIN}"),
        (
            "'my dir'",
            None,
            f"Move it aside, then run the same \"apm install --root 'my dir'\" {_AGAIN}",
        ),
        (
            "<deploy-root>",
            "replace <deploy-root> with X",
            "Replace <deploy-root> with X, then move it aside, then run the same "
            f"'apm install --root <deploy-root>' {_AGAIN}",
        ),
    ],
    ids=["plain", "quoted", "placeholder"],
)
def test_a_remedy_that_repeats_the_command_keeps_its_root(
    word: str, step: str | None, expected: str
) -> None:
    """#8001: under --root DIR the same command names --root DIR, as every remedy (#7721)."""
    seen: list[str] = []

    @click.command("install")
    def run() -> None:
        bind_remedy_scope(user_scope=False)
        with bound_remedy_root(word, step):
            seen.append(DEPLOYED_PATH_NOT_REGULAR.same_command_sentence())

    CliRunner().invoke(run, [], catch_exceptions=False)

    assert seen == [expected]


def test_another_command_has_no_same_install_to_run_again() -> None:
    """#7554: 'apm update' refuses the same path, but its user ran no install."""
    seen: list[str] = []

    @click.command("update")
    def run() -> None:
        bind_remedy_scope(user_scope=False)
        seen.append(DEPLOYED_PATH_NOT_REGULAR.same_command_sentence())

    CliRunner().invoke(run, [], catch_exceptions=False)

    assert seen == ["Move it aside, then run 'apm install' to finish the install."]
    assert "the same 'apm install' command" in DEPLOYED_PATH_NOT_REGULAR.same_command_sentence()
