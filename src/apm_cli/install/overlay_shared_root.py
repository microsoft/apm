"""The shared-root veto for personal harness outputs (#5955 record 7778116911, #6612 FYmfb).

Owner of one decision: a personal harness's planned output never lands in a folder a
team harness reads. Extracted from install/overlay_withhold.py (line budget).
"""

from __future__ import annotations

from pathlib import Path

from apm_cli.install.overlay_cross_read import (
    _primitive_folder,
    _skill_folder,
    cross_read_denial,
    team_readers,
)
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
        self.warned: dict[tuple[str, str], str] = {}  # (personal, folder) -> rules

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
        crossed_out = self._cross_reads(key, plan, package_info, drop, skills=skills)
        if not drop:
            return plan
        for name, shared in drop.items():
            if name not in crossed_out:  # a cross-read refusal is named on its own line
                self.withheld.setdefault(name, {}).setdefault(key, set()).update(shared)
        selection = plan.target_selection
        kept = tuple(t for t in selection.targets if t.name not in drop)
        return replace(plan, target_selection=replace(selection, targets=kept))

    def _cross_reads(self, key: str, plan, package_info, drop: dict, *, skills: bool) -> set[str]:
        """D1 guarded sharing: a personal skill in a folder a team harness reads through
        the reader catalog (not its own root) is written only when org policy allows it
        for every reading team harness; otherwise that harness is withheld, named.
        Returns the personal harnesses this withheld."""
        from apm_cli.install.harness_overlay import team_read_roots
        from apm_cli.integration.targets import KNOWN_TARGETS

        # A team harness's own skill folder (``.agents/skills``) keeps the shared-root
        # rule above; only the catalog's reads of another harness's folder are judged.
        own = {*team_read_roots(self.team)}
        own.update(_skill_folder(KNOWN_TARGETS[n]) for n in self.team if n in KNOWN_TARGETS)
        cross = {f: r for f, r in team_readers(self.team).items() if f not in own}
        withheld: set[str] = set()
        for target in (t for t in plan.projection_targets if t.name in self.personal):
            if target.name in drop:
                continue
            folder = _skill_folder(target)
            if other := self._other_cross_read(target, plan, cross):
                folder_read, who = other
                drop[target.name] = {folder_read}
                withheld.add(target.name)
                self.denied.setdefault(target.name, {})[key] = (
                    f"your team's {', '.join(sorted(who))} reads {folder_read}, and only "
                    f"personal skills are shared there. {share_remedy(target.name)}"
                )
                continue
            readers = cross.get(folder) if skills else None
            if not readers:
                continue
            refusal = self.judge(self.ctx, package_info, readers)
            if refusal is not None and refusal.blocks:
                drop[target.name] = {folder}
                withheld.add(target.name)
                self.denied.setdefault(target.name, {})[key] = (
                    f"your team's {', '.join(sorted(readers))} reads {folder}, and org policy "
                    f"{refusal.rules}. To deploy it, ask your org to allow it there, or stop "
                    f"using {target.name} as a personal harness in this clone"
                )
                continue
            if refusal is not None:
                self.warned[(target.name, folder)] = refusal.rules
            entry = self.crossed.setdefault((target.name, folder), (set(), readers))
            entry[0].update(self._skill_names(plan, package_info) or {key})
        return withheld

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

    def _skill_names(self, plan, package_info) -> set[str]:
        """The skills *plan* deploys: its source plan's authorized skill roots, after the
        subset filter and shadowing (#6909), never every skill the package ships."""
        if self.skill is None or package_info is None:
            return set()
        source = getattr(plan, "source_plan", None)
        chosen = self.skill.selected_skill_sources(package_info)
        if source is None:
            roots = set(chosen.children) | {"."}
        else:
            roots = {Path(root).name or "." for root in source.skill_source_roots}
        names = {root for root in roots if root != "."}
        if "." in roots and chosen.native_root is not None:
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
        for (name, folder), rules in sorted(self.warned.items()):
            if (marker := f"cross-read-warned:{name}:{folder}") in said:
                continue
            said.add(marker)
            logger.warning(
                f"Your {name} skills in {folder} are written although org policy "
                f"(enforcement: warn) {rules}."
            )
        for name, packages in sorted(self.withheld.items()):
            if name in said:
                continue
            said.add(name)
            folders = sorted({root for roots in packages.values() for root in roots})
            logger.warning(
                f"Not deploying {', '.join(sorted(packages))} to your {name}: "
                f"{WITHHELD_SHARED_ROOT} ({', '.join(folders)}) and the team does not "
                f"deploy it there. {share_remedy(name)}"
            )
