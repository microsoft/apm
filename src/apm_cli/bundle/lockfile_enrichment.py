"""Lockfile enrichment for pack-time metadata."""

import posixpath
from datetime import UTC, datetime
from pathlib import Path

from ..core.target_catalog import DEPRECATED_TARGET_ALIASES
from ..deps.lockfile import LockFile
from ..integration.targets import KNOWN_TARGETS
from .formats import BundleFormat, coerce_bundle_format

# Cross-target path equivalences for skills/ and agents/ directories, declared
# per target as ``TargetProfile.pack_cross_map``. A deprecated alias selects
# its target's map.
_CROSS_TARGET_MAPS: dict[str, dict[str, str]] = {
    name: dict(profile.pack_cross_map)
    for name, profile in KNOWN_TARGETS.items()
    if profile.pack_cross_map
}
_CROSS_TARGET_MAPS.update(
    {
        alias: _CROSS_TARGET_MAPS[target]
        for alias, target in DEPRECATED_TARGET_ALIASES.items()
        if target in _CROSS_TARGET_MAPS
    }
)


def _all_target_prefixes() -> list[str]:
    """Union of pack prefixes for every real (deployable) target.

    A target is considered deployable when ``detect_by_dir`` or
    ``auto_create`` is True; ``copilot-cowork`` (both False) is excluded
    because it is an opt-in pseudo-target.

    Order is stable: KNOWN_TARGETS insertion order, with deduplication
    preserving first occurrence.  This keeps downstream YAML deterministic.
    """
    prefixes: list[str] = []
    seen: set[str] = set()
    for profile in KNOWN_TARGETS.values():
        if not (profile.detect_by_dir or profile.auto_create):
            continue
        for prefix in profile.effective_pack_prefixes:
            if prefix not in seen:
                seen.add(prefix)
                prefixes.append(prefix)
    return prefixes


def _get_target_prefixes(target: str) -> list[str]:
    """Resolve pack-prefixes for a single target name.

    Reads from ``KNOWN_TARGETS[target].effective_pack_prefixes``.  Special
    cases:

    * ``"all"`` -- union of every deployable target's prefixes (see
      :func:`_all_target_prefixes`).
    * ``"vscode"`` -- treated as an alias for ``"copilot"`` (both deploy
      to ``.github/``); kept for backward compatibility because
      ``vscode`` is a valid MCP-only adapter target_name.
    * Unknown targets -- fall back to the union, matching the previous
      behavior of falling through to the all-targets default.
    """
    if target == "all":
        return _all_target_prefixes()
    if target == "vscode":
        return list(KNOWN_TARGETS["copilot"].effective_pack_prefixes)
    profile = KNOWN_TARGETS.get(target)
    if profile is None:
        return _all_target_prefixes()
    return list(profile.effective_pack_prefixes)


def pack_target_prefixes(targets: list[str]) -> tuple[str, ...]:
    """Every path prefix a bundle packed for *targets* may ship.

    The targets' own pack prefixes plus their cross-target mapping
    destinations: exactly the paths :func:`_filter_files_by_target` keeps.
    """
    prefixes: dict[str, None] = {}
    for target in targets:
        prefixes.update(dict.fromkeys(_get_target_prefixes(target)))
        prefixes.update(dict.fromkeys(_CROSS_TARGET_MAPS.get(target, {}).values()))
    return tuple(prefixes)


def _project_hashes(hashes: dict[str, str], mappings: dict[str, str]) -> dict[str, str]:
    """Add each remapped bundle path's hash under its bundle path.

    *mappings* maps ``bundle_path -> disk_path``; a directory entry maps
    every hashed file beneath it.
    """
    projected = dict(hashes)
    for bundle_path, disk_path in mappings.items():
        src = disk_path.rstrip("/")
        dst = bundle_path.rstrip("/")
        for key, digest in hashes.items():
            if key == src or key.startswith(src + "/"):
                projected.setdefault(dst + key[len(src) :], digest)
    return projected


