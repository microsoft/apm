"""Helpers for deploying hook script bundles."""

import functools
import json
import logging
import os
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePath

from apm_cli.install.cache_pin import MARKER_FILENAME
from apm_cli.install.deployed_paths import (
    deployed_path_entry,
    refuse_symlinked_deploy,
    user_link_relpath,
)
from apm_cli.integration import write_seam
from apm_cli.integration.base_integrator import BaseIntegrator
from apm_cli.integration.hook_native_formats import (
    hook_module_type_metadata,
    is_hook_module_type_metadata,
    node_module_type,
)
from apm_cli.utils.content_hash import content_hash_of_bytes
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    read_regular_file,
    refuse_foreign_user_link,
    user_link_policy_active,
)
from apm_cli.utils.paths import portable_relpath

_HOOK_SCRIPT_EXTENSIONS = {".js", ".mjs", ".cjs", ".ts"}
# Targets whose hook loader scans the deployed bundle for JSON descriptors, so
# the bundle deploys no JSON assets and no module-type package.json.
_JSON_EXCLUDING_HOOK_TARGETS = frozenset({"copilot"})
_log = logging.getLogger(__name__)


def hook_bundle_deploys_json(target_name: str) -> bool:
    """Return True when *target_name*'s hook bundle deploys JSON and module metadata."""
    return target_name not in _JSON_EXCLUDING_HOOK_TARGETS


def is_deployed_hook_module_metadata(
    path: PurePath,
    text: str,
    *,
    target_name: str,
    recorded_hash: str | None,
) -> bool:
    """Return True for module metadata this bundle deploy wrote, still unedited (#4921).

    Hook bundle deploy writes a module-type ``package.json`` beside JavaScript
    hooks and deploys nested copies with their scripts (#2950). Neither defines
    hooks. Only a ``package.json`` whose *text* holds just a Node module type,
    on a target whose bundle deploys it, and still hashes to the value recorded
    at deploy, qualifies; anything else stays a hook candidate.
    """
    if (
        path.name != "package.json"
        or recorded_hash is None
        or not hook_bundle_deploys_json(target_name)
        or content_hash_of_bytes(text.encode("utf-8")) != recorded_hash
    ):
        return False
    try:
        return is_hook_module_type_metadata(json.loads(text))
    except ValueError:
        return False


@dataclass
class HookBundleCopyResult:
    """Counters for deployed hook bundle file copies."""

    scripts_copied: int = 0
    files_adopted: int = 0


def _hook_source_root(
    package_path: Path,
    hook_file_dir: Path | None,
    source_file: Path,
) -> Path:
    """Return the hooks directory that should deploy with a script."""
    candidates: list[Path] = []
    if hook_file_dir is not None:
        candidates.append(hook_file_dir)
    candidates.extend((package_path / "hooks", package_path / ".apm" / "hooks"))

    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        try:
            source_file.relative_to(candidate)
        except ValueError:
            continue
        return candidate
    return source_file.parent


def _target_root_for_hook_source(
    target_script: Path,
    source_file: Path,
    source_root: Path,
) -> Path:
    """Return the deployed directory corresponding to a source hooks root."""
    source_rel = source_file.relative_to(source_root)
    target_root = target_script
    for _part in source_rel.parts:
        target_root = target_root.parent
    return target_root


def governing_package_json(package_path: Path, hook_source_root: Path) -> Path | None:
    """The ``package.json`` whose ``type`` governs *hook_source_root*, nearest first.

    A sealed ``package.json`` deleted or left dangling after its seal is refused,
    never skipped: skipping it would silently make the hooks commonjs.
    """
    return module_type_lookup(package_path, hook_source_root)[0]


def module_type_lookup(
    package_path: Path, hook_source_root: Path
) -> tuple[Path | None, list[Path]]:
    """The governing ``package.json`` and every level the lookup passed as absent.

    One probe per level answers both (#6825 review): a seal binds the file and
    records the passed levels from the same snapshot, so a ``package.json``
    created between two walks can never be left neither bound nor absent.
    """
    from apm_cli.utils.sealed_probe import sealed_absent, sealed_member_present

    passed: list[Path] = []
    for package_json in package_json_chain(package_path, hook_source_root):
        if sealed_absent(package_json):
            passed.append(package_json)
            continue  # judged absent when the hook was sealed (#6802)
        if package_json.exists() or sealed_member_present(package_json):
            return package_json, passed
        passed.append(package_json)
    return None, passed


