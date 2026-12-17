"""Every policy bypass meets one owner under a required admin policy file (#3703 slice 2,
#6724 review thread 1, QL ruling 4).

PROMISE: under an admin policy file that sets ``required: true`` neither
``--no-policy`` nor ``APM_POLICY_DISABLE=1`` skips policy on any command. The
switch has one reader (policy/discovery.py::policy_disabled_by_env, an arch
rule); the refusal has one owner, refuse_disabled_under_required_admin, and no
other module asks the admin layer for it. The flag cells are generated from the
CLI's command tree, so a new command with ``--no-policy`` that skips the owner
fails here.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from apm_cli.policy import admin_source

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-trust-policy-outcome", "P-OWN-policy-outcome-routing"),
]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
_OWNER = ("policy/admin_source.py", "refuse_disabled_under_required_admin")


def _required_seam(monkeypatch, tmp_path) -> str:
    """A real admin layer through the test seam: a file holding ``required: true``.

    Returns the label the refusal names. The owner is never patched.
    """
    folder = tmp_path / "admin"
    folder.mkdir()
    seam = folder / "policy.yml"
    seam.write_text("required: true\n", encoding="utf-8")
    seam.chmod(0o644)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(seam))
    return f"test seam: {seam}"


_REFUSED_SHAPES = {
    # shape: (file bytes, mode, what the refusal must name)
    "untrusted": (b"required: false\n", 0o666, "writable"),
    "unreadable": (b"required: false\n", 0o000, "cannot be read"),
    "malformed": (b'required: "true"\n', 0o644, "required must be true or false"),
}


# POSIX file modes make these two shapes; Windows ACL fixtures are a named follow-up.
_POSIX_MODES = pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file mode makes this shape; Windows needs ACLs"
)


@pytest.mark.parametrize("bypass", ["--no-policy", "APM_POLICY_DISABLE=1"])
@pytest.mark.parametrize(
    "shape",
    [
        "malformed",
        pytest.param("unreadable", marks=_POSIX_MODES),
        pytest.param("untrusted", marks=_POSIX_MODES),
    ],
)
def test_a_refused_admin_file_names_its_real_failure_not_required_true(
    shape, bypass, monkeypatch, tmp_path
) -> None:
    """#6835 (#6724 follow-up): an admin file that cannot be trusted, read or parsed still
    refuses the bypass (it cannot be shown optional), but the line names that failure,
    never "sets required: true", which such a file does not say."""
    import os

    if shape == "unreadable" and getattr(os, "geteuid", lambda: 1)() == 0:
        pytest.skip("root reads a mode-000 file")
    data, mode, named = _REFUSED_SHAPES[shape]
    folder = tmp_path / "admin"
    folder.mkdir()
    seam = folder / "policy.yml"
    seam.write_bytes(data)
    seam.chmod(mode)
    monkeypatch.setenv(admin_source.SEAM_ENV, str(seam))
    no_policy = bypass == "--no-policy"
    if no_policy:
        monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    else:
        monkeypatch.setenv("APM_POLICY_DISABLE", "1")

    try:
        line = admin_source.refuse_disabled_under_required_admin(no_policy=no_policy)
    finally:
        seam.chmod(0o644)

    assert line is not None
    assert line.startswith(f"{bypass} is refused: test seam: {seam} could not be loaded ("), line
    assert named in line, line
    assert "sets required: true" not in line, line
    assert line.endswith("Only an administrator can change or remove that file."), line


@pytest.mark.skipif(sys.platform == "win32", reason="Windows file names refuse control bytes")
def test_a_refused_admin_files_failure_detail_prints_as_printable_ascii(
    monkeypatch, tmp_path
) -> None:
    """#6835 Copilot (security): the failure detail repeats the seam path raw, so a file
    name holding ESC and a newline must print as printable escapes, never a control
    byte or an extra line, in the bypass refusal a command prints."""
    from apm_cli.cli import cli

    folder = tmp_path / "admin"
    folder.mkdir()
    seam = folder / "evil\x1b[2J\nline.yml"
    seam.write_bytes(b'required: "true"\n')
    monkeypatch.setenv(admin_source.SEAM_ENV, str(seam))
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli, ["audit", "--no-policy"])

    output = result.output
    assert result.exit_code == 1, output
    assert "\x1b" not in output and "\r" not in output, repr(output)
    refusal = [line for line in output.splitlines() if "--no-policy is refused:" in line]
    assert len(refusal) == 1, repr(output)
    assert "evil?[2J?line.yml" in refusal[0], repr(refusal)
    assert refusal[0].endswith("Only an administrator can change or remove that file."), refusal


def _callers_of(name: str) -> set[tuple[str, str]]:
    found = set()
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for call in ast.walk(function):
                if isinstance(call, ast.Call):
                    callee = call.func
                    called = (
                        callee.attr
                        if isinstance(callee, ast.Attribute)
                        else getattr(callee, "id", None)
                    )
                    if called == name:
                        found.add((path.relative_to(_SRC).as_posix(), function.name))
    return found


def test_only_the_owner_asks_the_admin_layer_for_a_bypass_refusal() -> None:
    assert _callers_of("bypass_refusal") == {_OWNER}


def _commands(group: click.Group, path: tuple[str, ...] = ()):
    ctx = click.Context(group)
    for name in group.list_commands(ctx):
        command = group.get_command(ctx, name)
        if isinstance(command, click.Group):
            yield from _commands(command, (*path, name))
        elif command is not None:
            yield (*path, name), command


def _no_policy_commands() -> list[tuple[str, ...]]:
    from apm_cli.cli import cli

    return [
        path
        for path, command in _commands(cli)
        if any(param.name == "no_policy" for param in command.params)
    ]


def test_the_flag_cells_cover_every_command_with_no_policy() -> None:
    assert _no_policy_commands(), "the command tree lost every --no-policy option"


@pytest.mark.parametrize("path", _no_policy_commands(), ids=" ".join)
def test_every_no_policy_command_refuses_under_a_required_admin_file(
    path, monkeypatch, tmp_path
) -> None:
    from apm_cli.cli import cli

    label = _required_seam(monkeypatch, tmp_path)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli, [*path, "--no-policy"])

    assert result.exit_code == 1, result.output
    assert result.output.count("[x]") == 1, result.output
    assert f"--no-policy is refused: {label} sets required: true" in result.output


def _explicit_policy_commands() -> list[tuple[str, ...]]:
    from apm_cli.cli import cli

    return [
        path
        for path, command in _commands(cli)
        if {"no_policy", "policy_source"} <= {param.name for param in command.params}
    ]


def test_the_explicit_policy_cells_cover_audit_and_install() -> None:
    assert {("audit",), ("install",)} <= set(_explicit_policy_commands())


@pytest.mark.parametrize("required", [False, True], ids=["no-admin-file", "required-admin-file"])
@pytest.mark.parametrize("path", _explicit_policy_commands(), ids=" ".join)
def test_an_explicit_policy_never_lifts_the_no_policy_refusal(
    path, required, monkeypatch, tmp_path
) -> None:
    """#6724 R2: ``--policy X`` only adds a layer, so ``--no-policy`` beside it is refused
    (audit used to pass every check). Each world has exactly one outcome."""
    from apm_cli.cli import cli

    if required:
        label = _required_seam(monkeypatch, tmp_path)
    else:
        monkeypatch.delenv(admin_source.SEAM_ENV, raising=False)
    monkeypatch.delenv("APM_POLICY_DISABLE", raising=False)
    monkeypatch.delenv("APM_POLICY_SOURCE", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "loose.yml").write_text("enforcement: off\n", encoding="utf-8")

    result = CliRunner().invoke(cli, [*path, "--no-policy", "--policy", "./loose.yml"])

    output = result.output
    assert "passed" not in output
    if required:
        assert result.exit_code == 1, output
        assert output.count("[x]") == 1, output
        assert f"[x] --no-policy is refused: {label} sets required: true" in output, output
        assert "Error:" not in output and "Usage:" not in output, output
    else:
        assert result.exit_code == 2, output
        assert "Error: --policy and --no-policy are mutually exclusive" in output, output
        assert "[x]" not in output and "is refused" not in output, output


def test_a_seam_path_prints_as_printable_ascii(monkeypatch, tmp_path) -> None:
    """#6724 R11: the environment-supplied seam path never reaches the terminal raw."""
    seam = tmp_path / "evil\x1b[2Jpolicy.yml"
    monkeypatch.setenv(admin_source.SEAM_ENV, str(seam))

    notice = admin_source.seam_notice()
    label = admin_source._candidates()[-1][1]

    for shown in (notice, label):
        assert "\x1b" not in shown and "evil?[2Jpolicy.yml" in shown, shown


