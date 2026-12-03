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
        "profiles_applied": [],
        "has_manifest": (cwd / _MANIFEST).is_file() if ctx["cwd"] else None,
        "name": ctx["name"],
    }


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


def _collect(ctx: dict):
    """Run the producer with every cache and lockfile write suppressed."""
    from ..cache.paths import read_only_caches
    from ..deps.lockfile import suppress_lockfile_writes
    from ..lens import inventory

    with ExitStack() as stack:
        stack.enter_context(read_only_caches())
        stack.enter_context(suppress_lockfile_writes())
        return inventory.build(ctx)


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
    ctx = build_context(cwd=cwd, home=home, global_=global_, ci=ci, targets=targets, name=name)
    inv = _with_defaults(_collect(ctx), ctx, cwd, targets)

    match = render.match_name(inv, name) if name else None
    status = EXIT_NO_MATCH if match is not None and not match.found else EXIT_RENDERED
    if as_json:
        shown = render.filtered(inv, match) if match is not None else inv
        _emit_json(render.json(shown))
        return status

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
    )
    _emit_text(render.lines(inv, opts))
    return status


@click.command(name="list")
@click.argument("name", required=False)
@click.option(
    "--target",
    "-t",
    "targets",
    multiple=True,
    metavar="TARGET[,TARGET...]",
    help="Only show locations these harnesses read (one target adds the ORDER column).",
)
@click.option(
    "--global",
    "-g",
    "global_",
    is_flag=True,
    default=False,
    help="Read user and system scope only, ignoring the current directory.",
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
    "--verbose", "-v", is_flag=True, default=False, help="Show evidence and the sources read."
)
def list(name: str | None, targets: tuple[str, ...], global_: bool, fmt: str, verbose: bool):
    """List agent config on disk and its origin.

    Skills, agents, instructions, prompts, hooks, MCP servers and plugins,
    from APM and from the documented locations of every detected harness.
    Offline and read-only.

    \b
    Exit codes:
      0  rendered, whatever the item states ('apm audit --ci' is the gate)
      1  NAME was given and nothing matched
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
