"""Target-aware source selection for deployable hook descriptors and bundles."""

import copy
import functools
import json
import logging
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from apm_cli.core.remediation import HOOK_PATH_ESCAPES_PACKAGE
from apm_cli.hook_contract import HOOK_COMMAND_KEYS, walk_hook_commands
from apm_cli.integration.hook_bundle import _hook_source_root, hook_bundle_deploys_json
from apm_cli.integration.hook_command_paths import (
    iter_plugin_root_paths,
    iter_relative_script_paths,
    normalize_quoted_plugin_root,
    plugin_root_relative_path,
    splice_references,
)
from apm_cli.integration.hook_file_routing import (
    configured_hook_file_selection,
    hook_package_label,
    legacy_routing_widening,
    raise_for_legacy_routing,
)
from apm_cli.integration.hook_native_formats import require_claude_native_events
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
            lambda path: _parse_hook_json(path, logger=_LOG),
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


# Interpreters, versioned or not (python3.12, node22), whose first operand is
# the script they run; ``source`` and ``.`` read their operand as a script.
_SCRIPT_INTERPRETER = re.compile(
    r"(?:bash|bun|deno|node|nodejs|perl|powershell|pwsh|python|ruby|sh|zsh)[0-9.]*|source|\."
)
# Wrappers that run the next word as the program (``uv run`` is handled with them).
_COMMAND_WRAPPERS = frozenset(("command", "env", "exec", "nice", "nohup", "sudo", "time"))
# A program word with one of these suffixes is a script run directly (``/opt/x.sh``).
_SCRIPT_SUFFIXES = frozenset(
    {
        ".bash",
        ".bat",
        ".cjs",
        ".cmd",
        ".js",
        ".mjs",
        ".pl",
        ".ps1",
        ".py",
        ".rb",
        ".sh",
        ".ts",
        ".zsh",
    }
)
# Shell list, pipeline and substitution boundaries: each segment runs its own program.
_COMMAND_SEGMENT = re.compile(r"\|\||&&|\$\(|[;&|()`\r\n]")
# A home-relative path lives outside every package (``~/x.py``, ``$HOME/x.py``).
_HOME_RELATIVE = re.compile(r"(?:~|\$HOME|\$\{HOME\})(?:[\\/]|$)")
# (package root, event, reference) already announced; installs render each entry per target.
_REFUSED_NOTICES: set[tuple[str, str, str, str]] = set()


def _program_name(word: str) -> str:
    """Return a command word's lower-case program name without a Windows suffix."""
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[: -len(".exe")] if name.endswith(".exe") else name


def _outside_path(word: str) -> bool:
    """Return whether a script word names a path outside any package."""
    return is_anchored_path(word) or _HOME_RELATIVE.match(word) is not None


def _program_index(words: list[str]) -> int:
    """Skip wrappers (``sudo``, ``nohup``, ``uv run``), their flags and env assignments."""
    index = 0
    while index < len(words):
        name = _program_name(words[index])
        if name == "uv" and words[index + 1 : index + 2] == ["run"]:
            index += 2
        elif name in _COMMAND_WRAPPERS:
            index += 1
        else:
            return index
        while index < len(words) and ("=" in words[index] or words[index].startswith("-")):
            index += 1
    return index


def _segment_script_path(segment: str) -> str | None:
    """Return the outside script one command segment runs, if any.

    The script is an interpreter's first operand, or a program word that names
    a script file. Other program words (``/usr/bin/env``) and later arguments
    (``> /tmp/log``) are command text, never script paths.
    """
    words = [word.strip("\"'") for word in segment.split()]
    index = _program_index(words)
    if index >= len(words):
        return None
    program = words[index]
    if not _SCRIPT_INTERPRETER.fullmatch(_program_name(program)):
        suffix = PurePosixPath(program.replace("\\", "/")).suffix.lower()
        return program if suffix in _SCRIPT_SUFFIXES and _outside_path(program) else None
    for word in words[index + 1 :]:
        if not word.startswith("-"):
            return word if _outside_path(word) else None
    return None


def _anchored_script_path(command: str) -> str | None:
    """Return the first anchored script any segment of *command* runs."""
    for segment in _COMMAND_SEGMENT.split(command):
        script = _segment_script_path(segment)
        if script is not None:
            return script
    return None


@functools.lru_cache(maxsize=4096)
def escaping_hook_reference(
    command: str,
    package_path: Path,
    hook_file_dir: Path | None,
) -> str | None:
    """Return the first script path in *command* that resolves outside the package.

    A plugin-root or ``./`` reference escapes through ``..``, a drive anchor or
    a link (containment resolves links); the script a command segment runs
    (an interpreter's operand, or a script file run directly) escapes when it
    is anchored or home-relative. Every ``&&``, ``||``, ``;``, ``|``, newline,
    ``$(...)`` or backtick segment counts. ``None`` means every script path is
    contained. Verdicts are memoized: one install renders each entry once per
    target, and package content does not change while it runs.
    """
    command = normalize_quoted_plugin_root(command)
    plugin_refs = list(iter_plugin_root_paths(command))
    for match in plugin_refs:
        try:
            resolve_plugin_root_hook_script(package_path, plugin_root_relative_path(match.group(1)))
        except PathTraversalError:
            return match.group(0)
    remainder = splice_references(command, [(*match.span(), "") for match in plugin_refs])
    for match in iter_relative_script_paths(remainder):
        rel_path = match.group(1)[2:].replace("\\", "/")
        if resolve_relative_hook_script(package_path, hook_file_dir, rel_path) is None:
            return match.group(1)
    return _anchored_script_path(remainder)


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


def deployable_hook_document(
    data: dict,
    package_path: Path,
    hook_file_dir: Path | None,
    package_name: str,
) -> dict:
    """Return a copy of *data* without the entries whose script path escapes the package.

    Such an entry is never rendered for any target (#5565): it would run a
    file APM did not deploy. Each refusal is announced once per package,
    event and path; the package's other entries are unchanged.
    """
    document = copy.deepcopy(data)
    hooks = document.get("hooks")
    if not isinstance(hooks, dict):
        return document
    refused: set[tuple[str, ...]] = set()
    for declaration in walk_hook_commands(document):
        reference = escaping_hook_reference(declaration.command, package_path, hook_file_dir)
        if reference is None:
            continue
        refused.add(_pointer_tokens(declaration.json_pointer)[:-1])
        label, path = printable_ascii_text(package_name), printable_ascii_text(reference)
        event = printable_ascii_text(declaration.event)
        notice = (str(package_path), label, event, path)
        if notice not in _REFUSED_NOTICES:
            _REFUSED_NOTICES.add(notice)
            _rich_warning(
                f"Hook path escapes package '{label}': {path} ({event} entry not deployed). "
                f"{HOOK_PATH_ESCAPES_PACKAGE.sentence()}",
                symbol="warning",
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
        if escaping_hook_reference(declaration.command, package_path, hook_file_dir):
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
    try:
        with open(hook_file, encoding="utf-8") as file:
            data = json.load(file)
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
    except (json.JSONDecodeError, OSError):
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
