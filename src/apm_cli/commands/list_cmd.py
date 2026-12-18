"""``apm list``: the offline inventory of agent configuration on disk.

Observation only: exits 0 whenever it renders, whatever the item states;
``apm audit --ci`` is the gate. Writes nothing, spawns nothing, opens no
socket. Scripts moved to ``apm run --list`` in 0.40.
"""

from __future__ import annotations

import json as _json
import os
import shutil
import sys
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

import click

# The Click command below is named ``list`` (the verb); never call the builtin here.

EXIT_RENDERED = 0
EXIT_NO_MATCH = 1
EXIT_USAGE = 2

_ALL_SCOPES = ("project", "user", "system")
_GLOBAL_SCOPES = ("user", "system")
_MANIFEST = "apm.yml"
_MANIFEST_READ_CAP = 1024 * 1024


def _split_targets(values: tuple[str, ...]) -> list[str]:
    targets: list[str] = []
    for value in values:
        for part in value.split(","):
            name = part.strip().lower()
            if name and name not in targets:
                targets.append(name)
    return targets


def _known_targets() -> frozenset[str]:
    """Target names the reader registry (or, before it lands, KNOWN_TARGETS) knows."""
    try:
        from ..lens.readers.records import READERS
    except ImportError:
        from ..integration.targets import KNOWN_TARGETS

        return frozenset(KNOWN_TARGETS)
    return frozenset(READERS)


def _scopes(global_: bool, ci: bool) -> tuple[list[str], list[dict]]:
    """Scopes to read and the ones skipped (report 2.2)."""
    if global_:
        return [*_GLOBAL_SCOPES], []
    if ci:
        return ["project"], [{"scope": scope, "reason": "ci"} for scope in _GLOBAL_SCOPES]
    return [*_ALL_SCOPES], []


def build_context(
    *, cwd: Path, home: Path, global_: bool, ci: bool, targets: list[str], name: str | None
) -> dict:
    """The ``lens.inventory.build`` input (delivery-plan addendum)."""
    scopes, scopes_not_read = _scopes(global_, ci)
    return {
        "cwd": None if global_ else str(cwd),
        "home": str(home),
        "scopes": scopes,
        "scopes_not_read": scopes_not_read,
        "harnesses": targets or None,
        "name": name,
        "ci": ci,
    }


def _context_defaults(ctx: dict, cwd: Path, targets: list[str]) -> dict:
    """Keys the renderer reads, filled when the producer leaves them out."""
    return {
        "roots": {"project": ctx["cwd"], "user": ctx["home"]},
        "scopes": ctx["scopes"],
        "scopes_not_read": ctx["scopes_not_read"],
        "harnesses": [],
        "skipped": [],
        "target": targets[0] if len(targets) == 1 else None,
        "targets": [*targets],
        "profiles_applied": [],
        "has_manifest": (cwd / _MANIFEST).is_file() if ctx["cwd"] else None,
        "name": ctx["name"],
    }


def _is_folder_arg(name: str | None, cwd: Path) -> bool:
    """Recognize explicit path spellings and existing relative directories."""
    if not name:
        return False
    if name.startswith(("~", ".", "/", os.sep)) or os.path.isabs(name):
        return True
    return ("/" in name or os.sep in name) and (cwd / name).is_dir()


def _folder_path(name: str, cwd: Path) -> str:
    expanded = os.path.expanduser(name)
    # realpath for matching against scanned copies (HOME may be reached through a link).
    return os.path.realpath(expanded if os.path.isabs(expanded) else os.path.join(cwd, expanded))


