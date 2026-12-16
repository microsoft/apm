"""Target-aware source selection for deployable hook descriptors and bundles."""

import copy
import json
import logging
import os
import posixpath
import re
import stat
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from apm_cli.core.invocation_memo import invocation_memo
from apm_cli.core.remediation import (
    HOOK_PATH_ESCAPES_PACKAGE,
    HOOK_PLUGIN_ROOT_UNRESOLVED,
    HOOK_SCRIPT_SHELL_EXPANSION,
    HOOK_SCRIPT_UNVERIFIABLE,
)
from apm_cli.hook_contract import HOOK_COMMAND_KEYS, walk_hook_commands
from apm_cli.integration.hook_bundle import _hook_source_root, hook_bundle_deploys_json
from apm_cli.integration.hook_command_paths import (
    SINGLE_QUOTE_SAFE_HOOK_TARGETS,
    iter_plugin_root_paths,
    iter_relative_script_paths,
    normalize_quoted_plugin_root,
    plugin_root_relative_path,
    splice_references,
    unresolved_plugin_root_references,
)
from apm_cli.integration.hook_file_routing import (
    configured_hook_file_selection,
    hook_package_label,
    legacy_routing_widening,
    raise_for_legacy_routing,
)
from apm_cli.integration.hook_native_formats import require_claude_native_events
from apm_cli.integration.hook_script_operands import (
    CONTAINED_REFERENCE,
    AmbiguousCommand,
    is_rooted_outside,
    outside_script_path,
    strip_comments,
)
from apm_cli.utils.console import _rich_warning
from apm_cli.utils.diagnostics import printable_ascii_text
from apm_cli.utils.path_security import PathTraversalError, ensure_path_within, is_anchored_path
from apm_cli.utils.paths import portable_relpath

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class HookSourceSelection:
    """Authorized hook descriptors and bundle assets grouped by target."""

    descriptor_files: dict[str, frozenset[Path]]
    bundle_files: dict[str, frozenset[Path]]
    # Target -> package-relative files the retired filename convention hid.
    legacy_routing_conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def require_configured_routing(self, package_label: str) -> None:
        """Refuse deployment when removing filename routing would widen reach."""
        raise_for_legacy_routing(self.legacy_routing_conflicts, package_label)

    def require_deployable(
        self,
        package_info: Any,
        event_maps: dict[str, dict[str, str]],
    ) -> None:
        """Refuse retired-routing widening and Claude events without a native pair."""
        package_label = hook_package_label(package_info)
        self.require_configured_routing(package_label)
        require_claude_native_events(
            self.descriptors_for("claude"),
            partial(_parse_hook_json, logger=_LOG),
            event_maps,
            package_label,
        )

    def descriptors_for(self, target_name: str) -> list[Path]:
        """Return target-routed descriptors in stable path order."""
        return sorted(self.descriptor_files.get(target_name, frozenset()))

    def bundle_for(self, target_name: str) -> frozenset[Path]:
        """Return target-materialized bundle assets."""
        return self.bundle_files.get(target_name, frozenset())

    @property
    def files(self) -> frozenset[Path]:
        """Return the multi-target union of every selected source file."""
        return frozenset(
            path
            for selected in (*self.descriptor_files.values(), *self.bundle_files.values())
            for path in selected
        )


def _relative_hook_script_bases(
    package_path: Path,
    hook_file_dir: Path | None,
) -> list[Path]:
    """Return candidate bases for resolving a relative hook script path."""
    bases: list[Path] = []
    if hook_file_dir is not None:
        bases.append(hook_file_dir)
    if package_path not in bases:
        bases.append(package_path)
    return bases


