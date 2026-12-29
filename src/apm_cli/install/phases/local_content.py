"""Local-content integration: deploy primitives the user authored locally.

This module handles two related scenarios:

1. **Root project as implicit local package (#714)** -- when the project's own
   ``.apm/`` directory contains skills, instructions, agents, prompts, hooks,
   or commands, ``apm install`` deploys them to target directories exactly like
   dependency primitives.  ``_project_has_root_primitives`` and
   ``_has_local_apm_content`` detect this case.

2. **Local-path dependencies from apm.yml** -- ``_copy_local_package`` copies
   a locally-referenced package into ``apm_modules/`` so the downstream
   integration pipeline can treat it uniformly.

The orchestrator ``_integrate_local_content`` lives in
``apm_cli.install.services`` (the DI seam) and is re-exported from
``apm_cli.commands.install`` for backward-compatible patching. Tests should
patch the symbol at the import path used by the code under test rather than
assuming the implementation lives in the commands module.

Functions
---------
_project_has_root_primitives
    Return True when the project root contains a ``.apm/`` directory.
_has_local_apm_content
    Return True when ``.apm/`` contains at least one primitive file.
_root_holds_only_hook_primitives
    Return True when ``.apm/`` carries hooks and no other primitive.
_copy_local_package
    Copy a local-path dependency into ``apm_modules/``.
materialize_local_package
    The single raising owner of a local package image, shared by install,
    the uninstall survivor refresh and the audit replay.
"""

import contextlib
import hashlib
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

import yaml

from apm_cli.core.remediation import (
    LOCAL_PACKAGE_CONTENT_INVALID,
    LOCAL_PACKAGE_PATH_MISSING,
    LOCAL_PACKAGE_UNREADABLE,
)
from apm_cli.core.scope import manifest_file
from apm_cli.deps.virtual_file import materialize_virtual_file_package, virtual_file_subdirectory
from apm_cli.models.dependency import DependencyReference
from apm_cli.security.gate import is_vcs_metadata_name
from apm_cli.utils.file_ops import refuse_special_file
from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    is_link_stat,
    resolve_for_containment,
    safe_rmtree,
)
from apm_cli.utils.yaml_io import load_frontmatter

# ---------------------------------------------------------------------------
# Root primitive detection helpers
# ---------------------------------------------------------------------------


def _project_has_root_primitives(project_root) -> bool:
    """Return True when *project_root* has a .apm/ directory of its own.

    Used to decide whether ``apm install`` should enter the integration
    pipeline even when no external APM dependencies are declared (#714).
    The integrators themselves determine whether the directory contains
    anything actionable, so we only check for the directory's existence.
    """
    from pathlib import Path as _Path

    root = _Path(project_root)
    return (root / ".apm").is_dir()


def scope_root_has_primitives(source_root, scope, logger=None) -> bool:
    """Whether this install deploys *source_root*'s ``.apm/`` primitives (#714, #5646).

    At user scope a HOME-rooted project's ``.apm/`` is also ``~/.apm/``; it
    belongs to project scope only, so ``-g`` leaves it alone and says so once.
    """
    from apm_cli.core.scope import home_project_owns_root_local

    if not _project_has_root_primitives(source_root):
        return False
    if not home_project_owns_root_local(scope):
        return True
    if logger and _populated_primitive_dirs(Path(source_root) / ".apm"):
        logger.info(
            "~/.apm/ primitives belong to the project rooted at your home directory "
            "(~/apm.yml); `apm install -g` leaves them to `apm install` there."
        )
    return False


_PRIMITIVE_DIRS = (
    "skills",
    "instructions",
    "chatmodes",
    "agents",
    "prompts",
    "hooks",
    "commands",
    "extensions",
)


def _populated_primitive_dirs(apm_dir) -> set[str]:
    """Return the primitive subdirectories of *apm_dir* holding at least one file."""
    return {
        name
        for name in _PRIMITIVE_DIRS
        if (apm_dir / name).is_dir() and any(p.is_file() for p in (apm_dir / name).rglob("*"))
    }


def _has_local_apm_content(project_root):
    """Check if the project has local .apm/ content worth integrating.

    Returns True if .apm/ exists and contains at least one primitive file
    in a recognized subdirectory (skills, instructions, agents/chatmodes,
    prompts, hooks, commands).
    """
    apm_dir = project_root / ".apm"
    if not apm_dir.is_dir():
        return False
    return bool(_populated_primitive_dirs(apm_dir))


def _root_holds_only_hook_primitives(root) -> bool:
    """Return True when *root*/.apm/ carries hooks and no other primitive.

    A hook that names no script merges into a shared config and claims no
    file, so installing such a root records no self-entry (#4837). Every
    other primitive claims files; a lock with no self-entry for a root that
    carries them predates user-root recording (#3772), so audit replay
    leaves that root out exactly as released audits did. Only the user-scope
    replay asks (project scope uses :func:`_project_has_root_primitives`), and
    a HOME project's ``.apm/`` is never user-scope root content: install
    leaves it to project scope, so the user replay does too (#5646).
    """
    from pathlib import Path as _Path

    from apm_cli.core.scope import InstallScope, home_project_owns_root_local

    if home_project_owns_root_local(InstallScope.USER):
        return False
    return _populated_primitive_dirs(_Path(root) / ".apm") == {"hooks"}