def harness_folders(
    targets: list[str], *, cwd: Path | None, home: Path | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(homes, folders)`` for ``-t``: each harness home plus the folders APM deploys to.

    Every name and folder comes from ``KNOWN_TARGETS``; nothing is read from disk.
    """
    from ..integration.targets import KNOWN_TARGETS

    homes: list[str] = []
    found: list[str] = []

    def add(path: Path) -> None:
        text = os.path.normpath(str(path))
        if text not in found:
            found.append(text)

    for name in targets:
        profile = KNOWN_TARGETS.get(name)
        if profile is None:
            continue
        if cwd is not None:
            for mapping in profile.primitives.values():
                add(cwd / (mapping.deploy_root or profile.root_dir) / mapping.subdir)
            for generated in profile.generated_files or ():
                add(cwd / profile.root_dir / generated)
        dynamic = profile.user_root_resolver is not None
        user = None if home is None or dynamic else profile.for_scope(user_scope=True)
        if user is not None:
            root = home / user.root_dir
            homes.append(os.path.normpath(str(root)))
            add(root)
            for mapping in user.primitives.values():
                add(home / (mapping.deploy_root or user.root_dir) / mapping.subdir)
    return tuple(homes), tuple(found)


def _script_count(cwd: Path) -> int:
    """Number of scripts in ``./apm.yml`` (0 when absent or unreadable)."""
    path = cwd / _MANIFEST
    try:
        if not path.is_file() or path.stat().st_size > _MANIFEST_READ_CAP:
            return 0
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return 0
    import yaml

    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError:
        return 0
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return len(scripts) if isinstance(scripts, dict) else 0


def scripts_moved_notice(count: int) -> str:
    noun = "script" if count == 1 else "scripts"
    return f"[i] Scripts moved: 'apm run --list' shows the {count} {noun} in apm.yml."


def _read_only(produce):
    """Run *produce* with every cache and lockfile write suppressed."""
    from ..cache.paths import read_only_caches
    from ..deps.lockfile import suppress_lockfile_writes

    with ExitStack() as stack:
        stack.enter_context(read_only_caches())
        stack.enter_context(suppress_lockfile_writes())
        return produce()


def _collect(ctx: dict):
    """Run the producer with every cache and lockfile write suppressed."""
    from ..lens import inventory

    return _read_only(lambda: inventory.build(ctx))


def _plugin_roots(inv, opts, targets: list[str]) -> tuple:
    """NAME / FOLDER text only: the native plugin roots note (never changes the exit)."""
    from ..lens import plugin_roots, render

    try:
        if opts.folder:
            # No shown rows still selects roots under the folder (a native-only root).
            _, shown, _ = render.folder_copies(inv, opts)
            return _read_only(
                lambda: plugin_roots.for_folder(inv, shown, opts.folder, harnesses=targets)
            )
        if opts.name:
            # Lock records are matched apart from the copies: a native-only
            # record with no settings entry and no cache still gets its note.
            return _read_only(lambda: plugin_roots.for_name(inv, opts.name, harnesses=targets))
    except Exception:
        return ()  # the note is detail; it never turns a rendered list into an error
    return ()


def _with_defaults(inv, ctx: dict, cwd: Path, targets: list[str]):
    merged = _context_defaults(ctx, cwd, targets)
    merged.update({k: v for k, v in (inv.context or {}).items() if v is not None})
    return replace(inv, context=merged)


def _emit_text(rendered) -> None:
    from ..lens.render import plain

    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        click.echo(plain(rendered), nl=False)
        return
    from rich.text import Text

    from ..utils.console import new_console

    console = new_console(highlight=False)
    for line in rendered:
        text = Text()
        for segment, style in line:
            text.append(segment, style=style)
        text.rstrip()
        console.print(text, soft_wrap=True)


def _emit_json(doc: dict) -> None:
    click.echo(_json.dumps(doc, indent=2, ensure_ascii=True))


def _fail(message: str, as_json: bool, code: str = "internal-error") -> None:
    if as_json:
        from ..lens.render import error_json

        _emit_json(error_json(code, message))
    else:
        click.echo(f"[x] {message}", err=True)
    sys.exit(EXIT_USAGE)


def _run(name: str | None, targets: list[str], global_: bool, as_json: bool, verbose: bool) -> int:
    from ..lens import render
    from ..lens.ci_scope import is_ci

    cwd = Path.cwd()
    # Resolved like Path.cwd(), so ~ shortening works when HOME is a symlink.
    raw_home = os.path.expanduser("~")
    home = Path(os.path.realpath(raw_home))
    ci = is_ci()
    folder = _folder_path(name, cwd) if _is_folder_arg(name, cwd) else None
    name = None if folder else name
    # Text -t filters every copy by folder; JSON -t keeps the schema-1 reader selection.
    read_targets = targets if as_json else []
    ctx = build_context(cwd=cwd, home=home, global_=global_, ci=ci, targets=read_targets, name=name)
    inv = _with_defaults(_collect(ctx), ctx, cwd, targets)

    match = render.match_name(inv, name) if name else None
    status = EXIT_NO_MATCH if match is not None and not match.found else EXIT_RENDERED
    if as_json:
        shown = render.filtered(inv, match) if match is not None else inv
        if folder:
            shown = render.under_folder(shown, folder)
            status = EXIT_RENDERED if shown.items else EXIT_NO_MATCH
        _emit_json(render.json(shown))
        return status

    homes: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()
    if targets:
        scopes = ctx["scopes"]
        homes, folders = harness_folders(
            targets,
            cwd=cwd if "project" in scopes else None,
            home=home if "user" in scopes else None,
        )

    if name is None and not targets and not global_ and not verbose:
        scripts = _script_count(cwd)
        if scripts:
            # Transition notice for 0.40 and 0.41 only (CEO ruling Q1).
            click.echo(scripts_moved_notice(scripts), err=True)
    width = shutil.get_terminal_size().columns if sys.stdout.isatty() else None
    opts = render.RenderOptions(
        verbose=verbose,
        name=name,
        width=width,
        home=str(home),
        home_aliases=(raw_home,),
        ci=ci,
        target_folders=folders,
        harness_homes=homes,
        folder=folder,
    )
    if folder:
        _, shown, _ = render.folder_copies(inv, opts)
        status = EXIT_RENDERED if shown else EXIT_NO_MATCH
    opts = replace(opts, plugin_roots=_plugin_roots(inv, opts, targets))
    _emit_text(render.lines(inv, opts))
    return status


@click.command(name="list")
@click.argument("name", required=False, metavar="[NAME | FOLDER]")
@click.option(
    "--target",
    "-t",
    "targets",
    multiple=True,
    metavar="HARNESS",
    help="Everything under the harness home, plus the folders APM deploys to for it.",
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    default=False,
    help="Only your user folders (~), not this project.",
)
@click.option(
    "--format",
    "-f",
    "fmt",
    type=click.Choice(["text", "json"], case_sensitive=False),
    default="text",
    show_default=True,
    help="Output format; json is one document with schema_version.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    default=False,
    help="Add to each copy: its files compared with the other copies of its name.",
)
def list(name: str | None, targets: tuple[str, ...], global_: bool, fmt: str, verbose: bool):
    """List the agent config on this machine, grouped by folder.

    Skills, agents, instructions, MCP servers, hooks and plugins, in this
    project and in your user folders. Each row: name, kind, scope, status,
    and the APM package@pin it came from. Read-only and offline.

    \b
      apm list                    every copy, grouped by folder
      apm list genesis            every copy of one name, compared by content
      apm list ~/.copilot/skills  one folder, with the other copies of each
      apm list ~/.copilot         everything under a folder
      apm list -t copilot         everything under ~/.copilot, plus the
                                  folders APM deploys to for copilot
      apm list -f json            all of it as one JSON document

    \b
    Status: locked (files match APM's lock record), modified (edited
    since install), missing (in apm.yml, not on disk), untracked (no APM
    package for this path), edits not tracked (from an APM package, but
    APM did not record its files, so it cannot tell if they changed).

    \b
    Exit codes:
      0  rendered, whatever the states ('apm audit --ci' is the gate)
      1  NAME or FOLDER was given and nothing matched
      2  usage or internal error
    """
    as_json = fmt.lower() == "json"
    wanted = _split_targets(targets)
    unknown = sorted(set(wanted) - _known_targets())
    if unknown:
        _fail(
            f"Unknown target: {', '.join(unknown)} (see 'apm targets')",
            as_json,
            code="unknown-target",
        )
    try:
        status = _run(name, wanted, global_, as_json, verbose)
    except Exception as exc:
        _fail(f"Could not list agent config: {exc}", as_json)
    sys.exit(status)