def resolve_relative_hook_script(
    package_path: Path,
    hook_file_dir: Path | None,
    rel_path: str,
    *,
    lexical: bool = False,
) -> Path | None:
    """Resolve a relative hook script path without escaping the package.

    Installation copies the resolved file. Producers pass ``lexical=True`` to
    receive the unresolved path, including linked components, so they can
    reject symlinks as :func:`resolve_plugin_root_hook_script` allows. The
    lexical containment test is only a pre-filter; callers must still validate
    the returned path with a resolving containment check. ``None`` means the
    path escapes: an anchored path, an existing name resolving outside, or no
    contained base.
    """
    if is_anchored_path(rel_path):
        return None
    last_candidate: Path | None = None
    for base in _relative_hook_script_bases(package_path, hook_file_dir):
        if lexical:
            candidate = Path(os.path.normpath(base / rel_path))
            if not candidate.is_relative_to(package_path):
                continue
            found = candidate.is_file() or candidate.is_symlink()
        else:
            try:
                candidate = ensure_path_within(base / rel_path, package_path)
            except PathTraversalError:
                if os.path.lexists(base / rel_path):
                    return None  # an existing name that resolves outside (a link) decides
                continue
            found = candidate.is_file()
        last_candidate = candidate
        if found:
            return candidate
    return last_candidate


def resolve_plugin_root_hook_script(
    package_path: Path,
    rel_path: str,
    *,
    hook_file_dir: Path | None = None,
) -> Path:
    """Resolve a plugin-root resource, optionally accepting a producer hooks root.

    Installation keeps package-root semantics. Producers may supply the source
    descriptor directory for resources authored relative to that hooks root.
    Return the lexical path so callers can reject symlinked source components.
    """
    if is_anchored_path(rel_path):
        raise PathTraversalError(f"Hook path '{rel_path}' is anchored outside the package")
    candidate = package_path / rel_path
    resolved = ensure_path_within(candidate, package_path)
    if hook_file_dir is None:
        return resolved
    if candidate.exists() or candidate.is_symlink():
        return candidate
    fallback = hook_file_dir / rel_path
    ensure_path_within(fallback, package_path)
    return fallback if fallback.exists() or fallback.is_symlink() else candidate


@dataclass(frozen=True)
class ScriptRefusal:
    """Why a hook command is not deployed: its escaping script, or an unverifiable construct."""

    detail: str
    ambiguous: bool = False
    expands: bool = False  # a contained script name a shell would expand ($, backtick)


def _root_relative_escape(word: str) -> bool:
    """Return whether a bare relative word normalizes above the package root."""
    if word.startswith("./"):
        return False  # a ./ reference resolves from the hook directory first
    normalized = posixpath.normpath(word)
    return normalized == ".." or normalized.startswith("../")


def _refusal(command: str, package_path: Path, hook_file_dir: Path | None) -> ScriptRefusal | None:
    """Decide *command* without memoization (see :func:`refused_hook_script`)."""
    command = strip_comments(normalize_quoted_plugin_root(command))
    existing: list[tuple[int, int, str]] = []
    for match in iter_plugin_root_paths(command):
        try:
            source = resolve_plugin_root_hook_script(
                package_path, plugin_root_relative_path(match.group(1))
            )
        except PathTraversalError:
            return ScriptRefusal(match.group(0))
        if source.is_file():
            existing.append((*match.span(), CONTAINED_REFERENCE))
    for match in iter_relative_script_paths(command):
        rel_path = match.group(1)[2:].replace("\\", "/")
        source = resolve_relative_hook_script(package_path, hook_file_dir, rel_path)
        if source is None:
            return ScriptRefusal(match.group(1))
        if source.is_file() and not any(
            start <= match.start(1) < end for start, end, _ in existing
        ):
            existing.append((*match.span(1), CONTAINED_REFERENCE))
    # An existing contained file is a script path each target renders under its own
    # policy; anything else stays in place for the fail-closed parser to read.
    remainder = splice_references(command, existing)

    def outside(word: str) -> bool:
        if word == CONTAINED_REFERENCE:
            return False
        if is_rooted_outside(word):
            return True
        rel_path = word.replace("\\", "/")
        if _root_relative_escape(rel_path):
            return True
        return resolve_relative_hook_script(package_path, hook_file_dir, rel_path) is None

    try:
        script = outside_script_path(remainder, outside)
    except AmbiguousCommand as ambiguous:
        return ScriptRefusal(ambiguous.reason, ambiguous=True)
    return ScriptRefusal(script) if script is not None else None


