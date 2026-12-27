"""Path routing helpers for local bundle installation."""

from __future__ import annotations

from collections.abc import Callable
from functools import cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from ..agent_plugins.constants import COM_MICROSOFT_APM_NAMESPACE
from ..utils.path_security import PathTraversalError, validate_path_segments

if TYPE_CHECKING:
    from ..bundle.local_bundle import LocalBundleInfo
    from ..integration.targets import TargetProfile

# Target formats that need a primitive renderer; an opaque bundle copy would
# write plugin-native Markdown under their extension (#3706).
_UNSUPPORTED_PLUGIN_FORMAT_IDS = frozenset({"gemini_command", "gemini_agent"})
# Target formats local bundle install renders from a packed Markdown source
# instead of copying it (#3714); any other source for them is skipped.
_RENDERED_PLUGIN_FORMAT_IDS = frozenset({"codex_agent"})


# Bundle metadata never deploys to consumer projects (#1207 D2.a).
_BUNDLE_METADATA_FILES = frozenset(
    {
        "plugin.json",
        ".mcp.json",
        "mcp.json",
        ".lsp.json",
        "lsp.json",
        "com.microsoft.apm/mcp.json",
        "com.microsoft.apm/lsp.json",
    }
)


def mcp_writes_admitted() -> bool:
    """Whether the real run would write any MCP config at all (#7332, #7353).

    The dry run's own policy preview decides: a block-mode verdict refuses the
    whole install, so then no preview names an MCP write, neither a server nor a
    config file. Both install routes read this one decision.
    """
    from ..policy.install_preflight import dry_run_refused

    return not dry_run_refused()


def bundle_mcp_runtimes(targets: Any, project_root: Path, *, user_scope: bool) -> list[str]:
    """The MCP runtimes a bundle install's MCP stage resolves from its *targets*, read-only.

    The same resolution the real run's wiring does, so a target without an MCP
    adapter (Grok Build) is left out of the dry run as it is of the write (#7353).
    """
    from .config_writes import resolved_mcp_runtimes

    names = [getattr(target, "name", target) for target in targets]
    return resolved_mcp_runtimes(
        project_root=project_root,
        user_scope=user_scope,
        runtime=None,
        exclude=None,
        apm_config={"targets": names, "scripts": {}},
        explicit_target=names,
        target_decision=None,
        scope=None,
    )


def preview_bundle_mcp(deps: list[Any], target_names: list[str], logger: Any) -> None:
    """Name each bundle MCP server a dry run would configure and its targets, as the
    real run narrows them (#7332)."""
    from ..integration.mcp_integrator_install import mcp_dependency_runtimes

    for dep in deps:
        if runtimes := mcp_dependency_runtimes(dep, target_names):
            logger.dry_run_notice(
                f"Would configure MCP server {dep.name} for: {', '.join(runtimes)}"
            )