# ---------------------------------------------------------------------------
# Local-path dependency copy
# ---------------------------------------------------------------------------


def compute_local_package_hash(source: Path, *, framed: bool = True, overlay=None) -> str:
    """Hash the local-copy image install's own copier makes, never transformed output.
    *framed* is the lock row's stream; *overlay* {name: bytes} replaces files (#7375)."""
    from apm_cli.config import get_apm_temp_dir
    from apm_cli.utils.content_hash import compute_package_hash

    with tempfile.TemporaryDirectory(prefix="apm-local-snapshot-", dir=get_apm_temp_dir()) as stage:
        snapshot = Path(stage) / "package"
        if source.is_dir():
            _copy_tree_dereferencing_validated(source, snapshot, source)
            for name, data in (overlay or {}).items():
                (snapshot / name).write_bytes(data)
        else:
            dependency = DependencyReference.parse(source.absolute().as_posix())
            admitted = read_local_package_source(dependency, source.parent)
            if admitted.content is None:
                raise LocalPackageError(
                    f"Local single-file source changed kind during hashing: {source}"
                )
            materialize_virtual_file_package(
                dependency, snapshot, admitted.path.name, admitted.content
            )
        return compute_package_hash(snapshot, framed=framed)


def local_source_matches_copy(
    lock_dep: Any, source: Path, copy: Path, *, source_hash: str | None = None
) -> bool:
    """Whether *source* still yields the image install materialized at *copy*.

    Install validates a legacy plugin's copy in place (a synthesized
    ``apm.yml`` and ``.apm/``), so an unchanged plugin source is compared
    through the same normalization rather than as raw bytes. A source that
    cannot be normalized does not match.
    """
    from apm_cli.config import get_apm_temp_dir
    from apm_cli.install.drift import _normalize_legacy_local_plugin_for_replay
    from apm_cli.utils.content_hash import verify_package_hash

    framed = lock_dep.content_hash_framed
    expected = compute_local_package_hash(copy, framed=framed)
    if source_hash is None:
        source_hash = compute_local_package_hash(source, framed=framed)
    if source_hash == expected:
        return True
    if not source.is_dir():
        return False
    with tempfile.TemporaryDirectory(prefix="apm-local-image-", dir=get_apm_temp_dir()) as stage:
        # The synthesized manifest may take its name from the directory.
        image = Path(stage) / copy.name
        _copy_tree_dereferencing_validated(source, image, source)
        try:
            _normalize_legacy_local_plugin_for_replay(lock_dep, image)
        except (OSError, ValueError, TypeError):
            return False
        return verify_package_hash(image, expected, framed=framed)


class LocalPackageError(ValueError):
    """A local dependency cannot be admitted without changing existing output."""


@dataclass(frozen=True)
class LocalPackageSource:
    """An admitted directory or an already-read, validated primitive file."""

    path: Path
    content: bytes | None = None


def read_local_package_source(
    dep_ref: DependencyReference, base_dir: Path, *, judge_bundle: bool = True
) -> LocalPackageSource:
    """Admit local input before replacing a prior package or target output (a bundle's
    integrity is judged unless *judge_bundle* is false: a shape check, before resolve)."""
    from apm_cli.deps._shared import has_marketplace_deployable_manifest
    from apm_cli.install.primitive_classification import (
        PrimitiveKind,
        classify_agent_source_file,
    )
    from apm_cli.integration.skill_discovery import finds_skills, no_skills_reason
    from apm_cli.utils.helpers import find_plugin_json

    selected = Path(dep_ref.local_path).expanduser()
    if not selected.is_absolute():
        selected = base_dir / selected
    try:
        local = selected.resolve(strict=True)
        if local.is_dir():
            from apm_cli.install.bundle_admission import declared_bundle_refusal

            if judge_bundle and (refusal := declared_bundle_refusal(local)):
                raise LocalPackageError(refusal)
            if (
                manifest_file(local).exists()
                or (local / "SKILL.md").exists()
                or find_plugin_json(local, include_codex=True) is not None
                or has_marketplace_deployable_manifest(dep_ref)
                or finds_skills(local)
            ):
                return LocalPackageSource(local)
            reason = no_skills_reason(local, str(dep_ref.local_path))
            raise LocalPackageError(
                "Local package is not a valid APM package "
                f"(no apm.yml, SKILL.md, or plugin.json): {dep_ref.local_path}. "
                + (reason or "Select a package directory or a supported single-file primitive.")
            )
        if not local.is_file():
            raise LocalPackageError(
                f"Unsupported local source kind: {dep_ref.local_path}. "
                "Select a regular primitive file or a directory package."
            )
        if selected.is_symlink():
            raise LocalPackageError(
                f"Local single-file dependency is a symlink: {dep_ref.local_path}. "
                "Select a real file or use a directory package with in-package symlinks."
            )
        try:
            subdirectory = virtual_file_subdirectory(selected.name)
        except ValueError as exc:
            raise LocalPackageError(str(exc)) from exc
        content = local.read_bytes()
        load_frontmatter(BytesIO(content))
        if subdirectory == "agents":
            classification = classify_agent_source_file(local, local.parent)
            if classification.kind is not PrimitiveKind.AGENT:
                raise LocalPackageError(
                    f"Invalid primitive content in {dep_ref.local_path}: {classification.warning}"
                )
        return LocalPackageSource(local, content)
    except FileNotFoundError as exc:
        raise LocalPackageError(
            f"Local package path does not exist: {dep_ref.local_path}. "
            f"{LOCAL_PACKAGE_PATH_MISSING.sentence()}"
        ) from exc
    except OSError as exc:
        raise LocalPackageError(
            f"Cannot read local package: {dep_ref.local_path}: {exc}. "
            f"{LOCAL_PACKAGE_UNREADABLE.sentence()}"
        ) from exc
    except (UnicodeError, yaml.YAMLError) as exc:
        raise LocalPackageError(
            f"Invalid primitive content in {dep_ref.local_path}: {exc}. "
            f"{LOCAL_PACKAGE_CONTENT_INVALID.sentence()}"
        ) from exc


