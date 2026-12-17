"""The team's harnesses: apm.yml ``targets:`` edited by ``apm targets add/remove`` (#5955).

apm.yml ``targets:`` is the team set: every developer's install deploys it and
the lockfile records it. These bodies edit it comment-preserving and atomic;
a singular ``target:`` is folded into the list on the first edit. An edit that
would leave the list empty is refused: ``targets: []`` is not yet a valid team
set (the OpenAPM spec requires a non-empty list; #6609 amends it).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from apm_cli.core.scope import manifest_file
from apm_cli.core.target_catalog import canonical_target_token
from apm_cli.models.manifest_targets import ManifestTargetDeclaration, rewrite_target_names


class LastTeamTargetError(ValueError):
    """Removing *names* would leave apm.yml ``targets:`` empty."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(", ".join(names))
        self.names = names


def _declared(declaration: ManifestTargetDeclaration) -> list[str]:
    """The team set apm.yml declares, read and validated by the declaration owner.

    A singular ``target:`` is spelled by the one rewrite owner, so a token with no
    ``targets:`` equivalent (``intellij``) refuses before anything is written.
    """
    if declaration.legacy_all:
        raise ValueError(
            "apm.yml declares the legacy 'all' target; list the team's harnesses "
            "in targets: instead"
        )
    if declaration.spelling == "target":
        return list(rewrite_target_names(declaration) or ())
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

    from apm_cli.install.harness_overlay import promote_personal, retire_promoted_instructions
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    def promote() -> None:  # R6: a promoted harness leaves the overlay
        try:
            promote_personal(project_root, added, stash=True, instructions=False)
        except OverlayStateUnreadable as error:  # an unreadable record keeps its bytes
            name_unreadable(error)

    from apm_cli.install.overlay_state import personal_state_restored

    with personal_state_restored(project_root):  # neither half lands alone (FSN2O)
        result = _write(project_root, update, promote)
    # Only once apm.yml names the harness does its personal section go (#6761 review);
    # if this fails, the next install's promotion retires it.
    try:
        retire_promoted_instructions(project_root, added)
    except OverlayStateUnreadable as error:
        name_unreadable(error)
    return result


def remove_team_target(project_root: Path, names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Remove *names* from apm.yml ``targets:``; return the team set and names not in it."""
    removed = _validated(names)

    def update(current: list[str]) -> tuple[list[str], list[str]]:
        return [n for n in current if n not in removed], [n for n in removed if n not in current]

    return _write(project_root, update)