def package_json_chain(package_path: Path, hook_source_root: Path) -> list[Path]:
    """Every ``package.json`` the module-type lookup may consult, nearest first."""
    chain = []
    current = hook_source_root
    while True:
        chain.append(current / "package.json")
        if current in (package_path, current.parent):
            return chain
        current = current.parent


def _hook_module_type(package_path: Path, hook_source_root: Path) -> str:
    """Return the Node module type that governs a source hooks root.

    The metadata is contained, not link-refused: a link resolving inside the
    package reads its target, while one resolving outside it or a non-regular
    file (a FIFO is opened non-blocking and refused) counts as absent.
    """
    package_json = governing_package_json(package_path, hook_source_root)
    if package_json is None:
        return node_module_type(None)
    try:
        from apm_cli.utils.sealed_probe import verified_bytes

        # The seal is asked for the path itself (#6704), before resolving it: a
        # sealed package.json swapped for a link is refused, never read through it.
        raw = verified_bytes(package_json)
        if raw is None:
            raw = read_regular_file(ensure_path_within(package_json, package_path))
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, PathTraversalError):
        return node_module_type(None)
    package_type = data.get("type") if isinstance(data, dict) else None
    return node_module_type(package_type)


def _same_text(path: Path, content: str, root: Path, *, user_scope: bool = False) -> bool:
    """Return True when path already contains content.

    Read through the per-file hook reader: a FIFO, socket or device is refused
    by name instead of waited on or overwritten (#5626).
    """
    from apm_cli.integration.hook_config_io import read_per_file_hook

    return read_per_file_hook(path, root, user_scope=user_scope) == content.encode("utf-8")


def _is_root_hook_descriptor(
    source_file: Path, source_root: Path, descriptor_files: set[Path]
) -> bool:
    """Return True for root-level hook manifests that should not deploy."""
    if source_file in descriptor_files:
        return True
    if source_file.parent != source_root or source_file.suffix.lower() != ".json":
        return False
    stem = source_file.stem.lower()
    return stem == "hooks" or stem.startswith("hooks-") or stem.endswith("-hooks")


def _walk_dereferencing(source_root: Path, package_root: Path) -> list[Path]:
    """List files under *source_root* as local materialization lays them out.

    In-package symlinks (files and directories) appear under their link
    names, as the local package copy dereferences them; a link that escapes
    *package_root*, dangles or cycles raises ``PathTraversalError``, as that
    copy aborts.
    """
    package_root = package_root.resolve()
    found: list[Path] = []
    pending = [(source_root, frozenset({source_root.resolve()}))]
    while pending:
        directory, visited = pending.pop()
        for entry in directory.iterdir():
            target = entry
            if entry.is_symlink():
                try:
                    target = ensure_path_within(entry.resolve(strict=True), package_root)
                except OSError as exc:
                    raise PathTraversalError(f"Unresolvable hook bundle link {entry}") from exc
            if target.is_dir():
                if target.resolve() in visited:
                    raise PathTraversalError(f"Circular hook bundle link {entry}")
                pending.append((entry, visited | {target.resolve()}))
            elif target.is_file():
                found.append(entry)
    return sorted(found)


