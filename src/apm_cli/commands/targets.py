"""``apm targets`` -- inspect and manage target resolution.

A Click *group* so future sub-commands (e.g. ``apm targets add``) can be
added without breaking the top-level ``apm targets`` invocation.

When invoked without a sub-command (``apm targets``), prints the resolved
target list for the current project.  Flags:

* ``--json``  -- machine-readable JSON output
* ``--all``   -- include *every* canonical target, marking inactive ones

No provenance line is emitted (convergence override).
"""

from __future__ import annotations

import json as _json
from collections.abc import Callable, Iterable
from pathlib import Path

import click

from apm_cli.core.scope import manifest_file
from apm_cli.deps.lockfile_write_authority import LockfileWriter, lockfile_writer
from apm_cli.install.helpers.gitattributes import keeps_generated_marking
from apm_cli.install.locking import serialized_lifecycle


def _manifest_targets(project_root: Path) -> list[str] | None:
    """Return the targets apm.yml restricts deployment to, read like install does."""
    from apm_cli.constants import APM_YML_FILENAME
    from apm_cli.models.apm_package import APMPackage, package_target_declaration

    manifest = manifest_file(project_root)
    if not manifest.is_file():
        return None
    try:
        declaration = package_target_declaration(APMPackage.from_apm_yml(manifest))
        if declaration.selection == "all":
            from apm_cli.core.target_catalog import expand_all

            # Singular ``target: all`` deploys the install set; restriction() folds it.
            return list(expand_all("install"))
        return declaration.restriction()
    except (OSError, ValueError) as exc:
        raise click.UsageError(f"Failed to read {APM_YML_FILENAME}: {exc}") from exc


def _deploy_destination(profile) -> str:
    """Where APM writes for *profile*, as the row shows it (#5819).

    A target whose deploy root is resolved at runtime (native storage such as
    the Copilot app's ``~/.copilot/data.db`` or the Cowork OneDrive folder)
    has only a placeholder ``root_dir``; its own resolver names the real
    destination, or ``n/a`` when that store is not on this machine.
    """
    resolver = profile.user_root_resolver
    if resolver is None:
        return f"{profile.root_dir}/"
    try:
        root = resolver()
    except Exception:
        return "n/a (cannot resolve)"
    if root is None:
        return "n/a (not found on this machine)"
    home = Path.home()
    if root == home or home in root.parents:
        return f"~/{root.relative_to(home).as_posix()}/".replace("~/./", "~/")
    return f"{root.as_posix()}/"


def _extra_active_rows(active, rows: list[dict], source_of, *, with_meta: bool) -> list[dict]:
    """Rows for active experimental targets the canonical table does not list (#5819)."""
    from apm_cli.core.target_catalog import TARGET_CAPABILITIES
    from apm_cli.core.target_detection import CANONICAL_DEPLOY_DIRS
    from apm_cli.integration.targets import KNOWN_TARGETS

    listed = {row["target"] for row in rows}  # architecture-authority-exempt: display-row
    extra = []
    for name in active:
        capability = TARGET_CAPABILITIES.get(name)
        if name in listed or capability is None or capability.experimental_flag is None:
            continue
        profile = KNOWN_TARGETS.get(name)
        row = {
            "target": name,
            "status": "active",
            "source": source_of(name),
            "deploy_dir": _deploy_destination(profile)
            if profile
            else CANONICAL_DEPLOY_DIRS.get(name, "?"),
            "needs": None,
        }
        if with_meta:
            row["meta_target"] = capability.meta_target
        extra.append(row)
    return extra


