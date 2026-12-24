"""Single owner of every executable-trust fingerprint (#3902).

An approval in ``apm.yml`` pins one executable item -- one MCP server or one
hook file -- to a SHA-256 digest of what actually runs. Lockfile evidence and
local-bundle grants hash through this module too, so APM has exactly one
hasher for trust decisions.

Digests are full-length ``sha256:<64 hex>``: the upstream author writes both
definitions, so the relevant attack is a collision, and truncation would make
one affordable. Prefixes are display-only and never matched.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

FINGERPRINT_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
DISPLAY_LENGTH = 8

KIND_MCP = "mcp"
KIND_HOOK = "hooks"
# hook_file_fingerprint reads the hook file itself unless the caller passes its read.
_READ: Any = object()

# Pinned definition fields of an MCP server. Changing this list re-gates every
# approval, so it is golden-tested rather than derived from ``to_dict``.
_MCP_FIELDS = (
    "transport",
    "command",
    "args",
    "env",
    "url",
    "headers",
    "cwd",
    "registry",
    "version",
    "package",
    "tools",
)


class UnfingerprintableError(ValueError):
    """A definition that cannot be hashed canonically; callers park it."""


def canonical_digest(payload: Any) -> str:
    """Return ``sha256:<64 hex>`` over the canonical JSON form of *payload*."""
    try:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except (TypeError, ValueError) as exc:
        raise UnfingerprintableError(f"definition is not canonical JSON: {exc}") from exc
    return "sha256:" + hashlib.sha256(encoded.encode("ascii")).hexdigest()


def is_fingerprint(value: object) -> bool:
    """Return whether *value* is a full-length fingerprint."""
    return isinstance(value, str) and FINGERPRINT_PATTERN.match(value) is not None


def short_fingerprint(value: str) -> str:
    """Return the display prefix of a fingerprint (never used for matching)."""
    return value.removeprefix("sha256:")[:DISPLAY_LENGTH]


def definition_fingerprint(kind: str, item: str, definition: Any) -> str:
    """Domain-separated fingerprint of one executable item's definition."""
    return canonical_digest({"v": 1, "kind": kind, "item": item, "def": definition})


def mcp_definition(dependency: Any) -> dict[str, Any]:
    """Return the pinned definition fields of one MCP server declaration."""
    definition: dict[str, Any] = {}
    for name in _MCP_FIELDS:
        value = getattr(dependency, name, None)
        if value is not None or (name == "registry" and value is False):
            definition[name] = value
    if getattr(dependency, "has_enabled", False):
        definition["enabled"] = dependency.enabled
    extra = getattr(dependency, "extra", None)
    if extra:
        definition["extra"] = dict(extra)
    return definition


def mcp_definition_fingerprint(
    dependency: Any,
    *,
    registry_entry: dict[str, Any] | None = None,
) -> str:
    """Fingerprint the exact MCP declaration that deploys.

    A registry-resolved server also binds the resolved registry entry, because
    the command that runs comes from the registry, not from the overlay.
    """
    definition = mcp_definition(dependency)
    if registry_entry is not None:
        definition["registry_entry"] = registry_entry
    return definition_fingerprint(KIND_MCP, str(dependency.name), definition)


def hook_item_key(package_path: Path, hook_file: Path) -> str:
    """Return the publisher-relative POSIX key that names one hook file.

    A normalized ``.apm/hooks/`` byte copy is named by the publisher file it
    copies, so ``apm approve`` on the source tree and install on APM's
    normalized cache agree on the key (#3290).
    """
    from apm_cli.deps.plugin_parser import normalized_hook_source

    root = package_path.resolve()
    relative = hook_file.resolve().relative_to(root).as_posix()
    return normalized_hook_source(relative, root) or relative


def _bundle_key(package_path: Path, path: Path) -> str:
    """Publisher-relative key of a bundle file at its own (unresolved) location."""
    from apm_cli.deps.plugin_parser import normalized_hook_source

    relative = path.relative_to(package_path).as_posix()
    return normalized_hook_source(relative, package_path) or relative


def _pinned_bytes(path: Path) -> bytes:
    """A pinned member's bytes: the sealed copy when one is bound, else the file."""
    from apm_cli.utils.sealed_probe import verified_bytes

    data = verified_bytes(path)
    return path.read_bytes() if data is None else data


