"""``apm install <bundle>`` judges a Claude plugin bundle by the declared route's admission.

* ``claude_plugins/admission.py`` owns which capabilities, root entries and
  component paths Claude may load (``_unsupported_capability``, req-na-002),
  and the local-bundle refusal built on that same verdict.
* ``install/bundle_route.py`` refuses, before any write, a named bundle whose
  plugin that verdict parks (#6823), so the bundle route never installs what a
  declared plugin parks.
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
    'unsupported = _unsupported_capability(root, intact[0], route="local-bundle")',
)
_CONSUMER = "src/apm_cli/install/bundle_route.py"
_CONSUMER_NEEDLES = ("    _refuse_unloadable(bundle_info, path, targets, global_)",)


def check_native_bundle_admission(provider: FactsProvider) -> tuple[Violation, ...]:
    """The bundle route refuses through the declared route's admission verdict."""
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
                    "The bundle route must refuse what admission parks before it installs "
                    f"anything; missing {needle!r}",
                )
            )
    return tuple(findings)