@click.group(
    invoke_without_command=True,
    help=(
        "Show resolved targets for the current project. "
        "If APM detects a target you don't intend (e.g. CLAUDE.md is documentation, "
        "not a Claude Code config), pin your targets explicitly in apm.yml."
    ),
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    help="Output as JSON instead of a table.",
)
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    default=False,
    help="Include explicit-only targets (e.g. agent-skills, grok-bot) in JSON output (excluded by default).",
)
@click.pass_context
def targets(ctx: click.Context, *, as_json: bool, show_all: bool) -> None:
    """Show resolved targets for the current project."""
    if ctx.invoked_subcommand is not None:
        return  # delegate to sub-command

    from apm_cli.constants import APM_YML_FILENAME
    from apm_cli.core.errors import NoHarnessError
    from apm_cli.core.target_detection import (
        CANONICAL_DEPLOY_DIRS,
        CANONICAL_SIGNAL,
        CANONICAL_TARGETS_ORDERED,
        RECORDED_TARGETS_SOURCE,
        detect_signals,
        resolve_targets,
    )

    project_root = Path.cwd()
    yaml_targets = _manifest_targets(project_root)
    # Explicit-only targets (agent-skills, grok-bot, ...) are never
    # auto-detected, so they are excluded from the apm targets table and
    # visible only in JSON output with --all (convergence item 13).

    # Resolve targets with the install algorithm; several detected harnesses
    # resolve to their union. On no-harness error, report an empty active list.
    manifest_source: str | None = None
    try:
        # Same precedence as install: apm.yml targets win over detected signals (#3792),
        # and targets: [] is a declared team of no harness, never auto-detected (req-mf-030).
        if yaml_targets == []:
            active, manifest_source = [], APM_YML_FILENAME
        else:
            resolved = resolve_targets(project_root, yaml_targets=yaml_targets)
            active = resolved.targets
            if resolved.source in (APM_YML_FILENAME, RECORDED_TARGETS_SOURCE):
                manifest_source = resolved.source
    except (NoHarnessError, click.UsageError):
        active = []
    except click.ClickException as exc:
        # A lockfile the recorded-target fallback must refuse: report it,
        # keep this read-only listing's exit code.
        from apm_cli.utils.console import _rich_warning

        _rich_warning(exc.message, symbol="warning", err=True)
        active = []

    personal = [name for name in _personal_harnesses(project_root) if name not in active]
    # Hoist signal scan out of the per-row loop -- detect_signals walks the
    # whole signal whitelist on every call, so doing it inside _row turned a
    # 7-target render into 7x filesystem scans for no extra information.
    all_signals = detect_signals(project_root)

    # Build per-target row data from canonical tables.
    def _active_source(name: str) -> str | None:
        # Targets declared in apm.yml report the manifest, not a folder signal (#4210).
        if manifest_source is not None:
            return manifest_source
        return next((s.source for s in all_signals if s.target == name), None)

    def _row(name: str) -> dict:
        is_active = name in active
        if name in personal:  # this clone's own harness, never a team target (D8)
            return {
                "target": name,
                "status": "personal",
                "source": _PERSONAL_SOURCE,
                "deploy_dir": CANONICAL_DEPLOY_DIRS.get(name, "?"),
                "needs": None,
            }
        active_source = _active_source(name)
        return {
            "target": name,
            "status": "active" if is_active else "inactive",
            "source": active_source if is_active else None,
            "deploy_dir": CANONICAL_DEPLOY_DIRS.get(name, "?"),
            "needs": None if is_active else CANONICAL_SIGNAL.get(name),
        }

    rows = [_row(name) for name in CANONICAL_TARGETS_ORDERED]
    # An enabled experimental target the project resolves as active is listed in
    # every view, as install deploys it (#5819).
    rows += _extra_active_rows(active, rows, _active_source, with_meta=as_json and show_all)

    if as_json:
        if show_all:
            # Surface stable explicit-only targets (never auto-detected, so
            # absent from the default table) only when explicitly requested.
            # The set, deploy roots and meta-target flag come from the catalog.
            from apm_cli.core.target_catalog import TARGET_CAPABILITIES
            from apm_cli.integration.targets import KNOWN_TARGETS

            shown = {row["target"] for row in rows}  # architecture-authority-exempt: display-row
            for name, capability in TARGET_CAPABILITIES.items():
                profile = KNOWN_TARGETS.get(name)
                if (
                    not capability.explicit_only
                    or capability.experimental_flag is not None
                    or profile is None
                    or name in shown
                ):
                    continue
                rows = [
                    *rows,
                    {
                        "target": name,
                        "status": "active" if name in active else "inactive",
                        "source": _active_source(name) if name in active else None,
                        "deploy_dir": f"{profile.root_dir}/",
                        "needs": None,
                        "meta_target": capability.meta_target,
                    },
                ]
        click.echo(_json.dumps(rows, indent=2))
        return

    # Table output. Inactive rows show 'needs <path>' so the recovery
    # path is self-documenting (convergence item 6).
    click.echo(f"  {'TARGET':<12} {'STATUS':<10} {'SOURCE':<40} {'DEPLOY DIR'}")
    click.echo(f"  {'-' * 12} {'-' * 10} {'-' * 40} {'-' * 10}")
    for row in rows:
        if row["status"] in ("active", "personal"):
            source_col = row["source"] or ""
        else:
            source_col = f"needs {row['needs']}" if row["needs"] else ""
        # architecture-authority-exempt: display-row
        click.echo(
            f"  {row['target']:<12} {row['status']:<10} {source_col:<40} {row['deploy_dir']}"
        )

    if not active and not personal:
        from apm_cli.utils.console import _rich_info

        click.echo("")
        _rich_info(
            "Create a harness config (e.g. CLAUDE.md, .cursor/, .github/copilot-instructions.md) "
            "or declare `targets:` in apm.yml.",
            symbol="info",
        )