def _hook_pin_inputs(package_path: Path, hook_file: Path, data: Any) -> tuple[list, list, list]:
    """What a hook's pin binds besides its document: one enumeration for the
    fingerprint and for the seal of the bytes it is checked on (#6802).

    Returns the referenced scripts, the bundle files as ``(key, path)`` and the
    source root whose Node module type governs each script.
    """
    from apm_cli.integration.hook_bundle import (
        _hook_source_root,
        iter_deployable_hook_bundle_files,
    )
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_source_selection import _referenced_hook_source_files

    referenced = sorted(_referenced_hook_source_files(data, package_path, hook_file.parent))
    descriptors = {path.resolve() for path in HookIntegrator().find_hook_files(package_path)}
    script_roots = [_hook_source_root(package_path, hook_file.parent, s) for s in referenced]
    bundle: dict[str, tuple[str, Path]] = {}
    for root in sorted(set(script_roots)):
        for path in iter_deployable_hook_bundle_files(
            root,
            descriptor_files=descriptors,
            include_package_metadata=True,
            dereference_within=package_path,
        ):
            # Keyed by where the file deploys (a link's own name), as a copy
            # that dereferenced the link lays it out.
            key = _bundle_key(package_path, path)
            bundle[key] = (key, path)
    return referenced, [bundle[key] for key in sorted(bundle)], script_roots


def hook_pin_members(package_path: Path, hook_file: Path, data: Any) -> list[Path]:
    """Every file whose bytes a hook's pin binds: the document, its scripts, its
    bundle and each governing ``package.json`` (the module-type input)."""
    return _hook_pin_lookup(package_path, hook_file, data)[0]


def _hook_pin_lookup(
    package_path: Path, hook_file: Path, data: Any
) -> tuple[list[Path], list[Path], list[Path]]:
    """:func:`hook_pin_members`, plus the governing ``package.json`` files and the
    lookup levels passed as absent, all from one module-type lookup per script
    root (#6825 review): what a seal binds and what it records absent is one
    snapshot, so the pin check and the hook writer read the same metadata."""
    from apm_cli.integration.hook_bundle import module_type_lookup

    package_path = package_path.resolve()
    hook_file = hook_file.resolve()
    referenced, bundle, script_roots = _hook_pin_inputs(package_path, hook_file, data)
    governing: list[Path] = []
    absent: list[Path] = []
    for root in dict.fromkeys(script_roots):
        selected, passed = module_type_lookup(package_path, root)
        absent.extend(passed)
        if selected is not None:
            governing.append(selected)
    members = [hook_file, *referenced, *(path for _key, path in bundle), *governing]
    return list(dict.fromkeys(members)), governing, list(dict.fromkeys(absent))


def hook_file_fingerprint(package_path: Path, hook_file: Path, *, document: Any = _READ) -> str:
    """Fingerprint one hook file and the whole bundle that deploys with it.

    Binds the hook document, every script it references, every file the hook
    bundle copier deploys from those scripts' source roots (imported helpers,
    nested ``package.json`` and other assets) and the Node module type each
    root runs under, so a change to any byte that can run re-gates approval.
    Sibling hook documents stay out: each is pinned on its own. *document* is
    the parsed hook file when the caller already read it (``None`` when that
    read failed), so what an approval shows and what it pins are one read.
    Every byte is read through the seal first: a hook sealed for its write is
    judged on exactly the bytes that are written (#6802).
    """
    from apm_cli.integration.hook_bundle import _hook_module_type
    from apm_cli.integration.hook_source_selection import _parse_hook_json

    package_path = package_path.resolve()
    hook_file = hook_file.resolve()
    data = (
        _parse_hook_json(hook_file, logger=logging.getLogger(__name__))
        if document is _READ
        else document
    )
    if data is None:
        raise UnfingerprintableError(f"hook file {hook_file.name} is not a hook document")

    def _digest(path: Path, key: str | None = None) -> list[str]:
        key = key or hook_item_key(package_path, path)
        return [key, hashlib.sha256(_pinned_bytes(path)).hexdigest()]

    referenced, bundle, script_roots = _hook_pin_inputs(package_path, hook_file, data)
    return definition_fingerprint(
        KIND_HOOK,
        hook_item_key(package_path, hook_file),
        {
            "document": data,
            "scripts": [_digest(script) for script in referenced],
            "bundle": [_digest(path, key) for key, path in bundle],
            # Keyed by each script's publisher key: a root directory has no
            # normalized spelling, so source and normalized trees would differ.
            "module_types": [
                [hook_item_key(package_path, script), _hook_module_type(package_path, root)]
                for script, root in zip(referenced, script_roots, strict=True)
            ],
        },
    )


