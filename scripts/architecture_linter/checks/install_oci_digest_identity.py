"""OCI dependencies are identified only by manifest digest (#6989).

* ``deps/oci/reference.py`` is the one owner of the ``oci://`` grammar: the
  digest is mandatory (no mutable references, #879) and it decides whether a
  registry, repository, tag and digest are well formed before anything is
  fetched.
* ``models/dependency/reference.py`` parses ``oci://`` strings only through
  that owner, and no other module writes an ``oci://`` literal of its own.
"""

from __future__ import annotations

import ast

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _python_paths,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.groups.common import violation
from scripts.architecture_linter.models import Violation

GUARD_OCI_DIGEST_IDENTITY = "install-deployment-oci-digest-identity"

_OWNER = "src/apm_cli/deps/oci/reference.py"
_OWNER_NEEDLES = (
    'OCI_SCHEME = "oci://"',
    '_DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")',
    "def parse_oci_reference(",
    "if not at:",
)
_CONSUMER = "src/apm_cli/models/dependency/reference.py"
_CONSUMER_NEEDLES = (
    'if dependency_str.lstrip()[:4].lower() == "oci:":',
    "oci = parse_oci_reference(dependency_str)",
)


def _oci_literals(index) -> list[int]:
    """Line numbers of string constants that spell an ``oci://`` reference."""
    lines = []
    for node in index.nodes:
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.lower().startswith("oci://")
        ):
            lines.append(node.lineno)
    return lines


def check_oci_digest_identity(provider: FactsProvider) -> tuple[Violation, ...]:
    """The oci:// grammar and its mandatory digest stay in one owner."""
    rule = GUARD_OCI_DIGEST_IDENTITY
    owner, failures = _facts_for(provider, _OWNER, rule)
    if failures:
        return tuple(failures)
    findings = [
        _summary(rule, _OWNER, f"The OCI reference owner lost: {needle}")
        for needle in _OWNER_NEEDLES
        if not _present(owner, needle)
    ]
    consumer, failed = _facts_for(provider, _CONSUMER, rule)
    if failed:
        return (*findings, *failed)
    findings.extend(
        _summary(
            rule, _CONSUMER, f"DependencyReference.parse stopped asking the OCI owner: {needle}"
        )
        for needle in _CONSUMER_NEEDLES
        if not _present(consumer, needle)
    )
    for path in _python_paths(provider, "src/apm_cli/"):
        if path == _OWNER:
            continue
        facts, failed = _facts_for(provider, path, rule)
        if failed:
            findings.extend(failed)
            continue
        index = facts.tree_index
        if index is None:
            continue
        findings.extend(
            violation(
                rule,
                path,
                f"an oci:// literal outside {_OWNER}; use OCI_SCHEME and its formatters",
                line=line,
            )
            for line in _oci_literals(index)
        )
    return tuple(findings)
