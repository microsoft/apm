"""[mutant] #6100 do not merge: each S-1 mutant must turn its named cell RED.

Each case re-executes one owner module's source with ONE mutation, in memory
(no file is changed), and re-runs the S-1 cells against it; the case passes
only when the expected cell fails. Select one with -k <mutant id>.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import pathlib
import sys
import tempfile
import types

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-value-rendering")]

CR = "apm_cli.utils.credential_rendering"
TR = "apm_cli.security.trust"
SF = "apm_cli.output.script_formatters"
RN = "apm_cli.commands.run"
CELLS = "tests/unit/utils/test_hook_command_shape.py"

# id: (module, original text, mutated text, cell that must fail)
MUTANTS = {
    "M1-bare-words-shown": (
        CR,
        "    return word if program and _command_program(word) else COMMAND_PLACEHOLDER",
        "    return word if _command_program(word) else COMMAND_PLACEHOLDER",
        "test_no_value_of_a_leak_form_is_printed",
    ),
    "M2-url-keeps-path": (
        CR,
        '    rest = "" if url.group(3) in ("", "/") else f"/{COMMAND_PLACEHOLDER}"',
        "    rest = url.group(3)",
        "test_no_value_of_a_leak_form_is_printed",
    ),
    "M3-no-lex-fallback": (
        CR,
        "        words = [first, _COMMAND_SUBSTITUTION] if _command_program(first) else []",
        "        words = text.split()",
        "test_no_value_of_a_leak_form_is_printed",
    ),
    "M4-any-short-flag": (
        CR,
        '    return f"{word[:2]}{COMMAND_PLACEHOLDER}"\n',
        "    return word\n",
        "test_a_glued_value_a_redirect_target_and_a_header_value_are_masked",
    ),
    "M5-mcp-raw-join": (
        TR,
        "        target = shape_argv([str(dependency.command), *(str(a) for a in args)])",
        '        target = " ".join([str(dependency.command), *(str(a) for a in args)])',
        "test_an_mcp_server_line_shows_no_value",
    ),
    "V-noarg-dropped": (
        CR,
        "    if len(word) <= _COMMAND_CLUSTER_MAX and set(word[1:]) <= _COMMAND_NOARG_LETTERS:",
        "    if len(word) <= _COMMAND_CLUSTER_MAX:",
        "test_a_glued_value_a_redirect_target_and_a_header_value_are_masked",
    ),
    "V-redirect-resets": (
        CR,
        "        if word in _COMMAND_SEGMENT_STARTS:",
        "        if _command_operator(word):",
        "test_a_glued_value_a_redirect_target_and_a_header_value_are_masked",
    ),
    "PS-prefix-match": (
        CR,
        "or word.lower() in _COMMAND_POWERSHELL_NAMES",
        "or any(word.lower().startswith(n) for n in _COMMAND_POWERSHELL_NAMES)",
        "test_powershell_parameter_names_show_and_their_values_do_not",
    ),
    "L14-env-value-shown": (
        TR,
        '        parts.append(f"{key}={text.strip()}" if is_variable_reference(text) else str(key))',
        '        parts.append(f"{key}={text.strip()}")',
        "test_l14_an_env_value_shows_only_as_a_pure_reference",
    ),
    "R3-env-value": (
        SF,
        "            env_line = f\"|- {env_var.split('=', 1)[0]}: configured\"  # the name only (#5990)",
        '            env_line = f"|- {env_var}: configured"',
        "test_r3_the_runtime_lines_mask_command_args_and_env_values",
    ),
    "Q-substitutions-unmasked": (
        CR,
        '        if text.startswith(("$(", "$\'"), index) or text[index] == "`":',
        "        if False:",
        "test_a_substituted_value_is_masked_to_its_real_end",
    ),
    "Q-first-closer": (
        CR,
        '            depth += (char == "(") - (char == ")")',
        '            depth = 0 if char == ")" else 1',
        "test_a_substituted_value_is_masked_to_its_real_end",
    ),
    "CAP-removed": (
        CR,
        "    text = _mask_substitutions(text[:COMMAND_DISPLAY_CAP])",
        "    text = _mask_substitutions(text)",
        "test_a_long_command_is_read_once_up_to_the_cap",
    ),
    "CUT-word-shown": (
        CR,
        "        words[-1] = _COMMAND_SUBSTITUTION  # the cut word never shows",
        "        pass",
        "test_the_word_the_cap_cuts_never_shows",
    ),
    "N-plain-header-masked": (
        CR,
        "    if plain_header and not program and not after_flag:",
        "    if False:",
        "test_no_value_of_a_leak_form_is_printed",
    ),
    "N-after-flag-ignored": (
        CR,
        "    if plain_header and not program and not after_flag:",
        "    if plain_header and not program:",
        "test_no_value_of_a_leak_form_is_printed",
    ),
}
R2 = (
    RN,
    '            shown_params = [f"{name}={REDACTED}" for name in params]',
    "            shown_params = list(param)",
)


def _mutated(monkeypatch: pytest.MonkeyPatch, module: str, old: str, new: str) -> types.ModuleType:
    original = importlib.import_module(module)
    source = pathlib.Path(inspect.getsourcefile(original)).read_text(encoding="utf-8")
    assert source.count(old) == 1, f"mutation anchor not found once in {module}"
    mutant = types.ModuleType(module)
    mutant.__file__ = original.__file__
    mutant.__package__ = original.__package__
    monkeypatch.setitem(sys.modules, module, mutant)
    parent, _, leaf = module.rpartition(".")
    monkeypatch.setattr(sys.modules[parent], leaf, mutant)
    exec(compile(source.replace(old, new), original.__file__, "exec"), mutant.__dict__)  # noqa: S102
    return mutant


def _failing_cells() -> set[str]:
    spec = importlib.util.spec_from_file_location("s1_cells_under_mutation", CELLS)
    cells = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cells)
    failed: set[str] = set()
    for name, function in inspect.getmembers(cells, inspect.isfunction):
        if not name.startswith("test_"):
            continue
        cases: list[dict] = [{}]
        for mark in [m for m in getattr(function, "pytestmark", []) if m.name == "parametrize"]:
            names = mark.args[0]
            names = [n.strip() for n in names.split(",")] if isinstance(names, str) else list(names)
            cases = [
                {**case, **dict(zip(names, value if len(names) > 1 else (value,), strict=True))}
                for case in cases
                for value in mark.args[1]
            ]
        for case in cases:
            arguments = dict(case)
            if "tmp_path" in inspect.signature(function).parameters:
                arguments["tmp_path"] = pathlib.Path(tempfile.mkdtemp())
            try:
                function(**arguments)
            except Exception:
                failed.add(name)
    return failed


def test_the_cells_pass_without_a_mutation() -> None:
    assert _failing_cells() == set()


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_each_mutant_turns_its_cell_red(monkeypatch: pytest.MonkeyPatch, mutant: str) -> None:
    module, old, new, cell = MUTANTS[mutant]
    _mutated(monkeypatch, module, old, new)

    assert cell in _failing_cells(), f"{mutant} survived: {cell} still passes"


def test_r2_a_parameter_value_in_the_rerun_hint_is_red(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    from click.testing import CliRunner

    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    project = tmp_path / "proj"
    project.mkdir()
    (project / "apm.yml").write_text(
        'name: p\nversion: 1.0.0\nscripts:\n  deploy: "echo hi"\n', encoding="utf-8"
    )
    monkeypatch.chdir(project)
    run = _mutated(monkeypatch, *R2)

    result = CliRunner().invoke(run.preview, ["deploy", "--param", "token=Pv9MutantR2"])

    assert "Pv9MutantR2" in result.output, "R2 survived: the hint hides the value"
