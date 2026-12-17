"""One owner computes the MCP runtime set install and audit judge held entries by (#6655).

Install and audit each derived that set, and their verdicts drifted apart four
times (profile names, the ledger, the user-scope default, the write set). Every
value that flows into a ``selected_runtimes`` argument or variable must come from
``mcp_destinations.mcp_runtime_selection`` (or pass a ``selected_runtimes``
parameter through unchanged, or name the no-decision sentinel), and the owner is
only ever handed the run's own decision.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from apm_cli.utils.paths import portable_relpath

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-target-selection-precedence")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
_OWNER = "mcp_runtime_selection"
_OWNER_MODULE = "install/mcp/mcp_destinations.py"
_PASSTHROUGH = {"selected_runtimes", "UNKNOWN_RUNTIMES"}
# A decision the owner is handed must be the run's own, passed through by name.
_DECISIONS = {"decision", "target_decision"}


def _call_name(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _owner_call_ok(node: ast.Call) -> bool:
    """The owner is called with no decision, or with the run's own decision by name."""
    decision = next((k.value for k in node.keywords if k.arg == "decision"), None)
    return decision is None or (isinstance(decision, ast.Name) and decision.id in _DECISIONS)


def _sourced(node: ast.AST | None, *, owner_module: bool) -> bool:
    """Whether *node* is the owner's call, a pass-through, or a choice between those."""
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in _PASSTHROUGH
    if isinstance(node, ast.Constant):
        # A literal None ("every runtime") is the owner's answer to give, nobody else's.
        return node.value is None and owner_module
    if isinstance(node, ast.Call):
        return _call_name(node) == _OWNER and _owner_call_ok(node)
    if isinstance(node, ast.IfExp):
        return _sourced(node.body, owner_module=owner_module) and _sourced(
            node.orelse, owner_module=owner_module
        )
    return False


# The install sites that resolve MCP targets for their own writes, and the owner.
_RESOLVERS = {
    _OWNER_MODULE,
    "install/config_writes.py",
    "install/mcp/collision_preflight.py",
    "install/service_integration.py",
    "integration/mcp_integrator_install.py",
}


def _offenders(text: str, label: str) -> list[str]:
    owner_module = label == _OWNER_MODULE
    found = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call):
            if _call_name(node) == _OWNER and not _owner_call_ok(node):
                found.append(f"{label}:{node.lineno}")
            if _call_name(node) == "resolve_mcp_targets" and label not in _RESOLVERS:
                # A second builder of the write set (audit re-deriving install's chain).
                found.append(f"{label}:{node.lineno}")
            for keyword in node.keywords:
                if keyword.arg == "selected_runtimes" and not _sourced(
                    keyword.value, owner_module=owner_module
                ):
                    found.append(f"{label}:{keyword.value.lineno}")
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {target.id for target in targets if isinstance(target, ast.Name)}
            if "selected_runtimes" in names and not _sourced(node.value, owner_module=owner_module):
                found.append(f"{label}:{node.lineno}")
    return found


def test_only_the_owner_computes_the_runtime_set_install_and_audit_judge_by() -> None:
    texts = {
        portable_relpath(path, _SRC): path.read_text(encoding="utf-8")
        for path in sorted(_SRC.rglob("*.py"))
    }
    offenders = [hit for label, text in texts.items() for hit in _offenders(text, label)]
    sites = sum(text.count("selected_runtimes=") for text in texts.values())

    assert offenders == [], offenders
    assert sites >= 6, sites  # install's and audit's call chains are really inspected
    assert f"def {_OWNER}(" in texts[_OWNER_MODULE]


@pytest.mark.parametrize(
    "mutant",
    [
        # r4: audit passing its target profile names instead of the owner's set.
        "audit_claims(m, lock, root, selected_runtimes=[t.name for t in resolved_targets])\n",
        # a second derivation of the projection outside the owner
        "selected_runtimes = decision.runtime_targets_for_scope(user_scope=True)\n",
        # r5: the ledger-first audit decision handed to the owner
        "mcp_runtime_selection(root, user_scope=s, decision=resolve_audit_target_decision(m))\n",
        # a literal "every runtime" outside the owner
        "pending_mcp_verdicts(lock, root, user_scope=s, selected_runtimes=None)\n",
        # an annotated assignment
        "selected_runtimes: tuple = tuple(lock.manifest_targets)\n",
        # r8: a second builder of the write set outside the owner
        "runtimes = resolve_mcp_targets(runtime=None, apm_config=None, project_root=root)\n",
    ],
    ids=[
        "profile-names",
        "second-projection",
        "ledger-first",
        "literal-none",
        "annotated",
        "second-builder",
    ],
)
def test_a_runtime_set_derived_outside_the_owner_is_caught(mutant: str) -> None:
    assert _offenders(mutant, "policy/ci_checks.py") == ["policy/ci_checks.py:1"]


def test_the_read_only_resolve_announces_nothing(tmp_path: Path, capfd) -> None:
    """r8: the gate's notices are unsaid while the held check resolves read only, and
    said otherwise (no process-wide stream swap does the hiding)."""
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.mcp.mcp_destinations import quiet_resolution
    from apm_cli.integration.mcp_integrator import MCPIntegrator

    def gate() -> list[str]:
        return MCPIntegrator._gate_project_scoped_runtimes(
            ["claude", "codex"],
            user_scope=False,
            project_root=tmp_path,
            apm_config={},
            explicit_target=None,
            target_decision=EffectiveTargetDecision(["claude"], "apm.yml"),
        )

    with quiet_resolution():
        quiet = gate()
    silent = capfd.readouterr()
    loud = gate()
    said = capfd.readouterr()

    assert quiet == loud == ["claude"]
    assert silent.out == silent.err == ""
    assert "Skipped MCP config for codex" in said.out + said.err


def test_the_owner_resolves_the_write_set_without_a_word(tmp_path: Path, capfd) -> None:
    """r9: through the public owner (install's recorded inputs, read back by the held
    check) the resolve prints nothing; the same inputs resolved for a write do."""
    from apm_cli.core.invocation_memo import invocation_memo, invocation_scope
    from apm_cli.core.null_logger import NullCommandLogger
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.mcp.mcp_destinations import McpWriteInputs, mcp_runtime_selection
    from apm_cli.integration.mcp_integrator_install import resolve_mcp_targets

    # An invalid targets: field makes the gate refuse every write, out loud.
    inputs = McpWriteInputs(None, {"scripts": {}, "targets": ["no-such-target"]}, tmp_path, False)
    with invocation_scope():
        memo = invocation_memo("mcp-write-set")
        assert memo is not None
        memo["inputs"] = inputs
        selected = mcp_runtime_selection(tmp_path, user_scope=False, recorded=True)
    silent = capfd.readouterr()
    resolve_mcp_targets(
        runtime=None,
        exclude=None,
        apm_config=inputs.apm_config,
        project_root=tmp_path,
        user_scope=False,
        explicit_target=None,
        target_decision=None,
        scope=InstallScope.PROJECT,
        logger=NullCommandLogger(),
        verbose=False,
        console=None,
        materialize=False,
    )
    said = capfd.readouterr()

    assert selected == ()
    assert silent.out == silent.err == ""
    assert "Skipping all MCP config writes" in said.out + said.err
