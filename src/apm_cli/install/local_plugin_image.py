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


def record_resolved_local_plugin(ctx: Any, dep_key: str, dep_ref: Any, image: Path) -> None:
    """Hash a fresh local copy before validation normalizes it in place.

    Every local copy's update-plan digests are recorded here (#5463); a plain
    legacy plugin's digests are also kept for integrate to reuse (#5838).
    """
    from apm_cli.install.source_helpers import package_digests, record_local_copy_digests
    from apm_cli.utils.content_hash import package_payload_paths

    if image.is_dir() and _is_plain_legacy_plugin(dep_ref, image):
        files = package_payload_paths(image)
        digests = package_digests(ctx, image)
        ctx.resolved_local_plugins[dep_key] = ResolvedLocalPlugin(digests, files)
        if ctx.update_refs:
            ctx.local_copy_digests[dep_key] = digests
    record_local_copy_digests(ctx, dep_key, image)


def keep_validated_local_plugins(ctx: Any, dependency_tree: Any) -> None:
    """Keep only the records whose image resolve's validation accepted.

    A record is made when resolve copies the image, before validation runs.
    Only a dependency the resolved graph holds with a validated package rooted
    at a directory may be reused; every other record is dropped, so integrate
    validates that image itself.
    """
    for dep_key in list(ctx.resolved_local_plugins):
        node = dependency_tree.get_node(dep_key) if dependency_tree is not None else None
        package = getattr(node, "package", None)
        root = getattr(package, "package_path", None)
        if root is None or not Path(root).is_dir():
            del ctx.resolved_local_plugins[dep_key]


def reuse_resolved_local_plugin(
    ctx: Any, dep_key: str, install_path: Path, source_path: Path
) -> tuple[Any, Any, Any] | None:
    """Return ``(digests, package, package_type)`` for the image resolve normalized, or None.

    Reuse is keyed to the digest resolve computed: the image must still hold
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
