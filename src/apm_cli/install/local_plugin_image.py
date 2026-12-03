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

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ResolvedLocalPlugin:
    """The raw image of a local legacy plugin resolve copied this run: its files and digests."""

    digests: Any
    files: frozenset[str]
    destination: Path


def _is_plain_legacy_plugin(dep_ref: Any, image: Path) -> bool:
    from apm_cli.agent_plugins.loader import detect_agent_plugin
    from apm_cli.codex_plugins.manifest import is_codex_compatibility_manifest
    from apm_cli.deps._shared import has_marketplace_deployable_manifest
    from apm_cli.models.validation import PackageType, detect_package_type

    if has_marketplace_deployable_manifest(dep_ref) or detect_agent_plugin(image) is not None:
        return False
    pkg_type, plugin_json = detect_package_type(image)
    if pkg_type != PackageType.MARKETPLACE_PLUGIN:
        return False
    return not is_codex_compatibility_manifest(image, plugin_json)


def record_resolved_local_plugin(
    ctx: Any, dep_key: str, dep_ref: Any, image: Path, destination: Path
) -> None:
    """Hash a fresh local copy before validation normalizes it in place.

    Every local copy's update-plan digests are recorded here (#5463); a plain
    legacy plugin's digests are also kept for integrate to reuse (#5838).
    *image* is the copy resolve just wrote (a staging path while the replacement
    is pending); *destination* is the ``apm_modules`` path it is activated at.
    """
    from apm_cli.install.source_helpers import package_digests, record_local_copy_digests
    from apm_cli.utils.content_hash import package_payload_paths

    if image.is_dir() and _is_plain_legacy_plugin(dep_ref, image):
        files = package_payload_paths(image)
        digests = package_digests(ctx, image)
        ctx.resolved_local_plugins[dep_key] = ResolvedLocalPlugin(
            digests, files, destination.resolve()
        )
        if ctx.update_refs:
            ctx.local_copy_digests[dep_key] = digests
    record_local_copy_digests(ctx, dep_key, image)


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
    """
    from apm_cli.core.scope import manifest_file
    from apm_cli.install.source_helpers import package_digests
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.validation import PackageType
    from apm_cli.utils.content_hash import package_payload_paths

    record = ctx.resolved_local_plugins.pop(dep_key, None)
    if record is None or install_path.is_symlink() or not install_path.is_dir():
        return None
    if install_path.resolve() != record.destination:
        return None
    if not _validated_at(ctx, dep_key, install_path, record.destination):
        return None
    apm_yml = manifest_file(install_path)
    if not apm_yml.is_file():
        return None
    current = package_payload_paths(install_path)
    added = current - record.files
    synthesized = {apm_yml.name}
    if not record.files <= current or any(
        path not in synthesized and not path.startswith(".apm/") for path in added
    ):
        return None
    if package_digests(ctx, install_path, exclude=added) != record.digests:
        return None
    package = APMPackage.from_apm_yml(apm_yml, source_path=source_path)
    return record.digests, package, PackageType.MARKETPLACE_PLUGIN


# -- Re-pass of an unchanged local plugin (#5838 slice 8) ----------------------
#
# At ``-g`` the image in ``apm_modules``, the lock and the receipts are all
# writable by anyone who can write HOME, so the only trust anchors are the local
# source and a fresh in-memory synthesis by the running build. An image is
# reused only when it equals exactly what normalizing the source would write.

BUILD_STAMP = ".apm/.build"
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


def build_stamp() -> bytes:
    """The running build's identity as stamp bytes (a freshness hint, never trust)."""
    import hashlib

    from apm_cli.install.verdict_record import _build_identity

    return hashlib.sha256(_build_identity()).hexdigest().encode("ascii") + b"\n"


def _linked_below(root: Path, path: Path) -> bool:
    """Whether any component of *path* strictly below *root* is a link.

    TODO(#5838): use ``integration.skill_layout.linked_below`` once train 3 lands.
    """
    import os
    import stat

    try:
        relative = path.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in relative.parts:
        current = current / part
        try:
            if stat.S_ISLNK(os.lstat(current).st_mode):
                return True
        except OSError:
            return True
    return False


def _regular_files(root: Path) -> dict[str, Path] | None:
    """Every file under *root* by relative POSIX path, or None on any link or special file."""
    import os
    import stat

    files: dict[str, Path] = {}
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return None
        for entry in entries:
            mode = entry.stat(follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                pending.append(Path(entry.path))
            elif stat.S_ISREG(mode):
                path = Path(entry.path)
                files[path.relative_to(root).as_posix()] = path
            else:
                return None
    return files


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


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


def _stamp(image: Path) -> bytes | None:
    try:
        return (image / BUILD_STAMP).read_bytes()
    except OSError:
        return None


def _matching_members(
    ctx: Any,
    source: Path,
    plugin_json: Path | None,
    image: Path,
    present: dict[str, Path],
    raw: frozenset[str],
    digests: Any,
) -> dict[str, str] | None:
    """The deployable ``.apm/`` members with their hashes, or None if the image differs."""
    from apm_cli.deps.plugin_parser import expected_skills_only_normalization
    from apm_cli.install.source_helpers import package_digests

    apm_yml, receipt, skills = expected_skills_only_normalization(source, plugin_json, raw)
    synthesized = {"apm.yml", _SKILL_SOURCES, BUILD_STAMP, *skills.values()}
    if set(present) != raw | synthesized:
        return None
    if package_digests(ctx, image, exclude=synthesized) != digests:
        return None
    if (
        present["apm.yml"].read_bytes() != apm_yml
        or present[_SKILL_SOURCES].read_bytes() != receipt
    ):
        return None
    members: dict[str, str] = {}
    for path, member in skills.items():
        digest = _sha256(present[member])
        if digest != _sha256(source / path):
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
    from apm_cli.install.source_helpers import package_digests
    from apm_cli.models.validation import detect_package_type
    from apm_cli.utils.content_hash import package_payload_paths

    if not source.is_dir() or not _is_plain_legacy_plugin(dep_ref, source):
        return None, NOT_ELIGIBLE
    _, plugin_json = detect_package_type(source)
    if not _skills_only(source, plugin_json):
        return None, NOT_ELIGIBLE
    digests = package_digests(ctx, source)
    if locked_hash not in {digests.legacy, digests.framed}:
        return None, SOURCE_CHANGED
    if _linked_below(modules_root, image):
        return None, IMAGE_DIFFERS
    present = _regular_files(image)
    if present is None:
        return None, IMAGE_DIFFERS
    if _stamp(image) != build_stamp():
        return None, STALE_BUILD
    raw = package_payload_paths(source)
    members = _matching_members(ctx, source, plugin_json, image, present, raw, digests)
    if members is None:
        return None, IMAGE_DIFFERS
    return SealedLocalPlugin(digests, frozenset(raw), members), ""
