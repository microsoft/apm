"""``apm targets`` -- inspect and manage target resolution.

A Click *group* so future sub-commands (e.g. ``apm targets add``) can be
added without breaking the top-level ``apm targets`` invocation.

When invoked without a sub-command (``apm targets``), prints the resolved
target list for the current project.  When apm.yml declares ``targets:``,
each row's ``scope`` says whether it is a team target (apm.yml, recorded in
apm.lock.yaml) or a personal one (this developer's harness in this clone,
never in either file), and the table ends with a team line and a
"Personal (this clone)" line.  Listing reads only; it writes nothing.  Flags:

* ``--json``  -- machine-readable JSON output
* ``--all``   -- include *every* canonical target, marking inactive ones

No provenance line is emitted (convergence override).
"""

from __future__ import annotations

import json as _json
from pathlib import Path

import click

from apm_cli.core.scope import manifest_file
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


_PERSONAL_SECTION = "Personal (this clone)"
# The source of an empty personal choice when this clone's record cannot be read:
# install then withholds every personal write, so the listing shows none (#6608).
_UNREADABLE = "this clone's personal harness record is unreadable (see the warning)"


def _personal_choice(project_root: Path):
    """This clone's personal harnesses, read like install picks them; read-only (#5955).

    ``None`` when apm.yml declares no team set: without one nothing is personal.
    """
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.install import harness_overlay
    from apm_cli.models.apm_package import APMPackage, package_target_selection

    manifest = manifest_file(project_root)
    if not manifest.is_file():
        return None
    try:
        package = APMPackage.from_apm_yml(manifest)
        split = split_declared_targets(package_target_selection(package), None)
        if split.mode == "legacy":
            return None
        from apm_cli.install.overlay_state_file import name_unreadable, unreadable_state

        unreadable = unreadable_state(project_root)
        if unreadable is not None:
            name_unreadable(unreadable, warn=_warn_stderr)
            return harness_overlay.PersonalChoice((), _UNREADABLE)
        choice = harness_overlay.personal_choice(project_root)
        return harness_overlay.personal_targets(split, choice)
    except (OSError, ValueError):
        return None


def _warn_stderr(line: str) -> None:
    """One ``[!]`` on stderr, so ``--json`` output stays one JSON document."""
    from apm_cli.utils.console import _rich_warning

    _rich_warning(line, symbol="warning", err=True)


def _mark_scope(rows: list[dict], personal, source_of) -> list[str]:
    """Tag each row team, personal or ``None``; a personal row is active for this clone.

    Without a declared team set (*personal* is ``None``) no row is classified.
    Returns the team targets, in row order.
    """
    names = personal.harnesses if personal is not None else ()
    team: list[str] = []
    for row in rows:
        name = row["target"]  # architecture-authority-exempt: display-row
        if name in names:
            row.update(status="active", source=source_of(name), needs=None)
            row["scope"] = "personal"
        else:
            active = personal is not None and row["status"] == "active"
            row["scope"] = "team" if active else None
            if active:
                team.append(name)
    return team