def _skill_members(package_path: Path, skill_file: Path) -> list[tuple[str, Path]]:
    """Every file a hooked skill's folder deploys, as ``(relative key, file to read)``.

    The set a materialized install deploys: version-control metadata (a ``.git``
    folder or a worktree's ``.git`` file) and the cache pin marker never deploy;
    a root skill (the package root) also skips APM's ``.apm/`` and
    ``apm_modules/``. A link to a file inside the package deploys as its
    target's bytes; a link that leaves the package, or to a folder, never deploys.
    """
    from apm_cli.install.cache_pin import MARKER_FILENAME
    from apm_cli.security.gate import is_vcs_metadata_name

    package_path = package_path.resolve()
    skill_dir = skill_file.resolve().parent
    root_skill = skill_dir == package_path
    members: list[tuple[str, Path]] = []
    for parent, directories, files in os.walk(skill_dir):
        directories[:] = sorted(
            name
            for name in directories
            if not is_vcs_metadata_name(name)
            and not os.path.islink(os.path.join(parent, name))
            and not (root_skill and parent == str(skill_dir) and name in (".apm", "apm_modules"))
        )
        for name in sorted(files):
            if is_vcs_metadata_name(name) or name == MARKER_FILENAME:
                continue
            path = Path(parent) / name
            target = path.resolve() if path.is_symlink() else path
            if not target.is_file() or not target.is_relative_to(package_path):
                continue
            members.append((path.relative_to(skill_dir).as_posix(), target))
    return members


def skill_hook_fingerprint(package_path: Path, skill_file: Path) -> str:
    """Fingerprint a ``SKILL.md`` whose frontmatter declares hooks, with its folder.

    The hooks run with the skill's own files (its scripts), so the pin binds
    the bytes of every file the skill folder deploys (:func:`_skill_members`):
    approval and install read the same set, and a changed byte re-gates it.
    """
    members = [
        [key, hashlib.sha256(_pinned_bytes(path)).hexdigest()]
        for key, path in _skill_members(package_path, skill_file)
    ]
    return definition_fingerprint(
        KIND_HOOK, hook_item_key(package_path.resolve(), skill_file), {"skill": members}
    )


def seal_skill_bundle(package_path: Path, skill_file: Path) -> None:
    """Read once every file a hooked skill's pin binds and serve those bytes for the run.

    The pin is then checked on, and the skill copied from, the same bytes (#6802).
    """
    from apm_cli.utils.sealed_files import bind_files

    files: dict[str, bytes] = {}
    skill_dir = skill_file.resolve().parent
    for key, target in _skill_members(package_path, skill_file):
        data = target.read_bytes()
        files.update({str(skill_dir / key): data, str(target): data})
    bind_files(files)


