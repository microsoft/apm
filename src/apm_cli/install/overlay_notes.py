"""The personal overlay's transcript lines and kept renders (#5955, #6608, #6616).

What the overlay tells the developer about a personal harness (a withheld native
plugin, a stated override, personal changes, stageable files) and how a kept or
unteamed local file is recorded. Moved from ``overlay_withhold`` (#7128: install
module size budget); the overlay's decisions stay in ``harness_overlay``.
"""

from __future__ import annotations

from apm_cli.install.overlay_withhold import _record_hint


def name_native_withheld(ctx) -> None:
    """Name once each native plugin a personal harness does not receive (QL P2).

    A native plugin is turned on in its harness's shared settings file, which a
    personal harness never edits, so the package reaches only the team's
    harnesses; saying so keeps the omission from passing as a deploy.
    """
    personal = set(getattr(ctx, "personal_targets", ()) or ())
    plugins = getattr(ctx, "claude_native_plugins", None) or {}
    if not personal or not plugins or not getattr(ctx, "logger", None):
        return
    for key, plugin in sorted(plugins.items()):
        name = getattr(plugin, "name", None) or key
        for harness in sorted(personal & set(getattr(plugin, "harnesses", ()) or ())):
            _record_hint(
                ctx,
                f"Not deploying {name} to your {harness}: it is a native plugin, "
                f"turned on in {harness}'s shared settings file, which APM never edits "
                f"for one developer. Add {harness} to targets: in apm.yml to deploy it "
                f"for the team.",
            )


def name_stated_override(ctx, harnesses) -> None:
    """Name once a harness --target deploys outside the team set (T6): for this
    developer only, the flag never written to apm.yml or apm.lock.yaml (#6608 :634,
    QL F3). The clause is about the flag: a package argument still adds the package
    to both files (QL F-D)."""
    if harnesses and getattr(ctx, "logger", None):
        flag = f"--target {', '.join(harnesses)}"
        _record_hint(
            ctx,
            f"{flag} is outside this project's team targets: deployed for you only; "
            f"{flag} is not written to apm.yml or apm.lock.yaml.",
        )


def note_personal_changes(ctx, previous, current, deleted) -> None:
    """Count the personal files this run wrote (new or changed receipt bytes) or
    retired, so the install summary never calls such a run unchanged (QL F2)."""
    gone = getattr(ctx, "personal_missing", None) or frozenset()  # restored (C3d 2(b))
    written = sum(
        1
        for path, entry in current.items()
        if path not in previous or previous[path].sha256 != entry.sha256 or path in gone
    )
    record = getattr(getattr(ctx, "logger", None), "record_personal_changes", None)
    if record is not None and written + len(deleted):
        record(written + len(deleted))
    added = set(current) - set(previous)  # named by name_stageable_personal, once published
    ctx.personal_added = {*(getattr(ctx, "personal_added", ()) or ()), *added}


def name_stageable_personal(ctx) -> None:
    """Once this run's personal files are published, name each one git would still
    stage (#6608 C3d): a ``.gitignore`` negation outranks the exclude block, so such a
    path is never called ignored. One batched check-ignore; none without personal targets."""
    if not getattr(ctx, "personal_targets", ()) or not getattr(ctx, "logger", None):
        return
    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit
    from apm_cli.install.frozen_withdrawal import after_frozen_verdict

    def check() -> None:
        from apm_cli.install.overlay_ignore import (
            ignore_rules,
            published_negations,
            stageable_rule,
        )
        from apm_cli.install.overlay_state import (
            contained_file,
            load_receipt,
            name_shared_exclusion,
        )

        root = ctx.project_root
        personal = sorted(path for path in load_receipt(root) if contained_file(root, path))
        rules = published_negations(root, personal)  # one probe per run (#6608 C3d)
        if rules is not None:
            exposed = [p for p in personal if rules.get(p)]
        else:
            rules = ignore_rules(root, personal)
            exposed = [p for p in personal if rules is not None and stageable_rule(rules.get(p))]
        for path in exposed:
            source, line, pattern = (rules or {}).get(path) or ("", "", "")
            why = (
                f"{source}:{line}:{pattern} re-includes it"
                if pattern
                else "no ignore rule matches it or git tracks it"
            )
            ctx.logger.warning(f"{path} is not kept out of git: {why}, so git can stage it.")
        added = set(getattr(ctx, "personal_added", ()) or ()) - set(exposed)
        name_shared_exclusion(ctx, sorted(added))

    if not after_frozen_verdict(check):
        after_lockfile_commit(check)


def kept_render(ctx, conflict) -> str:
    """Record what this run renders at a promoted harness's kept edit, and return its
    path: the lock records the package as it is now, never the receipt's older render,
    so a teammate's --frozen replays it (#6608 8eW4)."""
    if conflict.planned is not None:
        from apm_cli.utils.content_hash import canonical_digest

        try:
            digest = canonical_digest(conflict.planned())  # the ledger's own digest
            ctx.promoted_render[conflict.path] = f"sha256:{digest}"
        except OSError:
            pass  # the receipt's digest stays; a teammate's --frozen names the mismatch
    return conflict.path


def unteamed_local(ctx, files: list, hashes: dict, ledger, prior_ledger, *, split=None):
    """The project's own .apm/ outputs under a declared-empty team (#6608 FRj1u).

    ``targets: []`` declares no team harness (req-mf-030): with no personal overlay to
    route them (a source archive outside git), a NEW root-local output deploys as
    declared but never enters apm.lock.yaml; a record the lock already held stays.
    Returns ``(files, hashes, ledger)``.
    """
    if getattr(ctx, "personal_targets", ()) or ledger is None:
        return files, hashes, ledger
    if split is None:  # *split* is the run's target split, read from the manifest here
        from apm_cli.install.harness_overlay import _run_split

        split = _run_split(ctx)
    if split is None or split.mode != "declared" or split.declared != ():
        return files, hashes, ledger
    locked = {r.locator.value for r in prior_ledger.records.values()} if prior_ledger else set()
    new = {r.locator.value for r in ledger.records.values()} - locked
    if not new:
        return files, hashes, ledger
    from dataclasses import replace

    records = {k: r for k, r in ledger.records.items() if r.locator.value not in new}
    return (
        [path for path in files if path not in new],
        {k: v for k, v in hashes.items() if k not in new},
        replace(ledger, records=records),
    )