def _filter_files_by_target(
    deployed_files: list[str], target: str | list[str]
) -> tuple[list[str], dict[str, str]]:
    """Filter deployed file paths by target prefix, with cross-target mapping.

    When files are deployed under one target prefix (e.g. ``.github/skills/``)
    but the pack target is different (e.g. ``claude``), skills and agents are
    remapped to the equivalent target path.  Commands, instructions, and hooks
    are NOT remapped -- they are target-specific.

    *target* may be a single string or a list of strings.  For a list, the
    union of all relevant prefixes and cross-target maps is used.

    Returns:
        A tuple of ``(filtered_files, path_mappings)`` where *path_mappings*
        maps ``bundle_path -> disk_path`` for any file that was cross-target
        remapped.  Direct matches have no entry in the dict.
    """
    if isinstance(target, list):
        # Union all prefixes for the targets in the list
        prefixes: list[str] = []
        seen_prefixes: set = set()
        for t in target:
            for p in _get_target_prefixes(t):
                if p not in seen_prefixes:
                    seen_prefixes.add(p)
                    prefixes.append(p)
        # Preserve every selected target's cross-map so one source path can
        # intentionally fan out to multiple target-specific destinations.
        cross_maps: list[tuple[str, str]] = []
        for t in target:
            cross_maps.extend(_CROSS_TARGET_MAPS.get(t, {}).items())
    else:
        prefixes = _get_target_prefixes(target)
        cross_maps = list(_CROSS_TARGET_MAPS.get(target, {}).items())

    direct = [f for f in deployed_files if any(f.startswith(p) for p in prefixes)]

    path_mappings: dict[str, str] = {}
    if cross_maps:
        direct_set = set(direct)
        for f in deployed_files:
            if f in direct_set:
                continue
            for src_prefix, dst_prefix in cross_maps:
                if f.startswith(src_prefix):
                    mapped = dst_prefix + f[len(src_prefix) :]
                    # Containment guard: normalise the remapped path and
                    # reject any result that escapes the destination prefix.
                    # The ".." check catches root-level escapes; the prefix
                    # check below is the authoritative containment barrier.
                    normalised = posixpath.normpath(mapped)
                    if ".." in normalised.split("/"):
                        continue
                    if not normalised.startswith(dst_prefix.rstrip("/")):
                        continue
                    # Preserve trailing slash (directory marker in lockfiles)
                    if mapped.endswith("/") and not normalised.endswith("/"):
                        normalised += "/"
                    mapped = normalised
                    if mapped not in direct_set:
                        direct.append(mapped)
                        direct_set.add(mapped)
                        path_mappings[mapped] = f

    return direct, path_mappings


# Top-level lockfile keys that record the packager's OWN install state
# (deployment receipts, MCP/LSP wiring, staged local content, the manifest
# targets seen at install time). Bundle consumers never read them -- bundle
# MCP/LSP servers ship as files -- and keeping them would make the packed lock
# differ before vs after the author runs ``apm install`` (RA-031).
_AUTHOR_INSTALL_STATE_KEYS = (
    "manifest_targets",
    "deployments",
    "mcp_servers",
    "mcp_configs",
    "mcp_omissions",
    "mcp_target_servers",
    "mcp_config_provenance",
    "lsp_servers",
    "lsp_configs",
    "lsp_target_servers",
    "lsp_config_provenance",
    "local_deployed_files",
    "local_deployed_file_hashes",
    "local_staged_files",
    "local_staged_file_hashes",
)


