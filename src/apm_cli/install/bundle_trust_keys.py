"""The approval keys a local packed bundle is granted under, on either install route.

One owner, so the native verdict, the executables check and the MCP and LSP
collectors read the same keys: a dependency's own key and its version-blind
form, and for a declared local ``apm pack`` bundle the exact-content key the
local-bundle route records and ``apm approve --pending`` prints.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def package_trust_keys(
    package_info: Any, package_name: str, project_root: Path | None
) -> tuple[str, ...]:
    """Every key an approval of *package_info* may sit under, most specific first.

    The dependency's own key and its version-blind form; for a declared local
    ``apm pack`` bundle also the exact-content key the local-bundle route records
    and ``apm approve --pending`` prints, so one approval holds whichever route
    installs the same bytes. Each type still needs its own grant.
    """
    from .exec_gate import resolve_package_key

    pkg_key = resolve_package_key(package_info, package_name)
    keys = (pkg_key, pkg_key.split("#", 1)[0], *_local_bundle_keys(package_info, project_root))
    return tuple(dict.fromkeys(keys))


def _local_bundle_keys(package_info: Any, project_root: Path | None) -> tuple[str, ...]:
    """The exact-content key of a declared local packed bundle, else ``()``."""
    from ..claude_plugins.admission import is_local_source

    reference = getattr(package_info, "dependency_ref", None)
    if reference is None or not is_local_source(package_info):
        return ()
    return declared_bundle_content_keys(reference.local_path, project_root)


def declared_bundle_content_keys(local_path: str | None, project_root: Any) -> tuple[str, ...]:
    """The exact-content key of the local ``apm pack`` bundle a declared *local_path*
    names (relative to *project_root*), else ``()``: the key the local-bundle route
    records and ``apm approve --pending`` prints for the same bytes."""
    if not local_path or project_root is None:
        return ()
    from ..agent_plugins.errors import AgentPluginError
    from ..bundle.local_bundle import detect_local_bundle
    from .local_archive_source import local_source_root

    try:
        source = local_source_root((Path(project_root) / local_path).resolve())
        info = detect_local_bundle(source) if source.is_dir() else None
        return (bundle_content_key(info),) if info is not None else ()
    except (OSError, ValueError, RuntimeError, AgentPluginError):
        return ()


def bundle_content_key(bundle_info: Any) -> str:
    """The key ``apm approve`` grants a local bundle by: its package, version and a
    digest of every deployable byte, so the grant holds for these exact bytes only."""
    from ..security.executables import local_bundle_approval_key

    return local_bundle_approval_key(
        bundle_info.package_id,
        str(bundle_info.plugin_json.get("version") or ""),
        bundle_info.source_dir,
        bundle_info.lockfile,
    )


def native_exec_types(bundle_info: Any) -> tuple[str, ...]:
    """Every executable class the Claude plugin a bundle carries makes live, a server
    the local-bundle route skips included: that route's record lists them, so the key
    ``apm approve --pending`` prints covers what the native plugin of the same bytes runs."""
    from ..bundle.formats import BundleFormat

    if bundle_info.source_dir is None or bundle_info.format != BundleFormat.CLAUDE_PLUGIN.value:
        return ()
    from ..security.trust import native_plugin_exec_types

    return native_plugin_exec_types(Path(bundle_info.source_dir))
