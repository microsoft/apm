"""D1 guarded sharing: who reads a personal output's folder, and what org policy says
(#5955 record 7800080604).

The one reader owner (:func:`team_readers`) and the one D1 judge
(:func:`cross_read_denial`); :class:`~apm_cli.install.overlay_shared_root.SharedRootVeto`
applies them at the install decision. Extracted from install/harness_overlay.py and
install/overlay_shared_root.py (line budget), behaviour unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from apm_cli.install.harness_overlay import team_read_roots


def team_readers(team: Iterable[str]) -> dict[str, frozenset[str]]:
    """Every project folder a team harness reads, with the team harnesses reading it.

    The one reader owner (#5955 D1): each harness's own root and skill root
    (:func:`team_read_roots`) plus the reader catalog's project reads, so a team
    copilot or cursor reading ``.claude/skills`` is a reader of that folder.
    """
    from apm_cli.lens.readers.records import READERS

    readers: dict[str, set[str]] = {}
    for name in team:
        for root in team_read_roots([name]):
            readers.setdefault(root, set()).add(name)
        record = READERS.get(name)
        for source in record.sources if record is not None else ():
            if source.scope == "project":
                readers.setdefault(source.path_template.rstrip("/"), set()).add(name)
    return {folder: frozenset(names) for folder, names in readers.items()}


def _skill_folder(target) -> str:
    """The project folder *target* deploys skills to (``.claude/skills``)."""
    return _primitive_folder(target, "skills")


def _primitive_folder(target, primitive: str) -> str:
    """The project folder *target* deploys *primitive* to, from its integrator map."""
    mapping = target.primitives.get(primitive)
    base = (getattr(mapping, "deploy_root", None) or target.root_dir or "").rstrip("/")
    subdir = str(getattr(mapping, "subdir", "") or "").strip("/")
    return f"{base}/{subdir}" if subdir else base


@dataclass(frozen=True)
class CrossReadRefusal:
    """Org policy's refusal of a personal skill to the team harnesses reading its folder."""

    rules: str  # "compilation.target refuses it for your team's cursor"
    blocks: bool  # block enforcement withholds it; warn writes it and warns


def cross_read_denial(ctx, package_info, readers: frozenset[str]) -> CrossReadRefusal | None:
    """Org policy's refusal of a personal skill to the team harnesses reading its folder,
    or ``None`` (#5955 D1). The policy owner judges each reader as if the skill's package
    deployed there as a team dependency: compilation-target admission, then the
    dependency allow and deny rules. Block enforcement withholds, warn only warns, off
    (or no policy) allows silently. The writer itself is judged upstream (#6862 clause 8).
    """
    fetch = getattr(ctx, "policy_fetch", None)
    policy = getattr(fetch, "policy", None)
    if policy is None or getattr(ctx, "no_policy", False):
        return None
    enforcement = getattr(policy, "enforcement", "block")
    if enforcement not in ("block", "warn"):
        return None
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.policy.compilation_target import _check_compilation_target
    from apm_cli.policy.policy_checks import (
        _check_dependency_allowlist,
        _check_dependency_denylist,
    )

    dependency = getattr(package_info, "dependency_ref", None)
    refused: dict[str, list[str]] = {}
    for reader in sorted(readers):
        rules = [
            (
                "compilation.target",
                _check_compilation_target(
                    EffectiveTargetDecision(reader, "team reader").canonical_targets,
                    policy.compilation,
                ),
            )
        ]
        if dependency is not None:
            rules.append(
                (
                    "dependencies.allow",
                    _check_dependency_allowlist([dependency], policy.dependencies),
                )
            )
            rules.append(
                ("dependencies.deny", _check_dependency_denylist([dependency], policy.dependencies))
            )
        for rule, result in rules:
            if not result.passed:
                refused.setdefault(rule, []).append(reader)
    if not refused:
        return None
    named = "; ".join(
        f"{rule} refuses it for your team's {', '.join(who)}" for rule, who in refused.items()
    )
    return CrossReadRefusal(named, blocks=enforcement == "block")