def materialize_local_package(
    dep_ref: DependencyReference, install_path: Path, base_dir: Path
) -> Path:
    """Admit a local source and write its package image to *install_path*.

    The single owner of the local package image: install, the uninstall
    survivor refresh and the audit replay all copy through it, so in-package
    links are dereferenced and single files are materialized identically.

    Raises:
        LocalPackageError: The source cannot be admitted.
        PathTraversalError: A link escapes the package, is broken or loops;
            *install_path* is removed so no partial copy remains.
    """
    from apm_cli.install.local_plugin_image import forget_normalized_image
    from apm_cli.integration.skill_discovery import forget_walk
    from apm_cli.utils.sealed_files import unseal_image

    source = read_local_package_source(dep_ref, base_dir)
    install_path.parent.mkdir(parents=True, exist_ok=True)
    unseal_image(install_path)  # this image is rewritten from source (#5838)
    forget_normalized_image(install_path)
    forget_walk(install_path)
    if install_path.exists():
        # install_path is already validated by get_install_path() (Layer 2),
        # but use safe_rmtree for defense-in-depth.
        safe_rmtree(install_path, install_path.parent.parent)
    # Dereference in-package symlinks per-file (fix for #1668), matching the
    # remote install path (robust_copytree with symlinks=False).
    try:
        if source.content is None:
            _copy_tree_dereferencing_validated(source.path, install_path, source.path)
        else:
            materialize_virtual_file_package(
                dep_ref, install_path, source.path.name, source.content
            )
    except PathTraversalError:
        if install_path.exists():
            safe_rmtree(install_path, install_path.parent.parent)
        raise
    return install_path


@contextlib.contextmanager
def staged_local_package_image(dep_ref: DependencyReference, base_dir: Path) -> Iterator[Path]:
    """Yield a private copy of a local package's image, removed on exit (#4566).

    Validation normalizes a plugin directory in place (a synthesized
    ``apm.yml`` and ``.apm/``); a consumer-owned source directory must never
    receive those writes, so callers validate this copy instead.

    Raises:
        LocalPackageError: The source cannot be admitted.
        PathTraversalError: A link escapes the package, is broken or loops.
    """
    from apm_cli.config import get_apm_temp_dir

    with tempfile.TemporaryDirectory(prefix="apm-local-image-", dir=get_apm_temp_dir()) as stage:
        yield materialize_local_package(dep_ref, Path(stage) / "package", base_dir)


def materialize_local_package_for_replay(
    dep_ref: DependencyReference, base_dir: Path, modules_dir: Path
) -> Path:
    """Write the package image install would copy into a scratch replay root."""
    from apm_cli.install.bundle_admission import mute_bundle_warnings

    mute_bundle_warnings()
    return materialize_local_package(dep_ref, dep_ref.get_install_path(modules_dir), base_dir)


