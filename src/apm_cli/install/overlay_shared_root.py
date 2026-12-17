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

    def __init__(self, ctx) -> None:
        self.personal = set(getattr(ctx, "personal_targets", ()) or ())
        self.team = {t.name for t in getattr(ctx, "targets", ()) or ()} - self.personal
        self.skill = (getattr(ctx, "integrators", None) or {}).get("skill")
        self.withheld: dict[str, dict[str, set[str]]] = {}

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
        if not drop:
            return plan
        for name, shared in drop.items():
            self.withheld.setdefault(name, {}).setdefault(key, set()).update(shared)
        selection = plan.target_selection
        kept = tuple(t for t in selection.targets if t.name not in drop)
        return replace(plan, target_selection=replace(selection, targets=kept))

    def name(self, ctx) -> None:
        """One warning per withheld personal harness and run (a re-plan never repeats it)."""
        from apm_cli.install.harness_overlay import WITHHELD_SHARED_ROOT

        logger = getattr(ctx, "logger", None)
        said = ctx.shared_root_named
        if not logger:
            return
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
