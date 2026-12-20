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
