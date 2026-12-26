"""Seed the tiered ref resolver's L0 cache from the lockfile.

Extracted from :mod:`apm_cli.install.phases.resolve` to keep that phase
module within its LOC budget (see ``tests/unit/install/test_architecture_invariants.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext


def seed_ref_resolver_from_lockfile(ctx: InstallContext) -> None:
    """Seed the tiered ref resolver's L0 cache from the lockfile.

    For every locked dep that records a concrete ``resolved_commit`` for a
    named ``resolved_ref`` (a branch or tag), inject ``ref -> commit`` into
    the dependency-scoped lock-seed cache BEFORE resolution runs. Any later
    ``resolve_git_reference()`` for that dependency and ref hits L0 and never
    fires the commits-API tier (L1) or a clone.

    This closes a gap the semver lockfile-replay path
    (``_maybe_resolve_git_semver``) does not cover: branch-pinned deps
    (e.g. ``#main``) and any dep whose lockfile entry lacks a
    ``resolved_tag`` re-resolve their ref over the network on every install
    even though the lockfile already holds the exact commit. Seeding makes
    those installs honour the lock with zero round-trips.

    Skipped when ``--update`` / ``--refresh`` is active (those modes
    intentionally re-resolve refs) or when no resolver / lockfile is present.
    Safe: the seeded SHA is the lockfile's own trust anchor; drift detection
    in ``download_callback`` still runs against the manifest ref, so a
    changed pin is still caught and re-resolved.

    Cache-key invariant: the locked dependency is reconstructed as a
    ``DependencyReference`` so its complete package identity, repository
    transport, and effective host provider match ``resolve()``. A sibling
    virtual package cannot inherit this seed; only fresh upstream answers
    are shared repository-wide.
    """
    from apm_cli.install.locked_skill_set import register_locked_roots

    register_locked_roots(ctx)  # recorded skill folders replay without a walk (#5990)
    seed_locked_refs(ctx)


def seed_locked_refs(ctx: InstallContext) -> None:
    """Seed each lock row's ``ref -> commit`` under the row's current key.

    Runs again after a partial install re-keys a re-spelled row (#7831), so
    integration resolves the new spelling to the same commit.
    """
    from apm_cli.deps.tiered_ref_resolver import ref_freshness_policy_for_install
    from apm_cli.models.dependency.replacement import build_replacement_index

    freshness_policy = ref_freshness_policy_for_install(ctx)
    if not freshness_policy.allows_lock_seed:
        return
    resolver = getattr(ctx, "ref_resolver", None)
    lockfile = ctx.existing_lockfile
    if resolver is None or lockfile is None:
        return
    seed = getattr(resolver, "seed", None)
    if not callable(seed):
        return
    package = getattr(ctx, "apm_package", None)
    rules = build_replacement_index(package.replace_rules or [] if package is not None else [])
    seeded = 0
    for locked in lockfile.get_all_dependencies():
        ref = getattr(locked, "resolved_ref", None)
        sha = getattr(locked, "resolved_commit", None)
        repo = getattr(locked, "repo_url", None)
        to_dependency_ref = getattr(locked, "to_dependency_ref", None)
        if not repo or not callable(to_dependency_ref):
            continue
        selected = to_dependency_ref()
        expected_rule = rules.lookup(selected.ownership_reference)
        stored_rule = selected.replacement.rule if selected.replacement is not None else None
        if expected_rule != stored_rule:
            continue
        if ref and sha and seed(selected.source_reference, ref, sha):
            seeded += 1
    if seeded and ctx.logger:
        ctx.logger.verbose_detail(
            f"[i] Seeded ref resolver from lockfile: {seeded} ref(s) (0 round-trips)"
        )
