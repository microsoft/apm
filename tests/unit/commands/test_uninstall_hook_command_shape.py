"""Uninstall reads a fixed path only from a plain hook command (#7372).

A package-root refusal keeps every file a bundle placed while a hook entry no
record attributes may run one. That entry is read only when its command is one
plainly spelled executable and plain words; any other shape is unproven.
"""

from __future__ import annotations

import json

import pytest

from apm_cli.commands.uninstall.local_bundle import (
    _entry_owners,
    _moves_or_hides,
    _placed_runner,
    _unmatched_records,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_HIDDEN = [
    "bash -e -c 'cd ~/hk && ./nb-hooked/scripts/start.sh'",
    "bash -o pipefail -c 'cd ~/hk && ./nb-hooked/scripts/start.sh'",
    "bash --norc -c 'cd ~/hk && ./nb-hooked/scripts/start.sh'",
    "/usr/bin/env bash -e -c 'cd ~/hk && ./nb-hooked/scripts/start.sh'",
    "env -C ~/hk ./nb-hooked/scripts/start.sh",
    "env --chdir=~/hk ./nb-hooked/scripts/start.sh",
    "bash -x -c ./hk/nb-hooked/scripts/start.sh",
    "env bash -e -c ./hk/nb-hooked/scripts/start.sh",
    "$DIR/nb-hooked/scripts/start.sh",
    "${X}/nb-hooked/scripts/start.sh",
    "sh -c ./hk/nb-hooked/scripts/start.sh",
    "source ./hk/nb-hooked/scripts/start.sh",
    ". ./hk/nb-hooked/scripts/start.sh",
    "cd ~/hk",
    "nice ./hk/nb-hooked/scripts/start.sh",
    "start.sh",
    "FOO=1 ./hk/nb-hooked/scripts/start.sh",
    "./a.sh; ./b.sh",
]

_PLAIN = [
    "echo user-own",
    "$HOME/.claude/hooks/nb-hooked/scripts/start.sh",
    "${HOME}/.claude/hooks/nb-hooked/scripts/start.sh",
    "/abs/hooks/nb-hooked/scripts/start.sh --flag value",
    "~/hk/nb-hooked/scripts/start.sh",
    "./hooks/nb-hooked/scripts/start.sh",
    "node ~/tools/check.js",
]


@pytest.mark.parametrize("command", _HIDDEN)
def test_a_command_that_may_run_any_file_is_unproven(command: str) -> None:
    assert _moves_or_hides([command]) is True


@pytest.mark.parametrize("command", _PLAIN)
def test_a_plain_command_is_read(command: str) -> None:
    assert _moves_or_hides([command]) is False


_BY_NAME = [
    "find {scripts} -name start.sh -execdir ./start.sh +",
    "bwrap --chdir {scripts} ./start.sh",
    "systemd-run --working-directory={scripts} ./start.sh",
    "start.sh",
    "run-parts {scripts}",
    "make -C {bundle}",
    "make --directory={bundle}",
    "run-parts hooks",
    "make -C hooks",
    "run-parts {root}",
    "make -C .",
    "timeout 5 env -C {scripts} ./start.sh",
]


@pytest.mark.parametrize("command", _BY_NAME)
def test_a_command_reaching_a_placed_file_by_its_name_runs_it(tmp_path, command: str) -> None:
    """A word naming a placed file's name, or a folder holding it, may run it (#7372)."""
    scripts = tmp_path / "hooks" / "nb-hooked" / "scripts"
    runs = _placed_runner([str(scripts / "start.sh")], tmp_path)
    spelled = command.format(scripts=scripts, bundle=scripts.parent, root=tmp_path)
    assert runs([spelled], tmp_path) is True
    assert runs(["echo user-own"], tmp_path) is False


def test_a_command_naming_no_path_into_the_bundle_is_read_as_not_running_it(tmp_path) -> None:
    """The accepted bound: the user's own wrapper names no path into the bundle (#7372)."""
    scripts = tmp_path / "hooks" / "nb-hooked" / "scripts"
    runs = _placed_runner([str(scripts / "start.sh")], tmp_path)
    assert runs(["~/bin/wrap.sh", f"{tmp_path}/hooks/other/run.sh"], tmp_path) is False


def test_a_differently_cased_spelling_of_a_placed_file_runs_it(tmp_path) -> None:
    """A case-insensitive volume runs START.SH as start.sh (#7372)."""
    scripts = tmp_path / "hooks" / "nb-hooked" / "scripts"
    runs = _placed_runner([str(scripts / "start.sh")], tmp_path)
    assert runs([f"{scripts}/START.SH"], tmp_path, by_name=False) is True


def test_a_malformed_event_is_skipped_not_walked(tmp_path) -> None:
    """An event that is not a list (``"SessionEnd": 1``) is skipped (#7372)."""
    config = tmp_path / "settings.json"
    hooks = {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}
    config.write_text(json.dumps({"hooks": {**hooks, "SessionEnd": 1}}), encoding="utf-8")
    sidecar = tmp_path / "apm-hooks.json"
    record = {**hooks["SessionStart"][0], "_apm_source": "local-bundle::nb-hooked"}
    sidecar.write_text(json.dumps({"SessionStart": [record], "SessionEnd": 1}), encoding="utf-8")
    assert _unmatched_records([config], sidecar, "nb-hooked") == []


def test_a_malformed_recorded_event_names_no_owner_and_does_not_crash() -> None:
    """A sidecar event that is not a list (``"SessionEnd": 1``) proves nothing (#7372)."""
    hooks = {"SessionEnd": [], "SessionStart": [{"hooks": [{"type": "command", "command": "x"}]}]}
    assert _entry_owners(hooks, {"SessionEnd": 1, "SessionStart": 1}) == {}