def deployable_bundle_pack_files(bundle_info: LocalBundleInfo) -> dict[str, str]:
    """Return packed file digests a bundle may deploy, minus bundle metadata.

    An older bundle without ``pack.bundle_files`` falls back to hashing every
    regular file except ``apm.lock.yaml`` so it never deploys zero files.
    Metadata matches case-insensitively (case-folding filesystems) and is
    dropped before any per-target loop so it never inflates skip counts, as is
    version-control metadata (#6016).
    """
    pack_files = bundle_pack_files(bundle_info)
    if not pack_files:
        import hashlib

        bundle_dir: Path = bundle_info.source_dir
        for fp in bundle_dir.rglob("*"):
            if not fp.is_file() or fp.is_symlink():
                continue
            rel = fp.relative_to(bundle_dir).as_posix()
            if rel.lower() != "apm.lock.yaml":
                pack_files[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
    from apm_cli.security.gate import has_vcs_metadata_part

    return {
        rel: digest
        for rel, digest in pack_files.items()
        if rel.lower() not in _BUNDLE_METADATA_FILES and not has_vcs_metadata_part(rel)
    }


def bundle_pack_files(bundle_info: LocalBundleInfo) -> dict[str, str]:
    """Read the packed file manifest from bundle lockfile metadata."""
    if not bundle_info.lockfile:
        return {}
    pack = bundle_info.lockfile.get("pack") or {}
    bundle_files = pack.get("bundle_files") or {}
    if not isinstance(bundle_files, dict):
        return {}
    return {str(path): str(digest) for path, digest in bundle_files.items()}


@cache
def known_bundle_deploy_prefixes() -> frozenset[str]:
    """Return all target-owned roots that can prefix packed bundle paths."""
    from ..integration.targets import KNOWN_TARGETS

    return frozenset(
        f"{root.strip('/')}/"
        for profile in KNOWN_TARGETS.values()
        for root in (
            profile.root_dir,
            *(
                mapping.deploy_root
                for mapping in profile.primitives.values()
                if mapping.deploy_root
            ),
        )
    )


def target_bundle_deploy_prefixes(target: TargetProfile) -> frozenset[str]:
    """Return deployment roots owned by one target."""
    return frozenset(
        f"{root.strip('/')}/"
        for root in (
            target.root_dir,
            *(mapping.deploy_root for mapping in target.primitives.values() if mapping.deploy_root),
        )
    )


def bundle_slug_validation_error(slug: object) -> str | None:
    """Return an error when a bundle slug is unsafe for path construction."""
    slug_text = str(slug)
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    if (
        not slug_text
        or any(char not in allowed for char in slug_text)
        or slug_text.startswith(".")
        or slug_text.endswith(".")
        or ".." in slug_text
    ):
        return "slug must match [A-Za-z0-9._-]+ with no leading/trailing dot, no '..'"
    try:
        validate_path_segments(slug_text, context="bundle slug")
    except PathTraversalError as exc:
        return str(exc)
    return None


def bundle_deploy_relative_path(
    rel_path: str,
    allowed_prefixes: frozenset[str],
    known_deploy_prefixes: frozenset[str],
    *,
    target: TargetProfile | None = None,
    source: Path | None = None,
    hooks_approved: bool,
    canvas_approved: bool,
    rendering_extension: str | None = None,
) -> str | None:
    """Return a bundle path relative to a target-owned deployment root.

    Only primitive files the target deploys are routed. Hook and canvas files
    additionally require *hooks_approved* / *canvas_approved*; so does a
    Markdown *source* whose frontmatter declares ``hooks``.
    *rendering_extension* is the extension the packing install gave the file
    (:func:`bundle_rendering_extensions`).
    """
    validate_path_segments(rel_path, context="bundle deploy path")
    if is_plugin_hook_path(rel_path):
        return None
    deploy_rel = _deploy_relative_candidate(rel_path, allowed_prefixes, known_deploy_prefixes)
    if deploy_rel is None:
        return None
    if _unapproved_executable_kind(
        deploy_rel, hooks_approved=hooks_approved, canvas_approved=canvas_approved
    ) or _declares_unapproved_hooks(
        rel_path,
        allowed_prefixes,
        known_deploy_prefixes,
        target,
        source,
        hooks_approved=hooks_approved,
    ):
        return None
    return _lower_to_target(deploy_rel, target, rendering_extension)


def bundle_deploy_skip_warning(
    rel_path: str,
    allowed_prefixes: frozenset[str],
    known_deploy_prefixes: frozenset[str],
    *,
    target: TargetProfile | None = None,
    hooks_approved: bool,
    canvas_approved: bool,
    source: Path | None = None,
) -> str | None:
    """Return an explicit warning for a deliberately skipped bundle path."""
    validate_path_segments(rel_path, context="bundle deploy path")
    if is_plugin_hook_path(rel_path):
        return None
    deploy_rel = _deploy_relative_candidate(rel_path, allowed_prefixes, known_deploy_prefixes)
    if deploy_rel is None:
        return None
    kind = _unapproved_executable_kind(
        deploy_rel, hooks_approved=hooks_approved, canvas_approved=canvas_approved
    )
    if kind is None and _declares_unapproved_hooks(
        rel_path,
        allowed_prefixes,
        known_deploy_prefixes,
        target,
        source,
        hooks_approved=hooks_approved,
    ):
        kind = "hooks"
    if kind:
        return (
            f"Skipped packed bundle {kind} file {rel_path!r}: {kind} from this bundle "
            "is not approved for its exact content. Run 'apm policy explain' "
            "and approve the bundle only if policy permits."
        )
    target_name = target.name if target is not None else "this target"
    if target is not None and not _is_primitive_deploy_path(deploy_rel, target):
        return (
            f"Skipped packed bundle path {rel_path!r} for target {target_name}: "
            "it is not a primitive file APM deploys for that target."
        )
    route = _plugin_layout_route(deploy_rel, target)
    if route is None:
        return None
    _head, _primitive_kind, _spec, mapping = route
    if not _is_unsupported_route(deploy_rel, mapping):
        return None
    return (
        f"Skipped packed bundle path {deploy_rel!r} for target {target.name}: "
        f"local bundle install cannot convert plugin-native files to "
        f"{mapping.format_id} ({mapping.extension}) yet. Repack for that "
        "target or install from source."
    )


def bundle_render_format_id(
    rel_path: str,
    allowed_prefixes: frozenset[str],
    known_deploy_prefixes: frozenset[str],
    *,
    target: TargetProfile,
) -> str | None:
    """Return the target format a routed bundle path must be rendered to.

    ``None`` means the file is copied as packed. Only a plugin-native Markdown
    source whose target mapping is a rendered format (``codex_agent``) is
    rendered; the caller pairs this with :func:`bundle_deploy_relative_path`.
    """
    deploy_rel = _deploy_relative_candidate(rel_path, allowed_prefixes, known_deploy_prefixes)
    if deploy_rel is None:
        return None
    route = _plugin_layout_route(deploy_rel, target)
    if route is None or not _renders_from_markdown(deploy_rel, route[3]):
        return None
    return route[3].format_id


def bundle_rule_format_id(
    rel_path: str,
    allowed_prefixes: frozenset[str],
    known_deploy_prefixes: frozenset[str],
    *,
    target: TargetProfile,
) -> str | None:
    """Return the rule format a packed APM instruction must be converted to.

    Plugin bundles carry instructions in the APM source rendering
    (``x.instructions.md`` with ``applyTo``, #3686). A target whose rule
    format transforms instructions (``claude_rules`` and the other
    ``RULE_FORMATS``) gets that rendering converted, exactly as ``apm install``
    converts it from source; any other packed file is copied as is.
    """
    from ..bundle.plugin_layout import PLUGIN_LAYOUT, primitive_file_suffix
    from ..integration.targets import RULE_FORMATS

    deploy_rel = _deploy_relative_candidate(rel_path, allowed_prefixes, known_deploy_prefixes)
    route = _plugin_layout_route(deploy_rel, target) if deploy_rel else None
    if route is None or route[2] is not PLUGIN_LAYOUT["instructions"]:
        return None
    if primitive_file_suffix(deploy_rel) != ".instructions.md":
        return None
    return route[3].format_id if route[3].format_id in RULE_FORMATS else None


def _renders_from_markdown(deploy_rel: str, mapping: Any) -> bool:
    return mapping.format_id in _RENDERED_PLUGIN_FORMAT_IDS and deploy_rel.endswith(".md")


def _is_unsupported_route(deploy_rel: str, mapping: Any) -> bool:
    if mapping.format_id in _UNSUPPORTED_PLUGIN_FORMAT_IDS:
        return True
    return mapping.format_id in _RENDERED_PLUGIN_FORMAT_IDS and not _renders_from_markdown(
        deploy_rel, mapping
    )


def is_plugin_hook_path(rel_path: str) -> bool:
    """Return whether a packed path is plugin-native hook config or resources.

    Plugin hooks are registered by ``local_bundle_hooks`` through the hook
    integrator; copying them as files would leave ``hooks.json`` unregistered
    and lower hook scripts through the hook descriptor extension.
    """
    from ..bundle.plugin_layout import PLUGIN_HOOKS_CONFIG, PLUGIN_LAYOUT

    rel_path = rel_path.removeprefix(f"{COM_MICROSOFT_APM_NAMESPACE}/")
    return (
        rel_path == PLUGIN_HOOKS_CONFIG
        or rel_path.split("/", 1)[0] == PLUGIN_LAYOUT["hooks"].plugin_dir
    )


def _deploy_relative_candidate(
    rel_path: str,
    allowed_prefixes: frozenset[str],
    known_deploy_prefixes: frozenset[str],
) -> str | None:
    """Strip any target deploy root prefix from a bundle path."""
    namespace_prefix = f"{COM_MICROSOFT_APM_NAMESPACE}/"
    if rel_path.startswith(namespace_prefix):
        rel_path = rel_path.removeprefix(namespace_prefix)
    parts = rel_path.split("/")
    path_prefixes = {"/".join(parts[:index]) + "/" for index in range(1, len(parts))}
    matched_prefixes = path_prefixes & known_deploy_prefixes
    allowed_matches = matched_prefixes & allowed_prefixes
    if matched_prefixes and not allowed_matches:
        return None
    matched_prefix = max(allowed_matches, key=len, default="")
    return rel_path[len(matched_prefix) :] if matched_prefix else rel_path


def report_bundle_skip(
    warning: str, source: Path, diagnostics: Any, logger: Any, package: str
) -> int:
    """Name a skipped bundle file and return how many skips it counts (0 or 1).

    A file is named once per command, however many targets skip it with the same
    reason. A silent pass (no diagnostics, no logger, such as a policy preview)
    names nothing and leaves the file unnamed for the real pass.
    """
    if diagnostics is None and logger is None:
        return 1
    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo("local-bundle-skip-warnings")
    key = (str(source), warning)
    if memo is not None:
        if key in memo:
            return 0
        memo[key] = True
    if diagnostics is not None:
        diagnostics.warn(message=warning, package=package)
    else:
        logger.warning(warning)
    return 1


def _declares_unapproved_hooks(
    rel_path: str,
    allowed_prefixes: frozenset[str],
    known_deploy_prefixes: frozenset[str],
    target: TargetProfile | None,
    source: Path | None,
    *,
    hooks_approved: bool,
) -> bool:
    """Whether a packed *source* waits for hook approval: Markdown whose frontmatter
    declares hooks, or any file of a skill folder whose ``SKILL.md`` does."""
    if hooks_approved or source is None:
        return False
    from ..security.frontmatter_hooks import hooked_skill_folder, markdown_declares_hooks

    parts = PurePosixPath(rel_path.replace("\\", "/")).parts
    bundle_root = source.parents[len(parts) - 1]
    if hooked_skill_folder(bundle_root, "/".join(parts)) is not None:
        return True

    converted = target is not None and bool(
        bundle_rule_format_id(rel_path, allowed_prefixes, known_deploy_prefixes, target=target)
        or bundle_render_format_id(rel_path, allowed_prefixes, known_deploy_prefixes, target=target)
    )
    # Invalid YAML in a converted file is skipped by its converter, with the reason.
    return markdown_declares_hooks(source, unreadable=not converted)


def _unapproved_executable_kind(
    deploy_rel: str, *, hooks_approved: bool, canvas_approved: bool
) -> str | None:
    """Return the executable kind of a target-relative path that lacks approval."""
    from ..bundle.plugin_layout import PLUGIN_LAYOUT

    head = deploy_rel.split("/", 1)[0]
    if not hooks_approved and head == PLUGIN_LAYOUT["hooks"].plugin_dir:
        return "hooks"
    if not canvas_approved and head == PLUGIN_LAYOUT["extensions"].plugin_dir:
        return "canvas"
    return None


def _is_primitive_deploy_path(deploy_rel: str, target: TargetProfile) -> bool:
    """Return whether a target-relative path is under a primitive directory.

    Files directly under a target root (runtime settings, MCP configuration)
    and directories no primitive mapping owns are never deployed from a bundle.
    """
    from ..bundle.plugin_layout import PLUGIN_LAYOUT

    if "/" not in deploy_rel:
        return False
    head = deploy_rel.split("/", 1)[0]
    if head in PLUGIN_LAYOUT:
        return True
    return any(
        mapping.subdir and mapping.subdir.split("/", 1)[0] == head
        for mapping in (target.primitives or {}).values()
    )


def _lower_to_target(
    rel_path: str, target: TargetProfile | None, rendering_extension: str | None = None
) -> str | None:
    """Lower a plugin-native bundle path into one target's deploy layout."""
    if target is None:
        return rel_path
    if not _is_primitive_deploy_path(rel_path, target):
        return None
    route = _plugin_layout_route(rel_path, target)
    if route is None:
        from ..bundle.plugin_layout import PLUGIN_LAYOUT

        head = rel_path.split("/", 1)[0]
        if head not in PLUGIN_LAYOUT:
            return rel_path
        if head == "instructions" and target.compile_family:
            return rel_path
        return None
    _head, primitive_kind, spec, mapping = route
    if _is_unsupported_route(rel_path, mapping):
        return None
    from ..bundle.plugin_layout import deployed_file_extension

    parts = rel_path.split("/", 1)[1].split("/")
    parts[-1] = _retarget_basename(
        parts[-1],
        deployed_file_extension(primitive_kind, mapping),
        spec.apm_basename_fn,
        rendering_extension,
    )
    lowered_tail = "/".join(parts)
    if not mapping.subdir:
        return lowered_tail
    return f"{mapping.subdir}/{lowered_tail}"


def _plugin_layout_route(
    rel_path: str, target: TargetProfile | None
) -> tuple[str, str, Any, Any] | None:
    """Return the plugin layout spec and target mapping for a bundle path."""
    if target is None or "/" not in rel_path:
        return None
    from ..bundle.plugin_layout import PLUGIN_LAYOUT

    head = rel_path.split("/", 1)[0]
    spec = PLUGIN_LAYOUT.get(head)
    if spec is None:
        return None
    for primitive_kind in spec.primitive_kinds:
        mapping = target.primitives.get(primitive_kind)
        if mapping is not None:
            return head, primitive_kind, spec, mapping
    return None


def _retarget_basename(
    name: str,
    extension: str | None,
    apm_basename_fn: Callable[[str], str],
    rendering_extension: str | None = None,
) -> str:
    """Retarget a plugin-native file basename to a target's deployed *extension*.

    A known *rendering_extension* is stripped exactly, so a Claude agent named
    ``rv.agent.md`` keeps its ``rv.agent`` stem instead of colliding with
    ``rv.md``; otherwise the longest primitive suffix is stripped.
    """
    if not extension or extension.startswith("/"):
        return name
    if not extension.startswith("."):
        return extension
    from ..bundle.plugin_layout import primitive_file_suffix

    if rendering_extension and len(name) > len(rendering_extension):
        if name.endswith(rendering_extension):
            return f"{name[: -len(rendering_extension)]}{extension}"
    apm_name = apm_basename_fn(name)
    suffix = primitive_file_suffix(apm_name)
    base_name = apm_name[: -len(suffix)] if suffix else apm_name
    return f"{base_name}{extension}"


def bundle_rendering_extensions(bundle_info: LocalBundleInfo) -> dict[str, str]:
    """Map packed files to the extension their deploying target gave them (#3686).

    This provenance tells a Claude agent named ``rv.agent`` apart from a
    Copilot rendering of ``rv``. ``pack.renderings`` (written from the final
    packed winners) is authoritative; a path without an entry lowers by
    suffix. Bundles packed before it fall back to the lockfile's
    ``deployed_files``, ignoring a path that several deployed files claim
    with different extensions.
    """
    from ..bundle.plugin_exporter import _plugin_rel_for_deployed_path
    from ..bundle.plugin_layout import deployed_rendering_extension

    lock = bundle_info.lockfile if isinstance(bundle_info.lockfile, dict) else {}
    recorded = (
        (lock.get("pack") or {}).get("renderings") if isinstance(lock.get("pack"), dict) else None
    )
    if isinstance(recorded, dict):
        return {k: v for k, v in recorded.items() if isinstance(k, str) and isinstance(v, str)}
    candidates: dict[str, set[str]] = {}
    for dep in lock.get("dependencies") or []:
        for deployed in (dep.get("deployed_files") or []) if isinstance(dep, dict) else []:
            extension = deployed_rendering_extension(str(deployed))
            try:
                rel = _plugin_rel_for_deployed_path(str(deployed), None) if extension else None
            except ValueError:
                continue
            if rel is not None:
                candidates.setdefault(rel, set()).add(extension)
    return {rel: next(iter(exts)) for rel, exts in candidates.items() if len(exts) == 1}


def superseded_bundle_renderings(
    rel_paths: list[str],
    allowed_prefixes: frozenset[str],
    known_deploy_prefixes: frozenset[str],
    *,
    target: TargetProfile,
    renderings: dict[str, str] | None = None,
) -> dict[str, str]:
    """Map each bundle path that another path lowering to the same file replaces.

    Bundles packed before #3686 can carry one primitive in several target
    renderings (``instructions/py.md`` and ``instructions/py.instructions.md``)
    that lower to the same file. The rendering whose suffix is *target*'s own
    extension is kept, then the rendering a plugin bundle prefers. Returns
    ``{skipped: kept}``; callers name every skipped path.
    """
    from ..bundle.plugin_layout import (
        PLUGIN_RENDERING_PREFERENCE,
        deployed_file_extension,
        primitive_file_suffix,
    )

    groups: dict[str, list[tuple[bool, int, str]]] = {}
    for rel in sorted(rel_paths):
        deploy_rel = _deploy_relative_candidate(rel, allowed_prefixes, known_deploy_prefixes)
        preference = PLUGIN_RENDERING_PREFERENCE.get((deploy_rel or "").partition("/")[0])
        route = _plugin_layout_route(deploy_rel, target) if preference else None
        if route is None or _is_unsupported_route(deploy_rel, route[3]):
            continue
        known = (renderings or {}).get(rel)
        lowered = _lower_to_target(deploy_rel, target, known)
        if lowered is None:
            continue
        suffix = known or primitive_file_suffix(deploy_rel)
        rank = preference.index(suffix) if suffix in preference else len(preference)
        own = deployed_file_extension(route[1], route[3])
        groups.setdefault(lowered, []).append((suffix != own, rank, rel))
    superseded: dict[str, str] = {}
    for members in groups.values():
        kept = min(members)[2]
        superseded.update({rel: kept for *_rank, rel in members if rel != kept})
    return superseded


def declared_bundle_exec_types(
    bundle_info, mcp_deps: list, lsp_deps: list, *, create_config: bool
) -> tuple[str, ...]:
    """Executable types the bundle ships, before trust filters them."""
    from ..core.experimental import is_enabled
    from ..integration.canvas_integrator import is_canvas_bundle_path
    from ..security.frontmatter_hooks import markdown_declares_hooks

    root = Path(bundle_info.source_dir) if bundle_info.source_dir is not None else None
    files = list(bundle_pack_files(bundle_info))
    if not files and root is not None:
        files = [path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()]
    declared = []
    if any(is_plugin_hook_path(path) for path in files) or (
        root is not None and any(markdown_declares_hooks(root / path) for path in files)
    ):
        declared.append("hooks")
    if mcp_deps:
        declared.append("mcp")
    if lsp_deps:
        declared.append("lsp")
    if any(is_canvas_bundle_path(path) for path in files) and is_enabled(
        "canvas", create_config=create_config
    ):
        declared.append("canvas")
    return tuple(declared)


def home_relative_claims(
    deployed: list[str], hashes: dict[str, str], home: Path
) -> tuple[list[str], dict[str, str]]:
    """Encode user-scope bundle claims relative to the home deploy root."""
    from ..utils.paths import portable_relpath
    from .deployed_paths import user_link_relpath

    def _relative(path: str) -> str:
        candidate = Path(path)
        if not candidate.is_absolute():
            return path
        if logical := user_link_relpath(candidate, home):  # a -g dotfiles link (#5578)
            return logical
        try:
            candidate.resolve().relative_to(home.resolve())
        except ValueError:
            return path
        return portable_relpath(candidate.resolve(), home.resolve())

    return [_relative(path) for path in deployed], {
        _relative(path): digest for path, digest in hashes.items()
    }


def _unrecorded_bundle_claims(lock_path: Path, stamp: tuple[int, int] | None) -> frozenset[str]:
    """Flat local claims the lock at *lock_path* records no hash for (R140).

    Read once per lock version (*stamp*: mtime_ns and size) within one command
    (an invocation memo), so a bundle with many differing files never rereads
    the lock per file, and nothing outlives the command.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.deps.lockfile import LockFile

    memo = invocation_memo("bundle-unrecorded-claims")
    if memo is not None and (lock_path, stamp) in memo:
        return memo[(lock_path, stamp)]
    try:
        lockfile = LockFile.read(lock_path)
    except (OSError, ValueError):
        lockfile = None
    hashes = (lockfile.local_deployed_file_hashes or {}) if lockfile is not None else {}
    claims = frozenset(
        path for path in (lockfile.local_deployed_files if lockfile else ()) if path not in hashes
    )
    if memo is not None:
        memo[(lock_path, stamp)] = claims
    return claims


def skipped_bundle_file_message(record: str, project_root: Path, scope: Any) -> str:
    """The one line for a differing file a bundle install leaves in place (R140).

    A claim whose hash the lock never recorded (an older lock) is unprovable:
    it is kept and named with a non-destructive remedy first. Any other
    differing file keeps the shipped wording.
    """
    import os

    from apm_cli.core.remediation import kept_note
    from apm_cli.core.scope import InstallScope, get_apm_dir
    from apm_cli.deps.lockfile import get_lockfile_path

    claim = Path(record)
    if claim.is_absolute() and claim.is_relative_to(project_root):
        claim = claim.relative_to(project_root)
    lock_path = get_lockfile_path(get_apm_dir(scope if scope is not None else InstallScope.PROJECT))
    try:
        info = os.stat(lock_path)
        stamp: tuple[int, int] | None = (info.st_mtime_ns, info.st_size)
    except OSError:
        stamp = None
    if stamp is not None and claim.as_posix() in _unrecorded_bundle_claims(lock_path, stamp):
        return kept_note(
            record,
            "APM has no record of the bytes it deployed there, so it was not overwritten",
            "Move it aside and reinstall the bundle to restore it, or rerun with "
            "--force to overwrite it.",
        )
    return (
        f"Skipped {record}: file exists with different content. Re-run with --force to overwrite."
    )


def refused_preview(logger) -> bool:
    """Whether this dry run's policy verdict refuses the real run; if so, say so once.

    Checked before the bundle's files are staged, so no would-deploy line precedes
    the refusal, verbose or not (#7426).
    """
    if mcp_writes_admitted():
        return False
    logger.dry_run_refused_summary()
    return True


def list_dry_run(
    logger, paths, *, deploys: int, home: Path, rendered, user_reach: bool, mcp=()
) -> None:
    """IM5 file list, in default mode too; -g legacy skills (#6254); user-wide MCP (#7323);
    the targets each bundle MCP server would be configured for (#7332).

    *deploys* counts the files the bundle would deploy; *mcp* is
    ``(deps, targets, user_scope)``. A dry run whose policy verdict refuses the real
    run lists nothing and says so, as the refused run writes nothing (#7426).
    """
    from .skill_path_migration import preview_bundle_legacy_skills

    if not mcp_writes_admitted():
        logger.dry_run_refused_summary()
        return
    logger.dry_run_notice(f"Would deploy {deploys} file(s) from local bundle")
    deps, targets, user_scope = mcp or ((), (), True)
    for path in dict.fromkeys(paths):
        logger.tree_item(path)
    preview_bundle_legacy_skills(home, rendered, logger, enabled=user_reach)
    if not deps:
        return
    runtimes = bundle_mcp_runtimes(targets, home, user_scope=user_scope)
    if not user_scope:
        from .mcp.user_wide_notice import preview_user_wide_mcp

        preview_user_wide_mcp(logger, deps, runtimes, home)
    preview_bundle_mcp(deps, runtimes, logger)


def flush_bundle_skips(
    pending_skips: list[tuple[str, str, str, Path]],
    hook_source_files: dict[str, frozenset[str]],
    diagnostics: Any,
    logger: Any,
    package: str,
) -> int:
    """Report deferred skip warnings except for files deployed as hook sources."""
    total = 0
    for target_name, rel_norm, warning, source in pending_skips:
        if rel_norm in hook_source_files.get(target_name, ()):
            continue
        total += report_bundle_skip(warning, source, diagnostics, logger, package)
    return total


def deployed_hook_source_paths(
    selection_files: Any,
    target_paths: Any,
    *,
    stage_root: Path,
    target_name: str,
    target_root: str,
    slug: str,
    project_root: Path,
) -> frozenset[str]:
    """Bundle-relative paths selected as hook assets and present in *target_paths*."""
    from ..integration.hook_command_paths import hook_scripts_parent
    from ..utils.paths import portable_relpath

    if not selection_files or not target_paths:
        return frozenset()
    deployed = [portable_relpath(Path(path), project_root) for path in target_paths]
    prefix = f"{hook_scripts_parent(target_name, Path(target_root).as_posix().rstrip('/'))}{slug}/"
    suffix_marker = f"{hook_scripts_parent(target_name, '')}{slug}/"
    found: set[str] = set()
    for src in selection_files:
        rel = portable_relpath(Path(src), stage_root)
        expected = f"{prefix}{rel}"
        tail = f"{suffix_marker}{rel}"
        if any(path == expected or path.endswith(tail) for path in deployed):
            found.add(rel)
    return frozenset(found)


def targets_needing_bundle_roots(
    targets: Any, bundle_info: Any, personal_targets: tuple[str, ...]
) -> list[Any]:
    """Drop personal Codex target from root creation when only hooks apply (#7596)."""
    if not personal_targets:
        return list(targets)
    from .overlay_withhold import _PERSONAL_BUNDLE_MERGE_HOOK_TARGETS

    personal_set = set(personal_targets)
    pack_files = bundle_pack_files(bundle_info)
    known_prefixes = known_bundle_deploy_prefixes()
    kept = []
    for target in targets:
        if (
            target.name not in personal_set
            or target.name not in _PERSONAL_BUNDLE_MERGE_HOOK_TARGETS
        ):
            kept.append(target)
            continue
        allowed_prefixes = target_bundle_deploy_prefixes(target)
        has_non_hook_file = any(
            bundle_deploy_relative_path(
                rel.replace("\\", "/"),
                allowed_prefixes,
                known_prefixes,
                target=target,
                hooks_approved=False,
                canvas_approved=True,
            )
            is not None
            for rel in pack_files
        )
        if has_non_hook_file:
            kept.append(target)
    return kept


def merge_bundle_hook_result(
    bundle_info: Any,
    pack_files: dict[str, str],
    project_root: Path,
    *,
    targets: Any,
    slug: str,
    allow_executables: Any,
    approval_key: str | None,
    run: Any,
    scope: Any,
    outputs: tuple[
        list[str],
        list[str],
        dict[str, str],
        list[tuple[str, str, str, Path]],
        Any,
        Any,
    ],
) -> tuple[Any, int]:
    """Integrate bundle hooks, merge claims into caller buffers, and flush deferred skips."""
    from .local_bundle_hooks import integrate_local_bundle_hooks

    deployed_files, written_files, deployed_hashes, pending_skips, diagnostics, logger = outputs
    hook_result = integrate_local_bundle_hooks(
        bundle_info,
        pack_files,
        project_root,
        targets=targets,
        slug=slug,
        allow_executables=allow_executables,
        approval_key=approval_key,
        run=run,
        scope=scope,
        diagnostics=diagnostics,
        logger=logger,
    )
    deployed_files.extend(record for record in hook_result.scripts if record not in deployed_hashes)
    written_files.extend(hook_result.written)
    deployed_hashes.update(hook_result.script_hashes)
    flushed = flush_bundle_skips(pending_skips, hook_result.source_files, diagnostics, logger, slug)
    return hook_result, hook_result.skipped + flushed


def bundle_deploy_result(
    *,
    deployed_files: list[str],
    deployed_hashes: dict[str, str],
    written_files: list[str],
    staged_files: list[str],
    staged_hashes: dict[str, str],
    staged_fallback_hashes: dict[str, str],
    skipped: int,
    hook_result: Any,
) -> dict[str, Any]:
    """Build the result mapping returned by ``integrate_local_bundle``."""
    return {
        "deployed_files": deployed_files,
        "deployed_file_hashes": deployed_hashes,
        "written_files": written_files,
        "staged_files": staged_files,
        "staged_file_hashes": staged_hashes,
        "staged_file_fallback_hashes": staged_fallback_hashes,
        "skipped": skipped,
        "skills": 0,
        "agents": 0,
        "commands": 0,
        "hooks": hook_result.hook_files,
        "hook_paths": hook_result.integrated_paths,
        "hook_state": hook_result.state_paths,
        "hook_config_files": hook_result.configs,
        "verified_hook_config_files": hook_result.verified_configs,
        "instructions": 0,
        "prompts": 0,
        "sub_skills": 0,
    }
