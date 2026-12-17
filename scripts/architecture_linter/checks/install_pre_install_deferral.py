"""``pre-install`` fires through one deferral owner (#6425, #6448).

Guard ``install-deployment-pre-install-deferral``: ``apm update`` holds
``pre-install`` until consent and ``apm install`` holds it until the root
declarations are checked, both through ``DeferredPreInstall`` in
``core/lifecycle_scripts.py``. The install service holds ``pre-install``
through ``runner.hold_pre_install`` (``install_defers_pre_install`` is the
one arming decision) and fires through ``fire_pre_install``; the resolver's root checks
(``deps/root_declarations.py``) release it. No other module fires the
``pre-install`` event directly.
"""

from __future__ import annotations

import re

from scripts.architecture_linter.checks.install_policy_shared import (
    _required_then_banned,
    _tree_python_paths,
)
from scripts.architecture_linter.facts import FactsProvider
from scripts.architecture_linter.models import Violation

RULE_PRE_INSTALL_DEFERRAL = "install-deployment-pre-install-deferral"

_SRC_TREE = "src/apm_cli/"
_OWNER = "src/apm_cli/core/lifecycle_scripts.py"
_SERVICE = "src/apm_cli/install/service.py"
_ROOT_CHECKS = "src/apm_cli/deps/root_declarations.py"

# A code (not comment) call firing the pre-install event by name.
_DIRECT_FIRE = re.compile(r"^(?!\s*#).*\.fire\(\s*[\"']pre-install[\"']")

_REQUIRED: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        _OWNER,
        (
            "def install_defers_pre_install(",
            "def release_pre_install_after_root_checks(",
            "if gate is not None and gate.at_root_checks:",
            "with deferring_pre_install(DeferredPreInstall(at_root_checks=True)) as gate:",
        ),
        "core/lifecycle_scripts.py must own the pre-install deferral decision and release",
    ),
    (
        _SERVICE,
        (
            "with marketplace_scope, runner.hold_pre_install(request):",
            "runner.fire_pre_install(",
        ),
        "the install service must hold pre-install through the deferral owner",
    ),
    (
        _ROOT_CHECKS,
        ("release_pre_install_after_root_checks()",),
        "the resolver's root checks must release a held install pre-install",
    ),
)


def check_pre_install_deferral(provider: FactsProvider) -> tuple[Violation, ...]:
    """pre-install fires only through the deferral owner."""
    return _required_then_banned(
        provider,
        RULE_PRE_INSTALL_DEFERRAL,
        _REQUIRED,
        banned_paths=_tree_python_paths(provider, _SRC_TREE, excluded=(_OWNER,)),
        pattern=_DIRECT_FIRE,
        message=(
            "Direct pre-install fire; route it through "
            "LifecycleScriptRunner.fire_pre_install (core/lifecycle_scripts.py)"
        ),
    )
