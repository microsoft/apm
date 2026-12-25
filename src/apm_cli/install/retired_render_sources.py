"""Source lookup for the retired-render proof (#7707).

Split out of :mod:`apm_cli.install.retired_renders` so that module stays
under the install package's 1000-line budget. These helpers find the
actual source file a deployed file came from -- in the live tree, or in
the audit replay's pinned copy when there is one -- and return the link
targets that file wrote, verbatim. The proof in ``retired_renders``
claims nothing when the lookup is ambiguous.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from apm_cli.core.invocation_memo import memoized_per_invocation

# The ``.apm`` source folder each file primitive is read from; a command
# is authored as a prompt.
_SOURCE_FOLDER = {
    "agents": "agents",
    "commands": "prompts",
    "prompts": "prompts",
    "instructions": "instructions",
}


@lru_cache(maxsize=1)
def _deployed_primitives() -> dict[str, str]:
    """``{deployed subdir: source folder}``, from the targets' own mappings.

    Every target's primitive mapping names the directory it deploys into
    (``.claude/commands``, ``.cursor/rules``, ``.kiro/steering``, ...), so
    the lookup follows the integrators instead of a second table (#7858).
    A subdir two source folders deploy into (``workflows``) proves nothing.
    """
    from apm_cli.integration.targets import KNOWN_TARGETS

    folders: dict[str, set[str]] = {}
    for target in KNOWN_TARGETS.values():
        for primitive, mapping in target.primitives.items():
            folders.setdefault(mapping.subdir, set()).add(_SOURCE_FOLDER.get(primitive, ""))
    return {
        subdir: next(iter(found))
        for subdir, found in folders.items()
        if subdir and len(found) == 1 and "" not in found
    }


def _referenced_file_exists(named: str, pinned_modules: Path | None) -> bool:
    """The file *named* (live coordinates) exists where the proof may look.

    With a pinned replay copy, a package file is checked there, not in the
    live tree: on a cold CI checkout there is no live ``apm_modules`` at
    all, and an unverified live cache must not prove the claim either
    (#7707 review). A file outside ``apm_modules`` has no pinned copy and
    is checked live, as before.
    """
    if pinned_modules is not None:
        parts = Path(named).parts
        if "apm_modules" in parts:
            index = parts.index("apm_modules")
            return pinned_modules.joinpath(*parts[index + 1 :]).is_file()
    return os.path.isfile(named)


def _layout_index(parts: tuple[str, ...]) -> int | None:
    """The index of the primitive directory in *parts*, or ``None``.

    The layout comes from the path below the deployment root: the
    primitive directory sits directly under the harness folder
    (.claude/commands, .agents/skills, ...), so an ancestor folder that
    happens to be named agents/commands/... above the root is not the
    layout (#7707 review). Without a harness folder, the last primitive
    segment is the closest one to the file.
    """
    primitives = _deployed_primitives()
    anchored = [
        index
        for index in range(1, len(parts) - 1)
        if parts[index] in primitives or parts[index] == "skills"
    ]
    return next(
        (i for i in reversed(anchored) if parts[i - 1].startswith(".")),
        anchored[-1] if anchored else None,
    )


def _layout_primitive(live: Path) -> str | None:
    """The source folder *live*'s layout deploys from (``skills`` for a skill)."""
    index = _layout_index(live.parts)
    if index is None:
        return None
    return _deployed_primitives().get(live.parts[index], live.parts[index])


def _source_folders(root: Path, live: Path) -> list[tuple[Path, bool]]:
    """``(folder, root_skill)`` source folders *live* could deploy from, under *root*.

    Install rewrites links with the same pattern for every primitive, so the
    folder is rebuilt from *live*'s own layout, preserving its primitive
    directory and member subdirectory: a skill member from
    ``.apm/skills/<name>`` (or a root ``skills/`` bundle, or the package root
    itself for a root ``SKILL.md``), an agent from ``.apm/agents``, a command
    from ``.apm/prompts``, an instruction from ``.apm/instructions``.
    """
    parts = live.parts
    primitives = _deployed_primitives()
    index = _layout_index(parts)
    if index is not None and parts[index] == "skills" and index + 2 < len(parts):
        name, member = parts[index + 1], parts[index + 2 : -1]
        return [
            (root.joinpath(".apm", "skills", name, *member), False),
            (root.joinpath("skills", name, *member), False),
            (root.joinpath(*member), True),
        ]
    if index is not None and parts[index] in primitives:
        member = parts[index + 1 : -1]
        return [(root.joinpath(".apm", primitives[parts[index]], *member), False)]
    return [(root / ".apm" / "skills" / live.parent.name, False)]


def _source_texts(named: str, live: Path, pinned_modules: Path | None = None) -> list[str]:
    """The link targets *live*'s actual source file contains, verbatim, in order.

    The source folder is rebuilt from the package root inside *named* --
    below ``apm_modules/<owner>/<package>``, or above its last ``.apm`` --
    and from the scope root above *live* (a local primitive), in each case
    at the layout :func:`_source_folders` derives from *live*. The source
    file is the single file in that folder whose name starts with the
    deployed stem plus a dot -- a command's ``x.prompt.md``, a rule's
    ``x.instructions.md`` deploy as ``x.md``; zero or several matches
    claim nothing. An agent is found by file instead, where the agent
    integrator finds it (:func:`_agent_sources`). Only targets that file
    actually wrote are returned: a bare-name link resolved through the context
    registry is claimed as written, and a computed relative path the
    source never contained is not.
    """
    parts = Path(named).parts
    roots = []
    if "apm_modules" in parts:
        index = parts.index("apm_modules")
        roots.append(Path(*parts[: index + 3]))
    if ".apm" in parts:
        index = len(parts) - 1 - parts[::-1].index(".apm")
        roots.append(Path(*parts[:index]))
    if ".agents" in live.parts:
        roots.append(Path(*live.parts[: live.parts.index(".agents")]))
    if pinned_modules is not None:
        # Audit replayed a pinned copy in scratch because the live
        # ``apm_modules`` was rejected unverified (#7707 review): package
        # roots move into that pinned copy -- with their full path below
        # ``apm_modules``, so a subpath package (or an Azure DevOps
        # org/project/repo) is found whole -- and a package the pinned
        # copy does not hold claims nothing, never the live file. The
        # project's own ``.apm/`` sources are not package sources and
        # are still read in place.
        roots = [
            pinned_modules.joinpath(*root.parts[root.parts.index("apm_modules") + 1 :])
            if "apm_modules" in root.parts
            else root
            for root in roots
        ]
    matches = (
        _agent_sources(roots, live)
        if _layout_primitive(live) == "agents"
        else _folder_sources(roots, live)
    )
    if len(matches) != 1:
        return []
    from apm_cli.compilation.link_resolver import LINK_PATH_TARGET
    from apm_cli.utils.sealed_probe import read_package_text, reraise_integrity

    try:
        # A package source: read through the sealed probe, so a member
        # changed after its seal is refused instead of proving a claim
        # from edited bytes (#6704). An unreadable source claims nothing;
        # the integrity refusal itself propagates.
        text = read_package_text(matches[0])
    except (OSError, UnicodeDecodeError) as exc:
        reraise_integrity(exc)
        return []
    return LINK_PATH_TARGET.split(text)[1::2]


def _agent_sources(roots: list[Path], live: Path) -> list[Path]:
    """The agent files under *roots* that deploy as *live*, by file (#7858).

    An agent is found where the agent integrator finds it -- ``*.agent.md``
    at the package root and any agent below ``.apm/agents/`` -- and named
    the way it names it for some target, so a root or nested agent proves
    its render without a folder guess. Zero or several claim nothing.

    Cost: discovery walks each package root once per command, however many
    deployed files and links it checks (:func:`_agent_files`, #7862 review).
    """
    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS

    integrator = AgentIntegrator()
    targets = [target for target in KNOWN_TARGETS.values() if "agents" in target.primitives]
    found: set[Path] = set()
    for root in dict.fromkeys(roots):
        if not root.is_dir():
            continue
        files = _agent_files(root.resolve())
        if files is None:
            return []
        found.update(
            source
            for source in (root / member for member in files)
            if any(
                integrator.get_target_filename_for_target(source, "", target) == live.name
                for target in targets
            )
        )
    return sorted(found)


@memoized_per_invocation("retired-render-agent-files", keep=lambda files: files is not None)
def _agent_files(resolved_root: Path) -> tuple[Path, ...] | None:
    """The agent files under *resolved_root*, relative to it; ``None`` if unreadable.

    Discovered once per root per command: package sources are pinned and
    verified for the command's run, so one walk answers every deployed
    file. Members stay relative, so each caller reads the chosen file
    under its own spelling of the root. An unreadable root is not kept.
    """
    from apm_cli.integration.agent_integrator import AgentIntegrator

    try:
        found = AgentIntegrator().find_agent_files(resolved_root)
    except OSError:
        return None
    return tuple(
        path.relative_to(resolved_root) if path.is_relative_to(resolved_root) else path
        for path in found
    )


def _folder_sources(roots: list[Path], live: Path) -> list[Path]:
    """The files in *live*'s one real source folder named for its stem."""
    folders = [(root, *folder) for root in roots for folder in _source_folders(root, live)]
    # Only layouts that exist on disk are real source folders: a root-skill
    # layout needs its ``SKILL.md``, the others their folder.
    real = [
        folder
        for root, folder, root_skill in folders
        if ((root / "SKILL.md").is_file() if root_skill else folder.is_dir())
    ]
    # Exactly one candidate folder must exist. More than one (e.g. a root
    # SKILL.md beside .apm/skills/<name>) means the proof is no longer
    # "only the exact earlier render"; none means an unknown layout, since
    # the proof only runs when today's render exists. Either way claim
    # nothing: a rare false drift is fine; a false claim is not.
    if len(set(real)) != 1:
        return []
    try:
        return [
            entry
            for entry in real[0].iterdir()
            if entry.is_file() and entry.name.startswith(f"{live.stem}.")
        ]
    except OSError:
        return []