def iter_deployable_hook_bundle_files(
    source_root: Path,
    *,
    descriptor_files: set[Path] | None = None,
    exclude_json_files: bool = False,
    include_package_metadata: bool = False,
    dereference_within: Path | None = None,
) -> Iterator[Path]:
    """Yield source files that hook bundle materialization may copy.

    With *dereference_within*, in-package symlinks are followed as the local
    package copy follows them (see :func:`_walk_dereferencing`).

    The hooks root's own ``package.json`` is skipped (the deployed module-type
    sidecar replaces it) unless *include_package_metadata*; a nested
    ``package.json`` is module metadata for its directory and deploys with the
    scripts it governs (#2950).
    """
    descriptors = descriptor_files or set()
    candidates = (
        sorted(source_root.rglob("*"))
        if dereference_within is None
        else _walk_dereferencing(source_root, dereference_within)
    )
    for source_file in candidates:
        if exclude_json_files and source_file.suffix.lower() == ".json":
            _log.debug(
                "Skipping JSON hook bundle asset %s for recursive-scanner target",
                source_file,
            )
            continue
        if (
            (source_file.is_symlink() and dereference_within is None)
            or not source_file.is_file()
            or source_file.name == MARKER_FILENAME
            or (
                source_file.name == "package.json"
                and source_file.parent == source_root
                and not include_package_metadata
            )
            or _is_root_hook_descriptor(source_file, source_root, descriptors)
        ):
            continue
        yield source_file


def _written_path(target_file: Path, checked: Path) -> Path:
    """Return the path a completed write is reported and receipted under.

    The lexically normalized destination keeps the spelling every other
    destination uses (no symlink resolution of the root); a '..' detour
    through a missing directory is unreadable as spelled, so it is collapsed.
    Falls back to the containment-checked path when the two disagree.
    """
    normalized = Path(os.path.normpath(target_file))
    return normalized if normalized.resolve() == checked else checked


@functools.cache
def relocatable_hook_targets() -> frozenset[str]:
    """Targets that deploy hooks at user scope into a home a variable may relocate.

    Derived from the harness user-root owner (``USER_ROOT_VARIABLES``) and the
    target registry, never listed by hand.
    """
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES

    return frozenset(
        name
        for name in USER_ROOT_VARIABLES
        if name in KNOWN_TARGETS and KNOWN_TARGETS[name].supports_at_user_scope("hooks")
    )


def hook_containment_root(target, project_root: Path) -> Path:
    """Return the root a target's deployed hook bundle must stay within (#4772, #7229).

    A hook target whose user root an absolute variable relocated outside the
    deploy root (``CLAUDE_CONFIG_DIR``, ``CODEX_HOME``, ``COPILOT_HOME``: see
    :func:`relocatable_hook_targets`) is contained by that directory, so hooks
    deploy where the harness reads them. Every other target keeps
    *project_root*; so does a relocated root at the filesystem root or at an
    ancestor of HOME, which therefore stays refused as before.
    """
    root = getattr(target, "managed_deploy_root", None)
    relocatable = getattr(target, "name", None) in relocatable_hook_targets()
    if not relocatable or root is None or not root.is_absolute():
        return project_root
    return root if _admitted_relocated_root(root) else project_root


def decide_relocated_hook_folders(target, project_root: Path, package_name: str) -> None:
    """Decide a relocated hook root's folders before any hook write (#7229).

    Only a root an absolute variable relocated (an absolute ``root_dir``) of a
    target whose hook files :func:`hook_containment_root` contains is judged
    here, against that same containment root the copy step uses: the hook file
    folder and the package's script folder. A relocated root that is refused
    (the filesystem root, an ancestor of HOME) is contained by HOME instead, so
    it is refused before anything is written. Every other target and root keeps
    its checks where the files are written.
    """
    name = getattr(target, "name", None)
    if name not in relocatable_hook_targets() or not Path(target.root_dir).is_absolute():
        return
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    root = hook_containment_root(target, project_root)
    scripts = project_root / hook_scripts_parent(name, target.root_dir) / package_name
    for folder in (project_root / target.root_dir / "hooks", scripts):
        refuse_foreign_user_link(folder)  # a link the user policy refuses is named first
        ensure_path_within(folder, root)