_SHELL_EXPANSION = ("$", "`")


def _expanding_reference(command: str, *, quotable: bool) -> str | None:
    """Return a script reference holding ``$`` or a backtick that cannot be rendered literal.

    Claude rejects such a path itself (req-tg-010). On a target whose runner
    uses only bash, POSIX sh or PowerShell (SINGLE_QUOTE_SAFE_HOOK_TARGETS) an
    unquoted project-scope operand is rendered single-quoted, which every one of
    those shells keeps literal. Elsewhere (Codex runs cmd.exe on Windows; Kiro
    and Antigravity document no shell), for a program word, or when the
    reference is already quoted, the entry is skipped (#5613).
    """
    command = strip_comments(normalize_quoted_plugin_root(command))
    matches = [(match, match.group(0)) for match in iter_plugin_root_paths(command)]
    matches += [(match, match.group(1)) for match in iter_relative_script_paths(command)]
    for match, ref in matches:
        if not any(char in match.group(1) for char in _SHELL_EXPANSION):
            continue
        literal_operand = (
            quotable
            and "'" not in ref
            and not _inside_quotes(command, match.start())
            and not _command_word(command, match.start())
        )
        if not literal_operand:  # 'path' is literal in bash, sh and PowerShell
            return ref
    return None


def _inside_quotes(command: str, index: int) -> bool:
    """Whether *index* sits inside quotes, where an outer shell layer may expand it."""
    quote = ""
    position = 0
    while position < index:
        char = command[position]
        if char == "\\" and quote != "'":
            position += 2
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        position += 1
    return bool(quote)


def _command_word(command: str, start: int) -> bool:
    """Whether the word at *start* is a segment's program (not an operand).

    PowerShell evaluates a quoted program word as a string and runs nothing,
    while bash rejects ``& 'path'``: no single rendering runs in both (#5613).
    """
    prefix = re.sub(r"[ \t]+$", "", command[:start])
    return not prefix or prefix[-1] in ";|&\r\n("


def refused_hook_script(
    command: str,
    package_path: Path,
    hook_file_dir: Path | None,
) -> ScriptRefusal | None:
    """Return why *command* must not deploy, or ``None`` when every script is contained.

    A plugin-root or ``./`` reference escapes through ``..``, a drive anchor or
    a link (containment resolves links). The script a command segment runs (an
    interpreter's operand, or a script file run directly) escapes when it is
    anchored or home-relative, normalizes above the package root, or resolves
    outside the package as a ``./`` reference does. A command whose script path
    cannot be verified (command substitution, here-document, eval or source,
    escaped or unbalanced quotes, subshell, background job, unknown wrapper
    option) is refused as ambiguous. Verdicts are memoized per invocation.
    """
    memo = invocation_memo("hook_script_refusals")
    key = (command, package_path, hook_file_dir)
    if memo is not None and key in memo:
        return memo[key]
    verdict = _refusal(command, package_path, hook_file_dir)
    if memo is not None:
        memo[key] = verdict
    return verdict


def _pointer_tokens(pointer: str) -> tuple[str, ...]:
    """Decode an RFC 6901 pointer from the hook contract walker."""
    return tuple(token.replace("~1", "/").replace("~0", "~") for token in pointer.split("/")[1:])


def _without_refused(entries: list, event: str, refused: set[tuple[str, ...]]) -> list:
    """Drop refused handlers and the matcher groups that held only them."""
    kept: list = []
    for index, entry in enumerate(entries):
        entry_key = ("hooks", event, str(index))
        if entry_key in refused:
            continue
        nested = entry.get("hooks") if isinstance(entry, dict) else None
        if isinstance(nested, list):
            survivors = [
                handler
                for position, handler in enumerate(nested)
                if (*entry_key, "hooks", str(position)) not in refused
            ]
            if nested and not survivors and not HOOK_COMMAND_KEYS & entry.keys():
                continue
            entry["hooks"] = survivors
        kept.append(entry)
    return kept


