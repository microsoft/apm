"""Where a package's Copilot hook sources deploy: one clean file per source.

The single owner of the Copilot hook file name. :class:`HookIntegrator`
writes to these paths; the executables gate reads them, without writing, to
find files at a withheld package's hook path (:mod:`apm_cli.install.exec_gate`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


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

    A regular file already holding exactly the text this install renders for
    *payload* at this destination is taken over: it is recorded and never
    rewritten (an earlier release that refused a relocated ``COPILOT_HOME``
    could leave it, #7229). Any other file goes to
    ``BaseIntegrator.check_collision`` and stays the user's.
    """
    from apm_cli.integration.hook_integrator import _HOOK_EVENT_MAP
    from apm_cli.integration.hook_native_formats import copilot_hook_text
    from apm_cli.utils.path_security import read_regular_or_none

    try:
        held = read_regular_or_none(target_path)  # sealed-source-exempt: deployed file
    except OSError:
        held = None
    rendered = copilot_hook_text(payload, _HOOK_EVENT_MAP.get("copilot", {}))
    if held is not None and held == rendered.encode("utf-8"):
        rel_key = rel_path.replace("\\", "/")
        if rel_key not in (managed_files or set()) and not integrator.survivor_owns(rel_key):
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