def _copy_tree_dereferencing_validated(
    src: Path, dst: Path, pkg_root: Path, *, _visited: set[Path] | None = None
) -> None:
    """Recursively copy *src* into *dst*, dereferencing in-package symlinks.

    For every entry in *src*:

    * Regular file  -> ``shutil.copy2`` to *dst*, made owner-writable.
    * Symlink       -> resolve per-file, validate that the resolved target
                       stays within *pkg_root* via ``ensure_path_within``,
                       then ``shutil.copy2`` the resolved content (or recurse
                       for symlinked directories).  A symlink whose resolved
                       target escapes *pkg_root* raises
                       :class:`~apm_cli.utils.path_security.PathTraversalError`
                       immediately, aborting the copy.
    * Directory     -> recurse.

    Version-control metadata (``.git`` directories and gitlink files, at
    any depth) is never copied.

    Each symlink undergoes a per-file resolve -> validate -> copy2 sequence
    rather than a bulk copytree that resolves and copies in separate passes,
    so the containment check fires before any filesystem write for that entry.
    The containment check is performed against ``pkg_root`` (the top-level
    package directory passed to ``_copy_local_package``) so that symlinks
    that cross sub-directory boundaries but remain inside the package are
    accepted, while any symlink that escapes the package boundary is rejected
    with a hard failure.

    The ``_visited`` set tracks resolved directory paths already entered.
    Circular directory-symlink chains (A -> B -> A) are detected deterministically
    without relying on the OS ELOOP limit (which is platform-dependent).

    A directory that cannot be listed (e.g. ``PermissionError`` from
    ``iterdir``) hard-fails the install with a :class:`PathTraversalError`
    rather than leaking a bare ``OSError`` up the install stack.
    """
    if _visited is None:
        _visited = set()

    dst.mkdir(parents=True, exist_ok=True)

    try:
        entries = sorted(src.iterdir())
    except OSError as exc:
        raise PathTraversalError(
            f"Cannot read package directory '{src}': {exc}. "
            f"Check that the package directory has read permissions. "
            f"Local install aborted."
        ) from exc

    for entry in entries:
        if is_vcs_metadata_name(entry.name):
            # Repository state (remotes, hooks, objects), never package content.
            continue
        dst_entry = dst / entry.name

        # One lstat: a symlink or a Windows directory junction, which is_symlink() misses.
        if is_link_stat(entry.lstat()):
            try:
                resolved = entry.resolve(strict=True)
            except (OSError, RuntimeError) as exc:  # a loop: RuntimeError before 3.13
                raise PathTraversalError(
                    f"Symlink '{entry}' has a broken or unresolvable target: {exc}. "
                    f"Remove the dangling symlink or restore its target. "
                    f"Local install aborted."
                ) from exc

            try:
                contained = ensure_path_within(resolved, pkg_root)
            except PathTraversalError as _exc:
                raise PathTraversalError(
                    f"Symlink '{entry}' resolves to '{resolved}', which escapes "
                    f"the package root '{pkg_root}'. "
                    f"Only in-package symlinks are dereferenced. "
                    f"Remove the symlink or replace it with a real file copy. "
                    f"Local install aborted."
                ) from _exc

            if _resolves_into_vcs_metadata(contained, pkg_root):
                # `info -> .git` or `cfg -> .git/config`: never dereference repository state.
                continue

            if resolved.is_dir():
                if resolved in _visited:
                    raise PathTraversalError(
                        f"Circular symlink detected: '{entry}' resolves to '{resolved}', "
                        f"which was already visited during this install. "
                        f"Break the cycle by replacing one symlink with a real directory copy. "
                        f"Local install aborted."
                    )
                _copy_tree_dereferencing_validated(
                    resolved, dst_entry, pkg_root, _visited=_visited | {resolved}
                )
                _copy_owner_writable(resolved, dst_entry, shutil.copystat, pkg_root)
            else:
                _copy_owner_writable(resolved, dst_entry, shutil.copy2, pkg_root)
        elif entry.is_dir():
            _copy_tree_dereferencing_validated(entry, dst_entry, pkg_root, _visited=_visited)
            _copy_owner_writable(entry, dst_entry, shutil.copystat, pkg_root)
        else:
            _copy_owner_writable(entry, dst_entry, shutil.copy2, pkg_root)


def _resolves_into_vcs_metadata(target: Path, pkg_root: Path) -> bool:
    """Whether a contained symlink *target* (as resolved for containment) is VCS metadata.

    Checks the target's package-relative components with the same predicate
    the name check uses. Runs only for symlinks, never on the regular-file path.
    """
    try:
        parts = target.relative_to(resolve_for_containment(pkg_root)).parts
    except ValueError:
        # Admitted through a user-level link outside the package: judge every component.
        parts = target.parts
    return any(is_vcs_metadata_name(part) for part in parts)


def _copy_owner_writable(src: Path, dst: Path, copy: Callable[..., object], package: Path) -> None:
    """Copy with *copy* (``copy2`` / ``copystat``), then grant the owner write access.

    A read-only source (a Nix store path, a read-only mount) must still yield
    a copy APM can replace and remove (#5544); the other mode bits, such as a
    script's execute bit, are kept. The source is never modified.
    """
    info = src.stat()  # one stat, no open: refuses a special file; dst gets this mode (#7554)
    refuse_special_file(src, mode=info.st_mode, package=package)
    copy(src, dst)
    wanted = stat.S_IRWXU if stat.S_ISDIR(info.st_mode) else stat.S_IRUSR | stat.S_IWUSR
    mode = stat.S_IMODE(info.st_mode)
    if mode & wanted != wanted:
        dst.chmod(mode | wanted)


