"""Version-range diamond selection for the BFS resolver (req-rs-001, #6797).

``ImmutableRequirements`` owns the decision (the pick, the forcing chain, the
re-selection rule); these steps apply it to one resolver pass: pin each diamond's
winner to its pick, build the pass's requirement owner, and run one more pass,
strictly lower, when a range found after selection excludes a selected release.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .immutable_requirements import ImmutableRequirementError, ImmutableRequirements, RangeRepick


def apply_range_picks(tree: Any, requirements: ImmutableRequirements, work_items) -> None:
    """Pin each version-range diamond's winner to the release every range admits.

    Only diamonds pay a tag listing (req-rs-001 clause 1): the winner fetches the
    pick and records the forcing chain's range, and the package's first node (the
    one the lock reads) names that chain's parent as resolved_by.
    """
    for node, dep_ref, _parent, _is_dev in work_items:
        if dep_ref.ref_kind != "semver":
            continue
        key = dep_ref.get_unique_key()
        try:
            pick = requirements.pick(key)
        except ImmutableRequirementError:
            continue  # an empty intersection fails closed at the final range check
        if pick is None:
            continue
        first = tree.get_node(key)
        targets = (dep_ref, node.dependency_ref, first.dependency_ref if first else dep_ref)
        # A root-declared row keeps its own range and no resolved_by (0.1.101).
        root_row = first is None or first.parent is None
        unique = tuple({id(ref): ref for ref in targets}.values())
        for target in unique:
            target.range_pick = pick.version
            target.range_tag, target.range_sha = pick.tag, pick.sha or None
            target.range_constraint = requirements.root_range(key) if root_row else pick.constraint
            target.range_parent = None if root_row else pick.parent
        requirements.pinned(key, unique, root_row)


def reselection_state(resolver: Any, root_package: Any, reselect: tuple[dict, dict] | None) -> dict:
    """One pass's re-selection inputs for ``ImmutableRequirements``: an earlier pass's
    picks and ranges, and the install's one tag listing per package."""
    if reselect is None:
        # A download rewrites a root range to its tag in place; a re-selection
        # pass starts again from the declared ranges. Tags list once per install.
        resolver._root_refs = [(d, d.reference) for d in root_package.get_apm_dependencies()]
        resolver._range_releases = {}
    return {
        "forced": reselect[0] if reselect else None,
        "carried": reselect[1] if reselect else None,
        "releases": resolver._range_releases,
    }


class _Restart:
    """A pass that must re-select: the outermost ``ranges_hold`` runs the next pass."""

    def __init__(self, reselect: tuple[dict, dict]) -> None:
        self.reselect = reselect


def ranges_hold(
    resolver: Any,
    tree: Any,
    requirements: ImmutableRequirements,
    winner_ids: dict[str, str],
    rerun: tuple[Path, Any, tuple[dict, dict] | None],
) -> Any:
    """``None`` when every selected release satisfies every range seen; else the
    finished tree: a recorded conflict, or more passes that select a package a later
    range excluded again, strictly lower each time (F1'). The passes run in a loop,
    never nested, bounded by the candidate tag count (Copilot range_selection:86)."""
    root_apm_yml, root_package, reselect = rerun
    try:
        requirements.require_ranges(winner_ids)
    except RangeRepick as repick:
        for dep, reference in getattr(resolver, "_root_refs", ()):
            dep.reference = reference
        requirements.restore_declared()
        forced = {**(reselect[0] if reselect else {}), repick.key: repick.pick}
        resolver._repick_keys = set(forced)
        with resolver._download_lock:
            resolver._downloaded_packages.clear()
            # A failed fetch belongs to its pass: the next pass re-fetches every edge it
            # still reaches, so a discarded edge's failure fails nothing (Copilot :121).
            retire = getattr(resolver, "retire_pass", None)
            if retire is not None:
                retire()
            # So does an over-depth chain: the next pass re-walks what it still reaches.
            getattr(resolver, "depth_limit_chains", []).clear()  # Copilot :88
            # So does a remote path refusal: only one the surviving pass reaches refuses.
            getattr(resolver, "_rejected_remote_local_keys", set()).clear()  # Copilot :97
            getattr(resolver, "_remote_local_refusals", []).clear()  # and its notice (:99)
            # So does the update scope an abandoned release expanded (Copilot :90). Reset
            # in place: the install's download callback holds this same set (RC4 B).
            requested = getattr(resolver, "_requested_update_keys", None)
            if requested is not None:
                resolver._update_keys.clear()
                resolver._update_keys.update(requested)
        restart = _Restart((forced, requirements.seen_ranges()))
        if getattr(resolver, "_restarting", False):
            return restart  # an inner pass: the outer loop runs the next one
        return _restart_passes(resolver, tree, root_apm_yml, root_package, restart)
    except ImmutableRequirementError as exc:
        tree.resolution_errors.append(str(exc))
        return tree
    requirements.finalize()
    return None


def _restart_passes(resolver: Any, tree: Any, root_apm_yml, root_package, restart) -> Any:
    """Run re-selection passes until one settles. Each re-pick is strictly lower, except
    one replay step-up per identity, so passes <= candidate tags + identities + 1."""
    resolver._restarting = True
    try:
        passes = 0
        while isinstance(restart, _Restart):
            listed = getattr(resolver, "_range_releases", {}) or {}
            bound = sum(len(tags) for tags in listed.values()) + len(listed) + 1
            passes += 1
            if passes > bound:
                tree.resolution_errors.append(
                    f"Cannot resolve version ranges: re-selection did not settle within "
                    f"{bound} passes (candidate tags plus one per package)."
                )
                return tree
            resolver.reselection_passes = passes
            restart = resolver.build_dependency_tree(
                root_apm_yml, root_package=root_package, _reselect=restart.reselect
            )
        return restart
    finally:
        resolver._restarting = False
