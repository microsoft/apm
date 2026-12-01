"""One owner rebuilds a merged hook config's ownership sidecar (R179, R192).

Guard ``hooks-integrations-sidecar-rebuild-owner``: a rewrite of a merged hook
config rebuilds ``apm-hooks.json`` from the entries it marked, and another
owner's edited-entry record must survive it, tagged ``_apm_kept`` when it
equals a fresh record (R163). Only ``hook_merge_keeps.sidecar_with_retained``
rebuilds a sidecar from marked entries; the full dependency wipe
(``HookIntegrator._clean_apm_entries_from_json``) keeps only marked entries by
design. Any other caller of ``extract_apm_source_sidecar``, or any other module
spelling ``_apm_kept``, would re-add (or drop) records outside the owner.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.mutation_write_shared import (
    GROUP,
    _has_fixed,
    _python_paths,
    _read_required,
    _require,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import source_text, violation
from scripts.architecture_linter.models import Rule, Violation

RULE_ID = "mutation_writes.sidecar_rebuild_owner"
GUARD_ID = "hooks-integrations-sidecar-rebuild-owner"

_TREE = "src/apm_cli/"
_OWNER = "src/apm_cli/integration/hook_merge_keeps.py"
_EXTRACT = frozenset({"extract_apm_source_sidecar", "_extract_apm_source_sidecar"})
_ALLOWED = {
    (_OWNER, "sidecar_with_retained"),
    ("src/apm_cli/integration/hook_integrator.py", "_clean_apm_entries_from_json"),
}


def _calls_in(function: ast.AST) -> set[str]:
    names = set()
    for call in ast.walk(function):
        if isinstance(call, ast.Call):
            name = getattr(call.func, "id", None) or getattr(call.func, "attr", None)
            if name:
                names.add(name)
    return names


def _check_sidecar_rebuild_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only the owner rebuilds a sidecar from marked entries or tags a kept record."""
    paths = tuple(sorted(_python_paths(provider, under=_TREE)))
    facts_by_path, failures = _read_required(provider, RULE_ID, paths)
    findings: list[Violation] = list(failures)
    if failures:
        return tuple(findings)
    owner = facts_by_path.get(_OWNER)
    findings.extend(
        _require(
            owner is not None and _has_fixed(owner, "def sidecar_with_retained("),
            RULE_ID,
            _OWNER,
            "the sidecar rebuild owner sidecar_with_retained is missing",
        )
    )
    for path in paths:
        text = source_text(facts_by_path[path])
        if path != _OWNER and "_apm_kept" in text:
            findings.append(
                violation(RULE_ID, path, "only hook_merge_keeps tags a kept record (_apm_kept)")
            )
        if not any(name in text for name in _EXTRACT):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            findings.append(violation(RULE_ID, path, f"unparsable source: {exc.msg}"))
            continue
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if function.name in _EXTRACT or (path, function.name) in _ALLOWED:
                continue
            nested = {
                inner
                for child in function.body
                for inner in ast.walk(child)
                if isinstance(inner, ast.FunctionDef | ast.AsyncFunctionDef)
            }
            own = _calls_in(
                ast.Module(body=[n for n in function.body if n not in nested], type_ignores=[])
            )
            if own & _EXTRACT:
                message = (
                    f"{function.name} rebuilds a hook ownership sidecar outside the owner; "
                    "call hook_merge_keeps.sidecar_with_retained"
                )
                findings.append(violation(RULE_ID, path, message, line=function.lineno))
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(GUARD_ID,),
        description="One owner rebuilds a merged hook config's ownership sidecar.",
        check=_check_sidecar_rebuild_owner,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
