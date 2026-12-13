"""One normalization per local legacy plugin per install run (#5838).

Resolve copies a local Claude-style plugin into ``apm_modules`` and validation
normalizes that copy in place (a synthesized ``apm.yml`` and ``.apm/``). The
integrate phase used to delete that image, copy the source again and normalize
it a second time. Resolve now records the raw image's files and digests when it
copies a plain legacy plugin, and integrate reuses the image it validated once
that image still hashes to the recorded digest: the same bytes, normalized once.

Only a plain legacy plugin qualifies (no native Agent Plugin, no Codex
compatibility manifest, no catalog manifest). Anything else, or an image this
run did not produce, takes the full copy-and-validate path.
"""

from __future__ import annotations

import functools
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ResolvedLocalPlugin:
    """The raw image of a local legacy plugin resolve copied this run: its files and digests."""

    digests: Any
    files: frozenset[str]
    destination: Path
    # The name the image was normalized under, when it differs from the destination's.
    staged_name: str | None = None
    # The token of the seal a re-pass verified this image under (#5838 slice 5b).
    seal: object | None = None


def _plain_legacy_plugin(dep_ref: Any, image: Path) -> tuple[bool, Path | None]:
    """Whether *image* is a plain legacy plugin, with the plugin.json its detection chose."""
    from apm_cli.agent_plugins.loader import detect_agent_plugin
    from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest
    from apm_cli.deps._shared import has_marketplace_deployable_manifest
    from apm_cli.models.validation import PackageType, detect_package_type

    if has_marketplace_deployable_manifest(dep_ref) or detect_agent_plugin(image) is not None:
        return False, None
    pkg_type, plugin_json = detect_package_type(image)
    if pkg_type != PackageType.MARKETPLACE_PLUGIN:
        return False, None
    return not is_codex_compatibility_manifest(image, plugin_json), plugin_json


def _is_plain_legacy_plugin(dep_ref: Any, image: Path) -> bool:
    return _plain_legacy_plugin(dep_ref, image)[0]


def record_resolved_local_plugin(
    ctx: Any, dep_key: str, dep_ref: Any, image: Path, destination: Path
) -> None:
    """Hash a fresh local copy before validation normalizes it in place.

    Every local copy's update-plan digests are recorded here (#5463); a plain
    legacy plugin's digests are also kept for integrate to reuse (#5838).
    *image* is the copy resolve just wrote (a staging path while the replacement
    is pending); *destination* is the ``apm_modules`` path it is activated at.
    """
    from apm_cli.deps.lockfile import records_framed_content_hashes
    from apm_cli.install.local_image_build import take_source_scan
    from apm_cli.install.source_helpers import package_digests, record_local_copy_digests
    from apm_cli.utils.content_hash import package_payload_paths

    # The image was written from one strict read of its source: record the
    # digests of those bytes instead of walking and hashing the copy (#5838 L1).
    source, scan = take_source_scan(image) or (None, None)
    legacy = not records_framed_content_hashes(getattr(ctx, "existing_lockfile", None))
    if scan is not None and ctx.update_refs and dep_key not in ctx.local_copy_digests:
        ctx.local_copy_digests[dep_key] = scan.digests(legacy=legacy)
    plain, plugin_json = _plain_legacy_plugin(dep_ref, image) if image.is_dir() else (False, None)
    if plain:
        files = scan.payload if scan is not None else package_payload_paths(image)
        digests = scan.digests(legacy=legacy) if scan is not None else package_digests(ctx, image)
        staged_name = image.name if image.name != destination.name else None
        seal = None
        if scan is not None:
            seal = _seal_fresh_image(
                dep_ref, dep_key, source, image, plugin_json, destination, scan
            )
        ctx.resolved_local_plugins[dep_key] = ResolvedLocalPlugin(
            digests, files, destination.resolve(), staged_name, seal=seal
        )
        # This build normalizes the image next; the stamp lets a re-pass reuse it.
        stamp_normalized_image(destination)
        if ctx.update_refs:
            ctx.local_copy_digests[dep_key] = digests
    record_local_copy_digests(ctx, dep_key, image)


