"""The team's harnesses: apm.yml ``targets:`` edited by ``apm targets add/remove`` (#5955).

apm.yml ``targets:`` is the team set: every developer's install deploys it and
the lockfile records it. These bodies edit it comment-preserving and atomic;
a singular ``target:`` is folded into the list on the first edit. Removing the
last team harness writes ``targets: []``: the team commits no harness files
(OpenAPM req-mf-030). ``LastTeamTargetError`` refuses only an edit of a manifest
that declares no team set at all.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.core.scope import manifest_file
from apm_cli.core.target_catalog import canonical_target_token
from apm_cli.models.manifest_targets import ManifestTargetDeclaration


class LastTeamTargetError(ValueError):
    """*names* are not a declared team set: apm.yml declares no ``targets:`` to remove from."""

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


def _write(project_root: Path, update) -> tuple[list[str], list[str]]:
    """Apply *update* to the declared list; return ``(team set, names left unchanged)``."""
    from apm_cli.models.manifest_io import load_manifest_roundtrip
    from apm_cli.utils.yaml_io import write_yaml_text_atomic, yaml_roundtrip_for

    path = manifest_file(project_root)
    data = load_manifest_roundtrip(path)
    if data is None:
        raise FileNotFoundError(f"{path} not found")
    declaration = ManifestTargetDeclaration.from_mapping(data, path)
    current = list(dict.fromkeys(_declared(declaration)))
    targets, unchanged = update(current)
    if not targets and declaration.spelling is None:
        raise LastTeamTargetError(current)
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

    result = _write(project_root, update)
    from apm_cli.install.harness_overlay import promote_personal

    promote_personal(project_root, added, stash=True)  # R6: a promoted harness leaves the overlay
    return result


def remove_team_target(project_root: Path, names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Remove *names* from apm.yml ``targets:``; return the team set and names not in it."""
    removed = _validated(names)

    def update(current: list[str]) -> tuple[list[str], list[str]]:
        return [n for n in current if n not in removed], [n for n in removed if n not in current]

    return _write(project_root, update)


def team_manifest_bytes(project_root: Path) -> bytes | None:
    """apm.yml's bytes before a team-set edit, so a refused migration can put them back."""
    path = manifest_file(project_root)
    return path.read_bytes() if path.is_file() else None


def restore_team_manifest(project_root: Path, original: bytes) -> None:
    """Put apm.yml back byte for byte after a removal whose migration was refused.

    A failed command keeps the project as it was (req-mf-030 (d)): the team set
    stays declared, so rerunning the same removal migrates it.
    """
    from apm_cli.utils.atomic_io import atomic_write_text

    atomic_write_text(
        manifest_file(project_root), original.decode("utf-8"), normalize_line_endings=False
    )
