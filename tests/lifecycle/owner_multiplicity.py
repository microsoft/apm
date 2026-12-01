"""OWNER-MULTIPLICITY axis of the merged-hook retirement space (standalone).

The generator's factors (``tests/lifecycle/generator/factors.py``) never vary how
many packages own one merged hook entry, so a cross-owner change can orphan or
keep a shared entry while every single-owner cell stays green. This axis crosses:

- OWNERS: 1, or 2 packages shipping a byte-identical hook entry;
- TGT: every merged hook target (``_MERGE_HOOK_TARGETS``), so both ownership
  record shapes are covered whatever a target's marker form is;
- SCOPE: project, and user (``-g``) where the target supports user hooks;
- ORDER: the uninstall order of the two owners (``ab`` or ``ba``).

OBLIGATION (every cell): each uninstall exits 0 and prints no "Kept" line; the
shared entry stays while any owner remains and is retired exactly when its last
owner leaves; the config file APM created is gone at the end.

It is standalone so the generator's factor block can adopt it later: the ids use
the ``<family>|F=v|...`` shape of ``factors.cell_id``.
"""

from __future__ import annotations

from collections.abc import Mapping

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS

FAMILY = "OM"
OWNERS = ("1", "2")
ORDERS = ("ab", "ba")
ORDER = ("OWNERS", "TGT", "SCOPE", "ORDER")
OBLIGATION = (
    "an identical merged hook entry is retired exactly when its last owner is "
    "uninstalled: exit 0, no Kept line, the config file removed at the end"
)


def user_hook_targets() -> tuple[str, ...]:
    """Merged hook targets that deploy hooks at user scope (``-g``)."""
    return tuple(
        name
        for name in sorted(_MERGE_HOOK_TARGETS)
        if KNOWN_TARGETS[name].user_supported
        and "hooks" not in KNOWN_TARGETS[name].unsupported_user_primitives
    )


def cells() -> list[dict[str, str]]:
    """Every cell; a single owner has one uninstall, so it has one order."""
    scopes = [("project", target) for target in sorted(_MERGE_HOOK_TARGETS)]
    scopes += [("user", target) for target in user_hook_targets()]
    return [
        {"OWNERS": owners, "TGT": target, "SCOPE": scope, "ORDER": order}
        for scope, target in scopes
        for owners in OWNERS
        for order in (ORDERS if owners == "2" else ORDERS[:1])
    ]


def cell_id(cell: Mapping[str, str]) -> str:
    return "|".join((FAMILY, *(f"{name}={cell[name]}" for name in ORDER)))
