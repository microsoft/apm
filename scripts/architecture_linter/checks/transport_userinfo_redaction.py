"""Only ``utils/credential_rendering.py`` writes a URL user-info mask with a regex.

Free text and addresses lose their user-info part through one rule: the span
runs to the last ``@`` before the host, and the scp-like ``user:...@host:``
form is masked too. Separate copies drifted (a first-``@`` stop, no scp form),
so a part of a user-info value could still print. Closed world over
``src/apm_cli``: outside the owner, no regex substitution (``re.sub``,
``re.subn``, a bare ``sub``/``subn`` imported from ``re``, or a compiled
pattern's ``sub``/``subn``) may write an ``@`` in its replacement, whether the
replacement is a string, an f-string, a lambda or a name bound to one; route
the text through ``mask_text_userinfo``, ``redact_embedded_urls`` or
``redact_url_userinfo`` instead. A best-effort static guard: the owner and its
cells are the authority.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.checks.transport_platform_shared import GROUP
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Rule, Violation

_RULE_ID = "transport-platform-userinfo-redaction-owner"
_OWNER = "src/apm_cli/utils/credential_rendering.py"
_SUBSTITUTIONS = frozenset({"sub", "subn"})


class _Scope:
    """What one module binds: ``re`` aliases, bare ``sub``/``subn`` names, string names."""

    def __init__(self, tree: ast.AST) -> None:
        self.re_modules: set[str] = {"re"}
        self.re_functions: set[str] = set()
        self.bindings: dict[str, list[ast.AST]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "re":
                        self.re_modules.add(alias.asname or "re")
            elif isinstance(node, ast.ImportFrom) and node.module == "re":
                for alias in node.names:
                    if alias.name in _SUBSTITUTIONS:
                        self.re_functions.add(alias.asname or alias.name)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.bindings.setdefault(target.id, []).append(node.value)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.value is not None:
                    self.bindings.setdefault(node.target.id, []).append(node.value)

    def literal_text(self, node: ast.AST | None, depth: int = 0) -> str:
        """The literal characters a replacement can write: strings, f-strings,
        lambda bodies and names bound to any of these."""
        if node is None or depth > 8:
            return ""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(self.literal_text(part, depth + 1) for part in node.values)
        if isinstance(node, ast.Lambda):
            return self.literal_text(node.body, depth + 1)
        if isinstance(node, ast.Name):
            values = self.bindings.get(node.id, ())
            return "".join(self.literal_text(value, depth + 1) for value in values)
        return ""

    def replacement(self, call: ast.Call) -> ast.AST | None:
        """The replacement argument of a regex substitution call, or None."""
        func = call.func
        if isinstance(func, ast.Attribute) and func.attr in _SUBSTITUTIONS:
            module_level = isinstance(func.value, ast.Name) and func.value.id in self.re_modules
        elif isinstance(func, ast.Name) and func.id in self.re_functions:
            module_level = True
        else:
            return None
        for keyword in call.keywords:
            if keyword.arg == "repl":
                return keyword.value
        index = 1 if module_level else 0
        return call.args[index] if len(call.args) > index else None


def _check_userinfo_redaction(provider: FactsProvider) -> tuple[Violation, ...]:
    findings: list[Violation] = []
    for path in python_paths(provider, under="src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failures = checked_facts(provider, path, _RULE_ID, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if "@" not in text or "sub" not in text:
            continue
        tree = ast.parse(text, filename=path)
        scope = _Scope(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if "@" in scope.literal_text(scope.replacement(node)):
                findings.append(
                    violation(
                        _RULE_ID,
                        path,
                        "a regex substitution writes a URL user-info mask; render the text "
                        "through utils/credential_rendering (mask_text_userinfo, "
                        "redact_embedded_urls or redact_url_userinfo)",
                        line=node.lineno,
                    )
                )
    return tuple(findings)


RULES: tuple[Rule, ...] = (
    Rule(
        id=_RULE_ID,
        group=GROUP,
        guard_ids=(_RULE_ID,),
        description=(
            "Only utils/credential_rendering.py masks URL user-info with a regex; every "
            "other module routes text through its owner functions (closed world)."
        ),
        check=_check_userinfo_redaction,
    ),
)

COLLECTORS: tuple[object, ...] = ()

__all__ = ["COLLECTORS", "RULES"]
