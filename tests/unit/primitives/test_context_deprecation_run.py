"""#6035: the context-file deprecation warning is one per command run, and only install and compile record it."""

from __future__ import annotations

import re
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from apm_cli.primitives import context_deprecation

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I9")]

_WARNING = "(*.context.md, *.memory.md)"


def _cli(tmp_path: Path) -> click.Group:
    """A command group whose commands note a context file the way discovery does."""
    context_file = tmp_path / "alpha.context.md"

    @click.group()
    def cli() -> None:
        pass

    @cli.command("install")
    @click.option("--fail", is_flag=True)
    def install(fail: bool) -> None:
        context_deprecation.note_context_files([context_file, context_file])
        if fail:
            raise SystemExit(1)

    @cli.command("compile")
    def compile_() -> None:
        pass

    @cli.command("audit")
    def audit() -> None:
        context_deprecation.note_context_files([context_file])

    return cli


def test_one_run_warns_once_and_the_next_run_starts_empty(tmp_path: Path) -> None:
    cli = _cli(tmp_path)
    runner = CliRunner()

    noted = runner.invoke(cli, ["install"])
    assert noted.exit_code == 0, noted.output
    assert noted.output.count(_WARNING) == 1, noted.output
    assert "1 context file (*.context.md, *.memory.md) is deprecated" in noted.output, noted.output
    assert context_deprecation._NOTED == {}

    quiet = runner.invoke(cli, ["compile"])
    assert quiet.exit_code == 0, quiet.output
    assert _WARNING not in quiet.output, quiet.output
    assert context_deprecation._NOTED == {}


def test_a_failing_run_still_warns_once(tmp_path: Path) -> None:
    result = CliRunner().invoke(_cli(tmp_path), ["install", "--fail"])

    assert result.exit_code == 1, result.output
    assert result.output.count(_WARNING) == 1, result.output
    assert context_deprecation._NOTED == {}


def test_another_command_records_nothing(tmp_path: Path) -> None:
    """audit replays an install in scratch space; it neither warns nor leaves a note behind."""
    result = CliRunner().invoke(_cli(tmp_path), ["audit"])

    assert result.exit_code == 0, result.output
    assert _WARNING not in result.output, result.output
    assert context_deprecation._NOTED == {}


def test_the_warning_links_to_the_migration_heading_in_the_docs() -> None:
    """The docs URL in the warning names a page and a heading that exist (#6035 record v3)."""
    from apm_cli.core.deprecations import DEPRECATIONS

    template = DEPRECATIONS["primitive-context"].template
    link = re.search(r"https://microsoft\.github\.io/apm/(\S+?)/#([a-z0-9-]+)\.", template)
    assert link is not None, template
    page = Path(__file__).resolve().parents[3] / "docs/src/content/docs" / f"{link.group(1)}.md"
    slugs = {
        re.sub(r"[^a-z0-9 -]", "", line[3:].strip().lower()).replace(" ", "-")
        for line in page.read_text(encoding="utf-8").splitlines()
        if line.startswith("## ")
    }
    assert link.group(2) in slugs, sorted(slugs)


def test_a_run_schedules_the_warning_once_however_many_notes_it_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every note after the first reuses the one scheduled warning (I9)."""
    first, second = tmp_path / "a.context.md", tmp_path / "b.memory.md"
    scheduled: list[object] = []
    register = click.Context.call_on_close

    def counting(self: click.Context, callback):  # type: ignore[no-untyped-def]
        scheduled.append(callback)
        return register(self, callback)

    monkeypatch.setattr(click.Context, "call_on_close", counting)

    @click.command("install")
    def install() -> None:
        context_deprecation.note_context_files((first,))
        context_deprecation.note_context_files((second,))

    result = CliRunner().invoke(install, [])

    assert result.exit_code == 0, result.output
    assert scheduled.count(context_deprecation.warn_context_files) == 1, scheduled
    assert result.output.count(_WARNING) == 1, result.output
    assert "2 context files" in result.output, result.output
