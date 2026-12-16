"""Which route an imperative ``apm install <bundle>`` takes (#6823).

A Claude-format bundle directory installed for Claude goes through the
dependency pipeline, so ``apm install [-g] <bundle>`` produces exactly what
declaring the same bundle in apm.yml produces at the same scope. The declared
route's owner decides the outcome: native registration for a complete Claude
plugin (``.claude-plugin/plugin.json``), otherwise its loose deploy at project
scope or its named park at user scope. The bundle's ``pack.bundle_files``
manifest is still verified first, as the local-bundle route does, because the
pipeline does not read it. Archives and installs without Claude keep the
local-bundle route.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def declared_bundle_spec(
    bundle_info: Any, package: str, *, target: Any, user_scope: bool, logger: Any
) -> str | None:
    """The dependency spec to install *bundle_info* as a declared dependency, else ``None``.

    At project scope the spec is the path a user would declare, relative to the
    project root (``./`` or ``../``), so a committed apm.yml never carries an
    absolute home path; user scope keeps the absolute path.
    """
    from ..bundle.formats import BundleFormat

    if bundle_info.is_archive or bundle_info.format != BundleFormat.CLAUDE_PLUGIN.value:
        return None
    from ..core.scope import InstallScope, get_manifest_path
    from ..core.target_detection import resolve_manifest_target_decision
    from ..integration.targets import resolve_targets

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    project_root = Path.home() if user_scope else Path.cwd()
    explicit = resolve_manifest_target_decision(
        project_root,
        manifest_path=get_manifest_path(scope),
        explicit_target=target or None,
        user_scope=user_scope,
        auto_detect=False,
        create_config=False,
    ).value
    targets = resolve_targets(
        project_root, user_scope=user_scope, explicit_target=explicit, create_config=False
    )
    if "claude" not in {resolved.name for resolved in targets}:
        return None
    from .bundle_admission import plugin_bundle_integrity

    plugin_bundle_integrity(bundle_info, logger)(False)
    spec = declared_bundle_path(Path(package), user_scope=user_scope)
    if spec.startswith("../"):
        logger.info(f"Recording the bundle outside the project as {spec} in apm.yml")
    return spec


def declared_bundle_path(bundle: Path, *, user_scope: bool) -> str:
    """The apm.yml spec of a bundle folder, as install records it and uninstall finds it.

    Absolute at user scope; at project scope relative to the manifest's
    directory (the source root, which ``--root`` leaves in place).
    """
    import os

    from ..core.scope import InstallScope, get_source_root

    absolute = bundle.resolve()
    if user_scope:
        return str(absolute)
    try:
        relative = Path(
            os.path.relpath(absolute, get_source_root(InstallScope.PROJECT).resolve())
        ).as_posix()
    except ValueError:  # another drive: no relative form exists
        return str(absolute)
    return relative if relative.startswith("../") else f"./{relative}"


PLUGIN_ROOT_VARIABLE = "${CLAUDE_PLUGIN_ROOT}"


def refuse_plugin_root_servers(
    dependencies: list[Any], *, bundle_arg: str, archive: bool, logger: Any
) -> list:
    """Drop bundle MCP servers run from the plugin root; the local-bundle route has none.

    Only a registered Claude plugin gets ``${CLAUDE_PLUGIN_ROOT}`` set, and this
    route registers no plugin, so such a server would be written broken (#6823).
    """
    import json

    fix = (
        f"Unpack it (apm unpack {bundle_arg}) and install the folder for Claude "
        "(apm install --target claude <folder>) to load it as a plugin."
        if archive
        else "Install the bundle folder for Claude (apm install --target claude "
        "<folder>) to load it as a plugin."
    )
    kept = []
    for dependency in dependencies:
        if PLUGIN_ROOT_VARIABLE not in json.dumps(dependency.to_dict(), default=str):
            kept.append(dependency)
            continue
        logger.warning(
            f"Skipped MCP server '{dependency.name}' from {bundle_arg}: it runs from "
            f"{PLUGIN_ROOT_VARIABLE}, which only a registered Claude plugin sets, and "
            f"this install registers no plugin. {fix}"
        )
    return kept
