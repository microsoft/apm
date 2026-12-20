"""Local-bundle hooks whose plugin-root references cannot be rewritten (#6823).

The local-bundle route registers no plugin, so nothing sets
``${CLAUDE_PLUGIN_ROOT}`` for its hooks: the hook integrator rewrites each
reference to the copy of the script it deploys. A command with a reference that
names no file the bundle ships, or one without a path, would be written with the
variable unresolved. Those commands are skipped and named before integration;
the hooks whose rewrite succeeds are kept.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..integration.hook_command_paths import (
    iter_plugin_root_paths,
    normalize_quoted_plugin_root,
    plugin_root_relative_path,
    splice_references,
    unresolved_plugin_root_references,
)
from ..integration.hook_source_selection import resolve_plugin_root_hook_script
from ..utils.path_security import PathTraversalError
from ..utils.sealed_probe import read_package_text


def _rewritable(command: str, stage: Path) -> bool:
    """Whether every plugin-root reference in *command* names a file in *stage*."""
    command = normalize_quoted_plugin_root(command)
    matches = list(iter_plugin_root_paths(command))
    for match in matches:
        try:
            source = resolve_plugin_root_hook_script(stage, plugin_root_relative_path(match[1]))
        except PathTraversalError:
            return False
        if not source.is_file() or source.is_symlink():
            return False
    rest = splice_references(command, [(m.start(), m.end(), "") for m in matches])
    return not unresolved_plugin_root_references(rest)


def hook_command_rewritable(command: str, stage: Path) -> bool:
    """Whether the loose route can rewrite *command*'s plugin-root references (#6823)."""
    return _rewritable(command, stage)


def _missing_asset(command: str, stage: Path) -> str | None:
    """The first plugin-root script *command* runs that the bundle does not ship.

    A native plugin would not have it either, so declaring the bundle cannot help;
    ``None`` when every referenced script is shipped (the root is what is missing).
    """
    command = normalize_quoted_plugin_root(command)
    for match in iter_plugin_root_paths(command):
        relative = plugin_root_relative_path(match[1])
        try:
            source = resolve_plugin_root_hook_script(stage, relative)
        except PathTraversalError:
            return str(relative)
        # A shipped folder (`cd ${CLAUDE_PLUGIN_ROOT}/scripts`) is present: only the
        # root is missing, so the native route is the remedy, never a repack.
        if source.is_symlink() or not (source.is_file() or source.is_dir()):
            return str(relative)
    return None


def markdown_plugin_root_skip(
    rel: str, source: Path, fix: str, text: str | None = None
) -> str | None:
    """The skip line for a packed Markdown file whose frontmatter hook runs from
    ``${CLAUDE_PLUGIN_ROOT}``, or ``None`` (FU-6826a).

    The loose bundle route sets no plugin root and never rewrites Markdown, so such a
    file would deploy a hook that cannot run. *text* is the file as the deploy already
    read it: then nothing is read again (cost: no I/O; a YAML parse only when the
    frontmatter-hooks owner's prefilter cannot rule a ``hooks`` key out).
    """
    from ..security.frontmatter_hooks import text_may_declare_hooks

    if text is None:
        command = _frontmatter_plugin_root_command(source)
    elif not text_may_declare_hooks(text):
        return None
    else:
        command = _plugin_root_command_in(text)
    if command is None:
        return None
    return _masked_line(
        f"Skipped packed bundle file {_shown_name(rel)}: its frontmatter hook "
        f"'{_shown(command)}' runs from ${{CLAUDE_PLUGIN_ROOT}}, which "
        f"this install can neither set nor rewrite. {fix}"
    )


class MarkdownRootJudge:
    """:func:`markdown_plugin_root_skip` for one bundle install, once per packed file.

    Only a Claude plugin bundle's Markdown can name ``${CLAUDE_PLUGIN_ROOT}``; for any
    other bundle nothing is judged. The remedy renders for the scope that prints it.
    """

    def __init__(self, bundle_info: Any, *, user_scope: bool) -> None:
        from .bundle_route import FRONTMATTER_ROOT_FIX, folder_route_fix

        archive = bool(getattr(bundle_info, "is_archive", False))
        self._fix = (
            folder_route_fix(archive=archive, user_scope=True)
            if user_scope
            else FRONTMATTER_ROOT_FIX
        )
        claude = getattr(bundle_info, "format", None) == "claude-plugin"
        self._memo: dict[str, str | None] | None = {} if claude else None

    def skip(self, rel: str, source: Path, text: str | None) -> str | None:
        """The skip line for *rel*, judged on *text* when the deploy already read it."""
        if self._memo is None:
            return None
        if rel not in self._memo:
            self._memo[rel] = markdown_plugin_root_skip(rel, source, self._fix, text)
        return self._memo[rel]


def _frontmatter_plugin_root_command(source: Path) -> str | None:
    """The first frontmatter hook command of *source* that needs the plugin root.

    Frontmatter that cannot be read is the approval gate's to judge (it counts as
    declaring hooks), not this check's.
    """
    from ..utils.yaml_io import read_frontmatter_block

    try:
        block = read_frontmatter_block(source)
    except (OSError, UnicodeError):
        return None
    return _plugin_root_command_in(block)


def _plugin_root_command_in(text: str) -> str | None:
    """The first frontmatter hook command in Markdown *text* that needs the plugin root."""
    import yaml

    from ..hook_contract import walk_hook_commands
    from ..utils.yaml_io import loads_frontmatter

    try:
        metadata = loads_frontmatter(text).metadata
    except (UnicodeError, ValueError, yaml.YAMLError):
        return None
    if not isinstance(metadata, dict):
        return None
    # A key spelled in another case is hooks too (the frontmatter-hooks owner's rule).
    declared = [v for k, v in metadata.items() if isinstance(k, str) and k.casefold() == "hooks"]
    for declaration in (
        found
        for hooks in declared
        if isinstance(hooks, dict)
        for found in walk_hook_commands({"hooks": hooks})
    ):
        command = normalize_quoted_plugin_root(declaration.command)
        if next(iter_plugin_root_paths(command), None) or unresolved_plugin_root_references(
            command
        ):
            return declaration.command
    return None