def enrich_lockfile_for_pack(
    lockfile: LockFile,
    fmt: str | BundleFormat,
    target: str | list[str],
    *,
    bundle_files: dict[str, str] | None = None,
    packed_at: str | None = None,
    renderings: dict[str, str] | None = None,
    mcp_targets: dict[str, list[str]] | None = None,
) -> str:
    """Create an enriched copy of the lockfile YAML with a ``pack:`` section.

    Filters each dependency's ``deployed_files`` to only include paths
    matching the pack *target*, so the bundle lockfile is consistent with
    the files actually shipped in the bundle.

    Does NOT mutate the original *lockfile* object  -- serialises a copy and
    prepends the pack metadata.

    Args:
        lockfile: The resolved lockfile to enrich.
        fmt: Bundle format accepted by ``bundle.formats.coerce_bundle_format``.
        target: Effective target used for packing (e.g. ``"copilot"``, ``"claude"``,
            ``"all"``).  May also be a list of target strings for multi-target
            packing.  The internal alias ``"vscode"`` is also accepted.
        bundle_files: Optional mapping of bundle-relative path -> sha256 hex
            digest, embedded under ``pack.bundle_files``.  Used for plugin
            bundles whose flat layout differs from the project-relative
            ``deployed_files`` paths and so requires a separate manifest
            for integrity verification at install time (see issue #1098).
        packed_at: Optional stable pack timestamp. Defaults to the current time.
        renderings: Optional mapping of bundle-relative path -> the extension
            the deploying target gave that packed file, embedded under
            ``pack.renderings`` (#3686). When present it is authoritative: a
            path without an entry has no rendering provenance.
        mcp_targets: Optional mapping of packed MCP server name -> the
            ``targets:`` its author limited it to. Recorded as the bundle
            lock's ``mcp_configs`` (``{server: {"targets": [...]}}``) so a
            bundle install keeps the limit (#7332).

    Returns:
        A YAML string with the ``pack:`` block followed by the original
        lockfile content.
    """
    import yaml

    bundle_format = coerce_bundle_format(fmt)

    # Build a filtered lockfile YAML: each dep's deployed_files is narrowed
    # to only the paths matching the pack target (with cross-target mapping).
    all_mappings: dict[str, str] = {}
    data = yaml.safe_load(lockfile.without_author_local_state().to_yaml())
    if data and "dependencies" in data:
        for dep in data["dependencies"]:
            if "deployed_files" in dep:
                filtered, mappings = _filter_files_by_target(dep["deployed_files"], target)
                dep["deployed_files"] = filtered
                all_mappings.update(mappings)
                if mappings and isinstance(dep.get("deployed_file_hashes"), dict):
                    dep["deployed_file_hashes"] = _project_hashes(
                        dep["deployed_file_hashes"], mappings
                    )
            # A bundle never carries a native plugin root, so its lock names none (#5253).
            dep.pop("native_plugin", None)
            dep.pop("native_declared", None)

    # Issue #887: strip packaging-time local-content fields from the bundle
    # lockfile. ``local_deployed_files`` / ``local_deployed_file_hashes``
    # describe the packager's own repo content, which is intentionally NOT
    # shipped in the bundle (see packer.py source-local guard). Leaving them
    # in the bundle lockfile would cause ``LockFile.from_yaml()`` on the
    # consumer side to synthesize a self-entry whose ``deployed_files`` do
    # not exist under the bundle source dir, breaking unpacker verification.
    # The rest of the packager's install receipts go too (RA-031).
    if isinstance(data, dict):
        for key in _AUTHOR_INSTALL_STATE_KEYS:
            data.pop(key, None)
        if mcp_targets:
            # Only the author's apm.yml limits, never the packager's install baseline.
            data["mcp_configs"] = {
                name: {"targets": sorted(limit)} for name, limit in sorted(mcp_targets.items())
            }
        # The bundle lock is a new artifact: its generator is the packer, so a
        # consumer older than this APM is warned (#3962).
        from apm_cli.deps.lockfile import installed_apm_version

        data["apm_version"] = installed_apm_version()

    # Build the pack: metadata section (after filtering so we know if mapping
    # occurred).
    # Serialize target as a comma-joined string for backward compatibility
    # with consumers that expect a plain string in pack.target.
    target_str = ",".join(target) if isinstance(target, list) else target
    pack_meta: dict = {
        "format": bundle_format.lock_value,
        "target": target_str,
        "packed_at": (packed_at if packed_at is not None else datetime.now(UTC).isoformat()),
    }
    if all_mappings:
        # Record the source prefixes that were remapped so consumers know the
        # bundle paths differ from the original lockfile.  Use the canonical
        # prefix keys from _CROSS_TARGET_MAPS rather than reverse-engineering
        # them from file paths.
        if isinstance(target, list):
            cross_map: dict[str, str] = {}
            for t in target:
                cross_map.update(_CROSS_TARGET_MAPS.get(t, {}))
        else:
            cross_map = _CROSS_TARGET_MAPS.get(target, {})
        used_src_prefixes = set()
        for original in all_mappings.values():
            for src_prefix in cross_map:
                if original.startswith(src_prefix):
                    used_src_prefixes.add(src_prefix)
                    break
        pack_meta["mapped_from"] = sorted(used_src_prefixes)

    if bundle_files:
        # Bundle-relative path -> sha256 hex digest. Used by
        # ``verify_bundle_integrity()`` at install time. Sorted for
        # deterministic YAML output.
        pack_meta["bundle_files"] = dict(sorted(bundle_files.items()))
    if renderings is not None:
        pack_meta["renderings"] = dict(sorted(renderings.items()))

    from ..utils.yaml_io import yaml_to_str

    pack_section = yaml_to_str({"pack": pack_meta})

    lockfile_yaml = yaml_to_str(data)
    return pack_section + lockfile_yaml


def pack_timestamp(project_root: Path, output_dir: Path) -> str | None:
    """The ``packed_at`` a pack of *project_root* records, or None for the wall clock (#7375).

    ``SOURCE_DATE_EPOCH`` when set and valid; else the HEAD commit time of a git checkout whose
    tree (outside the pack's own *output_dir*) is clean, so packing the same commit
    again writes the same bytes; else None: a changed or non-git source keeps the time
    it was packed.
    """
    from ..deps.lockfile import source_date_epoch_timestamp
    from ..utils.git_env import run_git_text

    if (stamp := source_date_epoch_timestamp()) is not None:
        return stamp

    root = Path(project_root).absolute()
    spec = ["."]
    out = Path(output_dir).absolute()
    if out.is_relative_to(root) and out != root:
        spec.append(f":(exclude){out.relative_to(root).as_posix()}")
    try:
        status = run_git_text(
            ["git", "-C", str(root), "status", "--porcelain", "--", *spec],
            capture_output=True,
            check=False,
        )
        if status.returncode != 0 or status.stdout.strip():
            return None
        head = run_git_text(
            ["git", "-C", str(root), "log", "-1", "--format=%ct", "HEAD"],
            capture_output=True,
            check=False,
        )
        return datetime.fromtimestamp(int(head.stdout.strip()), tz=UTC).isoformat()
    except (OSError, ValueError, OverflowError):
        return None
