"""The team's harnesses: apm.yml ``targets:`` edited by ``apm targets add/remove`` (#5955).

apm.yml ``targets:`` is the team set: every developer's install deploys it and
the lockfile records it. These bodies edit it comment-preserving and atomic;
a singular ``target:`` is folded into the list on the first edit. An edit that
would leave the list empty is refused: ``targets: []`` is not yet a valid team
set (the OpenAPM spec requires a non-empty list; #6609 amends it).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from apm_cli.core.scope import manifest_file
from apm_cli.core.target_catalog import canonical_target_token
from apm_cli.models.manifest_targets import ManifestTargetDeclaration


class LastTeamTargetError(ValueError):
    """Removing *names* would leave apm.yml ``targets:`` empty."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(", ".join(names))
        self.names = names


def _declared(declaration: ManifestTargetDeclaration) -> list[str]:
    """The team set apm.yml declares, read and validated by the declaration owner."""
    if declaration.legacy_all:
        raise ValueError(
            "apm.yml declares the legacy 'all' target; list the team's harnesses "
            "in targets: instead"
        )
    return [*declaration.canonical, *declaration.vendor_targets]


def _validated(names: Iterable[str]) -> list[str]:
    """*names* validated as a manifest ``targets:`` list (enabled experimental included)."""
    tokens = [str(name).strip().lower() for name in names if str(name).strip()]
    return _declared(ManifestTargetDeclaration.from_mapping({"targets": tokens}))


def _edit_in_place(declared: list, targets: list[str]) -> None:
    """Drop and append single items so every kept item keeps its style and comments."""
    for index in reversed(range(len(declared))):
        if canonical_target_token(str(declared[index]).strip().lower()) not in targets:
            del declared[index]
    kept = {canonical_target_token(str(item).strip().lower()) for item in declared}
    declared.extend(name for name in targets if name not in kept)


def _write(
    project_root: Path, update, before_write: Callable[[], object] | None = None
) -> tuple[list[str], list[str]]:
    """Apply *update* to the declared list; return ``(team set, names left unchanged)``.

    *before_write* runs once the edit is known to be valid and before apm.yml is
    replaced: apm.yml is always the last write (#6608 FSN2O)."""
    from apm_cli.models.manifest_io import load_manifest_roundtrip
    from apm_cli.utils.yaml_io import write_yaml_text_atomic, yaml_roundtrip_for

    path = manifest_file(project_root)
    data = load_manifest_roundtrip(path)
    if data is None:
        raise FileNotFoundError(f"{path} not found")
    declaration = ManifestTargetDeclaration.from_mapping(data, path)
    current = list(dict.fromkeys(_declared(declaration)))
    targets, unchanged = update(current)
    if not targets:
        raise LastTeamTargetError(current)
    if before_write is not None:
        before_write()
    if targets != current or declaration.spelling != "targets":
        data.pop("target", None)  # architecture-authority-exempt: team-set-writer
        declared = data.get("targets")  # architecture-authority-exempt: team-set-writer
        if isinstance(declared, list):
            _edit_in_place(declared, targets)
        else:
            data["targets"] = targets  # architecture-authority-exempt: team-set-writer
        # Keep the file's own line endings: a CRLF apm.yml stays CRLF (#6608 C2).
        newline = "\r\n" if b"\r\n" in path.read_bytes() else "\n"
        write_yaml_text_atomic(path, yaml_roundtrip_for(path, data), newline=newline)
    return targets, unchanged


def add_team_target(project_root: Path, names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Add *names* to apm.yml ``targets:``; return the team set and names already in it."""
    added = list(dict.fromkeys(_validated(names)))

    def update(current: list[str]) -> tuple[list[str], list[str]]:
        return [*current, *(n for n in added if n not in current)], [
            n for n in added if n in current
        ]

    from apm_cli.install.harness_overlay import promote_personal
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    def promote() -> None:  # R6: a promoted harness leaves the overlay
        try:
            promote_personal(project_root, added, stash=True)
        except OverlayStateUnreadable as error:  # an unreadable record keeps its bytes
            name_unreadable(error)

    with _restored_on_failure(project_root):
        return _write(project_root, update, promote)


@contextmanager
def _restored_on_failure(project_root: Path) -> Iterator[None]:
    """This checkout's personal state (the .git/apm overlay file, info/exclude) restored
    byte-for-byte when a promotion or the apm.yml edit fails, so neither half lands
    alone (#6608 FSN2O). A linked file is never written through; it was refused."""
    import os

    from apm_cli.install.overlay_state import exclude_target, state_path

    located = exclude_target(project_root)
    files = [p for p in (state_path(project_root), located and located[0]) if p]
    before = {p: p.read_bytes() if p.is_file() else None for p in files if not p.is_symlink()}
    try:
        yield
    except BaseException:
        for path, data in before.items():
            if data is None:
                path.unlink(missing_ok=True)
                continue
            scratch = path.with_name(f".{path.name}.restore")
            scratch.write_bytes(data)
            os.replace(scratch, path)
        raise


def remove_team_target(project_root: Path, names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Remove *names* from apm.yml ``targets:``; return the team set and names not in it."""
    removed = _validated(names)

    def update(current: list[str]) -> tuple[list[str], list[str]]:
        return [n for n in current if n not in removed], [n for n in removed if n not in current]

    return _write(project_root, update)
