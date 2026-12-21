"""Uninstall reads a fixed path only from a plain hook command (#7372).

A package-root refusal keeps every file a bundle placed while a hook entry no
record attributes may run one. That entry is read only when its command is one
plainly spelled executable and plain words; any other shape is unproven.
"""

from __future__ import annotations

import pytest

from apm_cli.commands.uninstall.local_bundle import _moves_or_hides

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