def _copy_local_package(dep_ref, install_path, base_dir, *, project_root, logger):
    """Copy a local package to apm_modules/.

    Args:
        dep_ref: DependencyReference with is_local=True.
        install_path: Target path under apm_modules/.
        base_dir: Directory used to resolve a relative ``dep_ref.local_path``.
            For direct deps from the root project this is the project root;
            for transitive deps it is the source directory of the package
            whose apm.yml declared *dep_ref* (#857). Must NOT be confused
            with ``project_root`` -- the anchoring base and the security
            containment boundary are deliberately distinct concerns.
        project_root: Project root, threaded through for symmetry with the
            anchoring story but NOT used as a hard containment boundary
            here. The actual untrusted-source boundary lives upstream in
            :mod:`apm_cli.deps.apm_resolver` (remote-parent local paths are
            expanded to same-repo virtual deps or rejected before this
            function ever runs). Enforcing project-root containment
            *here* would also block legitimate sibling layouts -- e.g.
            ``apm install ../pkg-a`` from a monorepo workspace -- which
            users explicitly opt into. Kept on the signature so callers
            keep the security model in mind and so a future tightening
            (e.g. opt-in strict mode) has a hook.
        logger: Required CommandLogger for structured output. Callers must
            thread one in; we no longer fall back to a bare console helper
            (#940 SR4) because doing so masked logger threading bugs in
            transitive call stacks.

    Returns:
        install_path on success, None on failure.

    Notes:
        We deliberately do NOT call ``validate_path_segments`` on
        ``dep_ref.local_path``: that helper rejects ``..`` segments, which
        would break the legitimate ``../sibling`` pattern this PR enables.
        The untrusted-source boundary is the resolver-level expansion or
        rejection of remote-parent local_paths; everything reaching this
        function comes from a parent the user already trusts (their own
        manifest, a CLI arg, or another local package they explicitly added).
    """
    # project_root retained on signature for future strict-mode hook (see
    # docstring); not consumed in the current copy path.
    _ = project_root

    # PR #1111 review C1: ``ctx.logger`` is allowed to be None
    # (``run_install_pipeline(logger=None)`` is a public, documented entry
    # point). Without this guard the unconditional ``logger.error(...)``
    # calls below would AttributeError for any local dep when a caller
    # does not thread an InstallLogger through. Defaulting to the rich-
    # console-backed ``NullCommandLogger`` keeps the error visible to the
    # user while preserving the documented "logger is required" contract
    # for callers that DO thread one in (their logger wins).
    if logger is None:
        from apm_cli.core.null_logger import NullCommandLogger

        logger = NullCommandLogger()

    try:
        return materialize_local_package(dep_ref, install_path, base_dir)
    except LocalPackageError as exc:
        logger.error(str(exc))
        return None


def local_dependency_source_dir(dep_ref, *, declaring_dir, source_root, user_scope):
    """The admitted source directory of a local dependency, or None (#5838).

    Anchored exactly as :func:`copy_local_dependency` anchors its copy; None
    for an unanchorable path, an inadmissible source or a single-file package.
    """
    from apm_cli.deps.path_anchoring import local_dep_base_dir

    base_dir = local_dep_base_dir(
        dep_ref.local_path,
        declaring_dir=declaring_dir,
        source_root=source_root,
        user_scope=user_scope,
    )
    if base_dir is None:
        return None
    try:
        source = read_local_package_source(dep_ref, base_dir)
    except LocalPackageError:
        return None
    return source.path if source.content is None and source.path.is_dir() else None


def keeps_local_image(ctx, dep_ref, parent_pkg, install_path, staging_session):
    """Whether resolve keeps the existing image of a local dependency.

    Its own staged replacement, or an unchanged local plugin's cached image that
    proves itself against the source (#5838).
    """
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.local_plugin_image import reuse_unchanged_local_plugin

    if not (dep_ref.is_local and dep_ref.local_path):
        # A re-selection pass reuses this run's copy of a release it did not move (#6797).
        from apm_cli.install.helpers.ref_reuse import reselected

        if reselected(ctx, dep_ref):
            staging_session.reselect(install_path)  # its fetch replaces this run's copy
            return False
        # A path this session already staged is this run's copy (a later pass reuses it),
        # whether or not any range was resolved by download this run.
        if not staging_session.owns_path(install_path):
            return False
        # A staged copy is reused only for the request it was fetched for: the selector
        # and, for a range, the pick that chose it (Copilot local_content:621, :622). A
        # changed tag, branch, range or pick re-stages and fetches; a pick made under a
        # range the restart discarded never survives.
        request = (dep_ref.reference, getattr(dep_ref, "range_pick", None))
        staged = ctx.__dict__.setdefault("_staged_selectors", {})
        if staged.get(install_path, (None,))[0] != request:
            # Retired by retire_failed_pass if this fetch fails (Copilot local_content:626).
            staged[install_path] = (request, dep_ref.get_unique_key())
            staging_session.reselect(install_path)
            if dep_ref.ref_kind != "semver":
                # The request is no longer a range: an earlier pass's semver resolution
                # must not reach the lock writer (Copilot local_content, B^2 -> B#v1).
                resolved = getattr(ctx, "git_semver_resolutions", None) or {}
                resolved.pop(dep_ref.get_unique_key(), None)
            return False
        resolutions = getattr(ctx, "git_semver_resolutions", None) or {}
        cached = resolutions.get(dep_ref.get_unique_key())
        if cached is not None and dep_ref.ref_kind == "semver":
            # The tag this run fetched, as a download rewrites it: the next level's ranges
            # check that release (the declared range stays in the resolution record).
            dep_ref.reference = cached.resolved_tag
        return True
    if staging_session.owns_path(install_path):
        return True
    source_dir = local_dependency_source_dir(
        dep_ref,
        declaring_dir=(
            parent_pkg.source_path
            if dep_ref.replacement is None and parent_pkg is not None
            else None
        ),
        source_root=ctx.source_root,
        user_scope=ctx.scope is InstallScope.USER,
    )
    if source_dir is None:
        return False
    from apm_cli.install.bundle_admission import declared_bundle_refusal

    if declared_bundle_refusal(Path(source_dir), warn=False):
        return False  # copied, so its admission refuses it
    return reuse_unchanged_local_plugin(
        ctx, dep_ref, source_dir, install_path, ctx.apm_modules_dir, ctx.logger
    ) or keeps_unchanged_local_image(ctx, dep_ref, source_dir, install_path)