def test_profile_apply_names_the_refused_switch(monkeypatch, tmp_path) -> None:
    """``apm profile apply`` judges its selection through the trust-policy owner, which
    names the refused switch instead of applying policy silently."""
    from apm_cli.personal.plan import _project_policy
    from apm_cli.personal.store import ProfileError

    label = _required_seam(monkeypatch, tmp_path)
    monkeypatch.setenv("APM_POLICY_DISABLE", "1")

    with pytest.raises(ProfileError) as refused:
        _project_policy(tmp_path, logger=None)
    assert f"APM_POLICY_DISABLE=1 is refused: {label} sets required: true" in str(refused.value)


#: Every reader of the switch (policy/discovery.py::policy_disabled_by_env). Each one
#: names a refused switch itself, or the command it runs in already did; a new reader
#: fails here until it is classified.
_SWITCH_READERS = {
    ("commands/_helpers.py", "refuse_no_policy_with_selected_source"): "refuses",
    ("commands/_helpers.py", "note_ignored_policy_variable"): "refuses",
    ("install/phases/policy_gate.py", "_is_policy_disabled"): "refuses",
    ("personal/plan.py", "_project_policy"): "refuses",
    ("policy/install_preflight.py", "enforced_entry_policy"): "install refuses at entry",
    ("policy/admin_source.py", "refuse_disabled_under_required_admin"): "the owner",
    ("policy/discovery.py", "discover_policy_with_chain"): "wrapped by with_admin_layer",
    ("policy/admin_source.py", "with_admin_layer"): "returns composed, which refuses",
    ("policy/admin_source.py", "composed"): "refuses",
    ("commands/audit.py", "_resolve_fail_on_drift"): "audit refuses at entry",
    ("install/noop_diff.py", "_policy_admits"): "install and update refuse at entry",
    ("policy/install_preflight.py", "run_policy_preflight"): "install refuses at entry",
    ("policy/selected_source.py", "bind_selected_policy_source"): "bound after the refusal",
}
_REFUSERS = {
    "refuse_disabled_under_required_admin",
    "admin_layer_for",  # discovery's admin entry: it asks the owner first
    "exit_if_policy_bypass_refused",
    "resolve_trust_policy",
}


