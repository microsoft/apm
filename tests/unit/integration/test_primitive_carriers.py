"""Carry-equivalence has one owner: ``apm_cli.integration.primitive_carriers``.

The parity cell pins the refactor that moved the rule out of the install
warning: for every registry target and every set of shipped kinds, the owner
gives exactly what the removed inline expression gave. The owner guard lives
in test_primitive_carriers_owner_guard.py.
"""

from __future__ import annotations

from itertools import combinations

import pytest

from apm_cli.integration.primitive_carriers import PRIMITIVE_CARRIERS, uncarried_primitives
from apm_cli.integration.targets import (
    KNOWN_TARGETS,
    target_compile_family,
    target_supports_primitive,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-COMPAT-harness-conformance")]

_KINDS = ("agents", "prompts", "instructions", "hooks")


def _removed_inline_rule(target, shipped):
    """The expression target_warnings.py held before the owner existed (verbatim)."""
    primitive_dirs = {
        "agents": ("agents",),
        "prompts": ("prompts", "commands"),
        "instructions": ("instructions",),
        "hooks": ("hooks",),
    }
    found = [
        subdir
        for subdir, carriers in primitive_dirs.items()
        if not any(target_supports_primitive(target, carrier) for carrier in carriers)
        and not (subdir == "instructions" and target_compile_family(target))
        and subdir in shipped
    ]
    return tuple(sorted(set(found)))


_SUBSETS = [set(combo) for size in range(len(_KINDS) + 1) for combo in combinations(_KINDS, size)]


@pytest.mark.parametrize("name", sorted(KNOWN_TARGETS))
def test_the_owner_matches_the_removed_inline_rule(name: str) -> None:
    target = KNOWN_TARGETS[name]
    for shipped in _SUBSETS:
        assert uncarried_primitives(target, shipped) == _removed_inline_rule(target, shipped), (
            name,
            sorted(shipped),
        )


def test_the_owner_covers_every_kind_the_warning_scans() -> None:
    assert tuple(PRIMITIVE_CARRIERS) == _KINDS
