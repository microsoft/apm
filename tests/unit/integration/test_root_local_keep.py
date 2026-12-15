"""The dependency wipe keeps the project's own root-local hook entries by content (#5655, R138).

PROMISE: P-LAW-ownership.preserve_unowned -- a marker alone never keeps an
entry; every command must be the root's own (an inline command its hook
files ship, or a script whose resolved path its lock rows claim, never a file
name), and an unreadable root falls back to the wipe, named once.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.hook_shared_scope import root_local_keep

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_OWN = ".claude/hooks/p/scripts/own.sh"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "p"
    hooks = root / ".apm" / "hooks"
    (hooks / "scripts").mkdir(parents=True)
    (root / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    (hooks / "scripts" / "own.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    commands = [
        {"type": "command", "command": "bash ./scripts/own.sh"},
        {"type": "command", "command": "echo mine"},
    ]
    document = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": commands}]}}
    (hooks / "own.json").write_text(json.dumps(document), encoding="utf-8")
    deployed = root / _OWN
    deployed.parent.mkdir(parents=True)
    deployed.write_text("#!/bin/bash\n", encoding="utf-8")
    lock = LockFile(lockfile_version="1", generated_at="2026-01-01T00:00:00+00:00")
    lock.local_deployed_files = [_OWN]
    (root / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")
    return root


def _entry(*commands: str) -> dict:
    hooks = [{"type": "command", "command": command} for command in commands]
    return {"matcher": "Bash", "hooks": hooks, "_apm_source": "_local/p"}


def test_root_scripts_and_inline_commands_keep_their_entry(project: Path) -> None:
    keep = root_local_keep(project)
    assert keep(_entry(f'bash "${{CLAUDE_PROJECT_DIR}}/{_OWN}"'))
    assert keep(_entry("echo mine"))


def test_a_same_named_script_elsewhere_is_never_the_roots(project: Path) -> None:
    """A dependency's lib/own.sh under the same marker shares only the file name."""
    keep = root_local_keep(project)
    assert not keep(_entry('bash "${CLAUDE_PROJECT_DIR}/.claude/hooks/p/lib/own.sh"'))


def test_a_mixed_entry_is_not_kept(project: Path) -> None:
    keep = root_local_keep(project)
    assert not keep(_entry(f'bash "${{CLAUDE_PROJECT_DIR}}/{_OWN}"', "echo injected"))
    assert not keep(_entry("echo mine", "bash ${CLAUDE_PLUGIN_ROOT}/x.sh"))


def test_another_marker_is_never_kept(project: Path) -> None:
    entry = _entry("echo mine")
    entry["_apm_source"] = "acme/pkg"
    assert not root_local_keep(project)(entry)


def test_an_unreadable_root_wipes_and_is_named_once(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / ".apm" / "hooks" / "own.json").write_text("{not json", encoding="utf-8")

    first, second = root_local_keep(project), root_local_keep(project)
    other = _entry("echo mine")
    other["_apm_source"] = "acme/pkg"

    assert not first(other)
    assert capsys.readouterr().out == "", "named although no root entry was dropped"
    assert not first(_entry("echo mine")) and not second(_entry("echo mine"))
    captured = capsys.readouterr()
    output = " ".join((captured.out + captured.err).split())
    assert output.count("Could not read the project hook source") == 1, output
    assert "own.json" in output and "Fix it, then run 'apm install'" in output, output


def test_a_compound_command_is_never_the_roots(project: Path) -> None:
    """#5656 thread: a root script followed by other shell text is not the root's."""
    keep = root_local_keep(project)
    assert not keep(_entry(f'bash "${{CLAUDE_PROJECT_DIR}}/{_OWN}"; echo dependency-only'))


def test_executed_scripts_of_any_renderer_form_are_recognised(project: Path) -> None:
    """#5656 thread: the PowerShell renderer form and other script languages resolve;
    an inline command that only mentions a script name compares as inline text."""
    hooks = project / ".apm" / "hooks"
    (hooks / "scripts" / "own.ps1").write_text("exit 0\n", encoding="utf-8")
    (hooks / "scripts" / "own.rb").write_text("exit 0\n", encoding="utf-8")
    document = json.loads((hooks / "own.json").read_text(encoding="utf-8"))
    document["hooks"]["PreToolUse"][0]["hooks"].append(
        {"type": "command", "command": "echo done.py"}
    )
    (hooks / "own.json").write_text(json.dumps(document), encoding="utf-8")
    rows = [_OWN, ".claude/hooks/p/scripts/own.ps1", ".claude/hooks/p/scripts/own.rb"]
    for row in rows[1:]:
        (project / row).write_text("exit 0\n", encoding="utf-8")
    lock = LockFile(lockfile_version="1", generated_at="2026-01-01T00:00:00+00:00")
    lock.local_deployed_files = rows
    (project / "apm.lock.yaml").write_text(lock.to_yaml(), encoding="utf-8")

    keep = root_local_keep(project)

    assert keep(_entry('pwsh -File "$env:CLAUDE_PROJECT_DIR/.claude/hooks/p/scripts/own.ps1"'))
    assert keep(_entry('ruby "${CLAUDE_PROJECT_DIR}/.claude/hooks/p/scripts/own.rb"'))
    assert keep(_entry("echo done.py"))


def test_a_prompt_only_root_hook_is_kept_and_another_prompt_is_not(project: Path) -> None:
    """#5656 thread: a command-less root entry stays when every handler is one the root
    ships verbatim, under the root's own marker; any other prompt is wiped."""
    hooks = project / ".apm" / "hooks"
    prompt = {"type": "prompt", "prompt": "Check the plan."}
    document = {"hooks": {"Stop": [{"hooks": [prompt]}]}}
    (hooks / "prompt.json").write_text(json.dumps(document), encoding="utf-8")
    keep = root_local_keep(project)

    assert keep({"hooks": [prompt], "_apm_source": "_local/p"})
    assert not keep({"hooks": [{"type": "prompt", "prompt": "other"}], "_apm_source": "_local/p"})
