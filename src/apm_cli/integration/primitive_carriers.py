"""Carry-equivalence: which target primitives carry a package primitive kind.

This module is the single owner of that rule. A package ships primitive kinds
under ``.apm/<kind>/``; a target carries a kind when its profile declares one of
the kind's carriers (prompts deploy as commands where a target declares
``commands``), or, for instructions, when the target has a compile family
(instructions reach it through ``apm compile``). The install warning for
unsupported primitives and the harness conformance contract both read the rule
from here; neither re-derives it.

Import this module directly (``apm_cli.integration.primitive_carriers``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType

from apm_cli.integration.targets import target_compile_family, target_supports_primitive

# Package primitive kind -> the target primitives that can carry it.
PRIMITIVE_CARRIERS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "agents": ("agents",),
        "prompts": ("prompts", "commands"),
        "instructions": ("instructions",),
        "hooks": ("hooks",),
    }
)

# Kinds a target with a compile family carries through ``apm compile``.
COMPILE_CARRIED: frozenset[str] = frozenset({"instructions"})


def carries(target: object, kind: str) -> bool:
    """Whether *target* carries the package primitive *kind*."""
    if kind in COMPILE_CARRIED and target_compile_family(target):
        return True
    return any(
        target_supports_primitive(target, carrier)
        for carrier in PRIMITIVE_CARRIERS.get(kind, (kind,))
    )


def uncarried_primitives(target: object, kinds: Iterable[str]) -> tuple[str, ...]:
    """The kinds among *kinds* that *target* does not carry, sorted and unique."""
    return tuple(sorted({kind for kind in kinds if not carries(target, kind)}))