def _seal_fresh_image(
    dep_ref: Any,
    dep_key: str,
    source: Path,
    image: Path,
    plugin_json: Path | None,
    destination: Path,
    scan: Any,
) -> object | None:
    """Seal a NEW image written from one read of its source (#5838 L1 car 1).

    The manifest and skill receipt are the running build's in-memory synthesis
    for the source, and every deployable member (the raw payload and each
    ``.apm/skills`` copy normalization writes) is bound to the digest of the
    bytes the scan read, so integrate takes the image without a second walk and
    each reader takes those bytes from memory. Only a skills-only plugin whose
    manifest names itself, at a destination nothing occupies yet, is sealed.
    """
    import json

    from apm_cli.deps.plugin_parser import expected_skills_only_normalization
    from apm_cli.utils import sealed_files

    if plugin_json is None or os.path.lexists(destination):
        return None
    rel_json = plugin_json.relative_to(image).as_posix()
    source_json = source / rel_json
    if rel_json not in scan.payload or not _skills_only(source, source_json):
        return None
    try:
        manifest = json.loads(scan.kept[rel_json])
    except ValueError:
        return None
    if not isinstance(manifest, dict) or not manifest.get("name"):
        return None
    synthesized, receipt, copies = expected_skills_only_normalization(
        source, source_json, scan.payload
    )
    # Every reader (copy, scanner, preflight) takes the bytes this one read verified:
    # served from memory, never read back or hashed again (AUD rulings 2 and 7).
    members = dict(scan.file_digests)
    served = {"apm.yml": synthesized, _SKILL_SOURCES: receipt, **scan.kept}
    for path, member in copies.items():
        members[member] = scan.file_digests[path]
        served[member] = scan.kept[path]
    return sealed_files.seal_image(
        destination,
        served,
        members,
        owner=dep_ref.get_display_name(),
        key=dep_key,
    )


def _validated_at(ctx: Any, dep_key: str, install_path: Path, destination: Path) -> bool:
    """Whether resolve's graph holds *dep_key* as a validated package rooted at *destination*.

    *install_path* already resolves to *destination*; the same path skips a second resolve.

    The record is made when resolve copies the image, before validation runs;
    only a package that validation accepted reaches the resolved graph.
    """
    graph = getattr(ctx, "dependency_graph", None)
    tree = getattr(graph, "dependency_tree", None)
    node = tree.get_node(dep_key) if tree is not None else None
    root = getattr(getattr(node, "package", None), "package_path", None)
    return root is not None and (Path(root) == install_path or Path(root).resolve() == destination)


def _names_staging(image: Path, added: set[str], apm_yml: Path, staged_name: str) -> bool:
    """Whether normalization named an output after the staging directory it ran in.

    A root-declared skill, and a manifest without a name, take the plugin
    directory's name; an image normalized under a staging name must be
    normalized again at its destination. Every synthesized file is checked,
    by path and by content; one that cannot be read as text refuses.
    """
    if any(staged_name in path for path in added):
        return True
    for path in (apm_yml, *(image / rel for rel in sorted(added))):
        try:
            if staged_name in path.read_text(encoding="utf-8"):
                return True
        except (OSError, UnicodeDecodeError):
            return True
    return False


def reuse_resolved_local_plugin(
    ctx: Any, dep_key: str, install_path: Path, source_path: Path
) -> tuple[Any, Any, Any] | None:
    """Return ``(digests, package, package_type)`` for the image resolve normalized, or None.

    Reuse is bound to resolve's successful validation (the resolved graph
    holds the package at exactly this destination) and keyed to the digest
    resolve computed: the image must still hold
    every raw file resolve hashed, with the same bytes, and may add only what
    normalization writes (the synthesized manifest and ``.apm/``). Anything
    else, including a file turned into a link, takes the copy-and-validate path.
    An image a re-pass sealed this command, still under that same seal, is taken
    without a second walk: a member changed after the seal is refused where it is
    planned, scanned or copied.
    """
    from apm_cli.core.scope import manifest_file
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.validation import PackageType
    from apm_cli.utils import sealed_files

    record = ctx.resolved_local_plugins.pop(dep_key, None)
    if record is None or install_path.is_symlink() or not install_path.is_dir():
        return None
    if install_path.resolve() != record.destination:
        return None
    if not _validated_at(ctx, dep_key, install_path, record.destination):
        return None
    # An image verified this command and still under that seal is the record's:
    # every later reader takes its sealed or verified bytes (#5838 slice 5b).
    sealed = record.seal is not None and sealed_files.seal_of(install_path, dep_key) is record.seal
    if not sealed and not _still_recorded(ctx, record, install_path):
        return None
    package = APMPackage.from_apm_yml(manifest_file(install_path), source_path=source_path)
    return record.digests, package, PackageType.MARKETPLACE_PLUGIN


