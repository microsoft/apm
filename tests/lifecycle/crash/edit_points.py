"""Edit points: a user saves user-owned files at a named journaled phase (Law B, R9).

A kill point stops ``apm`` at a phase; an edit point lets the command go on after
an actor (the user) has written user-owned files at that phase: right before or
right after the first call of a ``*Journal`` phase, of the deferred lockfile
commit, or of a command's own apm.yml writer (the team set, the consent store).
The actor saves apm.yml, a file APM deployed (a kept file) and an MCP server entry
of its own. The command then succeeds, or faults on the scenario's injected failure
and rolls back. The law (``P-LAW-transaction.failed_command_keeps_concurrent_user_edit``):
the actor's save is durable whatever the command does, and a failed command
leaves every other path as it was before the command (the I7 reference is the
state before the command plus the actor's writes).

cost: one wrapped call per cell (the phase's first call); no timers, no polling.
"""

from __future__ import annotations

from dataclasses import dataclass

from tests.lifecycle.crash.kill_points import KILL_POINTS

# The deferred commit every lockfile writer ends with: apm.yml publishes with it.
DEFERRED_COMMIT = "apm_cli.deps.lockfile_write_authority:_commit"
# apm targets add/remove: the one team-set writer of apm.yml.
TEAM_SET_WRITE = "apm_cli.core.team_targets:publish_team_set"
# apm approve: the project consent store is apm.yml's executables block.
CONSENT_WRITE = "apm_cli.security.executables:write_project_executables"
# Export has a manifest-only commit and may leave reusable patch files on failure.
# test_keep_preserves_concurrent_save exercises both sides using the export fixture.
PATCH_WRITE = "apm_cli.commands._patch_publication:PatchPublication._commit_manifest"
# Scenarios that commit no lockfile: no injected commit failure reaches them.
NO_LOCKFILE_COMMIT = frozenset({"approve"})
_PUBLISH = "apm_cli.install.manifest_journal:ManifestJournal.publish"

# Every apm.yml or consent writer under src/apm_cli (a function that calls an apm.yml
# write primitive) declares the edit seam whose cells exercise a user's save against
# it. The architecture rule ``contracts-tests-edit-seam-writers`` fails on a writer
# missing here and on an entry that names no writer: a new writer declares a seam.
WRITER_SEAMS: dict[str, str] = {
    "apm_cli.commands._patch_publication:PatchPublication.publish": PATCH_WRITE,
    "apm_cli.commands.approve:_save_store": CONSENT_WRITE,
    # Uninstall's apm.yml edit is staged in a manifest journal and written with its
    # lockfile commit (#6966): its seam is the deferred commit.
    "apm_cli.commands.uninstall.manifest_commit:stage_manifest": DEFERRED_COMMIT,
    "apm_cli.commands.uninstall.manifest_commit:write_manifest": DEFERRED_COMMIT,
    # #6998: the team-set edit renders here and publishes through publish_team_set,
    # directly or with the lockfile commit when a removal migrates the lock.
    "apm_cli.core.team_targets:_render": TEAM_SET_WRITE,
    # update's revision pins are journaled and published at its deferred commit.
    "apm_cli.deps.revision_pins:apply_revision_pin_updates": DEFERRED_COMMIT,
    "apm_cli.install.manifest_helpers:_merge_packages_into_yml": _PUBLISH,
    "apm_cli.install.manifest_journal:journal_manifest_write": _PUBLISH,
    "apm_cli.install.manifest_journal:publish_journaled_manifest": _PUBLISH,
    "apm_cli.install.package_resolution:persist_dependency_list_if_changed": _PUBLISH,
    "apm_cli.install.package_resolution:persist_skill_selector_folders": _PUBLISH,
    "apm_cli.security.executables:write_project_executables": CONSENT_WRITE,
}
# Writers with no edit scenario yet, each with the reason. Shrinks; never a silent pass.
WRITER_GAPS: dict[str, str] = {
    "apm_cli.adopt.manifest_edit:write_manifest": "apm adopt has no edit scenario yet",
    "apm_cli.adopt.materialize:_record": "apm adopt has no edit scenario yet",
    "apm_cli.install.mcp.writer:add_mcp_to_apm_yml": "apm install --mcp has no edit scenario yet",
    "apm_cli.marketplace.subdir_migration:_write": (
        "the marketplace subdir migration has no edit scenario yet"
    ),
    "apm_cli.security.executables_support:write_allow_executables": (
        "no command calls it; only its unit tests do"
    ),
}


@dataclass(frozen=True)
class EditPoint:
    phase: str
    scenario: str


def _edit_points() -> dict[tuple[str, str], EditPoint]:
    points = [EditPoint(phase, kill.scenario) for phase, kill in KILL_POINTS.items()]
    # A deferred commit is a seam too: every lockfile writer ends with one.
    points += [
        EditPoint(DEFERRED_COMMIT, scenario)
        for scenario in ("install-package", "update-revision-pin", "uninstall", "targets-remove")
    ]
    # The writes of the commands without a journal phase of their own.
    points += [
        EditPoint(TEAM_SET_WRITE, "targets-remove"),
        EditPoint(CONSENT_WRITE, "approve"),
    ]
    return {(point.phase, point.scenario): point for point in points}


EDIT_POINTS: dict[tuple[str, str], EditPoint] = _edit_points()
SIDES = ("before", "after")
# The scenario's own end: it succeeds, or its lockfile commit fails and it rolls back.
OUTCOMES = ("succeeds", "faults")


def actor_text(point: EditPoint, side: str) -> str:
    """The actor's save, unique per cell so the oracle finds exactly this write."""
    return f"# the user's own save at {point.phase}:{side}\n"
