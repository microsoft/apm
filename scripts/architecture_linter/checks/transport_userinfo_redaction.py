"""Only ``utils/credential_rendering.py`` writes a URL user-info mask with a regex.

Free text and addresses lose their user-info part through one rule: the span
runs to the last ``@`` before the host, and the scp-like ``user:...@host:``
form is masked too. Separate copies drifted (a first-``@`` stop, no scp form),
so a part of a user-info value could still print. Closed world over
``src/apm_cli``: outside the owner, no regex substitution (``re.sub``,
``re.subn`` or a compiled pattern's ``sub``/``subn``) may write an ``@`` in its
replacement; route the text through ``mask_text_userinfo``,
``redact_embedded_urls`` or ``redact_url_userinfo`` instead.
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


def _literal_text(node: ast.AST | None) -> str:
    """The literal characters a replacement can write (string, f-string or lambda body)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_literal_text(part) for part in node.values)
    if isinstance(node, ast.Lambda):
        return _literal_text(node.body)
    return ""


def _replacement(call: ast.Call) -> ast.AST | None:
    """The replacement argument of a regex substitution call, or None."""
    func = call.func
    if not isinstance(func, ast.Attribute) or func.attr not in _SUBSTITUTIONS:
        return None
    for keyword in call.keywords:
        if keyword.arg == "repl":
            return keyword.value
    module_level = isinstance(func.value, ast.Name) and func.value.id == "re"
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
        for node in ast.walk(ast.parse(text, filename=path)):
            if not isinstance(node, ast.Call):
                continue
            if "@" in _literal_text(_replacement(node)):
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