def _still_recorded(ctx: Any, record: ResolvedLocalPlugin, install_path: Path) -> bool:
    """Whether *install_path* still holds the raw files and digest *record* hashed."""
    from apm_cli.core.scope import manifest_file
    from apm_cli.install.source_helpers import package_digests
    from apm_cli.utils.content_hash import package_payload_paths

    apm_yml = manifest_file(install_path)
    if not apm_yml.is_file():
        return False
    current = package_payload_paths(install_path)
    added = current - record.files
    synthesized = {apm_yml.name}
    if not record.files <= current or any(
        path not in synthesized and not path.startswith(".apm/") for path in added
    ):
        return False
    if record.staged_name is not None and _names_staging(
        install_path, added, apm_yml, record.staged_name
    ):
        return False
    return package_digests(ctx, install_path, exclude=added) == record.digests


# -- Re-pass of an unchanged local plugin (#5838 slice 8) ----------------------
#
# At ``-g`` the image in ``apm_modules``, the lock and the receipts are all
# writable by anyone who can write HOME, so the only trust anchors are the local
# source and a fresh in-memory synthesis by the running build. An image is
# reused only when it equals exactly what normalizing the source would write.

_STAMP_DIR = "normalized-images"
_STAMP_MAX = 512
_SKILL_SOURCES = ".apm/.plugin-skill-sources.json"
# Normalization maps these too; a plugin carrying any of them takes the full path.
_OTHER_COMPONENTS = frozenset(
    {"agents", "commands", "hooks", ".mcp.json", ".lsp.json", "settings.json"}
)
_COMPONENT_KEYS = frozenset({"agents", "skills", "commands", "hooks", "mcpServers", "lspServers"})

# Why a re-pass could not reuse an image: only IMAGE_DIFFERS is reported.
SOURCE_CHANGED = "source-changed"
STALE_BUILD = "stale-build"
NOT_ELIGIBLE = "not-eligible"
IMAGE_DIFFERS = "image-differs"


@dataclass(frozen=True)
class SealedLocalPlugin:
    """An image that equals the normalization of its unchanged source.

    ``members`` maps every deployable ``.apm/`` file to the sha256 of the bytes
    the verifier read, so integrate can bind what it deploys to what was checked.
    """

    digests: Any
    files: frozenset[str]
    members: dict[str, str]
    manifest: bytes
    receipt: bytes


_STAMP_LOCK = threading.Lock()  # the resolve pool waits for one fingerprint


def build_stamp() -> bytes:
    """The running build as stamp bytes: a freshness hint, never trust (#5838).

    Computed once per process. A stale hint only sends a re-pass to the full
    path; integrity comes from the source digests and the in-memory synthesis.
    """
    with _STAMP_LOCK:
        return _stamp_once()


@functools.cache
def _stamp_once() -> bytes:
    import hashlib

    return hashlib.sha256(stamp_identity()).hexdigest().encode("ascii") + b"\n"


reset_build_stamp = _stamp_once.cache_clear  # for tests that edit the APM tree in-process


def stamp_identity() -> bytes:
    """Which build is running, as cheaply as a hint allows.

    A frozen binary or an installed distribution reuses the verdict identity (one
    stat, or its RECORD). A source or editable tree is fingerprinted by each
    file's path, size and mtime: the verdict identity reads every file of the
    package (~12 MB), which a hint does not need.
    """
    import os
    import sys

    from apm_cli.install import verdict_record

    package = os.path.dirname(os.path.realpath(sys.modules["apm_cli"].__file__ or ""))
    if getattr(sys, "frozen", False) or verdict_record._installed_record(package) is not None:
        try:
            return verdict_record._build_identity()
        except OSError:
            return b"unidentified|" + os.urandom(16)  # matches no stamp: a rebuild
    return _source_fingerprint(package)