def _hook_configs(stage: Path) -> list[Path]:
    """Every hook file the integrator selects from *stage*, after normalization (#6823).

    The integrator's own selector (``.apm/hooks/`` and ``hooks/``) plus a root
    ``hooks.json``, so a descriptor normalization materialized is filtered too.
    """
    from ..integration.hook_integrator import HookIntegrator

    found: list[Path] = []
    for path in [stage / "hooks.json", *HookIntegrator().find_hook_files(stage)]:
        if path.is_file() and not path.is_symlink() and path not in found:
            found.append(path)
    return found


def _unescape(segment: str) -> str:
    return segment.replace("~1", "/").replace("~0", "~")


def _drop_handlers(document: Any, pointers: list[str]) -> None:
    """Remove each handler at a JSON pointer, deepest and highest index first."""
    parsed = [[_unescape(part) for part in pointer.split("/")[1:]] for pointer in pointers]
    for parts in sorted(parsed, key=lambda parts: (-len(parts), -int(parts[-1]))):
        container = document
        for part in parts[:-1]:
            container = container[int(part)] if isinstance(container, list) else container[part]
        del container[int(parts[-1])]


def _warn(logger: Any, message: str) -> None:
    """Emit a skip line with every credential value in it masked (#6826 FfdD).

    The command is masked by :func:`_shown`; the event, file and bundle labels are
    not command text, so the whole line goes through :func:`_masked_line` too.
    """
    if logger is False:
        return
    message = _masked_line(message)
    if logger is None:
        from ..utils.console import _rich_warning

        _rich_warning(message)
        return
    logger.warning(message)


def _masked_line(message: str) -> str:
    """A whole skip line as printed: credential-shaped words and this run's credential
    values masked, labels and file names included (#6826)."""
    from ..utils.credential_rendering import (
        credential_env_values,
        mask_known_values,
        redact_secrets,
    )

    return mask_known_values(redact_secrets(message), credential_env_values(os.environ))


def _shown(command: str) -> str:
    """The skipped command as APM prints any hook command: values masked (#6868 FYebK)."""
    from ..hook_contract import display_hook_command
    from ..utils.credential_rendering import credential_env_values, mask_known_values

    # The display owner masks every value; this run's credential env values are
    # masked by value too, so a secret that survives shaping never prints.
    return mask_known_values(display_hook_command(command), credential_env_values(os.environ))


def _shown_name(name: object) -> str:
    """An event or file name as printed: printable ASCII only."""
    from ..utils.diagnostics import printable_ascii_text

    return printable_ascii_text(str(name))


def _unrewritable_handlers(document: Any, stage: Path) -> dict[str, tuple[str, str]]:
    """Each handler pointer whose command cannot be rewritten, with its event and command.

    Reads commands through the canonical walker and prints nothing; the caller names
    each skip through the hook display owner.
    """
    from ..hook_contract import walk_hook_commands

    doomed: dict[str, tuple[str, str]] = {}
    for declaration in walk_hook_commands(document):
        if not _rewritable(declaration.command, stage):
            handler = declaration.json_pointer.rsplit("/", 1)[0]
            doomed.setdefault(handler, (declaration.event, declaration.command))
    return doomed


def skip_unrewritable_hooks(stage: Path, bundle_arg: str, fix: str, logger: Any) -> None:
    """Drop each staged hook handler with a command the integrator could not rewrite.

    Every command field of every handler shape (wrapped or naked event maps, flat
    or nested handlers, shell-specific keys) is read through the canonical
    walker, ``hook_contract.walk_hook_commands``, in each file the integrator
    selects. *logger* ``False`` filters without naming (a preview the real
    install repeats).
    """
    # Normalization copies a source hook file under .apm/hooks/ (same file name, same
    # handler): it is dropped from both but named once. Separate files are each named.
    named: set[tuple[str, str, str, str]] = set()
    for config in _hook_configs(stage):
        try:
            data = json.loads(read_package_text(config))
        except (OSError, ValueError):
            continue  # the hook contract reports a malformed file itself
        doomed = _unrewritable_handlers(data, stage)
        for pointer, (event, command) in doomed.items():
            key = (event, command, config.name, pointer)
            if key in named:
                continue
            named.add(key)
            shown = _shown(command)
            hook = (
                f"Skipped hook command '{shown}' "
                f"({_shown_name(event)} in {_shown_name(config.name)}) from {bundle_arg}: "
            )
            missing = _missing_asset(command, stage)
            if missing is not None:
                # Declaring the bundle natively would not ship the script either. The
                # path is repeated only where the masked command already shows it: a
                # literal credential the command formatter hid never prints (#6826).
                path = _shown_name(missing)
                runs = f"it runs {path}" if path in shown else "it runs a script"
                _warn(
                    logger,
                    f"{hook}{runs} from ${{CLAUDE_PLUGIN_ROOT}}, "
                    "which the bundle does not ship. Get a bundle that includes it, or "
                    "ask its publisher to repack it.",
                )
                continue
            _warn(
                logger,
                f"{hook}it runs from "
                "${CLAUDE_PLUGIN_ROOT}, which this install can neither set nor "
                f"rewrite to a script it deploys. {fix}",
            )
        if doomed:
            _drop_handlers(data, list(doomed))
            config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
