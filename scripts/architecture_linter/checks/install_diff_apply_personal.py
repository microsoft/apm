"""Closed-world guard: the replay's personal-overlay proof has one caller (#6616 (B)).

``install/diff_apply_personal.py`` proves a personal overlay's no-op for
``install/diff_apply.py``. Only diff_apply imports it, so no other path can
treat a receipted personal file as proven. The proof keeps the lock's one
matcher and the receipt's one reader: it calls ``record_matches``
(``cache/deploy_store.py``) and ``load_receipt`` (``install/overlay_state.py``),
defines neither, and never parses a record or the overlay state itself.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import _python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_DIFF_APPLY_PERSONAL = "install-deployment-diff-apply-personal-proof"
_OWNER = "src/apm_cli/install/diff_apply_personal.py"
_CALLER = "src/apm_cli/install/diff_apply.py"
_MODULE = "apm_cli.install.diff_apply_personal"
_REQUIRED = {
    "record_matches": "apm_cli.cache.deploy_store",
    "load_receipt": "apm_cli.install.overlay_state",
}
_PARSERS = frozenset({"json", "yaml", "tomllib"})


def _imports_owner(imp) -> bool:
    if imp.module == _MODULE:
        return True
    return imp.module == "apm_cli.install" and "diff_apply_personal" in imp.names


def _owner_findings(facts) -> list[Violation]:
    findings: list[Violation] = []
    imported = {name: imp.module for imp in getattr(facts, "imports", ()) for name in imp.names}
    for name, module in sorted(_REQUIRED.items()):
        if imported.get(name) != module:
            findings.append(
                violation(
                    GUARD_DIFF_APPLY_PERSONAL,
                    _OWNER,
                    f"the personal proof must use {module}.{name}, its one owner",
                )
            )
    for definition in getattr(facts, "definitions", ()):
        if definition.name in _REQUIRED:
            findings.append(
                violation(
                    GUARD_DIFF_APPLY_PERSONAL,
                    _OWNER,
                    f"defines its own {definition.name}; use {_REQUIRED[definition.name]}",
                    line=definition.line,
                )
            )
    for imp in getattr(facts, "imports", ()):
        roots = {(imp.module or "").split(".")[0], *(n.split(".")[0] for n in imp.names)}
        if imp.level == 0 and roots & _PARSERS:
            findings.append(
                violation(
                    GUARD_DIFF_APPLY_PERSONAL,
                    _OWNER,
                    "parses a record or the overlay state itself; read it through its owner",
                    line=imp.line,
                )
            )
    return findings


def check_diff_apply_personal(provider: FactsProvider) -> tuple[Violation, ...]:
    """Only diff_apply reaches the personal proof, which keeps the lock's one matcher
    and the receipt's one reader."""
    findings: list[Violation] = []
    owner_seen = False
    for path in _python_paths(provider, "src/apm_cli/"):
        facts = provider.file_facts(path)
        if path == _OWNER:
            owner_seen = True
            findings.extend(_owner_findings(facts))
            continue
        if path == _CALLER:
            continue
        for imp in getattr(facts, "imports", ()):
            if _imports_owner(imp):
                findings.append(
                    violation(
                        GUARD_DIFF_APPLY_PERSONAL,
                        path,
                        f"imports {_MODULE}; only {_CALLER} proves a personal overlay",
                        line=imp.line,
                    )
                )
    if not owner_seen:
        findings.append(violation(GUARD_DIFF_APPLY_PERSONAL, _OWNER, "owner module missing"))
    return tuple(findings)