def seal_native_plugin(plugin_root: Path) -> None:
    """Read a native plugin's file set once and serve those bytes for the run (#6802).

    Its whole-plugin pin, the lock fingerprint and the staged copy are then all
    taken from these bytes, so the copy published is the content approved. The
    first seal of a root wins for the command (#6825 review): a later call never
    replaces the digests the trust question and the final verdict were judged on.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.utils.content_hash import native_plugin_files
    from apm_cli.utils.path_security import PathTraversalError
    from apm_cli.utils.sealed_files import bind_files

    snapshots = invocation_memo(_NATIVE_SNAPSHOTS)
    if snapshots is not None and _snapshot_key(plugin_root) in snapshots:
        return
    try:
        listed = native_plugin_files(plugin_root)
    except (OSError, PathTraversalError):
        if snapshots is not None:
            snapshots[_snapshot_key(plugin_root)] = None  # nothing verifiable was sealed
        return  # unlistable (a link, a missing root): the native admission refuses it
    files: dict[str, bytes] = {}
    sealed: dict[str, str] = {}
    for relative in listed:
        path = plugin_root / relative
        if path.is_symlink() or not path.is_file():
            continue  # never followed: the native admission refuses a linked plugin
        try:
            data = path.read_bytes()
        except OSError:
            # A member gone or unreadable mid-seal: nothing partial is bound, and the
            # admission refuses the plugin as unverifiable (#6825 review).
            if snapshots is not None:
                snapshots[_snapshot_key(plugin_root)] = None
            return
        files.update({str(path): data, str(path.resolve()): data})
        sealed[str(relative)] = hashlib.sha256(data).hexdigest()
    bind_files(files)
    if snapshots is not None:
        snapshots[_snapshot_key(plugin_root)] = sealed


_NATIVE_SNAPSHOTS = "native-plugin-seal-snapshots"


def _snapshot_key(plugin_root: Path) -> str:
    return str(Path(plugin_root).resolve())


def native_seal_members(plugin_root: Path) -> tuple[str, ...] | None:
    """The plugin-relative files sealed for *plugin_root* this command, or ``None``
    when it was not sealed (or nothing verifiable was): the set a copy publishes."""
    from apm_cli.core.invocation_memo import invocation_memo

    snapshots = invocation_memo(_NATIVE_SNAPSHOTS)
    sealed = None if snapshots is None else snapshots.get(_snapshot_key(plugin_root))
    return None if sealed is None else tuple(sorted(sealed))


_EXEC_TYPE_WALKS = "native-plugin-exec-type-walks"
# The open read-only pass of this context only: a worker thread, or another
# thread's install, never reuses a walk taken in it.
_READ_ONLY_PASS: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "apm_read_only_plugin_pass", default=None
)


@contextlib.contextmanager
def read_only_plugin_pass() -> Iterator[None]:
    """A pass that only reads plugin trees (the baseline audit checks): within it,
    one exec-type walk per plugin is shared by every consumer (PERF-EXEC-TYPE-MEMO).

    Each pass has its own token, so a walk from an earlier pass never answers in
    a later one. Usable as a decorator.
    """
    token = _READ_ONLY_PASS.set(object())
    try:
        yield
    finally:
        _READ_ONLY_PASS.reset(token)


def exec_type_walk_memo(plugin_root: Path) -> tuple[dict | None, Any]:
    """This pass's exec-type walk memo and *plugin_root*'s key in it, or
    ``(None, None)`` when the walk may not be reused (PERF-EXEC-TYPE-MEMO).

    Only a read-only pass reuses a walk: outside one, install may rewrite the
    tree, so every consumer walks it as before. The key binds the pass, the
    root's sealed content (every member's digest: a changed seal re-walks) and
    the root folder's identity (a root replaced by another folder re-walks). A
    root that cannot be stat'ed is walked every time.

    cost: one stat of the root, plus one resolve when some plugin is sealed.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    window = _READ_ONLY_PASS.get()
    memo = None if window is None else invocation_memo(_EXEC_TYPE_WALKS)
    if memo is None:
        return None, None
    try:
        stamp = os.stat(plugin_root)
    except OSError:
        return None, None
    snapshots = invocation_memo(_NATIVE_SNAPSHOTS)
    sealed = snapshots.get(_snapshot_key(plugin_root)) if snapshots else None
    seal = None if sealed is None else frozenset(sealed.items())
    root = os.path.normcase(os.path.abspath(os.fspath(plugin_root)))
    return memo, (root, stamp.st_dev, stamp.st_ino, seal, window)


@contextlib.contextmanager
def sealed_view(plugin_root: Path) -> Iterator[Path]:
    """*plugin_root* as its seal holds it: a private copy of the sealed bytes, else itself.

    The native type and reference checks read this view, so they judge the bytes
    the copy publishes, never a live tree changed (or swapped and restored) around
    them (#6825 review). A member the seal cannot verify raises the sealed-image
    refusal: the admission fails closed.

    cost: none for an unsealed root; otherwise one owner-only temporary copy of the
    sealed bytes, served from memory (no extra read), O(plugin bytes) written per
    sealed native admission.
    """
    members = native_seal_members(plugin_root)
    if members is None:
        yield Path(plugin_root)
        return
    from apm_cli.utils.sealed_files import changed_error
    from apm_cli.utils.sealed_probe import verified_bytes

    with tempfile.TemporaryDirectory(prefix="apm-sealed-view-") as folder:
        view = Path(folder)
        for relative in members:
            data = verified_bytes(Path(plugin_root) / relative)
            if data is None:
                raise changed_error(Path(plugin_root) / relative)
            target = view / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        yield view


