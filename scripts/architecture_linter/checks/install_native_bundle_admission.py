"""A local bundle registered as a native Claude plugin passes the declared route's admission.

* ``claude_plugins/admission.py`` owns which capabilities, root entries and
  component paths Claude may load (``_unsupported_capability``, req-na-002).
* ``install/local_bundle_native.py`` plans a bundle's native registration
  through that same verdict before anything is sealed, copied or registered
  (#6826), so the bundle route never admits what a declared plugin parks.
"""

from __future__ import annotations

from scripts.architecture_linter.checks.install_deployment_shared import (
    _facts_for,
    _present,
    _summary,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

GUARD_NATIVE_BUNDLE_ADMISSION = "install-deployment-native-bundle-admission"

_OWNER = "src/apm_cli/claude_plugins/admission.py"
_OWNER_NEEDLES = (
    "def _unsupported_capability(",
    'exclude = _EXCLUDE_CLAUDE_LOCAL_BUNDLE if route == "local-bundle" else _EXCLUDE_CLAUDE',
)
_CONSUMER = "src/apm_cli/install/local_bundle_native.py"
_CONSUMER_NEEDLES = (
    'unsupported = _unsupported_capability(source, manifest, route="local-bundle")',
    "_refuse_unvetted_capability(source, manifest, slug, logger)",
)


def check_native_bundle_admission(provider: FactsProvider) -> tuple[Violation, ...]:
    """The native bundle route plans through the declared route's admission verdict."""
    rule = GUARD_NATIVE_BUNDLE_ADMISSION
    findings = []
    owner, failures = _facts_for(provider, _OWNER, rule)
    findings.extend(failures)
    for needle in () if failures else _OWNER_NEEDLES:
        if not _present(owner, needle):
            findings.append(_summary(rule, _OWNER, f"The admission owner lost: {needle}"))
    consumer, failures = _facts_for(provider, _CONSUMER, rule)
    findings.extend(failures)
    for needle in () if failures else _CONSUMER_NEEDLES:
        if not _present(consumer, needle):
            findings.append(
                _summary(
                    rule,
                    _CONSUMER,
                    "Native bundle planning must refuse what admission refuses before "
                    f"classifying executables; missing {needle!r}",
                )
            )
    return tuple(findings)