def record_fetched_selector(ctx, dep_ref, install_path) -> None:
    """Record the request a remote fetch serves, before it runs (Copilot local_content:626).

    A restart pass that reaches the same selector and pick then reuses this run's copy
    (:func:`keeps_local_image`) instead of staging it again; a changed selector or pick
    still re-fetches, and :func:`retire_failed_pass` drops the record if the fetch fails.
    """
    if dep_ref.is_local and dep_ref.local_path:
        return
    request = (dep_ref.reference, getattr(dep_ref, "range_pick", None))
    staged = ctx.__dict__.setdefault("_staged_selectors", {})
    staged.setdefault(install_path, (request, dep_ref.get_unique_key()))


def retire_failed_pass(ctx, transitive_failures: list, callback_failures: set) -> None:
    """A restart discards the pass that recorded these failures (#6797 class B).

    The next pass re-fetches every edge it still reaches, so a failure fails nothing on
    its own; a failed fetch also leaves no evidence behind: neither its semver
    resolution (Copilot range_selection:94) nor its staged selector (local_content:626),
    so the lock never pairs another release's metadata with the bytes fetched later.
    """
    failed = set(callback_failures)
    resolutions = getattr(ctx, "git_semver_resolutions", None) or {}
    for key in failed:
        resolutions.pop(key, None)
    staged = ctx.__dict__.get("_staged_selectors", {})
    for path in [path for path, (_request, key) in staged.items() if key in failed]:
        del staged[path]
    transitive_failures.clear()
    callback_failures.clear()


def keeps_unchanged_local_image(ctx, dep_ref, source: Path, install_path: Path) -> bool:
    """Keep the ``apm_modules`` image of an unchanged plain local package; True when kept.

    A converged install writes nothing (#6704): deleting and recopying the same
    bytes is still a write. The image is kept only when the lock already records
    the package and the image is exactly what the copier would write from *source*
    now: every folder and file it writes (``__pycache__`` and ``.apm-pin``
    included), byte for byte, with the copier's modes, and nothing else (no link,
    no repository metadata). A plugin image is normalized in place,
    so it never equals its raw source and stays with
    :func:`reuse_unchanged_local_plugin`. Integrate reads ``ctx.kept_local_images``
    (the image's digests) and skips its copy and hash.
    """
    lockfile = getattr(ctx, "existing_lockfile", None)
    dep_key = dep_ref.get_unique_key()
    if not _keep_candidate(ctx, lockfile, dep_key, source, install_path):
        return False
    from apm_cli.utils import sealed_files

    proven = _prove_unchanged_image(source, install_path)
    if proven is None:
        return False
    files = {rel: digest for rel, (digest, _stamp, _kept, _at) in proven.items()}
    manifest = {
        rel: kept for rel, (_digest, _stamp, kept, _at) in proven.items() if kept is not None
    }
    digests = _kept_digests(ctx, lockfile, install_path, files)
    if digests is None:
        return False
    # Every reader that deploys a member takes only bytes hashing to its digest
    # here (sealed_files.read_sealed), so the recorded digests always describe the
    # deployed bytes: a member changed after this check is refused, nothing recorded.
    # The stamp lets an unchanged member be served without hashing it again; the
    # manifest's verified bytes are sealed too, so every manifest reader
    # (yaml_io.sealed_bytes) parses exactly what was hashed.
    token = sealed_files.seal_image(
        install_path,
        manifest,
        files,
        owner=dep_ref.get_display_name(),
        key=dep_key,
        stamps={rel: stamp for rel, (_digest, stamp, _kept, _at) in proven.items()},
        verified_at={rel: at for rel, (_digest, _stamp, _kept, at) in proven.items()},
    )
    root = _folder_identity(install_path)
    if root is None:
        return False
    ctx.kept_local_images[dep_key] = (digests, token, root)
    return True