def _echo_scopes(team: list[str], personal) -> None:
    """The table's two scope lines: the team's targets, then this developer's."""
    mine = personal.harnesses
    click.echo("")
    click.echo(f"  Team (apm.yml): {', '.join(team) or 'none'}")
    if mine:
        click.echo(
            f"  {_PERSONAL_SECTION}: {', '.join(mine)} -- {personal.source}; "
            "never in apm.yml or apm.lock.yaml"
        )
    elif personal.source == _UNREADABLE:
        click.echo(f"  {_PERSONAL_SECTION}: none -- {_UNREADABLE}")
    else:
        click.echo(
            f"  {_PERSONAL_SECTION}: none -- add one with `apm targets add <harness> --local`"
        )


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
    from apm_cli.core.errors import AmbiguousHarnessError, NoHarnessError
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

    # Try to resolve targets using the v2 algorithm.
    # On ambiguous-harness, show all detected signals (the user ran
    # ``apm targets`` precisely to see what's there).
    # On no-harness error, report empty active list.
    manifest_source: str | None = None
    try:
        # Same precedence as install: apm.yml targets win over detected signals (#3792).
        resolved = resolve_targets(project_root, yaml_targets=yaml_targets)
        active = resolved.targets
        if resolved.source in (APM_YML_FILENAME, RECORDED_TARGETS_SOURCE):
            manifest_source = resolved.source
    except AmbiguousHarnessError:
        signals = detect_signals(project_root)
        active = sorted({s.target for s in signals})
    except (NoHarnessError, click.UsageError):
        active = []
    except click.ClickException as exc:
        # A lockfile the recorded-target fallback must refuse: report it,
        # keep this read-only listing's exit code.
        from apm_cli.utils.console import _rich_warning

        _rich_warning(exc.message, symbol="warning", err=True)
        active = []

    # Hoist signal scan out of the per-row loop -- detect_signals walks the
    # whole signal whitelist on every call, so doing it inside _row turned a
    # 7-target render into 7x filesystem scans for no extra information.
    all_signals = detect_signals(project_root)
    personal = _personal_choice(project_root)
    personal_names = personal.harnesses if personal is not None else ()

    # Build per-target row data from canonical tables.
    def _active_source(name: str) -> str | None:
        if name in personal_names:
            return f"yours: {personal.source}"
        # Targets declared in apm.yml report the manifest, not a folder signal (#4210).
        if manifest_source is not None:
            return manifest_source
        return next((s.source for s in all_signals if s.target == name), None)

    def _row(name: str) -> dict:
        is_active = name in active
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
    rows += _extra_active_rows(
        [*active, *personal_names], rows, _active_source, with_meta=as_json and show_all
    )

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
        _mark_scope(rows, personal, _active_source)
        click.echo(_json.dumps(rows, indent=2))
        return

    team = _mark_scope(rows, personal, _active_source)
    # Table output. Inactive rows show 'needs <path>' so the recovery
    # path is self-documenting (convergence item 6).
    click.echo(f"  {'TARGET':<12} {'STATUS':<10} {'SOURCE':<40} {'DEPLOY DIR'}")
    click.echo(f"  {'-' * 12} {'-' * 10} {'-' * 40} {'-' * 10}")
    for row in rows:
        if row["status"] == "active":
            source_col = row["source"] or ""
        else:
            source_col = f"needs {row['needs']}" if row["needs"] else ""
        # architecture-authority-exempt: display-row
        click.echo(
            f"  {row['target']:<12} {row['status']:<10} {source_col:<40} {row['deploy_dir']}"
        )

    if personal is not None:
        _echo_scopes(team, personal)

    if not active:
        from apm_cli.utils.console import _rich_info

        click.echo("")
        _rich_info(
            "Create a harness config (e.g. CLAUDE.md, .cursor/, .github/copilot-instructions.md) "
            "or declare `targets:` in apm.yml.",
            symbol="info",
        )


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
        if action == "add":
            harnesses, unchanged = harness_overlay.add_personal_target(project_root, names)
            retired = None
        else:
            harnesses, unchanged, retired = harness_overlay.remove_personal_target(
                project_root, names
            )
    except (TargetResolutionError, click.UsageError, ValueError) as exc:
        _rich_error(str(exc))
        raise SystemExit(2) from exc
    except OverlayStateUnreadable as exc:  # never written over: it keeps its bytes
        _rich_error(unreadable_line(exc))
        raise SystemExit(2) from exc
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
        _rich_info("Saved for this clone; the next install deploys to them")


def _edit_team_targets(action: str, names: tuple[str, ...]) -> None:
    from apm_cli.core.errors import TargetResolutionError
    from apm_cli.core.team_targets import (
        LastTeamTargetError,
        add_team_target,
        remove_team_target,
    )
    from apm_cli.utils.console import _rich_error, _rich_success

    if not names:
        _rich_error(f"No harnesses named: name at least one to {action}, for example cursor")
        raise SystemExit(2)
    edit = add_team_target if action == "add" else remove_team_target
    try:
        team, unchanged = edit(Path.cwd(), names)
    except LastTeamTargetError as exc:
        left = f"removing {exc} would leave" if exc.names else "this would leave"
        _rich_error(
            f"A team needs at least one harness: {left} apm.yml targets: empty. "
            "Add the harness the team uses instead before removing this one; a team "
            "harness deploys for everyone, so it cannot be turned off for one clone."
        )
        raise SystemExit(2) from exc
    except (TargetResolutionError, click.UsageError, ValueError) as exc:
        from apm_cli.core.command_logger import CommandLogger
        from apm_cli.install.target_hints import emit_disabled_experimental_target_hint

        _rich_error(str(exc))
        logger = CommandLogger(f"targets {action}")
        for name in names:
            emit_disabled_experimental_target_hint(name, (), logger, create_config=False)
        raise SystemExit(2) from exc
    except FileNotFoundError as exc:
        _rich_error(f"{exc}. Run this in a project with an apm.yml.")
        raise SystemExit(1) from exc
    from apm_cli.utils.console import _rich_info

    state = "already a team target" if action == "add" else "not a team target"
    for name in unchanged:
        _rich_info(f"{name} is {state}; apm.yml unchanged for it")
    _rich_success(f"Team targets in apm.yml: {', '.join(team)}")
