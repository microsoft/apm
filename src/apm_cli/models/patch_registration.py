"""Read and validate retained patch intent from the consumer's root manifest."""

from __future__ import annotations

import re
import stat
from collections import defaultdict
from dataclasses import dataclass
from os import stat_result
from pathlib import Path, PurePosixPath, PureWindowsPath

from apm_cli.core.scope import manifest_file
from apm_cli.utils.content_hash import _EXCLUDED_DIRS, _EXCLUDED_ROOT_FILES
from apm_cli.utils.path_security import ensure_path_within, validate_path_segments

from .apm_package import APMPackage
from .dependency import DependencyReference
from .dependency.replacement import build_replacement_index
from .manifest_io import InvalidManifestError, load_manifest_roundtrip

_HUNK = re.compile(r"@@ -(\d{1,10})(?:,(\d{1,10}))? \+(\d{1,10})(?:,(\d{1,10}))? @@[^\r\n]*")
_NO_NEWLINE = r"\ No newline at end of file"
_RESERVED_DIRS = _EXCLUDED_DIRS | {"apm_modules"}
_PROTECTED_NAMES = {"apm.yml", "apm.yaml", "apm.lock.yaml", "apm.lock.yml"}
_BINARY_SUFFIXES = {
    ".class",
    ".dll",
    ".dylib",
    ".exe",
    ".jar",
    ".o",
    ".obj",
    ".pyc",
    ".pyd",
    ".so",
    ".wasm",
}


@dataclass(frozen=True)
class PatchRegistration:
    package: str
    path: str
    allow_unused: bool = False


def portable_patch_parts(path: str) -> tuple[str, ...]:
    validate_path_segments(path, context="patch path", reject_empty=True, reject_all_dots=True)
    parts = tuple(path.split("/"))
    for part in parts:
        if (
            any(character in part for character in '\\:<>|"?#*')
            or any(ord(character) < 32 or ord(character) == 127 for character in part)
            or part.endswith((".", " "))
            or PureWindowsPath(part).is_reserved()
            or part.casefold() in _RESERVED_DIRS
        ):
            raise InvalidManifestError(f"Invalid patch path: {path!r}")
    return parts


