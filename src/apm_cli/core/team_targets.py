"""The team's harnesses: apm.yml ``targets:`` edited by ``apm targets add/remove`` (#5955).

apm.yml ``targets:`` is the team set: every developer's install deploys it and
the lockfile records it. These bodies edit it comment-preserving and atomic;
a singular ``target:`` is folded into the list on the first edit. Removing the
last team harness writes ``targets: []``: the team commits no harness files
(OpenAPM req-mf-030). ``LastTeamTargetError`` refuses only an edit of a manifest
that declares no team set at all.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from apm_cli.core.scope import manifest_file
from apm_cli.core.target_catalog import canonical_target_token
from apm_cli.models.manifest_targets import ManifestTargetDeclaration, rewrite_target_names


class LastTeamTargetError(ValueError):
    """*names* are not a declared team set: apm.yml declares no ``targets:`` to remove from."""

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


def requested_team_targets(names: Iterable[str]) -> list[str]:
    """*names* as canonical harness names, each once, in the order first given."""
    return list(dict.fromkeys(_validated(names)))


def _edit_in_place(data: Any, targets: list[str]) -> None:
    """Drop and append single items so every kept item keeps its style and comments;
    a dropped item's comment moves, never goes (S1: a user's apm.yml text survives)."""
    from apm_cli.utils.yaml_io import drop_sequence_items

    def token(item: Any) -> str:
        return canonical_target_token(str(item).strip().lower())

    declared = data["targets"]  # architecture-authority-exempt: team-set-writer
    kept = {token(item) for item in declared if token(item) in targets}
    added = [name for name in targets if name not in kept]
    drop_sequence_items(data, "targets", lambda item: token(item) in targets, added)


def _declares_no_team(declaration: ManifestTargetDeclaration) -> bool:
    """No team set declared: no target key, or a legacy key whose value is null
    (``target: null`` or a bare ``target:``), which autodetects like no key at all."""
    if declaration.spelling is None:
        return True
    return dict(declaration.fields).get(declaration.spelling) is None


class TeamSetChangedError(OSError):
    """apm.yml changed while the command ran and the save touched ``targets:`` (or no
    longer parses): the team-set edit is not applied over it, and nothing commits."""


class _Rendered:
    """One team-set edit rendered from one read of apm.yml."""

    def __init__(self, path: Path, read: bytes | None, update, *, sealed: bool = True) -> None:
        from apm_cli.models.manifest_io import check_manifest_text
        from apm_cli.utils.yaml_io import load_yaml_roundtrip_str, sealed_bytes

        # The stage parses the bytes a failed command restores (a sealed manifest is
        # parsed from its verified bytes, as manifest_io.read_manifest_text does); the
        # publish re-read parses the user's save it just saw (sealed=False).
        source = (sealed_bytes(path) if sealed else None) or read
        data = (
            load_yaml_roundtrip_str(check_manifest_text(path, source.decode("utf-8")))
            if source is not None
            else None
        )
        if data is None:
            raise FileNotFoundError(f"{path} not found")
        declaration = ManifestTargetDeclaration.from_mapping(data, path)
        self.read = read
        self.undeclared = _declares_no_team(declaration)
        self.current = list(dict.fromkeys(_declared(declaration)))
        self.spelling = declaration.spelling
        self.targets, self.unchanged = update(self.current)
        if not self.targets and _declares_no_team(declaration):
            raise LastTeamTargetError(self.current)
        self.text: str | None = None
        # Keep the file's own line endings: a CRLF apm.yml stays CRLF (#6608 C2).
        self.newline = "\r\n" if b"\r\n" in (read or b"") else "\n"
        if self.targets != self.current or self.spelling != "targets":
            self.text = _render(path, data, self.targets)


def _render(path: Path, data: Any, targets: list[str]) -> str:
    from apm_cli.utils.yaml_io import yaml_roundtrip_for

    data.pop("target", None)  # architecture-authority-exempt: team-set-writer
    declared = data.get("targets")  # architecture-authority-exempt: team-set-writer
    if isinstance(declared, list):
        _edit_in_place(data, targets)
    else:
        data["targets"] = targets  # architecture-authority-exempt: team-set-writer
    return yaml_roundtrip_for(path, data)


class TeamSetPublish:
    """The staged team-set write of apm.yml; calling it publishes through
    :func:`publish_team_set`. ``kept_save`` is True once it kept a user's save."""

    def __init__(self, path: Path, staged: _Rendered, update) -> None:
        self.path, self.staged, self.update = path, staged, update
        self.kept_save = False

    def __call__(self) -> None:
        publish_team_set(self)