_PERSONAL_SOURCE = "yours, in this clone (not in apm.yml)"


def _personal_harnesses(project_root: Path) -> list[str]:
    """This clone's personal harnesses: the saved choice and those with deployed files.

    Read-only, from the per-clone record; an unreadable record names nothing here
    (the next install names it once).
    """
    from apm_cli.install.overlay_choice import read_saved_choice
    from apm_cli.install.overlay_state import load_receipt
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    try:
        saved = read_saved_choice(project_root) or ()
        receipt = load_receipt(project_root)
    except OverlayStateUnreadable:
        return []
    deployed = {name for entry in receipt.values() for name in entry.consumers}
    return sorted({*saved, *deployed})


_LOCAL_HELP = (
    "Only for you, in this clone: never written to apm.yml or apm.lock.yaml, and kept out of git."
)


@targets.command("add", help="Add harnesses to the team's targets (apm.yml targets:).")
@click.argument("names", nargs=-1)
@click.option("--local", "local", is_flag=True, help=_LOCAL_HELP)
@serialized_lifecycle
def add(names: tuple[str, ...], local: bool) -> None:
    """Add harnesses to apm.yml ``targets:``, the team set the lockfile records."""
    if local:
        _edit_personal_targets("add", names)
        return
    _edit_team_targets("add", names)


@targets.command("remove", help="Remove harnesses from the team's targets (apm.yml targets:).")
@click.argument("names", nargs=-1)
@click.option("--local", "local", is_flag=True, help=_LOCAL_HELP)
@serialized_lifecycle
def remove(names: tuple[str, ...], local: bool) -> None:
    """Remove harnesses from apm.yml ``targets:``."""
    if local:
        _edit_personal_targets("remove", names)
        return
    _edit_team_targets("remove", names)


def _edit_personal_targets(action: str, names: tuple[str, ...]) -> None:
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.install import harness_overlay
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, unreadable_line
    from apm_cli.utils.console import _rich_error, _rich_info, _rich_success, _rich_warning

    if not names:
        _rich_error(f"Name the harness to {action} for yourself, for example cursor")
        raise SystemExit(2)
    project_root = Path.cwd()
    try:
        excluded: list[tuple[str, str]] = []
        if action == "add":
            harnesses, unchanged = harness_overlay.add_personal_target(
                project_root, names, excluded
            )
            retired = None
        else:
            harnesses, unchanged, retired = harness_overlay.remove_personal_target(
                project_root, names, excluded
            )
    except (TargetResolutionError, click.UsageError, ValueError) as exc:
        _rich_error(str(exc), symbol="error")
        raise SystemExit(2) from exc
    except OverlayStateUnreadable as exc:  # never written over: it keeps its bytes
        _rich_error(unreadable_line(exc), symbol="error")
        raise SystemExit(2) from exc
    for name, why in excluded:
        _rich_info(f"{name} from your config's default target is {why}; not saved for this clone")
    state = "already one of your harnesses" if action == "add" else "not one of your harnesses"
    for name in unchanged:
        _rich_info(f"{name} is {state}; nothing changed for it")
    if retired is not None and retired.deleted:
        _rich_info(f"Removed {len(retired.deleted)} file(s) APM wrote for you")
    from apm_cli.core.remediation import kept_note

    for path in retired.kept_edited if retired is not None else ():
        _rich_warning(
            kept_note(
                path,
                "you changed it after APM wrote it",
                "Delete it yourself if you no longer want it.",
            ),
            symbol="warning",
        )
    for line in retired.unknown_lines() if retired is not None else ():
        _rich_warning(line, symbol="warning")
    shown = ", ".join(harnesses) if harnesses else "none"
    _rich_success(f"Your harnesses in this clone: {shown} (not in apm.yml or apm.lock.yaml)")
    if action == "add":
        pronoun = "it" if len(harnesses) == 1 else "them"
        _rich_info(f"Saved for this clone; the next install deploys to {pronoun}")