def _folder_identity(path: Path) -> tuple[int, int] | None:
    """``(st_dev, st_ino)`` of the folder at *path* itself (never through a link), or None."""
    try:
        status = os.lstat(path)
    except OSError:
        return None
    return (status.st_dev, status.st_ino) if stat.S_ISDIR(status.st_mode) else None


def _keep_candidate(ctx, lockfile, dep_key: str, source: Path, install_path: Path) -> bool:
    """Whether a keep may be tried: the lock records the package, no update asked,
    a real image folder, a source folder (a single-file package is synthesized), an
    open invocation (the seal lives for one command) and a pinned walk (no dir_fd on
    Windows: recopy)."""
    from apm_cli.core.invocation_memo import invocation_active
    from apm_cli.utils.path_security import descriptor_walk_supported

    locked = lockfile.get_dependency(dep_key) if lockfile is not None else None
    return (
        locked is not None
        and bool(locked.content_hash)
        and not getattr(ctx, "update_refs", False)
        and not install_path.is_symlink()
        and install_path.is_dir()
        and source.is_dir()
        and invocation_active()
        and descriptor_walk_supported()
    )


def _prove_unchanged_image(source: Path, install_path: Path) -> dict | None:
    """:func:`_paired_files` of an image exactly as the copier would write it from
    *source* now (shape, folder modes, root mode), else None."""
    folders: list[int] = []
    try:
        written = _copier_listing(source, source_side=True, folders=folders)
        image_root = len(folders)
        image = _copier_listing(install_path, source_side=False, folders=folders)
        if written is None or image is None or _shape(image) != _shape(written, copied=True):
            return None
        if not _root_as_copier_creates(folders[image_root]):
            return None
        return _paired_files(written, image, manifest_file(install_path).name)
    except OSError:
        return None
    finally:
        for descriptor in folders:
            with contextlib.suppress(OSError):
                os.close(descriptor)


def _kept_digests(ctx, lockfile, install_path: Path, files: dict[str, str]):
    """The digests integrate records for the kept image, from the verified hashes; or
    None when they cannot describe the verified bytes.

    A v1-3 lock records the legacy stream, which needs the bytes once more: that
    pass also yields the framed digest, which must equal the verified one, so a file
    edited after the verified read is never recorded (the image is recopied).
    """
    from apm_cli.deps.lockfile import records_framed_content_hashes
    from apm_cli.install.source_helpers import package_digests
    from apm_cli.utils.content_hash import framed_package_digests

    verified = framed_package_digests(files)
    if records_framed_content_hashes(lockfile):
        return verified
    digests = package_digests(ctx, install_path)
    return digests if digests.framed == verified.framed else None


def kept_local_image(ctx, dep_key: str, install_path: Path):
    """The digests of the image resolve kept for *dep_key* this run, or None (#6704).

    Integrate then keeps that image (no delete, no copy) and records these digests
    instead of hashing it a second time, while the seal resolve put on its members
    still holds and the root is the same folder (device, inode) the keep proved;
    deploy reads each member through that seal.
    """
    from apm_cli.utils import sealed_files

    kept = getattr(ctx, "kept_local_images", None)
    if not isinstance(kept, dict) or dep_key not in kept:
        return None
    digests, token, root = kept[dep_key]
    # The very folder the keep proved: a root swapped for a link or another folder at
    # the same path is recopied, never kept under the old seal (lstat, no follow).
    if _folder_identity(install_path) != root:
        return None
    return digests if sealed_files.seal_of(install_path, dep_key) is token else None


def _copier_listing(
    root: Path, *, source_side: bool, folders: list[int]
) -> dict[str, tuple[str, int, tuple[int, str]]] | None:
    """``{rel: (kind, mode or 0, (folder descriptor, name))}`` of what the copier writes.

    One descriptor walk: *root* and every folder below it are opened no-follow,
    each relative to its parent's descriptor, checked against the listing's own
    entry (device, inode), and scanned through that descriptor, so the walk never
    re-resolves a path: a folder swapped for a link after its parent was listed
    fails (ELOOP or another inode) and the image is recopied. Files are opened
    later relative to their folder's descriptor (:func:`_paired_files`). On the
    source side the entries the copier leaves out
    (:func:`apm_cli.security.gate.is_vcs_metadata_name`, the rule the copier itself
    reads) are left out; in an image one means it is not the copier's output. A
    link proves nothing (the copier dereferences links), so the listing is None.
    The opened descriptors are appended to *folders*; the caller closes them.
    """
    from apm_cli.utils.path_security import open_directory_at

    listing: dict[str, tuple[str, int, tuple[int, str]]] = {}
    top = open_directory_at(root)
    folders.append(top)
    pending = [(top, "")]
    while pending:
        folder, prefix = pending.pop()
        with os.scandir(folder) as children:
            entries = list(children)
        for child in entries:
            if is_vcs_metadata_name(child.name):
                if source_side:
                    continue
                return None
            rel = prefix + child.name
            if child.is_symlink():
                return None
            if child.is_dir(follow_symlinks=False):
                listed = child.stat(follow_symlinks=False)
                opened = open_directory_at(child.name, folder)
                folders.append(opened)
                status = os.fstat(opened)
                if (status.st_dev, status.st_ino) != (listed.st_dev, listed.st_ino):
                    return None
                listing[rel] = ("dir", stat.S_IMODE(status.st_mode), (folder, child.name))
                pending.append((opened, rel + "/"))
            else:
                listing[rel] = ("file", 0, (folder, child.name))
    return listing