def publish_team_set(publish: TeamSetPublish) -> None:
    """The one team-set write of apm.yml, whenever it publishes (G8 C, #6966).

    One re-read: unchanged bytes publish as staged. A save made since that leaves
    ``targets:`` as staged gets the same edit applied on top of it, so the save is
    kept. A save that changed ``targets:``, or bytes that no longer parse, raise
    :class:`TeamSetChangedError` and apm.yml is left as the user saved it.
    """
    from apm_cli.utils.yaml_io import write_yaml_text_atomic

    path, staged = publish.path, publish.staged
    now = path.read_bytes() if path.is_file() else None
    rendered = staged
    if now != staged.read:
        try:
            rendered = _Rendered(path, now, publish.update, sealed=False)
        except Exception as exc:
            raise TeamSetChangedError(f"{path.name} changed while this command ran") from exc
        if (rendered.current, rendered.spelling) != (staged.current, staged.spelling):
            raise TeamSetChangedError(f"{path.name} targets: changed while this command ran")
        publish.kept_save = True
    if rendered.text is not None:
        write_yaml_text_atomic(path, rendered.text, newline=rendered.newline)
        _remember_write(path, rendered.read)


def _stage(project_root: Path, update) -> tuple[list[str], list[str], TeamSetPublish | None]:
    """Apply *update* to the declared list in memory; return ``(team set, names left
    unchanged, publish)``. *publish* writes apm.yml (``None`` when it would not change)."""
    path = manifest_file(project_root)
    read = path.read_bytes() if path.is_file() else None
    staged = _Rendered(path, read, update)
    if staged.text is None:
        return staged.targets, staged.unchanged, None
    return staged.targets, staged.unchanged, TeamSetPublish(path, staged, update)


def _write(
    project_root: Path, update, before_write: Callable[[bool], object] | None = None
) -> tuple[list[str], list[str]]:
    """Apply *update* to the declared list; return ``(team set, names left unchanged)``.

    *before_write* runs once the edit is known to be valid and before apm.yml is
    replaced: apm.yml is always the last write (#6608 FSN2O). It is told whether
    this write declares the team set for the first time."""
    targets, unchanged, publish = _stage(project_root, update)
    if before_write is not None:
        before_write(publish is not None and publish.staged.undeclared)
    if publish is not None:
        publish()
    return targets, unchanged


# apm.yml as this process last wrote it: its bytes and write token (manifest_journal's
# _write_token shape), so a restore never puts the old file over a save made since,
# and the bytes it read, so a restore keeps a save made before that read (S1).
_WROTE: dict[str, tuple[bytes, tuple[int, ...], bytes | None]] = {}


def _write_token(status) -> tuple[int, ...]:
    return (status.st_dev, status.st_ino, status.st_mtime_ns, status.st_ctime_ns, status.st_size)


def _remember_write(path: Path, read: bytes | None) -> None:
    _WROTE[os.path.abspath(path)] = (path.read_bytes(), _write_token(os.lstat(path)), read)


def inferred_team_left_out(project_root: Path, named: Iterable[str]) -> list[str]:
    """The inferred team harnesses a first ``targets:`` of *named* leaves out (#7080).

    Install infers the team from git while apm.yml declares none; once the list is
    written, a left-out harness is no longer targeted. Empty outside git, or when
    the team's inputs cannot be read: no team is inferred then.

    Only known harnesses are returned. The inferred team keeps any lock target
    string, but install deploys to a name only through its KNOWN_TARGETS profile
    (integration/targets.py active_targets), so any other string is no target
    before or after this add, and is never printed into a command.
    """
    from apm_cli.core.team_inference import infer_team_set
    from apm_cli.core.team_inputs import TeamInputsUnknown, gather_team_inputs
    from apm_cli.integration.targets import KNOWN_TARGETS

    try:
        inferred = infer_team_set(*gather_team_inputs(project_root))
    except TeamInputsUnknown:
        return []
    if inferred is None:
        return []
    return sorted(name for name in inferred.team - set(named) if name in KNOWN_TARGETS)


