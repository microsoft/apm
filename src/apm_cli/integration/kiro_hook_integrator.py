"""Kiro hook transformation helpers.

Kiro stores each hook as its own JSON document under ``.kiro/hooks/``.
This module keeps the target-specific expansion out of ``hook_integrator.py``
so the shared integrator stays under the source-length guardrail.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.install.deployed_paths import user_link_relpath
from apm_cli.integration import write_seam
from apm_cli.integration.hook_bundle import copy_deployed_hook_bundle
from apm_cli.integration.hook_config_io import read_per_file_hook
from apm_cli.integration.hook_integrator import (
    _HOOK_EVENT_MAP,
    HookIntegrationResult,
    _emit_hook_event_diagnostics,
)
from apm_cli.integration.hook_ir import HookBinding, HookHandler
from apm_cli.integration.hook_native_formats import _entries_to_ir, representable_hooks
from apm_cli.integration.write_seam import atomic_write_text
from apm_cli.utils.path_security import ensure_path_within
from apm_cli.utils.paths import portable_relpath

if TYPE_CHECKING:
    from apm_cli.integration.hook_integrator import HookIntegrator

_KIRO_EVENT_MAP = _HOOK_EVENT_MAP["kiro"]


def _safe_hook_slug(value: str, fallback: str = "hook") -> str:
    """Return a stable lowercase slug for generated Kiro hook filenames."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip(".-_").lower()
    return safe or fallback


def _kiro_matcher(binding: HookBinding) -> str | None:
    """Render a neutral matcher into Kiro's scalar matcher field."""
    if binding.matcher:
        return binding.matcher
    patterns = binding.metadata.get("patterns")
    if isinstance(patterns, str) and patterns.strip():
        return patterns.strip()
    if isinstance(patterns, (list, tuple)):
        values = [str(item).strip() for item in patterns if str(item).strip()]
        return "|".join(values) if values else None
    return None


def _kiro_action(handler: HookHandler) -> dict | None:
    """Render one neutral handler in Kiro v1 action form."""
    if handler.command:
        action: dict = {"type": "command", "command": handler.command}
    else:
        prompt = handler.metadata.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return None
        action = {"type": "agent", "prompt": prompt}
    if handler.timeout_seconds is not None:
        action["timeout"] = handler.timeout_seconds
    return action


def _kiro_hook_name(package_name: str, handler: HookHandler, event_name: str, index: int) -> str:
    """Name one Kiro hook after the handler's own ``name``, else its event and position.

    Kiro shows the name in its UI, so the package's label is kept on one line
    without control or format characters, and always follows the package name.
    """
    label = handler.metadata.get("name")
    if isinstance(label, str):
        label = " ".join("".join(c if c.isprintable() else " " for c in label).split())
        if label:
            return f"{package_name} {label}"
    return f"{package_name} {event_name} {index}"


def _kiro_hook_document(
    *,
    name: str,
    event_name: str,
    matcher: str | None,
    action: dict,
) -> dict:
    """Build one current Kiro v1 hook JSON document."""
    hook = {
        "name": name,
        "trigger": event_name,
        "action": action,
    }
    if matcher:
        hook["matcher"] = matcher
    return {"version": "v1", "hooks": [hook]}


def kiro_hook_docs(hooks: dict, package_name: str, hook_file: Path):
    """Yield ``(file name, event, action, document)`` per Kiro hook doc *hooks* render.

    The single owner of the Kiro hook file name: the writer and the read-only
    :func:`kiro_hook_destinations` both name files here. *hooks* is the
    target-representable hooks object of one rewritten source *hook_file*.
    """
    per_event_counts: dict[str, int] = {}
    for raw_event_name, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        event_name = _KIRO_EVENT_MAP.get(raw_event_name, raw_event_name)
        event_slug = _safe_hook_slug(event_name)
        for binding in _entries_to_ir(entries, event_name).bindings:
            matcher = _kiro_matcher(binding)
            for handler in binding.handlers:
                action = _kiro_action(handler)
                if action is None:
                    continue
                per_event_counts[event_name] = per_event_counts.get(event_name, 0) + 1
                index = per_event_counts[event_name]
                doc = _kiro_hook_document(
                    name=_kiro_hook_name(package_name, handler, event_name, index),
                    event_name=event_name,
                    matcher=matcher,
                    action=action,
                )
                file_name = (
                    f"{_safe_hook_slug(package_name)}-{_safe_hook_slug(hook_file.stem)}-"
                    f"{event_slug}-{index}.json"
                )
                yield file_name, event_name, action, doc


