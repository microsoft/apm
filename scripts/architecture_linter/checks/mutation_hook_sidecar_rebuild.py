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


# Guard ``hooks-integrations-sidecar-writer-owner`` (#7493): a sidecar on a folder two
# harnesses share holds both harnesses' records, so a merged-config writer reaches the
# file only through hook_ownership.write_merged_hook_sidecar (or its remove twin), which
# keeps the other harness's per-file records. The raw writers stay inside the owner.
WRITER_RULE_ID = "mutation_writes.sidecar_writer_owner"
WRITER_GUARD_ID = "hooks-integrations-sidecar-writer-owner"
_WRITER_OWNER = "src/apm_cli/integration/hook_ownership.py"
_RAW_WRITERS = frozenset({"write_hook_sidecar", "remove_hook_sidecar"})
_MERGED_WRITERS = frozenset({"write_merged_hook_sidecar", "remove_merged_hook_sidecar"})
_MERGED_CALLERS = frozenset(
    {
        _WRITER_OWNER,
        "src/apm_cli/integration/hook_integrator.py",
        "src/apm_cli/integration/hook_merge_keeps.py",
        "src/apm_cli/integration/hook_source_cleanup.py",
        "src/apm_cli/integration/_hook_dropped_targets.py",
    }
)


def _writer_names(tree: ast.AST) -> list[tuple[str, int]]:
    """Each sidecar writer a module imports or calls, with its line."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name:
                found.append((name, node.lineno))
    return [(name, line) for name, line in found if name in _RAW_WRITERS | _MERGED_WRITERS]


def _check_sidecar_writer_owner(provider: FactsProvider) -> tuple[Violation, ...]:
    """Raw sidecar writers stay in hook_ownership; merged writers have a closed caller set."""
    paths = tuple(sorted(_python_paths(provider, under=_TREE)))
    facts_by_path, failures = _read_required(provider, WRITER_RULE_ID, paths)
    findings: list[Violation] = list(failures)
    if failures:
        return tuple(findings)
    owner = facts_by_path.get(_WRITER_OWNER)
    findings.extend(
        _require(
            owner is not None and _has_fixed(owner, "def write_merged_hook_sidecar("),
            WRITER_RULE_ID,
            _WRITER_OWNER,
            "the merged sidecar writer write_merged_hook_sidecar is missing",
        )
    )
    for path in paths:
        if path == _WRITER_OWNER:
            continue
        text = source_text(facts_by_path[path])
        if not any(name in text for name in _RAW_WRITERS | _MERGED_WRITERS):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            findings.append(violation(WRITER_RULE_ID, path, f"unparsable source: {exc.msg}"))
            continue
        for name, line in _writer_names(tree):
            if name in _RAW_WRITERS:
                message = (
                    f"{name} is reached outside hook_ownership; write a merged hook config's "
                    "sidecar through write_merged_hook_sidecar"
                )
            elif path not in _MERGED_CALLERS:
                message = f"{name} has a closed caller set; route this write through its owner"
            else:
                continue
            findings.append(violation(WRITER_RULE_ID, path, message, line=line))
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=RULE_ID,
        group=GROUP,
        guard_ids=(GUARD_ID,),
        description="One owner rebuilds a merged hook config's ownership sidecar.",
        check=_check_sidecar_rebuild_owner,
    ),
    Rule(
        id=WRITER_RULE_ID,
        group=GROUP,
        guard_ids=(WRITER_GUARD_ID,),
        description="One owner writes a hook ownership sidecar two harnesses may share.",
        check=_check_sidecar_writer_owner,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