def _warn_left_out(harnesses: list[str]) -> None:
    """Name the inferred team harnesses a first ``targets:`` leaves out (#7080)."""
    from apm_cli.core.remediation import TEAM_HARNESS_SHARE
    from apm_cli.utils.console import _rich_warning

    one = len(harnesses) == 1
    keep = TEAM_HARNESS_SHARE.bind(harnesses=" ".join(harnesses))
    _rich_warning(
        f"{', '.join(harnesses)} {'is an inferred team harness' if one else 'are inferred team harnesses'}"
        f" not named here, so {'it is' if one else 'they are'} no longer targeted and the next"
        f" install removes {'its' if one else 'their'} files. To keep {'it' if one else 'them'},"
        f" {keep.clause()}.",
        symbol="warning",
    )


def _edit_team_targets(action: str, names: tuple[str, ...]) -> None:
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.team_targets import (
        LastTeamTargetError,
        TeamSetChangedError,
        add_team_target,
        stage_team_target_removal,
        team_manifest_bytes,
    )
    from apm_cli.utils.console import _rich_error, _rich_success

    if not names:
        _rich_error(
            f"No harnesses named: name at least one to {action}, for example cursor",
            symbol="error",
        )
        raise SystemExit(2)
    original = team_manifest_bytes(Path.cwd())
    publish = None
    try:
        if action == "add":
            team, unchanged = add_team_target(Path.cwd(), names, left_out=_warn_left_out)
        else:
            team, unchanged, publish = stage_team_target_removal(Path.cwd(), names)
    except LastTeamTargetError as exc:
        _rich_error(
            "apm.yml declares no team targets, so there is nothing to remove. A team "
            "harness deploys for everyone, so it cannot be turned off for one clone. "
            "To change which harnesses the team uses, declare them under targets: in apm.yml.",
            symbol="error",
        )
        raise SystemExit(2) from exc
    except (TargetResolutionError, click.UsageError, ValueError) as exc:
        from apm_cli.core.command_logger import CommandLogger
        from apm_cli.install.target_hints import emit_disabled_experimental_target_hint

        _rich_error(str(exc), symbol="error")
        logger = CommandLogger(f"targets {action}")
        for name in names:
            emit_disabled_experimental_target_hint(name, (), logger, create_config=False)
        raise SystemExit(2) from exc
    except FileNotFoundError as exc:
        _rich_error(f"{exc}. Run this in a project with an apm.yml.", symbol="error")
        raise SystemExit(1) from exc
    from apm_cli.utils.console import _rich_info

    state = "already a team target" if action == "add" else "not a team target"
    for name in unchanged:
        _rich_info(f"{name} is {state}; apm.yml unchanged for it")
    staged = publish
    try:
        if action == "remove" and not team:
            from apm_cli.core.team_targets import requested_team_targets
            from apm_cli.install.empty_team import removal_migrates

            if removal_migrates(Path.cwd(), requested_team_targets(names), unchanged):
                _retire_team_outputs(names, original, publish)
                publish = None
        if publish is not None:
            publish()
    except TeamSetChangedError as exc:
        _rich_error(
            f"{exc}: your save is kept as is and nothing was removed. "
            f"Run 'apm targets remove {' '.join(names)}' again to remove them."
        )
        raise SystemExit(1) from exc
    if staged is not None and staged.kept_save:
        from apm_cli.core.remediation import kept_note

        _rich_info(
            kept_note(
                "your apm.yml changes",
                "they were saved while this command ran, so the removal was applied on top",
            )
        )
    if action == "remove":  # after any migration: a refused one put apm.yml back
        _release_personal(names, team)
    shown = ", ".join(team) if team else "none (the team commits no harness files)"
    _rich_success(f"Team targets in apm.yml: {shown}")


def _release_personal(names: tuple[str, ...], team: list[str]) -> None:
    """A harness the team dropped is this developer's own again, where they chose it.

    Keyed on the final team set, not this run's delta, so a rerun after a failed
    release still releases (release_team_held writes only on change)."""
    from apm_cli.core.team_targets import requested_team_targets
    from apm_cli.install.overlay_choice import release_team_held
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    dropped = [name for name in requested_team_targets(names) if name not in team]
    try:
        release_team_held(Path.cwd(), dropped)
    except OverlayStateUnreadable as error:  # an unreadable record keeps its bytes
        name_unreadable(error)


def _restore_issues(issues, project_root: Path) -> tuple[str, str]:
    """The files a failed restore left changed, and where their copies are kept."""
    from apm_cli.install.deploy_snapshot import RETAINED_COPIES_REASON
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.paths import portable_relpath

    left = [path for path, why in issues if why != RETAINED_COPIES_REASON]
    copies = [str(path) for path, why in issues if why == RETAINED_COPIES_REASON]
    named = ", ".join(
        printable_ascii_text(
            portable_relpath(path, project_root) if path.is_relative_to(project_root) else str(path)
        )
        for path in left
    )
    return named, printable_ascii_text(copies[0] if copies else "APM's install-snapshots folder")