def add_team_target(
    project_root: Path,
    names: Iterable[str],
    *,
    left_out: Callable[[list[str]], object] | None = None,
) -> tuple[list[str], list[str]]:
    """Add *names* to apm.yml ``targets:``; return the team set and names already in it.

    When the write declares the team for the first time, *left_out* is called with
    the inferred team harnesses it leaves out, before apm.yml is written.
    """
    added = list(dict.fromkeys(_validated(names)))

    def update(current: list[str]) -> tuple[list[str], list[str]]:
        return [*current, *(n for n in added if n not in current)], [
            n for n in added if n in current
        ]

    from apm_cli.install.harness_overlay import promote_personal, retire_promoted_instructions
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, name_unreadable

    def before_write(first_declaration: bool) -> None:
        if first_declaration and left_out is not None:
            dropped = inferred_team_left_out(project_root, added)
            if dropped:
                left_out(dropped)
        promote()

    def promote() -> None:  # R6: a promoted harness leaves the overlay
        try:
            promote_personal(project_root, added, stash=True, instructions=False)
        except OverlayStateUnreadable as error:  # an unreadable record keeps its bytes
            name_unreadable(error)

    from apm_cli.install.overlay_state import personal_state_restored

    with personal_state_restored(project_root):  # neither half lands alone (FSN2O)
        result = _write(project_root, update, before_write)
    # Only once apm.yml names the harness does its personal section go (#6761 review);
    # if this fails, the next install's promotion retires it.
    try:
        retire_promoted_instructions(project_root, added)
    except OverlayStateUnreadable as error:
        name_unreadable(error)
    return result


def remove_team_target(project_root: Path, names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Remove *names* from apm.yml ``targets:``; return the team set and names not in it."""
    targets, unchanged, publish = stage_team_target_removal(project_root, names)
    if publish is not None:
        publish()
    return targets, unchanged


def stage_team_target_removal(
    project_root: Path, names: Iterable[str]
) -> tuple[list[str], list[str], TeamSetPublish | None]:
    """:func:`remove_team_target` with apm.yml not yet written: return the team set, the
    names not in it and the write (``None`` when apm.yml would not change).

    A removal that migrates the lockfile publishes apm.yml with the lockfile commit
    (G8 C, #6966), so a command killed before that commit leaves apm.yml as it was.
    """
    removed = _validated(names)

    def update(current: list[str]) -> tuple[list[str], list[str]]:
        return [n for n in current if n not in removed], [n for n in removed if n not in current]

    return _stage(project_root, update)


def team_manifest_bytes(project_root: Path) -> bytes | None:
    """apm.yml's bytes before a team-set edit, so a refused migration can put them back."""
    path = manifest_file(project_root)
    return path.read_bytes() if path.is_file() else None


def restore_team_manifest(project_root: Path, original: bytes) -> bool:
    """Put apm.yml back byte for byte after a removal whose migration was refused.

    A failed command keeps the project as it was (req-mf-030 (d)): the team set
    stays declared, so rerunning the same removal migrates it. Only the file this
    process wrote is replaced: a regular file (never a link) whose write token and
    bytes are still the ones it left. A save made since is kept, never overwritten;
    returns False then, so the caller names it. The file goes back to the bytes the
    write READ, so a save made after *original* was taken but before that read is
    kept too (S1); *original* serves only when nothing was written.
    """
    from apm_cli.utils.atomic_io import atomic_write_text

    path = manifest_file(project_root)
    wrote = _WROTE.pop(os.path.abspath(path), None)
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        status = None
    if wrote is None:  # nothing written: apm.yml is as before unless someone saved it
        return status is not None and path.read_bytes() == original
    if (
        status is None
        or not stat.S_ISREG(status.st_mode)
        or _write_token(status) != wrote[1]
        or path.read_bytes() != wrote[0]
    ):
        return False
    restored = wrote[2] if wrote[2] is not None else original
    atomic_write_text(path, restored.decode("utf-8"), normalize_line_endings=False)
    return True