def _announce_refusal(
    refusal: ScriptRefusal, package_path: Path, package_name: str, event: str, command: str
) -> None:
    """Warn once per invocation for each refused package, event and path."""
    label, detail = printable_ascii_text(package_name), printable_ascii_text(refusal.detail)
    event = printable_ascii_text(event)
    notices = invocation_memo("hook_refusal_notices")
    notice = (str(package_path), label, event, detail, refusal.ambiguous, refusal.expands)
    if notices is not None:
        if notice in notices:
            return
        notices[notice] = True
    if refusal.expands:
        message = (
            f"Hook script path in package '{label}' would be expanded by the shell: {detail} "
            f"({event} entry not deployed). {HOOK_SCRIPT_SHELL_EXPANSION.sentence()}"
        )
    elif refusal.ambiguous and (residual := _unresolved_root(command)):
        message = (
            f"Cannot verify the script path of package '{label}': {detail}. "
            f"Unresolved plugin-root reference {printable_ascii_text(residual)} "
            f"({event} entry not deployed). {HOOK_PLUGIN_ROOT_UNRESOLVED.sentence()}"
        )
    elif refusal.ambiguous:
        message = (
            f"Cannot verify the script path of package '{label}': {detail} "
            f"({event} entry not deployed). {HOOK_SCRIPT_UNVERIFIABLE.sentence()}"
        )
    else:
        message = (
            f"Hook path escapes package '{label}': {detail} ({event} entry not deployed). "
            f"{HOOK_PATH_ESCAPES_PACKAGE.sentence()}"
        )
    _rich_warning(message, symbol="warning")


def _unresolved_root(command: str) -> str | None:
    """Return the first plugin-root token the parser could not read, if any."""
    normalized = normalize_quoted_plugin_root(command)
    matched = [(*match.span(), "") for match in iter_plugin_root_paths(normalized)]
    residuals = unresolved_plugin_root_references(splice_references(normalized, matched))
    return residuals[0] if residuals else None


def deployable_hook_document(
    data: dict,
    package_path: Path,
    hook_file_dir: Path | None,
    package_name: str,
    target: str | None = None,
    deploy_root: Path | None = None,
) -> dict:
    """Return a copy of *data* without the entries whose script path escapes the package.

    Such an entry, or one whose script path cannot be verified, is never
    rendered for any target (#5565): it would run a file APM did not deploy.
    For every *target* but Claude (which rejects them itself, req-tg-010), an
    entry whose contained script name holds ``$`` or a backtick is skipped
    unless the target renders it single-quoted (#5613). Each refusal is announced once per invocation, package, event and
    path; the package's other entries are unchanged.
    """
    document = copy.deepcopy(data)
    hooks = document.get("hooks")
    if not isinstance(hooks, dict):
        return document
    refused: set[tuple[str, ...]] = set()
    for declaration in walk_hook_commands(document):
        refusal = refused_hook_script(declaration.command, package_path, hook_file_dir)
        if refusal is None and target != "claude":
            quotable = target in SINGLE_QUOTE_SAFE_HOOK_TARGETS and deploy_root is None
            expanding = _expanding_reference(declaration.command, quotable=quotable)
            refusal = ScriptRefusal(expanding, expands=True) if expanding else None
        if refusal is None:
            continue
        refused.add(_pointer_tokens(declaration.json_pointer)[:-1])
        _announce_refusal(
            refusal, package_path, package_name, declaration.event, declaration.command
        )
    for event in {tokens[1] for tokens in refused}:
        kept = _without_refused(hooks[event], event, refused)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    return document


def _referenced_hook_source_files(
    data: dict,
    package_path: Path,
    hook_file_dir: Path,
) -> set[Path]:
    """Resolve existing package files referenced by a parsed hook document."""
    source_files: set[Path] = set()
    for declaration in walk_hook_commands(data):
        if refused_hook_script(declaration.command, package_path, hook_file_dir):
            continue  # a refused entry brings no files
        command = normalize_quoted_plugin_root(declaration.command)
        for match in iter_plugin_root_paths(command):
            try:
                source_file = resolve_plugin_root_hook_script(
                    package_path,
                    plugin_root_relative_path(match.group(1)),
                )
            except PathTraversalError:
                continue
            if source_file.is_file():
                source_files.add(source_file)
        for match in iter_relative_script_paths(command):
            source_file = resolve_relative_hook_script(
                package_path,
                hook_file_dir,
                match.group(1)[2:].replace("\\", "/"),
            )
            if source_file is not None and source_file.is_file():
                source_files.add(source_file)
    return source_files


