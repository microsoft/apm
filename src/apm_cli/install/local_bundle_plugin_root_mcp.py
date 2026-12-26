"""Refuse a packed plugin-root MCP server the bundle route cannot install (#6823).

The bundle route writes MCP entries loose with no plugin root bound, so a
``${CLAUDE_PLUGIN_ROOT}`` server would be reported configured yet never
start. Refuse before any deployment write and name the declared-path route,
which binds the root, instead. Servers trust or policy already withheld, and
servers no MCP-capable target receives, do not refuse.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

from ..core.remediation import PACKED_BUNDLE_PLUGIN_ROOT_MCP, delimiter
from ..deps.plugin_root_render import PLUGIN_ROOT_PLACEHOLDER, contains_plugin_root
from ..utils.diagnostics import printable_ascii_text
from .errors import DirectDependencyError
from .local_bundle_paths import bundle_mcp_runtimes, mcp_writes_admitted

_ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".zip")


def refuse_plugin_root_bundle_mcp(
    bundle_info: Any,
    bundle_arg: str,
    mcp_deps: Any,
    targets: Any,
    *,
    manifest_path: Path,
    project_root: Path,
    user_scope: bool,
) -> None:
    """Raise when a packed plugin-root MCP server would be written unresolved.

    A policy-blocked dry run previews only the policy refusal: policy already
    prevents every MCP write, so the plugin-root refusal stays out of it.
    Only runtimes that can receive MCP servers count, narrowed by each
    server's own ``targets:`` as the write narrows them.
    """
    if not mcp_writes_admitted():
        return
    candidates = [dep for dep in mcp_deps if contains_plugin_root(dep.to_dict())]
    if not candidates:
        return
    from ..integration.mcp_integrator_install import mcp_dependency_runtimes

    runtimes = bundle_mcp_runtimes(targets, project_root, user_scope=user_scope)
    blocked = [dep for dep in candidates if mcp_dependency_runtimes(dep, runtimes)]
    if not blocked:
        return

    if bundle_info.is_archive:
        root_name, flat = _archive_root(bundle_info, bundle_arg)
        declared = str(Path.cwd() / root_name) if user_scope else f"./{root_name}"
        steps = _extract_steps(bundle_arg, root_name, flat=flat, blocked=blocked)
    else:
        from .local_bundle_handler import bundle_source

        declared = bundle_source(bundle_arg) if user_scope else _declared_folder(bundle_arg)
        steps = ""
    # json.dumps keeps a non-ASCII folder name exact while the printed
    # declaration stays ASCII and YAML reads it back unchanged.
    yaml_path = json.dumps(declared, ensure_ascii=True)
    manifest = "apm.yml" if not user_scope else printable_ascii_text(str(manifest_path))
    steps += f"add '- path: {yaml_path}' under dependencies.apm in {manifest}"
    steps += _claude_target_step(manifest_path, project_root, user_scope=user_scope)
    servers = ", ".join(f"'{printable_ascii_text(dep.name)}'" for dep in blocked)
    remedy = PACKED_BUNDLE_PLUGIN_ROOT_MCP.bind(steps=steps, servers=servers)
    raise DirectDependencyError(
        f"Cannot install MCP server {servers} from this packed Claude bundle: "
        "it runs from ${CLAUDE_PLUGIN_ROOT}, which the bundle install route "
        "cannot resolve, so the server would not start. "
        f"Nothing was installed. {remedy.sentence()}"
    )


def _declared_folder(bundle_arg: str) -> str:
    """The folder as a local-path declaration, ``./``-prefixed when needed.

    A value ``DependencyReference.is_local_path`` does not recognise -- a
    bare name, ``my-plugin/``, ``sub/my-plugin`` -- reads in the printed
    ``- path:`` as a package name, not the folder beside apm.yml the steps
    just named.
    """
    from ..models.dependency.reference import DependencyReference

    if bundle_arg and not DependencyReference.is_local_path(bundle_arg):
        return f"./{bundle_arg}"
    return bundle_arg


def _claude_target_step(manifest_path: Path, project_root: Path, *, user_scope: bool) -> str:
    """The add-claude-to-targets step the declared route needs, if any.

    The printed follow-up is ``apm install --target claude``; whether that
    run's MCP write reaches claude is the overlay's own decision
    (``mcp_service_decision``, the exact projection of
    ``team_service_decision``), for a declared ``targets:`` and for a team
    inferred from git alike. When it drops claude, the steps must first
    make claude a team target: an explicit list just gains claude, while
    an inferred team has no line to edit, so the whole ``targets:`` line
    is printed, recorded team and claude together. Outside git, in user
    scope, or in a new project the printed install already selects claude.
    """
    if user_scope:
        return ""
    from types import SimpleNamespace

    from ..core.scope import InstallScope
    from ..core.target_detection import FLAG_TARGET_SOURCE, EffectiveTargetDecision
    from ..models.apm_package import APMPackage
    from .overlay_services import mcp_service_decision
    from .team_split import manifest_split

    try:
        package = APMPackage.from_apm_yml(manifest_path, create_config=False)
        split = manifest_split(project_root, package, "claude")
        decision = EffectiveTargetDecision("claude", FLAG_TARGET_SOURCE)
        ctx = SimpleNamespace(
            project_root=project_root,
            scope=InstallScope.PROJECT,
            apm_package=package,
            target_decision=decision,
            target_override="claude",
            # The follow-up run's stated harness outside the team is its
            # personal harness, as the targets phase would record it.
            personal_targets=split.outside,
        )
        served = mcp_service_decision(ctx, decision, package)
    except Exception:  # an unreadable manifest never masks the refusal
        return ""
    if served is not None and "claude" in (served.canonical_targets or ()):
        return ""
    if split.mode == "inferred":
        recorded = [name for name in split.declared or () if name != "claude"]
        return f", then add 'targets: [{', '.join([*recorded, 'claude'])}]' to apm.yml"
    return ", then add 'claude' to targets in apm.yml"


def _archive_root(bundle_info: Any, bundle_arg: str) -> tuple[str, bool]:
    """The folder extracting the archive creates, and whether it is flat.

    A nested archive carries its root folder; a flat one (``plugin.json`` at
    the archive root) extracts into a folder named after the archive, never
    the temporary extraction directory.
    """
    source_dir = Path(bundle_info.source_dir)
    temp_dir = getattr(bundle_info, "temp_dir", None)
    if temp_dir is not None and source_dir == Path(temp_dir):
        return _archive_stem(bundle_arg, bundle_info), True
    return source_dir.name, False


def _archive_stem(bundle_arg: str, bundle_info: Any) -> str:
    """A deterministic folder name from the archive file name."""
    name = re.split(r"[/\\]", bundle_arg)[-1]
    lowered = name.lower()
    for suffix in _ARCHIVE_SUFFIXES:
        if lowered.endswith(suffix):
            name = name[: -len(suffix)]
            break
    name = re.sub(r"\.{2,}", "-", name)
    while name[:1] in (" ", ".", "-"):
        name = name.removeprefix(name[:1])
    while name[-1:] in (" ", ".", "-"):
        name = name.removesuffix(name[-1:])
    if not name:
        name = str(getattr(bundle_info, "package_id", "") or "bundle")
    return name


def _extract_steps(bundle_arg: str, root_name: str, *, flat: bool, blocked: Any) -> str:
    """The printed extraction steps, restoring executable bits a ZIP drops."""
    shown_arg = shlex.quote(printable_ascii_text(bundle_arg))
    shown_root = shlex.quote(printable_ascii_text(root_name))
    if bundle_arg.lower().endswith(".zip"):
        extract = f"python3 -m zipfile -e {shown_arg} {shown_root if flat else '.'}"
    elif flat:
        extract = f"mkdir -p {shown_root} && tar -xzf {shown_arg} -C {shown_root}"
    else:
        extract = f"tar -xzf {shown_arg}"
    quote = delimiter(extract)
    steps = f"extract the bundle in this folder with {quote}{extract}{quote}, then "
    if bundle_arg.lower().endswith(".zip"):
        # zipfile extraction discards the stored 0755; name the server files
        # so following the steps leaves a directly invoked server runnable.
        paths = _command_paths(blocked)
        if paths:
            shown = " ".join(
                shlex.quote(printable_ascii_text(f"{root_name}{path}")) for path in paths
            )
            chmod = f"chmod +x {shown}"
            quote = delimiter(chmod)
            steps += f"make the server executable with {quote}{chmod}{quote}, then "
    return steps


def _command_paths(blocked: Any) -> list[str]:
    """Plugin-root-relative command paths the blocked servers execute, in order.

    Only a server's whole ``command`` value counts: args, env and every other
    field are read, not executed, so naming them would make the printed step
    fail on a missing data path and chmod files that need no executable bit
    (an interpreter's script arg included). The whole value is taken, so a
    file name holding a space is named entire rather than truncated at it;
    parent segments never name a file inside the extracted bundle.
    """
    prefix = f"{PLUGIN_ROOT_PLACEHOLDER}/"
    paths: list[str] = []
    for dep in blocked:
        command = getattr(dep, "command", None)
        if not isinstance(command, str) or not command.startswith(prefix):
            continue
        path = command[len(PLUGIN_ROOT_PLACEHOLDER) :]
        if path in ("", "/") or path.endswith("/") or ".." in path.split("/"):
            continue
        if path not in paths:
            paths.append(path)
    return paths
