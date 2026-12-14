"""``apm preview`` hands off a run command that keeps its params (#3994)."""

from __future__ import annotations

import shlex

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = pytest.mark.component


def test_preview_run_hint_repeats_params(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "apm.yml").write_text(
        'name: pv\nversion: 1.0.0\nscripts:\n  start: "echo hi"\n', encoding="utf-8"
    )
    result = CliRunner().invoke(cli, ["preview", "start", "--param", "name=Alice Smith"])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    # The parameter is named with a placeholder, its value never printed (#5990 R2),
    # and the hint is a command the user can run, not a masked one.
    assert (
        "Execute with: apm run start --param 'name=<value>' (replace each <value> with yours)"
        in flat
    ), flat
    assert "Alice Smith" not in result.output
    hint = flat.split("Execute with: ", 1)[1]
    assert "REDACTED" not in hint, hint  # the panels stay masked; the hint is runnable


def test_the_printed_run_hint_runs_once_its_placeholder_is_replaced(tmp_path, monkeypatch):
    """Step 9: execute the hint as printed, <value> replaced, and reach its outcome."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "apm.yml").write_text(
        'name: pv\nversion: 1.0.0\nscripts:\n  start: "echo hi"\n', encoding="utf-8"
    )
    preview = CliRunner().invoke(cli, ["preview", "start", "--param", "name=Alice"])
    hint = " ".join(preview.output.split()).split("Execute with: ", 1)[1]
    command = shlex.split(hint.split(" (replace each", 1)[0].replace("<value>", "Bob"))

    run = CliRunner().invoke(cli, command[1:])

    assert command[:3] == ["apm", "run", "start"], command
    assert run.exit_code == 0, run.output
    assert "success" in run.output, run.output


def test_a_preview_without_params_hints_the_bare_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "apm.yml").write_text(
        'name: pv\nversion: 1.0.0\nscripts:\n  start: "echo hi"\n', encoding="utf-8"
    )
    result = CliRunner().invoke(cli, ["preview", "start"])
    flat = " ".join(result.output.split())
    assert flat.endswith("Execute with: apm run start"), flat


def test_run_reports_success_once(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "apm.yml").write_text(
        'name: pv\nversion: 1.0.0\nscripts:\n  start: "echo hi"\n', encoding="utf-8"
    )
    result = CliRunner().invoke(cli, ["run", "start"])
    assert result.exit_code == 0, result.output
    assert result.output.count("success") == 1, result.output