def is_link_or_reparse(info: stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _unlinked_path(root: Path, parts: tuple[str, ...], *, allow_missing: bool = False) -> Path:
    current = root
    for part in parts:
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if not allow_missing:
                raise
            continue
        if is_link_or_reparse(info):
            raise InvalidManifestError(f"Patch path crosses a link or reparse point: {current}")
    return ensure_path_within(current, root)


def patch_artifact_parts(path: str) -> tuple[str, ...]:
    """Validate the portable, project-relative spelling of a patch artifact."""
    parts = portable_patch_parts(path)
    if PurePosixPath(path).suffix != ".patch":
        raise InvalidManifestError(f"Retained patch must have a .patch suffix: {path!r}")
    return parts


def checked_patch_path(root: Path, path: str) -> Path:
    """Check an artifact destination, including existing parent components."""
    return _unlinked_path(root, patch_artifact_parts(path), allow_missing=True)


def read_patch_artifact(root: Path, path: str) -> bytes:
    """Read a regular, project-contained patch artifact."""
    try:
        artifact = checked_patch_path(root, path)
        if not artifact.exists():
            raise FileNotFoundError(artifact)
        if not artifact.is_file():
            raise InvalidManifestError(f"Retained patch is not a regular file: {path!r}")
        return artifact.read_bytes()
    except OSError as exc:
        raise InvalidManifestError(f"Cannot read retained patch {path!r}: {exc}") from exc


def _target_path(line: str, prefix: str) -> str:
    if not line.startswith(prefix):
        raise InvalidManifestError("Expected a unified diff file header")
    return line[len(prefix) :]


def _validate_target(path: str, repository_prefix: str) -> None:
    parts = portable_patch_parts(path)
    if repository_prefix and not path.startswith(f"{repository_prefix}/"):
        raise InvalidManifestError(f"Patch target is outside the package subtree: {path!r}")
    if (
        parts[-1].casefold() in (_PROTECTED_NAMES | _EXCLUDED_ROOT_FILES)
        or PurePosixPath(path).suffix.casefold() in _BINARY_SUFFIXES
    ):
        raise InvalidManifestError(f"Unsupported patch target: {path!r}")


@dataclass(frozen=True)
class PatchHunk:
    offset: int
    before: bytes
    after: bytes


@dataclass(frozen=True)
class FilePatch:
    path: str
    addition: bool
    hunks: tuple[PatchHunk, ...]


def _hunk_ranges(
    header: str, *, addition: bool, prior_ends: tuple[int, int]
) -> tuple[int, int, int, tuple[int, int]]:
    match = _HUNK.fullmatch(header)
    if not match:
        raise InvalidManifestError("Invalid unified diff hunk header")
    old_start, old_count, new_start, new_count = (
        int(value) if value is not None else 1 for value in match.groups()
    )
    if (
        (old_count and not old_start)
        or (new_count and not new_start)
        or (addition and (old_start or old_count or new_start != 1))
    ):
        raise InvalidManifestError("Invalid unified diff hunk range")
    old_offset = old_start - bool(old_count)
    new_offset = new_start - bool(new_count)
    if old_offset < prior_ends[0] or new_offset < prior_ends[1]:
        raise InvalidManifestError("Unified diff hunks overlap or are out of order")
    if old_offset - prior_ends[0] != new_offset - prior_ends[1]:
        raise InvalidManifestError("Unified diff hunk ranges have inconsistent context gaps")
    ends = (old_offset + old_count, new_offset + new_count)
    return old_offset, old_count, new_count, ends


def _consume_hunk(
    lines: list[str], index: int, *, addition: bool, prior_ends: tuple[int, int]
) -> tuple[int, tuple[int, int], PatchHunk]:
    if index >= len(lines):
        raise InvalidManifestError("Expected a unified diff hunk")
    offset, old_count, new_count, ends = _hunk_ranges(
        lines[index], addition=addition, prior_ends=prior_ends
    )
    index += 1
    before: list[str] = []
    after: list[str] = []
    while len(before) < old_count or len(after) < new_count:
        line = lines[index] if index < len(lines) else ""
        kind = line[:1]
        if kind not in (" ", "-", "+"):
            raise InvalidManifestError("Truncated or invalid unified diff hunk")
        value = line[1:]
        if is_generated_patch_line(value):
            raise InvalidManifestError("Compiled output cannot be retained as a patch")
        index += 1
        marker = index < len(lines) and lines[index] == _NO_NEWLINE
        if marker:
            index += 1
        value += "" if marker else "\n"
        if kind != "+":
            before.append(value)
        if kind != "-":
            after.append(value)
        if len(before) > old_count or len(after) > new_count:
            raise InvalidManifestError("Unified diff hunk does not match its line counts")
    return index, ends, _build_hunk(offset, before, after)


def _build_hunk(offset: int, before: list[str], after: list[str]) -> PatchHunk:
    if any(not line.endswith("\n") for line in before[:-1] + after[:-1]):
        raise InvalidManifestError("Unexpected no-newline marker inside a hunk")
    preimage = "".join(before).encode("utf-8")
    postimage = "".join(after).encode("utf-8")
    if preimage == postimage:
        raise InvalidManifestError("Unified diff hunk contains no changes")
    return PatchHunk(offset, preimage, postimage)


def is_generated_patch_line(line: str) -> bool:
    from apm_cli.compilation.build_id import has_build_id_line
    from apm_cli.compilation.constants import (
        AGENTS_MD_GENERATED_MARKER,
        DISTRIBUTED_AGENTS_MD_GENERATED_MARKER,
        GEMINI_MD_GENERATED_MARKER,
    )

    """Recognize APM-generated output even when its build ID is stale."""
    return line.strip() in (
        AGENTS_MD_GENERATED_MARKER,
        DISTRIBUTED_AGENTS_MD_GENERATED_MARKER,
        GEMINI_MD_GENERATED_MARKER,
    ) or has_build_id_line(line.rstrip("\r"))


def _file_patch(lines: list[str], index: int, repository_prefix: str) -> tuple[int, FilePatch]:
    old = _target_path(lines[index], "--- ")
    new = _target_path(lines[index + 1] if index + 1 < len(lines) else "", "+++ b/")
    addition = old == "/dev/null"
    if not addition and old != f"a/{new}":
        raise InvalidManifestError("Retained patches cannot rename or delete files")
    _validate_target(new, repository_prefix)
    index, ends, hunk = _consume_hunk(lines, index + 2, addition=addition, prior_ends=(0, 0))
    hunks = [hunk]
    while index < len(lines) and lines[index].startswith("@@") and not addition:
        if any(part and not part.endswith(b"\n") for part in (hunk.before, hunk.after)):
            raise InvalidManifestError("Unexpected no-newline marker before a later hunk")
        index, ends, hunk = _consume_hunk(lines, index, addition=False, prior_ends=ends)
        hunks.append(hunk)
    relative = new.removeprefix(f"{repository_prefix}/") if repository_prefix else new
    return index, FilePatch(relative, addition, tuple(hunks))


def parse_patch(data: bytes, *, repository_prefix: str = "") -> tuple[FilePatch, ...]:
    """Parse the supported unified diff and return package-relative edits."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidManifestError("Retained patch must be UTF-8 text") from exc
    if "\x00" in text or not text.endswith("\n"):
        raise InvalidManifestError("Retained patch must be a complete text unified diff")
    lines = text[:-1].split("\n")
    index = 0
    while index < len(lines) and lines[index].startswith("#"):
        index += 1

    targets: set[str] = set()
    edits = []
    while index < len(lines):
        index, edit = _file_patch(lines, index, repository_prefix)
        key = edit.path.casefold()
        if key in targets:
            raise InvalidManifestError(f"Repeated patch target: {edit.path!r}")
        targets.add(key)
        edits.append(edit)
    if not edits:
        raise InvalidManifestError("Retained patch contains no file changes")
    return tuple(edits)


def validate_patch(data: bytes, *, repository_prefix: str = "") -> None:
    """Validate an artifact using the same parser as source-image application."""
    parse_patch(data, repository_prefix=repository_prefix)


def _registrations(raw: object) -> tuple[PatchRegistration, ...]:
    if not isinstance(raw, list):
        raise InvalidManifestError("Root patches must be a list")
    registrations = []
    for item in raw:
        if not isinstance(item, dict) or not {"package", "path"} <= set(item) <= {
            "package",
            "path",
            "allow_unused",
        }:
            raise InvalidManifestError("Each patch registration must contain package and path")
        package, path = item["package"], item["path"]
        if not all(isinstance(value, str) and value.strip() for value in (package, path)):
            raise InvalidManifestError("Patch package and path must be nonempty strings")
        allow_unused = item.get("allow_unused", False)
        if type(allow_unused) is not bool:
            raise InvalidManifestError("Patch allow_unused must be a boolean")
        registrations.append(PatchRegistration(package, path, allow_unused))
    return tuple(registrations)


def _root_owner(
    registration: PatchRegistration, owners: dict[str, list[DependencyReference]]
) -> DependencyReference:
    matches = owners.get(registration.package, [])
    if len(matches) != 1 or matches[0].is_local:
        raise InvalidManifestError(
            f"Patch package {registration.package!r} must name one canonical remote root dependency"
        )
    return matches[0]


def checked_root_manifest(root: Path) -> Path:
    """Return the consumer manifest after rejecting linked manifest files."""
    return _unlinked_path(root, (manifest_file(root).name,))


def load_root_patch_registrations(project_root: Path) -> tuple[PatchRegistration, ...]:
    """Validate patch registrations for an explicitly selected consumer root."""
    registrations, _ = snapshot_root_patch_artifacts(project_root)
    return registrations


def native_reconciliation_patch_keys(root: Path) -> frozenset[str]:
    """Identify root patch intent before a native reconciler selects a source."""
    from apm_cli.core.scope import manifest_file

    manifest = manifest_file(root)
    if not manifest.exists() and not manifest.is_symlink():
        return frozenset()
    return frozenset(entry.package for entry in load_root_patch_registrations(root))


def snapshot_root_patch_artifacts(
    project_root: Path,
    *,
    manifest_text: str | None = None,
) -> tuple[tuple[PatchRegistration, ...], dict[str, bytes]]:
    """Return root registrations and the exact artifact bytes validated for them."""
    root = project_root.resolve(strict=True)
    manifest = checked_root_manifest(root)
    artifacts: dict[str, bytes] = {}
    if manifest_text is None:
        data = load_manifest_roundtrip(manifest)
    else:
        from apm_cli.utils.yaml_io import load_yaml_roundtrip_str

        from .manifest_io import check_manifest_text

        data = load_yaml_roundtrip_str(check_manifest_text(manifest, manifest_text))
    registrations = validate_root_patch_registrations(root, data, loaded_artifacts=artifacts)
    return registrations, artifacts


def validate_root_patch_registrations(
    root: Path,
    data: object,
    *,
    proposed: dict[str, bytes] | None = None,
    loaded_artifacts: dict[str, bytes] | None = None,
) -> tuple[PatchRegistration, ...]:
    """Validate root manifest data and any artifacts staged for publication."""
    if not isinstance(data, dict):
        raise InvalidManifestError("Root manifest must be a mapping")
    registrations = _registrations(data.get("patches", []))
    if not registrations:
        return ()

    package = APMPackage.from_mapping(
        data, package_path=root, manifest_path=manifest_file(root), create_config=False
    )
    owners: dict[str, list[DependencyReference]] = defaultdict(list)
    for dependency in package.get_all_apm_dependencies():
        owners[dependency.get_unique_key()].append(dependency)
    replacements = build_replacement_index(package.replace_rules or [])
    seen_packages: set[str] = set()
    seen_paths: set[str] = set()
    for registration in registrations:
        owner = _root_owner(registration, owners)
        if replacements.lookup(owner) is not None:
            raise InvalidManifestError(
                f"Patch owner uses a source replacement: {registration.package}"
            )
        path_key = registration.path.casefold()
        if registration.package in seen_packages or path_key in seen_paths:
            raise InvalidManifestError(f"Duplicate patch registration: {registration}")
        seen_packages.add(registration.package)
        seen_paths.add(path_key)
        prefix = owner.virtual_path if owner.is_virtual_subdirectory() else ""
        path = registration.path
        content = proposed.get(path) if proposed is not None else None
        if content is None:
            content = read_patch_artifact(root, path)
        else:
            checked_patch_path(root, path)
        validate_patch(content, repository_prefix=prefix or "")
        if loaded_artifacts is not None:
            loaded_artifacts[path] = content
    return registrations