def test_every_reader_of_the_switch_names_a_refused_bypass() -> None:
    assert _callers_of("policy_disabled_by_env") == set(_SWITCH_READERS)
    for (module, function), how in _SWITCH_READERS.items():
        if how == "refuses":
            assert _calls_in(module, function) & _REFUSERS, (module, function)


_NESTED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


def _own_calls(node: ast.AST) -> set[str]:
    """Calls made by *node*'s own body: a call inside a nested function, lambda or
    class does not run when the function does, so it never counts (#6724 L3)."""
    found = set()
    for child in ast.iter_child_nodes(node):
        if isinstance(child, _NESTED):
            continue
        if isinstance(child, ast.Call):
            func = child.func
            found.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
        found |= _own_calls(child)
    return found


def _calls_in(module: str, function: str) -> set[str]:
    tree = ast.parse((_SRC / module).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == function:
            return _own_calls(node)
    return set()


def test_a_refuser_call_hidden_in_a_nested_function_does_not_count() -> None:
    tree = ast.parse(
        "def reader():\n"
        "    def later():\n"
        "        refuse_disabled_under_required_admin(no_policy=False)\n"
        "    return policy_disabled_by_env()\n"
    )

    assert _own_calls(tree.body[0]) & _REFUSERS == set()


def test_the_resolver_never_resolves_a_refused_switch_silently(monkeypatch, tmp_path) -> None:
    from apm_cli.policy.discovery import discover_policy_with_chain

    label = _required_seam(monkeypatch, tmp_path)
    monkeypatch.setenv("APM_POLICY_DISABLE", "1")

    result = discover_policy_with_chain(tmp_path, no_cache=True)

    assert result.policy is None, result
    assert f"APM_POLICY_DISABLE=1 is refused: {label}" in (result.error or ""), result


def test_the_chain_entry_is_wrapped_by_the_admin_layer() -> None:
    """discover_policy_with_chain refuses through with_admin_layer, so the wrapper must
    stay on it: dropping the decorator would leave the refused switch unnamed."""
    tree = ast.parse((_SRC / "policy/discovery.py").read_text(encoding="utf-8"))
    entry = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "discover_policy_with_chain"
    )

    assert "with_admin_layer" in {ast.unparse(d) for d in entry.decorator_list}


#: The literal no_policy=True sites the skip-wrappers guard allows: each binds the
#: wrapper's allow map to ``_allow`` and never reads it, so no policy-governed decision
#: is made there (#6724 QL ruling, one hop out).
_REPORT_ONLY_SKIPS = (
    ("commands/prune.py", "_prune_may_rewrite_hooks"),
    ("commands/uninstall/local_bundle.py", "_resolve_scope"),
    ("install/local_bundle_hook_trust.py", "installed_local_bundles"),
)


@pytest.mark.parametrize(("module", "function"), _REPORT_ONLY_SKIPS)
def test_a_literal_policy_skip_never_reads_the_allow_map(module: str, function: str) -> None:
    tree = ast.parse((_SRC / module).read_text(encoding="utf-8"))
    node = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == function
    )
    names = [n for n in ast.walk(node) if isinstance(n, ast.Name) and n.id == "_allow"]

    assert names and all(isinstance(n.ctx, ast.Store) for n in names), (module, function)