def _source_fingerprint(package: str) -> bytes:
    import hashlib
    import os

    digest = hashlib.sha256()
    for here, dirs, files in os.walk(package):
        dirs[:] = sorted(name for name in dirs if name != "__pycache__")
        for name in sorted(files):
            path = os.path.join(here, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            rel = os.path.relpath(path, package)
            digest.update(
                f"{rel}\x00{info.st_size}\x00{info.st_mtime_ns}\n".encode(
                    "utf-8", "surrogateescape"
                )
            )
    return f"source-stat|{package}|{digest.hexdigest()}".encode("utf-8", "surrogateescape")


def _skills_only(source: Path, plugin_json: Path | None) -> bool:
    import json

    if any((source / name).exists() for name in _OTHER_COMPONENTS):
        return False
    if plugin_json is None:
        return True
    try:
        manifest = json.loads(plugin_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and not (_COMPONENT_KEYS & manifest.keys())


def _stamp_path(image: Path) -> Path | None:
    """Where the build that normalized *image* is recorded: the APM cache, never the image."""
    import hashlib
    import os

    from apm_cli.cache.paths import get_cache_root

    try:
        root = get_cache_root()
    except (OSError, ValueError):
        return None
    name = hashlib.sha256(os.fsencode(str(image.resolve()))).hexdigest()
    return root / _STAMP_DIR / f"{name}.build"


def _stamp_text(image: Path) -> bytes:
    import os

    return build_stamp() + os.fsencode(str(image.resolve())) + b"\n"


def _stamp(image: Path) -> bytes | None:
    """The recorded stamp: a regular file, read without following a link, bounded."""
    import os
    import stat

    path = _stamp_path(image)
    if path is None:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _STAMP_MAX:
            return None
        fd = os.open(path, flags)
        try:
            return os.read(fd, _STAMP_MAX)
        finally:
            os.close(fd)
    except OSError:
        return None


def _expected_layout(
    source: Path, plugin_json: Path | None, present: dict[str, Path], raw: frozenset[str]
) -> tuple[bytes, bytes, dict[str, str]] | None:
    """The synthesized bytes and member map when the image holds exactly the expected set."""
    from apm_cli.deps.plugin_parser import expected_skills_only_normalization

    manifest, receipt, skills = expected_skills_only_normalization(source, plugin_json, raw)
    if set(present) != raw | {"apm.yml", _SKILL_SOURCES, *skills.values()}:
        return None
    return manifest, receipt, skills


def _matching_members(
    source_scan: Any, image_scan: Any, layout: tuple[bytes, bytes, dict[str, str]]
) -> dict[str, str] | None:
    """The deployable ``.apm/`` members with their hashes, or None if any content differs.

    Every digest is of the bytes one walk read: the image's raw part must carry
    the source's bytes file by file, and each ``.apm/skills`` copy the bytes of
    the file it copies.
    """
    manifest, receipt, skills = layout
    synthesized = {"apm.yml", _SKILL_SOURCES, *skills.values()}
    raw = set(image_scan.regular) - synthesized
    if any(image_scan.file_digests[path] != source_scan.file_digests[path] for path in raw):
        return None
    if image_scan.kept["apm.yml"] != manifest or image_scan.kept[_SKILL_SOURCES] != receipt:
        return None
    # Every deployable file is bound: the raw payload and each .apm/skills copy of it.
    members = {path: source_scan.file_digests[path] for path in raw}
    for path, member in skills.items():
        digest = image_scan.file_digests[member]
        if digest != members[path]:
            return None
        members[member] = digest
    return members


def verify_unchanged_local_plugin(
    ctx: Any, dep_ref: Any, source: Path, image: Path, modules_root: Path, locked_hash: str
) -> tuple[SealedLocalPlugin | None, str]:
    """Return ``(seal, "")`` when *image* is exactly the normalization of *source*.

    Otherwise ``(None, reason)``. The image must be a tree of regular files with
    no link anywhere (nor in its path below *modules_root*); its raw part must
    hold exactly the source's payload with the source's bytes; its ``.apm/`` and
    manifest must hold exactly the synthesized set, ``.apm/skills/**`` byte-equal
    to ``skills/**``, and the manifest and skill receipt byte-equal to a fresh
    in-memory synthesis by the running build.
    """
    from apm_cli.deps.lockfile import records_framed_content_hashes
    from apm_cli.integration.skill_layout import linked_below
    from apm_cli.utils.content_hash import scan_package_tree

    if not source.is_dir():
        return None, NOT_ELIGIBLE
    plain, plugin_json = _plain_legacy_plugin(dep_ref, source)
    if not plain or not _skills_only(source, plugin_json):
        return None, NOT_ELIGIBLE
    # One walk per tree (#5838): each yields its payload, the digest of every
    # file it read, and, for the image, the link/special/hardlink refusals.
    source_scan = scan_package_tree(source)
    framed = records_framed_content_hashes(getattr(ctx, "existing_lockfile", None))
    digests = source_scan.digests(legacy=not framed)
    if locked_hash not in {digests.legacy, digests.framed}:
        return None, SOURCE_CHANGED
    # Structural checks first: a linked, special, hardlinked or extra entry is
    # tamper whatever the stamp says (reported, never a silent fallback).
    if linked_below(modules_root, image):
        return None, IMAGE_DIFFERS
    image_scan = scan_package_tree(image, strict=True)
    present = image_scan.regular
    raw = source_scan.payload
    layout = None if present is None else _expected_layout(source, plugin_json, present, raw)
    if layout is None:
        return None, IMAGE_DIFFERS
    if _stamp(image) != _stamp_text(image):
        return None, STALE_BUILD
    members = _matching_members(source_scan, image_scan, layout)
    if members is None:
        return None, IMAGE_DIFFERS
    return SealedLocalPlugin(digests, frozenset(raw), members, layout[0], layout[1]), ""


def reuse_unchanged_local_plugin(
    ctx: Any, dep_ref: Any, source: Path, install_path: Path, modules_root: Path, logger: Any
) -> bool:
    """Keep the ``apm_modules`` image of an unchanged local plugin; True when kept.

    The image is kept only when :func:`verify_unchanged_local_plugin` seals it;
    resolve then skips the copy and integrate reuses it like an image resolve
    copied this run. Its verified manifest, receipt and member digests are
    sealed for the rest of the command. A cached image that differs from its
    source's normalization is reported once and reinstalled from source.
    """
    from apm_cli.core.invocation_memo import invocation_active
    from apm_cli.core.scope import manifest_file
    from apm_cli.utils import sealed_files

    lockfile = getattr(ctx, "existing_lockfile", None)
    dep_key = dep_ref.get_unique_key()
    locked = lockfile.get_dependency(dep_key) if lockfile is not None else None
    locked_hash = getattr(locked, "content_hash", None)
    # Seals live for one command; outside one, readers would read the disk.
    if not locked_hash or getattr(ctx, "update_refs", False) or not invocation_active():
        return False
    seal, reason = verify_unchanged_local_plugin(
        ctx, dep_ref, source, install_path, modules_root, locked_hash
    )
    if seal is None:
        if reason == IMAGE_DIFFERS and logger is not None:
            logger.warning(
                f"Cached copy of {dep_ref.get_display_name()} differed from its source; "
                "reinstalled from source"
            )
        return False
    token = sealed_files.seal_image(
        install_path,
        {
            manifest_file(install_path).name: seal.manifest,
            _SKILL_SOURCES: seal.receipt,
        },
        seal.members,
        owner=dep_ref.get_display_name(),
        key=dep_key,
    )
    ctx.resolved_local_plugins[dep_key] = ResolvedLocalPlugin(
        seal.digests, seal.files, install_path.resolve(), seal=token
    )
    ctx.sealed_local_plugins[dep_key] = seal
    return True


def stamp_normalized_image(image: Path) -> None:
    """Record which build normalized *image* (a freshness hint for the next re-pass).

    Written beside the cache, never inside the image, through a temp file renamed
    onto the name, so a link planted at the name is replaced, never followed;
    nothing is written when the stamp directory or a parent is a link.
    """
    import os
    import tempfile

    from apm_cli.integration.skill_layout import linked_below

    path = _stamp_path(image)
    if path is None:
        return
    try:
        path.parent.mkdir(exist_ok=True)
        if linked_below(path.parent.parent, path.parent):
            return
        fd, tmp = tempfile.mkstemp(prefix=".stamp-", dir=path.parent)
        try:
            os.write(fd, _stamp_text(image))
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError:
        return


def forget_normalized_image(image: Path) -> None:
    """Drop *image*'s stamp: APM is rewriting or removing that image."""
    import contextlib

    path = _stamp_path(image)
    if path is not None:
        with contextlib.suppress(OSError):
            path.unlink()  # a link at the name is removed, never followed
