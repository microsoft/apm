"""Where a package's Copilot hook sources deploy: one clean file per source.

The single owner of the Copilot hook file name. :class:`HookIntegrator`
writes to these paths; the executables gate reads them, without writing, to
find files at a withheld package's hook path (:mod:`apm_cli.install.exec_gate`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apm_cli.utils.paths import portable_relpath


def copilot_hook_target(hooks_dir: Path, package_name: str, hook_file: Any) -> Path:
    """The clean, package-namespaced file a Copilot hook source deploys to."""
    return hooks_dir / f"{package_name}-{Path(hook_file).stem}.json"


def copilot_hook_destinations(
    integrator: Any, package_info: Any, project_root: Path, target: Any = None
) -> list[Path]:
    """Every file ``integrate_package_hooks`` would write for *package_info*.

    Computed from the package's own hook sources through the read-only shared
    selector (no routing refusal); nothing is written.
    """
    package_name = integrator._get_package_name(package_info, project_root)
    hook_files = integrator.select_deployable_hook_sources(
        package_info.install_path, ("copilot",)
    ).descriptors_for("copilot")
    hooks_dir = project_root / (target.root_dir if target else ".github") / "hooks"
    return [copilot_hook_target(hooks_dir, package_name, f) for f in hook_files]


def plan_copilot_hooks(
    integrator: Any,
    package_info: Any,
    project_root: Path,
    target: Any,
    *,
    force: bool,
    managed_files: set | None,
    diagnostics: Any,
    user_scope: bool,
    source_plan: Any,
) -> None:
    """Judge each Copilot hook file a package would write, and write nothing (#7793).

    Renders as ``HookIntegrator.integrate_package_hooks`` does and asks the same
    overwrite gate, which records a file it would keep on the integrator's plan.
    The run itself reports a source or payload it cannot use.
    """
    from apm_cli.install.retired_renders import keeps_stale_render, note_render_inputs
    from apm_cli.integration.hook_config_io import read_per_file_hook
    from apm_cli.integration.hook_integrator import _HOOK_EVENT_MAP
    from apm_cli.integration.hook_native_formats import (
        copilot_hook_text,
        representable_hooks,
        validate_copilot_payload,
    )

    event_map = _HOOK_EVENT_MAP.get("copilot", {})
    package_name = integrator._get_package_name(package_info, project_root)
    root_dir = target.root_dir if target else ".github"
    for hook_file in integrator.select_hook_sources_for_target(
        package_info, "copilot", source_plan=source_plan
    ).descriptors_for("copilot"):
        data = integrator._parse_hook_json(hook_file)
        if data is None:
            continue
        payload, _scripts = integrator._rewrite_hooks_data(
            data,
            package_info.install_path,
            package_name,
            "vscode",
            hook_file_dir=hook_file.parent,
            root_dir=root_dir,
            deploy_root=integrator._deploy_root_for_hook_rewrite(project_root, user_scope),
            home_reference=integrator._home_reference_for_hook_rewrite(target, user_scope),
        )
        target_path = copilot_hook_target(
            project_root / root_dir / "hooks", package_name, hook_file
        )
        rel_path = portable_relpath(target_path, project_root)
        read_per_file_hook(target_path, project_root, user_scope=user_scope)
        rendered = copilot_hook_text(payload, event_map)
        if validate_copilot_payload(json.loads(rendered)) or integrator.check_collision(
            target_path, rel_path, managed_files, force, diagnostics=diagnostics
        ):
            continue
        hooks, _ = representable_hooks(payload, "copilot", event_map)
        note_render_inputs(
            "copilot", "hooks", target_path, payload=dict(payload), hooks=hooks, event_map=event_map
        )
        if not keeps_stale_render(target_path, rendered, record=False):
            integrator.keeps_edited_output(
                target_path, hook_file, rel_path, force, diagnostics, [], expected_content=rendered
            )


def kept_unmanaged_hook_file(
    integrator: Any,
    target_path: Path,
    rel_path: str,
    payload: dict,
    managed_files: set | None,
    force: bool,
    diagnostics: Any,
) -> bool:
    """Whether the Copilot hook file at *target_path* is kept as another owner's file.

    ``BaseIntegrator.check_collision`` decides, as before, with one exception
    (#7229): a local-bundle install at user scope into a relocated
    ``COPILOT_HOME`` (``integrator.relocated_hook_roots``) adopts an unrecorded
    regular file the user owns, with no other link to it, that already holds
    exactly the text this install renders there. An earlier release that
    refused that root could leave such a file; it is recorded, never rewritten.
    """
    if _adopts_left_hook_file(integrator, target_path, rel_path, payload, managed_files):
        from apm_cli.utils.console import _rich_info
        from apm_cli.utils.diagnostics import printable_ascii_text

        shown = printable_ascii_text(str(target_path))
        _rich_info(
            f"Adopted {shown}: it already holds the hook file this install writes.",
            symbol="info",
        )
        return False
    return integrator.check_collision(
        target_path, rel_path, managed_files, force, diagnostics=diagnostics
    )


def _adopts_left_hook_file(
    integrator: Any, target_path: Path, rel_path: str, payload: dict, managed_files: set | None
) -> bool:
    roots = getattr(integrator, "relocated_hook_roots", ())
    if not any(target_path.is_relative_to(root) for root in roots):
        return False
    rel_key = rel_path.replace("\\", "/")
    if rel_key in (managed_files or set()) or integrator.survivor_owns(rel_key):
        return False
    from apm_cli.integration.hook_integrator import _HOOK_EVENT_MAP
    from apm_cli.integration.hook_native_formats import copilot_hook_text

    held = _sole_owned_bytes(target_path)
    rendered = copilot_hook_text(payload, _HOOK_EVENT_MAP.get("copilot", {}))
    if held is None or held != rendered.encode("utf-8"):
        return False
    return not integrator._lost_same_name_claim(target_path, rel_path, None, contested=False)


def _sole_owned_bytes(path: Path) -> bytes | None:
    """*path*'s bytes when it is a regular file the user owns with no other link, else ``None``."""
    import os

    from apm_cli.utils.path_security import open_regular_file

    try:
        with open_regular_file(path) as handle:  # sealed-source-exempt: deployed file
            info = os.fstat(handle.fileno())
            owned = os.name == "nt" or info.st_uid == os.getuid()
            return handle.read() if owned and info.st_nlink == 1 else None
    except OSError:
        return None