def _admitted_relocated_root(root: Path) -> bool:
    """Whether *root* is neither the filesystem root nor HOME or an ancestor of it.

    Decided once per command: every hook file a command copies asks again.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("hook-relocated-root")
    if memo is not None and root in memo:
        return memo[root]
    resolved = root.resolve()
    admitted = resolved != Path(resolved.anchor) and not (
        Path.home().resolve().is_relative_to(resolved)
    )
    if memo is not None:
        memo[root] = admitted
    return admitted


def hook_cleanup_root(target, project_root: Path) -> Path | None:
    """Return the root an emptied hook file may be deleted under (#4945).

    The :func:`hook_containment_root` of *target*. An outside-HOME Claude root
    that is itself a symlink, as configured or as stored, may have been
    redirected since install, so it yields ``None``: the cleanup rewrites the
    file in place, never deletes it. A configured root that is the user's own
    link (``-g`` link policy) and still resolves to the stored root is the root
    install wrote through, so its files are removed through it (#7289).
    """
    from apm_cli.integration.targets import configured_user_root

    root = hook_containment_root(target, project_root)
    if root == project_root:
        return root
    try:
        # The scope resolver stores the resolved path; the configured one keeps the link.
        configured = configured_user_root(target.name)
    except PathTraversalError:
        return None
    if _linked_root(root, configured) and not _users_link_to(root, configured):
        return None
    return root


def _users_link_to(root: Path, configured: Path | None) -> bool:
    """Whether *configured* is a link the ``-g`` policy follows (the user's own, never into a
    package or APM's trees) that still resolves to the stored *root* (#7355)."""
    from apm_cli.utils.path_security import owned_link_target
    from apm_cli.utils.user_link_policy import USER_LINK_ROOTS

    if configured is None or root.is_symlink() or not USER_LINK_ROOTS.get():
        return False
    target = owned_link_target(Path(os.path.normpath(configured)))
    return target is not None and os.path.realpath(target) == os.path.realpath(root)


def _linked_root(root: Path, configured: Path | None) -> bool:
    """Whether the stored or configured relocated root is a link; read once per command."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("hook-cleanup-root-link")
    key = (root, configured)
    if memo is not None and key in memo:
        return memo[key]
    linked = root.is_symlink() or bool(
        configured and Path(os.path.normpath(configured)).is_symlink()
    )
    if memo is not None:
        memo[key] = linked
    return linked


def copy_deployed_hook_bundle(
    integrator: BaseIntegrator,
    *,
    package_path: Path,
    hook_file_dir: Path | None,
    project_root: Path,
    scripts: list[tuple[Path, str]],
    managed_files: set | None,
    force: bool,
    diagnostics=None,
    target_paths: list[Path],
    hook_descriptor_files: set[Path] | None = None,
    exclude_json_files: bool = False,
    source_plan=None,
    selected_bundle_files: frozenset[Path],
    target=None,
) -> HookBundleCopyResult:
    """Copy each referenced script's whole hooks root and module type.

    When exclude_json_files is True, source JSON assets and the generated
    package.json sidecar are not written. Use this for targets whose hook
    loader recursively scans the deployment directory for JSON hook
    descriptors (e.g. Copilot/VS Code), where package metadata or a nested
    configuration file would be mistaken for a hook descriptor. Hook packages
    that need ES module support on such targets should use the .mjs file
    extension instead; without the sidecar, Node.js treats bare .js files as
    CommonJS.
    """
    result = HookBundleCopyResult()
    containment = hook_containment_root(target, project_root)

    def entry(path: Path) -> str:
        """The lock entry for *path*: an external target root uses its locator."""
        if containment == project_root:
            return user_link_relpath(path, project_root) or portable_relpath(path, project_root)
        return deployed_path_entry(path, project_root, [target])

    package_path = package_path.resolve()
    if hook_file_dir is not None:
        hook_file_dir = hook_file_dir.resolve()
    selected_bundle_files = frozenset(path.resolve() for path in selected_bundle_files)
    source_target_roots: dict[tuple[Path, Path], str] = {}
    root_has_js_hook: dict[tuple[Path, Path], bool] = {}
    command_targets = {project_root / target_rel for _source_file, target_rel in scripts}
    descriptor_files = {path.resolve() for path in hook_descriptor_files or set()}

    for source_file, target_rel in scripts:
        target_script = project_root / target_rel
        source_root = _hook_source_root(package_path, hook_file_dir, source_file)
        target_root = _target_root_for_hook_source(
            target_script,
            source_file,
            source_root,
        )
        source_target_roots[(source_root, target_root)] = _hook_module_type(
            package_path,
            source_root,
        )
        root_has_js_hook.setdefault((source_root, target_root), False)

    copy_plan: dict[str, tuple[Path, Path]] = {}
    files_by_ancestor: dict[Path, list[Path]] = defaultdict(list)
    for source_file in selected_bundle_files:
        current = source_file.parent
        while current.is_relative_to(package_path):
            files_by_ancestor[current].append(source_file)
            if current == package_path:
                break
            current = current.parent
    for source_root, target_root in source_target_roots:
        for source_file in files_by_ancestor.get(source_root, ()):
            if source_file in descriptor_files:
                continue
            if source_plan is not None and not source_plan.includes(
                portable_relpath(source_file, source_plan.source_root)
            ):
                continue
            source_rel = source_file.relative_to(source_root)
            target_file = target_root / source_rel
            if user_link_policy_active():  # a link -g must not follow is named first (R81)
                refuse_symlinked_deploy(target_file, project_root)
            ensure_path_within(target_file, containment)
            copy_plan[entry(target_file)] = (target_file, source_file)
            if source_file.suffix.lower() in _HOOK_SCRIPT_EXTENSIONS:
                root_has_js_hook[(source_root, target_root)] = True

    for target_rel, (target_file, source_file) in copy_plan.items():
        # Write through the resolved path: an out-and-back '..' destination
        # passes containment but would mkdir its detour outside the root.
        checked = ensure_path_within(target_file, containment)
        if integrator.try_adopt_identical(target_file, source_file, target_paths):
            integrator.note_hook_source(source_file)
            if integrator.receipted_unchanged(target_file):
                continue  # unchanged since APM wrote it: not an adoption (RA-007)
            # A managed script already holding the source bytes is APM's: record
            # the receipt the skipped copy would have (#4184, #3701).
            if managed_files and target_rel in managed_files:
                integrator.note_rendered_write(target_file)
            if target_file in command_targets:
                result.files_adopted += 1
            continue
        if integrator.check_collision(
            target_file,
            target_rel,
            managed_files,
            force,
            diagnostics=diagnostics,
        ):
            continue
        # An edited copied script is kept like any managed file (#4626).
        if integrator.keeps_edited_output(
            target_file, source_file, target_rel, force, diagnostics, target_paths
        ):
            integrator.note_hook_source(source_file)
            continue
        refuse_foreign_user_link(target_file)
        write_seam.mkdir(checked.parent, parents=True, exist_ok=True)
        write_seam.copy2(source_file, checked)
        written = _written_path(target_file, checked)
        integrator.note_rendered_write(written)
        integrator.note_hook_source(source_file)
        if target_file in command_targets:
            result.scripts_copied += 1
        target_paths.append(written)

    if exclude_json_files:
        return result

    for (_source_root, target_root), module_type in source_target_roots.items():
        if not root_has_js_hook.get((_source_root, target_root), False):
            continue
        target_file = target_root / "package.json"
        checked = ensure_path_within(target_file, containment)
        refuse_foreign_user_link(target_file)
        target_rel = entry(target_file)
        if target_rel in copy_plan:
            # An enclosing root already deploys this directory's own metadata.
            continue
        content = (
            json.dumps(hook_module_type_metadata(module_type), indent=2, sort_keys=True) + "\n"
        )
        user_scope = getattr(target, "user_scope", False) is True
        if _same_text(target_file, content, containment, user_scope=user_scope):
            target_paths.append(target_file)
            continue
        if integrator.check_collision(
            target_file,
            target_rel,
            managed_files,
            force,
            diagnostics=diagnostics,
        ):
            continue
        if integrator.keeps_edited_output(
            target_file,
            target_file,
            target_rel,
            force,
            diagnostics,
            target_paths,
            expected_content=content,
        ):
            continue
        write_seam.mkdir(checked.parent, parents=True, exist_ok=True)
        write_seam.write_text(checked, content)
        written = _written_path(target_file, checked)
        integrator.note_rendered_write(written)
        target_paths.append(written)

    return result