def _rewritten_kiro_source(
    integrator: HookIntegrator,
    package_info,
    package_name: str,
    hook_file: Path,
    project_root: Path,
    target,
    user_scope: bool,
):
    """Parse and rewrite one Kiro hook source: ``(document, scripts)``, ``None`` if unparsable."""
    data = integrator._parse_hook_json(hook_file)
    if data is None:
        return None
    deploy_root_for_rewrite = integrator._deploy_root_for_hook_rewrite(project_root, user_scope)
    return integrator._rewrite_hooks_data(
        data,
        package_info.install_path,
        package_name,
        "kiro",
        hook_file_dir=hook_file.parent,
        root_dir=target.root_dir if target else ".kiro",
        deploy_root=deploy_root_for_rewrite,
        home_reference=integrator._home_reference_for_hook_rewrite(target, user_scope),
    )


def kiro_hook_destinations(
    integrator: HookIntegrator,
    package_info,
    project_root: Path,
    target=None,
    *,
    user_scope: bool = False,
) -> list[Path]:
    """Every file :func:`integrate_kiro_hooks` would write for *package_info*.

    Computed from the package's own hook sources through the read-only shared
    selector (no routing refusal, no diagnostics); nothing is written.
    """
    root_dir = target.root_dir if target else ".kiro"
    hooks_dir = project_root / root_dir / "hooks"
    package_name = integrator._get_package_name(package_info, project_root)
    hook_files = integrator.select_deployable_hook_sources(
        package_info.install_path, ("kiro",)
    ).descriptors_for("kiro")
    paths: list[Path] = []
    for hook_file in hook_files:
        source = _rewritten_kiro_source(
            integrator, package_info, package_name, hook_file, project_root, target, user_scope
        )
        if source is None:
            continue
        hooks, _ = representable_hooks(source[0], "kiro", _KIRO_EVENT_MAP)
        paths.extend(
            hooks_dir / name for name, *_ in kiro_hook_docs(hooks, package_name, hook_file)
        )
    return paths


def _write_kiro_hook_docs(
    integrator: HookIntegrator,
    hook_file: Path,
    rewritten: dict,
    hooks_dir: Path,
    project_root: Path,
    package_name: str,
    force: bool,
    managed_files: set | None,
    diagnostics,
    target_paths: list[Path],
    display_payloads: list,
    user_scope: bool = False,
) -> tuple[int, int, int]:
    """Write Kiro hook docs from one source hook file."""
    files_integrated = 0
    files_skipped = 0
    files_adopted = 0
    planning = integrator._overwrite_plan is not None  # the run itself reports and writes (#7743)
    warn_for = None if planning else (package_name, hook_file)
    hooks, _ = representable_hooks(rewritten, "kiro", _KIRO_EVENT_MAP, warn_for)
    if not planning:
        _emit_hook_event_diagnostics(list(hooks.keys()), "kiro", _KIRO_EVENT_MAP)
    for target_filename, event_name, action, doc in kiro_hook_docs(hooks, package_name, hook_file):
        target_path = hooks_dir / target_filename
        ensure_path_within(target_path, hooks_dir)
        # A -g write through a linked ~/.kiro keys by the path the user spelled (#5578).
        rel_path = user_link_relpath(target_path, project_root) or portable_relpath(
            target_path, project_root
        )
        rendered = json.dumps(doc, indent=2) + "\n"

        existing = read_per_file_hook(target_path, project_root, user_scope=user_scope)
        if existing is not None and existing == rendered.encode("utf-8"):
            if planning:
                continue
            write_seam.chmod(target_path, 0o600)
            files_adopted += 1
            target_paths.append(target_path)
            continue
        if integrator.check_collision(
            target_path,
            rel_path,
            managed_files,
            force,
            diagnostics=diagnostics,
        ):
            files_skipped += 1
            continue
        if integrator.keeps_edited_output(
            target_path,
            hook_file,
            rel_path,
            force,
            diagnostics,
            target_paths,
            expected_content=rendered,
        ):
            files_skipped += 1
            continue
        if planning:
            continue

        atomic_write_text(target_path, rendered, new_file_mode=0o600)
        integrator.note_rendered_write(target_path)
        # Keep existing hook files private after updates too.
        write_seam.chmod(target_path, 0o600)
        files_integrated += 1
        target_paths.append(target_path)
        display_payloads.append(
            _display_payload(
                integrator,
                target_filename,
                hook_file,
                event_name,
                action,
                rendered,
            )
        )
    return files_integrated, files_skipped, files_adopted


