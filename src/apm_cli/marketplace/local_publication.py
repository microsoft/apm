"""Native plugin files an explicit ``apm pack --marketplace`` writes into local entry folders (#2432).

The one owner of which local marketplace entry folders pack publishes into and of
how each destination compares with the bytes the plugin exporter generated for
it. Nothing is stored between runs: the files are regenerated and compared. The
only write is the exclusive creation of a missing file; an existing file is never
replaced and nothing is ever deleted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.scope import manifest_file
from ..utils.atomic_io import atomic_write_text, umask_file_mode
from ..utils.normalization import _normalize_line_endings
from ..utils.path_security import NotRegularFileError, has_symlink_component, read_regular_or_none
from ..utils.paths import relative_posix
from ..utils.realpath_win import release_held
from .errors import MarketplaceError

if TYPE_CHECKING:
    from .yml_schema import PackageEntry

# The three files the approved scope names (#2432), each published only when the exporter
# generates it. The exporter's ``.lsp.json`` is not published.
NATIVE_FILES = ("plugin.json", ".mcp.json", "hooks.json")

# How a run treats its plan: write the missing files, preview them, or only compare.
PUBLISH = "publish"
DRY_RUN = "dry_run"
CHECK = "check"

CREATE = "create"
UNCHANGED = "unchanged"
DIFFERS = "differs"

DRIFT_CODE = "local_plugin_drift"
DIFFERS_MESSAGE = "differs from what pack would generate"

_LINK_APPEARED = "a link or junction appeared on its path since the plan was made"

# What each file reads as in a run's report; ``unchanged`` reads as itself.
_ROW_STATUS = {
    (PUBLISH, CREATE): "created",
    (DRY_RUN, CREATE): "would_create",
    (CHECK, CREATE): "missing",
    (CHECK, DIFFERS): "drift",
}


class LocalPublicationError(MarketplaceError):
    """A local publication that must not proceed; every refused path is named."""


@dataclass(frozen=True)
class StagedEntry:
    """What the plugin exporter produced for one entry folder: its native files and warnings."""

    files: dict[str, bytes]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlannedFile:
    """One destination of a run: a project-relative POSIX path, how it compares, its bytes."""

    path: str
    status: str
    content: bytes


@dataclass(frozen=True)
class LocalPublicationPlan:
    """Every destination of a run, compared before anything is written.

    *warnings* are the exporter's own, one entry at a time and named by its folder:
    the bundle producer packs the project root, so it cannot report them.
    """

    mode: str
    files: tuple[PlannedFile, ...] = ()
    warnings: tuple[str, ...] = ()

    def rows(self) -> list[dict[str, str]]:
        return [
            {"path": file.path, "status": _ROW_STATUS.get((self.mode, file.status), file.status)}
            for file in self.files
        ]

    def drifted(self) -> list[str]:
        """The existing files a ``--check-clean`` run found different from what pack generates."""
        return [file.path for file in self.files if file.status == DIFFERS]


def _shown(root: Path, path: Path) -> str:
    """*path* relative to *root* as written, links unresolved: the name a refusal gives."""
    return relative_posix(path, root) or "."


def _entry_folders(root: Path, packages: Iterable[PackageEntry]) -> list[Path]:
    """The folder of each local entry, once; a ``./`` source is local, a remote ``subdir`` never."""
    return list(
        dict.fromkeys(root / str(package.source) for package in packages if package.is_local)
    )


def _compare(destination: Path, expected: bytes) -> tuple[str, str | None]:
    """How *destination* compares with *expected* (CRLF read as LF), and why it is unsafe, if so."""
    try:
        current = read_regular_or_none(destination)
    except NotRegularFileError:
        return DIFFERS, "not a regular file"
    except OSError as exc:
        return DIFFERS, f"cannot be read: {exc.strerror or exc}"
    if current is None:
        return CREATE, None
    return (UNCHANGED if _normalize_line_endings(current) == expected else DIFFERS), None


def plan_local_publication(
    root: Path,
    packages: Iterable[PackageEntry],
    mode: str,
    *,
    stage: Callable[[Path], StagedEntry],
) -> LocalPublicationPlan:
    """Compare the generated native files of every local entry with what is on disk.

    *stage* returns the files (name to bytes, limited to :data:`NATIVE_FILES`) the
    exporter generates for an entry folder, with the warnings it raised; the plan
    keeps each warning under its entry folder. An entry folder without an ``apm.yml``
    has nothing to generate and is skipped. Outside a ``--check-clean`` run an
    existing file that differs from what pack generates is refused, because
    nothing records whether pack or a person wrote it; so is a link, a junction or
    a file that is not a regular one. Every refused path is named and nothing is
    written.
    """
    files: list[PlannedFile] = []
    refused: list[str] = []
    warnings: list[str] = []
    differing = False
    for folder in _entry_folders(root, packages):
        shown = _shown(root, folder)
        if has_symlink_component(root, folder):
            refused.append(f"{shown} [path is a link or junction]")
            continue
        if not manifest_file(folder).is_file():
            continue
        try:
            staged = stage(folder)
        except (ValueError, OSError, TypeError) as exc:
            # TypeError: an authored plugin.json that is not an object fails the exporter's copy
            refused.append(f"{shown} [{(str(exc).splitlines() or [type(exc).__name__])[0]}]")
            continue
        warnings.extend(f"{shown}: {warning}" for warning in staged.warnings)
        for name, content in staged.files.items():
            destination = folder / name
            path = _shown(root, destination)
            if has_symlink_component(root, destination):
                refused.append(f"{path} [path is a link or junction]")
                continue
            status, unsafe = _compare(destination, content)
            if unsafe is not None:
                refused.append(f"{path} [{unsafe}]")
            elif status == DIFFERS and mode != CHECK:
                differing = True
                refused.append(f"{path} [{DIFFERS_MESSAGE}]")
            else:
                files.append(PlannedFile(path, status, content))
    if refused:
        verb = "check" if mode == CHECK else "publish"
        hint = (
            " Pack cannot tell whether a differing file is hand-written or out of date: "
            "move it aside or delete it, then run pack again."
            if differing
            else ""
        )
        raise LocalPublicationError(
            f"Refusing to {verb} local plugin files; nothing was written: "
            + "; ".join(refused)
            + "."
            + hint
        )
    return LocalPublicationPlan(mode, tuple(files), tuple(warnings))


def _create(root: Path, file: PlannedFile) -> None:
    """Create *file* exclusively, refusing when a link has appeared on its route since the plan.

    The route is checked before anything is staged and again right before the staged
    file is published.
    """
    destination = root.joinpath(*file.path.split("/"))

    def unlinked() -> bool:
        # Where no kernel resolve form applies, a remembered link-free proof would hide a swap.
        release_held(destination.parent)
        return not has_symlink_component(root, destination)

    if not unlinked():
        raise OSError(_LINK_APPEARED)
    published = atomic_write_text(
        destination,
        file.content.decode("utf-8"),
        create_only=True,
        new_file_mode=umask_file_mode(destination),
        normalize_line_endings=False,
        before_publish=unlinked,
    )
    if not published:
        raise OSError(_LINK_APPEARED)


def publish(root: Path, plan: LocalPublicationPlan) -> list[str]:
    """Create every missing file of a publish plan and return the paths created.

    Each file is created exclusively, so one that appeared since the plan was made
    stops the run instead of being replaced; so does a link or junction that
    appeared on its route.
    """
    created: list[str] = []
    if plan.mode != PUBLISH:
        return created
    for file in plan.files:
        if file.status != CREATE:
            continue
        try:
            _create(root, file)
        except OSError as exc:
            written = f" Already written: {', '.join(created)}." if created else ""
            raise LocalPublicationError(
                f"{file.path} [cannot be created: {exc.strerror or exc}]; nothing was replaced.{written}"
            ) from exc
        created.append(file.path)
    return created
