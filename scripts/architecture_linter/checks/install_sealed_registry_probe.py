"""Only ``utils/sealed_probe.py`` looks the seal registry up in ``sys.modules`` (#5838).

A raw ``sys.modules`` lookup of ``apm_cli.utils.sealed_files`` can return a
module another thread is still importing, whose functions are not defined yet
(``apm lock`` failed with "partially initialized module"). The probe owner
answers ``None`` for an absent or still-initializing registry. Closed world
over ``src/apm_cli``: no other module names the registry's module path in a
string literal, the form every ``sys.modules`` lookup of it takes.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.lexical_shared import python_paths
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import checked_facts, source_text, violation
from scripts.architecture_linter.models import Violation

GUARD_SEALED_REGISTRY_PROBE = "install-deployment-sealed-registry-probe"
_REGISTRY = "apm_cli.utils.sealed_files"
_OWNER = "src/apm_cli/utils/sealed_probe.py"


def check_sealed_registry_probe(provider: FactsProvider) -> tuple[Violation, ...]:
    """The seal registry is probed in ``sys.modules`` only by ``loaded_sealed_files``."""
    rule = GUARD_SEALED_REGISTRY_PROBE
    findings: list[Violation] = []
    for path in python_paths(provider, under="src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failures = checked_facts(provider, path, rule, require_python=True)
        findings.extend(failures)
        if failures:
            continue
        text = source_text(facts)
        if _REGISTRY not in text:
            continue
        for node in ast.walk(ast.parse(text, filename=path)):
            if isinstance(node, ast.Constant) and node.value == _REGISTRY:
                findings.append(
                    violation(
                        rule,
                        path,
                        f"line {node.lineno}: the seal registry is looked up by name; use "
                        "utils/sealed_probe.loaded_sealed_files(), which never returns a "
                        "registry another thread is still importing (#5838)",
                    )
                )
    return tuple(findings)
