"""Local-bundle detection, integrity verification, and target-mismatch checks.

This module powers ``apm install <local-bundle-path>`` (issue #1098).  A local
bundle is a directory, ``.zip``, or ``.tar.gz`` produced by ``apm pack`` -- it contains a
``plugin.json`` at its root and (for bundles produced by recent versions of
APM) an ``apm.lock.yaml`` carrying the per-file SHA-256 manifest under
``pack.bundle_files``.

Public surface:

- :class:`LocalBundleInfo` -- frozen descriptor returned by detection.
- :func:`detect_local_bundle` -- probe a path; return ``LocalBundleInfo`` or
  ``None``.  Tarballs are transparently extracted to a temp directory and the
  caller is responsible for cleanup via ``info.temp_dir``.
- :func:`verify_bundle_integrity` -- walk the bundle, hash every file listed
  under ``pack.bundle_files``, and return a list of error strings (empty
  means OK).  Symlinks are always rejected.
- :func:`check_target_mismatch` -- compare bundle targets to install
  targets; return a warning string when the bundle was packed for targets
  the caller is not installing into.
- :func:`read_bundle_plugin_json` -- parse ``plugin.json`` at bundle root;
  return ``{}`` when missing or invalid.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from apm_cli.core.scope import manifest_file

from ..agent_plugins.constants import COM_MICROSOFT_APM_NAMESPACE
from ..agent_plugins.errors import AgentPluginManifestError
from ..agent_plugins.io import read_json_document
from ..install.primitive_classification import (
    PluginSchemaRoute,
    classify_plugin_manifest_schema,
)
from ..utils.archive import (
    MAX_ZIP_ENTRIES,
    MAX_ZIP_UNCOMPRESSED,
    ArchiveError,
    _extract_tar_gz_file,
    safe_extract_zip,
)
from ..utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    validate_path_segments,
)
from ..utils.yaml_io import load_yaml_str
from .formats import BundleFormat

if TYPE_CHECKING:
    from ..agent_plugins.ir import AgentPlugin, AgentPluginDetection

_MAX_ZIP_ENTRIES = MAX_ZIP_ENTRIES
_MAX_ZIP_UNCOMPRESSED = MAX_ZIP_UNCOMPRESSED


def route_agent_plugin_package(package_root: Path) -> AgentPluginDetection | None:
    """Route one materialized package through canonical Agent Plugin admission."""
    from ..agent_plugins.loader import detect_agent_plugin
    from ..models.validation import PackageType, detect_package_type

    detection = detect_agent_plugin(package_root)
    if detection is None:
        return None
    package_type, _ = detect_package_type(
        package_root,
        agent_plugin_detection=detection,
    )
    if package_type != PackageType.AGENT_PLUGIN:
        if package_type == PackageType.INVALID and detection.error is not None:
            raise detection.error
        return None
    if detection.error is not None:
        raise detection.error
    return detection


@dataclass(frozen=True)
class LocalBundleInfo:
    """Descriptor for a detected local bundle.

    Attributes:
        source_dir: Filesystem path to the bundle root.  For tarballs this
            points inside the extraction directory.
        plugin_json: Parsed ``plugin.json`` (empty dict when absent).
        package_id: Slug derived from ``plugin.json["id"]``, falling back to
            the bundle directory name.
        lockfile: Parsed ``apm.lock.yaml`` content (or ``None`` when the
            bundle was produced by an older APM version that did not embed
            the lockfile).
        pack_targets: Targets the bundle was packed for, derived from
            ``lockfile["pack"]["target"]``.  Empty list when unknown.
        format: Bundle format family for the bundle root.
        agent_plugin: Canonical IR for an admitted Agent Plugin bundle.
        is_archive: ``True`` when the source path was a ``.zip`` or ``.tar.gz``.
        temp_dir: Extraction directory for tarballs (caller must clean up).
            ``None`` for directory bundles.
    """

    source_dir: Path
    plugin_json: dict[str, Any]
    package_id: str
    lockfile: dict[str, Any] | None
    pack_targets: list[str] = field(default_factory=list)
    format: str = BundleFormat.CLAUDE_PLUGIN.value
    agent_plugin: AgentPlugin | None = None
    is_archive: bool = False
    temp_dir: Path | None = None


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def read_bundle_plugin_json(bundle_dir: Path) -> dict[str, Any]:
    """Parse ``plugin.json`` at *bundle_dir*; return ``{}`` if missing."""
    pj_path = bundle_dir / "plugin.json"
    if not pj_path.exists() and not pj_path.is_symlink():
        return {}
    try:
        data = read_json_document(pj_path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _reject_metadata_collisions(bundle_dir: Path) -> None:
    """Reject case-colliding or duplicate canonical Agent metadata names."""
    canonical_names = {"plugin.json", "mcp.json", "apm.lock.yaml"}
    collisions: dict[str, list[str]] = {}
    for entry in bundle_dir.iterdir():
        folded = entry.name.casefold()
        if folded in canonical_names:
            collisions.setdefault(folded, []).append(entry.name)
    invalid = {
        name: entries
        for name, entries in collisions.items()
        if len(entries) != 1 or entries[0] != name
    }
    extension_root = bundle_dir / COM_MICROSOFT_APM_NAMESPACE
    if extension_root.is_dir() and not extension_root.is_symlink():
        lsp_entries = [
            entry.name for entry in extension_root.iterdir() if entry.name.casefold() == "lsp.json"
        ]
        if len(lsp_entries) != 1 or lsp_entries[0] != "lsp.json":
            if lsp_entries:
                invalid["com.microsoft.apm/lsp.json"] = lsp_entries
    if invalid:
        detail = "; ".join(
            f"{name}: {', '.join(sorted(entries))}" for name, entries in sorted(invalid.items())
        )
        raise ValueError(f"Bundle contains ambiguous metadata paths: {detail}")


def _read_bundle_lockfile(bundle_dir: Path) -> dict[str, Any] | None:
    """Parse ``apm.lock.yaml`` at *bundle_dir*; return ``None`` if missing or malformed.

    Warns (never refuses) when a newer APM than this one wrote it; refuses a
    lockfile that is not a regular file (:class:`LockfileNotRegularError`).
    """
    from ..deps.lockfile_regular import LockfileNotRegularError, read_lockfile_text

    lf_path = bundle_dir / "apm.lock.yaml"
    try:
        data = load_yaml_str(read_lockfile_text(lf_path))
    except LockfileNotRegularError:
        raise  # a FIFO, socket or directory is refused by name, never read as absent (#5666)
    except (yaml.YAMLError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    from ..deps.lockfile import recorded_generator, require_supported_lockfile_version
    from ..deps.lockfile_generator import warn_if_newer

    version = data["lockfile_version"] = require_supported_lockfile_version(data)
    warn_if_newer(lf_path, recorded_generator(data), lockfile_version=version, bundle=True)
    return data


def _has_pack_manifest(bundle_dir: Path) -> bool:
    """Return whether ``apm.lock.yaml`` carries the ``pack`` manifest written by ``apm pack``."""
    pack = (_read_bundle_lockfile(bundle_dir) or {}).get("pack")
    return isinstance(pack, dict) and bool(pack)


def packed_mcp_targets(lockfile: dict[str, Any] | None) -> dict[str, dict[str, list[str]]]:
    """``{server: {"targets": [...]}}`` for each MCP server its author limited (#7332).

    A packed lock's ``mcp_configs`` carries only those limits. Target names
    this APM does not know are dropped; ``apm pack`` packs only servers that
    reach Claude, so a packed limit always keeps ``claude``.
    """
    from ..integration.targets import KNOWN_TARGETS
    from ..models.dependency.subsets import canonical_target_name

    if not lockfile or not isinstance(lockfile.get("pack"), dict):
        return {}
    configs = lockfile.get("mcp_configs")
    limits: dict[str, dict[str, list[str]]] = {}
    for name, config in configs.items() if isinstance(configs, dict) else ():
        # architecture-authority-exempt: dependency-target-subset
        raw = config.get("targets") if isinstance(config, dict) else None
        if not isinstance(raw, list):
            continue
        names = {canonical_target_name(t.strip().lower()) for t in raw if isinstance(t, str)}
        known = sorted(names & set(KNOWN_TARGETS))
        if known:
            limits[str(name)] = {"targets": known}
    return limits


def _extract_pack_targets(lockfile: dict[str, Any] | None) -> list[str]:
    """Return list of pack targets from a parsed bundle lockfile."""
    if not lockfile:
        return []
    pack = lockfile.get("pack") or {}
    target = pack.get("target")  # architecture-authority-exempt: bundle-pack-metadata
    if target is None:
        return []
    if isinstance(target, list):
        return [str(t).strip() for t in target if str(t).strip()]
    if isinstance(target, str):
        return [t.strip() for t in target.split(",") if t.strip()]
    return []


def _build_info(
    bundle_dir: Path,
    *,
    is_archive: bool,
    temp_dir: Path | None,
) -> LocalBundleInfo:
    _reject_metadata_collisions(bundle_dir)
    manifest_path = bundle_dir / "plugin.json"
    try:
        plugin_json = read_json_document(manifest_path, reject_duplicate_schema=True)
    except (OSError, ValueError) as exc:
        raise AgentPluginManifestError(f"Bundle plugin.json is missing or invalid: {exc}") from exc
    if not isinstance(plugin_json, dict) or not plugin_json:
        raise AgentPluginManifestError(
            "Bundle plugin.json is missing or invalid: manifest must be a JSON object"
        )
    schema_route = classify_plugin_manifest_schema(plugin_json)
    agent_plugin = None
    if schema_route is PluginSchemaRoute.AGENT_PLUGIN:
        from ..agent_plugins.loader import load_agent_plugin

        agent_plugin = load_agent_plugin(bundle_dir)
    lockfile = _read_bundle_lockfile(bundle_dir)
    package_id = (
        str(plugin_json.get("id") or plugin_json.get("name") or "").strip() or bundle_dir.name
    )
    bundle_format = (
        BundleFormat.AGENT_PLUGIN.value
        if schema_route is PluginSchemaRoute.AGENT_PLUGIN
        else BundleFormat.CLAUDE_PLUGIN.value
    )
    return LocalBundleInfo(
        source_dir=bundle_dir,
        plugin_json=plugin_json,
        package_id=package_id,
        lockfile=lockfile,
        pack_targets=_extract_pack_targets(lockfile),
        format=bundle_format,
        agent_plugin=agent_plugin,
        is_archive=is_archive,
        temp_dir=temp_dir,
    )


def _looks_like_tarball(path: Path) -> bool:
    name = path.name.lower()
    return name.endswith(".tar.gz") or name.endswith(".tgz")


def _looks_like_legacy_apm_bundle(path: Path) -> bool:
    """Return ``True`` when *path* is a tarball packed with ``--format apm``.

    Legacy bundles contain ``apm.lock.yaml`` at the bundle root but NO
    ``plugin.json``.  This helper extracts the tarball to a temp directory,
    checks for the signal, and cleans up.  Returns ``False`` on any I/O
    error (caller should fall through to the generic error message).
    """
    if not (path.is_file() and _looks_like_tarball(path)):
        return False
    tmp = Path(tempfile.mkdtemp(prefix="apm-legacy-probe-"))
    try:
        _extract_tar_gz_file(path, str(tmp))
        # Locate the inner directory (apm pack uses arcname=<bundle-name>)
        root = tmp
        children = [p for p in tmp.iterdir() if p.is_dir()]
        if len(children) == 1:
            root = children[0]
        return (root / "apm.lock.yaml").is_file() and not (root / "plugin.json").is_file()
    except (ArchiveError, OSError):
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _find_extracted_root(extract_dir: Path) -> Path | None:
    """Find the bundle root inside an extracted tarball.

    Tarballs produced by ``apm pack`` use ``arcname=<bundle-name>``, so
    contents land under ``<extract_dir>/<bundle-name>/``.  Falls back to
    *extract_dir* itself if a top-level ``plugin.json`` is found.
    """
    if (extract_dir / "plugin.json").is_file():
        return extract_dir
    children = [p for p in extract_dir.iterdir() if p.is_dir()]
    if len(children) == 1 and (children[0] / "plugin.json").is_file():
        return children[0]
    for child in children:
        if (child / "plugin.json").is_file():
            return child
    return None


def _extract_zip_bundle(path: Path) -> LocalBundleInfo | None:
    """Extract a ``.zip`` bundle to a temp dir and return :class:`LocalBundleInfo`.

    Applies the same security checks as the tar.gz branch and enforces the ZIP
    size quota while streaming each entry. Returns ``None`` only when the file
    is not a readable ZIP bundle or no ``plugin.json`` root is found; security
    violations raise ``ValueError`` with a targeted reason.
    """
    temp_dir = Path(tempfile.mkdtemp(prefix="apm-local-bundle-"))
    try:
        with zipfile.ZipFile(path, "r") as zf:
            safe_extract_zip(
                zf,
                temp_dir,
                max_entries=_MAX_ZIP_ENTRIES,
                max_uncompressed=_MAX_ZIP_UNCOMPRESSED,
                error_type=ValueError,
            )
    except (zipfile.BadZipFile, OSError):
        shutil.rmtree(temp_dir, ignore_errors=True)
        return None
    except ValueError:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    bundle_root = _find_extracted_root(temp_dir)
    if bundle_root is None:
        shutil.rmtree(temp_dir, ignore_errors=True)
        return None
    try:
        return _build_info(
            bundle_root,
            is_archive=True,
            temp_dir=temp_dir,
        )
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


BUNDLE_ARCHIVES = (".zip", ".tar.gz", ".tgz")


def names_bundle_archive(path: Path) -> bool:
    """Whether *path* is named as a bundle archive (its name only: no stat)."""
    return Path(path).name.lower().endswith(BUNDLE_ARCHIVES)


def looks_like_local_bundle(path: Path) -> bool:
    """Cheap shape check for a local bundle path, without extracting archives: one stat
    for a folder (its root ``plugin.json``), one more only for an archive-named path."""
    path = Path(path)
    if (path / "plugin.json").is_file():
        return True
    return names_bundle_archive(path) and path.is_file()


def declared_bundle_shape(path: Path) -> bool:
    """Whether a declared local dependency *path* is shaped as a packed bundle, asked once
    per command (the server-name preflight and the key probe read the same declared
    paths; a declared source does not change mid-command)."""
    import os

    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo("install.bundle_trust_keys.declared_bundle_shape")
    key = os.path.normpath(os.path.abspath(os.fspath(path)))
    if memo is not None and key in memo:
        return memo[key]
    shaped = looks_like_local_bundle(Path(path))
    if memo is not None:
        memo[key] = shaped
    return shaped


def detect_local_bundle(path: Path) -> LocalBundleInfo | None:
    """Probe *path*; return :class:`LocalBundleInfo` or ``None``.

    A path qualifies when it is either:

    - A directory containing ``plugin.json`` at its root, unless it also has
      an ``apm.yml`` and its ``apm.lock.yaml`` carries no ``pack`` manifest
      (that is an APM source package, installed as a local dependency), OR
    - A ``.zip`` archive whose extracted root contains ``plugin.json``, OR
    - A ``.tar.gz`` / ``.tgz`` archive whose extracted root contains
      ``plugin.json``.

    Archives are extracted to a fresh temporary directory; the caller is
    responsible for cleaning ``info.temp_dir`` after the install completes.
    """
    path = Path(path)
    if not path.exists():
        return None

    if path.is_dir():
        if not (path / "plugin.json").is_file():
            return None
        if manifest_file(path).is_file() and not _has_pack_manifest(path):
            return None
        return _build_info(
            path,
            is_archive=False,
            temp_dir=None,
        )

    if path.is_file() and path.name.lower().endswith(".zip"):
        return _extract_zip_bundle(path)

    if path.is_file() and _looks_like_tarball(path):
        temp_dir = Path(tempfile.mkdtemp(prefix="apm-local-bundle-"))
        try:
            _extract_tar_gz_file(path, str(temp_dir))
        except (ArchiveError, OSError):
            shutil.rmtree(temp_dir, ignore_errors=True)
            return None
        bundle_root = _find_extracted_root(temp_dir)
        if bundle_root is None:
            shutil.rmtree(temp_dir, ignore_errors=True)
            return None
        try:
            return _build_info(
                bundle_root,
                is_archive=True,
                temp_dir=temp_dir,
            )
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    return None


# ---------------------------------------------------------------------------
# Integrity verification
# ---------------------------------------------------------------------------


def _normalize_hash(value: str) -> str:
    """Strip an optional ``sha256:`` prefix and lowercase the hex digest.

    Raises :class:`ValueError` when the value carries an unsupported
    algorithm prefix (e.g. ``sha512:...``) so callers cannot silently
    accept a hash they will never compute.
    """
    if value.startswith("sha256:"):
        return value[len("sha256:") :].strip().lower()
    if ":" in value:
        raise ValueError(f"Unsupported hash algorithm prefix in: {value!r}")
    return value.strip().lower()


def verify_bundle_integrity(bundle_dir: Path, lockfile: dict[str, Any]) -> list[str]:
    """Walk *bundle_dir* and verify each file against ``pack.bundle_files``, once per
    command for the same folder and manifest (admission and the approval key ask alike).

    Returns a list of human-readable error strings -- empty means the bundle
    is intact.  Symlinks anywhere under *bundle_dir* are always rejected,
    even when not listed in the manifest (a symlink injected after pack
    time is a tampering signal).  Files present in the bundle but absent
    from ``pack.bundle_files`` (other than ``apm.lock.yaml`` and
    ``plugin.json``) are also flagged: the manifest is the source of truth.
    """
    import os

    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo("bundle.local_bundle.verify_bundle_integrity")
    pack = lockfile.get("pack") if isinstance(lockfile, dict) else None
    key = (os.path.realpath(bundle_dir), repr((pack or {}).get("bundle_files")))
    if memo is not None and key in memo:
        return list(memo[key])
    errors = _verify_bundle_integrity(bundle_dir, lockfile)
    if memo is not None:
        memo[key] = tuple(errors)
    return errors


def _verify_bundle_integrity(bundle_dir: Path, lockfile: dict[str, Any]) -> list[str]:
    errors: list[str] = []

    # 1) Reject any symlink under the bundle root, regardless of manifest.
    for fp in bundle_dir.rglob("*"):
        if fp.is_symlink():
            rel = fp.relative_to(bundle_dir).as_posix()
            errors.append(f"Symlink rejected in bundle: {rel}")

    # 2) Verify each file listed in pack.bundle_files.
    pack = lockfile.get("pack") or {}
    bundle_files = pack.get("bundle_files") or {}
    if not isinstance(bundle_files, dict):
        errors.append("pack.bundle_files is not a mapping")
        return errors

    listed_rels: set[str] = set()
    for rel, expected in sorted(bundle_files.items()):
        # Reject lockfile-content keys that try to escape the bundle root.
        # One spelling per file: an empty, dot-only or backslash segment would name a
        # listed file a second way.
        try:
            validate_path_segments(
                str(rel), context="bundle_files key", reject_empty=True, reject_all_dots=True
            )
        except PathTraversalError as exc:
            errors.append(f"Unsafe bundle_files entry {rel!r}: {exc}")
            continue
        if "\\" in str(rel):
            errors.append(f"Unsafe bundle_files entry {rel!r}: a backslash is not a separator")
            continue
        target = bundle_dir / rel
        try:
            ensure_path_within(target, bundle_dir)
        except PathTraversalError as exc:
            errors.append(f"Unsafe bundle_files entry {rel!r}: {exc}")
            continue
        listed_rels.add(str(rel))
        if target.is_symlink():
            # Already reported by the symlink sweep above; skip hashing.
            continue
        if not target.is_file():
            errors.append(f"Missing bundle file: {rel}")
            continue
        try:
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError as exc:
            errors.append(f"Cannot read bundle file {rel}: {exc}")
            continue
        try:
            normalized_expected = _normalize_hash(str(expected))
        except ValueError as exc:
            errors.append(f"Invalid hash for {rel}: {exc}")
            continue
        if actual != normalized_expected:
            errors.append(
                f"Hash mismatch for {rel}: expected "
                f"{normalized_expected[:12]}..., got {actual[:12]}..."
            )

    # 3) Detect extra files present in the bundle but not listed in
    # pack.bundle_files.  Anything outside the manifest is a tampering
    # signal -- the only allowed exclusions are the bundle's own
    # apm.lock.yaml and plugin.json.
    _ALLOWED_EXTRAS = {"apm.lock.yaml", "plugin.json"}
    for fp in bundle_dir.rglob("*"):
        if not fp.is_file() or fp.is_symlink():
            continue
        rel = fp.relative_to(bundle_dir).as_posix()
        if rel in _ALLOWED_EXTRAS or rel in listed_rels:
            continue
        errors.append(f"Unlisted bundle file (not in pack.bundle_files): {rel}")

    return errors


# ---------------------------------------------------------------------------
# Target mismatch
# ---------------------------------------------------------------------------


def check_target_mismatch(
    bundle_targets: list[str],
    install_targets: list[str],
) -> str | None:
    """Return a warning string when bundle targets are not covered.

    Returns ``None`` when:

    - ``bundle_targets`` is empty (pre-constraint bundle, no metadata), OR
    - ``bundle_targets`` contains ``"all"`` (target-agnostic bundle), OR
    - ``install_targets`` is a superset of ``bundle_targets``.

    Otherwise returns a human-readable warning naming the missing targets.
    """
    if not bundle_targets:
        return None
    from ..core.target_catalog import accepted_target_values
    from ..core.target_detection import normalize_target_name

    # ``pack.target`` is informational metadata: ignore names this CLI does
    # not know (e.g. ``"minimal"``, which older ``apm pack`` recorded for a
    # project with no target folder, or a target from a newer APM) instead
    # of failing the install.
    known = accepted_target_values()
    bundle_set = {t.strip() for t in bundle_targets if t and t.strip() in known}
    # Issue #1207: ``"all"`` (or nothing known) means target-agnostic. Such
    # bundles cover any install target, so no mismatch warning is appropriate.
    if not bundle_set or "all" in bundle_set:
        return None
    install_set = {t.strip() for t in install_targets if t and t.strip()}

    normalized_install = {normalize_target_name(target) for target in install_set}
    missing = sorted(
        target for target in bundle_set if normalize_target_name(target) not in normalized_install
    )
    if not missing:
        return None
    return (
        "Bundle was packed for targets [{packed}] but install resolved to "
        "[{active}]. The following packed targets will not receive files: "
        "{missing}"
    ).format(
        packed=", ".join(sorted(bundle_set)),
        active=", ".join(sorted(install_set)) or "<none>",
        missing=", ".join(missing),
    )


def warn_target_mismatch(bundle_info: LocalBundleInfo, targets: list, logger: Any) -> None:
    """Warn when the install's targets leave some of the bundle's packed targets out."""
    warning = check_target_mismatch(
        bundle_targets=bundle_info.pack_targets, install_targets=[t.name for t in targets]
    )
    if warning:
        logger.warning(warning)


def bundle_declares_mcp(bundle_info: LocalBundleInfo) -> bool:
    """Whether a local bundle ships ``.mcp.json`` / ``mcp.json`` metadata.

    A bundle with an embedded lockfile declares it in ``pack.bundle_files``;
    one without is read from its source directory.
    """
    names = {".mcp.json", "mcp.json"}
    if bundle_info.lockfile is not None:
        bundle_files = (bundle_info.lockfile.get("pack") or {}).get("bundle_files") or {}
        return isinstance(bundle_files, dict) and any(
            str(path).lower() in names for path in bundle_files
        )
    if bundle_info.source_dir is None:
        return False
    return any(
        path.is_file() and path.name.lower() in names for path in bundle_info.source_dir.iterdir()
    )


def clean_up_on_exit(ctx, info: LocalBundleInfo) -> None:
    """Remove *info*'s extraction directory when the command exits, refused or not."""
    if info.temp_dir is not None:
        ctx.call_on_close(lambda: shutil.rmtree(info.temp_dir, ignore_errors=True))
