"""The shared-root veto for personal harness outputs (#5955 record 7778116911, #6612 FYmfb).

Owner of one decision: a personal harness's planned output never lands in a folder a
team harness reads. Extracted from install/overlay_withhold.py (line budget).
"""

from __future__ import annotations

from apm_cli.install.overlay_withhold import share_remedy


class SharedRootVeto:
    """Record 7778116911 (shared roots, #6612 FYmfb): a personal harness's PLANNED output
    never lands in a folder a team harness reads (a ``[codex]`` skill in ``.agents/skills``
    the team's copilot loads); that harness is dropped before any write and named once.
    A package planning nothing there (cursor rules only) deploys."""

    def __init__(self, ctx, judge=None) -> None:
        self.personal = set(getattr(ctx, "personal_targets", ()) or ())
        self.team = {t.name for t in getattr(ctx, "targets", ()) or ()} - self.personal
        self.skill = (getattr(ctx, "integrators", None) or {}).get("skill")
        self.withheld: dict[str, dict[str, set[str]]] = {}
        self.ctx = ctx
        self.judge = judge or cross_read_denial  # the policy owner (tests inject one)
        # D1 (#5955 record 7800080604): (personal harness, folder) -> (skills, team readers)
        self.crossed: dict[tuple[str, str], tuple[set[str], frozenset[str]]] = {}
        self.denied: dict[str, dict[str, str]] = {}

    def _plans(self, plan, package_info) -> tuple[bool, bool]:
        """Whether *plan* writes skills, and anything else (unknown: both, fail closed)."""
        source = plan.source_plan
        if source is None or package_info is None or self.skill is None:
            return True, True
        chosen = self.skill.selected_skill_sources(package_info)
        roots = {*chosen.children.values(), *filter(None, [chosen.native_root])}
        skill = {p for p in source.paths if roots & set((source.source_root / p).parents)}
        return bool(skill), bool(set(source.paths) - skill)

    def narrow(self, key: str, plan, package_info=None):
        """*plan* without the personal harnesses whose planned outputs sit on a team root."""
        if plan is None or not self.personal:
            return plan
        from dataclasses import replace

        from apm_cli.install.harness_overlay import team_read_roots

        team_roots = team_read_roots(self.team - {t.name for t in plan.projection_targets})
        skills, other = self._plans(plan, package_info)
        drop = {}
        for target in (t for t in plan.projection_targets if t.name in self.personal):
            root = target.root_dir or ""
            skill_root = getattr(target.primitives.get("skills"), "deploy_root", None) or root
            planned = {r.rstrip("/") for r, on in ((skill_root, skills), (root, other)) if on}
            if shared := planned & team_roots:
                drop[target.name] = shared
        self._cross_reads(key, plan, package_info, drop, skills=skills)
        if not drop:
            return plan
        for name, shared in drop.items():
            self.withheld.setdefault(name, {}).setdefault(key, set()).update(shared)
        selection = plan.target_selection
        kept = tuple(t for t in selection.targets if t.name not in drop)
        return replace(plan, target_selection=replace(selection, targets=kept))

    def _cross_reads(self, key: str, plan, package_info, drop: dict, *, skills: bool) -> None:
        """D1 guarded sharing: a personal skill in a folder a team harness reads through
        the reader catalog (not its own root) is written only when org policy allows it
        for every reading team harness; otherwise that harness is withheld, named."""
        from apm_cli.install.harness_overlay import team_read_roots, team_readers
        from apm_cli.integration.targets import KNOWN_TARGETS

        # A team harness's own skill folder (``.agents/skills``) keeps the shared-root
        # rule above; only the catalog's reads of another harness's folder are judged.
        own = {*team_read_roots(self.team)}
        own.update(_skill_folder(KNOWN_TARGETS[n]) for n in self.team if n in KNOWN_TARGETS)
        cross = {f: r for f, r in team_readers(self.team).items() if f not in own}
        for target in (t for t in plan.projection_targets if t.name in self.personal):
            if target.name in drop:
                continue
            folder = _skill_folder(target)
            if other := self._other_cross_read(target, plan, cross):
                folder_read, who = other
                drop[target.name] = {folder_read}
                self.denied.setdefault(target.name, {})[key] = (
                    f"your team's {', '.join(sorted(who))} reads {folder_read}, and only "
                    "personal skills are shared there"
                )
                continue
            readers = cross.get(folder) if skills else None
            if not readers:
                continue
            denial = self.judge(self.ctx, package_info, readers)
            if denial is not None:
                drop[target.name] = {folder}
                self.denied.setdefault(target.name, {})[key] = denial
                continue
            entry = self.crossed.setdefault((target.name, folder), (set(), readers))
            entry[0].update(self._skill_names(package_info) or {key})

    @staticmethod
    def _other_cross_read(target, plan, cross: dict) -> tuple[str, frozenset[str]] | None:
        """The first non-skill folder this package would deploy to for *target* that a
        team harness reads through the reader catalog (D1: only skills are shared)."""
        source = plan.source_plan
        if source is None:
            return None
        kinds = {source.primitive_of(path) for path in source.paths} - {None}
        for kind in sorted(kinds):
            primitive = kind if kind in target.primitives else None
            if primitive is None and kind == "prompts" and "commands" in target.primitives:
                primitive = "commands"
            if primitive is None:
                continue
            folder = _primitive_folder(target, primitive)
            if folder in cross:
                return folder, cross[folder]
        return None

    def _skill_names(self, package_info) -> set[str]:
        if self.skill is None or package_info is None:
            return set()
        chosen = self.skill.selected_skill_sources(package_info)
        names = set(chosen.children)
        if chosen.native_root is not None:
            names.add(chosen.native_root.name)
        return names

    def name(self, ctx) -> None:
        """One warning per withheld personal harness and run (a re-plan never repeats it)."""
        from apm_cli.install.harness_overlay import WITHHELD_SHARED_ROOT

        logger = getattr(ctx, "logger", None)
        said = ctx.shared_root_named
        if not logger:
            return
        for (name, folder), (skills, readers) in sorted(self.crossed.items()):
            if (marker := f"cross-read:{name}:{folder}") in said:
                continue
            said.add(marker)
            for skill in sorted(skills):
                logger.info(
                    f"Your {name} skill '{skill}' in {folder} is also read by your team's "
                    f"{', '.join(sorted(readers))}; it stays out of git and apm.lock.yaml."
                )
        for name, packages in sorted(self.denied.items()):
            if (marker := f"cross-read-denied:{name}") in said:
                continue
            said.add(marker)
            for package, detail in sorted(packages.items()):
                logger.warning(f"Not deploying {package} to your {name}: {detail}.")
        for name, packages in sorted(self.withheld.items()):
            if name in said or name in self.denied:
                continue
            said.add(name)
            folders = sorted({root for roots in packages.values() for root in roots})
            logger.warning(
                f"Not deploying {', '.join(sorted(packages))} to your {name}: "
                f"{WITHHELD_SHARED_ROOT} ({', '.join(folders)}) and the team does not "
                f"deploy it there. {share_remedy(name)}"
            )