def _display_payload(
    integrator: HookIntegrator,
    target_filename: str,
    hook_file: Path,
    event_name: str,
    action: dict,
    rendered: str,
) -> dict:
    """Build install-log metadata for one generated Kiro hook file."""
    from apm_cli.hook_contract import display_hook_document

    summary = (
        integrator._summarize_command({"command": action.get("command", "")})
        if action.get("type") == "command"
        else "asks agent"
    )
    return {
        "target_label": ".kiro/hooks/",
        "output_path": target_filename,
        "source_hook_file": hook_file.name,
        "actions": [{"event": event_name, "summary": summary}],
        "rendered_json": display_hook_document(rendered),
    }


def _copy_scripts(
    integrator: HookIntegrator,
    scripts,
    package_path: Path,
    hook_file_dir: Path,
    project_root: Path,
    managed_files,
    force: bool,
    diagnostics,
    target_paths: list[Path],
    hook_descriptor_files: set[Path],
    source_plan=None,
    selected_bundle_files: frozenset[Path] | None = None,
) -> tuple[int, int]:
    """Copy Kiro hook scripts and return copied/adopted counts."""
    copy_result = copy_deployed_hook_bundle(
        integrator,
        package_path=package_path,
        hook_file_dir=hook_file_dir,
        project_root=project_root,
        scripts=scripts,
        managed_files=managed_files,
        force=force,
        diagnostics=diagnostics,
        target_paths=target_paths,
        hook_descriptor_files=hook_descriptor_files,
        source_plan=source_plan,
        selected_bundle_files=selected_bundle_files,
    )
    return copy_result.scripts_copied, copy_result.files_adopted


def integrate_kiro_hooks(
    integrator: HookIntegrator,
    package_info,
    project_root: Path,
    *,
    force: bool = False,
    managed_files: set | None = None,
    diagnostics=None,
    target=None,
    user_scope: bool = False,
    source_plan=None,
) -> HookIntegrationResult:
    """Integrate hooks as one Kiro JSON file per hook action."""
    from apm_cli.integration.hook_root_rule import hook_writer_reaches

    root_dir = target.root_dir if target else ".kiro"
    target_dir = project_root / root_dir
    if not hook_writer_reaches("kiro", target_dir, auto_create=False):
        return HookIntegrationResult(0, 0, 0, [])

    package_name = integrator._get_package_name(package_info, project_root)
    hook_sources = integrator.select_hook_sources_for_target(
        package_info,
        "kiro",
        source_plan=source_plan,
    )
    hook_files = hook_sources.descriptors_for("kiro")
    if not hook_files:
        return HookIntegrationResult(0, 0, 0, [])

    hooks_dir = target_dir / "hooks"
    write_seam.mkdir(hooks_dir, parents=True, exist_ok=True)
    files_integrated = 0
    files_skipped = 0
    files_adopted = 0
    scripts_copied = 0
    scripts_adopted = 0
    target_paths: list[Path] = []
    display_payloads: list = []

    for hook_file in hook_files:
        source = _rewritten_kiro_source(
            integrator, package_info, package_name, hook_file, project_root, target, user_scope
        )
        if source is None:
            continue
        rewritten, scripts = source
        written, skipped, adopted = _write_kiro_hook_docs(
            integrator,
            hook_file,
            rewritten,
            hooks_dir,
            project_root,
            package_name,
            force,
            managed_files,
            diagnostics,
            target_paths,
            display_payloads,
            user_scope,
        )
        files_integrated += written
        files_skipped += skipped
        files_adopted += adopted
        if integrator._overwrite_plan is not None:
            continue
        copied, adopted_scripts = _copy_scripts(
            integrator,
            scripts,
            package_info.install_path,
            hook_file.parent,
            project_root,
            managed_files,
            force,
            diagnostics,
            target_paths,
            set(hook_files),
            source_plan,
            hook_sources.bundle_for("kiro"),
        )
        scripts_copied += copied
        scripts_adopted += adopted_scripts

    return HookIntegrationResult(
        files_integrated=files_integrated,
        files_updated=0,
        files_skipped=files_skipped,
        target_paths=target_paths,
        scripts_copied=scripts_copied,
        files_adopted=files_adopted + scripts_adopted,
        display_payloads=display_payloads,
    )
