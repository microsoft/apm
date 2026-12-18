"""Build an isolated retained-patch source image from verified upstream bytes."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from bisect import bisect_left
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from apm_cli.deps.carried_license import (
    CarriedLicense,
    carried_license_paths,
    verify_locked_package,
)
from apm_cli.models.patch_registration import (
    FilePatch,
    PatchHunk,
    is_generated_patch_line,
    is_link_or_reparse,
    parse_patch,
    portable_patch_parts,
)
from apm_cli.utils.content_hash import (
    _EXCLUDED_DIRS,
    _EXCLUDED_ROOT_FILES,
    compute_native_bundle_hash,
)
from apm_cli.utils.path_security import ensure_path_within

_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")


class PatchApplicationError(ValueError):
    """A retained patch could not safely produce a package image."""


class PatchPreimageMismatch(PatchApplicationError):
    """An exact hunk could not match verified upstream text."""


@dataclass(frozen=True)
class VerifiedPackageSource:
    """Identity and digests from the caller's upstream verification.

    For legacy locks, framed_content_hash must come from the same verified
    upstream snapshot. A legacy hash alone cannot prove file boundaries.
    """

    package: str
    upstream_ref: str
    content_hash: str
    framed: bool = True
    framed_content_hash: str | None = None
    carried_licenses: tuple[CarriedLicense, ...] = ()


@dataclass(frozen=True)
class PatchedSourceImage:
    """A complete image whose path is available only inside the context."""

    path: Path
    upstream: VerifiedPackageSource
    patch_hash: str
    image_hash: str
    skipped: bool = False


def _source_root(path: Path) -> Path:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
        raise PatchApplicationError("upstream source must be a real directory")
    return path.resolve(strict=True)


def _copy_regular_file(source: Path, target: Path, expected: os.stat_result) -> None:
    if not stat.S_ISREG(expected.st_mode) or expected.st_mode & 0o7000:
        raise PatchApplicationError(f"unsupported upstream file type or mode at {source.name!r}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(source, flags), "rb") as upstream:
        opened = os.fstat(upstream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(expected, opened):
            raise PatchApplicationError(f"upstream file changed while copying {source.name!r}")
        with target.open("xb") as image:
            shutil.copyfileobj(upstream, image)
    target.chmod(stat.S_IMODE(expected.st_mode))


def _copy_directory(source: Path, target: Path, *, root: bool = False) -> None:
    """Copy regular files and reject links, special files, and path aliases."""
    target.mkdir()
    names: set[str] = set()
    for entry in sorted(source.iterdir()):
        if entry.name in _EXCLUDED_DIRS or (root and entry.name in _EXCLUDED_ROOT_FILES):
            continue
        portable_patch_parts(entry.name)
        key = entry.name.casefold()
        if key in names:
            raise PatchApplicationError(
                f"case-insensitive upstream path collision at {entry.name!r}"
            )
        names.add(key)
        info = entry.lstat()
        if is_link_or_reparse(info):
            raise PatchApplicationError(f"upstream link or reparse point at {entry.name!r}")
        destination = target / entry.name
        if stat.S_ISDIR(info.st_mode):
            _copy_directory(entry, destination)
        else:
            _copy_regular_file(entry, destination, info)


def _verify_image(path: Path, source: VerifiedPackageSource) -> None:
    if not source.package or not source.upstream_ref or not _SHA256.fullmatch(source.content_hash):
        raise PatchApplicationError("verified upstream identity and content hash are required")
    framed_hash = source.content_hash if source.framed else source.framed_content_hash
    if not framed_hash or not _SHA256.fullmatch(framed_hash):
        raise PatchApplicationError("a verified framed upstream content hash is required")
    for carried in source.carried_licenses:
        portable_patch_parts(carried.path)
    if not verify_locked_package(path, framed_hash, source.carried_licenses, framed=True):
        raise PatchApplicationError("upstream source does not match its verified content hash")
    if not source.framed and not verify_locked_package(
        path, source.content_hash, source.carried_licenses, framed=False
    ):
        raise PatchApplicationError(
            "upstream source does not match its verified legacy content hash"
        )


def _check_text(data: bytes) -> None:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchApplicationError("patch target is not UTF-8 text") from exc
    if "\x00" in text:
        raise PatchApplicationError("patch target contains binary data")
    if any(is_generated_patch_line(line) for line in text.split("\n")):
        raise PatchApplicationError("patch target contains APM-generated output")


def _image_target(image: Path, path: str) -> Path:
    current = image
    for part in portable_patch_parts(path):
        candidate = current / part
        if current.is_dir():
            _check_path_alias(current, candidate)
        current = candidate
    return ensure_path_within(current, image)


def _check_path_alias(parent: Path, candidate: Path) -> None:
    names = {entry.name for entry in parent.iterdir()}
    if candidate.name in names:
        return
    if candidate.exists() or any(name.casefold() == candidate.name.casefold() for name in names):
        raise PatchApplicationError(f"case-insensitive path alias for {candidate.name!r}")


def _at_line_boundary(data: bytes, offset: int) -> bool:
    return offset == 0 or offset == len(data) or data[offset - 1] == 10


def _matches(data: bytes, fragment: bytes, offset: int) -> bool:
    return data.startswith(fragment, offset) and _at_line_boundary(data, offset + len(fragment))


def _offset_matches(
    data: bytes, fragment: bytes, start: int, end: int | None = None
) -> Iterator[int]:
    limit = len(data) if end is None else end
    offset = data.find(fragment, start, limit)
    while offset >= 0:
        if _at_line_boundary(data, offset) and _matches(data, fragment, offset):
            yield offset
        offset = data.find(fragment, offset + 1, limit)


def _locate_hunk(
    data: bytes, hunk: PatchHunk, starts: list[int], minimum: int, displacement: int
) -> int:
    if not hunk.before:
        if data or hunk.offset:
            raise PatchApplicationError("insertion without a preimage requires an empty source")
        return 0
    line = hunk.offset + displacement
    if 0 <= line < len(starts):
        position = starts[line]
        if position >= minimum:
            if _matches(data, hunk.before, position):
                return position
            if hunk.after and _matches(data, hunk.after, position):
                raise PatchApplicationError("hunk postimage is already present")
    positions = _offset_matches(data, hunk.before, minimum)
    position = next(positions, None)
    if position is None:
        if minimum and next(_offset_matches(data, hunk.before, 0), None) is not None:
            raise PatchApplicationError("hunk preimage overlaps an earlier hunk")
        if hunk.after and next(_offset_matches(data, hunk.after, 0), None) is not None:
            raise PatchApplicationError("hunk postimage is already present")
        raise PatchPreimageMismatch("hunk preimage does not match")
    if next(positions, None) is not None:
        raise PatchApplicationError("hunk preimage has ambiguous offsets")
    return position


def _reject_existing_insertion(data: bytes, hunk: PatchHunk, position: int) -> None:
    # Pure insertions can leave their old context intact. Refuse when the
    # complete postimage already covers that context at the chosen location.
    growth = len(hunk.after) - len(hunk.before)
    if growth <= 0:
        return
    for match in _offset_matches(
        data, hunk.after, max(0, position - growth), position + len(hunk.after)
    ):
        if match + len(hunk.after) >= position + len(hunk.before):
            raise PatchApplicationError("hunk postimage is already present")


def _apply_hunks(data: bytes, hunks: tuple[PatchHunk, ...]) -> bytes:
    starts = [0, *(match.end() for match in re.finditer(b"\n", data))]
    chunks: list[bytes] = []
    cursor = displacement = 0
    mismatch = None
    for hunk in hunks:
        try:
            position = _locate_hunk(data, hunk, starts, cursor, displacement)
        except PatchPreimageMismatch as exc:
            if mismatch is None:
                mismatch = exc
            continue
        _reject_existing_insertion(data, hunk, position)
        chunks.extend((data[cursor:position], hunk.after))
        cursor = position + len(hunk.before)
        if hunk.after and not hunk.after.endswith(b"\n") and cursor < len(data):
            raise PatchApplicationError("no-newline marker must end the resulting file")
        displacement = bisect_left(starts, position) - hunk.offset
    if mismatch is not None:
        raise mismatch
    chunks.append(data[cursor:])
    return b"".join(chunks)


def _apply_file(image: Path, edit: FilePatch) -> None:
    target = _image_target(image, edit.path)
    if edit.addition:
        if target.exists():
            raise PatchApplicationError("addition would overwrite an existing path")
        target.parent.mkdir(parents=True, exist_ok=True)
        result = _apply_hunks(b"", edit.hunks)
        _check_text(result)
        with target.open("xb") as stream:
            stream.write(result)
        return

    if not target.is_file():
        raise PatchApplicationError("source file is missing or is not a regular file")
    data = target.read_bytes()
    _check_text(data)
    result = _apply_hunks(data, edit.hunks)
    _check_text(result)
    target.write_bytes(result)


def _apply_all(
    image: Path,
    edits: tuple[FilePatch, ...],
    source: VerifiedPackageSource,
    package_file: str | None,
) -> None:
    carried = {path.casefold() for path in carried_license_paths(source.carried_licenses)}
    mismatch = None
    for edit in edits:
        try:
            if package_file is not None and (edit.path != package_file or edit.addition):
                raise PatchApplicationError("patch target is outside the selected package file")
            if edit.path.casefold() in carried:
                raise PatchApplicationError("patch cannot modify a carried licence copy")
            _apply_file(image, edit)
        except PatchPreimageMismatch as exc:
            if mismatch is None:
                mismatch = PatchPreimageMismatch(f"{edit.path!r}: {exc}")
        except (OSError, ValueError) as exc:
            raise PatchApplicationError(f"{edit.path!r}: {exc}") from exc

    if mismatch is not None:
        raise mismatch


@contextmanager
def patched_source_image(
    upstream: Path,
    evidence: VerifiedPackageSource,
    patch: bytes,
    *,
    repository_prefix: str = "",
    package_file: str | None = None,
    allow_unused: bool = False,
) -> Iterator[PatchedSourceImage]:
    """Yield a verified, fully patched image and remove it when the caller exits.

    The caller owns trust in the upstream evidence, consent, and deployment.
    repository_prefix maps repository paths onto a materialized subtree.
    package_file restricts a single-file package to its materialized filename.
    """
    try:
        source = _source_root(upstream)
        scratch_parent = _scratch_parent(source)
    except (OSError, ValueError) as exc:
        raise PatchApplicationError(
            f"Cannot apply retained patch for {evidence.package!r}: {exc}"
        ) from exc
    with TemporaryDirectory(prefix="apm-patched-source-", dir=scratch_parent) as scratch:
        image = Path(scratch) / "source"
        try:
            edits = parse_patch(patch, repository_prefix=repository_prefix)
            _copy_directory(source, image, root=True)
            _verify_image(image, evidence)
            skipped = False
            try:
                _apply_all(image, edits, evidence, package_file)
            except PatchPreimageMismatch:
                # Every hunk and file has been checked before an ordinary
                # mismatch can permit discarding the entire scratch image.
                if not allow_unused:
                    raise
                # Integrators can derive deployment names from the source basename.
                fallback = Path(scratch) / "fallback"
                fallback.mkdir()
                image = fallback / image.name
                _copy_directory(source, image, root=True)
                _verify_image(image, evidence)
                skipped = True
            result = PatchedSourceImage(
                image,
                evidence,
                f"sha256:{hashlib.sha256(patch).hexdigest()}",
                compute_native_bundle_hash(image),
                skipped,
            )
        except PatchPreimageMismatch as exc:
            raise PatchPreimageMismatch(
                f"Cannot apply retained patch for {evidence.package!r}: {exc}"
            ) from exc
        except (OSError, ValueError, RecursionError) as exc:
            raise PatchApplicationError(
                f"Cannot apply retained patch for {evidence.package!r}: {exc}"
            ) from exc
        yield result


def _scratch_parent(upstream: Path) -> Path:
    scratch = Path(gettempdir()).resolve(strict=True)
    if scratch.is_relative_to(upstream):
        raise PatchApplicationError("patch scratch directory must be outside the upstream source")
    return scratch