def _skill_folder(target) -> str:
    """The project folder *target* deploys skills to (``.claude/skills``)."""
    return _primitive_folder(target, "skills")


def _primitive_folder(target, primitive: str) -> str:
    """The project folder *target* deploys *primitive* to, from its integrator map."""
    mapping = target.primitives.get(primitive)
    base = (getattr(mapping, "deploy_root", None) or target.root_dir or "").rstrip("/")
    subdir = str(getattr(mapping, "subdir", "") or "").strip("/")
    return f"{base}/{subdir}" if subdir else base


def cross_read_denial(ctx, package_info, readers: frozenset[str]) -> str | None:
    """Why org policy refuses a personal skill to the team harnesses reading its folder,
    or ``None`` (#5955 D1). The policy owner judges each reader as if the skill's package
    deployed there as a team dependency: compilation-target admission, then the
    dependency allow and deny rules. No policy, or non-blocking enforcement, allows it.
    The writer itself is judged upstream (#6862 clause 8).
    """
    fetch = getattr(ctx, "policy_fetch", None)
    policy = getattr(fetch, "policy", None)
    if policy is None or getattr(ctx, "no_policy", False):
        return None
    if getattr(policy, "enforcement", "block") != "block":
        return None
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.policy.policy_checks import (
        _check_compilation_target,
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
    return f"a team harness reads that folder, and org policy {named}"