def native_seal_changed(plugin_root: Path) -> str | None:
    """Why the live plugin tree no longer equals the snapshot sealed this command, or
    ``None`` when it does or nothing was sealed (#6802, #6825 FY0II).

    The trust checks classify the live tree while the copy publishes the sealed
    bytes; they agree only while every listed file still holds its sealed bytes.
    Each member is opened relative to the plugin root, never through a link and
    never blocking (#6825 review): a link, FIFO or folder swapped in after the
    listing is refused, and a refused read is a changed member.

    cost: none when nothing was sealed (planning, gate off); otherwise one listing,
    one no-follow open per plugin folder and one open+fstat+read and sha256 per
    sealed member (was lstat+open+read; no extra reads), the same work as the
    plugin's whole-plugin fingerprint, paid once per admission of a sealed plugin
    (the final verdict), so O(plugin bytes) per sealed native plugin per command.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.utils.content_hash import native_plugin_files
    from apm_cli.utils.path_security import PathTraversalError

    snapshots = invocation_memo(_NATIVE_SNAPSHOTS)
    key = _snapshot_key(plugin_root)
    if snapshots is None or key not in snapshots:
        return None
    sealed = snapshots[key]
    if sealed is None:
        return "the plugin could not be read when it was sealed"
    try:
        listed = {str(relative) for relative in native_plugin_files(Path(plugin_root))}
    except (OSError, PathTraversalError):
        return "the plugin can no longer be listed"
    for relative in sorted(listed ^ set(sealed)):
        return f"{relative} was {'added' if relative in listed else 'removed'} after its seal"
    folders: dict[tuple[str, ...], int] = {}
    try:
        for relative, digest in sorted(sealed.items()):
            current = _member_bytes(key, relative, folders)
            if current is None or hashlib.sha256(current).hexdigest() != digest:
                return f"{relative} changed after its seal"
    finally:
        for descriptor in folders.values():
            os.close(descriptor)
    return None


def _member_bytes(root: str, relative: str, folders: dict[tuple[str, ...], int]) -> bytes | None:
    """*relative*'s bytes, opened relative to *root*, or ``None`` when refused.

    Every folder and the file are opened no-follow and non-blocking from their
    parent's descriptor (``openat``) and the file must be regular, so nothing
    swapped in after a check can redirect or block the read. *folders* caches
    the opened folders as a stack: members come in sorted order, so a folder
    that is not an ancestor of *relative* is closed before more are opened and
    at most one path's depth of descriptors stays open (#6940 review). The
    caller closes the rest. Without ``openat`` (Windows) the no-follow
    regular-file read refuses a link or special file instead.
    """
    from apm_cli.utils.path_security import (
        descriptor_walk_supported,
        open_directory_at,
        open_regular_file_at,
        read_regular_file,
    )

    parts = Path(relative).parts
    try:
        if not descriptor_walk_supported():
            return read_regular_file(Path(root, relative))
        ancestors = {parts[:depth] for depth in range(len(parts))}
        for stale in [cached for cached in folders if cached not in ancestors]:
            os.close(folders.pop(stale))
        if () not in folders:
            folders[()] = open_directory_at(root)
        for depth in range(1, len(parts)):
            if parts[:depth] not in folders:
                folders[parts[:depth]] = open_directory_at(
                    parts[depth - 1], folders[parts[: depth - 1]]
                )
        with open_regular_file_at(folders[parts[:-1]], parts[-1]) as handle:
            return handle.read()
    except OSError:
        return None


def seal_hook_bundle(package_path: Path, hook_file: Path) -> list[Path]:
    """Read once every file a hook's pin binds and serve those bytes for the run (#6802).

    The document is bound first, so its members are enumerated from the bound
    bytes; each member is then read once and bound. The fingerprint, the merged
    hooks parse and the bundle copy all read through the seal, so the bytes a
    pin is checked on are the bytes deployed. Returns the bound members.

    cost: one bundle enumeration and one ``exists`` probe per module-type lookup
    level (was two of each: a second walk for the absent levels), so less I/O.
    """
    from apm_cli.integration.hook_source_selection import _parse_hook_json
    from apm_cli.utils.path_security import (
        PathTraversalError,
        ensure_path_within,
        read_regular_file,
    )
    from apm_cli.utils.sealed_files import bind_absent, bind_files

    def bind(paths: list[Path], selected: frozenset[Path] = frozenset()) -> None:
        files = {}
        for path in paths:
            if path.name == "package.json":
                # Module-type metadata is read contained, as _hook_module_type reads it.
                try:
                    data = read_regular_file(ensure_path_within(path, package_path))
                except (OSError, PathTraversalError):
                    if path in selected or path.exists():
                        # A refused read is frozen too: these bytes read as no
                        # type, the answer the lookup gave, whatever replaces it.
                        files[str(path)] = b""
                    continue
            elif path.is_file():
                data = path.read_bytes()
            else:
                continue
            files.update({str(path): data, str(path.resolve()): data})
        bind_files(files)

    bind([hook_file])
    data = _parse_hook_json(hook_file.resolve(), logger=logging.getLogger(__name__))
    if data is None:
        return [hook_file]
    # Which package.json governs each script is part of the pin: the one lookup
    # that selects it also records every level it passed as absent, so a file
    # created later (even mid-seal) never changes a hook's module type under its
    # approval (#6825 review).
    members, governing, absent = _hook_pin_lookup(package_path, hook_file, data)
    bind(
        [member for member in members if member != hook_file.resolve()],
        frozenset(governing),
    )
    bind_absent(absent)
    return members


def native_plugin_fingerprint(plugin_root: Path) -> str:
    """Approval pin of a natively loaded plugin: path and bytes per file.

    Covers the native plugin file set (APM's root ``apm.yml`` and ``.apm/``
    normalization output excluded), so the approved source and the deployed
    copy compare equal. The exec bit stays out so an approval committed on
    one operating system holds on another; the per-machine integrity hash
    (``compute_native_plugin_hash``) still checks modes. Raises ``OSError`` or
    ``PathTraversalError`` for unreadable data or a symlink; callers treat
    that as "cannot verify".
    """
    from apm_cli.utils.content_hash import compute_native_plugin_pin

    return compute_native_plugin_pin(plugin_root)


def evidence_fingerprint(payload: dict[str, Any]) -> str:
    """Lockfile omission evidence digest (byte-identical to 0.36 evidence)."""
    return canonical_digest(payload)


def local_bundle_digest(source_dir: Path, lockfile: dict[str, Any] | None = None) -> str:
    """Digest every deployable byte of a local bundle (byte-identical to 0.36)."""
    hasher = hashlib.sha256()
    pack = lockfile.get("pack") if isinstance(lockfile, dict) else None
    bundle_files = pack.get("bundle_files") if isinstance(pack, dict) else None
    if isinstance(bundle_files, dict):
        for rel_path in sorted(bundle_files, key=str):
            digest = bundle_files[rel_path]
            encoded_path = str(rel_path).encode("utf-8")
            encoded_digest = str(digest).encode("utf-8")
            hasher.update(len(encoded_path).to_bytes(8, "big"))
            hasher.update(encoded_path)
            hasher.update(len(encoded_digest).to_bytes(8, "big"))
            hasher.update(encoded_digest)
    else:
        files: list[tuple[str, Path]] = []
        for item in source_dir.rglob("*"):
            rel_path = item.relative_to(source_dir).as_posix()
            if item.is_symlink():
                raise ValueError(f"Local bundle contains a symlink: {rel_path}")
            if item.is_dir():
                continue
            if not item.is_file():
                raise ValueError(f"Local bundle contains a special file: {rel_path}")
            files.append((rel_path, item))
        for rel_path, item in sorted(files):
            encoded_path = rel_path.encode("utf-8")
            content_length = item.stat().st_size
            hasher.update(len(encoded_path).to_bytes(8, "big"))
            hasher.update(encoded_path)
            hasher.update(content_length.to_bytes(8, "big"))
            with item.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    hasher.update(chunk)
    return f"sha256:{hasher.hexdigest()}"