def _put_manifest_back(original: bytes) -> bool:
    """Put apm.yml back after a failed removal, or keep a save made meanwhile and say so.

    Returns whether apm.yml holds its pre-command bytes again (a kept save is named once).
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.core.team_targets import restore_team_manifest
    from apm_cli.utils.console import _rich_warning

    if restore_team_manifest(Path.cwd(), original):
        return True
    _rich_warning(
        kept_note(
            "apm.yml",
            "it changed while this command ran, so it was not put back and your save is kept",
            "Check its targets: list before you run the removal again.",
        )
    )
    return False


# The migration retires the team's records, so the .gitattributes block follows them (G1 S5).
@keeps_generated_marking
@lockfile_writer(LockfileWriter.TARGETS)
def _retire_team_outputs(
    names: Iterable[str], original: bytes | None, publish: Callable[[], None] | None
) -> None:
    """The empty team's migration (req-mf-030 (d)): retire what the lockfile recorded.

    *publish* writes the edited apm.yml right before the lockfile commit (G8 C,
    #6966), so a kill before that commit leaves apm.yml as it was. A refusal puts
    apm.yml back (*original*), so the team set stays declared and rerunning this
    removal migrates it; ``apm install`` would not (req-mf-030 (c)).
    """
    from apm_cli.core.command_logger import CommandLogger
    from apm_cli.core.team_targets import requested_team_targets
    from apm_cli.deps.lockfile_write_authority import (
        forget_lockfile_companion,
        publish_with_lockfile,
    )
    from apm_cli.install.empty_team import HookRetirementError, retire_team_outputs
    from apm_cli.install.transaction import ApplyRestoreIncomplete
    from apm_cli.utils.console import _rich_error, _rich_info, _rich_warning
    from apm_cli.utils.diagnostics import DiagnosticCollector, printable_ascii_text

    diagnostics = DiagnosticCollector()
    if publish is not None:
        publish_with_lockfile(publish)
    try:
        deleted, kept, hook_files, kept_compiled = retire_team_outputs(
            Path.cwd(), diagnostics, CommandLogger("targets remove"), requested_team_targets(names)
        )
    except BaseException as exc:
        if publish is not None:
            forget_lockfile_companion(publish)
        # The migration journal already put every other file back (all or nothing).
        restored = original is None or _put_manifest_back(original)
        if not isinstance(exc, Exception):
            raise  # an interrupt stays an interrupt, with apm.yml put back
        again = " ".join(printable_ascii_text(name) for name in names)
        if isinstance(exc, ApplyRestoreIncomplete):
            # Only a complete restore may claim nothing changed: name what stayed changed.
            left, copies = _restore_issues(exc.issues, Path.cwd())
            fix = f"Put those files back from the pre-command copies in {copies}"
            reason = f"The migration failed and these files could not be put back: {left}"
        elif isinstance(exc, HookRetirementError):
            fix = "Fix the hook settings above"
            reason = str(exc)
        else:
            fix = "Fix the problem above"
            reason = (
                f"The migration failed ({printable_ascii_text(str(exc))}), so no team file "
                "was changed and apm.lock.yaml is unchanged"
            )
        _rich_error(
            f"{reason}, and apm.yml "
            f"{'keeps its team targets' if restored else 'keeps your save'}. "
            f"{fix}, then run: apm targets remove {again}",
            symbol="error",
        )
        raise SystemExit(1) from exc
    from apm_cli.deps.lockfile_write_authority import unless_lockfile_commits

    if publish is not None and not unless_lockfile_commits(
        lambda: forget_lockfile_companion(publish)
    ):
        forget_lockfile_companion(publish)  # nothing staged: no commit carries apm.yml
        publish()
    if original is not None:  # a failed lockfile commit puts apm.yml back too
        unless_lockfile_commits(lambda: _put_manifest_back(original))
    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit

    def report() -> None:  # only once the lockfile commit lands: a failed one put them back
        for path in hook_files:
            _rich_info(f"Disabled APM's hooks in {path}: no team harness uses them now")
        for path in deleted:
            _rich_info(f"Removed {path}: no team harness uses it now")

    after_lockfile_commit(report)
    from apm_cli.core.remediation import kept_note

    for path in kept:
        _rich_warning(
            kept_note(path, "it changed since APM deployed it", "Delete it, or keep it as yours.")
        )
    for path, why, next_step in kept_compiled:  # Law A: an edited or hand-written file stays
        _rich_warning(kept_note(path, why, next_step))
