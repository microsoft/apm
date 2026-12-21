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
    if project_root is None:  # a replay: the manifest root the lock was read from
        project_root = getattr(package_info, "replay_manifest_root", None)
    local = reference.local_path
    if project_root is None and local and Path(local).is_absolute():
        project_root = Path(local).anchor  # an absolute declared path needs no root
    return declared_bundle_content_keys(local, project_root)


def declared_bundle_content_keys(local_path: str | None, project_root: Any) -> tuple[str, ...]:
    """The exact-content key of the local ``apm pack`` bundle a declared *local_path*
    names (relative to *project_root*), else ``()``: the key the local-bundle route
    records and ``apm approve --pending`` prints for the same bytes."""
    if not local_path or project_root is None:
        return ()
    from ..core.invocation_memo import invocation_memo

    # One probe per declared path per command: the exec gate, the native verdict and
    # the MCP and LSP collectors all ask, and a source bundle does not change mid-command.
    memo = invocation_memo("install.bundle_trust_keys.declared_bundle_content_keys")
    key = (str(project_root), str(local_path))
    if memo is not None and key in memo:
        return memo[key]
    keys = _declared_bundle_content_keys(local_path, project_root)
    if memo is not None:
        memo[key] = keys
    return keys


def _declared_bundle_content_keys(local_path: str, project_root: Any) -> tuple[str, ...]:
    declared = Path(project_root) / local_path
    # Only a path shaped as a packed bundle can have one (detect_local_bundle's own
    # rule); any other local dependency pays one stat, not a resolve, a probe or the
    # bundle modules' import.
    if not declared_bundle_shape(declared):
        return ()
    from ..agent_plugins.errors import AgentPluginError
    from ..bundle.local_bundle import detect_local_bundle
    from .local_archive_source import local_source_root
    from .local_bundle_handler import bundle_content_key

    try:
        source = local_source_root(declared.resolve())
        info = detect_local_bundle(source) if source.is_dir() else None
        return (bundle_content_key(info),) if info is not None else ()
    except (OSError, ValueError, RuntimeError, AgentPluginError):
        return ()


def declared_bundle_shape(path: Path) -> bool:
    """Whether a declared local dependency *path* is shaped as a packed bundle, asked once
    per command (the server-name preflight and the key probe read the same declared
    paths; a declared source does not change mid-command)."""
    import os

    from ..bundle.local_bundle import looks_like_local_bundle
    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo("install.bundle_trust_keys.declared_bundle_shape")
    key = os.path.normpath(os.path.abspath(os.fspath(path)))
    if memo is not None and key in memo:
        return memo[key]
    shaped = looks_like_local_bundle(Path(path))
    if memo is not None:
        memo[key] = shaped
    return shaped


def native_exec_types(bundle_info: Any) -> tuple[str, ...]:
    """Every executable class the Claude plugin a bundle carries makes live, a server
    the local-bundle route skips included: that route's record lists them, so the key
    ``apm approve --pending`` prints covers what the native plugin of the same bytes runs."""
    from ..bundle.formats import BundleFormat

    if bundle_info.source_dir is None or bundle_info.format != BundleFormat.CLAUDE_PLUGIN.value:
        return ()
    from ..security.trust import native_plugin_exec_types

    return native_plugin_exec_types(Path(bundle_info.source_dir))
