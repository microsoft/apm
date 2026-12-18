"""``apm compile --watch --target X``: an apm.yml edit recompiles X only (#1351).

Re-keyed from the unit cell that asserted a resolver mock call: since a63c3f4e the
watch judges ``--target`` under each rebuild's lifecycle lock against the cwd's
apm.yml, and compile forks on ``is_ci()`` (a developer clone has personal
harnesses; CI does not). Each cell is a ``[dev|ci]`` pair in a tmp git project, and
asserts the compiled files, never a mock call.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from apm_cli.commands.compile.watcher import APMFileHandler

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-LAW-routing.authorized_targets_only", "P-LAW-team.personal_config_stays_personal"
    ),
]

_INSTRUCTION = '---\napplyTo: "**"\n---\nAlways write tests first.\n'


def _watched_project(root: Path, monkeypatch: pytest.MonkeyPatch, mode: str, targets: str) -> None:
    """A git project with one instruction under *targets*, as cwd; *mode* is the
    environment compile forks on: ``dev`` (a developer clone, CI cleared) or ``ci``."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    if mode == "ci":
        monkeypatch.setenv("CI", "true")
    for home in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(home, str(root / "home"))
    project = root / "project"
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "tests.instructions.md").write_text(
        _INSTRUCTION, encoding="utf-8"
    )
    (project / "apm.yml").write_text(
        f"name: watched\nversion: 1.0.0\ntargets: [{targets}]\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    monkeypatch.chdir(project)


def _edit_and_recompile(cli_target: str) -> str:
    """Edit apm.yml mid-watch and deliver its event to a ``--target`` watch session;
    returns what the session printed."""
    import io
    from contextlib import redirect_stderr, redirect_stdout

    from apm_cli.core.command_logger import CommandLogger

    handler = APMFileHandler(
        output="AGENTS.md",
        chatmode=None,
        no_links=False,
        dry_run=False,
        logger=CommandLogger("compile"),
        effective_target=cli_target,
        cli_target=cli_target,
    )
    manifest = Path("apm.yml")
    manifest.write_text(manifest.read_text(encoding="utf-8") + "description: edited\n")
    printed = io.StringIO()
    with redirect_stdout(printed), redirect_stderr(printed):
        handler._recompile("apm.yml")
    return printed.getvalue()


@pytest.mark.parametrize("mode", ["dev", "ci"])
def test_an_apm_yml_edit_recompiles_only_the_cli_target(tmp_path, monkeypatch, mode):
    """``apm compile --watch --target claude`` with ``targets: [claude, gemini]``: an
    apm.yml edit recompiles claude only (the flag outranks apm.yml), in a developer
    clone and in CI alike. Mutant: a rebuild that drops the CLI target writes GEMINI.md."""
    _watched_project(tmp_path, monkeypatch, mode, "claude, gemini")

    printed = _edit_and_recompile("claude")

    project = tmp_path / "project"
    assert "@AGENTS.md" in (project / "CLAUDE.md").read_text(encoding="utf-8"), printed
    assert "Always write tests first." in (project / "AGENTS.md").read_text(encoding="utf-8")
    assert not (project / "GEMINI.md").exists(), printed


@pytest.mark.parametrize("mode", ["dev", "ci"])
def test_a_cli_target_outside_targets_is_rebuilt_only_in_ci(tmp_path, monkeypatch, mode):
    """``--target claude`` against ``targets: [copilot]``: in a developer clone claude
    is personal, so the rebuild is skipped, named, and writes no team file (a63c3f4e);
    in CI every ``--target`` is a team target, so the rebuild writes CLAUDE.md."""
    _watched_project(tmp_path, monkeypatch, mode, "copilot")

    printed = _edit_and_recompile("claude")

    claude = tmp_path / "project" / "CLAUDE.md"
    if mode == "dev":
        assert not claude.exists(), printed
        assert "this rebuild is skipped and the team files stay as they are" in printed
    else:
        assert "@AGENTS.md" in claude.read_text(encoding="utf-8"), printed
