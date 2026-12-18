"""A prompt's ``${input:name}`` reaches each command target in a form it expands (#6935).

PROMISE: an installed command passes the prompt's declared inputs to the
harness that runs it. Claude Code expands named ``$name`` (with an
``arguments:`` list); OpenCode expands only positional ``$1..$n`` and
``$ARGUMENTS`` and has no ``arguments:`` key; a target with neither keeps the
text and APM says so once (source: issue #6935 record, QL ruling).

CELL. OP=install SRC=local PRIM=prompt->command TGT in {opencode, claude,
cursor} x INPUT in {one, two, native-only, collision}.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration._target_compile_kit import Scenario, output, write, write_project

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-outcome.diagnostics_once"),
]

INSTALL = ("install",)


def _prompt_package(root: Path, front: str, body: str) -> Path:
    write(root / "apm.yml", "name: pkg\nversion: 0.0.1\n")
    write(root / ".apm/prompts/p.prompt.md", f"---\ndescription: x\n{front}---\n{body}\n")
    return root


def _install(tmp_path: Path, apm_binary_path: Path, target: str, front: str, body: str):
    scenario = Scenario.create(tmp_path, apm_binary_path)
    _prompt_package(tmp_path / "pkg", front, body)
    project = write_project(tmp_path / "proj", (target,))
    return project, scenario.run(*INSTALL, cwd=project)


def _split(text: str) -> tuple[str, str]:
    _, front, body = text.split("---\n", 2)
    return front, body


@pytest.mark.parametrize(
    ("front", "body", "expected"),
    [
        ("input: [ticket]\n", "Look up ${input:ticket}.", "Look up $1."),
        (
            "input: [ticket, owner]\n",
            "Look up ${input:ticket} for ${input:owner} (${input:ticket}).",
            "Look up $1 for $2 ($1).",
        ),
        ("", "Run $1 with $ARGUMENTS and ${@}.", "Run $1 with $ARGUMENTS and ${@}."),
    ],
    ids=["reporter-one-input", "two-inputs-in-order", "native-placeholders-pass-through"],
)
def test_opencode_commands_get_positional_placeholders(
    tmp_path: Path, apm_binary_path: Path, front: str, body: str, expected: str
) -> None:
    project, result = _install(tmp_path, apm_binary_path, "opencode", front, body)

    text = (project / ".opencode/commands/p.md").read_text(encoding="utf-8")
    meta, content = _split(text)
    assert content.strip() == expected, text
    assert "arguments:" not in meta and "argument-hint" not in meta, text
    assert "${input:" not in content and "$ticket" not in content, text
    assert "[!]" not in output(result), output(result)


def test_opencode_keeps_a_colliding_input_reference_and_says_so_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A body that already uses native positional ``$1`` cannot also map an input to
    ``$1``: the text is kept as written and one [!] names the placeholder."""
    body = "Look up ${input:ticket} and $1."
    project, result = _install(tmp_path, apm_binary_path, "opencode", "input: [ticket]\n", body)

    text = (project / ".opencode/commands/p.md").read_text(encoding="utf-8")
    meta, content = _split(text)
    said = output(result)
    assert content.strip() == body, text
    assert "arguments:" not in meta, text
    assert said.count("[!]") == 1 and "${input:ticket}" in said, said


def test_a_target_without_argument_placeholders_keeps_the_text_and_says_so_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    body = "Look up ${input:ticket}."
    project, result = _install(tmp_path, apm_binary_path, "cursor", "input: [ticket]\n", body)

    text = (project / ".cursor/commands/p.md").read_text(encoding="utf-8")
    meta, content = _split(text)
    said = output(result)
    assert content.strip() == body, text
    assert "arguments:" not in meta, text
    assert said.count("[!]") == 1 and "${input:ticket}" in said and "cursor" in said, said


def test_a_repeat_install_still_names_the_kept_placeholder_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A later install that re-integrates the package finds p's command already holding
    the rendered output and skips that write; the kept placeholder is still named once,
    never dropped silently (the package gained an unrelated prompt)."""
    body = "Look up ${input:ticket}."
    project, _first = _install(tmp_path, apm_binary_path, "cursor", "input: [ticket]\n", body)
    write(tmp_path / "pkg/.apm/prompts/q.prompt.md", "---\ndescription: y\n---\nSay hi.\n")

    again = Scenario.create(tmp_path / "again", apm_binary_path).run(*INSTALL, cwd=project)

    said = output(again)
    assert again.returncode == 0, said
    assert said.count("[!]") == 1 and "${input:ticket}" in said, said
    assert (project / ".cursor/commands/p.md").read_text(encoding="utf-8").strip().endswith(body)
    assert (project / ".cursor/commands/q.md").is_file(), said


def test_claude_commands_keep_named_arguments(tmp_path: Path, apm_binary_path: Path) -> None:
    """Control: Claude Code expands named ``$name`` from its ``arguments:`` list."""
    project, result = _install(
        tmp_path, apm_binary_path, "claude", "input: [ticket]\n", "Look up ${input:ticket}."
    )

    text = (project / ".claude/commands/p.md").read_text(encoding="utf-8")
    assert text == (
        "---\nargument-hint: <ticket>\narguments:\n- ticket\ndescription: x\n---\n\nLook up $ticket."
    ), text
    assert "[!]" not in output(result), output(result)