def _parse_hook_json(hook_file: Path, *, logger: logging.Logger) -> dict | None:
    """Parse a hook document, normalizing supported naked hook slices."""
    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()
    # A sealed member's verified bytes (#5838); a changed one raises the refusal.
    verified = None if registry is None else registry.read_sealed(hook_file)
    try:
        if verified is not None:
            data = json.loads(verified.decode("utf-8"))
        else:
            # Never blocks: a FIFO or device is refused on the opened descriptor (R138).
            flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
            descriptor = os.open(hook_file, flags)
            with os.fdopen(descriptor, "rb") as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    return None
                data = json.loads(file.read().decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if "hooks" not in data and data and all(isinstance(value, list) for value in data.values()):
            logger.debug(
                "Promoted naked-format hook file %s (top-level event keys: %s) to wrapped shape",
                hook_file,
                sorted(data.keys()),
            )
            data = {"hooks": data}
        if "hooks" in data and not isinstance(data["hooks"], dict):
            logger.warning(
                "Skipping malformed hook file %s: 'hooks' must be a dict, got %s",
                hook_file,
                type(data["hooks"]).__name__,
            )
            return None
        return data
    except (ValueError, OSError):
        return None


def select_hook_sources(
    package_path: Path,
    target_names: Iterable[str],
    *,
    hook_files: list[Path],
    parse_hook_json: Callable[[Path], dict | None],
    iter_bundle_files: Callable[..., list[Path]],
    merge_target_names: Iterable[str],
    known_descriptors: Iterable[Path] = (),
) -> HookSourceSelection:
    """Select descriptors and bundle assets for every supported target.

    Filenames never route: each supported target receives every descriptor.
    Targets where the retired filename convention selected fewer files are
    recorded so consumers fail closed instead of widening executable reach.
    *known_descriptors* are every hook document the package carries: one
    left out of *hook_files* (withheld by its approval) is still a document,
    never a bundle asset, as the approval pin treats it.
    """
    all_descriptors = set(hook_files) | set(known_descriptors)
    descriptors = configured_hook_file_selection(hook_files)
    conflicts: dict[str, tuple[str, ...]] = {}
    descriptors_by_target: dict[str, frozenset[Path]] = {}
    bundles_by_target: dict[str, frozenset[Path]] = {}
    parsed_hooks: dict[Path, dict | None] = {}
    supported_targets = {"copilot", "kiro", *merge_target_names}

    for target_name in dict.fromkeys(target_names):
        if target_name not in supported_targets:
            continue
        widened = legacy_routing_widening(hook_files, target_name, configured=descriptors)
        if widened:
            conflicts[target_name] = tuple(
                sorted(portable_relpath(path, package_path) for path in widened)
            )
        descriptors_by_target[target_name] = frozenset(descriptors)
        source_roots: set[Path] = set()
        for hook_file in descriptors:
            if hook_file not in parsed_hooks:
                parsed_hooks[hook_file] = parse_hook_json(hook_file)
            data = parsed_hooks[hook_file]
            if data is None:
                continue
            for source_file in _referenced_hook_source_files(
                data,
                package_path,
                hook_file.parent,
            ):
                source_roots.add(_hook_source_root(package_path, hook_file.parent, source_file))

        bundle_files: set[Path] = set()
        for source_root in sorted(source_roots):
            bundle_files.update(
                iter_bundle_files(
                    source_root,
                    descriptor_files=all_descriptors,
                    exclude_json_files=not hook_bundle_deploys_json(target_name),
                )
            )
        bundles_by_target[target_name] = frozenset(bundle_files)

    return HookSourceSelection(descriptors_by_target, bundles_by_target, conflicts)