def _root_as_copier_creates(descriptor: int) -> bool:
    """Whether the image root has the mode the copier gives it (``mkdir`` under this
    process's umask); a root widened since is not its output, so it is recopied."""
    from apm_cli.cache.deploy_store import process_umask

    return stat.S_IMODE(os.fstat(descriptor).st_mode) == 0o777 & ~process_umask()


def _shape(listing: dict[str, tuple[str, int, str]], *, copied: bool = False) -> dict:
    """Each entry's kind and folder mode; *copied* adds the owner rwx the copier grants."""
    grant = stat.S_IRWXU if copied else 0
    return {
        rel: (kind, mode | grant if kind == "dir" else 0)
        for rel, (kind, mode, _path) in listing.items()
    }


def _paired_files(written, image, manifest_name: str) -> dict[str, tuple] | None:
    """``{rel: (sha256, stamp, kept, read_at)}`` of image files equal to their source, else None.

    Both files are opened relative to their folder's descriptor without following a
    link (the path-security owner, ``S_ISREG`` on the descriptor), and mode and link count come from those
    descriptors: a file swapped for a link mid-walk is refused, never read through.
    The two are compared chunk by chunk and only the image is hashed, once; its
    digest and its descriptor's stamp (:func:`_stamp`) seal it.
    """
    from apm_cli.utils.path_security import open_regular_file_at
    from apm_cli.utils.stat_token import stamp_of

    proven: dict[str, tuple] = {}
    owner_rw = stat.S_IRUSR | stat.S_IWUSR
    for rel, (kind, _mode, image_path) in image.items():
        if kind != "file":
            continue
        try:
            source_file = open_regular_file_at(*written[rel][2])
        except OSError:
            return None
        with source_file:
            try:
                image_file = open_regular_file_at(*image_path)
            except OSError:
                return None
            with image_file:
                read_at = time.time_ns()  # this member's stamp is judged at its own read
                source_status = os.fstat(source_file.fileno())
                status = os.fstat(image_file.fileno())
                if status.st_nlink > 1 or stat.S_IMODE(status.st_mode) != (
                    stat.S_IMODE(source_status.st_mode) | owner_rw
                ):
                    return None
                keep_bytes = rel == manifest_name
                digest, kept = _hash_if_equal(source_file, image_file, keep_bytes=keep_bytes)
                # The stamp must describe the bytes hashed: an edit landing during
                # the read moves the descriptor's stamp, so the image is recopied.
                if stamp_of(os.fstat(image_file.fileno())) != stamp_of(status):
                    return None
        if digest is None:
            return None
        proven[rel] = (digest, stamp_of(status), kept, read_at)
    return proven


def _hash_if_equal(source_file, image_file, *, keep_bytes: bool = False):
    """``(sha256, bytes or None)`` of the image when its bytes equal the source's,
    else ``(None, None)``; a fixed buffer, the bytes kept only when asked (the
    manifest, sealed for its readers)."""
    hasher = hashlib.sha256()
    chunks: list[bytes] | None = [] if keep_bytes else None
    while True:
        chunk = image_file.read(1 << 16)
        if chunk != source_file.read(len(chunk) or 1):
            return None, None
        if not chunk:
            return hasher.hexdigest(), (b"".join(chunks) if chunks is not None else None)
        hasher.update(chunk)
        if chunks is not None:
            chunks.append(chunk)


def copy_local_dependency(dep_ref, install_path, *, declaring_dir, source_root, user_scope):
    """Anchor and copy a local dependency; return ``None`` or the failure reason.

    The anchor comes from :func:`apm_cli.deps.path_anchoring.local_dep_base_dir`
    so a relative path resolves against the package that declared it.
    """
    from apm_cli.deps.path_anchoring import USER_SCOPE_RELATIVE_PATH_ERROR, local_dep_base_dir

    base_dir = local_dep_base_dir(
        dep_ref.local_path,
        declaring_dir=declaring_dir,
        source_root=source_root,
        user_scope=user_scope,
    )
    if base_dir is None:
        return f"{dep_ref.local_path} -- {USER_SCOPE_RELATIVE_PATH_ERROR}"
    try:
        materialize_local_package(dep_ref, install_path, base_dir)
    except LocalPackageError as exc:
        return str(exc)
    return None
